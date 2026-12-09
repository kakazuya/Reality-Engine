"""T-298 ontology propagation: offline synthetic PIT-fixture tests.

Run: REALITY_DATA_ROOT="" python -m pytest -q reality_engine/tests/test_ontology_propagation.py
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from reality_engine.research import ontology_propagation as op
from reality_engine.research.factor_weights import spearman_ic
from reality_engine.research.growth_forecaster import score_predictions


@pytest.fixture()
def synth():
    dates = pd.to_datetime(["2021-01-31", "2021-02-28", "2021-03-31",
                            "2021-06-30", "2021-12-31", "2022-06-30"])
    ents = ["AAA", "BBB", "CCC", "DDD"]
    sectors = {"AAA": "Chemicals", "BBB": "Metals & Mining",
               "CCC": "Chemicals", "DDD": "Information Technology"}
    panel = pd.DataFrame({
        "date": [d for d in dates for _ in ents],
        "entity_id": ents * len(dates),
        "sector": [sectors[e] for e in ents] * len(dates),
        "ttm_rev_yoy": [0.1, 0.2, 0.3, 0.4] * len(dates),
        "q_rev_surprise_yoy": [0.05, -0.02, 0.4, 0.0] * len(dates),
    })

    def series(code, start, end, base, step):
        idx = pd.date_range(start, end, freq="D")
        close = base * np.exp(step * np.arange(len(idx)) / 30.0)
        return pd.DataFrame({
            "series_code": code, "obs_date": idx, "close": close,
            "known_at": idx + pd.Timedelta(days=1)})

    macro = pd.concat([
        series("daily_crude_brent", "2020-01-01", "2022-12-31", 50.0, 0.30),
        series("daily_usdinr", "2020-01-01", "2022-12-31", 75.0, 0.06),
    ], ignore_index=True)

    def qty_rows():
        rows = []
        for d in dates:
            for e in ents:
                rows.append({
                    "date": d, "entity_id": e, "known_at": d - pd.Timedelta(days=2),
                    "is_aaa": e == "AAA",
                    "raw_material_to_rev": 0.5 if e == "AAA" else 0.2,
                    "capex_to_rev": 0.10 if e == "CCC" else 0.02,
                    "inventory_to_rev": 0.1, "export_share": 0.4 if e == "AAA" else 0.1,
                    "import_share": 0.2 if e == "AAA" else 0.05,
                    "net_fx_share": 0.3 if e == "AAA" else -0.1,
                    "top_customer_share": 0.2,
                    "capacity_utilisation_pct": 80.0 if e == "CCC" else 60.0,
                    "capacity_yoy_pct": 1.0, "volume_yoy_pct": 2.0,
                    "order_book_to_rev": 0.3,
                    "order_inflow_6m_to_rev": 0.2,
                    "order_inflow_12m_to_rev": 0.9 if e == "CCC" else 0.1,
                })
        return pd.DataFrame(rows).drop(columns=["is_aaa"])

    edges = pd.DataFrame([
        # AAA consumes crude (known 2020-06-01); BBB produces it (direction>0)
        ("company:AAA", "commodity:crude", "input_output_commodity", -1, 1.0, "2020-06-01"),
        ("company:BBB", "commodity:crude", "input_output_commodity", 1, 1.0, "2020-06-01"),
        # future edge: must NOT leak into 2021 features
        ("company:AAA", "commodity:usdinr", "input_output_commodity", -1, 1.0, "2025-01-01"),
        # 2026 competitor block + undated company_entity_edges: never used
        ("company:AAA", "company:BBB", "competitor_peer", 0, 0.9, "2026-09-23"),
        ("company:AAA", "company:DDD", "supplier_customer", 0, 0.9, None),
        # dated supply link AAA -> CCC (order-inflow propagates to AAA)
        ("company:AAA", "company:CCC", "supplier_customer", 0, 1.0, "2020-06-01"),
        # FX graph link for AAA
        ("company:AAA", "commodity:usdinr", "import_export_geo", 1, 1.0, "2020-06-01"),
        ("company:AAA", "geo:india", "import_export_geo", 0, 1.0, "2020-06-01"),
        # policy + logistics for AAA
        ("company:AAA", "policy_theme:x", "policy_exposure", 1, 1.0, "2020-12-01"),
        ("company:AAA", "supply_theme:logistics", "logistics_exposure", 0, 1.0, "2020-06-01"),
        # static sector-IO prior: Metals & Mining -> Chemicals (undated by design)
        ("sector:metals_mining", "sector:chemicals", "sector_io", 0, 1.0, None),
    ], columns=["src_node_id", "dst_node_id", "edge_type", "direction", "weight", "known_at"])
    edges["known_at"] = pd.to_datetime(edges["known_at"], errors="coerce")
    return panel, edges, macro, qty_rows()


def _at(feats, date, ent):
    row = feats[(feats["date"] == pd.Timestamp(date)) & (feats["entity_id"] == ent)]
    assert len(row) == 1
    return row.iloc[0]


def test_strict_known_at_gating(synth):
    panel, edges, macro, qty = synth
    feats = op.build_propagation_features(panel, edges, macro, qty)
    # 2025 usdinr input edge must not exist in 2021: AAA comm shock is crude-only
    # (crude rising) -> positive unsigned shock filtered through consumer sign.
    jan21 = [d for d in feats["date"].unique() if d <= pd.Timestamp("2021-03-31")]
    mask = op._known_at_mask(edges, pd.Timestamp("2021-03-31"))
    used = edges[mask]
    assert not used["edge_type"].eq("competitor_peer").any()
    assert used["known_at"].notna().all()
    assert (used["known_at"] <= pd.Timestamp("2021-03-31")).all()
    # AAA has exactly one input edge known by 2021-03 (crude, 2020-06)
    aaa_edges = used[(used["edge_type"] == "input_output_commodity")
                     & (used["src_node_id"] == "company:AAA")]
    assert list(aaa_edges["dst_node_id"]) == ["commodity:crude"]
    for d in jan21:
        assert np.isfinite(_at(feats, d, "AAA")["onto_comm_shock_6m"])


def test_input_cost_sign_logic(synth):
    panel, edges, macro, qty = synth
    feats = op.build_propagation_features(panel, edges, macro, qty)
    a, b = _at(feats, "2021-06-30", "AAA"), _at(feats, "2021-06-30", "BBB")
    # crude rose over the trailing 6m: consumer AAA pays (-), producer BBB gains (+)
    assert a["onto_input_cost_shock_6m"] < 0
    assert b["onto_input_cost_shock_6m"] > 0
    assert a["onto_comm_shock_6m"] < 0 < b["onto_comm_shock_6m"]
    # pure helper: producer ignores raw-material ratio, consumer scales by it
    assert op.input_cost_shock(0.2, 0.5, True) == pytest.approx(0.2)
    assert op.input_cost_shock(0.2, 0.5, False) == pytest.approx(-0.1)
    assert np.isnan(op.input_cost_shock(0.2, np.nan, False))


def test_fx_shock_direction(synth):
    panel, edges, macro, qty = synth
    feats = op.build_propagation_features(panel, edges, macro, qty)
    a = _at(feats, "2021-06-30", "AAA")
    assert a["onto_qty_net_fx_share"] == pytest.approx(0.3)
    assert a["onto_fx_shock_6m"] > 0  # net exporter share x rising USDINR
    assert a["onto_fx_export_shock"] > 0
    assert a["onto_fx_geo_count"] == pytest.approx(1.0)


def test_supply_chain_and_sector_io_propagation(synth):
    panel, edges, macro, qty = synth
    feats = op.build_propagation_features(panel, edges, macro, qty)
    a = _at(feats, "2021-06-30", "AAA")
    # CCC order inflow 0.9 propagates along the dated AAA->CCC link
    assert a["onto_sc_order_shock"] == pytest.approx(0.9)
    assert a["onto_sc_rev_surprise"] == pytest.approx(0.4)
    assert a["onto_sc_nbr_count"] == pytest.approx(1.0)  # undated AAA->DDD excluded
    # sector-IO: Chemicals (AAA) receives Metals & Mining (BBB) cost pressure
    assert np.isfinite(a["onto_io_upstream_cost"])
    assert a["onto_io_upstream_cost"] == pytest.approx(
        _at(feats, "2021-06-30", "BBB")["onto_comm_shock_6m"], rel=1e-6)
    # quantity deviation vs same-sector median (AAA vs CCC in Chemicals)
    assert a["onto_qty_dev_order_inflow_12m_to_rev"] == pytest.approx(0.1 - 0.5)


def test_policy_logistics_trailing_windows(synth):
    panel, edges, macro, qty = synth
    feats = op.build_propagation_features(panel, edges, macro, qty)
    a = _at(feats, "2021-01-31", "AAA")
    assert a["onto_policy_3m"] == pytest.approx(1.0)   # known 2020-12-01, within 3m
    assert a["onto_policy_all"] == pytest.approx(1.0)
    assert a["onto_logistics_exp"] == pytest.approx(1.0)
    assert np.isfinite(a["onto_logistics_crude_shock"])


def test_shuffled_placebo_rewires_links(synth):
    panel, edges, macro, qty = synth
    shuf = op.shuffle_company_links(edges, seed=42)
    assert len(shuf) == len(edges)
    assert (shuf["edge_type"].value_counts().sort_index()
            == edges["edge_type"].value_counts().sort_index()).all()
    assert (shuf["weight"] == edges["weight"]).all()
    real = op.build_propagation_features(panel, edges, macro, qty)
    fake = op.build_propagation_features(panel, edges, macro, qty, shuffle_seed=42)
    a_real = _at(real, "2021-06-30", "AAA")["onto_sc_order_shock"]
    a_fake = _at(fake, "2021-06-30", "AAA")["onto_sc_order_shock"]
    assert a_fake != pytest.approx(a_real)


def test_macro_pit_future_rows_never_leak(synth):
    panel, edges, macro, qty = synth
    m2 = macro.copy()
    # a huge crude jump known only from 2022-01-01 must not move 2021 shocks
    jump = m2[(m2["series_code"] == "daily_crude_brent")
             & (m2["known_at"] >= "2022-01-01")].copy()
    jump["close"] = jump["close"] * 10.0
    m2 = pd.concat([m2[~((m2["series_code"] == "daily_crude_brent")
                          & (m2["known_at"] >= "2022-01-01"))], jump],
                   ignore_index=True)
    f1 = op.build_propagation_features(panel, edges, macro, qty)
    f2 = op.build_propagation_features(panel, edges, m2, qty)
    m = f1["date"] <= pd.Timestamp("2021-12-31")
    assert np.allclose(f1.loc[m, "onto_comm_shock_6m"].fillna(0),
                       f2.loc[m, "onto_comm_shock_6m"].fillna(0), atol=1e-12)


def test_scoring_parity_vs_score_predictions():
    rng = np.random.default_rng(7)
    rows = []
    for d in pd.date_range("2023-01-31", periods=8, freq="ME"):
        n = 60
        y = rng.normal(size=n)
        s = 0.5 * y + rng.normal(size=n)
        nv = 0.2 * y + rng.normal(size=n)
        for i in range(n):
            rows.append({"date": d, "entity_id": f"E{i:03d}", "target_rev_2q": y[i],
                         "naive_rev_2q": nv[i], "score_rev_2q": s[i]})
    df = pd.DataFrame(rows)
    out = score_predictions(df, targets=("rev_2q",))
    row23 = out[out["period"] == "2021-2023"].iloc[0]
    manual = np.mean([spearman_ic(g["score_rev_2q"], g["target_rev_2q"])
                      for _, g in df.groupby("date")])
    assert row23["model_rank_ic"] == pytest.approx(manual, rel=1e-9)
    assert row23["n_months"] == 8


def _synth_err_df(n_months=60, n_ent=80, seed=3):
    """err_df via _error_frame on a synthetic panel; 'perfect' := true W2 error."""
    from reality_engine.research.growth_forecaster import TARGET_NAMES
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2019-01-31", periods=n_months, freq="ME")
    ents = [f"E{i:03d}" for i in range(n_ent)]
    ent_eff = rng.normal(size=n_ent)
    base_rows, panel_rows, feat_rows = [], [], []
    for d in dates:
        y = ent_eff + rng.normal(size=n_ent) * 0.7
        s = 0.3 * y + rng.normal(size=n_ent)
        for i, e in enumerate(ents):
            brow = {"date": d, "entity_id": e}
            prow = {"date": d, "entity_id": e,
                    "known_date_2q": d + pd.DateOffset(months=6),
                    "known_date_4q": d + pd.DateOffset(months=12),
                    "known_date_8q": d + pd.DateOffset(months=24)}
            frow = {"date": d, "entity_id": e, "perfect": 0.0,
                    "noise_a": float(rng.normal()), "noise_b": float(rng.normal())}
            for tgt in TARGET_NAMES:
                brow[f"target_{tgt}"] = float(y[i])
                brow[f"score_{tgt}"] = float(s[i])
            base_rows.append(brow); panel_rows.append(prow); feat_rows.append(frow)
    edf = op._error_frame(pd.DataFrame(base_rows), pd.DataFrame(panel_rows),
                          pd.DataFrame(feat_rows), ["perfect", "noise_a", "noise_b"])
    edf["perfect"] = edf["_err_rev_2q"]
    return edf


def _mean_ic(frame, score_col, target_col="target_rev_2q", since="2022-01-01"):
    vals = []
    for _, g in frame[frame["date"] >= since].groupby("date"):
        x = pd.to_numeric(g[score_col], errors="coerce").to_numpy(dtype=float)
        y = pd.to_numeric(g[target_col], errors="coerce").to_numpy(dtype=float)
        ok = np.isfinite(x) & np.isfinite(y)
        if ok.sum() >= 20:
            vals.append(spearman_ic(x[ok], y[ok]))
    return float(np.nanmean(vals))


def test_wf_selection_no_lookahead_horizon():
    rng = np.random.default_rng(11)
    dates = pd.date_range("2019-01-31", periods=48, freq="ME")
    ents = [f"E{i:03d}" for i in range(60)]
    rows = []
    for d in dates:
        err = rng.normal(size=len(ents))
        for i, e in enumerate(ents):
            rows.append({
                "date": d, "entity_id": e, "_err_rev_2q": float(err[i]),
                # predictive (== error) only from 2021-06; constant before
                "late": float(err[i]) if d >= pd.Timestamp("2021-06-30") else 0.0,
                "known_date_2q": d + pd.DateOffset(months=6),
            })
    err_df = pd.DataFrame(rows)
    mics = op._monthly_error_ics(err_df, ["late"], targets=("rev_2q",))
    row = mics[mics["date"] == pd.Timestamp("2021-06-30")].iloc[0]
    # the predictive month's IC is usable only 6 months (2 quarters) later
    assert pd.Timestamp("2021-11-30") < row["usable_at"] <= pd.Timestamp("2022-01-31")
    sel_early, _ = op.select_wf_features(mics, "rev_2q", pd.Timestamp("2021-11-30"))
    assert "late" not in sel_early  # by Nov-21 only pre-predictive months are known
    sel_mid, _ = op.select_wf_features(mics, "rev_2q", pd.Timestamp("2022-06-30"))
    assert "late" not in sel_mid  # <12 predictive months known yet
    sel_late, _ = op.select_wf_features(mics, "rev_2q", pd.Timestamp("2023-06-30"))
    assert "late" in sel_late


def test_wf_unchanged_where_features_missing():
    edf = _synth_err_df()
    mask = (edf["entity_id"] == "E000") & (edf["date"] >= "2022-01-01")
    edf.loc[mask, ["perfect", "noise_a", "noise_b"]] = np.nan
    out, _log = op.walk_forward_selected_correction(
        edf, ["perfect", "noise_a", "noise_b"])
    base_rank = out["_rankw2_rev_2q"].to_numpy(dtype=float) - 0.5
    corr = out["corr_rev_2q"].to_numpy(dtype=float)
    covered = out["_wf_covered_rev_2q"].to_numpy(dtype=bool)
    fin = np.isfinite(base_rank) & mask.to_numpy()
    assert fin.any()
    assert np.allclose(corr[fin], base_rank[fin], atol=1e-12)  # W2 score unchanged
    assert not covered[fin].any()
    # an entity with the perfect feature present IS corrected late in sample
    other = (out["entity_id"] == "E001") & (out["date"] >= "2022-01-01")
    assert covered[other.to_numpy()].any()


def test_synthetic_perfect_feature_beats_w2():
    edf = _synth_err_df()
    w2_ic = _mean_ic(edf, "score_rev_2q")
    wf_out, _log = op.walk_forward_selected_correction(
        edf, ["perfect", "noise_a", "noise_b"])
    assert _mean_ic(wf_out, "corr_rev_2q") > w2_ic + 0.05
    exp_out = op.expanding_error_correction(
        edf, ["perfect", "noise_a", "noise_b"], model="ridge")
    assert _mean_ic(exp_out, "corr_rev_2q") > w2_ic + 0.05


def test_coverage_table_and_date_shift():
    feats = pd.DataFrame({
        "date": pd.to_datetime(["2021-01-31", "2021-01-31", "2021-02-28"]),
        "entity_id": ["AAA", "BBB", "AAA"],
        "onto_qty_order_book_to_rev": [1.0, np.nan, 2.0],
    })
    records, sparse = op.feature_coverage(feats)
    rec = [r for r in records if r["feature"] == "onto_qty_order_book_to_rev"
           and r["year"] == 2021][0]
    assert rec["n_companies"] == 1  # AAA non-null twice; BBB is NaN
    assert rec["share_nonnull"] == pytest.approx(2 / 3)
    assert rec["n_months_ge20"] == 0
    assert any(s["feature"] == "onto_qty_order_book_to_rev" for s in sparse)
    shifted = op.shift_feature_dates(feats, months=12)
    assert shifted["date"].min() == pd.Timestamp("2022-01-31")


def test_channel_partition_covers_all_features():
    chans = op.channel_columns()
    flat = [c for cols in chans.values() for c in cols]
    assert flat == list(op.ALL_FEATURE_COLUMNS)
    assert len(flat) == len(set(flat))
    graph = [c for k in op.GRAPH_CHANNELS for c in chans[k]]
    assert "onto_qty_raw_material_to_rev" not in graph
    assert "onto_comm_shock_6m" in graph
