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
                "reg30_entity_map", "symbol_isin_history", "corporate_action_known_at",
                "bse_insider_known_at", "policy_events_reject"]
BSE_DEPOSITORY_KEY = "Date of credit/debit of shares in depository account/ transfer of physical shares"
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
}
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
    """Canonical Title-Case sector for one raw label; None for blank/generic (decision 8)."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    key = re.sub(r"\s+", " ", str(value).strip()).upper()
    if key in GENERIC_LABELS or key.startswith("OTHER "):
        return None
    return CANONICAL_SECTORS.get(key)


def normalize_person(name) -> str:
    """Upper-case, whitespace-collapsed person name (F10 dedup key)."""
    if name is None or (isinstance(name, float) and np.isnan(name)):
        return ""
    return re.sub(r"\s+", " ", str(name)).strip().upper()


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
    dkey = pd.to_datetime(out["trade_from"], errors="coerce").fillna(pd.to_datetime(out["intimation_date"], errors="coerce"))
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


def load_bse_industry_master(path, scrip_to_isin: dict) -> pd.DataFrame:
    """R2(b): optional BSE industry master CSV -> per-ISIN pit=0 static sector.

    Expected format (one row per security, header required)::

        ISIN,industry,sector,group,as_of_date        (ISIN may be omitted if scrip code given)
        INE001A01010,Finance - Housing,,Finance,2026-12-09
        533022,Computers - Software,Information Technology,,2026-12-09

    Columns are matched case-insensitively; scrip aliases: scrip_code, sc_code, bse_code,
    code. Sector resolution: canonical ``sector`` first, else keyword mapping of
    ``industry`` then ``group``. ``as_of_date`` becomes known_at (label_pit stays 0: a
    current master is static evidence, never PIT history). Rows with no resolvable ISIN
    or no sector are dropped. Returns isin, sector_bse_master, bse_master_known_at.
    """
    cols = ["isin", "sector_bse_master", "bse_master_known_at"]
    if path is None:
        return pd.DataFrame(columns=cols)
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
    records = []
    for i in range(len(raw)):
        isin = str(isin_c.iloc[i]).strip().upper() if pd.notna(isin_c.iloc[i]) else ""
        if not isin or isin.lower() == "nan":
            isin = scrip_to_isin.get(norm_scrip(scrip_c.iloc[i]), "") if i < len(scrip_c) else ""
        if not isin or len(isin) != 12:
            continue
        sector = canonical_sector(sector_c.iloc[i]) if i < len(sector_c) else None
        if sector is None:
            sector = segment_sector_of(industry_c.iloc[i]) or segment_sector_of(group_c.iloc[i])
        if sector is None:
            continue
        records.append({"isin": isin, "sector_bse_master": sector,
                        "bse_master_known_at": pd.to_datetime(asof_c.iloc[i], errors="coerce") if i < len(asof_c) else pd.NaT})
    out = pd.DataFrame(records, columns=cols)
    return out.drop_duplicates("isin", keep="last") if not out.empty else out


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
               bse_industry_master: Path | None = None) -> dict:
    snapshot, out = Path(snapshot), Path(out)
    data_dir = Path(data_dir) if data_dir else snapshot.parent.parent
    if extra_csv is None:
        extra_csv = Path("D:/RealityEngine/t260_v7/company_industry_extra.csv")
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
                       CAST(trade_from AS DATE) AS trade_from, CAST(known_at AS TIMESTAMP) AS known_at_utc,
                       source_key AS src_row, isin AS isin_v2
                FROM insider_trades_v2 WHERE source='bse'""")
            if not v2b.empty:
                v2b["source_feed"] = "insider_trades_v2_bse"
                v2b["prev_app_id"] = pd.NA
                v2b["intimation_date"] = pd.NaT
                frames.append(v2b)
        except Exception:
            v2b = pd.DataFrame()
        canon = pd.concat(frames, ignore_index=True, sort=False)
        canon["known_at_utc"] = pd.to_datetime(canon["known_at_utc"], utc=True, errors="coerce").dt.tz_localize(None)
        canon["trade_from"] = pd.to_datetime(canon["trade_from"], errors="coerce")
        canon["intimation_date"] = pd.to_datetime(canon["intimation_date"], errors="coerce")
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
        reg["announcement_source"] = np.where(reg["has_bse_mapping"], "bse_ann", "nse_missing")
        reg["src_row"] = "reg30_entity_map:" + reg["entity_id"].astype(str)
        reg["run_id"] = run.run_id
        if ents is not None:
            reg = reg[reg["entity_id"].isin(ents)]
        con.register("_reg", reg)
        con.execute("CREATE TABLE reg30_entity_map AS SELECT * FROM _reg")
        counts["reg30_entity_map"] = len(reg)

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

        # --- F21 fix tables: corporate_actions known_at parse; bse_insider depository dates ---
        ca = src.execute("SELECT id, broadcast_date, fetched_at FROM corporate_actions").df()
        ca["known_at_utc"] = corporate_action_known_at_utc(ca["broadcast_date"])
        ca["known_at_parse"] = np.where(ca["broadcast_date"].isna(), "broadcast_date_missing", "broadcast_date_eod_ist")
        ca["run_id"] = run.run_id
        ca["src_row"] = "corporate_actions:" + ca["id"].astype(str)
        con.register("_ca", ca.drop(columns=["broadcast_date", "fetched_at"]))
        con.execute("CREATE TABLE corporate_action_known_at AS SELECT * FROM _ca")
        counts["corporate_action_known_at"] = len(ca)
        bi = src.execute("SELECT file, line_no, raw_json FROM bse_insider").df()
        if ents is not None:
            bi = bi.head(0)  # slice mode: depository parse proven by unit test; full parse at full build
        bi["known_at_utc"] = [parse_bse_insider_known_at_utc(r) for r in bi["raw_json"]]
        bi = bi.drop(columns=["raw_json"])
        bi["run_id"] = run.run_id
        bi["src_row"] = bi["file"].astype(str) + ":" + bi["line_no"].astype(str)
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
                    help="CSV: ISIN (or scrip code),industry,sector,group,as_of_date — fills unlabelled ISINs as label_source='bse_master', label_pit=0 (R2b)")
    a = ap.parse_args()
    print(build_silo(a.snapshot, a.out, data_dir=a.data_dir, extra_csv=a.extra_csv, limit_entities=a.limit_entities,
                     bse_industry_master=a.bse_industry_master))


if __name__ == "__main__":
    main()
