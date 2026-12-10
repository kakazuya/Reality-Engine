"""
Truth layer: build a dated, read-only research snapshot of clean daily prices.

Reads the live SQLite DB (read-only; through ``db/duck_sqlite.py``, which copies the tables with Python's sqlite3
when DuckDB's sqlite extension cannot load) and the raw scrip lists / BSE corporate actions in
``RAW_ROOT/raw_market/``, and writes one DuckDB file:

    reality_engine/data/snapshots/truth_<YYYY-MM-DD>.duckdb

Research code reads snapshots, never the live DB (FRAMEWORK.md §6, layer 1).

Steps
  1. Identity. Every NSE symbol and BSE scrip code is mapped to an ISIN as of each date.
     A company (``entity_id``) is the 7-character ISIN issuer code (``INE117A``): it
     survives splits, face-value changes and renames, which change the ISIN's serial part
     but not the issuer part. Demerged companies get a new issuer code, so they are
     correctly separate entities.
  2. Unified daily rows per exchange (``px_nse``, ``px_bse``), equity only, with delivery.
  3. Corporate actions from NSE and BSE, parsed into price factors:
       split  (face value old -> new)      f = new / old
       bonus  a:b (a new for b held)       f = b / (a + b)
       rights a:b @ premium p, face v      f = TERP / P, TERP = (b*P + a*(v+p)) / (a+b)
       consolidation (BSE gives no ratio)  ratio inferred from the ex-date price jump
       dividend D                          total-return factor (P - D) / P
     where P is the last close before the ex-date. Prices before the ex-date are multiplied
     by f; volumes are divided by f.
  4. Unexplained jumps: overnight moves near a clean ratio (1/2, 1/5, 2x, 10x, ...) with no
     recorded action are added as *inferred* events and flagged.
  5. Adjusted series and the primary series (NSE when it traded that day, else BSE).
  6. ``truth_report``: coverage, unmapped rows, unparsed actions, residual jumps.

  7. Research tables (snapshot_research_tables.py, Q2 2026-10-19): results, AR, decks, concalls, Telegram, BSE
     announcements, insider / SAST / deals, FII-DII, policy, PIB - each with known_at_utc; pit_report, snapshot_meta.
Built as truth_<date>.duckdb.building and renamed when complete; the last 7 snapshots are kept. Backtests record the
snapshot date they read (snapshot_meta.snapshot_date).

Usage:
    python -m reality_engine.scripts.build_truth_snapshot [--date YYYY-MM-DD] [--prices-only]
"""

import argparse
import glob
import json
import math
import re
from datetime import date, datetime
from pathlib import Path

import duckdb
import pandas as pd

from reality_engine import config as cfg
from reality_engine.db.duck_sqlite import SqliteSources

RAW = cfg.raw_dir("raw_market")
SNAP_DIR = cfg.DATA_DIR / "snapshots"
NSE_EQUITY_SERIES = ("EQ", "BE", "BZ", "SM", "ST")
# F15 (W1, 9 Dec 2026): equity ISINs are security type '01' only. The old regex admitted any
# 2-digit type, letting 3,124 debenture/rights/debt ISINs into isin_entity and 12,109 rows into
# px_daily, including the dummy INE111111111. One deliberate exception stays in the entity
# assignment below: type-'13' rows of an issuer that also has a '01' line (HDFC's ordinary
# shares traded on NSE under INE001A13049, 2021-2023; WF-01). DVR lines are type '01'.
EQUITY_ISIN_SQL = ("regexp_matches(isin, '^INE[A-Z0-9]{4}01[A-Z0-9]{2}[0-9]$') "
                   "AND isin <> 'INE111111111'")
NSE_OLD_FORMAT_LAST = "2021-10-26"   # mkt_nse_eq_daily up to here, mkt_nse_full_daily after
# Live-DB tables the price layer reads (copied first when DuckDB's sqlite extension cannot load).
PRICE_TABLES = ("mkt_nse_eq_daily", "daily_price_delivery", "mkt_bse_eq_daily", "mkt_nse_full_daily",
                "mkt_bse_delivery_daily", "corporate_actions")
CLEAN_RATIOS = [1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 6, 1 / 8, 1 / 10, 1 / 15, 2 / 3, 2 / 5, 3 / 4, 4 / 5,
                2, 3, 4, 5, 6, 8, 10, 15, 20, 3 / 2, 5 / 2, 5 / 4]
# Which price line stands for a company on a day (WF-01, 8 Dec 2026). A rights entitlement (ISIN security type 20) is
# never the company's price, so it is left out. Among the other lines the most turnover wins, as before; the remaining
# keys only make a tie come out the same way on every build. Other security types stay in: NSE rows of a real share can
# carry such an ISIN from the symbol map (HDFC 2021-2023 under INE001A13049). {venue} = series (NSE) or sc_code (BSE).
NOT_ENTITLEMENT = "(substr(isin, 8, 2) <> '20')"
PICK_ORDER = "(close IS NULL), coalesce(value_inr, 0) DESC, isin, symbol, {venue}, close DESC, open DESC, volume DESC"
VENUE = {"px_nse": "series", "px_bse": "sc_code"}

# One row per (entity, ex_date, kind) from corp_action_raw: a parsed factor / amount first, then NSE, NSE SME, BSE.
# Different dividend amounts of one ISIN and source on one ex-date (interim + final, regular + special) are all paid,
# so they are added; the same amount listed twice counts once.
ACTIONS_SQL = """
    WITH c AS (
        SELECT a.*, json_extract(params, '$.factor')::DOUBLE factor, json_extract(params, '$.amount')::DOUBLE amount,
               CASE source WHEN 'nse' THEN 0 WHEN 'nse_sme' THEN 1 ELSE 2 END src_rank
          FROM corp_action_raw a
         WHERE kind IN ('split', 'bonus', 'consolidation', 'rights', 'dividend', 'restructure') AND entity_id <> ''
    ), one AS (
        SELECT *, row_number() OVER (PARTITION BY entity_id, ex_date, kind
                                     ORDER BY factor IS NULL, (kind = 'dividend' AND amount IS NULL), src_rank,
                                              isin DESC, params, text) rn
          FROM c
    ), paid AS (
        SELECT entity_id, ex_date, source, isin, amount, min(text) AS text
          FROM c WHERE kind = 'dividend' AND amount IS NOT NULL GROUP BY ALL
    ), added AS (
        SELECT entity_id, ex_date, source, isin, count(*) n, sum(amount) total,
               string_agg(text, ' + ' ORDER BY amount, text) AS text
          FROM paid GROUP BY ALL
    )
    SELECT o.entity_id, o.isin, o.ex_date, o.kind,
           CASE WHEN d.n > 1 THEN CAST(json_object('amount', round(d.total, 6)) AS VARCHAR) ELSE o.params END AS params,
           CASE WHEN d.n > 1 THEN d.text ELSE o.text END AS text, o.source, o.factor
      FROM one o
      LEFT JOIN added d ON o.kind = 'dividend' AND d.entity_id = o.entity_id AND d.ex_date = o.ex_date
           AND d.source = o.source AND d.isin = o.isin
     WHERE o.rn = 1
"""


# ----------------------------------------------------------------------------
# corporate-action text parsing
# ----------------------------------------------------------------------------
def _f(x):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def parse_action(text: str, face_value=None):
    """Return (kind, params) for one corporate-action subject line, or (None, None)."""
    t = " ".join(str(text or "").split())
    low = t.lower()
    # Bonus preference shares / debentures (e.g. "Scheme Of Arrangement - Bonus Ncrps 4:1") do not
    # dilute equity and leave the share price unchanged; never treat them as an equity bonus.
    if any(k in low for k in ("ncrps", "preference", "debenture", "ncd")):
        return "restructure", {"subtype": "non_equity_bonus"}
    m = re.search(r"(?:from|frm)\s*(?:rs|re)?\.?\s*([\d.]+)\s*/?-?\s*(?:per share)?\s*(?:to|-)\s*(?:rs|re)?\.?\s*([\d.]+)", low)
    if ("split" in low or "sub-division" in low or "sub division" in low) and m:
        old, new = _f(m.group(1)), _f(m.group(2))
        if old and new and new < old:
            return "split", {"factor": new / old}
    if "consolidat" in low:
        if m:
            old, new = _f(m.group(1)), _f(m.group(2))
            if old and new and new > old:
                return "consolidation", {"factor": new / old}
        return "consolidation", {"factor": None}
    if "bonus" in low:
        m2 = re.search(r"(\d+)\s*:\s*(\d+)", low)
        if m2:
            a, b = int(m2.group(1)), int(m2.group(2))
            if a > 0 and b > 0:
                return "bonus", {"factor": b / (a + b)}
        return "bonus", {"factor": None}
    if "right" in low:
        m2 = re.search(r"(\d+)\s*:\s*(\d+)", low)
        # Real rights texts (383 distinct in corp_action_raw, checked 9 Dec 2026): the premium is
        # stated as "@ PREMIUM RS n/-" (354 texts) or "@ PRM RS n/-", or the issue is "at par"
        # (premium 0). An "@ Rs"/"at Rs" fallback matched 0 of 383 real texts and was removed.
        prem = re.search(r"(?:premium|prm)\s*(?:of)?\s*(?:rs|re)?\.?\s*([\d,.]+)", low)
        premium = _f(prem.group(1)) if prem else (0.0 if re.search(r"\bat par\b", low) else None)
        if m2:
            return "rights", {"a": int(m2.group(1)), "b": int(m2.group(2)),
                              "premium": premium, "face_value": _f(face_value)}
        return "rights", {}
    if "dividend" in low or "div -" in low:
        m3 = re.search(r"(?:rs|re)\.?\s*([\d.]+)", low)
        if m3:
            return "dividend", {"amount": _f(m3.group(1))}
        return "dividend", {}
    if (re.search(r"de[\s-]*merg", low) or any(k in low for k in ("spin off", "spin-off", "scheme of arrangement", "amalgamation", "merger"))):
        # Subtype drives the F02 price factor: a demerger/spin-off drops the price by the spun-off
        # value on the ex-date; a generic scheme/amalgamation only gets a factor below the 0.90
        # observed-ratio threshold in price_factor, so an acquirer whose price merely moves does not.
        # "De-Merger" must map to demerger (checker defect 6): match de+merg across hyphen/space.
        if re.search(r"de[\s-]*merg", low):
            subtype = "demerger"
        elif "spin" in low:
            subtype = "spin_off"
        elif "amalgam" in low:
            subtype = "amalgamation"
        elif "merger" in low:
            subtype = "merger"
        else:
            subtype = "scheme"
        return "restructure", {"subtype": subtype}
    return None, None


def nearest_clean_ratio(r: float, tol: float = 0.06):
    best = min(CLEAN_RATIOS, key=lambda c: abs(math.log(r / c)))
    return best if abs(math.log(r / best)) < tol else None


# Raw inputs read by glob: an empty folder would build an empty bse_master or, worse, unadjusted SME/BSE-only
# prices without any error. Raw lives on Drive (Shivam 7 Nov), so a machine without a restore must stop here
# (T-211, 5 Dec 2026: Perfect_Machine's raw tree was empty and the build died one step later on an empty frame).
RAW_REQUIRED = {"masters": ("bse_scrips_*.json", "nse_EQUITY_L.csv", "nse_SME_EQUITY_L.csv"),
                "nse_corpact_sme": ("*.json",), "bse_corpact": ("*.json",)}


def missing_raw_inputs(raw: Path | None = None) -> list[str]:
    """Raw patterns the build needs that match no file under ``raw`` (empty = all present).

    ``raw=None`` resolves the module ``RAW`` at call time (checker defect 10: a default-arg
    binding froze the import-time tree, so tests monkeypatching ``RAW`` silently read real raw).
    """
    raw = RAW if raw is None else raw
    return [f"{folder}/{pat}" for folder, pats in RAW_REQUIRED.items() for pat in pats
            if not glob.glob(str(raw / folder / pat))]


def parse_bhavcopy_frame(df: pd.DataFrame) -> pd.DataFrame:
    """One NSE bhavcopy CSV (either archive layout) -> px_nse-shaped rows, ISIN still to map.

    The full-format file (sec_bhavdata_full_*.csv) and the old CM archive file
    (cmDDMONYYYYbhav.csv) name the same fields differently; both are accepted.
    Values are converted to float here so a bad cell becomes NaN, never a build crash.
    """
    cols = {str(c).strip().upper(): c for c in df.columns}

    def pick(*names):
        for n in names:
            if n in cols:
                return df[cols[n]]
        return pd.Series([None] * len(df), index=df.index)

    # Real sec_bhavdata_full_* headers are OPEN_PRICE/HIGH_PRICE/LOW_PRICE/CLOSE_PRICE
    # (verified on held 2026-11-10/24 files, 9 Dec 2026); the old CM layout uses OPEN/HIGH/...
    out = pd.DataFrame({
        "symbol": pick("SYMBOL").astype(str).str.strip(),
        "series": pick("SERIES").astype(str).str.strip(),
        "open": pd.to_numeric(pick("OPEN_PRICE", "OPEN"), errors="coerce"),
        "high": pd.to_numeric(pick("HIGH_PRICE", "HIGH"), errors="coerce"),
        "low": pd.to_numeric(pick("LOW_PRICE", "LOW"), errors="coerce"),
        "close": pd.to_numeric(pick("CLOSE_PRICE", "CLOSE"), errors="coerce"),
        "prev_close": pd.to_numeric(pick("PREVCLOSE", "PREV_CLOSE", "OPEN_PRIOR_CLOSE"), errors="coerce"),
        "volume": pd.to_numeric(pick("TTL_TRD_QNTY", "TOTALTRDEDQUANTITY", "VOLUME"), errors="coerce"),
        "value_inr": pd.to_numeric(pick("TURNOVER_LACS"), errors="coerce") * 1e5,
        "num_trades": pd.to_numeric(pick("NO_OF_TRADES", "NO_TRADES"), errors="coerce"),
        "deliverable_qty": pd.to_numeric(pick("DELIV_QTY", "DELIVERABLEQTY"), errors="coerce"),
        "delivery_pct": pd.to_numeric(pick("DELIV_PER", "DELIVERYPERCENTAGE"), errors="coerce"),
    })
    if "TURNOVER_LACS" not in cols:  # old CM file carries turnover in rupees
        out["value_inr"] = pd.to_numeric(pick("TURNOVER"), errors="coerce")
    return out[out["symbol"].notna() & (out["symbol"] != "") & out["close"].notna()]


# F14 target sessions: NSE traded, px_nse has no rows, and no file is held in the raw tree
# (searched 9 Dec 2026). Expected free archive file per date (never fetched in phase 1):
#   full format:  sec_bhavdata_full_DDMMYYYY.csv
#                 https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{DDMMYYYY}.csv
#   old CM zip:   cmDDMONYYYYbhav.csv.zip
#                 https://nsearchives.nseindia.com/content/historical/EQUITIES/{YYYY}/{MON}/cm{DD}{MON}{YYYY}bhav.csv.zip
F14_MISSING_SESSIONS = {
    "2019-10-27": "cm27OCT2019bhav.csv.zip",
    "2020-02-01": "cm01FEB2020bhav.csv.zip",
    "2020-11-14": "cm14NOV2020bhav.csv.zip",
    "2022-08-08": "cm08AUG2022bhav.csv.zip",
}
_MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
           "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}


def _bhavcopy_date(df: pd.DataFrame, path: Path) -> str | None:
    """Session date (ISO) of one bhavcopy file. The filename wins (sec_bhavdata_full_DDMMYYYY
    and cmDDMONYYYY forms; the held _manifest.csv maps each file to its filename date). The
    DATE1 column is only a fallback when the filename has no date; when it disagrees with the
    filename the file is a stale duplicate and `load_missing_nse_bhavcopy` rejects it."""
    name = path.name.upper()
    m = re.search(r"(\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(\d{4})", name)
    if m:
        return f"{m.group(3)}-{_MONTHS[m.group(2)]:02d}-{m.group(1)}"
    m = re.search(r"(\d{2})(\d{2})(\d{4})", name)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    for c in df.columns:
        if str(c).strip().upper() == "DATE1" and len(df):
            try:
                return pd.Timestamp(str(df[c].iloc[0]).strip()).strftime("%Y-%m-%d")
            except (TypeError, ValueError):
                pass
    return None


def _content_date(df: pd.DataFrame) -> str | None:
    """Session date named by the file's own DATE1 column (None when absent or unparsable)."""
    for c in df.columns:
        if str(c).strip().upper() == "DATE1" and len(df):
            try:
                return pd.Timestamp(str(df[c].iloc[0]).strip()).strftime("%Y-%m-%d")
            except (TypeError, ValueError):
                return None
    return None


def _read_bhavcopy(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".zip":
        import io
        import zipfile
        with zipfile.ZipFile(path) as z:
            inner = next(n for n in z.namelist() if n.lower().endswith(".csv"))
            return pd.read_csv(io.BytesIO(z.read(inner)), dtype=str)
    return pd.read_csv(path, dtype=str)


def load_missing_nse_bhavcopy(con, raw: Path | None = None) -> list[str]:
    """Backfill NSE sessions missing from px_nse from raw bhavcopy CSVs/zips, when held.

    Only dates already absent from px_nse are loaded, so re-running never duplicates a session
    the live DB already has. Returns the backfilled dates (ISO). Creates ``missing_nse_sessions``
    (date, src_file, status, reason): held-but-unreadable files (status 'held_unreadable') and the
    four F14 target dates with no held file (status 'not_held', src_file = the expected free
    archive filename), so a shortfall is visible in the snapshot instead of silent. ``raw=None``
    resolves module ``RAW`` at call time. The 2022-08-08 file is NOT held anywhere in the raw
    tree (searched 9 Dec 2026); restore ``cm08AUG2022bhav.csv.zip`` (or the full-format
    ``sec_bhavdata_full_08082022.csv``) under ``raw_market/nse_bhavcopy/``.
    """
    raw = RAW if raw is None else raw
    sq = con.execute
    have = {str(r[0])[:10] for r in sq("SELECT DISTINCT CAST(date AS DATE) FROM px_nse WHERE date >= DATE '2018-01-01'").fetchall()}
    files = sorted(glob.glob(str(raw / "nse_full" / "sec_bhavdata_full_*.csv"))
                   + glob.glob(str(raw / "nse_full" / "*.zip"))
                   + glob.glob(str(raw / "nse_bhavcopy" / "*.csv"))
                   + glob.glob(str(raw / "nse_bhavcopy" / "*.zip")))
    backfilled: list[str] = []
    still_missing: list[tuple[str, str, str, str]] = []
    for f in files:
        path = Path(f)
        try:
            raw_frame = _read_bhavcopy(path)
        except Exception:  # noqa: BLE001 - a corrupt raw file must not kill the build; it stays missing
            iso0 = _bhavcopy_date(pd.DataFrame(), path)
            if iso0 and iso0 not in have:
                still_missing.append((iso0, f, "held_unreadable", "bhavcopy file held but unreadable"))
            continue
        iso = _bhavcopy_date(raw_frame, path)
        # A file whose own DATE1 column names another session is a stale duplicate of that session
        # (held 2026-11-10 and 2026-11-24 are byte copies of the previous day): never load it under
        # the filename date (A_check_2 defect 1).
        content_iso = _content_date(raw_frame)
        if iso and content_iso and content_iso != iso:
            if iso not in have:
                still_missing.append((iso, f, "held_unreadable",
                                      f"stale duplicate: filename date {iso} but file DATE1 is {content_iso}"))
            continue
        if not iso or iso in have:
            continue
        try:
            frame = parse_bhavcopy_frame(raw_frame)
        except Exception:  # noqa: BLE001
            still_missing.append((iso, f, "held_unreadable", "bhavcopy file held but unparsable"))
            continue
        frame = frame[frame["series"].isin(NSE_EQUITY_SERIES)].copy()
        if frame.empty:
            still_missing.append((iso, f, "held_unreadable", "bhavcopy file held but parses to no equity rows"))
            continue
        frame["date"] = pd.Timestamp(iso)
        con.register("_bhav_stage", frame)
        sq(f"""
        INSERT INTO px_nse
        SELECT DATE '{iso}' date, a.symbol, a.series, coalesce(w.isin, e.isin) isin,
               a.open, a.high, a.low, a.close, a.prev_close, a.volume, a.value_inr, a.num_trades,
               CASE WHEN a.deliverable_qty > a.volume THEN NULL ELSE a.deliverable_qty END,
               CASE WHEN a.delivery_pct < 0 OR a.delivery_pct > 100
                     OR a.deliverable_qty > a.volume THEN NULL ELSE a.delivery_pct END,
               'nse_bhavcopy_raw' src
          FROM _bhav_stage a
          ASOF LEFT JOIN (SELECT symbol, first_date,
                                 arg_max(isin, concat_ws('|', last_date, isin)) AS isin
                            FROM nse_symbol_isin GROUP BY 1, 2) w
            ON a.symbol = w.symbol AND a.date >= w.first_date
          LEFT JOIN (SELECT symbol, arg_min(isin, first_date) AS isin FROM nse_symbol_isin GROUP BY 1) e
            ON e.symbol = a.symbol
         WHERE coalesce(substr(coalesce(w.isin, e.isin), 8, 2), '') <> '20'
           AND NOT regexp_matches(a.symbol, '-RE[0-9]*$')
        """)
        con.unregister("_bhav_stage")
        backfilled.append(iso)
        have.add(iso)
    sq("CREATE OR REPLACE TABLE missing_nse_sessions (date DATE, src_file VARCHAR, status VARCHAR, reason VARCHAR)")
    for iso, f, status, reason in still_missing:
        sq("INSERT INTO missing_nse_sessions VALUES (?, ?, ?, ?)", [iso, f, status, reason])
    listed = {r[0] for r in still_missing}
    for iso, fname in sorted(F14_MISSING_SESSIONS.items()):
        if iso not in have and iso not in listed:
            sq("INSERT INTO missing_nse_sessions VALUES (?, ?, ?, ?)",
               [iso, fname, "not_held",
                f"no held bhavcopy file; restore free NSE archive file {fname} under raw_market/nse_bhavcopy/"])
    return backfilled


# ----------------------------------------------------------------------------
def build(out_path: Path, native: bool | None = None, symbols=None, date_from=None, date_to=None):
    """Full price build into ``out_path``. ``symbols``/``date_from``/``date_to`` slice the build
    (W1 silo dry runs; the full build passes none). With a slice and no DuckDB sqlite extension,
    only filtered source rows are copied (checker defect 7: the copy took 633s of a 713s dry run);
    with the extension the sources stay attached read-only. The post-build DELETEs below remain
    as a no-op safety net on the already-sliced tables."""
    missing = missing_raw_inputs(RAW)
    if missing:
        raise SystemExit(f"raw inputs missing under {RAW} (restore them from Drive first): {', '.join(missing)}")
    con = duckdb.connect(str(out_path))
    con.execute("SET preserve_insertion_order=false")
    # DuckDB defaults to 80% of RAM; the 2026-10-19 build took ~11 GB and left the machine at 0 GB free while other
    # jobs ran (watchdog low_ram). Capped: it spills to a temp dir beside the snapshot instead.
    con.execute("SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{(out_path.parent / 'duckdb_tmp').as_posix()}'")
    sources = SqliteSources(con, out_path.parent / "duckdb_tmp", native=native)
    sources.attach("re", cfg.DB_PATH)
    if symbols or date_from or date_to:
        def _slice_where(table):
            parts, params = [], []
            if symbols:
                ph = ",".join("?" * len(symbols))
                if table == "mkt_bse_delivery_daily":  # no symbol column: follow the BSE scrip map
                    parts.append(f"sc_code IN (SELECT sc_code FROM mkt_bse_eq_daily WHERE symbol IN ({ph}))")
                else:
                    parts.append(f"symbol IN ({ph})")
                params += list(symbols)
            # Identity-window sources (mkt_nse_eq_daily type-'01' history, daily_price_delivery)
            # and corporate_actions keep all dates: windows/ASOF mapping and factor windows need
            # pre-slice history (HDFC's type-'01' rows end 2021; date-filtering them empties its
            # symbol window). The post-build date DELETE below still bounds px output.
            if table not in ("corporate_actions", "mkt_nse_eq_daily", "daily_price_delivery"):
                if date_from:
                    parts.append("substr(CAST(date AS TEXT), 1, 10) >= ?"); params.append(date_from)
                if date_to:
                    parts.append("substr(CAST(date AS TEXT), 1, 10) <= ?"); params.append(date_to)
            return (" AND ".join(parts) if parts else None), tuple(params)

        for _t in PRICE_TABLES:
            _w, _p = _slice_where(_t)
            sources.load_filtered("re", _t, _w, _p)
    else:
        sources.load("re", *PRICE_TABLES)
    sq = con.execute

    # ---------------- masters ----------------
    rows = []
    for f in glob.glob(str(RAW / "masters" / "bse_scrips_*.json")):
        for x in json.load(open(f, encoding="utf-8")):
            rows.append({"sc_code": str(x.get("SCRIP_CD", "")).strip(), "isin": (x.get("ISIN_NUMBER") or "").strip(),
                         "bse_symbol": (x.get("scrip_id") or "").strip(), "name": (x.get("Scrip_Name") or "").strip(),
                         "status": x.get("Status"), "bse_group": (x.get("GROUP") or "").strip(),
                         "face_value": _f(x.get("FACE_VALUE"))})
    bse_master = pd.DataFrame(rows).drop_duplicates(["sc_code", "isin"])
    sq("CREATE OR REPLACE TABLE bse_master AS SELECT * FROM bse_master")
    nse_l = pd.read_csv(RAW / "masters" / "nse_EQUITY_L.csv", dtype=str)
    nse_l.columns = [c.strip() for c in nse_l.columns]
    sme_l = pd.read_csv(RAW / "masters" / "nse_SME_EQUITY_L.csv", dtype=str)
    sme_l.columns = [c.strip() for c in sme_l.columns]
    nse_master = pd.concat([
        pd.DataFrame({"symbol": nse_l["SYMBOL"].str.strip(), "isin": nse_l["ISIN NUMBER"].str.strip(),
                      "name": nse_l["NAME OF COMPANY"].str.strip(), "segment": "MAIN"}),
        pd.DataFrame({"symbol": sme_l["SYMBOL"].str.strip(), "isin": sme_l["ISIN_NUMBER"].str.strip(),
                      "name": sme_l["NAME_OF_COMPANY"].str.strip(), "segment": "SME"})])
    sq("CREATE OR REPLACE TABLE nse_master AS SELECT * FROM nse_master")

    # ---------------- step 1: identity windows ----------------
    eq = ",".join(f"'{s}'" for s in NSE_EQUITY_SERIES)
    sq(f"""
    CREATE OR REPLACE TABLE nse_symbol_isin AS
    WITH obs AS (
        SELECT symbol, isin, CAST(date AS DATE) d FROM re.mkt_nse_eq_daily
         WHERE series IN ({eq}) AND {EQUITY_ISIN_SQL}
        UNION ALL
        SELECT symbol, isin, CAST(date AS DATE) FROM re.daily_price_delivery
         WHERE series IN ('EQ','BE') AND {EQUITY_ISIN_SQL}
    )
    SELECT symbol, isin, min(d) first_date, max(d) last_date, 'observed' src FROM obs GROUP BY 1, 2
    UNION ALL
    SELECT m.symbol, m.isin, DATE '2019-01-01', current_date, 'nse_listing'
      FROM nse_master m
     WHERE regexp_matches(m.isin, '^INE[A-Z0-9]{{4}}01[A-Z0-9]{{2}}[0-9]$') AND m.isin <> 'INE111111111'
       AND NOT EXISTS (SELECT 1 FROM obs o WHERE o.symbol = m.symbol AND o.isin = m.isin)
    """)
    sq("""
    CREATE OR REPLACE TABLE bse_code_isin AS
    SELECT sc_code, isin, min(CAST(date AS DATE)) first_date, max(CAST(date AS DATE)) last_date, 'observed' src
      FROM re.mkt_bse_eq_daily WHERE file_format = 'udiff' AND substr(isin, 8, 2) = '01' GROUP BY 1, 2
    UNION ALL
    SELECT m.sc_code, m.isin, DATE '2019-01-01', current_date, 'bse_listing'
      FROM bse_master m
     WHERE substr(m.isin, 8, 2) = '01' AND m.isin <> 'INE111111111'
       AND m.sc_code IN (SELECT DISTINCT sc_code FROM re.mkt_bse_eq_daily)
       AND NOT EXISTS (SELECT 1 FROM re.mkt_bse_eq_daily u
                        WHERE u.file_format = 'udiff' AND u.sc_code = m.sc_code AND u.isin = m.isin)
    """)

    # ---------------- step 2: unified exchange rows ----------------
    # NSE: old format carries ISIN; full file is mapped symbol -> ISIN as of the date
    # (ASOF picks the latest window starting on or before the date; else the earliest one).
    sq(f"""
    CREATE OR REPLACE TABLE px_nse AS
    WITH old AS (
        SELECT CAST(date AS DATE) date, symbol, series, isin, open, high, low, close, prev_close,
               volume, turnover_inr AS value_inr, num_trades,
               CASE WHEN deliverable_qty > volume THEN NULL ELSE deliverable_qty END AS deliverable_qty,
               CASE WHEN delivery_pct < 0 OR delivery_pct > 100 OR deliverable_qty > volume
                    THEN NULL ELSE delivery_pct END AS delivery_pct, 'nse_cm' src
          FROM re.mkt_nse_eq_daily
         WHERE series IN ({eq}) AND date <= '{NSE_OLD_FORMAT_LAST}'
           AND substr(isin, 8, 2) <> '20'
    ), full_rows AS (
        SELECT CAST(date AS DATE) date, symbol, series, open, high, low, close, prev_close,
               volume, turnover_lacs * 1e5 AS value_inr, num_trades,
               CASE WHEN deliverable_qty > volume THEN NULL ELSE deliverable_qty END AS deliverable_qty,
               CASE WHEN delivery_pct < 0 OR delivery_pct > 100 OR deliverable_qty > volume
                    THEN NULL ELSE delivery_pct END AS delivery_pct
          FROM re.mkt_nse_full_daily
         WHERE series IN ({eq}) AND date > '{NSE_OLD_FORMAT_LAST}'
    ), w AS (SELECT symbol, first_date, arg_max(isin, concat_ws('|', last_date, isin)) AS isin
               FROM nse_symbol_isin GROUP BY 1, 2),
    asof_hit AS (
        SELECT f.*, w.isin FROM full_rows f ASOF LEFT JOIN w ON f.symbol = w.symbol AND f.date >= w.first_date
    ), earliest AS (
        SELECT symbol, arg_min(isin, first_date) isin FROM w GROUP BY 1
    )
    SELECT * FROM old
    UNION ALL
    SELECT a.date, a.symbol, a.series, coalesce(a.isin, e.isin), a.open, a.high, a.low, a.close, a.prev_close,
           a.volume, a.value_inr, a.num_trades, a.deliverable_qty, a.delivery_pct, 'nse_full'
      FROM asof_hit a LEFT JOIN earliest e ON a.symbol = e.symbol
     WHERE coalesce(substr(coalesce(a.isin, e.isin), 8, 2), '') <> '20'
       AND NOT regexp_matches(a.symbol, '-RE[0-9]*$')
    """)
    sq("""
    CREATE OR REPLACE TABLE px_bse AS
    WITH raw AS (
        SELECT CAST(date AS DATE) date, sc_code, isin, coalesce(symbol, '') symbol, name, sc_group, open, high, low,
               close, prev_close, volume, turnover_inr AS value_inr, num_trades, file_format
          FROM re.mkt_bse_eq_daily
         WHERE (file_format = 'legacy' AND sc_type = 'Q')
            OR (file_format = 'udiff' AND substr(isin, 8, 2) = '01' AND isin LIKE 'INE%')
    ), w AS (SELECT sc_code, first_date, arg_max(isin, concat_ws('|', last_date, isin)) AS isin
               FROM bse_code_isin GROUP BY 1, 2),
    asof_hit AS (
        SELECT r.*, w.isin AS map_isin FROM raw r ASOF LEFT JOIN w ON r.sc_code = w.sc_code AND r.date >= w.first_date
    ), earliest AS (SELECT sc_code, arg_min(isin, first_date) isin FROM w GROUP BY 1)
    SELECT a.date, a.sc_code, coalesce(a.isin, a.map_isin, e.isin) isin, a.symbol, a.name, a.sc_group,
           a.open, a.high, a.low, a.close, a.prev_close, a.volume, a.value_inr, a.num_trades,
           CASE WHEN d.deliverable_qty > a.volume THEN NULL ELSE d.deliverable_qty END AS deliverable_qty,
           CASE WHEN d.delivery_pct < 0 OR d.delivery_pct > 100 OR d.deliverable_qty > a.volume
                THEN NULL ELSE d.delivery_pct END AS delivery_pct, 'bse_' || a.file_format src
      FROM asof_hit a
      LEFT JOIN earliest e ON a.sc_code = e.sc_code
      LEFT JOIN re.mkt_bse_delivery_daily d ON CAST(d.date AS DATE) = a.date AND d.sc_code = a.sc_code
    """)
    backfilled_sessions = load_missing_nse_bhavcopy(con)
    if symbols:
        keep = ",".join("'" + str(s).replace("'", "") + "'" for s in symbols)
        sq(f"DELETE FROM px_nse WHERE symbol NOT IN ({keep})")
        sq(f"DELETE FROM px_bse WHERE symbol NOT IN ({keep})")
    if date_from:
        sq(f"DELETE FROM px_nse WHERE date < DATE '{date_from}'")
        sq(f"DELETE FROM px_bse WHERE date < DATE '{date_from}'")
    if date_to:
        sq(f"DELETE FROM px_nse WHERE date > DATE '{date_to}'")
        sq(f"DELETE FROM px_bse WHERE date > DATE '{date_to}'")
    # Issuers with a type-'01' line anywhere in the price tables: their type-'13' rows are
    # ordinary shares carrying a mis-typed ISIN (HDFC, WF-01) and keep their entity_id.
    sq("CREATE OR REPLACE TEMP TABLE _equity01_issuers AS "
       "SELECT DISTINCT substr(isin, 1, 7) issuer FROM px_nse WHERE substr(isin, 8, 2) = '01' "
       "UNION SELECT DISTINCT substr(isin, 1, 7) FROM px_bse WHERE substr(isin, 8, 2) = '01'")
    for t in ("px_nse", "px_bse"):
        sq(f"ALTER TABLE {t} ADD COLUMN entity_id VARCHAR")
        # Company equity only (F15): security type '01', plus the type-'13' exception above.
        # Excludes ETFs / MF units (INF...), debentures/debt/rights/REIT ISINs, the dummy
        # INE111111111, and synthetic INE_AUTO* placeholders.
        sq(f"UPDATE {t} SET entity_id = substr(isin, 1, 7) "
           f"WHERE {EQUITY_ISIN_SQL} OR (substr(isin, 8, 2) = '13' AND isin <> 'INE111111111' "
           "AND substr(isin, 1, 7) IN (SELECT issuer FROM _equity01_issuers))")

    # ---------------- step 3: corporate actions ----------------
    ev = []
    for r in sq("SELECT isin, symbol, subject, action_type, CAST(ex_date AS DATE), face_value "
                "FROM re.corporate_actions WHERE ex_date IS NOT NULL").fetchall():
        kind, p = parse_action(r[2], r[5])
        ev.append({"entity_id": (r[0] or "")[:7], "isin": r[0], "ex_date": r[4], "kind": kind, "params": json.dumps(p or {}),
                   "text": r[2], "source": "nse"})
    # NSE SME feed: its "isin" field is an internal number, so map symbol -> ISIN as of the ex-date.
    sym_windows = sq("SELECT symbol, isin, first_date, last_date FROM nse_symbol_isin "
                     "ORDER BY symbol, first_date, last_date, isin").df()

    def sym_to_isin(sym, d):
        w = sym_windows[sym_windows["symbol"] == sym]
        if w.empty:
            return None
        hit = w[(w["first_date"] <= pd.Timestamp(d)) & (w["last_date"] >= pd.Timestamp(d))]
        if hit.empty:   # outside every window: the last one that had started, else the first
            hit = w[w["first_date"] <= pd.Timestamp(d)]
        return hit.iloc[-1]["isin"] if not hit.empty else w.iloc[0]["isin"]

    for f in glob.glob(str(RAW / "nse_corpact_sme" / "*.json")):
        for x in json.load(open(f, encoding="utf-8")):
            try:
                exd = datetime.strptime(x["exDate"], "%d-%b-%Y").date()
            except (KeyError, TypeError, ValueError):
                continue
            isin = sym_to_isin((x.get("symbol") or "").strip(), exd)
            kind, p = parse_action(x.get("subject"), x.get("faceVal"))
            ev.append({"entity_id": (isin or "")[:7], "isin": isin, "ex_date": exd, "kind": kind,
                       "params": json.dumps(p or {}), "text": x.get("subject"), "source": "nse_sme"})
    code_isin = dict(sq("SELECT sc_code, arg_max(isin, concat_ws('|', last_date, isin)) "
                        "FROM bse_code_isin GROUP BY 1").fetchall())
    for f in glob.glob(str(RAW / "bse_corpact" / "*.json")):
        for x in json.load(open(f, encoding="utf-8")):
            isin = code_isin.get(str(x.get("scrip_code")))
            exd = datetime.strptime(x["exdate"], "%Y%m%d").date() if x.get("exdate") else None
            kind, p = parse_action(x.get("Purpose"))
            ev.append({"entity_id": (isin or "")[:7], "isin": isin, "ex_date": exd, "kind": kind,
                       "params": json.dumps(p or {}), "text": x.get("Purpose"), "source": "bse"})
    ca = pd.DataFrame(ev)
    ca = ca[ca["ex_date"].notna()]
    sq("CREATE OR REPLACE TABLE corp_action_raw AS SELECT * FROM ca")

    rep = derive_prices(con, sources)
    rep["nse_sessions_backfilled_from_raw"] = backfilled_sessions
    return rep


def _add_audit_trail(con, run_id: str):
    """run_id + src_row on every silo table (W1 audit trail, T-274). Additive columns only;
    existing names/types are unchanged so the assembly can swap silo tables into the snapshot."""
    sq = con.execute
    # Every table the silo writes (checker defect 3: several had neither column). build_run is
    # handled after BuildRun.finish in derive_prices (its INSERT fixes the column list).
    specs = {
        "px_nse": "src || ':' || coalesce(symbol, '') || ':' || CAST(date AS VARCHAR)",
        "px_bse": "src || ':' || coalesce(sc_code, '') || ':' || CAST(date AS VARCHAR)",
        "px_daily": "exch || ':' || coalesce(isin, '') || ':' || CAST(date AS VARCHAR)",
        "px_primary_raw": "exch || ':' || entity_id || ':' || CAST(date AS VARCHAR)",
        "corp_action": "source || ':' || entity_id || ':' || CAST(ex_date AS DATE) || ':' || kind",
        "corp_action_raw": "source || ':' || coalesce(entity_id, '') || ':' || CAST(ex_date AS VARCHAR) || ':' || coalesce(kind, '')",
        "corp_action_exceptions": "source_row",
        "adj_factor": "'corp_action:' || entity_id || ':' || CAST(ex_date AS DATE) || ':' || kind",
        "adj_factor_cum": "'adj_factor:' || entity_id || ':' || CAST(ex_date AS DATE)",
        "div_factor": "'corp_action:' || entity_id || ':' || CAST(ex_date AS DATE) || ':dividend'",
        "div_factor_cum": "'div_factor:' || entity_id || ':' || CAST(ex_date AS DATE)",
        "unexplained_jumps": "'px_primary:' || entity_id || ':' || CAST(date AS VARCHAR)",
        "entity": "'px_daily:' || entity_id",
        "isin_entity": "'isin:' || isin",
        "delisting_events": "'px_daily:' || entity_id || ':' || CAST(last_trade_date AS VARCHAR)",
        "trading_calendar": "'px_daily:' || exch || ':' || CAST(date AS VARCHAR)",
        "missing_nse_sessions": "src_file || ':' || CAST(date AS VARCHAR)",
        "nse_master": "'nse_master:' || symbol || ':' || isin",
        "bse_master": "'bse_master:' || coalesce(sc_code, '') || ':' || coalesce(isin, '')",
        "nse_symbol_isin": "'nse_symbol_isin:' || symbol || ':' || isin || ':' || CAST(first_date AS VARCHAR)",
        "bse_code_isin": "'bse_code_isin:' || sc_code || ':' || isin || ':' || CAST(first_date AS VARCHAR)",
        "truth_report": "'truth_report:1'",
    }
    specs["px_nse_adj"] = specs["px_nse"]
    specs["px_bse_adj"] = specs["px_bse"]
    for tbl, expr in specs.items():
        have = sq(f"SELECT 1 FROM information_schema.tables WHERE table_name = '{tbl}'").fetchone()
        if not have:
            continue
        sq(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS run_id VARCHAR")
        sq(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS src_row VARCHAR")
        sq(f"UPDATE {tbl} SET run_id = ? WHERE run_id IS NULL", [run_id])
        sq(f"UPDATE {tbl} SET src_row = {expr} WHERE src_row IS NULL")


def derive_prices(con, sources=None):
    """Steps after px_nse, px_bse and corp_action_raw: primary series, action factors, adjusted prices, report.
    Also re-run alone on a built snapshot when only these rules change (it rewrites a fraction of a full build)."""
    from reality_engine.research.build_run import BuildRun
    run = BuildRun.start(method="build_truth_snapshot prices (W1 silo A)", script=__file__,
                         reason="W1 F02 corp-action factors, F11 delisting_events, F14 sessions/rights rows, "
                                "F15 equity ISIN, F23 delivery cleaning and quality flags")
    if con.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'build_run' "
                   "AND column_name = 'src_row'").fetchone():
        con.execute("ALTER TABLE build_run DROP COLUMN src_row")  # finish() INSERTs its fixed 14 columns
    run.write(con)
    sq = con.execute
    # F23 on a re-run over an existing snapshot: NULL impossible delivery values at the source
    # tables (the fresh build already cleans them while creating px_nse/px_bse; this is idempotent).
    for t in ("px_nse", "px_bse"):
        if sq(f"SELECT 1 FROM information_schema.tables WHERE table_name = '{t}'").fetchone():
            sq(f"UPDATE {t} SET "
               "deliverable_qty = CASE WHEN deliverable_qty > volume THEN NULL ELSE deliverable_qty END, "
               "delivery_pct = CASE WHEN delivery_pct < 0 OR delivery_pct > 100 "
               "OR deliverable_qty > volume THEN NULL ELSE delivery_pct END "
               "WHERE delivery_pct < 0 OR delivery_pct > 100 OR deliverable_qty > volume")
    # primary daily close per entity (NSE first), used for factor computation and jump checks
    best = {t: f"SELECT entity_id, date, close, open, volume, value_inr FROM {t} WHERE entity_id IS NOT NULL AND {NOT_ENTITLEMENT} "
               f"QUALIFY row_number() OVER (PARTITION BY entity_id, date ORDER BY {PICK_ORDER.format(venue=v)}) = 1"
            for t, v in VENUE.items()}
    sq(f"""
    CREATE OR REPLACE TABLE px_primary_raw AS
    WITH n AS ({best['px_nse']}),
         b AS ({best['px_bse']})
    SELECT coalesce(n.entity_id, b.entity_id) entity_id, coalesce(n.date, b.date) date,
           coalesce(n.close, b.close) AS "close", coalesce(n.open, b.open) AS "open",
           coalesce(n.volume, b.volume) AS volume, coalesce(n.value_inr, b.value_inr) AS value_inr,
           CASE WHEN n.close IS NOT NULL THEN 'NSE' ELSE 'BSE' END exch
      FROM n FULL OUTER JOIN b ON n.entity_id = b.entity_id AND n.date = b.date
    """)
    sq("""
    CREATE OR REPLACE TABLE px_primary_raw AS
    SELECT *, lag(close) OVER (PARTITION BY entity_id ORDER BY date) prev_close,
              lag(date) OVER (PARTITION BY entity_id ORDER BY date) prev_date
      FROM px_primary_raw
    """)

    # one row per (entity, ex_date, kind): see ACTIONS_SQL
    sq(f"CREATE OR REPLACE TEMP TABLE action_pick AS {ACTIONS_SQL}")
    cap = sq("""
    SELECT c.*, p.prev_close, p.close AS ex_close, p.open AS ex_open
      FROM action_pick c
      LEFT JOIN px_primary_raw p ON p.entity_id = c.entity_id AND p.date = c.ex_date
     ORDER BY c.entity_id, c.ex_date, c.kind
    """).df()

    def price_factor(r):
        k, p = r["kind"], json.loads(r["params"])
        P = r["prev_close"]
        obs = (r["ex_open"] or r["ex_close"]) / P if P and (r["ex_open"] or r["ex_close"]) else None
        if k in ("split", "bonus"):
            return r["factor"], obs, "parsed" if r["factor"] else "missing_ratio"
        if k == "consolidation":
            if r["factor"]:
                return r["factor"], obs, "parsed"
            c = nearest_clean_ratio(obs, 0.15) if obs else None
            return (c, obs, "inferred_from_price") if c and c > 1 else (None, obs, "missing_ratio")
        if k == "rights" and P and p.get("a") and p.get("b") and p.get("face_value") is not None:
            R = (p["face_value"] or 0) + (p.get("premium") or 0)
            terp = (p["b"] * P + p["a"] * R) / (p["a"] + p["b"])
            return (terp / P if R < P else 1.0), obs, "parsed"
        if k == "rights" and P and obs and 0.02 < obs < 1.0:
            # F02: BSE-only rights rows carry no ratio. The needed factor is TERP/P, which the
            # ex-date open estimates directly; taking it removes the fake drop without inventing
            # a ratio. An open at or above the pre-close means no measurable TERP drop: no factor.
            return obs, obs, "inferred_from_price_rights"
        if k == "restructure" and p.get("subtype") != "non_equity_bonus" and obs and 0.02 < obs < 0.90:
            # F02: demerger / spin-off / scheme ex-date drop = pre-close to ex-open value.
            # The 0.90 bound keeps an acquirer whose price merely moves on scheme news unfactored;
            # drops of 10%+ on the ex-date (122 of 309 in the audit) are the spun-off value.
            return obs, obs, "inferred_from_price_demerger"
        return None, obs, "n/a"

    out = cap.apply(lambda r: pd.Series(price_factor(r), index=["price_factor", "observed_ratio", "factor_status"]),
                    axis=1)
    cap = pd.concat([cap, out], axis=1)
    cap["tr_factor"] = cap.apply(
        lambda r: (r["prev_close"] - json.loads(r["params"]).get("amount")) / r["prev_close"]
        if r["kind"] == "dividend" and r["prev_close"] and json.loads(r["params"]).get("amount")
        and json.loads(r["params"])["amount"] < r["prev_close"] else None, axis=1)
    # Validate against the observed ex-date move using the COMBINED factor of all capital actions
    # on that entity and day (a split and a bonus on the same ex-date is common: 10->5 plus 1:1 = 1/4).
    capk = cap["kind"].isin(["split", "bonus", "consolidation", "rights", "restructure"]) & cap["price_factor"].notna()
    combined = (cap[capk].groupby(["entity_id", "ex_date"])["price_factor"]
                .apply(lambda s: float(pd.Series(s).prod())).rename("combined_factor").reset_index())
    cap = cap.merge(combined, on=["entity_id", "ex_date"], how="left")
    cap["residual"] = cap.apply(
        lambda r: math.log(r["observed_ratio"] / r["combined_factor"])
        if r["kind"] in ("split", "bonus", "consolidation", "rights", "restructure")
        and r["combined_factor"] and r["observed_ratio"] else None,
        axis=1)
    sq("CREATE OR REPLACE TABLE corp_action AS SELECT * FROM cap")
    # F02 accepted residuals (checker defect 1): rights/restructure rows with an observed ex-date
    # drop <0.90 that still carry no price factor. The known case is a non-equity bonus
    # (NCRPS/preference/debenture, e.g. INE919I "Bonus Ncrps 1:10", observed 0.8015): by policy it
    # gets no equity factor, so it is listed here explicitly instead of failing the F02 test
    # silently. The F02 data test passes only when unexplained-minus-exceptions = 0 and the
    # exceptions count stays below its stated bound (5).
    exc = cap[cap["kind"].isin(["rights", "restructure"]) & cap["price_factor"].isna()
              & cap["observed_ratio"].notna() & (cap["observed_ratio"] < 0.90)].copy()
    if len(exc):
        exc["reason"] = exc.apply(
            lambda r: ("non-equity bonus instrument (NCRPS/preference/debenture): no equity price "
                       "factor by policy; observed drop accepted as exception")
            if json.loads(r["params"]).get("subtype") == "non_equity_bonus" else
            "no price factor derivable from held data within bounds; observed drop accepted as exception",
            axis=1)
        exc["source_row"] = ("corp_action:" + exc["entity_id"].astype(str) + ":"
                             + pd.to_datetime(exc["ex_date"]).dt.strftime("%Y-%m-%d") + ":" + exc["kind"].astype(str))
        exc_out = exc[['entity_id', 'isin', 'ex_date', 'kind', 'reason', 'source_row']]  # noqa: F841 (read by DuckDB replacement scan)
        sq("CREATE OR REPLACE TABLE corp_action_exceptions AS SELECT * FROM exc_out")
    else:
        sq("CREATE OR REPLACE TABLE corp_action_exceptions "
           "(entity_id VARCHAR, isin VARCHAR, ex_date DATE, kind VARCHAR, reason VARCHAR, source_row VARCHAR)")

    # ---------------- step 4: unexplained jumps -> inferred events ----------------
    # F02: an inferred action needs a recent previous trade (gap <= 10 days: a price after years
    # of suspension is not a split) and no volume spike (a crash to a clean-looking ratio on
    # 5x volume stays unexplained, not inferred). Tolerance widened to 10% in log terms so
    # late-2026 splits whose open is noisy (e.g. ratio 9.4 for a 10:1 consolidation) are caught.
    jumps = sq("""
    WITH j AS (
      SELECT * FROM (
        SELECT p.*, coalesce(p.open, p.close) / p.prev_close r,
               avg(p.volume) OVER (PARTITION BY p.entity_id ORDER BY p.date
                                   ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) avg_vol20
          FROM px_primary_raw p
      )
       WHERE prev_close > 0 AND coalesce(open, close) > 0
         AND date_diff('day', prev_date, date) <= 10
    )
    SELECT entity_id, date, prev_date, prev_close, open, close, exch, r
      FROM j
     WHERE (r < 0.6 OR r > 1.7)
       AND (avg_vol20 IS NULL OR volume IS NULL OR volume <= 5.0 * avg_vol20)
       AND NOT EXISTS (SELECT 1 FROM corp_action c
                        WHERE c.entity_id = j.entity_id AND c.kind IN ('split','bonus','consolidation','rights','restructure')
                          AND c.ex_date BETWEEN j.prev_date AND j.date + INTERVAL 3 DAY)
    """).df()
    # A corporate action shows as a clean ratio at the open or the close; the other can be noisy.
    jumps["clean_ratio"] = jumps.apply(
        lambda r: nearest_clean_ratio(r["r"], 0.10)
        or (nearest_clean_ratio(r["close"] / r["prev_close"], 0.10) if r["close"] and r["prev_close"] else None), axis=1)
    sq("CREATE OR REPLACE TABLE unexplained_jumps AS SELECT * FROM jumps")
    inferred = jumps[jumps["clean_ratio"].notna()].copy()
    inferred = pd.DataFrame({"entity_id": inferred["entity_id"], "ex_date": inferred["date"],
                             "kind": "inferred", "price_factor": inferred["clean_ratio"]})

    # ---------------- step 5: adjustment factors and adjusted series ----------------
    good = cap[cap["kind"].isin(["split", "bonus", "consolidation", "rights", "restructure"]) & cap["price_factor"].notna()]
    good = good[(good["residual"].isna()) | (good["residual"].abs() < 0.35)]
    factors = pd.concat([good[["entity_id", "ex_date", "kind", "price_factor"]], inferred], ignore_index=True)
    divs = cap[cap["tr_factor"].notna()][["entity_id", "ex_date", "tr_factor"]]
    sq("CREATE OR REPLACE TABLE adj_factor AS SELECT * FROM factors")
    sq("CREATE OR REPLACE TABLE div_factor AS SELECT * FROM divs")
    # Cumulative factor for date d = product of factors with ex_date > d
    #   = exp(total_ln - running_ln up to the last ex_date <= d), via an ASOF join.
    for src, col in (("adj_factor", "price_factor"), ("div_factor", "tr_factor")):
        sq(f"""
        CREATE OR REPLACE TABLE {src}_cum AS
        WITH g AS (SELECT entity_id, CAST(ex_date AS DATE) ex_date, sum(ln({col})) l
                     FROM {src} WHERE {col} > 0 GROUP BY 1, 2)
        SELECT entity_id, ex_date,
               sum(l) OVER (PARTITION BY entity_id ORDER BY ex_date) run_l,
               sum(l) OVER (PARTITION BY entity_id) tot_l
          FROM g
        """)
    for t in ("px_nse", "px_bse"):
        sq(f"""
        CREATE OR REPLACE TABLE {t}_adj AS
        WITH a AS (
            SELECT x.*, f.run_l f_run FROM {t} x
            ASOF LEFT JOIN adj_factor_cum f ON x.entity_id = f.entity_id AND x.date >= f.ex_date
        ), b AS (
            SELECT a.*, d.run_l d_run FROM a
            ASOF LEFT JOIN div_factor_cum d ON a.entity_id = d.entity_id AND a.date >= d.ex_date
        )
        SELECT b.* EXCLUDE (f_run, d_run),
               exp(coalesce(ft.tot_l, 0) - coalesce(b.f_run, 0)) cum_price_factor,
               exp(coalesce(dt.tot_l, 0) - coalesce(b.d_run, 0)) cum_div_factor
          FROM b
          LEFT JOIN (SELECT DISTINCT entity_id, tot_l FROM adj_factor_cum) ft ON ft.entity_id = b.entity_id
          LEFT JOIN (SELECT DISTINCT entity_id, tot_l FROM div_factor_cum) dt ON dt.entity_id = b.entity_id
        """)
        sq(f"""
        CREATE OR REPLACE TABLE {t}_adj AS
        SELECT *, open * cum_price_factor adj_open, high * cum_price_factor adj_high,
               low * cum_price_factor adj_low, close * cum_price_factor adj_close,
               volume / cum_price_factor adj_volume,
               close * cum_price_factor * cum_div_factor tr_close
          FROM {t}_adj
        """)

    # primary series: one line per exchange (PICK_ORDER), NSE row when the entity traded on NSE that day, else BSE
    ranked = {t: f"SELECT *, row_number() OVER (PARTITION BY entity_id, date ORDER BY {PICK_ORDER.format(venue=v)}) rn "
                 f"FROM {t}_adj WHERE entity_id IS NOT NULL AND {NOT_ENTITLEMENT}"
              for t, v in VENUE.items()}
    sq(f"""
    CREATE OR REPLACE TABLE px_daily AS
    WITH n AS ({ranked['px_nse']}),
         b AS ({ranked['px_bse']})
    SELECT 'NSE' exch, entity_id, date, isin, symbol, series AS segment, open, high, low, close, volume,
           value_inr, deliverable_qty, delivery_pct, cum_price_factor, cum_div_factor,
           adj_open, adj_high, adj_low, adj_close, adj_volume, tr_close,
           concat_ws(';', CASE WHEN close > high + 1e-6 THEN 'close_gt_high' END,
                     CASE WHEN close < low - 1e-6 THEN 'close_lt_low' END,
                     CASE WHEN open > high + 1e-6 THEN 'open_gt_high' END,
                     CASE WHEN open < low - 1e-6 THEN 'open_lt_low' END,
                     CASE WHEN low > high + 1e-6 THEN 'low_gt_high' END,
                     CASE WHEN open <= 0 THEN 'open_nonpos' END,
                     CASE WHEN value_inr <= 0 THEN 'value_nonpos' END) quality_flag
      FROM n WHERE rn = 1
    UNION ALL
    SELECT 'BSE', b.entity_id, b.date, b.isin, b.symbol, b.sc_group, b.open, b.high, b.low, b.close, b.volume,
           b.value_inr, b.deliverable_qty, b.delivery_pct, b.cum_price_factor, b.cum_div_factor,
           b.adj_open, b.adj_high, b.adj_low, b.adj_close, b.adj_volume, b.tr_close,
           concat_ws(';', CASE WHEN b.close > b.high + 1e-6 THEN 'close_gt_high' END,
                     CASE WHEN b.close < b.low - 1e-6 THEN 'close_lt_low' END,
                     CASE WHEN b.open > b.high + 1e-6 THEN 'open_gt_high' END,
                     CASE WHEN b.open < b.low - 1e-6 THEN 'open_lt_low' END,
                     CASE WHEN b.low > b.high + 1e-6 THEN 'low_gt_high' END,
                     CASE WHEN b.open <= 0 THEN 'open_nonpos' END,
                     CASE WHEN b.value_inr <= 0 THEN 'value_nonpos' END)
      FROM b WHERE rn = 1
       AND NOT EXISTS (SELECT 1 FROM n WHERE n.entity_id = b.entity_id AND n.date = b.date AND n.rn = 1)
    """)
    sq("""
    CREATE OR REPLACE TABLE entity AS
    SELECT entity_id, min(date) first_date, max(date) last_date, count(*) n_days,
           arg_max(isin, date) latest_isin, arg_max(symbol, date) latest_symbol,
           bool_or(exch = 'NSE') on_nse, bool_or(exch = 'BSE') bse_only_days
      FROM px_daily GROUP BY 1
    """)

    # ---------------- F11: delisting events ----------------
    # Every entity that stopped trading at least 60 days before the snapshot's last session gets
    # one row. exit_kind is evidence-based only (checker defect 5), using evidence held at or
    # before the last trade date - never a future action:
    #   merger:    amalgamation/merger restructure action with ex_date <= last_trade_date
    #              (within the prior year). HDFC has NO such row in held corp actions, so it is
    #              not labelled merger here.
    #   voluntary: delisting action text (voluntary/delisting) with ex_date <= last_trade_date.
    #   suspended: held BSE master status Suspended and not Delisted.
    #   unknown_exit: none of the above. BSE status 'Delisted' alone does not distinguish a
    #              merger from a voluntary delisting (HDFC is 'Delisted'), so no guess is made:
    #              terminal_price/terminal_tr_close stay NULL with a terminal_reason. For the
    #              evidenced kinds terminal_price is the last traded close (merger swap
    #              consideration is not in held data and is not invented).
    has_bse_master = sq("SELECT 1 FROM information_schema.tables WHERE table_name = 'bse_master'").fetchone()
    status_cte = ("st AS (SELECT substr(isin, 1, 7) eid, string_agg(DISTINCT status, ',') statuses "
                  "FROM bse_master WHERE isin IS NOT NULL AND status IS NOT NULL GROUP BY 1)"
                  if has_bse_master else "st AS (SELECT CAST(NULL AS VARCHAR) eid, CAST(NULL AS VARCHAR) statuses WHERE FALSE)")
    has_raw = sq("SELECT 1 FROM information_schema.tables WHERE table_name = 'corp_action_raw'").fetchone()
    vol_exists = ("EXISTS (SELECT 1 FROM corp_action_raw v "
                  "WHERE v.entity_id = l.entity_id "
                  "AND CAST(v.ex_date AS DATE) BETWEEN l.last_trade_date - INTERVAL 365 DAY "
                  "AND l.last_trade_date "
                  "AND (lower(v.text) LIKE '%voluntar%delist%' OR lower(v.text) LIKE '%delisting%'))"
                  if has_raw else "FALSE")
    sq(f"""
    CREATE OR REPLACE TABLE delisting_events AS
    WITH {status_cte},
    lastpx AS (
        SELECT entity_id, arg_max(isin, date) isin, arg_max(symbol, date) symbol,
               max(date) last_trade_date, arg_max(close, date) last_close,
               arg_max(tr_close, date) last_tr_close
          FROM px_daily GROUP BY 1
    ),
    evid AS (
        SELECT l.*,
               EXISTS (SELECT 1 FROM corp_action c
                        WHERE c.entity_id = l.entity_id AND c.kind = 'restructure'
                          AND CAST(c.ex_date AS DATE) BETWEEN l.last_trade_date - INTERVAL 365 DAY
                                                          AND l.last_trade_date
                          AND (c.params LIKE '%amalgamation%' OR c.params LIKE '%merger%'
                               OR lower(c.text) LIKE '%amalgamation%' OR lower(c.text) LIKE '%merger%')) AS is_merger,
               {vol_exists} AS is_voluntary
          FROM lastpx l
         WHERE l.last_trade_date <= (SELECT max(date) FROM px_daily) - INTERVAL 60 DAY
    )
    SELECT e.entity_id, e.isin, e.symbol, e.last_trade_date,
           CASE WHEN e.is_merger THEN 'merger'
                WHEN e.is_voluntary THEN 'voluntary'
                WHEN coalesce(s.statuses, '') LIKE '%Suspended%' AND coalesce(s.statuses, '') NOT LIKE '%Delisted%'
                     THEN 'suspended'
                ELSE 'unknown_exit' END AS exit_kind,
           CASE WHEN e.is_merger OR e.is_voluntary
                     OR (coalesce(s.statuses, '') LIKE '%Suspended%' AND coalesce(s.statuses, '') NOT LIKE '%Delisted%')
                THEN e.last_close END AS terminal_price,
           CASE WHEN e.is_merger OR e.is_voluntary
                     OR (coalesce(s.statuses, '') LIKE '%Suspended%' AND coalesce(s.statuses, '') NOT LIKE '%Delisted%')
                THEN e.last_tr_close END AS terminal_tr_close,
           CASE WHEN e.is_merger THEN 'merger/amalgamation corporate action on or before last trade in held data'
                WHEN e.is_voluntary THEN 'delisting corporate action on or before last trade in held data'
                WHEN coalesce(s.statuses, '') LIKE '%Suspended%' AND coalesce(s.statuses, '') NOT LIKE '%Delisted%'
                     THEN 'held BSE master status Suspended'
                ELSE 'no merger/voluntary evidence at or before last trade in held data; '
                     'BSE Delisted status alone does not distinguish merger from voluntary delisting'
           END AS terminal_reason,
           'px_daily:' || e.entity_id || ':' || CAST(e.last_trade_date AS VARCHAR) AS src_row
      FROM evid e
      LEFT JOIN st s ON s.eid = e.entity_id
    """)
    sq("CREATE OR REPLACE TABLE trading_calendar AS "
       "SELECT exch, date FROM px_daily GROUP BY 1, 2")
    if not sq("SELECT 1 FROM information_schema.tables WHERE table_name = 'isin_entity'").fetchone():
        # Silo builds have no research tables yet: priced ISINs only. The assembly's
        # add_isin_entity replaces this with the full every-ISIN map.
        sq("CREATE OR REPLACE TABLE isin_entity AS "
           "SELECT DISTINCT isin, entity_id FROM px_daily WHERE entity_id IS NOT NULL AND isin IS NOT NULL")

    # ---------------- step 6: report ----------------
    rep = {}
    rep["built_at"] = datetime.now().isoformat(timespec="seconds")
    rep["source_db"] = str(cfg.DB_PATH)
    for t in ("px_nse", "px_bse", "px_daily", "entity", "corp_action", "adj_factor", "div_factor", "unexplained_jumps"):
        rep[f"rows_{t}"] = sq(f"SELECT count(*) FROM {t}").fetchone()[0]
    rep["nse_rows_unmapped"] = sq("SELECT count(*) FROM px_nse WHERE entity_id IS NULL").fetchone()[0]
    rep["bse_rows_unmapped"] = sq("SELECT count(*) FROM px_bse WHERE entity_id IS NULL").fetchone()[0]
    rep["actions_by_kind_status"] = sq("SELECT kind, factor_status, count(*) FROM corp_action GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
    rep["cap_actions_bad_residual"] = sq("""SELECT count(*) FROM corp_action WHERE kind IN ('split','bonus','consolidation')
                                             AND abs(residual) >= 0.35""").fetchone()[0]
    rep["jumps_inferred"] = int(len(inferred))
    rep["jumps_unexplained_no_clean_ratio"] = int(jumps["clean_ratio"].isna().sum())
    rep["residual_big_moves_after_adjustment"] = sq("""
        WITH d AS (SELECT entity_id, date, adj_close / lag(adj_close) OVER (PARTITION BY entity_id ORDER BY date) r
                     FROM px_daily)
        SELECT count(*) FROM d WHERE r < 0.6 OR r > 1.7""").fetchone()[0]
    rep["entities"] = sq("SELECT count(*), sum(CASE WHEN on_nse THEN 1 ELSE 0 END) FROM entity").fetchone()
    rep["rows_delisting_events"] = sq("SELECT count(*) FROM delisting_events").fetchone()[0]
    rep["rows_corp_action_exceptions"] = sq("SELECT count(*) FROM corp_action_exceptions").fetchone()[0]
    rep["delisting_by_kind"] = sq("SELECT exit_kind, count(*) FROM delisting_events GROUP BY 1 ORDER BY 1").fetchall()
    rep["rows_quality_flagged"] = sq("SELECT count(*) FROM px_daily WHERE quality_flag <> ''").fetchone()[0]
    # F15 freshness: master sizes and the raw master files' mtimes, so a stale-master build
    # (the 937,671 unmapped NSE rows of 2026-12-08) is visible in the report, not silent.
    for t in ("nse_master", "bse_master"):
        if sq(f"SELECT 1 FROM information_schema.tables WHERE table_name = '{t}'").fetchone():
            rep[f"rows_{t}"] = sq(f"SELECT count(*) FROM {t}").fetchone()[0]
    rep["master_files"] = {Path(f).name: datetime.fromtimestamp(Path(f).stat().st_mtime).isoformat(timespec="seconds")
                           for f in sorted(glob.glob(str(RAW / "masters" / "*")))}
    if sq("SELECT 1 FROM information_schema.tables WHERE table_name = 'missing_nse_sessions'").fetchone():
        rep["nse_sessions_still_missing"] = [str(r[0])[:10] for r in
                                             sq("SELECT date FROM missing_nse_sessions ORDER BY 1").fetchall()]
    sq("CREATE OR REPLACE TABLE truth_report AS SELECT * FROM (SELECT ?::VARCHAR AS report_json)", [json.dumps(rep, default=str)])
    _add_audit_trail(con, run.run_id)
    run.finish(con)
    # build_run itself carries both audit columns (after finish: its INSERT fixes 14 columns).
    sq("ALTER TABLE build_run ADD COLUMN IF NOT EXISTS src_row VARCHAR")
    sq("UPDATE build_run SET src_row = 'build_run:' || run_id WHERE src_row IS NULL")
    if sources is not None:
        sources.close()
    con.close()
    return rep


KEEP = 7   # dated snapshots kept (PIPELINE_TODO Q2)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", default=date.today().isoformat(), help="snapshot label")
    ap.add_argument("--prices-only", action="store_true", help="skip the research tables (snapshot_research_tables)")
    # W1 silo mode (9 Dec 2026): build only the price tables into a caller-named DuckDB file.
    # The assembly swaps these tables into the dated snapshot; names/columns are unchanged
    # (run_id/src_row/quality_flag added) so no reader changes.
    ap.add_argument("--silo", choices=["prices"], help="build only this silo into --out")
    ap.add_argument("--out", help="silo output DuckDB path (required with --silo)")
    ap.add_argument("--symbols", help="comma-separated symbols to keep (dry-run slice)")
    ap.add_argument("--date-from", help="first px date to keep (dry-run slice)")
    ap.add_argument("--date-to", help="last px date to keep (dry-run slice)")
    ap.add_argument("--copy-sources", action="store_true",
                    help="copy SQLite sources through Python sqlite3 (native=False) instead of DuckDB's sqlite extension; "
                         "needed when the extension loads but breaks on a source view (EI shareholding LIKE -> ~~ pushdown, T-307)")
    args = ap.parse_args()
    if args.silo:
        if not args.out:
            ap.error("--silo needs --out <path>")
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)
        rep = build(out, symbols=[s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None,
                    date_from=args.date_from, date_to=args.date_to)
        print(json.dumps(rep, indent=1, default=str))
        print(f"silo prices: {out}")
        return
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    out = SNAP_DIR / f"truth_{args.date}.duckdb"
    tmp = SNAP_DIR / f"truth_{args.date}.duckdb.building"   # renamed only when complete: readers never see a half file
    tmp.unlink(missing_ok=True)
    t0 = datetime.now()
    rep = build(tmp, native=False if args.copy_sources else None)
    if not args.prices_only:
        from reality_engine.scripts.snapshot_research_tables import add_research_tables
        con = duckdb.connect(str(tmp))
        con.execute("SET memory_limit='4GB'")
        con.execute(f"SET temp_directory='{(SNAP_DIR / 'duckdb_tmp').as_posix()}'")
        research = add_research_tables(con, native=False if args.copy_sources else None)
        rep["research_tables"] = len(research)
        rep["research_count_fail"] = [r[0] for r in research if r[4] is False]
        rep["research_time_unparsed"] = [r[0] for r in research if r[7]]
        con.execute("CREATE OR REPLACE TABLE snapshot_meta AS SELECT ?::VARCHAR snapshot_date, ?::TIMESTAMP built_from, "
                    "now()::TIMESTAMP built_to, ?::VARCHAR report_json",
                    [args.date, t0, json.dumps(rep, default=str)])
        con.close()
    out.unlink(missing_ok=True)
    tmp.rename(out)
    old = sorted(SNAP_DIR.glob("truth_????-??-??.duckdb"))[:-KEEP]
    for f in old:
        f.unlink()
    rep["removed_old_snapshots"] = [f.name for f in old]
    print(json.dumps(rep, indent=1, default=str))
    print(f"snapshot: {out}")


if __name__ == "__main__":
    main()
