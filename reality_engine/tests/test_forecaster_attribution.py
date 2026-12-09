"""T-282 synthetic tests for LOO forecaster attribution."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.forecaster_attribution import (
    compute_covered_subset_loo,
    compute_loo_attribution,
    compute_sector_size_weights,
    fit_predict_schedule,
    render_attribution_markdown,
    update_growth_forecaster_doc,
)
from reality_engine.research.growth_forecaster import ALL_SOURCES, fit_predict_expanding
from reality_engine.research.forecaster_targets import TARGET_NAMES


def _panel(start="2020-01-31", n_months=36, n_ent=40, seed=11):
    """Informative results features; insider feature is pure iid noise."""
    rng = np.random.default_rng(seed)
    dates = pd.period_range(pd.Timestamp(start).date(), periods=n_months, freq="M") \
        .to_timestamp(how="end").normalize()
    quality = rng.normal(0, 1, n_ent)
    rows = []
    for t in dates:
        for e in range(n_ent):
            rev_yoy = quality[e] + rng.normal(0, 0.35)
            pat_yoy = quality[e] + rng.normal(0, 0.35)
            row = {
                "date": t, "entity_id": f"E{e:03d}",
                "sector": f"Sector{e % 4}",
                "size_bucket": ["Large", "Mid", "Small", "Micro"][e % 4],
                "ttm_rev_yoy": rev_yoy,
                "ttm_pat_yoy_rec": pat_yoy,
                "ins_buy_val_mcap_3m": rng.normal(0, 1),          # noise source
                "mom_12_1": rng.normal(0, 1),                      # noise source
                "known_date_2q": t + pd.Timedelta(days=60),
                "known_date_4q": t + pd.Timedelta(days=120),
                "known_date_8q": t + pd.Timedelta(days=240),
            }
            for tgt in TARGET_NAMES:
                scale = 0.3 if tgt.endswith("2q") else 0.5 if tgt.endswith("4q") else 0.8
                row[f"target_{tgt}"] = 0.25 * quality[e] * scale + rng.normal(0, 0.04)
                row[f"naive_{tgt}"] = rev_yoy if tgt.startswith("rev") else pat_yoy
            rows.append(row)
    return pd.DataFrame(rows).sort_values(["date", "entity_id"]).reset_index(drop=True)


def test_schedule_step1_matches_expanding():
    df = _panel(n_months=18, n_ent=30)
    sched, _ = fit_predict_schedule(df, refit_step=1, start_date="2021-06-01",
                                    min_train=50, workers=1)
    exp, _ = fit_predict_expanding(df, start_date="2021-06-01", min_train=50, workers=1)
    cols = [c for c in exp.columns if c.startswith(("score_", "pred_"))]
    assert len(sched) == len(exp)
    for c in cols:
        assert np.allclose(sched[c].to_numpy(), exp[c].to_numpy(), atol=1e-9, equal_nan=True)


def test_schedule_step3_no_2026_leak_and_quarterly_fits():
    df = _panel(start="2025-01-31", n_months=23, n_ent=30)  # .. 2026-11
    preds, fit_log = fit_predict_schedule(
        df, refit_step=3, start_date="2025-06-01", min_train=50, workers=1)
    assert preds["date"].max() == pd.Timestamp("2026-11-30")
    known = fit_log.dropna(subset=["max_known_date"])
    assert (pd.to_datetime(known["max_known_date"]) < "2026-01-01").all()
    assert (known["max_known_date"] <= known["fit_date"]).all()
    fit_dates = sorted(pd.to_datetime(fit_log["fit_date"]).unique())
    # Quarterly refits: strictly fewer fits than monthly predict dates.
    assert len(fit_dates) < len(fit_log["date"].unique())
    assert all(f < pd.Timestamp("2026-01-01") for f in fit_dates)
    nov = fit_log[fit_log["date"] == "2026-11-30"]
    assert len(nov) == len(TARGET_NAMES)


def test_schedule_step3_actually_strides():
    df = _panel(start="2025-01-31", n_months=23, n_ent=30)
    _, log1 = fit_predict_schedule(df, refit_step=1, start_date="2025-06-01",
                                   min_train=50, workers=1)
    _, log3 = fit_predict_schedule(df, refit_step=3, start_date="2025-06-01",
                                   min_train=50, workers=1)
    assert log3["fit_date"].nunique() < log1["fit_date"].nunique()


def test_loo_informative_beats_noise():
    df = _panel(n_months=36, n_ent=40)
    attribution, arm_preds = compute_loo_attribution(
        df, refit_step=3, workers=1, targets=("rev_4q", "pat_4q"), min_train=50)
    assert "FULL" in arm_preds
    assert {f"NO_{s}" for s in ALL_SOURCES} <= set(arm_preds)
    assert set(attribution["source"]) == set(ALL_SOURCES)
    assert set(attribution["period"]) == {"2021-2023", "2024-2025", "2021-2025"}
    mean_delta = attribution.groupby("source")["delta_ic"].mean()
    info = float(mean_delta["results_history_surprises"])
    noise = float(mean_delta["insider_buying"])
    assert info > 0.03
    assert info > noise + 0.03
    assert abs(noise) < info


def _synthetic_arm_preds(seed=5):
    """FULL ranks targets well everywhere; NO_order_wins is reversed only in
    (Capital Goods, Small); other NO arms are FULL + extra noise."""
    rng = np.random.default_rng(seed)
    dates = pd.period_range("2021-01-31", periods=24, freq="M").to_timestamp(how="end").normalize()
    cells = [("Capital Goods", "Small"), ("Capital Goods", "Large"),
             ("Healthcare", "Small"), ("Healthcare", "Large")]
    rows_full = []
    quality = {}
    ent = 0
    for sector, size in cells:
        for i in range(20):
            quality[f"E{ent:03d}"] = (sector, size, float(i) - 9.5)
            ent += 1
    for t in dates:
        for eid, (sector, size, q) in sorted(quality.items()):
            target = q + rng.normal(0, 0.15)
            full_score = q + rng.normal(0, 0.15)
            row = {"date": t, "entity_id": eid, "sector": sector, "size_bucket": size}
            for tgt in TARGET_NAMES:
                row[f"target_{tgt}"] = target
                row[f"score_{tgt}"] = full_score
                row[f"naive_{tgt}"] = target
            rows_full.append((row, target, full_score, sector, size, q))
    full = pd.DataFrame([r[0] for r in rows_full])
    arms = {"FULL": full}
    for src in ALL_SOURCES:
        df = full.copy()
        noise = rng.normal(0, 0.45, len(df))
        for tgt in TARGET_NAMES:
            df[f"score_{tgt}"] = df[f"score_{tgt}"].to_numpy() + noise
        if src == "order_wins":
            planted = (df["sector"] == "Capital Goods") & (df["size_bucket"] == "Small")
            qvals = df["entity_id"].map(lambda e: quality[e][2]).to_numpy()
            for tgt in TARGET_NAMES:
                vals = df[f"score_{tgt}"].to_numpy().copy()
                vals[planted.to_numpy()] = -qvals[planted.to_numpy()] + rng.normal(0, 0.15, int(planted.sum()))
                df[f"score_{tgt}"] = vals
        arms[f"NO_{src}"] = df
    return arms


def test_sector_size_weights_sum_to_one_and_planted_cell_wins():
    arms = _synthetic_arm_preds()
    by_size, by_sector, by_sector_size = compute_sector_size_weights(arms, min_cell_rows=120)
    for frame, keys in ((by_size, ["size_bucket"]), (by_sector, ["sector"]),
                        (by_sector_size, ["sector", "size_bucket"])):
        assert not frame.empty
        sums = frame.groupby(keys)["weight"].sum()
        assert np.allclose(sums.to_numpy(), 1.0, atol=1e-6)
    planted = by_sector_size[(by_sector_size["sector"] == "Capital Goods")
                             & (by_sector_size["size_bucket"] == "Small")]
    assert len(planted) == len(ALL_SOURCES)
    top = planted.loc[planted["weight"].idxmax(), "source"]
    assert top == "order_wins"
    assert float(planted.loc[planted["source"] == "order_wins", "weight"].iloc[0]) > 0.3
    # Outside the planted cell order_wins is not specially lifted.
    other = by_sector_size[(by_sector_size["sector"] == "Healthcare")
                           & (by_sector_size["size_bucket"] == "Large")]
    ow_other = float(other.loc[other["source"] == "order_wins", "weight"].iloc[0])
    ow_planted = float(planted.loc[planted["source"] == "order_wins", "weight"].iloc[0])
    assert ow_planted > ow_other + 0.2


def test_doc_update_preserves_earlier_sections_and_is_idempotent(tmp_path):
    arms = _synthetic_arm_preds()
    by_size, by_sector, by_sector_size = compute_sector_size_weights(arms)
    rows = []
    for src in ALL_SOURCES:
        for period in ("2021-2023", "2024-2025", "2021-2025"):
            for tgt in TARGET_NAMES:
                rows.append({"source": src, "period": period, "target": tgt,
                             "delta_ic": 0.01, "delta_q5_hit": 0.02,
                             "delta_q1_hit": 0.01, "delta_spread": 0.03})
    attribution = pd.DataFrame(rows)
    doc = tmp_path / "GROWTH_FORECASTER.md"
    doc.write_text("# Title\n\n## Architecture\n\nOriginal content stays.\n\n"
                   "*(LOO attribution & sector x size weights `T-282` will be "
                   "appended upon merge)*\n", encoding="utf-8")
    update_growth_forecaster_doc(doc, attribution, by_size, by_sector, by_sector_size)
    first = doc.read_text(encoding="utf-8")
    update_growth_forecaster_doc(doc, attribution, by_size, by_sector, by_sector_size)
    second = doc.read_text(encoding="utf-8")
    assert "Original content stays." in second
    assert second.count("## LOO Source Attribution") == 1
    assert second.count("T-282:LOO_ATTRIBUTION:START") == 1
    assert "Source Weights by Size Bucket" in second
    assert "Source Weights by Sector" in second
    assert "Source Weights by Sector × Size" in second
    assert "will be appended upon merge" not in second
    assert first == second


def test_render_header_uses_dynamic_source_count():
    md = render_attribution_markdown(
        pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame())
    assert f"all {len(ALL_SOURCES)} sources" in md
    assert "all 9 sources" not in md


def test_covered_subset_loo_slices():
    """FULL beats NO_insider_buying only where ins_buy_val_mcap_3m > 0."""
    rng = np.random.default_rng(3)
    dates = pd.period_range("2021-01-31", periods=12, freq="M") \
        .to_timestamp(how="end").normalize()
    rows_panel, rows_full, rows_loo = [], [], []
    for t in dates:
        for e in range(60):
            q = float(e) - 29.5
            covered = e < 15  # 25% coverage
            target = q + rng.normal(0, 0.5)
            full_score = q + rng.normal(0, 0.5)
            loo_score = (-q + rng.normal(0, 0.5)) if covered \
                else full_score + rng.normal(0, 0.3)
            base = {"date": t, "entity_id": f"E{e:03d}", "target_rev_4q": target}
            rows_panel.append({**base, "ins_buy_val_mcap_3m": 0.01 if covered else 0.0})
            rows_full.append({**base, "score_rev_4q": full_score})
            rows_loo.append({**base, "score_rev_4q": loo_score})
    panel = pd.DataFrame(rows_panel)
    arms = {"FULL": pd.DataFrame(rows_full), "NO_insider_buying": pd.DataFrame(rows_loo)}
    out = compute_covered_subset_loo(panel, arms, targets=("rev_4q",))
    assert set(out["slice"]) == {"ALL", "COV", "UNCOV"}
    assert set(out["source"]) == {"insider_buying"}
    by_slice = out.set_index("slice")
    assert by_slice.loc["COV", "coverage_rate"] == pytest.approx(0.25)
    assert by_slice.loc["UNCOV", "coverage_rate"] == pytest.approx(0.75)
    assert by_slice.loc["ALL", "n_rows"] == 720
    assert by_slice.loc["COV", "n_rows"] == 180
    assert by_slice.loc["UNCOV", "n_rows"] == 540
    assert float(by_slice.loc["COV", "delta_ic"]) > 0.5
    assert abs(float(by_slice.loc["UNCOV", "delta_ic"])) < 0.15
    assert float(by_slice.loc["COV", "delta_ic"]) > float(by_slice.loc["ALL", "delta_ic"]) > -0.2
    with pytest.raises(ValueError):
        compute_covered_subset_loo(panel, arms, col="does_not_exist",
                                   targets=("rev_4q",))
