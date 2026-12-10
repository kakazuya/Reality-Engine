"""T-311 synthetic tests: rank stability, churn decomposition, stabilisers."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.forecaster_stability import (
    REVISION_COLS,
    SMOOTH3_COLS,
    add_revisions,
    add_smooth3_scores,
    build_realised_vs_forecast,
    build_surprise_panel,
    choose_config,
    cross_run_stability,
    feature_swap_decomposition,
    rank_stability,
    refit_noise_decomposition,
    stripped_frame,
)
from reality_engine.research.forecaster_stability import (
    main as forecaster_stability_main,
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


def test_revisions_gap_and_past_only():
    dates = pd.to_datetime(["2021-01-31", "2021-02-28", "2021-04-30", "2021-05-31"])
    rows = []
    for e, base in (("A", 1.0), ("B", 10.0)):
        for t in dates:
            rows.append({"date": t, "entity_id": e, "pred_rev_4q": base + t.month})
    pred = pd.DataFrame(rows)
    out = add_revisions(pred, cols=("pred_rev_4q",))
    a = out[out["entity_id"] == "A"].sort_values("date")
    rev1 = a["rev1m_pred_rev_4q"].tolist()
    assert rev1[0] != rev1[0]  # NaN first row (no earlier row)
    assert rev1[1] == pytest.approx(1.0)
    assert rev1[2] != rev1[2]  # March missing -> gap -> NaN
    assert rev1[3] == pytest.approx(1.0)
    # Past-only: changing a future row's value must not change earlier revisions.
    attacked = pred.copy()
    attacked.loc[(attacked["entity_id"] == "A") & (attacked["date"] == "2021-05-31"),
                 "pred_rev_4q"] = 999.0
    out2 = add_revisions(attacked, cols=("pred_rev_4q",))
    early = out2[(out2["entity_id"] == "A") & (out2["date"] <= "2021-02-28")]
    assert early.sort_values("date")["rev1m_pred_rev_4q"].tolist()[1] == pytest.approx(1.0)
    assert out2[(out2["entity_id"] == "A") & (out2["date"] == "2021-05-31")] \
        .iloc[0]["rev1m_pred_rev_4q"] == pytest.approx(999.0 - 5.0)


def _surprise_fixture():
    months = pd.to_datetime(["2021-01-31", "2021-02-28", "2021-03-31", "2021-04-30"])
    pred_rows, panel_rows = [], []
    realised = {"A": 0.5, "B": 0.1}
    for e in ("A", "B"):
        for t in months:
            row = {"date": t, "entity_id": e}
            prow = {"date": t, "entity_id": e,
                    "target_rev_4q": np.nan, "known_date_4q": pd.NaT,
                    "known_date_2q": pd.NaT, "target_rev_2q": np.nan,
                    "target_pat_2q": np.nan, "target_pat_4q": np.nan,
                    "known_date_8q": pd.NaT, "target_rev_8q": np.nan,
                    "target_pat_8q": np.nan}
            for tgt in ("rev_2q", "rev_4q", "pat_2q", "pat_4q", "rev_8q", "pat_8q"):
                prow[f"pred_{tgt}"] = 0.2
                prow[f"score_{tgt}"] = 0.1
                prow[f"naive_{tgt}"] = 0.0
            if e == "A" and t == pd.Timestamp("2021-01-31"):
                prow["target_rev_4q"] = realised[e]
                prow["known_date_4q"] = pd.Timestamp("2021-03-15")
            if e == "B" and t == pd.Timestamp("2021-01-31"):
                prow["target_rev_4q"] = realised[e]
                prow["known_date_4q"] = pd.Timestamp("2021-03-16")
            panel_rows.append(prow)
            pred_rows.append(row | {k: v for k, v in prow.items()
                                    if k.startswith(("pred_", "score_", "naive_"))})
    return pd.DataFrame(pred_rows), pd.DataFrame(panel_rows)


def test_surprise_panel_pit_and_rank():
    pred, panel = _surprise_fixture()
    events = build_realised_vs_forecast(pred, panel)
    ev = events[(events["metric"] == "rev") & (events["horizon"] == "4q")]
    assert len(ev) == 2
    a = ev[ev["entity_id"] == "A"].iloc[0]
    assert a["surprise"] == pytest.approx(0.3)
    assert a["surprise_rank"] == pytest.approx(0.75)  # rank 2 of 2 in known month
    panel_out = build_surprise_panel(pred, events)
    feb = panel_out[(panel_out["entity_id"] == "A")
                    & (panel_out["date"] == "2021-02-28")].iloc[0]
    assert pd.isna(feb["fc_surprise_rev_4q"])  # known 2021-03-15: invisible in Feb
    mar = panel_out[(panel_out["entity_id"] == "A")
                    & (panel_out["date"] == "2021-03-31")].iloc[0]
    assert mar["fc_surprise_rev_4q"] == pytest.approx(0.296)  # winsorized at known-month q99
    assert mar["fc_surprise_age_days_rev_4q"] == 16.0
    assert mar["fc_surprise_age_days"] == 16.0


def test_surprise_winsorises_outlier():
    pred, panel = _surprise_fixture()
    # Add a huge realised outlier in the same known month for entity A origin Feb.
    pred2 = pred
    panel2 = panel.copy()
    idx = panel2[(panel2["entity_id"] == "A") & (panel2["date"] == "2021-02-28")].index[0]
    panel2.loc[idx, "target_rev_4q"] = 1935.0
    panel2.loc[idx, "known_date_4q"] = pd.Timestamp("2021-03-20")
    events = build_realised_vs_forecast(pred2, panel2)
    ev = events[(events["metric"] == "rev") & (events["horizon"] == "4q")]
    tuned = build_surprise_panel(pred2, events)
    mar = tuned[(tuned["entity_id"] == "A") & (tuned["date"] == "2021-03-31")].iloc[0]
    assert mar["fc_surprise_rev_4q"] < 1934.8  # winsorized below the raw outlier
    assert mar["fc_surprise_rank_rev_4q"] == pytest.approx(2.5 / 3.0)


def test_stripped_frame_has_no_targets_and_revisions():
    pred, panel = _surprise_fixture()
    for tgt in ("rev_2q", "rev_4q", "rev_8q", "pat_2q", "pat_4q", "pat_8q"):
        pred[f"score_{tgt}"] = 0.1
        pred[f"pred_{tgt}"] = 0.2
    with_revs = add_revisions(pred)
    events = build_realised_vs_forecast(pred, panel)
    surprise = build_surprise_panel(pred, events)
    stripped = stripped_frame(with_revs, surprise)
    assert not [c for c in stripped.columns if c.startswith("target_")]
    for c in REVISION_COLS:
        assert f"rev1m_{c}" in stripped.columns and f"rev3m_{c}" in stripped.columns
    assert "fc_surprise_rev_4q" in stripped.columns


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


def _smooth3_fixture():
    dates = pd.to_datetime(["2021-01-31", "2021-02-28", "2021-03-31",
                            "2021-05-31", "2021-06-30"])
    series = {
        "A": [0.0, 3.0, 6.0, 12.0, 15.0],          # April missing
        "B": [10.0, np.nan, 20.0, 30.0, 40.0],     # Feb score NaN
        "C": [np.nan, np.nan, 100.0, np.nan, 200.0],  # sparse
    }
    rows = []
    for e, vals in series.items():
        for t, v in zip(dates, vals):
            if e == "C" and t not in (dates[2], dates[4]):
                continue
            rows.append({"date": t, "entity_id": e, "score_rev_4q": v,
                         "pred_rev_4q": v * 2.0})
    return pd.DataFrame(rows)


def _smooth3_at(out, entity, date, col="score_rev_4q_smooth3"):
    sub = out[(out["entity_id"] == entity)
              & (out["date"] == pd.Timestamp(date))]
    assert len(sub) == 1
    return sub.iloc[0][col]


def test_smooth3_calendar_gap_and_min_months():
    out = add_smooth3_scores(_smooth3_fixture(), targets=("rev_4q",))
    # Fewer than 2 finite calendar months -> NaN (first month).
    assert np.isnan(_smooth3_at(out, "A", "2021-01-31"))
    # Exactly 2 finite months -> mean of what exists.
    assert _smooth3_at(out, "A", "2021-02-28") == pytest.approx(1.5)
    assert _smooth3_at(out, "A", "2021-03-31") == pytest.approx(3.0)
    # April missing: May window is Mar + May (t-2, t); Feb (t-3) excluded,
    # and the missing month is not filled from any later row.
    assert _smooth3_at(out, "A", "2021-05-31") == pytest.approx(9.0)
    assert _smooth3_at(out, "A", "2021-06-30") == pytest.approx(13.5)
    # A NaN score month contributes nothing but does not block the other two.
    assert np.isnan(_smooth3_at(out, "B", "2021-02-28"))  # current NaN -> NaN
    assert _smooth3_at(out, "B", "2021-03-31") == pytest.approx(15.0)
    # C in June: only the current month is in [t-2, t]; March is t-3.
    assert np.isnan(_smooth3_at(out, "C", "2021-06-30"))
    assert np.isnan(_smooth3_at(out, "C", "2021-03-31"))


def test_smooth3_never_uses_future_rows():
    pred = _smooth3_fixture()
    out = add_smooth3_scores(pred, targets=("rev_4q",))
    attacked = pred.copy()
    attacked.loc[(attacked["entity_id"] == "A")
                 & (attacked["date"] == "2021-06-30"), "score_rev_4q"] = 999.0
    out2 = add_smooth3_scores(attacked, targets=("rev_4q",))
    early = out2[(out2["entity_id"] == "A") & (out2["date"] <= "2021-05-31")]
    early = early.sort_values("date")["score_rev_4q_smooth3"].tolist()
    base = out[(out["entity_id"] == "A") & (out["date"] <= "2021-05-31")]
    base = base.sort_values("date")["score_rev_4q_smooth3"].tolist()
    assert np.allclose(early, base, equal_nan=True)
    assert _smooth3_at(out2, "A", "2021-06-30") == pytest.approx((12.0 + 999.0) / 2)


def test_smooth3_existing_columns_unchanged_all_targets():
    pred = _smooth3_fixture()
    for tgt in ("rev_2q", "rev_8q", "pat_2q", "pat_4q", "pat_8q"):
        pred[f"score_{tgt}"] = pred["score_rev_4q"]
    pred["rev1m_score_rev_4q"] = 0.5
    shuffled = pred.sample(frac=1.0, random_state=3).reset_index(drop=True)
    out = add_smooth3_scores(shuffled)
    assert out["date"].tolist() == shuffled["date"].tolist()
    assert out["entity_id"].tolist() == shuffled["entity_id"].tolist()
    for c in shuffled.columns:
        if pd.api.types.is_numeric_dtype(shuffled[c]):
            assert np.allclose(out[c].to_numpy(dtype=float),
                               shuffled[c].to_numpy(dtype=float),
                               equal_nan=True), c
        else:
            assert out[c].tolist() == shuffled[c].tolist(), c
    for c in SMOOTH3_COLS:
        assert c in out.columns
    assert _smooth3_at(out, "A", "2021-05-31", "score_pat_8q_smooth3") \
        == pytest.approx(9.0)


def test_smooth3_cli_roundtrip_preserves_columns(tmp_path):
    rng = np.random.default_rng(11)
    dates = pd.period_range("2021-01-31", periods=6, freq="M") \
        .to_timestamp(how="end").normalize()
    rows = []
    for t in dates:
        for e in range(30):
            row = {"date": t, "entity_id": f"E{e:03d}", "sentinel": 7.0}
            for tgt in ("rev_2q", "rev_4q", "rev_8q", "pat_2q", "pat_4q", "pat_8q"):
                row[f"target_{tgt}"] = float(e) + rng.normal(0, 0.1)
                row[f"naive_{tgt}"] = float(e) + rng.normal(0, 1.0)
                row[f"score_{tgt}"] = float(e) + float(t.month) * 0.01 \
                    + rng.normal(0, 0.1)
                row[f"pred_{tgt}"] = row[f"score_{tgt}"] * 2.0
            rows.append(row)
    pred = pd.DataFrame(rows)
    out_dir = tmp_path / "stable"
    out_dir.mkdir()
    pred.to_parquet(out_dir / "predictions.parquet", index=False)
    stripped_cols = ["date", "entity_id"] + [
        c for c in pred.columns if c.startswith(("score_", "pred_"))]
    stripped_path = tmp_path / "stripped.parquet"
    pred[stripped_cols].to_parquet(stripped_path, index=False)
    (out_dir / "stability_report.json").write_text(
        '{"existing_key": {"keep": 1}}', encoding="utf-8")

    rc = forecaster_stability_main(
        ["--add-smooth3", "--out-dir", str(out_dir),
         "--stripped", str(stripped_path)])
    assert rc == 0

    after = pd.read_parquet(out_dir / "predictions.parquet")
    assert len(after) == len(pred)
    for c in pred.columns:
        if pd.api.types.is_numeric_dtype(pred[c]):
            assert np.allclose(after[c].to_numpy(dtype=float),
                               pred[c].to_numpy(dtype=float), equal_nan=True), c
        elif c == "date":
            assert pd.to_datetime(after[c]).tolist() == pd.to_datetime(pred[c]).tolist(), c
        else:
            assert after[c].astype(str).tolist() == pred[c].astype(str).tolist(), c
    expected = add_smooth3_scores(pred)
    for c in SMOOTH3_COLS:
        assert np.allclose(after[c].to_numpy(dtype=float),
                           expected[c].to_numpy(dtype=float), equal_nan=True), c

    stripped_after = pd.read_parquet(stripped_path)
    assert len(stripped_after) == len(pred)
    assert not [c for c in stripped_after.columns if c.startswith("target_")]
    for c in stripped_cols:
        if c in ("date", "entity_id"):
            continue
        assert np.allclose(stripped_after[c].to_numpy(dtype=float),
                           pred[c].to_numpy(dtype=float), equal_nan=True), c
    for c in SMOOTH3_COLS:
        assert c in stripped_after.columns

    import json as _json
    report = _json.loads((out_dir / "stability_report.json").read_text())
    assert report["existing_key"] == {"keep": 1}
    extra = report["smooth3_extra"]
    assert set(extra["targets"]) == {"rev_4q", "pat_4q"}
    cell = extra["targets"]["rev_4q"]["periods"]["2021-2023"]
    assert np.isfinite(cell["smooth3_mean_rank_ic"])
    assert np.isfinite(cell["unsmoothed_mean_rank_ic"])
    assert np.isfinite(cell["smooth3_mean_top50_overlap"])
