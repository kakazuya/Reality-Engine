"""T-281 synthetic tests for the W2 expanding-window growth forecaster."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.growth_forecaster import (
    ALL_SOURCES,
    fit_predict_expanding,
    prepare_feature_matrix,
    score_predictions,
)
from reality_engine.research.forecaster_targets import TARGET_NAMES

FEATURES = (
    "ttm_rev_yoy",            # results_history_surprises
    "ttm_pat_yoy_rec",        # results_history_surprises
    "mom_12_1",               # price_momentum
    "ins_buy_val_mcap_3m",    # insider_buying
    "order_win_count_3m",     # order_wins
    "promoter_pct",           # promoter_selling
)


def _panel(start="2020-01-31", n_months=24, n_ent=30, seed=7, known8_days=240):
    rng = np.random.default_rng(seed)
    dates = pd.period_range(pd.Timestamp(start).date(), periods=n_months, freq="M") \
        .to_timestamp(how="end").normalize()
    quality = rng.normal(0, 1, n_ent)
    rows = []
    for t in dates:
        for e in range(n_ent):
            feat = {c: quality[e] + rng.normal(0, 0.4) for c in FEATURES}
            feat["ttm_rev_yoy"] = quality[e] + rng.normal(0, 0.3)
            row = {
                "date": t, "entity_id": f"E{e:03d}",
                "sector": f"Sector{e % 4}", "size_bucket": ["Large", "Mid", "Small", "Micro"][e % 4],
                **feat,
                "known_date_2q": t + pd.Timedelta(days=60),
                "known_date_4q": t + pd.Timedelta(days=120),
                "known_date_8q": t + pd.Timedelta(days=known8_days),
            }
            for tgt, scale in (("rev_2q", 0.3), ("rev_4q", 0.5), ("rev_8q", 0.8),
                               ("pat_2q", 0.4), ("pat_4q", 0.6), ("pat_8q", 0.9)):
                row[f"target_{tgt}"] = 0.2 * quality[e] * scale + rng.normal(0, 0.05)
                row[f"naive_{tgt}"] = feat["ttm_rev_yoy"] if tgt.startswith("rev") \
                    else feat["ttm_pat_yoy_rec"]
            rows.append(row)
    return pd.DataFrame(rows).sort_values(["date", "entity_id"]).reset_index(drop=True)


def test_prepare_ranks_within_date_and_nan_preserved():
    df = pd.DataFrame({
        "date": pd.to_datetime(["2021-01-31"] * 3 + ["2021-02-28"] * 3),
        "sector": ["A", "B", "C"] * 2,
        "size_bucket": ["Large", "Mid", "Micro"] * 2,
        "ttm_rev_yoy": [0.0, 10.0, np.nan, 100.0, 200.0, np.nan],
        "mom_12_1": [5.0, 5.0, 5.0, 9.0, 9.0, 9.0],
    })
    X, names = prepare_feature_matrix(df)
    first, second = X[:3], X[3:]
    i = names.index("ttm_rev_yoy")
    assert np.isnan(first[2, i]) and np.isnan(second[2, i])
    # Same within-date ordering at both dates despite 100x scale change.
    assert first[0, i] == pytest.approx(second[0, i])
    assert first[1, i] == pytest.approx(second[1, i])
    assert -0.5 <= first[1, i] <= 0.5
    assert names[-2:] == ["sector_code", "size_code"]


def test_exclude_sources_drops_only_that_source():
    df = _panel(n_months=3, n_ent=10)
    X, names = prepare_feature_matrix(df, exclude_sources={"insider_buying"})
    assert "ins_buy_val_mcap_3m" not in names
    assert "ttm_rev_yoy" in names and "mom_12_1" in names
    dropped = set(ALL_SOURCES["insider_buying"])
    assert not (dropped & set(names))
    X_full, names_full = prepare_feature_matrix(df)
    assert X_full.shape[1] == X.shape[1] + len(dropped & set(df.columns))


def test_no_2026_leak_when_predicting_late_2026():
    df = _panel(start="2025-01-31", n_months=23, n_ent=30)  # .. 2026-11
    preds, fit_log = fit_predict_expanding(df, start_date="2025-06-01", min_train=50)
    assert preds["date"].max() == pd.Timestamp("2026-11-30")
    assert (pd.to_datetime(fit_log["max_known_date"]).dropna() < "2026-01-01").all()
    known_ok = fit_log.dropna(subset=["max_known_date"])
    assert (known_ok["max_known_date"] <= known_ok["date"]).all()
    nov = fit_log[fit_log["date"] == "2026-11-30"]
    assert len(nov) == len(TARGET_NAMES)
    assert nov["max_known_date"].max() < pd.Timestamp("2026-01-01")


def test_pit_future_targets_do_not_change_past_predictions():
    df = _panel(start="2021-01-31", n_months=18, n_ent=30)
    t0 = pd.Timestamp("2021-09-30")
    base, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50)
    attacked = df.copy()
    rng = np.random.default_rng(99)
    for h in ("2q", "4q", "8q"):
        future = attacked["known_date_" + h] > t0
        attacked.loc[future, f"target_rev_{h}"] = rng.normal(50, 10, int(future.sum()))
        attacked.loc[future, f"target_pat_{h}"] = rng.normal(-50, 10, int(future.sum()))
    future_rows = attacked["date"] > t0
    for c in FEATURES:
        attacked.loc[future_rows, c] = rng.normal(100, 5, int(future_rows.sum()))
    redo, _ = fit_predict_expanding(attacked, start_date="2021-06-01", min_train=50)
    a = base[base["date"] == t0].sort_values("entity_id").reset_index(drop=True)
    b = redo[redo["date"] == t0].sort_values("entity_id").reset_index(drop=True)
    for tgt in TARGET_NAMES:
        assert np.allclose(a[f"score_{tgt}"].to_numpy(), b[f"score_{tgt}"].to_numpy(),
                           atol=1e-9, equal_nan=True)


def test_fallback_to_4q_when_8q_train_too_small():
    df = _panel(start="2021-01-31", n_months=24, n_ent=30, known8_days=420)
    preds, fit_log = fit_predict_expanding(df, start_date="2021-01-01", min_train=50)
    t = pd.Timestamp("2021-08-31")
    row = fit_log[(fit_log["date"] == t) & (fit_log["target"] == "rev_8q")].iloc[0]
    assert row["is_fallback"] is True or bool(row["is_fallback"])
    at_t = preds[preds["date"] == t].sort_values("entity_id")
    assert np.allclose(at_t["score_rev_8q"].to_numpy(), at_t["score_rev_4q"].to_numpy(),
                       atol=1e-9)
    row4 = fit_log[(fit_log["date"] == t) & (fit_log["target"] == "rev_4q")].iloc[0]
    assert not bool(row4["is_fallback"])


def test_determinism_and_workers_parity():
    df = _panel(start="2021-01-31", n_months=18, n_ent=30)
    p1, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50, workers=1)
    p2, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50, workers=1)
    p2w, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50, workers=2)
    cols = [c for c in p1.columns if c.startswith(("score_", "pred_"))]
    for c in cols:
        assert np.allclose(p1[c].to_numpy(), p2[c].to_numpy(), atol=1e-9, equal_nan=True)
        assert np.allclose(p1[c].to_numpy(), p2w[c].to_numpy(), atol=1e-6, equal_nan=True)


def test_constant_feature_column_does_not_crash_fit():
    df = _panel(start="2021-01-31", n_months=14, n_ent=30)
    df["mom_6_1"] = 3.14  # constant raw -> constant ranked column (HGB binning guard)
    preds, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50)
    assert preds["score_rev_4q"].notna().any()


def test_scoring_math_hand_fixture():
    realized = np.arange(20, dtype=float) - 9.5  # -9.5..9.5, median 0
    rows = []
    for t in (pd.Timestamp("2021-01-31"), pd.Timestamp("2021-02-28")):
        for e in range(20):
            row = {"date": t, "entity_id": f"E{e:02d}"}
            for tgt in TARGET_NAMES:
                row[f"target_{tgt}"] = realized[e]
                row[f"score_{tgt}"] = realized[e]          # perfect ranking
                row[f"pred_{tgt}"] = realized[e]
                row[f"naive_{tgt}"] = -realized[e]          # perfectly wrong
            rows.append(row)
    scores = score_predictions(pd.DataFrame(rows))
    r = scores[(scores["period"] == "2021-2023")
               & (scores["target"] == "rev_2q")].iloc[0]
    assert r["n_months"] == 2
    assert r["model_rank_ic"] == pytest.approx(1.0)
    assert r["naive_rank_ic"] == pytest.approx(-1.0)
    assert r["delta_ic"] == pytest.approx(2.0)
    assert bool(r["beats_naive_ic"]) is True
    assert r["model_pct_pos_months"] == pytest.approx(1.0)
    assert r["model_q5_hit_med"] == pytest.approx(1.0)
    assert r["naive_q5_hit_med"] == pytest.approx(0.0)
    assert r["delta_q5_hit"] == pytest.approx(1.0)
    assert r["model_q1_hit_med"] == pytest.approx(1.0)
    assert r["naive_q1_hit_med"] == pytest.approx(0.0)
    assert r["delta_q1_hit"] == pytest.approx(1.0)
    assert r["model_q5_hit_pos"] == pytest.approx(1.0)
    assert r["model_q1_hit_neg"] == pytest.approx(1.0)
    # Winsorized spread, recomputed by hand from the fixture values.
    lo, hi = np.quantile(realized, [0.01, 0.99])
    wins = np.clip(realized, lo, hi)
    expected_spread = float(wins[-4:].mean() - wins[:4].mean())
    assert r["model_q5_q1_spread"] == pytest.approx(expected_spread)
    assert r["model_q5_q1_median_spread"] == pytest.approx(
        float(np.median(realized[-4:]) - np.median(realized[:4])))
    empty = scores[(scores["period"] == "2024-2025")
                   & (scores["target"] == "rev_2q")].iloc[0]
    assert empty["n_months"] == 0
