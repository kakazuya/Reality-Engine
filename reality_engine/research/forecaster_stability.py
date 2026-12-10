"""T-311: rank-stability measures and churn decomposition for the W2 forecaster.

Measures how much the forecaster's top/bottom names churn month to month and
between panel rebuilds, decomposes that churn into refit noise vs new data
and into per-source-group effects, and evaluates the stabiliser grid under
the selection rule pre-written in ``docs/research/GROWTH_FORECASTER.md``
(2021-2023 forecast skill and stability only; never returns).

    python -m reality_engine.research.forecaster_stability \
        --panel D:/RealityEngine/forecaster/2026-12-11/panel_features.parquet \
        --panel-12-10 D:/RealityEngine/forecaster/2026-12-10/panel_features.parquet \
        --panel-12-08 D:/RealityEngine/forecaster/panel_features.parquet \
        --pred-12-10 D:/RealityEngine/forecaster/2026-12-10/predictions.parquet \
        --pred-12-08 D:/RealityEngine/forecaster/predictions.parquet \
        --out-dir D:/RealityEngine/forecaster/stable_2026-12-11 \
        --workers 4

Add the extra 3-month smoothed score columns to an existing stable run
(no refit; predictions.parquet + stripped W3 file rewritten atomically):

    python -m reality_engine.research.forecaster_stability \
        --add-smooth3 \
        --out-dir D:/RealityEngine/forecaster/stable_2026-12-11 \
        --stripped D:/RealityEngine/w3/features/forecaster_scores_stable_truth_2026-12-11.parquet
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

from reality_engine.research.factor_weights import pit_sessions
from reality_engine.research.forecaster_targets import TARGET_NAMES
from reality_engine.research.growth_forecaster import (
    ALL_SOURCES,
    FIT_CUTOFF,
    _centered_ranks,
    _fit_tree,
    _known_col,
    _min_history_keep,
    _target_col,
    fit_predict_expanding,
    prepare_feature_matrix,
    score_predictions,
    smooth_scores,
)

PERIODS = {
    "2021-2023": ("2021-01-01", "2024-01-01"),
    "2024-2025": ("2024-01-01", "2026-01-01"),
    "2026": ("2026-01-01", None),
}
CORE_TARGETS = ("rev_4q", "pat_4q")
REVISION_COLS = ("pred_rev_2q", "pred_rev_4q", "pred_pat_2q", "pred_pat_4q",
                 "score_rev_2q", "score_rev_4q", "score_pat_2q", "score_pat_4q")
SURPRISE_COMBOS = (("rev", "2q"), ("rev", "4q"), ("pat", "2q"), ("pat", "4q"))


def _period_of(date) -> str | None:
    t = pd.Timestamp(date)
    for name, (lo, hi) in PERIODS.items():
        if t >= pd.Timestamp(lo) and (hi is None or t < pd.Timestamp(hi)):
            return name
    return None


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 3 or len(np.unique(a[ok])) < 2 or len(np.unique(b[ok])) < 2:
        return float("nan")
    return float(pd.Series(a[ok]).rank().corr(pd.Series(b[ok]).rank()))


def _ordered(entities: list[str], scores: np.ndarray, descending: bool) -> list[str]:
    frame = pd.DataFrame({"entity_id": entities, "score": scores})
    frame = frame[np.isfinite(frame["score"].to_numpy(dtype=float))]
    frame = frame.sort_values("entity_id", kind="mergesort")
    frame = frame.sort_values("score", ascending=not descending, kind="mergesort")
    return frame["entity_id"].tolist()


def _overlap(prev_top: set, curr_top: set) -> float:
    if not prev_top:
        return float("nan")
    return len(prev_top & curr_top) / len(prev_top)


def _pair_metrics(prev: dict, curr: dict, k: int) -> dict:
    common = sorted(set(prev) & set(curr))
    if common:
        rho = _spearman(np.array([prev[e] for e in common]),
                        np.array([curr[e] for e in common]))
    else:
        rho = float("nan")
    prev_top = _ordered(list(prev), np.array([prev[e] for e in prev]), True)[:k]
    curr_top = _ordered(list(curr), np.array([curr[e] for e in curr]), True)[:k]
    prev_bot = _ordered(list(prev), np.array([prev[e] for e in prev]), False)[:k]
    curr_bot = _ordered(list(curr), np.array([curr[e] for e in curr]), False)[:k]
    return {"rho": rho, "top_overlap": _overlap(set(prev_top), set(curr_top)),
            "bottom_overlap": _overlap(set(prev_bot), set(curr_bot)),
            "n_common": len(common)}


def _by_date_dicts(pred: pd.DataFrame, col: str) -> dict:
    work = pred.copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    work["entity_id"] = work["entity_id"].astype(str)
    work[col] = pd.to_numeric(work[col], errors="coerce").replace(
        [np.inf, -np.inf], np.nan)
    out = {}
    for t, g in work.groupby("date", sort=True):
        g = g[np.isfinite(g[col].to_numpy(dtype=float))]
        out[pd.Timestamp(t)] = dict(zip(g["entity_id"], g[col].astype(float)))
    return out


def _summarise_pairs(pairs: list[dict]) -> dict:
    periods = {}
    for name in PERIODS:
        rows = [p for p in pairs if p.get("period") == name]
        def mean(key):
            vals = [p[key] for p in rows if np.isfinite(p.get(key, np.nan))]
            return float(np.mean(vals)) if vals else float("nan")
        def vmin(key):
            vals = [p[key] for p in rows if np.isfinite(p.get(key, np.nan))]
            return float(np.min(vals)) if vals else float("nan")
        periods[name] = {
            "mean_rho": mean("rho"), "mean_top_overlap": mean("top_overlap"),
            "mean_bottom_overlap": mean("bottom_overlap"),
            "min_top_overlap": vmin("top_overlap"),
            "min_bottom_overlap": vmin("bottom_overlap"),
            "n_pairs": len(rows),
            "n_valid_rho": int(sum(np.isfinite(p.get("rho", np.nan)) for p in rows)),
        }
    return periods


def rank_stability(pred: pd.DataFrame, col: str, k: int = 50) -> dict:
    """Consecutive-month Spearman rho and top-k/bottom-k overlap for ``col``.

    Overlap at a month pair is the share of the earlier month's top-k names
    still in the later month's top-k (denominator = earlier top-k size).
    Pairs are reported by the later date's period (2021-2023 / 2024-2025 / 2026).
    """
    by_date = _by_date_dicts(pred, col)
    dates = sorted(by_date)
    pairs = []
    for a, b in zip(dates[:-1], dates[1:]):
        m = _pair_metrics(by_date[a], by_date[b], k)
        pairs.append({"date_from": str(a.date()), "date_to": str(b.date()),
                      "period": _period_of(b), **m})
    return {"column": col, "k": int(k), "periods": _summarise_pairs(pairs),
            "pairs": pairs}


def cross_run_stability(pred_a: pd.DataFrame, pred_b: pd.DataFrame, col: str,
                        k: int = 50) -> dict:
    """Same-date rho/top-k/bottom-k overlap between two runs' ``col`` scores."""
    da, db = _by_date_dicts(pred_a, col), _by_date_dicts(pred_b, col)
    rows = []
    for t in sorted(set(da) & set(db)):
        m = _pair_metrics(da[t], db[t], k)
        rows.append({"date": str(pd.Timestamp(t).date()), "period": _period_of(t), **m})
    # _summarise_pairs keys on rho/top_overlap/bottom_overlap; rename for reuse.
    keyed = [{"period": r["period"], "rho": r["rho"], "top_overlap": r["top_overlap"],
              "bottom_overlap": r["bottom_overlap"]} for r in rows]
    return {"column": col, "k": int(k), "periods": _summarise_pairs(keyed),
            "dates": rows}


def rank_stability_table(pred: pd.DataFrame, col: str, k: int = 50) -> pd.DataFrame:
    return pd.DataFrame(rank_stability(pred, col, k)["pairs"])


# --------------------------------------------------------------------------- #
# Single-fit bundles (for the churn decompositions)
# --------------------------------------------------------------------------- #
def _arrays(work: pd.DataFrame, target: str):
    y = pd.to_numeric(work[_target_col(target)], errors="coerce").replace(
        [np.inf, -np.inf], np.nan).to_numpy(dtype=float)
    known = pd.to_datetime(work[_known_col(work, target)]).to_numpy(dtype="datetime64[ns]")
    dates = pd.to_datetime(work["date"]).dt.normalize().to_numpy(dtype="datetime64[ns]")
    _, codes = np.unique(dates, return_inverse=True)
    return y, known, np.asarray(codes).reshape(-1)


def _train_bundle(X, names, y, known, date_codes, fit_t, target, min_train=200):
    fit_t = pd.Timestamp(fit_t)
    cutoff = np.datetime64(FIT_CUTOFF, "ns")
    train = (known <= np.datetime64(fit_t, "ns")) & (known < cutoff) & np.isfinite(y)
    n = int(train.sum())
    bundle = {"fit_t": fit_t, "target": target, "n_train": n, "tree": None,
              "ridge": None, "valid": np.zeros(X.shape[1], dtype=bool),
              "names": list(names), "median_y": np.nan, "iqr_y": np.nan,
              "max_known": known[train].max() if n else pd.NaT}
    if n == 0 or n < int(min_train):
        return bundle
    y_train = y[train].astype(float)
    lo, hi = np.quantile(y_train, [0.02, 0.98])
    y_wins = np.clip(y_train, lo, hi)
    bundle["median_y"] = float(np.median(y_wins))
    q25, q75 = np.quantile(y_wins, [0.25, 0.75])
    bundle["iqr_y"] = float(q75 - q25)
    y_rank = np.full(n, np.nan)
    codes = date_codes[train]
    for code in np.unique(codes):
        local = np.flatnonzero(codes == code)
        y_rank[local] = _centered_ranks(y_wins[local])
    X_train = X[train]
    finite = np.isfinite(X_train)
    with np.errstate(invalid="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            col_min = np.nanmin(np.where(finite, X_train, np.nan), axis=0)
            col_max = np.nanmax(np.where(finite, X_train, np.nan), axis=0)
    valid = finite.any(axis=0) & (col_max > col_min)
    bundle["valid"] = valid
    if not valid.any():
        return bundle
    bundle["tree"] = _fit_tree("default", X_train[:, valid], y_rank)
    from sklearn.linear_model import Ridge
    bundle["ridge"] = Ridge(alpha=200.0).fit(np.nan_to_num(X_train[:, valid]), y_rank)
    return bundle


def _predict_bundle(bundle: dict, X_slice: np.ndarray) -> np.ndarray:
    if bundle.get("tree") is None:
        return np.zeros(len(X_slice))
    Xp = X_slice[:, bundle["valid"]]
    return 0.7 * bundle["tree"].predict(Xp) + 0.3 * bundle["ridge"].predict(
        np.nan_to_num(Xp))


def _prep(panel: pd.DataFrame, exclude_sources=None):
    work = panel.reset_index(drop=True).copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    work["entity_id"] = work["entity_id"].astype(str)
    X, names = prepare_feature_matrix(work, exclude_sources=exclude_sources)
    return work, X, names


def fit_model_at(panel: pd.DataFrame, fit_t, target: str, min_train: int = 200) -> dict:
    """Fit the (date, target) ensemble on ``panel`` exactly as the forecaster does."""
    work, X, names = _prep(panel)
    y, known, codes = _arrays(work, target)
    return _train_bundle(X, names, y, known, codes, fit_t, target, min_train)


def refit_noise_decomposition(panel: pd.DataFrame,
                              targets: tuple[str, ...] = CORE_TARGETS,
                              start: str = "2021-01-01", end: str = "2025-12-31",
                              k: int = 50, min_train: int = 200) -> dict:
    """Refit noise vs new information (T-311 step 1a).

    At each month ``t`` the model fitted at ``t`` and the model fitted at
    ``t-1`` both predict ``t``'s rows: their top-k overlap is the model-churn
    overlap (same data, refitted model). The consecutive overlap actually
    observed pairs the ``t-1`` fit's prediction at ``t-1`` with the ``t`` fit's
    prediction at ``t``. ``refit_noise_share`` per period is
    ``mean(1 - model_top) / mean(1 - consecutive_top)``.
    """
    work, X, names = _prep(panel)
    dates_all = pd.to_datetime(work["date"]).dt.normalize()
    uniq = sorted(dates_all.unique())
    lo, hi = pd.Timestamp(start), pd.Timestamp(end)
    predict_ts = [pd.Timestamp(t) for t in uniq if lo <= pd.Timestamp(t) <= hi]
    idx_of = {pd.Timestamp(t): np.flatnonzero(
        dates_all.to_numpy(dtype="datetime64[ns]") == np.datetime64(pd.Timestamp(t), "ns"))
        for t in uniq}
    ents = work["entity_id"].astype(str).to_numpy()
    out_targets = {}
    for tgt in targets:
        y, known, codes = _arrays(work, tgt)
        bundles: dict = {}
        def bundle_at(fit_t):
            key = pd.Timestamp(fit_t)
            if key not in bundles:
                bundles[key] = _train_bundle(X, names, y, known, codes, key, tgt,
                                             min_train)
            return bundles[key]
        rows = []
        prev_pred = None
        pos_of = {pd.Timestamp(d): i for i, d in enumerate(uniq)}
        for t in predict_ts:
            pos = pos_of.get(pd.Timestamp(t))
            if pos is None or pos == 0:
                continue
            t_prev = pd.Timestamp(uniq[pos - 1])
            idx = idx_of[t]
            b_t, b_prev = bundle_at(t), bundle_at(t_prev)
            score_t = _predict_bundle(b_t, X[idx])
            score_prevfit_on_t = _predict_bundle(b_prev, X[idx])
            dict_t = dict(zip(ents[idx], score_t))
            dict_prevfit = dict(zip(ents[idx], score_prevfit_on_t))
            model_m = _pair_metrics(dict_prevfit, dict_t, k)
            if prev_pred is not None:
                cons_m = _pair_metrics(prev_pred, dict_t, k)
            else:
                cons_m = {"rho": float("nan"), "top_overlap": float("nan"),
                          "bottom_overlap": float("nan"), "n_common": 0}
            rows.append({"date": str(t.date()), "period": _period_of(t),
                         "model_rho": model_m["rho"],
                         "model_top_overlap": model_m["top_overlap"],
                         "model_bottom_overlap": model_m["bottom_overlap"],
                         "consec_rho": cons_m["rho"],
                         "consec_top_overlap": cons_m["top_overlap"],
                         "consec_bottom_overlap": cons_m["bottom_overlap"],
                         "n_common": model_m["n_common"]})
            prev_pred = dict(zip(ents[idx_of[t]], _predict_bundle(b_t, X[idx_of[t]])))
        summary = {}
        for name in PERIODS:
            sub = [r for r in rows if r["period"] == name]
            def mean(key, sub=sub):
                vals = [r[key] for r in sub if np.isfinite(r.get(key, np.nan))]
                return float(np.mean(vals)) if vals else float("nan")
            m_top, c_top = mean("model_top_overlap"), mean("consec_top_overlap")
            denom = 1.0 - c_top
            summary[name] = {
                "mean_model_top_overlap": m_top, "mean_consec_top_overlap": c_top,
                "mean_model_rho": mean("model_rho"), "mean_consec_rho": mean("consec_rho"),
                "refit_noise_share_top": float((1.0 - m_top) / denom)
                if np.isfinite(m_top) and np.isfinite(c_top) and denom > 0 else float("nan"),
                "n_months": len(sub),
            }
        out_targets[tgt] = {"periods": summary, "rows": rows}
    return {"targets": out_targets, "k": int(k)}


def _date_slice(work: pd.DataFrame, t) -> np.ndarray:
    dates = pd.to_datetime(work["date"]).dt.normalize().to_numpy(dtype="datetime64[ns]")
    return np.flatnonzero(dates == np.datetime64(pd.Timestamp(t), "ns"))


def top_rank_movers(pred_new: pd.DataFrame, pred_old: pd.DataFrame, col: str, date,
                    panel_new: pd.DataFrame, panel_old: pd.DataFrame,
                    k: int = 50, n: int = 20) -> list[dict]:
    """Entities with the largest top-k rank moves between two runs at ``date``."""
    t = pd.Timestamp(date)
    def slice_scores(pred):
        sub = pred[pd.to_datetime(pred["date"]).dt.normalize() == t]
        return dict(zip(sub["entity_id"].astype(str),
                        pd.to_numeric(sub[col], errors="coerce")))
    new_s, old_s = slice_scores(pred_new), slice_scores(pred_old)
    def ranks(scores):
        ordered = _ordered(list(scores), np.array([scores[e] for e in scores]), True) \
            if scores else []
        return {e: i + 1 for i, e in enumerate(ordered)}
    r_new, r_old = ranks(new_s), ranks(old_s)
    universe = set(_ordered(list(new_s), np.array([new_s[e] for e in new_s]), True)[:k]) | \
        set(_ordered(list(old_s), np.array([old_s[e] for e in old_s]), True)[:k])
    n_new, n_old = len(r_new), len(r_old)
    def panel_row(panel, entity):
        sub = panel[(panel["entity_id"].astype(str) == entity)
                    & (pd.to_datetime(panel["date"]).dt.normalize() == t)]
        return sub.iloc[0] if len(sub) else None
    def moved_features(entity):
        a, b = panel_row(panel_new, entity), panel_row(panel_old, entity)
        if a is None or b is None:
            return []
        moved = []
        cols = [c for grp in ALL_SOURCES.values() for c in grp]
        if "sector" in panel_new.columns:
            cols = ["sector"] + cols
        for c in cols:
            if c not in panel_new.columns or c not in panel_old.columns:
                continue
            va, vb = a[c], b[c]
            if pd.isna(va) and pd.isna(vb):
                continue
            if pd.isna(va) or pd.isna(vb) or va != vb:
                moved.append(c)
        return moved
    rows = []
    for e in universe:
        rn = r_new.get(e, n_new + 1)
        ro = r_old.get(e, n_old + 1)
        rows.append({"entity_id": e, "rank_new_run": rn, "rank_old_run": ro,
                     "rank_move": abs(rn - ro),
                     "score_new_run": float(new_s.get(e, np.nan)),
                     "score_old_run": float(old_s.get(e, np.nan)),
                     "moved_features": moved_features(e)})
    rows.sort(key=lambda r: (-r["rank_move"], r["entity_id"]))
    return rows[:n]


def feature_swap_decomposition(panel_new: pd.DataFrame, panel_old: pd.DataFrame,
                               pred_new: pd.DataFrame, pred_old: pd.DataFrame,
                               fit_dates=("2023-12-31", "2025-06-30"),
                               targets: tuple[str, ...] = CORE_TARGETS,
                               k: int = 50, min_train: int = 200) -> dict:
    """12-08 vs 12-10 churn by feature group (T-311 step 1b).

    Fits are made once on the new (12-10) panel at each ``fit_date``. For each
    source group (plus ``sector``), that group's 12-08 values are swapped into
    the new panel's rows at ``fit_date`` and the same fitted model re-predicts;
    ``restored_overlap`` is the change in top-k overlap with the actual old-run
    top-k. The ``__targets__`` arm refits on new features with old targets.
    """
    work_new, X_new, names_new = _prep(panel_new)
    work_old = panel_old.reset_index(drop=True).copy()
    work_old["date"] = pd.to_datetime(work_old["date"]).dt.normalize()
    work_old["entity_id"] = work_old["entity_id"].astype(str)
    ents_new = work_new["entity_id"].astype(str).to_numpy()
    old_lookup = {}
    for (d, e), row in zip(zip(work_old["date"], work_old["entity_id"]),
                           work_old.to_dict("records")):
        old_lookup[(pd.Timestamp(d), str(e))] = row
    groups: dict[str, list[str]] = {g: [c for c in cols if c in work_new.columns
                                       and c in work_old.columns]
                                   for g, cols in ALL_SOURCES.items()}
    groups["sector"] = ["sector"] if "sector" in work_new.columns else []
    rows_out = []
    top_movers: dict = {}
    panel_dates = pd.DatetimeIndex(pd.to_datetime(work_new["date"]).dt.normalize().unique()).sort_values()
    for fit_date in fit_dates:
        requested = pd.Timestamp(fit_date)
        eligible = panel_dates[panel_dates <= requested]
        if not len(eligible):
            continue
        t = pd.Timestamp(eligible[-1])  # nearest panel month-end at/before the requested example date
        idx_t = _date_slice(work_new, t)
        if not len(idx_t):
            continue
        ents_t = ents_new[idx_t]
        for tgt in targets:
            col = f"score_{tgt}"
            y_new, known_new, codes_new = _arrays(work_new, tgt)
            bundle_new = _train_bundle(X_new, names_new, y_new, known_new, codes_new,
                                       t, tgt, min_train)
            base_scores = _predict_bundle(bundle_new, X_new[idx_t])
            base_dict = dict(zip(ents_t, base_scores))
            # Actual old-run top-k at this date.
            old_sub = pred_old[pd.to_datetime(pred_old["date"]).dt.normalize() == t]
            old_dict = dict(zip(old_sub["entity_id"].astype(str),
                                pd.to_numeric(old_sub[col], errors="coerce")))
            old_top = set(_ordered(list(old_dict),
                                   np.array([old_dict[e] for e in old_dict]), True)[:k])
            overlap_before = _overlap(set(_ordered(
                list(base_dict), np.array([base_dict[e] for e in base_dict]), True)[:k]),
                old_top)
            rho_before = _spearman(
                np.array([base_dict[e] for e in ents_t if e in old_dict]),
                np.array([old_dict[e] for e in ents_t if e in old_dict]))
            for group, cols in groups.items():
                if not cols:
                    continue
                swapped = work_new.copy()
                changed = 0
                for i in idx_t:
                    old_row = old_lookup.get((t, str(ents_new[i])))
                    if old_row is None:
                        continue
                    row_changed = False
                    for c in cols:
                        ov = old_row.get(c)
                        nv = swapped.at[i, c]
                        if (pd.isna(ov) and pd.isna(nv)) or (not pd.isna(ov)
                                                            and not pd.isna(nv)
                                                            and ov == nv):
                            continue
                        swapped.at[i, c] = ov
                        row_changed = True
                    changed += int(row_changed)
                _, X_swap, names_swap = _prep(swapped)
                if names_swap != names_new:
                    continue
                scores_swap = _predict_bundle(bundle_new, X_swap[idx_t])
                swap_dict = dict(zip(ents_t, scores_swap))
                overlap_after = _overlap(set(_ordered(
                    list(swap_dict), np.array([swap_dict[e] for e in swap_dict]),
                    True)[:k]), old_top)
                common = [e for e in ents_t if e in old_dict]
                rho_after = _spearman(np.array([swap_dict[e] for e in common]),
                                      np.array([old_dict[e] for e in common]))
                rows_out.append({
                    "fit_date": str(t.date()), "target": tgt, "group": group,
                    "overlap_before": overlap_before, "overlap_after_swap": overlap_after,
                    "restored_overlap": overlap_after - overlap_before,
                    "rho_before": rho_before, "rho_after_swap": rho_after,
                    "frac_entities_changed_at_date": changed / max(1, len(idx_t)),
                })
            # Targets arm: refit with old targets/known dates on new features.
            y_old_arr = y_new.copy()
            known_old_arr = known_new.copy()
            old_y, old_known, _ = _arrays(work_old.assign(
                date=work_old["date"]), tgt) if tgt else (None, None, None)
            old_map = {}
            for (d, e), yv, kv in zip(zip(work_old["date"], work_old["entity_id"]),
                                      old_y, old_known):
                old_map[(pd.Timestamp(d), str(e))] = (yv, kv)
            for i in range(len(work_new)):
                key = (pd.Timestamp(work_new["date"].iloc[i]), str(ents_new[i]))
                if key in old_map:
                    y_old_arr[i], known_old_arr[i] = old_map[key]
            bundle_tgt = _train_bundle(X_new, names_new, y_old_arr, known_old_arr,
                                       codes_new, t, tgt, min_train)
            scores_tgt = _predict_bundle(bundle_tgt, X_new[idx_t])
            tgt_dict = dict(zip(ents_t, scores_tgt))
            overlap_tgt = _overlap(set(_ordered(
                list(tgt_dict), np.array([tgt_dict[e] for e in tgt_dict]), True)[:k]),
                old_top)
            rows_out.append({
                "fit_date": str(t.date()), "target": tgt, "group": "__targets__",
                "overlap_before": overlap_before, "overlap_after_swap": overlap_tgt,
                "restored_overlap": overlap_tgt - overlap_before,
                "rho_before": rho_before,
                "rho_after_swap": _spearman(
                    np.array([tgt_dict[e] for e in ents_t if e in old_dict]),
                    np.array([old_dict[e] for e in ents_t if e in old_dict])),
                "frac_entities_changed_at_date": float("nan"),
            })
        top_movers[str(t.date())] = top_rank_movers(
            pred_new, pred_old, "score_rev_4q", t, panel_new, panel_old, k=k, n=20)
    return {"rows": rows_out, "top_movers_rev_4q": top_movers, "k": int(k)}


# --------------------------------------------------------------------------- #
# Month-on-month revisions (T-311 addition A) and realised-vs-forecast
# surprise panel (addition B, point in time)
# --------------------------------------------------------------------------- #
def add_revisions(pred: pd.DataFrame, cols=REVISION_COLS) -> pd.DataFrame:
    """``rev1m_<col>`` / ``rev3m_<col>`` per (entity, month): value at ``t``
    minus the same entity's value 1 (resp. 3) calendar months earlier.

    NaN when that earlier row is absent (month-index gap != 1 resp. 3) or
    either value is NaN. Only current/past prediction rows are used, so a
    revision at ``t`` is known at ``t``. Row order = input order restored
    after the per-entity computation; output sorted by (date, entity_id)
    like the forecaster predictions when the input is so sorted.
    """
    out = pred.copy()
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    out["entity_id"] = out["entity_id"].astype(str)
    out["_ord"] = np.arange(len(out))
    work = out.sort_values(["entity_id", "date", "_ord"], kind="mergesort").copy()
    month_idx = (work["date"].dt.year * 12 + work["date"].dt.month).astype(int)
    work["_month_idx"] = month_idx.to_numpy()
    ent = work["entity_id"]
    for col in cols:
        if col not in work.columns:
            work[f"rev1m_{col}"] = np.nan
            work[f"rev3m_{col}"] = np.nan
            continue
        vals = pd.to_numeric(work[col], errors="coerce")
        work["_v"] = vals.to_numpy(dtype=float)
        for lag, prefix in ((1, "rev1m"), (3, "rev3m")):
            shifted_v = work.groupby(ent, sort=False)["_v"].shift(lag)
            shifted_m = work.groupby(ent, sort=False)["_month_idx"].shift(lag)
            gap_ok = (work["_month_idx"] - shifted_m) == lag
            work[f"{prefix}_{col}"] = np.where(gap_ok, work["_v"] - shifted_v, np.nan)
    work = work.drop(columns=["_v", "_month_idx"])
    work = work.sort_values("_ord", kind="mergesort")
    return work.drop(columns=["_ord"]).reset_index(drop=True)


SMOOTH3_COLS = tuple(f"score_{t}_smooth3" for t in TARGET_NAMES)
SMOOTH3_MIN_MONTHS = 2
SMOOTH3_DEFINITION = (
    "score_<t>_smooth3 at month t = mean of the entity's own finite "
    "score_<t> values at calendar month-ends t, t-1 and t-2 (rows present "
    "in the panel; a missing calendar month contributes nothing and is "
    "never filled from a later row or from a row older than t-2). NaN when "
    "the current score_<t> is non-finite or fewer than 2 of the 3 calendar "
    "months have a finite score (SMOOTH3_MIN_MONTHS=2); with exactly 2 "
    "finite months the mean of those 2. Past rows only, so the value at t "
    "is known at t. Extra columns only: score_*, pred_*, revisions and "
    "surprise columns are unchanged."
)


def add_smooth3_scores(pred: pd.DataFrame, targets=TARGET_NAMES,
                       min_months: int = SMOOTH3_MIN_MONTHS) -> pd.DataFrame:
    """Append ``score_<t>_smooth3`` columns (see ``SMOOTH3_DEFINITION``).

    Separate from ``growth_forecaster.smooth_scores``: that helper takes
    the last ``m`` *rows* per entity (a missing month pulls in the row
    before it) and allows a 1-row mean, which differs from the calendar
    definition above. ``smooth_scores`` is left unchanged so the T-311
    grid results stand. Assumes at most one row per (entity, month), as
    in the forecaster panels; the calendar-month check also guards any
    duplicate months. Input row order and all pre-existing columns are
    preserved; only the new columns are added (recomputed if present).
    """
    min_months = int(min_months)
    if not 1 <= min_months <= 3:
        raise ValueError("min_months must be between 1 and 3")
    out = pred.copy()
    n = len(out)
    for tgt in targets:
        if f"score_{tgt}_smooth3" not in out.columns:
            out[f"score_{tgt}_smooth3"] = np.nan
    if n == 0:
        return out
    dates = pd.to_datetime(out["date"]).dt.normalize()
    month_idx = (dates.dt.year * 12 + dates.dt.month).to_numpy(dtype=int)
    ents = out["entity_id"].astype(str).to_numpy()
    order = pd.DataFrame({"_ord": np.arange(n), "entity_id": ents,
                          "month_idx": month_idx}).sort_values(
        ["entity_id", "month_idx", "_ord"], kind="mergesort")
    sorted_ord = order["_ord"].to_numpy(dtype=int)
    sorted_ent = order["entity_id"].to_numpy()
    sorted_month = order["month_idx"].to_numpy(dtype=int)
    for tgt in targets:
        col, new_col = f"score_{tgt}", f"score_{tgt}_smooth3"
        if col not in out.columns:
            continue
        vals = pd.to_numeric(out[col], errors="coerce").replace(
            [np.inf, -np.inf], np.nan).to_numpy(dtype=float)[sorted_ord]
        # Calendar lookup by (entity, month index): t-1/t-2 are the exact
        # previous calendar months, so a missing month-1 row still finds
        # month-2, and a row older than t-2 is never pulled in.
        lookup: dict = {}
        for e, m, v in zip(sorted_ent, sorted_month, vals):
            lookup.setdefault((e, int(m)), float(v))
        cand = [vals]
        for lag in (1, 2):
            cand.append(np.array(
                [lookup.get((e, int(m) - lag), np.nan)
                 for e, m in zip(sorted_ent, sorted_month)], dtype=float))
        stacked = np.column_stack(cand)
        finite = np.isfinite(stacked)
        counts = finite.sum(axis=1)
        with np.errstate(invalid="ignore"):
            means = np.where(counts > 0,
                             np.where(finite, stacked, 0.0).sum(axis=1)
                             / np.maximum(counts, 1), np.nan)
        smoothed_sorted = np.where(
            np.isfinite(vals) & (counts >= min_months), means, np.nan)
        smoothed = np.empty(n, dtype=float)
        smoothed[sorted_ord] = smoothed_sorted
        out[new_col] = smoothed
    return out


def smooth3_extra_report(pred: pd.DataFrame, k: int = 50) -> dict:
    """Unsmoothed vs smooth3 for ``rev_4q``/``pat_4q``: mean rank IC (W2
    convention via ``score_predictions``: rows with target and naive, and a
    finite score), consecutive-month top-k overlap and Spearman, per period.
    The smooth3 IC swaps ``score_<t>`` for ``score_<t>_smooth3`` so the
    same scoring code path is used."""
    report: dict = {"definition": SMOOTH3_DEFINITION, "k": int(k),
                    "min_months": SMOOTH3_MIN_MONTHS, "targets": {}}
    for tgt in CORE_TARGETS:
        base_col, smooth_col = f"score_{tgt}", f"score_{tgt}_smooth3"

        def ic_by_period(col):
            if col == base_col:
                scored = score_predictions(pred, targets=(tgt,))
            else:
                swapped = pred.copy()
                swapped[base_col] = pd.to_numeric(swapped[col], errors="coerce")
                scored = score_predictions(swapped, targets=(tgt,))
            return {str(r["period"]): (float(r["model_rank_ic"]),
                                       int(r["n_months"]))
                    for r in scored.to_dict("records")}

        ic_base, ic_smooth = ic_by_period(base_col), ic_by_period(smooth_col)
        stab_base = rank_stability(pred, base_col, k)["periods"]
        stab_smooth = rank_stability(pred, smooth_col, k)["periods"]
        periods = {}
        for period in PERIODS:
            b_ic, b_n = ic_base.get(period, (float("nan"), 0))
            s_ic, s_n = ic_smooth.get(period, (float("nan"), 0))
            b_top = stab_base[period]["mean_top_overlap"]
            s_top = stab_smooth[period]["mean_top_overlap"]
            b_rho = stab_base[period]["mean_rho"]
            s_rho = stab_smooth[period]["mean_rho"]
            periods[period] = {
                "unsmoothed_mean_rank_ic": b_ic,
                "smooth3_mean_rank_ic": s_ic,
                "delta_ic_smooth3_minus_unsmoothed": s_ic - b_ic,
                "unsmoothed_n_months_ic": b_n,
                "smooth3_n_months_ic": s_n,
                "unsmoothed_mean_top50_overlap": b_top,
                "smooth3_mean_top50_overlap": s_top,
                "delta_top50_smooth3_minus_unsmoothed": s_top - b_top,
                "unsmoothed_mean_rho": b_rho,
                "smooth3_mean_rho": s_rho,
                "delta_rho_smooth3_minus_unsmoothed": s_rho - b_rho,
                "n_pairs": int(stab_smooth[period]["n_pairs"]),
            }
        report["targets"][tgt] = {
            "unsmoothed_column": base_col, "smooth3_column": smooth_col,
            "periods": periods}
    return report


def add_smooth3_to_outputs(out_dir, stripped_path=None) -> dict:
    """Read ``<out_dir>/predictions.parquet`` (+ stripped W3 file), add the
    smooth3 columns and rewrite both atomically (tmp + ``os.replace`` in
    the same directory, per ``docs/SSD_WRITE_PROTOCOL.md``); no refit.
    Adds ``smooth3_extra`` to ``stability_report.json`` without altering
    existing keys. Returns a summary dict."""
    out_dir = Path(out_dir)
    pred_path = out_dir / "predictions.parquet"
    pred = pd.read_parquet(pred_path)
    with_smooth = add_smooth3_scores(pred)
    extra = smooth3_extra_report(with_smooth)
    stripped_out = None
    if stripped_path is not None:
        stripped_path = Path(stripped_path)
        stripped_in = pd.read_parquet(stripped_path)
        stripped_out = add_smooth3_scores(stripped_in)
        # Place the smooth3 block right after the score_* block, keeping
        # every pre-existing column (values and relative order) intact.
        base_cols = [c for c in stripped_out.columns if c not in SMOOTH3_COLS]
        score_pos = [base_cols.index(f"score_{t}") for t in TARGET_NAMES
                     if f"score_{t}" in base_cols]
        insert_at = (max(score_pos) + 1) if score_pos else len(base_cols)
        have_smooth = [c for c in SMOOTH3_COLS if c in stripped_out.columns]
        stripped_out = stripped_out[base_cols[:insert_at] + have_smooth
                                    + base_cols[insert_at:]]
        assert not [c for c in stripped_out.columns if c.startswith("target_")]
    tmp = pred_path.with_name(pred_path.stem + ".tmp.parquet")
    with_smooth.to_parquet(tmp, index=False)
    os.replace(tmp, pred_path)
    if stripped_out is not None:
        tmp = stripped_path.with_name(stripped_path.stem + ".tmp.parquet")
        stripped_out.to_parquet(tmp, index=False)
        os.replace(tmp, stripped_path)
    report_path = out_dir / "stability_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) \
        if report_path.exists() else {}
    report["smooth3_extra"] = extra
    tmp = report_path.with_name(report_path.stem + ".tmp.json")
    tmp.write_text(json.dumps(report, indent=2, default=_jsonable),
                   encoding="utf-8")
    os.replace(tmp, report_path)
    return {"out_dir": str(out_dir), "predictions": str(pred_path),
            "n_rows": int(len(with_smooth)),
            "smooth3_columns": list(SMOOTH3_COLS),
            "stripped": str(stripped_path) if stripped_path else None,
            "stripped_rows": int(len(stripped_out)) if stripped_out is not None else None,
            "stripped_columns": int(stripped_out.shape[1]) if stripped_out is not None else None}


def _sessions_for(panel: pd.DataFrame) -> pd.DatetimeIndex:
    dates = set(pd.to_datetime(panel["date"]).dt.normalize().unique())
    for col in [c for c in panel.columns if c.startswith("known_date_")]:
        vals = pd.to_datetime(panel[col], errors="coerce").dt.normalize().dropna().unique()
        dates.update(pd.Timestamp(v) for v in vals)
    return pd.DatetimeIndex(sorted(dates))


def build_realised_vs_forecast(pred: pd.DataFrame, panel: pd.DataFrame) -> pd.DataFrame:
    """One row per (entity, origin month, horizon in {2q,4q}, metric in {rev,pat})
    where the forward target realised (finite target and known date).

    ``pred_*`` and ``target_*`` are both realised-style growth levels (the
    prediction is the training median/IQR mapping of the within-date rank
    score; see ``forecaster_targets`` for target/known-date definitions,
    where ``known_date`` is already the first usable session under the
    15:30 IST rule). ``pit_known_date`` re-applies ``pit_sessions`` to the
    stored known date. ``surprise = realised - predicted``.
    ``surprise_rank`` is the within-known-month (pit session month, per
    metric/horizon) average-rank percentile ``(rank - 0.5) / n`` in (0, 1);
    ``surprise_winsorized`` clips surprise to that known month's [1%, 99%]
    percentiles — both rules make the 1935x target outliers unable to dominate.
    """
    sessions = _sessions_for(panel)
    pred_w = pred.copy()
    pred_w["date"] = pd.to_datetime(pred_w["date"]).dt.normalize()
    pred_w["entity_id"] = pred_w["entity_id"].astype(str)
    frames = []
    for metric, horizon in SURPRISE_COMBOS:
        tgt = f"{metric}_{horizon}"
        known_col = _known_col(panel, tgt)
        base = panel[["date", "entity_id", _target_col(tgt), known_col]].copy()
        base["date"] = pd.to_datetime(base["date"]).dt.normalize()
        base["entity_id"] = base["entity_id"].astype(str)
        base = base.rename(columns={_target_col(tgt): "realised", known_col: "known_date"})
        want = [c for c in (f"pred_{tgt}", f"score_{tgt}", f"naive_{tgt}")
                if c in pred_w.columns]
        merged = base.merge(pred_w[["date", "entity_id"] + want].copy(),
                            on=["date", "entity_id"], how="inner")
        merged = merged[np.isfinite(pd.to_numeric(merged["realised"], errors="coerce")) \
            & pd.to_datetime(merged["known_date"], errors="coerce").notna()].copy()
        if not len(merged):
            continue
        merged["realised"] = pd.to_numeric(merged["realised"], errors="coerce")
        merged["known_date"] = pd.to_datetime(merged["known_date"], errors="coerce").dt.normalize()
        merged["pit_known_date"] = pit_sessions(
            merged["known_date"], sessions).astype("datetime64[ns]")
        for c in want:
            merged[c] = pd.to_numeric(merged[c], errors="coerce")
        merged["predicted"] = merged.get(f"pred_{tgt}", np.nan)
        merged["score"] = merged.get(f"score_{tgt}", np.nan)
        merged["naive"] = merged.get(f"naive_{tgt}", np.nan)
        merged["surprise"] = merged["realised"] - merged["predicted"]
        merged["horizon"] = horizon
        merged["metric"] = metric
        merged["origin_date"] = merged["date"]
        frames.append(merged)
    if not frames:
        return pd.DataFrame(columns=["entity_id", "origin_date", "horizon", "metric",
                                     "known_date", "pit_known_date", "realised",
                                     "predicted", "score", "naive", "surprise",
                                     "surprise_winsorized", "surprise_rank"])
    events = pd.concat(frames, ignore_index=True)
    known_month_src = events["pit_known_date"].where(events["pit_known_date"].notna(),
                                                     events["known_date"])
    events["_known_month"] = known_month_src.dt.year.astype(str) + "-" + \
        known_month_src.dt.month.astype(str).str.zfill(2)
    gcols = ["metric", "horizon", "_known_month"]
    events["surprise_rank"] = events.groupby(gcols, sort=False)["surprise"].transform(
        lambda s: (s.rank(method="average") - 0.5) / max(1, int(s.notna().sum())))
    def _wins(s):
        if s.notna().sum() < 2:
            return s
        lo, hi = np.nanpercentile(s.to_numpy(dtype=float), [1, 99])
        return s.clip(lo, hi)
    events["surprise_winsorized"] = events.groupby(gcols, sort=False)["surprise"].transform(_wins)
    events = events.drop(columns=["date", "_known_month"])
    cols = ["entity_id", "origin_date", "horizon", "metric", "known_date",
            "pit_known_date", "realised", "predicted", "score", "naive",
            "surprise", "surprise_winsorized", "surprise_rank"]
    return events[cols].sort_values(
        ["entity_id", "metric", "horizon", "pit_known_date", "origin_date"],
        kind="mergesort").reset_index(drop=True)


def build_surprise_panel(grid: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    """PIT monthly join: at month-end ``m`` the latest event (per metric/horizon)
    with ``pit_known_date <= m``. No event enters before its known date.

    Columns per combo: ``fc_surprise_<metric>_<h>`` (winsorized surprise),
    ``fc_surprise_rank_<metric>_<h>``, ``fc_surprise_age_days_<metric>_<h>``
    (``m - pit_known_date`` in days), plus ``fc_surprise_age_days`` = age of
    the most recent of the four latest events.
    """
    base = grid[["date", "entity_id"]].copy()
    base["date"] = pd.to_datetime(base["date"]).dt.normalize().astype("datetime64[ns]")
    base["entity_id"] = base["entity_id"].astype(str)
    base = base.sort_values(["date", "entity_id"], kind="mergesort").reset_index(drop=True)
    out = base.copy()
    pit_dates: dict[str, pd.Series] = {}
    for metric, horizon in SURPRISE_COMBOS:
        suffix = f"{metric}_{horizon}"
        ev = events[(events["metric"] == metric) & (events["horizon"] == horizon)
                    & events["pit_known_date"].notna()].copy()
        ev["pit_known_date"] = pd.to_datetime(
            ev["pit_known_date"]).dt.normalize().astype("datetime64[ns]")
        ev["entity_id"] = ev["entity_id"].astype(str)
        ev = ev.sort_values("pit_known_date", kind="mergesort")
        left = base.sort_values("date", kind="mergesort").reset_index(drop=True)
        joined = pd.merge_asof(left, ev, left_on="date", right_on="pit_known_date",
                               by="entity_id", direction="backward",
                               allow_exact_matches=True)
        joined = joined.sort_values(["date", "entity_id"], kind="mergesort")
        out[f"fc_surprise_{suffix}"] = joined["surprise_winsorized"].to_numpy()
        out[f"fc_surprise_rank_{suffix}"] = joined["surprise_rank"].to_numpy()
        ages = (joined["date"] - joined["pit_known_date"]).dt.days.astype(float)
        out[f"fc_surprise_age_days_{suffix}"] = ages.to_numpy()
        pit_dates[suffix] = joined["pit_known_date"].reset_index(drop=True)
    stacked = pd.concat(pit_dates.values(), axis=1)
    latest_pit = stacked.max(axis=1, skipna=True)
    out["fc_surprise_age_days"] = (out["date"] - latest_pit).dt.days.astype(float).to_numpy()
    out.loc[latest_pit.isna().to_numpy(), "fc_surprise_age_days"] = np.nan
    return out.sort_values(["date", "entity_id"], kind="mergesort").reset_index(drop=True)


def augment_predictions(pred: pd.DataFrame, panel: pd.DataFrame):
    """Revisions + surprise panel for a predictions frame: returns
    (pred_with_revisions, realised_vs_forecast events, surprise panel)."""
    with_revs = add_revisions(pred)
    events = build_realised_vs_forecast(pred, panel)
    surprise = build_surprise_panel(pred, events)
    return with_revs, events, surprise


def stripped_frame(pred_with_revs: pd.DataFrame, surprise_panel: pd.DataFrame) -> pd.DataFrame:
    """W3 stripped frame: date, entity_id, score_*, pred_* (6 targets each),
    rev1m_/rev3m_* revision columns, then fc_surprise_* columns. No target_*."""
    cols = (["date", "entity_id"]
            + [f"score_{t}" for t in TARGET_NAMES]
            + [f"score_{t}_smooth3" for t in TARGET_NAMES]
            + [f"pred_{t}" for t in TARGET_NAMES]
            + [f"rev1m_{c}" for c in REVISION_COLS]
            + [f"rev3m_{c}" for c in REVISION_COLS])
    have = [c for c in cols if c in pred_with_revs.columns]
    out = pred_with_revs[have].copy()
    fc_cols = [c for c in surprise_panel.columns if c.startswith("fc_surprise")]
    out = out.merge(surprise_panel[["date", "entity_id"] + fc_cols],
                    on=["date", "entity_id"], how="left")
    out = out.sort_values(["date", "entity_id"], kind="mergesort").reset_index(drop=True)
    assert not [c for c in out.columns if c.startswith("target_")]
    return out


def column_coverage(df: pd.DataFrame, cols, start: str = "2021-01-01",
                    end: str = "2026-01-01") -> dict:
    sub = df[(pd.to_datetime(df["date"]) >= start) & (pd.to_datetime(df["date"]) < end)]
    return {c: (float(pd.to_numeric(sub[c], errors="coerce").notna().mean())
                if c in sub.columns and len(sub) else float("nan")) for c in cols}


def gpu_averaging_comparison(pred_hgb: pd.DataFrame, pred_gpu: pd.DataFrame,
                             k: int = 50) -> dict:
    """Extra (non-selected) line: same-date agreement of the HGB/GPU average
    score with each learner alone, and HGB-vs-GPU directly (T-311 orchestrator note)."""
    score_cols = [f"score_{t}" for t in CORE_TARGETS]
    merged = pred_hgb[["date", "entity_id"] + score_cols].merge(
        pred_gpu[["date", "entity_id"] + score_cols], on=["date", "entity_id"],
        suffixes=("_hgb", "_gpu"), how="inner")
    avg = merged[["date", "entity_id"]].copy()
    hgb = merged[["date", "entity_id"]].copy()
    gpu = merged[["date", "entity_id"]].copy()
    for c in score_cols:
        avg[c] = 0.5 * (pd.to_numeric(merged[f"{c}_hgb"], errors="coerce")
                        + pd.to_numeric(merged[f"{c}_gpu"], errors="coerce"))
        hgb[c] = pd.to_numeric(merged[f"{c}_hgb"], errors="coerce")
        gpu[c] = pd.to_numeric(merged[f"{c}_gpu"], errors="coerce")
    def brief(a, b, col):
        r = cross_run_stability(a, b, col, k)
        return {p: {"mean_rho": v["mean_rho"], "mean_top_overlap": v["mean_top_overlap"],
                    "min_top_overlap": v["min_top_overlap"]}
                for p, v in r["periods"].items()}
    return {"k": int(k), "note": "non-selected extra line; averaging HGB and GPU scores",
            "periods": {c: {"hgb_vs_gpu": brief(hgb, gpu, c),
                            "avg_vs_hgb": brief(avg, hgb, c),
                            "avg_vs_gpu": brief(avg, gpu, c)} for c in score_cols}}


# --------------------------------------------------------------------------- #
# Grid evaluation and the pre-written selection rule
# --------------------------------------------------------------------------- #
def evaluate_predictions(pred: pd.DataFrame, k: int = 50) -> dict:
    scores = score_predictions(pred)
    def ic(period, tgt):
        sub = scores[(scores["period"] == period) & (scores["target"] == tgt)]
        return float(sub["model_rank_ic"].iloc[0]) if len(sub) else float("nan")
    row = {}
    for period in ("2021-2023", "2024-2025", "2026"):
        vals = [ic(period, t) for t in TARGET_NAMES]
        finite = [v for v in vals if np.isfinite(v)]
        row[f"mean_ic_{period}"] = float(np.mean(finite)) if finite else float("nan")
        for tgt in TARGET_NAMES:
            row[f"ic_{tgt}_{period}"] = ic(period, tgt)
    tops = {}
    for tgt in CORE_TARGETS:
        stab = rank_stability(pred, f"score_{tgt}", k)
        for period in ("2021-2023", "2024-2025", "2026"):
            p = stab["periods"][period]
            row[f"top50_{tgt}_{period}"] = p["mean_top_overlap"]
            row[f"rho_{tgt}_{period}"] = p["mean_rho"]
            row[f"bottom50_{tgt}_{period}"] = p["mean_bottom_overlap"]
        tops[tgt] = stab["periods"]["2021-2023"]["mean_top_overlap"]
    row["stability_top50_mean_2021-2023"] = float(np.mean(list(tops.values()))) \
        if tops else float("nan")
    return row


def choose_config(grid: pd.DataFrame, baseline_id: str = "baseline") -> str:
    """The T-311 rule (written in the doc before the grid): eligible on
    2021-2023 IC, then highest mean consecutive top-50 overlap of
    ``score_rev_4q`` + ``score_pat_4q``; ties (within 1e-12) to simpler."""
    need = {"config_id", "mean_ic_2021-2023", "ic_rev_4q_2021-2023",
            "ic_pat_4q_2021-2023", "stability_top50_mean_2021-2023", "complexity"}
    missing = need - set(grid.columns)
    if missing:
        raise ValueError(f"grid is missing columns {sorted(missing)}")
    base = grid[grid["config_id"] == baseline_id]
    if not len(base):
        raise ValueError(f"grid has no baseline row {baseline_id!r}")
    b = base.iloc[0]
    eligible = grid[
        (grid["mean_ic_2021-2023"] >= float(b["mean_ic_2021-2023"]) - 0.005)
        & (grid["ic_rev_4q_2021-2023"] >= float(b["ic_rev_4q_2021-2023"]) - 0.01)
        & (grid["ic_pat_4q_2021-2023"] >= float(b["ic_pat_4q_2021-2023"]) - 0.01)
    ].copy()
    if not len(eligible):
        return baseline_id
    best = float(eligible["stability_top50_mean_2021-2023"].max())
    tied = eligible[eligible["stability_top50_mean_2021-2023"] >= best - 1e-12]
    tied = tied.sort_values(["complexity"], kind="mergesort")
    return str(tied.iloc[0]["config_id"])


GRID_CONFIGS: list[dict] = [
    {"config_id": "baseline", "complexity": 0, "fit_kwargs": {}, "derive": None},
    {"config_id": "bag3", "complexity": 3, "fit_kwargs": {"n_seeds": 3}, "derive": None},
    {"config_id": "refit3", "complexity": 3, "fit_kwargs": {"refit_avg": 3}, "derive": None},
    {"config_id": "smooth3", "complexity": 3, "fit_kwargs": {"score_smooth": 3},
     "derive": ("baseline", 3)},
    {"config_id": "smooth6", "complexity": 6, "fit_kwargs": {"score_smooth": 6},
     "derive": ("baseline", 6)},
    {"config_id": "core", "complexity": 1, "fit_kwargs": {"core_only": True}, "derive": None},
    {"config_id": "core_smooth3", "complexity": 4,
     "fit_kwargs": {"core_only": True, "score_smooth": 3}, "derive": ("core", 3)},
    {"config_id": "monotone", "complexity": 1, "fit_kwargs": {"monotone": True},
     "derive": None},
    {"config_id": "refit3_smooth3", "complexity": 5,
     "fit_kwargs": {"refit_avg": 3, "score_smooth": 3}, "derive": ("refit3", 3)},
    {"config_id": "bag3_refit3", "complexity": 5,
     "fit_kwargs": {"n_seeds": 3, "refit_avg": 3}, "derive": None},
    {"config_id": "min_history", "complexity": 1, "fit_kwargs": {"min_history": True},
     "derive": "min_history"},
]


def _apply_min_history(pred: pd.DataFrame, panel: pd.DataFrame,
                       min_filed_quarters: int = 4, min_price_months: int = 12) -> pd.DataFrame:
    work = panel.reset_index(drop=True).copy()
    work["date"] = pd.to_datetime(work["date"]).dt.normalize()
    work["entity_id"] = work["entity_id"].astype(str)
    keep = _min_history_keep(work, min_filed_quarters, min_price_months)
    keep_map = {(pd.Timestamp(d), e): bool(k) for d, e, k in
                zip(work["date"], work["entity_id"], keep)}
    out = pred.copy()
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    mask = np.array([keep_map.get((pd.Timestamp(d), str(e)), True)
                     for d, e in zip(out["date"], out["entity_id"])])
    cols = [c for c in out.columns if c.startswith(("score_", "pred_"))]
    out.loc[~mask, cols] = np.nan
    return out


def _jsonable(value):
    if isinstance(value, float) and not np.isfinite(value):
        return None
    if isinstance(value, (np.floating, np.integer)):
        return _jsonable(value.item())
    if isinstance(value, (pd.Timestamp,)):
        return str(value)
    return value


def run_all(panel_path: Path, panel_1210_path: Path, panel_1208_path: Path,
            pred_1210_path: Path, pred_1208_path: Path, out_dir: Path,
            stripped_path: Path, workers: int = 4,
            do_decomposition: bool = True, gpu_pred_path: Path | None = None) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stripped_path = Path(stripped_path)
    stripped_path.parent.mkdir(parents=True, exist_ok=True)
    panel = pd.read_parquet(panel_path)
    print(f"[T-311] panel {panel_path} rows={len(panel)}", flush=True)
    preds: dict[str, pd.DataFrame] = {}
    grid_rows = []
    for cfg in GRID_CONFIGS:
        cid = cfg["config_id"]
        derive = cfg["derive"]
        if derive is None:
            print(f"[T-311] fit {cid} {cfg['fit_kwargs']}", flush=True)
            p, _log = fit_predict_expanding(panel, workers=workers, **cfg["fit_kwargs"])
            preds[cid] = p
            derived_from = ""
        elif derive == "min_history":
            p = _apply_min_history(preds["baseline"], panel)
            preds[cid] = p
            derived_from = "baseline"
        else:
            src, m = derive
            preds[cid] = smooth_scores(preds[src], m, TARGET_NAMES)
            derived_from = src
        print(f"[T-311] evaluate {cid}", flush=True)
        ev = evaluate_predictions(preds[cid])
        grid_rows.append({"config_id": cid, "complexity": cfg["complexity"],
                          "derived_from": derived_from, **ev})
    grid = pd.DataFrame(grid_rows)
    chosen_id = choose_config(grid)
    base = grid[grid["config_id"] == "baseline"].iloc[0]
    grid["eligible"] = (
        (grid["mean_ic_2021-2023"] >= float(base["mean_ic_2021-2023"]) - 0.005)
        & (grid["ic_rev_4q_2021-2023"] >= float(base["ic_rev_4q_2021-2023"]) - 0.01)
        & (grid["ic_pat_4q_2021-2023"] >= float(base["ic_pat_4q_2021-2023"]) - 0.01))
    grid["chosen"] = grid["config_id"] == chosen_id
    grid.to_csv(out_dir / "grid.csv", index=False)
    print(f"[T-311] chosen={chosen_id}", flush=True)
    print(grid[["config_id", "mean_ic_2021-2023", "stability_top50_mean_2021-2023",
                "eligible", "chosen"]].to_string(index=False), flush=True)
    chosen_cfg = next(c for c in GRID_CONFIGS if c["config_id"] == chosen_id)
    print(f"[T-311] rerun chosen end-to-end {chosen_cfg['fit_kwargs']}", flush=True)
    chosen_pred, fit_log = fit_predict_expanding(
        panel, workers=workers, **chosen_cfg["fit_kwargs"])
    # Derived-grid predictions must match the end-to-end chosen run.
    derived_pred = preds[chosen_id]
    score_cols = [c for c in derived_pred.columns if c.startswith(("score_", "pred_"))]
    diff = 0.0
    for c in score_cols:
        a = derived_pred.sort_values(["date", "entity_id"])[c].to_numpy(dtype=float)
        b = chosen_pred.sort_values(["date", "entity_id"])[c].to_numpy(dtype=float)
        ok = np.isfinite(a) & np.isfinite(b)
        if ok.any():
            diff = max(diff, float(np.max(np.abs(a[ok] - b[ok]))))
    print(f"[T-311] chosen derived-vs-rerun max abs score diff = {diff:.3e}", flush=True)
    chosen_pred = chosen_pred.sort_values(["date", "entity_id"]).reset_index(drop=True)
    print("[T-311] revisions + realised-vs-forecast surprise panel", flush=True)
    chosen_pred, events, surprise_panel = augment_predictions(chosen_pred, panel)
    rev_cols = [c for c in chosen_pred.columns if c.startswith(("rev1m_", "rev3m_"))]
    fc_cols = [c for c in surprise_panel.columns if c.startswith("fc_surprise")]
    coverage = {**column_coverage(chosen_pred, rev_cols),
                **column_coverage(surprise_panel, fc_cols)}
    for name, frame in (("realised_vs_forecast", events),
                        ("surprise_panel", surprise_panel)):
        tmp_ev = out_dir / f"{name}.tmp.parquet"
        frame.to_parquet(tmp_ev, index=False)
        os.replace(tmp_ev, out_dir / f"{name}.parquet")
    tmp = out_dir / "predictions.tmp.parquet"
    chosen_pred.to_parquet(tmp, index=False)
    os.replace(tmp, out_dir / "predictions.parquet")
    tmp = out_dir / "fit_log.tmp.parquet"
    fit_log.to_parquet(tmp, index=False)
    os.replace(tmp, out_dir / "fit_log.parquet")
    scores_df = score_predictions(chosen_pred)
    leak_rows = int((pd.to_datetime(fit_log["max_known_date"]) >= FIT_CUTOFF).sum()) \
        if len(fit_log) else 0
    report = {
        "ticket": "T-311", "chosen_config": chosen_id,
        "stabilisers": chosen_cfg["fit_kwargs"], "fit_cutoff": FIT_CUTOFF,
        "n_prediction_rows": int(len(chosen_pred)),
        "fit_log_rows": int(len(fit_log)),
        "fit_log_max_known_date": str(fit_log["max_known_date"].max()) if len(fit_log) else None,
        "leak_rows": leak_rows,
        "derived_vs_rerun_max_abs_diff": diff,
        "scores": [{k: _jsonable(v) for k, v in r.items()}
                   for r in scores_df.to_dict("records")],
    }
    tmp = out_dir / "score_report.tmp.json"
    tmp.write_text(json.dumps(report, indent=2), encoding="utf-8")
    os.replace(tmp, out_dir / "score_report.json")
    stability_report: dict = {
        "ticket": "T-311", "chosen_config": chosen_id, "baseline_config": "baseline",
        "baseline": {f"score_{t}": rank_stability(preds["baseline"], f"score_{t}")
                     for t in CORE_TARGETS},
        "chosen": {f"score_{t}": rank_stability(chosen_pred, f"score_{t}")
                   for t in CORE_TARGETS},
        "cross_run_12-08_vs_12-10": {},
        "refit_noise": {},
        "revisions_and_surprise": {
            "event_rows": int(len(events)),
            "coverage_2021_2025": coverage,
            "revision_cols": rev_cols, "fc_surprise_cols": fc_cols,
            "surprise_rule": "surprise_rank = within-known-month (pit session month, "
                             "per metric/horizon) average-rank percentile (rank-0.5)/n; "
                             "fc_surprise_* = surprise winsorized to that known month's "
                             "[1%,99%] percentiles; panel join = latest event with "
                             "pit_known_date <= month-end"},
        "gpu_averaging_extra": {}}
    if do_decomposition:
        print("[T-311] refit-noise decomposition", flush=True)
        stability_report["refit_noise"] = refit_noise_decomposition(panel)
        print("[T-311] feature-swap decomposition", flush=True)
        panel10 = pd.read_parquet(panel_1210_path)
        panel08 = pd.read_parquet(panel_1208_path)
        pred10 = pd.read_parquet(pred_1210_path)
        pred08 = pd.read_parquet(pred_1208_path)
        stability_report["feature_swap"] = feature_swap_decomposition(
            panel10, panel08, pred10, pred08)
        stability_report["cross_run_12-08_vs_12-10"] = {
            f"score_{t}": cross_run_stability(pred08, pred10, f"score_{t}")
            for t in CORE_TARGETS}
        if gpu_pred_path is not None and Path(gpu_pred_path).exists():
            print("[T-311] GPU averaging comparison (extra, non-selected)", flush=True)
            stability_report["gpu_averaging_extra"] = gpu_averaging_comparison(
                pred10, pd.read_parquet(gpu_pred_path))
    tmp = out_dir / "stability_report.tmp.json"
    tmp.write_text(json.dumps(stability_report, indent=2, default=_jsonable),
                   encoding="utf-8")
    os.replace(tmp, out_dir / "stability_report.json")
    stripped = stripped_frame(chosen_pred, surprise_panel)
    tmp = stripped_path.with_suffix(".tmp.parquet")
    stripped.to_parquet(tmp, index=False)
    os.replace(tmp, stripped_path)
    print(f"[T-311] wrote {out_dir} and {stripped_path} leak_rows={leak_rows}", flush=True)
    return {"chosen_config": chosen_id, "leak_rows": leak_rows,
            "n_rows": int(len(chosen_pred)), "out_dir": str(out_dir)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="T-311 forecaster stability, grid and chosen run")
    ap.add_argument("--panel", default=None)
    ap.add_argument("--panel-12-10", default=None)
    ap.add_argument("--panel-12-08", default=None)
    ap.add_argument("--pred-12-10", default=None)
    ap.add_argument("--pred-12-08", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--stripped", default="D:/RealityEngine/w3/features/forecaster_scores_stable_truth_2026-12-11.parquet")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--skip-decomposition", action="store_true")
    ap.add_argument("--gpu-pred", default=None,
                    help="optional GPU-run predictions for the non-selected averaging line")
    ap.add_argument("--add-smooth3", action="store_true",
                    help="T-311 follow-up: add score_*_smooth3 extra columns to the "
                         "existing predictions.parquet in --out-dir (and the --stripped "
                         "W3 file), rewrite atomically, no refit; requires --out-dir")
    args = ap.parse_args(argv)
    if args.add_smooth3:
        if not args.out_dir:
            ap.error("--add-smooth3 requires --out-dir")
        result = add_smooth3_to_outputs(Path(args.out_dir), Path(args.stripped))
        print(json.dumps(result, indent=2))
        return 0
    missing = [flag for flag, val in (
        ("--panel", args.panel), ("--panel-12-10", args.panel_12_10),
        ("--panel-12-08", args.panel_12_08), ("--pred-12-10", args.pred_12_10),
        ("--pred-12-08", args.pred_12_08), ("--out-dir", args.out_dir)) if not val]
    if missing:
        ap.error("missing required argument(s): " + ", ".join(missing))
    result = run_all(Path(args.panel), Path(args.panel_12_10), Path(args.panel_12_08),
                     Path(args.pred_12_10), Path(args.pred_12_08), Path(args.out_dir),
                     Path(args.stripped), workers=args.workers,
                     do_decomposition=not args.skip_decomposition,
                     gpu_pred_path=Path(args.gpu_pred) if args.gpu_pred else None)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
