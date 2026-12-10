"""T-311 synthetic tests: rank stability, churn decomposition, stabilisers."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.forecaster_stability import (
    choose_config,
    cross_run_stability,
    feature_swap_decomposition,
    rank_stability,
    refit_noise_decomposition,
)
from reality_engine.research.growth_forecaster import (
    smooth_scores,
    fit_predict_expanding,
)

FEATURES = (
    "ttm_rev_yoy", "ttm_pat_yoy_rec", "mom_12_1",
    "ins_buy_val_mcap_3m", "order_win_count_3m", "promoter_pct",
)


def _panel(start="2021-01-31", n_months=18, n_ent=30, seed=7):
    rng = np.random.default_rng(seed)
    dates = pd.period_range(pd.Timestamp(start).date(), periods=n_months, freq="M") \
        .to_timestamp(how="end").normalize()
    quality = rng.normal(0, 1, n_ent)
    rows = []
    for t in dates:
        for e in range(n_ent):
            feat = {c: quality[e] + rng.normal(0, 0.4) for c in FEATURES}
            row = {
                "date": t, "entity_id": f"E{e:03d}",
                "sector": f"Sector{e % 4}",
                "size_bucket": ["Large", "Mid", "Small", "Micro"][e % 4],
                "period_end": t - pd.Timedelta(days=30),
                **feat,
                "known_date_2q": t + pd.Timedelta(days=60),
                "known_date_4q": t + pd.Timedelta(days=120),
                "known_date_8q": t + pd.Timedelta(days=240),
            }
            for tgt, scale in (("rev_2q", 0.3), ("rev_4q", 0.5), ("rev_8q", 0.8),
                               ("pat_2q", 0.4), ("pat_4q", 0.6), ("pat_8q", 0.9)):
                row[f"target_{tgt}"] = 0.2 * quality[e] * scale + rng.normal(0, 0.05)
                row[f"naive_{tgt}"] = feat["ttm_rev_yoy"] if tgt.startswith("rev") \
                    else feat["ttm_pat_yoy_rec"]
            rows.append(row)
    return pd.DataFrame(rows).sort_values(["date", "entity_id"]).reset_index(drop=True)


def _pred(dates, score_fn):
    rows = []
    for t in dates:
        for e in range(10):
            rows.append({"date": pd.Timestamp(t), "entity_id": f"E{e:02d}",
                         "score_rev_4q": score_fn(pd.Timestamp(t), e)})
    return pd.DataFrame(rows)


def test_rank_stability_perfect_and_reversed():
    same = _pred(["2021-01-31", "2021-02-28", "2021-03-31"], lambda t, e: float(e))
    r = rank_stability(same, "score_rev_4q", k=3)
    p = r["periods"]["2021-2023"]
    assert p["mean_rho"] == pytest.approx(1.0)
    assert p["mean_top_overlap"] == pytest.approx(1.0)
    assert p["mean_bottom_overlap"] == pytest.approx(1.0)
    assert p["n_pairs"] == 2
    rev = _pred(["2021-01-31", "2021-02-28"], lambda t, e: float(e) if t.month == 1 else float(-e))
    r2 = rank_stability(rev, "score_rev_4q", k=3)
    pair = r2["pairs"][0]
    assert pair["rho"] == pytest.approx(-1.0)
    assert pair["top_overlap"] == pytest.approx(0.0)
    assert pair["bottom_overlap"] == pytest.approx(0.0)


def test_rank_stability_period_by_later_date():
    pred = _pred(["2023-12-31", "2024-01-31"], lambda t, e: float(e))
    r = rank_stability(pred, "score_rev_4q", k=3)
    assert r["pairs"][0]["period"] == "2024-2025"
    assert r["periods"]["2024-2025"]["n_pairs"] == 1
    assert r["periods"]["2021-2023"]["n_pairs"] == 0


def test_cross_run_stability_same_date():
    a = _pred(["2021-01-31", "2021-02-28"], lambda t, e: float(e))
    b = _pred(["2021-01-31", "2021-02-28"], lambda t, e: float(e))
    r = cross_run_stability(a, b, "score_rev_4q", k=3)
    assert r["periods"]["2021-2023"]["mean_rho"] == pytest.approx(1.0)
    assert r["periods"]["2021-2023"]["mean_top_overlap"] == pytest.approx(1.0)
    c = _pred(["2021-01-31", "2021-02-28"], lambda t, e: float(-e))
    r2 = cross_run_stability(a, c, "score_rev_4q", k=3)
    assert r2["periods"]["2021-2023"]["mean_rho"] == pytest.approx(-1.0)
    assert r2["periods"]["2021-2023"]["min_top_overlap"] == pytest.approx(0.0)


def test_choose_config_rule_and_tie_to_simpler():
    grid = pd.DataFrame([
        {"config_id": "baseline", "mean_ic_2021-2023": 0.300,
         "ic_rev_4q_2021-2023": 0.300, "ic_pat_4q_2021-2023": 0.300,
         "stability_top50_mean_2021-2023": 0.50, "complexity": 0},
        {"config_id": "flashy", "mean_ic_2021-2023": 0.296,
         "ic_rev_4q_2021-2023": 0.295, "ic_pat_4q_2021-2023": 0.295,
         "stability_top50_mean_2021-2023": 0.80, "complexity": 6},
        {"config_id": "simple", "mean_ic_2021-2023": 0.297,
         "ic_rev_4q_2021-2023": 0.292, "ic_pat_4q_2021-2023": 0.290,
         "stability_top50_mean_2021-2023": 0.80, "complexity": 1},
        {"config_id": "ineligible", "mean_ic_2021-2023": 0.290,
         "ic_rev_4q_2021-2023": 0.300, "ic_pat_4q_2021-2023": 0.300,
         "stability_top50_mean_2021-2023": 0.99, "complexity": 1},
        {"config_id": "rev_drop", "mean_ic_2021-2023": 0.299,
         "ic_rev_4q_2021-2023": 0.285, "ic_pat_4q_2021-2023": 0.300,
         "stability_top50_mean_2021-2023": 0.95, "complexity": 1},
    ])
    assert choose_config(grid) == "simple"


def test_smooth_scores_hand_fixture():
    out = pd.DataFrame({
        "date": pd.to_datetime(["2021-01-31", "2021-02-28", "2021-03-31"] * 2),
        "entity_id": ["A", "A", "A", "B", "B", "B"],
        "score_rev_4q": [0.0, 1.0, np.nan, 3.0, 5.0, 7.0],
    })
    smoothed = smooth_scores(out, 3, targets=("rev_4q",))
    a = smoothed[smoothed["entity_id"] == "A"].sort_values("date")["score_rev_4q"].tolist()
    b = smoothed[smoothed["entity_id"] == "B"].sort_values("date")["score_rev_4q"].tolist()
    assert a[0] == pytest.approx(0.0) and a[1] == pytest.approx(0.5)
    assert np.isnan(a[2])
    assert b == pytest.approx([3.0, 4.0, 5.0])
    assert smooth_scores(out, 1).equals(out) or \
        smooth_scores(out, 1)["score_rev_4q"].tolist() == out["score_rev_4q"].tolist()


def test_default_path_identical_to_explicit_defaults():
    df = _panel(n_months=14, n_ent=24)
    p1, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50, workers=1)
    p2, _ = fit_predict_expanding(
        df, start_date="2021-06-01", min_train=50, workers=1,
        n_seeds=1, refit_avg=1, score_smooth=1, monotone=False,
        min_history=False, core_only=False)
    cols = [c for c in p1.columns if c.startswith(("score_", "pred_"))]
    for c in cols:
        assert np.allclose(p1[c].to_numpy(), p2[c].to_numpy(), atol=0, equal_nan=True)


def test_stabilisers_run_and_no_leak():
    df = _panel(n_months=14, n_ent=24)
    for kwargs in ({"n_seeds": 2}, {"refit_avg": 2}, {"monotone": True},
                   {"score_smooth": 3}, {"core_only": True}):
        preds, fit_log = fit_predict_expanding(
            df, start_date="2021-06-01", min_train=50, workers=1, **kwargs)
        assert preds["score_rev_4q"].notna().any(), kwargs
        assert (pd.to_datetime(fit_log["max_known_date"]).dropna() < "2026-01-01").all()


def test_core_only_ignores_non_core_features():
    df = _panel(n_months=14, n_ent=24)
    base, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50,
                                    workers=1, core_only=True)
    attacked = df.copy()
    attacked["ins_buy_val_mcap_3m"] = 999.0
    attacked["order_win_count_3m"] = -999.0
    redo, _ = fit_predict_expanding(attacked, start_date="2021-06-01", min_train=50,
                                    workers=1, core_only=True)
    cols = [c for c in base.columns if c.startswith(("score_", "pred_"))]
    for c in cols:
        assert np.allclose(base[c].to_numpy(), redo[c].to_numpy(),
                           atol=1e-9, equal_nan=True)


def test_min_history_masks_new_entity():
    df = _panel(n_months=18, n_ent=24)
    late = df[~((df["entity_id"] == "E000") & (df["date"] < "2022-06-30"))] \
        .reset_index(drop=True)
    preds, _ = fit_predict_expanding(late, start_date="2021-06-01", min_train=50,
                                     workers=1, min_history=True)
    newcomer = preds[(preds["entity_id"] == "E000") & (preds["date"] >= "2022-06-30")]
    assert len(newcomer) > 0
    assert newcomer["score_rev_4q"].isna().all()
    veteran = preds[(preds["entity_id"] == "E001") & (preds["date"] >= "2022-06-30")]
    assert veteran["score_rev_4q"].notna().any()


def test_bagging_sparse_column_does_not_crash():
    # A feature finite on only a few training rows can become single-valued
    # in an 80% subsample; bagging must refilter columns per seed (T-311 run fix).
    df = _panel(n_months=14, n_ent=24)
    df["ins_buy_val_mcap_3m"] = np.nan
    df.loc[df.index[::120], "ins_buy_val_mcap_3m"] = 1.0
    preds, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50,
                                     workers=1, n_seeds=3)
    assert preds["score_rev_4q"].notna().any()


def test_refit_noise_decomposition_small_panel():
    df = _panel(n_months=16, n_ent=24)
    out = refit_noise_decomposition(df, targets=("rev_4q",), start="2021-06-01",
                                    end="2022-04-30", k=5, min_train=50)
    rows = out["targets"]["rev_4q"]["rows"]
    assert len(rows) >= 8
    summ = out["targets"]["rev_4q"]["periods"]["2021-2023"]
    assert summ["n_months"] >= 8
    assert np.isfinite(summ["mean_model_top_overlap"])
    assert np.isfinite(summ["refit_noise_share_top"])


def test_feature_swap_decomposition_small_panel():
    df = _panel(n_months=16, n_ent=24)
    old = df.copy()
    old.loc[old["entity_id"].isin(["E000", "E001", "E002"]), "mom_12_1"] = (
        old.loc[old["entity_id"].isin(["E000", "E001", "E002"]), "mom_12_1"] * -3.0)
    pred_new, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50, workers=1)
    pred_old, _ = fit_predict_expanding(old, start_date="2021-06-01", min_train=50, workers=1)
    t = pd.Timestamp("2022-03-31")
    out = feature_swap_decomposition(df, old, pred_new, pred_old, fit_dates=(str(t.date()),),
                                     targets=("rev_4q",), k=5, min_train=50)
    groups = {r["group"] for r in out["rows"]}
    assert "price_momentum" in groups
    assert "__targets__" in groups
    assert len(out["top_movers_rev_4q"][str(t.date())]) >= 1
