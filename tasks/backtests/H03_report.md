# H03 flow vetoes on the H01 and H02 long books: neither veto passes

Run 2026-12-08 (WF-04, Claude Sonnet 5.5, `agavaibh`). **Not independently verified.**
Pre-registration: `H03_flow_veto_preregistration.md`. Full numbers: `D:/RealityEngine/h03/H03_results.json` (not in git).

## Verdict

- **No veto passes.** T1-T4 each fail the pre-registered bar. T5 and T6 fail their book condition.
- No book stays at or below 8% drawdown. All 8 Prove books and all 8 Live books hit the 8% strategy kill.
- No book beats the Best-of-Five benchmark (B5) after tax and cost. Prove excess is -11.45% to -14.15% a year.
- No veto adds meaningful return. V12 makes both Prove books worse on CAGR and on drawdown.

## Prove books, 2021-2025 (B5 CAGR 12.02%)

H01 = positive PAT surprise, 180 sessions. H02 = M1 bulk/block net buy, 60 sessions.
V1-only and V2-only books are exploratory; base and V12 are declared (T5, T6).

| book | events admitted | events vetoed | buys | days holding / 1235 | CAGR | excess vs B5 | max DD | kill date |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| H01 base | 5529 | 0 | 44 | 12 | -1.70% | -13.72% | 8.45% | 2022-05-02 |
| H01 V1 | 5529 | 196 | 41 | 12 | -1.63% | -13.65% | 8.20% | 2022-05-02 |
| H01 V2 | 5529 | 1218 | 29 | 12 | -1.61% | -13.64% | 8.23% | 2022-05-02 |
| H01 V12 | 5529 | 1356 | 33 | 13 | -2.12% | -14.15% | 10.83% | 2022-05-04 |
| H02 base | 1353 | 0 | 28 | 49 | 0.58% | -11.45% | 9.78% | 2021-03-18 |
| H02 V1 | 1353 | 5 | 28 | 49 | 0.58% | -11.45% | 9.78% | 2021-03-18 |
| H02 V2 | 1353 | 441 | 13 | 49 | -0.30% | -12.33% | 10.78% | 2021-03-18 |
| H02 V12 | 1353 | 444 | 13 | 49 | -0.30% | -12.33% | 10.78% | 2021-03-18 |

Event counts include entries whose hold ends after 2025; a Prove book does not admit those.

**The books carry almost no information about the vetoes.** The unchanged H01 and H02 book
rules hit the kill after 12 to 49 holding days. The rest of the five years is cash.

## Live record, 2026-01-01 to 2026-10-16, reported apart (B5 total return +7.28%)

Fresh book, 2026 entries only. Open lots are sold at the last close with cost and tax.

| book | events admitted | vetoed | buys | total return | excess (annualised) | max DD | kill date |
|---|---:|---:|---:|---:|---:|---:|---|
| H01 base | 1681 | 0 | 1 | -8.18% | -19.58% | 8.55% | 2026-01-09 |
| H01 V1 | 1681 | 12 | 1 | -8.18% | -19.58% | 8.55% | 2026-01-09 |
| H01 V2 | 1681 | 384 | 63 | -6.84% | -17.91% | 9.06% | 2026-01-23 |
| H01 V12 | 1681 | 393 | 63 | -6.84% | -17.91% | 9.06% | 2026-01-23 |
| H02 base | 263 | 0 | 3 | -10.27% | -22.16% | 10.29% | 2026-01-08 |
| H02 V1 | 263 | 1 | 3 | -10.27% | -22.16% | 10.29% | 2026-01-08 |
| H02 V2 | 263 | 86 | 3 | -10.27% | -22.16% | 10.29% | 2026-01-08 |
| H02 V12 | 263 | 86 | 3 | -10.27% | -22.16% | 10.29% | 2026-01-08 |

The H01 base Live book made **one** buy. `book.py` equal-weights the names it holds and has no
per-name cap by default, so one stock took the allocation and its fall killed the book.

## Event contrasts (T1-T4): mean excess of kept minus vetoed events

Expected sign is positive. p-values are two-sided. q is BH over the six declared tests, with
T5 and T6 entered as p = 1.

| test | leg, veto | events | vetoed | kept | vetoed mean | kept - vetoed | month p / q | stock p / q | years kept>vetoed | above / below 200-day | result |
|---|---|---:|---:|---:|---:|---:|---|---|---|---|---|
| T1 | H01 V1 | 4285 | 178 | 8.94% | 5.21% | +3.72 pp | 0.17 / 0.52 | 0.14 / 0.43 | 2 of 4 | +4.58 / -0.73 | fail |
| T2 | H01 V2 | 4285 | 973 | 7.99% | 11.48% | **-3.49 pp** | 0.17 / 0.52 | 0.02 / 0.11 | 1 of 4 | -2.54 / -7.25 | fail, wrong sign |
| T3 | H02 V1 | 1282 | **5** | -0.02% | 3.91% | -3.92 pp | 0.59 / 1.00 | 0.47 / 1.00 | 1 of 3 | -3.84 / none | fail, insufficient n |
| T4 | H02 V2 | 1282 | 420 | -0.13% | 0.27% | -0.40 pp | 0.82 / 1.00 | 0.79 / 1.00 | 3 of 5 | +0.12 / -7.31 | fail |

Live (never used to choose): T1 vetoed 0 of 56. T2 +12.32 pp (vetoed 12 of 56). T3 -19.29 pp
(vetoed 1 of 142). T4 +4.43 pp (vetoed 47 of 142). T2 and T4 reverse their Prove sign; the
pre-registration says flag for review, not promote.

## Do the vetoes at least trim tail losses? Barely (descriptive, not a declared test)

Prove event excess, all events against kept events under V12:

| leg | mean | 5th percentile | share below -20% |
|---|---|---|---|
| H01 | 8.78% to 8.12% | -37.6% to -37.3% | 18.4% to 18.0% |
| H02 | 0.00% to -0.14% | -30.2% to -27.9% | 11.6% to 10.6% |

## Multiple testing

- Declared six-test BH: no q at or below 0.10. The paired book p (H01 0.50, H02 0.27) in place of p = 1 changes nothing.
- Cumulative ledger: 8 books and 4 contrasts appended, **m 298 to 310**. H03 q is 0.980 or higher, book deflated Sharpe 0.001 or lower, 0 survivors.
- The larger m also tightens older rows. The four `t262_*` books move from q 0.964 to 0.980 and DSR 0.035-0.047 to 0.031-0.042.

## Defects found in the pre-registration and the data

1. **The declared placebo cannot pass any veto.** Permuting signal dates within stock-year keeps each stock-year's date set. All 199 draws left the flags unchanged, so p = 1.0 for T1-T4. An exploratory redraw placebo (random session, same year) gives p 0.50, 0.70, 0.85, 0.31. Each test also fails other checks, so the verdict does not depend on this.
2. **"Stock-clustered (`cluster_diff`)" contradicts itself.** `cluster_diff` clusters by month. Both are reported; neither passes.
3. **Snapshot has no NSE prices for 2022-08-08** (`truth_2026-11-04`, BSE rows only). Seven H01 events decided that day use the 2022-08-05 session. `FlowVetoLookup` would not flag them.

## Readings and deviations (fixed in commit `e54474d2`, before any outcome)

- Snapshot `truth_2026-11-04.duckdb` as pre-registered, not the map's `truth_2026-12-05` freeze. The 12-05 `symbol_isin_history` is a recent slice that H02 deal mapping cannot use (T-235 section 12.3).
- The "extended snapshot" with 2010-2018 prices is not on the laptop. On the 12-05 snapshot, starting 2010 instead of 2019 changes 3 of 24,323 volume spikes from 2021 on.
- `e` = the session before the t+1 open. Regime = NIFTY 500 TRI against its 200-session mean at `e`.
- T5/T6 have no declared p-value: p = 1 in BH. Their book condition is required of that leg's vetoes.
- H02 promoter/insider exclusion uses insider names from all dates, as the original H02 card does.
- Live ends 2026-10-16, where the snapshot's index series end. A 180-session hold has completed for only 56 H01 events.

## Checks

- Unfiltered books reproduce the published ones: H01 180-session (4,285 events, mean +8.78%, CAGR -1.70%, kill 2022-05-02) and H02 M1 60 (CAGR 0.58%, DD 9.78%, kill 2021-03-18; 1,282 events against 1,281).
- V1 flags match `flow_signals.expand_veto_windows` on all 8,826 events; V2 matches on all but the seven above.

## Code and reproduction

- `reality_engine/harness/run_h03.py` (runner), `reality_engine/harness/h03_ledger.py` (ledger append), `reality_engine/tests/test_harness_h03.py`.
- Default-preserving window parameters: `harness/adapter.py`, `harness/benchmark.py`, `harness/book.py` (`window`, `open_ended`), `harness/cards/h02_deals.py`, `harness/run_h01.py`, `harness/run_h02.py`.
- `research/strategy_runner.py` shows ledger rows with status `event_test` as `EVENT_TEST`.
- Outputs: `D:/RealityEngine/h03/` (`flow_signal.csv`, `H03_events.csv.gz`, `H03_results.json`). Ledger backups: `D:/RealityEngine/backups/backtest_ledger_*_before_wf04_2026-12-08.*`.

```bash
python -m reality_engine.research.flow_signals --snapshot <truth_2026-11-04> --start 2010-01-01 --out D:/RealityEngine/h03
python -m reality_engine.harness.run_h03 --snapshot <truth_2026-11-04> --signals D:/RealityEngine/h03/flow_signal.csv --out D:/RealityEngine/h03
python -m reality_engine.harness.h03_ledger --results D:/RealityEngine/h03/H03_results.json   # once only; refuses a repeat
```
