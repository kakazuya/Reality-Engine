# T-258: continuous FRAMEWORK strategy runner and cumulative trial ledger

Code: `reality_engine/research/strategy_runner.py`, `reality_engine/research/forward_backtest.py`.
Tests: `reality_engine/tests/test_strategy_runner.py`, `reality_engine/tests/test_forward_backtest.py`
(synthetic tests, no store read; run with `REALITY_DATA_ROOT` set to an empty temp dir, T-255).

## What it does
One command re-runs every registered FRAMEWORK book over **Prove (2021-01-01 to 2025-12-31)** and **Live (2026)**
and adds every result to one cumulative ledger. FRAMEWORK s5: "Every test ever run is logged in one ledger
(passes and failures), and promotion must survive statistics that correct for the number of tests tried."

It adds no execution logic. Books run through `forward_backtest.run_stage3_comparison` ->
`run_portfolio_book` -> `processing/trading_limits.py`, the same path as T-260 Stage 3. Inputs load with
the same functions and windows as `forward_backtest.run_cli`, and the snapshot is opened read-only.

```
python -m reality_engine.research.strategy_runner --if-stale          # run only if something changed
python -m reality_engine.research.strategy_runner --check-only        # print stale/up_to_date, run nothing
python -m reality_engine.research.strategy_runner --books t258 --workers 6
```

| Flag | Default | Meaning |
|---|---|---|
| `--snapshot` | newest `truth_*.duckdb` | Searched in `$REALITY_DATA_ROOT/snapshots`, then `reality_engine/data/snapshots/` (this checkout), then the laptop-main path. The newest name date wins; mtime breaks ties. |
| `--panel` | `D:/RealityEngine/t260_v3/forward_panel.parquet` | T-260 v3 forward panel (read only) |
| `--reg30-vetoes` | `D:/RealityEngine/t260_v3/bse_reg30_vetoes.parquet` | BSE Reg-30 vetoes (read only; skipped if missing) |
| `--ledger-dir` | `D:/RealityEngine/backtest_ledger` | Where the ledger lives |
| `--books` | `all` | `v1`, `v2`, `v3`, `t258`, `t262`, `all` (= V1 + V2 + V3 + T258 + T262, 22 books) |
| `--workers` | 6 on the CLI; 1 in `run()` | Passed to `run_stage3_comparison` (ProcessPoolExecutor). Results match a 1-worker run exactly (tested). |
| `--if-stale` | off | If the fingerprint is already in `runs.jsonl`, prints `{"status": "up_to_date", ...}` and exits 0 |
| `--check-only` | off | Prints `stale` or `up_to_date` with the fingerprint parts; writes nothing |

**Fingerprint** = sha256 of the snapshot file name, the snapshot mtime, the panel mtime, the Reg-30 mtime and
the book-set hash. The book-set hash covers every `BookSpec` field of every book, in order. A new snapshot, a
rebuilt panel, new vetoes or any book change makes the ledger stale. Nothing else does.

**The scheduled job is pinned (8 Dec 2026).** `scheduled-task:5741ec2b` passes `--snapshot reality_engine/data/snapshots/truth_2026-12-05.duckdb`: the default takes the newest snapshot (now 12-08) but the panel and veto defaults are `t260_v3`, which would mix old and new data and write Prove and Live rows. Remove the pin only when Shivam moves the ledger to the new data, with `--panel` and `--reg30-vetoes` from the same build.

## The ledger (`--ledger-dir`)
| File | Content |
|---|---|
| `runs.jsonl` | One line per executed run, append only: `run_id`, `ran_at_utc`, `snapshot`, `fingerprint`, `components`, `book_set`, `book_set_hash`, `breadth_gate_available`, `workers`, `n_books_run`, `n_rows`, `seconds`. |
| `trials.csv` | Every `(fingerprint, phase, book_key)` result ever produced. A forced rerun with the same fingerprint keeps only the latest row. Columns: every `run_portfolio_book` metric; the run's own stats renamed to `run_n_trials`, `run_bh_q`, `run_bh_survive` and `run_deflated_sharpe`; then the global columns below. |
| `scoreboard.csv` / `scoreboard.md` | The latest Prove and Live result per strategy, side by side, ranked. |

The ledger files are small text files. Each one is rewritten whole through a temp file and `os.replace`;
no store is written (SSD protocol C.12). `ssd_write_lint.py` reports 0 findings.

### Honest global statistics (the point of T-258)
- **Trial identity** is `book_key = name@spec_hash`. The spec hash covers every `BookSpec` field, so a
  tweaked book is a **new trial** even under the same name. The same spec run on new data is the same trial.
- **`m_total_cumulative`** counts every distinct `book_key` ever written to the ledger, in any phase and
  any run, including failures and superseded specs. Later runs never shrink it.
- **Family per phase** = the latest row per `book_key`.
  - `global_bh_survive = trading_limits.bh_survivors(p, q=0.10, m_total=m_total_cumulative)`.
  - `global_bh_q` = BH q-values (`harness.stats.bh_fdr`), with each untested or superseded slot padded as
    p = 1 up to `m_total_cumulative`.
  - `global_deflated_sharpe = trading_limits.deflated_sharpe(sharpe_period, n_trials=m_total_cumulative,
    n_obs, skew, kurt, trials_sr_var=var(family Sharpe))`.
- Superseded rows stay in `trials.csv` and still count in `m_total`; their global columns are empty and
  `is_latest` is False.
- Each run's own BH and deflated Sharpe (`run_*` columns) are kept beside the global ones for comparison.
  Read the global columns.

### Scoreboard ranking and status
Status per phase:
- `PASS`: beat B5 after tax and cost, strategy max drawdown <= 8%, no kill, no portfolio breach.
- `LAG_B5`: did not beat B5.
- `DD_OVER_8`: strategy max drawdown over 8%.
- `KILLED`: strategy kill or portfolio breach.
- `N/A`: no result for that phase.

Rank order:
1. Live status: PASS, LAG_B5, DD_OVER_8, KILLED, N/A.
2. Prove survival: Prove PASS and a global BH survivor.
3. Prove excess CAGR vs B5.

The Live ordering is for display only. Promotion is decided on Prove (FRAMEWORK s5), and 2026 is the live
record, never a tuning set.

**H03 rows (WF-04, 8 Dec).** `harness/h03_ledger.py` appended 8 flow-veto books and 4 event
contrasts (m 298 to 310). A row with status `event_test` is an event-level contrast, not a book:
it counts in `m_total_cumulative` and the scoreboard shows it as `EVENT_TEST`. Earlier
`trials.csv` rows were not rewritten. Report: `tasks/backtests/H03_report.md`.

## Pre-registered T-258 books (fixed 2026-12-06, before any T-258 result)
All four books use:
- V1/V2 vetoes and Reg-30 vetoes;
- the NIFTY 500 TRI < SMA200 regime gate (0.50x in a bear regime);
- a 20-day causal volatility target;
- equal weights on percentile ranks.

`(non-fin)` = financial OCF masked (`exclude_financial_ocf`). The three fundamental books also drop rows
with a split gap or heavy exceptional items.

| Book | Factors | Vol target | Stop |
|---|---|---|---|
| `t258_breadth_combo_stop` | 52w-high prox, SMA200 dist, recurring EY, fwd OCF yield (non-fin) | 6.5% | -12% / 3.5x ATR trailing |
| `t258_breadth_tech_ey` | 52w-high prox, recurring EY, fwd OCF yield (non-fin) | 6.5% | none |
| `t258_breadth_pure_tech` | 52w-high prox, SMA200 dist | 6.5% | none |
| `t258_low_vol_quality` | 52w-high prox, op-margin pctile, fwd OCF yield (non-fin), recurring EY | 6.0% | none |

**Breadth gate.** Each book gets `breadth_gate=True, breadth_low_thresh=0.45, breadth_low_scale=0.40`
only when `"breadth_gate" in BookSpec.__dataclass_fields__` (`strategy_runner.HAS_BREADTH`).
- **Until the sibling breadth branch merges**, the field is absent. The books then run without the gate,
  and their descriptions end "(breadth gate pending merge)".
- **When it merges**, both the field and the description change, so every T-258 spec hash changes. The
  gated books count as new trials, and the ungated runs stay in `m_total`.
- **Possible follow-up:** if the breadth gate needs an input that `run_stage3_comparison` does not build
  itself, add it to `load_inputs`.

Status 2026-12-06: built and tested on synthetic data only. The full run on `truth_2026-12-05.duckdb` waits
for the breadth merge (the orchestrator runs it after both branches merge).

## T-262 Prove optimization (`2021-2025`) and causal risk layer
All 18 prior (`V1`–`V3`, `T258`) books failed Prove (`-4.08%` to `-11.60%` vs B5, `8.06%–12.20%` max DD, 18/18 killed):
1. `tech_dist_sma200` top-20 picks extended spikes (`-5.75%` standalone CAGR, `42.58%` DD); replacing it with bounded `tech_52w_high_prox`, `-vol_12m`, `delivery_3m`, `insider_net_to_mcap`, `q_pat_yoy`, and `non_financial fwd_ocf_yield_1y` + `earnings_yield_recurring` raised unscaled Prove raw Sharpe from `0.55` to `1.65–1.70`.
2. Month-end-only `6.5%` vol target + `<0.45 -> 0.40x` breadth choked bull recoveries (`0.52` gross) yet still hit `>8%` mid-month drawdowns (`2021-08`, `2022-02-24`, `2025-02/03`).
3. New opt-in `BookSpec` controls in `forward_backtest.py` (no-op defaults; `strategy_runner.spec_hash` omits default T-262 keys so all 18 prior ledger hashes stay identical):
   - **Causal inverse-volatility sizing** (`inv_vol_power`, `_causal_entity_vol_20d`, `_compute_inv_vol_weights`): weights surviving top-N names by `1 / vol_20d ** power` strictly using closes `<= s_date`, capped at `2.0 / len` and preserving H03 cash-on-veto scaling.
   - **Causal daily drawdown brake** (`dd_brake_start`, `dd_brake_full`, `dd_brake_min_scale`, `dd_brake_power`, `_causal_dd_brake_scale`): checked at EOD `t` on `strat_dd`, executes pro-rata exposure trims at `t+1` open (`dd_brake_trims`, never buys mid-month), and caps monthly rebalance gross via `min(regime_weight, breadth_weight, target_brake_scale)`.

Four `T262_BOOKS` registered in `strategy_runner.py` (designed strictly on Prove `2021-2025`; `2026` Live is strictly out-of-sample). Latest run `20261206T191612Z-54c9a3` on `truth_2026-12-05.duckdb` (`m_total_cumulative = 22`):

| Book | Prove | Prove excess vs B5 | Prove max DD | Prove raw SR | Prove BH q | Prove DSR | Live | Live excess vs B5 | Live max DD |
|---|---|---|---|---|---|---|---|---|---|
| `t262_rs_ocf_flow_core` | PASS | +2.10% | 7.73% | 1.94 | 0.938 | 0.134 | LAG_B5 | -23.42% | 6.84% |
| `t262_rs_ocf_flow_trail_stop` | PASS | +1.55% | 7.71% | 1.89 | 0.938 | 0.119 | LAG_B5 | -18.72% | 5.33% |
| `t262_ey_blend_ocf_flow` | PASS | +1.09% | 7.71% | 1.79 | 0.938 | 0.108 | LAG_B5 | -23.39% | 6.84% |
| `t262_pead_ocf_flow` | PASS | +0.92% | 7.80% | 1.73 | 0.938 | 0.106 | LAG_B5 | -22.72% | 6.49% |

All 4 `T262` books pass Prove (`<= 8.0%` DD, beat B5 after 0.30% RT cost & tax, 0 kills) and survive 2026 Live with 0 kills (`5.33%–6.84%` Live DD; `t262_rs_ocf_flow_trail_stop` `+0.25%` Live CAGR). Note: because B5 has `18.41%` Prove vol vs `~7%` portfolio vol, daily `(R_p - R_b)` tracking error yields `nw_t <= +0.06` and `global_bh_q = 0.938` (`global_bh_survive = False`).

**These four books are not promotable (merge review 8 Dec 2026).** `global_bh_survive = False`, and in 2026 Live all four trail B5 by 19-23%. The table above is run `54c9a3` at `m_total = 22`; the corrected figures are below. Still to run before any promotion: placebo / shuffled-date and regime-stability tests.

## WF-02: the unlogged T-262 sweeps, now in the ledger (`research/sweep_backfill.py`, 8 Dec 2026)
The four books were picked after factor-set, weight and drawdown-brake sweeps that were not logged (against FRAMEWORK s5). The worker's 15 scratch scripts, cached inputs and run logs survived and were replayed on the code they used (parent of `731134a5`). All 317 printed result lines reproduced exactly. No Live (2026) evaluation was run.

| Count | Value |
|---|---|
| Evaluations in the 15 scripts | 317 |
| Equal to a book already in the ledger | 12 |
| Distinct new trials appended (parameters + NAV series) | 276 (67 of them with the kill switch off) |
| `m_total_cumulative` | 22 -> **298** |
| Unrecoverable trials added as a count adjustment | 0 for the T-262 session |

| Multiple-testing control (Prove) | m = 22 | m = 298 |
|---|---|---|
| BH cutoff for the best p-value (`0.10 / m`) | 0.00455 | 0.00034 |
| Smallest p-value in the family | 0.477 | 0.225 |
| Prove BH survivors | 0 | 0 |
| Deflated-Sharpe floor SR0, excess vs B5, annualised | 0.527 | 0.784 |
| `global_bh_q`, all four `t262_*` books | 0.938 | 0.964 |
| `global_deflated_sharpe`: core / trail_stop / ey_blend / pead | 0.134 / 0.119 / 0.108 / 0.106 | 0.047 / 0.040 / 0.035 / 0.035 |

- Backfill rows: `fingerprint = wf02-t262-sweeps`, `book` = `sweep262_NNN_<scratch name>`, Prove only, so the scoreboard shows Live `N/A` for them. 19 of the 276 pass the Prove screen; none survives BH.
- Append-only: the earlier 80 rows are byte-identical, so their `global_*` / `m_total_cumulative` cells still hold the m = 22 values until the next runner run recomputes them. `scoreboard.csv` / `.md` already use 298.
- Lower bound if identical NAV series counted once: 22 + 247 = 269. Neither count changes a verdict.
- The scratch simulators differ from the merged code: three of the four chosen configurations end within 0.23% of the registered book's final NAV, the fourth exactly.
- Not audited: whether the V1-V3 and T-258 design rounds also tried unregistered variants (no scratch backtest script of theirs was found).
- Evidence: `D:/RealityEngine/backtest_ledger/sweep_evidence_t262/` (`report.json`, scripts, logs, `replay.pkl`, worker transcript). Backups: `D:/RealityEngine/backups/backtest_ledger_*_before_wf02_2026-12-08.*`.
- `sweep_backfill append` is a dry run without `--apply`, refuses a second backfill, and refuses to write if the replay differs from the logs. Tests: `reality_engine/tests/test_sweep_backfill.py`.
- Rule from now: a sweep is not finished until every variant is in the ledger.

## WF-05: the information-speed audit tests, counted (`research/wf05_ledger.py`, 8 Dec 2026)
The v4 and information-speed audit computed two sets of event measurements on data ending 2025-12-31. Shivam approved counting them (8 Dec).

| Set | Computed | Appended |
|---|---|---|
| After-day-0 cells (event type and slice) | 45 | 45 |
| T-259 re-run without 2026 (event type, split, level) | 72 | 71 (`bulk_deal bucket=post_close` equals `bulk_deal all` in every measured value) |
| `m_total_cumulative` | 310 | **426** |

- Rows: `fingerprint = wf05-infospeed-truth_2026-12-05.duckdb`, `status = event_test`, Prove only, one row per table row (a re-run row holds several measures).
- **No p-value is stored**, so each counts as p = 1: they raise `m` and can make nothing survive. This differs from H03, whose event tests had a pre-registered direction. The t-statistics are in `description`.
- No book survived before or after. The four `t262_*` books: q 0.980 -> 1.000, deflated Sharpe 0.031-0.042 -> 0.027-0.037 (both recomputed over the whole ledger).
- Not appended: the surprise quintile table, nine panel cells first computed with a wrong universe, and the original T-259 run (it used 2026 and is not in the ledger).
- Append-only; a second `--apply` adds nothing and rewrites nothing. It finishes the scoreboard and run record if a first run stopped between them, and refuses if only some of the rows are present. Dry run without `--apply`.
- Inputs copied to `D:/RealityEngine/backtest_ledger/event_evidence_wf05/`. Backups: `D:/RealityEngine/backups/backtest_ledger_*_before_wf05_2026-12-08.*`. Tests: `reality_engine/tests/test_wf05_ledger.py`.

## How `trading_limits.py` is enforced (`Signal` -> `gate_order`)
Every admission in `run_portfolio_book` builds `tl.Signal(company, date_known=s_date, source="T-260",
name=book, direction=1, strength=composite_score)`. It then calls `tl.gate_order(signal, as_of=s_date,
raw_price, adv=ADV20(s_date), desired_value, strategy_capital=open_nav, structural_shift,
technical_confirm)`. The runner inherits all of it unchanged:

| Limit (FRAMEWORK s2-s5) | Where enforced |
|---|---|
| No look-ahead (`date_known <= as_of`) | `gate_order` -> `lookahead` reject |
| Cash-only long-only | `gate_order` -> `long_only` reject (direction must be +1) |
| Rs 10 penny gate unless structural shift + technical confirm | `gate_order` -> `penny_eligible` |
| Position <= 10% of 20-session ADV | `gate_order` -> `max_position_value` (`adv_cap`) |
| Per-strategy capital 10% of Rs 1 cr | `gate_order` `strategy_cap` + `run_portfolio_book` strict check on `allocation_fraction <= tl.STRATEGY_ALLOCATION` |
| 0.30% round trip | `tl.ROUND_TRIP_COST / 2` on each leg |
| Post-tax STCG/LTCG | `tl.post_tax_gain` (strategy and B5) |
| Strategy kill > 8% drawdown | `tl.STRATEGY_KILL_DD` -> liquidate next session |
| Portfolio 5% / 8% while benchmark falls | `tl.portfolio_dd_limit(market_falling)` |
| Benchmark B5 chosen monthly from 5 indices by trailing 12m, no look-ahead | `tl.choose_benchmark` |
| Warm-up / Prove / Live windows | `tl.phase_of` |
| Fluke control | per run: `tl.bh_survivors` + `tl.deflated_sharpe`; cumulative: same functions with `m_total_cumulative` (above) |

## Tests (`reality_engine/tests/test_strategy_runner.py`)
- Registry: 4 T-258 books, 4 T-262 books, `all` = V1 + V2 + V3 + T258 + T262 (22 books), backward-compatible `spec_hash` preservation for prior 18 books, and the breadth kwargs set only when the field exists.
- Discovery of the newest snapshot across several directories.
- Fingerprint changes on a new mtime, a new book set or a spec tweak.
- `--check-only` writes nothing.
- `--if-stale` skips a known fingerprint and reruns after the panel mtime moves.
- A forced rerun keeps one row per key.
- Cumulative `m_total` = 5 after two runs of 2 and 3 books, and `m_total_cumulative >= run_n_trials`.
- `global_bh_q`, `global_bh_survive` and `global_deflated_sharpe` match `trading_limits`.
- q-value padding is checked.
- Scoreboard files are written and the ranking order holds; status rules are checked.
- The T-258 books run through the real Stage 3 executor.
- `--workers 2` gives exactly the same `trials.csv` as `--workers 1`.
- CLI `--check-only` prints JSON.
