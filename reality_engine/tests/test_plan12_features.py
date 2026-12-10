"""Plan 12 features (S1-S6): hand-computed synthetic checks, no DB."""

import statistics

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.plan12_features import (
    deal_sign, delivery_feature_values, event_window_sums,
    filter_keys_min_date, known_days,
    price_feature_values, sast_sign, signed_deal_value,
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
