# T-027 — Trading limits for the shared backtest harness

Ticket T-027. Authority: `tasks/FRAMEWORK.md` sections 2-5. Written 2026-12-05.

## What exists now

`reality_engine/processing/trading_limits.py` holds every FRAMEWORK limit a backtest must obey, as pure stdlib functions with no database. The accept gate is `python -m pytest reality_engine/tests/test_trading_limits.py -q`.

| FRAMEWORK rule | Section | Function or constant |
|---|---|---|
| Cash equities, long only | 2 | `gate_order` rejects `direction != +1` (`long_only`) |
| Capital ₹1 cr (₹10 cr only for capacity curves) | 2 | `CAPITAL_INR`, `CAPACITY_CAPITAL_INR` |
| Position ≤ 10% of average daily traded value | 2 | `adv_traded_value`, `max_position_value`, `cap_position` |
| Under ₹10 excluded unless structural shift and technical confirmation | 2 | `penny_eligible` |
| 0.30% per round trip | 2 | `ROUND_TRIP_COST`, `net_return` |
| Scored after tax (STCG/LTCG) | 2 | `post_tax_gain` (rates from `sip_backtest.TAX_SCHEDULE`) |
| Best of 5 indices, chosen in advance, trailing 12 months, re-chosen monthly | 3 | `choose_benchmark`, `benchmark_schedule` |
| New strategy gets 10% of capital | 4 | `STRATEGY_ALLOCATION`, the default `strategy_capital` in `gate_order` |
| Strategy killed at drawdown > 8% | 4 | `strategy_killed`, `max_drawdown` |
| Portfolio drawdown 5%, 8% when the benchmark also falls | 4 | `portfolio_dd_limit`, `portfolio_breach` |
| 2019-2020 warm-up, 2021-2025 prove, 2026 live | 5 | `phase_of` |
| Fluke control: false discovery, deflated test, placebo | 5 | `bh_survivors` (with `m_total` = every test ever run), `deflated_sharpe`, `placebo_p` |

Choices the framework leaves open, made here and logged by `limits_summary()`:
- The ADV window is 20 sessions and needs at least 5 valid ones; with no ADV the order is rejected (`no_adv`).
- The cost is a flat 0.30% taken off the round-trip return.
- The benchmark is chosen from closes strictly before the period's first day. The base close is the last one on or before that day minus 12 months. An index without both closes is listed in `missing` and is never fatal.
- Portfolio drawdown is measured from the running peak. The market counts as falling when the benchmark's close is below its close on the portfolio's peak day.
- Tax rates are the Finance (No. 2) Act 2024 schedule held in `sip_backtest.TAX_SCHEDULE`. Verify them against the current Finance Act before live use (FRAMEWORK §2).

## Signal interface (T-211, T-235)

Both feeds become one `Signal(company, date_known, source, name, direction, strength, detail)`:
- `from_flow_signal_rows(rows)` reads the T-235 `flow_signal` schema (`company, date_known, signal, direction up/down, strength, detail`; see `reality_engine/research/flow_signals.py`).
- `from_factor_scores(rows)` reads per-stock T-211 factor rows (`company, date_known, factor, sign, score`). The `sign` is the rewarded sign from `factor_rewards.rewarded_at`, and the score is the stock's factor value on that date.

`gate_order(signal, as_of=, raw_price=, adv=, desired_value=)` returns `OrderDecision(accepted, value, reasons)`. It rejects on `lookahead` (`date_known > as_of`), `long_only`, `penny` or `no_price`, and `no_adv`. It then sizes the order to the smaller of the strategy allocation (`strategy_cap`) and 10% of ADV (`adv_cap`). A down signal can only close or avoid a position; it never opens a short.

## Audit of the existing backtests (2026-12-05)

Neither existing backtest follows the FRAMEWORK. Both were built before 2026-10-08 and have not been rewired. Each row below states what the module does today.

| Rule | `desk_backtest.py` | `sip_backtest.py` |
|---|---|---|
| Capital | ₹10 cr lump sum (`DESK_INITIAL_CASH`), not ₹1 cr | ₹1 L SIP plus ₹50k a month (a benchmark leg, not a strategy book) |
| Long only | Long only in the book: a SELL thesis exits a holding at the close and never opens a short | Long only |
| ADV cap | None; sizes only by sector cap and cash | None |
| Penny gate | None | None (Nifty 50 only) |
| Cost | STT 0.1% per side + 5 bps other charges + 50 bps impact prior (assumed) ≈ 0.75% round trip, not 0.30% | STT 0.1% per side + 5 bps ≈ 0.25% round trip |
| Post-tax | Yes (FIFO from `sip_backtest`) | Yes |
| Benchmark | Fixed grid: Nifty 50 / Midcap 150 / Smallcap 250 / Microcap 250, not the best of the 5 framework indices chosen in advance | Equal-weight Nifty 50 |
| Strategy allocation 10% | None | None |
| Strategy kill > 8% | None; F2 uses the old "+500 bps in 30 days" kill | None |
| Portfolio drawdown 5%/8% | Reports drawdown only | Reports against a 40% tolerance band |
| Evidence window | Starts 2021-10-27; no prove/live split | 2021-10-27 → 2026-09-23; no split |
| Fluke control | Shuffle-entry placebo per cell; no BH, no deflated Sharpe | None |

**Next step, ticket T-258 (not done in T-027):** a strategy runner on the T-027 module. It would feed `Signal`s through `gate_order` each day, track each strategy's NAV with `strategy_killed`, check the book with `portfolio_breach` against `benchmark_schedule`, run 2021-2025 with `phase_of` = prove and then 2026 day by day, and log every test in the one ledger for `bh_survivors` and `deflated_sharpe`. `desk_backtest` and `sip_backtest` stay as they are until that runner replaces them. Their numbers do not count as FRAMEWORK evidence.
