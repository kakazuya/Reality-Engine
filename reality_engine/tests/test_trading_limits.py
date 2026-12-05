"""T-027 accept gate: FRAMEWORK.md sections 2-5 as pure, model-free checks.

Every limit in ``tasks/FRAMEWORK.md`` that a backtest must obey is tested here
against ``reality_engine.processing.trading_limits`` (stdlib only, no DB):
cash long-only, Rs 1 cr capital, <=10% ADV position cap, Rs 10 penny gate,
0.30% round trip, post-tax scoring, best-of-5 benchmark chosen in advance,
10% strategy allocation, 8% strategy kill, 5%/8% portfolio drawdown, the
2021-2025 prove / 2026 live split, and the fluke controls (BH, deflated
Sharpe, placebo). Also the signal adapters for T-235 flow signals and T-211
factor scores, and the order gate that combines them.
"""

from __future__ import annotations

import math
import unittest

from reality_engine.processing import trading_limits as tl


class Constants(unittest.TestCase):
    def test_framework_numbers(self):
        self.assertEqual(tl.CAPITAL_INR, 1e7)
        self.assertEqual(tl.CAPACITY_CAPITAL_INR, 1e8)
        self.assertEqual(tl.ADV_CAP_FRACTION, 0.10)
        self.assertEqual(tl.PENNY_PRICE_INR, 10.0)
        self.assertEqual(tl.ROUND_TRIP_COST, 0.003)
        self.assertEqual(tl.STRATEGY_ALLOCATION, 0.10)
        self.assertEqual(tl.STRATEGY_KILL_DD, 0.08)
        self.assertEqual(tl.PORTFOLIO_DD_LIMIT, 0.05)
        self.assertEqual(tl.PORTFOLIO_DD_LIMIT_MARKET_FALLING, 0.08)
        self.assertEqual(tl.PROVE_START, "2021-01-01")
        self.assertEqual(tl.PROVE_END, "2025-12-31")
        self.assertEqual(tl.LIVE_START, "2026-01-01")
        self.assertEqual(len(tl.BENCHMARK_CANDIDATES), 5)

    def test_limits_summary_is_logged_form(self):
        s = tl.limits_summary()
        self.assertEqual(s["capital_inr"], 1e7)
        self.assertEqual(s["round_trip_cost"], 0.003)
        self.assertEqual(s["benchmark_lookback_months"], 12)
        self.assertIn("adv_window_sessions", s)
        self.assertIn("tax_schedule", s)


class Liquidity(unittest.TestCase):
    def test_adv_mean_of_last_window_valid_values(self):
        vals = [None, float("nan"), 0.0, -5.0] + [100.0] * 15 + [200.0] * 5
        # last 20 valid (>0, finite) values: 15 x 100 + 5 x 200
        self.assertAlmostEqual(tl.adv_traded_value(vals, window=20), 125.0)

    def test_adv_needs_min_sessions(self):
        self.assertIsNone(tl.adv_traded_value([100.0] * 4, window=20))
        self.assertEqual(tl.adv_traded_value([100.0] * 5, window=20), 100.0)

    def test_cap_position(self):
        self.assertEqual(tl.max_position_value(5_000_000.0), 500_000.0)
        self.assertEqual(tl.cap_position(1_000_000.0, 5_000_000.0), 500_000.0)
        self.assertEqual(tl.cap_position(100_000.0, 5_000_000.0), 100_000.0)
        self.assertEqual(tl.cap_position(100_000.0, None), 0.0)
        self.assertEqual(tl.cap_position(-1.0, 5_000_000.0), 0.0)


class Penny(unittest.TestCase):
    def test_gate(self):
        self.assertEqual(tl.penny_eligible(10.0), (True, "ok"))
        self.assertEqual(tl.penny_eligible(9.99), (False, "penny"))
        self.assertEqual(tl.penny_eligible(9.99, structural_shift=True), (False, "penny"))
        self.assertEqual(tl.penny_eligible(9.99, technical_confirm=True), (False, "penny"))
        self.assertEqual(
            tl.penny_eligible(9.99, structural_shift=True, technical_confirm=True),
            (True, "penny_exception"),
        )
        self.assertEqual(tl.penny_eligible(None), (False, "no_price"))
        self.assertEqual(tl.penny_eligible(float("nan")), (False, "no_price"))
        self.assertEqual(tl.penny_eligible(0.0), (False, "no_price"))


class CostAndTax(unittest.TestCase):
    def test_round_trip(self):
        self.assertAlmostEqual(tl.net_return(100.0, 110.0), 0.10 - 0.003)
        self.assertAlmostEqual(tl.net_return(100.0, 100.0), -0.003)
        self.assertIsNone(tl.net_return(0.0, 100.0))
        self.assertIsNone(tl.net_return(100.0, None))

    def test_stcg_regimes(self):
        old = tl.post_tax_gain("2023-01-02", "2023-06-01", 1000.0)
        self.assertEqual(old["kind"], "short")
        self.assertAlmostEqual(old["tax"], 150.0)
        self.assertAlmostEqual(old["net"], 850.0)
        new = tl.post_tax_gain("2025-01-02", "2025-06-02", 1000.0)
        self.assertAlmostEqual(new["tax"], 200.0)

    def test_ltcg_boundary_and_exemption(self):
        # 365 days held is still short; 366 is long (sip_backtest convention).
        self.assertEqual(tl.post_tax_gain("2025-01-01", "2026-01-01", 1.0)["kind"], "short")
        self.assertEqual(tl.post_tax_gain("2025-01-01", "2026-01-02", 1.0)["kind"], "long")
        r = tl.post_tax_gain("2024-12-01", "2026-01-05", 225_000.0)
        self.assertAlmostEqual(r["tax"], 0.125 * 100_000.0)
        self.assertAlmostEqual(r["exempt_used"], 125_000.0)
        r2 = tl.post_tax_gain("2024-12-01", "2026-01-05", 225_000.0, fy_ltcg_used=125_000.0)
        self.assertAlmostEqual(r2["tax"], 0.125 * 225_000.0)
        self.assertAlmostEqual(r2["exempt_used"], 0.0)

    def test_loss_pays_no_tax(self):
        r = tl.post_tax_gain("2025-01-02", "2025-03-02", -500.0)
        self.assertEqual(r["tax"], 0.0)
        self.assertEqual(r["net"], -500.0)


def _series(start_close, monthly_ret, months=15, first="2024-01-31"):
    """Month-end closes: (date, close) with constant monthly return."""
    out = []
    y, m = 2024, 1
    c = start_close
    for _ in range(months):
        last = [31, 29 if y % 4 == 0 else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
        out.append(("%04d-%02d-%02d" % (y, m, last), c))
        c *= 1 + monthly_ret
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


class Benchmark(unittest.TestCase):
    def setUp(self):
        a, b, c, d, e = tl.BENCHMARK_CANDIDATES
        self.names = (a, b, c, d, e)
        self.closes = {
            a: _series(100.0, 0.01),
            b: _series(100.0, 0.02),
            c: _series(100.0, 0.00),
            d: _series(100.0, -0.01),
            # e missing: must be skipped and listed, never fatal
        }

    def test_best_trailing_12m(self):
        pick = tl.choose_benchmark(self.closes, as_of="2025-03-01")
        self.assertEqual(pick["index"], self.names[1])
        self.assertAlmostEqual(pick["trailing_return"], 1.02 ** 12 - 1, places=6)
        self.assertEqual(pick["lookback_months"], 12)
        self.assertIn(self.names[4], pick["missing"])

    def test_ex_ante_ignores_as_of_day_and_later(self):
        # A huge close ON as_of must not change the choice: the choice is
        # made before the period starts.
        closes = dict(self.closes)
        closes[self.names[3]] = self.closes[self.names[3]] + [("2025-03-01", 1e9)]
        pick = tl.choose_benchmark(closes, as_of="2025-03-01")
        self.assertEqual(pick["index"], self.names[1])

    def test_no_history_returns_none(self):
        pick = tl.choose_benchmark(self.closes, as_of="2024-06-01")
        self.assertIsNone(pick["index"])

    def test_monthly_schedule(self):
        sched = tl.benchmark_schedule(self.closes, "2025-02-01", "2025-04-30")
        self.assertEqual([s["as_of"] for s in sched], ["2025-02-01", "2025-03-01", "2025-04-01"])
        self.assertTrue(all(s["index"] == self.names[1] for s in sched))


class Drawdown(unittest.TestCase):
    def test_strategy_kill_strictly_over_8pct(self):
        self.assertEqual(tl.strategy_killed([100, 92]), (False, None))  # exactly 8%
        self.assertEqual(tl.strategy_killed([100, 125, 114.9, 130]), (True, 2))
        self.assertAlmostEqual(tl.max_drawdown([100, 120, 90, 130]), 0.25)
        self.assertEqual(tl.max_drawdown([]), 0.0)

    def test_portfolio_limit_5_or_8(self):
        self.assertEqual(tl.portfolio_dd_limit(False), 0.05)
        self.assertEqual(tl.portfolio_dd_limit(True), 0.08)
        port = [100, 100, 94, 93]
        flat_bench = [100, 100, 100, 100]
        falling_bench = [100, 100, 95, 94]
        # 6% down with a flat market breaches 5%.
        self.assertEqual(tl.portfolio_breach(port, flat_bench), 2)
        # same path with the market also falling: 7% < 8%, no breach.
        self.assertIsNone(tl.portfolio_breach(port, falling_bench))
        self.assertEqual(tl.portfolio_breach([100, 91], [100, 90]), 1)

    def test_portfolio_breach_length_mismatch(self):
        with self.assertRaises(ValueError):
            tl.portfolio_breach([100, 99], [100])


class Phases(unittest.TestCase):
    def test_phase_of(self):
        self.assertEqual(tl.phase_of("2018-12-31"), "out")
        self.assertEqual(tl.phase_of("2019-01-01"), "warmup")
        self.assertEqual(tl.phase_of("2020-12-31"), "warmup")
        self.assertEqual(tl.phase_of("2021-01-01"), "prove")
        self.assertEqual(tl.phase_of("2025-12-31"), "prove")
        self.assertEqual(tl.phase_of("2026-01-01"), "live")
        self.assertEqual(tl.phase_of("2026-12-05"), "live")


class Fluke(unittest.TestCase):
    def test_bh(self):
        self.assertEqual(tl.bh_survivors([0.01, 0.04, 0.03, 0.5], q=0.10), [True, True, True, False])
        self.assertEqual(tl.bh_survivors([0.2, 0.3], q=0.10), [False, False])
        self.assertEqual(tl.bh_survivors([], q=0.10), [])
        # m_total counts tests run but not passed in (every test ever run).
        self.assertEqual(tl.bh_survivors([0.04], q=0.10, m_total=10), [False])

    def test_deflated_sharpe(self):
        psr = tl.deflated_sharpe(0.1, n_trials=1, n_obs=252)
        # one trial: SR0 = 0, plain probabilistic Sharpe ratio.
        expect = tl._norm_cdf(0.1 * math.sqrt(251) / math.sqrt(1 + 0.5 * 0.01))
        self.assertAlmostEqual(psr, expect, places=9)
        many = tl.deflated_sharpe(0.1, n_trials=100, n_obs=252, trials_sr_var=0.01)
        self.assertLess(many, psr)
        self.assertGreater(tl.deflated_sharpe(0.3, 100, 252, trials_sr_var=0.01), many)
        with self.assertRaises(ValueError):
            tl.deflated_sharpe(0.1, n_trials=0, n_obs=252)

    def test_placebo_p(self):
        self.assertAlmostEqual(tl.placebo_p(0.05, [0.0, 0.01, 0.06, -0.02]), 2 / 5)
        self.assertAlmostEqual(tl.placebo_p(0.10, []), 1.0)


class SignalAdapters(unittest.TestCase):
    def test_flow_rows_t235(self):
        rows = [
            {"company": "INE001A01036", "date_known": "2023-05-02", "signal": "bulk_buy",
             "direction": "up", "strength": 2.5, "detail": "x"},
            {"company": "INE001A01036", "date_known": "2023-05-03", "signal": "pledge_up",
             "direction": "down", "strength": None, "detail": ""},
        ]
        sigs = tl.from_flow_signal_rows(rows)
        self.assertEqual([s.direction for s in sigs], [1, -1])
        self.assertEqual(sigs[0].source, "T-235")
        self.assertEqual(sigs[0].name, "bulk_buy")
        self.assertEqual(sigs[0].date_known, "2023-05-02")
        with self.assertRaises(ValueError):
            tl.from_flow_signal_rows([dict(rows[0], direction="sideways")])

    def test_factor_rows_t211(self):
        rows = [{"company": "INE002A01018", "date_known": "2024-01-31", "factor": "mom_12_1",
                 "sign": -1, "score": 1.7}]
        (s,) = tl.from_factor_scores(rows)
        self.assertEqual((s.source, s.name, s.direction, s.strength), ("T-211", "mom_12_1", -1, 1.7))


class OrderGate(unittest.TestCase):
    def _sig(self, **kw):
        base = dict(company="INE001A01036", date_known="2023-05-02", source="T-235",
                    name="bulk_buy", direction=1, strength=1.0, detail="")
        base.update(kw)
        return tl.Signal(**base)

    def test_accept_and_size(self):
        d = tl.gate_order(self._sig(), as_of="2023-05-02", raw_price=250.0,
                          adv=20_000_000.0, desired_value=5_000_000.0)
        self.assertTrue(d.accepted)
        # strategy capital 10% of Rs 1 cr = 10 lakh; ADV cap 20 lakh -> 10 lakh.
        self.assertEqual(d.value, 1_000_000.0)
        self.assertIn("strategy_cap", d.reasons)

    def test_adv_binds(self):
        d = tl.gate_order(self._sig(), as_of="2023-05-02", raw_price=250.0,
                          adv=3_000_000.0, desired_value=5_000_000.0)
        self.assertEqual(d.value, 300_000.0)
        self.assertIn("adv_cap", d.reasons)

    def test_rejections(self):
        future = tl.gate_order(self._sig(date_known="2023-05-03"), as_of="2023-05-02",
                               raw_price=250.0, adv=2e7, desired_value=1e5)
        self.assertFalse(future.accepted)
        self.assertIn("lookahead", future.reasons)
        short = tl.gate_order(self._sig(direction=-1), as_of="2023-05-02",
                              raw_price=250.0, adv=2e7, desired_value=1e5)
        self.assertFalse(short.accepted)
        self.assertIn("long_only", short.reasons)
        penny = tl.gate_order(self._sig(), as_of="2023-05-02", raw_price=8.0,
                              adv=2e7, desired_value=1e5)
        self.assertFalse(penny.accepted)
        self.assertIn("penny", penny.reasons)
        no_adv = tl.gate_order(self._sig(), as_of="2023-05-02", raw_price=250.0,
                               adv=None, desired_value=1e5)
        self.assertFalse(no_adv.accepted)
        self.assertIn("no_adv", no_adv.reasons)
        self.assertEqual(no_adv.value, 0.0)

    def test_penny_exception_passes(self):
        d = tl.gate_order(self._sig(), as_of="2023-05-02", raw_price=8.0, adv=2e7,
                          desired_value=1e5, structural_shift=True, technical_confirm=True)
        self.assertTrue(d.accepted)
        self.assertIn("penny_exception", d.reasons)


if __name__ == "__main__":
    unittest.main()
