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
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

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
    for fit_date in fit_dates:
        t = pd.Timestamp(fit_date)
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
            do_decomposition: bool = True) -> dict:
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
        "refit_noise": {}}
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
    tmp = out_dir / "stability_report.tmp.json"
    tmp.write_text(json.dumps(stability_report, indent=2, default=_jsonable),
                   encoding="utf-8")
    os.replace(tmp, out_dir / "stability_report.json")
    stripped_cols = (["date", "entity_id"]
                     + [f"score_{t}" for t in TARGET_NAMES]
                     + [f"pred_{t}" for t in TARGET_NAMES])
    stripped = chosen_pred[stripped_cols].copy()
    tmp = stripped_path.with_suffix(".tmp.parquet")
    stripped.to_parquet(tmp, index=False)
    os.replace(tmp, stripped_path)
    print(f"[T-311] wrote {out_dir} and {stripped_path} leak_rows={leak_rows}", flush=True)
    return {"chosen_config": chosen_id, "leak_rows": leak_rows,
            "n_rows": int(len(chosen_pred)), "out_dir": str(out_dir)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="T-311 forecaster stability, grid and chosen run")
    ap.add_argument("--panel", required=True)
    ap.add_argument("--panel-12-10", required=True)
    ap.add_argument("--panel-12-08", required=True)
    ap.add_argument("--pred-12-10", required=True)
    ap.add_argument("--pred-12-08", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--stripped", default="D:/RealityEngine/w3/features/forecaster_scores_stable_truth_2026-12-11.parquet")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--skip-decomposition", action="store_true")
    args = ap.parse_args(argv)
    result = run_all(Path(args.panel), Path(args.panel_12_10), Path(args.panel_12_08),
                     Path(args.pred_12_10), Path(args.pred_12_08), Path(args.out_dir),
                     Path(args.stripped), workers=args.workers,
                     do_decomposition=not args.skip_decomposition)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
