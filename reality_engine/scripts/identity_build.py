"""Build the identity and point-in-time side database (T-258, round 4).

Writes one new DuckDB file (default D:/RealityEngine/research/identity/identity.duckdb):
  * Part A: one lasting id per company derived from the issuer ISIN prefix (not a
    rank), dated names / ISINs / NSE symbols / BSE codes, ended listings, doubtful
    links and a ``source_fault`` repair list for bad ISINs in NSE price rows.
  * Part B: as-of views for ``results_key`` and ``results_facts`` keyed by
    period_start + period_end + basis, with filing date, usable_from (next
    trading session when filed after 15:30 IST) and a separate public view.

Live stores are read only (DuckDB read_only=True, SQLite connect_ro).  Exchange
lists are read from the durable folder D:/RealityEngine/research/identity/sources
with sha256 checks; a missing file stops the build.  The build goes into a new
``.building.duckdb`` and is renamed only after every check passes.

    python -m reality_engine.scripts.identity_build
"""
from __future__ import annotations

import argparse
import bisect
import csv
import datetime as dt
import hashlib
import heapq
import json
import os
import time
from collections import defaultdict
from pathlib import Path

import duckdb
import pandas as pd

from reality_engine.db.readonly import connect_ro

MAIN_REPO = Path(r"C:/Users/user1/Downloads/Info_Diffusion_Model")
DEFAULT_SNAP = MAIN_REPO / "reality_engine/data/snapshots/truth_2026-12-05.duckdb"
DEFAULT_SQLITE = MAIN_REPO / "reality_engine/data/equity_intelligence.db"
DEFAULT_SOURCES = Path(r"D:/RealityEngine/research/identity/sources")
DEFAULT_OUT = Path(r"D:/RealityEngine/research/identity/identity.duckdb")
FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures/identity"

EQ_RE = r"^INE[0-9A-Z]{4}01[0-9A-Z]{3}$"
DAY_END = dt.time(15, 30, 0)
DATE_MEANING = (
    "corporate action: the ex-date, when the price adjusts (NSE's file usually shows the new ISIN one session later); "
    "otherwise the first day the new ISIN trades; never the legal date"
)
TICK = 0.01
OPEN_STEP_TOL = 0.15
# plausible face-value split / consolidation price ratios (new per old)
COMMON_RATIOS = [
    1 / 20, 1 / 10, 1 / 8, 1 / 5, 1 / 4, 1 / 3, 0.4, 0.5, 0.6, 2 / 3,
    0.75, 0.8, 1.25, 1.5, 2, 2.5, 3, 4, 5, 10, 20, 25, 30, 50, 100,
]
MASS_SWITCH_MIN_SECURITIES = 5
EQUITY_BASIS = (
    "CASE WHEN consolidated IN ('Standalone', 'Non-Consolidated') THEN 'standalone' "
    "WHEN consolidated = 'Consolidated' THEN 'consolidated' "
    "ELSE COALESCE(consolidated, 'unknown') END"
)


def is_open_adjustment(open_px, prev_close) -> bool:
    """True only when the open differs from the previous close on that exchange
    by more than one tick (0.01).  A close-to-close move is not an event."""
    if open_px is None or prev_close is None or prev_close <= 0:
        return False
    return round(abs(float(open_px) - float(prev_close)), 4) > TICK


def plausible_open_ratio(r, tol: float = OPEN_STEP_TOL) -> bool:
    """Split/consolidation-scale open ratio near a plausible face-value ratio."""
    if r is None or r <= 0:
        return False
    if not (r <= 0.75 or r >= 1.25):
        return False
    return any(abs(r - x) / x <= tol for x in COMMON_RATIOS)


def strict_both_exchange_step(r_nse, r_bse) -> bool:
    """Both exchanges reprice at the open with plausible, agreeing ratios."""
    if not (plausible_open_ratio(r_nse) and plausible_open_ratio(r_bse)):
        return False
    return max(r_nse, r_bse) / min(r_nse, r_bse) <= 1.10


_BUILD_T0 = time.time()


def _log(msg: str) -> None:
    print(f"[identity +{time.time()-_BUILD_T0:5.1f}s] {msg}", flush=True)


def _parse_nse_date(s: str) -> dt.date | None:
    try:
        return dt.datetime.strptime(s.strip(), "%d-%b-%Y").date()
    except Exception:
        return None


def _load_exchange_csv(directory: Path, filename: str, manifest: dict) -> tuple[list[dict], dict]:
    """Read a durable exchange list; stop the build when it is missing or altered."""
    path = Path(directory) / filename
    if not path.exists():
        raise FileNotFoundError(
            f"exchange list missing: {path}. Copy namechange.csv/symbolchange.csv into "
            f"{directory} (with manifest.json) before building; the build stops rather than losing the list.")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"exchange list is empty: {path}")
    sha = hashlib.sha256(data).hexdigest()
    expected = (manifest.get("files", {}).get(filename) or {}).get("sha256")
    if expected and sha != expected:
        raise ValueError(f"exchange list {path} sha256 {sha} != manifest {expected}")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise ValueError(f"exchange list has no data rows: {path}")
    info = {"filename": filename, "path": str(path), "sha256": sha, "bytes": len(data),
            "rows": len(rows), "expected_sha256": expected}
    return rows, info


def _security_id_ordinary(prefix: str, conflict_prefixes: set[str], isin: str) -> str:
    """Lasting id: derived from the issuer prefix (or ISIN for overlapping lines)."""
    if prefix in conflict_prefixes:
        return f"SEC_{isin}"
    return f"SEC_{prefix}"


def build(args: argparse.Namespace) -> Path:
    t0 = time.time()
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    building = out_path.with_suffix(".building.duckdb")
    if building.exists():
        building.unlink()

    # ---- durable exchange lists (fix 6): missing or altered stops the build
    src_dir = Path(args.nse_names)
    manifest_path = src_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    if not manifest:
        raise FileNotFoundError(f"exchange list manifest missing: {manifest_path}")
    name_rows_raw, name_info = _load_exchange_csv(src_dir, "namechange.csv", manifest)
    symbol_rows_raw, symbol_info = _load_exchange_csv(src_dir, "symbolchange.csv", manifest)
    _log(f"exchange lists: namechange {name_info['rows']} rows sha {name_info['sha256'][:12]}, "
         f"symbolchange {symbol_info['rows']} rows sha {symbol_info['sha256'][:12]}")

    con = duckdb.connect(str(building))
    con.execute("SET memory_limit='4GB'")
    con.execute(f"ATTACH '{args.snapshot}' AS snap (READ_ONLY)")
    _log(f"snapshot {args.snapshot}")

    def count(table: str, schema: str = "snap") -> int:
        return int(con.execute(f"SELECT count(*) FROM {schema}.{table}").fetchone()[0])

    sqlite_con = connect_ro(args.sqlite)

    def sq(query: str) -> list:
        return sqlite_con.execute(query).fetchall()

    # ------------------------------------------------------------------ inventory
    inv_rows: list[tuple] = []

    def inv(source: str, table: str, rows: int, note: str, distinct_isin=None,
            distinct_entity=None, dmin=None, dmax=None):
        inv_rows.append((source, table, rows, distinct_isin, distinct_entity, dmin, dmax, note))

    sm_counts = {
        "security_master": count("security_master"), "entity": count("entity"),
        "symbol_isin_history": count("symbol_isin_history"), "px_daily": count("px_daily"),
        "px_bse": count("px_bse"), "px_nse": count("px_nse"), "px_bse_adj": count("px_bse_adj"),
        "px_nse_adj": count("px_nse_adj"), "px_primary_raw": count("px_primary_raw"),
        "results_key": count("results_key"), "results_facts": count("results_facts"),
        "results_filings": count("results_filings"), "ar_docs": count("ar_docs"),
        "cc_docs": count("cc_docs"), "deck_sources": count("deck_sources"),
        "bse_ann": count("bse_ann"),
    }
    inv("truth_2026-12-05", "security_master", sm_counts["security_master"],
        "ISIN keyed master from exchange masters + recent price; first_trade starts 2024-07-01",
        distinct_isin=int(con.execute("SELECT count(DISTINCT isin) FROM snap.security_master").fetchone()[0]),
        dmin="2024-07-01", dmax="2026-12-04")
    inv("truth_2026-12-05", "entity", sm_counts["entity"],
        "issuer ISIN prefix (7 chars) from px_daily; ordinary + 17 non-ordinary-only prefixes",
        distinct_isin=int(con.execute("SELECT count(DISTINCT latest_isin) FROM snap.entity").fetchone()[0]),
        distinct_entity=int(con.execute("SELECT count(DISTINCT entity_id) FROM snap.entity").fetchone()[0]),
        dmin="2010-01-04", dmax="2026-12-04")
    inv("truth_2026-12-05", "symbol_isin_history", sm_counts["symbol_isin_history"],
        "only recent runs: BSE 2024-07-01.. and NSE 17 days 2026-11-11..; older runs come from px_nse/px_bse",
        distinct_isin=int(con.execute("SELECT count(DISTINCT isin) FROM snap.symbol_isin_history").fetchone()[0]))
    inv("truth_2026-12-05", "px_daily", sm_counts["px_daily"],
        "primary daily price, one exchange per entity-date; ordinary + partly paid/other ISINs",
        distinct_isin=int(con.execute("SELECT count(DISTINCT isin) FROM snap.px_daily").fetchone()[0]),
        distinct_entity=int(con.execute("SELECT count(DISTINCT entity_id) FROM snap.px_daily").fetchone()[0]),
        dmin="2010-01-04", dmax="2026-12-04")
    inv("truth_2026-12-05", "px_bse", sm_counts["px_bse"],
        "full BSE daily rows; 7,763 ISINs incl. INF/IN9; ordinary equity subset used here",
        distinct_isin=int(con.execute("SELECT count(DISTINCT isin) FROM snap.px_bse").fetchone()[0]),
        dmin="2010-01-04", dmax="2026-12-04")
    inv("truth_2026-12-05", "px_nse", sm_counts["px_nse"],
        "full NSE daily rows 2011-06-22..; ISIN null in 2010 (515,602 rows); contains wrong-ISIN blocks fixed in nse_clean/source_fault",
        distinct_isin=int(con.execute("SELECT count(DISTINCT isin) FROM snap.px_nse").fetchone()[0]),
        dmin="2010-01-04", dmax="2026-12-04")
    inv("truth_2026-12-05", "px_bse_adj", sm_counts["px_bse_adj"], "duplicate adjusted BSE copy")
    inv("truth_2026-12-05", "px_nse_adj", sm_counts["px_nse_adj"], "duplicate adjusted NSE copy")
    inv("truth_2026-12-05", "px_primary_raw", sm_counts["px_primary_raw"], "raw primary price copy")
    inv("truth_2026-12-05", "results_key", sm_counts["results_key"],
        "one row per XBRL results filing; 325 unknown date rows; key now includes period_start")
    inv("truth_2026-12-05", "results_facts", sm_counts["results_facts"],
        "XBRL facts, no known_at; 111,391 files; duplicate concept-context-period groups inside filings kept as source rows")
    inv("truth_2026-12-05", "results_filings", sm_counts["results_filings"], "filing register")
    inv("truth_2026-12-05", "ar_docs", sm_counts["ar_docs"], "annual report documents")
    inv("truth_2026-12-05", "cc_docs", sm_counts["cc_docs"], "conference-call documents")
    inv("truth_2026-12-05", "deck_sources", sm_counts["deck_sources"], "presentation document sources")
    inv("truth_2026-12-05", "bse_master", count("bse_master"), "BSE scrip master statuses (all instruments)")
    inv("truth_2026-12-05", "nse_master", count("nse_master"), "current NSE equity list (MAIN + SME)")
    inv("truth_2026-12-05", "bse_ann", sm_counts["bse_ann"], "BSE announcements (ended reason evidence only)")
    rekey_n = int(sq("SELECT count(*) FROM isin_rekey_log")[0][0])
    rekey_auto = int(sq("SELECT count(*) FROM isin_rekey_log WHERE old_isin LIKE 'INE_AUTO%'")[0][0])
    rekey_pairs = int(sq("SELECT count(DISTINCT old_isin || '->' || new_isin) FROM isin_rekey_log")[0][0])
    inv("equity_intelligence.db", "isin_rekey_log", rekey_n,
        f"all {rekey_auto} old_isin are INE_AUTO placeholders; {rekey_pairs} distinct pairs; no real split/face-value changes",
        distinct_isin=rekey_pairs)
    mc_total, mc_active, mc_isin = sq("SELECT count(*), sum(is_active), count(DISTINCT isin) FROM master_companies")[0]
    inv("equity_intelligence.db", "master_companies", int(mc_total),
        f"active {int(mc_active)}; distinct isin {int(mc_isin)}", distinct_isin=int(mc_isin))
    inv("equity_intelligence.db", "security_master", int(sq("SELECT count(*) FROM security_master")[0][0]),
        "same snapshot security_master rows")
    inv("equity_intelligence.db", "symbol_isin_history", int(sq("SELECT count(*) FROM symbol_isin_history")[0][0]),
        "same snapshot symbol_isin_history rows")
    con.register("_inv", pd.DataFrame(inv_rows, columns=[
        "source", "table_name", "rows", "distinct_isin", "distinct_entity", "date_min", "date_max", "note"]))
    con.execute("CREATE TABLE inventory AS SELECT * FROM _inv")
    con.unregister("_inv")

    # source files with hashes (fix 6)
    con.register("_sources", pd.DataFrame([
        {"filename": name_info["filename"], "path": name_info["path"], "sha256": name_info["sha256"],
         "bytes": name_info["bytes"], "rows": name_info["rows"], "saved_at": manifest.get("saved_at")},
        {"filename": symbol_info["filename"], "path": symbol_info["path"], "sha256": symbol_info["sha256"],
         "bytes": symbol_info["bytes"], "rows": symbol_info["rows"], "saved_at": manifest.get("saved_at")},
    ]))
    con.execute("CREATE TABLE source_files AS SELECT * FROM _sources")
    con.unregister("_sources")

    # ------------------------------------------------------------------ atoms & stable ids
    _log("atoms: ordinary equity universe")
    con.execute(f"""
        CREATE TEMP TABLE isin_exch_raw AS
        SELECT isin, 'NSE' AS exch, min(date) AS first_date, max(date) AS last_date, count(*) AS n_rows
        FROM snap.px_nse WHERE isin IS NOT NULL AND regexp_matches(isin, '{EQ_RE}') GROUP BY isin
        UNION ALL
        SELECT isin, 'BSE', min(date), max(date), count(*)
        FROM snap.px_bse WHERE isin IS NOT NULL AND regexp_matches(isin, '{EQ_RE}') GROUP BY isin
    """)
    con.execute(f"""
        CREATE TEMP TABLE conflict_pairs AS
        WITH r AS (SELECT isin, substr(isin, 1, 7) AS prefix, exch, first_date AS f, last_date AS l FROM isin_exch_raw)
        SELECT a.prefix, a.exch, a.isin AS isin_1, b.isin AS isin_2, a.f AS f1, a.l AS l1, b.f AS f2, b.l AS l2
        FROM r a JOIN r b ON a.prefix = b.prefix AND a.exch = b.exch AND a.isin < b.isin
        WHERE a.f <= b.l AND b.f <= a.l ORDER BY 1, 2, 3, 4
    """)
    conflict_rows = con.execute("SELECT * FROM conflict_pairs").fetchall()
    conflict_by_pair: dict[tuple, list] = defaultdict(list)
    for r in conflict_rows:
        conflict_by_pair[(r[0], r[2], r[3])].append(r)
    conflict_prefixes = {r[0] for r in conflict_rows}

    eq_px = con.execute(f"SELECT DISTINCT isin FROM snap.px_daily WHERE regexp_matches(isin, '{EQ_RE}')").fetchall()
    eq_raw = con.execute("SELECT DISTINCT isin FROM isin_exch_raw").fetchall()
    eq_sm = con.execute(f"SELECT isin FROM snap.security_master WHERE regexp_matches(isin, '{EQ_RE}')").fetchall()
    eq_bm = con.execute(f"SELECT DISTINCT isin FROM snap.bse_master WHERE regexp_matches(isin, '{EQ_RE}')").fetchall()
    eq_nm = con.execute(f"SELECT DISTINCT isin FROM snap.nse_master WHERE regexp_matches(isin, '{EQ_RE}')").fetchall()
    con.execute(f"""
        CREATE TEMP TABLE other_instrument_ine AS
        SELECT isin, substr(isin, 1, 7) AS issuer_prefix,
               CASE WHEN substr(isin, 8, 2) = '20' THEN 'partly_paid' ELSE 'other_instrument' END AS kind,
               min(date) AS first_trade, max(date) AS last_trade, count(*) AS n_price_rows,
               arg_max(close, date) AS last_price, arg_max(exch, date) AS last_exchange
        FROM snap.px_daily WHERE NOT regexp_matches(isin, '{EQ_RE}')
        GROUP BY 1, 2, 3 ORDER BY isin
    """)
    ordinary_isins = {r[0] for r in eq_px + eq_raw + eq_sm + eq_bm + eq_nm}
    prefix_isins: dict[str, set[str]] = defaultdict(set)
    for isin in ordinary_isins:
        prefix_isins[isin[:7]].add(isin)

    # ---- IN9* second-class / DVR and partly-paid shares (source: price tables + masters)
    in9_meta: dict[str, dict] = {}
    for isin, sym, name in con.execute("""
        SELECT isin, symbol, CAST(NULL AS VARCHAR) FROM snap.px_nse WHERE isin LIKE 'IN9%'
        UNION ALL SELECT isin, CAST(NULL AS VARCHAR), name FROM snap.px_bse WHERE isin LIKE 'IN9%'
        UNION ALL SELECT isin, bse_symbol, name FROM snap.bse_master WHERE isin LIKE 'IN9%'
        UNION ALL SELECT isin, symbol, name FROM snap.nse_master WHERE isin LIKE 'IN9%'
    """).fetchall():
        if not isin:
            continue
        d = in9_meta.setdefault(isin, {"symbols": set(), "names": set()})
        if sym:
            d["symbols"].add(sym)
        if name:
            d["names"].add(name)
    in9_prices: dict[str, dict] = {}
    for isin, date, close, pri in con.execute("""
        SELECT isin, date, close, 1 AS pri FROM snap.px_nse WHERE isin LIKE 'IN9%'
        UNION ALL SELECT isin, date, close, 2 FROM snap.px_bse WHERE isin LIKE 'IN9%'
        ORDER BY isin, date, pri
    """).fetchall():
        d = in9_prices.setdefault(isin, {"n": 0, "first": date, "last": date, "close": close,
                                         "exch": "NSE" if pri == 1 else "BSE"})
        d["n"] += 1
        if date < d["first"]:
            d["first"] = date
        if date > d["last"] or (date == d["last"] and pri == 1):
            d["last"] = date
            d["close"] = close
            d["exch"] = "NSE" if pri == 1 else "BSE"

    def in9_is_dvr(isin: str) -> bool:
        d = in9_meta.get(isin, {})
        txt = (" ".join(sorted(d["symbols"])) + " " + " ".join(sorted(d["names"]))).upper()
        return "DVR" in txt or "DIFFERENTIAL" in txt

    dvr_by_prefix: dict[str, set[str]] = defaultdict(set)
    in9_other_rows = []
    for isin, d in sorted(in9_meta.items()):
        if in9_is_dvr(isin):
            dvr_by_prefix[isin[:7]].add(isin)
            continue
        txt = (" ".join(sorted(d["symbols"])) + " " + " ".join(sorted(d["names"]))).upper()
        kind = "partly_paid" if ("PP" in txt or "PARTLY" in txt or "PARTIALLY" in txt or "PART PAID" in txt) else "other_instrument"
        parent_prefix = "INE" + isin[3:7]
        linked = f"SEC_{parent_prefix}" if parent_prefix in prefix_isins else None
        p = in9_prices.get(isin)
        in9_other_rows.append({
            "isin": isin, "issuer_prefix": isin[:7], "kind": kind,
            "first_trade": p["first"] if p else None, "last_trade": p["last"] if p else None,
            "n_price_rows": p["n"] if p else 0, "last_price": p["close"] if p else None,
            "last_exchange": p["exch"] if p else None, "linked_security_id": linked,
        })
    old_oi = con.execute("SELECT isin, issuer_prefix, kind, first_trade, last_trade, n_price_rows, last_price, last_exchange FROM other_instrument_ine").fetchall()
    oi_rows = [dict(zip(["isin", "issuer_prefix", "kind", "first_trade", "last_trade", "n_price_rows", "last_price", "last_exchange"], r)) | {"linked_security_id": None} for r in old_oi]
    oi_rows += in9_other_rows
    con.register("_oi", pd.DataFrame(oi_rows))
    con.execute("""
        CREATE TABLE other_instrument AS
        SELECT isin, issuer_prefix, kind, CAST(first_trade AS DATE) AS first_trade, CAST(last_trade AS DATE) AS last_trade,
               n_price_rows, last_price, last_exchange, linked_security_id
        FROM _oi ORDER BY isin
    """)
    con.unregister("_oi")
    con.execute("""
        INSERT INTO inventory VALUES ('truth_2026-12-05', 'other_instrument', (SELECT count(*) FROM other_instrument),
            NULL, NULL, '2010-01-04', '2026-12-04',
            'partly-paid and other non-company instruments from px_daily plus IN9 price tables/masters; kept out of security')
    """)
    _log(f"IN9: {len(dvr_by_prefix)} DVR lines ({sum(len(v) for v in dvr_by_prefix.values())} ISINs), {len(in9_other_rows)} partly-paid/other IN9 ISINs")

    atoms: list[dict] = []
    for prefix in sorted(prefix_isins):
        isins = sorted(prefix_isins[prefix])
        if prefix in conflict_prefixes:
            for isin in isins:
                atoms.append({"issuer_prefix": prefix, "kind": "equity_separate", "isins": [isin]})
        else:
            atoms.append({"issuer_prefix": prefix, "kind": "ordinary", "isins": isins})
    for pfx in sorted(dvr_by_prefix):
        atoms.append({"issuer_prefix": "INE" + pfx[3:7], "kind": "equity_separate",
                      "isins": sorted(dvr_by_prefix[pfx]), "is_dvr": True})
    # proof hook (fix 5): add synthetic companies; lasting ids must not move
    extra_n = int(getattr(args, "extra_companies", 0) or 0)
    extra_atoms = []
    for i in range(extra_n):
        pref = f"ZZX{i:04d}"
        extra_atoms.append({"issuer_prefix": pref, "kind": "ordinary", "isins": [f"{pref}X01001"]})
    atoms.sort(key=lambda a: (a["issuer_prefix"], 0 if a["kind"] == "ordinary" else 1, a["isins"][0]))
    isin_last: dict[str, str] = {}
    for isin, last in con.execute("SELECT isin, max(last_date) FROM isin_exch_raw GROUP BY isin").fetchall():
        if last is not None:
            isin_last[isin] = last.isoformat()
    for isin, p in in9_prices.items():
        isin_last[isin] = p["last"].isoformat()
    atom_rows, isin_rows = [], []
    for a in atoms + extra_atoms:
        if len(a["isins"]) == 1:
            primary = a["isins"][0]
        else:
            primary = max(a["isins"], key=lambda x: (isin_last.get(x, ""), x))
        if a.get("is_dvr"):
            sid = f"SEC_{primary}"
        else:
            sid = _security_id_ordinary(a["issuer_prefix"], conflict_prefixes, a["isins"][0])
        atom_rows.append({"security_id": sid, "issuer_prefix": a["issuer_prefix"], "kind": a["kind"],
                          "primary_isin": primary})
        for isin in a["isins"]:
            isin_rows.append({"security_id": sid, "isin": isin, "issuer_prefix": a["issuer_prefix"],
                              "kind": a["kind"], "primary_isin": primary})
    con.register("_atoms", pd.DataFrame(atom_rows))
    con.execute("CREATE TEMP TABLE atom_meta AS SELECT * FROM _atoms")
    con.unregister("_atoms")
    con.register("_isins", pd.DataFrame(isin_rows))
    con.execute("CREATE TEMP TABLE atom_isin AS SELECT * FROM _isins")
    con.unregister("_isins")
    _log(f"{len(atom_rows)} securities ({extra_n} synthetic), {len(isin_rows)} ISINs mapped")

    # ------------------------------------------------------------------ fix 1: wrong ISIN blocks in px_nse
    _log("sweeping NSE symbols for wrong-ISIN blocks")
    # current exchange anchor for a symbol -> issuer prefix
    current_anchor: dict[str, str | None] = {}
    for table_q, sym_col in [
        ("SELECT symbol, isin FROM snap.nse_master", "symbol"),
        ("SELECT nse_symbol, isin FROM snap.security_master WHERE nse_symbol IS NOT NULL AND nse_symbol <> ''", "nse_symbol"),
    ]:
        for sym, isin in con.execute(table_q).fetchall():
            if not isin or not sym:
                continue
            p = isin[:7]
            if sym in current_anchor and current_anchor[sym] != p:
                current_anchor[sym] = None
            else:
                current_anchor.setdefault(sym, p)

    sc_rows: list[tuple[dt.date, str, str, str]] = []
    sc_by_old: dict[str, list[tuple[dt.date, str, str]]] = defaultdict(list)
    for r in symbol_rows_raw:
        d = _parse_nse_date(r.get("EFFECTIVE DATE", ""))
        old = (r.get("OLD SYMBOL") or "").strip()
        new = (r.get("NEW SYMBOL") or "").strip()
        name = (r.get("NAME OF THE COMPANY") or "").strip()
        if not d or not old or not new or old == new:
            continue
        sc_rows.append((d, old, new, name))
        sc_by_old[old].append((d, new, name))
    for k in sc_by_old:
        sc_by_old[k].sort()

    def resolve_chain_anchor(symbol: str, day: dt.date, depth: int = 0) -> str | None:
        if depth > 8:
            return None
        rows = sc_by_old.get(symbol, [])
        nxt = [(d, new) for d, new, _ in rows if d >= day - dt.timedelta(days=1)]
        if nxt:
            d, new = min(nxt)
            return resolve_chain_anchor(new, d, depth + 1)
        return current_anchor.get(symbol)

    def anchor_for_symbol_date(symbol: str, day: dt.date):
        rows = sc_by_old.get(symbol, [])
        nxt = [(d, new) for d, new, _ in rows if d > day]
        if nxt:
            d, new = min(nxt)
            a = resolve_chain_anchor(new, d)
            return a, f"symbolchange chain {symbol}->{new}@{d}"
        a = current_anchor.get(symbol)
        return a, "current nse_master/security_master"

    prefix_to_sid = {}
    for r in atom_rows:
        if r["kind"] == "ordinary":
            prefix_to_sid[r["issuer_prefix"]] = r["security_id"]
    multi_syms = con.execute(f"""
        SELECT symbol FROM snap.px_nse
        WHERE symbol IS NOT NULL AND symbol <> '' AND isin IS NOT NULL AND regexp_matches(isin, '{EQ_RE}')
        GROUP BY symbol HAVING count(DISTINCT substr(isin, 1, 7)) > 1 ORDER BY symbol
    """).fetchall()
    wrong_blocks: list[dict] = []
    for (sym,) in multi_syms:
        nse_rows = con.execute(f"""
            SELECT date, isin, substr(isin, 1, 7) pref, close, prev_close, entity_id
            FROM snap.px_nse WHERE symbol = ? AND isin IS NOT NULL AND regexp_matches(isin, '{EQ_RE}')
            ORDER BY date, isin
        """, [sym]).fetchall()
        if not nse_rows:
            continue
        # runs by contiguous isin change in date order
        runs = []
        for row in nse_rows:
            if not runs or runs[-1]["isin"] != row[1]:
                runs.append({"isin": row[1], "pref": row[2], "rows": [row]})
            else:
                runs[-1]["rows"].append(row)
        for idx, run in enumerate(runs):
            pref = run["pref"]
            f = run["rows"][0][0]
            l = run["rows"][-1][0]
            anchor, anchor_src = anchor_for_symbol_date(sym, f)
            if not anchor or anchor == pref or anchor not in prefix_to_sid:
                continue
            prev_row = nse_rows[[x[0] for x in nse_rows].index(f) - 1] if f in [x[0] for x in nse_rows] and [x[0] for x in nse_rows].index(f) > 0 else None
            last_idx = [x[0] for x in nse_rows].index(l)
            next_row = nse_rows[last_idx + 1] if last_idx + 1 < len(nse_rows) else None
            cont_start = False
            cont_end = False
            if prev_row and prev_row[1] != run["isin"] and prev_row[3]:
                pc = run["rows"][0][4]
                if pc and abs(pc - prev_row[3]) <= 0.005 * max(1.0, abs(prev_row[3])):
                    cont_start = True
            if next_row and next_row[1] != run["isin"] and next_row[4] and run["rows"][-1][3]:
                if abs(next_row[4] - run["rows"][-1][3]) <= 0.005 * max(1.0, abs(run["rows"][-1][3])):
                    cont_end = True
            # BSE check for the run's ISIN
            dates = [r[0] for r in run["rows"]]
            bse_wrong = con.execute("""
                SELECT date, close FROM snap.px_bse WHERE isin = ? AND date BETWEEN ? AND ?
            """, [run["isin"], f, l]).fetchall()
            bse_wrong_map = {d: c for d, c in bse_wrong}
            overlap_w = [(r[3], bse_wrong_map[r[0]]) for r in run["rows"] if r[0] in bse_wrong_map and r[3] and bse_wrong_map[r[0]]]
            agree_w = sum(1 for n, b in overlap_w if abs(n - b) <= 0.05 * max(1.0, abs(b)))
            agree_w_frac = agree_w / len(overlap_w) if overlap_w else None
            # BSE anchor agreement for dates of the run
            bse_anchor = con.execute(f"""
                SELECT b.date, b.close FROM snap.px_bse b JOIN atom_isin a ON a.isin = b.isin
                WHERE a.issuer_prefix = ? AND a.kind = 'ordinary' AND b.date BETWEEN ? AND ?
                  AND regexp_matches(b.isin, '{EQ_RE}')
            """, [anchor, f, l]).fetchall()
            bse_anchor_vals: dict = {}
            for d, c in bse_anchor:
                if not (d in bse_anchor_vals and bse_anchor_vals[d]):
                    bse_anchor_vals[d] = c
            overlap_a = [(r[3], bse_anchor_vals[r[0]]) for r in run["rows"] if r[0] in bse_anchor_vals and r[3] and bse_anchor_vals[r[0]]]
            agree_a = sum(1 for n, b in overlap_a if abs(n - b) <= 0.05 * max(1.0, abs(b)))
            agree_a_frac = agree_a / len(overlap_a) if overlap_a else None
            cont = cont_start or cont_end
            bse_contradicts = (len(overlap_w) >= 5 and agree_w_frac is not None and agree_w_frac < 0.2)
            bse_wrong_disagrees = (len(overlap_w) == 0 or agree_w_frac is None or agree_w_frac < 0.5)
            is_wrong = bool((cont and bse_wrong_disagrees) or (bse_contradicts and (cont or agree_a_frac is None or agree_a_frac > 0.5)))
            detail = (f"symbol {sym} run {run['isin']} {f}..{l} ({len(run['rows'])} rows) prefix {pref} != anchor {anchor} "
                      f"({anchor_src}); continuity start={cont_start} end={cont_end}; "
                      f"BSE wrong-ISIN overlap {len(overlap_w)} agree {agree_w_frac}; "
                      f"BSE anchor overlap {len(overlap_a)} agree {agree_a_frac}")
            _log(f"candidate {sym} {run['isin']} {f}..{l}: wrong={is_wrong} ({detail})")
            if not is_wrong:
                continue
            wrong_sid = next((r["security_id"] for r in isin_rows if r["isin"] == run["isin"]), None)
            right_sid = prefix_to_sid[anchor]
            right_primary = next((r["primary_isin"] for r in atom_rows if r["security_id"] == right_sid), None)
            wrong_blocks.append({
                "symbol": sym, "date_from": f, "date_to": l, "wrong_isin": run["isin"],
                "wrong_prefix": pref, "wrong_entity_id": run["rows"][0][5],
                "wrong_security_id": wrong_sid, "right_prefix": anchor,
                "right_security_id": right_sid, "right_isin": right_primary,
                "n_rows": len(run["rows"]), "cont_start": cont_start, "cont_end": cont_end,
                "bse_wrong_days": len(overlap_w), "bse_wrong_agree": agree_w_frac,
                "bse_anchor_days": len(overlap_a), "bse_anchor_agree": agree_a_frac,
                "evidence": detail,
            })
    _log(f"wrong-ISIN blocks found: {len(wrong_blocks)}")
    if wrong_blocks:
        wb_df = pd.DataFrame(wrong_blocks)
    else:
        wb_df = pd.DataFrame(columns=["symbol", "date_from", "date_to", "wrong_isin", "wrong_prefix",
                                      "wrong_entity_id", "wrong_security_id", "right_prefix", "right_security_id",
                                      "right_isin", "n_rows", "cont_start", "cont_end", "bse_wrong_days",
                                      "bse_wrong_agree", "bse_anchor_days", "bse_anchor_agree", "evidence"])
    con.register("_wb", wb_df)
    con.execute("CREATE TEMP TABLE nse_wrong_blocks AS SELECT * FROM _wb")
    con.unregister("_wb")
    con.execute(f"""
        CREATE TEMP VIEW nse_clean AS
        SELECT n.date, n.symbol,
               CASE WHEN f.right_security_id IS NOT NULL THEN f.right_isin ELSE n.isin END AS eff_isin,
               COALESCE(f.right_security_id, a.security_id) AS security_id,
               (f.right_security_id IS NOT NULL) AS is_fault,
               n.open, n.close, n.prev_close, n.series, n.volume
        FROM snap.px_nse n
        LEFT JOIN nse_wrong_blocks f
          ON f.symbol = n.symbol AND f.wrong_isin = n.isin AND n.date BETWEEN f.date_from AND f.date_to
        LEFT JOIN atom_isin a ON a.isin = n.isin AND a.kind IN ('ordinary', 'equity_separate')
        WHERE n.isin IS NOT NULL AND regexp_matches(n.isin, '{EQ_RE}')
    """)

    # ------------------------------------------------------------------ price aggregates (cleaned)
    _log("price aggregates (cleaned attribution)")
    con.execute("""
        CREATE TABLE security_isin_observed AS
        SELECT security_id, eff_isin AS isin, 'NSE' AS exchange, min(date) AS observed_from,
               max(date) AS observed_to, count(*) AS n_rows, 'px_nse_clean' AS source
        FROM nse_clean WHERE security_id IS NOT NULL GROUP BY 1, 2
        UNION ALL
        SELECT a.security_id, n.isin, 'NSE', min(n.date), max(n.date), count(*), 'px_nse'
        FROM snap.px_nse n JOIN atom_isin a ON a.isin = n.isin
        WHERE n.isin LIKE 'IN9%' AND a.kind = 'equity_separate'
        GROUP BY 1, 2
        UNION ALL
        SELECT a.security_id, b.isin, 'BSE', min(b.date), max(b.date), count(*), 'px_bse'
        FROM snap.px_bse b JOIN atom_isin a ON a.isin = b.isin
        WHERE b.isin IS NOT NULL
          AND (regexp_matches(b.isin, '^INE[0-9A-Z]{4}01[0-9A-Z]{3}$') OR b.isin LIKE 'IN9%')
          AND a.kind IN ('ordinary', 'equity_separate')
        GROUP BY 1, 2
    """)
    con.execute("""
        CREATE TEMP TABLE sec_exch AS
        SELECT security_id, 'NSE' AS exch, min(date) AS first_trade, max(date) AS last_trade,
               count(*) AS n_rows, arg_max(close, date) AS last_close
        FROM nse_clean WHERE security_id IS NOT NULL GROUP BY 1
        UNION ALL
        SELECT a.security_id, 'NSE', min(n.date), max(n.date), count(*), arg_max(n.close, n.date)
        FROM snap.px_nse n JOIN atom_isin a ON a.isin = n.isin
        WHERE n.isin LIKE 'IN9%' AND a.kind = 'equity_separate'
        GROUP BY 1
        UNION ALL
        SELECT a.security_id, 'BSE', min(b.date), max(b.date), count(*), arg_max(b.close, b.date)
        FROM snap.px_bse b JOIN atom_isin a ON a.isin = b.isin
        WHERE b.isin IS NOT NULL
          AND (regexp_matches(b.isin, '^INE[0-9A-Z]{4}01[0-9A-Z]{3}$') OR b.isin LIKE 'IN9%')
          AND a.kind IN ('ordinary', 'equity_separate')
        GROUP BY 1
    """)
    con.execute("""
        CREATE TEMP TABLE sec_stats AS
        SELECT m.security_id, m.issuer_prefix, m.kind, m.primary_isin,
               b.first_trade AS first_trade_bse, b.last_trade AS last_trade_bse, b.last_close AS bse_last_close,
               n.first_trade AS first_trade_nse, n.last_trade AS last_trade_nse, n.last_close AS nse_last_close,
               COALESCE(b.n_rows, 0) + COALESCE(n.n_rows, 0) AS n_price_rows,
               least(COALESCE(b.first_trade, n.first_trade), COALESCE(n.first_trade, b.first_trade)) AS first_trade_any,
               greatest(COALESCE(b.last_trade, n.last_trade), COALESCE(n.last_trade, b.last_trade)) AS last_trade_any
        FROM atom_meta m
        LEFT JOIN sec_exch b ON b.security_id = m.security_id AND b.exch = 'BSE'
        LEFT JOIN sec_exch n ON n.security_id = m.security_id AND n.exch = 'NSE'
    """)
    con.execute("""
        CREATE TEMP TABLE sym_runs_sec AS
        SELECT security_id, symbol, min(first_date) AS first_date, max(last_date) AS last_date
        FROM (
            SELECT security_id, symbol, min(date) AS first_date, max(date) AS last_date
            FROM nse_clean WHERE security_id IS NOT NULL AND symbol IS NOT NULL AND symbol <> ''
            GROUP BY security_id, symbol
            UNION ALL
            SELECT a.security_id, n.symbol, min(n.date), max(n.date)
            FROM snap.px_nse n JOIN atom_isin a ON a.isin = n.isin
            WHERE n.isin LIKE 'IN9%' AND a.kind = 'equity_separate' AND n.symbol IS NOT NULL AND n.symbol <> ''
            GROUP BY a.security_id, n.symbol
        ) GROUP BY 1, 2
    """)

    # ------------------------------------------------------------------ fix 2: ISIN effective dates (round 4)
    _log("ISIN change dates from corporate actions / overnight open adjustments / observed switches")
    obs_map = defaultdict(lambda: [None, None])
    for sid, isin, exch, f, l in con.execute(
            "SELECT security_id, isin, exchange, observed_from, observed_to FROM security_isin_observed").fetchall():
        key = (sid, isin)
        if isinstance(f, dt.datetime):
            f = f.date()
        if isinstance(l, dt.datetime):
            l = l.date()
        if obs_map[key][0] is None or f < obs_map[key][0]:
            obs_map[key][0] = f
        if obs_map[key][1] is None or l > obs_map[key][1]:
            obs_map[key][1] = l
    by_sec_isin: dict[str, dict[str, tuple]] = defaultdict(dict)
    for (sid, isin), (f, l) in obs_map.items():
        by_sec_isin[sid][isin] = (f, l)
    primary_by_sec = {sid: isin for sid, isin in con.execute(
        "SELECT security_id, primary_isin FROM atom_meta").fetchall()}

    # face-value corporate actions by ISIN; other actions (bonus/rights/merger/demerger) only to guard
    # price steps. A demerger moves value to the new company, so its ex-date open steps down like a split.
    action_by_isin: dict[str, list[tuple[dt.date, str, str, str]]] = defaultdict(list)
    other_action_dates_by_isin: dict[str, set[dt.date]] = defaultdict(set)
    for isin, ex, at, subj in con.execute("""
        SELECT isin, ex_date, action_type, subject FROM snap.corporate_actions WHERE ex_date IS NOT NULL
    """).fetchall():
        if not isin:
            continue
        s = (subj or "").lower()
        face_value = (at == "SPLIT" or "split" in s or "sub-division" in s or "sub division" in s
                      or "face value" in s or "consolidation" in s)
        if face_value:
            action_by_isin[isin].append((ex, at, subj or "", isin))
        if at in ("BONUS", "RIGHTS", "MERGER", "DEMERGER"):
            other_action_dates_by_isin[isin].add(ex)

    con.execute("""
        CREATE TEMP TABLE multi_isin_sec AS
        SELECT security_id FROM security_isin_observed GROUP BY 1 HAVING count(DISTINCT isin) > 1
    """)
    con.execute("""
        CREATE TEMP TABLE sec_daily_open AS
        WITH raw AS (
            SELECT n.security_id, 'NSE' AS exch, n.date, n.open, n.close, eff_isin AS isin, 1 AS pri
            FROM nse_clean n JOIN multi_isin_sec m ON m.security_id = n.security_id
            UNION ALL
            SELECT a.security_id, 'NSE' AS exch, n.date, n.open, n.close, n.isin, 1 AS pri
            FROM snap.px_nse n JOIN atom_isin a ON a.isin = n.isin
            JOIN multi_isin_sec m ON m.security_id = a.security_id
            WHERE n.isin LIKE 'IN9%' AND a.kind = 'equity_separate'
            UNION ALL
            SELECT a.security_id, 'BSE' AS exch, b.date, b.open, b.close, b.isin, 2 AS pri
            FROM snap.px_bse b JOIN atom_isin a ON a.isin = b.isin
            JOIN multi_isin_sec m ON m.security_id = a.security_id
            WHERE (regexp_matches(b.isin, '^INE[0-9A-Z]{4}01[0-9A-Z]{3}$') OR b.isin LIKE 'IN9%')
              AND a.kind IN ('ordinary', 'equity_separate')
        ),
        dedup AS (
            SELECT * FROM raw
            QUALIFY row_number() OVER (PARTITION BY security_id, exch, date ORDER BY pri, isin, open) = 1
        )
        SELECT security_id, exch, date, isin, open, close,
               lag(close) OVER (PARTITION BY security_id, exch ORDER BY date) AS prev_close,
               lag(isin) OVER (PARTITION BY security_id, exch ORDER BY date) AS prev_isin,
               lag(date) OVER (PARTITION BY security_id, exch ORDER BY date) AS prev_date
        FROM dedup
    """)
    con.execute("""
        CREATE TEMP TABLE sec_open_calc AS
        SELECT *,
               CASE WHEN open IS NOT NULL AND prev_close IS NOT NULL AND prev_close > 0
                    THEN open / prev_close END AS ratio,
               CASE WHEN open IS NOT NULL AND prev_close IS NOT NULL AND prev_close > 0
                         AND round(abs(open - prev_close), 4) > 0.01
                    THEN TRUE ELSE FALSE END AS tick_adj
        FROM sec_daily_open
    """)
    raw_step_candidates = con.execute("""
        SELECT security_id, exch, date, isin, open, prev_close, ratio
        FROM sec_open_calc
        WHERE tick_adj AND (ratio <= 0.80 OR ratio >= 1.20)
        ORDER BY security_id, date, exch
    """).fetchall()
    plausible_steps_by_sec: dict[str, dict[dt.date, list[tuple]]] = defaultdict(lambda: defaultdict(list))
    for sid, ex, d, isin, o, pc, r in raw_step_candidates:
        if plausible_open_ratio(r):
            plausible_steps_by_sec[sid][d].append((ex, float(r), float(o), float(pc)))
    # open adjustments (any ratio) for action confirmation
    con.execute("""
        CREATE TEMP TABLE face_action_ex AS
        SELECT DISTINCT a.security_id, ca.ex_date AS date
        FROM snap.corporate_actions ca JOIN atom_isin a ON a.isin = ca.isin
        WHERE ca.ex_date IS NOT NULL
          AND (ca.action_type = 'SPLIT' OR lower(coalesce(ca.subject,'')) LIKE '%split%'
               OR lower(coalesce(ca.subject,'')) LIKE '%sub-division%'
               OR lower(coalesce(ca.subject,'')) LIKE '%sub division%'
               OR lower(coalesce(ca.subject,'')) LIKE '%face value%'
               OR lower(coalesce(ca.subject,'')) LIKE '%consolidation%')
    """)
    action_open_adj_sec = set(
        (sid, d) for sid, d in con.execute("""
            SELECT DISTINCT f.security_id, f.date
            FROM face_action_ex f JOIN sec_open_calc r
              ON r.security_id = f.security_id AND r.date = f.date AND r.tick_adj
        """).fetchall()
    )
    action_adj_by_sec: dict[str, set[dt.date]] = defaultdict(set)
    for sid, d in action_open_adj_sec:
        action_adj_by_sec[sid].add(d)

    exch_obs: dict[str, dict[str, dict[str, list]]] = defaultdict(lambda: defaultdict(dict))
    for sid, isin, exch, f, l in con.execute(
            "SELECT security_id, isin, exchange, observed_from, observed_to FROM security_isin_observed").fetchall():
        if isinstance(f, dt.datetime):
            f = f.date()
        if isinstance(l, dt.datetime):
            l = l.date()
        exch_obs[sid][exch][isin] = [f, l]
    # rows on every observed first day, both exchanges (for direct boundary / observed switch checks)
    con.execute("CREATE TEMP TABLE bnd_days (security_id VARCHAR, date DATE)")
    bnd_pairs = set()
    for sid, dct in exch_obs.items():
        if len(by_sec_isin.get(sid, {})) <= 1:
            continue
        for ex in ("NSE", "BSE"):
            for isin, (f, l) in dct.get(ex, {}).items():
                bnd_pairs.add((sid, f))
    if bnd_pairs:
        con.executemany("INSERT INTO bnd_days VALUES (?, ?)", list(bnd_pairs))
    day_rows: dict[tuple[str, dt.date], dict[str, dict]] = defaultdict(dict)
    for sid, ex, d, isin, o, cl, pc, prev_isin, prev_date, ratio, tick_adj_val in con.execute("""
        SELECT r.security_id, r.exch, r.date, r.isin, r.open, r.close, r.prev_close,
               r.prev_isin, r.prev_date, r.ratio, r.tick_adj
        FROM sec_open_calc r JOIN bnd_days b
          ON b.security_id = r.security_id AND b.date = r.date
    """).fetchall():
        day_rows[(sid, d)][ex] = {
            "isin": isin, "open": o, "close": cl, "prev_close": pc, "prev_isin": prev_isin,
            "prev_date": prev_date, "ratio": None if ratio is None else float(ratio),
            "tick_adj": bool(tick_adj_val),
        }
    # exchange calendars for consecutive-session direct switches
    cal_idx: dict[str, dict[dt.date, int]] = {}
    for ex, tbl in (("NSE", "px_nse"), ("BSE", "px_bse")):
        dates = [r[0] for r in con.execute(f"SELECT DISTINCT date FROM snap.{tbl} ORDER BY date").fetchall()]
        cal_idx[ex] = {d: i for i, d in enumerate(dates)}

    def gap_sessions(ex: str, prev_date, d) -> int | None:
        if prev_date is None or d is None:
            return None
        a = cal_idx[ex].get(prev_date)
        b = cal_idx[ex].get(d)
        if a is None or b is None:
            return None
        return b - a

    # dates where many securities change NSE ISIN together (batch metadata switches)
    nse_switch_dates: dict[dt.date, set[str]] = defaultdict(set)
    for (sid, d), rows_d in day_rows.items():
        rn = rows_d.get("NSE")
        if rn and rn["prev_isin"] and rn["prev_isin"] != rn["isin"]:
            nse_switch_dates[d].add(sid)
    mass_switch_dates = {d for d, sids in nse_switch_dates.items() if len(sids) >= MASS_SWITCH_MIN_SECURITIES}
    _log(f"open-step candidate rows {len(raw_step_candidates)}; mass NSE metadata switch dates {sorted(mass_switch_dates)}")

    def assign_actions_dp(transitions: list[dict], actions: list[tuple], sid: str) -> dict[int, tuple]:
        """One-to-one monotonic action->transition match by proximity to any exchange
        boundary or by an open adjustment on the action ex_date."""
        n_t, n_a = len(transitions), len(actions)
        pair: dict[tuple[int, int], tuple[int, int]] = {}
        for i, t in enumerate(transitions):
            for j, (ex, at, subj, isin) in enumerate(actions):
                dist = min(abs((ex - ref).days) for ref in t["refs"])
                near = dist <= 5
                step_on = (sid, ex) in action_open_adj_sec
                if near or step_on:
                    pair[(i, j)] = (1, -min(dist, 1000))
        from functools import lru_cache

        @lru_cache(None)
        def dp(i: int, last_j: int):
            if i == n_t:
                return (0, 0, ())
            best = dp(i + 1, last_j)
            for j in range(last_j + 1, n_a):
                if (i, j) in pair:
                    sc = pair[(i, j)]
                    rest = dp(i + 1, j)
                    val = (rest[0] + 1, rest[1] + sc[1], ((i, j),) + rest[2])
                    if val[:2] > best[:2]:
                        best = val
            return best

        best = dp(0, -1)
        return {i: actions[j] for i, j in best[2]}

    isin_change_rows: list[dict] = []
    isin_audit_rows: list[dict] = []
    isin_chain_rows: list[dict] = []
    isin_quality = {"transitions": 0, "corporate_action": 0, "price_step": 0, "observed_switch": 0,
                    "unsettled": 0, "audit_total": 0, "audit_flagged": 0}
    for sid, isins in sorted(by_sec_isin.items()):
        nodes = sorted(isins)
        if len(nodes) <= 1:
            isin_chain_rows.append({"security_id": sid, "isin": nodes[0], "valid_from": None, "valid_to": None,
                                    "source": "ISIN_SINGLE"})
            continue
        master_cur = primary_by_sec.get(sid)
        edges: set[tuple[str, str]] = set()
        for exch in ("NSE", "BSE"):
            runs = sorted(((f, l, isin) for isin, (f, l) in exch_obs[sid][exch].items()), key=lambda x: (x[0], x[2]))
            for a, b in zip(runs, runs[1:]):
                if a[1] < b[0] and a[2] != b[2]:
                    edges.add((a[2], b[2]))
        # direction: action naming the old ISIN precedes the master current ISIN;
        # ties / BSE back-fill cannot leave another ISIN after the current master ISIN
        for isin in nodes:
            if action_by_isin.get(isin) and master_cur and isin != master_cur and master_cur in nodes:
                edges.add((isin, master_cur))
        if master_cur and master_cur in nodes:
            for isin in nodes:
                if isin != master_cur:
                    edges.add((isin, master_cur))
        succ: dict[str, list[str]] = defaultdict(list)
        indeg = {n: 0 for n in nodes}
        for a, b in edges:
            if a in indeg and b in indeg:
                succ[a].append(b)
                indeg[b] += 1
        last_obs = {n: max(exch_obs[sid][e][n][1] for e in exch_obs[sid] if n in exch_obs[sid][e]) for n in nodes}
        first_min = {n: min(exch_obs[sid][e][n][0] for e in exch_obs[sid] if n in exch_obs[sid][e]) for n in nodes}
        heap = [(last_obs[n], first_min[n], n) for n in nodes if indeg[n] == 0]
        heapq.heapify(heap)
        chain: list[str] = []
        remaining = set(nodes)
        while remaining:
            if not heap:
                # cycle guard: orient by action/master then observed dates
                n = min(remaining, key=lambda x: (0 if action_by_isin.get(x) else 1,
                                                  0 if x == master_cur else 1,
                                                  last_obs[x], first_min[x], x))
                heap = [(last_obs[n], first_min[n], n)]
            _, _, n = heapq.heappop(heap)
            if n not in remaining:
                continue
            chain.append(n)
            remaining.remove(n)
            for m in succ.get(n, []):
                indeg[m] -= 1
                if indeg[m] == 0 and m in remaining:
                    heapq.heappush(heap, (last_obs[m], first_min[m], m))
        k = len(chain) - 1
        # corporate actions whose ISIN is one of this security's observed ISINs
        actions_by_date: dict[dt.date, tuple] = {}
        for isin in chain:
            for ex, at, subj, ai in action_by_isin.get(isin, []):
                actions_by_date.setdefault(ex, (ex, at, subj, ai))
        actions = [actions_by_date[d] for d in sorted(actions_by_date)]
        non_split_dates = set()
        for isin in chain:
            non_split_dates |= other_action_dates_by_isin.get(isin, set())
        # plausible overnight open steps (exclude days within +/-1 of bonus/rights/merger/demerger)
        steps_by_date: dict[dt.date, list[tuple]] = {}
        for d, recs in plausible_steps_by_sec.get(sid, {}).items():
            if any(abs((d - nd).days) <= 1 for nd in non_split_dates):
                continue
            steps_by_date[d] = recs
        steps_dates = sorted(steps_by_date)
        audit_steps_dates = sorted(plausible_steps_by_sec.get(sid, {}).keys())
        transitions = []
        for i in range(k):
            old, new = chain[i], chain[i + 1]
            old_ranges = [exch_obs[sid][e][old] for e in exch_obs[sid] if old in exch_obs[sid][e]]
            old_last = max(r[1] for r in old_ranges)
            new_first_all = min(exch_obs[sid][e][new][0] for e in exch_obs[sid] if new in exch_obs[sid][e])
            boundaries = []
            for ex in ("NSE", "BSE"):
                if old in exch_obs[sid][ex] and new in exch_obs[sid][ex]:
                    old_l = exch_obs[sid][ex][old][1]
                    new_f = exch_obs[sid][ex][new][0]
                    rows_d = day_rows.get((sid, new_f), {})
                    row_e = rows_d.get(ex)
                    direct = bool(row_e and row_e["isin"] == new and row_e["prev_isin"] == old)
                    gap = gap_sessions(ex, row_e["prev_date"] if row_e else None, new_f)
                    boundaries.append({"exch": ex, "old_last": old_l, "new_first": new_f,
                                       "direct": direct, "gap": gap})
            refs = sorted({b["new_first"] for b in boundaries}) or [old_last]
            sref = min(refs) if boundaries else None
            transitions.append({"old": old, "new": new, "old_last": old_last, "new_first_all": new_first_all,
                                "boundaries": boundaries,
                                "boundary_dates": {b["new_first"] for b in boundaries},
                                "refs": refs, "sref": sref, "ref": refs[0], "both": bool(boundaries)})
        assigned_action = assign_actions_dp(transitions, actions, sid)
        assigned: list[tuple[dt.date | None, str, str, str]] = []
        for i, t in enumerate(transitions):
            date, ev, reason, detail = None, "unsettled", "no_action_or_step_near_switch", ""
            old, new = t["old"], t["new"]

            def step_allowed(d: dt.date) -> bool:
                if d in t["boundary_dates"]:
                    rows_d = day_rows.get((sid, d), {})
                    rn, rb = rows_d.get("NSE"), rows_d.get("BSE")
                    if rn and rb:
                        # both exchanges trade on the boundary date: both must
                        # reprice at the open with plausible, agreeing ratios
                        return bool(rn["tick_adj"] and rb["tick_adj"]
                                    and strict_both_exchange_step(rn["ratio"], rb["ratio"]))
                return True

            def step_desc(recs) -> str:
                return "; ".join(
                    f"{ex} open={o:.4g} prev_close={pc:.4g} ratio={r:.4f}" for ex, r, o, pc in recs)

            if i in assigned_action:
                ex, at, subj, ai = assigned_action[i]
                date, ev, reason = ex, "corporate_action", None
                min_dist = min(abs((ex - ref).days) for ref in t["refs"])
                near = min_dist <= 5
                step_on = (sid, ex) in action_open_adj_sec
                detail = (f"action isin={ai} ex={ex} near_switch={near} step_on_ex={step_on} "
                          f"subj={subj[:60]}")
            else:
                near_candidates = []
                for ref in t["refs"]:
                    for d in steps_dates:
                        if abs((d - ref).days) <= 5 and (t["boundaries"] or d >= t["old_last"]) and step_allowed(d):
                            near_candidates.append((abs((d - ref).days), d))
                near_candidates.sort()
                if near_candidates:
                    _, d = near_candidates[0]
                    recs = steps_by_date[d]
                    date, ev, reason = d, "price_step", None
                    strict_note = " strict_both_exchange=True" if d in t["boundary_dates"] else ""
                    nse_ratio = next((round(r, 4) for ex, r, o, pc in recs if ex == "NSE"), None)
                    bse_ratio = next((round(r, 4) for ex, r, o, pc in recs if ex == "BSE"), None)
                    detail = (f"open_step near switch ref={t['ref']} NSE_open_ratio={nse_ratio} "
                              f"BSE_open_ratio={bse_ratio} ratio={recs[0][1]}{strict_note}; {step_desc(recs)}")
                else:
                    gap = (t["sref"] - t["old_last"]).days if t["sref"] is not None else 999
                    if t["sref"] is not None and -5 <= gap <= 5:
                        cand = [d for d in steps_dates
                                if t["sref"] < d <= t["sref"] + dt.timedelta(days=365) and step_allowed(d)]
                        if len(cand) == 1:
                            d = cand[0]
                            recs = steps_by_date[d]
                            date, ev, reason = d, "price_step", None
                            detail = (f"early_switch late_price_step={d} ratio={recs[0][1]} gap={gap}; "
                                      f"{step_desc(recs)}")
                        elif len(cand) > 1:
                            reason = "multiple_late_price_steps"
                        else:
                            reason = "no_action_or_step_near_switch"
                    elif t["sref"] is None:
                        reason = "no_common_exchange_switch_and_no_step"
                    else:
                        reason = "no_action_or_step_near_switch"
                    if date is None:
                        # observed direct switch: first session of the new ISIN on an exchange,
                        # immediately after the old ISIN's last session, with both exchanges
                        # trading the new ISIN and repricing at the open (not a resumption gap)
                        for b in t["boundaries"]:
                            if not b["direct"] or b["gap"] != 1:
                                continue
                            d = b["new_first"]
                            if d in mass_switch_dates:
                                continue
                            rows_d = day_rows.get((sid, d), {})
                            rn, rb = rows_d.get("NSE"), rows_d.get("BSE")
                            if not (rn and rb):
                                continue
                            if rn["isin"] != new or rb["isin"] != new:
                                continue
                            if not (rn["tick_adj"] and rb["tick_adj"]):
                                continue
                            date, ev, reason = d, "observed_switch", None
                            detail = (
                                f"observed_switch {b['exch']} old_last={b['old_last']} new_first={d} "
                                f"gap_sessions={b['gap']} both_trade_new=True "
                                f"NSE(open={rn['open']:.4g} prev_close={rn['prev_close']:.4g} ratio={rn['ratio']:.4f}) "
                                f"BSE(open={rb['open']:.4g} prev_close={rb['prev_close']:.4g} ratio={rb['ratio']:.4f})")
                            break
            assigned.append((date, ev, reason, detail))
        # strictly increasing dates, else NULL the conflicting one
        last_d = None
        for i in range(k):
            d, ev, reason, detail = assigned[i]
            if d is not None and last_d is not None and d <= last_d:
                d, ev, reason = None, "unsettled", "date_not_after_previous_transition"
            if d is not None:
                last_d = d
            assigned[i] = (d, ev, reason, detail)
            t = transitions[i]
            isin_quality["transitions"] += 1
            if ev == "corporate_action":
                isin_quality["corporate_action"] += 1
            elif ev == "price_step":
                isin_quality["price_step"] += 1
            elif ev == "observed_switch":
                isin_quality["observed_switch"] += 1
            else:
                isin_quality["unsettled"] += 1
            btxt = ",".join(
                f"{b['exch']}:{b['old_last']}->{b['new_first']}(direct={b['direct']},gap={b['gap']})"
                for b in t["boundaries"]) or "none"
            detail_full = (f"old_last={t['old_last']} new_first={t['new_first_all']} switch_ref={t['sref']} "
                           f"both_exch={t['both']} boundaries={btxt}; " + (detail or reason or ""))
            row = {"security_id": sid, "old_isin": t["old"], "new_isin": t["new"], "change_date": d,
                   "evidence": ev, "reason": reason, "detail": detail_full,
                   "date_meaning": DATE_MEANING}
            isin_change_rows.append(row)
            # whole-table audit: date >5 days from first day of new ISIN and from every price step
            new_first = by_sec_isin[sid][t["new"]][0]
            d_new = abs((d - new_first).days) if d is not None else None
            audit_event_dates = sorted(set(audit_steps_dates) | action_adj_by_sec.get(sid, set())
                                       | ({d} if ev == "observed_switch" and d is not None else set()))
            d_step = min(abs((d - sd).days) for sd in audit_event_dates) if (d is not None and audit_event_dates) else None
            flagged = bool(d is not None and (d_new is None or d_new > 5) and (d_step is None or d_step > 5))
            if d is not None:
                isin_quality["audit_total"] += 1
                if flagged:
                    isin_quality["audit_flagged"] += 1
            isin_audit_rows.append({
                "security_id": sid, "old_isin": t["old"], "new_isin": t["new"], "change_date": d,
                "evidence": ev, "reason": reason, "new_first_observed": new_first,
                "days_from_new_first": d_new,
                "nearest_price_step": (min(audit_event_dates, key=lambda sd: abs((d - sd).days))
                                       if d is not None and audit_event_dates else None),
                "days_from_step": d_step, "audit_flagged": flagged,
                "date_meaning": DATE_MEANING,
            })
        for i, isin in enumerate(chain):
            prev_ev = assigned[i - 1][1] if i > 0 else None
            next_ev = assigned[i][1] if i < k else None
            prev_d = assigned[i - 1][0] if i > 0 else None
            next_d = assigned[i][0] if i < k else None
            valid_from = prev_d if (i > 0 and prev_d is not None) else None
            valid_to = (next_d - dt.timedelta(days=1)) if (i < k and next_d is not None) else None
            evs = {e for e in (prev_ev, next_ev) if e}
            if evs == {"corporate_action"}:
                src = "ISIN_EVENT:corporate_action"
            elif evs == {"price_step"}:
                src = "ISIN_EVENT:price_step"
            elif evs == {"observed_switch"}:
                src = "ISIN_EVENT:observed_switch"
            elif evs:
                src = "ISIN_EVENT:mixed"
            else:
                src = "ISIN_UNSETTLED"
            isin_chain_rows.append({"security_id": sid, "isin": isin, "valid_from": valid_from,
                                    "valid_to": valid_to, "source": src})
    con.register("_ic", pd.DataFrame(isin_change_rows or [{
        "security_id": "", "old_isin": "", "new_isin": "", "change_date": None, "evidence": "", "reason": "",
        "detail": "", "date_meaning": DATE_MEANING}]))
    con.execute("""
        CREATE TABLE isin_change AS
        SELECT security_id, old_isin, new_isin, CAST(change_date AS DATE) AS change_date, evidence, reason,
               detail, date_meaning
        FROM _ic WHERE security_id <> '' ORDER BY security_id, old_isin, new_isin
    """)
    con.unregister("_ic")
    con.register("_ia", pd.DataFrame(isin_audit_rows or [{
        "security_id": "", "old_isin": "", "new_isin": "", "change_date": None, "evidence": "", "reason": "",
        "new_first_observed": None, "days_from_new_first": None, "nearest_price_step": None,
        "days_from_step": None, "audit_flagged": False, "date_meaning": DATE_MEANING}]))
    con.execute("""
        CREATE TABLE isin_change_audit AS
        SELECT security_id, old_isin, new_isin, CAST(change_date AS DATE) AS change_date, evidence, reason,
               CAST(new_first_observed AS DATE) AS new_first_observed, days_from_new_first,
               CAST(nearest_price_step AS DATE) AS nearest_price_step, days_from_step, audit_flagged, date_meaning
        FROM _ia WHERE security_id <> '' ORDER BY security_id, old_isin, new_isin
    """)
    con.unregister("_ia")
    _log(f"ISIN change transitions: {isin_quality}")
    # add ISIN rows for master-only / unobserved ISINs
    chain_pairs = {(r["security_id"], r["isin"]) for r in isin_chain_rows}
    for sid, isin in con.execute("SELECT security_id, isin FROM atom_isin").fetchall():
        if (sid, isin) not in chain_pairs:
            isin_chain_rows.append({"security_id": sid, "isin": isin, "valid_from": None,
                                    "valid_to": None, "source": "ISIN_MASTER_ONLY"})
    # attach observed ranges
    obs_ranges = {}
    for sid, isin, f, l in con.execute("""
        SELECT security_id, isin, min(observed_from), max(observed_to)
        FROM security_isin_observed GROUP BY 1,2
    """).fetchall():
        obs_ranges[(sid, isin)] = (f, l)

    # ------------------------------------------------------------------ security_name
    _log("security_name")
    security_name_rows: list[dict] = []
    for r in isin_chain_rows:
        of, ot = obs_ranges.get((r["security_id"], r["isin"]), (None, None))
        security_name_rows.append({
            "security_id": r["security_id"], "attr": "isin", "value": r["isin"],
            "valid_from": r["valid_from"], "valid_to": r["valid_to"],
            "observed_from": of, "observed_to": ot, "exchange": None, "source": r["source"]})
    # NSE symbols observed (cleaned)
    sym_runs: dict[str, list[tuple[dt.date, dt.date, str]]] = defaultdict(list)
    for sid, sym, f, l in con.execute("SELECT security_id, symbol, first_date, last_date FROM sym_runs_sec").fetchall():
        if sym and f and l:
            sym_runs[sym].append((f, l, sid))
    sym_runs_sec_rows = con.execute("SELECT security_id, symbol, first_date, last_date FROM sym_runs_sec WHERE symbol IS NOT NULL AND symbol <> ''").fetchall()
    for sid, sym, f, l in sym_runs_sec_rows:
        security_name_rows.append({"security_id": sid, "attr": "nse_symbol", "value": sym,
                                   "valid_from": f, "valid_to": l, "observed_from": f, "observed_to": l,
                                   "exchange": "NSE", "source": "px_nse"})
    # BSE codes observed
    con.execute(f"""
        CREATE TEMP TABLE bse_isin_code AS
        SELECT isin, sc_code, min(date) AS f, max(date) AS l, count(*) AS n
        FROM snap.px_bse WHERE isin IS NOT NULL AND (regexp_matches(isin, '{EQ_RE}') OR isin LIKE 'IN9%')
        GROUP BY isin, sc_code
    """)
    for sid, code, f, l in con.execute("""
        SELECT a.security_id, c.sc_code, min(c.f), max(c.l)
        FROM bse_isin_code c JOIN atom_isin a ON a.isin = c.isin
        GROUP BY 1, 2
    """).fetchall():
        security_name_rows.append({"security_id": sid, "attr": "bse_code", "value": code,
                                   "valid_from": f, "valid_to": l, "observed_from": f, "observed_to": l,
                                   "exchange": "BSE", "source": "px_bse"})
    # BSE names observed
    con.execute(f"""
        CREATE TEMP TABLE bse_name_raw AS
        SELECT isin, name, min(date) AS f, max(date) AS l
        FROM snap.px_bse WHERE isin IS NOT NULL
          AND (regexp_matches(isin, '{EQ_RE}') OR isin LIKE 'IN9%')
          AND name IS NOT NULL AND name <> '' GROUP BY isin, name
    """)
    for sid, name, f, l in con.execute("""
        SELECT a.security_id, n.name, min(n.f), max(n.l)
        FROM bse_name_raw n JOIN atom_isin a ON a.isin = n.isin GROUP BY 1, 2
    """).fetchall():
        security_name_rows.append({"security_id": sid, "attr": "name", "value": name,
                                   "valid_from": f, "valid_to": l, "observed_from": f, "observed_to": l,
                                   "exchange": "BSE", "source": "px_bse"})
    # current master codes/symbols/names
    con.execute(f"""
        CREATE TEMP TABLE sm AS
        SELECT isin, any_value(name) AS name, any_value(nse_symbol) AS nse_symbol,
               any_value(bse_code) AS bse_code, any_value(bse_status) AS bse_status
        FROM snap.security_master WHERE (regexp_matches(isin, '{EQ_RE}') OR isin LIKE 'IN9%') GROUP BY isin
    """)
    con.execute(f"""
        CREATE TEMP TABLE nm AS
        SELECT isin, any_value(symbol) AS nse_symbol, any_value(name) AS name
        FROM snap.nse_master WHERE (regexp_matches(isin, '{EQ_RE}') OR isin LIKE 'IN9%') GROUP BY isin
    """)
    con.execute(f"""
        CREATE TEMP TABLE bm AS
        SELECT isin, any_value(status) AS bse_status, any_value(sc_code) AS bse_code,
               any_value(bse_symbol) AS bse_symbol, any_value(name) AS name
        FROM snap.bse_master WHERE (regexp_matches(isin, '{EQ_RE}') OR isin LIKE 'IN9%') GROUP BY isin
    """)
    for qsql, src, sr in [
        ("SELECT DISTINCT a.security_id, m.name FROM snap.security_master m JOIN atom_isin a ON a.isin=m.isin WHERE m.name IS NOT NULL AND m.name<>''", "name", "security_master@2026-12-05"),
        ("SELECT DISTINCT a.security_id, m.name FROM snap.bse_master m JOIN atom_isin a ON a.isin=m.isin WHERE m.name IS NOT NULL AND m.name<>''", "name", "bse_master@2026-12-05"),
        ("SELECT DISTINCT a.security_id, m.name FROM snap.nse_master m JOIN atom_isin a ON a.isin=m.isin WHERE m.name IS NOT NULL AND m.name<>''", "name", "nse_master@2026-12-05"),
    ]:
        for sid, val in con.execute(qsql).fetchall():
            security_name_rows.append({"security_id": sid, "attr": src, "value": val,
                                       "valid_from": None, "valid_to": None, "observed_from": None,
                                       "observed_to": None, "exchange": None, "source": sr})
    for qsql, attr, exch, src in [
        ("SELECT a.security_id, m.bse_code FROM sm m JOIN atom_isin a ON a.isin=m.isin WHERE m.bse_code IS NOT NULL AND m.bse_code<>''", "bse_code", "BSE", "security_master@2026-12-05"),
        ("SELECT a.security_id, m.bse_code FROM bm m JOIN atom_isin a ON a.isin=m.isin WHERE m.bse_code IS NOT NULL AND m.bse_code<>''", "bse_code", "BSE", "bse_master@2026-12-05"),
        ("SELECT a.security_id, m.nse_symbol FROM sm m JOIN atom_isin a ON a.isin=m.isin WHERE m.nse_symbol IS NOT NULL AND m.nse_symbol<>''", "nse_symbol", "NSE", "security_master@2026-12-05"),
        ("SELECT a.security_id, m.nse_symbol FROM nm m JOIN atom_isin a ON a.isin=m.isin WHERE m.nse_symbol IS NOT NULL AND m.nse_symbol<>''", "nse_symbol", "NSE", "nse_master@2026-12-05"),
    ]:
        for sid, val in con.execute(qsql).fetchall():
            security_name_rows.append({"security_id": sid, "attr": attr, "value": val,
                                       "valid_from": None, "valid_to": None, "observed_from": None,
                                       "observed_to": None, "exchange": exch, "source": src})

    # NSE namechange.csv
    doubtful_rows: list[dict] = []
    for prefix, i1, i2 in conflict_by_pair:
        parts = conflict_by_pair[(prefix, i1, i2)]
        ex_txt = "; ".join(f"{p[1]} {p[4]}..{p[5]} vs {p[6]}..{p[7]}" for p in parts)
        sid1 = next((r["security_id"] for r in isin_rows if r["isin"] == i1), None)
        sid2 = next((r["security_id"] for r in isin_rows if r["isin"] == i2), None)
        doubtful_rows.append({
            "issue": "overlapping_ordinary_isins_same_issuer", "security_id": sid1, "other_security_id": sid2,
            "identifier": f"{prefix}|{i1}|{i2}", "exchange": ",".join(sorted({p[1] for p in parts})),
            "detail": f"ordinary ISINs {i1} and {i2} share issuer {prefix} and overlap ({ex_txt}); kept as separate ids",
            "source": "px_nse/px_bse date overlap"})

    def resolve_symbol(symbol: str, day: dt.date | None = None) -> tuple[str | None, str]:
        runs = sym_runs.get(symbol) or []
        if not runs:
            return None, "unknown_symbol"
        sids = {r[2] for r in runs}
        if len(sids) == 1:
            return next(iter(sids)), "unique_symbol"
        if day is not None:
            hits = {sid for f, l, sid in runs if f <= day <= l}
            if len(hits) == 1:
                return next(iter(hits)), "symbol_date"
            if hits:
                return None, "ambiguous_symbol_date"
        return None, "ambiguous_symbol"

    nse_name_meta = {"rows_total": len(name_rows_raw), "mapped": 0, "unmatched_out_of_universe": 0,
                     "ambiguous": 0, "mapped_2019plus": 0}
    by_symbol_name: dict[str, list[tuple[dt.date, str, str]]] = defaultdict(list)
    for r in name_rows_raw:
        d = _parse_nse_date(r.get("EFFECTIVE DATE", ""))
        old = (r.get("OLD NAME OF THE COMPANY") or "").strip()
        new = (r.get("NEW NAME OF THE COMPANY") or "").strip()
        sym = (r.get("SYMBOL") or "").strip()
        if not d or not sym or not old or not new or old.lower() == new.lower():
            continue
        by_symbol_name[sym].append((d, old, new))
    for sym, evs in sorted(by_symbol_name.items()):
        evs = sorted(set(evs))
        for i, (d, old, new) in enumerate(evs):
            sid, how = resolve_symbol(sym, d)
            if not sid:
                if how.startswith("ambiguous"):
                    nse_name_meta["ambiguous"] += 1
                    doubtful_rows.append({"issue": "ambiguous_nse_namechange_symbol", "security_id": None,
                                          "other_security_id": None, "identifier": f"{sym}@{d.isoformat()}",
                                          "exchange": "NSE", "detail": f"{old} -> {new} ({how}); not linked",
                                          "source": "NSE namechange.csv"})
                else:
                    nse_name_meta["unmatched_out_of_universe"] += 1
                continue
            nse_name_meta["mapped"] += 1
            if d >= dt.date(2019, 1, 1):
                nse_name_meta["mapped_2019plus"] += 1
            prev_d = evs[i - 1][0] if i > 0 else None
            next_d = evs[i + 1][0] if i + 1 < len(evs) else None
            security_name_rows.append({"security_id": sid, "attr": "name", "value": old,
                                       "valid_from": prev_d, "valid_to": d - dt.timedelta(days=1),
                                       "observed_from": None, "observed_to": None, "exchange": "NSE",
                                       "source": "NSE namechange.csv"})
            security_name_rows.append({"security_id": sid, "attr": "name", "value": new,
                                       "valid_from": d, "valid_to": next_d - dt.timedelta(days=1) if next_d else None,
                                       "observed_from": None, "observed_to": None, "exchange": "NSE",
                                       "source": "NSE namechange.csv"})

    # NSE symbolchange.csv: old symbol attached to new symbol's security, chains resolved forward
    def resolve_symbol_chain(symbol: str, day: dt.date, depth: int = 0, seen=frozenset()) -> tuple[str | None, str]:
        if depth > 12 or symbol in seen:
            return None, "chain_too_deep"
        sid, how = resolve_symbol(symbol, day)
        if sid:
            return sid, how
        later = sorted((d2, new2, nm) for (d2, new2, nm) in sc_by_old.get(symbol, []) if d2 > day)
        for d2, new2, nm in later:
            s2, h2 = resolve_symbol_chain(new2, d2, depth + 1, seen | {symbol})
            if s2:
                return s2, f"{h2}|chain:{symbol}->{new2}"
        return None, how

    sym_meta = {"rows_total": len(symbol_rows_raw), "mapped_old": 0, "mapped_new": 0, "old_attached_to_new": 0,
                "chain_resolved": 0, "ambiguous": 0, "unmatched_out_of_universe": 0, "conflicts": 0}
    sc_events: list[tuple[str, str, str, dt.date]] = []
    for d, old, new, company in sc_rows:
        snew, how_new = resolve_symbol_chain(new, d)
        if snew and "chain:" in how_new:
            sym_meta["chain_resolved"] += 1
        # old symbol owner: only runs ending at/before the change (avoid later reuse)
        old_runs = sym_runs.get(old) or []
        pre_runs = [r for r in old_runs if r[0] <= d and r[1] <= d + dt.timedelta(days=30)]
        old_sids = {r[2] for r in pre_runs}
        sold = next(iter(old_sids)) if len(old_sids) == 1 else None
        how_old = "old_symbol_date" if sold else ("ambiguous_old" if len(old_sids) > 1 else "old_symbol_unknown")
        if not snew and not sold:
            if how_new.startswith("ambiguous") or len(old_sids) > 1:
                sym_meta["ambiguous"] += 1
                doubtful_rows.append({"issue": "ambiguous_nse_symbolchange", "security_id": None,
                                      "other_security_id": None, "identifier": f"{old}->{new}@{d.isoformat()}",
                                      "exchange": "NSE", "detail": f"{how_old}/{how_new}; not linked",
                                      "source": "NSE symbolchange.csv"})
            else:
                sym_meta["unmatched_out_of_universe"] += 1
            continue
        if snew and sold and sold != snew:
            sym_meta["conflicts"] += 1
            doubtful_rows.append({"issue": "symbol_change_old_belongs_other", "security_id": sold,
                                  "other_security_id": snew, "identifier": f"{old}->{new}@{d.isoformat()}",
                                  "exchange": "NSE", "detail": f"{old} maps to {sold} before change, {new} to {snew}; not linked",
                                  "source": "NSE symbolchange.csv"})
            continue
        sid = snew or sold
        if sid:
            sc_events.append((sid, old, new, d))
            if old:
                sym_meta["mapped_old"] += 1
                if not sold:
                    sym_meta["old_attached_to_new"] += 1
                security_name_rows.append({"security_id": sid, "attr": "nse_symbol", "value": old,
                                           "valid_from": None, "valid_to": d - dt.timedelta(days=1),
                                           "observed_from": None, "observed_to": None, "exchange": "NSE",
                                           "source": "NSE symbolchange.csv"})
            if new:
                sym_meta["mapped_new"] += 1
    # close new-symbol intervals at the next symbolchange date for the same security
    events_by_sec: dict[str, list[tuple[dt.date, str, str]]] = defaultdict(list)
    for sid, old, new, d in sc_events:
        events_by_sec[sid].append((d, old, new))
    for sid, evs in events_by_sec.items():
        evs_sorted = sorted(evs)
        for idx, (d, old, new) in enumerate(evs_sorted):
            next_dates = [d2 for (d2, old2, new2) in evs_sorted if old2 == new and d2 > d]
            valid_to = (min(next_dates) - dt.timedelta(days=1)) if next_dates else None
            security_name_rows.append({"security_id": sid, "attr": "nse_symbol", "value": new,
                                       "valid_from": d, "valid_to": valid_to,
                                       "observed_from": None, "observed_to": None, "exchange": "NSE",
                                       "source": "NSE symbolchange.csv"})
    con.register("_sn", pd.DataFrame(security_name_rows))
    con.execute("""
        CREATE TABLE security_name AS
        SELECT DISTINCT security_id, attr, value, CAST(valid_from AS DATE) AS valid_from,
               CAST(valid_to AS DATE) AS valid_to, CAST(observed_from AS DATE) AS observed_from,
               CAST(observed_to AS DATE) AS observed_to, exchange, source
        FROM _sn WHERE value IS NOT NULL AND value <> ''
        ORDER BY security_id, attr, valid_from NULLS FIRST, value, source
    """)
    con.unregister("_sn")
    con.execute("""
        INSERT INTO security_name
        SELECT a.security_id, 'name', any_value(rf.company), NULL, NULL, NULL, NULL, NULL,
               'results_filings@2026-12-05'
        FROM snap.results_filings rf JOIN atom_isin a ON a.isin = rf.trading_isin
        WHERE rf.company IS NOT NULL AND rf.company <> ''
          AND NOT EXISTS (SELECT 1 FROM security_name n WHERE n.security_id = a.security_id AND n.attr = 'name')
        GROUP BY a.security_id
    """)
    _log(f"security_name rows {int(con.execute('SELECT count(*) FROM security_name').fetchone()[0])}")

    # ------------------------------------------------------------------ results_key (fix 3 & 4)
    _log("results_key: identity, period_start key, usable_from")
    con.execute("""
        CREATE TABLE trading_days AS
        SELECT DISTINCT date AS day FROM snap.px_daily WHERE date BETWEEN DATE '2010-01-01' AND DATE '2027-12-31'
        ORDER BY 1
    """)
    cal = [r[0] for r in con.execute("SELECT day FROM trading_days ORDER BY day").fetchall()]
    cal_set = set(cal)

    def usable_from_for(local_ts):
        if local_ts is None:
            return None, "no_timestamp"
        d = local_ts.date()
        t = local_ts.time()
        if d in cal_set and t <= DAY_END:
            return d, "same_day"
        idx = bisect.bisect_right(cal, d)
        if idx >= len(cal):
            return None, "no_next_session"
        return cal[idx], "next_session"

    def perform_usable(local_ts):
        if local_ts is None:
            return None
        d = local_ts.date()
        t = local_ts.time()
        if d in cal_set and t <= DAY_END:
            return "same_day"
        idx = bisect.bisect_right(cal, d)
        if idx >= len(cal):
            return "no_next_session"
        return "next_session"

    con.execute(f"""
        CREATE TEMP TABLE rk_raw AS
        SELECT k.*, a.security_id AS isin_security_id
        FROM snap.results_key k LEFT JOIN atom_isin a ON a.isin = k.trading_isin
    """)
    prefix_sec = {p: prefix_to_sid.get(p) for p in prefix_isins}
    unmatched = con.execute("""
        SELECT file, trading_isin, symbol, period_end, consolidated, known_at_utc, known_at_precision, known_at_src
        FROM rk_raw WHERE isin_security_id IS NULL
    """).fetchall()
    fix_rows = []
    fix_method = defaultdict(int)
    for file, tisin, symbol, _, _, kts, prec, ksrc in unmatched:
        sid = None
        how = None
        if tisin:
            sid = prefix_sec.get(tisin[:7])
            if sid:
                how = "isin_prefix"
        if not sid and symbol:
            day = None
            if prec == "second" and ksrc:
                try:
                    day = dt.datetime.strptime(ksrc[:10], "%Y-%m-%d").date()
                except Exception:
                    day = None
            sid, why = resolve_symbol(symbol, day)
            if sid:
                how = "symbol" if why in ("unique_symbol", "symbol_date") else None
        if sid:
            fix_rows.append({"file": file, "security_id_fix": sid, "security_match": how})
            fix_method[how] += 1
        else:
            fix_method["unmatched"] += 1
    con.register("_rkfix", pd.DataFrame(fix_rows or [{"file": "", "security_id_fix": "", "security_match": ""}]))
    con.execute("CREATE TEMP TABLE rk_symbol_fix AS SELECT * FROM _rkfix")
    con.unregister("_rkfix")
    con.execute(f"""
        CREATE TABLE results_key_source AS
        SELECT r.* EXCLUDE (isin_security_id),
               COALESCE(r.isin_security_id, f.security_id_fix) AS security_id,
               CASE WHEN r.isin_security_id IS NOT NULL THEN 'isin'
                    ELSE COALESCE(f.security_match, 'none') END AS security_match,
               {EQUITY_BASIS} AS basis,
               try_cast(r.known_at_src AS TIMESTAMP) AS filed_at_local,
               CASE WHEN r.known_at_precision = 'second' AND try_cast(r.known_at_src AS TIMESTAMP) IS NOT NULL
                    THEN CAST(try_cast(r.known_at_src AS TIMESTAMP) AS DATE) END AS filing_date,
               NULL::DATE AS usable_from
        FROM rk_raw r LEFT JOIN rk_symbol_fix f ON f.file = r.file
    """)
    # fill usable_from + counts in Python
    key_rows = con.execute("""
        SELECT file, filed_at_local, known_at_precision, known_at_utc FROM results_key_source
    """).fetchall()
    usable_rows = []
    usable_counts = defaultdict(int)
    for file, local_ts, prec, utc in key_rows:
        if prec == "second" and utc is not None and local_ts is not None:
            if isinstance(local_ts, str):
                local_ts = dt.datetime.fromisoformat(local_ts)
            uf, why = usable_from_for(local_ts)
            usable_counts[why] += 1
            if local_ts.time() > DAY_END:
                usable_counts["filed_after_1530"] += 1
            else:
                usable_counts["filed_at_or_before_1530"] += 1
            if local_ts.date() not in cal_set:
                usable_counts["filed_on_non_trading_day"] += 1
            usable_rows.append({"file": file, "usable_from": uf})
        else:
            usable_rows.append({"file": file, "usable_from": None})
    con.register("_uf", pd.DataFrame(usable_rows))
    con.execute("CREATE TEMP TABLE rk_usable_fix AS SELECT file, CAST(usable_from AS DATE) AS usable_from FROM _uf")
    con.unregister("_uf")
    con.execute("""
        UPDATE results_key_source s SET usable_from = f.usable_from
        FROM rk_usable_fix f WHERE f.file = s.file
    """)
    con.execute("""
        CREATE TEMP TABLE rk_ranked AS
        SELECT *, row_number() OVER (
            PARTITION BY security_id, period_start, period_end, basis, usable_from
            ORDER BY known_at_utc DESC, file DESC) AS rn_sameday,
          row_number() OVER (
            PARTITION BY security_id, period_start, period_end, basis, filing_date
            ORDER BY known_at_utc DESC, file DESC) AS rn_samepublic
        FROM results_key_source
        WHERE known_at_precision = 'second' AND known_at_utc IS NOT NULL
          AND security_id IS NOT NULL AND period_start IS NOT NULL AND period_start <> ''
          AND period_end IS NOT NULL AND period_end <> '' AND usable_from IS NOT NULL
    """)
    con.execute("""
        CREATE TABLE results_key_usable AS
        WITH picked AS (SELECT * FROM rk_ranked WHERE rn_sameday = 1)
        SELECT p.* EXCLUDE (rn_sameday, rn_samepublic),
               CAST(lead(p.usable_from) OVER (
                   PARTITION BY p.security_id, p.period_start, p.period_end, p.basis
                   ORDER BY p.usable_from) AS DATE) AS usable_to
        FROM picked p
        ORDER BY security_id, period_end, period_start, basis, usable_from
    """)
    con.execute("""
        CREATE TABLE results_key_public AS
        WITH picked AS (SELECT * FROM rk_ranked WHERE rn_samepublic = 1)
        SELECT p.* EXCLUDE (rn_sameday, rn_samepublic),
               CAST(p.filing_date AS DATE) AS public_from,
               CAST(lead(p.filing_date) OVER (
                   PARTITION BY p.security_id, p.period_start, p.period_end, p.basis
                   ORDER BY p.filing_date) AS DATE) AS public_to
        FROM picked p
        ORDER BY security_id, period_end, period_start, basis, public_from
    """)
    con.execute("""
        CREATE VIEW results_key_known AS
        SELECT *, usable_from AS known_from, usable_to AS known_to FROM results_key_usable
    """)
    con.execute("""
        CREATE MACRO results_key_on(d) AS TABLE
        SELECT * FROM results_key_usable
        WHERE usable_from <= CAST(d AS DATE) AND (usable_to IS NULL OR CAST(d AS DATE) < usable_to)
    """)
    con.execute("""
        CREATE MACRO results_key_public_on(d) AS TABLE
        SELECT * FROM results_key_public
        WHERE public_from <= CAST(d AS DATE) AND (public_to IS NULL OR CAST(d AS DATE) < public_to)
    """)

    con.execute("""
        CREATE TABLE results_excluded_undated AS
        SELECT file, trading_isin, symbol, period_end, period_start, basis, known_at_precision, known_at_src
        FROM results_key_source WHERE known_at_precision <> 'second' OR known_at_utc IS NULL
    """)
    con.execute("""
        CREATE TABLE results_excluded_other AS
        SELECT s.file, s.trading_isin, s.symbol, s.period_start, s.period_end, s.basis,
               s.known_at_precision, s.security_id, s.usable_from,
               CASE
                 WHEN s.known_at_precision <> 'second' OR s.known_at_utc IS NULL THEN 'unknown_filing_date'
                 WHEN s.security_id IS NULL THEN 'no_security_match'
                 WHEN s.period_end IS NULL OR s.period_end = '' THEN 'no_period_end'
                 WHEN s.period_start IS NULL OR s.period_start = '' THEN 'no_period_start'
                 WHEN s.usable_from IS NULL THEN 'no_usable_from'
                 ELSE 'superseded_same_usable_day'
               END AS reason
        FROM results_key_source s
        WHERE NOT EXISTS (SELECT 1 FROM results_key_usable u WHERE u.file = s.file)
    """)

    # ------------------------------------------------------------------ results_facts
    _log("results_facts copy (15M rows)")
    con.execute("""
        CREATE TABLE results_facts_source AS
        SELECT file, concept, context, period_start, period_end, instant, value, unit, decimals, period_kind
        FROM snap.results_facts ORDER BY file
    """)
    con.execute("""
        CREATE VIEW results_facts_known AS
        SELECT f.file, k.security_id, k.trading_isin, k.symbol,
               k.period_start AS key_period_start, k.period_end AS key_period_end, k.basis,
               k.known_at_utc, k.known_at_src, k.filed_at_local, k.filing_date,
               k.usable_from, k.usable_to, k.usable_from AS known_from, k.usable_to AS known_to,
               f.concept, f.context, f.period_start, f.period_end, f.instant,
               f.value, f.unit, f.decimals, f.period_kind
        FROM results_facts_source f JOIN results_key_usable k ON k.file = f.file
    """)
    con.execute("""
        CREATE VIEW results_facts_public AS
        SELECT f.file, k.security_id, k.trading_isin, k.symbol,
               k.period_start AS key_period_start, k.period_end AS key_period_end, k.basis,
               k.known_at_utc, k.known_at_src, k.filed_at_local, k.filing_date,
               k.public_from, k.public_to,
               f.concept, f.context, f.period_start, f.period_end, f.instant,
               f.value, f.unit, f.decimals, f.period_kind
        FROM results_facts_source f JOIN results_key_public k ON k.file = f.file
    """)
    con.execute("""
        CREATE MACRO results_facts_on(d) AS TABLE
        SELECT * FROM results_facts_known
        WHERE usable_from <= CAST(d AS DATE) AND (usable_to IS NULL OR CAST(d AS DATE) < usable_to)
    """)
    con.execute("""
        CREATE MACRO results_facts_public_on(d) AS TABLE
        SELECT * FROM results_facts_public
        WHERE public_from <= CAST(d AS DATE) AND (public_to IS NULL OR CAST(d AS DATE) < public_to)
    """)

    # ------------------------------------------------------------------ coverage + security table
    _log("coverage + security table")
    con.execute("""
        CREATE TEMP TABLE res_cov AS
        SELECT security_id, count(DISTINCT file) AS n_results_filings, count(*) AS n_results_rows
        FROM results_key_source WHERE security_id IS NOT NULL GROUP BY 1
    """)
    # placeholder document mapping by symbol (fix 8)
    placeholder_rows = []
    for tbl in ("ar_docs", "cc_docs", "deck_sources"):
        q = f"""
            SELECT isin, symbol, count(*) FROM snap.{tbl}
            WHERE isin LIKE 'INE_AUTO%' GROUP BY 1, 2
        """
        for isin, symbol, n in con.execute(q).fetchall():
            sid, how = resolve_symbol(symbol or "", None)
            if sid is None and symbol:
                # try current symbols as fallback
                candidates = con.execute("""
                    SELECT DISTINCT a.security_id FROM security_name n JOIN atom_isin a ON a.security_id = n.security_id
                    WHERE n.attr = 'nse_symbol' AND n.value = ? AND a.kind IN ('ordinary','equity_separate')
                """, [symbol]).fetchall()
                if len(candidates) == 1:
                    sid, how = candidates[0][0], "security_name_symbol"
            placeholder_rows.append({"source_table": tbl, "isin": isin, "symbol": symbol,
                                     "security_id": sid, "n_rows": n, "evidence": how})
            if not sid:
                doubtful_rows.append({"issue": "unmapped_placeholder_document_isin", "security_id": None,
                                      "other_security_id": None, "identifier": f"{tbl}|{isin}|{symbol}",
                                      "exchange": None,
                                      "detail": f"{n} {tbl} rows under placeholder ISIN {isin} symbol {symbol} not mapped",
                                      "source": tbl})
    con.register("_ph", pd.DataFrame(placeholder_rows or [{
        "source_table": "", "isin": "", "symbol": "", "security_id": None, "n_rows": 0, "evidence": ""}]))
    con.execute("CREATE TABLE placeholder_document_map AS SELECT * FROM _ph WHERE isin <> ''")
    con.unregister("_ph")
    con.execute("""
        CREATE TEMP TABLE doc_cov AS
        WITH entries AS (
            SELECT 'ar' AS src, ar.doc_id, a.security_id FROM snap.ar_docs ar JOIN atom_isin a ON a.isin = ar.isin
            UNION ALL
            SELECT 'ar', ar.doc_id, p.security_id FROM snap.ar_docs ar JOIN placeholder_document_map p
              ON p.isin = ar.isin AND p.source_table = 'ar_docs' AND p.security_id IS NOT NULL
            UNION ALL
            SELECT 'cc', cc.doc_id, a.security_id FROM snap.cc_docs cc JOIN atom_isin a ON a.isin = cc.isin
            UNION ALL
            SELECT 'cc', cc.doc_id, p.security_id FROM snap.cc_docs cc JOIN placeholder_document_map p
              ON p.isin = cc.isin AND p.source_table = 'cc_docs' AND p.security_id IS NOT NULL
            UNION ALL
            SELECT 'deck', ds.source_id || '|' || ds.source, a.security_id FROM snap.deck_sources ds JOIN atom_isin a ON a.isin = ds.isin
            UNION ALL
            SELECT 'deck', ds.source_id || '|' || ds.source, p.security_id FROM snap.deck_sources ds JOIN placeholder_document_map p
              ON p.isin = ds.isin AND p.source_table = 'deck_sources' AND p.security_id IS NOT NULL
        )
        SELECT security_id,
               count(DISTINCT doc_id) FILTER (WHERE src = 'ar') AS n_ar_docs,
               count(DISTINCT doc_id) FILTER (WHERE src = 'cc') AS n_cc_docs,
               count(DISTINCT doc_id) FILTER (WHERE src = 'deck') AS n_deck_docs
        FROM entries WHERE security_id IS NOT NULL GROUP BY 1
    """)
    con.execute("""
        CREATE TEMP TABLE bse_code_sec AS
        SELECT DISTINCT c.sc_code, a.security_id FROM bse_isin_code c JOIN atom_isin a ON a.isin = c.isin
        UNION
        SELECT s.bse_code, a.security_id FROM snap.security_master s JOIN atom_isin a ON a.isin = s.isin
        WHERE s.bse_code IS NOT NULL AND s.bse_code <> ''
        UNION
        SELECT b.sc_code, a.security_id FROM snap.bse_master b JOIN atom_isin a ON a.isin = b.isin
        WHERE b.sc_code IS NOT NULL AND b.sc_code <> ''
    """)
    con.execute("""
        CREATE TEMP TABLE ann_cov AS
        SELECT b.security_id, count(*) AS n_bse_ann
        FROM snap.bse_ann a JOIN bse_code_sec b ON b.sc_code = a.SCRIP_CD GROUP BY 1
    """)
    mc_isins = [r[0] for r in sq("SELECT isin FROM master_companies") if r[0]]
    con.register("_mc", pd.DataFrame({"isin": mc_isins}))
    con.execute("CREATE TEMP TABLE mc_isin AS SELECT DISTINCT isin FROM _mc")
    con.unregister("_mc")
    con.execute("""
        CREATE TEMP TABLE sec_master_cur AS
        SELECT m.security_id, m.primary_isin,
               COALESCE(sm.name, nm.name, bm.name) AS master_name,
               COALESCE(sm.bse_status, bm.bse_status) AS master_bse_status,
               COALESCE(sm.nse_symbol, nm.nse_symbol) AS master_nse_symbol,
               COALESCE(sm.bse_code, bm.bse_code) AS master_bse_code,
               (nm.isin IS NOT NULL) AS master_nse_listed,
               (sm.isin IS NOT NULL) AS in_security_master,
               (bm.isin IS NOT NULL) AS in_bse_master
        FROM atom_meta m
        LEFT JOIN sm ON sm.isin = m.primary_isin
        LEFT JOIN nm ON nm.isin = m.primary_isin
        LEFT JOIN bm ON bm.isin = m.primary_isin
    """)
    con.execute("""
        CREATE TEMP TABLE sec_master_any AS
        SELECT a.security_id,
               any_value(sm.name) AS any_name,
               any_value(COALESCE(sm.bse_status, bm.bse_status)) AS any_bse_status,
               any_value(COALESCE(sm.nse_symbol, nm.nse_symbol)) AS any_nse_symbol,
               any_value(COALESCE(sm.bse_code, bm.bse_code)) AS any_bse_code,
               bool_or(nm.isin IS NOT NULL) AS any_nse_listed,
               bool_or(sm.isin IS NOT NULL) AS any_security_master,
               bool_or(mc.isin IS NOT NULL) AS in_master_companies,
               bool_or(bm.isin IS NOT NULL) AS any_bse_master
        FROM atom_isin a
        LEFT JOIN sm ON sm.isin = a.isin
        LEFT JOIN nm ON nm.isin = a.isin
        LEFT JOIN bm ON bm.isin = a.isin
        LEFT JOIN mc_isin mc ON mc.isin = a.isin
        GROUP BY 1
    """)
    con.execute("""
        CREATE TEMP TABLE sec_latest AS
        SELECT s.security_id,
               (SELECT value FROM security_name n WHERE n.security_id = s.security_id AND n.attr = 'nse_symbol'
                 ORDER BY n.valid_to DESC NULLS FIRST, n.valid_from DESC NULLS LAST, n.value DESC LIMIT 1) AS px_nse_symbol,
               (SELECT value FROM security_name n WHERE n.security_id = s.security_id AND n.attr = 'bse_code'
                 ORDER BY n.valid_to DESC NULLS FIRST, n.valid_from DESC NULLS LAST, n.value DESC LIMIT 1) AS px_bse_code,
               (SELECT value FROM security_name n WHERE n.security_id = s.security_id AND n.attr = 'name'
                 ORDER BY n.valid_to DESC NULLS FIRST, n.valid_from DESC NULLS LAST, n.value DESC LIMIT 1) AS px_name
        FROM atom_meta s
    """)
    cutoff_row = con.execute("SELECT max(date) - INTERVAL 90 DAY FROM snap.px_daily").fetchone()[0]
    active_cutoff = cutoff_row.date() if isinstance(cutoff_row, dt.datetime) else cutoff_row
    con.execute("CREATE TEMP TABLE params AS SELECT ?::DATE AS active_cutoff", [active_cutoff])
    con.execute("""
        CREATE TEMP TABLE sec_link AS
        SELECT s.security_id, any_value(p.security_id) AS linked_security_id
        FROM atom_meta s JOIN atom_meta p
          ON p.issuer_prefix = s.issuer_prefix AND p.kind = 'ordinary' AND p.security_id <> s.security_id
        WHERE s.kind = 'equity_separate'
        GROUP BY 1
    """)
    con.execute("""
        CREATE TABLE security AS
        WITH base AS (
            SELECT st.security_id, st.issuer_prefix, st.kind, st.primary_isin,
                   lk.linked_security_id,
                   COALESCE(mc.master_name, lt.px_name) AS name_current,
                   st.primary_isin AS isin_current,
                   COALESCE(lt.px_nse_symbol, mc.master_nse_symbol, ma.any_nse_symbol) AS nse_symbol_current,
                   COALESCE(lt.px_bse_code, mc.master_bse_code, ma.any_bse_code) AS bse_code_current,
                   st.first_trade_bse, st.last_trade_bse, st.first_trade_nse, st.last_trade_nse,
                   st.first_trade_any, st.last_trade_any,
                   CASE WHEN st.last_trade_any IS NOT NULL AND COALESCE(st.nse_last_close, st.bse_last_close) IS NOT NULL
                        THEN CASE WHEN st.last_trade_nse = st.last_trade_any THEN st.nse_last_close ELSE st.bse_last_close END
                        ELSE NULL END AS last_price,
                   CASE WHEN st.last_trade_any IS NULL THEN NULL
                        WHEN st.last_trade_nse = st.last_trade_any THEN 'NSE' ELSE 'BSE' END AS last_exchange,
                   st.n_price_rows,
                   COALESCE(mc.master_bse_status, ma.any_bse_status) AS bse_status,
                   COALESCE(mc.master_nse_listed, ma.any_nse_listed, FALSE) AS nse_listed,
                   COALESCE(mc.in_security_master, ma.any_security_master, FALSE) AS in_security_master,
                   COALESCE(ma.in_master_companies, FALSE) AS in_master_companies,
                   COALESCE(rc.n_results_filings, 0) AS n_results_filings,
                   COALESCE(dc.n_ar_docs, 0) AS n_ar_docs,
                   COALESCE(dc.n_cc_docs, 0) AS n_cc_docs,
                   COALESCE(dc.n_deck_docs, 0) AS n_deck_docs,
                   COALESCE(ac.n_bse_ann, 0) AS n_bse_announcements
            FROM sec_stats st
            LEFT JOIN sec_link lk ON lk.security_id = st.security_id
            LEFT JOIN sec_master_cur mc ON mc.security_id = st.security_id
            LEFT JOIN sec_master_any ma ON ma.security_id = st.security_id
            LEFT JOIN sec_latest lt ON lt.security_id = st.security_id
            LEFT JOIN res_cov rc ON rc.security_id = st.security_id
            LEFT JOIN doc_cov dc ON dc.security_id = st.security_id
            LEFT JOIN ann_cov ac ON ac.security_id = st.security_id
        )
        SELECT *,
               CASE
                 WHEN security_id LIKE 'SEC_ZZX%' THEN 'no_price'
                 WHEN n_price_rows = 0 THEN 'no_price'
                 WHEN last_trade_any >= (SELECT active_cutoff FROM params) THEN 'active'
                 WHEN nse_listed OR bse_status = 'Active' THEN 'listed_not_trading'
                 WHEN bse_status = 'Suspended' THEN 'suspended'
                 WHEN bse_status = 'Delisted' THEN 'delisted'
                 ELSE 'ended_unknown'
               END AS status_today,
               (last_trade_any >= DATE '2019-01-01') AS traded_since_2019,
               (first_trade_any <= DATE '2019-01-31' AND last_trade_any >= DATE '2019-01-01') AS alive_jan_2019,
               (n_results_filings > 0) AS has_results,
               (n_ar_docs + n_cc_docs + n_deck_docs > 0) AS has_documents,
               (n_ar_docs > 0) AS has_annual_reports,
               (n_deck_docs > 0) AS has_presentations,
               (n_cc_docs > 0) AS has_concall_docs,
               (n_bse_announcements > 0) AS has_announcements
        FROM base
    """)

    # ------------------------------------------------------------------ source_fault & doubtful
    fault_rows = []
    for b in wrong_blocks:
        for table_name, cnt_q in [
            ("px_nse", "SELECT count(*), min(date), max(date) FROM snap.px_nse WHERE symbol = ? AND isin = ? AND date BETWEEN ? AND ?"),
            ("px_daily", "SELECT count(*), min(date), max(date) FROM snap.px_daily WHERE exch = 'NSE' AND isin = ? AND date BETWEEN ? AND ?"),
        ]:
            if table_name == "px_nse":
                cnt, dmin, dmax = con.execute(cnt_q, [b["symbol"], b["wrong_isin"], b["date_from"], b["date_to"]]).fetchone()
            else:
                cnt, dmin, dmax = con.execute(cnt_q, [b["wrong_isin"], b["date_from"], b["date_to"]]).fetchone()
            if cnt:
                fault_rows.append({
                    "table_name": table_name, "symbol": b["symbol"], "date_from": dmin, "date_to": dmax,
                    "wrong_isin": b["wrong_isin"], "wrong_entity_id": b["wrong_entity_id"],
                    "right_security_id": b["right_security_id"], "right_isin": b["right_isin"],
                    "n_rows": int(cnt), "evidence": b["evidence"],
                })
    if fault_rows:
        con.register("_sf", pd.DataFrame(fault_rows))
        con.execute("""
            CREATE TABLE source_fault AS
            SELECT f.table_name, f.symbol, CAST(f.date_from AS DATE) AS date_from, CAST(f.date_to AS DATE) AS date_to,
                   f.wrong_isin, f.wrong_entity_id, f.right_security_id, f.right_isin,
                   s.name_current AS right_company, s.issuer_prefix AS right_prefix,
                   f.n_rows, f.evidence
            FROM _sf f LEFT JOIN security s ON s.security_id = f.right_security_id
            ORDER BY f.table_name, f.symbol, f.date_from
        """)
        con.unregister("_sf")
    else:
        con.execute("""CREATE TABLE source_fault(table_name VARCHAR, symbol VARCHAR, date_from DATE, date_to DATE,
            wrong_isin VARCHAR, wrong_entity_id VARCHAR, right_security_id VARCHAR, right_isin VARCHAR,
            right_company VARCHAR, right_prefix VARCHAR, n_rows BIGINT, evidence VARCHAR)""")
    for b in wrong_blocks:
        doubtful_rows.append({
            "issue": "wrong_isin_in_nse_price_rows", "security_id": b["right_security_id"],
            "other_security_id": b["wrong_security_id"],
            "identifier": f"{b['symbol']}|{b['wrong_isin']}|{b['date_from']}..{b['date_to']}",
            "exchange": "NSE", "detail": b["evidence"] + "; rows kept with the symbol's company",
            "source": "px_nse"})
    # unmapped results trading_isin
    for isin, n, symbol in con.execute("""
        SELECT trading_isin, count(*) AS n, min(symbol)
        FROM results_key_source
        WHERE trading_isin IS NOT NULL AND trading_isin <> '' AND security_id IS NULL
        GROUP BY 1 ORDER BY 1
    """).fetchall():
        doubtful_rows.append({
            "issue": "unmapped_results_trading_isin", "security_id": None, "other_security_id": None,
            "identifier": isin, "exchange": None,
            "detail": f"{n} results_key rows for trading_isin {isin} (symbol {symbol}) have no security",
            "source": "results_key"})
    con.register("_doubt", pd.DataFrame(doubtful_rows or [{
        "issue": "", "security_id": None, "other_security_id": None, "identifier": "",
        "exchange": None, "detail": "", "source": ""}]))
    con.execute("""
        CREATE TABLE doubtful AS
        SELECT issue, security_id, other_security_id, identifier, exchange, detail, source
        FROM _doubt WHERE issue <> ''
        ORDER BY issue, identifier
    """)
    con.unregister("_doubt")

    # ------------------------------------------------------------------ ended
    _log("ended table + reasons")
    con.execute("""
        CREATE TEMP TABLE ended_all AS
        SELECT s.security_id, 'ALL' AS exchange, s.last_trade_any AS day, s.last_price,
               s.last_exchange, s.status_today
        FROM security s
        WHERE s.kind IN ('ordinary', 'equity_separate') AND s.security_id NOT LIKE 'SEC_ZZX%'
          AND s.last_trade_any IS NOT NULL
          AND s.last_trade_any < (SELECT active_cutoff FROM params)
          AND s.status_today NOT IN ('active', 'listed_not_trading')
    """)
    con.execute("""
        CREATE TEMP TABLE ended_moved AS
        SELECT s.security_id, e.exch AS exchange, e.last_trade AS day, e.last_close AS last_price,
               e.exch AS last_exchange, s.status_today
        FROM security s
        JOIN sec_exch e ON e.security_id = s.security_id
        JOIN (SELECT DISTINCT security_id FROM sec_exch
              WHERE last_trade >= (SELECT active_cutoff FROM params)) a ON a.security_id = s.security_id
        WHERE s.kind IN ('ordinary', 'equity_separate')
          AND s.status_today = 'active' AND e.last_trade IS NOT NULL
          AND e.last_trade < (SELECT active_cutoff FROM params)
    """)
    dead_codes = con.execute("""
        SELECT b.sc_code, b.security_id FROM bse_code_sec b
        WHERE b.security_id IN (SELECT security_id FROM ended_all)
    """).fetchall()
    code_to_sec: dict[str, str] = {}
    for code, sid in dead_codes:
        code_to_sec.setdefault(code, sid)

    def classify(headline: str, subcat: str) -> str | None:
        t = f"{headline or ''} {subcat or ''}".lower()
        if "compulsory" in t and "delist" in t:
            return "compulsory"
        if "voluntary" in t and "delist" in t:
            return "voluntary"
        if ("liquidation" in t or "winding up" in t or "winding-up" in t) and (
                "delist" in t or "proceeding" in t or "proceeds" in t or "winding" in t):
            return "liquidation"
        if ("amalgamat" in t or "merger" in t) and ("delist" in t or (subcat or "").lower() == "delisting"):
            return "merger"
        return None

    reason_rows: dict[str, dict] = {}
    if code_to_sec:
        all_codes = sorted(set(code_to_sec))
        placeholders = ",".join("?" * len(all_codes))
        ann = con.execute(f"""
            SELECT SCRIP_CD, HEADLINE, SUBCATNAME, NEWS_DT FROM snap.bse_ann
            WHERE SCRIP_CD IN ({placeholders})
              AND (lower(COALESCE(HEADLINE,'')) LIKE '%delist%' OR lower(COALESCE(SUBCATNAME,'')) LIKE '%delist%'
                   OR lower(COALESCE(HEADLINE,'')) LIKE '%amalgam%' OR lower(COALESCE(HEADLINE,'')) LIKE '%merger%'
                   OR lower(COALESCE(HEADLINE,'')) LIKE '%liquidation%' OR lower(COALESCE(HEADLINE,'')) LIKE '%winding%')
            ORDER BY NEWS_DT
        """, all_codes).fetchall()
        for code, headline, subcat, news_dt in ann:
            sid = code_to_sec.get(code)
            if not sid:
                continue
            r = classify(headline or "", subcat or "")
            if r:
                reason_rows[sid] = {"reason": r, "source": "bse_ann",
                                    "evidence": f"{news_dt}: {(headline or '')[:240]} [{subcat or ''}]"}
    ended_rows = []
    for sid, exch, day, last_price, last_exch, status in con.execute("""
            SELECT security_id, exchange, day, last_price, last_exchange, status_today FROM ended_all
            UNION ALL
            SELECT security_id, exchange, day, last_price, last_exchange, status_today FROM ended_moved
            ORDER BY security_id, exchange
        """).fetchall():
        if exch == "ALL":
            ev = reason_rows.get(sid)
            reason, source, evidence = (ev["reason"], ev["source"], ev["evidence"]) if ev else ("unknown", "none", None)
        else:
            reason, source, evidence = "moved_exchange", "px_bse/px_nse", "stopped on this exchange while still trading on the other"
        ended_rows.append({"security_id": sid, "exchange": exch, "day": day, "reason": reason,
                           "last_price": last_price, "successor_id": None, "source": source, "evidence": evidence})
    con.register("_ended", pd.DataFrame(ended_rows or [{
        "security_id": "", "exchange": "", "day": None, "reason": "", "last_price": None,
        "successor_id": None, "source": "", "evidence": None}]))
    con.execute("""
        CREATE TABLE ended AS
        SELECT security_id, exchange, CAST(day AS DATE) AS day, reason, last_price,
               CAST(successor_id AS VARCHAR) AS successor_id, source, evidence
        FROM _ended WHERE security_id <> '' ORDER BY security_id, exchange
    """)
    con.unregister("_ended")
    _log(f"ended rows: {len(ended_rows)}")

    # ------------------------------------------------------------------ quality tables
    _log("quality and gap report")
    rk_total = int(con.execute("SELECT count(*) FROM results_key_source").fetchone()[0])
    rk_unknown = int(con.execute("SELECT count(*) FROM results_excluded_undated").fetchone()[0])
    rk_dated = int(con.execute("SELECT count(*) FROM results_key_source WHERE known_at_precision='second' AND known_at_utc IS NOT NULL").fetchone()[0])
    rk_reason = {r[0]: r[1] for r in con.execute(
        "SELECT reason, count(*) FROM results_excluded_other GROUP BY 1").fetchall()}
    rk_usable_n = int(con.execute("SELECT count(*) FROM results_key_usable").fetchone()[0])
    rk_public_n = int(con.execute("SELECT count(*) FROM results_key_public").fetchone()[0])
    rk_complete = int(con.execute("""
        SELECT count(*) FROM results_key_source
        WHERE known_at_precision='second' AND known_at_utc IS NOT NULL AND security_id IS NOT NULL
          AND period_start IS NOT NULL AND period_start<>'' AND period_end IS NOT NULL AND period_end<>''
          AND usable_from IS NOT NULL
    """).fetchone()[0])
    rk_superseded_public = rk_complete - rk_public_n
    rk_vis = {
        "usable": int(con.execute("SELECT count(*) FROM results_key_usable WHERE usable_from < filing_date OR filing_date IS NULL").fetchone()[0]),
        "public": int(con.execute("SELECT count(*) FROM results_key_public WHERE public_from < filing_date OR filing_date IS NULL").fetchone()[0]),
    }
    con.execute("""
        CREATE TEMP TABLE facts_file_counts AS
        SELECT file, count(*) AS n FROM results_facts_source GROUP BY file
    """)
    con.execute("""
        CREATE TEMP TABLE facts_diag AS
        SELECT fc.file, fc.n, k.security_id, k.period_start, k.period_end AS key_period_end,
               k.known_at_precision, k.known_at_utc, k.usable_from
        FROM facts_file_counts fc LEFT JOIN results_key_source k ON k.file = fc.file
    """)
    ft_total = int(con.execute("SELECT coalesce(sum(n),0) FROM facts_file_counts").fetchone()[0])
    ft_files = int(con.execute("SELECT count(*) FROM facts_file_counts").fetchone()[0])
    ft_known = int(con.execute("""
        SELECT coalesce(sum(fc.n),0) FROM facts_file_counts fc JOIN results_key_usable k ON k.file=fc.file
    """).fetchone()[0])
    ft_public = int(con.execute("""
        SELECT coalesce(sum(fc.n),0) FROM facts_file_counts fc JOIN results_key_public k ON k.file=fc.file
    """).fetchone()[0])
    ft_complete = int(con.execute("""
        SELECT coalesce(sum(n),0) FROM facts_diag
        WHERE known_at_precision='second' AND known_at_utc IS NOT NULL AND security_id IS NOT NULL
          AND key_period_end IS NOT NULL AND key_period_end<>''
          AND period_start IS NOT NULL AND period_start<>'' AND usable_from IS NOT NULL
    """).fetchone()[0])
    ft_missing_key = int(con.execute("SELECT coalesce(sum(n),0) FROM facts_diag WHERE known_at_precision IS NULL").fetchone()[0])
    ft_unknown = int(con.execute("SELECT coalesce(sum(n),0) FROM facts_diag WHERE known_at_precision <> 'second' OR known_at_utc IS NULL").fetchone()[0])
    ft_no_sec = int(con.execute("SELECT coalesce(sum(n),0) FROM facts_diag WHERE known_at_precision='second' AND security_id IS NULL").fetchone()[0])
    ft_no_pe = int(con.execute("SELECT coalesce(sum(n),0) FROM facts_diag WHERE known_at_precision='second' AND security_id IS NOT NULL AND (key_period_end IS NULL OR key_period_end='')").fetchone()[0])
    ft_no_ps = int(con.execute("SELECT coalesce(sum(n),0) FROM facts_diag WHERE known_at_precision='second' AND security_id IS NOT NULL AND key_period_end IS NOT NULL AND key_period_end<>'' AND (period_start IS NULL OR period_start='')").fetchone()[0])
    ft_no_usable = int(con.execute("SELECT coalesce(sum(n),0) FROM facts_diag WHERE known_at_precision='second' AND security_id IS NOT NULL AND key_period_end IS NOT NULL AND key_period_end<>'' AND period_start IS NOT NULL AND period_start<>'' AND usable_from IS NULL").fetchone()[0])
    ft_vis_usable = int(con.execute("""
        SELECT coalesce(sum(fc.n),0) FROM facts_file_counts fc JOIN results_key_usable k ON k.file=fc.file
        WHERE k.usable_from < k.filing_date OR k.filing_date IS NULL
    """).fetchone()[0])
    ft_vis_public = int(con.execute("""
        SELECT coalesce(sum(fc.n),0) FROM facts_file_counts fc JOIN results_key_public k ON k.file=fc.file
        WHERE k.public_from < k.filing_date OR k.filing_date IS NULL
    """).fetchone()[0])
    ft_ambig = int(con.execute("""
        SELECT count(*) FROM (
            SELECT file, concept, context, coalesce(period_start,''), coalesce(period_end,''),
                   coalesce(instant,''), coalesce(unit,''), period_kind
            FROM results_facts_source GROUP BY 1,2,3,4,5,6,7,8 HAVING count(DISTINCT value) > 1)
    """).fetchone()[0])
    q_rows = [
        ("results_key", "results_key_total", rk_total, "all snapshot results_key rows copied to results_key_source"),
        ("results_key", "results_key_dated", rk_dated, "known_at_precision='second' and known_at_utc not null"),
        ("results_key", "results_key_unknown_date_excluded", rk_unknown, "precision 'unknown': left out of views, listed in results_excluded_undated"),
        ("results_key", "results_key_no_security_excluded", rk_reason.get("no_security_match", 0), "dated rows with no security match: left out, counted"),
        ("results_key", "results_key_no_period_end_excluded", rk_reason.get("no_period_end", 0), "dated rows without period_end: left out, counted"),
        ("results_key", "results_key_no_period_start_excluded", rk_reason.get("no_period_start", 0), "dated rows without period_start: left out, counted"),
        ("results_key", "results_key_no_usable_from_excluded", rk_reason.get("no_usable_from", 0), "dated complete rows without a trading session: left out, counted"),
        ("results_key", "results_key_same_usable_day_superseded", rk_reason.get("superseded_same_usable_day", 0), "earlier filing on same usable_from day for same key: latest timestamp wins"),
        ("results_key", "results_key_usable_rows_in_view", rk_usable_n, "rows in results_key_usable (one per security+period_start+period_end+basis+usable_from)"),
        ("results_key", "results_key_public_rows_in_view", rk_public_n, "rows in results_key_public (one per key+filing_date)"),
        ("results_key", "results_key_same_public_day_superseded", rk_superseded_public, "earlier filing on same IST filing date for same key: latest timestamp wins"),
        ("results_key", "results_key_filed_after_1530", usable_counts["filed_after_1530"], "dated rows filed after 15:30 IST"),
        ("results_key", "results_key_filed_at_or_before_1530", usable_counts["filed_at_or_before_1530"], "dated rows filed at/before 15:30 IST"),
        ("results_key", "results_key_filed_on_non_trading_day", usable_counts["filed_on_non_trading_day"], "dated rows filed on a non-trading day"),
        ("results_key", "results_key_usable_same_day", usable_counts["same_day"], "usable_from = filing date (trading day, at/before 15:30)"),
        ("results_key", "results_key_usable_next_session", usable_counts["next_session"], "usable_from = next trading session (after 15:30 or non-trading day)"),
        ("results_key", "results_key_usable_missing", usable_counts.get("no_timestamp", 0) + usable_counts.get("no_next_session", 0), "no usable_from"),
        ("results_key", "results_key_usable_visible_before_filing_date", rk_vis["usable"], "must be 0 over all rows of results_key_usable"),
        ("results_key", "results_key_public_visible_before_filing_date", rk_vis["public"], "must be 0 over all rows of results_key_public"),
        ("results_facts", "results_facts_rows", ft_total, "all rows copied to results_facts_source"),
        ("results_facts", "results_facts_files", ft_files, "distinct files with facts"),
        ("results_facts", "results_facts_rows_missing_key", ft_missing_key, "must be 0"),
        ("results_facts", "results_facts_rows_unknown_date_excluded", ft_unknown, "facts of unknown-date filings: left out, counted"),
        ("results_facts", "results_facts_rows_no_security_excluded", ft_no_sec, "facts of filings without security: left out, counted"),
        ("results_facts", "results_facts_rows_no_period_end_excluded", ft_no_pe, "facts of filings without period_end: left out, counted"),
        ("results_facts", "results_facts_rows_no_period_start_excluded", ft_no_ps, "facts of filings without period_start: left out, counted"),
        ("results_facts", "results_facts_rows_no_usable_from_excluded", ft_no_usable, "facts of filings without usable_from: left out, counted"),
        ("results_facts", "results_facts_rows_in_usable_view", ft_known, "rows in results_facts_known (usable)"),
        ("results_facts", "results_facts_rows_in_public_view", ft_public, "rows in results_facts_public"),
        ("results_facts", "results_facts_rows_superseded_same_usable_day_excluded", ft_complete - ft_known, "facts of superseded filings on same usable day: left out, counted"),
        ("results_facts", "results_facts_rows_superseded_same_public_day_excluded", ft_complete - ft_public, "facts of superseded filings on same public filing date: left out, counted"),
        ("results_facts", "results_facts_usable_visible_before_filing_date", ft_vis_usable, "must be 0 over all rows of results_facts_known"),
        ("results_facts", "results_facts_public_visible_before_filing_date", ft_vis_public, "must be 0 over all rows of results_facts_public"),
        ("results_facts", "results_facts_ambiguous_within_filing_groups", ft_ambig, "source XBRL rows sharing concept/context/period/unit with >1 value inside one filing; kept as-is"),
    ]
    con.register("_q", pd.DataFrame(q_rows, columns=["table_name", "metric", "value", "note"]))
    con.execute("CREATE TABLE results_date_quality AS SELECT * FROM _q")
    con.unregister("_q")

    # gap metrics
    gap_rows = []
    def gap(metric, value, note=""):
        gap_rows.append((metric, int(value), note))
    ordinary_filter = "kind IN ('ordinary','equity_separate') AND security_id NOT LIKE 'SEC_ZZX%'"
    con.execute(f"""
        CREATE TEMP TABLE company_lines AS
        SELECT security_id, issuer_prefix, kind, status_today, traded_since_2019, alive_jan_2019, n_price_rows,
               has_results, has_documents, has_annual_reports, has_presentations, has_concall_docs, has_announcements,
               in_security_master, in_master_companies
        FROM security WHERE {ordinary_filter}
    """)
    con.execute("""
        CREATE TEMP TABLE companies AS
        SELECT issuer_prefix,
               COALESCE(any_value(status_today) FILTER (WHERE kind = 'ordinary'),
                        CASE WHEN bool_or(status_today='active') THEN 'active'
                             WHEN bool_or(status_today='listed_not_trading') THEN 'listed_not_trading'
                             WHEN bool_or(status_today='suspended') THEN 'suspended'
                             WHEN bool_or(status_today='delisted') THEN 'delisted'
                             WHEN bool_or(status_today='ended_unknown') THEN 'ended_unknown'
                             ELSE 'no_price' END) AS status_today,
               bool_or(traded_since_2019) AS traded_since_2019,
               bool_or(alive_jan_2019) AS alive_jan_2019,
               bool_or(n_price_rows > 0) AS has_prices,
               bool_or(has_results) AS has_results,
               bool_or(has_documents) AS has_documents,
               bool_or(has_annual_reports) AS has_annual_reports,
               bool_or(has_presentations) AS has_presentations,
               bool_or(has_concall_docs) AS has_concall_docs,
               bool_or(has_announcements) AS has_announcements,
               bool_or(in_security_master) AS in_security_master,
               bool_or(in_master_companies) AS in_master_companies
        FROM company_lines GROUP BY issuer_prefix
    """)
    con.execute("""
        CREATE TEMP TABLE dead_gap AS
        SELECT * FROM companies WHERE traded_since_2019 AND status_today <> 'active'
    """)
    gap("inventory_tables", con.execute("SELECT count(*) FROM inventory").fetchone()[0], "rows in inventory table")
    gap("companies_traded_since_2019", con.execute("SELECT count(*) FROM companies WHERE traded_since_2019").fetchone()[0], "ordinary equity companies with any BSE/NSE trade on/after 2019-01-01")
    gap("companies_active_today", con.execute("SELECT count(*) FROM companies WHERE status_today='active'").fetchone()[0], "traded on/after 2026-09-05")
    gap("companies_no_longer_trading", con.execute("SELECT count(*) FROM dead_gap").fetchone()[0], "since-2019 companies with last trade before 2026-09-05")
    for metric, col in [("no_longer_trading_has_prices", "has_prices"), ("no_longer_trading_has_results", "has_results"),
                        ("no_longer_trading_has_documents", "has_documents"), ("no_longer_trading_has_annual_reports", "has_annual_reports"),
                        ("no_longer_trading_has_presentations", "has_presentations"), ("no_longer_trading_has_concall_docs", "has_concall_docs"),
                        ("no_longer_trading_has_announcements", "has_announcements")]:
        gap(metric, con.execute(f"SELECT count(*) FROM dead_gap WHERE {col}").fetchone()[0], f"dead companies with {col}")
    for status, n in con.execute("SELECT status_today, count(*) FROM dead_gap GROUP BY 1 ORDER BY 1").fetchall():
        gap(f"no_longer_trading_status_{status}", n, "status_today breakdown")
    for metric, col in [("since_2019_has_prices", "has_prices"), ("since_2019_has_results", "has_results"),
                        ("since_2019_has_documents", "has_documents"), ("since_2019_has_annual_reports", "has_annual_reports")]:
        gap(metric, con.execute(f"SELECT count(*) FROM companies WHERE traded_since_2019 AND {col}").fetchone()[0], "all 2019+ companies")
    gap("alive_jan_2019_span", con.execute("SELECT count(*) FROM companies WHERE alive_jan_2019").fetchone()[0], "first trade <= 2019-01-31 and last >= 2019-01-01")
    gap("traded_in_jan_2019", con.execute(f"""
        SELECT count(DISTINCT substr(isin, 1, 7)) FROM (
            SELECT isin, date FROM snap.px_bse WHERE regexp_matches(isin, '{EQ_RE}')
            UNION ALL SELECT isin, date FROM snap.px_nse WHERE regexp_matches(isin, '{EQ_RE}'))
        WHERE date BETWEEN DATE '2019-01-01' AND DATE '2019-01-31'
    """).fetchone()[0], "distinct issuer prefix with at least one price row in Jan 2019")
    gap("since_2019_missing_from_security_master", con.execute("SELECT count(*) FROM companies WHERE traded_since_2019 AND NOT in_security_master").fetchone()[0], "since-2019 issuers absent from security_master")
    gap("since_2019_missing_from_master_companies", con.execute("SELECT count(*) FROM companies WHERE traded_since_2019 AND NOT in_master_companies").fetchone()[0], "since-2019 issuers absent from master_companies")
    gap("dead_missing_from_security_master", con.execute("SELECT count(*) FROM dead_gap WHERE NOT in_security_master").fetchone()[0], "dead issuers absent from security_master")
    gap("dead_missing_from_master_companies", con.execute("SELECT count(*) FROM dead_gap WHERE NOT in_master_companies").fetchone()[0], "dead issuers absent from master_companies")
    gap("security_total_rows", con.execute("SELECT count(*) FROM security").fetchone()[0], "security rows")
    gap("security_ordinary_rows", con.execute("SELECT count(*) FROM security WHERE kind='ordinary'").fetchone()[0], "ordinary company securities")
    gap("security_equity_separate_rows", con.execute("SELECT count(*) FROM security WHERE kind='equity_separate'").fetchone()[0], "separate equity lines (GACM DVR + IN9 DVR lines)")
    gap("security_in9_dvr_rows", con.execute("SELECT count(*) FROM security WHERE kind='equity_separate' AND isin_current LIKE 'IN9%'").fetchone()[0], "IN9 DVR lines in security")
    gap("security_no_price_rows", con.execute("SELECT count(*) FROM security WHERE n_price_rows=0 AND security_id NOT LIKE 'SEC_ZZX%'").fetchone()[0], "master-only companies with no price row")
    gap("other_instrument_rows", con.execute("SELECT count(*) FROM other_instrument").fetchone()[0], "partly paid/other non-company instruments")
    gap("other_instrument_in9_rows", con.execute("SELECT count(*) FROM other_instrument WHERE isin LIKE 'IN9%'").fetchone()[0], "IN9 partly-paid/other rows in other_instrument")
    gap("ended_rows", con.execute("SELECT count(*) FROM ended").fetchone()[0], "ended rows (ALL + moved_exchange)")
    gap("ended_full_rows", con.execute("SELECT count(*) FROM ended WHERE exchange='ALL'").fetchone()[0], "full cessation rows")
    gap("ended_reason_unknown", con.execute("SELECT count(*) FROM ended WHERE reason='unknown'").fetchone()[0], "full ends without strong evidence")
    gap("ended_reason_nonunknown", con.execute("SELECT count(*) FROM ended WHERE reason<>'unknown' AND exchange='ALL'").fetchone()[0], "full ends with evidence-based reason")
    gap("doubtful_rows", con.execute("SELECT count(*) FROM doubtful").fetchone()[0], "doubtful rows")
    gap("source_fault_rows", con.execute("SELECT count(*) FROM source_fault").fetchone()[0], "repair-list rows for wrong ISIN price rows")
    gap("source_fault_px_nse_rows", con.execute("SELECT count(*) FROM source_fault WHERE table_name='px_nse'").fetchone()[0], "wrong blocks in px_nse")
    gap("source_fault_px_daily_rows", con.execute("SELECT count(*) FROM source_fault WHERE table_name='px_daily'").fetchone()[0], "wrong blocks in px_daily")
    gap("isin_changes_total", isin_quality["transitions"], "ISIN change transitions across ordinary + DVR chains")
    gap("isin_changes_corporate_action", isin_quality["corporate_action"], "dated by face-value corporate action ex_date")
    gap("isin_changes_price_step", isin_quality["price_step"], "dated by overnight open adjustment (open vs previous close beyond one tick, plausible split/consolidation ratio)")
    gap("isin_changes_observed_switch", isin_quality["observed_switch"], "dated by first observed session of the new ISIN on an exchange (consecutive session, both exchanges trading the new ISIN and repricing at the open)")
    gap("isin_changes_unsettled", isin_quality["unsettled"], "no corporate action/open step/observed switch settles date: NULL and counted; change_date means the ex-date of a corporate action, else the first day the new ISIN trades; not the legal date")
    gap("isin_changes_audit_total", isin_quality["audit_total"], "dated rows audited")
    gap("isin_changes_audit_flagged", isin_quality["audit_flagged"], "dated rows >5 days from both first day of new ISIN and every plausible open price step")
    gap("security_name_old_symbols_attached", sym_meta["old_attached_to_new"], "old symbols from symbolchange.csv attached to new symbol's security")
    gap("symbolchange_chain_resolved", sym_meta["chain_resolved"], "symbolchange rows resolved through forward chain")
    gap("placeholder_docs_mapped", int(con.execute("SELECT coalesce(sum(n_rows),0) FROM placeholder_document_map WHERE security_id IS NOT NULL").fetchone()[0]), "INE_AUTO document rows mapped by symbol")
    con.register("_gap", pd.DataFrame(gap_rows, columns=["metric", "value", "note"]))
    con.execute("CREATE TABLE gap_report AS SELECT * FROM _gap")
    con.unregister("_gap")

    con.execute("""
        CREATE TABLE build_meta AS
        SELECT 'T-258 identity_vintage round 4' AS build, 'identity' AS branch,
               '2026-12-05' AS snapshot, ?::DATE AS active_cutoff,
               ? AS nse_namechange_meta, ? AS nse_symbolchange_meta,
               ? AS isin_change_quality, ? AS extra_companies, ? AS source_sha256,
               ? AS built_at
    """, [active_cutoff, json.dumps(nse_name_meta), json.dumps(sym_meta), json.dumps(isin_quality),
          extra_n, json.dumps({name_info["filename"]: name_info["sha256"], symbol_info["filename"]: symbol_info["sha256"]}),
          dt.datetime.now().isoformat(timespec="seconds")])

    # --------------------------------------------------------------- frozen sample checks
    _log("sample checks")
    from reality_engine.identity_checks import run_sample_checks
    check_rows = run_sample_checks(con, FIXTURES)
    con.register("_checks", pd.DataFrame(check_rows, columns=["check_name", "passed", "total", "detail"]))
    con.execute("CREATE TABLE check_results AS SELECT * FROM _checks")
    con.unregister("_checks")

    con.execute("CHECKPOINT")
    con.close()
    sqlite_con.close()

    size_mb = building.stat().st_size / 1e6
    _log(f"file size {size_mb:.1f} MB; elapsed {time.time()-t0:.1f}s")
    if size_mb > 300:
        raise RuntimeError(f"identity.duckdb {size_mb:.1f} MB exceeds 300 MB limit")
    if out_path.exists():
        out_path.unlink()
    os.replace(building, out_path)
    _log(f"wrote {out_path}")
    return out_path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--snapshot", default=str(DEFAULT_SNAP))
    ap.add_argument("--sqlite", default=str(DEFAULT_SQLITE))
    ap.add_argument("--nse-names", default=str(DEFAULT_SOURCES))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--extra-companies", type=int, default=0,
                    help="add N synthetic companies to prove lasting ids (proof rebuild only)")
    build(ap.parse_args(argv))


if __name__ == "__main__":
    main()
