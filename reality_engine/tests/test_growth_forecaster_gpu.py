"""T-307 synthetic tests for the xgb-gpu engine option (CPU fallback path).

Tiny panels only, empty REALITY_DATA_ROOT, no GPU required: on a GPU-less
machine xgb-gpu must still fit (XGBoost CPU, or HGB fallback) with the same
features/targets/walk-forward and the hard FIT_CUTOFF as the default engine.
"""

from __future__ import annotations

import sys

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.growth_forecaster import (
    _fit_tree,
    fit_predict_expanding,
)
from reality_engine.research.forecaster_attribution import fit_predict_schedule
from reality_engine.research.forecaster_targets import TARGET_NAMES

FEATURES = (
    "ttm_rev_yoy", "ttm_pat_yoy_rec", "mom_12_1",
    "ins_buy_val_mcap_3m", "order_win_count_3m", "promoter_pct",
    "order_book_to_rev",  # w7_quantities (T-307)
)


def _panel(start="2020-01-31", n_months=18, n_ent=30, seed=7):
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
                "sector": f"Sector{e % 4}",
                "size_bucket": ["Large", "Mid", "Small", "Micro"][e % 4],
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


def test_xgb_gpu_engine_cpu_fallback_no_leak():
    pytest.importorskip("xgboost")
    df = _panel(start="2025-01-31", n_months=14, n_ent=30)
    preds, fit_log = fit_predict_expanding(
        df, start_date="2025-06-01", min_train=50, workers=1, engine="xgb-gpu")
    assert preds["score_rev_4q"].notna().any()
    assert (pd.to_datetime(fit_log["max_known_date"]).dropna() < "2026-01-01").all()
    assert set(TARGET_NAMES) <= {c[6:] for c in preds.columns if c.startswith("score_")}


def test_xgb_gpu_falls_back_when_xgboost_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "xgboost", None)
    rng = np.random.default_rng(3)
    X = rng.normal(0, 1, (200, 3))
    y = X[:, 0] + rng.normal(0, 0.1, 200)
    model = _fit_tree("xgb-gpu", X, y)
    assert np.isfinite(model.predict(X[:5])).all()


def test_invalid_engine_refused():
    df = _panel(n_months=3, n_ent=10)
    with pytest.raises(ValueError):
        fit_predict_expanding(df, engine="gpu-typo")
    with pytest.raises(ValueError):
        fit_predict_schedule(df, engine="gpu-typo")


def test_attribution_schedule_runs_xgb_gpu_engine():
    pytest.importorskip("xgboost")
    df = _panel(n_months=12, n_ent=30)
    preds, fit_log = fit_predict_schedule(
        df, refit_step=3, workers=1, min_train=50, engine="xgb-gpu",
        start_date="2020-01-01", targets=("rev_4q",))
    assert preds["score_rev_4q"].notna().any()
    assert (pd.to_datetime(fit_log["max_known_date"]).dropna() < "2026-01-01").all()


def test_start_before_panel_uses_panel_start():
    df = _panel(start="2020-01-31", n_months=12, n_ent=30)
    preds, _ = fit_predict_expanding(
        df, start_date="2010-01-01", min_train=50, workers=1)
    assert preds["date"].min() == df["date"].min()
