"""Plan 12 features (S1-S6): hand-computed synthetic checks, no DB."""

import statistics

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.plan12_features import (
    apply_hygiene_mask, deal_sign, delivery_feature_values, event_window_sums,
    filter_keys_min_date, history_start, known_days,
    price_feature_values, rule_d_row, sast_sign, signed_deal_value,
)


def bdays(n, start="2020-01-01"):
    return pd.bdate_range(start, periods=n)


def test_mom_12_1_hand_computed():
    dates = bdays(300)
    prices = np.array([100.0 + i for i in range(300)])
    out = price_feature_values(dates, prices, dates[-1:])
    # t = index 299: P[t-21] = P[278] = 378; P[t-252] = P[47] = 147.
    assert out["mom_12_1"].iloc[0] == pytest.approx(378.0 / 147.0 - 1.0)


def test_price_features_use_last_observation_on_or_before_panel_date():
    dates = bdays(300)
    prices = np.array([100.0 + i for i in range(300)])
    after = dates[-1] + pd.Timedelta(days=9)  # no price rows after dates[-1]
    out = price_feature_values(dates, prices, pd.DatetimeIndex([after]))
    assert out["mom_12_1"].iloc[0] == pytest.approx(378.0 / 147.0 - 1.0)
    assert out["high52_prox"].iloc[0] == pytest.approx(1.0)  # rising series


def test_neg_vol_252_hand_computed():
    dates = bdays(260)
    prices = np.array([100.0 if i % 2 == 0 else 110.0 for i in range(260)])
    out = price_feature_values(dates, prices, dates[-1:])
    # Last 252 daily returns ending at index 259: return positions 8..259.
    rets = [prices[i] / prices[i - 1] - 1.0 for i in range(8, 260)]
    assert len(rets) == 252
    assert out["neg_vol_252"].iloc[0] == pytest.approx(-statistics.stdev(rets))


def test_high52_prox_hand_computed():
    dates = bdays(260)
    prices = np.array([100.0 + i if i < 252 else 200.0 for i in range(260)])
    out = price_feature_values(dates, prices, dates[-1:])
    # Window at t=259 is indices 8..259; max is P[251] = 351; P[t] = 200.
    assert out["high52_prox"].iloc[0] == pytest.approx(200.0 / 351.0)


def test_short_history_is_nan_not_padded():
    dates = bdays(100)
    prices = np.array([100.0 + i for i in range(100)])
    out = price_feature_values(dates, prices, dates[-1:])
    assert out["mom_12_1"].isna().iloc[0]
    assert out["neg_vol_252"].isna().iloc[0]
    assert out["high52_prox"].isna().iloc[0]
    # Exactly 252 observations: high52 window is full, mom/vol are not.
    dates252 = bdays(252)
    prices252 = np.array([100.0 + i for i in range(252)])
    out252 = price_feature_values(dates252, prices252, dates252[-1:])
    assert not out252["high52_prox"].isna().iloc[0]
    assert out252["mom_12_1"].isna().iloc[0]
    assert out252["neg_vol_252"].isna().iloc[0]


def test_deliv_shift_20_120_hand_computed():
    dates = bdays(130)
    values = np.array([10.0] * 100 + [40.0] * 30)
    out = delivery_feature_values(dates, values, pd.DatetimeIndex([dates[119]]))
    # At index 119: mean20 = 40; mean120 = (100*10 + 20*40)/120 = 15.
    assert out["deliv_shift_20_120"].iloc[0] == pytest.approx(25.0)
    # One session earlier only 119 observations exist: NaN, not padded.
    out119 = delivery_feature_values(dates, values, pd.DatetimeIndex([dates[118]]))
    assert out119["deliv_shift_20_120"].isna().iloc[0]


def test_deal_sign_and_signed_value():
    assert deal_sign("BUY") == 1
    assert deal_sign("SELL") == -1
    assert deal_sign("buy") == 1
    assert deal_sign(None) == 0
    assert signed_deal_value(100.0, 10.0, "BUY") == pytest.approx(1000.0)
    assert signed_deal_value(100.0, 10.0, "SELL") == pytest.approx(-1000.0)
    assert np.isnan(signed_deal_value(100.0, np.nan, "BUY"))


def test_event_known_after_panel_date_excluded():
    sessions = bdays(200)
    d = sessions[150]
    known = pd.DatetimeIndex([d, d + pd.Timedelta(days=1)])
    values = np.array([500.0, -700.0])
    out = event_window_sums(known, values, pd.DatetimeIndex([d, sessions[151]]),
                            sessions, 63)
    # Known one day after d: excluded at d, included at the next panel date.
    assert out[0] == pytest.approx(500.0)
    assert out[1] == pytest.approx(-200.0)


def test_event_window_boundary_is_last_n_sessions():
    sessions = bdays(200)
    d = sessions[100]
    known = pd.DatetimeIndex([sessions[100 - 63], sessions[100 - 62]])
    out = event_window_sums(known, np.array([1.0, 2.0]), pd.DatetimeIndex([d]),
                            sessions, 63)
    # sessions[37] is 63 sessions before d (outside), sessions[38] is inside.
    assert out[0] == pytest.approx(2.0)


def test_sast_sign_mapping():
    assert sast_sign("Acquisition") == 1
    assert sast_sign("Acqisition") == 1  # typo present in the snapshots
    assert sast_sign("Sale") == -1
    assert sast_sign("sale") == -1
    assert sast_sign("Disposal") == -1
    assert sast_sign("Both") == 0
    assert sast_sign("Others") == 0
    assert sast_sign(None) == 0
    assert sast_sign("") == 0


def test_sast_net_is_signed_count_over_window():
    sessions = bdays(300)
    d = sessions[200]
    known = pd.DatetimeIndex([sessions[190], sessions[195], sessions[199], sessions[70]])
    signs = np.array([1.0, 1.0, -1.0, 1.0])  # last one before the 126 window (starts at 74)
    out = event_window_sums(known, signs, pd.DatetimeIndex([d]), sessions, 126)
    assert out[0] == pytest.approx(1.0)


def _flat(n=300, level=100.0):
    return np.full(n, level, dtype=float)


def test_hygiene_big_return_up_trips_all_price_features():
    dates = bdays(300)
    prices = _flat()
    prices[150:] = 2000.0  # +1900% single return at index 150
    out = price_feature_values(dates, prices, dates[-1:])
    assert out["mom_12_1"].isna().iloc[0]
    assert out["neg_vol_252"].isna().iloc[0]
    assert out["high52_prox"].isna().iloc[0]
    assert bool(out["px_hygiene_fail"].iloc[0])  # break inside the 252 window


def test_hygiene_big_return_down_and_boundary():
    dates = bdays(300)
    prices = _flat()
    prices[150:] = 5.0  # -95% single return
    out = price_feature_values(dates, prices, dates[260:261])
    assert out["mom_12_1"].isna().iloc[0]
    assert out["high52_prox"].isna().iloc[0]
    # Exactly +900% (100 -> 1000) is not above +900%: no trip.
    prices2 = _flat()
    prices2[150:] = 1000.0
    out2 = price_feature_values(dates, prices2, dates[260:261])
    assert not out2["high52_prox"].isna().iloc[0]


def test_hygiene_gap_over_60_days_trips():
    dates = bdays(300)
    prices = _flat()
    # Shift index 151.. by +61 days: a 62-day gap at 151.
    shifted = dates.values.copy()
    shifted[151:] = shifted[151:] + np.timedelta64(61, "D")
    dates_gap = pd.DatetimeIndex(shifted)
    out = price_feature_values(dates_gap, prices, dates_gap[-1:])
    assert out["high52_prox"].isna().iloc[0]
    assert bool(out["px_hygiene_fail"].iloc[0])
    # A 60-calendar-day gap exactly does not trip (+59d shift over a 1d step).
    shifted60 = dates.values.copy()
    shifted60[151:] = shifted60[151:] + np.timedelta64(59, "D")
    dates60 = pd.DatetimeIndex(shifted60)
    gap_days = (dates60[151] - dates60[150]).days
    assert gap_days == 60
    out60 = price_feature_values(dates60, prices, dates60[-1:])
    assert not out60["high52_prox"].isna().iloc[0]


def test_hygiene_cprime_step_corp_proximity():
    dates = bdays(300)
    prices = _flat()
    factors = np.ones(300)
    factors[150:] = 2.0  # one step change at index 150
    # No corp row at all: the unexplained step trips (c').
    out = price_feature_values(dates, prices, dates[-1:], factors=factors)
    assert out["high52_prox"].isna().iloc[0]
    assert bool(out["px_hygiene_fail"].iloc[0])
    # Corp row 2 sessions after the step (within 3): passes.
    corp2 = pd.DatetimeIndex([dates[152]])
    out2 = price_feature_values(dates, prices, dates[-1:], factors=factors,
                                corp_dates=corp2)
    assert not out2["high52_prox"].isna().iloc[0]
    assert not bool(out2["px_hygiene_fail"].iloc[0])
    # Corp row 4 sessions after the step: trips.
    corp4 = pd.DatetimeIndex([dates[154]])
    out4 = price_feature_values(dates, prices, dates[-1:], factors=factors,
                                corp_dates=corp4)
    assert out4["high52_prox"].isna().iloc[0]
    assert bool(out4["px_hygiene_fail"].iloc[0])
    # Corp row on the step date itself: passes.
    corp0 = pd.DatetimeIndex([dates[150]])
    out0 = price_feature_values(dates, prices, dates[-1:], factors=factors,
                                corp_dates=corp0)
    assert not out0["high52_prox"].isna().iloc[0]


def test_hygiene_d_null_factor_corp_row_trips():
    dates = bdays(300)
    prices = _flat()
    factors = np.ones(300)  # no factor changes at all
    # A null-factor corp row inside the window trips (d) on its own.
    null_corp = pd.DatetimeIndex([dates[150]])
    out = price_feature_values(dates, prices, dates[-1:], factors=factors,
                               corp_dates=null_corp, corp_null_dates=null_corp)
    assert out["high52_prox"].isna().iloc[0]
    assert bool(out["px_hygiene_fail"].iloc[0])
    # Same ex-date with a non-null factor (in corp_dates only): no trip.
    out2 = price_feature_values(dates, prices, dates[-1:], factors=factors,
                                corp_dates=null_corp, corp_null_dates=None)
    assert not out2["high52_prox"].isna().iloc[0]
    # Null-factor row outside every window at the panel date: no trip.
    # (Panel date at index 299: 252-window starts at obs 48; row at 10 is out.)
    early = pd.DatetimeIndex([dates[10]])
    out3 = price_feature_values(dates, prices, dates[-1:], factors=factors,
                                corp_dates=early, corp_null_dates=early)
    assert not out3["high52_prox"].isna().iloc[0]


def test_rule_d_kinds_predicate():
    # Amendment 2 correction: only consolidation/split/bonus with null factor trip (d).
    assert rule_d_row("consolidation", None)
    assert rule_d_row("split", float("nan"))
    assert rule_d_row("bonus", None)
    assert rule_d_row("Consolidation ", None)
    assert not rule_d_row("dividend", None)
    assert not rule_d_row("rights", None)
    assert not rule_d_row("restructure", None)
    assert not rule_d_row("consolidation", 0.1)
    assert not rule_d_row("split", 2.0)
    assert not rule_d_row(None, None)


def test_hygiene_clamp_applies_to_short_history():
    # Fewer than 252 observations: rules apply to the observations available.
    dates = bdays(100)
    prices = _flat(100)
    factors = np.ones(100)
    factors[50:] = 2.0  # unexplained step, no corp row
    out = price_feature_values(dates, prices, dates[-1:], factors=factors)
    assert bool(out["px_hygiene_fail"].iloc[0])


def test_hygiene_mask_sets_s4_s6_nan():
    frame = pd.DataFrame({
        "deliv_shift_20_120": [1.0, 2.0],
        "deal_net_63_to_adv": [0.5, -0.5],
        "sast_net_126": [1.0, 2.0],
        "px_hygiene_fail": [True, False],
    })
    out = apply_hygiene_mask(frame.copy())
    assert out.loc[0, ["deliv_shift_20_120", "deal_net_63_to_adv",
                       "sast_net_126"]].isna().all()
    assert out.loc[1, "sast_net_126"] == 2.0


def test_history_start_widened_to_2014_floor():
    assert history_start("2016-01-29") == pd.Timestamp("2014-01-01")
    assert history_start("2019-01-31") == pd.Timestamp("2014-01-01")
    # Sparse name: 253 observations spaced 7 days from 2014-01-01 gets values.
    dates = pd.date_range("2014-01-01", periods=260, freq="7D")
    prices = 100.0 + np.arange(260, dtype=float)
    out = price_feature_values(dates, prices, dates[-1:])
    assert not out["mom_12_1"].isna().iloc[0]
    assert not out["neg_vol_252"].isna().iloc[0]


def test_min_date_filter_drops_blind_period_rows():
    keys = pd.DataFrame({
        "entity_id": ["E1", "E1", "E1"],
        "date": pd.to_datetime(["2015-12-31", "2016-01-29", "2016-02-29"]),
    })
    out = filter_keys_min_date(keys, "2016-01-01")
    assert out["date"].tolist() == [pd.Timestamp("2016-01-29"),
                                     pd.Timestamp("2016-02-29")]
    assert len(filter_keys_min_date(keys, None)) == 3


def test_known_days_use_ist_date_with_trade_date_fallback():
    known = pd.Series(pd.to_datetime(["2024-03-31 20:00:00", None]))  # UTC
    trade = pd.Series(pd.to_datetime(["2024-03-28", "2024-03-29"]))
    days = known_days(known, trade)
    # 20:00 UTC = 01:30 IST next day; missing time falls back to trade date.
    assert days.iloc[0] == pd.Timestamp("2024-04-01")
    assert days.iloc[1] == pd.Timestamp("2024-03-29")
