"""T-314: annual (fiscal-year) 4Q/8Q growth forecaster variant for 2016-2020 history.

The quarterly W2 forecaster (`growth_forecaster.py`) starts in 2019 because
`truth_2026-12-11` holds no quarterly results known before 2019-01-11. This
variant rebuilds the same expanding-window rank forecaster on annual inputs so
2016-2020 regimes (the 2018-19 small-cap fall) can be scored:

- **Universe grid (survivorship-safe):** month-end sessions 2015-12..2025-12,
  every entity with >= 100 trading days in `px_daily` over the prior 12 months.
  Delisted names stay on the grid; missing fundamentals are NaN, never a drop.
  An entity is `is_delisted` when its last `px_daily` date is before 2026-01-01
  (a reporting flag only -- never a model feature).
- **Fiscal-year lines, point in time:** annual revenue and (recurring) PAT per
  (entity, basis, Indian fiscal year ending 31 March) with a `known_at` session:
  (a) the sum of 4 quarters once all 4 are public -- from the snapshot
  `results_key` through the same bitemporal loading/quarantine as
  `forecaster_targets._load_filings`/`_quarantine`, and from W4
  `quarterly_results` (`results_2010_2020.db`) -- known at the 4th quarter's
  publication session; (b) annual-report lines from the T-313 vLLM extraction
  store (`--ar-store`, adapter below; returns nothing while the store is
  absent). Per (entity, basis, FY, metric) the earliest public value wins;
  a later source differing by > 2% is written to `fy_conflicts.csv`.
- **Causal basis:** Consolidated iff >= 4 distinct Consolidated quarters are
  public by the month-end (the `forecaster_targets` rule), else Standalone.
  Growth never mixes bases: features and targets at `t` read only the chosen
  basis's series, and a growth rate exists only when the compared fiscal
  years are consecutive in that series.
- **Features at month-end `t`** (facts public by `t`'s 15:30 IST session,
  `factor_weights.pit_sessions`): last FY revenue/PAT growth and its change
  (acceleration), PAT margin and its change, log size, price momentum
  (12-1, 6-1), valuation on annual sales/PAT, NSE insider buying
  (`forecaster_sources` helpers, NSE feed from 2015-11), promoter % and its
  change from W4 shareholding, trailing FII/DII market flows. Feature columns
  reuse the quarterly panel's names (`ttm_rev_yoy` = last FY revenue growth,
  `ttm_pat_yoy_rec` = last FY PAT growth scaled by `max(|pat|, 2% rev)`,
  `rev_accel`/`pat_accel` = growth change vs the year before, etc.) so
  `growth_forecaster.fit_predict_expanding`/`prepare_feature_matrix` consume
  the annual panel unchanged; the second growth leg is recoverable as
  `g1 - accel` and is also stored as `fy_rev_g2`/`fy_pat_g2` for reporting.
- **Targets:** `target_rev_4q`/`target_pat_4q` = next FY over last known FY,
  `target_rev_8q`/`target_pat_8q` = FY+2 over last known FY (PAT scaled by
  `max(|pat0|, 2% rev0)` as in the quarterly model). `known_date_4q`/`_8q`
  stamp when the realising FY figure became public (max over the metrics
  present for that FY, conservative); a target is blank unless
  `known_date > t`. Naive = last known FY growth carried forward (8Q naive
  compounds/clips exactly as `forecaster_targets`).
- **Model:** `growth_forecaster.fit_predict_expanding` (expanding monthly fit,
  `FIT_CUTOFF` 2026-01-01) + `score_predictions`. Monotone signs are the
  predeclared `growth_forecaster.MONOTONE_SIGNS` for the reused column names
  (fixed in `docs/research/GROWTH_FORECASTER.md` under T-311); `--monotone`
  opts in, default off.

Read-only on the snapshot and every W4 store; writes only the output folder.

    python -m reality_engine.research.annual_forecaster \\
        --out-dir D:/RealityEngine/forecaster/annual_2026-12-11 --workers 4

    # re-run unchanged once the T-313 store lands:
    python -m reality_engine.research.annual_forecaster \\
        --ar-store D:/RealityEngine/w4_sources/ar_extract_vllm_2010_2020_<day>.db \\
        --out-dir D:/RealityEngine/forecaster/annual_2026-12-11 --workers 4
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

from reality_engine.db.readonly import connect_ro
from reality_engine.identity import entity_for_isin
from reality_engine.research import factor_weights as fw
from reality_engine.research.factor_weights import pit_sessions, spearman_ic, newey_west_tstat
from reality_engine.research.forecaster_sources import (
    W1Y,
    W3M,
    _asof_attach,
    _isin_entity,
    _market_flows,
    _nse_insider_events,
    _price_validate,
    _rolling_sums,
    _symbol_windows,
)
from reality_engine.research.forecaster_targets import _load_filings, _quarantine
from reality_engine.research.growth_forecaster import (
    FIT_CUTOFF,
    fit_predict_expanding,
    score_predictions,
)

ANNUAL_TARGETS = ("rev_4q", "rev_8q", "pat_4q", "pat_8q")
PAT_FLOOR = 0.02
STALE_DAYS = 450
CONFLICT_TOL = 0.02
SOURCE_PRIORITY = {"snapshot_results_key": 0, "w4_quarterly_results": 1, "ar_extract_vllm": 2}
# T-313 rows load as status='unverified' (model reads, loader-forced); only a
# later independent check may promote a row. Accepted = promoted statuses.
ACCEPTED_AR_STATUSES = frozenset({"accepted", "verified"})
AR_REV_MEASURES = ("revenue_from_operations",)
AR_PAT_MEASURES = ("profit_after_tax",)
DEFAULT_SNAPSHOT = "D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb"
DEFAULT_W4_RESULTS = "D:/RealityEngine/w4_sources/results_2010_2020.db"
DEFAULT_W4_SHP = "D:/RealityEngine/w4_sources/shp_2015_2020.db"
DEFAULT_QUARTERLY_PREDICTIONS = "D:/RealityEngine/forecaster/stable_2026-12-11/predictions.parquet"
DEFAULT_OUT_DIR = "D:/RealityEngine/forecaster/annual_2026-12-11"
FY_LINE_COLS = ["entity_id", "basis", "fy_end", "metric", "value", "known_at", "source"]
QUARTER_COLS = ["entity_id", "basis", "period_end", "avail_date"]


# --------------------------------------------------------------------------- #
# Small time helpers
# --------------------------------------------------------------------------- #
def ist_utc(series: pd.Series) -> pd.Series:
    """Naive timestamps are IST wall time (W4 feeds); tz-aware -> UTC. For pit_sessions."""
    ts = pd.to_datetime(series, errors="coerce")
    if getattr(ts.dt, "tz", None) is None:
        return ts.dt.tz_localize("Asia/Kolkata").dt.tz_convert("UTC")
    return ts.dt.tz_convert("UTC")


def _timed_entity(isins: pd.Series, utc_stamps: pd.Series, ent_map: dict,
                  isin_windows: dict | None) -> pd.Series:
    """isin+UTC stamp -> segment entity (T-307 r3): window holding the IST day.

    ``isin_windows=None`` keeps the legacy dateless dict map (tests/single-segment).
    """
    if not isin_windows:
        return isins.astype(str).map(ent_map)
    days = fw.ist_date(utc_stamps)
    return pd.Series([entity_for_isin(isin_windows, isin, day)
                      for isin, day in zip(isins, days)], index=isins.index, dtype=object)


def fy_end_years(period_ends: pd.Series) -> np.ndarray:
    """Indian FY end year: Apr-Dec belongs to the FY ending next March."""
    pe = pd.to_datetime(period_ends)
    year = pe.dt.year.to_numpy(dtype=int)
    month = pe.dt.month.to_numpy(dtype=int)
    return np.where(month >= 4, year + 1, year)


def fy_end_ts(years) -> pd.Timestamp:
    return pd.Timestamp(int(years), 3, 31)


def month_end_sessions(sessions: pd.DatetimeIndex, start: str = "2015-12", end: str = "2025-12") -> list[pd.Timestamp]:
    """Last trading session on/before each calendar month-end in [start, end] (YYYY-MM)."""
    sess = pd.DatetimeIndex(sessions).normalize()
    out = []
    for per in pd.period_range(start, end, freq="M"):
        cal_end = per.to_timestamp(how="end").normalize()
        pos = sess.searchsorted(cal_end, side="right") - 1
        if pos >= 0:
            out.append(pd.Timestamp(sess[pos]))
    return out


# --------------------------------------------------------------------------- #
# Fiscal-year lines: snapshot results_key (bitemporal, as-of emission)
# --------------------------------------------------------------------------- #
def _derived_quarter(reported: float, ytd: float, prev_ytd: float, same_fy_prev: bool, known: bool) -> float:
    if np.isfinite(reported):
        return float(reported)
    if not known or not np.isfinite(ytd):
        return np.nan
    if same_fy_prev and np.isfinite(prev_ytd):
        return float(ytd - prev_ytd)
    return float(ytd) if not same_fy_prev else np.nan


def fy_lines_from_filings(filings: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """FY emissions from filing versions. Pure (unit-tested); see module docstring.

    `filings` needs entity_id, basis, period_end, fy_label (start-year string),
    avail_date, rev, ytd_rev and pat values under pat_rec/ytd_pat_rec
    (falling back to pat/ytd_pat). An FY line is emitted at the first avail
    event at which its last 4 quarters are all public with finite values;
    later restatements never rewrite the emitted line.
    """
    if filings is None or filings.empty:
        return pd.DataFrame(columns=FY_LINE_COLS), pd.DataFrame(columns=QUARTER_COLS)
    f = filings.copy()
    pat_col = "pat_rec" if "pat_rec" in f.columns else "pat"
    ytd_pat_col = "ytd_pat_rec" if "ytd_pat_rec" in f.columns else "ytd_pat"
    for c in ("rev", "ytd_rev", pat_col, ytd_pat_col):
        if c not in f.columns:
            f[c] = np.nan
    f["period_end"] = pd.to_datetime(f["period_end"], errors="coerce").dt.normalize()
    f["avail_date"] = pd.to_datetime(f["avail_date"], errors="coerce").dt.normalize()
    f = f.dropna(subset=["period_end", "avail_date"]).sort_values(
        ["entity_id", "basis", "period_end", "avail_date"], kind="mergesort").reset_index(drop=True)
    if "fy_label" not in f.columns:
        _pe = pd.to_datetime(f["period_end"])
        f["fy_label"] = np.where(_pe.dt.month >= 4, _pe.dt.year, _pe.dt.year - 1).astype(str)
    f["fy_start_year"] = f["fy_label"].astype(str).str.slice(0, 4)
    f["fy_end_year"] = pd.to_numeric(f["fy_start_year"], errors="coerce") + 1
    f = f.dropna(subset=["fy_end_year"])
    f["fy_end_year"] = f["fy_end_year"].astype(int)

    rev_arr = pd.to_numeric(f["rev"], errors="coerce").to_numpy(dtype=float)
    ytd_rev_arr = pd.to_numeric(f["ytd_rev"], errors="coerce").to_numpy(dtype=float)
    pat_arr = pd.to_numeric(f[pat_col], errors="coerce").to_numpy(dtype=float)
    ytd_pat_arr = pd.to_numeric(f[ytd_pat_col], errors="coerce").to_numpy(dtype=float)
    ent_arr = f["entity_id"].astype(str).to_numpy()
    bas_arr = f["basis"].astype(str).to_numpy()
    per_ns = f["period_end"].to_numpy(dtype="datetime64[ns]").astype("int64")
    av_ns = f["avail_date"].to_numpy(dtype="datetime64[ns]").astype("int64")
    fy_arr = f["fy_end_year"].to_numpy(dtype=int)

    n_all = len(f)
    grp_change = np.ones(n_all, dtype=bool)
    if n_all > 1:
        grp_change[1:] = (ent_arr[1:] != ent_arr[:-1]) | (bas_arr[1:] != bas_arr[:-1])
    starts = np.flatnonzero(grp_change)
    ends = np.append(starts[1:], n_all)

    line_rows, quarter_rows = [], []
    for gs, ge in zip(starts, ends):
        entity, basis = ent_arr[gs], bas_arr[gs]
        sub_per = per_ns[gs:ge]
        chg = np.ones(ge - gs, dtype=bool)
        if ge - gs > 1:
            chg[1:] = sub_per[1:] != sub_per[:-1]
        p_starts = np.flatnonzero(chg)
        p_ends = np.append(p_starts[1:], ge - gs)
        n = len(p_starts)
        periods_ns = sub_per[p_starts]
        fy = fy_arr[gs + p_starts]
        # FY -> period indices (sorted by period_end)
        fy_groups: dict[int, list[int]] = {}
        for i in range(n):
            fy_groups.setdefault(int(fy[i]), []).append(i)
        cur = {k: np.full(n, np.nan) for k in ("rev", "ytd_rev", "pat", "ytd_pat")}
        known = np.zeros(n, dtype=bool)
        ptr = np.zeros(n, dtype=int)
        events: dict[int, list[int]] = {}
        for i in range(n):
            for r in range(gs + p_starts[i], gs + p_ends[i]):
                events.setdefault(int(av_ns[r]), []).append(i)
        emitted: set[tuple[int, str]] = set()
        for av in sorted(events):
            for i in events[av]:
                a0, a1 = gs + p_starts[i], gs + p_ends[i]
                while ptr[i] < (a1 - a0):
                    r = a0 + ptr[i]
                    if int(av_ns[r]) > av:
                        break
                    cur["rev"][i], cur["ytd_rev"][i] = rev_arr[r], ytd_rev_arr[r]
                    cur["pat"][i], cur["ytd_pat"][i] = pat_arr[r], ytd_pat_arr[r]
                    ptr[i] += 1
                known[i] = True
                quarter_rows.append({"entity_id": entity, "basis": basis,
                                     "period_end": pd.Timestamp(int(periods_ns[i]), unit="ns"),
                                     "avail_date": pd.Timestamp(av, unit="ns")})
            # check FYs touched by this event's periods
            for i in events[av]:
                y = int(fy[i])
                idxs = fy_groups[y]
                if len(idxs) < 4:
                    continue
                last4 = idxs[-4:]
                if not all(known[j] for j in last4):
                    continue
                span = (int(periods_ns[last4[-1]]) - int(periods_ns[last4[0]])) / 86_400_000_000_000
                if not (240 <= span <= 300):
                    continue
                for metric, rep_key, ytd_key in (("rev", "rev", "ytd_rev"), ("pat", "pat", "ytd_pat")):
                    if (y, metric) in emitted:
                        continue
                    vals = []
                    ok = True
                    for j in last4:
                        prev_ytd = cur[ytd_key][j - 1] if j > 0 else np.nan
                        same_prev = bool(j > 0 and fy[j - 1] == fy[j])
                        v = _derived_quarter(cur[rep_key][j], cur[ytd_key][j], prev_ytd, same_prev, known[j])
                        if not np.isfinite(v):
                            ok = False
                            break
                        vals.append(v)
                    if ok:
                        emitted.add((y, metric))
                        line_rows.append({"entity_id": entity, "basis": basis,
                                          "fy_end": pd.Timestamp(int(periods_ns[last4[-1]]), unit="ns"),
                                          "metric": metric,
                                          "value": float(np.sum(vals)),
                                          "known_at": pd.Timestamp(av, unit="ns"),
                                          "source": "snapshot_results_key"})
    lines = pd.DataFrame(line_rows, columns=FY_LINE_COLS)
    quarters = pd.DataFrame(quarter_rows, columns=QUARTER_COLS)
    if len(quarters):
        quarters = (quarters.sort_values(["entity_id", "basis", "period_end", "avail_date"])
                    .drop_duplicates(["entity_id", "basis", "period_end"], keep="first")
                    .reset_index(drop=True))
    return lines, quarters


def snapshot_fy_lines(con, sessions: pd.DatetimeIndex) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Snapshot FY lines + earliest quarter-avail table (for the causal basis)."""
    filings = _quarantine(_load_filings(con, sessions))
    if filings.empty:
        return pd.DataFrame(columns=FY_LINE_COLS), pd.DataFrame(columns=QUARTER_COLS)
    filings = filings.copy()
    if "fy_label" not in filings.columns:  # _load_filings sets it; keep fallback local
        filings["fy_label"] = fw.fiscal_key(
            pd.to_datetime(filings["period_end"]), filings["fy_start"]).astype(str).to_numpy()
    return fy_lines_from_filings(filings)


# --------------------------------------------------------------------------- #
# Fiscal-year lines: W4 quarterly_results (2010-2020, survivor-only coverage)
# --------------------------------------------------------------------------- #
def _fy_from_quarter_rows(long_q: pd.DataFrame) -> pd.DataFrame:
    """Sum 4 consecutive quarters per (entity, basis, metric, FY). `long_q`:
    entity_id, basis, period_end, metric, value (INR), avail_date (earliest per key)."""
    if long_q.empty:
        return pd.DataFrame(columns=FY_LINE_COLS)
    q = long_q.copy()
    q["fy_end_year"] = fy_end_years(q["period_end"])
    rows = []
    for (ent, basis, metric, y), g in q.groupby(["entity_id", "basis", "metric", "fy_end_year"], sort=True):
        g = g.sort_values("period_end")
        if len(g) < 4:
            continue
        last4 = g.iloc[-4:]
        span = (pd.Timestamp(last4["period_end"].iloc[-1]) - pd.Timestamp(last4["period_end"].iloc[0])).days
        if not (240 <= span <= 300):
            continue
        rows.append({"entity_id": ent, "basis": basis,
                     "fy_end": pd.Timestamp(last4["period_end"].max()), "metric": metric,
                     "value": float(last4["value"].sum()),
                     "known_at": pd.Timestamp(last4["avail_date"].max()),
                     "source": "w4_quarterly_results"})
    return pd.DataFrame(rows, columns=FY_LINE_COLS)


def w4_fy_lines(path, sessions: pd.DatetimeIndex, ent_map: dict,
                isin_windows: dict | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """W4 quarterly sums. Returns (fy_lines, quarters) like the snapshot loader."""
    empty_q = pd.DataFrame(columns=QUARTER_COLS)
    if path is None or not Path(path).exists():
        return pd.DataFrame(columns=FY_LINE_COLS), empty_q
    con = connect_ro(path, timeout_s=300.0)
    try:
        raw = pd.read_sql(
            "SELECT isin, quarter_end, consolidated, revenue_cr, pat_cr, published_at "
            "FROM quarterly_results WHERE timestamp_origin = 'source' "
            "AND (revenue_cr IS NOT NULL OR pat_cr IS NOT NULL)", con)
    finally:
        con.close()
    if raw.empty:
        return pd.DataFrame(columns=FY_LINE_COLS), empty_q
    raw["entity_id"] = _timed_entity(raw["isin"], ist_utc(raw["published_at"]), ent_map, isin_windows)
    raw = raw.dropna(subset=["entity_id"]).copy()
    raw["basis"] = raw["consolidated"].astype(str).map(
        {"Consolidated": "Consolidated", "Standalone": "Standalone"})
    raw = raw.dropna(subset=["basis"])
    raw["period_end"] = pd.to_datetime(raw["quarter_end"], errors="coerce").dt.normalize()
    raw["avail_date"] = pit_sessions(ist_utc(raw["published_at"]), sessions)
    raw = raw.dropna(subset=["period_end", "avail_date"])
    if raw.empty:
        return pd.DataFrame(columns=FY_LINE_COLS), empty_q
    quarters = (raw[["entity_id", "basis", "period_end", "avail_date"]]
                .sort_values("avail_date")
                .drop_duplicates(["entity_id", "basis", "period_end"], keep="first")
                .reset_index(drop=True))
    long_rows = []
    for metric, col in (("rev", "revenue_cr"), ("pat", "pat_cr")):
        part = raw.dropna(subset=[col]).copy()
        part["metric"] = metric
        part["value"] = pd.to_numeric(part[col], errors="coerce") * 1e7  # crore -> INR
        long_rows.append(part[["entity_id", "basis", "period_end", "metric", "value", "avail_date"]])
    long_q = pd.concat(long_rows, ignore_index=True) if long_rows else pd.DataFrame(
        columns=["entity_id", "basis", "period_end", "metric", "value", "avail_date"])
    if len(long_q):
        long_q = (long_q.sort_values("avail_date")
                  .drop_duplicates(["entity_id", "basis", "period_end", "metric"], keep="first")
                  .reset_index(drop=True))
    return _fy_from_quarter_rows(long_q), quarters


# --------------------------------------------------------------------------- #
# Fiscal-year lines: T-313 annual-report extraction store (accepted rows only)
# --------------------------------------------------------------------------- #
_SCALE_WORDS = (("crore", 1e7), ("crores", 1e7), ("billion", 1e9), ("million", 1e6),
                ("lakh", 1e5), ("lakhs", 1e5), ("thousand", 1e3))
_FY_RE = re.compile(r"\bfy\s?(\d{2,4})\b", re.IGNORECASE)
_YEAR4_RE = re.compile(r"\b(19|20)\d{2}\b")


def _scale_multiplier(unit, scale) -> float:
    text = f"{unit or ''} {scale or ''}".lower()
    for word, mult in _SCALE_WORDS:
        if word in text:
            return mult
    return 1.0


def _ar_fy_end_year(period, period_kind, year_col) -> int | None:
    text = str(period or "")
    m = _FY_RE.search(text)
    if m:
        y = int(m.group(1))
        return 2000 + y if y < 70 else (1900 + y if y < 100 else y)
    m = _YEAR4_RE.search(text)
    if m:
        return int(m.group(0))
    m = _YEAR4_RE.search(str(year_col or ""))
    if m:
        y = int(m.group(0))
        return y - 1 if str(period_kind or "").lower() == "previous_year" else y
    return None


def ar_fy_lines(path, sessions: pd.DatetimeIndex, ent_map: dict,
                isin_windows: dict | None = None) -> pd.DataFrame:
    """Annual lines from the T-313 `extracted_rows` store.

    Returns an empty frame when the store is absent, has no `extracted_rows`
    table, or holds no accepted rows (the loader writes every row
    `status='unverified'`; see ACCEPTED_AR_STATUSES). Revenue =
    `revenue_from_operations` (fallback: `total_income - other_income`);
    PAT = `profit_after_tax`. Values are scaled by the printed unit/scale
    words to INR. `known_at` = the AR `published_at` mapped through
    `pit_sessions` (naive stamps read as IST wall time).
    """
    if path is None or not Path(path).exists():
        return pd.DataFrame(columns=FY_LINE_COLS)
    con = connect_ro(path, timeout_s=300.0)
    try:
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "extracted_rows" not in tabs:
            return pd.DataFrame(columns=FY_LINE_COLS)
        cols = {r[1] for r in con.execute("PRAGMA table_info(extracted_rows)").fetchall()}
        wanted = [c for c in ("isin", "measure", "value", "unit", "scale", "period",
                              "period_kind", "basis", "status", "published_at",
                              "known_at", "segment", "entity_scope", "year") if c in cols]
        raw = pd.read_sql(f"SELECT {', '.join(wanted)} FROM extracted_rows", con)
    finally:
        con.close()
    if raw.empty:
        return pd.DataFrame(columns=FY_LINE_COLS)
    for c in ("unit", "scale", "period", "period_kind", "basis", "published_at",
              "known_at", "segment", "entity_scope", "year"):
        if c not in raw.columns:
            raw[c] = ""
    raw = raw[raw["status"].astype(str).str.lower().isin(ACCEPTED_AR_STATUSES)].copy()
    measures = set(AR_REV_MEASURES + AR_PAT_MEASURES + ("total_income", "other_income"))
    raw = raw[raw["measure"].astype(str).isin(measures)].copy()
    raw = raw[raw["period_kind"].astype(str).str.lower().isin(("current_year", "previous_year"))]
    raw = raw[raw["segment"].astype(str).str.strip().eq("")]
    raw = raw[~raw["entity_scope"].astype(str).str.lower().isin(
        ("subsidiary", "group", "segment", "associate"))]
    raw["basis"] = raw["basis"].astype(str).str.lower().map(
        {"consolidated": "Consolidated", "standalone": "Standalone", "stand alone": "Standalone"})
    raw = raw.dropna(subset=["basis"])
    raw["value_inr"] = pd.to_numeric(raw["value"], errors="coerce") * \
        [_scale_multiplier(u, s) for u, s in zip(raw["unit"], raw["scale"])]
    fy = [_ar_fy_end_year(p, pk, y) for p, pk, y in
          zip(raw["period"], raw["period_kind"], raw["year"])]
    raw["fy_end_year"] = fy
    raw = raw.dropna(subset=["fy_end_year", "value_inr"]).copy()
    raw["fy_end_year"] = raw["fy_end_year"].astype(int)
    stamp = raw["published_at"].where(raw["published_at"].astype(str).str.strip().ne(""), raw["known_at"])
    raw["avail_date"] = pit_sessions(ist_utc(stamp), sessions)
    raw = raw.dropna(subset=["avail_date"])
    # Time-aware (T-307 r3): segment whose window holds the filing stamp IST day.
    raw["entity_id"] = _timed_entity(raw["isin"], ist_utc(stamp.loc[raw.index]), ent_map, isin_windows)
    raw = raw.dropna(subset=["entity_id"])
    if raw.empty:
        return pd.DataFrame(columns=FY_LINE_COLS)
    raw = (raw.sort_values("avail_date")
           .drop_duplicates(["entity_id", "basis", "fy_end_year", "measure"], keep="first")
           .reset_index(drop=True))
    piv = raw.pivot_table(index=["entity_id", "basis", "fy_end_year"], columns="measure",
                          values="value_inr", aggfunc="first")
    avail = raw.pivot_table(index=["entity_id", "basis", "fy_end_year"], columns="measure",
                            values="avail_date", aggfunc="first")
    rows = []
    for key in piv.index:
        ent, basis, y = key
        fy_end = fy_end_ts(y)
        rev = piv.loc[key].get("revenue_from_operations", np.nan) if "revenue_from_operations" in piv.columns else np.nan
        rev_av = avail.loc[key].get("revenue_from_operations", pd.NaT) if "revenue_from_operations" in avail.columns else pd.NaT
        if not np.isfinite(rev) and {"total_income", "other_income"} <= set(piv.columns):
            tot = piv.loc[key].get("total_income", np.nan)
            oth = piv.loc[key].get("other_income", np.nan)
            if np.isfinite(tot) and np.isfinite(oth):
                rev = tot - oth
                avs = [avail.loc[key].get(c, pd.NaT) for c in ("total_income", "other_income")]
                rev_av = max([a for a in avs if pd.notna(a)], default=pd.NaT)
        if np.isfinite(rev) and pd.notna(rev_av):
            rows.append({"entity_id": ent, "basis": basis, "fy_end": fy_end, "metric": "rev",
                         "value": float(rev), "known_at": pd.Timestamp(rev_av),
                         "source": "ar_extract_vllm"})
        pat = piv.loc[key].get("profit_after_tax", np.nan) if "profit_after_tax" in piv.columns else np.nan
        pat_av = avail.loc[key].get("profit_after_tax", pd.NaT) if "profit_after_tax" in avail.columns else pd.NaT
        if np.isfinite(pat) and pd.notna(pat_av):
            rows.append({"entity_id": ent, "basis": basis, "fy_end": fy_end, "metric": "pat",
                         "value": float(pat), "known_at": pd.Timestamp(pat_av),
                         "source": "ar_extract_vllm"})
    return pd.DataFrame(rows, columns=FY_LINE_COLS)


# --------------------------------------------------------------------------- #
# Merge candidate FY lines: earliest public value wins, >2% conflicts reported
# --------------------------------------------------------------------------- #
def merge_fy_lines(candidates: list[pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame]:
    frames = [c for c in candidates if c is not None and len(c)]
    if not frames:
        return pd.DataFrame(columns=FY_LINE_COLS), pd.DataFrame(columns=[
            "entity_id", "basis", "fy_end", "metric", "kept_value", "kept_source",
            "kept_known_at", "other_value", "other_source", "other_known_at", "rel_diff"])
    allc = pd.concat(frames, ignore_index=True)
    allc["fy_end"] = pd.to_datetime(allc["fy_end"]).dt.normalize()
    allc["known_at"] = pd.to_datetime(allc["known_at"]).dt.normalize()
    allc = allc.dropna(subset=["entity_id", "known_at"])
    allc["entity_id"] = allc["entity_id"].astype(str)
    allc["_prio"] = allc["source"].map(SOURCE_PRIORITY).fillna(9)
    allc = allc.sort_values(["entity_id", "basis", "fy_end", "metric", "known_at", "_prio"],
                            kind="mergesort").reset_index(drop=True)
    keys = ["entity_id", "basis", "fy_end", "metric"]
    winners = allc.drop_duplicates(keys, keep="first").copy()
    rev_win = {(r.entity_id, r.basis, r.fy_end): r.value
               for r in winners[winners["metric"] == "rev"].itertuples()}
    win_map = {(r.entity_id, r.basis, r.fy_end, r.metric): r for r in winners.itertuples()}
    conflict_rows = []
    win_idx = set(winners.index)
    for r in allc.itertuples():
        if r.Index in win_idx:
            continue
        w = win_map[(r.entity_id, r.basis, r.fy_end, r.metric)]
        floor = 0.0
        if r.metric == "pat":
            floor = PAT_FLOOR * abs(rev_win.get((r.entity_id, r.basis, r.fy_end), 0.0))
        scale = max(abs(w.value), floor)
        diff = abs(r.value - w.value)
        rel = diff / scale if scale > 0 else (np.inf if diff > 0 else 0.0)
        if rel > CONFLICT_TOL:
            conflict_rows.append({
                "entity_id": r.entity_id, "basis": r.basis, "fy_end": r.fy_end,
                "metric": r.metric, "kept_value": w.value, "kept_source": w.source,
                "kept_known_at": w.known_at, "other_value": r.value,
                "other_source": r.source, "other_known_at": r.known_at, "rel_diff": rel})
    conflicts = pd.DataFrame(conflict_rows, columns=[
        "entity_id", "basis", "fy_end", "metric", "kept_value", "kept_source",
        "kept_known_at", "other_value", "other_source", "other_known_at", "rel_diff"])
    return winners[FY_LINE_COLS].reset_index(drop=True), conflicts


def causal_basis_switch(quarters: pd.DataFrame) -> dict[str, pd.Timestamp]:
    """Entity -> first session with >= 4 distinct Consolidated quarters public."""
    out: dict[str, pd.Timestamp] = {}
    if quarters is None or quarters.empty:
        return out
    cons = quarters[quarters["basis"] == "Consolidated"].copy()
    if cons.empty:
        return out
    cons["avail_date"] = pd.to_datetime(cons["avail_date"]).dt.normalize()
    cons = cons.sort_values(["entity_id", "avail_date", "period_end"])
    for ent, g in cons.groupby("entity_id", sort=False):
        avails = g.drop_duplicates("period_end").sort_values("avail_date")["avail_date"].to_numpy()
        if len(avails) >= 4:
            out[str(ent)] = pd.Timestamp(avails[3])
    return out


# --------------------------------------------------------------------------- #
# Attach FY features/targets to a (date, entity_id) grid. Pure: inputs only.
# --------------------------------------------------------------------------- #
def _pat_growth(pat0, pat_prev, rev_prev):
    if not all(np.isfinite([pat0, pat_prev, rev_prev])) or rev_prev <= 0:
        return np.nan
    denom = max(abs(pat_prev), PAT_FLOOR * rev_prev)
    return (pat0 - pat_prev) / denom if denom > 0 else np.nan


def attach_fy_features(grid: pd.DataFrame, fy_lines: pd.DataFrame,
                       switch: dict[str, pd.Timestamp]) -> pd.DataFrame:
    """Add FY features/targets (see module docstring) to every grid row.

    Rows are never dropped: an entity/date with no known FY line keeps NaN
    FY features. Fiscal years are keyed by their actual `fy_end` date; the
    previous/next FY is the line ending ~1 year before/after (within 45
    days), so March and December year-ends never collide. `known_date_4q`/
    `known_date_8q` are the max known_at over the metrics present for the
    realising FY (NaT when absent).
    """
    out = grid.reset_index(drop=True).copy()
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    out["entity_id"] = out["entity_id"].astype(str)
    n = len(out)
    cols = ["ttm_rev_yoy", "ttm_pat_yoy_rec", "rev_accel", "pat_accel",
            "pat_margin_rec", "pat_margin_chg", "log_ttm_rev",
            "fy_rev_g1", "fy_rev_g2", "fy_pat_g1", "fy_pat_g2",
            "fy_rev0", "fy_pat0",
            "target_rev_4q", "target_pat_4q", "target_rev_8q", "target_pat_8q",
            "naive_rev_4q", "naive_pat_4q", "naive_rev_8q", "naive_pat_8q"]
    for c in cols:
        out[c] = np.nan
    for c in ("fy_end0_rev", "fy_end0_pat", "known_date_4q", "known_date_8q",
              "known_date_4q_rev", "known_date_4q_pat", "known_date_8q_rev", "known_date_8q_pat"):
        out[c] = pd.Series(pd.NaT, index=out.index, dtype="datetime64[ns]")
    out["basis_chosen"] = ""
    if fy_lines is None or fy_lines.empty or n == 0:
        return out.sort_values(["date", "entity_id"]).reset_index(drop=True)

    lines = fy_lines.copy()
    lines["known_at"] = pd.to_datetime(lines["known_at"]).dt.normalize()
    lines["fy_end"] = pd.to_datetime(lines["fy_end"]).dt.normalize()
    lines = lines.dropna(subset=["fy_end", "known_at"])
    series: dict[tuple[str, str], dict[str, dict]] = {}
    for (ent, basis), g in lines.groupby(["entity_id", "basis"], sort=False):
        ent_s = {}
        for metric in ("rev", "pat"):
            gm = g[g["metric"] == metric].sort_values("fy_end")
            by_end = {pd.Timestamp(fe): (float(v), pd.Timestamp(k)) for fe, v, k in
                      zip(gm["fy_end"], pd.to_numeric(gm["value"], errors="coerce"), gm["known_at"])}
            ent_s[metric] = {
                "ends": gm["fy_end"].to_numpy(dtype="datetime64[ns]"),
                "vals": pd.to_numeric(gm["value"], errors="coerce").to_numpy(dtype=float),
                "known": gm["known_at"].to_numpy(dtype="datetime64[ns]"),
                "by_end": by_end,
            }
        series[(str(ent), str(basis))] = ent_s

    dates = out["date"].to_numpy(dtype="datetime64[ns]")
    ents = out["entity_id"].astype(str).to_numpy()
    pos_by_ent: dict[str, np.ndarray] = {}
    order = np.argsort(ents, kind="stable")
    sorted_ents = ents[order]
    bounds = np.flatnonzero(np.r_[True, sorted_ents[1:] != sorted_ents[:-1], True])
    for lo, hi in zip(bounds[:-1], bounds[1:]):
        pos_by_ent[sorted_ents[lo]] = order[lo:hi]

    def _offset_end(s: dict, fy_end: pd.Timestamp, years: int):
        """(value, known_at) of the FY ending ~`years` after fy_end (within 45d), or None."""
        target = fy_end + pd.DateOffset(years=int(years))
        hit = s["by_end"].get(target)
        if hit is not None:
            return hit
        best = None
        for end, hit in s["by_end"].items():
            delta = abs((end - target).days)
            if delta <= 45 and (best is None or delta < best[0]):
                best = (delta, hit)
        return best[1] if best else None

    def _last_known(s: dict, t_ns: int):
        """(fy_end, value, known_at) of latest-ending FY with known_at <= t, or None."""
        best = None
        for end_ns, v, k in zip(s["ends"], s["vals"], s["known"]):
            if int(k) <= t_ns and np.isfinite(v):
                if best is None or int(end_ns) > best[0]:
                    best = (int(end_ns), float(v), pd.Timestamp(int(k), unit="ns"))
        if best is None:
            return None
        return pd.Timestamp(best[0], unit="ns"), best[1], best[2]

    def _growth(s: dict, fy0_end: pd.Timestamp, kind: str, rev_s: dict):
        """(g1, g2): growth into fy0_end vs 1y/2y earlier FY (consecutive required)."""
        cur = s["by_end"].get(fy0_end)
        prev = _offset_end(s, fy0_end, -1)
        if cur is None or prev is None:
            return np.nan, np.nan
        v0, v1 = cur[0], prev[0]
        prev2 = _offset_end(s, fy0_end, -2)
        if kind == "rev":
            g1 = v0 / v1 - 1.0 if v1 > 0 else np.nan
            g2 = v1 / prev2[0] - 1.0 if (prev2 is not None and prev2[0] > 0 and np.isfinite(g1)) else np.nan
            return g1, g2
        rev_prev = _offset_end(rev_s, fy0_end, -1)
        g1 = _pat_growth(v0, v1, rev_prev[0] if rev_prev else np.nan)
        g2 = np.nan
        if prev2 is not None:
            rev_prev2 = _offset_end(rev_s, fy0_end, -2)
            g2 = _pat_growth(v1, prev2[0], rev_prev2[0] if rev_prev2 else np.nan)
        return g1, g2

    for ent, pos in pos_by_ent.items():
        sw = switch.get(ent)
        for row_i, t_ns in zip(pos, dates[pos]):
            t = pd.Timestamp(int(t_ns), unit="ns")
            basis = "Consolidated" if (sw is not None and sw <= t) else "Standalone"
            out.at[row_i, "basis_chosen"] = basis
            ent_s = series.get((ent, basis))
            if ent_s is None:
                continue
            rev_s, pat_s = ent_s["rev"], ent_s["pat"]
            rev0 = _last_known(rev_s, int(t_ns))
            pat0 = _last_known(pat_s, int(t_ns))
            rev_stale = rev0 is None or (t - rev0[2]).days > STALE_DAYS
            pat_stale = pat0 is None or (t - pat0[2]).days > STALE_DAYS
            g1r = g2r = g1p = g2p = np.nan
            if rev0 is not None and not rev_stale:
                out.at[row_i, "fy_end0_rev"] = rev0[0]
                out.at[row_i, "fy_rev0"] = rev0[1]
                g1r, g2r = _growth(rev_s, rev0[0], "rev", rev_s)
                out.at[row_i, "ttm_rev_yoy"] = g1r
                out.at[row_i, "fy_rev_g1"] = g1r
                out.at[row_i, "fy_rev_g2"] = g2r
                if np.isfinite(g1r) and np.isfinite(g2r):
                    out.at[row_i, "rev_accel"] = g1r - g2r
                if rev0[1] > 0:
                    out.at[row_i, "log_ttm_rev"] = float(np.log(rev0[1]))
            if pat0 is not None and not pat_stale:
                out.at[row_i, "fy_end0_pat"] = pat0[0]
                out.at[row_i, "fy_pat0"] = pat0[1]
                g1p, g2p = _growth(pat_s, pat0[0], "pat", rev_s)
                out.at[row_i, "ttm_pat_yoy_rec"] = g1p
                out.at[row_i, "fy_pat_g1"] = g1p
                out.at[row_i, "fy_pat_g2"] = g2p
                if np.isfinite(g1p) and np.isfinite(g2p):
                    out.at[row_i, "pat_accel"] = g1p - g2p
                rev_at_pat = rev_s["by_end"].get(pat0[0])
                rev_prev_pat = _offset_end(rev_s, pat0[0], -1)
                pat_prev = _offset_end(pat_s, pat0[0], -1)
                if rev_at_pat is not None and rev_at_pat[0] > 0 and np.isfinite(rev_at_pat[0]):
                    margin = pat0[1] / rev_at_pat[0]
                    out.at[row_i, "pat_margin_rec"] = margin
                    if rev_prev_pat is not None and pat_prev is not None \
                            and rev_prev_pat[0] > 0 and np.isfinite(rev_prev_pat[0]):
                        out.at[row_i, "pat_margin_chg"] = margin - pat_prev[0] / rev_prev_pat[0]
            if np.isfinite(g1r):
                out.at[row_i, "naive_rev_4q"] = g1r
                out.at[row_i, "naive_rev_8q"] = (1.0 + min(max(g1r, -0.8), 2.0)) ** 2 - 1.0
            if np.isfinite(g1p):
                out.at[row_i, "naive_pat_4q"] = g1p
                out.at[row_i, "naive_pat_8q"] = 2.0 * min(max(g1p, -1.0), 2.0)
            for horizon, step in (("4q", 1), ("8q", 2)):
                knowns = []
                if rev0 is not None and not rev_stale:
                    tgt = _offset_end(rev_s, rev0[0], step)
                    if tgt is not None and np.isfinite(tgt[0]):
                        kd = tgt[1]
                        out.at[row_i, f"known_date_{horizon}_rev"] = kd
                        knowns.append(kd)
                        if kd > t and rev0[1] > 0:
                            out.at[row_i, f"target_rev_{horizon}"] = tgt[0] / rev0[1] - 1.0
                if pat0 is not None and not pat_stale:
                    tgt = _offset_end(pat_s, pat0[0], step)
                    if tgt is not None and np.isfinite(tgt[0]):
                        kd = tgt[1]
                        out.at[row_i, f"known_date_{horizon}_pat"] = kd
                        knowns.append(kd)
                        rev_at_pat0 = rev_s["by_end"].get(pat0[0], (np.nan, None))[0]
                        if kd > t and np.isfinite(rev_at_pat0) and rev_at_pat0 > 0:
                            denom = max(abs(pat0[1]), PAT_FLOOR * rev_at_pat0)
                            if denom > 0:
                                out.at[row_i, f"target_pat_{horizon}"] = (tgt[0] - pat0[1]) / denom
                if knowns:
                    out.at[row_i, f"known_date_{horizon}"] = max(knowns)
    # hard guard: a target never survives with known_date <= t (shared column is
    # the max over metrics, so per-metric targets are already guarded above;
    # this also blanks any row whose realising FY was public by t)
    for horizon in ("4q", "8q"):
        kd = pd.to_datetime(out[f"known_date_{horizon}"])
        leaked = kd.notna() & (kd <= out["date"])
        out.loc[leaked, [f"target_rev_{horizon}", f"target_pat_{horizon}"]] = np.nan
    return out.sort_values(["date", "entity_id"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Universe grid + price/insider/promoter/market features (snapshot read-only)
# --------------------------------------------------------------------------- #
def build_universe_grid(con, sessions: pd.DatetimeIndex,
                        start: str = "2015-12", end: str = "2025-12") -> pd.DataFrame:
    month_ends = month_end_sessions(sessions, start, end)
    me = pd.DataFrame({"t": pd.to_datetime(month_ends).date})
    con.register("_t314_month_ends", me)
    try:
        grid = con.execute(
            "SELECT m.t AS date, p.entity_id AS entity_id, "
            "count(DISTINCT p.date) AS n_days_prior_12m "
            "FROM _t314_month_ends m JOIN px_daily p "
            "ON p.date <= m.t AND p.date > m.t - INTERVAL 12 MONTH "
            "GROUP BY 1, 2 HAVING count(DISTINCT p.date) >= 100 ORDER BY 1, 2").df()
        last_px = con.execute(
            "SELECT entity_id, max(date) AS last_date, arg_max(isin, date) AS isin "
            "FROM px_daily GROUP BY 1").df()
        sector_map: dict[str, str] = {}
        if con.execute("SELECT 1 FROM information_schema.tables WHERE table_name='company_industry'").fetchone():
            ci = con.execute(
                "SELECT entity_id, sector FROM company_industry "
                "WHERE sector IS NOT NULL AND trim(sector) <> ''").df()
            for ent, sec in zip(ci["entity_id"].astype(str), ci["sector"]):
                sector_map.setdefault(ent, str(sec))
    finally:
        con.unregister("_t314_month_ends")
    grid["date"] = pd.to_datetime(grid["date"]).dt.normalize()
    grid["entity_id"] = grid["entity_id"].astype(str)
    last_px["entity_id"] = last_px["entity_id"].astype(str)
    grid = grid.merge(last_px, on="entity_id", how="left")
    grid["is_delisted"] = pd.to_datetime(grid["last_date"]) < pd.Timestamp("2026-01-01")
    grid["sector"] = grid["entity_id"].map(sector_map).fillna("Unknown")
    return grid[["date", "entity_id", "isin", "sector", "is_delisted",
                 "n_days_prior_12m", "last_date"]].sort_values(
                     ["date", "entity_id"]).reset_index(drop=True)


def _price_features(con, grid: pd.DataFrame) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    """(mom_12_1, mom_6_1, close, shares) aligned to grid rows (mcap inputs).

    Momentum definitions replicate `forecaster_sources._px_features` on NSE
    adj_close (21/126/252-row shifts). Shares are `share_counts_clean`
    as-of `period_end + 60d` (conservative filing lag; no known_at is held).
    """
    n = len(grid)
    mom12 = pd.Series(np.nan, index=grid.index, dtype=float)
    mom6 = pd.Series(np.nan, index=grid.index, dtype=float)
    close_s = pd.Series(np.nan, index=grid.index, dtype=float)
    if n == 0:
        return mom12, mom6, close_s, pd.Series(np.nan, index=grid.index, dtype=float)
    t0 = pd.to_datetime(grid["date"]).min() - pd.Timedelta(days=800)
    t1 = pd.to_datetime(grid["date"]).max()
    px = con.execute(
        "SELECT entity_id, date, close, adj_close FROM px_daily "
        "WHERE exch = 'NSE' AND adj_close IS NOT NULL AND adj_close > 0 "
        "AND date >= ? AND date <= ? ORDER BY entity_id, date", [t0.date(), t1.date()]).df()
    shares_d = con.execute(
        "SELECT entity_id, period_end, shares_clean FROM share_counts_clean "
        "WHERE shares_clean IS NOT NULL AND shares_clean > 0").df()
    px["date"] = pd.to_datetime(px["date"]).dt.normalize()
    px["entity_id"] = px["entity_id"].astype(str)
    px = px.sort_values(["entity_id", "date"]).reset_index(drop=True)
    g = px.groupby("entity_id", sort=False)
    for nm, w in (("p21", 21), ("p126", 126), ("p252", 252)):
        px[nm] = g["adj_close"].shift(w)
    px["mom_12_1"] = px["p21"] / px["p252"] - 1.0
    px["mom_6_1"] = px["p21"] / px["p126"] - 1.0
    facts = (px[["entity_id", "date", "close", "mom_12_1", "mom_6_1"]]
             .rename(columns={"date": "avail_date"})
             .drop_duplicates(["entity_id", "avail_date"], keep="last"))
    attached = _asof_attach(grid, facts, ["mom_12_1", "mom_6_1", "close"])
    mom12 = pd.to_numeric(attached["mom_12_1"], errors="coerce").reset_index(drop=True)
    mom6 = pd.to_numeric(attached["mom_6_1"], errors="coerce").reset_index(drop=True)
    close_s = pd.to_numeric(attached["close"], errors="coerce").reset_index(drop=True)
    shares_s = pd.Series(np.nan, index=grid.index, dtype=float)
    if len(shares_d):
        shares_d["entity_id"] = shares_d["entity_id"].astype(str)
        shares_d["avail_date"] = pd.to_datetime(shares_d["period_end"]) + pd.Timedelta(days=60)
        shares_d = shares_d.dropna(subset=["avail_date"])
        shares_d = shares_d.sort_values("avail_date").drop_duplicates(
            ["entity_id", "avail_date"], keep="last")
        at = _asof_attach(grid, shares_d, ["shares_clean"])
        shares_s = pd.to_numeric(at["shares_clean"], errors="coerce").reset_index(drop=True)
    return mom12, mom6, close_s, shares_s


def _insider_features(con, panel: pd.DataFrame, sessions: pd.DatetimeIndex,
                      mcap: pd.Series) -> pd.DataFrame:
    """ins_buy_val_mcap_3m/12m, ins_buy_count_3m, ins_nonprom_sell_mcap_3m (NaN pre-feed)."""
    cols = ["ins_buy_val_mcap_3m", "ins_buy_val_mcap_12m", "ins_buy_count_3m",
            "ins_nonprom_sell_mcap_3m"]
    out = pd.DataFrame({c: np.nan for c in cols}, index=panel.index)
    try:
        ev = _nse_insider_events(con, sessions, _isin_entity(con), _symbol_windows(con))
    except Exception:
        return out
    if ev is None or ev.empty:
        return out
    try:
        ev = _price_validate(ev, con)
    except Exception:
        pass
    if ev.empty:
        return out
    ev["avail_date"] = pd.to_datetime(ev["avail_date"]).dt.normalize()
    feed_start = ev["avail_date"].min()
    denom = pd.to_numeric(mcap, errors="coerce").where(lambda s: s > 0)
    buys = ev[ev["bucket"] == "buy"].copy()
    if not buys.empty:
        b2 = buys.assign(_one=1.0, _v=pd.to_numeric(buys["value"], errors="coerce"))
        bi = _rolling_sums(panel, b2, [("v3", "_v", W3M), ("v12", "_v", W1Y), ("c3", "_one", W3M)])
        out["ins_buy_val_mcap_3m"] = (bi["v3"].to_numpy() / denom.to_numpy())
        out["ins_buy_val_mcap_12m"] = (bi["v12"].to_numpy() / denom.to_numpy())
        out["ins_buy_count_3m"] = bi["c3"].to_numpy()
    sells_np = ev[(ev["bucket"] == "sell") & (~ev["promoter"].fillna(False))].copy()
    if not sells_np.empty:
        s2 = sells_np.assign(_v=pd.to_numeric(sells_np["value"], errors="coerce"))
        sv = _rolling_sums(panel, s2, [("x", "_v", W3M)])["x"].to_numpy()
        out["ins_nonprom_sell_mcap_3m"] = sv / denom.to_numpy()
    pre = pd.to_datetime(panel["date"]) < feed_start
    out.loc[pre.to_numpy(), :] = np.nan
    return out


def _promoter_w4_features(panel: pd.DataFrame, path, sessions: pd.DatetimeIndex,
                          ent_map: dict, isin_windows: dict | None = None) -> pd.DataFrame:
    """promoter_pct / promoter_chg_1q / promoter_chg_4q from W4 shp (NaN if store absent)."""
    cols = ["promoter_pct", "promoter_chg_1q", "promoter_chg_4q"]
    out = pd.DataFrame({c: np.nan for c in cols}, index=panel.index)
    if path is None or not Path(path).exists():
        return out
    con = connect_ro(path, timeout_s=300.0)
    try:
        raw = pd.read_sql(
            "SELECT isin, quarter_end, promoter_pct, broadcast_at FROM shp_history "
            "WHERE promoter_pct IS NOT NULL AND promoter_pct >= 0 AND promoter_pct <= 100 "
            "AND timestamp_origin = 'source'", con)
    finally:
        con.close()
    if raw.empty:
        return out
    raw["quarter_end"] = pd.to_datetime(raw["quarter_end"], errors="coerce").dt.normalize()
    raw["known_raw"] = ist_utc(raw["broadcast_at"])
    raw["entity_id"] = _timed_entity(raw["isin"], raw["known_raw"], ent_map, isin_windows)
    raw = raw.dropna(subset=["entity_id", "quarter_end", "known_raw"])
    raw = raw[raw["quarter_end"].dt.month.isin([3, 6, 9, 12])]
    if raw.empty:
        return out
    raw = (raw.sort_values(["entity_id", "quarter_end", "known_raw"])
           .drop_duplicates(["entity_id", "quarter_end"], keep="last")
           .sort_values(["entity_id", "quarter_end"]).reset_index(drop=True))
    g = raw.groupby("entity_id", sort=False)
    raw["promoter_chg_1q"] = raw["promoter_pct"] - g["promoter_pct"].shift(1)
    raw["promoter_chg_4q"] = raw["promoter_pct"] - g["promoter_pct"].shift(4)
    gap1 = (raw["quarter_end"] - g["quarter_end"].shift(1)).dt.days
    gap4 = (raw["quarter_end"] - g["quarter_end"].shift(4)).dt.days
    raw.loc[~gap1.between(75, 110), "promoter_chg_1q"] = np.nan
    raw.loc[~gap4.between(345, 385), "promoter_chg_4q"] = np.nan
    known_max = raw.groupby("entity_id", sort=False)["known_raw"].cummax()
    raw["avail_date"] = pit_sessions(known_max, sessions)
    raw = raw.dropna(subset=["avail_date"])
    if raw.empty:
        return out
    at = _asof_attach(panel, raw, cols)
    for c in cols:
        out[c] = pd.to_numeric(at[c], errors="coerce").to_numpy()
    return out


def build_panel(snapshot, w4_results, w4_shp, ar_store) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    """Full annual panel + merged FY lines + conflicts + run stats. Read-only inputs."""
    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        con.execute("SET threads=2")
        con.execute("SET preserve_insertion_order=false")
        sess_df = con.execute("SELECT DISTINCT date FROM px_daily ORDER BY date").df()
        sessions = pd.DatetimeIndex(pd.to_datetime(sess_df["date"])).normalize()
        # Time-aware segment windows (T-307 r3); ent_map is the dateless-latest fallback.
        isin_windows = fw._isin_windows(con)
        ent_map = {str(k): entity_for_isin(isin_windows, k, None, dateless="latest")
                   for k in isin_windows}
        grid = build_universe_grid(con, sessions)
        lines_snap, q_snap = snapshot_fy_lines(con, sessions)
        lines_w4, q_w4 = w4_fy_lines(w4_results, sessions, ent_map, isin_windows)
        lines_ar = ar_fy_lines(ar_store, sessions, ent_map, isin_windows)
        lines, conflicts = merge_fy_lines([lines_snap, lines_w4, lines_ar])
        quarters_all = pd.concat([q for q in (q_snap, q_w4) if q is not None and len(q)],
                                 ignore_index=True)
        if len(quarters_all):
            quarters_all = (quarters_all.sort_values("avail_date")
                            .drop_duplicates(["entity_id", "basis", "period_end"], keep="first")
                            .reset_index(drop=True))
        panel = attach_fy_features(grid, lines, causal_basis_switch(quarters_all))
        mom12, mom6, close_s, shares_s = _price_features(con, panel)
        panel["mom_12_1"] = mom12.to_numpy()
        panel["mom_6_1"] = mom6.to_numpy()
        panel["close"] = close_s.to_numpy()
        panel["shares"] = shares_s.to_numpy()
        panel["mcap"] = panel["close"] * panel["shares"]
        panel["size"] = np.where(panel["mcap"] > 0, np.log(panel["mcap"].where(panel["mcap"] > 0)), np.nan)
        rank = panel["mcap"].groupby(panel["date"]).rank(ascending=False, method="min")
        panel["size_bucket"] = "Micro"
        panel.loc[rank.notna() & (rank <= 500), "size_bucket"] = "Small"
        panel.loc[rank.notna() & (rank <= 250), "size_bucket"] = "Mid"
        panel.loc[rank.notna() & (rank <= 100), "size_bucket"] = "Large"
        rev0 = pd.to_numeric(panel["fy_rev0"], errors="coerce")
        pat0 = pd.to_numeric(panel["fy_pat0"], errors="coerce")
        mcap_pos = panel["mcap"].where(panel["mcap"] > 0)
        panel["ps_ratio"] = mcap_pos / rev0.where(rev0 > 0)
        panel["pe_ratio"] = mcap_pos / pat0.where(pat0 > 0)
        panel["earnings_yield_recurring"] = pat0 / mcap_pos
        ins = _insider_features(con, panel, sessions, panel["mcap"])
        for c in ins.columns:
            panel[c] = ins[c].to_numpy()
        prom = _promoter_w4_features(panel, w4_shp, sessions, ent_map, isin_windows)
        for c in prom.columns:
            panel[c] = prom[c].to_numpy()
        flows = _market_flows(con, sessions, pd.DatetimeIndex(panel["date"].unique()))
        fmap = {pd.Timestamp(d): flows.loc[d] for d in flows.index}
        panel["mkt_fii_net_3m"] = [fmap.get(pd.Timestamp(d), {}).get("mkt_fii_net_3m", np.nan)
                                   if pd.Timestamp(d) in fmap else np.nan for d in panel["date"]]
        panel["mkt_dii_net_3m"] = [fmap.get(pd.Timestamp(d), {}).get("mkt_dii_net_3m", np.nan)
                                   if pd.Timestamp(d) in fmap else np.nan for d in panel["date"]]
        stats = {"fy_lines_by_source": {str(k): int(v) for k, v in
                                        lines["source"].value_counts().to_dict().items()} if len(lines) else {},
                 "fy_conflicts": int(len(conflicts)),
                 "ar_store": str(ar_store) if ar_store else None,
                 "ar_rows_used": int(len(lines_ar)) if lines_ar is not None else 0,
                 "w4_results_present": bool(w4_results and Path(w4_results).exists()),
                 "w4_shp_present": bool(w4_shp and Path(w4_shp).exists())}
        ent_del = dict(zip(grid.drop_duplicates("entity_id")["entity_id"].astype(str),
                           grid.drop_duplicates("entity_id")["is_delisted"]))
        pre2020 = lines[pd.to_datetime(lines["fy_end"]) <= pd.Timestamp("2020-03-31")] if len(lines) else lines
        ents_pre = set(pre2020["entity_id"].astype(str)) if len(pre2020) else set()
        stats["entities_with_pre2021_fy_lines"] = int(len(ents_pre))
        stats["entities_with_pre2021_fy_lines_delisted"] = int(
            sum(1 for e in ents_pre if ent_del.get(e, False)))
        stats["entities_with_pre2021_fy_lines_surviving"] = int(
            sum(1 for e in ents_pre if not ent_del.get(e, False)))
    finally:
        con.close()
    return panel.sort_values(["date", "entity_id"]).reset_index(drop=True), lines, conflicts, stats


# --------------------------------------------------------------------------- #
# Reports: coverage by year, IC by year, quarterly-model comparison
# --------------------------------------------------------------------------- #
COVERAGE_FEATURES = ["ttm_rev_yoy", "ttm_pat_yoy_rec", "pat_margin_rec", "mom_12_1",
                     "size", "ins_buy_val_mcap_3m", "promoter_pct", "promoter_chg_1q",
                     "mkt_fii_net_3m", "ps_ratio"]


def coverage_by_year(panel: pd.DataFrame) -> pd.DataFrame:
    p = panel.copy()
    p["year"] = pd.to_datetime(p["date"]).dt.year
    rows = []
    for year, g in p.groupby("year", sort=True):
        surv = g[~g["is_delisted"].fillna(False)]
        dele = g[g["is_delisted"].fillna(False)]
        row = {"year": int(year), "grid_rows": int(len(g)),
               "entities": int(g["entity_id"].nunique()),
               "rows_surviving": int(len(surv)), "rows_delisted": int(len(dele)),
               "entities_surviving": int(surv["entity_id"].nunique()),
               "entities_delisted": int(dele["entity_id"].nunique())}
        for c in COVERAGE_FEATURES:
            row[f"cov_{c}"] = float(pd.to_numeric(g[c], errors="coerce").notna().mean()) if c in g else np.nan
        for c in ("target_rev_4q", "target_pat_4q", "target_rev_8q", "target_pat_8q"):
            row[f"cov_{c}"] = float(pd.to_numeric(g[c], errors="coerce").notna().mean()) if c in g else np.nan
        for c in ("target_rev_4q", "target_pat_4q"):
            row[f"{c}_cov_surviving"] = float(pd.to_numeric(surv[c], errors="coerce").notna().mean()) if len(surv) and c in surv else np.nan
            row[f"{c}_cov_delisted"] = float(pd.to_numeric(dele[c], errors="coerce").notna().mean()) if len(dele) and c in dele else np.nan
        rows.append(row)
    return pd.DataFrame(rows)


def _monthly_ic(frame: pd.DataFrame, pred_col: str, target_col: str) -> dict:
    """Mean monthly Spearman IC + Q5/Q1 hit (same convention as growth_forecaster)."""
    sub = frame.dropna(subset=[pred_col, target_col]).copy()
    if sub.empty:
        return {"rank_ic": None, "q5_hit_med": None, "q1_hit_med": None, "n_months": 0, "n_rows": 0}
    ics, q5s, q1s, n = [], [], [], 0
    for _, g in sub.groupby("date", sort=True):
        if len(g) < 20:
            continue
        y = pd.to_numeric(g[target_col], errors="coerce").to_numpy(dtype=float)
        p = pd.to_numeric(g[pred_col], errors="coerce").to_numpy(dtype=float)
        ic = spearman_ic(p, y)
        if ic is None or (isinstance(ic, float) and not np.isfinite(ic)):
            continue
        order = np.argsort(-p, kind="mergesort")
        ys = y[order]
        k = max(1, len(ys) // 5)
        med = float(np.median(y))
        ics.append(float(ic))
        q5s.append(float(np.mean(ys[:k] > med)))
        q1s.append(float(np.mean(ys[-k:] < med)))
        n += 1
    if not ics:
        return {"rank_ic": None, "q5_hit_med": None, "q1_hit_med": None, "n_months": 0,
                "n_rows": int(len(sub))}
    horizon_lag = 11
    return {"rank_ic": float(np.mean(ics)), "nw_t": float(newey_west_tstat(pd.Series(ics), horizon_lag)),
            "q5_hit_med": float(np.mean(q5s)), "q1_hit_med": float(np.mean(q1s)),
            "n_months": int(n), "n_rows": int(len(sub))}


def ic_by_year(predictions: pd.DataFrame) -> list[dict]:
    """Per-calendar-year monthly IC (model + naive) where annual targets exist."""
    out = []
    if predictions.empty:
        return out
    p = predictions.copy()
    p["date"] = pd.to_datetime(p["date"]).dt.normalize()
    for year in sorted(p["date"].dt.year.unique()):
        g = p[p["date"].dt.year == year]
        rec = {"year": int(year)}
        for tgt in ANNUAL_TARGETS:
            rec[f"model_{tgt}"] = _monthly_ic(g, f"score_{tgt}", f"target_{tgt}")
            rec[f"naive_{tgt}"] = _monthly_ic(g, f"naive_{tgt}", f"target_{tgt}")
        out.append(rec)
    return out


def quarterly_comparison(annual_pred: pd.DataFrame, quarterly_path) -> dict:
    """Annual vs quarterly-stable scores on intersection rows, 2021-23 / 2024-25.

    For rev_4q/pat_4q: annual score and quarterly score are each scored
    against (a) the annual FY-growth target (same target, direct IC-loss
    read) and (b) the quarterly model's own target (context). Rows = both
    targets and both scores finite.
    """
    result = {"path": str(quarterly_path) if quarterly_path else None, "periods": {}}
    if not quarterly_path or not Path(quarterly_path).exists():
        result["note"] = "quarterly predictions file absent"
        return result
    q = pd.read_parquet(quarterly_path)
    a = annual_pred.copy()
    for df in (a, q):
        df["date"] = pd.to_datetime(df["date"]).dt.normalize()
        df["entity_id"] = df["entity_id"].astype(str)
    cols_q = ["date", "entity_id"] + [c for c in q.columns if c.startswith(
        ("score_rev_4q", "score_pat_4q", "target_rev_4q", "target_pat_4q"))]
    m = a.merge(q[cols_q], on=["date", "entity_id"], how="inner", suffixes=("", "_q"))
    periods = {"2021-2023": (pd.Timestamp("2021-01-01"), pd.Timestamp("2024-01-01")),
               "2024-2025": (pd.Timestamp("2024-01-01"), pd.Timestamp("2026-01-01"))}
    for pname, (lo, hi) in periods.items():
        g = m[(m["date"] >= lo) & (m["date"] < hi)]
        rec = {"n_rows_intersection": int(len(g))}
        for tgt in ("rev_4q", "pat_4q"):
            sub = g.dropna(subset=[f"target_{tgt}", f"target_{tgt}_q",
                                   f"score_{tgt}", f"score_{tgt}_q"])
            rec[f"annual_vs_annual_target_{tgt}"] = _monthly_ic(sub, f"score_{tgt}", f"target_{tgt}")
            rec[f"quarterly_vs_annual_target_{tgt}"] = _monthly_ic(sub, f"score_{tgt}_q", f"target_{tgt}")
            rec[f"quarterly_vs_quarterly_target_{tgt}"] = _monthly_ic(sub, f"score_{tgt}_q", f"target_{tgt}_q")
            rec[f"naive_vs_annual_target_{tgt}"] = _monthly_ic(sub, f"naive_{tgt}", f"target_{tgt}")
            rec[f"n_rows_{tgt}"] = int(len(sub))
        result["periods"][pname] = rec
    return result


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _write_atomic(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.stem + ".tmp" + path.suffix)
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def _jsonable(value):
    if isinstance(value, float) and not np.isfinite(value):
        return None
    if isinstance(value, (np.floating, np.integer)):
        return _jsonable(value.item())
    if isinstance(value, pd.Timestamp):
        return str(value)
    return value


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="T-314 annual 4Q/8Q forecaster variant")
    ap.add_argument("--snapshot", default=DEFAULT_SNAPSHOT)
    ap.add_argument("--w4-results", default=DEFAULT_W4_RESULTS)
    ap.add_argument("--w4-shp", default=DEFAULT_W4_SHP)
    ap.add_argument("--ar-store", default=None,
                    help="T-313 extracted_rows store; absent -> AR lines skipped")
    ap.add_argument("--quarterly-predictions", default=DEFAULT_QUARTERLY_PREDICTIONS)
    ap.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--start", default="2016-01-01", help="first prediction date")
    ap.add_argument("--monotone", action="store_true",
                    help="predeclared monotone signs (growth_forecaster.MONOTONE_SIGNS)")
    ap.add_argument("--panel-only", action="store_true", help="build/write panel only, skip fit")
    ap.add_argument("--panel-features", default=None,
                    help="reuse a built panel parquet instead of rebuilding inputs "
                         "(fit/scoring stage only; conflicts/stats read from --out-dir)")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.panel_features:
        panel = pd.read_parquet(args.panel_features)
        panel["date"] = pd.to_datetime(panel["date"]).dt.normalize()
        panel["entity_id"] = panel["entity_id"].astype(str)
        lines = pd.DataFrame(columns=FY_LINE_COLS)
        cpath = out_dir / "fy_conflicts.csv"
        conflicts = pd.read_csv(cpath) if cpath.exists() else pd.DataFrame(columns=[
            "entity_id", "basis", "fy_end", "metric", "kept_value", "kept_source",
            "kept_known_at", "other_value", "other_source", "other_known_at", "rel_diff"])
        stats = {"reused_panel": str(args.panel_features),
                 "fy_lines_by_source": {}, "fy_conflicts": int(len(conflicts))}
    else:
        panel, lines, conflicts, stats = build_panel(
            args.snapshot, args.w4_results, args.w4_shp, args.ar_store)
        _write_atomic(panel, out_dir / "panel_features.parquet")
        conflicts.to_csv(out_dir / "fy_conflicts.csv", index=False)
    cov = coverage_by_year(panel)
    cov.to_csv(out_dir / "coverage_by_year.csv", index=False)
    print(f"panel rows={len(panel)} dates={panel['date'].min()}..{panel['date'].max()} "
          f"entities={panel['entity_id'].nunique()} fy_lines={len(lines)} conflicts={len(conflicts)}")

    report = {"ticket": "T-314", "inputs": {"snapshot": args.snapshot,
                                             "w4_results": args.w4_results,
                                             "w4_shp": args.w4_shp,
                                             "ar_store": args.ar_store},
              "n_panel_rows": int(len(panel)), "fit_cutoff": FIT_CUTOFF,
              "monotone": bool(args.monotone), "fy_stats": stats,
              "coverage_2016_2020": cov[(cov["year"] >= 2016) & (cov["year"] <= 2020)]
              .to_dict("records") if len(cov) else []}
    if args.panel_only:
        (out_dir / "score_report.json").write_text(json.dumps(
            {**report, "note": "panel_only: no fit run"}, indent=2, default=str), encoding="utf-8")
        print(f"panel_only: wrote {out_dir / 'panel_features.parquet'}")
        return 0

    predictions, fit_log = fit_predict_expanding(
        panel, targets=ANNUAL_TARGETS, start_date=args.start,
        workers=args.workers, monotone=args.monotone)
    predictions = predictions.sort_values(["date", "entity_id"]).reset_index(drop=True)
    _write_atomic(predictions, out_dir / "predictions.parquet")
    _write_atomic(fit_log, out_dir / "fit_log.parquet")
    scores = score_predictions(predictions, targets=ANNUAL_TARGETS)
    leak_rows = int((pd.to_datetime(fit_log["max_known_date"]) >= FIT_CUTOFF).sum()) if len(fit_log) else 0
    report.update({
        "n_prediction_rows": int(len(predictions)),
        "fit_log_rows": int(len(fit_log)),
        "fit_log_max_known_date": str(fit_log["max_known_date"].max()) if len(fit_log) else None,
        "leak_rows": leak_rows,
        "scores": [{k: _jsonable(v) for k, v in r.items()} for r in scores.to_dict("records")],
        "ic_by_year": [{k: _jsonable(v) if not isinstance(v, dict) else
                        {kk: _jsonable(vv) for kk, vv in v.items()} for k, v in r.items()}
                       for r in ic_by_year(predictions)],
        "quarterly_comparison": quarterly_comparison(predictions, args.quarterly_predictions),
        "survivorship_note": (
            "2016-2020 FY lines come from W4 quarterly_results (355 survivor-mapped entities) "
            "plus snapshot results_key (known from 2019-01-11); the grid keeps delisted names "
            "with NaN fundamentals. Today's 2016-2020 run is therefore survivor-only wherever "
            "it relies on W4 quarterly data, until the T-313 AR store is supplied via --ar-store."),
    })
    tmp = out_dir / "score_report.tmp.json"
    tmp.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, out_dir / "score_report.json")
    show = scores[scores["period"].isin(["2021-2023", "2024-2025"])].copy()
    if len(show):
        cols = ["period", "target", "n_months", "model_rank_ic", "naive_rank_ic", "delta_ic",
                "model_q5_hit_med", "model_q1_hit_med"]
        print(show[cols].to_string(index=False))
    print(f"predictions: {out_dir / 'predictions.parquet'} rows={len(predictions)}")
    print(f"fit_log leak_rows={leak_rows}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

