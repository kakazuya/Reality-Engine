"""Security master from the exchanges' own files (2026-10-19, Shivam: survivorship-safe universe).

Why: master_companies missed 3,923 of the 8,736 equity ISINs that have BSE prices (delisted, SME, BSE-only), and NSE's
price file (sec_bhavdata_full) has no ISIN, so 615 NSE symbols trading in 2026 had no ISIN. Any backtest joined through
master_companies silently dropped dead companies (survivorship bias) and broke on symbol changes.

Inputs:
  - raw_market/nse_cm/*.zip, raw_market/nse_cm_isin/*.zip (daily NSE bhavcopies with ISIN)
  - equity_intelligence.db tables: mkt_nse_eq_daily (2011-06-22..2021-10-29 NSE ISINs), mkt_bse_eq_daily (BSE UDiFF
    ISINs + scrip codes, 2024-07-01..), plus existing symbol_isin_history / security_master (so archiving old raw zips
    to Drive never truncates historical runs)
  - raw_market/masters/ (BSE scrip master Active/Delisted/Suspended for Equity + SME + MT; NSE EQUITY_L / SME_EQUITY_L)
  - optional --seed-snapshot <truth.duckdb> to restore pre-cutoff NSE runs and names after a truncated build
Outputs (equity_intelligence.db, new tables; master_companies is not touched):
  symbol_isin_history (exchange, symbol, isin, first_date, last_date, n_days): one row per (symbol, ISIN) run, so a
      symbol that changed ISIN (face-value change / split) or an ISIN that changed symbol is resolvable by date
  security_master (isin, issuer, name, nse_symbol, bse_code, bse_symbol, bse_status, segment, nse_listing_date,
      first_trade, last_trade, last_seen_nse, last_seen_bse, in_master_companies, source)
Equity ISINs only (INE + 4 + '01' + 3); ETFs, bonds, G-secs, warrants are left out.

SSD write protocol (docs/SSD_WRITE_PROTOCOL.md): rows are sorted by primary key before a single-batch executemany
load, indexes and ANALYZE run after inserts, and --backup writes only these two small tables into a Protocol-A file
instead of copying the 57 GB store.

    python -m reality_engine.scripts.build_security_master
"""
from __future__ import annotations

import argparse
import csv
import glob
import io
import json
import re
import sqlite3
import zipfile
from datetime import date, datetime
from pathlib import Path

from reality_engine.config import raw_dir

ROOT = Path(__file__).resolve().parents[2]
RAW = raw_dir("raw_market")
DB = ROOT / "reality_engine/data/equity_intelligence.db"
EQ = re.compile(r"INE[0-9A-Z]{4}01[0-9A-Z]{3}")

DDL_STATEMENTS = (
    "DROP TABLE IF EXISTS symbol_isin_history",
    "CREATE TABLE symbol_isin_history (exchange TEXT, symbol TEXT, isin TEXT, first_date TEXT, last_date TEXT, "
    "n_days INTEGER, PRIMARY KEY (exchange, symbol, isin, first_date))",
    "DROP TABLE IF EXISTS security_master",
    "CREATE TABLE security_master (isin TEXT PRIMARY KEY, issuer TEXT, name TEXT, nse_symbol TEXT, bse_code TEXT, "
    "bse_symbol TEXT, bse_status TEXT, segment TEXT, nse_listing_date TEXT, first_trade TEXT, last_trade TEXT, "
    "last_seen_nse TEXT, last_seen_bse TEXT, in_master_companies INTEGER, source TEXT)",
)

INDEX_STATEMENTS = (
    "CREATE INDEX idx_sih_isin ON symbol_isin_history(isin)",
    "CREATE INDEX idx_sih_symbol ON symbol_isin_history(exchange, symbol, first_date)",
)


def _table_exists(db: sqlite3.Connection, name: str) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def nse_rows(raw: Path = RAW):
    """(date, symbol, series, isin, name) from every NSE bhavcopy zip on disk that has an ISIN column."""
    for d in ("nse_cm", "nse_cm_isin"):
        for f in sorted(glob.glob(str(raw / d / "*.zip"))):
            try:
                with zipfile.ZipFile(f) as z:
                    txt = z.read(z.namelist()[0]).decode("latin1")
            except Exception:
                continue
            rd = csv.DictReader(io.StringIO(txt))
            for r in rd:
                r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
                if "TckrSymb" in r:     # UDiFF
                    yield r["TradDt"], r["TckrSymb"], r.get("SctySrs"), r.get("ISIN"), r.get("FinInstrmNm")
                elif "ISIN" in r:       # old format
                    try:
                        dd = datetime.strptime(r["TIMESTAMP"], "%d-%b-%Y").date().isoformat()
                    except ValueError:
                        continue
                    yield dd, r["SYMBOL"], r.get("SERIES"), r.get("ISIN"), None


def union_run(a: tuple[str, str, int], b: tuple[str, str, int]) -> tuple[str, str, int]:
    """One run from two stored aggregates ``(first, last, n_days)`` of the same (exchange, symbol, isin).

    Disjoint windows add up (exact). A window inside the other adds nothing (the larger count). A partial overlap has no
    per-day record, so the earlier run's days before the later one starts are prorated by calendar days (an estimate).
    """
    first, last = min(a[0], b[0]), max(a[1], b[1])
    na, nb = int(a[2]), int(b[2])
    if a[1] < b[0] or b[1] < a[0]:
        return first, last, na + nb
    if (a[0] <= b[0] and b[1] <= a[1]) or (b[0] <= a[0] and a[1] <= b[1]):
        return first, last, max(na, nb)
    early, late = (a, b) if a[0] < b[0] else (b, a)
    span = (date.fromisoformat(early[1]) - date.fromisoformat(early[0])).days + 1
    before = (date.fromisoformat(late[0]) - date.fromisoformat(early[0])).days
    return first, last, max(na, nb, int(late[2]) + round(int(early[2]) * before / span))


def merge_runs(
    prior_runs: dict[tuple[str, str, str], tuple[str, str, int]],
    obs_dates: dict[tuple[str, str, str], set[str]],
    spans: dict[tuple[str, str, str], list[tuple[str, str]]] | None = None,
) -> dict[tuple[str, str, str], tuple[str, str, int]]:
    """Combine preserved ``(exchange, symbol, isin)`` runs with exact date observations without double-counting.

    ``spans`` lists the windows a prior count was actually made over, when it joins separate runs: a day observed in a
    gap between them is still new.
    """
    spans = spans or {}
    merged: dict[tuple[str, str, str], tuple[str, str, int]] = {}
    for key in set(prior_runs) | set(obs_dates):
        ds = obs_dates.get(key)
        pr = prior_runs.get(key)
        if pr is None:
            if ds:
                merged[key] = (min(ds), max(ds), len(ds))
        elif not ds:
            merged[key] = pr
        else:
            pfd, pld, pnd = pr
            counted = spans.get(key) or [(pfd, pld)]
            extra = sum(1 for d in ds if not any(a <= d <= b for a, b in counted))
            merged[key] = (min(pfd, min(ds)), max(pld, max(ds)), max(int(pnd) + extra, len(ds)))
    return merged


def _load_prior_from_sqlite(
    db: sqlite3.Connection,
) -> tuple[dict[tuple[str, str, str], tuple[str, str, int]], dict[str, str], dict[str, tuple[str, str]]]:
    prior: dict[tuple[str, str, str], tuple[str, str, int]] = {}
    names: dict[str, str] = {}
    nse_last: dict[str, tuple[str, str]] = {}
    if _table_exists(db, "symbol_isin_history"):
        for ex, sym, isin, fd, ld, nd in db.execute(
            "SELECT exchange, symbol, isin, first_date, last_date, n_days FROM symbol_isin_history"
        ):
            if ex and sym and isin and fd and ld and EQ.fullmatch(isin):
                prior[(ex, sym, isin)] = (fd, ld, int(nd or 0))
    if _table_exists(db, "security_master"):
        for isin, nm, nse_sym, last_nse in db.execute(
            "SELECT isin, name, nse_symbol, last_seen_nse FROM security_master"
        ):
            if not (isin and EQ.fullmatch(isin)):
                continue
            if nm and nm.strip():
                names.setdefault(isin, nm.strip())
            if last_nse and nse_sym and last_nse > nse_last.get(isin, ("", ""))[0]:
                nse_last[isin] = (last_nse, nse_sym)
    return prior, names, nse_last


def _load_prior_from_snapshot(
    snap_path: Path,
) -> tuple[dict[tuple[str, str, str], tuple[str, str, int]], dict[str, str], dict[str, tuple[str, str]]]:
    import duckdb  # noqa: PLC0415

    prior: dict[tuple[str, str, str], tuple[str, str, int]] = {}
    names: dict[str, str] = {}
    nse_last: dict[str, tuple[str, str]] = {}
    con = duckdb.connect(str(snap_path), read_only=True)
    try:
        for ex, sym, isin, fd, ld, nd in con.execute(
            "SELECT exchange, symbol, isin, CAST(first_date AS VARCHAR), CAST(last_date AS VARCHAR), n_days "
            "FROM symbol_isin_history"
        ).fetchall():
            if ex and sym and isin and fd and ld and EQ.fullmatch(isin):
                prior[(ex, sym, isin)] = (fd, ld, int(nd or 0))
        for isin, nm, nse_sym, last_nse in con.execute(
            "SELECT isin, name, nse_symbol, CAST(last_seen_nse AS VARCHAR) FROM security_master"
        ).fetchall():
            if not (isin and EQ.fullmatch(isin)):
                continue
            if nm and str(nm).strip():
                names.setdefault(isin, str(nm).strip())
            if last_nse and nse_sym and str(last_nse) > nse_last.get(isin, ("", ""))[0]:
                nse_last[isin] = (str(last_nse), str(nse_sym))
    finally:
        con.close()
    return prior, names, nse_last


def backup_tables(db: sqlite3.Connection, backup_path: Path) -> dict[str, int]:
    """Write existing symbol_isin_history and security_master to a standalone Protocol-A SQLite backup."""
    if backup_path.exists():
        raise FileExistsError(f"backup target already exists: {backup_path}")
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    sih = (
        sorted(db.execute(
            "SELECT exchange, symbol, isin, first_date, last_date, n_days FROM symbol_isin_history"
        ).fetchall())
        if _table_exists(db, "symbol_isin_history")
        else []
    )
    sm = (
        sorted(db.execute(
            "SELECT isin, issuer, name, nse_symbol, bse_code, bse_symbol, bse_status, segment, "
            "nse_listing_date, first_trade, last_trade, last_seen_nse, last_seen_bse, in_master_companies, source "
            "FROM security_master"
        ).fetchall())
        if _table_exists(db, "security_master")
        else []
    )
    bcon = sqlite3.connect(backup_path)
    try:
        bcon.execute("PRAGMA journal_mode=OFF")
        bcon.execute("PRAGMA synchronous=OFF")
        bcon.execute("PRAGMA cache_size=-200000")
        for stmt in DDL_STATEMENTS:
            bcon.execute(stmt)
        if sih:
            bcon.executemany("INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)", sih)
        if sm:
            bcon.executemany("INSERT INTO security_master VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", sm)
        for stmt in INDEX_STATEMENTS:
            bcon.execute(stmt)
        bcon.execute("ANALYZE")
        bcon.commit()
        bcon.execute("PRAGMA journal_mode=DELETE")
        qc = bcon.execute("PRAGMA quick_check").fetchone()[0]
        if qc != "ok":
            raise RuntimeError(f"backup quick_check failed: {qc}")
    finally:
        bcon.close()
    return {"symbol_isin_history": len(sih), "security_master": len(sm)}


def _write_bytes() -> int | None:
    try:
        import psutil  # noqa: PLC0415

        return int(psutil.Process().io_counters().write_bytes)
    except Exception:
        return None


def build(
    db_path: Path = DB,
    raw: Path = RAW,
    seed_snapshot: Path | None = None,
    backup_path: Path | None = None,
    run_quick_check: bool = False,
) -> dict:
    w0 = _write_bytes()
    db = sqlite3.connect(db_path, timeout=600)
    try:
        backed_up = backup_tables(db, backup_path) if backup_path else None

        prior_runs, prior_names, prior_nse_last = _load_prior_from_sqlite(db)
        seed_runs: dict[tuple[str, str, str], tuple[str, str, int]] = {}
        if seed_snapshot is not None:
            seed_runs, seed_names, seed_nse_last = _load_prior_from_snapshot(seed_snapshot)
            for isin, nm in seed_names.items():
                prior_names.setdefault(isin, nm)
            for isin, val in seed_nse_last.items():
                if val[0] > prior_nse_last.get(isin, ("", ""))[0]:
                    prior_nse_last[isin] = val

        names: dict[str, str] = {}
        nse_last: dict[str, tuple[str, str]] = {}
        obs_dates: dict[tuple[str, str, str], set[str]] = {}

        if _table_exists(db, "mkt_nse_eq_daily"):
            for d, sym, isin in db.execute(
                "SELECT date, symbol, isin FROM mkt_nse_eq_daily WHERE isin LIKE 'INE%'"
            ):
                if not isin or not EQ.fullmatch(isin):
                    continue
                obs_dates.setdefault(("NSE", sym, isin), set()).add(d)
                if d > nse_last.get(isin, ("", ""))[0]:
                    nse_last[isin] = (d, sym)

        for d, sym, _series, isin, name in nse_rows(raw):
            if not isin or not EQ.fullmatch(isin):
                continue
            obs_dates.setdefault(("NSE", sym, isin), set()).add(d)
            if name:
                names.setdefault(isin, name)
            if d > nse_last.get(isin, ("", ""))[0]:
                nse_last[isin] = (d, sym)

        bse_last: dict[str, tuple[str, str | None, str | None]] = {}
        if _table_exists(db, "mkt_bse_eq_daily"):
            for d, code, isin, sym, name in db.execute(
                "SELECT date, sc_code, isin, symbol, name FROM mkt_bse_eq_daily WHERE isin LIKE 'INE%'"
            ):
                if not EQ.fullmatch(isin or ""):
                    continue
                obs_dates.setdefault(("BSE", str(code), isin), set()).add(d)
                if name and name.strip():
                    names.setdefault(isin, name.strip())
                if d > bse_last.get(isin, ("", None, None))[0]:
                    bse_last[isin] = (d, str(code), sym)

        # Merge seed runs with live prior without dropping live-only runs or double-counting covered zips.
        spans: dict[tuple[str, str, str], list[tuple[str, str]]] = {}
        for k, sr in seed_runs.items():
            pr = prior_runs.get(k)
            if pr is None:
                prior_runs[k] = sr
                continue
            ds = obs_dates.get(k, set())
            if sum(1 for d in ds if pr[0] <= d <= pr[1]) >= int(pr[2]):
                prior_runs[k] = sr      # every live day is observed again: merge_runs adds those outside the seed
            else:
                prior_runs[k] = union_run(pr, sr)
                spans[k] = [pr[:2], sr[:2]]

        hist = merge_runs(prior_runs, obs_dates, spans)

        # Preserve historical NSE last-seen / names for ISINs no longer in on-disk bhavcopies
        for isin, val in prior_nse_last.items():
            if val[0] > nse_last.get(isin, ("", ""))[0]:
                nse_last[isin] = val
        for isin, nm in prior_names.items():
            names.setdefault(isin, nm)
        for (ex, sym, isin), (_fd, ld, _nd) in hist.items():
            if ex == "NSE" and ld > nse_last.get(isin, ("", ""))[0]:
                nse_last[isin] = (ld, sym)

        first_any: dict[str, str] = {}
        last_any: dict[str, str] = {}
        for (_ex, _sym, isin), (fd, ld, _nd) in hist.items():
            first_any[isin] = min(first_any.get(isin, fd), fd)
            last_any[isin] = max(last_any.get(isin, ld), ld)

        # exchange masters: status, segment, listing date, names
        bse_status: dict[str, str | None] = {}
        seg: dict[str, str] = {}
        listing: dict[str, str | None] = {}
        nse_sym_master: dict[str, str | None] = {}
        for f in sorted(glob.glob(str(raw / "masters/bse_scrips_*.json"))):
            with open(f, encoding="utf-8") as fh:
                j = json.load(fh)
            j = j if isinstance(j, list) else j.get("Table", [])
            for r in j:
                i = (r.get("ISIN_NUMBER") or "").strip()
                if EQ.fullmatch(i):
                    bse_status.setdefault(i, r.get("Status"))
                    seg.setdefault(i, "SME" if (r.get("Segment") or "").upper().startswith("SM") or "_SME_" in f else "main")
                    nm = (r.get("Issuer_Name") or r.get("Scrip_Name") or "").strip()
                    if nm:
                        names.setdefault(i, nm)
                    sc = str(r.get("SCRIP_CD") or "").strip() or None
                    sid = (r.get("scrip_id") or "").strip() or None
                    bse_last.setdefault(i, ("", sc, sid))
        for fn, sg in (("nse_EQUITY_L.csv", "main"), ("nse_SME_EQUITY_L.csv", "SME")):
            p = raw / "masters" / fn
            if not p.exists():
                continue
            with open(p, encoding="utf-8", errors="replace") as fh:
                for r in csv.DictReader(fh):
                    r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
                    i = r.get("ISIN NUMBER") or r.get("ISIN_NUMBER") or ""
                    if EQ.fullmatch(i):
                        seg[i] = sg if i not in seg or sg == "SME" else seg[i]
                        listing[i] = r.get("DATE OF LISTING") or r.get("LISTING_DATE")
                        nse_sym_master[i] = r.get("SYMBOL")
                        nm = (r.get("NAME OF COMPANY") or r.get("NAME_OF_COMPANY") or "").strip()
                        if nm:
                            names.setdefault(i, nm)

        known = (
            {r[0] for r in db.execute("SELECT isin FROM master_companies")}
            if _table_exists(db, "master_companies")
            else set()
        )
        allisin = set(first_any) | set(bse_status) | set(nse_sym_master)

        # Sort by primary keys before insertion (SSD write protocol)
        sih_rows = sorted(
            (ex, sym, isin, fd, ld, nd) for (ex, sym, isin), (fd, ld, nd) in hist.items()
        )
        sm_rows = []
        for i in sorted(allisin):
            bl = bse_last.get(i, ("", None, None))
            sm_rows.append((
                i, i[:7], names.get(i), nse_sym_master.get(i) or nse_last.get(i, (None, None))[1], bl[1], bl[2],
                bse_status.get(i), seg.get(i), listing.get(i), first_any.get(i), last_any.get(i),
                nse_last.get(i, (None,))[0], bl[0] or None, int(i in known),
                "+".join(s for s, ok in (
                    ("nse_px", i in nse_last), ("bse_px", bool(bl[0])),
                    ("bse_master", i in bse_status), ("nse_master", i in nse_sym_master),
                ) if ok),
            ))

        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN IMMEDIATE")
        for stmt in DDL_STATEMENTS:
            db.execute(stmt)
        db.executemany("INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)", sih_rows)
        db.executemany("INSERT INTO security_master VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", sm_rows)
        for stmt in INDEX_STATEMENTS:
            db.execute(stmt)
        db.execute("ANALYZE symbol_isin_history")
        db.execute("ANALYZE security_master")
        db.commit()

        q = lambda s: db.execute(s).fetchone()
        sm_stats = q("SELECT COUNT(*), SUM(in_master_companies), SUM(segment='SME'), SUM(last_trade < '2026-06-01') FROM security_master")
        bse_st = db.execute("SELECT bse_status, COUNT(*) FROM security_master GROUP BY 1").fetchall()
        sih_stats = q("SELECT COUNT(*), COUNT(DISTINCT isin) FROM symbol_isin_history")
        sih_by_ex = db.execute(
            "SELECT exchange, COUNT(*), COUNT(DISTINCT isin), MIN(first_date), MAX(last_date), SUM(n_days) "
            "FROM symbol_isin_history GROUP BY exchange ORDER BY exchange"
        ).fetchall()
        nse_multi_isin = q(
            "SELECT COUNT(*) FROM (SELECT symbol FROM symbol_isin_history WHERE exchange='NSE' "
            "GROUP BY symbol HAVING COUNT(DISTINCT isin)>1)"
        )
        isin_multi_nse = q(
            "SELECT COUNT(*) FROM (SELECT isin FROM symbol_isin_history WHERE exchange='NSE' "
            "GROUP BY isin HAVING COUNT(DISTINCT symbol)>1)"
        )
        unmapped_2026 = (
            q("""SELECT COUNT(DISTINCT f.symbol) FROM mkt_nse_full_daily f
                 WHERE f.date>='2026-01-01' AND f.series IN ('EQ','BE','BZ','SM','ST')
                   AND NOT EXISTS (SELECT 1 FROM symbol_isin_history h WHERE h.exchange='NSE' AND h.symbol=f.symbol
                                   AND f.date BETWEEN h.first_date AND h.last_date)""")
            if _table_exists(db, "mkt_nse_full_daily")
            else None
        )
        qc = db.execute("PRAGMA quick_check").fetchone()[0] if run_quick_check else None

        print("security_master", sm_stats)
        print("  bse_status", bse_st)
        print("symbol_isin_history", sih_stats, "by_ex", sih_by_ex)
        print("  NSE symbols with >1 ISIN", nse_multi_isin)
        print("  ISINs with >1 NSE symbol", isin_multi_nse)
        if unmapped_2026 is not None:
            print("  NSE symbols trading 2026 (sec_bhavdata_full EQ/BE/BZ/SM/ST) still without ISIN", unmapped_2026)
        w1 = _write_bytes()
        written_mb = round((w1 - w0) / 1e6, 2) if (w0 is not None and w1 is not None) else None
        if written_mb is not None:
            print(f"  process_write_mb={written_mb}")
        if qc is not None:
            print(f"  PRAGMA quick_check={qc}")
            if qc != "ok":
                raise RuntimeError(f"PRAGMA quick_check failed: {qc}")

        return {
            "backed_up": backed_up,
            "security_master": sm_stats,
            "symbol_isin_history": sih_stats,
            "by_ex": sih_by_ex,
            "nse_multi_isin": nse_multi_isin[0],
            "isin_multi_nse": isin_multi_nse[0],
            "unmapped_2026": unmapped_2026[0] if unmapped_2026 else None,
            "process_write_mb": written_mb,
            "quick_check": qc,
        }
    finally:
        db.close()


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=DB, help="target equity_intelligence.db path")
    ap.add_argument("--raw", type=Path, default=RAW, help="raw_market root folder")
    ap.add_argument("--seed-snapshot", type=Path, default=None, help="optional DuckDB snapshot to recover NSE history")
    ap.add_argument("--backup", type=Path, default=None, help="optional standalone 2-table backup SQLite path")
    ap.add_argument("--quick-check", action="store_true", help="run PRAGMA quick_check after rebuild")
    args = ap.parse_args(argv)
    build(
        db_path=args.db,
        raw=args.raw,
        seed_snapshot=args.seed_snapshot,
        backup_path=args.backup,
        run_quick_check=args.quick_check,
    )


if __name__ == "__main__":
    main()
