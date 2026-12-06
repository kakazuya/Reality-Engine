# T-258: continuous FRAMEWORK strategy runner and cumulative trial ledger

Code: `reality_engine/research/strategy_runner.py`. Tests: `reality_engine/tests/test_strategy_runner.py`
(12 synthetic tests, no store read; run with `REALITY_DATA_ROOT` set to an empty temp dir, T-255).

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
| `--books` | `all` | `v1`, `v2`, `v3`, `t258`, `all` (= V1 + V2 + V3 + T258, 18 books) |
| `--workers` | 6 on the CLI; 1 in `run()` | Passed to `run_stage3_comparison` (ProcessPoolExecutor). Results match a 1-worker run exactly (tested). |
| `--if-stale` | off | If the fingerprint is already in `runs.jsonl`, prints `{"status": "up_to_date", ...}` and exits 0 |
| `--check-only` | off | Prints `stale` or `up_to_date` with the fingerprint parts; writes nothing |

**Fingerprint** = sha256 of the snapshot file name, the snapshot mtime, the panel mtime, the Reg-30 mtime and
the book-set hash. The book-set hash covers every `BookSpec` field of every book, in order. A new snapshot, a
rebuilt panel, new vetoes or any book change makes the ledger stale. Nothing else does.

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
- Registry: 4 T-258 books, `all` = V1 + V2 + V3 + T258, and the breadth kwargs set only when the field exists.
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
