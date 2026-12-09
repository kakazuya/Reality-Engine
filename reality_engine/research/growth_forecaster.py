"""T-281: W2 expanding-window 2Q/4Q/8Q revenue & PAT growth forecaster.

For every month-end ``t`` the model is fitted only on panel rows whose growth
target was public by ``t`` (``known_date_* <= t``) and never on rows known in
2026 or later (hard invariant: ``known_date < 2026-01-01`` for every fit, so
all 2026 month-ends reuse the single fit made at the last pre-2026 date).
Features are cross-sectionally percentile-ranked within each date, so no
date ever sees another date's values. The fit target is the within-training-
date percentile rank of winsorized growth; the ensemble is
0.7 * tree regressor + 0.3 * Ridge.

Engines (T-307, W8 Colab): ``default`` is the original
HistGradientBoostingRegressor ensemble and is unchanged. ``xgb-gpu`` swaps
only the tree learner for XGBoost histogram trees (``device="cuda"`` when a
GPU is usable, else CPU; falls back to HistGradientBoosting when XGBoost is
unavailable or its fit fails) and forces serial fits, because one GPU cannot
be shared usefully across the small per-date fits. Features, targets,
walk-forward and the hard ``FIT_CUTOFF`` are identical for both engines.

    python -m reality_engine.research.growth_forecaster \
        --panel-features D:/RealityEngine/forecaster/panel_features.parquet \
        --out-dir D:/RealityEngine/forecaster --workers 4

    python -m reality_engine.research.growth_forecaster \
        --panel-features inputs/panel_features.parquet \
        --out-dir outputs/forecaster_gpu --engine xgb-gpu \
        --start 2021-01-01 --workers 1
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

from reality_engine.research.factor_weights import newey_west_tstat, spearman_ic
from reality_engine.research.forecaster_sources import SOURCE_GROUPS
from reality_engine.research.forecaster_targets import RESULTS_FEATURES, TARGET_NAMES

ALL_SOURCES: dict[str, tuple[str, ...]] = {
    **SOURCE_GROUPS,
    "results_history_surprises": RESULTS_FEATURES,
}
HORIZON_LAGS = {"2q": 5, "4q": 11, "8q": 23}
FIT_CUTOFF = "2026-01-01"
PERIODS = {
    "2021-2023": ("2021-01-01", "2024-01-01"),
    "2024-2025": ("2024-01-01", "2026-01-01"),
    "2021-2025": ("2021-01-01", "2026-01-01"),
    "2026": ("2026-01-01", None),
}
_SIZE_ORDER = {"Micro": 0.0, "Small": 1.0, "Mid": 2.0, "Large": 3.0}
_FALLBACK = {"8q": "4q", "4q": "2q"}
_HGB_PARAMS = dict(max_depth=4, max_leaf_nodes=15, min_samples_leaf=80,
                   l2_regularization=10.0, learning_rate=0.05, max_iter=100,
                   random_state=42)
ENGINES = ("default", "xgb-gpu")
_XGB_PARAMS = dict(n_estimators=100, max_depth=4, learning_rate=0.05,
                   reg_lambda=10.0, min_child_weight=80.0, subsample=0.9,
                   colsample_bytree=1.0, tree_method="hist", random_state=42,
                   n_jobs=1)
_XGB_STATE: dict = {"device": None, "cuda_failed": False}


def _horizon(target: str) -> str:
    return target.rsplit("_", 1)[-1]


def _target_col(target: str) -> str:
    return f"target_{target}"


def _naive_col(target: str) -> str:
    return f"naive_{target}"


def _known_col(df: pd.DataFrame, target: str) -> str:
    h = _horizon(target)
    for c in (f"known_date_{h}", f"known_{h}", f"fwd_known_{h}"):
        if c in df.columns:
            return c
    raise ValueError(f"panel is missing a known-date column for {target} (tried {h})")


def _xgb_device() -> str:
    """Best-effort XGBoost device: "cuda" when a GPU looks usable, else "cpu".

    Cached per process. A later CUDA fit failure flips the cache to CPU
    (see ``_fit_tree``), so a machine with a GPU but no CUDA XGBoost build
    still runs, just on CPU.
    """
    if _XGB_STATE["device"] is not None:
        return _XGB_STATE["device"]
    device = "cpu"
    if not _XGB_STATE["cuda_failed"]:
        try:
            import torch

            if torch.cuda.is_available():
                device = "cuda"
        except Exception:
            pass
        if device == "cpu" and shutil.which("nvidia-smi"):
            device = "cuda"
    _XGB_STATE["device"] = device
    return device


def _fit_tree(engine: str, X_train: np.ndarray, y_rank: np.ndarray):
    """Fit the tree learner for ``engine``; XGB failures degrade gracefully.

    ``xgb-gpu``: XGBoost on CUDA when usable, then CPU, then (if XGBoost is
    missing or both fits fail) the default HistGradientBoosting model.
    ``default``: HistGradientBoosting exactly as before.
    """
    if engine == "xgb-gpu":
        try:
            from xgboost import XGBRegressor
        except Exception:
            pass
        else:
            for device in ("cuda", "cpu"):
                if device == "cuda" and (_XGB_STATE["cuda_failed"]
                                         or _xgb_device() != "cuda"):
                    continue
                try:
                    model = XGBRegressor(device=device, **_XGB_PARAMS)
                    model.fit(X_train, y_rank)
                    return model
                except Exception:
                    if device == "cuda":
                        _XGB_STATE["cuda_failed"] = True
                        _XGB_STATE["device"] = "cpu"
                    continue
    return HistGradientBoostingRegressor(**_HGB_PARAMS).fit(X_train, y_rank)


def _centered_ranks(values: np.ndarray) -> np.ndarray:
    """Percentile ranks in [-0.5, +0.5] for one cross-section; NaN stays NaN."""
    v = pd.Series(values, dtype=float)
    finite = np.isfinite(values)
    out = np.full(len(values), np.nan)
    n = int(finite.sum())
    if n == 0:
        return out
    if n == 1:
        out[finite] = 0.0
        return out
    ranks = v.rank(method="average").to_numpy(dtype=float)
    out[finite] = (ranks[finite] - 1.0) / (n - 1.0) - 0.5
    return out


def prepare_feature_matrix(
    df: pd.DataFrame, exclude_sources: set[str] | None = None
) -> tuple[np.ndarray, list[str]]:
    """Cross-sectional percentile ranks per date for all (non-excluded) sources.

    Ranking is done independently inside each ``date`` block, so a date's
    transformed values never depend on any other date. ``sector_code`` and
    ``size_code`` are appended as ordinal context scaled to about
    [-0.5, +0.5] (NaN when the label is missing).
    """
    exclude = set(exclude_sources or ())
    feature_cols = [
        c for src, cols in ALL_SOURCES.items() if src not in exclude
        for c in cols if c in df.columns
    ]
    names = list(feature_cols)
    n = len(df)
    X = np.full((n, len(feature_cols)), np.nan)
    if feature_cols and n:
        raw = np.empty((n, len(feature_cols)))
        for j, c in enumerate(feature_cols):
            raw[:, j] = pd.to_numeric(df[c], errors="coerce").replace(
                [np.inf, -np.inf], np.nan).to_numpy(dtype=float)
        dates = pd.to_datetime(df["date"]).to_numpy(dtype="datetime64[ns]")
        _, codes = np.unique(dates, return_inverse=True)
        codes = np.asarray(codes).reshape(-1)
        for code in np.unique(codes):
            idx = np.flatnonzero(codes == code)
            block = raw[idx]
            for j in range(block.shape[1]):
                X[idx, j] = _centered_ranks(block[:, j])
    extras: list[np.ndarray] = []
    if "sector" in df.columns:
        labels = df["sector"].astype("string")
        uniq = sorted({str(v) for v in labels.dropna().unique()})
        code_map = {v: i for i, v in enumerate(uniq)}
        denom = max(1, len(uniq) - 1)
        vals = labels.map(code_map).to_numpy(dtype=float) if n else np.empty(0)
        extras.append(np.where(np.isfinite(vals), vals / denom - 0.5, np.nan))
        names.append("sector_code")
    if "size_bucket" in df.columns:
        vals = df["size_bucket"].astype("string").map(_SIZE_ORDER).to_numpy(dtype=float) \
            if n else np.empty(0)
        extras.append(np.where(np.isfinite(vals), vals / 3.0 - 0.5, np.nan))
        names.append("size_code")
    if extras:
        X = np.hstack([X, np.column_stack(extras)]) if len(feature_cols) else \
            np.column_stack(extras)
    return X, names


# --------------------------------------------------------------------------- #
# One (fit-date, target) fit, optionally in a worker process
# --------------------------------------------------------------------------- #
_EST: dict = {}
_BLAS_THREAD_VARS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")


def _init_est_worker(ctx: dict) -> None:
    for var in _BLAS_THREAD_VARS:
        os.environ[var] = "1"
    try:
        from threadpoolctl import threadpool_limits

        threadpool_limits(limits=1)
    except ImportError:  # pragma: no cover - sklearn depends on threadpoolctl
        pass
    _EST.clear()
    _EST.update(ctx)


def _fit_one(ctx: dict, fit_t, target: str) -> dict:
    X = ctx["X"]
    y = ctx["y"][target]
    known = ctx["known"][target]
    cutoff = ctx["cutoff"]
    train = (known <= fit_t) & (known < cutoff) & np.isfinite(y)
    n = int(train.sum())
    result = {"fit_t": fit_t, "target": target, "n_train": n,
              "max_known": known[train].max() if n else pd.NaT,
              "median_y": np.nan, "iqr_y": np.nan, "preds": {}}
    if n == 0:
        return result
    y_train = y[train].astype(float)
    lo, hi = np.quantile(y_train, [0.02, 0.98])
    y_wins = np.clip(y_train, lo, hi)
    result["median_y"] = float(np.median(y_wins))
    q25, q75 = np.quantile(y_wins, [0.25, 0.75])
    result["iqr_y"] = float(q75 - q25)
    if n < ctx["min_train"]:
        return result
    # Fit target: within-training-date percentile rank of winsorized growth.
    y_rank = np.full(n, np.nan)
    codes = ctx["date_codes"][train]
    for code in np.unique(codes):
        local = np.flatnonzero(codes == code)
        y_rank[local] = _centered_ranks(y_wins[local])
    X_train = X[train]
    # HGB binning needs >=2 distinct finite values per column (constant columns crash it).
    finite = np.isfinite(X_train)
    with np.errstate(invalid="ignore"):
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN columns
            col_min = np.nanmin(np.where(finite, X_train, np.nan), axis=0)
            col_max = np.nanmax(np.where(finite, X_train, np.nan), axis=0)
    valid = finite.any(axis=0) & (col_max > col_min)
    if not valid.any():
        return result
    Xtr = X_train[:, valid]
    tree = _fit_tree(str(ctx.get("engine", "default")), Xtr, y_rank)
    ridge = Ridge(alpha=200.0).fit(np.nan_to_num(Xtr), y_rank)
    dates = ctx["dates"]
    for predict_t in ctx["predict_map"][fit_t]:
        idx = np.flatnonzero(dates == predict_t)
        if not len(idx):
            continue
        Xp = X[idx][:, valid]
        scores = 0.7 * tree.predict(Xp) + 0.3 * ridge.predict(np.nan_to_num(Xp))
        result["preds"][predict_t] = (idx, scores)
    return result


def _fit_task(task: tuple):
    return _fit_one(_EST, *task)


def _run_fits(ctx: dict, tasks: list[tuple], workers: int) -> list:
    if workers <= 1 or len(tasks) < 2:
        # One BLAS/OpenMP thread per fit: matches the worker setting and avoids
        # thread thrash on the many small expanding-window fits.
        try:
            from threadpoolctl import threadpool_limits

            with threadpool_limits(limits=1):
                return [_fit_one(ctx, *task) for task in tasks]
        except ImportError:  # pragma: no cover
            return [_fit_one(ctx, *task) for task in tasks]
    from concurrent.futures import ProcessPoolExecutor

    saved = {var: os.environ.get(var) for var in _BLAS_THREAD_VARS}
    for var in _BLAS_THREAD_VARS:
        os.environ[var] = "1"
    _EST.clear()
    _EST.update(ctx)
    try:
        with ProcessPoolExecutor(max_workers=workers, initializer=_init_est_worker,
                                 initargs=(ctx,)) as pool:
            return list(pool.map(_fit_task, tasks,
                                 chunksize=max(1, len(tasks) // (workers * 8))))
    finally:
        for var, value in saved.items():
            if value is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = value


def fit_predict_expanding(
    df: pd.DataFrame,
    targets: tuple[str, ...] = TARGET_NAMES,
    exclude_sources: set[str] | None = None,
    start_date: str = "2021-01-01",
    fit_cutoff: str = FIT_CUTOFF,
    min_train: int = 200,
    workers: int = 1,
    engine: str = "default",
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Expanding-window ensemble scores/predictions per (date, entity_id).

    Returns ``(predictions, fit_log)``. Every fit uses only rows with
    ``known_date <= t`` and ``known_date < fit_cutoff``; dates at/after the
    cutoff reuse the fit from the last pre-cutoff date. A target with fewer
    than ``min_train`` training rows falls back to the next shorter horizon
    of the same metric (``is_fallback=True`` in the log).

    ``engine="xgb-gpu"`` (T-307) swaps only the tree learner (see module
    docstring) and forces ``workers=1``: GPU fits are serial by design.
    ``start_date`` may precede the default 2021-01-01 (e.g. ``2010-01-01``)
    when the panel itself reaches back that far; predictions then start at
    the panel's earliest date at/after ``start_date``.
    """
    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {ENGINES}, got {engine!r}")
    if engine == "xgb-gpu" and int(workers) != 1:
        print("[forecaster] engine=xgb-gpu runs serial fits (workers=1)", flush=True)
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
    pre_cutoff = [pd.Timestamp(d) for d in uniq_dates if pd.Timestamp(d) < cutoff]
    last_pre = pre_cutoff[-1] if pre_cutoff else cutoff - pd.Timedelta(nanoseconds=1)
    predict_map: dict = {}
    fit_of: dict = {}
    for t in predict_dates:
        fit_t = t if t < cutoff else last_pre
        fit_of[t] = fit_t
        predict_map.setdefault(fit_t, []).append(t)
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
           "dates": dates, "date_codes": date_codes, "cutoff": np.datetime64(cutoff, "ns"),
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
                assert max_known <= t, (tgt, t, max_known)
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
# Scoring against the naive baseline
# --------------------------------------------------------------------------- #
def _monthly_metrics(frame: pd.DataFrame, pred_col: str, target_col: str) -> pd.DataFrame:
    rows = []
    for t, g in frame.groupby("date", sort=True):
        if len(g) < 20:
            continue
        y = g[target_col].to_numpy(dtype=float)
        p = g[pred_col].to_numpy(dtype=float)
        order = (g[["entity_id", pred_col]]
                 .sort_values("entity_id", kind="mergesort")
                 .sort_values(pred_col, ascending=False, kind="mergesort")
                 .index.to_numpy())
        pos = g.index.get_indexer(order)
        y_sorted = y[pos]
        k = max(1, len(g) // 5)
        top, bottom = y_sorted[:k], y_sorted[-k:]
        med = float(np.median(y))
        lo, hi = np.quantile(y, [0.01, 0.99])
        y_wins = np.clip(y_sorted, lo, hi)
        rows.append({
            "date": t, "ic": spearman_ic(p, y),
            "q5_hit_med": float(np.mean(top > med)),
            "q1_hit_med": float(np.mean(bottom < med)),
            "q5_hit_pos": float(np.mean(top > 0)),
            "q1_hit_neg": float(np.mean(bottom < 0)),
            "q5_q1_spread": float(np.mean(y_wins[:k]) - np.mean(y_wins[-k:])),
            "q5_q1_median_spread": float(np.median(top) - np.median(bottom)),
        })
    return pd.DataFrame(rows)


def _aggregate(monthly: pd.DataFrame, lags: int) -> dict:
    if monthly.empty:
        return {"rank_ic": np.nan, "nw_t": np.nan, "pct_pos_months": np.nan,
                "q5_hit_med": np.nan, "q1_hit_med": np.nan, "q5_hit_pos": np.nan,
                "q1_hit_neg": np.nan, "q5_q1_spread": np.nan,
                "q5_q1_median_spread": np.nan, "n_months": 0}
    ic = monthly["ic"].astype(float)
    out = {c: float(monthly[c].mean()) for c in
           ("q5_hit_med", "q1_hit_med", "q5_hit_pos", "q1_hit_neg",
            "q5_q1_spread", "q5_q1_median_spread")}
    out["rank_ic"] = float(ic.mean()) if ic.notna().any() else np.nan
    out["nw_t"] = newey_west_tstat(ic, lags)
    out["pct_pos_months"] = float((ic.dropna() > 0).mean()) if ic.notna().any() else np.nan
    out["n_months"] = int(len(monthly))
    return out


def score_predictions(
    df: pd.DataFrame, targets: tuple[str, ...] = TARGET_NAMES
) -> pd.DataFrame:
    """Model vs naive on the exact same valid rows per month, per period."""
    work = df.copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    rows = []
    for period, (lo_s, hi_s) in PERIODS.items():
        lo = pd.Timestamp(lo_s)
        hi = pd.Timestamp(hi_s) if hi_s else None
        in_period = (work["date"] >= lo) & ((work["date"] < hi) if hi is not None
                                            else pd.Series(True, index=work.index))
        for tgt in targets:
            tcol, ncol, scol = _target_col(tgt), _naive_col(tgt), f"score_{tgt}"
            if not {tcol, ncol, scol} <= set(work.columns):
                continue
            sub = work.loc[in_period, ["date", "entity_id", tcol, ncol, scol]].copy()
            for c in (tcol, ncol, scol):
                sub[c] = pd.to_numeric(sub[c], errors="coerce").replace(
                    [np.inf, -np.inf], np.nan)
            sub = sub.dropna(subset=[tcol, ncol, scol])
            lags = HORIZON_LAGS[_horizon(tgt)]
            model = _aggregate(_monthly_metrics(sub, scol, tcol), lags)
            naive = _aggregate(_monthly_metrics(sub, ncol, tcol), lags)
            row = {"period": period, "target": tgt, "horizon": _horizon(tgt),
                   "n_months": model["n_months"]}
            for prefix, agg in (("model", model), ("naive", naive)):
                for k, v in agg.items():
                    if k != "n_months":
                        row[f"{prefix}_{k}"] = v
            row["delta_ic"] = model["rank_ic"] - naive["rank_ic"]
            row["beats_naive_ic"] = bool(model["rank_ic"] > naive["rank_ic"])
            row["delta_q5_hit"] = model["q5_hit_med"] - naive["q5_hit_med"]
            row["delta_q1_hit"] = model["q1_hit_med"] - naive["q1_hit_med"]
            rows.append(row)
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _build_panel_features(snapshot: Path, panel_path: Path) -> pd.DataFrame:
    from reality_engine.research.forecaster_sources import build_source_features
    from reality_engine.research.forecaster_targets import build_targets_and_results

    targets_df = build_targets_and_results(Path(snapshot), Path(panel_path))
    import pyarrow.parquet as pq
    avail = set(pq.ParquetFile(panel_path).schema_arrow.names)
    want = [c for c in ("date", "entity_id", "mcap", "close", "shares", "size",
                        "earnings_yield_recurring", "ps_ratio", "pe_ratio", "ocf_yield") if c in avail]
    panel = pd.read_parquet(panel_path, columns=want)
    panel["date"] = pd.to_datetime(panel["date"]).dt.normalize()
    panel["entity_id"] = panel["entity_id"].astype(str)
    base = targets_df[["date", "entity_id", "isin", "sector", "ttm_rev_0"]].merge(
        panel, on=["date", "entity_id"], how="left"
    ).rename(columns={"ttm_rev_0": "ttm_rev"})
    source_df = build_source_features(Path(snapshot), base)
    source_df = source_df.drop(columns=[c for c in ("isin",) if c in source_df.columns
                                         and c in targets_df.columns], errors="ignore")
    merged = targets_df.merge(source_df, on=["date", "entity_id"], how="left",
                              suffixes=("", "_src"))
    return merged.sort_values(["date", "entity_id"]).reset_index(drop=True)


def _jsonable(value):
    if isinstance(value, float) and not np.isfinite(value):
        return None
    if isinstance(value, (np.floating, np.integer)):
        return _jsonable(value.item())
    if isinstance(value, (pd.Timestamp,)):
        return str(value)
    return value


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="W2 expanding-window growth forecaster (T-281)")
    ap.add_argument("--panel-features", default=None,
                    help="prebuilt panel parquet (targets + source features)")
    ap.add_argument("--snapshot", default=None, help="truth snapshot duckdb (with --panel)")
    ap.add_argument("--panel", default=None, help="forward panel parquet (with --snapshot)")
    ap.add_argument("--out-dir", default="D:/RealityEngine/forecaster")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--engine", choices=ENGINES, default="default",
                    help="default = HGB ensemble (unchanged); xgb-gpu = XGBoost "
                         "CUDA when usable else CPU, serial fits")
    ap.add_argument("--start", default="2021-01-01",
                    help="first prediction date (panel must reach back to it; "
                         "see docs/COLAB.md on the 2010-01-01 path)")
    args = ap.parse_args(argv)
    if args.panel_features:
        df = pd.read_parquet(args.panel_features)
    elif args.snapshot and args.panel:
        df = _build_panel_features(Path(args.snapshot), Path(args.panel))
    else:
        ap.error("give --panel-features, or --snapshot together with --panel")
        return 2
    predictions, fit_log = fit_predict_expanding(
        df, workers=args.workers, engine=args.engine, start_date=args.start)
    scores = score_predictions(predictions)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    predictions = predictions.sort_values(["date", "entity_id"]).reset_index(drop=True)
    tmp = out_dir / "predictions.tmp.parquet"
    predictions.to_parquet(tmp, index=False)
    os.replace(tmp, out_dir / "predictions.parquet")
    tmp_log = out_dir / "fit_log.tmp.parquet"
    fit_log.to_parquet(tmp_log, index=False)
    os.replace(tmp_log, out_dir / "fit_log.parquet")
    report = {
        "ticket": "T-281/T-307",
        "engine": args.engine,
        "start": args.start,
        "xgb_device": (_xgb_device() if args.engine == "xgb-gpu" else None),
        "fit_cutoff": FIT_CUTOFF,
        "sources": sorted(ALL_SOURCES),
        "n_prediction_rows": int(len(predictions)),
        "fit_log_max_known_date": (
            str(fit_log["max_known_date"].max()) if len(fit_log) else None),
        "leak_rows": int((fit_log["max_known_date"] >= FIT_CUTOFF).sum()) if len(fit_log) else 0,
        "scores": [{k: _jsonable(v) for k, v in r.items()} for r in scores.to_dict("records")],
    }
    tmp_json = out_dir / "score_report.tmp.json"
    tmp_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    os.replace(tmp_json, out_dir / "score_report.json")
    show = scores[scores["period"].isin(["2021-2023", "2024-2025", "2021-2025"])].copy()
    cols = ["period", "target", "n_months", "model_rank_ic", "naive_rank_ic",
            "delta_ic", "beats_naive_ic", "model_q5_hit_med", "naive_q5_hit_med",
            "model_q1_hit_med", "naive_q1_hit_med"]
    print(show[cols].to_string(index=False))
    print(f"predictions: {out_dir / 'predictions.parquet'} rows={len(predictions)}")
    print(f"score_report: {out_dir / 'score_report.json'}")
    print(f"fit_log leak_rows={report['leak_rows']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
