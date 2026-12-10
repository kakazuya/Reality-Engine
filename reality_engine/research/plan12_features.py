"""Plan 12 extra features (W3, pre-registered in ``docs/research/TRIAL_SYNTHESIS.md``).

Builds the six non-fundamental signals S1-S6 as one parquet keyed
``(entity_id, date)`` over exactly the panel's month-end rows, for use with
``factor_loop --extra-feature`` (written values are point-in-time as of the
row's panel date; ``factor_loop.pit_join_features`` matches them on ``date``):

- ``mom_12_1``: adjusted-price return from t-252 to t-21 sessions.
- ``neg_vol_252``: minus the sample standard deviation of daily simple
  adjusted returns over the last 252 returns (low volatility scores high).
- ``high52_prox``: adjusted price at t divided by its maximum over the
  last 252 sessions including t.
- ``deliv_shift_20_120``: mean NSE ``delivery_pct`` (``px_nse``, series EQ)
  over the last 20 sessions minus the mean over the last 120.
- ``deal_net_63_to_adv``: (BULK + BLOCK buy value minus sell value from
  ``nse_deals`` by symbol and ``bse_deals`` by ``sc_code``, both mapped to
  ``entity_id`` through the snapshot's ``nse_symbol_isin`` /
  ``bse_code_isin`` validity windows and ``isin_entity``) over 63 sessions,
  divided by ``63 * adv_20d`` taken from the panel row.
- ``sast_net_126``: count of NSE SAST acquisition disclosures minus
  disposal disclosures over 126 sessions (``nse_sast.sale_or_acq`` mapping
  in :func:`sast_sign`).

Sessions for the price/delivery features count the entity's own available
observations (rows with a finite positive price / delivery value), the
convention of ``factor_weights`` momentum/volatility; the signal at panel
date D uses the last observation on or before D. Sessions for the
deal/SAST windows count market sessions on the snapshot ``px_daily``
calendar: a row counts at D when its known day (IST date of
``known_at_utc``, else the trade date) lies in the last N sessions
including D and is on or before D.

Adjusted prices are ``tr_close`` as loaded by
``forward_backtest.load_daily_market_from_duckdb`` — the series
``factor_loop`` itself trades on (its SQL already falls back
``tr_close -> adj_close -> close`` per row; no re-implemented adjustment).

The snapshot is opened read-only. This builder runs no trial.

Blind period (ruling 10 Dec 2026): 2010-01-01..2015-12-31 data may be read
only as warm-up lookback for panel dates from 2016 on. The holdout build
passes ``--min-date 2016-01-01`` so no feature row is written before 2016.

Usage:
    python -m reality_engine.research.plan12_features \
        --snapshot <truth_*.duckdb> --panel <panel.parquet> \
        --out <features.parquet> [--coverage <coverage.json>] \
        [--min-date 2016-01-01]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.research import forward_backtest as fb

IST_OFFSET = pd.Timedelta(hours=5, minutes=30)

FEATURE_COLUMNS = [
    "entity_id", "date", "mom_12_1", "neg_vol_252", "high52_prox",
    "deliv_shift_20_120", "deal_net_63_to_adv", "sast_net_126",
]
PRICE_FEATURES = ["mom_12_1", "neg_vol_252", "high52_prox"]

PRICE_HISTORY_DAYS = 1200  # calendar days loaded before the first panel date
DELIVERY_HISTORY_DAYS = 800
PRICE_BATCH_ENTITIES = 600

DEAL_WINDOW = 63
SAST_WINDOW = 126
DELIVERY_SHORT = 20
DELIVERY_LONG = 120

COVERAGE_PERIODS = (
    ("2016-07..2020-12", "2016-07-01", "2020-12-31"),
    ("2021-23", "2021-01-01", "2023-12-31"),
    ("2024-25", "2024-01-01", "2025-12-31"),
)


# --------------------------------------------------------------------------- #
# Pure helpers (synthetic-testable, no DB)
# --------------------------------------------------------------------------- #
def sast_sign(value) -> int:
    """Sign of an ``nse_sast.sale_or_acq`` label: +1 acquisition, -1 disposal.

    Observed labels (both snapshots, identical): ``Acquisition`` (31,101),
    ``Sale`` (17,292), ``Both`` (1,767), ``Disposal`` (1,330), ``Others``
    (961), plus typos ``Acqisition`` (2) and ``sale`` (1). Mapping, applied
    case-insensitively: starts with "acq" -> +1 (covers the typo);
    "sale"/"disposal" (or prefixed forms) -> -1; ``Both`` and ``Others``
    -> 0 (a both-ways disclosure nets to zero and an ``Others`` row has no
    known direction, so neither is counted in the net).
    """
    s = str(value or "").strip().lower()
    if s.startswith("acq"):
        return 1
    if s.startswith("sale") or s.startswith("dispos"):
        return -1
    return 0


def deal_sign(buy_sell) -> int:
    """+1 for BUY, -1 for SELL (``buy_sell`` in nse_deals/bse_deals), else 0."""
    s = str(buy_sell or "").strip().upper()
    if s == "BUY":
        return 1
    if s == "SELL":
        return -1
    return 0


def signed_deal_value(quantity, price, buy_sell) -> float:
    """Signed traded value (Rs) of one bulk/block deal row; NaN if unpriced."""
    sign = deal_sign(buy_sell)
    if sign == 0:
        return 0.0
    qty = pd.to_numeric(pd.Series([quantity]), errors="coerce").iloc[0]
    px = pd.to_numeric(pd.Series([price]), errors="coerce").iloc[0]
    if qty is None or px is None or not np.isfinite(qty) or not np.isfinite(px):
        return np.nan
    return float(sign * qty * px)


def known_days(known_at_utc: pd.Series, fallback_date: pd.Series | None = None) -> pd.Series:
    """IST calendar day of each knowledge time (trade-date fallback).

    ``known_at_utc`` is a naive UTC timestamp; its IST date is what counts
    for "known on or before the panel date". Rows with no knowledge time
    fall back to the (already IST) trade date when one is given.
    """
    k = pd.to_datetime(known_at_utc, errors="coerce")
    day = (k + IST_OFFSET).dt.normalize()
    if fallback_date is not None:
        fb_day = pd.to_datetime(fallback_date, errors="coerce").dt.normalize()
        day = day.fillna(fb_day)
    return day


def _clean_series(dates, values) -> pd.Series:
    """One entity's series: finite positive values, sorted, last row per date."""
    s = pd.Series(
        pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype=np.float64),
        index=pd.DatetimeIndex(pd.to_datetime(dates, errors="coerce")),
    )
    s = s[s.index.notna()]
    s = s[np.isfinite(s.to_numpy(dtype=np.float64)) & (s.to_numpy(dtype=np.float64) > 0)]
    s = s.sort_index(kind="mergesort")
    return s[~s.index.duplicated(keep="last")]


def _asof_values(series: pd.Series, panel_dates: pd.DatetimeIndex) -> np.ndarray:
    """Values of ``series`` at the last observation on or before each date."""
    out = np.full(len(panel_dates), np.nan, dtype=np.float64)
    if len(series) == 0 or len(panel_dates) == 0:
        return out
    pos = np.searchsorted(series.index.values, pd.DatetimeIndex(panel_dates).values,
                          side="right") - 1
    vals = series.to_numpy(dtype=np.float64)
    ok = pos >= 0
    out[ok] = vals[pos[ok]]
    return out


def price_feature_values(dates, prices, panel_dates) -> pd.DataFrame:
    """``mom_12_1`` / ``neg_vol_252`` / ``high52_prox`` for one entity.

    ``dates``/``prices`` are the entity's available adjusted-price sessions
    (any order; non-positive or non-finite prices dropped); ``panel_dates``
    are the signal dates. Returns one row per panel date (input order kept
    in the ``date`` column; dates must be unique per entity). Full windows
    are required: momentum/volatility need 253 observations (252 returns),
    the 52-week proximity needs 252; shorter history is NaN, never padded.
    """
    panel_dates = pd.DatetimeIndex(pd.to_datetime(panel_dates))
    s = _clean_series(dates, prices)
    if len(s) == 0:
        out = pd.DataFrame({"date": panel_dates})
        for c in PRICE_FEATURES:
            out[c] = np.nan
        return out
    rets = s.pct_change()
    feats = pd.DataFrame({
        "mom_12_1": s.shift(21) / s.shift(252) - 1.0,
        "neg_vol_252": -rets.rolling(252).std(ddof=1),
        "high52_prox": s / s.rolling(252).max(),
    }, index=s.index)
    out = pd.DataFrame({"date": panel_dates})
    for c in PRICE_FEATURES:
        out[c] = _asof_values(feats[c], panel_dates)
    return out


def delivery_feature_values(dates, values, panel_dates) -> pd.DataFrame:
    """``deliv_shift_20_120`` for one entity from its EQ delivery-% sessions."""
    panel_dates = pd.DatetimeIndex(pd.to_datetime(panel_dates))
    s = _clean_series(dates, values)
    if len(s) == 0:
        return pd.DataFrame({"date": panel_dates, "deliv_shift_20_120": np.nan})
    shift = s.rolling(DELIVERY_SHORT).mean() - s.rolling(DELIVERY_LONG).mean()
    return pd.DataFrame({
        "date": panel_dates,
        "deliv_shift_20_120": _asof_values(shift, panel_dates),
    })


def event_window_sums(known_days_arr, values, panel_dates, sessions, n_sessions: int) -> np.ndarray:
    """Sum of event ``values`` whose known day falls in the last N sessions.

    ``known_days_arr``/``values`` are one entity's events (any order);
    ``panel_dates`` the signal dates; ``sessions`` the sorted market
    calendar. An event counts at panel date D when its known day is on or
    before D and strictly after the session N sessions before D — i.e. in
    the last N sessions including D (partial windows before the calendar
    start include everything known). No event in window sums to 0.0.
    """
    panel_dates = pd.DatetimeIndex(pd.to_datetime(panel_dates))
    out = np.zeros(len(panel_dates), dtype=np.float64)
    if len(panel_dates) == 0:
        return out
    kd = pd.DatetimeIndex(pd.to_datetime(known_days_arr, errors="coerce"))
    vals = pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype=np.float64)
    keep = kd.notna() & np.isfinite(vals)
    if not bool(keep.any()):
        return out
    kd = kd[keep]
    vals = vals[keep]
    order = np.argsort(kd.values, kind="mergesort")
    kd_vals = kd.values[order]
    csum = np.concatenate([[0.0], np.cumsum(vals[order])])
    sess = pd.DatetimeIndex(pd.to_datetime(sessions)).sort_values()
    pos = np.searchsorted(sess.values, panel_dates.values, side="right") - 1
    start_idx = pos - int(n_sessions)
    start_day = np.full(len(panel_dates), np.datetime64("1900-01-01"), dtype="datetime64[ns]")
    has_start = (start_idx >= 0) & (pos >= 0)
    if bool(has_start.any()):
        start_day[has_start] = sess.values[start_idx[has_start]]
    lo = np.searchsorted(kd_vals, start_day, side="right")
    hi = np.searchsorted(kd_vals, panel_dates.values, side="right")
    return csum[hi] - csum[lo]


def map_keys_to_entity(rows: pd.DataFrame, key_col: str, windows: pd.DataFrame,
                       entities: pd.DataFrame, day_col: str = "known_day") -> pd.DataFrame:
    """Resolve rows (``key_col``, ``day_col``) -> ISIN via windows -> entity.

    A window row applies when the known day lies in ``[first_date,
    last_date]``; overlapping windows keep the latest ``last_date`` (the
    ``insider_features`` rule). ``windows`` needs ``key_col, isin,
    first_date, last_date``; ``entities`` needs ``isin, entity_id``.
    """
    if rows.empty:
        return rows.assign(isin=pd.Series(dtype=object),
                           entity_id=pd.Series(dtype=object))
    w = windows.copy()
    w["first_date"] = pd.to_datetime(w["first_date"], errors="coerce")
    w["last_date"] = pd.to_datetime(w["last_date"], errors="coerce")
    r = rows.copy()
    r["_idx"] = np.arange(len(r))
    r[day_col] = pd.to_datetime(r[day_col], errors="coerce")
    m = r.merge(w, on=key_col, how="left", suffixes=("", "_w"))
    ok = (m["first_date"].notna() & m["last_date"].notna()
          & (m[day_col] >= m["first_date"]) & (m[day_col] <= m["last_date"]))
    m = m[ok].sort_values(["_idx", "last_date", "isin"], kind="mergesort")
    m = m.drop_duplicates("_idx", keep="last")
    m = m.merge(entities, on="isin", how="left")
    return m.drop(columns=["_idx"])


# --------------------------------------------------------------------------- #
# Snapshot loaders (read-only; tables read by name for the W1 rebuild)
# --------------------------------------------------------------------------- #
def load_sessions(con) -> pd.DatetimeIndex:
    """Market calendar: distinct ``px_daily`` dates in the snapshot."""
    days = con.execute("SELECT DISTINCT date FROM px_daily ORDER BY 1").df()
    return pd.DatetimeIndex(pd.to_datetime(days["date"])).sort_values()


def load_windows_and_entities(con):
    """(NSE symbol windows, BSE code windows, ISIN -> entity) from the snapshot."""
    nse_w = con.execute(
        "SELECT symbol, isin, first_date, last_date FROM nse_symbol_isin").df()
    bse_w = con.execute(
        "SELECT sc_code, isin, first_date, last_date FROM bse_code_isin").df()
    bse_w["sc_code"] = bse_w["sc_code"].astype(str).str.strip()
    entities = con.execute("SELECT isin, entity_id FROM isin_entity").df()
    entities["isin"] = entities["isin"].astype(str).str.strip()
    entities["entity_id"] = entities["entity_id"].astype(str).str.strip()
    return nse_w, bse_w, entities


def load_price_features(con, entities: list, panel_by_entity: dict,
                        sessions: pd.DatetimeIndex) -> pd.DataFrame:
    """S1-S3 for chunked panel entities via factor_loop's own price loader.

    Prices are ``tr_close`` from ``fb.load_daily_market_from_duckdb`` (the
    ``COALESCE(tr_close, adj_close, close)`` series ``factor_loop`` puts in
    its close matrix), NSE row preferred per entity-date by that loader.
    """
    if not entities:
        return pd.DataFrame(columns=["entity_id", "date", *PRICE_FEATURES])
    all_dates = [d for ds in panel_by_entity.values() for d in ds]
    start = (min(all_dates) - pd.Timedelta(days=PRICE_HISTORY_DAYS)).strftime("%Y-%m-%d")
    end = max(all_dates).strftime("%Y-%m-%d")
    daily = fb.load_daily_market_from_duckdb(con, list(entities), start=start, end=end)
    if daily is None or daily.empty:
        return pd.DataFrame(columns=["entity_id", "date", *PRICE_FEATURES])
    daily = daily.copy()
    daily["adj_price"] = pd.to_numeric(daily["tr_close"], errors="coerce")
    if "adj_close" in daily.columns:
        daily["adj_price"] = daily["adj_price"].fillna(
            pd.to_numeric(daily["adj_close"], errors="coerce"))
    daily["date"] = pd.to_datetime(daily["date"])
    daily["entity_id"] = daily["entity_id"].astype(str)
    parts = []
    for eid, grp in daily.groupby("entity_id", sort=False):
        pdates = panel_by_entity.get(str(eid))
        if pdates is None or len(pdates) == 0:
            continue
        f = price_feature_values(grp["date"], grp["adj_price"],
                                 pd.DatetimeIndex(pdates))
        f.insert(0, "entity_id", str(eid))
        parts.append(f)
    if not parts:
        return pd.DataFrame(columns=["entity_id", "date", *PRICE_FEATURES])
    return pd.concat(parts, ignore_index=True)


def load_delivery(con, panel_entities: set, panel_isins: set,
                  nse_windows: pd.DataFrame, entities: pd.DataFrame,
                  start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """EQ ``delivery_pct`` per (entity, date) from ``px_nse``.

    Entity resolution per row, in order: the row's ISIN through
    ``isin_entity``; the stored ``px_nse.entity_id``; the symbol validity
    window on the row date. Only panel entities are kept.
    """
    cols = ["date", "symbol", "entity_id", "delivery_pct"]
    if not panel_entities and not panel_isins:
        return pd.DataFrame(columns=cols)
    con.register("_p12_ent", pd.DataFrame({"e": sorted(panel_entities)}))
    con.register("_p12_isin", pd.DataFrame({"i": sorted(panel_isins)}))
    try:
        d = con.execute(
            """SELECT date, symbol, isin, entity_id, delivery_pct FROM px_nse
               WHERE series = 'EQ' AND date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
                 AND (entity_id IN (SELECT e FROM _p12_ent)
                      OR isin IN (SELECT i FROM _p12_isin))""",
            [start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")],
        ).df()
    finally:
        con.unregister("_p12_ent")
        con.unregister("_p12_isin")
    if d.empty:
        return pd.DataFrame(columns=cols)
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    isin_map = dict(zip(entities["isin"].astype(str), entities["entity_id"].astype(str)))
    via_isin = d["isin"].astype(str).str.strip().map(isin_map)
    stored = d["entity_id"].astype(str).str.strip().where(d["entity_id"].notna(), np.nan)
    d["entity_id"] = via_isin.fillna(stored)
    miss = d["entity_id"].isna() & d["symbol"].notna()
    if bool(miss.any()):
        sub = d.loc[miss, ["symbol", "date"]].copy()
        sub["_pos"] = np.arange(len(sub))
        sub["known_day"] = sub["date"]
        mapped = map_keys_to_entity(sub, "symbol", nse_windows, entities)
        by_pos = dict(zip(mapped["_pos"].astype(int), mapped["entity_id"].astype(str)))
        d.loc[miss, "entity_id"] = [by_pos.get(i) for i in range(len(sub))]
    d["entity_id"] = d["entity_id"].astype(str).str.strip()
    d = d[d["entity_id"].isin(panel_entities)]
    d["delivery_pct"] = pd.to_numeric(d["delivery_pct"], errors="coerce")
    d = d[np.isfinite(d["delivery_pct"].to_numpy(dtype=np.float64))]
    d = d.sort_values(["entity_id", "date", "symbol"], kind="mergesort")
    d = d.drop_duplicates(["entity_id", "date"], keep="last")
    return d[cols].reset_index(drop=True)


def _load_deals_one(con, table: str, key_col: str, windows: pd.DataFrame,
                    entities: pd.DataFrame, panel_entities: set) -> tuple[pd.DataFrame, dict]:
    """Signed deal values (Rs) per mapped panel entity from one deals table."""
    if table == "nse_deals":
        raw = con.execute(
            "SELECT date, deal_type, symbol, buy_sell, quantity, price, known_at_utc "
            "FROM nse_deals").df()
    else:
        raw = con.execute(
            "SELECT date, deal_type, sc_code, buy_sell, quantity, price, known_at_utc "
            "FROM bse_deals").df()
        raw["sc_code"] = raw["sc_code"].astype(str).str.strip()
    stats = {"rows": int(len(raw)), "excluded_deal_type": 0, "unpriced": 0}
    if raw.empty:
        return pd.DataFrame(columns=["entity_id", "known_day", "signed_value"]), stats
    raw["deal_type"] = raw["deal_type"].astype(str).str.strip().str.upper()
    bad_type = ~raw["deal_type"].isin(["BULK", "BLOCK"])
    stats["excluded_deal_type"] = int(bad_type.sum())
    raw = raw[~bad_type].copy()
    raw["signed_value"] = [signed_deal_value(q, p, s) for q, p, s in
                           zip(raw["quantity"], raw["price"], raw["buy_sell"])]
    unpriced = ~np.isfinite(raw["signed_value"].to_numpy(dtype=np.float64))
    stats["unpriced"] = int(unpriced.sum())
    raw = raw[~unpriced].copy()
    if raw.empty:
        return pd.DataFrame(columns=["entity_id", "known_day", "signed_value"]), stats
    raw["known_day"] = known_days(raw["known_at_utc"], raw["date"])
    raw = raw[raw["known_day"].notna()].copy()
    mapped = map_keys_to_entity(raw, key_col, windows, entities)
    mapped = mapped[mapped["entity_id"].notna()].copy()
    mapped["entity_id"] = mapped["entity_id"].astype(str).str.strip()
    mapped = mapped[mapped["entity_id"].isin(panel_entities)]
    stats["mapped_rows"] = int(len(mapped))
    stats["entities"] = int(mapped["entity_id"].nunique()) if len(mapped) else 0
    return mapped[["entity_id", "known_day", "signed_value"]].reset_index(drop=True), stats


def load_sast(con, nse_windows: pd.DataFrame, entities: pd.DataFrame,
              panel_entities: set) -> tuple[pd.DataFrame, dict]:
    """Signed SAST disclosure counts (+1/-1/0) per mapped panel entity."""
    raw = con.execute(
        "SELECT symbol, sale_or_acq, known_at_utc, disseminated_at FROM nse_sast").df()
    stats = {"rows": int(len(raw))}
    if raw.empty:
        return pd.DataFrame(columns=["entity_id", "known_day", "sign"]), stats
    raw["sign"] = [sast_sign(v) for v in raw["sale_or_acq"]]
    by_sign = raw["sign"].value_counts().to_dict()
    stats["by_sign"] = {str(int(k)): int(v) for k, v in by_sign.items()}
    # Fallback knowledge time: disseminated_at is IST wall-clock text.
    known = pd.to_datetime(raw["known_at_utc"], errors="coerce")
    fb_time = pd.to_datetime(raw["disseminated_at"], errors="coerce") - IST_OFFSET
    known = known.fillna(fb_time)
    stats["known_at_missing_filled_by_disseminated"] = int(
        (pd.to_datetime(raw["known_at_utc"], errors="coerce").isna() & known.notna()).sum())
    raw["known_day"] = (known + IST_OFFSET).dt.normalize()
    stats["no_known_day"] = int(raw["known_day"].isna().sum())
    raw = raw[raw["known_day"].notna()].copy()
    mapped = map_keys_to_entity(raw, "symbol", nse_windows, entities)
    mapped = mapped[mapped["entity_id"].notna()].copy()
    mapped["entity_id"] = mapped["entity_id"].astype(str).str.strip()
    mapped = mapped[mapped["entity_id"].isin(panel_entities)]
    stats["mapped_rows"] = int(len(mapped))
    stats["entities"] = int(mapped["entity_id"].nunique()) if len(mapped) else 0
    return mapped[["entity_id", "known_day", "sign"]].reset_index(drop=True), stats


# --------------------------------------------------------------------------- #
# Assembly + coverage
# --------------------------------------------------------------------------- #
def coverage_table(features: pd.DataFrame, keys: pd.DataFrame) -> dict:
    """Per period: share of panel entity-months non-null + min/median/max."""
    out: dict = {}
    kdate = pd.to_datetime(keys["date"])
    for label, lo, hi in COVERAGE_PERIODS:
        in_period = (kdate >= pd.Timestamp(lo)) & (kdate <= pd.Timestamp(hi))
        denom = int(in_period.sum())
        fdate = pd.to_datetime(features["date"])
        sub = features[(fdate >= pd.Timestamp(lo)) & (fdate <= pd.Timestamp(hi))]
        per_feat = {}
        for c in FEATURE_COLUMNS[2:]:
            vals = pd.to_numeric(sub[c], errors="coerce") if c in sub else pd.Series(dtype=float)
            nn = vals.dropna()
            per_feat[c] = {
                "share_nonnull": float(len(nn) / denom) if denom else None,
                "n_nonnull": int(len(nn)),
                "min": float(nn.min()) if len(nn) else None,
                "median": float(nn.median()) if len(nn) else None,
                "max": float(nn.max()) if len(nn) else None,
            }
        out[label] = {"panel_entity_months": denom, "features": per_feat}
    return out


def filter_keys_min_date(keys: pd.DataFrame, min_date=None) -> pd.DataFrame:
    """Drop panel keys before ``min_date`` (blind-period guard; warm-up only)."""
    if min_date is None:
        return keys
    return keys[pd.to_datetime(keys["date"]) >= pd.Timestamp(min_date)].copy()


def build_features(snapshot: str | Path, panel_path: str | Path,
                   min_date=None) -> tuple[pd.DataFrame, dict]:
    """Build all six Plan 12 features over the panel rows (snapshot read-only)."""
    snapshot = Path(snapshot)
    panel_path = Path(panel_path)
    if not snapshot.exists():
        raise FileNotFoundError(f"snapshot not found: {snapshot}")
    if not panel_path.exists():
        raise FileNotFoundError(f"panel not found: {panel_path}")
    panel = pd.read_parquet(panel_path)
    for col in ("entity_id", "date", "adv_20d"):
        if col not in panel.columns:
            raise KeyError(f"panel lacks column {col!r} needed for Plan 12 features")
    keys = panel[["entity_id", "date", "adv_20d"]].copy()
    keys["entity_id"] = keys["entity_id"].astype(str).str.strip()
    keys["date"] = pd.to_datetime(keys["date"], errors="coerce").dt.normalize()
    n_bad_keys = int(keys["entity_id"].isna().sum() + keys["date"].isna().sum())
    keys = keys.dropna(subset=["entity_id", "date"])
    n_before_dedupe = len(keys)
    keys = keys.drop_duplicates(["entity_id", "date"], keep="first").reset_index(drop=True)
    n_before_min_date = len(keys)
    keys = filter_keys_min_date(keys, min_date).reset_index(drop=True)
    keys["adv_20d"] = pd.to_numeric(keys["adv_20d"], errors="coerce")
    panel_entities = sorted(keys["entity_id"].unique().tolist())
    panel_isins = set()
    if "isin" in panel.columns:
        panel_isins = set(panel["isin"].dropna().astype(str).str.strip().unique().tolist())
    panel_by_entity = {
        str(eid): pd.DatetimeIndex(sorted(g["date"].unique()))
        for eid, g in keys.groupby("entity_id", sort=False)
    }

    stats: dict = {"panel_rows": int(len(panel)), "key_rows": int(len(keys)),
                   "duplicate_keys_dropped": int(n_before_dedupe - n_before_min_date),
                   "before_min_date_dropped": int(n_before_min_date - len(keys)),
                   "min_date": str(min_date) if min_date is not None else None,
                   "bad_keys_dropped": n_bad_keys}
    con = fb.connect_duckdb_ro(snapshot)
    try:
        sessions = load_sessions(con)
        nse_w, bse_w, entities_map = load_windows_and_entities(con)
        stats["sessions"] = {"n": int(len(sessions)),
                             "first": str(sessions.min()) if len(sessions) else None,
                             "last": str(sessions.max()) if len(sessions) else None}
        # S1-S3: chunked price loads (factor_loop's loader, tr_close series).
        price_parts = []
        for i in range(0, len(panel_entities), PRICE_BATCH_ENTITIES):
            chunk = panel_entities[i:i + PRICE_BATCH_ENTITIES]
            sub_by = {e: panel_by_entity[e] for e in chunk}
            part = load_price_features(con, chunk, sub_by, sessions)
            if not part.empty:
                price_parts.append(part)
        price_feats = (pd.concat(price_parts, ignore_index=True) if price_parts
                       else pd.DataFrame(columns=["entity_id", "date", *PRICE_FEATURES]))
        stats["price_feature_rows"] = int(len(price_feats))
        # S4: NSE EQ delivery.
        d_start = keys["date"].min() - pd.Timedelta(days=DELIVERY_HISTORY_DAYS)
        d_end = keys["date"].max()
        delivery = load_delivery(con, set(panel_entities), panel_isins,
                                 nse_w, entities_map, d_start, d_end)
        stats["delivery_rows"] = int(len(delivery))
        stats["delivery_entities"] = int(delivery["entity_id"].nunique()) if len(delivery) else 0
        deliv_parts = []
        for eid, grp in delivery.groupby("entity_id", sort=False):
            pdates = panel_by_entity.get(str(eid))
            if pdates is None or len(pdates) == 0:
                continue
            f = delivery_feature_values(grp["date"], grp["delivery_pct"], pdates)
            f.insert(0, "entity_id", str(eid))
            deliv_parts.append(f)
        deliv_feats = (pd.concat(deliv_parts, ignore_index=True) if deliv_parts
                       else pd.DataFrame(columns=["entity_id", "date", "deliv_shift_20_120"]))
        stats["delivery_feature_rows"] = int(len(deliv_feats))
        # S5/S6: deals and SAST events mapped to panel entities.
        deals_nse, dn_stats = _load_deals_one(con, "nse_deals", "symbol",
                                              nse_w, entities_map, set(panel_entities))
        deals_bse, db_stats = _load_deals_one(con, "bse_deals", "sc_code",
                                              bse_w, entities_map, set(panel_entities))
        stats["deals_nse"] = dn_stats
        stats["deals_bse"] = db_stats
        deals = pd.concat([deals_nse, deals_bse], ignore_index=True)
        sast, sast_stats = load_sast(con, nse_w, entities_map, set(panel_entities))
        stats["sast"] = sast_stats
    finally:
        con.close()

    deals_by_entity = {str(e): g for e, g in deals.groupby("entity_id", sort=False)} if len(deals) else {}
    sast_by_entity = {str(e): g for e, g in sast.groupby("entity_id", sort=False)} if len(sast) else {}

    event_parts = []
    for eid, pdates in panel_by_entity.items():
        rec = {"entity_id": eid, "date": pdates}
        dg = deals_by_entity.get(eid)
        if dg is None:
            rec["deal_sum_63"] = np.zeros(len(pdates), dtype=np.float64)
        else:
            rec["deal_sum_63"] = event_window_sums(
                dg["known_day"], dg["signed_value"], pdates, sessions, DEAL_WINDOW)
        sg = sast_by_entity.get(eid)
        if sg is None:
            rec["sast_net_126"] = np.zeros(len(pdates), dtype=np.float64)
        else:
            rec["sast_net_126"] = event_window_sums(
                sg["known_day"], sg["sign"], pdates, sessions, SAST_WINDOW)
        event_parts.append(pd.DataFrame(rec))
    event_feats = pd.concat(event_parts, ignore_index=True) if event_parts else pd.DataFrame(
        columns=["entity_id", "date", "deal_sum_63", "sast_net_126"])

    out = keys.copy()
    out = out.merge(price_feats, on=["entity_id", "date"], how="left")
    out = out.merge(deliv_feats, on=["entity_id", "date"], how="left")
    out = out.merge(event_feats, on=["entity_id", "date"], how="left")
    adv = pd.to_numeric(out["adv_20d"], errors="coerce")
    denom = DEAL_WINDOW * adv.where(np.isfinite(adv) & (adv > 0))
    out["deal_net_63_to_adv"] = out["deal_sum_63"] / denom
    out["sast_net_126"] = out["sast_net_126"].fillna(0.0).round().astype(np.int64)
    for c in ("mom_12_1", "neg_vol_252", "high52_prox", "deliv_shift_20_120",
              "deal_net_63_to_adv"):
        out[c] = pd.to_numeric(out[c], errors="coerce").astype(np.float64)
    out = out[FEATURE_COLUMNS].copy()
    out["entity_id"] = out["entity_id"].astype(str)
    out["date"] = pd.to_datetime(out["date"]).astype("datetime64[us]")
    out = out.sort_values(["entity_id", "date"], kind="mergesort").reset_index(drop=True)

    report = {
        "snapshot": str(snapshot), "panel": str(panel_path),
        "rows": int(len(out)), "load_stats": stats,
        "periods": coverage_table(out, keys),
    }
    return out, report


def write_features_parquet(features: pd.DataFrame, path: Path, report: dict) -> None:
    """Write parquet with builder provenance in the file metadata."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        features.to_parquet(path, index=False)
        return
    table = pa.Table.from_pandas(features, preserve_index=False)
    meta = dict(table.schema.metadata or {})
    payload = json.dumps({
        "builder": "reality_engine.research.plan12_features",
        "snapshot": report.get("snapshot"), "panel": report.get("panel"),
        "definitions": "Plan 12 S1-S6 (docs/research/TRIAL_SYNTHESIS.md)",
    }).encode("utf-8")
    meta[b"plan12_builder"] = payload
    table = table.replace_schema_metadata(meta)
    pq.write_table(table, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--snapshot", required=True, help="DuckDB snapshot (explicit; no default)")
    ap.add_argument("--panel", required=True, help="Panel parquet (entity_id, date, adv_20d)")
    ap.add_argument("--out", required=True, help="Output features parquet")
    ap.add_argument("--coverage", default=None,
                    help="Coverage JSON path (default: <out-stem>_coverage.json)")
    ap.add_argument("--overwrite", action="store_true",
                    help="replace existing outputs (default: write once, refuse)")
    ap.add_argument("--min-date", default=None,
                    help="write no rows before this date (blind-period guard, "
                         "e.g. 2016-01-01 for the holdout; earlier data is "
                         "loaded only as warm-up lookback)")
    args = ap.parse_args(argv)

    out_path = Path(args.out)
    cov_path = (Path(args.coverage) if args.coverage
                else out_path.with_name(f"{out_path.stem}_coverage.json"))
    if not args.overwrite and (out_path.exists() or cov_path.exists()):
        print(f"refusing to overwrite existing output (written once): {out_path}, {cov_path}",
              file=sys.stderr)
        return 3
    features, report = build_features(args.snapshot, args.panel,
                                      min_date=args.min_date)
    report["output"] = str(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f"{out_path.stem}.tmp.parquet")
    cov_tmp = cov_path.with_name(f"{cov_path.stem}.tmp.json")
    write_features_parquet(features, tmp, report)
    cov_tmp.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    tmp.replace(out_path)
    cov_tmp.replace(cov_path)
    print(f"wrote {out_path} ({len(features):,} rows)")
    print(f"wrote {cov_path}")
    for label, per in report["periods"].items():
        shares = {c: (round(v["share_nonnull"], 4) if v["share_nonnull"] is not None else None)
                  for c, v in per["features"].items()}
        print(f"  {label}: panel={per['panel_entity_months']} shares={shares}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
