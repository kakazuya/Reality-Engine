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

## Money, universe and sizing

- Capital Rs 1 crore, long-only cash equities, monthly review: signal on
  the month-end close, trade at the next session's open. Cash earns 0%.
- Eligible only with 20-session average daily traded value at least
  Rs 50 lakh (causal, from the cached ADV matrix) and raw price at least
  Rs 10 on the signal date.
- Each position is at most `0.10 * ADV20`. The engine also records how
  many sessions building it at 2% of ADV per day would need (in the
  trial result and post-mortem); execution itself is at the rebalance open.
- Cost is 0.30% per round trip (0.15% a side on traded value).
- Tax: FIFO lots, short/long split at 365 days, ST and LT gains netted
  within each financial year (same-year set-off; a later loss refunds tax
  already charged that year). Rates and the LT exemption come from the
  snapshot `tax_rules` table when present, else the `sip_backtest`
  schedule (they agree: STCG 15% then 20% from 2024-07-23, LTCG 10% then
  12.5%, exemption Rs 1,00,000 then Rs 1,25,000). ST/LT cross-bucket
  set-off is not modelled, matching `forward_backtest`. Both after-tax
  and pre-tax (cost-only) NAVs are reported.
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

## Verification

`python -m pytest -q reality_engine/tests/test_factor_loop.py` (9 tests,
empty `REALITY_DATA_ROOT`): brief index numbers reproduce on `index_tri`;
a synthetic 20-stock panel with one doubling winner reproduces the
hand-computed NAV, cost and tax to the rupee; FY tax netting and rates
check by hand; the 2026 guard refuses without a lock record; ledger
appends allocate W3 ids atomically and `recompute_global_stats` counts
them; `known_at` after the signal date is never used; errored trials
still get a row. Existing `test_strategy_runner.py` and
`test_forward_backtest.py` still pass (37 tests). Live stores under
`reality_engine/data/*.db` are not touched; the snapshot is read-only.
