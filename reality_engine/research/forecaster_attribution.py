"""T-282: leave-one-source-out (LOO) attribution for the W2 growth forecaster.

Runs the strict PIT expanding-window ensemble from ``growth_forecaster`` for
``FULL`` (every source in ``ALL_SOURCES``) and ``NO_<source>`` for each source,
but refits only every ``refit_step`` month-ends (default quarterly) so all arms
finish in minutes. Every fit uses only rows with ``known_date <= fit_t`` and
``known_date < FIT_CUTOFF`` (2026-01-01); 2026 predictions reuse the last
pre-cutoff scheduled fit. Marginal lift per source is
``FULL metric - NO_<source> metric`` (positive means the source helps).

``--engine xgb-gpu`` (T-307) runs every arm with the XGBoost tree learner
(GPU when usable, else CPU; serial fits) over the same sources, targets and
walk-forward. LOO iterates ``ALL_SOURCES`` dynamically, so every wired source
is ablated, including the W4 groups and ``w7_quantities`` when its columns
are present in the panel.

    python -m reality_engine.research.forecaster_attribution \
        --panel-features D:/RealityEngine/forecaster/panel_features.parquet \
        --out-dir D:/RealityEngine/forecaster --workers 4

    python -m reality_engine.research.forecaster_attribution \
        --panel-features inputs/panel_features_w7.parquet \
        --out-dir outputs/attribution --engine xgb-gpu --workers 1
"""

from __future__ import annotations

import argparse
import json
import os
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from reality_engine.research.blind_guard import assert_train_window
from reality_engine.research.forecaster_targets import TARGET_NAMES
from reality_engine.research.growth_forecaster import (
    ALL_SOURCES,
    ENGINES,
    FIT_CUTOFF,
    _FALLBACK,
    _horizon,
    _known_col,
    _naive_col,
    _run_fits,
    _target_col,
    prepare_feature_matrix,
    score_predictions,
)

_SOURCES = tuple(ALL_SOURCES)
_PERIODS = ("2021-2023", "2024-2025", "2021-2025")
_SIZE_ORDER = {"Large": 0, "Mid": 1, "Small": 2, "Micro": 3}
_DOC_START = "<!-- T-282:LOO_ATTRIBUTION:START -->"
_DOC_END = "<!-- T-282:LOO_ATTRIBUTION:END -->"
_DEFAULT_SECTOR_SIZE_CSV = "D:/RealityEngine/forecaster/source_weights_sector_size.csv"


# --------------------------------------------------------------------------- #
# Scheduled (strided) expanding-window fits
# --------------------------------------------------------------------------- #
def _scheduled_fit_map(predict_dates, all_dates, cutoff, refit_step):
    """Map each predict date to its scheduled fit date.

    Scheduled fits are every ``refit_step``-th pre-cutoff predict date
    starting at the first one (step=3 -> 2021-01, 2021-04, ..., 2025-10 for a
    2021-01 start). Dates at/after the cutoff reuse the last scheduled fit
    (for step=1 that is the last pre-cutoff date, matching
    ``fit_predict_expanding`` exactly).
    """
    step = max(1, int(refit_step))
    pre = [t for t in predict_dates if t < cutoff]
    schedule = pre[::step]
    pre_all = [pd.Timestamp(d) for d in all_dates if pd.Timestamp(d) < cutoff]
    last_pre = pre_all[-1] if pre_all else cutoff - pd.Timedelta(nanoseconds=1)
    if not schedule:
        schedule = [last_pre]
    elif step == 1 and any(t >= cutoff for t in predict_dates) and last_pre not in schedule:
        # Only needed for exact step=1 parity when the last pre-cutoff panel
        # date precedes start_date (not a predict date).
        schedule = sorted(schedule + [last_pre])
    fit_of, predict_map = {}, {}
    for t in predict_dates:
        if t < cutoff:
            cand = [s for s in schedule if s <= t]
            fit_t = cand[-1] if cand else schedule[0]
        else:
            cand = [s for s in schedule if s < cutoff]
            fit_t = cand[-1] if cand else schedule[0]
        fit_of[t] = fit_t
        predict_map.setdefault(fit_t, []).append(t)
    return fit_of, predict_map


def fit_predict_schedule(
    df: pd.DataFrame,
    exclude_sources: set[str] | None = None,
    refit_step: int = 3,
    start_date: str = "2021-01-01",
    fit_cutoff: str = FIT_CUTOFF,
    min_train: int = 200,
    workers: int = 4,
    targets: tuple[str, ...] = TARGET_NAMES,
    engine: str = "default",
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Scheduled expanding-window predictions; same contract as
    ``fit_predict_expanding`` but refitting every ``refit_step`` month-ends.

    Returns ``(predictions, fit_log)``. Asserts every fit's
    ``max_known_date < fit_cutoff`` and ``<= fit_t``.
    """
    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {ENGINES}, got {engine!r}")
    if engine == "xgb-gpu" and int(workers) != 1:
        print("[attribution] engine=xgb-gpu runs serial fits (workers=1)", flush=True)
        workers = 1
    work = df.reset_index(drop=True).copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    work["entity_id"] = work["entity_id"].astype(str)
    cutoff = min(pd.Timestamp(fit_cutoff), pd.Timestamp(FIT_CUTOFF))
    start = pd.Timestamp(start_date)
    X, _names = prepare_feature_matrix(work, exclude_sources=exclude_sources)
    dates = work["date"].to_numpy(dtype="datetime64[ns]")
    uniq_dates, date_codes = np.unique(dates, return_inverse=True)
    date_codes = np.asarray(date_codes).reshape(-1)
    predict_dates = [pd.Timestamp(d) for d in uniq_dates if pd.Timestamp(d) >= start]
    all_dates = [pd.Timestamp(d) for d in uniq_dates]
    fit_of, predict_map = _scheduled_fit_map(predict_dates, all_dates, cutoff, refit_step)
    y_by_target, known_by_target = {}, {}
    for tgt in targets:
        tcol = _target_col(tgt)
        if tcol not in work.columns:
            raise ValueError(f"panel is missing target column {tcol}")
        y_by_target[tgt] = pd.to_numeric(work[tcol], errors="coerce").replace(
            [np.inf, -np.inf], np.nan).to_numpy(dtype=float)
        known_by_target[tgt] = pd.to_datetime(
            work[_known_col(work, tgt)]).to_numpy(dtype="datetime64[ns]")
    ctx = {"X": X.astype(np.float32), "y": y_by_target, "known": known_by_target,
           "dates": dates, "date_codes": date_codes,
           "cutoff": np.datetime64(cutoff, "ns"),
           "engine": str(engine),
           "min_train": int(min_train),
           "predict_map": {np.datetime64(k, "ns"): [np.datetime64(v, "ns") for v in vs]
                           for k, vs in predict_map.items()}}
    tasks = [(np.datetime64(fit_t, "ns"), tgt)
             for fit_t in sorted(predict_map) for tgt in targets]
    results = _run_fits(ctx, tasks, workers)
    by_fit_target = {(pd.Timestamp(r["fit_t"]), r["target"]): r for r in results}

    scores = {tgt: np.full(len(work), np.nan) for tgt in targets}
    preds_out = {tgt: np.full(len(work), np.nan) for tgt in targets}
    log_rows = []
    for t in predict_dates:
        fit_t = fit_of[t]
        idx_t = np.flatnonzero(dates == np.datetime64(t, "ns"))
        resolved: dict[str, tuple[np.ndarray, np.ndarray, bool]] = {}

        def resolve(tgt: str):
            if tgt in resolved:
                return resolved[tgt]
            r = by_fit_target[(fit_t, tgt)]
            got = r["preds"].get(np.datetime64(t, "ns"))
            if got is not None:
                idx, sc = got
                pr = r["median_y"] + sc * r["iqr_y"]
                resolved[tgt] = (sc, pr, False)
                return resolved[tgt]
            fb_h = _FALLBACK.get(_horizon(tgt))
            fb = f"{tgt.rsplit('_', 1)[0]}_{fb_h}" if fb_h else None
            if fb is not None and fb in targets:
                fb_sc, fb_pr, _ = resolve(fb)
                if np.isfinite(fb_sc).any():
                    if np.isfinite(r["median_y"]) and np.isfinite(r["iqr_y"]):
                        pr = r["median_y"] + fb_sc * r["iqr_y"]
                    else:
                        pr = fb_pr
                    resolved[tgt] = (fb_sc, pr, True)
                    return resolved[tgt]
            sc = np.zeros(len(idx_t))
            pr = np.full(len(idx_t), r["median_y"]) if np.isfinite(r["median_y"]) \
                else np.full(len(idx_t), np.nan)
            resolved[tgt] = (sc, pr, True)
            return resolved[tgt]

        for tgt in targets:
            r = by_fit_target[(fit_t, tgt)]
            sc, pr, is_fb = resolve(tgt)
            got = r["preds"].get(np.datetime64(t, "ns"))
            idx = got[0] if got is not None else idx_t
            scores[tgt][idx] = sc
            preds_out[tgt][idx] = pr
            max_known = pd.Timestamp(r["max_known"]) if pd.notna(r["max_known"]) else pd.NaT
            if pd.notna(max_known):
                assert max_known < cutoff, (tgt, t, max_known)
                assert max_known < pd.Timestamp(FIT_CUTOFF), (tgt, t, max_known)
                assert max_known <= fit_t, (tgt, t, max_known, fit_t)
            log_rows.append({
                "date": t, "target": tgt, "fit_date": fit_t,
                "n_train": int(r["n_train"]), "max_known_date": max_known,
                "median_y": r["median_y"], "iqr_y": r["iqr_y"],
                "is_fallback": bool(is_fb),
            })
    keep = ["date", "entity_id"] + [c for c in ("isin", "sector", "size_bucket") if c in work.columns]
    for tgt in targets:
        for c in (_target_col(tgt), _naive_col(tgt)):
            if c in work.columns:
                keep.append(c)
    out = work[keep].copy()
    for tgt in targets:
        out[f"score_{tgt}"] = scores[tgt]
        out[f"pred_{tgt}"] = preds_out[tgt]
        if _naive_col(tgt) not in out.columns:
            out[_naive_col(tgt)] = np.nan
    out = out[out["date"] >= start].sort_values(["date", "entity_id"]).reset_index(drop=True)
    fit_log = pd.DataFrame(log_rows).sort_values(["date", "target"]).reset_index(drop=True)
    return out, fit_log


# --------------------------------------------------------------------------- #
# Overall LOO attribution
# --------------------------------------------------------------------------- #
def compute_loo_attribution(
    df: pd.DataFrame, refit_step: int = 3, workers: int = 4,
    targets: tuple[str, ...] = TARGET_NAMES, min_train: int = 200,
    engine: str = "default", start_date: str = "2021-01-01",
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    """Run FULL + NO_<source> arms for every source in ``ALL_SOURCES``; return (attribution, arm_preds).

    Attribution has one row per (source, period, target) for periods
    2021-2023 / 2024-2025 / 2021-2025 with ``delta_* = FULL - NO_<source>``.
    """
    arm_preds: dict[str, pd.DataFrame] = {}
    arm_scores: dict[str, pd.DataFrame] = {}
    excl: dict[str, set[str] | None] = {"FULL": None}
    for src in _SOURCES:
        excl[f"NO_{src}"] = {src}
    for i, (arm, exclude) in enumerate(excl.items(), start=1):
        preds, _log = fit_predict_schedule(
            df, exclude_sources=exclude, refit_step=refit_step,
            workers=workers, targets=targets, min_train=min_train,
            engine=engine, start_date=start_date)
        arm_preds[arm] = preds
        sc = score_predictions(preds, targets=targets)
        arm_scores[arm] = sc[sc["period"].isin(_PERIODS)].copy() if len(sc) else sc
        print(f"[loo] arm {arm} done ({i}/{len(excl)})", flush=True)
    full = arm_scores["FULL"].set_index(["period", "target"]) if len(arm_scores["FULL"]) \
        else pd.DataFrame()
    rows = []
    for src in _SOURCES:
        arm = f"NO_{src}"
        loo = arm_scores[arm].set_index(["period", "target"]) if len(arm_scores[arm]) \
            else pd.DataFrame()
        for period in _PERIODS:
            for tgt in targets:
                fr = full.loc[(period, tgt)] if (period, tgt) in full.index else None
                lr = loo.loc[(period, tgt)] if (period, tgt) in loo.index else None

                def _get(row, col):
                    return float(row[col]) if row is not None and col in row and pd.notna(row[col]) else np.nan

                def _delta(col):
                    a, b = _get(fr, col), _get(lr, col)
                    return a - b if np.isfinite(a) and np.isfinite(b) else np.nan

                rows.append({
                    "source": src, "arm": arm, "period": period, "target": tgt,
                    "horizon": _horizon(tgt),
                    "full_rank_ic": _get(fr, "model_rank_ic"),
                    "loo_rank_ic": _get(lr, "model_rank_ic"),
                    "delta_ic": _delta("model_rank_ic"),
                    "full_q5_hit_med": _get(fr, "model_q5_hit_med"),
                    "loo_q5_hit_med": _get(lr, "model_q5_hit_med"),
                    "delta_q5_hit": _delta("model_q5_hit_med"),
                    "full_q1_hit_med": _get(fr, "model_q1_hit_med"),
                    "loo_q1_hit_med": _get(lr, "model_q1_hit_med"),
                    "delta_q1_hit": _delta("model_q1_hit_med"),
                    "full_q5_q1_spread": _get(fr, "model_q5_q1_spread"),
                    "loo_q5_q1_spread": _get(lr, "model_q5_q1_spread"),
                    "delta_spread": _delta("model_q5_q1_spread"),
                    "n_months_full": int(fr["n_months"]) if fr is not None and "n_months" in fr else 0,
                    "n_months_loo": int(lr["n_months"]) if lr is not None and "n_months" in lr else 0,
                })
    attribution = pd.DataFrame(rows)
    return attribution, arm_preds


def compute_covered_subset_loo(
    panel_df: pd.DataFrame,
    arm_preds: dict[str, pd.DataFrame],
    col: str = "ins_buy_val_mcap_3m",
    targets: tuple[str, ...] = TARGET_NAMES,
    source: str | None = None,
    period: tuple[str, str] = ("2021-01-01", "2026-01-01"),
) -> pd.DataFrame:
    """FULL vs ``NO_<source>`` Rank IC on ALL / covered / uncovered slices.

    ``source`` defaults to the ``ALL_SOURCES`` group owning ``col`` (for the
    default ``ins_buy_val_mcap_3m`` that is ``insider_buying``). Slices are
    taken on the panel feature at the prediction date itself: ``COV`` rows
    have ``col > 0``, ``UNCOV`` rows have ``col == 0`` (NaN feature values
    count only in ``ALL``), ``ALL`` is every row in ``period``. This helper
    fits nothing and reads no target or future information: it only scores
    already-produced ``FULL`` / ``NO_<source>`` predictions against their
    targets, so it cannot leak. Returns one row per (slice, target) with
    ``delta_ic = full_rank_ic - loo_rank_ic`` (positive means the source
    helps on that slice), ``n_rows`` and the slice ``coverage_rate``.
    """
    if source is None:
        owners = [s for s, cols in ALL_SOURCES.items() if col in cols]
        if len(owners) != 1:
            raise ValueError(
                f"col {col!r} must belong to exactly one source (found {owners}); "
                "pass source= explicitly")
        source = owners[0]
    if col not in panel_df.columns:
        raise ValueError(f"panel_df is missing coverage column {col!r}")
    lo, hi = pd.Timestamp(period[0]), pd.Timestamp(period[1])

    def _prepare(arm_name: str) -> pd.DataFrame:
        frame = _resolve_arm(arm_preds, arm_name).copy()
        frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
        frame["entity_id"] = frame["entity_id"].astype(str)
        keys = panel_df[["date", "entity_id", col]].copy()
        keys["date"] = pd.to_datetime(keys["date"]).dt.normalize()
        keys["entity_id"] = keys["entity_id"].astype(str)
        frame = frame.merge(keys, on=["date", "entity_id"], how="left")
        frame = frame[(frame["date"] >= lo) & (frame["date"] < hi)].copy()
        return frame

    full = _prepare("FULL")
    loo = _prepare(f"NO_{source}")
    vals = pd.to_numeric(full[col], errors="coerce").replace([np.inf, -np.inf], np.nan)
    finite = vals.notna()
    coverage = {
        "ALL": 1.0,
        "COV": float((vals[finite] > 0).mean()) if finite.any() else np.nan,
        "UNCOV": float((vals[finite] == 0).mean()) if finite.any() else np.nan,
    }
    masks = {
        "ALL": pd.Series(True, index=full.index),
        "COV": (vals > 0).fillna(False),
        "UNCOV": (vals == 0).fillna(False),
    }
    rows = []
    for slice_name in ("ALL", "COV", "UNCOV"):
        fsub = full.loc[masks[slice_name]]
        lsub = loo.copy()
        lvals = pd.to_numeric(loo[col], errors="coerce").replace([np.inf, -np.inf], np.nan)
        if slice_name == "COV":
            lsub = loo.loc[(lvals > 0).fillna(False)]
        elif slice_name == "UNCOV":
            lsub = loo.loc[(lvals == 0).fillna(False)]
        for tgt in targets:
            tcol, scol = f"target_{tgt}", f"score_{tgt}"
            if scol not in fsub.columns or scol not in lsub.columns or tcol not in fsub.columns:
                continue

            def _ic(frame: pd.DataFrame) -> float:
                s = pd.to_numeric(frame[scol], errors="coerce").replace(
                    [np.inf, -np.inf], np.nan)
                y = pd.to_numeric(frame[tcol], errors="coerce").replace(
                    [np.inf, -np.inf], np.nan)
                return _cell_ic(frame.loc[s.notna() & y.notna(),
                                          ["date", scol, tcol]], scol, tcol)

            ic_full, ic_loo = _ic(fsub), _ic(lsub)
            rows.append({
                "slice": slice_name, "source": source, "col": col, "target": tgt,
                "horizon": _horizon(tgt),
                "full_rank_ic": ic_full, "loo_rank_ic": ic_loo,
                "delta_ic": ic_full - ic_loo
                if np.isfinite(ic_full) and np.isfinite(ic_loo) else np.nan,
                "n_rows": int(len(fsub)), "n_months": int(fsub["date"].nunique()) if len(fsub) else 0,
                "coverage_rate": coverage[slice_name],
            })
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# Sector / size weights from marginal Rank-IC lift within cells
# --------------------------------------------------------------------------- #
def _cell_ic(frame: pd.DataFrame, score_col: str, target_col: str) -> float:
    """Mean monthly Spearman IC (>=8 rows/month); pooled within-month centered
    rank correlation when fewer than 3 such months (sparse cell).

    Within-month ranks are computed once per call (vectorized groupby rank),
    then monthly ICs are plain numpy correlations of those ranks.
    """
    if frame.empty or score_col not in frame or target_col not in frame:
        return float("nan")
    s = pd.to_numeric(frame[score_col], errors="coerce").replace([np.inf, -np.inf], np.nan).to_numpy(dtype=float)
    y = pd.to_numeric(frame[target_col], errors="coerce").replace([np.inf, -np.inf], np.nan).to_numpy(dtype=float)
    ok = np.isfinite(s) & np.isfinite(y)
    if int(ok.sum()) < 8:
        return float("nan")
    s, y = s[ok], y[ok]
    dates = pd.to_datetime(frame["date"]).to_numpy(dtype="datetime64[ns]")[ok]
    _uniq, codes = np.unique(dates, return_inverse=True)
    codes = np.asarray(codes).reshape(-1)
    tmp = pd.DataFrame({"c": codes, "s": s, "y": y})
    rs = tmp.groupby("c", sort=True)["s"].rank(method="average").to_numpy(dtype=float)
    ry = tmp.groupby("c", sort=True)["y"].rank(method="average").to_numpy(dtype=float)
    monthly = []
    for code in np.unique(codes):
        idx = np.flatnonzero(codes == code)
        if len(idx) >= 8 and np.std(rs[idx]) > 0 and np.std(ry[idx]) > 0:
            r = float(np.corrcoef(rs[idx], ry[idx])[0, 1])
            if np.isfinite(r):
                monthly.append(r)
    if len(monthly) >= 3:
        return float(np.mean(monthly))
    # Pooled within-month centered ranks (sparse fallback).
    counts = np.bincount(codes).astype(float)
    mean_s = np.bincount(codes, weights=rs) / counts
    mean_y = np.bincount(codes, weights=ry) / counts
    cs, cy = rs - mean_s[codes], ry - mean_y[codes]
    if np.std(cs) > 0 and np.std(cy) > 0:
        r = float(np.corrcoef(cs, cy)[0, 1])
        if np.isfinite(r):
            return r
    return float(np.mean(monthly)) if monthly else float("nan")


def _resolve_arm(arm_preds: dict[str, pd.DataFrame], wanted: str) -> pd.DataFrame:
    if wanted in arm_preds:
        return arm_preds[wanted]
    for k, v in arm_preds.items():
        if str(k).upper() == wanted.upper():
            return v
    if wanted.startswith("NO_"):
        src = wanted[3:]
        if src in arm_preds:
            return arm_preds[src]
    raise KeyError(f"arm_preds is missing {wanted!r} (has {list(arm_preds)})")


def _merged_arm_frame(arm_preds, targets):
    full = _resolve_arm(arm_preds, "FULL").copy()
    full["date"] = pd.to_datetime(full["date"]).dt.normalize()
    full["entity_id"] = full["entity_id"].astype(str)
    keep = ["date", "entity_id"] + [c for c in ("sector", "size_bucket", "isin") if c in full.columns]
    for tgt in targets:
        keep.append(f"target_{tgt}")
        keep.append(f"score_{tgt}")
    keep = [c for c in dict.fromkeys(keep) if c in full.columns]
    merged = full[keep].rename(columns={f"score_{t}": f"full_score_{t}" for t in targets})
    for src in _SOURCES:
        loo = _resolve_arm(arm_preds, f"NO_{src}").copy()
        loo["date"] = pd.to_datetime(loo["date"]).dt.normalize()
        loo["entity_id"] = loo["entity_id"].astype(str)
        cols = {f"score_{t}": f"loo_score_{src}__{t}" for t in targets if f"score_{t}" in loo.columns}
        sub = loo[["date", "entity_id"] + list(cols)].rename(columns=cols)
        merged = merged.merge(sub, on=["date", "entity_id"], how="left")
        # Backfill labels from the LOO arm when FULL lacked them.
        for c in ("sector", "size_bucket"):
            if c in loo.columns and c in merged.columns:
                mp = dict(zip(zip(loo["date"], loo["entity_id"]), loo[c]))
                fill = pd.Series(
                    [mp.get(k, np.nan) for k in zip(merged["date"], merged["entity_id"])],
                    index=merged.index)
                merged[c] = merged[c].fillna(fill)
    return merged


def _weights_from_lifts(lifts: np.ndarray) -> np.ndarray:
    vals = np.asarray(lifts, dtype=float)
    clipped = np.where(np.isfinite(vals), np.maximum(vals, 0.0), 0.0)
    total = float(clipped.sum())
    if not np.isfinite(total) or total <= 0:
        return np.full(len(vals), 1.0 / max(len(vals), 1))
    return clipped / total


def _weights_frame(merged, group_cols, targets, min_cell_rows, apply_min):
    if not group_cols or any(c not in merged.columns for c in group_cols):
        cols = group_cols + ["source", "n_rows", "lift_ic_rev_4q", "lift_ic_pat_4q",
                             "lift_ic_mean6", "weight", "weight_rev_4q", "weight_pat_4q"]
        return pd.DataFrame(columns=cols)
    rows = []
    grouped = merged.groupby(group_cols, dropna=False, sort=True)
    for key, cell in grouped:
        key_t = key if isinstance(key, tuple) else (key,)
        n_rows = int(len(cell))
        if apply_min and n_rows < int(min_cell_rows):
            continue
        # FULL IC per target once per cell (each arm scored on its own valid rows).
        full_ics = {}
        for tgt in targets:
            tcol, fcol = f"target_{tgt}", f"full_score_{tgt}"
            if fcol not in cell.columns:
                full_ics[tgt] = np.nan
                continue
            subf = cell[["date", tcol, fcol]].copy()
            for c in (tcol, fcol):
                subf[c] = pd.to_numeric(subf[c], errors="coerce").replace([np.inf, -np.inf], np.nan)
            full_ics[tgt] = _cell_ic(subf.dropna(subset=[tcol, fcol]), fcol, tcol)
        for src in _SOURCES:
            lifts = {}
            for tgt in targets:
                tcol, fcol = f"target_{tgt}", f"full_score_{tgt}"
                lcol = f"loo_score_{src}__{tgt}"
                if lcol not in cell.columns:
                    lifts[tgt] = np.nan
                    continue
                sub = cell[["date", tcol, lcol]].copy()
                for c in (tcol, lcol):
                    sub[c] = pd.to_numeric(sub[c], errors="coerce").replace([np.inf, -np.inf], np.nan)
                sub = sub.dropna(subset=[tcol, lcol])
                if sub.empty:
                    lifts[tgt] = np.nan
                    continue
                ic_l = _cell_ic(sub, lcol, tcol)
                ic_f = full_ics.get(tgt, np.nan)
                lifts[tgt] = ic_f - ic_l if np.isfinite(ic_f) and np.isfinite(ic_l) else np.nan
            arr = np.array([lifts.get(t, np.nan) for t in targets], dtype=float)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                mean6 = float(np.nanmean(arr)) if np.isfinite(arr).any() else np.nan
            row = {c: v for c, v in zip(group_cols, key_t)}
            row.update({
                "source": src, "n_rows": n_rows,
                "lift_ic_rev_4q": float(lifts.get("rev_4q", np.nan)),
                "lift_ic_pat_4q": float(lifts.get("pat_4q", np.nan)),
                "lift_ic_mean6": mean6,
                "weight_rev_4q": np.nan, "weight_pat_4q": np.nan, "weight": np.nan,
            })
            for tgt in targets:
                row[f"lift_ic_{tgt}"] = float(lifts.get(tgt, np.nan))
            rows.append(row)
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    for lift_col, wcol in (("lift_ic_mean6", "weight"), ("lift_ic_rev_4q", "weight_rev_4q"),
                           ("lift_ic_pat_4q", "weight_pat_4q")):
        w = np.full(len(out), np.nan)
        for _key, sub_out in out.groupby(group_cols, dropna=False):
            pos = out.index.get_indexer(sub_out.index)
            w[pos] = _weights_from_lifts(out[lift_col].to_numpy(dtype=float)[pos])
        out[wcol] = w
    return out.sort_values(group_cols + ["source"]).reset_index(drop=True)


def compute_sector_size_weights(
    arm_preds: dict[str, pd.DataFrame],
    targets: tuple[str, ...] = TARGET_NAMES,
    period: tuple[str, str] = ("2021-01-01", "2026-01-01"),
    min_cell_rows: int = 120,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Marginal Rank-IC lift weights per size / sector / sector×size cell.

    Returns ``(by_size, by_sector, by_sector_size)``. Each frame has one row
    per (cell, source) with per-target lifts, ``lift_ic_rev_4q`` /
    ``lift_ic_pat_4q`` / ``lift_ic_mean6`` (mean over all 6 targets) and
    positive-clipped weights summing to 1.0 per cell (``weight`` from
    ``lift_ic_mean6``; equal ``1 / len(ALL_SOURCES)`` when all lifts <= 0).
    Sector and sector×size cells require >= ``min_cell_rows`` rows in ``period``.
    """
    merged = _merged_arm_frame(arm_preds, targets)
    lo, hi = pd.Timestamp(period[0]), pd.Timestamp(period[1])
    merged = merged[(merged["date"] >= lo) & (merged["date"] < hi)].copy()
    by_size = _weights_frame(merged, ["size_bucket"], targets, min_cell_rows, apply_min=False)
    by_sector = _weights_frame(merged, ["sector"], targets, min_cell_rows, apply_min=True)
    by_sector_size = _weights_frame(merged, ["sector", "size_bucket"], targets,
                                    min_cell_rows, apply_min=True)
    return by_size, by_sector, by_sector_size


# --------------------------------------------------------------------------- #
# Markdown doc update
# --------------------------------------------------------------------------- #
def _fmt_signed(v, nd=3):
    return f"{v:+.{nd}f}" if v is not None and pd.notna(v) and np.isfinite(v) else "—"


def _fmt_pp(v):
    return f"{100 * v:+.1f}pp" if v is not None and pd.notna(v) and np.isfinite(v) else "—"


def _fmt_pct(v):
    return f"{100 * v:.1f}" if v is not None and pd.notna(v) and np.isfinite(v) else "—"


def _pivot_weights(weights: pd.DataFrame, index_cols, row_order=None, top_n=None):
    if weights is None or weights.empty or "weight" not in weights.columns:
        return pd.DataFrame()
    piv = weights.pivot_table(index=index_cols, columns="source", values="weight", aggfunc="first")
    piv = piv.reindex(columns=[s for s in _SOURCES if s in piv.columns])
    if row_order is not None and len(index_cols) == 1:
        piv = piv.reindex([r for r in row_order if r in piv.index]
                          + [r for r in piv.index if r not in row_order])
    if top_n is not None and "n_rows" in weights.columns:
        counts = weights.groupby(index_cols, dropna=False)["n_rows"].max().sort_values(ascending=False)
        piv = piv.reindex(counts.head(top_n).index)
    return piv


def _md_table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "---|" * len(headers)]
    for r in rows:
        lines.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(lines)


def render_attribution_markdown(attribution, by_size, by_sector, by_sector_size,
                                sector_size_csv: str = _DEFAULT_SECTOR_SIZE_CSV,
                                top_sector_size: int = 25) -> str:
    """Markdown section (without markers) with the 4 attribution tables."""
    lines = ["## LOO Source Attribution & Sector × Size Weights (`T-282`)",
             "",
             f"Leave-one-source-out over all {len(_SOURCES)} sources (quarterly refit, "
             "`known_date < 2026-01-01`). Positive Δ means removing the source hurt "
             "the forecast, i.e. the source helps. Weights are positive-clipped "
             "normalized marginal Rank-IC lifts (mean over the 6 targets), summing to 100% per cell.",
             ""]
    # 1. Overall
    lines += ["### Overall LOO Attribution (mean Δ across rev/pat 2Q/4Q/8Q)", ""]
    if attribution is not None and not attribution.empty:
        g = attribution.groupby(["source", "period"], as_index=False).agg(
            delta_ic=("delta_ic", "mean"), delta_q5=("delta_q5_hit", "mean"),
            delta_q1=("delta_q1_hit", "mean"), delta_spread=("delta_spread", "mean"))
        piv = g.pivot(index="source", columns="period", values="delta_ic")
        q5 = g[g["period"] == "2021-2025"].set_index("source")["delta_q5"]
        q1 = g[g["period"] == "2021-2025"].set_index("source")["delta_q1"]
        sp = g[g["period"] == "2021-2025"].set_index("source")["delta_spread"]
        order = piv["2021-2025"].sort_values(ascending=False).index.tolist() \
            if "2021-2025" in piv.columns else list(piv.index)
        rows = []
        for src in order:
            rows.append([src,
                         _fmt_signed(piv.loc[src, "2021-2023"]) if "2021-2023" in piv.columns else "—",
                         _fmt_signed(piv.loc[src, "2024-2025"]) if "2024-2025" in piv.columns else "—",
                         _fmt_signed(piv.loc[src, "2021-2025"]) if "2021-2025" in piv.columns else "—",
                         _fmt_pp(q5.get(src, np.nan)), _fmt_pp(q1.get(src, np.nan)),
                         _fmt_signed(sp.get(src, np.nan))])
        lines.append(_md_table(
            ["Source", "ΔIC 2021–2023", "ΔIC 2024–2025", "ΔIC 2021–2025",
             "ΔQ5 hit 2021–2025", "ΔQ1 hit 2021–2025", "ΔSpread 2021–2025"], rows))
    else:
        lines.append("No attribution rows.")
    lines.append("")
    # 2. By size
    lines += ["### Source Weights by Size Bucket (%)", ""]
    piv = _pivot_weights(by_size, ["size_bucket"],
                         row_order=["Large", "Mid", "Small", "Micro"])
    if not piv.empty:
        rows = [[str(idx)] + [_fmt_pct(piv.loc[idx, c]) if c in piv.columns else "—"
                              for c in piv.columns] for idx in piv.index]
        lines.append(_md_table(["Size"] + list(piv.columns), rows))
    else:
        lines.append("No size-bucket weights.")
    lines.append("")
    # 3. By sector
    lines += ["### Source Weights by Sector (%)", ""]
    piv = _pivot_weights(by_sector, ["sector"])
    if not piv.empty:
        if by_sector is not None and "n_rows" in by_sector.columns:
            counts = by_sector.groupby("sector")["n_rows"].max().sort_values(ascending=False)
            piv = piv.reindex([i for i in counts.index if i in piv.index])
        rows = [[str(idx)] + [_fmt_pct(piv.loc[idx, c]) if c in piv.columns else "—"
                              for c in piv.columns] for idx in piv.index]
        lines.append(_md_table(["Sector"] + list(piv.columns), rows))
    else:
        lines.append("No sector weights.")
    lines.append("")
    # 4. By sector x size (top cells in doc, full table in CSV)
    lines += ["### Source Weights by Sector × Size (%)", "",
              f"Top {top_sector_size} populated cells shown; full table in "
              f"`{sector_size_csv}`.", ""]
    piv = _pivot_weights(by_sector_size, ["sector", "size_bucket"], top_n=top_sector_size)
    if not piv.empty:
        rows = []
        for idx in piv.index:
            label = " — ".join(str(x) for x in idx) if isinstance(idx, tuple) else str(idx)
            rows.append([label] + [_fmt_pct(piv.loc[idx, c]) if c in piv.columns else "—"
                                   for c in piv.columns])
        lines.append(_md_table(["Sector — Size"] + list(piv.columns), rows))
    else:
        lines.append("No sector × size weights.")
    lines.append("")
    return "\n".join(lines)


def format_attribution_markdown(*args, **kwargs) -> str:
    return render_attribution_markdown(*args, **kwargs)


def update_growth_forecaster_doc(doc_path, attribution, by_size, by_sector, by_sector_size,
                                 sector_size_csv: str = _DEFAULT_SECTOR_SIZE_CSV,
                                 top_sector_size: int = 25) -> Path:
    """Insert/replace the marked T-282 section; never clobbers earlier sections."""
    path = Path(doc_path)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    section = f"{_DOC_START}\n{render_attribution_markdown(attribution, by_size, by_sector, by_sector_size, sector_size_csv=sector_size_csv, top_sector_size=top_sector_size)}\n{_DOC_END}\n"
    if _DOC_START in text and _DOC_END in text:
        before = text.split(_DOC_START, 1)[0]
        after = text.split(_DOC_END, 1)[1]
        new = before + section + after.lstrip("\n")
    else:
        # Drop the stale "will be appended" placeholder line, if present.
        kept = [ln for ln in text.splitlines()
                if "will be appended upon merge" not in ln]
        base = "\n".join(kept).rstrip() + "\n\n"
        new = base + section
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.md")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, path)
    return path


append_attribution_tables = update_growth_forecaster_doc
update_doc = update_growth_forecaster_doc


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _jsonable(value):
    if isinstance(value, float) and not np.isfinite(value):
        return None
    if isinstance(value, (np.floating, np.integer)):
        return _jsonable(value.item())
    if isinstance(value, (pd.Timestamp,)):
        return str(value)
    return value


def _write_csv_atomic(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.csv")
    frame.to_csv(tmp, index=False)
    os.replace(tmp, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="LOO source attribution (T-282)")
    ap.add_argument("--panel-features", default="D:/RealityEngine/forecaster/panel_features.parquet")
    ap.add_argument("--out-dir", default="D:/RealityEngine/forecaster")
    ap.add_argument("--doc", default="docs/research/GROWTH_FORECASTER.md")
    ap.add_argument("--refit-step", type=int, default=3)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--engine", choices=ENGINES, default="default",
                    help="default = HGB ensemble (unchanged); xgb-gpu = XGBoost "
                         "CUDA when usable else CPU, serial fits")
    ap.add_argument("--start", default="2021-01-01",
                    help="first prediction date (panel must reach back to it)")
    args = ap.parse_args(argv)
    # T-322 blind guard (Colab stage-b entrypoint): 2016-2025 only.
    assert_train_window([args.start])
    df = pd.read_parquet(args.panel_features)
    attribution, arm_preds = compute_loo_attribution(
        df, refit_step=args.refit_step, workers=args.workers,
        engine=args.engine, start_date=args.start)
    by_size, by_sector, by_sector_size = compute_sector_size_weights(arm_preds)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv_atomic(attribution, out_dir / "attribution_loo.csv")
    _write_csv_atomic(by_sector, out_dir / "source_weights_sector.csv")
    _write_csv_atomic(by_size, out_dir / "source_weights_size.csv")
    _write_csv_atomic(by_sector_size, out_dir / "source_weights_sector_size.csv")
    overall = attribution.groupby(["source", "period"], as_index=False)["delta_ic"].mean() \
        if not attribution.empty else pd.DataFrame()
    summary = {
        "ticket": "T-282/T-307",
        "engine": args.engine,
        "start": args.start,
        "fit_cutoff": FIT_CUTOFF,
        "refit_step": int(args.refit_step),
        "workers": int(args.workers),
        "sources": list(_SOURCES),
        "targets": list(TARGET_NAMES),
        "periods": list(_PERIODS),
        "panel_rows": int(len(df)),
        "mean_delta_ic_by_source_period": [
            {k: _jsonable(v) for k, v in r.items()} for r in overall.to_dict("records")],
        "files": ["attribution_loo.csv", "source_weights_sector.csv",
                  "source_weights_size.csv", "source_weights_sector_size.csv"],
    }
    tmp_json = out_dir / "attribution_summary.tmp.json"
    tmp_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    os.replace(tmp_json, out_dir / "attribution_summary.json")
    update_growth_forecaster_doc(
        args.doc, attribution, by_size, by_sector, by_sector_size,
        sector_size_csv=str(out_dir / "source_weights_sector_size.csv"))
    if not attribution.empty:
        show = attribution.groupby(["source", "period"], as_index=False).agg(
            mean_delta_ic=("delta_ic", "mean"), mean_delta_q5=("delta_q5_hit", "mean"),
            mean_delta_q1=("delta_q1_hit", "mean"))
        print(show.sort_values(["period", "mean_delta_ic"], ascending=[True, False]).to_string(index=False))
    print(f"attribution: {out_dir / 'attribution_loo.csv'} rows={len(attribution)}")
    print(f"sector_size_weights: {out_dir / 'source_weights_sector_size.csv'} rows={len(by_sector_size)}")
    print(f"doc updated: {args.doc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
