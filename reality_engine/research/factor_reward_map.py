"""Plan 13: pre-registered factor reward map.

Measures which of the six Plan 12 price/flow factors (S1-S6) the market
rewards at 1-month and 12-month horizons in each market state (FII/DII
flow sign over the previous 21 sessions x NIFTY 500 vs its 200-day mean),
and tests whether a state -> factor rule learned in one period beats a
fixed factor choice in the other period, in both directions.

Fixed by ``docs/research/FACTOR_REWARD_MAP.md`` (pre-registered
2026-12-10); no rule here may be changed after seeing a result.

Price convention (the factor-loop engine's): signal at the month-end
close on date T; entry at the NEXT session's total-return open; exit at
the total-return close ``h`` rows after the entry row in the entity's own
daily series (h = 21 or 252). Prices come from
``forward_backtest.load_daily_market_from_duckdb``: ``tr_open`` =
COALESCE(adj_open * cum_div_factor, tr_close, adj_close, close) and
``tr_close`` = COALESCE(tr_close, adj_close, close), read read-only from
the period's own snapshot. Forward return = exit / entry - 1. Outcomes
ending after 2025-12-31 are dropped (2026 untouched); no signal starts
before 2016-07-29. ``assert_no_blind_windows`` raises if any retained
outcome window touches 2010-01-01..2015-12-31, 2026-01-01 onward, or
2027-01-01..2027-06-30 (FACTOR_LOOP multi-regime rule 7).

CLI: ``python -m reality_engine.research.factor_reward_map run --out DIR``
"""
from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from reality_engine.research import forward_backtest as fb

FACTORS: Tuple[str, ...] = (
    "mom_12_1",
    "neg_vol_252",
    "high52_prox",
    "deliv_shift_20_120",
    "deal_net_63_to_adv",
    "sast_net_126",
)
HORIZONS: Dict[int, int] = {1: 21, 12: 252}
NW_LAG: Dict[int, int] = {1: 0, 12: 11}
MIN_SIGNAL_DATE = pd.Timestamp("2016-07-29")
MAX_OUTCOME_DATE = pd.Timestamp("2025-12-31")
COVERAGE_MIN = 0.60
MIN_CELL_MONTHS = 6
TREND_WINDOW = 200
FLOW_WINDOW = 21

DEFAULT_HOLDOUT_SNAPSHOT = Path(
    "C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/truth_2026-12-08.duckdb"
)
DEFAULT_TRUTH_SNAPSHOT = Path("D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb")
DEFAULT_HOLDOUT_PANEL = Path("D:/RealityEngine/w3/features/minimal_panel_2015_2020.parquet")
DEFAULT_TRUTH_PANEL = Path("D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet")
DEFAULT_HOLDOUT_FEATURES = Path("D:/RealityEngine/w3/features/plan12_features_holdout_2015_2020.parquet")
DEFAULT_TRUTH_FEATURES_GLOB = "D:/RealityEngine/w3/features/plan12_features_truth_2026-12-11*.parquet"
DEFAULT_INDEX_HISTORY = Path("D:/RealityEngine/w3/indices/index_history_2010_2026.parquet")

BLIND_INTERVALS: Tuple[Tuple[pd.Timestamp, pd.Timestamp], ...] = (
    (pd.Timestamp("2010-01-01"), pd.Timestamp("2015-12-31")),
    (pd.Timestamp("2026-01-01"), pd.Timestamp("2026-12-31")),
    (pd.Timestamp("2027-01-01"), pd.Timestamp("2027-06-30")),
)

PERIODS: Dict[str, Tuple[pd.Timestamp, pd.Timestamp]] = {
    "holdout_2016_2020": (pd.Timestamp("2016-07-29"), pd.Timestamp("2020-12-31")),
    "truth_2021_2025": (pd.Timestamp("2021-01-01"), pd.Timestamp("2025-12-31")),
}


def assert_no_blind_windows(
    signal_dates: Sequence[pd.Timestamp], exit_dates: Sequence[pd.Timestamp]
) -> None:
    """Raise if any outcome window [signal, exit] touches a blind period."""
    sig = pd.to_datetime(pd.Series(list(signal_dates))).reset_index(drop=True)
    ex = pd.to_datetime(pd.Series(list(exit_dates))).reset_index(drop=True)
    if len(sig) != len(ex):
        raise ValueError("signal/exit length mismatch")
    both = pd.DataFrame({"sig": sig, "ex": ex}).dropna()
    if both.empty:
        return
    early = both["sig"] < MIN_SIGNAL_DATE
    if early.any():
        row = both.loc[early].iloc[0]
        raise ValueError(
            f"outcome starts before {MIN_SIGNAL_DATE.date()}: "
            f"signal={row['sig'].date()} exit={row['ex'].date()}"
        )
    late = both["ex"] > MAX_OUTCOME_DATE
    if late.any():
        row = both.loc[late].iloc[0]
        raise ValueError(
            f"outcome ends after {MAX_OUTCOME_DATE.date()}: "
            f"signal={row['sig'].date()} exit={row['ex'].date()}"
        )
    for lo, hi in BLIND_INTERVALS:
        hit = (both["sig"] <= hi) & (both["ex"] >= lo)
        if hit.any():
            row = both.loc[hit].iloc[0]
            raise ValueError(
                f"outcome window touches blind period {lo.date()}..{hi.date()}: "
                f"signal={row['sig'].date()} exit={row['ex'].date()}"
            )


def newey_west(x: Sequence[float], lag: int) -> Tuple[float, float, float]:
    """Return (mean, t, se) with Newey-West SE; gamma_k uses divisor n."""
    v = np.asarray([float(z) for z in x if z is not None and np.isfinite(z)], dtype=np.float64)
    n = len(v)
    if n == 0:
        return (float("nan"), float("nan"), float("nan"))
    mean = float(v.mean())
    if n < 2:
        return (mean, float("nan"), float("nan"))
    lag = int(max(0, min(int(lag), n - 1)))
    dev = v - mean
    var = float(dev @ dev) / n
    for k in range(1, lag + 1):
        w = 1.0 - k / (lag + 1.0)
        var += 2.0 * w * float(dev[k:] @ dev[:-k]) / n
    var = max(var, 0.0)
    se_mean = float(np.sqrt(var / n))
    if se_mean <= 0.0 or not np.isfinite(se_mean):
        return (mean, float("nan"), se_mean)
    return (mean, mean / se_mean, se_mean)


def spearman_ic(factor: Sequence[float], ret: Sequence[float]) -> float:
    """Spearman rank IC (average ranks for ties); NaN if <3 paired obs."""
    f = pd.to_numeric(pd.Series(list(factor)), errors="coerce")
    r = pd.to_numeric(pd.Series(list(ret)), errors="coerce")
    ok = f.notna() & r.notna()
    if int(ok.sum()) < 3:
        return float("nan")
    fr = f[ok].rank(method="average")
    rr = r[ok].rank(method="average")
    if fr.std(ddof=0) <= 0 or rr.std(ddof=0) <= 0:
        return float("nan")
    return float(fr.corr(rr))


def quintile_spread(factor: Sequence[float], ret: Sequence[float]) -> float:
    """Top-quintile minus bottom-quintile mean return (rank-position quintiles)."""
    f = pd.to_numeric(pd.Series(list(factor)), errors="coerce")
    r = pd.to_numeric(pd.Series(list(ret)), errors="coerce")
    ok = f.notna() & r.notna()
    n = int(ok.sum())
    if n < 10:
        return float("nan")
    ranks = f[ok].rank(method="average").to_numpy(dtype=np.float64)
    vals = r[ok].to_numpy(dtype=np.float64)
    q = np.minimum(((ranks - 1.0) * 5.0 / n).astype(int), 4)
    top = vals[q == 4]
    bot = vals[q == 0]
    if len(top) == 0 or len(bot) == 0:
        return float("nan")
    return float(top.mean() - bot.mean())


def _to_naive_utc(s: pd.Series) -> pd.Series:
    """Normalise timestamps (tz-aware or naive) to naive UTC."""
    t = pd.to_datetime(s, errors="coerce", utc=True)
    return t.dt.tz_convert(None)


def compute_forward_returns(
    prices: pd.DataFrame, signal_keys: pd.DataFrame, horizons: Sequence[int] = (21, 252)
) -> pd.DataFrame:
    """Forward returns per (entity_id, signal date) from daily prices.

    ``prices`` needs entity_id, date, tr_open, tr_close (engine loader
    output). Entry = next row's tr_open after the signal row; exit =
    tr_close ``h`` rows after the entry row. Returns one row per signal
    key with fwd_ret_<h> and exit_date_<h> columns (NaN when unavailable).
    """
    px = prices.copy()
    px["date"] = pd.to_datetime(px["date"]).dt.normalize()
    px = px.sort_values(["entity_id", "date"], kind="mergesort").reset_index(drop=True)
    out = signal_keys.copy().reset_index(drop=True)
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    for h in horizons:
        out[f"fwd_ret_{h}"] = np.nan
        out[f"exit_date_{h}"] = pd.NaT
    if px.empty or out.empty:
        return out
    ent_pos: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray, Dict[pd.Timestamp, int]]] = {}
    for ent, grp in px.groupby(px["entity_id"].astype(str), sort=False):
        dates = grp["date"].to_numpy()
        ent_pos[str(ent)] = (
            dates,
            pd.to_numeric(grp["tr_open"], errors="coerce").to_numpy(dtype=np.float64),
            pd.to_numeric(grp["tr_close"], errors="coerce").to_numpy(dtype=np.float64),
            {pd.Timestamp(d): i for i, d in enumerate(dates)},
        )
    ret_idx: Dict[int, Dict[int, float]] = {h: {} for h in horizons}
    exit_idx: Dict[int, Dict[int, pd.Timestamp]] = {h: {} for h in horizons}
    for row_pos, (ent, sig_date) in enumerate(zip(out["entity_id"].astype(str), out["date"])):
        got = ent_pos.get(str(ent))
        if got is None:
            continue
        dates, opens, closes, pos_of = got
        si = pos_of.get(pd.Timestamp(sig_date))
        if si is None:
            continue
        ei = si + 1
        if ei >= len(dates):
            continue
        entry = opens[ei]
        if not np.isfinite(entry) or entry <= 0:
            continue
        for h in horizons:
            xi = ei + int(h)
            if xi >= len(dates):
                continue
            xv = closes[xi]
            if np.isfinite(xv) and xv > 0:
                ret_idx[h][row_pos] = float(xv / entry - 1.0)
                exit_idx[h][row_pos] = pd.Timestamp(dates[xi])
    for h in horizons:
        if ret_idx[h]:
            idx = pd.Index(list(ret_idx[h].keys()))
            out.loc[idx, f"fwd_ret_{h}"] = [ret_idx[h][int(i)] for i in idx]
            out.loc[idx, f"exit_date_{h}"] = [exit_idx[h][int(i)] for i in idx]
    return out


def assign_market_states(
    month_ends: Sequence[pd.Timestamp],
    flows: pd.DataFrame,
    nifty500: pd.DataFrame,
    *,
    flow_window: int = FLOW_WINDOW,
    trend_window: int = TREND_WINDOW,
) -> pd.DataFrame:
    """Market state per month-end using only data known by then.

    ``flows`` needs date, fii_net_cr, dii_net_cr, known_at_utc; a flow row
    is usable only when known_at_utc (naive UTC) falls before the day
    after the month-end. The 21-session sum is over the last
    ``flow_window`` usable flow dates on/before the month-end; sign >= 0
    counts as +. ``nifty500`` needs date, value; trend is the value at
    the last index date on/before the month-end vs its trailing
    ``trend_window`` mean (full window required, else unknown).
    """
    ends = sorted(pd.Timestamp(d).normalize() for d in month_ends)
    fl = flows.copy()
    fl["date"] = pd.to_datetime(fl["date"]).dt.normalize()
    fl["known_utc"] = _to_naive_utc(fl["known_at_utc"]) if "known_at_utc" in fl.columns else fl["date"]
    fl = fl.sort_values(["date", "known_utc"], kind="mergesort").reset_index(drop=True)
    ix = nifty500.copy()
    ix["date"] = pd.to_datetime(ix["date"]).dt.normalize()
    ix = ix.sort_values("date", kind="mergesort").reset_index(drop=True)
    ix_dates = ix["date"].to_numpy()
    ix_vals = pd.to_numeric(ix["value"], errors="coerce").to_numpy(dtype=np.float64)
    rows: List[Dict[str, object]] = []
    for end in ends:
        cutoff = end + pd.Timedelta(days=1)
        usable = fl[(fl["known_utc"] < cutoff) & (fl["date"] <= end)]
        last_dates = sorted(usable["date"].dropna().unique().tolist())[-int(flow_window):]
        if len(last_dates) >= max(1, int(flow_window)):
            win = usable[usable["date"].isin(last_dates)]
            fii_sum = float(pd.to_numeric(win["fii_net_cr"], errors="coerce").sum(min_count=1))
            dii_sum = float(pd.to_numeric(win["dii_net_cr"], errors="coerce").sum(min_count=1))
        else:
            fii_sum = float("nan")
            dii_sum = float("nan")
        pos = int(np.searchsorted(ix_dates, np.datetime64(end), side="right")) - 1
        if pos + 1 >= int(trend_window):
            window_vals = ix_vals[pos + 1 - int(trend_window): pos + 1]
            if np.isfinite(window_vals).all() and len(window_vals) == int(trend_window):
                trend = "ABOVE" if ix_vals[pos] >= float(window_vals.mean()) else "BELOW"
            else:
                trend = "UNKNOWN"
        else:
            trend = "UNKNOWN"
        if np.isfinite(fii_sum) and np.isfinite(dii_sum):

            def _sign(v: float) -> str:
                return "+" if v >= 0 else "-"
            flow_state = f"FII{_sign(fii_sum)}/DII{_sign(dii_sum)}"
        else:
            flow_state = "UNKNOWN"
        rows.append(
            {
                "date": end,
                "fii_sum_21": fii_sum,
                "dii_sum_21": dii_sum,
                "flow_state": flow_state,
                "trend": trend,
                "state": f"{flow_state}/{trend}",
            }
        )
    return pd.DataFrame(rows)


def load_flows(snapshot: Path) -> pd.DataFrame:
    con = fb.connect_duckdb_ro(Path(snapshot))
    try:
        return con.execute(
            "SELECT CAST(date AS VARCHAR) AS date, fii_net_cr, dii_net_cr, "
            "CAST(known_at_utc AS TIMESTAMP) AS known_at_utc FROM fii_dii_cash ORDER BY date"
        ).df()
    finally:
        con.close()


def load_prices(snapshot: Path, entities: Sequence[str], start: str, end: str) -> pd.DataFrame:
    con = fb.connect_duckdb_ro(Path(snapshot))
    try:
        return fb.load_daily_market_from_duckdb(con, list(entities), start=start, end=end)
    finally:
        con.close()


def load_nifty500(index_history: Path) -> pd.DataFrame:
    df = pd.read_parquet(index_history)
    sub = df[df["index_name"].astype(str).str.upper().str.strip() == "NIFTY 500"].copy()
    sub["date"] = pd.to_datetime(sub["date"]).dt.normalize()
    return sub.sort_values("date", kind="mergesort")[["date", "value"]].reset_index(drop=True)


def join_plan12_features(panel: pd.DataFrame, features: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, object]]:
    """Join Plan 12 features onto panel rows; return (joined, join_info)."""
    info: Dict[str, object] = {"feature_columns": [c for c in features.columns], "mode": None}
    cols = [c for c in FACTORS if c in features.columns]
    info["factor_columns_present"] = cols
    pan = panel.copy()
    pan["date"] = pd.to_datetime(pan["date"]).dt.normalize()
    # The truth panel already carries its own mom_12_1 column; the Plan 12
    # feature must win (rule 1), so drop panel-side factor columns first.
    pan = pan.drop(columns=[c for c in cols if c in pan.columns])
    feat = features.copy()
    if "date" in feat.columns:
        feat["date"] = pd.to_datetime(feat["date"]).dt.normalize()
    if "entity_id" in feat.columns and "date" in feat.columns:
        feat["entity_id"] = feat["entity_id"].astype(str)
        pan["entity_id"] = pan["entity_id"].astype(str)
        merged = pan.merge(feat[["entity_id", "date"] + cols], on=["entity_id", "date"], how="left")
        info["mode"] = "entity_date_exact"
        return merged, info
    if "isin" in feat.columns and "date" in feat.columns and "isin" in pan.columns:
        merged = pan.merge(feat[["isin", "date"] + cols], on=["isin", "date"], how="left")
        info["mode"] = "isin_date_exact"
        return merged, info
    if "known_at" in feat.columns and "date" in pan.columns:
        key = "entity_id" if "entity_id" in feat.columns else "isin"
        feat["_known"] = _to_naive_utc(feat["known_at"])
        pan["_sig"] = _to_naive_utc(pan["date"]) + pd.Timedelta(hours=23, minutes=59, seconds=59)
        pan = pan.sort_values(["_sig"], kind="mergesort").reset_index(drop=True)
        feat = feat.sort_values(["_known"], kind="mergesort").reset_index(drop=True)
        merged = pd.merge_asof(
            pan, feat, left_on="_sig", right_on="_known", by=key, direction="backward", how="left"
        )
        info["mode"] = f"pit_asof_by_{key}"
        return merged.drop(columns=["_sig", "_known"], errors="ignore"), info
    raise ValueError(f"Plan 12 features lack a usable key; columns={list(features.columns)}")


def monthly_rewards(panel_with_rets: pd.DataFrame, states: pd.DataFrame) -> pd.DataFrame:
    """Per (period-agnostic) month-end x factor x horizon: n, IC, spread.

    Expects columns entity_id, date, fwd_ret_21, fwd_ret_252 and factor
    columns; ``states`` maps date -> state/flow_state/trend. Outcomes
    already filtered to exit <= 2025-12-31 by the caller.
    """
    work = panel_with_rets.copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    work = work.drop(
        columns=[c for c in ("state", "flow_state", "trend", "fii_sum_21", "dii_sum_21") if c in work.columns]
    )
    work = work.merge(states, on="date", how="left")
    rows: List[Dict[str, object]] = []
    for sig_date, month in work.groupby("date", sort=True):
        state_row = month.iloc[0]
        for factor in FACTORS:
            if factor not in month.columns:
                continue
            fvals = month[factor]
            for h_label, h in (("1m", 21), ("12m", 252)):
                rcol = f"fwd_ret_{h}"
                rets = month[rcol] if rcol in month.columns else pd.Series(dtype=float)
                ic = spearman_ic(fvals, rets)
                sp = quintile_spread(fvals, rets)
                paired = fvals.notna() & rets.notna()
                rows.append(
                    {
                        "date": sig_date,
                        "factor": factor,
                        "horizon": h_label,
                        "sessions": h,
                        "n": int(paired.sum()),
                        "ic": ic,
                        "spread": sp,
                        "state": state_row.get("state"),
                        "flow_state": state_row.get("flow_state"),
                        "trend": state_row.get("trend"),
                    }
                )
    return pd.DataFrame(rows)


def aggregate_cells(monthly: pd.DataFrame, period_of_date: Dict[pd.Timestamp, str]) -> pd.DataFrame:
    """Cell means with Newey-West t per (period, factor, horizon, state)."""
    work = monthly.copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    work["period"] = work["date"].map(period_of_date)
    rows: List[Dict[str, object]] = []
    keys = ["period", "factor", "horizon", "sessions", "flow_state", "trend", "state"]
    for key_vals, grp in work.groupby(keys, dropna=False, sort=True):
        rec = dict(zip(keys, key_vals))
        lag = NW_LAG.get(12 if str(rec["horizon"]) == "12m" else 1, 0)
        mean_ic, t_ic, _ = newey_west(grp["ic"].tolist(), lag)
        mean_ic2, t_ic2, _ = newey_west(grp["ic"].tolist(), 0)
        mean_sp, t_sp, _ = newey_west(grp["spread"].tolist(), lag)
        rec.update(
            {
                "n_months": int(len(grp)),
                "n_ic_obs": int(grp["ic"].notna().sum()),
                "mean_ic": mean_ic,
                "t_nw": t_ic,
                "mean_ic_lag0_t": t_ic2,
                "mean_spread": mean_sp,
                "t_spread_nw": t_sp,
                "small_cell": bool(len(grp) < MIN_CELL_MONTHS),
            }
        )
        rows.append(rec)
    return pd.DataFrame(rows)


def build_pick_map(
    cells: pd.DataFrame,
    learn_period: str,
    horizon_label: str,
    coverage: Dict[Tuple[str, str], float],
) -> Tuple[Dict[str, str], Dict[str, int], str, Dict[str, int]]:
    """Learn state->factor map + unconditional factor for one horizon.

    Picks the highest mean IC per state among testable factors with
    n_months >= MIN_CELL_MONTHS; sign = sign of the learn mean IC (+1 if
    zero/undefined). Returns (state->factor, state->sign, unconditional
    factor, factor->sign). Unconditional uses all learn months pooled:
    mean IC over cells weighted by n_months is NOT used; the caller passes
    cells whose mean_ic per (factor) rows exist with state==overall rows
    if present, else pooled here from cell rows by n_months weighting.
    """
    sub = cells[(cells["period"] == learn_period) & (cells["horizon"] == horizon_label)].copy()

    def _testable(fac: str) -> bool:
        return float(coverage.get((learn_period, fac), 0.0)) >= COVERAGE_MIN

    state_map: Dict[str, str] = {}
    state_sign: Dict[str, int] = {}
    for state, grp in sub.groupby("state", dropna=False):
        cand = grp[grp["factor"].map(_testable) & (grp["n_months"] >= MIN_CELL_MONTHS)]
        cand = cand[cand["mean_ic"].notna()]
        if cand.empty:
            continue
        best = cand.sort_values(["mean_ic", "factor"], ascending=[False, True]).iloc[0]
        state_map[str(state)] = str(best["factor"])
        state_sign[str(state)] = 1 if float(best["mean_ic"]) >= 0 else -1
    pooled: Dict[str, float] = {}
    for fac, grp in sub.groupby("factor"):
        if not _testable(str(fac)):
            continue
        wcol = "n_ic_obs" if "n_ic_obs" in grp.columns else "n_months"
        w = pd.to_numeric(grp[wcol], errors="coerce")
        m = pd.to_numeric(grp["mean_ic"], errors="coerce")
        ok = w.notna() & m.notna() & (w > 0)
        if ok.any():
            pooled[str(fac)] = float((m[ok] * w[ok]).sum() / w[ok].sum())
    if not pooled:
        raise ValueError(f"no testable factor in learn period {learn_period} horizon {horizon_label}")
    uncond = sorted(pooled.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    factor_sign = {f: (1 if v >= 0 else -1) for f, v in pooled.items()}
    return state_map, state_sign, uncond, factor_sign


def evaluate_direction(
    monthly: pd.DataFrame,
    states: pd.DataFrame,
    learn_period: str,
    apply_period: str,
    horizon_label: str,
    period_of_date: Dict[pd.Timestamp, str],
    coverage: Dict[Tuple[str, str], float],
    cells: pd.DataFrame,
) -> Dict[str, object]:
    """Conditional vs unconditional realised IC in the apply period."""
    sessions = 21 if horizon_label == "1m" else 252
    lag = NW_LAG[1 if horizon_label == "1m" else 12]
    state_map, state_sign, uncond, factor_sign = build_pick_map(cells, learn_period, horizon_label, coverage)
    work = monthly[(monthly["horizon"] == horizon_label)].copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    work["period"] = work["date"].map(period_of_date)
    work = work[work["period"] == apply_period]
    state_of = {pd.Timestamp(d): str(s) for d, s in zip(states["date"], states["state"])}
    piv = work.pivot_table(index="date", columns="factor", values="ic", aggfunc="first")
    cond_vals: List[float] = []
    uncond_vals: List[float] = []
    diffs: List[float] = []
    n_apply_months = int(piv.shape[0])
    n_used = 0
    n_skipped_no_pick = 0
    n_skipped_missing_ic = 0
    for sig_date, row in piv.iterrows():
        state = state_of.get(pd.Timestamp(sig_date))
        picked = state_map.get(state) if state is not None else None
        if picked is None or picked not in row.index or uncond not in row.index:
            n_skipped_no_pick += 1
            continue
        c_ic = row[picked]
        u_ic = row[uncond]
        if pd.isna(c_ic) or pd.isna(u_ic):
            n_skipped_missing_ic += 1
            continue
        c_signed = float(state_sign.get(state, 1)) * float(c_ic)
        u_signed = int(factor_sign.get(uncond, 1)) * float(u_ic)
        cond_vals.append(c_signed)
        uncond_vals.append(u_signed)
        diffs.append(c_signed - u_signed)
        n_used += 1
    mean_diff, t_diff, se_diff = newey_west(diffs, lag)
    return {
        "learn_period": learn_period,
        "apply_period": apply_period,
        "horizon": horizon_label,
        "sessions": sessions,
        "nw_lag": lag,
        "unconditional_factor": uncond,
        "unconditional_sign": int(factor_sign.get(uncond, 1)),
        "state_map": state_map,
        "state_sign": state_sign,
        "n_apply_months": n_apply_months,
        "n_used_months": n_used,
        "n_skipped_no_pick": n_skipped_no_pick,
        "n_skipped_missing_ic": n_skipped_missing_ic,
        "mean_conditional_ic": float(np.mean(cond_vals)) if cond_vals else float("nan"),
        "mean_unconditional_ic": float(np.mean(uncond_vals)) if uncond_vals else float("nan"),
        "mean_diff": mean_diff,
        "t_diff_nw": t_diff,
        "se_diff_nw": se_diff,
    }


def promoter_terciles(
    panel: pd.DataFrame, shp: pd.DataFrame
) -> Tuple[pd.DataFrame, Dict[str, object]]:
    """Latest known promoter_pct per (entity, month-end); high/low terciles.

    Uses only shp rows with known_at_utc on/before the month-end (UTC).
    Returns panel copy with promoter_pct + promoter_tercile (HIGH/LOW/
    MID/UNKNOWN) and coverage info. Tercile cutoffs from the pooled
    cross-section of known values in ``panel``.
    """
    info: Dict[str, object] = {}
    work = panel.copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    work["entity_id"] = work["entity_id"].astype(str)
    if shp is None or shp.empty or "entity_id" not in shp.columns:
        work["promoter_pct"] = np.nan
        work["promoter_tercile"] = "UNKNOWN"
        info = {"shp_rows": 0, "coverage": 0.0}
        return work, info
    s = shp.copy()
    s["entity_id"] = s["entity_id"].astype(str)
    s["known_utc"] = _to_naive_utc(s["known_at_utc"])
    s["promoter_pct"] = pd.to_numeric(s["promoter_pct"], errors="coerce")
    s = s.dropna(subset=["known_utc", "promoter_pct"]).sort_values(
        ["entity_id", "known_utc"], kind="mergesort"
    ).reset_index(drop=True)
    work_sorted = work.reset_index(drop=True).copy()
    work_sorted["__rid"] = np.arange(len(work_sorted))
    sig_cutoff = _to_naive_utc(work_sorted["date"]) + pd.Timedelta(hours=23, minutes=59, seconds=59)
    vals = np.full(len(work_sorted), np.nan, dtype=np.float64)
    by_ent: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    for ent, grp in s.groupby("entity_id", sort=False):
        by_ent[str(ent)] = (
            grp["known_utc"].to_numpy(dtype="datetime64[ns]"),
            grp["promoter_pct"].to_numpy(dtype=np.float64),
        )
    cutoff_np = sig_cutoff.to_numpy(dtype="datetime64[ns]")
    for rid, ent in enumerate(work_sorted["entity_id"].astype(str)):
        got = by_ent.get(str(ent))
        if got is None:
            continue
        known_np, pct_np = got
        j = int(np.searchsorted(known_np, cutoff_np[rid], side="right")) - 1
        if j >= 0:
            vals[rid] = pct_np[j]
    work_sorted["promoter_pct"] = vals
    work_sorted = work_sorted.drop(columns=["__rid"]).reset_index(drop=True)
    known = work_sorted["promoter_pct"].dropna()
    cov = float(len(known) / len(work_sorted)) if len(work_sorted) else 0.0
    info = {"shp_rows": int(len(s)), "coverage": cov, "n_known": int(len(known))}
    if len(known) >= 30:
        lo = float(known.quantile(1.0 / 3.0))
        hi = float(known.quantile(2.0 / 3.0))
        info["tercile_cutoffs"] = [lo, hi]

        def _terc(v: float) -> str:
            if not np.isfinite(v):
                return "UNKNOWN"
            if v <= lo:
                return "LOW"
            if v >= hi:
                return "HIGH"
            return "MID"
        work_sorted["promoter_tercile"] = work_sorted["promoter_pct"].map(_terc)
    else:
        work_sorted["promoter_tercile"] = "UNKNOWN"
    return work_sorted, info


def _resolve_truth_features(explicit: Optional[Path]) -> Path:
    if explicit is not None:
        return Path(explicit)
    hits = sorted(glob.glob(DEFAULT_TRUTH_FEATURES_GLOB))
    if not hits:
        raise FileNotFoundError(
            f"no Plan 12 truth features matching {DEFAULT_TRUTH_FEATURES_GLOB}"
        )
    if len(hits) > 1:
        raise ValueError(f"multiple Plan 12 truth features matched {DEFAULT_TRUTH_FEATURES_GLOB}: {hits}")
    return Path(hits[0])


def _period_panel(
    panel_path: Path,
    features_path: Path,
    snapshot: Path,
    period: str,
    price_start: str,
    price_end: str,
    flows: pd.DataFrame,
    nifty500: pd.DataFrame,
) -> Tuple[pd.DataFrame, Dict[str, object]]:
    """Load one period: panel slice + Plan 12 join + forward returns."""
    lo, hi = PERIODS[period]
    panel = pd.read_parquet(panel_path)
    panel["date"] = pd.to_datetime(panel["date"]).dt.normalize()
    panel = panel[(panel["date"] >= lo) & (panel["date"] <= hi)].copy()
    panel["entity_id"] = panel["entity_id"].astype(str)
    panel = panel.reset_index(drop=True)
    feats = pd.read_parquet(features_path)
    joined, join_info = join_plan12_features(panel, feats)
    months = sorted(joined["date"].unique().tolist())
    state_map_df = assign_market_states(months, flows, nifty500)
    joined = joined.merge(state_map_df, on="date", how="left")
    coverage: Dict[str, float] = {}
    n_rows = len(joined)
    for fac in FACTORS:
        if fac in joined.columns:
            coverage[fac] = float(joined[fac].notna().sum() / n_rows) if n_rows else 0.0
        else:
            coverage[fac] = 0.0
    entities = sorted(joined["entity_id"].dropna().unique().tolist())
    prices = load_prices(snapshot, entities, price_start, price_end)
    keys = joined[["entity_id", "date"]].copy()
    with_rets = compute_forward_returns(prices, keys, horizons=(21, 252))
    del prices
    merged = joined.reset_index(drop=True).copy()
    for h in (21, 252):
        merged[f"fwd_ret_{h}"] = with_rets[f"fwd_ret_{h}"].to_numpy()
        merged[f"exit_date_{h}"] = with_rets[f"exit_date_{h}"].to_numpy()
    # Rule 3: drop outcomes ending after 2025-12-31 (set return NaN).
    n_dropped = {1: 0, 12: 0}
    for h in (21, 252):
        exits = pd.to_datetime(merged[f"exit_date_{h}"])
        over = exits > MAX_OUTCOME_DATE
        n_dropped[1 if h == 21 else 12] = int(over.sum())
        merged.loc[over, f"fwd_ret_{h}"] = np.nan
    # Guard on retained windows (raises on any blind touch / early start).
    for h in (21, 252):
        keep = merged[f"fwd_ret_{h}"].notna() & merged[f"exit_date_{h}"].notna()
        assert_no_blind_windows(
            merged.loc[keep, "date"].tolist(), merged.loc[keep, f"exit_date_{h}"].tolist()
        )
    info: Dict[str, object] = {
        "period": period,
        "panel_path": str(panel_path),
        "features_path": str(features_path),
        "snapshot": str(snapshot),
        "n_panel_rows": int(n_rows),
        "n_entities": int(len(entities)),
        "month_ends": [str(pd.Timestamp(d).date()) for d in months],
        "join": join_info,
        "coverage": coverage,
        "dropped_exit_after_2025": n_dropped,
        "price_start": price_start,
        "price_end": price_end,
    }
    return merged, info


def _jsonable(obj: object) -> object:
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, float) and not np.isfinite(obj):
        return None
    return obj


def run_study(
    out_dir: Path,
    *,
    holdout_snapshot: Path = DEFAULT_HOLDOUT_SNAPSHOT,
    truth_snapshot: Path = DEFAULT_TRUTH_SNAPSHOT,
    holdout_panel: Path = DEFAULT_HOLDOUT_PANEL,
    truth_panel: Path = DEFAULT_TRUTH_PANEL,
    holdout_features: Path = DEFAULT_HOLDOUT_FEATURES,
    truth_features: Optional[Path] = None,
    index_history: Path = DEFAULT_INDEX_HISTORY,
) -> Dict[str, object]:
    """Run Plan 13 end to end and write outputs under ``out_dir``."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    truth_features_path = _resolve_truth_features(truth_features)
    for p in [holdout_snapshot, truth_snapshot, holdout_panel, truth_panel,
              holdout_features, truth_features_path, index_history]:
        if not Path(p).exists():
            raise FileNotFoundError(f"required input missing: {p}")
    nifty500 = load_nifty500(Path(index_history))
    flows_hold = load_flows(Path(holdout_snapshot))
    flows_truth = load_flows(Path(truth_snapshot))

    hold_panel, hold_info = _period_panel(
        Path(holdout_panel), Path(holdout_features), Path(holdout_snapshot),
        "holdout_2016_2020", "2015-01-01", "2025-12-31", flows_hold, nifty500,
    )
    truth_panel_df, truth_info = _period_panel(
        Path(truth_panel), truth_features_path, Path(truth_snapshot),
        "truth_2021_2025", "2020-01-01", "2025-12-31", flows_truth, nifty500,
    )
    all_panel = pd.concat([hold_panel, truth_panel_df], ignore_index=True, sort=False)
    period_of: Dict[pd.Timestamp, str] = {}
    for d in pd.to_datetime(all_panel["date"]).dropna().unique():
        ts = pd.Timestamp(d).normalize()
        for pname, (lo, hi) in PERIODS.items():
            if lo <= ts <= hi:
                period_of[ts] = pname
                break
    # States from each period's own flow snapshot were merged in _period_panel;
    # rebuild one state frame per period snapshot for the pick test:
    states_hold = assign_market_states(
        sorted(hold_panel["date"].dropna().unique().tolist()), flows_hold, nifty500)
    states_truth = assign_market_states(
        sorted(truth_panel_df["date"].dropna().unique().tolist()), flows_truth, nifty500)
    states_by_period = {"holdout_2016_2020": states_hold, "truth_2021_2025": states_truth}
    states_concat = pd.concat([states_hold, states_truth], ignore_index=True).drop_duplicates("date")

    monthly = monthly_rewards(all_panel, states_concat)
    monthly["period"] = pd.to_datetime(monthly["date"]).dt.normalize().map(period_of)
    cells = aggregate_cells(monthly, period_of)

    coverage: Dict[Tuple[str, str], float] = {}
    for pname, info in (("holdout_2016_2020", hold_info), ("truth_2021_2025", truth_info)):
        for fac, cov in dict(info.get("coverage", {})).items():
            coverage[(pname, str(fac))] = float(cov)

    directions: List[Dict[str, object]] = []
    for learn, apply_ in (("holdout_2016_2020", "truth_2021_2025"),
                          ("truth_2021_2025", "holdout_2016_2020")):
        for h_label in ("1m", "12m"):
            res = evaluate_direction(
                monthly, states_by_period[apply_], learn, apply_, h_label,
                period_of, coverage, cells,
            )
            directions.append(res)

    def _leg(h_label: str, diff: float, tval: float) -> bool:
        if not np.isfinite(diff) or diff <= 0:
            return False
        if h_label == "1m":
            return bool(np.isfinite(tval) and tval > 2.0)
        return True

    legs: Dict[str, bool] = {}
    for res in directions:
        legs[f"{res['learn_period']}->{res['apply_period']}/{res['horizon']}"] = _leg(
            str(res["horizon"]), float(res["mean_diff"]), float(res["t_diff_nw"]))
    overall_pass = bool(legs) and all(legs.values())

    # Dominant player (2021-25 only, reported): promoter terciles.
    con = fb.connect_duckdb_ro(Path(truth_snapshot))
    try:
        shp = con.execute(
            "SELECT entity_id, promoter_pct, known_at_utc FROM shp_index_clean"
        ).df()
    finally:
        con.close()
    truth_with_prom, prom_info = promoter_terciles(truth_panel_df, shp)
    # Monthly-mean promoter ICs (the reported statistic):
    prom_monthly_rows: List[Dict[str, object]] = []
    for (sig_date, terc), grp in truth_with_prom.groupby(["date", "promoter_tercile"], sort=True):
        for fac in FACTORS:
            if fac not in grp.columns:
                continue
            for h_label, h in (("1m", 21), ("12m", 252)):
                prom_monthly_rows.append({
                    "date": sig_date, "promoter_tercile": str(terc), "factor": fac,
                    "horizon": h_label, "ic": spearman_ic(grp[fac], grp[f"fwd_ret_{h}"]),
                    "n": int((grp[fac].notna() & grp[f"fwd_ret_{h}"].notna()).sum()),
                })
    prom_monthly = pd.DataFrame(prom_monthly_rows)
    prom_cells = (
        prom_monthly.groupby(["promoter_tercile", "factor", "horizon"], sort=True)["ic"]
        .agg(["mean", "count"]).reset_index().rename(columns={"mean": "mean_ic", "count": "n_months"})
        if not prom_monthly.empty else pd.DataFrame()
    )

    cells_path = out_dir / "cells.parquet"
    cells.to_parquet(cells_path, index=False)
    monthly_path = out_dir / "monthly_ic.parquet"
    monthly.to_parquet(monthly_path, index=False)
    prom_path = out_dir / "promoter_cells.parquet"
    prom_cells.to_parquet(prom_path, index=False)

    verdict: Dict[str, object] = {
        "plan": "Plan 13 factor reward map (pre-registered 2026-12-10)",
        "pass": overall_pass,
        "pass_rule": "conditional beats unconditional in both directions at both horizons; "
                     "mean IC diff > 0 with NW t > 2 on 1m; 12m mean diff > 0 (t reported, overlap caveat)",
        "legs": legs,
        "directions": directions,
        "coverage": {f"{p}|{f}": coverage.get((p, f)) for p in PERIODS for f in FACTORS},
        "coverage_min_testable": COVERAGE_MIN,
        "periods": {k: {"start": str(v[0].date()), "end": str(v[1].date())} for k, v in PERIODS.items()},
        "price_convention": "signal month-end close; entry next session TR open; "
                            "exit TR close h rows after entry row (h=21/252); "
                            "engine loader tr_open/tr_close COALESCE definitions",
        "holdout": hold_info,
        "truth": truth_info,
        "promoter": prom_info,
        "outputs": {"cells": str(cells_path), "monthly_ic": str(monthly_path),
                    "promoter_cells": str(prom_path)},
    }
    verdict_path = out_dir / "verdict.json"
    verdict_path.write_text(json.dumps(_jsonable(verdict), indent=2, sort_keys=True), encoding="utf-8")
    post_path = out_dir / "postmortem.md"
    post_path.write_text(_postmortem_text(verdict, cells), encoding="utf-8")
    return verdict


def _postmortem_text(verdict: Dict[str, object], cells: pd.DataFrame) -> str:
    lines: List[str] = []
    lines.append("# Plan 13 factor reward map - post-mortem")
    lines.append("")
    lines.append(f"Verdict (pre-registered rule): **{'PASS' if verdict.get('pass') else 'FAIL'}**.")
    lines.append("")
    lines.append("Directions (conditional state->factor vs unconditional fixed factor):")
    lines.append("")
    for res in verdict.get("directions", []):
        lines.append(
            f"- learn {res['learn_period']} -> apply {res['apply_period']}, {res['horizon']}: "
            f"unconditional factor `{res['unconditional_factor']}`; "
            f"mean conditional IC {res['mean_conditional_ic']:.4f}, "
            f"mean unconditional IC {res['mean_unconditional_ic']:.4f}, "
            f"diff {res['mean_diff']:.4f} (NW t {res['t_diff_nw']:.2f}, lag {res['nw_lag']}, "
            f"months used {res['n_used_months']}/{res['n_apply_months']})."
        )
    lines.append("")
    lines.append("State maps learned (state -> factor, sign fixed by learn period):")
    lines.append("")
    for res in verdict.get("directions", []):
        lines.append(f"- {res['learn_period']} {res['horizon']}: {res['state_map']} signs {res['state_sign']}")
    lines.append("")
    lines.append("Coverage per factor (share of panel entity-months):")
    lines.append("")
    cov = verdict.get("coverage", {})
    for key in sorted(cov.keys()):
        lines.append(f"- {key}: {cov[key]}")
    lines.append("")
    if not cells.empty:
        top = (
            cells.sort_values(["period", "horizon", "state", "mean_ic"], ascending=[True, True, True, False])
            .groupby(["period", "horizon", "state"], sort=True).head(1)
        )
        lines.append("Top factor per state (highest mean IC cell):")
        lines.append("")
        for _, r in top.iterrows():
            lines.append(
                f"- {r['period']} {r['horizon']} {r['state']}: `{r['factor']}` "
                f"mean IC {r['mean_ic']:.4f} (NW t {r['t_nw']:.2f}, months {int(r['n_months'])}, "
                f"small_cell={bool(r['small_cell'])})"
            )
        lines.append("")
    lines.append("Caveats: 12-month ICs overlap by construction (NW lag 11 used; still read with care). "
                 "Cells with <6 months are reported but never used for picks. Factors under 60% coverage "
                 "are 'not testable' and excluded from picks. Promoter terciles are reported only (2021-25).")
    lines.append("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="factor_reward_map")
    sub = parser.add_subparsers(dest="cmd", required=True)
    runp = sub.add_parser("run", help="run Plan 13 and write outputs")
    runp.add_argument("--out", required=True, help="output directory")
    runp.add_argument("--holdout-snapshot", default=str(DEFAULT_HOLDOUT_SNAPSHOT))
    runp.add_argument("--truth-snapshot", default=str(DEFAULT_TRUTH_SNAPSHOT))
    runp.add_argument("--holdout-panel", default=str(DEFAULT_HOLDOUT_PANEL))
    runp.add_argument("--truth-panel", default=str(DEFAULT_TRUTH_PANEL))
    runp.add_argument("--holdout-features", default=str(DEFAULT_HOLDOUT_FEATURES))
    runp.add_argument("--truth-features", default=None)
    runp.add_argument("--index-history", default=str(DEFAULT_INDEX_HISTORY))
    args = parser.parse_args(argv)
    if args.cmd == "run":
        verdict = run_study(
            Path(args.out),
            holdout_snapshot=Path(args.holdout_snapshot),
            truth_snapshot=Path(args.truth_snapshot),
            holdout_panel=Path(args.holdout_panel),
            truth_panel=Path(args.truth_panel),
            holdout_features=Path(args.holdout_features),
            truth_features=Path(args.truth_features) if args.truth_features else None,
            index_history=Path(args.index_history),
        )
        print(json.dumps({"pass": verdict.get("pass"), "legs": verdict.get("legs")}, indent=2, default=str))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
