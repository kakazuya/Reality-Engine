"""T-304 tests: minimal 2015-2020 month-end panel (pure, synthetic frames).

Run with an empty REALITY_DATA_ROOT: PYTHONPATH=. python -m pytest -q \
    reality_engine/tests/test_minimal_panel.py
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from reality_engine.research import insider_features as ins
from reality_engine.research import minimal_panel as mp


def _px_frame() -> pd.DataFrame:
    days = pd.bdate_range("2016-01-01", "2016-03-31")
    rows = []
    # A trades every day; value = 100 + day index so ADV20 is hand-checkable.
    for i, d in enumerate(days):
        rows.append({"entity_id": "INE000A", "isin": "INE000A01001",
                     "date": d, "exch": "NSE", "close": 10.0,
                     "value_inr": 100.0 + float(i)})
    # B trades in January only (delisted after): listed at 2016-01-29 only.
    for d in days[days.month == 1]:
        rows.append({"entity_id": "INE000B", "isin": "INE000B01001",
                     "date": d, "exch": "NSE", "close": 20.0,
                     "value_inr": 200.0})
    # C lists in February; its row on the Feb month-end has no valid close.
    feb = days[days.month == 2]
    for d in feb[:-1]:
        rows.append({"entity_id": "INE000C", "isin": "INE000C01001",
                     "date": d, "exch": "NSE", "close": 30.0,
                     "value_inr": 300.0})
    rows.append({"entity_id": "INE000C", "isin": "INE000C01001",
                 "date": feb[-1], "exch": "NSE", "close": np.nan,
                 "value_inr": 300.0})
    # Same-day BSE duplicate for A on the Jan month-end: NSE must win.
    rows.append({"entity_id": "INE000A", "isin": "INE000A01001",
                 "date": days[days.month == 1][-1], "exch": "BSE",
                 "close": 555.0, "value_inr": 555_000.0})
    return pd.DataFrame(rows)


def test_minimal_panel_hand_case_grid_and_adv():
    panel = mp.build_minimal_panel_from_px(
        _px_frame(), start="2016-01-01", end="2016-03-31")
    assert list(panel.columns) == mp.PANEL_COLUMNS
    dates = sorted(panel["date"].unique())
    # Last trading session of each month present in the frame.
    assert [str(d)[:10] for d in dates] == ["2016-01-29", "2016-02-29", "2016-03-31"]
    by = {(r.entity_id, str(r.date)[:10]): r for r in panel.itertuples(index=False)}
    # B listed at the Jan month-end only; C excluded in Feb (no valid close).
    assert ("INE000B", "2016-01-29") in by and ("INE000B", "2016-02-29") not in by
    assert ("INE000C", "2016-02-29") not in by
    # NSE duplicate wins over the BSE row at the Jan month-end.
    assert by[("INE000A", "2016-01-29")].close == 10.0
    # ADV20 hand check: A has Feb-29 business days in Jan; the last 20
    # values (100+1 .. 100+20) include every January day except the first.
    jan = pd.bdate_range("2016-01-01", "2016-01-29")
    vals = np.array([100.0 + i for i in range(len(jan))])
    expected = float(np.mean(vals[-20:]))
    assert by[("INE000A", "2016-01-29")].adv_20d == pytest.approx(expected)
    assert by[("INE000A", "2016-03-31")].adv_20d == pytest.approx(
        float(np.mean([100.0 + i for i in range(len(pd.bdate_range("2016-01-01", "2016-03-31")))[-20:]])))


def test_minimal_panel_point_in_time_nothing_after_the_date():
    px = _px_frame()
    base = mp.build_minimal_panel_from_px(px, start="2016-01-01", end="2016-03-31")
    # A violent future row must not change any earlier month-end.
    future = pd.DataFrame([{
        "entity_id": "INE000A", "isin": "INE000A01001", "date": "2016-04-29",
        "exch": "NSE", "close": 999.0, "value_inr": 1e12}])
    px2 = pd.concat([px, future], ignore_index=True)
    moved = mp.build_minimal_panel_from_px(px2, start="2016-01-01", end="2016-03-31")
    assert base.equals(moved)


def test_conviction_feature_needs_no_mcap():
    # One market buy: qty 10 on a prior holding of 100 -> 0.1 conviction.
    # The panel carries no mcap, so *_to_mcap ratios are NaN while
    # buy_to_prior_holding_3m is exact (it never divides by mcap).
    sessions = pd.date_range("2020-01-01", "2020-01-31", freq="B")
    ev = pd.DataFrame([{
        "entity_id": "INE000A", "isin": "INE000A01001", "symbol_src": "A",
        "person": "P", "person_norm": "P", "person_group": "promoter",
        "txn_class": "market_buy", "qty": 10.0, "value_inr": 1_000.0,
        "before_shares": 100.0, "before_pct": 1.0,
        "acq_from": "2020-01-20", "acq_to": "2020-01-20",
        "known_at": "2020-01-20 05:00:00", "known_at_quality": "published",
        "source": "nse_insider", "source_id": "1",
    }])[ins.EVENT_COLUMNS]
    panel = pd.DataFrame([
        {"entity_id": "INE000A", "date": "2020-01-31"},
        {"entity_id": "INE000B", "date": "2020-01-31"},
    ])
    feats = ins.build_monthly_features(ev, panel, sessions)
    a = feats[feats["entity_id"] == "INE000A"].iloc[0]
    b = feats[feats["entity_id"] == "INE000B"].iloc[0]
    assert a["buy_to_prior_holding_3m"] == pytest.approx(0.1)
    assert pd.isna(a["insider_net_3m_to_mcap"])  # no mcap on the minimal grid
    assert b["buy_to_prior_holding_3m"] == 0.0
