"""Point-in-time insider/promoter trade features (T-276, W3).

Builds deduplicated trade events from the snapshot tables ``nse_insider``,
``nse_pit_filings`` + ``nse_pit_xbrl_facts`` and ``bse_insider``, then monthly
month-end features per company at each panel (rebalance) date. Every event
carries ``known_at`` = earliest source-published time, never the trade date;
an event counts at signal date D only if ``known_at`` is at or before 15:30
IST on D (session close) — anything published after 15:30 IST counts from
the next trading session.

Reads snapshot tables by name so it re-runs on the W1-rebuilt snapshot.
Output is one new parquet written once (sorted), plus a coverage JSON.
No live store is touched; the snapshot is opened read-only.

Usage:
    python -m reality_engine.research.insider_features \
        --snapshot <truth_*.duckdb> [--panel <forward_panel.parquet>] \
        [--out-dir D:/RealityEngine/w3/features]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.identity import isin_entity_windows_sql
from reality_engine.research.factor_weights import _attach_entity_df, _windows_from_map, ist_date

IST_OFFSET = pd.Timedelta(hours=5, minutes=30)
SESSION_CLOSE_IST = pd.Timedelta(hours=15, minutes=30)
PROMOTER_GROUPS = ("promoter", "promoter_group")
DIRECTOR_KMP_GROUPS = ("director", "kmp")

EVENT_COLUMNS = [
    "entity_id", "isin", "symbol_src", "person", "person_norm", "person_group",
    "txn_class", "qty", "value_inr", "before_shares", "before_pct",
    "acq_from", "acq_to", "known_at", "known_at_quality", "source", "source_id",
]


# --------------------------------------------------------------------------- #
# Pure helpers (synthetic-testable, no DB)
# --------------------------------------------------------------------------- #
def norm_person(name) -> str:
    if name is None or (isinstance(name, float) and np.isnan(name)):
        return ""
    return re.sub(r"[^A-Z0-9]", "", str(name).upper())


_PERSON_MAP = [
    (r"promoter\s*group", "promoter_group"),
    (r"^promoters?$", "promoter"),
    (r"director", "director"),
    (r"key managerial|kmp", "kmp"),
    (r"designated|employees", "designated_person"),
]


def classify_person(raw) -> str:
    """Map a source person category to promoter/promoter_group/director/kmp/designated_person/other."""
    s = str(raw or "").strip().lower()
    if not s or s in ("-", "nan", "none"):
        return "other"
    for pattern, group in _PERSON_MAP:
        if re.search(pattern, s):
            return group
    return "other"


def classify_txn(transaction_type, acquisition_mode) -> str:
    """Map (transaction_type, acquisition_mode) to a normalised trade class.

    Classes: market_buy, market_sell, esop_buy, esop_sell, pledge_create,
    pledge_revoke, pledge_invoke, offmarket_buy, offmarket_sell,
    interse_buy, interse_sell, gift_buy, gift_sell, other.
    """
    side = str(transaction_type or "").strip().lower()
    mode = str(acquisition_mode or "").strip().lower()
    if "pledge" in side and ("revok" in side or "revok" in mode or "release" in side):
        return "pledge_revoke"
    if "pledge" in side or (mode and "pledge" in mode):
        if "invok" in side or "invok" in mode:
            return "pledge_invoke"
        return "pledge_create"
    is_buy = side in ("buy", "acquisition", "purchase") or mode.startswith(("market purchase", "purchase"))
    is_sell = side in ("sell", "disposal", "sale") or mode.startswith("market sale")
    suffix = "buy" if is_buy else "sell" if is_sell else None
    if suffix is None:
        return "other"
    if "esop" in mode:
        return f"esop_{suffix}"
    if "off" in mode and "market" in mode:
        return f"offmarket_{suffix}"
    if "inter" in mode and "se" in mode:
        return f"interse_{suffix}"
    if "gift" in mode:
        return f"gift_{suffix}"
    if mode.startswith(("market", "open market")):
        return f"market_{suffix}"
    if mode in ("", "-"):
        return "other"
    return "other"


_TXN_SIGN = {
    "market_buy": 1, "esop_buy": 1, "offmarket_buy": 1, "interse_buy": 1, "gift_buy": 1,
    "market_sell": -1, "esop_sell": -1, "offmarket_sell": -1, "interse_sell": -1, "gift_sell": -1,
    "pledge_create": -1, "pledge_revoke": 1,
}


def signed_value(txn_class: str, value_inr: float) -> float:
    if value_inr is None or (isinstance(value_inr, float) and np.isnan(value_inr)):
        return np.nan
    return _TXN_SIGN.get(txn_class, 0) * float(value_inr)


def latest_revision_app_ids(filings: pd.DataFrame) -> set:
    """Keep only the latest filing of each ``prev_app_id`` chain.

    Filings carry ``app_id`` and ``prev_app_id`` (the filing it revises).
    Follow each chain to its root; within a root keep the filing with the
    maximum ``known_at_utc`` (ties: max app_id). A ``prev_app_id`` pointing
    outside the table is its own root (some ``prev_app_id`` values in
    truth_2026-12-08 point at ids absent from ``nse_pit_filings``).
    """
    if filings.empty:
        return set()
    f = filings.drop_duplicates(subset=["app_id"], keep="first").copy()
    f["known_at_utc"] = pd.to_datetime(f["known_at_utc"], errors="coerce")
    prev = dict(zip(f["app_id"].astype(str), f["prev_app_id"].astype(str)))
    known_ids = set(prev)

    def root(app: str) -> str:
        seen, cur = set(), app
        while cur in known_ids and prev.get(cur) not in (None, "nan", "", "None") and prev[cur] in known_ids and cur not in seen:
            seen.add(cur)
            cur = prev[cur]
        return cur

    f["root"] = f["app_id"].astype(str).map(root)
    keep = set()
    for _, grp in f.groupby("root"):
        best = grp.sort_values(["known_at_utc", "app_id"]).iloc[-1]
        keep.add(str(best["app_id"]))
    return keep


def map_symbol_to_entity(rows: pd.DataFrame, windows: pd.DataFrame,
                         isin_entity: pd.DataFrame) -> pd.DataFrame:
    """Resolve rows (symbol, known_day) -> ISIN via windows -> entity_id.

    Company identity is the ISIN (then ``isin_entity``), never the symbol
    alone: symbol windows say which ISIN a symbol denoted on the known date,
    so an ISIN change (split/rename) still lands on the one entity.
    Ambiguous overlapping windows keep the latest ``last_date`` (the old
    ``forward_fundamentals_store.load_insider`` rule).
    """
    if rows.empty:
        return rows.assign(isin=pd.Series(dtype=object), entity_id=pd.Series(dtype=object))
    w = windows.copy()
    w["first_date"] = pd.to_datetime(w["first_date"])
    w["last_date"] = pd.to_datetime(w["last_date"])
    m = rows.merge(w, on="symbol", how="left", suffixes=("", "_w"))
    ok = m["first_date"].notna() & (m["known_day"] >= m["first_date"]) & (m["known_day"] <= m["last_date"])
    m = m[ok].sort_values(["idx", "last_date", "isin"]).drop_duplicates("idx", keep="last")
    # Time-aware (T-307 r3): segment whose window holds known_day; no fan-out.
    m = _attach_entity_df(m, _windows_from_map(isin_entity), isin_col="isin",
                          day_col="known_day", how="left")
    return m


def dedupe_events(events: pd.DataFrame) -> pd.DataFrame:
    """Count a trade once across sources/revisions.

    Revision chains are collapsed before loading (XBRL); here the same
    disclosure arriving from two sources (e.g. a BSE row also present in
    ``nse_insider``) is merged on (entity, person, qty, acq_from, txn_class).
    A row with a real published time always beats a row whose ``known_at``
    is the BSE shard-month fallback (``known_at_quality='shard_fallback'``),
    even when the shard time is earlier: the shard time is not a publication
    time and can precede the true publication. Among published rows the
    earliest ``known_at`` wins.
    """
    if events.empty:
        return events.copy()
    ev = events.copy()
    ev["person_norm"] = ev["person_norm"].fillna("")
    ev["txn_class"] = ev["txn_class"].fillna("other")
    ev["acq_from"] = pd.to_datetime(ev["acq_from"], errors="coerce")
    ev["known_at"] = pd.to_datetime(ev["known_at"], errors="coerce")
    ev["_quality_rank"] = np.where(
        ev["known_at_quality"].eq("published") & ev["known_at"].notna(), 0, 1)
    ev = ev.sort_values(["_quality_rank", "known_at", "source"]).drop_duplicates(
        subset=["entity_id", "person_norm", "qty", "acq_from", "txn_class"], keep="first")
    ev = ev.drop(columns=["_quality_rank"]).sort_values(
        ["entity_id", "known_at", "source", "source_id"]).reset_index(drop=True)
    return ev


def first_session_on_or_after(known_at: pd.Series, sessions: pd.DatetimeIndex) -> pd.Series:
    """First trading session at/after each ``known_at`` under the session-close rule.

    An event counts at a signal date D only if its ``known_at_utc`` is at or
    before 15:30 IST on D. Published at/before 15:30 IST: effective the
    first session on/after that IST day. Published after 15:30 IST: defer
    one calendar day, then the first session on/after that (so an event at
    16:00 IST on a month-end is excluded that month-end and included at the
    next signal date). Exactly 15:30 IST counts the same day.
    """
    ist = known_at + IST_OFFSET
    ist_day = ist.dt.normalize()
    after_close = ist > (ist_day + SESSION_CLOSE_IST)
    candidate = ist_day.where(~after_close.fillna(False), ist_day + pd.Timedelta(days=1))
    pos = np.searchsorted(sessions.values, candidate.values, side="left")
    out = pd.Series(pd.NaT, index=known_at.index, dtype="datetime64[ns]")
    valid = pos < len(sessions)
    out.loc[valid] = sessions.values[pos[valid]]
    return out


# --------------------------------------------------------------------------- #
# Snapshot loaders (read-only; tables read by name for the W1 rebuild)
# --------------------------------------------------------------------------- #
def load_windows_and_entities(con) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Symbol->ISIN windows (both mapping tables) and ISIN->entity."""
    wins = []
    for sql in (
        "SELECT symbol, isin, first_date, last_date FROM nse_symbol_isin",
        "SELECT symbol, isin, first_date, last_date FROM symbol_isin_history",
    ):
        try:
            wins.append(con.execute(sql).df())
        except Exception:
            pass
    windows = pd.concat(wins, ignore_index=True).dropna(subset=["symbol", "isin"])
    windows["first_date"] = pd.to_datetime(windows["first_date"], errors="coerce")
    windows["last_date"] = pd.to_datetime(windows["last_date"], errors="coerce")
    windows = windows.groupby(["symbol", "isin"], as_index=False).agg(
        first_date=("first_date", "min"), last_date=("last_date", "max"))
    entities = con.execute(isin_entity_windows_sql(con)).df()
    return windows, entities


def load_sessions(con) -> pd.DatetimeIndex:
    days = con.execute("SELECT DISTINCT date FROM px_daily ORDER BY 1").df()
    return pd.DatetimeIndex(pd.to_datetime(days["date"])).sort_values()


def _num(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def load_nse_insider(con, windows, entities) -> pd.DataFrame:
    """NSE/BSE PIT rows as carried in ``nse_insider`` (known_at_utc is published)."""
    raw = con.execute("""
        SELECT did, pid, symbol, acquirer_name, person_category, transaction_type,
               acquisition_mode, securities_qty, securities_value,
               before_shares, before_pct, acq_from, acq_to, known_at_utc
        FROM nse_insider WHERE known_at_utc IS NOT NULL
    """).df()
    raw["source"] = "nse_insider"
    raw["source_id"] = raw["did"].astype(str)
    raw["known_at"] = pd.to_datetime(raw["known_at_utc"], errors="coerce")
    raw["known_at_quality"] = "published"
    raw["known_day"] = (raw["known_at"] + IST_OFFSET).dt.normalize()
    raw["idx"] = np.arange(len(raw))
    raw = map_symbol_to_entity(raw, windows, entities)
    raw = raw.dropna(subset=["entity_id"])
    out = pd.DataFrame({
        "entity_id": raw["entity_id"], "isin": raw["isin"], "symbol_src": raw["symbol"],
        "person": raw["acquirer_name"], "person_norm": raw["acquirer_name"].map(norm_person),
        "person_group": raw["person_category"].map(classify_person),
        "txn_class": [classify_txn(t, m) for t, m in zip(raw["transaction_type"], raw["acquisition_mode"])],
        "qty": _num(raw["securities_qty"]), "value_inr": _num(raw["securities_value"]),
        "before_shares": _num(raw["before_shares"]), "before_pct": _num(raw["before_pct"]),
        "acq_from": pd.to_datetime(raw["acq_from"], errors="coerce"),
        "acq_to": pd.to_datetime(raw["acq_to"], errors="coerce"),
        "known_at": raw["known_at"], "known_at_quality": raw["known_at_quality"],
        "source": raw["source"], "source_id": raw["source_id"],
    })
    return out[EVENT_COLUMNS]


_PIT_CONCEPTS = {
    "NameOfThePerson": "person", "CategoryOfPerson": "person_category",
    "SecuritiesAcquiredOrDisposedTransactionType": "transaction_type",
    "ModeOfAcquisitionOrDisposal": "acquisition_mode",
    "SecuritiesAcquiredOrDisposedNumberOfSecurity": "qty",
    "SecuritiesAcquiredOrDisposedValueOfSecurity": "value_inr",
    "SecuritiesHeldPriorToAcquisitionOrDisposalNumberOfSecurity": "before_shares",
    "SecuritiesHeldPriorToAcquisitionOrDisposalPercentageOfShareholding": "before_pct",
    "DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyFromDate": "acq_from",
    "DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyToDate": "acq_to",
}


def load_pit_xbrl(con, entities) -> pd.DataFrame:
    """NSE PIT XBRL: one event per Disclosure context of the latest revision.

    ``known_at`` is the kept filing's ``known_at_utc`` (broadcast/disseminated;
    the snapshot already resolves it). Revised values were not public before
    the revision, so the revision time is the PIT-correct known time.
    Derivative contexts (BuyNumberOfUnits etc, no security count) are skipped.
    """
    filings = con.execute("""
        SELECT app_id, symbol, prev_app_id, xml_url, broadcast_at, disseminated_at,
               known_at_utc, submission_type FROM nse_pit_filings
    """).df()
    keep = latest_revision_app_ids(filings)
    filings = filings[filings["app_id"].astype(str).isin(keep)].copy()
    filings["xml_file"] = filings["xml_url"].astype(str).str.rsplit("/", n=1).str[-1]
    filing_by_file = filings.set_index("xml_file")
    facts = con.execute(
        "SELECT xml_file, context_id, concept, value FROM nse_pit_xbrl_facts").df()
    facts = facts[facts["xml_file"].isin(set(filing_by_file.index))]
    piv = facts[facts["concept"].isin([*_PIT_CONCEPTS, "ISINCode", "Symbol"])].copy()
    piv["field"] = piv["concept"].map(_PIT_CONCEPTS).fillna(piv["concept"])
    wide = piv.pivot_table(index=["xml_file", "context_id"], columns="field",
                           values="value", aggfunc="first").reset_index()
    isin_main = (wide[wide["context_id"].eq("MainI")]
                 .set_index("xml_file")["ISINCode"].to_dict()) if "ISINCode" in wide else {}
    ev = wide[wide["context_id"].str.startswith("Disclosure")].copy()
    ev = ev[ev["qty"].notna() & ev["person"].notna()]
    ev["isin"] = ev["xml_file"].map(isin_main)
    ev["known_at"] = pd.to_datetime(
        ev["xml_file"].map(filing_by_file["known_at_utc"].to_dict()), errors="coerce")
    ev["app_id"] = ev["xml_file"].map(filing_by_file["app_id"].to_dict()).astype(str)
    # Time-aware (T-307 r3): segment whose window holds the filing IST day; no fan-out.
    ev["_ist_day"] = ist_date(ev["known_at"])
    ev = _attach_entity_df(ev, _windows_from_map(entities), isin_col="isin",
                           day_col="_ist_day", how="inner")
    out = pd.DataFrame({
        "entity_id": ev["entity_id"], "isin": ev["isin"],
        "symbol_src": ev["xml_file"].map(filing_by_file["symbol"].to_dict()),
        "person": ev["person"], "person_norm": ev["person"].map(norm_person),
        "person_group": ev["person_category"].map(classify_person) if "person_category" in ev else "other",
        "txn_class": [classify_txn(t, m) for t, m in zip(
            ev.get("transaction_type", ""), ev.get("acquisition_mode", ""))],
        "qty": _num(ev["qty"]), "value_inr": _num(ev["value_inr"]),
        "before_shares": _num(ev.get("before_shares")), "before_pct": _num(ev.get("before_pct")),
        "acq_from": pd.to_datetime(ev["acq_from"], errors="coerce"),
        "acq_to": pd.to_datetime(ev["acq_to"], errors="coerce"),
        "known_at": ev["known_at"], "known_at_quality": "published",
        "source": "nse_pit_xbrl", "source_id": ev["app_id"] + "/" + ev["context_id"].astype(str),
    })
    return out[EVENT_COLUMNS]


_BSE_KEYS = {
    "person": "Name(s) of the promoter and/or persons in promoter group",
    "qty": "Shares acquired / disposed(No. of shares)",
    "value_inr": "Shares acquired / disposed(Value of Security)",
    "before_shares": "Shares held prior to acquisition / disposal(No. of shares)",
    "before_pct": "Shares held prior to acquisition / disposal(% of total equity share capital of TC)",
    "txn_raw": "Shares acquired / disposed(Transaction type (Acquisition/ Disposal / Pledge / Revocation / Invocation ))",
    "mode": "Mode of Acquisition/Disposal",
    "acq_date": "Date of credit/debit of shares in depository account/ transfer of physical shares",
    "promoter_flag": "Promoter / Non-Promoter",
}


def _bse_shard_end(file_name: str) -> pd.Timestamp:
    """Shard end date (…_YYYY-MM-DD.csv) as 23:59 IST -> UTC naive."""
    m = re.search(r"_(\d{4}-\d{2}-\d{2})\.csv$", str(file_name))
    if not m:
        return pd.NaT
    end_ist = pd.Timestamp(m.group(1)) + pd.Timedelta(hours=23, minutes=59)
    return end_ist - IST_OFFSET


def parse_bse_acq_date(values: pd.Series) -> pd.Series:
    """BSE depository credit/debit date in the formats the snapshot holds.

    ``M/D/YYYY h:mm:ss AM`` (US, 85% of rows) and ``DD-MM-YYYY HH:MM:SS``
    (day first, 15%: 2018-19 and some 2021-22 shards). A bare dateutil parse
    reads the dashed form month first and swapped 9,284 of 26,732 rows in
    truth_2026-12-10, which broke the BSE/NSE duplicate key. Each format is
    parsed explicitly; anything else falls back to day-first, as
    ``silo_holdings.parse_date_mixed`` does.
    """
    s = values.astype("string").str.strip()
    out = pd.to_datetime(s, format="%m/%d/%Y %I:%M:%S %p", errors="coerce")
    for fmt in ("%d-%m-%Y %H:%M:%S", "%d-%m-%Y", "%d-%b-%Y"):
        miss = out.isna()
        if not miss.any():
            break
        out[miss] = pd.to_datetime(s[miss], format=fmt, errors="coerce")
    miss = out.isna() & s.notna()
    if miss.any():
        out[miss] = pd.to_datetime(s[miss], errors="coerce", dayfirst=True, format="mixed")
    return out


def load_bse_insider(con, entities) -> pd.DataFrame:
    """BSE promoter disclosures from ``bse_insider.raw_json``.

    The snapshot's BSE rows carry no published/disseminated time
    (``known_at_utc`` is NULL on all rows in truth_2026-12-08) and the JSON
    holds only the credit/debit (trade) date. ``known_at`` therefore falls
    back to the shard end date (23:59 IST on the last date in the shard
    file's ``YYYY-MM-DD_YYYY-MM-DD.csv`` range; every shard in this snapshot
    is a calendar month, so that date is the month-end), flagged
    ``known_at_quality='shard_fallback'``. That fallback is NOT a guaranteed
    upper bound on the true publication time: 523 deduped events kept a BSE
    shard row over a published NSE/XBRL duplicate because the shard time
    was earlier than the true publication (117 of them market trades).
    ``dedupe_events`` therefore always prefers a real
    published row over a shard-fallback row; BSE-only rows still carry the
    shard time.
    """
    raw = con.execute("SELECT file, line_no, isin, person, raw_json FROM bse_insider").df()
    parsed = pd.json_normalize(raw["raw_json"].map(lambda s: json.loads(s) if isinstance(s, str) else {}))
    for ours, theirs in _BSE_KEYS.items():
        raw[ours] = parsed[theirs] if theirs in parsed else np.nan
    # Time-aware (T-307 r3): segment whose window holds the depository credit date
    # (the only date these rows carry); no fan-out onto both segments.
    raw["_acq"] = parse_bse_acq_date(raw["acq_date"])
    raw = _attach_entity_df(raw, _windows_from_map(entities), isin_col="isin",
                            day_col="_acq", how="inner")
    def txn(row):
        t = str(row.get("txn_raw") or "")
        mode = str(row.get("mode") or "")
        if t == "Creation":
            return classify_txn("Pledge", "Pledge Creation")
        if t == "Release":
            return classify_txn("Pledge Revoke", "Revokation of Pledge")
        if t == "Invocation":
            return classify_txn("Pledge Invoke", "Invocation of pledge")
        return classify_txn(t, mode)
    acq = raw["_acq"]
    out = pd.DataFrame({
        "entity_id": raw["entity_id"], "isin": raw["isin"], "symbol_src": np.nan,
        "person": raw["person"], "person_norm": raw["person"].map(norm_person),
        "person_group": np.where(raw["promoter_flag"].astype(str).str.lower().eq("promoter"),
                                 "promoter", "other"),
        "txn_class": [txn(r) for _, r in raw.iterrows()],
        "qty": _num(raw["qty"]), "value_inr": _num(raw["value_inr"]),
        "before_shares": _num(raw["before_shares"]), "before_pct": _num(raw["before_pct"]),
        "acq_from": acq, "acq_to": acq,
        "known_at": raw["file"].map(_bse_shard_end),
        "known_at_quality": "shard_fallback", "source": "bse_insider",
        "source_id": raw["file"].astype(str) + ":" + raw["line_no"].astype(str),
    })
    return out[EVENT_COLUMNS]


# --------------------------------------------------------------------------- #
# Monthly features
# --------------------------------------------------------------------------- #
BASE_FEATURE_COLUMNS = [
    "entity_id", "date",
    "insider_net_to_mcap", "insider_net_1m_to_mcap", "insider_net_3m_to_mcap",
    "insider_net_6m_to_mcap", "promoter_net_1m_to_mcap", "promoter_net_3m_to_mcap",
    "promoter_net_6m_to_mcap", "nonprom_dir_kmp_net_1m_to_mcap",
    "nonprom_dir_kmp_net_3m_to_mcap", "nonprom_dir_kmp_net_6m_to_mcap",
    "n_buyers_3m", "n_buyers_6m", "n_market_events_6m", "buy_to_prior_holding_3m",
    "cluster_buy_flag", "promoter_net_selling_6m_to_mcap", "promoter_sell_veto_6m",
    "days_since_last_buy", "esop_buy_6m_to_mcap", "pledge_create_6m_to_mcap",
    "nonmarket_net_6m_to_mcap", "has_insider_event_6m",
]

# Every market-cap ratio (all ``*_to_mcap`` columns). Missing/invalid market
# cap -> NaN for these (never 0.0); counts and flags stay 0/False.
RATIO_FEATURES = [c for c in BASE_FEATURE_COLUMNS if c.endswith("_to_mcap")]
CLIP_FEATURES = [f"{c}_clip" for c in RATIO_FEATURES]
FEATURE_COLUMNS = BASE_FEATURE_COLUMNS + CLIP_FEATURES

INSIDER_WARNINGS = [
    "Raw *_to_mcap ratios can be extreme: the worst row is INE284S "
    "(insider_net_6m_to_mcap reaches about -2945 in early 2024), driven by a "
    "single source sell value of Rs 5.499e13 (5.498689e13 in nse_insider, "
    "SJS / Evergraph Holdings, acq_from 2023-08-22) divided by a normal "
    "market cap of about Rs 2.13e10 at 2023-08-31 — a huge source value, "
    "not a tiny market cap. Books must use the <feature>_clip columns "
    "(winsorised to [-1, 1]) or apply their own guard; do not feed the raw "
    "ratio columns into a book unguarded."
]


def build_monthly_features(events: pd.DataFrame, panel: pd.DataFrame,
                           sessions: pd.DatetimeIndex) -> pd.DataFrame:
    """Month-end features for every (entity_id, date) row of ``panel``.

    ``panel`` needs ``entity_id, date, mcap``. Windows use the event's
    effective date (see ``first_session_on_or_after``: ``known_at`` at or
    before 15:30 IST counts that session, after 15:30 IST the next): an
    event counts at signal date D iff ``D - months < effective <= D`` —
    strictly point-in-time. Market-cap ratios are 0.0 when no qualifying
    event falls in the window and the market cap is known, and NaN when the
    market cap is missing/invalid (counts and flags stay 0/False);
    ``n_market_events_6m``/``has_insider_event_6m`` distinguish
    "no trades" from "no coverage". ``insider_net_to_mcap`` is the 3-month
    all-insider column under the old panel's name. Every ratio also gets a
    ``<feature>_clip`` companion winsorised to [-1, 1]; raw columns are kept.
    """
    ev = events.copy()
    ev["known_at"] = pd.to_datetime(ev["known_at"], errors="coerce")
    ev = ev.dropna(subset=["known_at"])
    ev["effective"] = first_session_on_or_after(ev["known_at"], sessions)
    ev = ev.dropna(subset=["effective"])
    ev["signed_market"] = np.where(ev["txn_class"].isin(["market_buy", "market_sell"]),
                                  [signed_value(t, v) for t, v in zip(ev["txn_class"], ev["value_inr"])], 0.0)
    ev["signed_market"] = pd.to_numeric(ev["signed_market"], errors="coerce").fillna(0.0)
    ev["is_buy"] = ev["txn_class"].eq("market_buy")
    ev["is_promoter"] = ev["person_group"].isin(PROMOTER_GROUPS)
    ev["is_dir_kmp"] = ev["person_group"].isin(DIRECTOR_KMP_GROUPS) & ~ev["is_promoter"]
    ev["buy_to_prior"] = np.where(ev["is_buy"] & _num(ev["before_shares"]).gt(0),
                                  _num(ev["qty"]) / _num(ev["before_shares"]), 0.0)
    ev["esop_buy_val"] = np.where(ev["txn_class"].eq("esop_buy"), _num(ev["value_inr"]).fillna(0.0), 0.0)
    ev["pledge_create_val"] = np.where(ev["txn_class"].eq("pledge_create"),
                                       _num(ev["value_inr"]).fillna(0.0), 0.0)
    ev["nonmarket_signed"] = np.where(
        ev["txn_class"].isin(["offmarket_buy", "offmarket_sell", "gift_buy", "gift_sell",
                              "interse_buy", "interse_sell"]),
        [signed_value(t, v) for t, v in zip(ev["txn_class"], ev["value_inr"])], 0.0)
    ev["nonmarket_signed"] = pd.to_numeric(ev["nonmarket_signed"], errors="coerce").fillna(0.0)
    ev["person_code"] = pd.factorize(ev["person_norm"].fillna(""))[0]

    by_entity = {eid: g.sort_values("effective") for eid, g in ev.groupby("entity_id")}
    panel = panel.copy()
    panel["date"] = pd.to_datetime(panel["date"])
    rows = []
    for eid, grp in panel.groupby("entity_id", sort=False):
        g = by_entity.get(eid)
        dates = grp["date"].to_numpy(dtype="datetime64[ns]")
        rec = {"entity_id": eid, "date": grp["date"]}
        if g is None:
            mcaps_none = (pd.to_numeric(grp["mcap"], errors="coerce") if "mcap" in grp
                          else pd.Series(np.nan, index=grp.index))
            mcap_ok = (mcaps_none.notna() & (mcaps_none > 0)).to_numpy()
            for c in BASE_FEATURE_COLUMNS[2:]:
                if c in RATIO_FEATURES:
                    rec[c] = np.where(mcap_ok, 0.0, np.nan)
                elif c.startswith("n_"):
                    rec[c] = 0
                elif c.startswith(("cluster", "promoter_sell_veto", "has_")):
                    rec[c] = False
                elif c == "days_since_last_buy":
                    rec[c] = np.nan
                else:
                    rec[c] = 0.0
            rows.append(pd.DataFrame(rec))
            continue
        eff = g["effective"].to_numpy(dtype="datetime64[ns]")
        def window(m_end, months):
            lo = np.datetime64(pd.Timestamp(m_end) - pd.DateOffset(months=months))
            return np.searchsorted(eff, lo, side="right"), np.searchsorted(eff, np.datetime64(m_end), side="right")
        def csum(vals):
            return np.concatenate([[0.0], np.cumsum(vals)])
        cs_all, cs_prom, cs_dir = csum(g["signed_market"].to_numpy()), csum(
            np.where(g["is_promoter"], g["signed_market"], 0.0)), csum(
            np.where(g["is_dir_kmp"], g["signed_market"], 0.0))
        cs_prior, cs_esop, cs_pledge, cs_nonm = (csum(g[c].to_numpy(float)) for c in
                                                 ("buy_to_prior", "esop_buy_val", "pledge_create_val", "nonmarket_signed"))
        buy_eff = eff[g["is_buy"].to_numpy()]
        buy_person = g.loc[g["is_buy"], "person_code"].to_numpy()
        is_mkt = g["txn_class"].isin(["market_buy", "market_sell"]).to_numpy()
        cols = {c: [] for c in BASE_FEATURE_COLUMNS[2:]}
        mcaps = grp["mcap"].to_numpy() if "mcap" in grp else np.full(len(grp), np.nan)
        for d, mc_raw in zip(dates, mcaps):
            mc = float(mc_raw) if pd.notna(mc_raw) and float(mc_raw) > 0 else np.nan
            def ratio(v):
                return v / mc if mc == mc else np.nan
            vals = {}
            for months in (1, 3, 6):
                a, b = window(d, months)
                vals[f"insider_net_{months}m_to_mcap"] = ratio(cs_all[b] - cs_all[a])
                vals[f"promoter_net_{months}m_to_mcap"] = ratio(cs_prom[b] - cs_prom[a])
                vals[f"nonprom_dir_kmp_net_{months}m_to_mcap"] = ratio(cs_dir[b] - cs_dir[a])
                if months == 3:
                    vals["buy_to_prior_holding_3m"] = float(cs_prior[b] - cs_prior[a])
                if months == 6:
                    vals["n_market_events_6m"] = int(is_mkt[a:b].sum())
                    vals["esop_buy_6m_to_mcap"] = ratio(cs_esop[b] - cs_esop[a])
                    vals["pledge_create_6m_to_mcap"] = ratio(cs_pledge[b] - cs_pledge[a])
                    vals["nonmarket_net_6m_to_mcap"] = ratio(cs_nonm[b] - cs_nonm[a])
                    vals["has_insider_event_6m"] = bool(b > a)
                    prom6 = cs_prom[b] - cs_prom[a]
                    vals["promoter_net_selling_6m_to_mcap"] = ratio(max(-prom6, 0.0))
                    vals["promoter_sell_veto_6m"] = bool(prom6 < 0)
            for months, key in ((3, "n_buyers_3m"), (6, "n_buyers_6m")):
                sel = (buy_eff > np.datetime64(pd.Timestamp(d) - pd.DateOffset(months=months))) & (buy_eff <= np.datetime64(d))
                vals[key] = int(len(set(buy_person[sel].tolist())))
            a30 = np.searchsorted(buy_eff, np.datetime64(pd.Timestamp(d) - pd.DateOffset(days=30)), side="right")
            b30 = np.searchsorted(buy_eff, np.datetime64(d), side="right")
            vals["cluster_buy_flag"] = bool(len(set(buy_person[a30:b30].tolist())) >= 3)
            vals["days_since_last_buy"] = (float((pd.Timestamp(d) - pd.Timestamp(buy_eff[b30 - 1])).days)
                                           if b30 > 0 else np.nan)
            vals["insider_net_to_mcap"] = vals["insider_net_3m_to_mcap"]
            for c in BASE_FEATURE_COLUMNS[2:]:
                cols[c].append(vals.get(c, np.nan))
        rec.update(cols)
        rows.append(pd.DataFrame(rec))
    out = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=BASE_FEATURE_COLUMNS)
    out["date"] = pd.to_datetime(out["date"])
    for c in RATIO_FEATURES:
        out[f"{c}_clip"] = out[c].clip(lower=-1.0, upper=1.0)
    return out.sort_values(["entity_id", "date"]).reset_index(drop=True)[FEATURE_COLUMNS]


# --------------------------------------------------------------------------- #
# Assembly: events, coverage, old-vs-new, signal check
# --------------------------------------------------------------------------- #
def build_events(snapshot: str | Path) -> tuple[pd.DataFrame, dict]:
    """Load all sources from the snapshot (read-only) and deduplicate."""
    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        windows, entities = load_windows_and_entities(con)
        parts, stats = [], {}
        for name, fn in (("nse_insider", lambda: load_nse_insider(con, windows, entities)),
                         ("nse_pit_xbrl", lambda: load_pit_xbrl(con, entities)),
                         ("bse_insider", lambda: load_bse_insider(con, entities))):
            try:
                part = fn()
            except Exception as exc:  # missing/unparsable table: report, keep going
                stats[name] = {"error": repr(exc)[:300], "rows_loaded": 0}
                continue
            stats[name] = {"rows_loaded": int(len(part)),
                           "known_at_min": str(part["known_at"].min()) if len(part) else None,
                           "known_at_max": str(part["known_at"].max()) if len(part) else None,
                           "companies": int(part["entity_id"].nunique()) if len(part) else 0}
            parts.append(part)
        sessions = load_sessions(con)
    finally:
        con.close()
    events = dedupe_events(pd.concat(parts, ignore_index=True)) if parts else pd.DataFrame(columns=EVENT_COLUMNS)
    stats["sessions"] = {"n": int(len(sessions)),
                         "first": str(sessions.min()) if len(sessions) else None,
                         "last": str(sessions.max()) if len(sessions) else None}
    stats["events_after_dedupe"] = int(len(events))
    return events, stats


def coverage_report(events: pd.DataFrame, features: pd.DataFrame, load_stats: dict) -> dict:
    """By-year and by-source coverage plus the continuity verdict."""
    ev = events.copy()
    ev["known_at"] = pd.to_datetime(ev["known_at"], errors="coerce")
    by_year, by_source = {}, {}
    if len(ev):
        ev["year"] = ev["known_at"].dt.year
        for y, g in ev.groupby("year"):
            by_year[str(int(y))] = {"events": int(len(g)),
                                    "companies": int(g["entity_id"].nunique())}
        for s, g in ev.groupby("source"):
            by_source[str(s)] = {"events": int(len(g)), "companies": int(g["entity_id"].nunique()),
                                 "known_at_min": str(g["known_at"].min()),
                                 "known_at_max": str(g["known_at"].max()),
                                 "quality": sorted(g["known_at_quality"].dropna().unique().tolist())}
    share = {}
    if len(features):
        f = features.copy()
        f["year"] = pd.to_datetime(f["date"]).dt.year
        for y, g in f.groupby("year"):
            share[str(int(y))] = {"month_ends": int(len(g)),
                                  "share_with_event_6m": float(g["has_insider_event_6m"].mean()),
                                  "share_mcap_known": float(g["insider_net_3m_to_mcap"].notna().mean())}
    ends = {s: v.get("known_at_max") for s, v in by_source.items()}
    return {"load_stats": load_stats, "by_year": by_year, "by_source": by_source,
            "feature_share_by_year": share, "source_known_at_max": ends,
            "published_sources": {s: v for s, v in ends.items() if s != "bse_insider"},
            "warnings": INSIDER_WARNINGS,
            "ratio_features": RATIO_FEATURES, "clip_features": CLIP_FEATURES,
            "bse_note": ("bse_insider has no published time in the snapshot "
                         "(known_at_utc NULL); shard month-end fallback, "
                         "used only for BSE-only rows — a published duplicate "
                         "always wins in dedupe, even when the shard time is "
                         "earlier than the true publication.")}


def compare_with_old(features: pd.DataFrame, panel: pd.DataFrame) -> dict:
    """Correlation by year vs panel ``insider_net_to_mcap``; filled-where-blank."""
    if "insider_net_to_mcap" not in panel or features.empty:
        return {}
    old = panel[["entity_id", "date", "insider_net_to_mcap"]].rename(
        columns={"insider_net_to_mcap": "old_insider_net_to_mcap"})
    m = features.merge(old, on=["entity_id", "date"], how="inner")
    m["year"] = pd.to_datetime(m["date"]).dt.year
    out = {}
    for y, g in m.groupby("year"):
        both = g.dropna(subset=["old_insider_net_to_mcap", "insider_net_3m_to_mcap"])
        corr = float(both["old_insider_net_to_mcap"].corr(both["insider_net_3m_to_mcap"],
                                                          method="spearman")) if len(both) > 10 else None
        out[str(int(y))] = {
            "rows": int(len(g)), "old_nonnull": int(g["old_insider_net_to_mcap"].notna().sum()),
            "spearman_corr": corr,
            "old_blank_new_nonzero": int(((g["old_insider_net_to_mcap"].isna())
                                           & (g["insider_net_3m_to_mcap"].fillna(0) != 0)).sum()),
            "old_blank_any_new_event": int(((g["old_insider_net_to_mcap"].isna())
                                             & (g["has_insider_event_6m"])).sum()),
        }
    return out


def signal_check(features: pd.DataFrame, panel: pd.DataFrame) -> dict:
    """Mean per-month Spearman rank corr of each feature with next 6/12m excess return.

    ``ret_ex_6m``/``ret_ex_12m`` are targets only. Labelled signal discovery,
    not a book result. Splits: 2021-2023 and 2024-2025.
    """
    # Base features only: the *_clip companions are winsorised copies of the
    # raw ratios, not separate signals, so they are not scored here.
    cols = [c for c in BASE_FEATURE_COLUMNS[2:]
            if c not in ("promoter_sell_veto_6m", "cluster_buy_flag", "has_insider_event_6m")]
    keep = ["entity_id", "date", *[c for c in ("ret_ex_6m", "ret_ex_12m") if c in panel]]
    m = features.merge(panel[keep], on=["entity_id", "date"], how="inner")
    m["year"] = pd.to_datetime(m["date"]).dt.year
    out = {}
    for label, years in (("2021-2023", (2021, 2022, 2023)), ("2024-2025", (2024, 2025))):
        sub = m[m["year"].isin(years)]
        per = {}
        for feat in cols:
            for tgt in ("ret_ex_6m", "ret_ex_12m"):
                if tgt not in sub:
                    continue
                cors = []
                for _, g in sub.groupby("date"):
                    gg = g.dropna(subset=[feat, tgt])
                    if len(gg) >= 20 and gg[feat].nunique() > 1:
                        cors.append(gg[feat].corr(gg[tgt], method="spearman"))
                per[f"{feat}__{tgt}"] = {"mean_monthly_spearman": float(np.nanmean(cors)) if cors else None,
                                         "months": int(len(cors))}
        out[label] = per
    out["_label"] = "signal discovery, not a book result"
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def write_features_parquet(features: pd.DataFrame, path: Path,
                           warnings: list[str] | None = None) -> None:
    """Write parquet with the extreme-ratio warnings in the file metadata."""
    warns = INSIDER_WARNINGS if warnings is None else warnings
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        features.to_parquet(path, index=False)
        return
    table = pa.Table.from_pandas(features, preserve_index=False)
    meta = dict(table.schema.metadata or {})
    payload = json.dumps(warns).encode("utf-8")
    meta[b"insider_features_warnings"] = payload
    meta[b"warnings"] = payload
    table = table.replace_schema_metadata(meta)
    pq.write_table(table, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--snapshot", required=True, help="DuckDB snapshot (explicit; no default)")
    ap.add_argument("--panel", default="D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet")
    ap.add_argument("--out-dir", default="D:/RealityEngine/w3/features")
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--overwrite", action="store_true",
                    help="replace an existing output (default: write once, refuse)")
    args = ap.parse_args(argv)

    snap = Path(args.snapshot)
    if not snap.exists():
        print(f"snapshot not found: {snap}", file=sys.stderr)
        return 2
    panel = pd.read_parquet(args.panel)
    panel["date"] = pd.to_datetime(panel["date"])
    if args.start:
        panel = panel[panel["date"] >= pd.Timestamp(args.start)]
    if args.end:
        panel = panel[panel["date"] <= pd.Timestamp(args.end)]
    if "mcap" not in panel:
        panel["mcap"] = np.nan

    events, load_stats = build_events(snap)
    print(f"events after dedupe: {len(events):,}")
    for name, st in load_stats.items():
        print(f"  {name}: {st}")

    con = duckdb.connect(str(snap), read_only=True)
    try:
        sessions = load_sessions(con)
    finally:
        con.close()
    features = build_monthly_features(events, panel[["entity_id", "date", "mcap"]], sessions)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = snap.stem
    out_path = out_dir / f"insider_features_{stem}.parquet"
    cov_path = out_dir / f"insider_features_{stem}_coverage.json"
    if out_path.exists() and not args.overwrite:
        print(f"refusing to overwrite existing output (written once): {out_path}", file=sys.stderr)
        return 3
    # Build both outputs to temp files in the same folder, then replace —
    # a failed run leaves the previous outputs untouched.
    tmp = out_path.with_name(f"{out_path.stem}.tmp.parquet")
    cov_tmp = cov_path.with_name(f"{cov_path.stem}.tmp.json")
    write_features_parquet(features, tmp)

    report = coverage_report(events, features, load_stats)
    report["snapshot"] = str(snap)
    report["panel"] = args.panel
    report["output"] = str(out_path)
    report["rows"] = int(len(features))
    report["old_vs_new"] = compare_with_old(features, panel)
    report["signal_check"] = signal_check(features, panel)
    cov_tmp.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    tmp.replace(out_path)
    cov_tmp.replace(cov_path)
    print(f"wrote {out_path} ({len(features):,} rows)")
    print(f"wrote {cov_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
