"""Hand-computed tests for the clean-room strategy (T-293).

All expected values below are worked out by hand in the comments;
no expected value comes from the engine being checked.
"""

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.strategy_cleanroom import (
    TaxBook,
    _Px,
    _RateRow,
    adv20,
    simulate_book,
)

D = lambda s: pd.Timestamp(s)  # noqa: E731


def _px(dates, exec_price, val_price, value_inr):
    return _Px(
        dates=np.array([np.datetime64(d.date()) for d in dates]),
        exec_price=np.array(exec_price, dtype=float),
        val_price=np.array(val_price, dtype=float),
        raw_close=np.array(val_price, dtype=float),
        value_inr=np.array(value_inr, dtype=float),
    )


def _tax_rules():
    return [
        _RateRow("stcg_rate", 0.15, D("2000-01-01"), D("2024-07-22")),
        _RateRow("stcg_rate", 0.20, D("2024-07-23"), D("9999-12-31")),
        _RateRow("ltcg_rate", 0.10, D("2000-01-01"), D("2024-07-22")),
        _RateRow("ltcg_rate", 0.125, D("2024-07-23"), D("9999-12-31")),
        _RateRow("ltcg_exemption_inr", 100000.0, D("2018-04-01"), D("2024-03-31")),
        _RateRow("ltcg_exemption_inr", 125000.0, D("2024-04-01"), D("9999-12-31")),
    ]


def test_tax_fy_netting_refund_and_exemption_by_hand():
    # FY 2021-22 (all sales in Apr 2021-Mar 2022), rates ST 15%, LT 10%,
    # LT exemption Rs 1,00,000.
    tax = TaxBook(_tax_rules())
    # ST gain Rs 1,00,000 on 2021-05-03 -> tax 15% = 15,000 paid in cash.
    assert tax.add_realised("ST", 100_000.0, D("2021-05-03")) == pytest.approx(15_000.0)
    # ST loss Rs 40,000 on 2021-06-01, same FY -> net ST 60,000 -> tax
    # 9,000; delta = 9,000 - 15,000 = -6,000 (refund).
    assert tax.add_realised("ST", -40_000.0, D("2021-06-01")) == pytest.approx(-6_000.0)
    # LT gain Rs 2,00,000 on 2021-08-02 -> exemption 1,00,000, taxable
    # 1,00,000 at 10% = 10,000 new tax.
    assert tax.add_realised("LT", 200_000.0, D("2021-08-02")) == pytest.approx(10_000.0)
    assert tax.total_paid == pytest.approx(19_000.0)
    # LT loss Rs 50,000 same FY offsets LT gains first: remaining LT
    # 1,50,000 -> taxable 50,000 -> tax 5,000; delta -5,000 refund.
    assert tax.add_realised("LT", -50_000.0, D("2021-09-01")) == pytest.approx(-5_000.0)
    # ST loss Rs 80,000: net ST = 1,00,000-40,000-80,000 = -20,000 ->
    # ST tax 0 (was 9,000); excess ST loss 20,000 offsets LT gains:
    # LT 1,50,000-20,000 = 1,30,000, taxable 30,000 after exemption ->
    # LT tax 3,000 (was 5,000). FY tax 3,000 -> delta 3,000-14,000.
    assert tax.add_realised("ST", -80_000.0, D("2021-10-01")) == pytest.approx(-11_000.0)
    assert tax.total_paid == pytest.approx(3_000.0)


def test_tax_holding_period_boundary():
    tax = TaxBook(_tax_rules())
    # buy 2021-01-04, sell 2022-01-04 = 365 days -> ST (not > 365)
    assert tax.is_long_term(D("2021-01-04"), D("2022-01-04")) is False
    # sell 2022-01-05 = 366 days -> LT
    assert tax.is_long_term(D("2021-01-04"), D("2022-01-05")) is True


def test_adv20_by_hand():
    dates = [D("2021-01-04") + pd.Timedelta(days=i) for i in range(5)]
    px = _px(dates, [100] * 5, [100] * 5,
             [1_000_000, 2_000_000, 0, 3_000_000, 4_000_000])
    mean, n = adv20(px, dates[-1])
    # valid values (>0): 1e6, 2e6, 3e6, 4e6 -> n=4, mean = 10e6/4
    assert n == 4
    assert mean == pytest.approx(2_500_000.0)
    mean20, n20 = adv20(px, dates[-1], denominator="twenty")
    assert n20 == 4
    assert mean20 == pytest.approx(500_000.0)


def test_two_stock_staged_buy_then_forced_sell_by_hand():
    # Sessions Mon 2021-01-04 .. Fri 2021-01-08, plus a 2020-12-31 px row
    # so the previous-session traded value exists for the first open.
    all_dates = [D("2020-12-31")] + [D("2021-01-04") + pd.Timedelta(days=i) for i in range(5)]
    # Stock A: open 100 (Mon-Wed), 150 (Thu forced sell), value Rs 10 lakh
    # every session -> 2% cap = Rs 20,000/session.
    # Stock B: flat Rs 50, never targeted (proves untouched names stay out).
    px = {
        "A": _px(all_dates,
                 [100, 100, 100, 100, 150, 150],
                 [100, 100, 100, 120, 120, 120],
                 [1_000_000] * 6),
        "B": _px(all_dates, [50] * 6, [50] * 6, [5_000_000] * 6),
    }
    sessions = all_dates[1:]
    calls = {"n": 0}

    def provider(sdate, nav_history):
        calls["n"] += 1
        if sdate == D("2021-01-04"):
            # target Rs 50,000 of A; event-close (2020-12-31) price 100
            # -> order qty 500 shares.
            return ({"A": 50_000.0}, D("2020-12-31"))
        if sdate == D("2021-01-07"):
            return ({"A": 0.0}, D("2021-01-06"))  # sell everything
        return None

    # max_sessions is module-level 10 in the real run; here sales must
    # stage: Thu 2021-01-07 sell cap = 2% x Rs 10 lakh = Rs 20,000 at
    # open 150 -> 133.333... shares; the rest needs Thu+more sessions
    # at the cap. With the default 10-session cap it completes over
    # ceil(500 / (20000/150)) = 4 sessions, but only Thu/Fri remain in
    # the window, so 500 - 2*133.333 = 233.333 shares stay in hand.
    tax = TaxBook(_tax_rules())
    sim = simulate_book(sessions, px, provider, tax, capital=100_000.0)
    # Buys: Mon 200 sh (Rs 20,000 + 30 cost), Tue 200 sh (20,000 + 30),
    # Wed 100 sh (10,000 + 15) -> 500 sh complete in 3 sessions.
    # Cash after Wed: 100,000 - 50,075 = 49,925. Wed NAV at close 120:
    # 49,925 + 500*120 = 109,925.
    assert sim["nav"][2] == pytest.approx(109_925.0)
    assert sim["buy_orders"] == 1 and sim["sell_orders"] == 1
    assert sim["orders"] == 2
    # Sells Thu+Fri: 2 * (20000/150) = 266.6667 sh at 150 = Rs 40,000
    # proceeds, cost 0.15% x 40,000 = 60. Gain per share 150-100 = 50
    # (all lots bought Mon-Wed, sold Thu/Fri -> ST, FY21-22, 15%):
    # Thu realised gain 133.333*50 = 6,666.67 -> tax 1,000.00.
    # Fri same -> another 1,000.00. Total tax Rs 2,000.
    assert sim["costs_inr"] == pytest.approx(75.0 + 60.0)
    assert sim["tax_inr"] == pytest.approx(2_000.0)
    assert sim["holdings"]["A"] == pytest.approx(500 - 40000 / 150)
    # Final NAV Fri close (A val price 120): cash 49,925 + 40,000 - 60
    # - 2,000 = 87,865; holdings 233.3333 sh x 120 = 28,000.
    assert sim["cash"] == pytest.approx(87_865.0)
    assert sim["final_nav"] == pytest.approx(87_865.0 + 28_000.0)
    assert "B" not in sim["holdings"]


def test_pro_rata_cash_scaling_no_leverage_by_hand():
    # Rule (A): cash Rs 20,030; two planned buys of Rs 20,000 each
    # (2% of Rs 10 lakh previous value, price 100) plus 0.15% fees =
    # Rs 40,060 all-in. Cash covers exactly half, so one pro-rata
    # factor 20,030/40,060 = 0.5 scales both buys to Rs 10,000
    # (100 shares, fee Rs 15) each; cash ends at exactly 0 and the
    # next session fills nothing (no cash), remainders carry.
    dates = [D("2020-12-31"), D("2021-01-04"), D("2021-01-05")]
    px = {e: _px(dates, [100] * 3, [100] * 3, [1_000_000] * 3) for e in ("A", "B")}

    def provider(sdate, nav_history):
        if sdate == D("2021-01-04"):
            return ({"A": 50_000.0, "B": 50_000.0}, D("2020-12-31"))
        return None

    sim = simulate_book(dates[1:], px, provider, TaxBook(_tax_rules()),
                        capital=20_030.0)
    assert sim["holdings"]["A"] == pytest.approx(100.0)
    assert sim["holdings"]["B"] == pytest.approx(100.0)
    assert sim["cash"] == pytest.approx(0.0)
    assert sim["min_cash"] == pytest.approx(0.0)
    assert sim["costs_inr"] == pytest.approx(30.0)
    assert sim["executed_slices"] == 2
    assert sim["final_nav"] == pytest.approx(20_000.0)


def test_unfilled_buy_dropped_at_session_cap(monkeypatch):
    import reality_engine.research.strategy_cleanroom as sc

    monkeypatch.setattr(sc, "MAX_SESSIONS", 2)
    dates = [D("2020-12-31")] + [D("2021-01-04") + pd.Timedelta(days=i) for i in range(5)]
    px = {"A": _px(dates, [100] * 6, [100] * 6, [1_000_000] * 6)}

    def provider(sdate, nav_history):
        if sdate == D("2021-01-04"):
            return ({"A": 50_000.0}, D("2020-12-31"))  # 500 shares wanted
        return None

    sim = sc.simulate_book(dates[1:], px, provider, TaxBook(_tax_rules()),
                           capital=100_000.0)
    # Cap Rs 20,000/session at Rs 100 = 200 sh/day; 2 sessions fill
    # 400 sh, remaining 100 sh dropped (Rs 10,000 never invested).
    assert sim["dropped_buy_orders"] == 1
    assert sim["dropped_buy_value_inr"] == pytest.approx(10_000.0)
    assert sim["holdings"]["A"] == pytest.approx(400.0)
    # cash: 100,000 - 40,000 - 2*30 cost = 59,940; NAV = +400*100
    assert sim["final_nav"] == pytest.approx(99_940.0)
