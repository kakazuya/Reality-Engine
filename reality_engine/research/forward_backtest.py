"""T-260: Two-Stage Forward Fundamentals Backtester, Classic Technicals & FRAMEWORK Book Runner.

Evaluates point-in-time 1y forward fundamentals, classic technical indicators,
and cash-only long-only FRAMEWORK portfolios (``trading_limits.py``) with strict
zero look-ahead, Benjamini-Hochberg FDR (q=0.10), Newey-West t-statistics,
20-draw same-date cross-sectional placebos, and Bailey-Lopez de Prado deflated Sharpe.

Usage:
    # Standalone technicals right now on truth_2026-12-10.duckdb:
    python -m reality_engine.research.forward_backtest --technicals-only

    # Full Two-Stage + Stage-3 FRAMEWORK book backtest on forward_panel.parquet:
    python -m reality_engine.research.forward_backtest --panel D:/RealityEngine/rebuild_2026-12/panel_2026-12-10/forward_panel.parquet
"""

from __future__ import annotations

import argparse
import bisect
import concurrent.futures
import json
import math
import os
import time
import warnings
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import duckdb
import numpy as np
import pandas as pd

from reality_engine.harness.stats import bh_fdr, student_p
from reality_engine.identity import isin_entity_sql
from reality_engine.processing import trading_limits as tl
from reality_engine.research.factor_weights import (
    BENCHMARK,
    IST,
    MIN_HISTORY_SESSIONS,
    MIN_VALUE_CRORE,
    newey_west_tstat,
    pit_sessions,
    spearman_ic,
)

SNAPSHOT_NAME = "truth_2026-12-10.duckdb"
DEFAULT_OUT_DIR = Path("D:/RealityEngine/t260/backtest")
DEFAULT_PANEL_PATH = Path("D:/RealityEngine/rebuild_2026-12/panel_2026-12-10/forward_panel.parquet")

HORIZONS: Dict[str, int] = {"6m": 126, "12m": 252}
NW_LAGS: Dict[str, int] = {"6m": 5, "12m": 11}
PLACEBO_DRAWS = 20
PLACEBO_SEED = 20261206
MIN_IC_NAMES = 20
MIN_SPLIT_NAMES = 15

TECH_FACTORS: Tuple[str, ...] = (
    "tech_52w_high_prox",
    "tech_dist_sma200",
    "tech_dist_sma50",
    "tech_rsi_14",
    "tech_atr_pct_14",
    "tech_breakout_20d",
    "tech_vol_ratio_20_200",
)

STAGE1_PIT_FACTORS: Tuple[str, ...] = (
    "fwd_ey_1y",
    "est_pat_1y",
    "est_rev_1y",
    "est_ocf_1y",
    "roe",
    "ocf_yield",
    "op_margin_pctile",
    "promoter_chg_4q",
    *TECH_FACTORS,
)

STAGE1_TARGETS: Tuple[str, ...] = (
    "realised_rev_growth_1y",
    "realised_pat_growth_1y",
    "realised_ocf_growth_1y",
    "realised_ocf_pat_1y",
)

STAGE2_PIT_FACTORS: Tuple[str, ...] = (
    "fwd_pe_1y",
    "fwd_ey_1y",
    "fwd_ocf_yield_1y",
    "earnings_yield",
    "ocf_yield",
    "fwd_vs_ttm_ey_spread",
    "roe",
    "implied_pat_growth",
    "op_margin_pctile",
    "promoter_chg_4q",
    *TECH_FACTORS,
)

STAGE2_EX_POST_DIAGNOSTICS: Tuple[str, ...] = (
    "surprise_rev",
    "surprise_pat",
    "surprise_ocf",
    "surprise_rev_growth",
    "surprise_pat_growth",
    "surprise_ocf_growth",
)

STAGE2_V2_OPTIONAL_FACTORS: Tuple[str, ...] = (
    "earnings_yield_recurring",
)

OCF_SLICE_FACTORS: Tuple[str, ...] = (
    "ocf_yield",
    "fwd_ocf_yield_1y",
)

FINANCIAL_SECTOR_NAMES = frozenset({
    "financial services",
    "financials",
    "banking",
    "banks",
    "finance",
    "insurance",
    "nbfc",
})


def default_snapshot() -> Path:
    """Resolve truth_2026-12-10.duckdb read-only without hardcoding a single root."""
    root = os.environ.get("REALITY_DATA_ROOT")
    candidates = []
    if root:
        candidates.append(Path(root) / "snapshots" / SNAPSHOT_NAME)
    candidates.extend([
        Path("D:/RealityEngine/rebuild_2026-12") / SNAPSHOT_NAME,
        Path(__file__).resolve().parents[1] / "data" / "snapshots" / SNAPSHOT_NAME,
        Path(r"C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots") / SNAPSHOT_NAME,
    ])
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError(f"{SNAPSHOT_NAME} not found in {[str(c) for c in candidates]}")


def connect_duckdb_ro(snapshot: Path, memory_limit: str = "2GB", threads: int = 2) -> duckdb.DuckDBPyConnection:
    """Open DuckDB snapshot strictly read-only with bounded memory."""
    con = duckdb.connect(str(snapshot), read_only=True)
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute(f"SET threads={int(threads)}")
    con.execute("SET preserve_insertion_order=false")
    return con


# --------------------------------------------------------------------------- #
# Classic Technicals (strictly causal up to session t, zero look-ahead)
# --------------------------------------------------------------------------- #
def wilder_rsi(closes: Sequence[float], period: int = 14) -> np.ndarray:
    """14-session Wilder RSI on ``adj_close``, strictly causal.

    Seeded at index ``period`` with the simple average of the first ``period``
    gains/losses, then smoothed via Wilder's recurrence ``(prev * (p-1) + cur) / p``.
    Returns NaN before index ``period`` or across non-finite/non-positive gaps.
    """
    arr = np.asarray(closes, dtype=np.float64)
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n <= period:
        return out

    deltas = np.diff(arr)
    gains = np.where(deltas > 0.0, deltas, 0.0)
    losses = np.where(deltas < 0.0, -deltas, 0.0)
    valid = np.isfinite(deltas)

    # Find first contiguous window of `period` valid diffs, then advance causally.
    avg_g = np.nan
    avg_l = np.nan
    for idx in range(period - 1, len(deltas)):
        if np.isnan(avg_g):
            win_slice = slice(idx - period + 1, idx + 1)
            if np.all(valid[win_slice]):
                avg_g = float(np.mean(gains[win_slice]))
                avg_l = float(np.mean(losses[win_slice]))
                out[idx + 1] = _rsi_from_avgs(avg_g, avg_l)
        else:
            if not valid[idx]:
                avg_g = np.nan
                avg_l = np.nan
                continue
            avg_g = (avg_g * (period - 1) + float(gains[idx])) / period
            avg_l = (avg_l * (period - 1) + float(losses[idx])) / period
            out[idx + 1] = _rsi_from_avgs(avg_g, avg_l)
    return out


def _rsi_from_avgs(avg_gain: float, avg_loss: float) -> float:
    if avg_gain == 0.0 and avg_loss == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    if avg_gain == 0.0:
        return 0.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def wilder_atr_pct(
    adj_close: Sequence[float],
    adj_high: Optional[Sequence[float]] = None,
    adj_low: Optional[Sequence[float]] = None,
    period: int = 14,
) -> np.ndarray:
    """14-session Wilder ATR divided by ``adj_close[t]``, strictly causal.

    Uses True Range ``max(H-L, |H-prevC|, |L-prevC|)`` when valid high/low exist,
    falling back per-session to ``|C[t] - C[t-1]|`` when high/low are absent.
    """
    c = np.asarray(adj_close, dtype=np.float64)
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    if n <= period:
        return out

    has_hl = adj_high is not None and adj_low is not None
    if has_hl:
        h = np.asarray(adj_high, dtype=np.float64)
        l = np.asarray(adj_low, dtype=np.float64)
    else:
        h = np.full(n, np.nan, dtype=np.float64)
        l = np.full(n, np.nan, dtype=np.float64)

    tr = np.full(n, np.nan, dtype=np.float64)
    for t in range(1, n):
        pc = c[t - 1]
        if not (np.isfinite(c[t]) and np.isfinite(pc) and c[t] > 0.0):
            continue
        if has_hl and np.isfinite(h[t]) and np.isfinite(l[t]) and h[t] >= l[t]:
            tr[t] = max(h[t] - l[t], abs(h[t] - pc), abs(l[t] - pc))
        else:
            tr[t] = abs(c[t] - pc)

    atr = np.nan
    for t in range(period, n):
        if np.isnan(atr):
            win = tr[t - period + 1 : t + 1]
            if np.all(np.isfinite(win)):
                atr = float(np.mean(win))
                if c[t] > 0.0 and np.isfinite(c[t]):
                    out[t] = atr / c[t]
        else:
            if not np.isfinite(tr[t]):
                atr = np.nan
                continue
            atr = (atr * (period - 1) + float(tr[t])) / period
            if c[t] > 0.0 and np.isfinite(c[t]):
                out[t] = atr / c[t]
    return out


def compute_technicals_for_series(df: pd.DataFrame) -> pd.DataFrame:
    """Compute the 7 classic technical indicators for one entity sorted by date.

    Every indicator at session ``t`` uses only prices/volumes at ``<= t``.
    ``tech_breakout_20d`` strictly compares ``adj_close[t]`` against
    ``max(adj_close[t-20..t-1])`` so ``t`` never leaks into its own breakout cap.
    Uses ``adj_volume`` when available (split/bonus invariant), else ``volume``.
    """
    if df.empty:
        out = df.copy()
        for col in TECH_FACTORS:
            out[col] = np.nan
        return out

    work = df.sort_values("date").copy()
    ac = pd.to_numeric(work["adj_close"], errors="coerce").astype("float64")
    ac_pos = ac.where(ac > 0.0)

    high_252 = ac_pos.rolling(252, min_periods=252).max()
    sma_200 = ac_pos.rolling(200, min_periods=200).mean()
    sma_50 = ac_pos.rolling(50, min_periods=50).mean()
    prior_max_20 = ac_pos.shift(1).rolling(20, min_periods=20).max()

    work["tech_52w_high_prox"] = ac_pos / high_252
    work["tech_dist_sma200"] = ac_pos / sma_200 - 1.0
    work["tech_dist_sma50"] = ac_pos / sma_50 - 1.0
    work["tech_rsi_14"] = wilder_rsi(ac_pos.to_numpy(dtype=np.float64), period=14)
    ah = pd.to_numeric(work["adj_high"], errors="coerce").to_numpy(dtype=np.float64) if "adj_high" in work.columns else None
    al = pd.to_numeric(work["adj_low"], errors="coerce").to_numpy(dtype=np.float64) if "adj_low" in work.columns else None
    work["tech_atr_pct_14"] = wilder_atr_pct(ac_pos.to_numpy(dtype=np.float64), ah, al, period=14)
    work["tech_breakout_20d"] = ac_pos / prior_max_20 - 1.0

    has_av = "adj_volume" in work.columns
    has_rv = "volume" in work.columns
    if has_av or has_rv:
        av = pd.to_numeric(work["adj_volume"], errors="coerce").astype("float64") if has_av else pd.Series(np.nan, index=work.index, dtype="float64")
        rv = pd.to_numeric(work["volume"], errors="coerce").astype("float64") if has_rv else pd.Series(np.nan, index=work.index, dtype="float64")
        vol = av.combine_first(rv).where(lambda s: s >= 0.0)
        v20 = vol.rolling(20, min_periods=20).mean()
        v200 = vol.rolling(200, min_periods=200).mean()
        work["tech_vol_ratio_20_200"] = v20 / v200.where(v200 > 0.0)
    else:
        work["tech_vol_ratio_20_200"] = np.nan

    return work


def compute_technicals_panel(daily_df: pd.DataFrame) -> pd.DataFrame:
    """Compute the 7 technicals per ``entity_id`` across a daily multi-stock DataFrame."""
    if daily_df.empty:
        out = daily_df.copy()
        for col in TECH_FACTORS:
            out[col] = np.nan
        return out
    parts = [
        compute_technicals_for_series(g)
        for _, g in daily_df.sort_values(["entity_id", "date"]).groupby("entity_id", sort=False)
    ]
    return pd.concat(parts, ignore_index=True)


def build_technicals_from_duckdb(
    con: duckdb.DuckDBPyConnection,
    start: str = "2019-01-01",
    end: str = "2026-12-04",
    entity_batch_size: int = 350,
    warmup_start: str = "2017-10-01",
) -> pd.DataFrame:
    """Stream ``px_daily`` in entity batches from DuckDB, compute month-end technicals + excess returns.

    Keeps peak RAM well under 1 GB by batching entities and keeping only month-end
    universe rows (`adj_close > 0`, `med_value_60 >= 1e7`, `n_hist_250 >= 250`).
    """
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE t260_cal AS
            SELECT date, CAST(row_number() OVER (ORDER BY date) AS BIGINT) AS i
            FROM (SELECT DISTINCT date FROM px_daily
                  WHERE exch = 'NSE' AND date >= DATE '{warmup_start}' AND date <= DATE '{end}')"""
    )
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE t260_rebal AS
            SELECT date, i FROM (
              SELECT date, i, row_number() OVER (PARTITION BY date_trunc('month', date) ORDER BY date DESC) AS m
              FROM t260_cal WHERE date BETWEEN DATE '{start}' AND DATE '{end}'
            ) WHERE m = 1"""
    )
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE t260_bmi AS
            SELECT c.i, t.tri FROM index_tri t
            JOIN t260_cal c ON c.date = CAST(t.date AS DATE)
            WHERE UPPER(t.index_name) = '{BENCHMARK}' AND t.tri IS NOT NULL"""
    )

    rebal_dates = set(
        pd.to_datetime(con.execute("SELECT date FROM t260_rebal ORDER BY date").df()["date"])
    )
    sectors = con.execute(
        f"""SELECT p.entity_id, any_value(ci.sector) AS sector
           FROM ({isin_entity_sql(con)}) p
           JOIN company_industry ci ON ci.isin = p.isin
           WHERE ci.sector IS NOT NULL
           GROUP BY 1"""
    ).df()
    entities = [
        r[0]
        for r in con.execute(
            f"""SELECT entity_id FROM px_daily
                WHERE date BETWEEN DATE '{warmup_start}' AND DATE '{end}'
                GROUP BY entity_id
                HAVING MAX(value_inr) >= {MIN_VALUE_CRORE * 1e7}
                ORDER BY entity_id"""
        ).fetchall()
    ]
    if not entities:
        for tbl in ("t260_cal", "t260_rebal", "t260_bmi"):
            con.execute(f"DROP TABLE IF EXISTS {tbl}")
        return pd.DataFrame()

    chunks: List[pd.DataFrame] = []
    for pos in range(0, len(entities), entity_batch_size):
        batch = entities[pos : pos + entity_batch_size]
        bdf = pd.DataFrame({"entity_id": batch})
        con.register("_t260_batch", bdf)
        try:
            daily = con.execute(
                f"""WITH px AS (
                      SELECT p.entity_id, p.date, p.isin, p.symbol, p.close,
                             p.adj_high, p.adj_low, p.adj_close, p.adj_volume,
                             p.volume, p.value_inr, p.tr_close,
                             row_number() OVER (
                               PARTITION BY p.entity_id, p.date ORDER BY (p.exch = 'NSE') DESC
                             ) AS rn
                      FROM px_daily p
                      JOIN _t260_batch b ON p.entity_id = b.entity_id
                      WHERE p.date BETWEEN DATE '{warmup_start}' AND DATE '{end}'
                    ),
                    pxi AS (
                      SELECT px.entity_id, px.date, c.i, px.isin, px.symbol, px.close,
                             px.adj_high, px.adj_low, px.adj_close, px.adj_volume,
                             px.volume, px.value_inr, px.tr_close,
                             quantile_cont(px.value_inr, 0.5) OVER (
                               PARTITION BY px.entity_id ORDER BY c.i
                               ROWS BETWEEN 59 PRECEDING AND CURRENT ROW
                             ) AS med_value_60,
                             count(px.adj_close) OVER (
                               PARTITION BY px.entity_id ORDER BY c.i
                               ROWS BETWEEN 249 PRECEDING AND CURRENT ROW
                             ) AS n_hist_250
                      FROM px
                      JOIN t260_cal c ON c.date = px.date
                      WHERE px.rn = 1
                    ),
                    univ_ret AS (
                      SELECT p.entity_id, p.date,
                             p6.tr_close / NULLIF(p.tr_close, 0) - 1.0 - (b6.tri / NULLIF(b0.tri, 0) - 1.0) AS excess_126,
                             p12.tr_close / NULLIF(p.tr_close, 0) - 1.0 - (b12.tri / NULLIF(b0.tri, 0) - 1.0) AS excess_252
                      FROM pxi p
                      JOIN t260_rebal r ON r.i = p.i
                      LEFT JOIN pxi p6 ON p6.entity_id = p.entity_id AND p6.i = p.i + 126
                      LEFT JOIN pxi p12 ON p12.entity_id = p.entity_id AND p12.i = p.i + 252
                      LEFT JOIN t260_bmi b0 ON b0.i = p.i
                      LEFT JOIN t260_bmi b6 ON b6.i = p.i + 126
                      LEFT JOIN t260_bmi b12 ON b12.i = p.i + 252
                      WHERE p.adj_close > 0.0
                        AND p.med_value_60 >= {MIN_VALUE_CRORE * 1e7}
                        AND p.n_hist_250 >= {MIN_HISTORY_SESSIONS}
                    )
                    SELECT p.*, u.excess_126, u.excess_252
                    FROM pxi p
                    LEFT JOIN univ_ret u ON u.entity_id = p.entity_id AND u.date = p.date
                    ORDER BY p.entity_id, p.date"""
            ).df()
        finally:
            con.unregister("_t260_batch")

        if daily.empty:
            continue
        daily["date"] = pd.to_datetime(daily["date"])
        # Compute technicals per entity on full daily history, then keep month-end universe rows
        for _, g in daily.groupby("entity_id", sort=False):
            tech = compute_technicals_for_series(g)
            sub = tech[
                tech["date"].isin(rebal_dates)
                & (tech["adj_close"] > 0.0)
                & (tech["med_value_60"] >= MIN_VALUE_CRORE * 1e7)
                & (tech["n_hist_250"] >= MIN_HISTORY_SESSIONS)
            ].copy()
            if not sub.empty:
                chunks.append(sub[
                    [
                        "date", "entity_id", "isin", "symbol", "close", "adj_close",
                        "tr_close", "med_value_60", "n_hist_250",
                        *TECH_FACTORS, "excess_126", "excess_252",
                    ]
                ])

    for tbl in ("t260_cal", "t260_rebal", "t260_bmi"):
        con.execute(f"DROP TABLE IF EXISTS {tbl}")

    if not chunks:
        return pd.DataFrame()
    out = pd.concat(chunks, ignore_index=True)
    out = out.merge(sectors, on="entity_id", how="left")
    out["size"] = np.log(out["med_value_60"].where(out["med_value_60"] > 0.0))
    return out.sort_values(["date", "entity_id"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Shared IC / Newey-West / BH / 20-draw Same-Date Placebo Evaluation
# --------------------------------------------------------------------------- #
def assign_phase(dates: pd.Series) -> pd.Series:
    """Map dates to ``warmup`` / ``prove`` (2021-2025) / ``live`` (2026+) via trading_limits."""
    return pd.to_datetime(dates).dt.strftime("%Y-%m-%d").map(tl.phase_of)


def assign_size_tercile(panel: pd.DataFrame, size_col: str = "size") -> pd.Series:
    """Cross-sectional size tercile (small/mid/large) per rebalance date."""
    if size_col not in panel.columns:
        return pd.Series(pd.NA, index=panel.index, dtype="object")
    s = pd.to_numeric(panel[size_col], errors="coerce")

    def _cut(x: pd.Series) -> pd.Series:
        if x.notna().sum() < 15:
            return pd.Series(np.nan, index=x.index)
        return pd.qcut(x.rank(method="first"), 3, labels=["small", "mid", "large"])

    return s.groupby(panel["date"]).transform(_cut).astype("object")


def _rank_1d(a: np.ndarray) -> np.ndarray:
    """Average-tie ranks for a 1D finite NumPy array (matches pandas rank)."""
    n = len(a)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    order = np.argsort(a, kind="mergesort")
    sa = a[order]
    ranks = np.empty(n, dtype=np.float64)
    if n == 1 or np.all(sa[1:] != sa[:-1]):
        ranks[order] = np.arange(1.0, n + 1.0)
        return ranks
    diff = np.flatnonzero(sa[1:] != sa[:-1]) + 1
    starts = np.concatenate(([0], diff))
    ends = np.concatenate((diff, [n]))
    for s, e in zip(starts, ends):
        ranks[order[s:e]] = 0.5 * (s + e - 1) + 1.0
    return ranks


def _spearman_np(xv: np.ndarray, yv: np.ndarray, min_n: int = MIN_IC_NAMES) -> float:
    """Fast pure-NumPy Spearman correlation on 1D arrays; NaN when sample is too thin."""
    ok = np.isfinite(xv) & np.isfinite(yv)
    n = int(ok.sum())
    if n < min_n:
        return float("nan")
    xs = xv[ok]
    ys = yv[ok]
    if np.all(xs == xs[0]):
        return float("nan")
    rx = _rank_1d(xs)
    ry = _rank_1d(ys)
    dx = rx - rx.mean()
    dy = ry - ry.mean()
    denom = math.sqrt(float((dx @ dx) * (dy @ dy)))
    if denom <= 0.0:
        return float("nan")
    # Match factor_weights.spearman_ic guard: require >= 5 distinct target values
    if np.unique(ys).size < 5:
        return float("nan")
    return float((dx @ dy) / denom)


def _quintile_spread_np(xv: np.ndarray, yv: np.ndarray, min_n: int = MIN_IC_NAMES) -> float:
    """Top minus bottom quintile mean target using NumPy ranks."""
    ok = np.isfinite(xv) & np.isfinite(yv)
    n = int(ok.sum())
    if n < min_n:
        return float("nan")
    xs = xv[ok]
    if np.unique(xs).size < 5:
        return float("nan")
    ys = yv[ok]
    order = np.argsort(xs, kind="mergesort")
    buckets = (np.arange(n) * 5) // n
    ys_ord = ys[order]
    return float(ys_ord[buckets == 4].mean() - ys_ord[buckets == 0].mean())


def _monthly_ic_series(frame: pd.DataFrame, factor: str, target: str, min_n: int = MIN_IC_NAMES) -> pd.Series:
    d = frame[["date", factor, target]].dropna()
    if d.empty:
        return pd.Series(dtype=float)
    x_arr = pd.to_numeric(d[factor], errors="coerce").to_numpy(dtype=np.float64)
    y_arr = pd.to_numeric(d[target], errors="coerce").to_numpy(dtype=np.float64)
    vals: Dict[Any, float] = {}
    for dt, idx in d.groupby("date", sort=True).groups.items():
        pos = d.index.get_indexer(idx)
        ic = _spearman_np(x_arr[pos], y_arr[pos], min_n=min_n)
        if math.isfinite(ic):
            vals[dt] = ic
    return pd.Series(vals, dtype=float).sort_index()


def _same_date_placebo_null(
    frame: pd.DataFrame,
    factors: Sequence[str],
    targets: Sequence[str],
    lags_map: Mapping[str, int],
    draws: int = PLACEBO_DRAWS,
    seed: int = PLACEBO_SEED,
    min_n: int = MIN_IC_NAMES,
) -> Dict[Tuple[str, str], List[float]]:
    """Run ``draws`` same-date cross-sectional permutations preserving null masks."""
    null_abs_t: Dict[Tuple[str, str], List[float]] = {(f, t): [] for f in factors for t in targets}
    if draws <= 0 or frame.empty:
        return null_abs_t

    work = frame.sort_values("date").reset_index(drop=True)
    date_slices = [idx.to_numpy() for idx in work.groupby("date", sort=True).groups.values()]
    target_arrays = {t: pd.to_numeric(work[t], errors="coerce").to_numpy(dtype=np.float64) for t in targets}
    factor_arrays = {f: pd.to_numeric(work[f], errors="coerce").to_numpy(dtype=np.float64) for f in factors}
    rng = np.random.default_rng(seed)

    # Pre-check which (target, slice) have enough valid distinct target values
    target_valid: Dict[str, List[Tuple[np.ndarray, np.ndarray, np.ndarray]]] = {}
    for t, y_full in target_arrays.items():
        slices_t = []
        for pos in date_slices:
            yv = y_full[pos]
            y_ok = np.isfinite(yv)
            if y_ok.sum() >= min_n and np.unique(yv[y_ok]).size >= 5:
                slices_t.append((pos, yv, y_ok))
        target_valid[t] = slices_t

    for _ in range(draws):
        for f in factors:
            perm = factor_arrays[f].copy()
            for pos in date_slices:
                vals = perm[pos]
                ok = np.isfinite(vals)
                if ok.sum() > 1:
                    shuf = vals[ok].copy()
                    rng.shuffle(shuf)
                    vals[ok] = shuf
                    perm[pos] = vals
            for t in targets:
                ics: List[float] = []
                for pos, yv, y_ok in target_valid[t]:
                    xv = perm[pos]
                    ic = _spearman_np(xv[y_ok], yv[y_ok], min_n=min_n)
                    if math.isfinite(ic):
                        ics.append(ic)
                t_val = newey_west_tstat(ics, lags_map[t]) if len(ics) >= 3 else float("nan")
                if math.isfinite(t_val):
                    null_abs_t[(f, t)].append(abs(t_val))
    return null_abs_t


def evaluate_ic_grid(
    panel: pd.DataFrame,
    factors: Sequence[str],
    targets: Sequence[str],
    *,
    lags_map: Mapping[str, int],
    ex_post_factors: Iterable[str] = (),
    placebo_draws: int = PLACEBO_DRAWS,
    seed: int = PLACEBO_SEED,
    min_n: int = MIN_IC_NAMES,
    include_splits: bool = True,
    bh_m_total: Optional[int] = None,
) -> pd.DataFrame:
    """Evaluate monthly Spearman IC, Newey-West t, BH 10%, and 20-draw same-date placebo.

    ``ex_post_factors`` are scored identically but flagged ``is_ex_post_diagnostic=True``
    and excluded from the Benjamini-Hochberg promotion pool.
    """
    if panel.empty:
        return pd.DataFrame()

    ex_post_set = set(ex_post_factors)
    avail_factors = [f for f in factors if f in panel.columns and panel[f].notna().sum() >= min_n]
    avail_targets = [t for t in targets if t in panel.columns and panel[t].notna().sum() >= min_n]
    if not avail_factors or not avail_targets:
        return pd.DataFrame()

    work = panel.copy()
    work["date"] = pd.to_datetime(work["date"])
    if "phase" not in work.columns:
        work["phase"] = assign_phase(work["date"])
    if "size_tercile" not in work.columns:
        size_col = "size" if "size" in work.columns else ("med_value_60" if "med_value_60" in work.columns else "")
        work["size_tercile"] = assign_size_tercile(work, size_col) if size_col else pd.NA

    # FRAMEWORK s5: 2019-2020 is warm-up only; overall covers prove + live (2021+) when present
    non_warmup = work[work["phase"].isin(["prove", "live"])]
    overall_df = non_warmup if not non_warmup.empty else work
    subsets: List[Tuple[str, str, pd.DataFrame]] = [("overall", "all", overall_df)]
    if include_splits:
        for ph in ("prove", "live"):
            sub = work[work["phase"] == ph]
            if not sub.empty:
                subsets.append(("phase", ph, sub))
        if "sector" in overall_df.columns:
            for sec, sub in overall_df.dropna(subset=["sector"]).groupby("sector", sort=True):
                if len(sub) >= MIN_SPLIT_NAMES * 3:
                    subsets.append(("sector", str(sec), sub))
        for terc in ("small", "mid", "large"):
            sub = overall_df[overall_df["size_tercile"] == terc]
            if not sub.empty:
                subsets.append(("size", terc, sub))

    rows: List[Dict[str, Any]] = []
    for split_kind, split_val, sub in subsets:
        sub_min_n = min_n if split_kind in ("overall", "phase") else min(min_n, MIN_SPLIT_NAMES)
        sub_sorted = sub.sort_values("date").reset_index(drop=True)
        date_slices = [idx.to_numpy() for idx in sub_sorted.groupby("date", sort=True).groups.values()]
        pit_in_sub = [f for f in avail_factors if f not in ex_post_set]
        null_map = (
            _same_date_placebo_null(sub_sorted, pit_in_sub, avail_targets, lags_map, draws=placebo_draws, seed=seed, min_n=sub_min_n)
            if split_kind in ("overall", "phase") and placebo_draws > 0
            else {}
        )
        t_arrays = {t: pd.to_numeric(sub_sorted[t], errors="coerce").to_numpy(dtype=np.float64) for t in avail_targets}
        f_arrays = {f: pd.to_numeric(sub_sorted[f], errors="coerce").to_numpy(dtype=np.float64) for f in avail_factors}

        for target in avail_targets:
            lags = int(lags_map[target])
            y_all = t_arrays[target]
            for factor in avail_factors:
                x_all = f_arrays[factor]
                ics: List[float] = []
                spreads: List[float] = []
                covs: List[int] = []
                for pos in date_slices:
                    xv = x_all[pos]
                    yv = y_all[pos]
                    ok = np.isfinite(xv) & np.isfinite(yv)
                    n_ok = int(ok.sum())
                    if n_ok > 0:
                        covs.append(n_ok)
                    ic = _spearman_np(xv, yv, min_n=sub_min_n)
                    if math.isfinite(ic):
                        ics.append(ic)
                    sp = _quintile_spread_np(xv, yv, min_n=sub_min_n)
                    if math.isfinite(sp):
                        spreads.append(sp)

                n_months = len(ics)
                ic_arr = np.asarray(ics, dtype=np.float64)
                mean_ic = float(ic_arr.mean()) if n_months else float("nan")
                t_stat = newey_west_tstat(ic_arr, lags) if n_months >= 3 else float("nan")
                p_val = student_p(t_stat, n_months - 1) if math.isfinite(t_stat) and n_months >= 2 else 1.0
                sign_ref = 1.0 if (math.isfinite(mean_ic) and mean_ic >= 0) else -1.0
                hit_rate = float(((ic_arr * sign_ref) > 0).mean()) if n_months else float("nan")
                mean_cov = float(np.mean(covs)) if covs else 0.0
                null_ts = null_map.get((factor, target), [])
                if math.isfinite(t_stat) and null_ts:
                    plac_p = tl.placebo_p(abs(t_stat), null_ts)
                    plac_mean = float(np.mean(null_ts))
                    plac_max = float(np.max(null_ts))
                else:
                    plac_p = float("nan")
                    plac_mean = float("nan")
                    plac_max = float("nan")

                rows.append({
                    "split_kind": split_kind,
                    "split_value": split_val,
                    "target": target,
                    "factor": factor,
                    "is_ex_post_diagnostic": factor in ex_post_set,
                    "months": n_months,
                    "mean_coverage": mean_cov,
                    "mean_ic": mean_ic,
                    "nw_t": t_stat,
                    "p_value": p_val,
                    "hit_rate": hit_rate,
                    "q5_minus_q1": float(np.mean(spreads)) if spreads else float("nan"),
                    "placebo_p": plac_p,
                    "placebo_mean_abs_t": plac_mean,
                    "placebo_max_abs_t": plac_max,
                })

    out = pd.DataFrame(rows)
    if out.empty:
        return out

    # Benjamini-Hochberg 10% within each (split_kind, split_value), PIT factors only.
    # m_total counts all requested PIT (factor, target) pairs so unavailable factors count as p=1.
    requested_pit_m = (
        int(bh_m_total)
        if bh_m_total is not None
        else max(1, len([f for f in factors if f not in ex_post_set]) * len(targets))
    )
    out["bh_q"] = np.nan
    out["bh_survive"] = False
    for (sk, sv), idx in out.groupby(["split_kind", "split_value"]).groups.items():
        pit_idx = [i for i in idx if not bool(out.loc[i, "is_ex_post_diagnostic"])]
        if not pit_idx:
            continue
        pvals = [float(out.loc[i, "p_value"]) if math.isfinite(out.loc[i, "p_value"]) else 1.0 for i in pit_idx]
        padded = pvals + [1.0] * max(0, requested_pit_m - len(pvals))
        qvals = bh_fdr(padded)[: len(pvals)]
        surv = tl.bh_survivors(pvals, q=tl.BH_Q, m_total=max(len(pvals), requested_pit_m))
        for i, qv, sv_flag in zip(pit_idx, qvals, surv):
            out.loc[i, "bh_q"] = qv
            out.loc[i, "bh_survive"] = bool(sv_flag)
    return out.reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Stage 1: Fundamental Forecasting & Paired Error Evaluation
# --------------------------------------------------------------------------- #
def prepare_forward_panel(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize schema aliases and derive missing PIT/diagnostic ratios cleanly."""
    work = df.copy()
    work["date"] = pd.to_datetime(work["date"])
    if "entity_id" not in work.columns and "isin" in work.columns:
        work["entity_id"] = work["isin"]

    # Map forward_panel.parquet realised column aliases (`fwd_1y_*` -> `realised_*_1y`)
    for metric in ("rev", "pat", "ocf"):
        r_col = f"realised_{metric}_1y"
        fwd_col = f"fwd_1y_{metric}"
        if r_col not in work.columns and fwd_col in work.columns:
            work[r_col] = pd.to_numeric(work[fwd_col], errors="coerce")

    # Map excess return aliases (`ret_ex_6m` -> `excess_126`, `ret_ex_12m` -> `excess_252`)
    for canon, cands in (
        ("excess_126", ("ret_ex_6m", "excess_6m", "excess_ret_6m")),
        ("excess_252", ("ret_ex_12m", "excess_12m", "excess_ret_12m")),
    ):
        if canon not in work.columns:
            for c in cands:
                if c in work.columns:
                    work[canon] = pd.to_numeric(work[c], errors="coerce")
                    break

    # Derive implied_pat_growth if not supplied directly
    if "implied_pat_growth" not in work.columns and {"est_pat_1y", "ttm_pat"}.issubset(work.columns):
        denom = pd.to_numeric(work["ttm_pat"], errors="coerce")
        num = pd.to_numeric(work["est_pat_1y"], errors="coerce")
        work["implied_pat_growth"] = np.where(denom.abs() > 1e-6, (num - denom) / denom.abs(), np.nan)

    # Derive fwd_ey_1y <-> fwd_pe_1y reciprocals if one is absent
    if "fwd_ey_1y" not in work.columns and "fwd_pe_1y" in work.columns:
        pe = pd.to_numeric(work["fwd_pe_1y"], errors="coerce")
        work["fwd_ey_1y"] = np.where(pe > 0.0, 1.0 / pe, np.nan)
    if "fwd_pe_1y" not in work.columns and "fwd_ey_1y" in work.columns:
        ey = pd.to_numeric(work["fwd_ey_1y"], errors="coerce")
        work["fwd_pe_1y"] = np.where(ey > 0.0, 1.0 / ey, np.nan)

    # Derive realised growth if level + TTM exist
    for metric in ("rev", "pat", "ocf"):
        r_col = f"realised_{metric}_1y"
        t_col = f"ttm_{metric}"
        g_col = f"realised_{metric}_growth_1y"
        if g_col not in work.columns and {r_col, t_col}.issubset(work.columns):
            rv = pd.to_numeric(work[r_col], errors="coerce")
            tv = pd.to_numeric(work[t_col], errors="coerce")
            work[g_col] = np.where(tv.abs() > 1e-6, (rv - tv) / tv.abs(), np.nan)

    if "realised_ocf_pat_1y" not in work.columns and {"realised_ocf_1y", "realised_pat_1y"}.issubset(work.columns):
        ro = pd.to_numeric(work["realised_ocf_1y"], errors="coerce")
        rp = pd.to_numeric(work["realised_pat_1y"], errors="coerce")
        work["realised_ocf_pat_1y"] = np.where(rp > 1e-6, ro / rp, np.nan)

    # Ex-post forecast surprise (upper-bound diagnostic only, never PIT)
    for metric in ("rev", "pat", "ocf"):
        r_col = f"realised_{metric}_1y"
        e_col = f"est_{metric}_1y"
        s_col = f"surprise_{metric}"
        if s_col not in work.columns and {r_col, e_col}.issubset(work.columns):
            rv = pd.to_numeric(work[r_col], errors="coerce")
            ev = pd.to_numeric(work[e_col], errors="coerce")
            work[s_col] = np.where(ev.abs() > 1e-6, (rv - ev) / ev.abs(), np.nan)

        rg_col = f"realised_{metric}_growth_1y"
        eg_col = f"est_{metric}_growth_1y"
        sg_col = f"surprise_{metric}_growth"
        if sg_col not in work.columns and {rg_col, eg_col}.issubset(work.columns):
            work[sg_col] = pd.to_numeric(work[rg_col], errors="coerce") - pd.to_numeric(work[eg_col], errors="coerce")

    if "size" not in work.columns:
        for cand in ("mcap", "market_cap", "med_value_60"):
            if cand in work.columns:
                v = pd.to_numeric(work[cand], errors="coerce")
                work["size"] = np.log(v.where(v > 0.0))
                break

    # v2 panel columns (graceful fallback when absent on v1 parquet)
    if "is_financial" in work.columns:
        work["is_financial"] = work["is_financial"].fillna(False).astype(bool)
    elif "sector" in work.columns:
        work["is_financial"] = (
            work["sector"].astype(str).str.strip().str.lower().isin(FINANCIAL_SECTOR_NAMES)
        )
    else:
        work["is_financial"] = False

    if "is_exceptional_heavy" in work.columns:
        work["is_exceptional_heavy"] = work["is_exceptional_heavy"].fillna(False).astype(bool)
    else:
        work["is_exceptional_heavy"] = False

    if "split_between_filing_and_date" in work.columns:
        work["split_between_filing_and_date"] = work["split_between_filing_and_date"].fillna(False).astype(bool)
    else:
        work["split_between_filing_and_date"] = False

    if "ttm_pat_recurring" in work.columns:
        work["ttm_pat_recurring"] = pd.to_numeric(work["ttm_pat_recurring"], errors="coerce")
        if "earnings_yield_recurring" not in work.columns:
            for mcol in ("mcap", "market_cap"):
                if mcol in work.columns:
                    mc = pd.to_numeric(work[mcol], errors="coerce")
                    work["earnings_yield_recurring"] = np.where(mc > 0.0, work["ttm_pat_recurring"] / mc, np.nan)
                    break
    elif "earnings_yield_recurring" in work.columns:
        work["earnings_yield_recurring"] = pd.to_numeric(work["earnings_yield_recurring"], errors="coerce")

    work["phase"] = assign_phase(work["date"])
    if "size" in work.columns:
        work["size_tercile"] = assign_size_tercile(work, "size")
    else:
        work["size_tercile"] = pd.NA
    return work


def _abs_pct_error(est: pd.Series, realised: pd.Series) -> pd.Series:
    e = pd.to_numeric(est, errors="coerce")
    r = pd.to_numeric(realised, errors="coerce")
    return (e - r).abs() / r.abs().where(r.abs() > 1e-6)


def _direction_match(est: pd.Series, realised: pd.Series, base: Optional[pd.Series] = None) -> pd.Series:
    e = pd.to_numeric(est, errors="coerce")
    r = pd.to_numeric(realised, errors="coerce")
    if base is not None:
        b = pd.to_numeric(base, errors="coerce")
        valid = e.notna() & r.notna() & b.notna()
        return pd.Series(np.where(valid, ((e - b) > 0) == ((r - b) > 0), np.nan), index=est.index)
    valid = e.notna() & r.notna()
    return pd.Series(np.where(valid, (e > 0) == (r > 0), np.nan), index=est.index)


def _paired_summary(
    sub: pd.DataFrame,
    metric: str,
    model_col: str,
    realised_col: str,
    baseline_col: Optional[str],
    baseline_name: str,
    base_ttm_col: Optional[str],
    split_kind: str,
    split_val: str,
) -> Optional[Dict[str, Any]]:
    need = ["date", model_col, realised_col] + ([baseline_col] if baseline_col else [])
    d = sub.dropna(subset=need).copy()
    if d.empty:
        return None

    base = d[base_ttm_col] if (base_ttm_col and base_ttm_col in d.columns) else None
    ape_m = _abs_pct_error(d[model_col], d[realised_col])
    hit_m = _direction_match(d[model_col], d[realised_col], base=base)
    ic_m = _monthly_ic_series(d, model_col, realised_col, min_n=min(MIN_IC_NAMES, 10))

    row: Dict[str, Any] = {
        "split_kind": split_kind,
        "split_value": split_val,
        "metric": metric,
        "model_col": model_col,
        "baseline_name": baseline_name,
        "n": int(len(d)),
        "months": int(d["date"].nunique()),
        "model_ic": float(ic_m.mean()) if len(ic_m) else float("nan"),
        "model_ic_nw_t": newey_west_tstat(ic_m, NW_LAGS["12m"]) if len(ic_m) >= 3 else float("nan"),
        "model_mdape": float(ape_m.dropna().median()) if ape_m.notna().any() else float("nan"),
        "model_dir_hit": float(hit_m.dropna().mean()) if hit_m.notna().any() else float("nan"),
    }

    if baseline_col:
        ape_b = _abs_pct_error(d[baseline_col], d[realised_col])
        hit_b = _direction_match(d[baseline_col], d[realised_col], base=base)
        ic_b = _monthly_ic_series(d, baseline_col, realised_col, min_n=min(MIN_IC_NAMES, 10))
        valid_ape = ape_m.notna() & ape_b.notna()
        diff_ape = (ape_b - ape_m).where(valid_ape)
        d_diff = pd.DataFrame({"date": d["date"], "diff": diff_ape}).dropna()
        monthly_med_diff = d_diff.groupby("date", sort=True)["diff"].median() if not d_diff.empty else pd.Series(dtype=float)

        row.update({
            "baseline_col": baseline_col,
            "baseline_ic": float(ic_b.mean()) if len(ic_b) else float("nan"),
            "delta_ic": float(ic_m.mean() - ic_b.mean()) if len(ic_m) and len(ic_b) else float("nan"),
            "baseline_mdape": float(ape_b.dropna().median()) if ape_b.notna().any() else float("nan"),
            "delta_mdape": (
                float(ape_b.dropna().median() - ape_m.dropna().median())
                if ape_m.notna().any() and ape_b.notna().any()
                else float("nan")
            ),
            "paired_win_rate": float((ape_m[valid_ape] < ape_b[valid_ape]).mean()) if valid_ape.any() else float("nan"),
            "paired_diff_nw_t": newey_west_tstat(monthly_med_diff, NW_LAGS["12m"]) if len(monthly_med_diff) >= 3 else float("nan"),
            "baseline_dir_hit": float(hit_b.dropna().mean()) if hit_b.notna().any() else float("nan"),
            "delta_dir_hit": (
                float(hit_m.dropna().mean() - hit_b.dropna().mean())
                if hit_m.notna().any() and hit_b.notna().any()
                else float("nan")
            ),
        })
    return row


def evaluate_forecast_accuracy(panel: pd.DataFrame) -> pd.DataFrame:
    """Compute MdAPE, direction hit rate, and paired improvement vs naive TTM & trend."""
    if panel.empty:
        return pd.DataFrame()
    work = prepare_forward_panel(panel)

    specs: List[Tuple[str, str, str, Optional[str], str, Optional[str]]] = []
    for metric in ("rev", "pat", "ocf"):
        m_col = f"est_{metric}_1y"
        r_col = f"realised_{metric}_1y"
        n_col = f"est_{metric}_naive"
        t_col = f"est_{metric}_trend"
        ttm_col = f"ttm_{metric}"
        if {m_col, r_col}.issubset(work.columns):
            if n_col in work.columns:
                specs.append((metric, m_col, r_col, n_col, "naive_ttm", ttm_col))
            if t_col in work.columns:
                specs.append((metric, m_col, r_col, t_col, "trend", ttm_col))
            if n_col not in work.columns and t_col not in work.columns:
                specs.append((metric, m_col, r_col, None, "none", ttm_col))

        mg_col = f"est_{metric}_growth_1y"
        rg_col = f"realised_{metric}_growth_1y"
        ng_col = f"est_{metric}_growth_naive"
        tg_col = f"est_{metric}_growth_trend"
        if {mg_col, rg_col}.issubset(work.columns):
            if ng_col in work.columns:
                specs.append((f"{metric}_growth", mg_col, rg_col, ng_col, "naive_ttm", None))
            if tg_col in work.columns:
                specs.append((f"{metric}_growth", mg_col, rg_col, tg_col, "trend", None))
            if ng_col not in work.columns and tg_col not in work.columns:
                specs.append((f"{metric}_growth", mg_col, rg_col, None, "none", None))

    if not specs:
        return pd.DataFrame()

    subsets: List[Tuple[str, str, pd.DataFrame]] = [("overall", "all", work)]
    for ph in ("prove", "live"):
        sub = work[work["phase"] == ph]
        if not sub.empty:
            subsets.append(("phase", ph, sub))
    if "sector" in work.columns:
        for sec, sub in work.dropna(subset=["sector"]).groupby("sector", sort=True):
            if len(sub) >= 30:
                subsets.append(("sector", str(sec), sub))
    for terc in ("small", "mid", "large"):
        sub = work[work["size_tercile"] == terc]
        if not sub.empty:
            subsets.append(("size", terc, sub))

    rows: List[Dict[str, Any]] = []
    for split_kind, split_val, sub in subsets:
        for metric, m_col, r_col, b_col, b_name, ttm_col in specs:
            res = _paired_summary(sub, metric, m_col, r_col, b_col, b_name, ttm_col, split_kind, split_val)
            if res is not None:
                rows.append(res)
    return pd.DataFrame(rows)


def run_stage1(panel: pd.DataFrame, *, placebo_draws: int = PLACEBO_DRAWS) -> Dict[str, pd.DataFrame]:
    """Run Stage-1 Fundamental Forecasting backtest (rank IC + paired error vs naive/trend)."""
    work = prepare_forward_panel(panel)
    lags_map = {t: NW_LAGS["12m"] for t in STAGE1_TARGETS}
    ic_df = evaluate_ic_grid(
        work,
        STAGE1_PIT_FACTORS,
        STAGE1_TARGETS,
        lags_map=lags_map,
        placebo_draws=placebo_draws,
        seed=PLACEBO_SEED,
    )
    acc_df = evaluate_forecast_accuracy(work)
    return {"ic": ic_df, "accuracy": acc_df}


# --------------------------------------------------------------------------- #
# Stage 2: Price-Action & Re-rating Backtest
# --------------------------------------------------------------------------- #
def _normalize_return_targets(panel: pd.DataFrame) -> pd.DataFrame:
    work = panel.copy()
    aliases = {
        "excess_126": ("excess_6m", "excess_ret_6m"),
        "excess_252": ("excess_12m", "excess_ret_12m"),
    }
    for canon, cands in aliases.items():
        if canon not in work.columns:
            for c in cands:
                if c in work.columns:
                    work[canon] = pd.to_numeric(work[c], errors="coerce")
                    break
    return work


def _evaluate_financial_ocf_slices(
    work: pd.DataFrame,
    targets: Sequence[str],
    lags_map: Mapping[str, int],
    *,
    bh_m_total: int,
    placebo_draws: int,
    seed: int,
) -> pd.DataFrame:
    """Evaluate OCF yields separately on ``non_financial`` and ``financial`` slices vs ``all``.

    Uses ``bh_m_total`` from the full Stage-2 PIT pool so subgroup slices never
    weaken multiple-testing control.
    """
    ocf_factors = [f for f in OCF_SLICE_FACTORS if f in work.columns and work[f].notna().sum() >= MIN_SPLIT_NAMES]
    if not ocf_factors or "is_financial" not in work.columns:
        return pd.DataFrame()

    is_fin = work["is_financial"].fillna(False).astype(bool)
    slice_specs: List[Tuple[str, str, pd.DataFrame, int]] = []
    non_fin = work[~is_fin]
    if not non_fin.empty:
        slice_specs.append(("financial_slice", "non_financial", non_fin, MIN_IC_NAMES))
        for ph in ("prove", "live"):
            sub = non_fin[non_fin["phase"] == ph]
            if not sub.empty:
                slice_specs.append(("financial_slice_phase", f"non_financial_{ph}", sub, MIN_IC_NAMES))

    fin = work[is_fin]
    if len(fin) >= MIN_SPLIT_NAMES * 3:
        slice_specs.append(("financial_slice", "financial", fin, MIN_SPLIT_NAMES))
        for ph in ("prove", "live"):
            sub = fin[fin["phase"] == ph]
            if len(sub) >= MIN_SPLIT_NAMES * 3:
                slice_specs.append(("financial_slice_phase", f"financial_{ph}", sub, MIN_SPLIT_NAMES))

    parts: List[pd.DataFrame] = []
    for idx_s, (sk, sv, df_slice, min_n_s) in enumerate(slice_specs):
        ic_slice = evaluate_ic_grid(
            df_slice,
            ocf_factors,
            targets,
            lags_map=lags_map,
            placebo_draws=placebo_draws,
            seed=seed + 10 + idx_s,
            min_n=min_n_s,
            include_splits=False,
            bh_m_total=bh_m_total,
        )
        if not ic_slice.empty:
            ic_slice["split_kind"] = sk
            ic_slice["split_value"] = sv
            parts.append(ic_slice)
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def run_stage2(panel: pd.DataFrame, *, placebo_draws: int = PLACEBO_DRAWS) -> pd.DataFrame:
    """Run Stage-2 Price-Action & Re-rating backtest on 6m / 12m excess returns.

    Ex-post forecast surprises (``surprise_*``) are scored as an explicit
    ``is_ex_post_diagnostic=True`` upper-bound benchmark and never enter BH.
    Also reports ``financial_slice`` (``non_financial`` vs ``financial``) for
    ``ocf_yield`` and ``fwd_ocf_yield_1y`` alongside ``overall/all``.
    """
    work = _normalize_return_targets(prepare_forward_panel(panel))
    opt_v2 = [
        f for f in STAGE2_V2_OPTIONAL_FACTORS
        if f in work.columns and work[f].notna().sum() >= MIN_IC_NAMES
    ]
    pit_factors = [*STAGE2_PIT_FACTORS, *opt_v2]
    all_factors = [*pit_factors, *STAGE2_EX_POST_DIAGNOSTICS]
    targets = ["excess_126", "excess_252"]
    lags_map = {"excess_126": NW_LAGS["6m"], "excess_252": NW_LAGS["12m"]}
    base = evaluate_ic_grid(
        work,
        all_factors,
        targets,
        lags_map=lags_map,
        ex_post_factors=STAGE2_EX_POST_DIAGNOSTICS,
        placebo_draws=placebo_draws,
        seed=PLACEBO_SEED + 100,
    )
    if base.empty:
        return base
    slices = _evaluate_financial_ocf_slices(
        work,
        targets,
        lags_map,
        bh_m_total=len(pit_factors) * len(targets),
        placebo_draws=placebo_draws,
        seed=PLACEBO_SEED + 200,
    )
    if slices.empty:
        return base
    return pd.concat([base, slices], ignore_index=True)


# --------------------------------------------------------------------------- #
# Stage 3: FRAMEWORK Book Backtest (trading_limits.py)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class BookSpec:
    """Candidate long-only monthly-rebalanced portfolio specification."""

    name: str
    score_cols: Tuple[str, ...]
    weights: Tuple[float, ...]
    require_tech_confirm: bool = False
    apply_v1_veto: bool = False
    apply_v2_veto: bool = False
    apply_reg30_veto: bool = False
    top_n: int = 20
    description: str = ""
    exclude_financial_ocf: bool = False
    exclude_split_gap: bool = False
    exclude_exceptional_heavy: bool = False
    target_ann_vol: Optional[float] = None
    vol_lookback_days: int = 20
    trailing_stop_pct: Optional[float] = None
    trailing_stop_atr_mult: Optional[float] = None
    regime_gate: bool = False
    regime_bear_scale: float = 0.50
    regime_sma_window: int = 200
    breadth_gate: bool = False
    breadth_low_thresh: float = 0.45
    breadth_low_scale: float = 0.40
    inv_vol_power: float = 0.0
    dd_brake_start: Optional[float] = None
    dd_brake_full: Optional[float] = None
    dd_brake_min_scale: float = 0.10
    dd_brake_power: float = 1.5


V1_BOOKS: Tuple[BookSpec, ...] = (
    BookSpec(
        name="fwd_ey_only",
        score_cols=("fwd_ey_1y",),
        weights=(1.0,),
        description="1y Forward EY top-20 equal weight",
    ),
    BookSpec(
        name="fwd_ey_margin",
        score_cols=("fwd_ey_1y", "op_margin_pctile"),
        weights=(0.5, 0.5),
        description="1y Forward EY + Margin Pctile",
    ),
    BookSpec(
        name="fwd_ey_margin_v12",
        score_cols=("fwd_ey_1y", "op_margin_pctile"),
        weights=(0.5, 0.5),
        apply_v1_veto=True,
        apply_v2_veto=True,
        description="1y Forward EY + Margin Pctile + T-235 V1/V2 vetoes",
    ),
    BookSpec(
        name="fwd_ey_ocf_tech",
        score_cols=("fwd_ey_1y", "fwd_ocf_yield_1y"),
        weights=(0.5, 0.5),
        require_tech_confirm=True,
        description="1y Forward EY + Fwd OCF Yield + Technical Confirm",
    ),
    BookSpec(
        name="fwd_ey_ocf_tech_v12",
        score_cols=("fwd_ey_1y", "fwd_ocf_yield_1y"),
        weights=(0.5, 0.5),
        require_tech_confirm=True,
        apply_v1_veto=True,
        apply_v2_veto=True,
        description="1y Forward EY + Fwd OCF Yield + Technical Confirm + T-235 V1/V2 vetoes",
    ),
    BookSpec(
        name="tech_momentum_only",
        score_cols=("tech_52w_high_prox", "tech_dist_sma200"),
        weights=(0.5, 0.5),
        require_tech_confirm=True,
        description="Classic Technicals baseline (52w High Prox + SMA200 Dist)",
    ),
)

V2_BOOKS: Tuple[BookSpec, ...] = (
    BookSpec(
        name="v2_tech_ey_volscaled",
        score_cols=("tech_52w_high_prox", "earnings_yield", "ocf_yield"),
        weights=(1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0),
        apply_v1_veto=True,
        apply_v2_veto=True,
        exclude_financial_ocf=True,
        exclude_split_gap=True,
        exclude_exceptional_heavy=True,
        target_ann_vol=0.08,
        vol_lookback_days=20,
        description="v2 52w High Prox + EY + Non-Fin OCF Yield + V1/V2 + 8% causal vol target",
    ),
    BookSpec(
        name="v2_tech_fwd_ey_volscaled",
        score_cols=("tech_52w_high_prox", "fwd_ey_1y", "op_margin_pctile"),
        weights=(1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0),
        apply_v1_veto=True,
        apply_v2_veto=True,
        exclude_split_gap=True,
        exclude_exceptional_heavy=True,
        target_ann_vol=0.08,
        vol_lookback_days=20,
        description="v2 52w High Prox + Clean Fwd EY + Margin Pctile + V1/V2 + 8% causal vol target",
    ),
    BookSpec(
        name="v2_combo_tranche_stop",
        score_cols=("tech_52w_high_prox", "tech_dist_sma200", "earnings_yield", "fwd_ey_1y"),
        weights=(0.25, 0.25, 0.25, 0.25),
        apply_v1_veto=True,
        apply_v2_veto=True,
        exclude_split_gap=True,
        exclude_exceptional_heavy=True,
        target_ann_vol=0.08,
        vol_lookback_days=20,
        trailing_stop_pct=0.08,
        trailing_stop_atr_mult=2.5,
        description="v2 Tech+EY+FwdEY + V1/V2 + 8% vol target + -8%/2.5xATR trailing stop",
    ),
    BookSpec(
        name="v2_pure_tech_volscaled",
        score_cols=("tech_52w_high_prox", "tech_dist_sma200"),
        weights=(0.5, 0.5),
        apply_v1_veto=True,
        apply_v2_veto=True,
        target_ann_vol=0.08,
        vol_lookback_days=20,
        description="v2 52w High Prox + SMA200 Dist + V1/V2 + 8% causal vol target",
    ),
)

V3_BOOKS: Tuple[BookSpec, ...] = (
    BookSpec(
        name="v3_nonfin_fwd_ocf_regime",
        score_cols=("tech_52w_high_prox", "fwd_ocf_yield_1y", "earnings_yield_recurring"),
        weights=(1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0),
        apply_v1_veto=True,
        apply_v2_veto=True,
        apply_reg30_veto=True,
        exclude_financial_ocf=True,
        exclude_split_gap=True,
        exclude_exceptional_heavy=True,
        target_ann_vol=0.065,
        vol_lookback_days=20,
        regime_gate=True,
        regime_bear_scale=0.50,
        description="v3 52w High Prox + Non-Fin Fwd OCF + Recurring EY + Reg30 + V1/V2 + 6.5% vol + NIFTY500 SMA200 gate",
    ),
    BookSpec(
        name="v3_combo_ey_ocf_regime",
        score_cols=(
            "tech_52w_high_prox",
            "tech_dist_sma200",
            "earnings_yield_recurring",
            "fwd_ocf_yield_1y",
            "fwd_ey_1y",
        ),
        weights=(0.2, 0.2, 0.2, 0.2, 0.2),
        apply_v1_veto=True,
        apply_v2_veto=True,
        apply_reg30_veto=True,
        exclude_financial_ocf=True,
        exclude_split_gap=True,
        exclude_exceptional_heavy=True,
        target_ann_vol=0.065,
        vol_lookback_days=20,
        regime_gate=True,
        regime_bear_scale=0.50,
        description="v3 Tech + Recurring EY + Non-Fin Fwd OCF + Fwd EY + Reg30 + V1/V2 + 6.5% vol + NIFTY500 SMA200 gate",
    ),
    BookSpec(
        name="v3_combo_stop_regime",
        score_cols=(
            "tech_52w_high_prox",
            "tech_dist_sma200",
            "earnings_yield_recurring",
            "fwd_ocf_yield_1y",
            "fwd_ey_1y",
        ),
        weights=(0.2, 0.2, 0.2, 0.2, 0.2),
        apply_v1_veto=True,
        apply_v2_veto=True,
        apply_reg30_veto=True,
        exclude_financial_ocf=True,
        exclude_split_gap=True,
        exclude_exceptional_heavy=True,
        target_ann_vol=0.065,
        vol_lookback_days=20,
        trailing_stop_pct=0.12,
        trailing_stop_atr_mult=3.5,
        regime_gate=True,
        regime_bear_scale=0.50,
        description="v3 Combo EY/OCF + Reg30 + V1/V2 + 6.5% vol + wide -12%/3.5xATR stop + NIFTY500 SMA200 gate",
    ),
    BookSpec(
        name="v3_pure_tech_regime",
        score_cols=("tech_52w_high_prox", "tech_dist_sma200"),
        weights=(0.5, 0.5),
        apply_v1_veto=True,
        apply_v2_veto=True,
        apply_reg30_veto=True,
        target_ann_vol=0.065,
        vol_lookback_days=20,
        regime_gate=True,
        regime_bear_scale=0.50,
        description="v3 52w High Prox + SMA200 Dist + Reg30 + V1/V2 + 6.5% vol + NIFTY500 SMA200 gate",
    ),
)

DEFAULT_BOOKS: Tuple[BookSpec, ...] = (*V1_BOOKS, *V2_BOOKS, *V3_BOOKS)


def compute_composite_score(
    df: pd.DataFrame,
    score_cols: Sequence[str],
    weights: Sequence[float],
) -> pd.Series:
    """Cross-sectional percentile-rank composite score per rebalance date."""
    if df.empty:
        return pd.Series(dtype=float)
    avail = [(c, w) for c, w in zip(score_cols, weights) if c in df.columns and df[c].notna().any()]
    if not avail:
        return pd.Series(np.nan, index=df.index, dtype=float)
    # Use fallback ocf_yield if fwd_ocf_yield_1y is missing
    total = pd.Series(0.0, index=df.index, dtype=float)
    w_sum = pd.Series(0.0, index=df.index, dtype=float)
    for col, w in avail:
        ranks = df.groupby("date")[col].rank(pct=True)
        ok = ranks.notna()
        total = total.add(ranks.fillna(0.0) * w, fill_value=0.0)
        w_sum = w_sum.add(np.where(ok, abs(w), 0.0))
    return total.where(w_sum > 0.0) / w_sum.where(w_sum > 0.0)


def build_t235_vetoes_from_duckdb(
    con: duckdb.DuckDBPyConnection,
    start: str = "2019-01-01",
    end: str = "2026-12-04",
) -> pd.DataFrame:
    """Compute T-235 V1 (bad_quarter) and V2 (volume_spike_up) PIT events from DuckDB."""
    from reality_engine.research import flow_signals as fs

    mkt, _ = fs.market_events(con, start, end)
    v2 = mkt[mkt["signal"] == "volume_spike_up"][["company", "date_known", "signal"]].copy()
    cal = fs.trading_calendar(con, "2010-01-01", end)
    v1_all = fs.results_events(con, cal, start)
    v1 = v1_all[v1_all["signal"] == "bad_quarter"][["company", "date_known", "signal"]].copy()
    out = pd.concat([v1, v2], ignore_index=True)
    if out.empty:
        return pd.DataFrame(columns=["entity_id", "date_known", "signal"])
    out = out.rename(columns={"company": "entity_id"})
    out["date_known"] = pd.to_datetime(out["date_known"]).dt.strftime("%Y-%m-%d")
    return out.drop_duplicates(["entity_id", "date_known", "signal"]).reset_index(drop=True)


def load_index_closes_from_duckdb(
    con: duckdb.DuckDBPyConnection,
    start: str = "2019-01-01",
    end: str = "2026-12-04",
) -> Dict[str, List[Tuple[str, float]]]:
    """Load the 5 FRAMEWORK benchmark indices plus ``NIFTY 500`` from DuckDB."""
    names = (*tl.BENCHMARK_CANDIDATES, BENCHMARK)
    aliases = {name.upper(): name for name in names}
    out: Dict[str, List[Tuple[str, float]]] = {name: [] for name in names}
    rows = con.execute(
        """SELECT UPPER(index_name) AS nm, CAST(date AS VARCHAR) AS dt, tri
           FROM index_tri
           WHERE CAST(date AS DATE) BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) AND tri IS NOT NULL
           ORDER BY dt""",
        [start, end],
    ).fetchall()
    for nm, dt, tri in rows:
        if nm in aliases and tri is not None and math.isfinite(float(tri)) and float(tri) > 0.0:
            out[aliases[nm]].append((str(dt)[:10], float(tri)))
    return out


def load_daily_market_from_duckdb(
    con: duckdb.DuckDBPyConnection,
    entities: Sequence[str],
    start: str = "2020-11-01",
    end: str = "2026-12-04",
) -> pd.DataFrame:
    """Load daily raw close, TR open/close, and traded value for selected entities (RAM-safe)."""
    if not entities:
        return pd.DataFrame()
    edf = pd.DataFrame({"entity_id": sorted(set(entities))})
    con.register("_t260_book_ent", edf)
    try:
        df = con.execute(
            """WITH px AS (
                 SELECT p.entity_id, CAST(p.date AS VARCHAR) AS date,
                        p.close AS raw_close,
                        COALESCE(p.adj_open * NULLIF(p.cum_div_factor, 0), p.tr_close, p.adj_close, p.close) AS tr_open,
                        COALESCE(p.tr_close, p.adj_close, p.close) AS tr_close,
                        p.adj_high, p.adj_low, p.adj_close,
                        p.value_inr,
                        row_number() OVER (PARTITION BY p.entity_id, p.date ORDER BY (p.exch = 'NSE') DESC) AS rn
                 FROM px_daily p
                 JOIN _t260_book_ent e ON p.entity_id = e.entity_id
                 WHERE p.date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
               )
               SELECT entity_id, date, raw_close, tr_open, tr_close, adj_high, adj_low, adj_close, value_inr
               FROM px WHERE rn = 1
               ORDER BY entity_id, date""",
            [start, end],
        ).df()
    finally:
        con.unregister("_t260_book_ent")
    return df


def _build_b5_daily_series(
    trading_days: Sequence[str],
    index_closes: Mapping[str, Sequence[Tuple[Any, Any]]],
) -> Tuple[List[float], List[Optional[str]], Dict[str, Any]]:
    """Build chained B5 daily unit NAV (gross & after-tax/cost) using ``choose_benchmark``.

    Each month picks its benchmark strictly before the month's 1st day using trailing
    12-month return (zero hindsight). Chaining daily returns avoids level splices.
    ``net_nav`` starts at 1.0 before the initial 0.15% entry cost, charges 0.15% on
    each side of an index switch, and realizes terminal exit cost & tax on the last day.
    """
    if not trading_days:
        return [], [], {"choices": [], "net_nav": []}

    idx_maps: Dict[str, Dict[str, float]] = {}
    for name, pairs in index_closes.items():
        idx_maps[name] = {str(d)[:10]: float(v) for d, v in pairs if v is not None and float(v) > 0.0}

    month_choices: Dict[str, Dict[str, Any]] = {}
    months = sorted({d[:7] for d in trading_days})
    for ym in months:
        choice = tl.choose_benchmark(index_closes, f"{ym}-01")
        month_choices[ym] = choice

    chosen_names: List[Optional[str]] = []
    gross_nav: List[float] = []
    net_nav: List[float] = []
    half_cost = tl.ROUND_TRIP_COST / 2.0
    nav_g = 1.0
    capital_n = 1.0 / (1.0 + half_cost)
    val_n = capital_n
    leg_start = trading_days[0]
    fy_used: Dict[str, float] = {}
    last_close: Dict[str, float] = {}

    for t, day in enumerate(trading_days):
        nm = month_choices[day[:7]]["index"]
        chosen_names.append(nm)
        if t == 0 or nm is None:
            for k, m_all in idx_maps.items():
                if day in m_all:
                    last_close[k] = m_all[day]
            gross_nav.append(nav_g)
            net_nav.append(1.0)
            continue

        prev_nm = chosen_names[t - 1]
        if nm != prev_nm and prev_nm is not None:
            gain = val_n - capital_n
            fy = tl.sb.fy_of(day)
            res = tl.post_tax_gain(leg_start, day, gain, fy_ltcg_used=fy_used.get(fy, 0.0))
            fy_used[res["fy"]] = fy_used.get(res["fy"], 0.0) + res["exempt_used"]
            cash_after = val_n - res["tax"] - val_n * half_cost
            capital_n = max(0.0, cash_after / (1.0 + half_cost))
            val_n = capital_n
            leg_start = day

        m = idx_maps.get(nm, {})
        c_now = m.get(day)
        c_prev = last_close.get(nm)
        ret = (c_now / c_prev) if (c_now and c_prev and c_prev > 0.0) else 1.0
        for k, m_all in idx_maps.items():
            if day in m_all:
                last_close[k] = m_all[day]
        nav_g *= ret
        val_n *= ret

        if t == len(trading_days) - 1:
            gain = val_n - capital_n
            fy = tl.sb.fy_of(day)
            res = tl.post_tax_gain(leg_start, day, gain, fy_ltcg_used=fy_used.get(fy, 0.0))
            fy_used[res["fy"]] = fy_used.get(res["fy"], 0.0) + res["exempt_used"]
            val_n = max(0.0, val_n - res["tax"] - val_n * half_cost)

        gross_nav.append(nav_g)
        net_nav.append(val_n)

    return gross_nav, chosen_names, {"choices": list(month_choices.values()), "net_nav": net_nav}


def _compute_adv_series(values: Sequence[Optional[float]]) -> List[Optional[float]]:
    """Strictly causal 20-valid-session ADV using ``trading_limits.adv_traded_value``."""
    valid_hist: List[float] = []
    out: List[Optional[float]] = []
    for v in values:
        fv = tl._valid(v)
        if fv is not None:
            valid_hist.append(fv)
            if len(valid_hist) > tl.ADV_WINDOW_SESSIONS:
                valid_hist = valid_hist[-tl.ADV_WINDOW_SESSIONS :]
        out.append(sum(valid_hist) / len(valid_hist) if len(valid_hist) >= tl.ADV_MIN_SESSIONS else None)
    return out


def _period_return_stats_from_returns(rets_in: Sequence[float]) -> Dict[str, float]:
    """Per-session Sharpe, skewness, and kurtosis (normal=3.0) from a return vector."""
    rets = np.asarray(rets_in, dtype=np.float64)
    rets = rets[np.isfinite(rets)]
    if len(rets) < 2:
        return {"sharpe_period": float("nan"), "sharpe_ann": float("nan"), "skew": 0.0, "kurt": 3.0, "n_obs": len(rets)}
    mu = float(np.mean(rets))
    sd = float(np.std(rets, ddof=1))
    if sd <= 1e-12:
        return {"sharpe_period": 0.0, "sharpe_ann": 0.0, "skew": 0.0, "kurt": 3.0, "n_obs": len(rets)}
    z = (rets - mu) / sd
    sr = mu / sd
    return {
        "sharpe_period": sr,
        "sharpe_ann": sr * math.sqrt(252.0),
        "skew": float(np.mean(z ** 3)),
        "kurt": float(np.mean(z ** 4)),
        "n_obs": len(rets),
    }


def _period_return_stats(navs: Sequence[float]) -> Dict[str, float]:
    """Per-session Sharpe, skewness, and kurtosis (normal=3.0) from a NAV series."""
    arr = np.asarray(navs, dtype=np.float64)
    if len(arr) < 3 or np.any(arr <= 0.0):
        return {"sharpe_period": float("nan"), "sharpe_ann": float("nan"), "skew": 0.0, "kurt": 3.0, "n_obs": 0}
    return _period_return_stats_from_returns(arr[1:] / arr[:-1] - 1.0)


def _prepare_book_signals(
    signals_df: pd.DataFrame,
    spec: BookSpec,
    active_days: Sequence[str],
) -> Tuple[pd.DataFrame, List[str], int]:
    """Apply book cleanliness filters, financial-OCF masking, and composite scoring."""
    sig = signals_df.copy()
    sig["date"] = pd.to_datetime(sig["date"]).dt.strftime("%Y-%m-%d")
    all_sig_dates = sorted(sig["date"].unique().tolist())
    if "fwd_ocf_yield_1y" not in sig.columns and "ocf_yield" in sig.columns:
        sig["fwd_ocf_yield_1y"] = sig["ocf_yield"]

    excluded_mask = pd.Series(False, index=sig.index)
    if spec.exclude_split_gap and "split_between_filing_and_date" in sig.columns:
        excluded_mask = excluded_mask | sig["split_between_filing_and_date"].fillna(False).astype(bool)
    if spec.exclude_exceptional_heavy and "is_exceptional_heavy" in sig.columns:
        excluded_mask = excluded_mask | sig["is_exceptional_heavy"].fillna(False).astype(bool)

    clean_excluded_count = 0
    if excluded_mask.any():
        if len(active_days) >= 2:
            in_phase = (sig["date"] >= active_days[0]) & (sig["date"] <= active_days[-2])
            clean_excluded_count = int((excluded_mask & in_phase).sum())
        else:
            clean_excluded_count = int(excluded_mask.sum())
        sig = sig.loc[~excluded_mask].copy()

    if spec.exclude_financial_ocf and "is_financial" in sig.columns:
        fin_mask = sig["is_financial"].fillna(False).astype(bool)
        if fin_mask.any():
            for ocf_col in OCF_SLICE_FACTORS:
                if ocf_col in sig.columns:
                    sig.loc[fin_mask, ocf_col] = np.nan

    sig["composite_score"] = compute_composite_score(sig, spec.score_cols, spec.weights)

    if "technical_confirm" not in sig.columns:
        has_sma200 = "tech_dist_sma200" in sig.columns and sig["tech_dist_sma200"].notna().any()
        has_52w = "tech_52w_high_prox" in sig.columns and sig["tech_52w_high_prox"].notna().any()
        if not (has_sma200 or has_52w):
            # Never silently open the penny exception or technical gate without actual technicals
            sig["technical_confirm"] = False
        else:
            cond = pd.Series(True, index=sig.index)
            if has_sma200:
                cond = cond & (sig["tech_dist_sma200"] > 0.0)
            if has_52w:
                cond = cond & (sig["tech_52w_high_prox"] >= 0.75)
            sig["technical_confirm"] = cond.fillna(False)
    if "structural_shift" not in sig.columns:
        # Proxy assumption when explicit structural_shift column is absent: >=25% implied 1y PAT growth
        if "implied_pat_growth" in sig.columns and sig["implied_pat_growth"].notna().any():
            sig["structural_shift"] = sig["implied_pat_growth"].fillna(0.0) >= 0.25
        elif "est_pat_1y" in sig.columns and "ttm_pat" in sig.columns:
            sig["structural_shift"] = (sig["est_pat_1y"] > sig["ttm_pat"] * 1.25).fillna(False)
        else:
            sig["structural_shift"] = False

    return sig, all_sig_dates, clean_excluded_count


def _causal_vol_scale_weight(
    desired_alloc: Mapping[str, float],
    open_nav: float,
    s_date: str,
    all_days: Sequence[str],
    market_ctx: "_Stage3MarketContext",
    target_ann_vol: Optional[float],
    lookback_days: int = 20,
) -> float:
    """Compute causal ``min(1.0, target_ann_vol / trailing_20d_portfolio_vol)`` using ``<= s_date``.

    Since ``s_date < exec_day`` (``[t-lookback .. t-1]`` relative to execution day ``t``),
    every close used precedes the rebalance open. Remaining weight stays in 0% cash.
    """
    if target_ann_vol is None or float(target_ann_vol) <= 0.0 or not desired_alloc or open_nav <= 0.0:
        return 1.0

    s_pos = bisect.bisect_right(all_days, s_date) - 1
    min_obs = max(5, min(10, int(lookback_days) // 2))
    if s_pos < min_obs:
        return 1.0

    weights = [
        (market_ctx.ent_to_idx.get(ent), val / open_nav)
        for ent, val in desired_alloc.items()
        if val > 0.0
    ]
    if not weights:
        return 1.0

    close_mat = market_ctx.close_mat
    start_k = max(1, s_pos - int(lookback_days) + 1)
    port_rets: List[float] = []
    for k in range(start_k, s_pos + 1):
        r_port = 0.0
        valid_pairs = 0
        for ei, w in weights:
            if ei is None:
                continue
            c_cur = float(close_mat[ei, k])
            c_prev = float(close_mat[ei, k - 1])
            if c_cur == c_cur and c_prev == c_prev and c_prev > 0.0:
                r_port += w * (c_cur / c_prev - 1.0)
                valid_pairs += 1
        if valid_pairs > 0:
            port_rets.append(r_port)

    if len(port_rets) < min_obs:
        return 1.0
    vol_daily = float(np.std(port_rets, ddof=1))
    ann_vol = vol_daily * math.sqrt(252.0)
    if not math.isfinite(ann_vol) or ann_vol <= 1e-8:
        return 1.0
    return float(min(1.0, float(target_ann_vol) / ann_vol))


def _parse_benchmark_series(
    index_closes: Mapping[str, Sequence[Tuple[Any, Any]]],
    index_name: str = BENCHMARK,
) -> Tuple[List[str], List[float]]:
    """Return sorted unique ``(date_str, tri)`` vectors for ``index_name``."""
    by_date: Dict[str, float] = {}
    for dt, val in (index_closes or {}).get(index_name) or []:
        fv = tl._valid(val)
        if fv is None:
            continue
        by_date[str(dt)[:10]] = fv
    if not by_date:
        return [], []
    dates_s = sorted(by_date)
    return dates_s, [by_date[d] for d in dates_s]


def _causal_regime_scale_weight(
    bench_dates: Sequence[str],
    bench_vals: Sequence[float],
    s_date: str,
    *,
    bear_scale: float = 0.50,
    sma_window: int = 200,
) -> float:
    """Causal ``NIFTY 500 TRI < SMA_200`` cash gate using closes strictly ``<= s_date``.

    Uses ``bench_vals[pos - sma_window + 1 : pos + 1]`` where ``pos`` is the last
    close ``<= s_date < exec_day`` (``[t-200..t-1]``). Returns ``bear_scale`` when
    ``TRI[s_date] < SMA_200``, else ``1.0`` (also ``1.0`` during warm-up).
    """
    w = int(sma_window)
    if not bench_dates or w <= 0:
        return 1.0
    pos = bisect.bisect_right(bench_dates, s_date) - 1
    if pos + 1 < w:
        return 1.0
    sma = sum(bench_vals[pos - w + 1 : pos + 1]) / float(w)
    return float(bear_scale) if bench_vals[pos] < sma else 1.0


def _compute_breadth_by_date(signals_df: Optional[pd.DataFrame]) -> Dict[str, float]:
    """Compute causal market-breadth share ``tech_dist_sma200 > 0`` per signal date.

    At each signal date ``s_date < exec_day``, returns the share of finite
    ``tech_dist_sma200`` rows in ``signals_df[date == s_date]`` strictly above ``0.0``
    when at least ``MIN_SPLIT_NAMES`` finite rows exist, otherwise ``1.0``.
    """
    if signals_df is None or signals_df.empty:
        return {}
    if "date" not in signals_df.columns or "tech_dist_sma200" not in signals_df.columns:
        return {}

    dates_list = _normalize_date_strings(signals_df["date"])
    vals = pd.to_numeric(signals_df["tech_dist_sma200"], errors="coerce").to_numpy(dtype=np.float64)
    finite_mask = np.isfinite(vals)
    if not finite_mask.any():
        return {}

    tmp = pd.DataFrame({
        "date": np.asarray(dates_list, dtype=object)[finite_mask],
        "above": (vals[finite_mask] > 0.0).astype(np.float64),
    })
    grouped = tmp.groupby("date", sort=False)["above"].agg(["count", "mean"])
    out: Dict[str, float] = {}
    for dt_s, row in grouped.iterrows():
        out[str(dt_s)] = float(row["mean"]) if int(row["count"]) >= MIN_SPLIT_NAMES else 1.0
    return out


def _compute_trailing_stop_dist(spec: BookSpec, atr_pct: Optional[float]) -> Optional[float]:
    """Tighter of fixed ``trailing_stop_pct`` and ``trailing_stop_atr_mult * ATR_14``."""
    candidates: List[float] = []
    if spec.trailing_stop_pct is not None and float(spec.trailing_stop_pct) > 0.0:
        candidates.append(float(spec.trailing_stop_pct))
    if (
        spec.trailing_stop_atr_mult is not None
        and float(spec.trailing_stop_atr_mult) > 0.0
        and atr_pct is not None
        and math.isfinite(atr_pct)
        and atr_pct > 0.0
    ):
        candidates.append(float(spec.trailing_stop_atr_mult) * float(atr_pct))
    return min(candidates) if candidates else None


def _causal_dd_brake_scale(
    strat_dd: float,
    *,
    start: Optional[float],
    full: Optional[float],
    min_scale: float = 0.10,
    power: float = 1.5,
) -> float:
    """Convex causal gross-exposure multiplier from current strategy drawdown.

    Returns ``1.0`` below ``start`` or when unconfigured; decays smoothly as
    ``1 - ((dd - start) / (full - start)) ** power * (1 - min_scale)`` down to
    ``min_scale`` at ``full``. Strictly uses EOD ``strat_dd`` to size the next
    session's open.
    """
    if start is None or full is None:
        return 1.0
    s_f, f_f = float(start), float(full)
    if not (math.isfinite(s_f) and math.isfinite(f_f)) or f_f <= s_f or strat_dd < s_f:
        return 1.0
    frac = min(1.0, max(0.0, (float(strat_dd) - s_f) / (f_f - s_f)))
    p_f = max(0.1, float(power))
    m_f = min(1.0, max(0.0, float(min_scale)))
    return max(m_f, min(1.0, 1.0 - (frac ** p_f) * (1.0 - m_f)))


def _causal_entity_vol_20d(
    ent: str,
    s_date: str,
    all_days: Sequence[str],
    market_ctx: "_Stage3MarketContext",
    lookback_days: int = 20,
    floor: float = 0.005,
    fallback: float = 0.02,
) -> float:
    """Trailing daily return std for ``ent`` strictly using closes ``<= s_date``."""
    ei = market_ctx.ent_to_idx.get(ent)
    s_pos = bisect.bisect_right(all_days, s_date) - 1
    if ei is None or s_pos < 5:
        return fallback
    start_k = max(1, s_pos - int(lookback_days) + 1)
    closes = market_ctx.close_mat[ei, start_k - 1 : s_pos + 1]
    rets: List[float] = []
    for k in range(1, len(closes)):
        c1, c0 = float(closes[k]), float(closes[k - 1])
        if c1 == c1 and c0 == c0 and c0 > 0.0:
            rets.append(c1 / c0 - 1.0)
    if len(rets) < 5:
        return fallback
    vol = float(np.std(rets, ddof=1))
    return max(floor, vol) if math.isfinite(vol) else fallback


def _compute_inv_vol_weights(
    vols: Sequence[float],
    power: float,
    top_n: int,
) -> List[float]:
    """Capped inverse-volatility portfolio weights preserving cash-on-veto discipline.

    Weights are proportional to ``1 / vol ** power``, individually capped at
    ``2.0 / len(vols)`` and renormalized to ``len(vols) / max(1, top_n)`` so
    vetoed or rejected top-N slots stay in 0% cash.
    """
    n = len(vols)
    if n == 0:
        return []
    slot_fill = n / float(max(1, top_n))
    if power <= 0.0:
        return [1.0 / float(max(1, top_n))] * n
    raw = [1.0 / (max(0.005, float(v)) ** float(power)) for v in vols]
    total = sum(raw)
    if total <= 0.0:
        return [1.0 / float(max(1, top_n))] * n
    cap = 2.0 / float(n)
    capped = [min(cap, w / total) for w in raw]
    c_sum = sum(capped)
    if c_sum <= 0.0:
        return [1.0 / float(max(1, top_n))] * n
    return [(w / c_sum) * slot_fill for w in capped]


_STAGE3_CTX: Dict[str, Any] = {}
_EMPTY_DF = pd.DataFrame()


@dataclass
class _Stage3MarketContext:
    """Precomputed shared market, benchmark, and veto lookups for Stage 3 books."""

    all_days: List[str]
    all_idx: Dict[str, int]
    ent_to_idx: Dict[str, int]
    raw_mat: np.ndarray
    open_mat: np.ndarray
    close_mat: np.ndarray
    adv_mat: np.ndarray
    atr_mat: Optional[np.ndarray]
    veto_dates: Dict[Tuple[str, str], List[int]]
    reg30_by_entity: set[Tuple[str, str]]
    reg30_by_isin: set[Tuple[str, str]]
    bench_dates: List[str]
    bench_vals: List[float]
    phase_b5: Dict[str, Tuple[List[str], List[float], List[float]]]
    breadth_by_date: Optional[Dict[str, float]] = None


def _phase_trading_days(all_days: Sequence[str], phase: str) -> List[str]:
    if phase == "prove":
        return [d for d in all_days if tl.PROVE_START <= d <= tl.PROVE_END]
    if phase == "live":
        return [d for d in all_days if d >= tl.LIVE_START]
    return [d for d in all_days if d >= tl.PROVE_START]


def _normalize_date_strings(series: pd.Series) -> List[str]:
    """Convert date Series to ``YYYY-MM-DD`` strings without reparsing ISO strings."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return np.datetime_as_string(series.to_numpy(dtype="datetime64[D]"), unit="D").tolist()
    if pd.api.types.is_string_dtype(series) or series.dtype == object:
        s_str = series.astype(str)
        if (
            not s_str.empty
            and (s_str.str.len() == 10).all()
            and (s_str.str.slice(4, 5) == "-").all()
            and (s_str.str.slice(7, 8) == "-").all()
        ):
            return s_str.tolist()
    return pd.to_datetime(series).dt.strftime("%Y-%m-%d").tolist()


def _clean_pos_np(series: pd.Series) -> np.ndarray:
    """Convert numeric Series to float64 array with ``NaN`` for non-positive/non-finite entries."""
    arr = pd.to_numeric(series, errors="coerce").to_numpy(dtype=np.float64)
    return np.where(np.isfinite(arr) & (arr > 0.0), arr, np.nan)


def _compute_adv_array(vals: np.ndarray) -> np.ndarray:
    """Strictly causal 20-valid-session ADV matching ``_compute_adv_series``."""
    hist: deque[float] = deque(maxlen=tl.ADV_WINDOW_SESSIONS)
    out = np.full(len(vals), np.nan, dtype=np.float64)
    min_sess = tl.ADV_MIN_SESSIONS
    for i, v in enumerate(vals.tolist()):
        if v > 0.0:
            hist.append(v)
        if len(hist) >= min_sess:
            out[i] = sum(hist) / len(hist)
    return out


def _build_stage3_market_context(
    daily_market: pd.DataFrame,
    index_closes: Mapping[str, Sequence[Tuple[Any, Any]]],
    *,
    signals_df: Optional[pd.DataFrame] = None,
    veto_events: Optional[pd.DataFrame] = None,
    reg30_vetoes: Optional[pd.DataFrame] = None,
    need_atr: bool = False,
    need_reg30: bool = False,
    need_regime_bench: bool = False,
    need_breadth: bool = False,
    phases: Sequence[str] = ("prove", "live"),
) -> _Stage3MarketContext:
    """Build compact dense NumPy market/ADV/ATR/B5/veto lookups once for Stage 3."""
    all_days: List[str] = []
    ent_to_idx: Dict[str, int] = {}
    raw_mat = np.empty((0, 0), dtype=np.float64)
    open_mat = np.empty((0, 0), dtype=np.float64)
    close_mat = np.empty((0, 0), dtype=np.float64)
    adv_mat = np.empty((0, 0), dtype=np.float64)
    atr_mat: Optional[np.ndarray] = np.empty((0, 0), dtype=np.float64) if need_atr else None

    if daily_market is not None and not daily_market.empty:
        date_list = _normalize_date_strings(daily_market["date"])
        ent_list = daily_market["entity_id"].astype(str).tolist()
        is_sorted = all(
            (ent_list[i], date_list[i]) <= (ent_list[i + 1], date_list[i + 1])
            for i in range(len(ent_list) - 1)
        )
        if is_sorted:
            mkt = daily_market
        else:
            mkt = daily_market.copy()
            mkt["date"] = date_list
            mkt = mkt.sort_values(["entity_id", "date"]).reset_index(drop=True)
            date_list = mkt["date"].tolist()
            ent_list = mkt["entity_id"].astype(str).tolist()

        ent_arr = np.asarray(ent_list, dtype=object)
        date_arr = np.asarray(date_list, dtype=object)
        unique_ents, ent_inv = np.unique(ent_arr, return_inverse=True)
        unique_days, day_inv = np.unique(date_arr, return_inverse=True)
        all_days = unique_days.tolist()
        ent_to_idx = {str(e): i for i, e in enumerate(unique_ents.tolist())}
        n_ent = len(unique_ents)
        n_days = len(all_days)

        raw_mat = np.full((n_ent, n_days), np.nan, dtype=np.float64)
        open_mat = np.full((n_ent, n_days), np.nan, dtype=np.float64)
        close_mat = np.full((n_ent, n_days), np.nan, dtype=np.float64)
        adv_mat = np.full((n_ent, n_days), np.nan, dtype=np.float64)
        if need_atr:
            atr_mat = np.full((n_ent, n_days), np.nan, dtype=np.float64)

        raw_mat[ent_inv, day_inv] = _clean_pos_np(mkt["raw_close"])
        open_mat[ent_inv, day_inv] = _clean_pos_np(mkt["tr_open"])
        close_mat[ent_inv, day_inv] = _clean_pos_np(mkt["tr_close"])
        val_num = _clean_pos_np(mkt["value_inr"])

        n_rows = len(ent_inv)
        has_adj_c = "adj_close" in mkt.columns
        has_adj_hl = "adj_high" in mkt.columns and "adj_low" in mkt.columns
        adj_c_num = (
            pd.to_numeric(mkt["adj_close"], errors="coerce").to_numpy(dtype=np.float64)
            if (need_atr and has_adj_c)
            else (np.full(n_rows, np.nan, dtype=np.float64) if need_atr else None)
        )
        tr_c_num = (
            pd.to_numeric(mkt["tr_close"], errors="coerce").to_numpy(dtype=np.float64)
            if need_atr
            else None
        )
        adj_h_num = (
            pd.to_numeric(mkt["adj_high"], errors="coerce").to_numpy(dtype=np.float64)
            if (need_atr and has_adj_hl)
            else None
        )
        adj_l_num = (
            pd.to_numeric(mkt["adj_low"], errors="coerce").to_numpy(dtype=np.float64)
            if (need_atr and has_adj_hl)
            else None
        )

        splits = np.flatnonzero(np.diff(ent_inv) != 0) + 1 if n_rows > 1 else np.empty(0, dtype=np.int64)
        starts = np.concatenate((np.array([0], dtype=np.int64), splits))
        ends = np.concatenate((splits, np.array([n_rows], dtype=np.int64)))

        for s_i, e_i in zip(starts.tolist(), ends.tolist()):
            ei = int(ent_inv[s_i])
            d_idx = day_inv[s_i:e_i]
            adv_mat[ei, d_idx] = _compute_adv_array(val_num[s_i:e_i])
            if need_atr and atr_mat is not None and adj_c_num is not None and tr_c_num is not None:
                c_arr = adj_c_num[s_i:e_i].copy()
                nan_c = ~np.isfinite(c_arr)
                if nan_c.any():
                    c_arr[nan_c] = tr_c_num[s_i:e_i][nan_c]
                ah_e = adj_h_num[s_i:e_i] if adj_h_num is not None else None
                al_e = adj_l_num[s_i:e_i] if adj_l_num is not None else None
                atrs = wilder_atr_pct(c_arr, ah_e, al_e, period=14)
                atr_mat[ei, d_idx] = np.where(np.isfinite(atrs) & (atrs > 0.0), atrs, np.nan)

    all_idx = {d: i for i, d in enumerate(all_days)}

    phase_b5: Dict[str, Tuple[List[str], List[float], List[float]]] = {}
    for ph in phases:
        days = _phase_trading_days(all_days, ph)
        if len(days) >= 2:
            b5_gross, _, b5_meta = _build_b5_daily_series(days, index_closes)
            phase_b5[ph] = (days, b5_gross, b5_meta["net_nav"])
        else:
            phase_b5[ph] = (days, [], [])

    veto_dates: Dict[Tuple[str, str], List[int]] = {}
    if veto_events is not None and not veto_events.empty:
        ve = veto_events.copy()
        ve["date_known"] = pd.to_datetime(ve["date_known"]).dt.strftime("%Y-%m-%d")
        for row in ve.itertuples(index=False):
            idx_k = all_idx.get(row.date_known)
            if idx_k is not None:
                veto_dates.setdefault((str(row.entity_id), str(row.signal)), []).append(idx_k)
        for k in veto_dates:
            veto_dates[k].sort()

    reg30_by_entity: set[Tuple[str, str]] = set()
    reg30_by_isin: set[Tuple[str, str]] = set()
    if need_reg30 and reg30_vetoes is not None and not reg30_vetoes.empty:
        r30 = reg30_vetoes.copy()
        r30["date"] = pd.to_datetime(r30["date"]).dt.strftime("%Y-%m-%d")
        if "veto_any_reg30" in r30.columns:
            flagged = r30["veto_any_reg30"].fillna(False).astype(bool)
        else:
            flag_cols = [
                c
                for c in ("veto_default_distress", "veto_demerger_break", "veto_regulatory_tax")
                if c in r30.columns
            ]
            flagged = (
                r30[flag_cols].fillna(False).astype(bool).any(axis=1)
                if flag_cols
                else pd.Series(False, index=r30.index)
            )
        r30 = r30.loc[flagged]
        has_ent = "entity_id" in r30.columns
        has_isin = "isin" in r30.columns
        for row in r30.itertuples(index=False):
            dt_s = str(row.date)
            if has_ent and pd.notna(row.entity_id) and str(row.entity_id).strip():
                reg30_by_entity.add((str(row.entity_id).strip(), dt_s))
            if has_isin and pd.notna(row.isin) and str(row.isin).strip():
                reg30_by_isin.add((str(row.isin).strip(), dt_s))

    bench_dates, bench_vals = (
        _parse_benchmark_series(index_closes, BENCHMARK) if need_regime_bench else ([], [])
    )
    breadth_by_date = (
        _compute_breadth_by_date(signals_df) if (need_breadth and signals_df is not None) else None
    )

    return _Stage3MarketContext(
        all_days=all_days,
        all_idx=all_idx,
        ent_to_idx=ent_to_idx,
        raw_mat=raw_mat,
        open_mat=open_mat,
        close_mat=close_mat,
        adv_mat=adv_mat,
        atr_mat=atr_mat,
        veto_dates=veto_dates,
        reg30_by_entity=reg30_by_entity,
        reg30_by_isin=reg30_by_isin,
        bench_dates=bench_dates,
        bench_vals=bench_vals,
        phase_b5=phase_b5,
        breadth_by_date=breadth_by_date,
    )


def _init_stage3_worker(
    books: Sequence[BookSpec],
    signals_df: pd.DataFrame,
    market_ctx: _Stage3MarketContext,
    capital: float,
    allocation_fraction: float,
    strict_limits: bool,
) -> None:
    """Initialize per-process Stage 3 worker context once on spawn."""
    os.environ["OMP_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    _STAGE3_CTX.clear()
    _STAGE3_CTX.update({
        "books": list(books),
        "signals_df": signals_df,
        "market_ctx": market_ctx,
        "capital": capital,
        "allocation_fraction": allocation_fraction,
        "strict_limits": strict_limits,
    })


def _run_stage3_task(task: Tuple[str, int]) -> Tuple[str, int, Dict[str, Any]]:
    """Execute one ``(phase, spec_idx)`` Stage 3 book inside a worker process."""
    phase, spec_idx = task
    ctx = _STAGE3_CTX
    spec = ctx["books"][spec_idx]
    res = run_portfolio_book(
        spec,
        ctx["signals_df"],
        _EMPTY_DF,
        {},
        phase=phase,
        capital=ctx["capital"],
        allocation_fraction=ctx["allocation_fraction"],
        strict_limits=ctx["strict_limits"],
        _market_ctx=ctx["market_ctx"],
    )
    if res.get("status") == "ok":
        res = {k: v for k, v in res.items() if k not in ("nav_series", "dates")}
    return phase, spec_idx, res


def run_portfolio_book(
    spec: BookSpec,
    signals_df: pd.DataFrame,
    daily_market: pd.DataFrame,
    index_closes: Mapping[str, Sequence[Tuple[Any, Any]]],
    *,
    phase: str = "prove",
    veto_events: Optional[pd.DataFrame] = None,
    reg30_vetoes: Optional[pd.DataFrame] = None,
    capital: float = tl.CAPITAL_INR,
    allocation_fraction: float = tl.STRATEGY_ALLOCATION,
    strict_limits: bool = True,
    _market_ctx: Optional[_Stage3MarketContext] = None,
) -> Dict[str, Any]:
    """Run one FRAMEWORK cash-only long-only portfolio over ``prove`` (2021-25) or ``live`` (2026+).

    Enforces EVERY limit in ``reality_engine.processing.trading_limits``:
    - Cash-only long-only (no borrowing, no shorting via ``gate_order``)
    - Rs 1 cr capital (up to Rs 10 cr capacity), <= 10% strategy allocation (Rs 10 lakh)
    - <= 10% of 20-session ADV per position (re-checked on admission & rebalance)
    - Raw price >= Rs 10 unless ``structural_shift and technical_confirm``
      (when precomputed ``structural_shift`` is absent, uses proxy ``implied_pat_growth >= 0.25``)
    - 0.30% round-trip cost (0.15% on buy, 0.15% on sell)
    - Post-tax STCG/LTCG via ``trading_limits.post_tax_gain`` (``sip_backtest.TAX_SCHEDULE``)
    - Strategy kill strictly > 8% drawdown on allocation -> liquidate next executable session
    - Portfolio breach 5% normal / 8% while B5 falling -> liquidate next executable session
    """
    if strict_limits:
        if not (0.0 < float(capital) <= tl.CAPACITY_CAPITAL_INR):
            raise ValueError(f"capital {capital} outside FRAMEWORK range (0, {tl.CAPACITY_CAPITAL_INR}]")
        if not (0.0 < float(allocation_fraction) <= tl.STRATEGY_ALLOCATION):
            raise ValueError(
                f"allocation_fraction {allocation_fraction} exceeds FRAMEWORK cap {tl.STRATEGY_ALLOCATION}"
            )

    if _market_ctx is None:
        _market_ctx = _build_stage3_market_context(
            daily_market,
            index_closes,
            signals_df=signals_df,
            veto_events=veto_events,
            reg30_vetoes=reg30_vetoes,
            need_atr=spec.trailing_stop_atr_mult is not None,
            need_reg30=spec.apply_reg30_veto,
            need_regime_bench=spec.regime_gate,
            need_breadth=spec.breadth_gate,
            phases=(phase,),
        )

    all_days = _market_ctx.all_days
    all_idx = _market_ctx.all_idx
    ent_to_idx = _market_ctx.ent_to_idx
    raw_mat = _market_ctx.raw_mat
    open_mat = _market_ctx.open_mat
    close_mat = _market_ctx.close_mat
    adv_mat = _market_ctx.adv_mat
    atr_mat = _market_ctx.atr_mat
    veto_dates = _market_ctx.veto_dates
    reg30_by_entity = _market_ctx.reg30_by_entity
    reg30_by_isin = _market_ctx.reg30_by_isin
    bench_dates = _market_ctx.bench_dates
    bench_vals = _market_ctx.bench_vals
    if spec.breadth_gate:
        breadth_by_date = (
            _market_ctx.breadth_by_date
            if _market_ctx.breadth_by_date is not None
            else _compute_breadth_by_date(signals_df)
        )
    else:
        breadth_by_date = {}

    def _get_quote(ent: str, day_str: str) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        ei = ent_to_idx.get(ent)
        di = all_idx.get(day_str)
        if ei is None or di is None:
            return (None, None, None)
        rc = float(raw_mat[ei, di])
        op = float(open_mat[ei, di])
        cl = float(close_mat[ei, di])
        return (rc if rc == rc else None, op if op == op else None, cl if cl == cl else None)

    def _get_adv(ent: str, day_str: str) -> Optional[float]:
        ei = ent_to_idx.get(ent)
        di = all_idx.get(day_str)
        if ei is None or di is None:
            return None
        v = float(adv_mat[ei, di])
        return v if v == v else None

    def _get_atr(ent: str, day_str: str) -> Optional[float]:
        if atr_mat is None:
            return None
        ei = ent_to_idx.get(ent)
        di = all_idx.get(day_str)
        if ei is None or di is None:
            return None
        v = float(atr_mat[ei, di])
        return v if v == v else None

    if phase in _market_ctx.phase_b5:
        days, b5_gross, b5_net = _market_ctx.phase_b5[phase]
    else:
        days = _phase_trading_days(all_days, phase)
        if len(days) < 2:
            b5_gross, b5_net = [], []
        else:
            b5_gross, _, b5_meta = _build_b5_daily_series(days, index_closes)
            b5_net = b5_meta["net_nav"]

    if len(days) < 2:
        return {"book": spec.name, "phase": phase, "status": "insufficient_days", "days": len(days)}

    def _is_vetoed(ent: str, sig_date: str) -> Optional[str]:
        idx_e = all_idx.get(sig_date)
        if idx_e is None:
            return None
        if spec.apply_v1_veto:
            for j in veto_dates.get((ent, "bad_quarter"), ()):
                if idx_e - 5 <= j <= idx_e:
                    return "veto_v1"
        if spec.apply_v2_veto:
            for j in veto_dates.get((ent, "volume_spike_up"), ()):
                if idx_e - 20 <= j <= idx_e:
                    return "veto_v2"
        return None

    def _is_reg30_vetoed(ent: str, isin_val: Optional[str], sig_date: str) -> bool:
        if not spec.apply_reg30_veto:
            return False
        if (ent, sig_date) in reg30_by_entity:
            return True
        if isin_val and (isin_val, sig_date) in reg30_by_isin:
            return True
        return False

    sig, all_sig_dates, clean_excluded_count = _prepare_book_signals(signals_df, spec, days)

    exec_by_day: Dict[str, Tuple[str, pd.DataFrame]] = {}
    grouped_sig = {s_date: g for s_date, g in sig.groupby("date", sort=True)}
    for s_date in all_sig_dates:
        if s_date > days[-2]:
            continue
        pos = bisect.bisect_right(days, s_date)
        if pos < len(days):
            exec_day = days[pos]
            g = grouped_sig.get(s_date)
            if g is None:
                exec_by_day[exec_day] = (s_date, sig.iloc[0:0].copy())
            else:
                exec_by_day[exec_day] = (
                    s_date,
                    g.sort_values(["composite_score", "entity_id"], ascending=[False, True]),
                )

    initial_alloc = float(capital) * float(allocation_fraction)
    reserve_cash = float(capital) - initial_alloc
    cash = initial_alloc
    half_cost = tl.ROUND_TRIP_COST / 2.0

    # FIFO holdings: entity_id -> list of {"buy_date": str, "qty": float, "buy_price": float}
    lots: Dict[str, List[Dict[str, Any]]] = {}
    stale_price: Dict[str, float] = {}
    pos_peak: Dict[str, float] = {}
    pending_stop_sells: set[str] = set()
    fy_ltcg_used: Dict[str, float] = {}
    total_costs = 0.0
    total_taxes = 0.0
    trades = 0
    vetoed_count = 0
    reg30_vetoed_count = 0
    penny_rejected = 0
    penny_exception_count = 0
    adv_capped_count = 0
    stopped_out_count = 0
    dd_brake_trims = 0
    regime_bear_rebalances = 0
    breadth_bear_rebalances = 0
    gross_weights_log: List[float] = []

    strat_nav_series: List[float] = []
    port_nav_series: List[float] = []
    strat_peak = initial_alloc
    port_peak = float(capital)
    port_peak_idx = 0
    killed_at: Optional[str] = None
    kill_reason: Optional[str] = None
    pending_kill = False
    target_brake_scale = 1.0
    pending_brake_trim = False

    def _sell_fifo(ent: str, sell_qty: float, price: float, day: str) -> None:
        nonlocal cash, total_costs, total_taxes, trades
        tranches = lots.get(ent, [])
        if not tranches or sell_qty <= 0.0:
            return
        rem = min(sell_qty, sum(t["qty"] for t in tranches))
        proceeds = rem * price
        fee = proceeds * half_cost
        total_costs += fee
        sell_d = tl._d(day)
        st_gain = 0.0
        lt_gain = 0.0
        new_tranches: List[Dict[str, Any]] = []
        for tr in tranches:
            if rem <= 1e-12:
                new_tranches.append(tr)
                continue
            take = min(rem, tr["qty"])
            gain = take * (price - tr["buy_price"])
            hold_days = (sell_d - tl._d(tr["buy_date"])).days
            if hold_days > tl.sb.LTCG_MIN_HOLD_DAYS:
                lt_gain += gain
            else:
                st_gain += gain
            left = tr["qty"] - take
            rem -= take
            if left > 1e-12:
                new_tranches.append({"buy_date": tr["buy_date"], "qty": left, "buy_price": tr["buy_price"]})

        # Within-sale ST and LT netting (losses offset gains inside the same bucket; no loss credit)
        regime = tl.sb.rate_for(sell_d.isoformat())
        tax_due = max(0.0, st_gain) * float(regime["stcg_rate"])
        if lt_gain > 0.0:
            fy = tl.sb.fy_of(day)
            remaining_ex = max(0.0, float(regime["ltcg_exempt"]) - fy_ltcg_used.get(fy, 0.0))
            ex_used = min(remaining_ex, lt_gain)
            fy_ltcg_used[fy] = fy_ltcg_used.get(fy, 0.0) + ex_used
            tax_due += (lt_gain - ex_used) * float(regime["ltcg_rate"])

        total_taxes += tax_due
        cash += proceeds - fee - tax_due
        trades += 1
        if sum(t["qty"] for t in new_tranches) > 1e-9:
            lots[ent] = new_tranches
        else:
            lots.pop(ent, None)
            pos_peak.pop(ent, None)

    kill_missing_quote_entities: set[str] = set()
    has_trailing_stop = spec.trailing_stop_pct is not None or spec.trailing_stop_atr_mult is not None
    has_dd_brake = (
        spec.dd_brake_start is not None
        and spec.dd_brake_full is not None
        and float(spec.dd_brake_full) > float(spec.dd_brake_start)
    )
    for idx_t, day in enumerate(days):
        # 1. Execute EOD kill triggered on previous session (only on executable quotes)
        if pending_kill:
            for ent in list(lots.keys()):
                qty_all = sum(tr["qty"] for tr in lots[ent])
                if qty_all <= 1e-9:
                    lots.pop(ent, None)
                    pos_peak.pop(ent, None)
                    continue
                _, tr_op, tr_cl = _get_quote(ent, day)
                px = tr_op or tr_cl
                if px is not None and px > 0.0:
                    _sell_fifo(ent, qty_all, px, day)
                else:
                    kill_missing_quote_entities.add(ent)
            if not lots:
                pending_kill = False

        # 1b. Execute per-position trailing stops triggered on previous EOD; cash stays in cash until next rebalance
        stopped_today: set[str] = set()
        if killed_at is None and pending_stop_sells:
            for ent in sorted(list(pending_stop_sells)):
                if ent not in lots:
                    pending_stop_sells.discard(ent)
                    pos_peak.pop(ent, None)
                    continue
                qty_all = sum(tr["qty"] for tr in lots[ent])
                if qty_all <= 1e-9:
                    lots.pop(ent, None)
                    pos_peak.pop(ent, None)
                    pending_stop_sells.discard(ent)
                    continue
                _, tr_op, tr_cl = _get_quote(ent, day)
                px = tr_op or tr_cl
                if px is not None and px > 0.0:
                    _sell_fifo(ent, qty_all, px, day)
                    stopped_out_count += 1
                    pending_stop_sells.discard(ent)
                    stopped_today.add(ent)

        # 1c. Execute causal drawdown-brake trim triggered on previous EOD (reduces exposure only)
        if killed_at is None and pending_brake_trim and day not in exec_by_day and lots:
            open_nav_b = cash
            for ent, trs in lots.items():
                _, tr_op, tr_cl = _get_quote(ent, day)
                px = tr_op or tr_cl or stale_price.get(ent, trs[0]["buy_price"])
                open_nav_b += sum(t["qty"] for t in trs) * px
            cur_invested = open_nav_b - cash
            max_allowed = open_nav_b * target_brake_scale
            if cur_invested > max_allowed + 1.0 and cur_invested > 0.0:
                keep_ratio = max(0.0, max_allowed / cur_invested)
                trimmed_any = False
                for ent in list(lots.keys()):
                    _, tr_op, tr_cl = _get_quote(ent, day)
                    px = tr_op or tr_cl
                    if px is None or px <= 0.0:
                        continue
                    cur_q = sum(t["qty"] for t in lots[ent])
                    sell_q = cur_q * (1.0 - keep_ratio)
                    if sell_q * px > 1.0:
                        _sell_fifo(ent, sell_q, px, day)
                        trimmed_any = True
                if trimmed_any:
                    dd_brake_trims += 1
            pending_brake_trim = False

        # 2. Monthly rebalance execution at today's open (decided strictly at yesterday's s_date)
        if killed_at is None and day in exec_by_day:
            pending_brake_trim = False
            s_date, ranked = exec_by_day[day]
            # Mark NAV at today's open
            open_nav = cash
            for ent, trs in lots.items():
                _, tr_op, tr_cl = _get_quote(ent, day)
                px = tr_op or tr_cl or stale_price.get(ent, trs[0]["buy_price"])
                open_nav += sum(t["qty"] for t in trs) * px

            desired_alloc: Dict[str, float] = {}
            cands: List[Tuple[str, float, Optional[float], Optional[float], bool, bool, float]] = []
            slots_examined = 0
            has_isin_col = "isin" in ranked.columns
            for row in ranked.itertuples(index=False):
                if slots_examined >= spec.top_n:
                    break
                if not math.isfinite(row.composite_score):
                    continue
                ent = str(row.entity_id)
                if spec.require_tech_confirm and not bool(row.technical_confirm):
                    continue
                slots_examined += 1
                if ent in stopped_today:
                    continue
                # H03 rule: a vetoed top-N candidate is dropped (slot stays in cash, not replaced)
                if _is_vetoed(ent, s_date) is not None:
                    vetoed_count += 1
                    continue
                isin_val = (
                    str(row.isin).strip()
                    if (has_isin_col and pd.notna(row.isin) and str(row.isin).strip())
                    else None
                )
                if _is_reg30_vetoed(ent, isin_val, s_date):
                    reg30_vetoed_count += 1
                    continue
                raw_px_sig, _, _ = _get_quote(ent, s_date)
                _, tr_op_exec, tr_cl_exec = _get_quote(ent, day)
                exec_px = tr_op_exec or tr_cl_exec
                if exec_px is None:
                    continue
                adv_val = _get_adv(ent, s_date)
                ent_vol = (
                    _causal_entity_vol_20d(
                        ent, s_date, all_days, _market_ctx, lookback_days=spec.vol_lookback_days
                    )
                    if spec.inv_vol_power > 0.0
                    else 1.0
                )
                cands.append((
                    ent, float(row.composite_score), raw_px_sig, adv_val,
                    bool(row.structural_shift), bool(row.technical_confirm), ent_vol,
                ))

            cand_weights = _compute_inv_vol_weights(
                [c[6] for c in cands], spec.inv_vol_power, spec.top_n
            )
            for (ent, sc, raw_px_sig, adv_val, s_shift, t_conf, _), cw in zip(cands, cand_weights):
                signal = tl.Signal(
                    company=ent, date_known=s_date, source="T-260",
                    name=spec.name, direction=1, strength=sc,
                )
                dec = tl.gate_order(
                    signal, as_of=s_date, raw_price=raw_px_sig, adv=adv_val,
                    desired_value=open_nav * cw, strategy_capital=open_nav,
                    structural_shift=s_shift, technical_confirm=t_conf,
                )
                if not dec.accepted:
                    if "penny" in dec.reasons:
                        penny_rejected += 1
                    continue
                if "penny_exception" in dec.reasons:
                    penny_exception_count += 1
                if "adv_cap" in dec.reasons:
                    adv_capped_count += 1
                desired_alloc[ent] = dec.value

            vol_weight = _causal_vol_scale_weight(
                desired_alloc,
                open_nav,
                s_date,
                all_days,
                _market_ctx,
                spec.target_ann_vol,
                spec.vol_lookback_days,
            )
            regime_weight = (
                _causal_regime_scale_weight(
                    bench_dates,
                    bench_vals,
                    s_date,
                    bear_scale=spec.regime_bear_scale,
                    sma_window=spec.regime_sma_window,
                )
                if spec.regime_gate
                else 1.0
            )
            if regime_weight < 1.0:
                regime_bear_rebalances += 1
            breadth_weight = 1.0
            if spec.breadth_gate:
                breadth_above_200 = breadth_by_date.get(s_date, 1.0)
                if breadth_above_200 < float(spec.breadth_low_thresh):
                    breadth_weight = float(spec.breadth_low_scale)
            if breadth_weight < 1.0:
                breadth_bear_rebalances += 1
            gross_weight = vol_weight * min(regime_weight, breadth_weight, target_brake_scale)
            gross_weights_log.append(gross_weight)
            if gross_weight < 1.0:
                desired_alloc = {ent: val * gross_weight for ent, val in desired_alloc.items()}

            # Sell positions no longer held or above target/ADV cap
            for ent in list(lots.keys()):
                cur_qty = sum(t["qty"] for t in lots[ent])
                if cur_qty <= 1e-9:
                    lots.pop(ent, None)
                    pos_peak.pop(ent, None)
                    continue
                _, tr_op, tr_cl = _get_quote(ent, day)
                px = tr_op or tr_cl
                if px is None or px <= 0.0:
                    continue
                cur_val = cur_qty * px
                tgt_val = desired_alloc.get(ent, 0.0)
                if tgt_val <= 0.0:
                    _sell_fifo(ent, cur_qty, px, day)
                elif cur_val > tgt_val + 1.0:
                    sell_qty = (cur_val - tgt_val) / px
                    _sell_fifo(ent, sell_qty, px, day)

            # Buy/top-up up to available cash (cash-only, never borrow)
            buy_needs: Dict[str, Tuple[float, float]] = {}
            for ent, tgt_val in desired_alloc.items():
                _, tr_op, tr_cl = _get_quote(ent, day)
                px = tr_op or tr_cl
                if px is None or px <= 0.0:
                    continue
                cur_val = sum(t["qty"] for t in lots.get(ent, [])) * px
                need_val = tgt_val - cur_val
                if need_val > 1.0:
                    buy_needs[ent] = (need_val, px)

            total_buy_cash = sum(v for v, _ in buy_needs.values()) * (1.0 + half_cost)
            scale = min(1.0, cash / total_buy_cash) if total_buy_cash > 0.0 else 0.0
            for ent, (need_val, px) in buy_needs.items():
                principal = need_val * scale
                if principal <= 1.0:
                    continue
                fee = principal * half_cost
                if cash < principal + fee - 1e-6:
                    continue
                was_held = ent in lots
                cash -= principal + fee
                total_costs += fee
                qty = principal / px
                lots.setdefault(ent, []).append({"buy_date": day, "qty": qty, "buy_price": px})
                if not was_held:
                    pos_peak[ent] = px
                trades += 1

        # 3. EOD mark-to-market & FRAMEWORK risk checks
        holdings_val = 0.0
        for ent, trs in lots.items():
            _, _, tr_cl = _get_quote(ent, day)
            if tr_cl is not None:
                stale_price[ent] = tr_cl
            px = stale_price.get(ent, trs[0]["buy_price"])
            holdings_val += sum(t["qty"] for t in trs) * px

        if cash < -1e-6:
            raise AssertionError(f"Cash book borrowed money on {day}: {cash}")

        strat_nav = cash + holdings_val
        port_nav = reserve_cash + strat_nav
        strat_nav_series.append(strat_nav)
        port_nav_series.append(port_nav)

        strat_peak = max(strat_peak, strat_nav)
        strat_dd = (strat_peak - strat_nav) / strat_peak if strat_peak > 0.0 else 0.0
        if port_nav >= port_peak:
            port_peak = port_nav
            port_peak_idx = idx_t
        port_dd = (port_peak - port_nav) / port_peak if port_peak > 0.0 else 0.0
        market_falling = b5_gross[idx_t] < b5_gross[port_peak_idx]
        port_lim = tl.portfolio_dd_limit(market_falling)

        if killed_at is None:
            if strat_dd > tl.STRATEGY_KILL_DD:
                killed_at = day
                kill_reason = "strategy_dd_gt_8pct"
                pending_kill = True
            elif port_dd > port_lim:
                killed_at = day
                kill_reason = "portfolio_breach"
                pending_kill = True
            else:
                if has_trailing_stop:
                    for ent in list(lots.keys()):
                        _, _, tr_cl = _get_quote(ent, day)
                        if tr_cl is None or tr_cl <= 0.0:
                            continue
                        pk = max(pos_peak.get(ent, tr_cl), tr_cl)
                        pos_peak[ent] = pk
                        stop_dist = _compute_trailing_stop_dist(spec, _get_atr(ent, day))
                        if stop_dist is not None and pk > 0.0 and (pk - tr_cl) / pk >= stop_dist:
                            pending_stop_sells.add(ent)
                if has_dd_brake:
                    new_brake = _causal_dd_brake_scale(
                        strat_dd,
                        start=spec.dd_brake_start,
                        full=spec.dd_brake_full,
                        min_scale=spec.dd_brake_min_scale,
                        power=spec.dd_brake_power,
                    )
                    if new_brake < target_brake_scale - 0.03:
                        target_brake_scale = new_brake
                        pending_brake_trim = True
                    elif new_brake > target_brake_scale + 0.03:
                        target_brake_scale = new_brake

    # Terminal liquidation of any open positions at final session close so CAGR is fully post-tax/cost
    if lots:
        last_day = days[-1]
        for ent in list(lots.keys()):
            qty_all = sum(t["qty"] for t in lots[ent])
            if qty_all <= 1e-9:
                lots.pop(ent, None)
                pos_peak.pop(ent, None)
                continue
            _, _, tr_cl = _get_quote(ent, last_day)
            px = tr_cl or stale_price.get(ent)
            if px is not None and px > 0.0:
                _sell_fifo(ent, qty_all, px, last_day)
        strat_nav_series[-1] = cash
        port_nav_series[-1] = reserve_cash + cash

    years = max(1e-6, (tl._d(days[-1]) - tl._d(days[0])).days / 365.25)
    final_strat = strat_nav_series[-1]
    final_port = port_nav_series[-1]
    strat_cagr = (final_strat / initial_alloc) ** (1.0 / years) - 1.0
    port_cagr = (final_port / float(capital)) ** (1.0 / years) - 1.0
    b5_cagr = (b5_net[-1] / 1.0) ** (1.0 / years) - 1.0

    max_strat_dd = tl.max_drawdown(strat_nav_series)
    max_port_dd = tl.max_drawdown(port_nav_series)

    # Daily excess return vs B5 for one-sided NW t-stat, BH, and Deflated Sharpe
    s_arr = np.asarray(strat_nav_series, dtype=np.float64)
    b_arr = np.asarray(b5_net, dtype=np.float64)
    daily_excess = (s_arr[1:] / s_arr[:-1] - 1.0) - (b_arr[1:] / b_arr[:-1] - 1.0)
    nw_t = newey_west_tstat(daily_excess, lags=10) if len(daily_excess) >= 5 else float("nan")
    if math.isfinite(nw_t) and len(daily_excess) >= 2:
        two_p = student_p(nw_t, len(daily_excess) - 1)
        p_val = (0.5 * two_p) if nw_t > 0.0 else (1.0 - 0.5 * two_p)
    else:
        p_val = 1.0
    ex_stats = _period_return_stats_from_returns(daily_excess)
    raw_stats = _period_return_stats(strat_nav_series)

    return {
        "book": spec.name,
        "description": spec.description,
        "phase": phase,
        "status": "ok",
        "start": days[0],
        "end": days[-1],
        "days": len(days),
        "years": years,
        "initial_alloc_inr": initial_alloc,
        "final_alloc_inr": final_strat,
        "strategy_cagr": strat_cagr,
        "b5_cagr": b5_cagr,
        "excess_cagr": strat_cagr - b5_cagr,
        "portfolio_cagr": port_cagr,
        "max_strategy_dd": max_strat_dd,
        "max_portfolio_dd": max_port_dd,
        "strategy_killed_flag": kill_reason == "strategy_dd_gt_8pct",
        "portfolio_breach_flag": kill_reason == "portfolio_breach",
        "kill_date": killed_at,
        "kill_reason": kill_reason,
        "kill_missing_quote": len(kill_missing_quote_entities),
        "costs_inr": total_costs,
        "taxes_inr": total_taxes,
        "trades": trades,
        "vetoed_count": vetoed_count,
        "reg30_vetoed_count": reg30_vetoed_count,
        "penny_rejected": penny_rejected,
        "penny_exception_count": penny_exception_count,
        "adv_capped_count": adv_capped_count,
        "stopped_out_count": stopped_out_count,
        "dd_brake_trims": dd_brake_trims,
        "clean_excluded_count": clean_excluded_count,
        "regime_bear_rebalances": regime_bear_rebalances,
        "breadth_bear_rebalances": breadth_bear_rebalances,
        "avg_gross_weight": float(np.mean(gross_weights_log)) if gross_weights_log else 1.0,
        "sharpe_period": ex_stats["sharpe_period"],
        "sharpe_ann": ex_stats["sharpe_ann"],
        "raw_sharpe_ann": raw_stats["sharpe_ann"],
        "skew": ex_stats["skew"],
        "kurt": ex_stats["kurt"],
        "n_obs": ex_stats.get("n_obs", len(days) - 1),
        "excess_nw_t": nw_t,
        "p_value": p_val,
        "nav_series": strat_nav_series,
        "dates": days,
    }


def run_stage3_comparison(
    books: Sequence[BookSpec],
    signals_df: pd.DataFrame,
    daily_market: pd.DataFrame,
    index_closes: Mapping[str, Sequence[Tuple[Any, Any]]],
    *,
    veto_events: Optional[pd.DataFrame] = None,
    reg30_vetoes: Optional[pd.DataFrame] = None,
    phases: Sequence[str] = ("prove", "live"),
    workers: int = 1,
    _market_ctx: Optional[_Stage3MarketContext] = None,
) -> pd.DataFrame:
    """Compare candidate FRAMEWORK books across Prove and Live with BH & Deflated Sharpe."""
    books_list = list(books)
    phases_list = list(phases)
    tasks: List[Tuple[str, int]] = [
        (phase, idx) for phase in phases_list for idx in range(len(books_list))
    ]
    if not tasks:
        return pd.DataFrame()

    market_ctx = _market_ctx or _build_stage3_market_context(
        daily_market,
        index_closes,
        signals_df=signals_df,
        veto_events=veto_events,
        reg30_vetoes=reg30_vetoes,
        need_atr=any(b.trailing_stop_atr_mult is not None for b in books_list),
        need_reg30=any(b.apply_reg30_veto for b in books_list),
        need_regime_bench=any(b.regime_gate for b in books_list),
        need_breadth=any(b.breadth_gate for b in books_list),
        phases=phases_list,
    )

    workers_n = max(1, int(workers))
    by_phase: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {p: [] for p in phases_list}

    if workers_n <= 1 or len(tasks) <= 1:
        for phase, spec_idx in tasks:
            res = run_portfolio_book(
                books_list[spec_idx],
                signals_df,
                _EMPTY_DF,
                {},
                phase=phase,
                _market_ctx=market_ctx,
            )
            if res.get("status") != "ok":
                continue
            clean = {k: v for k, v in res.items() if k not in ("nav_series", "dates")}
            by_phase[phase].append((spec_idx, clean))
    else:
        max_workers = min(workers_n, len(tasks))
        blas_keys = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")
        prev_env = {k: os.environ.get(k) for k in blas_keys}
        for k in blas_keys:
            os.environ[k] = "1"
        try:
            with concurrent.futures.ProcessPoolExecutor(
                max_workers=max_workers,
                initializer=_init_stage3_worker,
                initargs=(
                    books_list,
                    signals_df,
                    market_ctx,
                    tl.CAPITAL_INR,
                    tl.STRATEGY_ALLOCATION,
                    True,
                ),
            ) as executor:
                for phase, spec_idx, clean in executor.map(_run_stage3_task, tasks):
                    if clean.get("status") == "ok":
                        by_phase[phase].append((spec_idx, clean))
        finally:
            for k, old_v in prev_env.items():
                if old_v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old_v

    rows: List[Dict[str, Any]] = []
    for phase in phases_list:
        ordered = sorted(by_phase[phase], key=lambda item: item[0])
        phase_rows = [clean for _, clean in ordered]
        if not phase_rows:
            continue
        n_trials = len(phase_rows)
        srs = [r["sharpe_period"] for r in phase_rows if math.isfinite(r["sharpe_period"])]
        sr_var = float(np.var(srs, ddof=1)) if len(srs) >= 2 else 0.0
        pvals = [r["p_value"] if math.isfinite(r["p_value"]) else 1.0 for r in phase_rows]
        qvals = bh_fdr(pvals)
        surv = tl.bh_survivors(pvals, q=tl.BH_Q, m_total=n_trials)
        for r, qv, sv in zip(phase_rows, qvals, surv):
            r["n_trials"] = n_trials
            r["bh_q"] = qv
            r["bh_survive"] = bool(sv)
            r["deflated_sharpe"] = (
                tl.deflated_sharpe(
                    r["sharpe_period"],
                    n_trials=n_trials,
                    n_obs=max(2, int(r["n_obs"])),
                    skew=float(r["skew"]),
                    kurt=float(r["kurt"]),
                    trials_sr_var=sr_var,
                )
                if math.isfinite(r["sharpe_period"]) and int(r["n_obs"]) >= 2
                else float("nan")
            )
            rows.append(r)
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# CLI Entrypoint
# --------------------------------------------------------------------------- #
def _write_csv(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, float_format="%.6g")


def flag_split_between_filing_and_rebal(
    con: duckdb.DuckDBPyConnection,
    panel: pd.DataFrame,
) -> pd.Series:
    """Flag rows with a split/bonus ``ex_date`` between latest known filing ``period_end`` and ``date``."""
    if panel.empty:
        return pd.Series(dtype=bool)
    work = panel[["entity_id", "date"]].copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    acts = con.execute(
        """SELECT entity_id, CAST(ex_date AS DATE) AS ex_date
           FROM adj_factor WHERE kind IN ('split', 'bonus')"""
    ).df()
    if acts.empty:
        return pd.Series(False, index=panel.index)
    acts["ex_date"] = pd.to_datetime(acts["ex_date"]).dt.normalize()

    filings = con.execute(
        f"""WITH isin_ent AS ({isin_entity_sql(con)})
           SELECT ie.entity_id, CAST(r.period_end AS DATE) AS period_end, r.known_at_utc
           FROM results_key r
           JOIN isin_ent ie ON ie.isin = r.trading_isin
           WHERE r.period_end IS NOT NULL AND r.known_at_utc IS NOT NULL"""
    ).df()
    if filings.empty:
        return pd.Series(False, index=panel.index)

    cal = con.execute("SELECT DISTINCT date FROM px_daily WHERE exch = 'NSE' ORDER BY 1").df()
    sessions = pd.DatetimeIndex(pd.to_datetime(cal["date"]).dt.normalize())
    filings["avail_date"] = pd.to_datetime(pit_sessions(filings["known_at_utc"], sessions)).dt.normalize()
    filings["period_end"] = pd.to_datetime(filings["period_end"]).dt.normalize()
    filings = filings.dropna(subset=["entity_id", "avail_date", "period_end"])
    filings = filings.sort_values(["entity_id", "avail_date", "period_end"]).drop_duplicates(
        ["entity_id", "avail_date"], keep="last"
    )

    con.register("_t260_sp_work", work.reset_index().rename(columns={"index": "_idx"}))
    con.register("_t260_sp_fil", filings[["entity_id", "avail_date", "period_end"]])
    con.register("_t260_sp_act", acts)
    try:
        hit = con.execute(
            """WITH latest_f AS (
                 SELECT w._idx, w.entity_id, w.date,
                        max(f.period_end) FILTER (WHERE f.avail_date <= w.date) AS last_pe
                 FROM _t260_sp_work w
                 LEFT JOIN _t260_sp_fil f ON f.entity_id = w.entity_id
                 GROUP BY w._idx, w.entity_id, w.date
               )
               SELECT lf._idx,
                      EXISTS (
                        SELECT 1 FROM _t260_sp_act a
                        WHERE a.entity_id = lf.entity_id
                          AND lf.last_pe IS NOT NULL
                          AND a.ex_date > lf.last_pe
                          AND a.ex_date <= lf.date
                      ) AS has_split_gap
               FROM latest_f lf"""
        ).df()
    finally:
        for nm in ("_t260_sp_work", "_t260_sp_fil", "_t260_sp_act"):
            con.unregister(nm)
    s = hit.set_index("_idx")["has_split_gap"].reindex(panel.index).fillna(False).astype(bool)
    return s


def run_cli(
    *,
    snapshot: Path,
    out_dir: Path,
    panel_path: Optional[Path] = None,
    reg30_vetoes_path: Optional[Path] = None,
    technicals_only: bool = False,
    stage3_only: bool = False,
    placebo_draws: int = PLACEBO_DRAWS,
    book_set: str = "all",
    workers: int = 1,
) -> Dict[str, Any]:
    """Execute requested backtest stages and write CSV/JSON summaries under ``out_dir``."""
    t0 = time.time()
    workers_n = max(1, int(workers))
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / "summary.json"
    summary: Dict[str, Any] = (
        json.loads(summary_path.read_text(encoding="utf-8"))
        if stage3_only and summary_path.exists()
        else {}
    )
    summary.update({"snapshot": str(snapshot), "out_dir": str(out_dir), "workers": workers_n})

    con = connect_duckdb_ro(snapshot)
    try:
        tech_panel = pd.DataFrame()
        if not stage3_only:
            tech_panel = build_technicals_from_duckdb(con, start="2019-01-01", end="2026-12-04")
            tech_ic = evaluate_ic_grid(
                tech_panel,
                TECH_FACTORS,
                ("excess_126", "excess_252"),
                lags_map={"excess_126": NW_LAGS["6m"], "excess_252": NW_LAGS["12m"]},
                placebo_draws=placebo_draws,
                seed=PLACEBO_SEED,
            )
            _write_csv(tech_ic, out_dir / "technicals_standalone_ic.csv")
            summary["technicals_rows"] = int(len(tech_panel))
            summary["technicals_ic_rows"] = int(len(tech_ic))

        if not technicals_only and panel_path is not None:
            if not panel_path.exists():
                raise FileNotFoundError(f"Panel file not found: {panel_path}")
            panel = pd.read_parquet(panel_path)
            panel["date"] = pd.to_datetime(panel["date"])
            missing_tech = [c for c in TECH_FACTORS if c not in panel.columns]
            if missing_tech:
                if tech_panel.empty:
                    tech_panel = build_technicals_from_duckdb(con, start="2019-01-01", end="2026-12-04")
                if not tech_panel.empty:
                    merge_cols = ["date", "entity_id", *missing_tech]
                    panel = panel.merge(tech_panel[merge_cols], on=["date", "entity_id"], how="left")

            if not stage3_only:
                s1 = run_stage1(panel, placebo_draws=placebo_draws)
                if s1["ic"].empty or s1["accuracy"].empty:
                    raise ValueError("Stage 1 produced empty IC or accuracy output; check panel column names")
                _write_csv(s1["ic"], out_dir / "stage1_ic.csv")
                _write_csv(s1["accuracy"], out_dir / "stage1_accuracy.csv")

                s2 = run_stage2(panel, placebo_draws=placebo_draws)
                if s2.empty:
                    raise ValueError("Stage 2 produced empty output; check panel return/factor column names")
                _write_csv(s2, out_dir / "stage2_ic.csv")
                summary.update({
                    "stage1_ic_rows": int(len(s1["ic"])),
                    "stage1_acc_rows": int(len(s1["accuracy"])),
                    "stage2_ic_rows": int(len(s2)),
                })

            prep_panel = prepare_forward_panel(panel)
            split_gap = flag_split_between_filing_and_rebal(con, prep_panel)
            if "split_between_filing_and_date" in panel.columns:
                prep_panel["split_between_filing_and_date"] = prep_panel["split_between_filing_and_date"] | split_gap
            else:
                prep_panel["split_between_filing_and_date"] = split_gap

            books_map = {
                "v1": V1_BOOKS,
                "v2": V2_BOOKS,
                "v3": V3_BOOKS,
                "all": DEFAULT_BOOKS,
            }
            books = books_map.get(book_set, DEFAULT_BOOKS)
            reg30_df: Optional[pd.DataFrame] = None
            if reg30_vetoes_path is not None and reg30_vetoes_path.exists():
                reg30_df = pd.read_parquet(reg30_vetoes_path)
            entities = prep_panel["entity_id"].dropna().astype(str).unique().tolist()
            daily_mkt = load_daily_market_from_duckdb(con, entities, start="2020-11-01", end="2026-12-04")
            idx_closes = load_index_closes_from_duckdb(con, start="2019-01-01", end="2026-12-04")
            vetoes = build_t235_vetoes_from_duckdb(con, start="2019-01-01", end="2026-12-04")
            s3_ctx = _build_stage3_market_context(
                daily_mkt,
                idx_closes,
                signals_df=prep_panel,
                veto_events=vetoes,
                reg30_vetoes=reg30_df,
                need_atr=any(b.trailing_stop_atr_mult is not None for b in books),
                need_reg30=any(b.apply_reg30_veto for b in books),
                need_regime_bench=any(b.regime_gate for b in books),
                need_breadth=any(b.breadth_gate for b in books),
                phases=("prove", "live"),
            )
            s3 = run_stage3_comparison(
                books,
                prep_panel,
                daily_mkt,
                idx_closes,
                veto_events=vetoes,
                reg30_vetoes=reg30_df,
                workers=workers_n,
                _market_ctx=s3_ctx,
            )
            if s3.empty:
                raise ValueError("Stage 3 produced empty book output")
            _write_csv(s3, out_dir / "stage3_books.csv")

            # Quality Check #1: Split-share sensitivity (rows with split/bonus between period_end and date)
            n_split_gap = int(split_gap.sum())
            clean_panel = prep_panel.loc[~split_gap].copy()
            if not stage3_only:
                s2_clean = run_stage2(clean_panel, placebo_draws=0)
                _write_csv(s2_clean, out_dir / "stage2_ic_nosplitgap.csv")
            s3_clean = run_stage3_comparison(
                books,
                clean_panel,
                daily_mkt,
                idx_closes,
                veto_events=vetoes,
                reg30_vetoes=reg30_df,
                workers=workers_n,
                _market_ctx=s3_ctx,
            )
            _write_csv(s3_clean, out_dir / "stage3_books_nosplitgap.csv")

            summary.update({
                "panel_rows": int(len(panel)),
                "split_gap_rows": n_split_gap,
                "is_financial_rows": int(prep_panel["is_financial"].sum()),
                "is_exceptional_heavy_rows": int(prep_panel["is_exceptional_heavy"].sum()),
                "reg30_vetoes_loaded": reg30_df is not None,
                "reg30_vetoes_rows": int(len(reg30_df)) if reg30_df is not None else 0,
                "stage3_book_rows": int(len(s3)),
            })
    finally:
        con.close()

    summary["seconds"] = round(time.time() - t0, 2)
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="T-260 Two-Stage Forward Fundamentals & Technicals Backtester")
    ap.add_argument("--snapshot", type=Path, default=None)
    ap.add_argument("--panel", type=Path, default=DEFAULT_PANEL_PATH)
    ap.add_argument("--reg30-vetoes", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--technicals-only", action="store_true")
    ap.add_argument("--stage3-only", action="store_true")
    ap.add_argument("--placebo-draws", type=int, default=PLACEBO_DRAWS)
    ap.add_argument("--books", choices=("all", "v1", "v2", "v3"), default="all")
    ap.add_argument("--workers", type=int, default=1)
    args = ap.parse_args(argv)

    snap = args.snapshot or default_snapshot()
    summary = run_cli(
        snapshot=snap,
        out_dir=args.out,
        panel_path=None if args.technicals_only else args.panel,
        reg30_vetoes_path=args.reg30_vetoes,
        technicals_only=args.technicals_only,
        stage3_only=args.stage3_only,
        placebo_draws=args.placebo_draws,
        book_set=args.books,
        workers=args.workers,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
