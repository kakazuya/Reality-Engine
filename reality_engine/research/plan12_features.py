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

Price hygiene (Plan 12 amendments, 10 Dec 2026, ``TRIAL_SYNTHESIS.md``):
a feature value is NaN when, inside that feature's own lookback window
of price observations, (a) any observation-to-observation adjusted
return is above +900% or below -90%, (b) any gap between consecutive
observations exceeds 60 calendar days, (c') any ``cum_price_factor``
change has no ``corp_action`` ex-date within 3 sessions either side of
the change (sessions = snapshot market calendar; the change is dated
at the first observation carrying the new factor), or (d) any
``corp_action`` row of kind consolidation, split or bonus with a null
``factor`` has its ex-date inside the window (amendment 2 correction:
dividends/rights/restructures with null ``factor`` do not trip).
Windows (observation indices relative to the last
observation on/before the panel date): ``mom_12_1`` [t-252, t-21],
``neg_vol_252`` [t-252, t], ``high52_prox`` [t-251, t]; transitions are
those strictly inside the window. Rows with fewer than 252 observations
apply the rules to the observations available (windows clamped at the
series start). ``deliv_shift_20_120``, ``deal_net_63_to_adv`` and
``sast_net_126`` use the 252-observation price window ending at the
panel date. The output also carries ``px_hygiene_fail`` (true when
(a)/(b)/(c')/(d) trips on that 252 window). ``sast_net_126`` is float64
because hygiene can make it NaN.

Loads start 2014-01-01 (``HISTORY_FLOOR``): widened so sparse names
with >=253 observations since 2014-01-01 get values, and never reading
price/delivery/factor rows before 2014-01-01.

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
    "px_hygiene_fail",
]
SIGNAL_FEATURES = FEATURE_COLUMNS[2:8]
PRICE_FEATURES = ["mom_12_1", "neg_vol_252", "high52_prox"]

HISTORY_FLOOR = pd.Timestamp("2014-01-01")  # no price/delivery/factor reads before this
PRICE_BATCH_ENTITIES = 600

HYGIENE_RETURN_UP = 9.0     # (a) single adjusted return above +900%
HYGIENE_RETURN_DOWN = -0.90  # (a) single adjusted return below -90%
HYGIENE_MAX_GAP_DAYS = 60   # (b) gap between consecutive observations
HYGIENE_CORP_PROXIMITY = 3  # (c') corp ex-date within 3 sessions either side of a factor change
HYGIENE_WINDOW_OBS = 252    # 252-session price window for px_hygiene_fail / S4-S6
RULE_D_KINDS = {"consolidation", "split", "bonus"}  # (d) kinds whose null factor trips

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


def history_start(panel_min) -> pd.Timestamp:
    """First date read for price/delivery/factor loads (widened lookback).

    Always ``HISTORY_FLOOR`` (2014-01-01) for any panel starting on/after
    it: wider than the old panel-relative windows (1200/800 days before
    the first panel date missed sparse names on the recent panel), and
    never before the floor.
    """
    pm = pd.Timestamp(panel_min)
    return HISTORY_FLOOR if pm >= HISTORY_FLOOR else pm


def _hygiene_prefixes(dates_arr, prices_arr, factors_arr, cal_arr, corp_sess_pos):
    """Per-transition flag prefix sums for one cleaned price series.

    Flag arrays are indexed by the later observation of each consecutive
    pair (index 0 always 0). Returns (big_ret_csum, gap_csum, unexp_fac_csum)
    where csum[k] sums flags at indices <= k, so transitions strictly
    inside obs window [s, e] sum to csum[e] - csum[s]. The factor flag is
    the (c') unexplained change: factor differs from the previous
    observation and no corp ex-date session position lies within
    ``HYGIENE_CORP_PROXIMITY`` sessions of this observation's position.
    """
    n = len(prices_arr)
    big = np.zeros(n, dtype=np.int64)
    gap = np.zeros(n, dtype=np.int64)
    fac = np.zeros(n, dtype=np.int64)
    if n > 1:
        prev_p = prices_arr[:-1]
        ret = prices_arr[1:] / prev_p - 1.0
        big[1:] = ((ret > HYGIENE_RETURN_UP) | (ret < HYGIENE_RETURN_DOWN)).astype(np.int64)
        gap_days = (dates_arr[1:] - dates_arr[:-1]).astype("timedelta64[D]").astype(np.int64)
        gap[1:] = (gap_days > HYGIENE_MAX_GAP_DAYS).astype(np.int64)
        if factors_arr is not None:
            f_prev = factors_arr[:-1]
            f_cur = factors_arr[1:]
            chg = np.isfinite(f_prev) & np.isfinite(f_cur) & (f_cur != f_prev)
            if bool(chg.any()):
                obs_pos = np.searchsorted(cal_arr, dates_arr, side="left")
                corp_pos = (np.asarray(corp_sess_pos, dtype=np.int64)
                            if corp_sess_pos is not None else np.array([], dtype=np.int64))
                chg_idx = np.where(chg)[0] + 1
                if len(corp_pos):
                    lo = obs_pos[chg_idx] - HYGIENE_CORP_PROXIMITY
                    hi = obs_pos[chg_idx] + HYGIENE_CORP_PROXIMITY
                    idx = np.searchsorted(corp_pos, lo, side="left")
                    has = (idx < len(corp_pos)) & (corp_pos[np.minimum(idx, len(corp_pos) - 1)] <= hi)
                else:
                    has = np.zeros(len(chg_idx), dtype=bool)
                fac[chg_idx[~has]] = 1
    return np.cumsum(big), np.cumsum(gap), np.cumsum(fac)


def _window_hygiene_fail(prefixes, dates_arr, corp_null_vals, starts, ends) -> np.ndarray:
    """Hygiene fail per window [start, end] (obs indices, inclusive).

    Fails when transitions strictly inside the window trip (a), (b) or
    (c'), or when (d) trips: a null-factor corp_action ex-date lies in
    [dates[start], dates[end]]. Windows with end < 0 or start > end are
    False. Starts are clamped to >= 0 by the caller, so rows with fewer
    than 252 observations apply the rules to the observations available.
    """
    big_cs, gap_cs, fac_cs = prefixes
    starts = np.asarray(starts, dtype=np.int64)
    ends = np.asarray(ends, dtype=np.int64)
    out = np.zeros(len(ends), dtype=bool)
    ok = (ends >= 0) & (starts <= ends) & (ends < len(dates_arr))
    if not bool(ok.any()):
        return out
    s_ok = np.maximum(starts[ok], 0)
    e_ok = ends[ok]
    big = big_cs[e_ok] - big_cs[s_ok]
    gap = gap_cs[e_ok] - gap_cs[s_ok]
    fac = fac_cs[e_ok] - fac_cs[s_ok]
    fail = (big > 0) | (gap > 0) | (fac > 0)
    corp = (np.asarray(corp_null_vals, dtype="datetime64[ns]")
            if corp_null_vals is not None else np.array([], dtype="datetime64[ns]"))
    if len(corp):
        lo = dates_arr[s_ok]
        hi = dates_arr[e_ok]
        idx = np.searchsorted(corp, lo, side="left")
        has_null = (idx < len(corp)) & (corp[np.minimum(idx, len(corp) - 1)] <= hi)
        fail = fail | has_null
    out[ok] = fail
    return out


def apply_hygiene_mask(frame: pd.DataFrame) -> pd.DataFrame:
    """Set S4-S6 to NaN where ``px_hygiene_fail`` is true (252-window rule)."""
    if "px_hygiene_fail" not in frame.columns:
        return frame
    bad = frame["px_hygiene_fail"].fillna(False).astype(bool).to_numpy()
    for c in ("deliv_shift_20_120", "deal_net_63_to_adv", "sast_net_126"):
        if c in frame.columns:
            frame.loc[bad, c] = np.nan
    return frame


def price_feature_values(dates, prices, panel_dates, factors=None,
                         corp_dates=None, corp_null_dates=None,
                         sessions=None) -> pd.DataFrame:
    """``mom_12_1`` / ``neg_vol_252`` / ``high52_prox`` for one entity.

    ``dates``/``prices`` are the entity's available adjusted-price sessions
    (any order; non-positive or non-finite prices dropped); ``factors``,
    when given, is ``cum_price_factor`` aligned with ``dates``/``prices``
    before cleaning; ``corp_dates`` are all the entity's corp_action
    ex-dates (for (c') proximity) and ``corp_null_dates`` the rule-(d)
    subset (consolidation/split/bonus with null ``factor``);
    ``sessions`` is the market calendar for
    (c') session distances (defaults to the entity's own observation
    dates). ``panel_dates`` are the signal dates. Returns one row per
    panel date (input order kept in the ``date`` column; dates must be
    unique per entity) plus ``px_hygiene_fail`` on the 252-observation
    window ending at the last observation on/before each panel date.
    Full windows are required for values: momentum/volatility need 253
    observations (252 returns), the 52-week proximity needs 252; shorter
    history is NaN, never padded. Hygiene (Plan 12 amendments) NaNs a
    feature when its own window trips (a)/(b)/(c')/(d); rows with fewer
    than 252 observations apply the rules to the observations available
    (windows clamped at the series start). See module docstring.
    """
    panel_dates = pd.DatetimeIndex(pd.to_datetime(panel_dates))
    fac_arr = (None if factors is None else
               pd.to_numeric(pd.Series(factors), errors="coerce").to_numpy(dtype=np.float64))
    # Align-clean in one pass so price and factor stay paired.
    dts = pd.DatetimeIndex(pd.to_datetime(pd.Series(dates), errors="coerce"))
    pxs = pd.to_numeric(pd.Series(prices), errors="coerce").to_numpy(dtype=np.float64)
    facs = (np.full(len(pxs), np.nan, dtype=np.float64) if fac_arr is None else fac_arr)
    keep = np.asarray(dts.notna(), dtype=bool) & np.isfinite(pxs) & (pxs > 0)
    order = np.argsort(dts.values[keep], kind="mergesort")
    dts_k = dts.values[keep][order]
    pxs_k = pxs[keep][order]
    facs_k = facs[keep][order]
    if len(dts_k):
        last = np.ones(len(dts_k), dtype=bool)
        last[:-1] = dts_k[1:] != dts_k[:-1]
        dts_k, pxs_k, facs_k = dts_k[last], pxs_k[last], facs_k[last]
    out = pd.DataFrame({"date": panel_dates})
    if len(dts_k) == 0:
        for c in PRICE_FEATURES:
            out[c] = np.nan
        out["px_hygiene_fail"] = False
        return out
    s = pd.Series(pxs_k, index=pd.DatetimeIndex(dts_k))
    rets = s.pct_change()
    feats = pd.DataFrame({
        "mom_12_1": s.shift(21) / s.shift(252) - 1.0,
        "neg_vol_252": -rets.rolling(252).std(ddof=1),
        "high52_prox": s / s.rolling(252).max(),
    }, index=s.index)
    for c in PRICE_FEATURES:
        out[c] = _asof_values(feats[c], panel_dates)
    dates_arr = s.index.values.astype("datetime64[ns]")
    pos = np.searchsorted(dates_arr, panel_dates.values, side="right") - 1
    cal_arr = dates_arr
    if sessions is not None and len(sessions):
        cal_arr = pd.DatetimeIndex(pd.to_datetime(sessions)).sort_values().values.astype("datetime64[ns]")
    corp_arr = (pd.DatetimeIndex(pd.to_datetime(corp_dates, errors="coerce")).dropna().sort_values()
                if corp_dates is not None else pd.DatetimeIndex([]))
    corp_sess_pos = (np.searchsorted(cal_arr, corp_arr.values.astype("datetime64[ns]"), side="left")
                     if len(corp_arr) else np.array([], dtype=np.int64))
    prefixes = _hygiene_prefixes(dates_arr, pxs_k, facs_k, cal_arr, corp_sess_pos)
    null_arr = (pd.DatetimeIndex(pd.to_datetime(corp_null_dates, errors="coerce")).dropna().sort_values()
                if corp_null_dates is not None else pd.DatetimeIndex([]))
    corp_null_vals = (null_arr.values.astype("datetime64[ns]")
                      if len(null_arr) else np.array([], dtype="datetime64[ns]"))
    windows = {
        "mom_12_1": (np.maximum(pos - 252, 0), pos - 21),
        "neg_vol_252": (np.maximum(pos - 252, 0), pos),
        "high52_prox": (np.maximum(pos - (HYGIENE_WINDOW_OBS - 1), 0), pos),
        "px_hygiene_fail": (np.maximum(pos - (HYGIENE_WINDOW_OBS - 1), 0), pos),
    }
    for c, (st, en) in windows.items():
        fail = _window_hygiene_fail(prefixes, dates_arr, corp_null_vals, st, en)
        if c == "px_hygiene_fail":
            out[c] = fail & (pos >= 0)
        else:
            out.loc[fail, c] = np.nan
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
    """Market calendar: distinct ``px_daily`` dates from HISTORY_FLOOR."""
    days = con.execute(
        "SELECT DISTINCT date FROM px_daily WHERE date >= CAST(? AS DATE) ORDER BY 1",
        [HISTORY_FLOOR.strftime("%Y-%m-%d")]).df()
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


def load_factor_frame(con, entities: list, start: str, end: str) -> pd.DataFrame:
    """``cum_price_factor`` per (entity, date), NSE row preferred (loader rule)."""
    if not entities:
        return pd.DataFrame(columns=["entity_id", "date", "cum_price_factor"])
    con.register("_p12_fac_ent", pd.DataFrame({"entity_id": sorted(set(entities))}))
    try:
        return con.execute(
            """WITH px AS (
                 SELECT p.entity_id, CAST(p.date AS DATE) AS date, p.cum_price_factor,
                        row_number() OVER (PARTITION BY p.entity_id, p.date
                                           ORDER BY (p.exch = 'NSE') DESC) AS rn
                 FROM px_daily p
                 JOIN _p12_fac_ent e ON p.entity_id = e.entity_id
                 WHERE p.date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
               )
               SELECT entity_id, date, cum_price_factor FROM px WHERE rn = 1
               ORDER BY entity_id, date""",
            [start, end]).df()
    finally:
        con.unregister("_p12_fac_ent")


def rule_d_row(kind, factor_value) -> bool:
    """True when a corp_action row trips rule (d) (amendment 2 correction).

    Kind is consolidation, split or bonus (case-insensitive) and the
    ``factor`` value is null/missing. Dividends, rights and restructures
    never trip (d) — their null ``factor`` is by design (dividends are
    carried by ``div_factor``/``tr_factor``).
    """
    if kind is None or str(kind).strip().lower() not in RULE_D_KINDS:
        return False
    if factor_value is None:
        return True
    try:
        return bool(pd.isna(factor_value))
    except (TypeError, ValueError):
        return False


def load_corp_actions(con, entities: list) -> dict:
    """Per entity: (all corp ex-dates, rule-(d) corp ex-dates).

    Panel entities only, ex-dates from HISTORY_FLOOR. Rule-(d) rows are
    :func:`rule_d_row` rows: kind consolidation/split/bonus with a null
    ``corp_action.factor``.
    """
    if not entities:
        return {}
    con.register("_p12_corp_ent", pd.DataFrame({"entity_id": sorted(set(entities))}))
    try:
        d = con.execute(
            """SELECT c.entity_id, CAST(c.ex_date AS DATE) AS ex_date, c.kind, c.factor
               FROM corp_action c
               JOIN _p12_corp_ent e ON c.entity_id = e.entity_id
               WHERE c.ex_date >= CAST(? AS TIMESTAMP)
               ORDER BY c.entity_id, c.ex_date""",
            [HISTORY_FLOOR.strftime("%Y-%m-%d")]).df()
    finally:
        con.unregister("_p12_corp_ent")
    out: dict = {}
    if len(d):
        d["ex_date"] = pd.to_datetime(d["ex_date"], errors="coerce").dt.normalize()
        d = d.dropna(subset=["ex_date"])
        kinds = d["kind"] if "kind" in d.columns else pd.Series([None] * len(d), index=d.index)
        facs = d["factor"] if "factor" in d.columns else pd.Series([None] * len(d), index=d.index)
        d["_rule_d"] = [rule_d_row(k, f) for k, f in zip(kinds, facs)]
        for eid, grp in d.groupby("entity_id", sort=False):
            all_dates = pd.DatetimeIndex(sorted(grp["ex_date"].unique()))
            null_dates = pd.DatetimeIndex(sorted(grp.loc[grp["_rule_d"], "ex_date"].unique()))
            out[str(eid)] = (all_dates, null_dates)
    return out


def load_price_features(con, entities: list, panel_by_entity: dict,
                        sessions: pd.DatetimeIndex, corp_by_entity: dict | None = None) -> pd.DataFrame:
    """S1-S3 for chunked panel entities via factor_loop's own price loader.

    Prices are ``tr_close`` from ``fb.load_daily_market_from_duckdb`` (the
    ``COALESCE(tr_close, adj_close, close)`` series ``factor_loop`` puts in
    its close matrix), NSE row preferred per entity-date by that loader.
    Loads start at ``history_start`` (2014-01-01). ``cum_price_factor``
    comes from a matching px_daily query (same dedupe rule/date range).
    """
    empty = pd.DataFrame(columns=["entity_id", "date", *PRICE_FEATURES, "px_hygiene_fail"])
    if not entities:
        return empty
    corp_by_entity = corp_by_entity or {}
    all_dates = [d for ds in panel_by_entity.values() for d in ds]
    start = history_start(min(all_dates)).strftime("%Y-%m-%d")
    end = max(all_dates).strftime("%Y-%m-%d")
    daily = fb.load_daily_market_from_duckdb(con, list(entities), start=start, end=end)
    if daily is None or daily.empty:
        return empty
    daily = daily.copy()
    daily["adj_price"] = pd.to_numeric(daily["tr_close"], errors="coerce")
    if "adj_close" in daily.columns:
        daily["adj_price"] = daily["adj_price"].fillna(
            pd.to_numeric(daily["adj_close"], errors="coerce"))
    daily["date"] = pd.to_datetime(daily["date"])
    daily["entity_id"] = daily["entity_id"].astype(str)
    fac = load_factor_frame(con, list(entities), start, end)
    if fac is not None and len(fac):
        fac = fac.copy()
        fac["date"] = pd.to_datetime(fac["date"])
        fac["entity_id"] = fac["entity_id"].astype(str)
        daily = daily.merge(fac, on=["entity_id", "date"], how="left")
    if "cum_price_factor" not in daily.columns:
        daily["cum_price_factor"] = np.nan
    parts = []
    for eid, grp in daily.groupby("entity_id", sort=False):
        pdates = panel_by_entity.get(str(eid))
        if pdates is None or len(pdates) == 0:
            continue
        corp_all, corp_null = corp_by_entity.get(str(eid), (None, None))
        f = price_feature_values(grp["date"], grp["adj_price"],
                                 pd.DatetimeIndex(pdates),
                                 factors=grp["cum_price_factor"],
                                 corp_dates=corp_all, corp_null_dates=corp_null,
                                 sessions=sessions)
        f.insert(0, "entity_id", str(eid))
        parts.append(f)
    if not parts:
        return empty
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
            "FROM nse_deals WHERE CAST(date AS DATE) >= CAST(? AS DATE)",
            [HISTORY_FLOOR.strftime("%Y-%m-%d")]).df()
    else:
        raw = con.execute(
            "SELECT date, deal_type, sc_code, buy_sell, quantity, price, known_at_utc "
            "FROM bse_deals WHERE CAST(date AS DATE) >= CAST(? AS DATE)",
            [HISTORY_FLOOR.strftime("%Y-%m-%d")]).df()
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
    """Per period: share non-null + min/median/max, and px_hygiene_fail count."""
    out: dict = {}
    kdate = pd.to_datetime(keys["date"])
    for label, lo, hi in COVERAGE_PERIODS:
        in_period = (kdate >= pd.Timestamp(lo)) & (kdate <= pd.Timestamp(hi))
        denom = int(in_period.sum())
        fdate = pd.to_datetime(features["date"])
        sub = features[(fdate >= pd.Timestamp(lo)) & (fdate <= pd.Timestamp(hi))]
        per_feat = {}
        for c in SIGNAL_FEATURES:
            vals = pd.to_numeric(sub[c], errors="coerce") if c in sub else pd.Series(dtype=float)
            nn = vals.dropna()
            per_feat[c] = {
                "share_nonnull": float(len(nn) / denom) if denom else None,
                "n_nonnull": int(len(nn)),
                "min": float(nn.min()) if len(nn) else None,
                "median": float(nn.median()) if len(nn) else None,
                "max": float(nn.max()) if len(nn) else None,
            }
        if "px_hygiene_fail" in sub.columns:
            hyg = sub["px_hygiene_fail"].fillna(False).astype(bool)
            n_true = int(hyg.sum())
        else:
            n_true = 0
        hyg_info = {
            "n_true": n_true,
            "n_false": int(denom - n_true) if denom else 0,
            "share_true": float(n_true / denom) if denom else None,
            "panel_entity_months": denom,
        }
        out[label] = {"panel_entity_months": denom, "features": per_feat,
                      "px_hygiene_fail": hyg_info}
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
        stats["history_start"] = str(history_start(keys["date"].min()))
        corp_by_entity = load_corp_actions(con, panel_entities)
        stats["corp_action_entities"] = int(len(corp_by_entity))
        stats["corp_action_rows"] = int(sum(len(v[0]) for v in corp_by_entity.values()))
        stats["corp_rule_d_rows"] = int(sum(len(v[1]) for v in corp_by_entity.values()))
        stats["corp_null_factor_rows"] = stats["corp_rule_d_rows"]
        # S1-S3: chunked price loads (factor_loop's loader, tr_close series).
        price_parts = []
        for i in range(0, len(panel_entities), PRICE_BATCH_ENTITIES):
            chunk = panel_entities[i:i + PRICE_BATCH_ENTITIES]
            sub_by = {e: panel_by_entity[e] for e in chunk}
            part = load_price_features(con, chunk, sub_by, sessions, corp_by_entity)
            if not part.empty:
                price_parts.append(part)
        price_feats = (pd.concat(price_parts, ignore_index=True) if price_parts
                       else pd.DataFrame(columns=["entity_id", "date", *PRICE_FEATURES,
                                                  "px_hygiene_fail"]))
        stats["price_feature_rows"] = int(len(price_feats))
        # S4: NSE EQ delivery (loads widened to HISTORY_FLOOR).
        d_start = history_start(keys["date"].min())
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
    out["sast_net_126"] = out["sast_net_126"].fillna(0.0).round().astype(np.float64)
    if "px_hygiene_fail" not in out.columns:
        out["px_hygiene_fail"] = False
    out["px_hygiene_fail"] = out["px_hygiene_fail"].fillna(False).astype(bool)
    out = apply_hygiene_mask(out)
    for c in SIGNAL_FEATURES:
        out[c] = pd.to_numeric(out[c], errors="coerce").astype(np.float64)
    stats["px_hygiene_fail_true_rows"] = int(out["px_hygiene_fail"].sum())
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
        hyg = per.get("px_hygiene_fail", {})
        hyg_share = hyg.get("share_true")
        print(f"  {label}: panel={per['panel_entity_months']} shares={shares} "
              f"px_hygiene_fail={hyg.get('n_true')} "
              f"({round(hyg_share, 4) if hyg_share is not None else None})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
