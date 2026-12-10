"""Tests for Plan 13 factor reward map (reality_engine/research/factor_reward_map.py)."""
import numpy as np
import pandas as pd
import pytest

from reality_engine.research import factor_reward_map as frm


def test_spearman_ic_toy_panel_monotone():
    factor = [1.0, 2.0, 3.0, 4.0, 5.0]
    ret = [0.01, 0.02, 0.03, 0.04, 0.05]
    assert frm.spearman_ic(factor, ret) == pytest.approx(1.0)
    assert frm.spearman_ic(factor, list(reversed(ret))) == pytest.approx(-1.0)


def test_quintile_spread_toy():
    factor = list(np.arange(1.0, 21.0))
    ret = list(np.arange(1.0, 21.0) * 0.01)
    # top quintile mean 0.185, bottom 0.025 -> spread 0.16
    assert frm.quintile_spread(factor, ret) == pytest.approx(0.16)


def test_forward_returns_next_open_convention():
    dates = pd.bdate_range("2020-01-01", periods=30)
    prices = pd.DataFrame(
        {
            "entity_id": "E1",
            "date": dates,
            "tr_open": [100.0] * 30,
            "tr_close": [100.0] * 30,
        }
    )
    prices.loc[22, "tr_close"] = 121.0  # entry row 1 + 21 = row 22
    keys = pd.DataFrame({"entity_id": ["E1"], "date": [dates[0]]})
    out = frm.compute_forward_returns(prices, keys, horizons=(21,))
    assert out.loc[0, "fwd_ret_21"] == pytest.approx(0.21)
    assert pd.Timestamp(out.loc[0, "exit_date_21"]) == dates[22]


def test_state_labels_point_in_time_no_future_flow():
    # 21 sessions before month-end 2021-01-29 with FII sum positive;
    # a huge negative FII row known only AFTER the month-end must not flip it.
    days = pd.bdate_range("2020-12-28", periods=21)  # ends 2021-01-26ish
    rows = []
    for d in days:
        rows.append(
            {
                "date": d,
                "fii_net_cr": 10.0,
                "dii_net_cr": -5.0,
                "known_at_utc": pd.Timestamp(d) + pd.Timedelta(hours=13),
            }
        )
    rows.append(
        {
            "date": pd.Timestamp("2021-01-29"),
            "fii_net_cr": -100000.0,
            "dii_net_cr": 100000.0,
            "known_at_utc": pd.Timestamp("2021-02-05 13:00:00"),  # known after month-end
        }
    )
    flows = pd.DataFrame(rows)
    idx_days = pd.bdate_range("2020-01-01", periods=300)
    nifty = pd.DataFrame({"date": idx_days, "value": np.linspace(100.0, 200.0, 300)})
    states = frm.assign_market_states([pd.Timestamp("2021-01-29")], flows, nifty)
    assert states.loc[0, "flow_state"] == "FII+/DII-"
    assert states.loc[0, "fii_sum_21"] == pytest.approx(210.0)


def test_blind_period_guard_raises():
    with pytest.raises(ValueError):
        frm.assert_no_blind_windows(
            [pd.Timestamp("2012-06-01")], [pd.Timestamp("2012-07-01")]
        )
    with pytest.raises(ValueError):
        frm.assert_no_blind_windows(
            [pd.Timestamp("2025-06-30")], [pd.Timestamp("2026-03-31")]
        )
    with pytest.raises(ValueError):
        frm.assert_no_blind_windows(
            [pd.Timestamp("2016-01-29")], [pd.Timestamp("2016-02-29")]
        )
    # clean window passes
    frm.assert_no_blind_windows(
        [pd.Timestamp("2020-01-31")], [pd.Timestamp("2020-03-02")]
    )


def test_newey_west_known_series():
    x = [1.0, 2.0, 3.0, 4.0]
    mean, t_stat, se = frm.newey_west(x, lag=0)
    arr = np.array(x)
    m = arr.mean()
    gamma0 = float(((arr - m) ** 2).sum() / len(arr))
    expected_se = np.sqrt(gamma0 / len(arr))
    assert mean == pytest.approx(2.5)
    assert se == pytest.approx(expected_se)
    assert t_stat == pytest.approx(2.5 / expected_se)
    # lag-1 hand check
    _, t1, se1 = frm.newey_west([0.1, -0.1, 0.1, -0.1, 0.1, -0.1], lag=1)
    v = np.array([0.1, -0.1, 0.1, -0.1, 0.1, -0.1])
    mv = v.mean()
    dev = v - mv
    var1 = float(dev @ dev) / len(v) + 2 * 0.5 * float(dev[1:] @ dev[:-1]) / len(v)
    assert se1 == pytest.approx(np.sqrt(var1 / len(v)))
    assert t1 == pytest.approx(mv / np.sqrt(var1 / len(v)))


def _toy_cells_and_monthly():
    # Two states; factor A wins in state S1, factor B in S2 (learn period).
    # Apply period keeps the same pattern -> conditional must beat unconditional.
    dates_learn = pd.bdate_range("2018-01-31", periods=12, freq="ME")
    dates_apply = pd.bdate_range("2022-01-31", periods=12, freq="ME")
    states = []
    monthly_rows = []
    for i, d in enumerate(dates_learn):
        st = "S1" if i % 2 == 0 else "S2"
        states.append({"date": d, "state": st, "flow_state": st, "trend": "ABOVE"})
        for fac, ic in (("mom_12_1", 0.10 if st == "S1" else -0.05),
                        ("neg_vol_252", -0.05 if st == "S1" else 0.10)):
            monthly_rows.append({"date": d, "factor": fac, "horizon": "1m", "ic": ic})
    for i, d in enumerate(dates_apply):
        st = "S1" if i % 2 == 0 else "S2"
        states.append({"date": d, "state": st, "flow_state": st, "trend": "ABOVE"})
        for fac, ic in (("mom_12_1", 0.10 if st == "S1" else -0.05),
                        ("neg_vol_252", -0.05 if st == "S1" else 0.10)):
            monthly_rows.append({"date": d, "factor": fac, "horizon": "1m", "ic": ic})
    monthly = pd.DataFrame(monthly_rows)
    period_of = {}
    for d in dates_learn:
        period_of[pd.Timestamp(d)] = "holdout_2016_2020"
    for d in dates_apply:
        period_of[pd.Timestamp(d)] = "truth_2021_2025"
    cells = frm.aggregate_cells(
        monthly.assign(sessions=21, spread=0.0, flow_state="F", trend="ABOVE",
                       state=monthly["date"].map({pd.Timestamp(r["date"]): r["state"] for r in states})),
        period_of,
    )
    coverage = {(p, f): 1.0 for p in ("holdout_2016_2020", "truth_2021_2025")
                for f in ("mom_12_1", "neg_vol_252")}
    return monthly, pd.DataFrame(states), period_of, cells, coverage


def test_pick_logic_conditional_beats_unconditional_toy():
    monthly, states, period_of, cells, coverage = _toy_cells_and_monthly()
    res = frm.evaluate_direction(
        monthly, states, "holdout_2016_2020", "truth_2021_2025", "1m",
        period_of, coverage, cells,
    )
    assert res["state_map"]["S1"] == "mom_12_1"
    assert res["state_map"]["S2"] == "neg_vol_252"
    assert res["mean_diff"] > 0
    assert res["mean_conditional_ic"] > res["mean_unconditional_ic"]
    assert res["n_used_months"] == 12


def test_join_plan12_panel_mom_collision_features_win():
    # forward_panel already has a mom_12_1 column; Plan 12 features must win.
    panel = pd.DataFrame(
        {
            "entity_id": ["E1", "E1"],
            "date": pd.to_datetime(["2021-01-29", "2021-02-26"]),
            "mom_12_1": [9.9, 9.9],
        }
    )
    feats = pd.DataFrame(
        {
            "entity_id": ["E1", "E1"],
            "date": pd.to_datetime(["2021-01-29", "2021-02-26"]),
            "mom_12_1": [0.1, 0.2],
        }
    )
    joined, info = frm.join_plan12_features(panel, feats)
    assert info["mode"] == "entity_date_exact"
    assert joined["mom_12_1"].tolist() == [0.1, 0.2]


def test_coverage_below_60_not_testable_excluded_from_picks():
    monthly, states, period_of, cells, coverage = _toy_cells_and_monthly()
    coverage[("holdout_2016_2020", "mom_12_1")] = 0.50  # below 60% -> not testable
    state_map, _, uncond, _ = frm.build_pick_map(cells, "holdout_2016_2020", "1m", coverage)
    assert "mom_12_1" not in state_map.values()
    assert uncond == "neg_vol_252"
