# Fast trial engine for the factor loop (T-275)

`reality_engine/research/factor_loop.py` runs one factor hypothesis as a
full Rs 1 crore cash-equity book, scores it after cost and tax against each
of the five FRAMEWORK indices separately, appends one row to the shared
T-258 ledger, and writes a post-mortem skeleton. It exists so hundreds of
W3 trials and W5 books can run against the same honest accounting instead
of one-off scripts.

## Run it

```powershell
$env:PYTHONPATH = '.'
python -m reality_engine.research.factor_loop run specs.json `
  --snapshot D:/.../truth_2026-12-08.duckdb `
  --panel D:/RealityEngine/t260_v5/forward_panel.parquet `
  --extra-feature extra.parquet   # optional, repeatable
```

`specs.json` is a list of trial objects (or `{"specs": [...]}`). In Python:

```python
from reality_engine.research import factor_loop as fl
results = fl.run_trials(specs, workers=1, snapshot=snap, panel_path=panel)
one = fl.run_trial(spec, data)          # data pre-built once for a batch
done = fl.postmortem_complete("W3-0001")
```

Inputs are explicit: snapshot (read-only DuckDB), panel parquet, optional
extra feature parquets keyed `(date, entity_id)` or `(date, isin)`. Extra
features join point-in-time: the latest row with `known_at <= signal date`
(`date` when `known_at` is absent) is used, so a value known after the
month-end signal never leaks into that month's selection.

Future-outcome columns are refused everywhere a signal input is taken
(`TrialSpec` construction, signal preparation, filter/veto masks and
extra-feature joins all raise `ValueError`): `ret_ex_6m/12m/24m`,
`known_6m/12m/24m`, `fwd_1y_rev/pat/ocf`, `fwd_1y_known_date`, the
derived `realised_*_1y` family and `excess_126`/`excess_252`, matched by
the patterns `ret_ex_*`, `known_*`, `fwd_1y_*`, `realised_*`, `excess_*`,
`surprise_*` and any other `fwd_*` name. They may be used only as the
evaluation target. Point-in-time estimate columns stay usable:
`fwd_ey_1y*`, `fwd_pe_1y`, `fwd_ocf_yield_1y`, `fwd_p_sales_1y`,
`fwd_ev_ebitda_1y`, `fwd_ebitda_ev_1y`, `fwd_value_rank`,
`fwd_vs_ttm_ey_spread`, `fwd_valuation_guard` and `est_*` (checked
against `STAGE2_V2_OPTIONAL_FACTORS` and the panel schema; every
legitimate `fwd_*` column in the schema is allowlisted).

## TrialSpec

Frozen dataclass; `spec_hash()` is a stable 12-hex hash over every economic
field, and `to_dict`/`from_dict` round-trip through JSON. `trial_id`
(`W3-<NNNN>`) is allocated by the engine under the ledger lock, never
chosen by the caller, and is excluded from the hash.

| Field | Meaning |
|---|---|
| `hypothesis`, `expected` | Free text carried into the ledger and post-mortem |
| `score` | List of `(column, sign, weight)`; percentile ranks per date, signed weights folded in exactly like `forward_backtest.compute_composite_score` |
| `filters`, `vetoes` | `{column, op, value}` rules (`>= <= > < == != in`); filters restrict the ranked pool, vetoes drop names at selection (slots backfill) |
| `n_stocks` | 15 to 30 (validated) |
| `weighting` | `equal`, or `inv_vol` capped (reuses `forward_backtest` capped inverse-vol weights) |
| `rank_buffer` | 0 = off; else hold a name until its rank falls below this (at least `n_stocks`) |
| `cash_rule` | `none`, `regime` (NIFTY 500 vs 200-day mean, reuses `_causal_regime_scale_weight`), or `drawdown` (reuses `_causal_dd_brake_scale` at rebalance) |
| `stop_rule` | Optional `{"pct": ...}` and/or `{"atr_mult": ...}` trailing stop (reuses `_compute_trailing_stop_dist`) |
| `phase` | `learn`, `check`, or `prove` (one 2021-2025 path, sliced for the verdict); `live` needs `lock_id` |
| `index_gate`, `breadth_gate`, `dd_brake_daily`, `vol_target`, `sector_cap`, `tax_aware_hold` | Engine v2 daily risk rules, all default off; see "Engine v2" below |

## Money, universe and sizing

- Capital Rs 1 crore, long-only cash equities, monthly review: signal on
  the month-end close, trade at the next session's open. Cash earns 0%.
- Eligible only with 20-session average daily traded value at least
  Rs 50 lakh (causal, from the cached ADV matrix), backed by at least
  15 valid sessions, and raw price at least Rs 10 on the signal date.
  The shared `trading_limits` ADV helper still uses its minimum of
  5 valid sessions for other callers; 15 is this engine's universe test
  only (`ENGINE_ADV_MIN_SESSIONS`).
- Each position is at most `0.10 * ADV20`. The engine also records how
  many sessions building it at 2% of ADV per day would need (in the
  trial result and post-mortem); execution itself is at the rebalance open.
- Cost is 0.30% per round trip (0.15% a side on traded value).
- Tax: FIFO lots, short/long split at 365 days. Each realised gain is
  taxed at the rate in force on its own sale date — snapshot `tax_rules`
  rows `stcg_rate` (0.15 to 2024-07-22, then 0.20), `ltcg_rate` (0.10,
  then 0.125) and `ltcg_exemption_inr` (Rs 1,25,000 from 2024-04-01),
  else the `sip_backtest` schedule (same split at 2024-07-23, exemption
  Rs 1,00,000 then Rs 1,25,000) — so the 2024-07-23 change never
  re-taxes earlier FY gains at the new rate. Fragments are pooled per
  FY by bucket and sell-date rate regime and the FY total is
  re-totalled on each sale (a later loss still refunds tax already
  taken that year): losses net within the same bucket first (ST vs ST,
  LT vs LT; a loss pool offsets the latest other-regime gain pools
  first), an excess short-term loss then offsets long-term gains in the
  same FY before the LT exemption, and a long-term loss never offsets
  short-term gains. The LT exemption is consumed chronologically on the
  remaining LT gains up to the largest cap in force that year. The
  `cess_rate`/`surcharge_cap_cg` rows in `tax_rules` are ignored, by
  this engine and by the repo schedule alike — no cess is charged.
  Both after-tax and pre-tax (cost-only) NAVs are reported.
- Deliberate differences from `run_portfolio_book`: full capital instead
  of the 10% allocation slice, veto backfill instead of wasted slots,
  drawdown brake applied at rebalance only, no strategy-kill liquidation
  (the verdict's drawdown leg replaces it).

## Verdict, statistics and ledger

For learn (2021-2023), check (2024-2025) and prove (2021-2025) the engine
reports strategy CAGR, annual Sharpe (rf = 0, daily), Sortino and maximum
drawdown after cost and tax, beside each index's `tri` (pre-tax) numbers
and an information column: the index's CAGR after buy-and-hold tax on
Rs 1 crore. An index is **beaten** only if strategy CAGR and Sharpe are
higher and maximum drawdown no deeper in learn **and** check **and**
prove. Output is `n_beaten` (0-5) and `passes_all_five`.

Per trial: a one-sided Newey-West p-value on daily excess return over the
strongest index by CAGR in the ledger window; 20 same-date score shuffles
(placebo p on cost-only excess CAGR — fast path reuses the observed cash
scales and runs without trailing stops or tax, so read it as a selection
null, not a full re-simulation); and a shuffled-month-order test (20
recompositions of monthly pre-tax returns, p on maximum drawdown).
The shuffle is recorded in the ledger and post-mortem as
`placebo_basis=pre_tax_cost_only`. The placebo p-value is
anti-conservative when after-tax excess is small, because tax drag is
absent from both the observed and null placebo paths.

Every trial, failed ones included, appends one row to
`D:/RealityEngine/backtest_ledger/trials.csv` in the existing schema
(`book` = trial id, `book_key` = `trial@spec_hash`, `book_set` recorded in
`runs.jsonl` as `w3_factor_loop`), so `recompute_global_stats` counts it
in `m_total_cumulative`, global BH q-values and deflated Sharpe. Appends
take the `.lock` file in the ledger directory, allocate the trial id
inside the lock, and replace files atomically. A re-run of the same spec
gets a new trial id and a new row.

## Post-mortems and the 2026 guard

Each trial writes `tasks/backtests/postmortems/<trial_id>.md`: hypothesis
and expected, the 5×3 results table, by calendar year, by NIFTY 500
regime, by sector and size tercile (top contributors and detractors by
P&L), month hit rate, five best and five worst holdings, placebo result,
and empty `## Why it worked or failed` / `## Next trial and why` sections
marked `TODO`. `postmortem_complete(trial_id)` is False while any TODO
remains.

Any window touching 2026 (`phase="live"`) is refused unless `--lock-id`
names a record under `D:/RealityEngine/w3/locks/`; each live look is
logged to `D:/RealityEngine/objective/live_looks.jsonl`. A refused look
writes no ledger row.

## Speed and cache

Price, ADV and return matrices build once per snapshot and cache as one
parquet file (`px_<snapshot>.parquet`, about 100 MB for the 2026-12-08
snapshot over panel entities) under `D:/RealityEngine/w3/cache/`; later
runs read it and only fetch entities the panel adds. Measured on this
machine: cold build plus two demo trials 94 s wall; warm single trials
9.2 s (value) and 14.3 s (momentum) including 20 placebos — inside the
15 s target, with little headroom on the momentum trial.

## Demo trials (truth_2026-12-08, panel t260_v5)

Both are top-20 equal-weight monthly books, no filters, vetoes, cash rule
or stop. Neither beats any index in all three windows.

| Trial | Score | Prove CAGR (after tax) | Prove Sharpe | Prove maxDD | NW p | Placebo p | Costs + tax (Rs) |
|---|---|---|---|---|---|---|---|
| W3-0001 | `fwd_ey_1y_secz` | +16.3% | 0.79 | -32.8% | 0.772 | 0.667 | 9,87,882 + 28,45,897 |
| W3-0002 | `mom_12_1` | +23.6% | 1.11 | -36.8% | 0.467 | 0.048 | 14,41,374 + 45,13,303 |

Strongest index on prove is NIFTY MIDCAP 150 (+23.8% CAGR, Sharpe 1.39,
maxDD -21.1%). The value book was strong in learn (+34.8%, Sharpe 1.50)
and collapsed in check (-7.4%, Sharpe -0.22). The momentum book was weak
in learn (+22.0% against +30% to +33% for the smallcap indices) and strong
in check (+26.5%, Sharpe 1.19), finishing just behind the strongest index
on CAGR but well behind on Sharpe and drawdown. Ledger `m_total_cumulative`
moved 459 to 461 with these two rows. Researcher conclusions belong in
the two post-mortems' TODO sections, not here.

### Fix round 1 re-run (T-275, 2026-12-09, temp ledger copy only)

After the future-column refusal, the sale-date tax fix (with
cross-bucket set-off) and the 15-session ADV universe test, both demo
specs were re-run into a temporary copy of the ledger (allocated
W3-0003/W3-0004 there; the real `D:/RealityEngine/backtest_ledger/` was
not written — logging these re-runs is a separate decision). Neither
re-run beats any index (0/5), as before.

| Demo spec | Window | Original CAGR | Re-run CAGR | Original tax (Rs) | Re-run tax (Rs) |
|---|---|---|---|---|---|
| W3-0001 `fwd_ey_1y_secz` | learn / check / prove | +34.8% / -7.4% / +16.3% | +34.78% / -7.26% / +16.38% | 28,45,897 | 27,77,312 |
| W3-0002 `mom_12_1` | learn / check / prove | +22.0% / +26.5% / +23.6% | +21.97% / +26.94% / +23.78% | 45,13,303 | 43,17,024 |

Costs moved only with the cash path (W3-0001 Rs 9,87,882 to Rs 9,88,676;
W3-0002 Rs 14,41,374 to Rs 14,45,755). For W3-0002 the rate fix alone is
worth Rs 198,432 on the original fragments (5% of the Rs 39,68,648
pre-change FY25 ST net); the re-run tax falls by Rs 196,279, the small
difference being intra-FY25 cash knock-on once earlier gains keep their
15% rate. W3-0001's Rs 68,585 tax fall includes the FY25 cross-bucket
set-off (a short-term loss year against long-term gains). Re-run
placebo p-values are unchanged in substance (0.667 and 0.048) and now
recorded with `placebo_basis=pre_tax_cost_only`.

## Engine v2: daily-evaluated risk rules (T-289)

All v2 rules are new `TrialSpec` fields, **default off** (`None`): a spec
that sets none of them hashes, selects, trades and scores exactly as
before (unset v2 fields are dropped from `spec_hash()`, so stored trial
hashes such as W3-0013's `e4e7ec0bd718` are unchanged). The daily rules
are evaluated at every session close on closes up to that day only and
trade at the **next session's open**, pro rata; a daily scale landing on
a monthly rebalance day folds into that rebalance instead of trading
twice. Combined daily exposure is the product of the active rule
scales. Costs and tax apply to every v2 trade (same FIFO/FY tax path).
Pending trailing stops still execute first at the open.

| Field | Shape | Semantics |
|---|---|---|
| `index_gate` | `{index, sma_days, mode, confirm_days}` | Index is one of `NIFTY 500`, `NIFTY SMALLCAP 250`, `NIFTY MIDCAP 150`, `BSE Sensex`, `BSE 250 SmallCap`, `BSE IPO` (any case accepted in spec). Off after `confirm_days` consecutive closes below the trailing `sma_days` mean (full window required), on again after that many closes at/above it. Off scale: `mode="all_cash"` → 0, `"half"` → 0.5. On re-entry the book is re-bought at the next open into the most recent month-end target weights (stored pre-fold), re-checked at the prior close for ADV ≥ Rs 50 lakh with 15 sessions, price ≥ Rs 10, and no pending stop. |
| `breadth_gate` | `{sma_days, off_below, on_above, mode}` | Daily share of names (full finite window in the close matrix) closing above their own trailing `sma_days` mean. Off when share `< off_below`, on when `> on_above`, holds state between (hysteresis); `mode` as above. |
| `dd_brake_daily` | `{start, full, min_scale, power, recover_frac, cooldown_days}` | Daily scale from the existing convex `_causal_dd_brake_scale` on after-tax drawdown from the running peak. At `full` it latches at `min_scale` until drawdown recovers to `(1 - recover_frac)` of the worst latched drawdown or `cooldown_days` sessions pass (first wins), then returns to the convex scale. |
| `vol_target` | annual vol float, or `{target_vol, lookback}` | Scale `min(1, target_vol / trailing realised vol)`, vol = std of the book's last `lookback` (default 20) daily after-tax NAV returns × √252. 1.0 until 5 returns exist. |
| `sector_cap` | int or `{max_per_sector}` | At most that many selected names per panel `sector` at a rebalance; unknown sector counts as its own per-name group. Applied inside `_select`, so the fast placebo path sees it too. |
| `tax_aware_hold` | bool / int days / `{days}` (default True = 30) | At a monthly rebalance, a sell/trim is deferred when the oldest lot is within `days` of the 365-day long-term line, the position gain at the exec price is positive, no stop is pending/triggered, and the name is still in the ranked eligible pool (ADV + price pass at the signal date). Counted in the result. Daily gate/brake sells override the hold. |

Reporting: every result carries `result["v2"]` — days in cash (no
holdings at close), days cash over half, turnover (traded value / mean
NAV), total daily-rule trades and a per-rule breakdown (`trades`,
`events`, `off_days`), sector-cap rejections, tax-aware deferred
sells, the executed daily trade log and the daily scale by date. The
post-mortem gains an `## Engine v2 daily risk rules` section with the
same numbers; the ledger row gains `v2_days_in_cash`, `v2_gate_trades`
(index + breadth), `v2_brake_trades`, `v2_vol_trades`, `v2_turnover`,
`v2_deferred_tax_sells`. Trade attribution is shared: when several
rules change scale the same night, that open's trade count is credited
to each changed rule. The cost-only fast placebo path still reuses
observed monthly scales only and does not re-simulate daily trades.

Batch research: `fl.run_grid(base_spec, variants, data=...)` runs
dict-overrides or `TrialSpec` variants in one process over one shared
`EngineData` (price cache built once); extra kwargs forward to
`run_trials`.

Demo evidence (9 Dec 2026, temp ledger copy only — real
`D:/RealityEngine/backtest_ledger/` untouched; `placebo_draws=0`, warm
cache, ~1 s per trial). Base spec is W3-0013 (`ttm_pat_yoy` top-20
equal-weight prove; its stored hash reproduces, and default-off prove
numbers reproduce to the displayed rounding: CAGR +33.0%, Sharpe 1.40,
maxDD −28.4%).

| Variant (prove 2021-2025, after tax) | CAGR | Sharpe | maxDD | Costs (Rs) | Tax (Rs) | Daily trades | Days in cash |
|---|---|---|---|---|---|---|---|
| baseline (v2 off) | +33.0% | 1.40 | −28.4% | 15,47,191 | 63,55,783 | 0 | 0 |
| (a) index_gate NIFTY 500 sma200 | +33.2% | 1.58 | −19.0% | 19,25,729 | 68,62,631 | 360 | 199 |
| (b) index_gate NIFTY SMALLCAP 250 sma100 | +29.7% | 1.56 | −19.8% | 23,98,969 | 58,09,765 | 780 | 348 |
| (c) breadth gate sma50 (off <35%, on >45%) | +24.9% | 1.40 | −20.9% | 17,47,376 | 43,91,387 | 620 | 374 |
| (d) dd_brake_daily start 4% full 12%, `cooldown_days=20`, `recover_frac=0.5` (default), `min_scale=0.10`, `power=1.5` (defaults) | +14.4% | 1.14 | −14.3% | 9,77,429 | 19,65,514 | 9,932 | 0 |
| (e) vol_target 15% | +23.4% | 1.26 | −22.0% | 19,44,922 | 39,26,572 | 17,794 | 0 |

Caveats: demo (d) needs `cooldown_days=20`; with the default (`cooldown_days` unset) the same brake gives +12.2% / -13.4% (second check, own loop). Index and breadth SMA windows count market sessions from `MARKET_START` 2020-09-01, so a 200-day gate has no signal until about June 2021 and the first months of 2021 are ungated. The ledger placebo reuses the monthly scales and gives the null no daily protection, so `placebo_p` is biased toward passing for v2 trials; `passes_all_five` does not use it. `sector_cap` treats each unknown-sector name as its own group, so unknowns are effectively exempt. (d) and (e) change scale most days, so their trade counts are
inflated by many tiny pro-rata trims (turnover stays 38x/61x — the
trades are small); a minimum-trade band for those two rules is a
follow-up if they are promoted. W3-0040's exact stored spec text was
not recoverable from the ledger (hypothesis string truncated), so its
reproduction is covered by the hash-preserving default-off tests and
the W3-0013 real-data reproduction above, not a direct re-run.

## Verification

`python -m pytest -q reality_engine/tests/test_factor_loop.py
reality_engine/tests/test_strategy_runner.py
reality_engine/tests/test_forward_backtest.py` (67 tests, empty
`REALITY_DATA_ROOT`): brief index numbers reproduce on `index_tri`;
a synthetic 20-stock panel with one doubling winner reproduces the
hand-computed NAV, cost and tax to the rupee; FY tax netting, the
2024-07-23 rate-change hand checks (ST and LT, cess row ignored) and
cross-bucket set-off check by hand; every future-outcome column is
refused as score/filter/veto and in extra-feature joins while every
legitimate estimate column is accepted; the engine ADV test needs
15 sessions while the shared helper stays at 5; the 2026 guard refuses
without a lock record; ledger appends allocate W3 ids atomically,
record `placebo_basis=pre_tax_cost_only` and `recompute_global_stats`
counts them; `known_at` after the signal date is never used; errored
trials still get a row. Live stores under `reality_engine/data/*.db`
are not touched; the snapshot is read-only.

## Fix log
- 9 Dec 2026 (T-275): extra-feature joins sort both sides on the time key only (`merge_asof` rejected the earlier entity-then-date order with many entities) and now normalise `known_at` and the signal date to `datetime64[ns]` before `merge_asof` (a parquet written at microsecond precision raised a merge-key dtype error on the first batch run); test `test_extra_feature_join_accepts_mixed_datetime_precision`. Also: the future-outcome blocklist is case-insensitive, and an engine built without the ADV sessions matrix fails closed (no name tradable).
