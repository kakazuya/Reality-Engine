"""Silo C (W1, T-271): holdings, insider and labels snapshot tables.

Builds ONE new DuckDB file owning only Silo C tables: company_industry (canonical labels),
insider_trades_v2 (canonical PIT insider; the table ``info_speed.canonical_insider_events``
reads), shp_index_clean + shp_index_events, reg30_entity_map, symbol_isin_history,
corporate_action_known_at, bse_insider_known_at, corrected copies/fix tables for the small
equity_intelligence.db market tables (F26/F30), and build_run. Existing table/column names
are kept; columns are only added. Every row carries run_id and src_row.

    python -m reality_engine.research.silo_holdings --silo holdings \
        --out D:/RealityEngine/rebuild_2026-12/holdings_2026-12-09/silo.duckdb \
        [--snapshot <truth.duckdb>] [--data-dir <sqlite stores>] [--limit-entities N]

Phase 1 (no full build): --limit-entities proves the transform end to end on a slice.
The 57 GB equity_intelligence.db is never rewritten: only corrected COPIES of small/medium
tables and keyed fix tables for the large ones are written here.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.research.build_run import BuildRun

SILO_NAME = "holdings"
OWNED_TABLES = ["company_industry", "unlabelled_entities", "insider_trades_v2", "insider_unresolved", "shp_index_clean", "shp_index_events",
                "reg30_entity_map", "reg30_announcements", "symbol_isin_history", "corporate_action_known_at",
                "bse_insider_known_at", "policy_events_reject"]
BSE_DEPOSITORY_KEY = "Date of credit/debit of shares in depository account/ transfer of physical shares"
# PIT lag for BSE insider rows (W1 r6b, 10 Dec 2026): BSE raw holds only the depository
# credit/debit (trade) date, not the exchange dissemination time. SEBI PIT Reg 7(2) allows
# 2 trading days to the company plus 2 to the exchange; +1 business day covers exchange
# holidays. So a BSE row is served from depository date + 5 business days (IST EOD), the
# latest legal disclosure bound, never the trade date itself (which would look ahead).
BSE_DISCLOSURE_LAG_BDAYS = 5
EQUITY_ISIN_RE = r"^IN[E9F][A-Z0-9]{9}$"

# Canonical sector taxonomy: the Title-Case NSE sector list already held in company_industry
# (upper-case key -> canonical form). Generic labels are "no label" per decision 8.
CANONICAL_SECTORS = {
    "CAPITAL GOODS": "Capital Goods", "FINANCIAL SERVICES": "Financial Services",
    "FAST MOVING CONSUMER GOODS": "Fast Moving Consumer Goods", "CHEMICALS": "Chemicals",
    "HEALTHCARE": "Healthcare", "SERVICES": "Services", "CONSUMER DURABLES": "Consumer Durables",
    "INFORMATION TECHNOLOGY": "Information Technology", "TEXTILES": "Textiles",
    "CONSUMER SERVICES": "Consumer Services",
    "AUTOMOBILE AND AUTO COMPONENTS": "Automobile and Auto Components",
    "AUTOMOBILE": "Automobile and Auto Components", "REALTY": "Realty", "CONSTRUCTION": "Construction",
    "METALS & MINING": "Metals & Mining", "MEDIA ENTERTAINMENT & PUBLICATION": "Media Entertainment & Publication",
    "OIL GAS & CONSUMABLE FUELS": "Oil Gas & Consumable Fuels",
    "OIL, GAS & CONSUMABLE FUELS": "Oil Gas & Consumable Fuels",
    "CONSTRUCTION MATERIALS": "Construction Materials", "POWER": "Power",
    "FOREST MATERIALS": "Forest Materials", "TELECOMMUNICATION": "Telecommunication",
    "UTILITIES": "Utilities", "HEALTHCARE SERVICES": "Healthcare",
    "CONSUMER GOODS": "Fast Moving Consumer Goods",
    # T-271 R6 (fetched master 2026-12-09): raw variants held in
    # bse_industry_master_2026-12-09.csv. Comma variants ("Media, Entertainment &",
    # "Oil, Gas &") collapse to the comma-free keys via canonical_sector normalisation.
    "IT": "Information Technology", "METALS": "Metals & Mining",
    "INDUSTRIAL MANUFACTURING": "Capital Goods",
}
# Fetched raw inputs (T-290, under D:/RealityEngine/raw/raw_market). The BSE master is the
# default when present; an explicit --bse-industry-master always wins.
DEFAULT_BSE_INDUSTRY_MASTER_CSV = Path(
    "D:/RealityEngine/raw/raw_market/bse_industry/bse_industry_master_2026-12-09.csv")
DEFAULT_NSE_ANNOUNCEMENTS_DIR = Path("D:/RealityEngine/raw/raw_market/nse_announcements")
# BSE industry-text -> canonical sector, used ONLY as the master loader's fallback when the
# CSV sector string is blank/generic (not for AR segment labels). Order = precedence.
BSE_INDUSTRY_SECTOR = [
    (r"bank|financ|insurance|nbfc|housing finance|lending|investment|stockbrok|capital market", "Financial Services"),
    (r"pharma|biotech|health|hospital|drug|clinic", "Healthcare"),
    (r"\bit\b|software|computers|information technology", "Information Technology"),
    (r"cement", "Construction Materials"),
    (r"auto|vehicle|motor|tyre|tire", "Automobile and Auto Components"),
    (r"steel|metal|mining|aluminium|aluminum|ferrous", "Metals & Mining"),
    (r"oil|gas|petroleum|fuel|refiner", "Oil Gas & Consumable Fuels"),
    (r"power|electricity|energy", "Power"),
    (r"textile|garment|apparel|fabric", "Textiles"),
    (r"chem|fertili[sz]er|pesticide", "Chemicals"),
    (r"realty|real estate", "Realty"),
    (r"construction|infrastructure|infra\b|civil construction|residential.*projects", "Construction"),
    (r"film|media|broadcast|entertainment|publishing|advertising", "Media Entertainment & Publication"),
    (r"telecom", "Telecommunication"),
    (r"hotel|restaurant|tour|travel|leisure|education|hospitality", "Consumer Services"),
    (r"food|fmcg|beverage|sugar|dairy|brewer|distiller|tobacco|cigarette|tea|coffee",
     "Fast Moving Consumer Goods"),
    (r"consumer durable|jewell|gems|watch|appliance|consumer electronics|footwear|furniture",
     "Consumer Durables"),
    (r"industrial|electrical equipment|capital goods|engineering|machinery|equipment|aerospace|defen[cs]e",
     "Capital Goods"),
]
GENERIC_LABELS = {"", "OTHER", "GENERAL DIVERSIFIED", "UNCLASSIFIED", "DIVERSIFIED",
                  "INDUSTRIAL PRODUCTS", "TRADING & DISTRIBUTORS", "MISCELLANEOUS"}
# Top segment keyword -> canonical sector (decision 8: our own label from segment revenue first).
SEGMENT_SECTOR = [
    (r"bank|financ|insurance|nbfc|housing finance|lending|investment", "Financial Services"),
    (r"pharma|health|hospital|drug|clinic", "Healthcare"),
    (r"\bit\b|software|information technology|digital service", "Information Technology"),
    (r"cement", "Construction Materials"),
    (r"auto|vehicle|motor", "Automobile and Auto Components"),
    (r"steel|metal|mining|aluminium|aluminum", "Metals & Mining"),
    (r"oil|gas|petroleum|fuel", "Oil Gas & Consumable Fuels"),
    (r"power|electricity|energy", "Power"),
    (r"textile|garment|apparel|fabric", "Textiles"),
    (r"chem", "Chemicals"),
    (r"realty|real estate|construction|infrastructure|infra\b", "Construction"),
    (r"media|broadcast|entertainment|publishing", "Media Entertainment & Publication"),
    (r"telecom", "Telecommunication"),
    (r"food|consumer|fmcg|beverage", "Fast Moving Consumer Goods"),
    (r"capital goods|engineering|machinery|equipment", "Capital Goods"),
]
OPEN_MARKET_MODES = {"MARKET PURCHASE", "MARKET SALE"}
FINANCIAL_TAXONOMIES = {"BANKING", "NBFC", "INSURANCE", "HOUSING FINANCE"}


def segment_sector_of(text) -> str | None:
    """Canonical sector mapped from one segment/industry text; None when unmapped."""
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return None
    for pat, sector in SEGMENT_SECTOR:
        if re.search(pat, str(text), re.I):
            return sector
    return None


def taxonomy_known_at(frame: pd.DataFrame) -> pd.DataFrame:
    """R1: earliest results_key filing date per entity among FINANCIAL-taxonomy rows only.

    The taxonomy-derived label (Financial Services) is evidence only from a BANKING/NBFC/
    INSURANCE/HOUSING FINANCE filing; an earlier INDAS filing of the same entity is not
    evidence for that label (18/25 taxonomy ISINs looked ahead ~1y under the unfiltered
    min, e.g. HDFC INE001A01036: overall 2019-01-24 vs financial 2020-01-28).
    Frame needs ent, taxonomy, known_at_utc. Returns ent, taxonomy_known_at.
    """
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["ent", "taxonomy_known_at"])
    f = frame.copy()
    f["ent"] = f["ent"].astype(str)
    f["known_at_utc"] = pd.to_datetime(f["known_at_utc"], errors="coerce")
    fin = f[f["taxonomy"].astype(str).str.upper().isin(FINANCIAL_TAXONOMIES)].dropna(subset=["known_at_utc"])
    if fin.empty:
        return pd.DataFrame(columns=["ent", "taxonomy_known_at"])
    return fin.groupby("ent", as_index=False)["known_at_utc"].min().rename(columns={"known_at_utc": "taxonomy_known_at"})


def bse_kw_known_at(frame: pd.DataFrame, sector_by_isin: dict) -> pd.DataFrame:
    """R1: earliest board_meeting date per ISIN whose industry maps to the chosen sector.

    Same latent pattern as taxonomy: the unfiltered per-ISIN min can predate the first
    filing that actually carries the keyword supporting the label. Frame needs isin,
    industry, known_at_utc. Returns isin, bse_kw_known_at.
    """
    cols = ["isin", "bse_kw_known_at"]
    if frame is None or frame.empty:
        return pd.DataFrame(columns=cols)
    f = frame.copy()
    f["known_at_utc"] = pd.to_datetime(f["known_at_utc"], errors="coerce")
    f = f.dropna(subset=["known_at_utc"])
    f["mapped"] = f["industry"].map(segment_sector_of)
    f["chosen"] = f["isin"].astype(str).map(sector_by_isin)
    hit = f[f["mapped"].notna() & (f["mapped"] == f["chosen"])]
    if hit.empty:
        return pd.DataFrame(columns=cols)
    return hit.groupby(hit["isin"].astype(str), as_index=False)["known_at_utc"].min().rename(
        columns={"known_at_utc": "bse_kw_known_at"})


def canonical_sector(value) -> str | None:
    """Canonical Title-Case sector for one raw label; None for blank/generic (decision 8).

    Normalisation (R6): upper-case, punctuation (commas etc.) -> space, collapse spaces, so
    'Media, Entertainment & Publication' and 'MEDIA ENTERTAINMENT & PUBLICATION' share one key.
    """
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    key = re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9&]+", " ", str(value).upper())).strip()
    if key in GENERIC_LABELS or key.startswith("OTHER "):
        return None
    return CANONICAL_SECTORS.get(key)


def bse_industry_sector_of(text) -> str | None:
    """Canonical sector from one BSE-master industry/group text; None when unmapped (R6)."""
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return None
    for pat, sector in BSE_INDUSTRY_SECTOR:
        if re.search(pat, str(text), re.I):
            return sector
    return None


def default_bse_industry_master(explicit=None) -> Path | None:
    """R6: explicit --bse-industry-master wins; else the fetched master CSV when present."""
    if explicit is not None:
        return Path(explicit)
    return DEFAULT_BSE_INDUSTRY_MASTER_CSV if DEFAULT_BSE_INDUSTRY_MASTER_CSV.is_file() else None


def normalize_person(name) -> str:
    """Upper-case, whitespace-collapsed person name (F10 dedup key). Blank/NULL/'-'
    (506 held BSE rows carry NULL person_name in EI, no name in raw) -> 'UNKNOWN'
    sentinel so live person_norm is never blank (F10); person_raw stays NULL."""
    if name is None or (isinstance(name, float) and np.isnan(name)):
        return "UNKNOWN"
    s = re.sub(r"\s+", " ", str(name)).strip().upper()
    return s if s and s != "-" else "UNKNOWN"


def parse_date_mixed(value):
    """Parse listing/depository dates in held formats; NaT when unparseable."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return pd.NaT
    s = str(value).strip()
    if not s or s == "-":
        return pd.NaT
    ts = pd.to_datetime(s, format="%d-%b-%Y", errors="coerce")
    if pd.isna(ts):
        ts = pd.to_datetime(s, format="%m/%d/%Y %I:%M:%S %p", errors="coerce")
    if pd.isna(ts):
        ts = pd.to_datetime(s, errors="coerce", dayfirst=True)
    return ts


MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"])}


def parse_policy_date(value):
    """D7: parse every effective_date format held in policy_events; (date, format) or (NaT, None).

    Formats found in the held data (2026-12-09 inventory): ISO date/datetime, YYYY-MM,
    dotted DD.MM.YYYY, month-name YYYY, FY ranges ('2019-2020', '2026 - 27', 'FY2022-23',
    'financial year 2019-20', '2020-21 (BE)', 'FY24') -> FY start 1 Apr of first year.
    Free text with no date ('date of assent...', 'next year') returns NaT -> reject table.
    """
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return pd.NaT, None
    s = str(value).strip()
    if not s:
        return pd.NaT, None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return pd.Timestamp(int(m.group(1)), int(m.group(2)), int(m.group(3))), "iso_date"
    m = re.match(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})", s)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        for day, mon in ((a, b), (b, a)):  # held values include both DD.MM.YYYY and swapped rows
            try:
                return pd.Timestamp(y, mon, day), "dotted_dmy"
            except ValueError:
                continue
        return pd.NaT, None
    m = re.search(r"(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{4})", s, re.I)
    if m:
        return pd.Timestamp(int(m.group(2)), MONTHS[m.group(1).lower()], 1), "month_name"
    m = re.match(r"(\d{4})-(\d{2})(?!\d)", s)
    if m and not re.match(r"\d{4}-\d{4}", s) and 1 <= int(m.group(2)) <= 12:
        return pd.Timestamp(int(m.group(1)), int(m.group(2)), 1), "yyyy_mm"
    m = re.search(r"(?:fy|financial year|tax year|assessment year)?\s*(20\d{2})\s*[-–]\s*(\d{2,4})", s, re.I)
    if m:
        return pd.Timestamp(int(m.group(1)), 4, 1), "fy_range_start"
    m = re.search(r"\bfy\s?(\d{2})\b", s, re.I)
    if m:
        return pd.Timestamp(2000 + int(m.group(1)), 4, 1), "fy_short"
    m = re.search(r"\bby\s+(20\d{2})\b", s, re.I)
    if m:
        return pd.Timestamp(int(m.group(1)), 1, 1), "by_year"
    return pd.NaT, None


def corporate_action_known_at_utc(broadcast_date, fetched_at=None):
    """F21 parse for silo A (prices) to call: broadcast_date -> UTC end-of-day bound.

    Held corporate_actions.broadcast_date is 100% NULL in equity_intelligence.db (checked
    2026-12-09), so this returns NaT for those rows instead of inventing a date; when a
    broadcast_date exists it is treated as known at end of that IST day (conservative,
    never same-day leakage). Series in -> Series out; scalars in -> Timestamp out.
    """
    scalar = not hasattr(broadcast_date, "__len__") or isinstance(broadcast_date, str)
    s = pd.to_datetime(pd.Series([broadcast_date] if scalar else list(broadcast_date)), errors="coerce")
    out = s.dt.normalize() + pd.Timedelta(hours=18, minutes=29, seconds=59)
    out = out.where(s.notna(), pd.NaT)
    return out.iloc[0] if scalar else out


def parse_bse_insider_known_at_utc(raw_json):
    """F21: depository credit/debit date inside bse_insider.raw_json -> known_at_utc (IST EOD).

    The JSON key held on disk is BSE_DEPOSITORY_KEY with M/D/YYYY values. This is the trade
    credit date, the earliest PIT bound held; precision is 'day', never intraday-invented.
    """
    if raw_json is None or (isinstance(raw_json, float) and np.isnan(raw_json)):
        return pd.NaT
    try:
        obj = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
    except (ValueError, TypeError):
        return pd.NaT
    ts = parse_date_mixed(obj.get(BSE_DEPOSITORY_KEY)) if isinstance(obj, dict) else pd.NaT
    if pd.isna(ts):
        return pd.NaT
    return pd.Timestamp(ts).normalize() + pd.Timedelta(hours=18, minutes=29, seconds=59)


def normalize_insider_transaction_type(value):
    """Canonical insider side: any-case BUY -> 'Buy', SELL -> 'Sell' (audit_02 HIGH).

    BSE v2 rows carry upper-case 'BUY'/'SELL' while NSE/XBRL carry 'Buy'/'Sell';
    consumers matching 'Buy' exactly (dedup key, value_signed_clean sign,
    forward-store load_insider) dropped or mis-signed every BSE buy. Other
    sides (PLEDGE/REVOKE/OTHER/pledge ...) keep their held spelling.
    """
    try:
        if pd.isna(value):
            return value
    except (TypeError, ValueError):
        pass
    s = str(value).strip()
    upper = s.upper()
    if upper == "BUY":
        return "Buy"
    if upper == "SELL":
        return "Sell"
    return s


def normalize_insider_transaction_types(frame: pd.DataFrame) -> pd.DataFrame:
    """Copy of `frame` with transaction_type sides normalised (see above)."""
    out = frame.copy()
    if "transaction_type" in out.columns:
        out["transaction_type"] = out["transaction_type"].map(normalize_insider_transaction_type)
    return out


def bse_insider_known_at_map(bi: pd.DataFrame) -> dict:
    """src_row -> served known_at_utc for parsed bse_insider rows, keyed 'bse:' + src_row.

    Value = depository date + BSE_DISCLOSURE_LAG_BDAYS business days, IST EOD (naive UTC).

    bse_insider_known_at.src_row is '<file>:<line_no>'; EI insider_trades_v2
    BSE source_key (silo v2b src_row) is 'bse:<file>:<line_no>', so the map is
    keyed by 'bse:' + src_row (the bare src_row is kept as a second key).
    Rows whose depository date did not parse (known_at NaT) are omitted.
    """
    if bi is None or bi.empty or "known_at_utc" not in bi.columns or "src_row" not in bi.columns:
        return {}
    known = pd.to_datetime(bi["known_at_utc"], errors="coerce")
    if getattr(known.dtype, "tz", None) is not None:
        known = known.dt.tz_convert("UTC").dt.tz_localize(None)
    # Serve from the latest legal disclosure bound, not the trade date (see
    # BSE_DISCLOSURE_LAG_BDAYS); the bse_insider_known_at table keeps the raw date.
    known = known.where(known.isna(), known.dt.normalize() + pd.offsets.BDay(BSE_DISCLOSURE_LAG_BDAYS)
                        + pd.Timedelta(hours=18, minutes=29, seconds=59))
    out: dict = {}
    for src, ts in zip(bi["src_row"].astype(str), known):
        if pd.isna(ts):
            continue
        out["bse:" + src] = ts
        out.setdefault(src, ts)
    return out


def fill_bse_insider_known_at(v2b: pd.DataFrame, known_map: dict) -> pd.DataFrame:
    """Fill NULL known_at_utc in BSE v2 rows from `known_map`; never overwrite.

    Existing non-null values are preserved verbatim. Lookup tries the v2b
    src_row as held ('bse:<file>:<line_no>') and 'bse:' + src_row, so both
    prefixed EI source_keys and bare file:line keys resolve. Filled values
    keep the naive-UTC IST-EOD convention of parse_bse_insider_known_at_utc.
    """
    out = v2b.copy()
    if out.empty or "known_at_utc" not in out.columns or "src_row" not in out.columns or not known_map:
        return out
    known = pd.to_datetime(out["known_at_utc"], errors="coerce")
    if getattr(known.dtype, "tz", None) is not None:
        known = known.dt.tz_convert("UTC").dt.tz_localize(None)
    filled = known.copy()
    for pos, src in enumerate(out["src_row"].astype(str)):
        if pd.notna(known.iloc[pos]):
            continue
        cand = known_map.get(src)
        if cand is None:
            cand = known_map.get("bse:" + src)
        if cand is not None and pd.notna(cand):
            filled.iloc[pos] = cand
    out["known_at_utc"] = filled
    return out


def resolve_insider_entities(ins: pd.DataFrame, windows: pd.DataFrame) -> pd.DataFrame:
    """Symbol -> (isin, entity_id) for insider rows (F05).

    NSE overwrites ``symbol`` with the CURRENT ticker on renames, so a date-windowed join
    drops pre-rename rows. Rule: if a symbol ever mapped to more than one entity (issuer
    prefix), window strictly (reused symbols only); otherwise resolve to that symbol's sole
    entity, picking the ISIN window containing the trade day, else the latest window.
    ``windows`` needs symbol, isin, first_date, last_date. Adds isin_resolved, entity_id,
    resolve_rule. Input needs symbol + known_at_utc.
    """
    out = ins.copy()
    w = windows.dropna(subset=["symbol", "isin"]).copy()
    w["entity_id"] = w["isin"].astype(str).str[:7]
    w["first_date"] = pd.to_datetime(w["first_date"], errors="coerce")
    w["last_date"] = pd.to_datetime(w["last_date"], errors="coerce")
    by_symbol: dict[str, list] = {}
    for r in w.itertuples(index=False):
        by_symbol.setdefault(str(r.symbol), []).append(r)
    reused = {s for s, rs in by_symbol.items() if len({str(r.isin)[:7] for r in rs}) > 1}
    days = pd.to_datetime(out["known_at_utc"], utc=True, errors="coerce").dt.tz_convert("Asia/Kolkata").dt.normalize().dt.tz_localize(None)
    isin_arr = np.full(len(out), None, dtype=object)
    rule_arr = np.full(len(out), "unmatched", dtype=object)
    day_vals = days.to_numpy(dtype="datetime64[ns]")
    for pos, sym in enumerate(out["symbol"].astype(str).to_numpy()):
        cand = by_symbol.get(sym)
        if not cand:
            continue
        day = day_vals[pos]
        inside = [c for c in cand if not pd.isna(c.first_date) and not pd.isna(c.last_date)
                  and not pd.isna(day) and c.first_date <= pd.Timestamp(day) <= c.last_date]
        if sym in reused:
            if inside:
                pick, rule = inside[0], "reused_window"
            else:  # D6: no guessing — outside every window the row stays unresolved
                isin_arr[pos] = None
                rule_arr[pos] = "reused_unresolved"
                continue
        elif inside:
            pick, rule = inside[0], "single_entity_window"
        else:
            dated = [c for c in cand if pd.notna(c.last_date)]
            pick = max(dated, key=lambda c: c.last_date) if dated else cand[0]
            rule = "single_entity_latest_isin"
        isin_arr[pos] = str(pick.isin)
        rule_arr[pos] = rule
    out["isin_resolved"] = pd.Series(isin_arr, index=out.index, dtype="string")
    out["entity_id"] = out["isin_resolved"].str[:7]
    out["resolve_rule"] = pd.Series(rule_arr, index=out.index, dtype="string")
    return out


def split_unresolved_insider(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """R3: canonical insider rows must never carry a NULL ISIN.

    Rows whose symbol resolved to no ISIN (~57 full-canon nse_insider rows: symbols in
    no symbol window) move to `insider_unresolved` with a per-row reason derived from
    resolve_rule; the returned canonical frame keeps only ISIN-resolved rows.
    """
    out = df.copy()
    isin = out["isin_resolved"] if "isin_resolved" in out else pd.Series(pd.NA, index=out.index, dtype="string")
    unresolved_mask = isin.isna() | (isin.astype(str).str.strip() == "") | (isin.astype(str) == "<NA>")
    resolved = out[~unresolved_mask].copy()
    unres = out[unresolved_mask].copy()
    rule = unres.get("resolve_rule", pd.Series("", index=unres.index)).astype(str)
    unres["unresolved_reason"] = np.where(
        rule.eq("reused_unresolved"), "reused_symbol_outside_all_windows",
        np.where(rule.eq("unmatched"), "symbol_not_in_any_window", "isin_unresolved"))
    for c, default in (("is_superseded", False), ("superseded_by", pd.NA)):
        if c not in unres.columns:
            unres[c] = default
    return resolved, unres


def validate_insider_values(df: pd.DataFrame) -> pd.DataFrame:
    """F06: flag/replace unit-scale errors vs qty x same-day close. Needs columns
    securities_qty, securities_value, acquisition_mode, close (may be all-NaN).
    Outside 0.2x..5x on open-market rows: value_quarantined=True and
    securities_value_clean = qty x close; the raw value is kept. Non-open-market rows keep
    their value (ESOP/allotment prices legitimately differ from market close)."""
    out = df.copy()
    qty = pd.to_numeric(out.get("securities_qty"), errors="coerce")
    val = pd.to_numeric(out.get("securities_value"), errors="coerce")
    close = pd.to_numeric(out.get("close"), errors="coerce") if "close" in out else pd.Series(np.nan, index=out.index)
    mode = out.get("acquisition_mode", pd.Series("", index=out.index)).astype(str).str.upper().str.strip()
    expected = qty * close
    ratio = (val / qty) / close.where(close > 0)
    bad = mode.isin(OPEN_MARKET_MODES) & qty.gt(0) & close.gt(0) & val.gt(0) & ratio.notna() & ((ratio < 0.2) | (ratio > 5.0))
    out["value_quarantined"] = bad.fillna(False).astype(bool)
    out["securities_value_clean"] = np.where(bad, expected, val)
    out["implied_price"] = val / qty.where(qty > 0)
    out["close_used"] = close
    return out


def dedup_canonical_insider(df: pd.DataFrame) -> pd.DataFrame:
    """F10: cross-feed dedup on person+side+date+value (keep earliest known, mark the rest
    superseded) and revision supersession by prev_app_id chain (XBRL feed)."""
    out = df.copy()
    if "person_norm" not in out.columns:
        out["person_norm"] = out["person_raw"].map(normalize_person) if "person_raw" in out else ""
    else:
        out["person_norm"] = out["person_norm"].fillna(out["person_raw"].map(normalize_person)) if "person_raw" in out else out["person_norm"]
    out["is_superseded"] = out.get("is_superseded", pd.Series(False, index=out.index)).fillna(False).astype(bool)
    out["superseded_by"] = out.get("superseded_by", pd.Series(pd.NA, index=out.index, dtype="string"))
    dkey = pd.to_datetime(out["trade_from"], errors="coerce")
    key = pd.DataFrame({
        "isin": out["isin_resolved"].astype(str), "person": out["person_norm"].astype(str),
        "side": out["transaction_type"].astype(str), "day": dkey.dt.normalize().astype(str),
        "val": pd.to_numeric(out["securities_value_clean"], errors="coerce").round(2).astype(str),
        # R4 residual: acquisition_mode is NOT in the dedup key — the same trade re-filed
        # with a corrected mode is still the same trade (audit_02 key: person+side+date+value).
    })
    order = out.sort_values("known_at_utc", kind="mergesort").index
    key_sorted = key.loc[order]
    dup_mask = key_sorted.duplicated(keep="first")
    if dup_mask.any():
        first_pos = key_sorted.groupby(list(key_sorted.columns), sort=False, dropna=False).head(1).index
        keeper_of: dict[tuple, object] = {}
        karr = key_sorted.to_numpy(dtype=object)
        pos_of = {idx: i for i, idx in enumerate(order)}
        for idx in first_pos:
            keeper_of[tuple(karr[pos_of[idx]].tolist())] = idx
        sup_idx = order[dup_mask.to_numpy()]
        out.loc[sup_idx, "is_superseded"] = True
        out.loc[sup_idx, "superseded_by"] = [str(keeper_of[tuple(key.loc[i].tolist())]) for i in sup_idx]
    # Revision supersession (D4/R4): XBRL rows carry app_id; a filing whose prev_app_id
    # names an earlier app_id supersedes it. PROVEN INERT ON HELD DATA (2026-12-09): both
    # held app_id and prev_app_id are plain VARCHAR digits (no type/format mismatch to
    # fix), but held app_id values are ingest enumerations 1..4970 (snapshot and EI
    # mkt_nse_pit_filings alike), while the 14 distinct prev_app_ids (23520..87968) are
    # genuine NSE application ids of original filings that are not held — e.g. MBEL:
    # app_id='1106', prev_app_id='23520', submission_type='Revision'. Join prev∩app = 0
    # in snapshot and EI; PIT_<id> tokens in xml_url filenames (349 distinct) are also
    # disjoint from every prev id. So the prev path is kept (correct when the original
    # filing is held) and the Revision-key fallback below does the held work (104
    # supersessions in the checker's XBRL reconstruction, C_check_2).
    if "app_id" in out.columns:
        by_app = {str(a): i for i, a in zip(out.index, out["app_id"].astype(str)) if pd.notna(a)}
        for pos, idx in enumerate(out.index):
            prev = out["prev_app_id"].to_numpy(dtype=object)[pos] if "prev_app_id" in out else None
            if prev is not None and pd.notna(prev) and str(prev) in by_app:
                old = by_app[str(prev)]
                if old != idx and not out.at[old, "is_superseded"]:
                    out.loc[old, "is_superseded"] = True
                    out.loc[old, "superseded_by"] = str(idx)
    if "submission_type" in out.columns:
        rev = out["submission_type"].fillna("").astype(str).str.contains("revision", case=False)
        if rev.any():
            skey = pd.DataFrame({"e": out["isin_resolved"].astype(str), "p": out["person_norm"].astype(str),
                                 "s": out["transaction_type"].astype(str),
                                 "d": pd.to_datetime(out["trade_from"], errors="coerce").dt.normalize().astype(str)})
            first_by_key: dict[tuple, object] = {}
            for idx in out.sort_values("known_at_utc", kind="mergesort").index:
                k = tuple(skey.loc[idx].tolist())
                if bool(rev.loc[idx]):
                    old = first_by_key.get(k)
                    if old is not None and old != idx:
                        if not out.at[old, "is_superseded"]:
                            out.loc[old, "is_superseded"] = True
                            out.loc[old, "superseded_by"] = str(idx)
                        # R4 chain: a 2nd revision supersedes the 1st revision, not the
                        # long-superseded original — latest revision becomes the keeper.
                        first_by_key[k] = idx
                    else:
                        first_by_key.setdefault(k, idx)
                else:
                    first_by_key.setdefault(k, idx)
    return out


def is_valid_isin(v) -> bool:
    return isinstance(v, str) and bool(re.match(EQUITY_ISIN_RE, v)) and v != "IN0000000000"


def clean_shp_frame(shp: pd.DataFrame, windows: pd.DataFrame, isin_entity: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """F13: split shp_index into calendar-quarter clean rows (shp_index_clean schema) and
    everything else (shp_index_events: mid-quarter filings + quarantined scale rows).
    ISIN resolved via symbol windows when NULL/malformed/stale-prefix. promoter_pct>100 is
    quarantined (clean value NULL, row sent to events with value_quarantined=True).

    Silo B contract: shp_index_clean(isin, entity_id, symbol, quarter_end DATE, promoter_pct,
    public_pct, known_at_utc, src_row, run_id). promoter_chg_1q/4q must be computed with
    75-110d / 345-385d gap tolerance on this table (see docs Silo C notes).
    """
    out = shp.copy()
    out["quarter_end"] = pd.to_datetime(out["quarter_end"], errors="coerce")
    out["known_at_utc"] = pd.to_datetime(out["known_at_utc"], utc=True, errors="coerce")
    known_isins = set(isin_entity["isin"].astype(str)) if not isin_entity.empty else set()
    w = windows.copy()
    w["first_date"] = pd.to_datetime(w["first_date"], errors="coerce")
    w["last_date"] = pd.to_datetime(w["last_date"], errors="coerce")
    by_symbol: dict[str, list] = {}
    for r in w.itertuples(index=False):
        if pd.notna(r.symbol) and pd.notna(r.isin):
            by_symbol.setdefault(str(r.symbol), []).append(r)

    isin_vals = out["isin"].astype(object).to_numpy() if "isin" in out else np.full(len(out), None, object)
    sym_vals = out["symbol"].astype(str).to_numpy() if "symbol" in out else np.full(len(out), "", object)
    q_vals = out["quarter_end"].to_numpy(dtype="datetime64[ns]")

    def resolve(isin_raw, sym, q):
        isin = str(isin_raw) if pd.notna(isin_raw) else ""
        if is_valid_isin(isin) and (not known_isins or isin in known_isins):
            return isin
        cand = by_symbol.get(str(sym), [])
        if not cand:
            return isin if is_valid_isin(isin) else None
        inside = [c for c in cand if pd.notna(c.first_date) and pd.notna(c.last_date)
                  and pd.notna(q) and c.first_date <= pd.Timestamp(q) <= c.last_date]
        pick = inside[0] if inside else max(cand, key=lambda c: (c.last_date if pd.notna(c.last_date) else pd.Timestamp.min))
        return str(pick.isin)

    out["isin_resolved"] = [resolve(a, b, c) for a, b, c in zip(isin_vals, sym_vals, q_vals)]
    out["entity_id"] = out["isin_resolved"].astype("string").str[:7]
    prom = pd.to_numeric(out["promoter_pct"], errors="coerce")
    out["promoter_pct_raw"] = prom
    out["value_quarantined"] = (prom > 100).fillna(False)
    out["promoter_pct"] = prom.where(~out["value_quarantined"])
    is_quarter = out["quarter_end"].dt.month.isin([3, 6, 9, 12]) & out["quarter_end"].notna()
    has_isin = out["isin_resolved"].notna() & (out["isin_resolved"].astype(str).str.strip() != "")
    cols = ["isin_resolved", "entity_id", "symbol", "quarter_end", "promoter_pct", "promoter_pct_raw",
            "public_pct", "known_at_utc", "value_quarantined"]
    cols = [c for c in cols if c in out.columns]
    # D2: clean requires a resolvable ISIN; unresolved quarterly rows are quarantined in events.
    clean = out[is_quarter & ~out["value_quarantined"] & has_isin].copy()
    events = out[~(is_quarter & ~out["value_quarantined"] & has_isin)].copy()
    events["event_kind"] = np.where(~events["isin_resolved"].notna() | (events["isin_resolved"].astype(str).str.strip() == ""), "unresolved_isin",
                                    np.where(events["value_quarantined"], "quarantined_scale",
                                             np.where(events["quarter_end"].dt.month.isin([3, 6, 9, 12]), "quarterly_unresolved", "mid_quarter_event")))
    rename = {"isin_resolved": "isin"}
    return (clean.drop(columns=["isin"], errors="ignore").rename(columns=rename),
            events.drop(columns=["isin"], errors="ignore").rename(columns=rename))


def _sqlite_frame(data_dir: Path, table: str, sql: str, params=()) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{(data_dir / 'equity_intelligence.db').as_posix()}?mode=ro", uri=True)
    try:
        return pd.read_sql_query(sql, con, params=params)
    finally:
        con.close()


def _windows_from(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    parts = []
    for sql in ("SELECT symbol, isin, first_date, last_date FROM nse_symbol_isin",
                "SELECT symbol, isin, first_date, last_date FROM symbol_isin_history WHERE exchange='NSE'"):
        try:
            parts.append(con.execute(sql).df())
        except duckdb.Error:
            pass
    w = pd.concat(parts, ignore_index=True).dropna(subset=["symbol", "isin"])
    w["first_date"] = pd.to_datetime(w["first_date"], errors="coerce")
    w["last_date"] = pd.to_datetime(w["last_date"], errors="coerce")
    return w.groupby(["symbol", "isin"], as_index=False).agg(
        first_date=("first_date", "min"), last_date=("last_date", "max"))


def _segment_label_frame(seg: pd.DataFrame) -> pd.DataFrame:
    """R2(a): per-FY top segment -> sector, using every held fiscal year.

    For each ISIN the chosen sector is the mapped sector of the LATEST fiscal year whose
    top segment maps to a sector (was: latest FY only, so an unmapped latest FY discarded
    earlier mapped years). ``segment_known_at`` is the earliest filing date among FYs whose
    top segment maps to that same chosen sector — so pit=1 dates back to the first FY that
    actually evidenced this sector (median earliest segment filing is ~4y before the latest
    FY), never before evidence for the sector existed.
    Frame needs isin, fiscal_year, item, value, known_at_utc.
    Returns isin, top_segment, top_segment_share, segment_fiscal_year, segment_known_at,
    sector_ours_seg (NaN when no FY maps).
    """
    cols = ["isin", "top_segment", "top_segment_share", "segment_fiscal_year",
            "segment_known_at", "sector_ours_seg"]
    if seg is None or seg.empty:
        return pd.DataFrame(columns=cols)
    s = seg.copy()
    s["value"] = pd.to_numeric(s["value"], errors="coerce")
    s = s.dropna(subset=["value"])
    s = s[s["value"] > 0]
    if s.empty:
        return pd.DataFrame(columns=cols)
    s["known_at_utc"] = pd.to_datetime(s["known_at_utc"], errors="coerce")
    tot = s.groupby(["isin", "fiscal_year"])["value"].transform("sum")
    s["share"] = s["value"] / tot.where(tot > 0)
    known_fy = s.groupby(["isin", "fiscal_year"], as_index=False)["known_at_utc"].min().rename(
        columns={"known_at_utc": "known_fy"})
    top = s.loc[s.groupby(["isin", "fiscal_year"])["share"].idxmax(),
                ["isin", "fiscal_year", "item", "share"]].copy()
    top = top.merge(known_fy, on=["isin", "fiscal_year"], how="left")
    top["sector_seg"] = top["item"].map(segment_sector_of)
    rows = []
    for isin, g in top.groupby("isin", sort=False):
        mapped = g[g["sector_seg"].notna()]
        pool = mapped if not mapped.empty else g
        chosen = pool.loc[pool["known_fy"].idxmax()]  # latest mapped FY (or latest FY if none maps)
        sector = chosen["sector_seg"] if pd.notna(chosen["sector_seg"]) else None
        if sector is not None:
            same = g[(g["sector_seg"] == sector) & (g["known_fy"] <= chosen["known_fy"])]
            known_at = same["known_fy"].min()
        else:
            known_at = chosen["known_fy"]
        rows.append({"isin": isin, "top_segment": chosen["item"], "top_segment_share": chosen["share"],
                     "segment_fiscal_year": chosen["fiscal_year"], "segment_known_at": known_at,
                     "sector_ours_seg": sector})
    return pd.DataFrame(rows, columns=cols)


def _segment_labels(src: duckdb.DuckDBPyConnection, isins: set[str] | None) -> pd.DataFrame:
    """Decision-8 own label input: top AR segment-revenue item per isin across all FYs (R2a)."""
    seg = src.execute("""
        SELECT isin, fiscal_year, item, value, known_at_utc FROM ar_facts
        WHERE lower(item) LIKE '%segment revenue%' AND value IS NOT NULL""").df()
    if seg.empty:
        return pd.DataFrame(columns=["isin", "top_segment", "top_segment_share",
                                     "segment_fiscal_year", "segment_known_at", "sector_ours_seg"])
    if isins is not None:
        seg = seg[seg["isin"].isin(isins)]
    return _segment_label_frame(seg)


def parse_bse_industry_master(path, scrip_to_isin: dict) -> tuple[pd.DataFrame, list[str]]:
    """R2(b)+R6: BSE industry master CSV -> (per-ISIN pit=0 static sector, unmapped strings).

    Expected format (one row per security, header required)::

        ISIN,industry,sector,group,as_of_date        (ISIN may be omitted if scrip code given)
        INE001A01010,Finance - Housing,,Finance,2026-12-09
        533022,Computers - Software,Information Technology,,2026-12-09

    The fetched file (T-290) adds name/status/source columns; they are ignored for the label.
    Columns are matched case-insensitively; scrip aliases: scrip_code, sc_code, bse_code,
    code. Sector resolution: canonical ``sector`` first, else keyword mapping of
    ``industry`` then ``group`` (segment keywords, then the master-only BSE_INDUSTRY_SECTOR
    table). ``as_of_date`` becomes known_at (label_pit stays 0: a current master is static
    evidence, never PIT history). Rows with no resolvable ISIN or no sector are dropped; the
    distinct raw sector/industry/group strings of dropped rows are returned as the unmapped
    list (printed by load_bse_industry_master). Returns isin, sector_bse_master,
    bse_master_known_at.
    """
    cols = ["isin", "sector_bse_master", "bse_master_known_at"]
    if path is None:
        return pd.DataFrame(columns=cols), []
    raw = pd.read_csv(path, dtype=str)
    raw.columns = [str(c).strip().lower() for c in raw.columns]
    def col(*names):
        for n in names:
            if n in raw.columns:
                return raw[n].astype(str).str.strip()
        return pd.Series([None] * len(raw), index=raw.index)
    isin_c = col("isin", "isin_number")
    scrip_c = col("scrip_code", "sc_code", "bse_code", "code", "scrip")
    sector_c = col("sector")
    industry_c = col("industry")
    group_c = col("group", "group_name")
    asof_c = col("as_of_date", "as_of", "date")
    def norm_scrip(v):
        if v is None or (isinstance(v, float) and np.isnan(v)):
            return ""
        s = str(v).strip()
        if s.endswith(".0"):
            s = s[:-2]
        return s.lstrip("0") or s
    def clean(v):
        s = str(v).strip() if pd.notna(v) else ""
        return "" if s.lower() == "nan" else s
    records = []
    unmapped: set[str] = set()
    for i in range(len(raw)):
        isin = clean(isin_c.iloc[i]).upper()
        if not isin:
            isin = scrip_to_isin.get(norm_scrip(scrip_c.iloc[i]), "") if i < len(scrip_c) else ""
        if not isin or len(isin) != 12:
            continue
        sector_raw, industry_raw, group_raw = clean(sector_c.iloc[i]), clean(industry_c.iloc[i]), clean(group_c.iloc[i])
        sector = canonical_sector(sector_raw)
        if sector is None:
            sector = (segment_sector_of(industry_raw) or bse_industry_sector_of(industry_raw)
                      or segment_sector_of(group_raw) or bse_industry_sector_of(group_raw))
        if sector is None:
            for s in (sector_raw, industry_raw):
                if s:
                    unmapped.add(s)
            continue
        records.append({"isin": isin, "sector_bse_master": sector,
                        "bse_master_known_at": pd.to_datetime(asof_c.iloc[i], errors="coerce") if i < len(asof_c) else pd.NaT})
    out = pd.DataFrame(records, columns=cols)
    out = out.drop_duplicates("isin", keep="last") if not out.empty else out
    return out, sorted(unmapped)


def load_bse_industry_master(path, scrip_to_isin: dict) -> pd.DataFrame:
    """R2(b)+R6 wrapper: prints the unmapped master strings, returns the sector frame."""
    out, unmapped = parse_bse_industry_master(path, scrip_to_isin)
    if unmapped:
        print(f"bse_industry_master: {len(out)} ISINs mapped; unmapped strings: {unmapped}")
    out.attrs["unmapped_strings"] = unmapped
    return out


# --------------------------------------------------------------------------- #
# R6 (T-271 round 3): NSE announcement files (F16) + corporate-action known_at (F21)
# --------------------------------------------------------------------------- #
def _ist_to_utc_naive(ts) -> pd.Timestamp:
    """IST-naive timestamp -> UTC-naive timestamp (NaT stays NaT)."""
    ts = pd.Timestamp(ts)
    if pd.isna(ts):
        return pd.NaT
    if ts.tzinfo is not None:
        return ts.tz_convert("UTC").tz_localize(None)
    return ts.tz_localize("Asia/Kolkata").tz_convert("UTC").tz_localize(None)


def parse_nse_announcement_time(item) -> pd.Timestamp:
    """NSE broadcast time -> UTC. Priority exchdisstime > sort_date > an_dt > dt; all IST.

    Real held shapes (checked by eye on 5 items, 2026-12-09): exchdisstime
    '04-Nov-2026 15:23:36', sort_date '2026-11-04 15:23:34', an_dt '04-Nov-2026 15:23:34',
    dt '04112026152334' (some files repeat the an_dt string). 5 of 38,420 held items have no
    exchdisstime; sort_date covers them. Degenerate/missing -> NaT.
    """
    if not isinstance(item, dict):
        return pd.NaT
    for field in ("exchdisstime", "sort_date", "an_dt", "dt"):
        v = item.get(field)
        if v is None or (isinstance(v, float) and np.isnan(v)) or not str(v).strip():
            continue
        s = str(v).strip()
        for fmt in ("%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d%m%Y%H%M%S", "%d-%b-%Y %H:%M", "%Y-%m-%d %H:%M"):
            ts = pd.to_datetime(s, format=fmt, errors="coerce")
            if pd.notna(ts):
                return _ist_to_utc_naive(ts)
        ts = pd.to_datetime(s, errors="coerce", dayfirst=True)
        if pd.notna(ts):
            return _ist_to_utc_naive(ts)
    return pd.NaT


def load_nse_announcement_files(directory, symbols=None) -> pd.DataFrame:
    """Load fetched per-symbol NSE announcement JSON files (T-290) into one frame.

    Each file is a JSON list; src_row = '<filename>#<item_index>'. Columns: symbol, sm_isin,
    desc, attchmntText, seq_id, known_at_utc, src_file, src_row. Empty/missing directory ->
    empty frame with those columns (honest: no NSE rows, never invented).
    """
    cols = ["symbol", "sm_isin", "desc", "attchmntText", "seq_id", "known_at_utc", "src_file", "src_row"]
    if directory is None or not Path(directory).is_dir():
        return pd.DataFrame(columns=cols)
    want = {str(s).upper() for s in symbols} if symbols else None
    rows = []
    for path in sorted(Path(directory).glob("*.json")):
        if want is not None and path.stem.upper() not in want:
            continue
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if not isinstance(items, list):
            continue
        for idx, it in enumerate(items):
            if not isinstance(it, dict):
                continue
            rows.append({
                "symbol": str(it.get("symbol") or path.stem).upper(),
                "sm_isin": it.get("sm_isin"),
                "desc": it.get("desc") or "",
                "attchmntText": it.get("attchmntText") or "",
                "seq_id": str(it.get("seq_id") or ""),
                "known_at_utc": parse_nse_announcement_time(it),
                "src_file": path.name,
                "src_row": f"{path.name}#{idx}",
            })
    return pd.DataFrame(rows, columns=cols)


def nse_coverage_isin_map(directory) -> dict[str, str]:
    """symbol -> ISIN from the fetch coverage CSV in the NSE directory (latest coverage*.csv)."""
    if directory is None or not Path(directory).is_dir():
        return {}
    files = sorted(Path(directory).glob("coverage*.csv"))
    if not files:
        return {}
    try:
        cov = pd.read_csv(files[-1], dtype=str)
    except (ValueError, OSError):
        return {}
    if not {"symbol", "isin"} <= set(cov.columns):
        return {}
    return {str(s).upper(): str(i) for s, i in zip(cov["symbol"], cov["isin"])
            if pd.notna(s) and pd.notna(i) and str(i).strip()}


def resolve_nse_announcement_entities(df: pd.DataFrame, windows: pd.DataFrame | None = None,
                                      coverage: dict | None = None) -> pd.DataFrame:
    """Add entity_id/isin_resolved/resolve_rule to NSE announcement rows (R6).

    Order: fetch coverage symbol->ISIN, then per-file sm_isin (JSON field, often null on
    SME files), then symbol windows via resolve_insider_entities. Never guesses beyond those.
    """
    out = df.copy()
    for c in ("entity_id", "isin_resolved", "resolve_rule"):
        if c not in out.columns:
            out[c] = pd.NA
    if out.empty or "symbol" not in out.columns:
        out["entity_id"] = pd.Series(dtype="string")
        out["isin_resolved"] = pd.Series(dtype="string")
        out["resolve_rule"] = pd.Series(dtype="string")
        return out
    cov = coverage or {}
    sm_by_sym: dict[str, str] = {}
    if "sm_isin" in out.columns:
        for sym, isin in zip(out["symbol"].astype(str), out["sm_isin"]):
            if pd.notna(isin) and str(isin).strip() and str(sym) not in sm_by_sym:
                sm_by_sym[str(sym)] = str(isin).strip()
    isin_vals, rule_vals = [], []
    for sym in out["symbol"].astype(str):
        if sym in cov:
            isin_vals.append(cov[sym]); rule_vals.append("coverage_isin")
        elif sym in sm_by_sym:
            isin_vals.append(sm_by_sym[sym]); rule_vals.append("file_sm_isin")
        else:
            isin_vals.append(None); rule_vals.append("unresolved")
    out["isin_resolved"] = pd.Series(isin_vals, index=out.index, dtype="string")
    out["resolve_rule"] = pd.Series(rule_vals, index=out.index, dtype="string")
    need = out["isin_resolved"].isna()
    if need.any() and windows is not None and not windows.empty and "known_at_utc" in out.columns:
        sub = out.loc[need, ["symbol", "known_at_utc"]].copy()
        if len(sub):
            res = resolve_insider_entities(sub, windows)
            out.loc[need, "isin_resolved"] = res["isin_resolved"].to_numpy()
            out.loc[need, "resolve_rule"] = np.where(res["resolve_rule"].to_numpy() != "unmatched",
                                                     res["resolve_rule"].to_numpy(), "unresolved")
            out["isin_resolved"] = out["isin_resolved"].astype("string")
            out["resolve_rule"] = out["resolve_rule"].astype("string")
    out["entity_id"] = out["isin_resolved"].astype("string").str[:7]
    return out


def classify_nse_announcements(df: pd.DataFrame) -> pd.DataFrame:
    """R6: classify NSE rows with the SAME reg30 rule table as BSE (no fork).

    Maps desc->sub, attchmntText->ns, hl='' into bse_reg30_vetoes.classify_frame. All rows
    are kept; noise/routine rows simply carry empty tags and severity 0.
    """
    out = df.copy()
    if out.empty:
        for c in ("text", "sub_norm", "default_distress_tag", "default_distress_sev",
                  "demerger_break_tag", "demerger_break_sev", "regulatory_tax_tag", "regulatory_tax_sev"):
            if c not in out.columns:
                out[c] = pd.Series(dtype=object)
        return out
    from reality_engine.research.bse_reg30_vetoes import classify_frame
    frame = pd.DataFrame({
        "sub": out.get("desc", pd.Series("", index=out.index)),
        "ns": out.get("attchmntText", pd.Series("", index=out.index)),
        "hl": pd.Series("", index=out.index),
    })
    cls = classify_frame(frame)
    for c in cls.columns:
        if c not in ("sub", "ns", "hl"):
            out[c] = cls[c].to_numpy()
    return out


def build_reg30_announcements(df: pd.DataFrame, run_id: str) -> pd.DataFrame:
    """Entity-level reg30_announcements rows from classified+resolved NSE announcements."""
    cols = ["entity_id", "isin", "symbol", "source_feed", "known_at_utc", "sub", "text",
            "default_distress_tag", "default_distress_sev", "demerger_break_tag", "demerger_break_sev",
            "regulatory_tax_tag", "regulatory_tax_sev", "veto_any", "seq_id", "src_row", "run_id"]
    if df is None or df.empty:
        return pd.DataFrame(columns=cols)
    out = df.copy()
    if "entity_id" not in out.columns:
        return pd.DataFrame(columns=cols)
    out = out[out["entity_id"].notna() & (out["entity_id"].astype(str).str.strip() != "")].copy()
    if out.empty:
        return pd.DataFrame(columns=cols)
    sev_cols = ["default_distress_sev", "demerger_break_sev", "regulatory_tax_sev"]
    for c in sev_cols + ["default_distress_tag", "demerger_break_tag", "regulatory_tax_tag", "text"]:
        if c not in out.columns:
            out[c] = 0 if c.endswith("_sev") else ""
    out["veto_any"] = ((out[sev_cols].fillna(0) > 0).any(axis=1)).astype(bool)
    res = pd.DataFrame({
        "entity_id": out["entity_id"].astype(str),
        "isin": out.get("isin_resolved", pd.Series("", index=out.index)).astype(str),
        "symbol": out.get("symbol", "").astype(str),
        "source_feed": "nse_announcements",
        "known_at_utc": pd.to_datetime(out.get("known_at_utc"), errors="coerce"),
        "sub": out.get("desc", "").astype(str),
        "text": out["text"].astype(str),
        "default_distress_tag": out["default_distress_tag"].astype(str),
        "default_distress_sev": pd.to_numeric(out["default_distress_sev"], errors="coerce").fillna(0).astype(int),
        "demerger_break_tag": out["demerger_break_tag"].astype(str),
        "demerger_break_sev": pd.to_numeric(out["demerger_break_sev"], errors="coerce").fillna(0).astype(int),
        "regulatory_tax_tag": out["regulatory_tax_tag"].astype(str),
        "regulatory_tax_sev": pd.to_numeric(out["regulatory_tax_sev"], errors="coerce").fillna(0).astype(int),
        "veto_any": out["veto_any"].astype(bool),
        "seq_id": out.get("seq_id", "").astype(str) if "seq_id" in out.columns else "",
        "src_row": out.get("src_row", "").astype(str),
        "run_id": run_id,
    })
    return res[cols].reset_index(drop=True)


CORPORATE_ACTION_PATTERNS = {
    "split": re.compile(r"sub[- ]?division|stock split|split of (?:equity )?shares|face value split|fv spl|consolidation of (?:equity )?shares", re.I),
    "bonus": re.compile(r"\bbonus\b", re.I),
    "dividend": re.compile(r"dividend", re.I),
    "rights": re.compile(r"rights (?:issue|equity|shares)|letter of offer|issue of rights", re.I),
    "demerger": re.compile(r"de[- ]?merg\w*|scheme of arrangement|amalgamation|composite scheme", re.I),
    "buyback": re.compile(r"buy[- ]?back", re.I),
}
_CORP_RECORD_RX = re.compile(r"record date|ex[- ]?date|entitlement date|date of entitlement|book closure", re.I)
# C3_check_2 exclusions (every tier): IEPF/unclaimed/reminder/campaign notices about OLD unpaid
# dividends, draft letters of offer, reversed newspaper-publication form, and
# 'intimation of record date for the purpose of' notices.
_CORP_EXCLUDE_RX = re.compile(
    r"trading window|newspaper publication|publication of newspaper|\bSAST\b|insider trading"
    r"|price movement|volume movement|\bIEPF\b|investor education and protection|unclaimed"
    r"|unpaid dividend|reminder.{0,50}dividend|dividend.{0,50}reminder|campaign"
    r"|draft letter of offer|intimation of record date for the purpose of", re.I)
_CORP_DECLARATION_RX = re.compile(
    r"outcome|approved|declared|recommend|has fixed|fixed.{0,50}record date"
    r"|record date.{0,50}(?:is|shall be|:)|book closure|will remain closed|declaration of|board approves", re.I)
_CORP_INTIMATION_RX = re.compile(r"board meeting intimation|meeting.*scheduled.*to consider|scheduled on.{0,80}to consider", re.I)
# B2 (G_C3_check_1): pre-decision intimations are excluded BEFORE any tiering. A board-meeting
# intimation ("to consider ... dividend, if any") precedes the decision, so its known_at would
# be earlier than the true public date = look-ahead. The outcome announcement is earliest valid.
_CORP_PREDECISION_RX = re.compile(
    r"board meeting intimation|intimation of (?:the )?board meeting|prior intimation"
    r"|(?:schedule|scheduled|intimation).{0,60}(?:analyst|investor) meet", re.I)
_CORP_TO_CONSIDER_RX = re.compile(r"\bto consider\b", re.I)
_CORP_OUTCOME_RX = re.compile(
    r"approved|recommended|declared|outcome of (?:the )?board meeting|board approves|considered and approved|has approved", re.I)
_MONTH_RX = (r"(january|february|march|april|may|june|july|august|september|sept|october|november|december"
             r"|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)")
_MONTH_NUM = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june",
     "july", "august", "september", "october", "november", "december"])}
_MONTH_NUM.update({m[:3]: n for m, n in list(_MONTH_NUM.items())})
# B1 + C3_check_2 defect 2: every separator/format variant held in BSE/NSE text.
# Numeric (dd-MM-yyyy, dd/MM/yy, dd.mm.yyyy), dd-Mon-yyyy, Month dd,yyyy (comma with or
# without following space), dd Month yyyy; ordinal suffixes th/st/nd/rd throughout.
_DATE_TOKEN_RX = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)?\s*[-/.]\s*[A-Za-z]{3,9}\s*[-/., ]+\s*\d{2,4}\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)?\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{2,4}\b"
    r"|\b" + _MONTH_RX + r"\s+\d{1,2}(?:st|nd|rd|th)?,?\s*\d{2,4}\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)?\s+" + _MONTH_RX + r"\s*,?\s*\d{2,4}\b", re.I)
_DATE_FORMATS = ("%d %b %Y", "%d %B %Y", "%d %b %y", "%d %B %y", "%d %m %Y", "%d %m %y",
                 "%B %d %Y", "%B %d %y", "%b %d %Y", "%b %d %y")
# Legacy regexes kept for any external callers of the old parser internals.
_DATE_DMY_MONTH_RX = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[- ]" + _MONTH_RX + r"[- ,]+\d{2,4}\b", re.I)
_DATE_MONTH_DMY_RX = re.compile(r"\b" + _MONTH_RX + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*\d{2,4}\b", re.I)
_DATE_DMY_SLASH_RX = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.]\d{2,4}\b")
_MEETING_DATE_RX = re.compile(r"meeting held|held on|held today|meeting on|board meeting.{0,25}held", re.I)


def _parse_date_token(token: str):
    """One date-like token -> date or None (None = stated but unparseable, never accepted)."""
    import datetime as _dt
    clean = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", token or "", flags=re.I)
    clean = re.sub(r"[-/.]", " ", clean).replace(",", " ")
    clean = re.sub(r"\s+", " ", clean).strip()
    for fmt in _DATE_FORMATS:
        try:
            ts = pd.to_datetime(clean, format=fmt, errors="coerce")
        except (ValueError, TypeError):
            ts = pd.NaT
        if pd.notna(ts):
            return _dt.date(int(ts.year), int(ts.month), int(ts.day))
    # numeric dd mm yyyy written with month/day swapped only when dd/mm is impossible
    parts = clean.split()
    if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit():
        d, mo, y = int(parts[0]), int(parts[1]), int(parts[2])
        if y < 100:
            y += 2000 if y <= 68 else 1900
        try:
            return _dt.date(y, d, mo)
        except ValueError:
            return None
    return None


def _parse_date_spans(text: str) -> list:
    """(date-or-None, start, end) for every date-like token in text."""
    return [(_parse_date_token(m.group(0)), m.start(), m.end())
            for m in _DATE_TOKEN_RX.finditer(text or "")]


def _parse_dates_in(text: str) -> list:
    """All parseable calendar dates stated in text (any held separator/format variant)."""
    return [d for d, _, _ in _parse_date_spans(text) if d is not None]


def _record_context_spans(text: str):
    """Date-token spans near a record/ex/entitlement/book-closure keyword.

    Meeting-attached dates ('meeting held on <date>') are not record dates for this event
    and are excluded; a token that looks like a date but does not parse yields None.
    """
    out = []
    if not text:
        return out
    spans = _parse_date_spans(text)
    for m in _CORP_RECORD_RX.finditer(text):
        lo, hi = max(0, m.start() - 80), min(len(text), m.end() + 160)
        for d, s, e in spans:
            if lo <= s and e <= hi:
                before = text[max(0, s - 60):s]
                # meeting-attached only in the tail after the last record/fix verb:
                # 'meeting held on Jan 24 fixed record date Feb 4' keeps Feb 4.
                tail = re.split(r"record date|fixed|shall be|book closure|entitlement|:", before, flags=re.I)[-1]
                if _MEETING_DATE_RX.search(tail):
                    continue
                out.append((d, s, e))
    return out


def stated_record_dates(text: str) -> list:
    """Parseable dates stated for the record/ex event (meeting dates excluded, C3_check_2)."""
    return sorted({d for d, _, _ in _record_context_spans(text) if d is not None})


def has_unparseable_stated_date(text: str) -> bool:
    """True when a record-context date token exists but does not parse (rejected, never tier-1)."""
    return any(d is None for d, _, _ in _record_context_spans(text))


_CORP_CONDITIONAL_RX = re.compile(r"\bif\s+(?:any|declared|considered)\b", re.I)
_CORP_DECIDED_RX = re.compile(
    r"outcome of (?:the )?board meeting|board approves|has (?:declared|recommended|approved)"
    r"|recommended (?:a |payment)|approved payment", re.I)


def _corp_pre_decision(text: str) -> bool:
    """B2: True for intimation-before-decision announcements (never a valid known_at).

    Includes conditional record-date notices issued before the deciding meeting
    ('if declared at the Board Meeting scheduled...', 'dividend, if any, declared...',
    'if considered and approved by the Board') unless a past-tense decision is stated.
    """
    if _CORP_PREDECISION_RX.search(text or ""):
        return True
    if _CORP_TO_CONSIDER_RX.search(text or "") and not _CORP_OUTCOME_RX.search(text or ""):
        return True
    if _CORP_CONDITIONAL_RX.search(text or "") and not _CORP_DECIDED_RX.search(text or ""):
        return True
    if re.search(r"(?:subject to|pending) (?:the )?approval.{0,120}meeting to be held",
                 text or "", re.I | re.S):
        return True  # record date fixed subject to a FUTURE deciding meeting (sample60 M25 shape)
    return False


def _corp_candidate_eligible(text: str, kind: str) -> bool:
    """Kind keywords, not routine/IEPF/draft-excluded, not pre-decision (B2 first)."""
    if not text or not CORPORATE_ACTION_PATTERNS[kind].search(text):
        return False
    if _CORP_EXCLUDE_RX.search(text):
        return False
    if _corp_pre_decision(text):
        return False
    if _CORP_INTIMATION_RX.search(text):
        return False
    return True


def _corp_tier1_eligible(text: str, kind: str) -> bool:
    """Tier-1 candidate (C3_check_2): eligible + outcome/declaration language stated."""
    return _corp_candidate_eligible(text, kind) and bool(_CORP_DECLARATION_RX.search(text or ""))


def _corp_tier2_eligible(text: str, kind: str) -> bool:
    """Deprecated alias (tier 2 removed by orchestrator decision, C3_check_2): candidate only."""
    return _corp_candidate_eligible(text, kind)


def matched_text_window(text: str, kind: str, ex_date) -> tuple[str, str]:
    """B3: (600-char window centred on the matched keyword/date, sha256 of the full text)."""
    import hashlib as _hashlib
    full = str(text or "")
    digest = _hashlib.sha256(full.encode("utf-8", errors="ignore")).hexdigest()
    if len(full) <= 600:
        return full, digest
    centre = None
    exd = pd.Timestamp(ex_date).date() if pd.notna(ex_date) else None
    if exd is not None:
        for m in _CORP_RECORD_RX.finditer(full):
            lo, hi = max(0, m.start() - 80), min(len(full), m.end() + 160)
            for d in _parse_dates_in(full[lo:hi]):
                if abs((d - exd).days) <= 5:
                    centre = m.start()
                    break
            if centre is not None:
                break
    if centre is None:
        m = CORPORATE_ACTION_PATTERNS[kind].search(full) if kind in CORPORATE_ACTION_PATTERNS else None
        centre = m.start() if m else 300
    lo = max(0, min(centre - 300, len(full) - 600))
    return full[lo:lo + 600], digest


def canonical_action_kind(action_type, subject) -> str | None:
    """Map a corporate_actions row to split/bonus/dividend/rights/demerger/buyback (R6)."""
    t = str(action_type or "").strip().upper()
    s = str(subject or "")
    if t == "SPLIT":
        return "split"
    if t == "BONUS":
        return "bonus"
    if t == "DIVIDEND":
        return "dividend"
    if t == "RIGHTS":
        return "rights"
    if t == "BUYBACK":
        return "buyback"
    if t == "MERGER":
        return "demerger"
    if t == "OTHER":
        if CORPORATE_ACTION_PATTERNS["demerger"].search(s):
            return "demerger"
        if CORPORATE_ACTION_PATTERNS["split"].search(s):
            return "split"
    return None


def ex_date_fallback_utc(ex_date) -> pd.Timestamp:
    """Conservative fallback: ex_date at 00:00 IST, as UTC-naive (labelled in the output)."""
    ts = pd.Timestamp(ex_date)
    if pd.isna(ts):
        return pd.NaT
    return _ist_to_utc_naive(ts.normalize())


def _corp_announcement_tier(text: str, kind: str) -> int:
    """1 = tier-1 eligible (outcome/declaration language), 0 = excluded/no match.

    Tier 2 was removed entirely (C3_check_2 orchestrator decision): in
    match_corporate_actions only a tier-1 announcement whose stated record/ex date(s) are
    ALL within +-5 days of the action ex_date gives a known_at; everything else falls back.
    """
    return 1 if _corp_tier1_eligible(text, kind) else 0


_DIVIDEND_PER_SHARE_RX = re.compile(
    r"dividend.{0,80}?(?:rs\.?|re\.?)\s*(\d+(?:\.\d+)?)\s*(?:/[-*]*)?\s*(?:per|@|/- per)\s*(?:equity\s*)?share", re.I)


def _dividend_amount_conflict(text: str, subject) -> bool:
    """True when both subject and announcement state a Rs-per-share dividend amount and they differ.

    Catches wrong-announcement matches (POLYPLEX: interim Rs32 text matched to final Rs6 action).
    No per-share amount in either -> no conflict (amounts in paise/%/face-value only are skipped).
    """
    def _amt(s):
        m = _DIVIDEND_PER_SHARE_RX.search(str(s or ""))
        if not m:
            m = re.search(r"(?:rs\.?|re\.?)\s*(\d+(?:\.\d+)?)\s*(?:per share|/- per share)", str(s or ""), re.I)
        return float(m.group(1)) if m else None
    subj_amt, ann_amt = _amt(subject), _amt(text)
    if subj_amt is None or ann_amt is None:
        return False
    return abs(ann_amt - subj_amt) > max(0.01, 0.01 * subj_amt)


CORP_ACTION_KNOWN_AT_COLS = ["action_id", "isin", "entity_id", "symbol", "action_type", "action_kind",
                             "subject", "ex_date", "known_at_utc", "known_at_source", "known_at_parse",
                             "matched_announcement_id", "matched_src_row", "matched_text",
                             "matched_text_hash", "candidate_announcement_id", "candidate_known_at_utc",
                             "candidate_match_tier", "candidate_matched_text", "candidate_matched_text_hash",
                             "run_id", "src_row"]


def match_corporate_actions(actions: pd.DataFrame, announcements: pd.DataFrame, run_id: str) -> pd.DataFrame:
    """R6/F21 (C3_check_3 orchestrator decision): served known_at is ALWAYS the ex-date
    fallback; the tier-1 matcher below is INFORMATIONAL only (candidate_* columns,
    'unverified candidate, not for backtests'). Consumers must read known_at_utc only.

    Three checker rounds found residual look-ahead classes in announcement-derived dates
    (~73/2,682 even after tier-1-only: board-conditional intimations, pre-revision picks,
    same-ex interim/final confusions), so announcement timestamps are no longer served:
    corporate-action price adjustment uses the ex-date anyway, and the announcement feeds
    carry their own timestamps for event studies. known_at_utc = ex_date 00:00 IST for
    every action (source ex_date_fallback; public by then; never after the ex-date).

    The candidate matcher (unchanged tier-1 rules):
    same entity + action-kind keywords + outcome/declaration language + announcement
    stated record/ex/entitlement/book-closure date within +-5 days of ex_date
    (every held separator/format variant parsed; meeting dates excluded from 'stated').
    An announcement whose stated record date is a different cycle's, or with an
    unparseable stated date, is rejected. (Closest-date rule: multi-date announcements
    such as book-closure ranges match on their record-relevant date; ablation on held
    data — literal ANY-date rejection yields 2,310 candidates, below the 2,500 floor in
    the brief, while closest-date yields 2,682 with every demonstrated wrong-cycle case
    still rejected because its only stated date is outside +-5d.)
    IEPF/unclaimed/reminder/campaign, draft-letter-of-offer and
    'intimation of record date for the purpose of' notices are excluded from every tier,
    as are pre-decision intimations (before tiering). Earliest tier-1 candidate in
    [ex_date-120d, ex_date] (IST dates) is recorded in candidate_* only.
    candidate_matched_text is a 600-char window centred on the keyword/date;
    candidate_matched_text_hash is the sha256 of the full announcement text (B3).
    Legacy matched_* columns mirror candidate_* for backward compatibility (unverified).
    ``announcements`` needs entity_id, known_at_utc, text, source_feed, ann_id, src_row.
    Every action gets a row (candidate only for the six kinds); empty -> empty frame.
    """
    if actions is None or actions.empty:
        return pd.DataFrame(columns=CORP_ACTION_KNOWN_AT_COLS)
    acts = actions.copy()
    acts["action_kind"] = [canonical_action_kind(t, s) for t, s in zip(acts.get("action_type", ""), acts.get("subject", ""))]
    if acts.empty:
        return pd.DataFrame(columns=CORP_ACTION_KNOWN_AT_COLS)
    by_ent: dict[str, dict] = {}
    if announcements is not None and not announcements.empty:
        ann = announcements.copy()
        ann["known_at_utc"] = pd.to_datetime(ann["known_at_utc"], utc=True, errors="coerce")
        ann = ann.dropna(subset=["known_at_utc"])
        ann["ist_date"] = ann["known_at_utc"].dt.tz_convert("Asia/Kolkata").dt.date
        for ent, g in ann.sort_values("known_at_utc").groupby(ann["entity_id"].astype(str), sort=False):
            texts = [str(x or "") for x in g["text"]]
            by_ent[str(ent)] = {
                "dates": g["ist_date"].to_numpy(dtype=object),
                "texts": texts,
                "stated": [stated_record_dates(t) for t in texts],
                "unparseable": [has_unparseable_stated_date(t) for t in texts],
                "known": g["known_at_utc"].to_numpy(dtype="datetime64[ns]"),
                "feed": [str(x or "") for x in g["source_feed"]],
                "ann_id": [str(x or "") for x in g["ann_id"]],
                "src": [str(x or "") for x in g["src_row"]],
                "eligible_cache": {},
            }
    rows = []
    for r in acts.itertuples(index=False):
        rec = r._asdict() if hasattr(r, "_asdict") else {}
        isin = str(rec.get("isin") or "")
        ent = str(rec.get("entity_id") or isin[:7])
        ex_raw = rec.get("ex_date")
        ex_ts = pd.Timestamp(ex_raw) if pd.notna(ex_raw) else pd.NaT
        kind_raw = rec.get("action_kind")
        kind = str(kind_raw) if kind_raw is not None and pd.notna(kind_raw) else ""
        # SERVED known_at: always the ex-date fallback (C3_check_3 decision). The tier-1
        # matcher below fills candidate_* only; it never moves the served column.
        known = ex_date_fallback_utc(ex_ts)
        source = "ex_date_fallback"
        ann_id = ann_src = ann_text = ann_hash = ""
        cand_known, cand_tier = pd.NaT, ""
        if kind in CORPORATE_ACTION_PATTERNS and pd.notna(ex_ts) and ent in by_ent:
            exd = ex_ts.date()
            lo_date = exd - pd.Timedelta(days=120)
            bundle = by_ent[ent]
            cache = bundle["eligible_cache"]
            if kind not in cache:
                cache[kind] = [_corp_tier1_eligible(t, kind) for t in bundle["texts"]]
            tier1_hits: list[int] = []
            for j, d in enumerate(bundle["dates"]):
                if d < lo_date or d > exd:
                    continue
                if not cache[kind][j]:
                    continue  # excluded / pre-decision / no declaration language — never a match
                if bundle["unparseable"][j]:
                    continue  # unparseable stated date: rejected, never accepted (C3_check_2)
                stated = bundle["stated"][j]
                if not stated:
                    continue  # tier 2 removed: no stated date -> fallback
                if not any(abs((sd - exd).days) <= 5 for sd in stated):
                    continue  # stated record date is a different cycle -> rejected
                if kind == "dividend" and _dividend_amount_conflict(bundle["texts"][j], rec.get("subject")):
                    continue  # announcement declares a different per-share amount (POLYPLEX shape)
                tier1_hits.append(j)
            pick = tier1_hits[0] if tier1_hits else None
            if pick is not None:
                cand_known = pd.Timestamp(bundle["known"][pick])
                cand_tier = "tier1"
                ann_id, ann_src = bundle["ann_id"][pick], bundle["src"][pick]
                ann_text, ann_hash = matched_text_window(bundle["texts"][pick], kind, exd)
        rows.append({
            "action_id": rec.get("id"), "isin": isin, "entity_id": ent,
            "symbol": str(rec.get("symbol") or ""), "action_type": str(rec.get("action_type") or ""),
            "action_kind": kind or None, "subject": str(rec.get("subject") or ""),
            "ex_date": ex_ts.normalize() if pd.notna(ex_ts) else pd.NaT,
            "known_at_utc": known, "known_at_source": source, "known_at_parse": source,
            "matched_announcement_id": ann_id or None, "matched_src_row": ann_src or None,
            "matched_text": ann_text or None, "matched_text_hash": ann_hash or None,
            "candidate_announcement_id": ann_id or None, "candidate_known_at_utc": cand_known,
            "candidate_match_tier": cand_tier or None,
            "candidate_matched_text": ann_text or None, "candidate_matched_text_hash": ann_hash or None,
            "run_id": run_id,
            "src_row": f"corporate_actions:{rec.get('id')}",
        })
    return pd.DataFrame(rows, columns=CORP_ACTION_KNOWN_AT_COLS)


def _build_company_industry(src, data_dir: Path, ents: set | None, extra_csv: Path | None,
                            bse_master_csv: Path | None = None) -> pd.DataFrame:
    ci = src.execute("SELECT * FROM company_industry").df()
    frames = [ci]
    if extra_csv and Path(extra_csv).is_file():
        frames.append(pd.read_csv(extra_csv, dtype=str))
    labels = pd.concat(frames, ignore_index=True)
    labels["sector_nse"] = labels["sector"].map(canonical_sector)
    labels["industry_nse"] = labels["industry"].map(canonical_sector)
    # extra.csv is the same NSE scrape schema; when both hold a sector the values agree by source.
    lab = labels.dropna(subset=["isin"]).sort_values("fetched_at", kind="mergesort").drop_duplicates("isin", keep="last")
    ie = src.execute("SELECT isin, entity_id FROM isin_entity").df()
    # D3: equity universe only (sec_type '01' = ISIN chars 9-10), no synthetic ISINs.
    ie = ie[ie["isin"].astype(str).str[7:9].eq("01") & ~ie["isin"].astype(str).str.startswith("INE_AUTO")]
    if ents is not None:
        ie = ie[ie["entity_id"].isin(ents)]
    out = ie.merge(lab, on="isin", how="left", suffixes=("", "_lab"))
    # BSE coarse columns (separate tree, decision 8): macro from the NSE scrape's BSE-macro
    # column, industry from board_meetings/corporate_actions by ISIN.
    out["bse_sector"] = out.get("macro")
    bse_ind = src.execute("""SELECT isin, industry AS bse_industry FROM (
        SELECT isin, industry, row_number() OVER (PARTITION BY isin ORDER BY count(*) DESC) rn FROM (
            SELECT isin, industry, count(*) AS c FROM (
                SELECT isin, industry FROM board_meetings WHERE industry IS NOT NULL AND trim(industry) <> '-'
                UNION ALL SELECT isin, industry FROM corporate_actions WHERE industry IS NOT NULL AND trim(industry) <> '-')
            GROUP BY 1,2) GROUP BY 1,2,c) WHERE rn = 1""").df()
    out = out.merge(bse_ind, on="isin", how="left")
    # Our own label from segment revenue (decision 8 #1).
    seg = _segment_labels(src, set(out["isin"].astype(str)))
    out = out.merge(seg, on="isin", how="left")
    # R2(a): sector_ours from _segment_label_frame (latest mapped FY, earliest same-sector
    # FY known_at); keyword loop kept only as a fallback for rows the frame did not map.
    if "sector_ours_seg" in out.columns:
        out["sector_ours"] = out["sector_ours_seg"]
    else:
        out["sector_ours"] = out.get("top_segment", pd.Series([None] * len(out))).map(segment_sector_of)
    fb = out["sector_ours"].isna() & out.get("top_segment", pd.Series([None] * len(out))).notna()
    if fb.any():
        out.loc[fb, "sector_ours"] = out.loc[fb, "top_segment"].map(segment_sector_of)
    # Fallbacks for delisted names absent from current scrapes (F25): BSE industry text
    # keyword (e.g. 'Finance - Housing', 'Computers - Software') and XBRL filing taxonomy
    # (BANKING/NBFC -> Financial Services; HDFC Ltd files NBFC).
    tax = src.execute("""SELECT ent, taxonomy FROM (
        SELECT substr(trading_isin,1,7) ent, taxonomy, count(*) c,
               row_number() OVER (PARTITION BY substr(trading_isin,1,7) ORDER BY count(*) DESC) rn
        FROM results_key WHERE trading_isin IS NOT NULL AND taxonomy IS NOT NULL
        GROUP BY 1,2) WHERE rn = 1""").df()
    # R1: taxonomy evidence date = earliest FINANCIAL-taxonomy filing (not any filing).
    tax_rows = src.execute("""SELECT substr(trading_isin,1,7) ent, taxonomy, known_at_utc
                              FROM results_key WHERE trading_isin IS NOT NULL AND taxonomy IS NOT NULL""").df()
    tax_known = taxonomy_known_at(tax_rows)
    out = out.merge(tax, left_on="entity_id", right_on="ent", how="left")
    out = out.merge(tax_known, on="ent", how="left")
    bse_kw = [segment_sector_of(v) if pd.notna(v) else None
              for v in out.get("bse_industry", pd.Series([None] * len(out)))]
    out["sector_bse_kw"] = bse_kw
    # R1: BSE-keyword evidence date = earliest board_meeting whose industry maps to the
    # chosen sector (not the earliest board_meeting of any industry).
    bm_rows = src.execute("""SELECT isin, industry, known_at_utc FROM board_meetings
                             WHERE known_at_utc IS NOT NULL AND industry IS NOT NULL
                               AND trim(industry) <> '-'""").df()
    sector_by_isin = {str(i): s for i, s in zip(out["isin"].astype(str), bse_kw) if s is not None}
    bm_known = bse_kw_known_at(bm_rows, sector_by_isin)
    out = out.merge(bm_known, on="isin", how="left")
    out["sector_taxonomy"] = np.where(out.get("taxonomy", "").astype(str).str.upper().isin(
        ["BANKING", "NBFC", "INSURANCE", "HOUSING FINANCE"]), "Financial Services", None)
    # D1 point-in-time contract. Precedence for `sector`: ours > bse_kw > nse > taxonomy > macro > bse_master (R2).
    # label_pit=1 only for dated-evidence sources (segment filing, BSE industry evidence,
    # XBRL taxonomy first filing): known_at is that evidence date and effective_from=known_at.
    # label_pit=0 for static scrapes (nse_label/bse_macro, known only at fetched_at): the label
    # is a static fallback applied to all dates but flagged; consumers must not treat it as PIT.
    # sector_static always carries the static fallback label for dates before known_at.
    # R2(b): optional BSE industry master fills only ISINs no dated/NSE source labelled.
    out["sector_bse_master"] = None
    out["bse_master_known_at"] = pd.NaT
    if bse_master_csv is not None and Path(bse_master_csv).is_file():
        def _norm_scrip(v):
            s = str(v).strip()
            return s[:-2] if s.endswith(".0") else (s.lstrip("0") or s)
        scrip_to_isin: dict[str, str] = {}
        for q in ("SELECT CAST(sc_code AS VARCHAR) sc, isin FROM bse_code_isin WHERE isin IS NOT NULL",
                  "SELECT CAST(bse_code AS VARCHAR) sc, isin FROM security_master WHERE bse_code IS NOT NULL AND isin IS NOT NULL"):
            try:
                for sc_v, is_v in src.execute(q).fetchall():
                    if sc_v is not None and is_v:
                        scrip_to_isin[_norm_scrip(sc_v)] = str(is_v)
                        scrip_to_isin[str(sc_v).strip()] = str(is_v)
            except duckdb.Error:
                pass
        bmst = load_bse_industry_master(bse_master_csv, scrip_to_isin)
        if not bmst.empty:
            out = out.drop(columns=["sector_bse_master", "bse_master_known_at"]).merge(
                bmst, on="isin", how="left")
    out["sector_static"] = (out["sector_nse"].fillna(out["sector_taxonomy"])
                            .fillna(out["bse_sector"].map(canonical_sector))
                            .fillna(out.get("sector_bse_master")))
    nse_known = pd.to_datetime(out.get("fetched_at"), errors="coerce")
    # R2 precedence: segment (dated) > BSE keyword (dated; 374 ISINs were masked by the
    # undated NSE label) > NSE static > taxonomy (dated) > BSE macro > BSE master (static fill).
    picks = []
    for i, r in out.iterrows():
        if pd.notna(r.get("sector_ours")):
            picks.append((r["sector_ours"], "segment_revenue", 1, r.get("segment_known_at")))
        elif pd.notna(r.get("sector_bse_kw")):
            picks.append((r["sector_bse_kw"], "bse_industry_keyword", 1, r.get("bse_kw_known_at")))
        elif pd.notna(r.get("sector_nse")):
            picks.append((r["sector_nse"], "nse_label", 0, nse_known.loc[i] if i in nse_known.index else pd.NaT))
        elif pd.notna(r.get("sector_taxonomy")):
            picks.append((r["sector_taxonomy"], "xbrl_taxonomy", 1, r.get("taxonomy_known_at")))
        elif pd.notna(r.get("bse_sector")) and canonical_sector(r.get("bse_sector")) is not None:
            picks.append((canonical_sector(r.get("bse_sector")), "bse_macro", 0, nse_known.loc[i] if i in nse_known.index else pd.NaT))
        elif pd.notna(r.get("sector_bse_master")):
            picks.append((r["sector_bse_master"], "bse_master", 0, r.get("bse_master_known_at")))
        else:
            picks.append((None, "none", 0, pd.NaT))
    out["sector"] = [p[0] for p in picks]
    out["label_source"] = [p[1] for p in picks]
    out["label_pit"] = [p[2] for p in picks]
    out["known_at"] = pd.to_datetime([p[3] for p in picks], errors="coerce")
    # R1 latent guard: pit=1 without a known_at is not PIT evidence — downgrade to
    # pit=0 so effective_from never falls back to listing for a pit=1 row.
    out["label_pit"] = np.where((out["label_pit"] == 1) & out["known_at"].isna(), 0, out["label_pit"])
    out["industry"] = out["industry_nse"].fillna(out.get("industry"))
    # Effective window by ISIN (never symbol): listing/first-trade to last-trade/window end.
    sm = src.execute("""SELECT isin, nse_listing_date, first_trade, last_trade FROM security_master""").df()
    out = out.merge(sm, on="isin", how="left", suffixes=("", "_sm"))
    win = src.execute("""SELECT isin, min(TRY_CAST(first_date AS DATE)) f, max(TRY_CAST(last_date AS DATE)) l
                         FROM symbol_isin_history GROUP BY 1""").df()
    out = out.merge(win, on="isin", how="left")
    def first_date(r):
        for c in ("listing_date", "nse_listing_date", "first_trade", "f"):
            ts = parse_date_mixed(r.get(c)) if c != "f" else pd.to_datetime(r.get(c), errors="coerce")
            if pd.notna(ts):
                return pd.Timestamp(ts).date()
        return None
    def last_date(r):
        l = pd.to_datetime(r.get("l"), errors="coerce")
        lt = parse_date_mixed(r.get("last_trade"))
        cand = [x for x in (l, lt) if pd.notna(x)]
        if not cand:
            return None
        m = max(cand)
        return None if m >= pd.Timestamp("2025-12-31") else pd.Timestamp(m).date()  # still listed ~ open-ended
    listing_from = [first_date(r) for _, r in out.iterrows()]
    out["effective_to"] = [last_date(r) for _, r in out.iterrows()]
    # D1: pit=1 rows are effective only from known_at; pit=0 static rows from listing/first trade.
    out["effective_from"] = [ (r["known_at"].date() if (r["label_pit"] == 1 and pd.notna(r.get("known_at"))) else lf)
                             for (_, r), lf in zip(out.iterrows(), listing_from) ]
    keep = ["isin", "entity_id", "symbol", "series", "macro", "sector", "industry", "basic_industry",
            "index_list", "listing_date", "fetched_at", "sector_ours", "top_segment", "top_segment_share",
            "segment_fiscal_year", "bse_sector", "bse_industry", "label_source", "sector_static",
            "label_pit", "known_at", "effective_from", "effective_to"]
    keep = [c for c in keep if c in out.columns]
    labelled = out[out["sector"].notna() & (out["sector"].astype(str).str.strip() != "")].copy()
    # D3: equity entities with no label source go to unlabelled_entities with a reason (no 'unknown').
    unlab = out[~(out.index.isin(labelled.index))].copy()
    unlabelled = pd.DataFrame({
        "entity_id": unlab["entity_id"].values if "entity_id" in unlab else [],
        "isin": unlab["isin"].values, "reason": "no_segment_nse_bse_taxonomy_label",
        "src_row": "company_industry_unlabelled:" + unlab["isin"].astype(str).values})
    return labelled[keep].copy(), unlabelled


def _xbrl_insider(src) -> pd.DataFrame:
    """XBRL PIT trades pivoted from nse_pit_xbrl_facts + filings (audit_02 query shape)."""
    try:
        t = src.execute(r"""
            SELECT xml_file, context_id,
              max(value) FILTER (WHERE concept='SecuritiesAcquiredOrDisposedTransactionType') AS tx,
              max(value) FILTER (WHERE concept='SecuritiesAcquiredOrDisposedValueOfSecurity') AS val,
              max(value) FILTER (WHERE concept='CategoryOfPerson') AS person_category,
              max(value) FILTER (WHERE concept='ModeOfAcquisitionOrDisposal') AS mode,
              max(value) FILTER (WHERE concept='NameOfThePerson') AS person,
              max(value) FILTER (WHERE concept='DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyFromDate') AS trade_from,
              max(value) FILTER (WHERE concept='SecuritiesAcquiredOrDisposedNumberOfSecurity') AS qty
            FROM nse_pit_xbrl_facts GROUP BY 1,2 HAVING tx IS NOT NULL""").df()
        fil = src.execute("""
            SELECT regexp_extract(xml_url,'[^/]+$') AS base, min(symbol) symbol,
                   min(known_at_utc) known_at_utc, min(app_id) app_id,
                   min(prev_app_id) prev_app_id, min(submission_type) submission_type
            FROM nse_pit_filings GROUP BY 1""").df()
    except duckdb.Error:
        return pd.DataFrame()
    if t.empty or fil.empty:
        return pd.DataFrame()
    base_map = {str(b): r for b, r in zip(fil["base"].astype(str), fil.to_dict("records"))}

    def match(xml_file: str):
        s = str(xml_file)
        if s in base_map:
            return base_map[s]
        parts = s.split("_")
        for i in range(1, len(parts)):
            cand = "_".join(parts[i:])
            if cand in base_map:
                return base_map[cand]
        return None

    recs = []
    for rec in t.to_dict("records"):
        m = match(rec["xml_file"])
        if m is not None:
            rec.update({k: m[k] for k in ("symbol", "known_at_utc", "app_id", "prev_app_id", "submission_type")})
            recs.append(rec)
    t = pd.DataFrame(recs)
    if t.empty:
        return pd.DataFrame()
    side = t["tx"].astype(str).str.lower().map(lambda v: "Buy" if "acqui" in v or v == "buy" else ("Sell" if "dispos" in v or v == "sell" else v))
    return pd.DataFrame({
        "symbol": t["symbol"], "known_at_utc": t["known_at_utc"], "transaction_type": side,
        "person_raw": t["person"], "person_category": t["person_category"], "acquisition_mode": t["mode"],
        "securities_qty": pd.to_numeric(t["qty"], errors="coerce"),
        "securities_value": pd.to_numeric(t["val"], errors="coerce"),
        "trade_from": pd.to_datetime(t["trade_from"], errors="coerce"),
        "intimation_date": pd.NaT, "src_row": t["xml_file"].astype(str) + "|" + t["context_id"].astype(str),
        "prev_app_id": t["prev_app_id"], "source_feed": "nse_pit_xbrl", "app_id": t["app_id"],
        "submission_type": t["submission_type"]})


def build_silo(snapshot: Path, out: Path, data_dir: Path | None = None, extra_csv: Path | None = None,
               limit_entities: int | None = None, reason: str = "W1 silo C holdings/insider/labels (T-271)",
               bse_industry_master: Path | None = None,
               nse_announcements_dir: Path | None = None) -> dict:
    snapshot, out = Path(snapshot), Path(out)
    data_dir = Path(data_dir) if data_dir else snapshot.parent.parent
    if extra_csv is None:
        extra_csv = Path("D:/RealityEngine/t260_v7/company_industry_extra.csv")
    # R6: fetched master is the default when present (explicit flag still wins).
    bse_industry_master = default_bse_industry_master(bse_industry_master)
    if nse_announcements_dir is None and DEFAULT_NSE_ANNOUNCEMENTS_DIR.is_dir():
        nse_announcements_dir = DEFAULT_NSE_ANNOUNCEMENTS_DIR
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        raise FileExistsError(f"refusing to overwrite {out} (SSD protocol: build into a new file)")
    src = duckdb.connect(str(snapshot), read_only=True)
    con = duckdb.connect(str(out))
    con.execute("PRAGMA threads=4")
    run = BuildRun.start(method="silo_holdings build", script=__file__, reason=reason,
                         input_files=[snapshot, data_dir / "equity_intelligence.db"])
    counts: dict[str, int] = {}
    try:
        run.write(con)
        ie = src.execute("SELECT isin, entity_id FROM isin_entity").df()
        ents = None
        if limit_entities:
            ents = set(sorted(ie["entity_id"].dropna().unique())[:limit_entities])
        # --- isin_entity (C3_check_4/F04): full ISIN->entity map so non-equity-only
        # panel entities are excludable from label coverage; sliced when ents is set ---
        ie_out = ie[ie["entity_id"].isin(ents)].copy() if ents is not None else ie.copy()
        ie_out["run_id"] = run.run_id
        ie_out["src_row"] = "isin_entity:" + ie_out["isin"].astype(str)
        con.register("_ie", ie_out)
        con.execute("CREATE TABLE isin_entity AS SELECT * FROM _ie")
        counts["isin_entity"] = len(ie_out)
        windows = _windows_from(src)

        # --- company_industry (canonical labels, dated, by ISIN) ---
        ci, unlab = _build_company_industry(src, data_dir, ents, extra_csv, bse_industry_master)
        ci["run_id"] = run.run_id
        ci["src_row"] = ("company_industry:" + ci["isin"].astype(str))
        con.register("_ci", ci)
        con.execute("CREATE TABLE company_industry AS SELECT * FROM _ci")
        counts["company_industry"] = len(ci)
        counts["bse_master_labelled"] = int(ci["label_source"].eq("bse_master").sum()) if "label_source" in ci else 0
        unlab["run_id"] = run.run_id
        con.register("_unlab", unlab)
        con.execute("CREATE TABLE unlabelled_entities AS SELECT * FROM _unlab")
        counts["unlabelled_entities"] = len(unlab)

        # --- bse_insider_known_at (F21, audit_02 HIGH): parse FIRST, before
        # insider_trades_v2, reusing this one parsed frame both for the
        # bse_insider_known_at table (written below) and to backfill the NULL
        # known_at_utc of BSE v2b rows (EI known_at is NULL on all BSE rows;
        # the depository date in raw_json is the PIT bound). The map covers
        # every row regardless of the entity slice; the table keeps the slice.
        bi_all = src.execute("SELECT file, line_no, isin, raw_json FROM bse_insider").df()
        bi_all["entity_id"] = bi_all["isin"].astype(str).str[:7]
        bi_all["known_at_utc"] = ([parse_bse_insider_known_at_utc(r) for r in bi_all["raw_json"]]
                                  if not bi_all.empty else pd.Series(dtype="datetime64[ns]"))
        bi_all["src_row"] = (bi_all["file"].astype(str) + ":" + bi_all["line_no"].astype(str)
                             if not bi_all.empty else pd.Series(dtype="string"))
        bse_known_map = bse_insider_known_at_map(bi_all)
        bi_table = bi_all[bi_all["entity_id"].isin(ents)].copy() if ents is not None else bi_all.copy()

        # --- canonical insider: nse_insider + XBRL PIT + BSE rows of insider_trades_v2 ---
        ins = src.execute("""SELECT symbol, acquirer_name AS person_raw, person_category, transaction_type,
            acquisition_mode, securities_qty, securities_value, TRY_CAST(intimation_date AS DATE) AS intimation_date,
            TRY_CAST(acq_from AS DATE) AS trade_from, known_at_utc, did FROM nse_insider
            WHERE known_at_utc IS NOT NULL AND transaction_type IN ('Buy','Sell')""").df()
        ins["intimation_date"] = ins["intimation_date"].fillna(pd.to_datetime(ins["known_at_utc"], utc=True).dt.tz_convert("Asia/Kolkata").dt.date)
        ins["src_row"] = "nse_insider:" + ins["did"].astype(str)
        ins["source_feed"] = "nse_insider"
        ins["prev_app_id"] = pd.NA
        xbrl = _xbrl_insider(src)
        frames = [ins] + ([xbrl] if not xbrl.empty else [])
        try:
            v2b = _sqlite_frame(data_dir, "insider_trades_v2", """
                SELECT symbol, person_name AS person_raw, person_category, transaction_type, mode AS acquisition_mode,
                       qty AS securities_qty, value_inr AS securities_value,
                       trade_from, known_at AS known_at_utc,
                       source_key AS src_row, isin AS isin_v2
                FROM insider_trades_v2 WHERE source='bse'""")
            if not v2b.empty:
                v2b["source_feed"] = "insider_trades_v2_bse"
                v2b["prev_app_id"] = pd.NA
                v2b["intimation_date"] = pd.NaT
                # audit_02 HIGH: carry bse_insider_known_at into v2 (fill NULLs
                # only, preserve held values) and normalise BUY/SELL case.
                _bse_null_before = int(pd.to_datetime(v2b["known_at_utc"], errors="coerce").isna().sum())
                v2b = fill_bse_insider_known_at(v2b, bse_known_map)
                counts["insider_bse_known_at_filled"] = _bse_null_before - int(
                    pd.to_datetime(v2b["known_at_utc"], errors="coerce").isna().sum())
                v2b = normalize_insider_transaction_types(v2b)
                frames.append(v2b)
        except Exception:
            v2b = pd.DataFrame()
        canon = pd.concat(frames, ignore_index=True, sort=False)
        canon["known_at_utc"] = pd.to_datetime(canon["known_at_utc"], utc=True, errors="coerce").dt.tz_localize(None)
        canon["trade_from"] = pd.to_datetime(canon["trade_from"], errors="coerce")
        canon["intimation_date"] = pd.to_datetime(canon["intimation_date"], errors="coerce")
        # audit_02 HIGH: normalise side case (BUY->Buy, SELL->Sell) BEFORE
        # resolve/dedup/value_signed_clean so BSE buys dedup against NSE buys
        # and get a positive value_signed_clean.
        canon = normalize_insider_transaction_types(canon)
        canon = resolve_insider_entities(canon, windows)
        if "isin_v2" in canon:
            fill = canon["isin_resolved"].isna() & canon["isin_v2"].notna()
            canon.loc[fill, "isin_resolved"] = canon.loc[fill, "isin_v2"]
            canon["entity_id"] = canon["isin_resolved"].astype("string").str[:7]
        # R3: NULL-ISIN rows leave the canonical table for insider_unresolved (reason
        # per row). Split before the slice filter: unresolved rows have no entity, so a
        # slice cannot attribute them — the table shows the global unresolved set.
        canon, canon_unres = split_unresolved_insider(canon)
        if ents is not None:
            canon = canon[canon["entity_id"].isin(ents)].copy()
        # Same-day close per entity for value validation (F06), NSE preferred by window join.
        canon["day"] = pd.to_datetime(canon["known_at_utc"], utc=True).dt.tz_convert("Asia/Kolkata").dt.normalize().dt.tz_localize(None)
        keys_df = canon[["entity_id", "day"]].drop_duplicates()
        src.register("_ins_keys", keys_df)
        try:
            px = src.execute("""SELECT k.entity_id, k.day, any_value(p.close) AS close
                                FROM _ins_keys k JOIN px_daily p
                                  ON p.entity_id=k.entity_id AND p.date=k.day AND p.exch='NSE'
                                GROUP BY 1,2""").df()
        finally:
            src.unregister("_ins_keys")
        canon = canon.merge(px, on=["entity_id", "day"], how="left")
        canon = validate_insider_values(canon)
        canon = dedup_canonical_insider(canon)
        canon["isin"] = canon["isin_resolved"]
        canon["value_signed_clean"] = np.where(canon["transaction_type"].eq("Buy"), canon["securities_value_clean"], -canon["securities_value_clean"])
        keep_cols = ["entity_id", "isin", "symbol", "person_raw", "person_norm", "person_category",
                     "transaction_type", "acquisition_mode", "securities_qty", "securities_value",
                     "securities_value_clean", "value_signed_clean", "value_quarantined", "implied_price",
                     "close_used", "trade_from", "intimation_date", "known_at_utc", "source_feed",
                     "src_row", "prev_app_id", "app_id", "submission_type", "is_superseded", "superseded_by", "resolve_rule"]
        canon_out = canon[[c for c in keep_cols if c in canon.columns]].copy()
        canon_out["run_id"] = run.run_id
        con.register("_ins", canon_out)
        con.execute("CREATE TABLE insider_trades_v2 AS SELECT * FROM _ins")
        counts["insider_trades_v2"] = len(canon_out)
        counts["insider_quarantined"] = int(canon_out["value_quarantined"].sum()) if "value_quarantined" in canon_out else 0
        counts["insider_superseded"] = int(canon_out["is_superseded"].sum())
        canon_unres = validate_insider_values(canon_unres)
        canon_unres["isin"] = canon_unres.get("isin_resolved", pd.Series(pd.NA, index=canon_unres.index, dtype="string"))
        canon_unres["value_signed_clean"] = np.where(canon_unres["transaction_type"].eq("Buy"),
                                                     canon_unres["securities_value_clean"], -canon_unres["securities_value_clean"])
        unres_cols = [c for c in keep_cols if c in canon_unres.columns] + ["unresolved_reason"]
        unres_out = canon_unres[unres_cols].copy()
        unres_out["run_id"] = run.run_id
        con.register("_ins_unres", unres_out)
        con.execute("CREATE TABLE insider_unresolved AS SELECT * FROM _ins_unres")
        counts["insider_unresolved"] = len(unres_out)

        # --- shp_index_clean / shp_index_events (F13) ---
        shp = src.execute("SELECT record_id, symbol, isin, quarter_end, promoter_pct, public_pct, known_at_utc FROM shp_index").df()
        shp_clean, shp_events = clean_shp_frame(shp, windows, ie)
        if ents is not None:
            shp_clean = shp_clean[shp_clean["entity_id"].isin(ents)]
            shp_events = shp_events[shp_events["entity_id"].isin(ents)]
        for name, frame in (("shp_index_clean", shp_clean), ("shp_index_events", shp_events)):
            f = frame.copy()
            f["run_id"] = run.run_id
            f["src_row"] = "shp_index:" + f.get("record_id", pd.Series("", index=f.index)).astype(str)
            f = f.drop(columns=["record_id"], errors="ignore")
            con.register(f"_shp_{name}", f)
            con.execute(f"CREATE TABLE {name} AS SELECT * FROM _shp_{name}")
            counts[name] = len(f)

        # --- reg30_entity_map (F16): every priced entity, BSE scrip if held, NSE path flagged ---
        sm = src.execute("SELECT isin, nse_symbol, bse_code FROM security_master").df()
        ent_isins = ie.groupby("entity_id")["isin"].agg(list).rename("isins")
        nse_sym = sm.dropna(subset=["nse_symbol"]).groupby(sm["isin"].astype(str).str[:7])["nse_symbol"].agg(lambda s: s.mode().iloc[0])
        bse_map = src.execute("""SELECT substr(isin,1,7) ent, any_value(CAST(sc_code AS VARCHAR)) sc
                                 FROM bse_code_isin WHERE isin IS NOT NULL GROUP BY 1""").df()
        sm_bse = sm.dropna(subset=["bse_code"]).groupby(sm["isin"].astype(str).str[:7])["bse_code"].agg(lambda s: s.mode().iloc[0])
        reg = pd.DataFrame({"entity_id": ent_isins.index})
        reg["isins"] = ent_isins.values
        reg["nse_symbol"] = reg["entity_id"].map(nse_sym)
        reg["bse_scrip_cd"] = reg["entity_id"].map(bse_map.set_index("ent")["sc"]).fillna(reg["entity_id"].map(sm_bse))
        reg["has_bse_mapping"] = reg["bse_scrip_cd"].notna()
        # R6/F16: NSE announcement files (T-290) are a first-class feed for NSE-only entities.
        nse_ann = load_nse_announcement_files(nse_announcements_dir)
        nse_cov = nse_coverage_isin_map(nse_announcements_dir)
        nse_ann_resolved = resolve_nse_announcement_entities(nse_ann, windows, nse_cov) if not nse_ann.empty else nse_ann
        nse_entities = {str(v)[:7] for v in nse_cov.values()}
        if not nse_ann_resolved.empty and "entity_id" in nse_ann_resolved.columns:
            nse_entities |= {str(e) for e in nse_ann_resolved["entity_id"].dropna().unique()}
        reg["announcement_source"] = np.where(
            reg["has_bse_mapping"], "bse_ann",
            np.where(reg["entity_id"].isin(nse_entities), "nse_announcements", "nse_missing"))
        reg["src_row"] = "reg30_entity_map:" + reg["entity_id"].astype(str)
        reg["run_id"] = run.run_id
        if ents is not None:
            reg = reg[reg["entity_id"].isin(ents)]
        con.register("_reg", reg)
        con.execute("CREATE TABLE reg30_entity_map AS SELECT * FROM _reg")
        counts["reg30_entity_map"] = len(reg)
        counts["reg30_nse_announcements_entities"] = int(len(nse_entities))
        # --- reg30_announcements (F16): classified NSE rows, entity-level, audit trail ---
        reg30_ann = build_reg30_announcements(
            classify_nse_announcements(nse_ann_resolved) if not nse_ann_resolved.empty else nse_ann_resolved,
            run.run_id)
        if ents is not None and not reg30_ann.empty:
            reg30_ann = reg30_ann[reg30_ann["entity_id"].isin(ents)].copy()
        con.register("_reg30ann", reg30_ann)
        con.execute("CREATE TABLE reg30_announcements AS SELECT * FROM _reg30ann")
        counts["reg30_announcements"] = len(reg30_ann)
        counts["reg30_nse_veto_rows"] = int(reg30_ann["veto_any"].sum()) if not reg30_ann.empty and "veto_any" in reg30_ann else 0
        counts["reg30_nse_unresolved_rows"] = int(nse_ann_resolved["entity_id"].isna().sum()) if not nse_ann_resolved.empty and "entity_id" in nse_ann_resolved.columns else 0

        # --- symbol_isin_history rebuilt (F21/F26): BSE windows extended back via security_master ---
        hist_nse = src.execute("SELECT symbol, isin, first_date, last_date FROM symbol_isin_history WHERE exchange='NSE'").df()
        hist_nse["exchange"] = "NSE"
        bse_hist = src.execute("""SELECT CAST(sc_code AS VARCHAR) symbol, isin,
            CAST(first_date AS VARCHAR) first_date, CAST(last_date AS VARCHAR) last_date
            FROM bse_code_isin WHERE isin IS NOT NULL""").df()
        sm2 = src.execute("""SELECT CAST(bse_code AS VARCHAR) symbol, isin,
            CAST(first_trade AS VARCHAR) first_date, CAST(last_trade AS VARCHAR) last_date
            FROM security_master WHERE bse_code IS NOT NULL AND isin IS NOT NULL""").df()
        bse_all = pd.concat([bse_hist, sm2], ignore_index=True)
        bse_all["first_date"] = pd.to_datetime(bse_all["first_date"], errors="coerce").dt.strftime("%Y-%m-%d")
        bse_all["last_date"] = pd.to_datetime(bse_all["last_date"], errors="coerce").dt.strftime("%Y-%m-%d")
        bse_g = bse_all.groupby(["symbol", "isin"], as_index=False).agg(first_date=("first_date", "min"), last_date=("last_date", "max"))
        bse_g["exchange"] = "BSE"
        hist = pd.concat([hist_nse, bse_g], ignore_index=True)
        hist["run_id"] = run.run_id
        hist["src_row"] = hist["exchange"] + ":" + hist["symbol"].astype(str) + ":" + hist["isin"].astype(str)
        con.register("_hist", hist)
        con.execute("CREATE TABLE symbol_isin_history AS SELECT * FROM _hist")
        counts["symbol_isin_history"] = len(hist)

        # --- F21 (C3_check_3 decision): SERVED known_at = ex-date fallback for EVERY action;
        # the announcement matcher is informational only (candidate_* columns, unverified).
        # Held broadcast_date is 100% NULL and announcement-derived dates still carried
        # residual look-ahead after three checker rounds, so they are never served.
        ca_all = src.execute("""SELECT id, isin, symbol, subject, action_type, ex_date, broadcast_date
                                 FROM corporate_actions""").df()
        ca_all["entity_id"] = ca_all["isin"].astype(str).str[:7]
        ca_all["action_kind"] = [canonical_action_kind(t, s) for t, s in zip(ca_all["action_type"], ca_all["subject"])]
        ca_scope = ca_all.copy()
        if ents is not None:
            ca_scope = ca_scope[ca_scope["entity_id"].isin(ents)]
        # BSE announcements with any action keyword (bounded load; scrip -> entity via masters).
        scrip_ent: dict[str, str] = {}
        for q in ("SELECT CAST(sc_code AS VARCHAR) sc, isin FROM bse_code_isin WHERE isin IS NOT NULL",
                  "SELECT CAST(bse_code AS VARCHAR) sc, isin FROM security_master WHERE bse_code IS NOT NULL AND isin IS NOT NULL"):
            try:
                for sc_v, is_v in src.execute(q).fetchall():
                    if sc_v is not None and is_v:
                        scrip_ent[str(sc_v).strip()] = str(is_v)[:7]
            except duckdb.Error:
                pass
        kw_sql = " OR ".join(f"lower(NEWSSUB) LIKE '%{k}%' OR lower(HEADLINE) LIKE '%{k}%'"
                             for k in ("dividend", "bonus", "sub-division", "stock split", "rights",
                                       "buy back", "buyback", "demerg", "scheme of arrangement", "amalgamation"))
        bse_ann_ca = src.execute(
            f"""SELECT NEWSID, CAST(SCRIP_CD AS VARCHAR) sc, NEWSSUB, HEADLINE, known_at_utc
                FROM bse_ann WHERE known_at_utc IS NOT NULL AND ({kw_sql})""").df()
        bse_ann_ca["entity_id"] = bse_ann_ca["sc"].astype(str).str.strip().map(scrip_ent)
        bse_ann_ca = bse_ann_ca.dropna(subset=["entity_id"])
        if ents is not None:
            bse_ann_ca = bse_ann_ca[bse_ann_ca["entity_id"].isin(ents)]
        bse_unified = pd.DataFrame({
            "entity_id": bse_ann_ca["entity_id"].astype(str),
            "known_at_utc": pd.to_datetime(bse_ann_ca["known_at_utc"], utc=True, errors="coerce"),
            "text": (bse_ann_ca["NEWSSUB"].fillna("").astype(str) + " | " + bse_ann_ca["HEADLINE"].fillna("").astype(str)),
            "source_feed": "bse_announcement",
            "ann_id": bse_ann_ca["NEWSID"].astype(str),
            "src_row": "bse_ann:" + bse_ann_ca["NEWSID"].astype(str),
        }) if not bse_ann_ca.empty else pd.DataFrame(
            columns=["entity_id", "known_at_utc", "text", "source_feed", "ann_id", "src_row"])
        nse_unified = pd.DataFrame(columns=["entity_id", "known_at_utc", "text", "source_feed", "ann_id", "src_row"])
        if not nse_ann_resolved.empty:
            keep_nse = nse_ann_resolved[nse_ann_resolved["entity_id"].notna()].copy()
            if ents is not None:
                keep_nse = keep_nse[keep_nse["entity_id"].isin(ents)]
            if not keep_nse.empty:
                nse_unified = pd.DataFrame({
                    "entity_id": keep_nse["entity_id"].astype(str),
                    "known_at_utc": pd.to_datetime(keep_nse["known_at_utc"], utc=True, errors="coerce"),
                    "text": (keep_nse.get("desc", "").astype(str) + " | " + keep_nse.get("attchmntText", "").astype(str)),
                    "source_feed": "nse_announcement",
                    "ann_id": np.where(keep_nse.get("seq_id", "").astype(str).str.strip() != "",
                                       keep_nse.get("seq_id", "").astype(str), keep_nse.get("src_row", "").astype(str)),
                    "src_row": keep_nse.get("src_row", "").astype(str),
                })
        ann_unified = pd.concat([bse_unified, nse_unified], ignore_index=True, sort=False)
        ca_known = match_corporate_actions(ca_scope, ann_unified, run.run_id)
        con.register("_ca", ca_known)
        con.execute("CREATE TABLE corporate_action_known_at AS SELECT * FROM _ca")
        counts["corporate_action_known_at"] = len(ca_known)
        counts["corporate_actions_in_scope"] = int(ca_all["action_kind"].notna().sum())
        if not ca_known.empty:
            for src_name, n_src in ca_known["known_at_source"].value_counts().items():
                counts[f"corporate_action_known_at_{src_name}"] = int(n_src)
            counts["corporate_action_candidate_tier1"] = int(
                ca_known["candidate_match_tier"].eq("tier1").sum()) if "candidate_match_tier" in ca_known else 0
        counts["corporate_actions_broadcast_date_nonnull"] = int(ca_all["broadcast_date"].notna().sum())
        # bse_insider_known_at table: reuse the frame parsed BEFORE
        # insider_trades_v2 above (no second bse_insider scan); slice by entity.
        bi = bi_table.drop(columns=["raw_json"], errors="ignore").copy()
        counts["bse_insider_rows"] = len(bi)
        counts["bse_insider_parsed"] = int(pd.to_datetime(bi["known_at_utc"], errors="coerce").notna().sum()) if not bi.empty else 0
        bi["run_id"] = run.run_id
        if "src_row" in bi.columns:  # keep held column order: ..., run_id, src_row
            bi["src_row"] = bi.pop("src_row")
        con.register("_bi", bi)
        con.execute("CREATE TABLE bse_insider_known_at AS SELECT * FROM _bi")
        counts["bse_insider_known_at"] = len(bi)

        # --- F26/F30 corrected copies + fix tables (never rewrite equity_intelligence.db) ---
        idx = _sqlite_frame(data_dir, "mkt_nse_index_daily", "SELECT * FROM mkt_nse_index_daily")
        idx["date_raw"] = idx["date"]
        idx["date_iso"] = pd.to_datetime(idx["date"], format="%d/%m/%Y", errors="coerce").fillna(pd.to_datetime(idx["date"], errors="coerce")).dt.strftime("%Y-%m-%d")
        idx["date"] = idx["date_iso"]
        idx["run_id"] = run.run_id
        idx["src_row"] = "mkt_nse_index_daily:" + idx["date_raw"].astype(str) + ":" + idx["index_name"].astype(str)
        con.register("_idx", idx)
        con.execute("CREATE TABLE mkt_nse_index_daily_clean AS SELECT * FROM _idx")
        counts["mkt_nse_index_daily_clean"] = len(idx)

        sme = _sqlite_frame(data_dir, "mkt_nse_sme_daily", "SELECT * FROM mkt_nse_sme_daily")
        hdr = sme["symbol"].isna() | (sme["symbol"].astype(str).str.strip() == "")
        sme_clean = sme[~hdr].copy()
        sme_clean["run_id"] = run.run_id
        sme_clean["src_row"] = "mkt_nse_sme_daily:" + sme_clean["date"].astype(str) + ":" + sme_clean["symbol"].astype(str)
        con.register("_sme", sme_clean)
        con.execute("CREATE TABLE mkt_nse_sme_daily_clean AS SELECT * FROM _sme")
        counts["mkt_nse_sme_daily_clean"] = len(sme_clean)
        counts["mkt_nse_sme_header_rows_dropped"] = int(hdr.sum())

        bulk = _sqlite_frame(data_dir, "bulk_block_deals", "SELECT * FROM bulk_block_deals")
        bad_bulk = bulk["isin"].isna() | bulk["isin"].astype(str).str.startswith("INE_AUTO")
        bulk_clean = bulk[~bad_bulk].copy()
        bulk_clean["run_id"] = run.run_id
        bulk_clean["src_row"] = "bulk_block_deals:" + bulk_clean["id"].astype(str)
        con.register("_bulk", bulk_clean)
        con.execute("CREATE TABLE bulk_block_deals_clean AS SELECT * FROM _bulk")
        counts["bulk_block_deals_clean"] = len(bulk_clean)
        counts["bulk_block_deals_quarantined"] = int(bad_bulk.sum())

        pol = _sqlite_frame(data_dir, "policy_events", "SELECT * FROM policy_events")
        pol["effective_date_raw"] = pol["effective_date"]
        parsed = [parse_policy_date(v) for v in pol["effective_date"]]
        pol["effective_date_iso"] = [p[0] for p in parsed]
        pol["effective_date_format"] = [p[1] for p in parsed]
        pol["end_date_iso"] = [parse_policy_date(v)[0] for v in pol["end_date"]]
        pol["run_id"] = run.run_id
        pol["src_row"] = "policy_events:" + pol["id"].astype(str)
        con.register("_pol", pol)
        con.execute("CREATE TABLE policy_events_clean AS SELECT * FROM _pol")
        counts["policy_events_clean"] = len(pol)
        # D7: unparseable non-blank effective_dates go to an explicit reject table with reason.
        rej_mask = pol["effective_date_raw"].notna() & pol["effective_date_iso"].isna()
        rej = pol.loc[rej_mask, ["id", "effective_date_raw"]].copy()
        rej["reject_reason"] = "unparseable_effective_date_format"
        rej["run_id"] = run.run_id
        rej["src_row"] = "policy_events_reject:" + rej["id"].astype(str)
        con.register("_polrej", rej)
        con.execute("CREATE TABLE policy_events_reject AS SELECT * FROM _polrej")
        counts["policy_events_reject"] = len(rej)

        smc = _sqlite_frame(data_dir, "security_master", "SELECT * FROM security_master")
        smc["nse_listing_date_raw"] = smc["nse_listing_date"]
        smc["nse_listing_date_iso"] = pd.to_datetime(smc["nse_listing_date_raw"], format="%d-%b-%Y", errors="coerce")
        smc["run_id"] = run.run_id
        smc["src_row"] = "security_master:" + smc["isin"].astype(str)
        con.register("_smc", smc)
        con.execute("CREATE TABLE security_master_clean AS SELECT * FROM _smc")
        counts["security_master_clean"] = len(smc)

        tg = _sqlite_frame(data_dir, "tg_order_schedule", "SELECT * FROM tg_order_schedule")
        bad_tg = tg["isin"].isna() | tg["isin"].astype(str).str.startswith("INE_AUTO")
        tg_clean = tg[~bad_tg].copy()
        tg_clean["run_id"] = run.run_id
        tg_clean["src_row"] = "tg_order_schedule:" + tg_clean["order_id"].astype(str)
        con.register("_tg", tg_clean)
        con.execute("CREATE TABLE tg_order_schedule_clean AS SELECT * FROM _tg")
        counts["tg_order_schedule_clean"] = len(tg_clean)
        counts["tg_order_schedule_quarantined"] = int(bad_tg.sum())

        im = _sqlite_frame(data_dir, "index_membership", "SELECT * FROM index_membership")
        im["effective_from"] = pd.to_datetime(im["as_of"], errors="coerce")
        im["effective_to"] = pd.NaT
        im["pit_guard"] = "current_only_not_historical"
        im["run_id"] = run.run_id
        im["src_row"] = "index_membership:" + im["index_name"].astype(str) + ":" + im["symbol"].astype(str)
        con.register("_im", im)
        con.execute("CREATE TABLE index_membership_pit AS SELECT * FROM _im")
        counts["index_membership_pit"] = len(im)

        # Large tables: keyed fix tables only (assembly joins these; no 11.5M-row copies).
        eq_fix = src.execute("""SELECT CAST(sc_code AS VARCHAR) sc_code, isin,
            min(first_date) first_date, max(last_date) last_date FROM bse_code_isin GROUP BY 1,2""").df()
        eq_fix["run_id"] = run.run_id
        eq_fix["src_row"] = "mkt_bse_eq_daily_isin_fix:" + eq_fix["sc_code"].astype(str)
        con.register("_eqf", eq_fix)
        con.execute("CREATE TABLE mkt_bse_eq_daily_isin_fix AS SELECT * FROM _eqf")
        counts["mkt_bse_eq_daily_isin_fix"] = len(eq_fix)

        dpd = _sqlite_frame(data_dir, "daily_price_delivery",
                            "SELECT date, symbol, isin FROM daily_price_delivery WHERE isin LIKE 'INE_AUTO%'")
        dpd["run_id"] = run.run_id
        dpd["src_row"] = "daily_price_delivery:" + dpd["date"].astype(str) + ":" + dpd["symbol"].astype(str)
        con.register("_dpd", dpd)
        con.execute("CREATE TABLE daily_price_delivery_synth_fix AS SELECT * FROM _dpd")
        counts["daily_price_delivery_synth_fix"] = len(dpd)

        dv = _sqlite_frame(data_dir, "mkt_bse_delivery_daily", """
            SELECT date, sc_code, delivery_pct, deliverable_qty, volume FROM mkt_bse_delivery_daily
            WHERE delivery_pct > 100 OR deliverable_qty > volume""")
        dv["delivery_pct_clean"] = dv["delivery_pct"].clip(upper=100)
        dv["run_id"] = run.run_id
        dv["src_row"] = "mkt_bse_delivery_daily:" + dv["date"].astype(str) + ":" + dv["sc_code"].astype(str)
        con.register("_dv", dv)
        con.execute("CREATE TABLE mkt_bse_delivery_daily_fix AS SELECT * FROM _dv")
        counts["mkt_bse_delivery_daily_fix"] = len(dv)

        run.finish(con, bytes_written=out.stat().st_size if out.exists() else None,
                   notes=f"limit_entities={limit_entities}")
        return {"out": str(out), "run_id": run.run_id, "counts": counts}
    finally:
        con.close()
        src.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--silo", required=True, choices=[SILO_NAME])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--snapshot", type=Path,
                    default=Path("C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/truth_2026-12-08.duckdb"))
    ap.add_argument("--data-dir", type=Path, default=Path("C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data"))
    ap.add_argument("--extra-csv", type=Path, default=Path("D:/RealityEngine/t260_v7/company_industry_extra.csv"))
    ap.add_argument("--limit-entities", type=int, default=None, help="phase-1 slice: first N entities")
    ap.add_argument("--bse-industry-master", type=Path, default=None,
                    help="CSV: ISIN (or scrip code),industry,sector,group,as_of_date — fills unlabelled ISINs as label_source='bse_master', label_pit=0 (R2b); default: fetched master under raw/raw_market/bse_industry when present (R6), explicit flag wins")
    ap.add_argument("--nse-announcements-dir", type=Path, default=None,
                    help="per-symbol NSE announcement JSON dir (R6/F16); default: raw/raw_market/nse_announcements when present")
    a = ap.parse_args()
    print(build_silo(a.snapshot, a.out, data_dir=a.data_dir, extra_csv=a.extra_csv, limit_entities=a.limit_entities,
                     bse_industry_master=a.bse_industry_master, nse_announcements_dir=a.nse_announcements_dir))


if __name__ == "__main__":
    main()
