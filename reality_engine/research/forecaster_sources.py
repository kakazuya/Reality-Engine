"""T-280/T-305: strictly point-in-time features from the non-results sources.

T-280 built the 8 original groups from the truth snapshot. T-305 adds 4 W4
dated public groups read from ``D:/RealityEngine/w4_sources/*.db``
(``w4_news``, ``w4_crisil``, ``w4_reg_actions``, ``w4_nsdl_fpi_sector``):
SQLite opened only through ``connect_ro``, rows filtered to
``timestamp_origin = 'source'``, ``published_at`` mapped to a trading session by
the same 15:30 IST rule, with known W4 false tags removed (see
``docs/W4_DATED_SOURCES.md``). A missing store gives NaN for its group.

For W2 growth forecasting & attribution. Every feature at a panel date uses
only facts whose ``known_at_utc`` was public at or before 15:30 IST on that
date (``factor_weights.pit_sessions``: after the close -> next session).
Symbol-keyed feeds (NSE insider/deals/SAST/short) are mapped to the permanent
``entity_id`` through date-windowed symbol->ISIN maps, never through today's
symbol alone. Insider buys/sells come from ``nse_insider`` (to 2026-05-02)
plus the PIT XBRL feed ``nse_pit_filings`` + ``nse_pit_xbrl_facts``
(2026-05-02 onward, WF-05); a Revision supersedes its Original via
``prev_app_id`` (the Original's disclosures are excluded entirely). BSE insider (``known_at_utc`` is NULL in
the snapshot) is dated from the depository credit/debit date in ``raw_json``
plus a conservative +7 calendar days, and only supplements promoter
sell/pledge features, deduplicated against the NSE/PIT rows.

Read-only on the snapshot; writes only the optional ``out_parquet``.

Run::

    python -m reality_engine.research.forecaster_sources \
        --snapshot D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb \
        --panel D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet \
        --out D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/source_features.parquet
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.db.readonly import QueryTimeout, connect_ro
from reality_engine.identity import entity_for_isin, isin_entity_windows_sql
from reality_engine.research.factor_weights import (
    _attach_entity,
    _attach_entity_df,
    _windows_from_map,
    pit_sessions,
)

W3M, W6M, W90D, W1Y = 91, 183, 90, 365
W1M = 31  # W4 1-month window: (date - 31d, date]


def _default_w4_root() -> Path | None:
    """W4 store folder; ``None`` when ``REALITY_DATA_ROOT`` is set to '' (offline tests)."""
    if os.environ.get("REALITY_DATA_ROOT") == "":
        return None
    return Path(os.environ.get("REALITY_W4_ROOT", "D:/RealityEngine/w4_sources"))


ORDER_SUBCAT = "Award of Order / Receipt of Order"
EQUITY_RAISE_SUBCATS = (
    "Raising of Funds",
    "Preferential Issue",
    "Allotment of Equity Shares",
    "Allotment of Warrants",
)
DEBT_RAISE_SUBCAT = "Funds raising by issuance of Debt Securities by Large Entities"
MEET_SUBCATS = ("Earnings Call Transcript", "Analyst / Investor Meet")

SOURCE_GROUPS: dict[str, tuple[str, ...]] = {
    "insider_buying": (
        "ins_buy_val_mcap_3m",
        "ins_buy_val_mcap_12m",
        "ins_buy_count_3m",
        "ins_buy_cluster_91d",
        "ins_nonprom_sell_mcap_3m",
    ),
    "promoter_selling": (
        "promoter_pct",
        "promoter_chg_1q",
        "promoter_chg_4q",
        "prom_sell_val_mcap_3m",
        "prom_sell_val_mcap_12m",
        "prom_net_pledge_mcap_3m",
    ),
    "order_wins": (
        "order_win_count_3m",
        "order_win_count_1y",
        "order_win_val_to_mcap_1y",
        "order_win_val_to_rev_1y",
        "order_win_any_90d",
    ),
    "fund_raises": (
        "fr_equity_count_1y",
        "fr_debt_count_1y",
        "fr_any_90d",
        "fr_amount_to_mcap_1y",
    ),
    "guidance_calls": (
        "has_concall_1y",
        "cc_demand_net_pos",
        "cc_margin_net_pos",
        "cc_pricing_net_pos",
        "cc_guidance_net_pos",
        "cc_capex_share",
        "cc_orderbook_share",
        "cc_risk_share",
        "cc_pushback_share",
        "cc_overall_tone",
        "bse_meet_count_1y",
    ),
    "holdings_flows": (
        "deal_net_mcap_3m",
        "deal_net_mcap_6m",
        "inst_deal_net_mcap_3m",
        "sast_acq_count_1y",
        "short_qty_shares_3m",
        "delivery_3m",
        "delivery_1m_vs_3m",
        "delivery_spike_count_3m",
        "vol_spike_count_3m",
        "mkt_fii_net_3m",
        "mkt_dii_net_3m",
    ),
    "price_momentum": (
        "mom_12_1",
        "mom_6_1",
        "mom_3_1",
        "reversal_1m",
        "vol_12m",
        "size",
        "tech_52w_high_prox",
        "tech_dist_sma200",
        "tech_dist_sma50",
        "tech_rsi_14",
        "earnings_yield_recurring",
        "ps_ratio",
        "pe_ratio",
        "ocf_yield",
    ),
    "policy": (
        "policy_sector_net_6m",
        "policy_sector_pos_6m",
        "policy_sector_neg_6m",
        "policy_sector_net_1y",
        "policy_direct_net_1y",
    ),
    # --- T-305: W4 dated public stores (point-in-time, timestamp_origin='source') ---
    "w4_news": (
        "w4_news_count_1m",
        "w4_news_count_3m",
        "w4_news_tone_1m",
        "w4_news_tone_3m",
        "w4_news_tone_chg_1m_3m",
    ),
    "w4_crisil": (
        "w4_crisil_net_1y",
        "w4_crisil_upgrade_1y",
        "w4_crisil_downgrade_1y",
        "w4_crisil_action_count_1y",
    ),
    "w4_reg_actions": (
        "w4_reg_rbi_count_3m",
        "w4_reg_rbi_tone_3m",
        "w4_reg_sebi_policy_count_6m",
        "w4_reg_sebi_enf_sector_6m",
        "w4_reg_sector_total_3m",
    ),
    "w4_nsdl_fpi_sector": (
        "w4_nsdl_fpi_sec_net_1m",
        "w4_nsdl_fpi_sec_net_3m",
        "w4_nsdl_fpi_sec_net_6m",
        "w4_nsdl_fpi_sec_auc_share",
    ),
    # --- T-307: W7 economy quantities (monthly_quantity_panel, T-297) ---
    # Not built from the snapshot by build_source_features (all-NaN there);
    # wired in by joining the PIT w7_quantity_features parquet on
    # (date, entity_id) into the panel before fitting (Colab notebook stage 0,
    # or any prebuilt panel that already carries these columns). Panels
    # without these columns are unaffected: prepare_feature_matrix only
    # picks columns that are present.
    "w7_quantities": (
        "order_book_to_rev",
        "capacity_yoy_pct",
        "capacity_utilisation_pct",
        "volume_yoy_pct",
        "inventory_to_rev",
        "raw_material_to_rev",
    ),
}

# --------------------------------------------------------------------------- #
# Small pure helpers (unit-tested without a database)
# --------------------------------------------------------------------------- #
_UNIT_MULT = {
    "crore": 1e7, "crores": 1e7, "cr": 1e7, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5,
    "lacs": 1e5, "million": 1e6, "mn": 1e6, "billion": 1e9, "bn": 1e9,
}
_AMOUNT_RE = re.compile(
    r"(?:rs\.?|inr|₹)\s*([\d][\d,]*\.?\d*)\s*(crores?|cr\.?|lakhs?|lacs?|millions?|mn|billions?|bn)?",
    re.IGNORECASE,
)
_BARE_RE = re.compile(r"([\d][\d,]*\.?\d*)\s*(crores?|millions?|billions?)\b", re.IGNORECASE)


def parse_inr_amount(text) -> float:
    """Largest INR amount stated in ``text`` (Rs/INR crore/lakh/million...)."""
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return np.nan
    s = str(text)
    best = np.nan
    for m in _AMOUNT_RE.finditer(s):
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        unit = (m.group(2) or "").strip(".").lower()
        v *= _UNIT_MULT.get(unit, 1.0)
        if np.isnan(best) or v > best:
            best = v
    if np.isnan(best):
        for m in _BARE_RE.finditer(s):
            try:
                v = float(m.group(1).replace(",", "")) * _UNIT_MULT[m.group(2).lower()]
            except (ValueError, KeyError):
                continue
            if np.isnan(best) or v > best:
                best = v
    return best


def parse_inr_amounts(series: pd.Series) -> pd.Series:
    return series.map(parse_inr_amount).astype(float)


def _clean_str(s) -> str:
    if s is None:
        return ""
    if not isinstance(s, str):
        try:
            if pd.isna(s):
                return ""
        except (TypeError, ValueError):
            pass
    return str(s)


def person_norm(name) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _clean_str(name).lower()).strip()


def normalize_text(s) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _clean_str(s).lower()).strip()


def sector_match(policy_sector: str, company_sector: str) -> bool:
    """Normalized sector match: equal, or one contains the other."""
    a, b = normalize_text(policy_sector), normalize_text(company_sector)
    return bool(a and b and (a == b or a in b or b in a))


def direction_sign(value) -> float:
    """cc_items direction -> +1 raised/improving, -1 lowered/deteriorating, else 0."""
    s = normalize_text(value)
    if not s or s in {"unclear", "none"}:
        return np.nan
    if any(k in s for k in ("rais", "improv", "positive", "increas", "higher", "up")):
        return 1.0
    if any(k in s for k in ("lower", "deterior", "negative", "declin", "down", "reduc")):
        return -1.0
    return 0.0


def quarter_end_from_q_fy(q, fy):
    """(period_q 1-4, period_fy 2-digit Indian FY) -> calendar quarter end."""
    try:
        q, fy = int(q), int(fy)
    except (TypeError, ValueError):
        return pd.NaT
    if q not in (1, 2, 3, 4) or not (0 <= fy <= 99):
        return pd.NaT
    end_year = 2000 + fy  # FY24 ends Mar 2024
    return {
        1: pd.Timestamp(end_year - 1, 6, 30),
        2: pd.Timestamp(end_year - 1, 9, 30),
        3: pd.Timestamp(end_year - 1, 12, 31),
        4: pd.Timestamp(end_year, 3, 31),
    }[q]


_INST_PATTERNS = (
    "MUTUAL FUND", "MUTUALFUND", "ASSET MANAGEMENT", "INSURANCE", "LIC OF INDIA",
    "FOREIGN", "FII", "FPI", "SECURITIES PVT", "CAPITAL MARKETS",
)


def is_institutional_client(name) -> bool:
    s = str(name or "").upper()
    return ("MUTUAL" in s or "INSURANCE" in s or "FOREIGN" in s or "LIC OF" in s
            or "FII" in s or "FPI" in s or "ASSET MANAGEMENT" in s)


# --------------------------------------------------------------------------- #
# Connection / mapping plumbing
# --------------------------------------------------------------------------- #
def _tables(con) -> set[str]:
    return {r[0] for r in con.execute("SHOW TABLES").fetchall()}


def _isin_entity(con) -> pd.DataFrame:
    """(isin, entity_id, valid_from, valid_to) segment windows (T-307 r3).

    Every consumer in this module picks its segment through the shared
    time-aware pick (factor_weights._attach_entity/_attach_entity_df) on these
    windows, so a reused ISIN's dated row lands on exactly one segment.
    """
    return con.execute(isin_entity_windows_sql(con)).df()


def _symbol_windows(con) -> pd.DataFrame:
    frames = []
    tabs = _tables(con)
    if "nse_symbol_isin" in tabs:
        frames.append(con.execute(
            "SELECT symbol, isin, TRY_CAST(first_date AS DATE) AS first_date,"
            " TRY_CAST(last_date AS DATE) AS last_date FROM nse_symbol_isin").df())
    if "symbol_isin_history" in tabs:
        frames.append(con.execute(
            "SELECT symbol, isin, TRY_CAST(first_date AS DATE) AS first_date,"
            " TRY_CAST(last_date AS DATE) AS last_date FROM symbol_isin_history"
            " WHERE exchange = 'NSE'").df())
    if not frames:
        return pd.DataFrame(columns=["symbol", "isin", "first_date", "last_date"])
    both = pd.concat(frames, ignore_index=True).dropna(subset=["symbol", "isin"])
    both["first_date"] = pd.to_datetime(both["first_date"])
    both["last_date"] = pd.to_datetime(both["last_date"])
    return both.groupby(["symbol", "isin"], as_index=False).agg(
        first_date=("first_date", "min"), last_date=("last_date", "max"))


def _bse_code_windows(con) -> pd.DataFrame:
    if "bse_code_isin" not in _tables(con):
        return pd.DataFrame(columns=["sc_code", "isin", "first_date", "last_date"])
    w = con.execute(
        "SELECT CAST(sc_code AS VARCHAR) AS sc_code, isin,"
        " TRY_CAST(first_date AS DATE) AS first_date,"
        " TRY_CAST(last_date AS DATE) AS last_date FROM bse_code_isin").df()
    w["first_date"] = pd.to_datetime(w["first_date"])
    w["last_date"] = pd.to_datetime(w["last_date"])
    return w


def _map_via_windows(events: pd.DataFrame, windows: pd.DataFrame, key: str,
                     isin_entity: pd.DataFrame) -> pd.DataFrame:
    """Attach entity_id to symbol/sc_code events using date-windowed maps."""
    if events.empty or windows.empty:
        return events.iloc[0:0].copy()
    ev = events.copy()
    ev["_orig"] = ev.index
    ev["_day"] = pd.to_datetime(ev["_ist_day"])
    m = ev.merge(windows, left_on=key, right_on=key, how="inner")
    m = m[(m["_day"] >= m["first_date"]) & (m["_day"] <= m["last_date"])]
    # Time-aware (T-307 r3): segment whose window holds the event IST day; no fan-out.
    m = _attach_entity_df(m, _windows_from_map(isin_entity), isin_col="isin",
                          day_col="_day", how="inner")
    return m


def _ist_day(known_at_utc: pd.Series) -> pd.Series:
    s = pd.to_datetime(known_at_utc, utc=True, errors="coerce")
    return s.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None).dt.normalize()


def _sessions(con, panel: pd.DataFrame) -> pd.DatetimeIndex:
    if "px_daily" in _tables(con):
        try:
            d = con.execute(
                "SELECT DISTINCT date FROM px_daily WHERE exch = 'NSE' ORDER BY date").df()
            if len(d):
                return pd.DatetimeIndex(pd.to_datetime(d["date"]))
        except Exception:
            pass
    return pd.DatetimeIndex(sorted(pd.to_datetime(panel["date"]).dropna().unique()))


# --------------------------------------------------------------------------- #
# Rolling-window aggregation over the panel grid (vectorized per entity)
# --------------------------------------------------------------------------- #
def _panel_groups(panel: pd.DataFrame):
    """entity -> (row positions, dates_ns) for positional slicing (panel index is 0..n-1)."""
    groups = {}
    ents = panel["entity_id"].astype(str).to_numpy()
    dates = panel["date"].to_numpy(dtype="datetime64[ns]")
    order = np.argsort(ents, kind="stable")
    sorted_ents = ents[order]
    bounds = np.flatnonzero(np.r_[True, sorted_ents[1:] != sorted_ents[:-1], True])
    for lo, hi in zip(bounds[:-1], bounds[1:]):
        pos = order[lo:hi]
        groups[sorted_ents[lo]] = (pos, dates[pos])
    return groups


def _event_groups(events: pd.DataFrame, value_cols):
    """entity -> (avail_ns sorted, {col: cumulative sums})."""
    groups = {}
    if events is None or events.empty:
        return groups
    ev = events.assign(_e=events["entity_id"].astype(str)).sort_values(
        ["_e", "avail_date"], kind="stable")
    av_all = ev["avail_date"].to_numpy(dtype="datetime64[ns]")
    ents = ev["_e"].to_numpy()
    bounds = np.flatnonzero(np.r_[True, ents[1:] != ents[:-1], True])
    for lo, hi in zip(bounds[:-1], bounds[1:]):
        cums = {}
        for c in value_cols:
            vals = pd.to_numeric(ev[c].iloc[lo:hi], errors="coerce").fillna(0.0).to_numpy(dtype=float)
            cums[c] = np.concatenate([[0.0], np.cumsum(vals)])
        groups[ents[lo]] = (av_all[lo:hi], cums)
    return groups


def _rolling_sums(panel: pd.DataFrame, events: pd.DataFrame,
                  specs: list[tuple[str, str, int]]) -> pd.DataFrame:
    """Trailing-window sums. specs = (out_col, event_value_col, window_days).

    Window is (date - days, date] on avail_date. Entities with no events get 0.
    """
    out = np.zeros((len(panel), len(specs)))
    if events is not None and not events.empty:
        vcols = sorted({v for _, v, _ in specs})
        egroups = _event_groups(events, vcols)
        for ent, (pos, dates) in _panel_groups(panel).items():
            g = egroups.get(ent)
            if g is None:
                continue
            av, cums = g
            hi = np.searchsorted(av, dates, side="right")
            for j, (_, vcol, days) in enumerate(specs):
                lo = np.searchsorted(av, dates - np.timedelta64(days, "D"), side="right")
                out[pos, j] = cums[vcol][hi] - cums[vcol][lo]
    return pd.DataFrame(out, index=panel.index, columns=[c for c, _, _ in specs])


def _distinct_cluster(panel: pd.DataFrame, events: pd.DataFrame, days: int = 91) -> pd.Series:
    """1.0 where >=2 distinct persons appear in the trailing window, else 0."""
    res = np.zeros(len(panel))
    if events is None or events.empty:
        return pd.Series(res, index=panel.index)
    ev = events.assign(_e=events["entity_id"].astype(str)).sort_values(
        ["_e", "avail_date"], kind="stable")
    av_all = ev["avail_date"].to_numpy(dtype="datetime64[ns]")
    ents = ev["_e"].to_numpy()
    persons_all = ev["person_norm"].to_numpy()
    bounds = np.flatnonzero(np.r_[True, ents[1:] != ents[:-1], True])
    egroups = {ents[lo]: (av_all[lo:hi], persons_all[lo:hi])
               for lo, hi in zip(bounds[:-1], bounds[1:])}
    for ent, (pos, dates) in _panel_groups(panel).items():
        g = egroups.get(ent)
        if g is None:
            continue
        av, persons = g
        hi = np.searchsorted(av, dates, side="right")
        lo = np.searchsorted(av, dates - np.timedelta64(days, "D"), side="right")
        res[pos] = [1.0 if len(set(persons[l:h])) >= 2 else 0.0 for l, h in zip(lo, hi)]
    return pd.Series(res, index=panel.index)


def _asof_attach(panel: pd.DataFrame, facts: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """Newest fact with avail_date <= panel date, per entity (merge_asof)."""
    left = panel[["date", "entity_id"]].copy()
    left["_pos"] = np.arange(len(left))
    left = left.assign(date=pd.to_datetime(left["date"]).astype("datetime64[ns]"),
                       entity_id=left["entity_id"].astype(str)).sort_values(["date", "entity_id"])
    right = facts.dropna(subset=["avail_date"]).copy()
    right["entity_id"] = right["entity_id"].astype(str)
    right = right.assign(avail_date=pd.to_datetime(right["avail_date"]).astype("datetime64[ns]"))
    right = right.sort_values(["avail_date", "entity_id"]).reset_index(drop=True)
    merged = pd.merge_asof(left, right[["entity_id", "avail_date", *cols]],
                           left_on="date", right_on="avail_date", by="entity_id",
                           direction="backward")
    merged = merged.sort_values("_pos")
    merged.index = panel.index
    return merged[cols]


# --------------------------------------------------------------------------- #
# Insider events: nse_insider + PIT XBRL (+ price validation, revisions)
# --------------------------------------------------------------------------- #
_PROMOT_RE = re.compile(r"promot", re.IGNORECASE)


def _promoter_flag(series: pd.Series) -> pd.Series:
    return series.astype(str).str.contains("promot", case=False, na=False)


def _nse_insider_events(con, sessions, isin_entity, windows) -> pd.DataFrame:
    if "nse_insider" not in _tables(con):
        return pd.DataFrame()
    ins = con.execute(
        "SELECT symbol, known_at_utc, person_category, acquirer_name,"
        " transaction_type, acquisition_mode, securities_qty, securities_value"
        " FROM nse_insider WHERE known_at_utc IS NOT NULL"
        " AND securities_value IS NOT NULL AND securities_value > 0"
        " AND transaction_type IN ('Buy','Sell','Pledge','Pledge Revoke','Pledge Invoke')"
    ).df()
    if ins.empty:
        return pd.DataFrame()
    ins["_ist_day"] = _ist_day(ins["known_at_utc"])
    ins = ins.drop_duplicates(
        ["symbol", "known_at_utc", "acquirer_name", "transaction_type", "securities_value"],
        keep="last")
    m = _map_via_windows(ins, windows, "symbol", isin_entity)
    if m.empty:
        return pd.DataFrame()
    out = pd.DataFrame({
        "entity_id": m["entity_id"].astype(str),
        "avail_date": pit_sessions(m["known_at_utc"], sessions).to_numpy(),
        "person_norm": m["acquirer_name"].map(person_norm),
        "bucket": m["transaction_type"].astype(str).str.lower(),
        "promoter": _promoter_flag(m["person_category"]),
        "value": pd.to_numeric(m["securities_value"], errors="coerce"),
        "qty": pd.to_numeric(m["securities_qty"], errors="coerce"),
        "open_market": m["acquisition_mode"].astype(str).str.contains(
            "market", case=False, na=False),
        "app_id": pd.Series(pd.NA, index=m.index, dtype="string"),
        "src": "nse",
    })
    return out.dropna(subset=["avail_date"])


def _pit_insider_events(con, sessions, isin_entity, windows) -> pd.DataFrame:
    tabs = _tables(con)
    if "nse_pit_filings" not in tabs or "nse_pit_xbrl_facts" not in tabs:
        return pd.DataFrame()
    filings = con.execute(
        "SELECT app_id, symbol, submission_type, prev_app_id, xml_url, known_at_utc"
        " FROM nse_pit_filings WHERE known_at_utc IS NOT NULL").df()
    if filings.empty:
        return pd.DataFrame()
    keep = [c for c in (
        "Symbol", "ISINCode", "CategoryOfPerson", "NameOfThePerson",
        "SecuritiesAcquiredOrDisposedTransactionType",
        "SecuritiesAcquiredOrDisposedValueOfSecurity",
        "SecuritiesAcquiredOrDisposedNumberOfSecurity",
        "ModeOfAcquisitionOrDisposal", "RevisedFilling",
    )]
    facts = con.execute(
        "SELECT xml_file, context_id, concept, value FROM nse_pit_xbrl_facts"
        f" WHERE concept IN ({','.join(repr(c) for c in keep)})").df()
    if facts.empty:
        return pd.DataFrame()
    piv = facts.pivot_table(index=["xml_file", "context_id"], columns="concept",
                            values="value", aggfunc="first").reset_index()
    # One row per (filing, disclosure context); main-context ISIN/Symbol per file.
    main = piv.groupby("xml_file")[["ISINCode", "Symbol"]].first().reset_index()
    det = piv.dropna(subset=["NameOfThePerson",
                             "SecuritiesAcquiredOrDisposedTransactionType"]).copy()
    det = det.merge(main, on="xml_file", how="left", suffixes=("", "_y"))
    filings["xml_file"] = filings["xml_url"].astype(str).str.rsplit("/", n=1).str[-1]
    det = det.merge(filings, on="xml_file", how="inner")
    if det.empty:
        return pd.DataFrame()
    det["_avail"] = pit_sessions(det["known_at_utc"], sessions)
    det = det.dropna(subset=["_avail"])
    # A Revision re-files (supersedes) its Original: the Original's disclosures
    # are excluded entirely; the Revision counts from its own availability date.
    rev = det[det["submission_type"].astype(str).eq("Revision")].dropna(subset=["prev_app_id"])
    if len(rev):
        superseded = set(pd.to_numeric(rev["prev_app_id"], errors="coerce").dropna())
        det = det[~pd.to_numeric(det["app_id"], errors="coerce").isin(superseded)]
    # Entity: ISIN first (rename-safe), else filing symbol via windows.
    det["isin"] = det["ISINCode"].fillna(det["ISINCode_y"]) \
        if "ISINCode_y" in det.columns else det["ISINCode"]
    m = det.copy()
    # Time-aware (T-307 r3): segment whose window holds the filing avail date.
    _wins = _windows_from_map(isin_entity)
    m["entity_id"] = [entity_for_isin(_wins, isin, day)
                      for isin, day in zip(m["isin"], m["_avail"])]
    need = m["entity_id"].isna()
    if need.any():
        w_in = m.loc[need, ["symbol"]].copy()
        w_in["_ist_day"] = m.loc[need, "_avail"]
        w = _map_via_windows(w_in, windows, "symbol", isin_entity)
        if not w.empty:
            back = dict(zip(w["_orig"], w["entity_id"]))
            m.loc[need, "entity_id"] = [back.get(i, np.nan) for i in m.index[need]]
    m = m.dropna(subset=["entity_id"])
    if m.empty:
        return pd.DataFrame()

    def bucket(t):
        t = str(t or "").lower()
        if "buy" in t or "acqui" in t and "dispos" not in t:
            return "buy"
        if "sell" in t or "dispos" in t:
            return "sell"
        if "revoke" in t or "release" in t:
            return "pledge revoke"
        if "invoke" in t:
            return "pledge invoke"
        if "pledge" in t or "creation" in t:
            return "pledge"
        return t

    out = pd.DataFrame({
        "entity_id": m["entity_id"].astype(str),
        "avail_date": m["_avail"].to_numpy(),
        "person_norm": m["NameOfThePerson"].map(person_norm),
        "bucket": m["SecuritiesAcquiredOrDisposedTransactionType"].map(bucket),
        "promoter": _promoter_flag(m["CategoryOfPerson"]),
        "value": pd.to_numeric(m["SecuritiesAcquiredOrDisposedValueOfSecurity"],
                               errors="coerce"),
        "qty": pd.to_numeric(m["SecuritiesAcquiredOrDisposedNumberOfSecurity"],
                             errors="coerce"),
        "open_market": m["ModeOfAcquisitionOrDisposal"].astype(str).str.contains(
            "market", case=False, na=False),
        "app_id": m["app_id"].astype("string"),
        "src": "pit",
    })
    return out.dropna(subset=["avail_date", "value"])


def _bse_insider_events(con, sessions, isin_entity) -> pd.DataFrame:
    if "bse_insider" not in _tables(con):
        return pd.DataFrame()
    b = con.execute("SELECT isin, person, raw_json FROM bse_insider").df()
    if b.empty:
        return pd.DataFrame()

    def grab(obj, *subs):
        for k, v in obj.items():
            lk = k.lower()
            if all(s in lk for s in subs):
                return v
        return None

    def bucket(t):
        t = str(t or "").lower()
        if "revoc" in t or "release" in t:
            return "pledge revoke"
        if "invok" in t:
            return "pledge invoke"
        if "pledge" in t or "creation" in t:
            return "pledge"
        if "acqui" in t:
            return "buy"
        if "dispos" in t or "sale" in t:
            return "sell"
        return t

    rows = []
    for isin, person, raw in zip(b["isin"], b["person"], b["raw_json"]):
        try:
            obj = json.loads(raw) if isinstance(raw, str) else {}
        except (ValueError, TypeError):
            continue
        val = grab(obj, "value of security")
        dstr = grab(obj, "date of credit")
        if val is None or dstr is None:
            continue
        try:
            value = float(str(val).replace(",", ""))
        except ValueError:
            continue
        if value <= 0:
            continue
        rows.append({
            "isin": isin, "person": person, "value": value,
            "dep_date": dstr, "bucket": bucket(grab(obj, "transaction type")),
            "promoter": "promoter" in str(grab(obj, "promoter / non",) or "promoter").lower()
            and "non-promoter" not in str(grab(obj, "promoter / non",) or "").lower(),
            "mode": str(grab(obj, "mode of acquisition") or ""),
        })
    if not rows:
        return pd.DataFrame()
    r = pd.DataFrame(rows)
    r["dep_date"] = pd.to_datetime(r["dep_date"], errors="coerce", format="mixed")
    r = r.dropna(subset=["dep_date"])
    # Conservative availability: depository date + 7 calendar days, then the
    # 15:30 IST session rule (midnight UTC of that date is pre-close IST).
    known = (r["dep_date"] + pd.Timedelta(days=7)).dt.tz_localize("UTC")
    r["avail_date"] = pit_sessions(known, sessions)
    r = _attach_entity_df(r, _windows_from_map(isin_entity), isin_col="isin",
                          day_col="avail_date", how="inner").dropna(subset=["avail_date"])
    out = pd.DataFrame({
        "entity_id": r["entity_id"].astype(str),
        "avail_date": r["avail_date"].to_numpy(),
        "person_norm": r["person"].map(person_norm),
        "bucket": r["bucket"],
        "promoter": r["promoter"].astype(bool),
        "value": pd.to_numeric(r["value"], errors="coerce"),
        "qty": np.nan,
        "open_market": r["mode"].astype(str).str.contains("market", case=False, na=False),
        "app_id": pd.Series(pd.NA, index=r.index, dtype="string"),
        "src": "bse",
    })
    return out


def _price_validate(events: pd.DataFrame, con) -> pd.DataFrame:
    """Drop open-market rows whose implied price is outside 0.1x..10x of close."""
    if events.empty or "px_daily" not in _tables(con):
        return events
    try:
        ents = sorted(events["entity_id"].astype(str).unique())
        max_avail = pd.to_datetime(events["avail_date"]).max()
        ph = ",".join("?" * len(ents))
        px = con.execute(
            f"SELECT entity_id, date, close FROM px_daily WHERE exch = 'NSE'"
            f" AND close IS NOT NULL AND close > 0 AND entity_id IN ({ph})"
            f" AND date <= ?", [*ents, max_avail.date()]).df()
    except Exception:
        return events
    if px.empty:
        return events
    px["date"] = pd.to_datetime(px["date"]).astype("datetime64[ns]")
    px = px.sort_values(["date", "entity_id"])
    ev = events.sort_values(["avail_date", "entity_id"]).reset_index(drop=True)
    m = pd.merge_asof(
        ev.assign(avail_date=pd.to_datetime(ev["avail_date"])),
        px.rename(columns={"date": "avail_date", "close": "_close"}),
        on="avail_date", by="entity_id", direction="backward")
    implied = m["value"] / m["qty"].replace(0, np.nan)
    ratio = implied / m["_close"]
    bad = m["open_market"].fillna(False) & implied.notna() & m["_close"].notna() \
        & ((ratio < 0.1) | (ratio > 10.0))
    return m.loc[~bad, events.columns].reset_index(drop=True)


def _dedupe_bse(nse_pit: pd.DataFrame, bse: pd.DataFrame) -> pd.DataFrame:
    """Drop BSE rows duplicating an NSE/PIT row (same entity/person/value/bucket
    within 5 days) — the same PIT disclosure filed on both exchanges."""
    if bse.empty or nse_pit.empty:
        return bse
    key = ["entity_id", "person_norm", "bucket"]
    b = bse.reset_index().rename(columns={"index": "_bidx"})
    m = b[["_bidx", *key, "value", "avail_date"]].merge(
        nse_pit[[*key, "value", "avail_date"]], on=key, how="inner", suffixes=("_b", "_n"))
    if m.empty:
        return bse
    dup = m[((m["value_b"] - m["value_n"]).abs() <= 0.01)
            & ((pd.to_datetime(m["avail_date_b"]) - pd.to_datetime(m["avail_date_n"])).abs()
               <= pd.Timedelta(days=5))]
    if dup.empty:
        return bse
    return bse.drop(index=dup["_bidx"].unique()).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Shareholding (promoter % with calendar-quarter gap validation)
# --------------------------------------------------------------------------- #
def _promoter_facts(con, sessions, isin_entity) -> pd.DataFrame:
    cols = ["entity_id", "quarter_end", "avail_date", "promoter_pct",
            "promoter_chg_1q", "promoter_chg_4q"]
    if "shp_index" not in _tables(con):
        return pd.DataFrame(columns=cols)
    s = con.execute(
        "SELECT isin, quarter_end, promoter_pct, known_at_utc FROM shp_index"
        " WHERE promoter_pct IS NOT NULL AND promoter_pct >= 0 AND promoter_pct <= 100"
        " AND known_at_utc IS NOT NULL").df()
    if s.empty:
        return pd.DataFrame(columns=cols)
    s = _attach_entity(s, con, isin_col="isin", date_col="known_at_utc", how="inner")
    s["quarter_end"] = pd.to_datetime(s["quarter_end"], errors="coerce")
    s = s.dropna(subset=["quarter_end", "entity_id"])
    s = s[s["quarter_end"].dt.month.isin([3, 6, 9, 12])]
    s = s.sort_values(["entity_id", "quarter_end", "known_at_utc"]).drop_duplicates(
        ["entity_id", "quarter_end"], keep="last")
    s = s.sort_values(["entity_id", "quarter_end"]).reset_index(drop=True)
    g = s.groupby("entity_id", sort=False)
    s["promoter_chg_1q"] = s["promoter_pct"] - g["promoter_pct"].shift(1)
    s["promoter_chg_4q"] = s["promoter_pct"] - g["promoter_pct"].shift(4)
    gap1 = (s["quarter_end"] - g["quarter_end"].shift(1)).dt.days
    gap4 = (s["quarter_end"] - g["quarter_end"].shift(4)).dt.days
    s.loc[~gap1.between(75, 110), "promoter_chg_1q"] = np.nan
    s.loc[~gap4.between(345, 385), "promoter_chg_4q"] = np.nan
    known_max = s.groupby("entity_id", sort=False)["known_at_utc"].cummax()
    s["avail_date"] = pit_sessions(known_max, sessions)
    return s[cols].dropna(subset=["avail_date"])


# --------------------------------------------------------------------------- #
# BSE announcements: order wins, fund raises, investor meets
# --------------------------------------------------------------------------- #
def _bse_ann_events(con, sessions, isin_entity, bse_windows, sym_windows) -> pd.DataFrame:
    """Returns events with entity_id, avail_date, kind, amount_inr."""
    if "bse_ann" not in _tables(con):
        return pd.DataFrame()
    wanted = list(EQUITY_RAISE_SUBCATS) + [DEBT_RAISE_SUBCAT, ORDER_SUBCAT, *MEET_SUBCATS,
                                           "Outcome of Board Meeting",
                                           "Press Release / Media Release"]
    ph = ",".join("?" * len(wanted))
    a = con.execute(
        f"SELECT SCRIP_CD, symbol, SUBCATNAME, HEADLINE, NEWSSUB, known_at_utc"
        f" FROM bse_ann WHERE SUBCATNAME IN ({ph}) AND known_at_utc IS NOT NULL",
        wanted).df()
    if a.empty:
        return pd.DataFrame()
    a["avail_date"] = pit_sessions(a["known_at_utc"], sessions)
    a["text"] = (a["HEADLINE"].fillna("") + " " + a["NEWSSUB"].fillna(""))
    a["amount_inr"] = np.nan  # parsed below only for order/raise rows (speed)
    a["_ist_day"] = a["avail_date"]
    # Map SCRIP_CD -> isin (windowed), fallback symbol windows.
    a["sc_code"] = a["SCRIP_CD"].astype(str)
    m = _map_via_windows(a, bse_windows, "sc_code", isin_entity)
    mapped = set(m["_orig"]) if not m.empty else set()
    if len(mapped) < len(a):
        rest = a.loc[~a.index.isin(mapped)]
        ms = _map_via_windows(rest, sym_windows, "symbol", isin_entity) if len(rest) else m.iloc[0:0]
        m = pd.concat([m, ms], ignore_index=True)
    if m.empty:
        return pd.DataFrame()
    m = m.dropna(subset=["avail_date"])

    sub = m["SUBCATNAME"].astype(str)
    txt = m["text"].astype(str)
    is_esop = txt.str.contains(r"\b(?:esop|esps|employee stock)\b", case=False, regex=True, na=False)
    is_order_pr = sub.eq("Press Release / Media Release") & txt.str.contains(
        r"\b(?:order|contract|work order|bagging|award)\b", case=False, regex=True, na=False)
    is_debt_raise = sub.eq("Raising of Funds") & txt.str.contains(
        r"\b(?:debt|ncd|debenture|non-?convertible|bond)\b", case=False, regex=True, na=False)
    is_qip_rights = sub.isin(["Outcome of Board Meeting", "Press Release / Media Release"]) & txt.str.contains(
        r"\b(?:qip|qualified institutional|rights issue)\b", case=False, regex=True, na=False)
    m["kind"] = np.select(
        [
            sub.eq(ORDER_SUBCAT) | is_order_pr,
            sub.isin(MEET_SUBCATS),
            sub.eq(DEBT_RAISE_SUBCAT),
            sub.isin(EQUITY_RAISE_SUBCATS) & is_esop,
            is_debt_raise,
            sub.isin(EQUITY_RAISE_SUBCATS),
            is_qip_rights,
        ],
        ["order", "meet", "debt", "", "debt", "equity", "equity"],
        default="",
    )
    m = m[m["kind"] != ""].copy()
    need_amt = m["kind"].isin(["order", "equity", "debt"])
    m.loc[need_amt, "amount_inr"] = parse_inr_amounts(m.loc[need_amt, "text"])
    return m[["entity_id", "avail_date", "kind", "amount_inr"]].reset_index(drop=True)


def _tg_order_events(con, sessions, isin_entity) -> pd.DataFrame:
    if "tg_orders" not in _tables(con):
        return pd.DataFrame()
    t = con.execute(
        "SELECT isin, value_cr, known_at_utc FROM tg_orders"
        " WHERE known_at_utc IS NOT NULL AND value_cr IS NOT NULL AND value_cr > 0").df()
    if t.empty:
        return pd.DataFrame()
    t["avail_date"] = pit_sessions(t["known_at_utc"], sessions)
    t = _attach_entity(t, con, isin_col="isin", date_col="known_at_utc", how="inner").dropna(subset=["avail_date"])
    return pd.DataFrame({
        "entity_id": t["entity_id"].astype(str),
        "avail_date": t["avail_date"].to_numpy(),
        "kind": "order",
        "amount_inr": pd.to_numeric(t["value_cr"], errors="coerce") * 1e7,
    })


# --------------------------------------------------------------------------- #
# Concall items (guidance_calls)
# --------------------------------------------------------------------------- #
_CC_LISTS = {
    "demand_commentary": "cc_demand_net_pos",
    "margin_and_cost_commentary": "cc_margin_net_pos",
    "pricing_and_competition": "cc_pricing_net_pos",
    "guidance": "cc_guidance_net_pos",
}
_CC_SHARES = {
    "capex": "cc_capex_share",
    "order_book": "cc_orderbook_share",
    "risks_and_headwinds": "cc_risk_share",
    "analyst_pushback": "cc_pushback_share",
}


def _cc_doc_stats(con, sessions, isin_entity) -> pd.DataFrame:
    """Per-doc aggregates (only docs usable strictly PIT)."""
    tabs = _tables(con)
    if not {"cc_docs", "cc_items"} <= tabs:
        return pd.DataFrame()
    docs = con.execute(
        "SELECT doc_id, isin, filed_at, period_q, period_fy, known_at_utc"
        " FROM cc_docs WHERE status = 'ok' AND known_at_utc IS NOT NULL").df()
    if docs.empty:
        return pd.DataFrame()
    docs["avail_date"] = pit_sessions(docs["known_at_utc"], sessions)
    docs["period_end"] = [quarter_end_from_q_fy(q, fy)
                          for q, fy in zip(docs["period_q"], docs["period_fy"])]
    docs["filed_at"] = pd.to_datetime(docs["filed_at"], errors="coerce")
    docs = docs[docs["filed_at"].isna() | docs["period_end"].isna()
                | (docs["filed_at"] >= docs["period_end"])]
    docs = _attach_entity(docs, con, isin_col="isin", date_col="known_at_utc", how="inner").dropna(subset=["avail_date"])
    if docs.empty:
        return pd.DataFrame()
    cc_cols = {r[0] for r in con.execute("DESCRIBE cc_items").fetchall()}
    sig_sql = "signal" if "signal" in cc_cols else "NULL AS signal"
    items = con.execute(
        f"SELECT doc_id, list_name, idx, metric, value, quote, direction, {sig_sql}"
        " FROM cc_items").df()
    if items.empty:
        return pd.DataFrame()
    items = items.drop_duplicates(["doc_id", "list_name", "quote", "metric", "value"])
    if "cc_item_checks" in tabs:
        chk = con.execute(
            "SELECT doc_id, list_name, idx, direction_supported FROM cc_item_checks").df()
        items = items.merge(chk, on=["doc_id", "list_name", "idx"], how="left")
        items = items[items["direction_supported"].isna() | (items["direction_supported"] != 0)]
    items = items[items["doc_id"].isin(set(docs["doc_id"]))]
    if items.empty:
        return pd.DataFrame()
    dir_or_sig = items["direction"].where(items["direction"].notna() & (items["direction"].astype(str).str.strip() != ""), items["signal"])
    items["sign"] = dir_or_sig.map(direction_sign)
    items["n"] = 1.0
    items["n_dir"] = items["sign"].notna().astype(float)
    items["s_sign"] = items["sign"].fillna(0.0)
    agg = items.groupby(["doc_id", "list_name"], as_index=False).agg(
        n=("n", "sum"), n_dir=("n_dir", "sum"), s_sign=("s_sign", "sum"))
    piv_n = agg.pivot(index="doc_id", columns="list_name", values="n").fillna(0.0)
    piv_nd = agg.pivot(index="doc_id", columns="list_name", values="n_dir").fillna(0.0)
    piv_s = agg.pivot(index="doc_id", columns="list_name", values="s_sign").fillna(0.0)
    stats = docs.set_index("doc_id")[["entity_id", "avail_date"]].copy()
    stats["total_n"] = piv_n.sum(axis=1)
    for lst in list(_CC_LISTS) + list(_CC_SHARES):
        stats[f"n::{lst}"] = piv_n[lst] if lst in piv_n else 0.0
        stats[f"nd::{lst}"] = piv_nd[lst] if lst in piv_nd else 0.0
        stats[f"s::{lst}"] = piv_s[lst] if lst in piv_s else 0.0
    return stats.reset_index().dropna(subset=["avail_date"])


def _cc_features(panel: pd.DataFrame, doc_stats: pd.DataFrame, meet_events: pd.DataFrame) -> pd.DataFrame:
    cols = list(SOURCE_GROUPS["guidance_calls"])
    out = np.full((len(panel), len(cols)), np.nan)
    ci = {c: i for i, c in enumerate(cols)}
    out[:, ci["has_concall_1y"]] = 0.0
    out[:, ci["bse_meet_count_1y"]] = 0.0
    if doc_stats is not None and not doc_stats.empty:
        stat_cols = [c for c in doc_stats.columns if "::" in c] + ["total_n"]
        ds = doc_stats.sort_values(["entity_id", "avail_date"], kind="stable")
        av_all = ds["avail_date"].to_numpy(dtype="datetime64[ns]")
        ents = ds["entity_id"].astype(str).to_numpy()
        bounds = np.flatnonzero(np.r_[True, ents[1:] != ents[:-1], True])
        dgroups = {}
        for lo, hi in zip(bounds[:-1], bounds[1:]):
            cums = {}
            for c in stat_cols:
                vals = pd.to_numeric(ds[c].iloc[lo:hi], errors="coerce").fillna(0.0).to_numpy(dtype=float)
                cums[c] = np.concatenate([[0.0], np.cumsum(vals)])
            dgroups[ents[lo]] = (av_all[lo:hi], cums)
        for ent, (pos, dates) in _panel_groups(panel).items():
            g = dgroups.get(ent)
            if g is None:
                continue
            av, cums = g
            hi = np.searchsorted(av, dates, side="right")
            lo365 = np.searchsorted(av, dates - np.timedelta64(W1Y, "D"), side="left")
            start = np.maximum(lo365, hi - 2)
            agg = {c: cums[c][hi] - cums[c][start] for c in stat_cols}
            total = agg["total_n"]
            has = (hi > start).astype(float)
            out[pos, ci["has_concall_1y"]] = has
            for lst, col in _CC_LISTS.items():
                nd = agg[f"nd::{lst}"]
                out[pos, ci[col]] = np.where(nd > 0, agg[f"s::{lst}"] / np.where(nd == 0, 1, nd), np.nan)
            for lst, col in _CC_SHARES.items():
                out[pos, ci[col]] = np.where(total > 0, agg[f"n::{lst}"] / np.where(total == 0, 1, total), np.nan)
            num = sum(agg[f"s::{l}"] for l in _CC_LISTS)
            den = sum(agg[f"nd::{l}"] for l in _CC_LISTS)
            out[pos, ci["cc_overall_tone"]] = np.where(den > 0, num / np.where(den == 0, 1, den), np.nan)
            for col in ("cc_demand_net_pos", "cc_margin_net_pos", "cc_pricing_net_pos",
                        "cc_guidance_net_pos", "cc_capex_share", "cc_orderbook_share",
                        "cc_risk_share", "cc_pushback_share", "cc_overall_tone"):
                out[pos, ci[col]] = np.where(has > 0, out[pos, ci[col]], np.nan)
    frame = pd.DataFrame(out, index=panel.index, columns=cols)
    if meet_events is not None and not meet_events.empty:
        ev = meet_events.assign(_one=1.0)
        frame["bse_meet_count_1y"] = _rolling_sums(
            panel, ev, [("bse_meet_count_1y", "_one", W1Y)]).iloc[:, 0].to_numpy()
    return frame


# --------------------------------------------------------------------------- #
# Deals / SAST / short (holdings_flows event side)
# --------------------------------------------------------------------------- #
def _deal_events(con, sessions, isin_entity, sym_windows, bse_windows) -> pd.DataFrame:
    frames = []
    tabs = _tables(con)
    if "nse_deals" in tabs:
        d = con.execute(
            "SELECT symbol, client_name, buy_sell, quantity, price, known_at_utc"
            " FROM nse_deals WHERE known_at_utc IS NOT NULL").df()
        if not d.empty:
            d["_ist_day"] = _ist_day(d["known_at_utc"])
            m = _map_via_windows(d, sym_windows, "symbol", isin_entity)
            if not m.empty:
                val = pd.to_numeric(m["quantity"], errors="coerce") \
                    * pd.to_numeric(m["price"], errors="coerce")
                sign = np.where(m["buy_sell"].astype(str).str.upper().str.startswith("B"), 1.0, -1.0)
                frames.append(pd.DataFrame({
                    "entity_id": m["entity_id"].astype(str),
                    "avail_date": pit_sessions(m["known_at_utc"], sessions).to_numpy(),
                    "signed_val": val * sign,
                    "inst_val": val * sign * m["client_name"].map(is_institutional_client),
                }))
    if "bse_deals" in tabs:
        d = con.execute(
            "SELECT CAST(sc_code AS VARCHAR) AS sc_code, client_name, buy_sell,"
            " quantity, price, known_at_utc FROM bse_deals WHERE known_at_utc IS NOT NULL").df()
        if not d.empty:
            d["_ist_day"] = _ist_day(d["known_at_utc"])
            m = _map_via_windows(d, bse_windows, "sc_code", isin_entity)
            if not m.empty:
                val = pd.to_numeric(m["quantity"], errors="coerce") \
                    * pd.to_numeric(m["price"], errors="coerce")
                sign = np.where(m["buy_sell"].astype(str).str.upper().str.startswith("B"), 1.0, -1.0)
                frames.append(pd.DataFrame({
                    "entity_id": m["entity_id"].astype(str),
                    "avail_date": pit_sessions(m["known_at_utc"], sessions).to_numpy(),
                    "signed_val": val * sign,
                    "inst_val": val * sign * m["client_name"].map(is_institutional_client),
                }))
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True).dropna(subset=["avail_date"])


def _sast_short_events(con, sessions, isin_entity, sym_windows):
    tabs = _tables(con)
    sast = pd.DataFrame()
    short = pd.DataFrame()
    if "nse_sast" in tabs:
        s = con.execute(
            "SELECT symbol, sale_or_acq, known_at_utc FROM nse_sast"
            " WHERE known_at_utc IS NOT NULL").df()
        if not s.empty:
            s["_ist_day"] = _ist_day(s["known_at_utc"])
            m = _map_via_windows(s, sym_windows, "symbol", isin_entity)
            if not m.empty:
                acq = m["sale_or_acq"].astype(str).str.lower().str.contains("acq")
                sast = pd.DataFrame({
                    "entity_id": m.loc[acq, "entity_id"].astype(str),
                    "avail_date": pit_sessions(m.loc[acq, "known_at_utc"], sessions).to_numpy(),
                    "_one": 1.0})
    if "nse_short" in tabs:
        s = con.execute(
            "SELECT symbol, quantity, known_at_utc FROM nse_short"
            " WHERE known_at_utc IS NOT NULL").df()
        if not s.empty:
            s["_ist_day"] = _ist_day(s["known_at_utc"])
            m = _map_via_windows(s, sym_windows, "symbol", isin_entity)
            if not m.empty:
                short = pd.DataFrame({
                    "entity_id": m["entity_id"].astype(str),
                    "avail_date": pit_sessions(m["known_at_utc"], sessions).to_numpy(),
                    "qty": pd.to_numeric(m["quantity"], errors="coerce")})
    return sast, short


def _market_flows(con, sessions, panel_dates: pd.DatetimeIndex) -> pd.DataFrame:
    """Trailing-91d FII/DII cash net (crore), broadcast to panel rows by date."""
    idx = pd.Index(panel_dates.unique())
    out = pd.DataFrame({"date": idx})
    out["mkt_fii_net_3m"] = 0.0
    out["mkt_dii_net_3m"] = 0.0
    if "fii_dii_cash" not in _tables(con):
        return out.set_index("date")
    f = con.execute(
        "SELECT date, fii_net_cr, dii_net_cr, known_at_utc FROM fii_dii_cash"
        " WHERE known_at_utc IS NOT NULL").df()
    if f.empty:
        return out.set_index("date")
    f["avail_date"] = pit_sessions(f["known_at_utc"], sessions)
    f = f.dropna(subset=["avail_date"]).sort_values("avail_date")
    if "nsdl_fpi_daily" in _tables(con):
        n = con.execute(
            "SELECT date, SUM(net_cr) AS net_cr FROM nsdl_fpi_daily"
            " WHERE asset_class = 'Equity' GROUP BY date").df()
        n["avail_date"] = pd.to_datetime(n["date"]) + pd.Timedelta(days=1)
        n = n.rename(columns={"net_cr": "fii_net_cr"})
        f = pd.concat([f[["avail_date", "fii_net_cr", "dii_net_cr"]],
                       n[["avail_date", "fii_net_cr"]].assign(dii_net_cr=np.nan)],
                      ignore_index=True)
        f = f.drop_duplicates("avail_date", keep="first").sort_values("avail_date")
    av = f["avail_date"].to_numpy(dtype="datetime64[ns]")
    dates = out["date"].to_numpy(dtype="datetime64[ns]")
    hi = np.searchsorted(av, dates, side="right")
    lo = np.searchsorted(av, dates - np.timedelta64(W3M, "D"), side="right")
    for col in ("fii_net_cr", "dii_net_cr"):
        vals = pd.to_numeric(f[col], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        cum = np.concatenate([[0.0], np.cumsum(vals)])
        s = cum[hi] - cum[lo]
        out["mkt_fii_net_3m" if col == "fii_net_cr" else "mkt_dii_net_3m"] = s
    return out.set_index("date")


# --------------------------------------------------------------------------- #
# Price momentum + delivery/volume features from px_daily / index_tri
# --------------------------------------------------------------------------- #
def _px_features(con, panel: pd.DataFrame) -> pd.DataFrame:
    """Per (entity, px date) momentum/delivery features, as-of panel dates."""
    cols = ["mom_12_1", "mom_6_1", "mom_3_1", "reversal_1m", "vol_12m", "size",
            "tech_52w_high_prox", "tech_dist_sma200", "tech_dist_sma50", "tech_rsi_14",
            "delivery_3m", "delivery_1m_vs_3m", "delivery_spike_count_3m",
            "vol_spike_count_3m"]
    empty = pd.DataFrame(index=panel.index, columns=cols, dtype=float)
    if "px_daily" not in _tables(con):
        return empty
    ents = sorted(panel["entity_id"].astype(str).unique())
    ph = ",".join("?" * len(ents))
    start = pd.to_datetime(panel["date"]).min() - pd.Timedelta(days=550)
    px = con.execute(
        f"SELECT entity_id, date, close, adj_close, volume, value_inr,"
        f" deliverable_qty, delivery_pct FROM px_daily"
        f" WHERE exch = 'NSE' AND adj_close IS NOT NULL AND adj_close > 0"
        f" AND entity_id IN ({ph}) AND date >= ?"
        f" ORDER BY entity_id, date", [*ents, start.date()]).df()
    if px.empty:
        return empty
    px["date"] = pd.to_datetime(px["date"])
    px = px.sort_values(["entity_id", "date"]).reset_index(drop=True)
    g = px.groupby("entity_id", sort=False)
    adj = px["adj_close"]
    for nm, w in (("p21", 21), ("p63", 63), ("p126", 126), ("p252", 252)):
        px[nm] = g["adj_close"].shift(w)
    px["mom_12_1"] = px["p21"] / px["p252"] - 1
    px["mom_6_1"] = px["p21"] / px["p126"] - 1
    px["mom_3_1"] = px["p21"] / px["p63"] - 1
    px["reversal_1m"] = -(adj / px["p21"] - 1)
    logret = np.log(adj / g["adj_close"].shift(1))
    px["_lr"] = logret
    px["vol_12m"] = g["_lr"].rolling(252, min_periods=252).std().reset_index(level=0, drop=True)
    px["sma200"] = g["adj_close"].rolling(200, min_periods=200).mean().reset_index(level=0, drop=True)
    px["sma50"] = g["adj_close"].rolling(50, min_periods=50).mean().reset_index(level=0, drop=True)
    px["high252"] = g["adj_close"].rolling(252, min_periods=252).max().reset_index(level=0, drop=True)
    px["tech_52w_high_prox"] = adj / px["high252"]
    px["tech_dist_sma200"] = adj / px["sma200"] - 1
    px["tech_dist_sma50"] = adj / px["sma50"] - 1
    delta = g["adj_close"].diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    px["_g"], px["_l"] = gain, loss
    mg = px.groupby("entity_id", sort=False)["_g"].rolling(14, min_periods=14).mean().reset_index(level=0, drop=True)
    ml = px.groupby("entity_id", sort=False)["_l"].rolling(14, min_periods=14).mean().reset_index(level=0, drop=True)
    px["tech_rsi_14"] = 100 - 100 / (1 + mg / ml.replace(0, np.nan))
    px.loc[ml == 0, "tech_rsi_14"] = 100.0
    px["size"] = np.nan
    px["_del_med60"] = g["delivery_pct"].rolling(60, min_periods=60).mean().reset_index(level=0, drop=True)
    px["_del_med60"] = px.groupby("entity_id", sort=False)["_del_med60"].shift(1)
    px["_dspike"] = ((px["delivery_pct"] >= 2.0 * px["_del_med60"])
                     & (px["delivery_pct"] >= 40.0)).astype(float)
    px["delivery_spike_count_3m"] = px.groupby("entity_id", sort=False)["_dspike"].rolling(63, min_periods=1).sum().reset_index(level=0, drop=True)
    px["_vol_mean200"] = g["volume"].rolling(200, min_periods=200).mean().reset_index(level=0, drop=True)
    px["_vol_mean200"] = px.groupby("entity_id", sort=False)["_vol_mean200"].shift(1)
    px["_val_med60"] = g["value_inr"].rolling(60, min_periods=60).mean().reset_index(level=0, drop=True)
    px["_val_med60"] = px.groupby("entity_id", sort=False)["_val_med60"].shift(1)
    px["_vspike"] = ((px["volume"] >= 3.0 * px["_vol_mean200"])
                     & (px["_val_med60"] >= 1e7)).astype(float)
    px["vol_spike_count_3m"] = px.groupby("entity_id", sort=False)["_vspike"].rolling(63, min_periods=1).sum().reset_index(level=0, drop=True)
    px["delivery_3m_px"] = g["delivery_pct"].rolling(63, min_periods=30).mean().reset_index(level=0, drop=True)
    px["delivery_1m_px"] = g["delivery_pct"].rolling(21, min_periods=10).mean().reset_index(level=0, drop=True)
    px["delivery_1m_vs_3m"] = px["delivery_1m_px"] / px["delivery_3m_px"].replace(0, np.nan)
    px["delivery_3m"] = px["delivery_3m_px"]
    keep = ["entity_id", "date", *[c for c in cols if c in px.columns]]
    facts = px[keep].rename(columns={"date": "avail_date"})
    return _asof_attach(panel, facts, [c for c in cols if c in facts.columns])


# --------------------------------------------------------------------------- #
# Policy events (sector + direct company matching, strictly PIT)
# --------------------------------------------------------------------------- #
def _policy_frames(con, sessions, panel, isin_entity):
    if "policy_events" not in _tables(con):
        return None, None
    ev = con.execute(
        "SELECT sectors, companies, direction_for_industry, known_at_utc"
        " FROM policy_events WHERE known_at_utc IS NOT NULL").df()
    if ev.empty:
        return None, None
    ev["avail_date"] = pit_sessions(ev["known_at_utc"], sessions)
    ev = ev.dropna(subset=["avail_date"])
    w = ev["direction_for_industry"].astype(str).str.lower()
    ev["weight"] = np.where(w.eq("positive"), 1.0, np.where(w.eq("negative"), -1.0, 0.0))
    ev["pos"] = (ev["weight"] > 0).astype(float)
    ev["neg"] = (ev["weight"] < 0).astype(float)

    def parse_list(x):
        try:
            v = json.loads(x) if isinstance(x, str) else []
            return [str(i) for i in v] if isinstance(v, list) else []
        except (ValueError, TypeError):
            return []

    ev["sector_list"] = ev["sectors"].map(parse_list)
    ev["company_list"] = ev["companies"].map(parse_list)
    # Sector events: explode to the exact panel sectors they match.
    panel_sectors = sorted({normalize_text(s) for s in panel["sector"].astype(object).dropna().unique()})
    distinct = sorted({normalize_text(s) for lst in ev["sector_list"] for s in lst})
    match_map = {d: [ps for ps in panel_sectors if sector_match(d, ps)] for d in distinct}
    rows = []
    for sec_norm, wt, pos, neg, av in zip(
            ev["sector_list"].map(lambda l: [normalize_text(s) for s in l]),
            ev["weight"], ev["pos"], ev["neg"], ev["avail_date"]):
        for d in sec_norm:
            for ps in match_map.get(d, []):
                rows.append({"sector_norm": ps, "avail_date": av, "weight": wt,
                             "pos": pos, "neg": neg})
    sector_events = pd.DataFrame(rows)
    # Direct company events: match entries against isin/entity/symbol/name.
    # Lookup values are ISINs (or a segment entity_id matching itself); the segment
    # pick is timed by the event avail_date (T-307 r3) -- never a dateless dict.
    wins = _windows_from_map(isin_entity)
    isin_set = set(wins)
    lookup: dict[str, str] = {}
    if "company_industry" in _tables(con):
        ci = con.execute("SELECT isin, symbol FROM company_industry").df()
        for isin, sym in zip(ci["isin"], ci["symbol"]):
            if isin in isin_set:
                lookup[normalize_text(sym)] = str(isin)
                lookup[normalize_text(isin)] = str(isin)
    for segs in wins.values():
        for _vf, _vt, ent in segs:
            lookup[normalize_text(ent)] = str(ent)
    for isin in isin_set:
        lookup.setdefault(normalize_text(isin), str(isin))
    if "shp_index" in _tables(con) and "name" in {
            r[0] for r in con.execute("DESCRIBE shp_index").fetchall()}:
        nm = con.execute(
            "SELECT isin, name FROM shp_index ORDER BY known_at_utc DESC").df()
        nm = nm.drop_duplicates("isin")
        for isin, name in zip(nm["isin"], nm["name"]):
            if isin in isin_set and isinstance(name, str):
                lookup.setdefault(normalize_text(name), str(isin))
    drows = []
    for comps, wt, av in zip(ev["company_list"], ev["weight"], ev["avail_date"]):
        for c in comps:
            hit = lookup.get(normalize_text(c))
            if hit is None:
                continue
            ent = entity_for_isin(wins, hit, av) if hit in isin_set else hit
            if ent is not None:
                drows.append({"entity_id": ent, "avail_date": av, "weight": wt})
    direct_events = pd.DataFrame(drows)
    return sector_events, direct_events


def _policy_features(panel, sector_events, direct_events) -> pd.DataFrame:
    cols = SOURCE_GROUPS["policy"]
    out = pd.DataFrame(index=panel.index, columns=list(cols), dtype=float).fillna(0.0)
    if sector_events is not None and not sector_events.empty:
        sec_norm = panel["sector"].astype(object).fillna("").map(normalize_text)
        by = {s: g.sort_values("avail_date") for s, g in sector_events.groupby("sector_norm")}
        for sname, idx in sec_norm.groupby(sec_norm).groups.items():
            g = by.get(sname)
            if g is None:
                continue
            av = g["avail_date"].to_numpy(dtype="datetime64[ns]")
            dates = panel.loc[idx, "date"].to_numpy(dtype="datetime64[ns]")
            hi = np.searchsorted(av, dates, side="right")
            cums = {c: np.concatenate([[0.0], np.cumsum(g[c].to_numpy(dtype=float))])
                    for c in ("weight", "pos", "neg")}
            for col, days in (("weight", W6M),):
                lo = np.searchsorted(av, dates - np.timedelta64(days, "D"), side="right")
                out.loc[idx, "policy_sector_net_6m"] = cums[col][hi] - cums[col][lo]
                out.loc[idx, "policy_sector_pos_6m"] = cums["pos"][hi] - cums["pos"][lo]
                out.loc[idx, "policy_sector_neg_6m"] = cums["neg"][hi] - cums["neg"][lo]
            lo1 = np.searchsorted(av, dates - np.timedelta64(W1Y, "D"), side="right")
            out.loc[idx, "policy_sector_net_1y"] = cums["weight"][hi] - cums["weight"][lo1]
    if direct_events is not None and not direct_events.empty:
        rolled = _rolling_sums(panel, direct_events, [("policy_direct_net_1y", "weight", W1Y)])
        out["policy_direct_net_1y"] = rolled["policy_direct_net_1y"].to_numpy()
    return out


# --------------------------------------------------------------------------- #
# T-305: W4 dated public stores (news, CRISIL, RBI/SEBI, NSDL FPI sectors)
# --------------------------------------------------------------------------- #
CRISIL_ISIN = "INE007A01025"      # CRISIL Ltd: false-tagged on 20k+ rating rows
BANKINDIA_ISIN = "INE084A01016"   # Bank of India: false-tagged by RBI/SBI/Union/Central titles

_BOI_FALSE_RE = re.compile(
    r"\b(?:reserve|state|union|central|industrial\s+development)\s+bank\s+of\s+india\b",
    re.IGNORECASE)
_BOI_TRUE_RE = re.compile(r"\bbank\s+of\s+india\b|\bbankindia\b", re.IGNORECASE)

_NEWS_POS_RE = re.compile(
    r"\b(?:rises?|rose|rising|surg(?:e|es|ed|ing)|gains?|gained|jumps?|jumped|rall(?:y|ies|ied)"
    r"|beats?|profits?|profitable|growth|wins?|won|bags?|bagged|bags|upgrad(?:e|es|ed)"
    r"|bullish|records?|strong(?:er)?|outperform(?:s|ed)?|dividends?|bonus|acquisitions?"
    r"|approv(?:al|ed|es))\b", re.IGNORECASE)
_NEWS_NEG_RE = re.compile(
    r"\b(?:falls?|fell|falling|slumps?|slumped|drops?|dropped|plung(?:e|es|ed)|losers?"
    r"|loss(?:es)?|declin(?:e|es|ed|ing)|cuts?|downgrad(?:e|es|ed)|reduc(?:e|es|ed)"
    r"|sell|weak(?:er|ness)?|debt|default(?:s|ed)?|fraud|probe|penalty|resign(?:s|ed)?"
    r"|shutdown|layoffs?|warning|miss(?:es|ed)?|crash(?:es|ed)?|investigations?"
    r"|cancel(?:s|led|ed))\b", re.IGNORECASE)


def headline_tone_series(text: pd.Series) -> pd.Series:
    """Deterministic headline tone in [-1, 1]: (pos - neg) / max(pos + neg, 1)."""
    t = pd.Series(text).fillna("").astype(str)
    pos = t.str.count(_NEWS_POS_RE).to_numpy(dtype=float)
    neg = t.str.count(_NEWS_NEG_RE).to_numpy(dtype=float)
    return pd.Series((pos - neg) / np.maximum(pos + neg, 1.0), index=t.index)


def headline_tone(text) -> float:
    pos = len(_NEWS_POS_RE.findall(_clean_str(text)))
    neg = len(_NEWS_NEG_RE.findall(_clean_str(text)))
    return (pos - neg) / max(pos + neg, 1)


def bankindia_tag_ok(title) -> bool:
    """False for titles whose only 'Bank of India' is Reserve/State/Union/Central Bank of India."""
    stripped = _BOI_FALSE_RE.sub(" ", _clean_str(title))
    return bool(_BOI_TRUE_RE.search(stripped))


_CO_SUFFIX = {"ltd", "limited", "private", "pvt", "llp", "india"}
_CO_PRIVATE = {"private", "pvt", "llp"}


def _norm_co(name) -> str:
    """Company name -> comparable key (drops Ltd/Limited/Private/Pvt/LLP/India)."""
    return " ".join(t for t in normalize_text(name).split() if t not in _CO_SUFFIX)


def _is_private_entity(name) -> bool:
    return any(t in _CO_PRIVATE for t in normalize_text(name).split())


def _json_list(x) -> list[str]:
    try:
        v = json.loads(x) if isinstance(x, str) else []
    except (ValueError, TypeError):
        return []
    return [str(i) for i in v] if isinstance(v, list) else []


def _w4_known_at(published_at: pd.Series) -> pd.Series:
    """ISO strings (Z / offset / naive / minute precision) -> tz-aware UTC.

    Naive stamps are read as UTC; for the date-only midnight stamps the W4
    stores use that is 05:30 IST, i.e. still before the 15:30 IST cut.
    """
    return pd.to_datetime(pd.Series(published_at), utc=True, errors="coerce", format="ISO8601")


def _w4_rows(path: Path, sql: str, params=()) -> pd.DataFrame | None:
    """Rows of a read-only SQLite query; ``None`` when the store/table is missing."""
    if not Path(path).is_file():
        return None
    try:
        con = connect_ro(path, timeout_s=300)
    except sqlite3.Error:
        return None
    try:
        cur = con.execute(sql, params)
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
    except QueryTimeout:
        raise
    except sqlite3.Error:
        return None
    finally:
        con.close()
    return pd.DataFrame(rows, columns=cols)


def _entity_by_isin(isin_entity: pd.DataFrame) -> dict[str, str]:
    """isin -> entity for DATELESS lookups only (T-307 r3): latest segment per ISIN.

    Dated consumers must pick by their row date via ``entity_for_isin`` on
    ``_windows_from_map(isin_entity)`` instead of this dict.
    """
    wins = _windows_from_map(isin_entity)
    return {str(isin): entity_for_isin(wins, isin, None, dateless="latest") for isin in wins}


def _sector_frame(panel: pd.DataFrame) -> pd.DataFrame:
    """Frame keyed like an entity panel but by normalized sector (for _rolling_sums)."""
    sec = panel["sector"].astype(object).fillna("").map(normalize_text) \
        if "sector" in panel.columns else pd.Series("", index=panel.index)
    return pd.DataFrame({"date": panel["date"].to_numpy(), "entity_id": sec.to_numpy()},
                        index=panel.index)


# ---- W4 news -------------------------------------------------------------- #
def _w4_news_events(w4_root: Path, sessions, isin_windows) -> pd.DataFrame | None:
    df = _w4_rows(
        w4_root / "news_dated.db",
        "SELECT published_at, title, COALESCE(body, '') AS body, isins_json"
        " FROM dated_items WHERE timestamp_origin = 'source' AND isins_json <> '[]'")
    if df is None:
        return None
    cols = ["entity_id", "avail_date", "_one", "tone"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    df["avail_date"] = pit_sessions(_w4_known_at(df["published_at"]), sessions)
    df = df.dropna(subset=["avail_date"]).reset_index(drop=True)
    tone = headline_tone_series(df["title"].fillna("") + " " + df["body"].fillna("")).to_numpy()
    ents, pos = [], []
    boi_ok: dict[int, bool] = {}
    for i, raw in enumerate(df["isins_json"].to_numpy()):
        for isin in _json_list(raw):
            # Time-aware (T-307 r3): segment whose window holds the item avail_date.
            ent = entity_for_isin(isin_windows, isin, df["avail_date"].iat[i])
            if ent is None:
                continue
            if isin == BANKINDIA_ISIN:
                if i not in boi_ok:
                    boi_ok[i] = bankindia_tag_ok(df["title"].iat[i])
                if not boi_ok[i]:
                    continue
            ents.append(ent)
            pos.append(i)
    if not pos:
        return pd.DataFrame(columns=cols)
    pos = np.asarray(pos)
    titles_norm = df["title"].map(normalize_text).to_numpy()
    ev = pd.DataFrame({
        "entity_id": ents,
        "avail_date": df["avail_date"].to_numpy()[pos],
        "_one": 1.0,
        "tone": tone[pos],
        "_k": titles_norm[pos],
    })
    # The same headline carried by two outlets counts once per entity and session.
    ev = ev.drop_duplicates(["entity_id", "avail_date", "_k"]).drop(columns="_k")
    return ev.reset_index(drop=True)


def _w4_news_features(w4_root: Path, sessions, panel, isin_windows) -> pd.DataFrame | None:
    ev = _w4_news_events(w4_root, sessions, isin_windows)
    if ev is None:
        return None
    cols = list(SOURCE_GROUPS["w4_news"])
    r = _rolling_sums(panel, ev, [("c1", "_one", W1M), ("c3", "_one", W3M),
                                  ("t1", "tone", W1M), ("t3", "tone", W3M)])
    out = pd.DataFrame(index=panel.index, columns=cols, dtype=float)
    out["w4_news_count_1m"] = r["c1"]
    out["w4_news_count_3m"] = r["c3"]
    out["w4_news_tone_1m"] = (r["t1"] / r["c1"]).where(r["c1"] > 0)
    out["w4_news_tone_3m"] = (r["t3"] / r["c3"]).where(r["c3"] > 0)
    out["w4_news_tone_chg_1m_3m"] = out["w4_news_tone_1m"] - out["w4_news_tone_3m"]
    return out


# ---- W4 CRISIL ratings ----------------------------------------------------- #
_CR_UP_RE = re.compile(
    r"\bupgrad(?:e|es|ed|ing)\b|\bcredit_upgrade\b|\boutlook\b[^;]{0,40}?\b(?:revised|changed)\s+to\s+\W{0,3}positive",
    re.IGNORECASE)
_CR_DOWN_RE = re.compile(
    r"\bdowngrad(?:e|es|ed|ing)\b|\bcredit_downgrade\b|\bissuer\s+not\s+cooperating\b"
    r"|\bdefault(?:s|ed)?\b|\boutlook\b[^;]{0,40}?\b(?:revised|changed)\s+to\s+\W{0,3}negative",
    re.IGNORECASE)


def crisil_action_score(title, sectors=()) -> tuple[float, float, float]:
    """(net, up, down) for one rating action; down cues win over up cues."""
    text = _clean_str(title) + " " + " ".join(sectors or [])
    down = bool(_CR_DOWN_RE.search(text))
    up = (not down) and bool(_CR_UP_RE.search(text))
    return (1.0 if up else -1.0 if down else 0.0), float(up), float(down)


def _crisil_company_name(extra_json, title) -> str:
    name = ""
    try:
        obj = json.loads(extra_json) if isinstance(extra_json, str) else {}
        if isinstance(obj, dict):
            name = _clean_str(obj.get("company_name")).strip()
    except (ValueError, TypeError):
        name = ""
    return name or _clean_str(title).split(":", 1)[0].strip()


def _company_name_lookup(con, isin_entity: pd.DataFrame) -> dict[str, str]:
    """``_norm_co(name)`` -> entity_id for names that resolve to exactly one entity."""
    ent_map = _entity_by_isin(isin_entity)
    tabs = _tables(con)
    pairs: list[tuple[str, str]] = []
    for tab in ("shp_index", "nse_master"):
        if tab not in tabs or "name" not in {r[0] for r in con.execute(f"DESCRIBE {tab}").fetchall()}:
            continue
        d = con.execute(f"SELECT DISTINCT isin, name FROM {tab}").df()
        for isin, name in zip(d["isin"], d["name"]):
            ent = ent_map.get(str(isin))
            key = _norm_co(name)
            if ent is not None and len(key) >= 3:
                pairs.append((key, ent))
    by_key: dict[str, set[str]] = {}
    for key, ent in pairs:
        by_key.setdefault(key, set()).add(ent)
    return {k: next(iter(v)) for k, v in by_key.items() if len(v) == 1}


def _w4_crisil_events(w4_root: Path, sessions, isin_windows, name_lookup) -> pd.DataFrame | None:
    df = _w4_rows(
        w4_root / "policy_dated.db",
        "SELECT published_at, title, isins_json, sectors_json, extra_json FROM dated_items"
        " WHERE source_name = 'crisil_ratings' AND timestamp_origin = 'source'")
    if df is None:
        return None
    cols = ["entity_id", "avail_date", "net", "up", "down", "_one"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    df["avail_date"] = pit_sessions(_w4_known_at(df["published_at"]), sessions)
    df = df.dropna(subset=["avail_date"]).reset_index(drop=True)
    ents_out, row_out = [], []
    score_by_row: dict[int, tuple[float, float, float]] = {}
    for i, (title, isins, secs, extra) in enumerate(zip(
            df["title"], df["isins_json"], df["sectors_json"], df["extra_json"])):
        company = _crisil_company_name(extra, title)
        is_crisil = normalize_text(company).startswith("crisil")
        ents = set()
        for isin in _json_list(isins):
            if isin == CRISIL_ISIN and not is_crisil:
                continue  # 'CRISIL B/Stable' in the rating string is not CRISIL Ltd
            # Time-aware (T-307 r3): segment whose window holds the item avail_date.
            ent = entity_for_isin(isin_windows, isin, df["avail_date"].iat[i])
            if ent is not None:
                ents.add(ent)
        if not _is_private_entity(company):
            ent = name_lookup.get(_norm_co(company))
            if ent is not None:
                ents.add(ent)
        if not ents:
            continue
        score_by_row[i] = crisil_action_score(title, _json_list(secs))
        for ent in sorted(ents):
            ents_out.append(ent)
            row_out.append(i)
    if not row_out:
        return pd.DataFrame(columns=cols)
    rows = np.asarray(row_out)
    sc = np.asarray([score_by_row[i] for i in row_out], dtype=float)
    return pd.DataFrame({
        "entity_id": ents_out,
        "avail_date": df["avail_date"].to_numpy()[rows],
        "net": sc[:, 0], "up": sc[:, 1], "down": sc[:, 2], "_one": 1.0,
    })


def _w4_crisil_features(w4_root: Path, sessions, panel, isin_windows, name_lookup):
    ev = _w4_crisil_events(w4_root, sessions, isin_windows, name_lookup)
    if ev is None:
        return None
    r = _rolling_sums(panel, ev, [("n", "net", W1Y), ("u", "up", W1Y),
                                  ("d", "down", W1Y), ("c", "_one", W1Y)])
    return pd.DataFrame({
        "w4_crisil_net_1y": r["n"], "w4_crisil_upgrade_1y": r["u"],
        "w4_crisil_downgrade_1y": r["d"], "w4_crisil_action_count_1y": r["c"],
    }, index=panel.index)


# ---- W4 RBI / SEBI regulatory actions -------------------------------------- #
_FS = "Financial Services"
_RBI_TOPIC_SECTORS: dict[str, tuple[str, ...]] = {
    "banking": (_FS,), "slr_crr": (_FS,), "nbfc": (_FS,), "housing_finance": (_FS,),
    "payments": (_FS,), "gold_loan": (_FS,),
    "monetary_policy": (_FS, "Realty", "Automobile and Auto Components", "Capital Goods",
                        "Construction", "Consumer Durables"),
    "forex": ("Information Technology", "Healthcare", "Oil Gas & Consumable Fuels",
              "Metals & Mining", "Chemicals"),
    "fema": ("Information Technology", "Healthcare", "Oil Gas & Consumable Fuels",
             "Metals & Mining", "Chemicals"),
}
_SEBI_TOPIC_SECTORS = {t: (_FS,) for t in (
    "broker_exchange", "mutual_funds", "fpi", "aif", "ipo_offer", "takeover_sast",
    "insider_trading", "lodr_disclosure")}
_SEBI_BOILERPLATE = {"capital markets", "exchange and data platform"}
_FS_ALIAS_TAGS = {
    "financial services", "finance", "banks", "public sector bank", "private sector bank",
    "asset management company", "insurance", "other financial services",
    "depositories clearing houses and other intermediaries",
}
_GENERIC_TAGS = {"general diversified", "other", "others", "services", "ratings", "enforcement order"}
_RBI_POS_RE = re.compile(r"\b(?:easing|eases?|cuts?|liquidity|relief|framework|guidelines)\b",
                         re.IGNORECASE)
_RBI_NEG_RE = re.compile(
    r"\b(?:monetary\s+penalty|imposes?|ban(?:s|ned)?|restrain(?:s|ed|t)?|hikes?|tighten(?:s|ed|ing)?"
    r"|restrictions?)\b", re.IGNORECASE)


def rbi_tone(title) -> float:
    """+1 easing/relief/framework titles, -1 penalty/ban/tightening, else 0."""
    t = _clean_str(title)
    pos, neg = len(_RBI_POS_RE.findall(t)), len(_RBI_NEG_RE.findall(t))
    return float(np.sign(pos - neg))


class _SectorResolver:
    """Regulatory topic tags + explicit sector tags -> normalized panel sectors."""

    def __init__(self, panel_sectors: list[str]):
        self.panel_sectors = panel_sectors  # normalized names present in the panel
        self._cache: dict[str, tuple[str, ...]] = {}

    def explicit(self, tag: str) -> tuple[str, ...]:
        key = normalize_text(tag)
        if key in self._cache:
            return self._cache[key]
        if not key or key in _GENERIC_TAGS or key in _FS_ALIAS_TAGS or key in _SEBI_BOILERPLATE:
            res: tuple[str, ...] = ()
        else:
            res = tuple(ps for ps in self.panel_sectors if sector_match(key, ps))
        self._cache[key] = res
        return res


def _topic_sectors(tags: list[str], table: dict[str, tuple[str, ...]]) -> set[str]:
    out: set[str] = set()
    for t in tags:
        for s in table.get(t, ()):
            out.add(normalize_text(s))
    return out


def _rbi_item_sectors(tags: list[str], resolver: _SectorResolver) -> set[str]:
    out = _topic_sectors(tags, _RBI_TOPIC_SECTORS)
    for t in tags:
        if t not in _RBI_TOPIC_SECTORS:
            out.update(resolver.explicit(t))
    return out


def _sebi_item_sectors(kind: str, tags: list[str], isins: list[str], resolver: _SectorResolver,
                       ent_by_isin, ent_sector) -> set[str]:
    norm_tags = {normalize_text(t) for t in tags}
    out = _topic_sectors(tags, _SEBI_TOPIC_SECTORS)
    boiler = bool(norm_tags & _SEBI_BOILERPLATE)
    for t in tags:
        if t not in _SEBI_TOPIC_SECTORS:
            out.update(resolver.explicit(t))
    if kind == "order":
        if not boiler:
            if norm_tags & _FS_ALIAS_TAGS:
                out.add(normalize_text(_FS))
            for isin in isins:  # company-linked sector (order against a listed company)
                sec = ent_sector.get(ent_by_isin.get(isin, ""))
                if sec:
                    out.add(sec)
    else:
        if norm_tags & (_FS_ALIAS_TAGS | _SEBI_BOILERPLATE):
            out.add(normalize_text(_FS))
    return out


def _w4_reg_events(w4_root: Path, sessions, panel, ent_by_isin) -> pd.DataFrame | None:
    rbi = _w4_rows(
        w4_root / "rbi_dated.db",
        "SELECT published_at, title, sectors_json FROM dated_items"
        " WHERE timestamp_origin = 'source'")
    sebi = _w4_rows(
        w4_root / "sebi_dated.db",
        "SELECT published_at, doc_kind, title, sectors_json, isins_json FROM dated_items"
        " WHERE timestamp_origin = 'source'")
    if rbi is None and sebi is None:
        return None
    panel_secs = sorted({normalize_text(s) for s in panel["sector"].astype(object).dropna().unique()}) \
        if "sector" in panel.columns else []
    resolver = _SectorResolver([s for s in panel_secs if s])
    ent_sector: dict[str, str] = {}
    if "sector" in panel.columns:
        last = panel.dropna(subset=["sector"]).sort_values("date").drop_duplicates(
            "entity_id", keep="last")
        ent_sector = {str(e): normalize_text(s) for e, s in zip(last["entity_id"], last["sector"])
                      if normalize_text(s)}
    cols = ["entity_id", "avail_date", "_rbi", "_rbi_tone", "_sp", "_se", "_tot"]
    frames = []
    if rbi is not None and not rbi.empty:
        rbi["avail_date"] = pit_sessions(_w4_known_at(rbi["published_at"]), sessions)
        rbi = rbi.dropna(subset=["avail_date"])
        recs = []
        for av, title, secs in zip(rbi["avail_date"], rbi["title"], rbi["sectors_json"]):
            tone = rbi_tone(title)
            for sec in _rbi_item_sectors(_json_list(secs), resolver):
                recs.append((sec, av, 1.0, tone, 0.0, 0.0, 1.0))
        if recs:
            frames.append(pd.DataFrame(recs, columns=cols))
    if sebi is not None and not sebi.empty:
        sebi["avail_date"] = pit_sessions(_w4_known_at(sebi["published_at"]), sessions)
        sebi = sebi.dropna(subset=["avail_date"])
        recs = []
        for av, kind, title, secs, isins in zip(
                sebi["avail_date"], sebi["doc_kind"], sebi["title"], sebi["sectors_json"],
                sebi["isins_json"]):
            kind = str(kind)
            if kind not in ("circular", "press_release", "consultation_paper", "order"):
                continue
            isin_list = [i for i in _json_list(isins)
                         if i != BANKINDIA_ISIN or bankindia_tag_ok(title)]
            sectors = _sebi_item_sectors(kind, _json_list(secs), isin_list, resolver,
                                         ent_by_isin, ent_sector)
            is_order = kind == "order"
            for sec in sectors:
                recs.append((sec, av, 0.0, 0.0, 0.0 if is_order else 1.0,
                             1.0 if is_order else 0.0, 1.0))
        if recs:
            frames.append(pd.DataFrame(recs, columns=cols))
    if not frames:
        return pd.DataFrame(columns=cols)
    return pd.concat(frames, ignore_index=True)


def _w4_reg_features(w4_root: Path, sessions, panel, ent_by_isin) -> pd.DataFrame | None:
    ev = _w4_reg_events(w4_root, sessions, panel, ent_by_isin)
    if ev is None:
        return None
    r = _rolling_sums(_sector_frame(panel), ev, [
        ("rbi_n", "_rbi", W3M), ("rbi_t", "_rbi_tone", W3M), ("sp", "_sp", W6M),
        ("se", "_se", W6M), ("tot", "_tot", W3M)])
    return pd.DataFrame({
        "w4_reg_rbi_count_3m": r["rbi_n"], "w4_reg_rbi_tone_3m": r["rbi_t"],
        "w4_reg_sebi_policy_count_6m": r["sp"], "w4_reg_sebi_enf_sector_6m": r["se"],
        "w4_reg_sector_total_3m": r["tot"],
    }, index=panel.index)


# ---- W4 NSDL FPI fortnightly sector flows ---------------------------------- #
NSDL_SECTOR_MAP: dict[str, str | None] = {
    # pre-2022 taxonomy (45 rows per report) -> canonical macro sectors
    "Airlines": "Services", "Airport Services": "Services",
    "Automobiles & Auto Components": "Automobile and Auto Components",
    "Banks": "Financial Services", "Capital Goods": "Capital Goods",
    "Chemicals & Petrochemicals": "Chemicals", "Coal": "Oil Gas & Consumable Fuels",
    "Commercial Services & Supplies": "Services", "Construction Materials": "Construction Materials",
    "Consumer Durables": "Consumer Durables", "Diversified Consumer Services": "Consumer Services",
    "Diversified2": "Diversified", "Food & Drugs Retailing": "Consumer Services",
    "Food, Beverages & Tobacco": "Fast Moving Consumer Goods", "Forest Materials": "Forest Materials",
    "General Industrials": "Capital Goods", "Hardware Technology & Equipment": "Information Technology",
    "Healthcare Equipment & Supplies": "Healthcare", "Healthcare Services": "Healthcare",
    "Hotels, Restaurants & Tourism": "Consumer Services",
    "Household & Personal Products": "Fast Moving Consumer Goods", "Insurance": "Financial Services",
    "Logistics": "Services", "Marine Port & Services": "Services",
    "Media": "Media Entertainment & Publication", "Metals & Mining": "Metals & Mining",
    "Oil & Gas": "Oil Gas & Consumable Fuels", "Other Financial Services1": "Financial Services",
    "Pharmaceuticals & Biotechnology": "Healthcare", "Real Estate Investment": "Realty",
    "Realty": "Realty", "Retailing": "Consumer Services", "Roads & Highways": "Construction",
    "Shipping": "Services", "Software & Services": "Information Technology",
    "Surface Transportation": "Services", "Telecom Services": "Telecommunication",
    "Telecommunications Equipment": "Telecommunication",
    "Textiles, Apparels & Accessories": "Textiles", "Transport Related Services": "Services",
    "Transportation": "Services", "Utilities3": "Power",
    "Total Financial Services": "Financial Services",  # dropped when Banks is present
    "Sovereign": None, "Others4": None, "Others": None,
    # taxonomy from 2022-02 (24 rows per report)
    "Automobile and Auto Components": "Automobile and Auto Components", "Chemicals": "Chemicals",
    "Construction": "Construction", "Consumer Services": "Consumer Services",
    "Diversified": "Diversified", "Fast Moving Consumer Goods": "Fast Moving Consumer Goods",
    "Financial Services": "Financial Services", "Healthcare": "Healthcare",
    "Information Technology": "Information Technology",
    "Media, Entertainment & Publication": "Media Entertainment & Publication",
    "Oil, Gas & Consumable Fuels": "Oil Gas & Consumable Fuels", "Power": "Power",
    "Services": "Services", "Telecommunication": "Telecommunication", "Textiles": "Textiles",
    "Utilities": "Utilities",
}
_NSDL_CANON_BY_NORM = {normalize_text(v): v for v in NSDL_SECTOR_MAP.values() if v}
_NSDL_URL_DATE_RE = re.compile(r"_([A-Za-z]{3})[A-Za-z]*(\d{2})(\d{4})\.html?$")


def nsdl_sector_canonical(name) -> str | None:
    """NSDL sector_name -> canonical panel macro sector (None: Sovereign/Others)."""
    n = _clean_str(name).strip()
    if n in NSDL_SECTOR_MAP:
        return NSDL_SECTOR_MAP[n]
    base = re.sub(r"\d+$", "", n).strip()  # footnote digits: 'Others4', 'Utilities3'
    if base in NSDL_SECTOR_MAP:
        return NSDL_SECTOR_MAP[base]
    return _NSDL_CANON_BY_NORM.get(normalize_text(base))


def _nsdl_url_date(url) -> pd.Timestamp:
    """Report date encoded in the NSDL URL (FIIInvestSector_Feb282023.html), else NaT."""
    m = _NSDL_URL_DATE_RE.search(_clean_str(url))
    if not m:
        return pd.NaT
    return pd.to_datetime(f"{m.group(1)} {m.group(2)} {m.group(3)}", format="%b %d %Y",
                          errors="coerce")


def _w4_nsdl_facts(w4_root: Path, sessions) -> pd.DataFrame | None:
    """Per (report, canonical sector): avail_date, net_equity_cr, auc_equity_cr, share."""
    path = w4_root / "pib_nsdl_dated.db"
    fl = _w4_rows(path, "SELECT report_date, sector_name, auc_equity_cr, net_equity_cr, url"
                        " FROM nsdl_fpi_fortnight_flows")
    if fl is None:
        return None
    cols = ["sector_norm", "avail_date", "report_date", "net", "auc", "share"]
    if fl.empty:
        return pd.DataFrame(columns=cols)
    pub = _w4_rows(path, "SELECT published_date, MIN(published_at) AS published_at FROM dated_items"
                         " WHERE source_name = 'nsdl_fpi_fortnight' AND timestamp_origin = 'source'"
                         " GROUP BY published_date")
    pub_map = dict(zip(pub["published_date"], pub["published_at"])) if pub is not None else {}
    fl["report_date"] = fl["report_date"].astype(str)
    # A report whose URL names a different date was stored under the wrong report_date
    # (2023-02-28 stored as 2022-02-28): trust the URL date, never the label.
    url_dt = fl["url"].map(_nsdl_url_date)
    fixed = url_dt.dt.strftime("%Y-%m-%d")
    mism = fixed.notna() & (fixed != fl["report_date"])
    fl.loc[mism, "report_date"] = fixed[mism]
    fl["_published_at"] = [
        (pub_map.get(rd) if not m else None) or f"{rd}T00:00:00Z"
        for rd, m in zip(fl["report_date"], mism)]
    fl["canon"] = fl["sector_name"].map(nsdl_sector_canonical)
    has_banks = fl.groupby("report_date")["sector_name"].transform(lambda s: (s == "Banks").any())
    fl = fl[~((fl["sector_name"] == "Total Financial Services") & has_banks)]
    fl = fl.dropna(subset=["canon"])
    if fl.empty:
        return pd.DataFrame(columns=cols)
    agg = fl.groupby(["report_date", "canon"], as_index=False).agg(
        net=("net_equity_cr", "sum"), auc=("auc_equity_cr", "sum"),
        published_at=("_published_at", "first"))
    agg["avail_date"] = pit_sessions(_w4_known_at(agg["published_at"]), sessions)
    agg = agg.dropna(subset=["avail_date"])
    total = agg.groupby("report_date")["auc"].transform("sum")
    agg["share"] = np.where(total > 0, agg["auc"] / total.replace(0, np.nan), np.nan)
    agg["sector_norm"] = agg["canon"].map(normalize_text)
    return agg[cols].sort_values(["avail_date", "report_date"]).reset_index(drop=True)


def _w4_nsdl_features(w4_root: Path, sessions, panel) -> pd.DataFrame | None:
    facts = _w4_nsdl_facts(w4_root, sessions)
    if facts is None:
        return None
    cols = list(SOURCE_GROUPS["w4_nsdl_fpi_sector"])
    out = pd.DataFrame(np.nan, index=panel.index, columns=cols)
    if facts.empty:
        return out
    pf = _sector_frame(panel)
    ev = facts.rename(columns={"sector_norm": "entity_id"})[["entity_id", "avail_date", "net"]]
    r = _rolling_sums(pf, ev, [("n1", "net", W1M), ("n3", "net", W3M), ("n6", "net", W6M)])
    latest = facts.drop_duplicates(["sector_norm", "avail_date"], keep="last").rename(
        columns={"sector_norm": "entity_id"})
    at = _asof_attach(pf, latest, ["auc", "share"])
    auc = at["auc"].where(at["auc"] > 0)
    unknown = pf["entity_id"].isin(["", "unknown"])
    for col, key in (("w4_nsdl_fpi_sec_net_1m", "n1"), ("w4_nsdl_fpi_sec_net_3m", "n3"),
                     ("w4_nsdl_fpi_sec_net_6m", "n6")):
        out[col] = (r[key] / auc).where(~unknown)
    out["w4_nsdl_fpi_sec_auc_share"] = at["share"].where(auc.notna() & ~unknown)
    return out


def _w4_features(w4_root: Path, con, sessions, panel, isin_entity) -> dict[str, pd.Series]:
    """All 4 W4 groups; a missing store leaves its columns out (-> NaN)."""
    feats: dict[str, pd.Series] = {}
    ent_by_isin = _entity_by_isin(isin_entity)  # dateless-latest; reg/sector lookups only
    isin_windows = _windows_from_map(isin_entity)  # dated picks (news/crisil, T-307 r3)
    name_lookup = _company_name_lookup(con, isin_entity)
    for frame in (
        _w4_news_features(w4_root, sessions, panel, isin_windows),
        _w4_crisil_features(w4_root, sessions, panel, isin_windows, name_lookup),
        _w4_reg_features(w4_root, sessions, panel, ent_by_isin),
        _w4_nsdl_features(w4_root, sessions, panel),
    ):
        if frame is None:
            continue
        for c in frame.columns:
            feats[c] = frame[c]
    return feats


# --------------------------------------------------------------------------- #
# Assembly
# --------------------------------------------------------------------------- #
def build_source_features(snapshot: Path, base_panel: pd.DataFrame,
                          out_parquet: Path | None = None,
                          w4_root: Path | None = _default_w4_root()) -> pd.DataFrame:
    """PIT features for every (date, entity_id) row of ``base_panel``.

    ``w4_root`` is the folder of the W4 dated SQLite stores; ``None`` skips the
    four W4 groups (their columns are NaN). Stores are opened read-only.
    """
    panel = base_panel.copy()
    panel["date"] = pd.to_datetime(panel["date"])
    panel = panel.reset_index(drop=True)
    if "mcap" not in panel.columns and {"shares", "close"} <= set(panel.columns):
        panel["mcap"] = panel["shares"] * panel["close"]
    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        con.execute("SET memory_limit='2GB'")
        con.execute("SET threads=2")
        con.execute("SET preserve_insertion_order=false")
        sessions = _sessions(con, panel)
        isin_entity = _isin_entity(con)
        sym_windows = _symbol_windows(con)
        bse_windows = _bse_code_windows(con)
        mcap = pd.to_numeric(panel.get("mcap"), errors="coerce") if "mcap" in panel else pd.Series(np.nan, index=panel.index)
        rev = pd.to_numeric(panel.get("ttm_rev"), errors="coerce") if "ttm_rev" in panel else pd.Series(np.nan, index=panel.index)
        shares = pd.to_numeric(panel.get("shares"), errors="coerce") if "shares" in panel else pd.Series(np.nan, index=panel.index)
        feats = {}
        # --- insider / promoter events ---------------------------------- #
        nse_ev = _nse_insider_events(con, sessions, isin_entity, sym_windows)
        pit_ev = _pit_insider_events(con, sessions, isin_entity, sym_windows)
        core = pd.concat([f for f in (nse_ev, pit_ev) if not f.empty], ignore_index=True) \
            if (len(nse_ev) or len(pit_ev)) else pd.DataFrame()
        core = _price_validate(core, con) if not core.empty else core
        bse_ev = _bse_insider_events(con, sessions, isin_entity)
        bse_ev = _dedupe_bse(core, bse_ev) if not bse_ev.empty else bse_ev
        buys = core[core["bucket"] == "buy"].copy() if not core.empty else core
        sells_np = core[(core["bucket"] == "sell") & (~core["promoter"])].copy() \
            if not core.empty else core
        if not buys.empty:
            b2 = buys.assign(_one=1.0, _v=buys["value"])
            bi = _rolling_sums(panel, b2, [("v3", "_v", W3M), ("v12", "_v", W1Y),
                                           ("c3", "_one", W3M)])
            feats["ins_buy_val_mcap_3m"] = bi["v3"] / mcap
            feats["ins_buy_val_mcap_12m"] = bi["v12"] / mcap
            feats["ins_buy_count_3m"] = bi["c3"]
        else:
            feats["ins_buy_val_mcap_3m"] = pd.Series(0.0, index=panel.index)
            feats["ins_buy_val_mcap_12m"] = pd.Series(0.0, index=panel.index)
            feats["ins_buy_count_3m"] = pd.Series(0.0, index=panel.index)
        feats["ins_buy_cluster_91d"] = _distinct_cluster(panel, buys) \
            if not buys.empty else pd.Series(0.0, index=panel.index)
        if not sells_np.empty:
            s2 = sells_np.assign(_v=sells_np["value"])
            feats["ins_nonprom_sell_mcap_3m"] = _rolling_sums(
                panel, s2, [("x", "_v", W3M)])["x"] / mcap
        else:
            feats["ins_nonprom_sell_mcap_3m"] = pd.Series(0.0, index=panel.index)
        # promoter sell / pledge (NSE+PIT+BSE deduped)
        prom_all = pd.concat([f for f in (core, bse_ev) if not f.empty], ignore_index=True) \
            if (len(core) or len(bse_ev)) else pd.DataFrame()
        ps = prom_all[(prom_all["bucket"] == "sell") & (prom_all["promoter"])].copy() \
            if not prom_all.empty else prom_all
        if not ps.empty:
            p2 = ps.assign(_v=ps["value"])
            pr = _rolling_sums(panel, p2, [("v3", "_v", W3M), ("v12", "_v", W1Y)])
            feats["prom_sell_val_mcap_3m"] = pr["v3"] / mcap
            feats["prom_sell_val_mcap_12m"] = pr["v12"] / mcap
        else:
            feats["prom_sell_val_mcap_3m"] = pd.Series(0.0, index=panel.index)
            feats["prom_sell_val_mcap_12m"] = pd.Series(0.0, index=panel.index)
        pl = prom_all[prom_all["promoter"] & prom_all["bucket"].isin(
            ["pledge", "pledge invoke", "pledge revoke"])].copy() if not prom_all.empty else prom_all
        if not pl.empty:
            pl = pl.assign(_net=np.where(pl["bucket"] == "pledge revoke",
                                         -pl["value"], pl["value"]))
            feats["prom_net_pledge_mcap_3m"] = _rolling_sums(
                panel, pl, [("x", "_net", W3M)])["x"] / mcap
        else:
            feats["prom_net_pledge_mcap_3m"] = pd.Series(0.0, index=panel.index)
        shp = _promoter_facts(con, sessions, isin_entity)
        if not shp.empty:
            at = _asof_attach(panel, shp, ["promoter_pct", "promoter_chg_1q", "promoter_chg_4q"])
            for c in ("promoter_pct", "promoter_chg_1q", "promoter_chg_4q"):
                feats[c] = at[c]
        else:
            for c in ("promoter_pct", "promoter_chg_1q", "promoter_chg_4q"):
                feats[c] = pd.Series(np.nan, index=panel.index)
        # --- BSE announcements ------------------------------------------ #
        ann = _bse_ann_events(con, sessions, isin_entity, bse_windows, sym_windows)
        tg = _tg_order_events(con, sessions, isin_entity)
        orders = pd.concat([f for f in (ann[ann["kind"] == "order"] if not ann.empty else ann, tg)
                            if not f.empty], ignore_index=True) \
            if (len(ann) or len(tg)) else pd.DataFrame()
        if not orders.empty:
            o2 = orders.assign(_one=1.0, _amt=orders["amount_inr"].fillna(0.0))
            ro = _rolling_sums(panel, o2, [("c3", "_one", W3M), ("c1y", "_one", W1Y),
                                           ("a1y", "_amt", W1Y), ("a90", "_one", W90D)])
            feats["order_win_count_3m"] = ro["c3"]
            feats["order_win_count_1y"] = ro["c1y"]
            feats["order_win_val_to_mcap_1y"] = ro["a1y"] / mcap
            feats["order_win_val_to_rev_1y"] = ro["a1y"] / rev
            feats["order_win_any_90d"] = (ro["a90"] > 0).astype(float)
        else:
            for c in SOURCE_GROUPS["order_wins"]:
                feats[c] = pd.Series(0.0, index=panel.index)
        eq = ann[ann["kind"] == "equity"] if not ann.empty else ann
        db = ann[ann["kind"] == "debt"] if not ann.empty else ann
        fr_events = pd.concat([eq.assign(_k="equity"), db.assign(_k="debt")],
                              ignore_index=True) if not ann.empty else pd.DataFrame()
        if not fr_events.empty:
            f2 = fr_events.assign(_one=1.0, _amt=fr_events["amount_inr"].fillna(0.0),
                                  _eq=np.where(fr_events["_k"] == "equity", 1.0, 0.0),
                                  _db=np.where(fr_events["_k"] == "debt", 1.0, 0.0))
            rf = _rolling_sums(panel, f2, [("eq", "_eq", W1Y), ("db", "_db", W1Y),
                                           ("a90", "_one", W90D), ("amt", "_amt", W1Y)])
            feats["fr_equity_count_1y"] = rf["eq"]
            feats["fr_debt_count_1y"] = rf["db"]
            feats["fr_any_90d"] = (rf["a90"] > 0).astype(float)
            feats["fr_amount_to_mcap_1y"] = rf["amt"] / mcap
        else:
            for c in SOURCE_GROUPS["fund_raises"]:
                feats[c] = pd.Series(0.0, index=panel.index)
        meets = ann[ann["kind"] == "meet"] if not ann.empty else ann
        # --- concalls ---------------------------------------------------- #
        doc_stats = _cc_doc_stats(con, sessions, isin_entity)
        cc = _cc_features(panel, doc_stats, meets)
        for c in cc.columns:
            feats[c] = cc[c]
        # --- holdings flows ---------------------------------------------- #
        deals = _deal_events(con, sessions, isin_entity, sym_windows, bse_windows)
        if not deals.empty:
            rd = _rolling_sums(panel, deals, [("n3", "signed_val", W3M),
                                              ("n6", "signed_val", W6M),
                                              ("i3", "inst_val", W3M)])
            feats["deal_net_mcap_3m"] = rd["n3"] / mcap
            feats["deal_net_mcap_6m"] = rd["n6"] / mcap
            feats["inst_deal_net_mcap_3m"] = rd["i3"] / mcap
        else:
            feats["deal_net_mcap_3m"] = pd.Series(0.0, index=panel.index)
            feats["deal_net_mcap_6m"] = pd.Series(0.0, index=panel.index)
            feats["inst_deal_net_mcap_3m"] = pd.Series(0.0, index=panel.index)
        sast, short = _sast_short_events(con, sessions, isin_entity, sym_windows)
        feats["sast_acq_count_1y"] = _rolling_sums(
            panel, sast, [("x", "_one", W1Y)])["x"] if not sast.empty \
            else pd.Series(0.0, index=panel.index)
        feats["short_qty_shares_3m"] = (_rolling_sums(panel, short, [("x", "qty", W3M)])["x"]
                                        / shares) if not short.empty \
            else pd.Series(0.0, index=panel.index)
        mf = _market_flows(con, sessions, pd.DatetimeIndex(panel["date"].unique()))
        feats["mkt_fii_net_3m"] = panel["date"].map(mf["mkt_fii_net_3m"])
        feats["mkt_dii_net_3m"] = panel["date"].map(mf["mkt_dii_net_3m"])
        # --- price momentum ---------------------------------------------- #
        pxf = _px_features(con, panel)
        for c in ("mom_12_1", "mom_6_1", "mom_3_1", "reversal_1m", "vol_12m",
                  "tech_52w_high_prox", "tech_dist_sma200", "tech_dist_sma50",
                  "tech_rsi_14", "delivery_3m", "delivery_1m_vs_3m",
                  "delivery_spike_count_3m", "vol_spike_count_3m"):
            feats[c] = pxf[c] if c in pxf.columns else pd.Series(np.nan, index=panel.index)
        feats["size"] = pd.to_numeric(panel.get("size"), errors="coerce") \
            if "size" in panel.columns else np.log(mcap.where(mcap > 0))
        # valuation pass-through from the panel, with F03 outlier blanking
        ey = pd.to_numeric(panel.get("earnings_yield_recurring"), errors="coerce") \
            if "earnings_yield_recurring" in panel.columns else pd.Series(np.nan, index=panel.index)
        mcap_ok = (mcap > 0) & (mcap <= 5e13)
        feats["earnings_yield_recurring"] = ey.where(ey.abs() <= 1.5) \
            .where(mcap.isna() | mcap_ok)
        for c in ("ps_ratio", "pe_ratio", "ocf_yield"):
            v = pd.to_numeric(panel.get(c), errors="coerce") if c in panel.columns \
                else pd.Series(np.nan, index=panel.index)
            feats[c] = v.where(mcap.isna() | mcap_ok)
        # --- policy ------------------------------------------------------- #
        sec_ev, dir_ev = _policy_frames(con, sessions, panel, isin_entity)
        pol = _policy_features(panel, sec_ev, dir_ev)
        for c in pol.columns:
            feats[c] = pol[c]
        # --- T-305 W4 dated public stores -------------------------------- #
        if w4_root is not None:
            feats.update(_w4_features(Path(w4_root), con, sessions, panel, isin_entity))
    finally:
        con.close()
    keys = ["date", "entity_id"] + (["isin"] if "isin" in panel.columns else [])
    out = panel[keys].copy()
    for grp, cols in SOURCE_GROUPS.items():
        for c in cols:
            out[c] = feats[c].to_numpy() if c in feats else np.nan
    out = out.sort_values(["date", "entity_id"]).reset_index(drop=True)
    if out_parquet is not None:
        out.to_parquet(out_parquet, index=False)
    return out


def _coverage_report(frame: pd.DataFrame) -> list[str]:
    lines = []
    frame = frame.copy()
    frame["year"] = pd.to_datetime(frame["date"]).dt.year
    for label, sub in (("2021-2025", frame[frame["year"].between(2021, 2025)]),
                       ("2026", frame[frame["year"] == 2026])):
        lines.append(f"== {label} (rows={len(sub)}) ==")
        for grp, cols in SOURCE_GROUPS.items():
            per = {c: (f"{sub[c].notna().mean() * 100:.1f}%"
                       if len(sub) else "n/a") for c in cols}
            lines.append(f"{grp}: " + " ".join(f"{c}={v}" for c, v in per.items()))
    augnov = frame[pd.to_datetime(frame["date"]).between("2026-08-01", "2026-11-30")]
    if len(augnov):
        pos = (augnov["ins_buy_val_mcap_3m"] > 0).mean() * 100
        lines.append(
            f"insider_buying check Aug-Nov 2026: rows={len(augnov)} "
            f"ins_buy_val_mcap_3m>0 = {pos:.2f}% (must be > 0)")
    return lines


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--panel", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--w4-root", default="D:/RealityEngine/w4_sources",
                    help="folder of the W4 dated stores; '' or 'none' skips the 4 W4 groups")
    args = ap.parse_args()
    panel_df = pd.read_parquet(args.panel)
    w4 = None if args.w4_root.strip().lower() in ("", "none") else Path(args.w4_root)
    res = build_source_features(Path(args.snapshot), panel_df,
                                Path(args.out) if args.out else None, w4_root=w4)
    for line in _coverage_report(res):
        print(line)
