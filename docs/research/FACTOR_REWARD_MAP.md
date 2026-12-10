# Factor reward map: who gets paid for what, and when (Plan 13)

Pre-registered 2026-12-10 19:50 IST, before any feature is read or any reward is computed. Approved by Shivam the same evening ("sure", on the memo below). Owner: W7 orchestrator until W3 takes it over. Ticket: none yet (`No-ticket: Plan 13 pre-registration`).

## Memo (what it is, for whom, what it is not, done, smallest version)

- **What it is.** A map of which factors the Indian market rewards at each horizon, in each market state, and why: whose buying (FIIs, DIIs and mutual funds, retail, promoters and insiders) moved the price. Each player weighs factors differently, so the rewarded factor changes when the dominant player changes. This is the factor-study core of the ultimate goal (RULINGS, Goal and scope: factor rewards are not fixed laws; report the modal rewarded factors and their shifts).
- **Who it is for.** Shivam (choose a strategy from who is driving the market now); W3 (pick factors from the current state instead of one fixed recipe); the 6-month to 2-year forecaster.
- **What it is not.** Not a strategy; not one fixed factor model (FF5 is one peer); not intraday order flow; not causal from correlation alone: a "why" needs the flow to come before the price.
- **Done looks like.** (1) A monthly table: factor x horizon x market state x dominant player -> reward (rank IC and top-minus-bottom spread), t-statistic, stability across 2016-20, 2021-23, 2024-25. (2) A state-to-factor rule, using only state observable at the decision date, that picks next period's rewarded factor better than "always the same factor" out of sample.
- **Why it matters now.** Every locked book (v1, v2a, v2b) was tuned to the factor paid in 2021-25 and failed 2026 and 2016-20 (`TRIAL_SYNTHESIS.md`, Plan 11).

## Smallest version (Plan 13), fixed rules

Blind periods are untouched: no outcome over 2010-01-01..2015-12-31 or 2027-01-01..2027-06-30, and none over 2026 (`FACTOR_LOOP.md` multi-regime rule 7). 2010-15 data is read only as warm-up for dates from 2016.

1. **Factors**: the six Plan 12 features S1-S6 (`mom_12_1`, `neg_vol_252`, `high52_prox`, `deliv_shift_20_120`, `deal_net_63_to_adv`, `sast_net_126`; definitions in `TRIAL_SYNTHESIS.md` Plan 12), from W3's parquets `D:/RealityEngine/w3/features/plan12_features_holdout_2015_2020.parquet` and the `truth_2026-12-11` one. No fundamentals in this version (survivor-only before 2021). A factor under 60% coverage of entity-months in a period is reported "not testable".
2. **Dates and universe**: month-ends of the panels (`minimal_panel_2015_2020` for 2016-07..2020-12 on `truth_2026-12-08`; `panel_2026-12-11` for 2021-01..2025-12 on `truth_2026-12-11`), the panels' universe as given.
3. **Horizons**: forward 1 month (21 sessions) and 12 months (252 sessions), computed from adjusted closes in the same snapshot from the next session's open-to-close convention the engine uses (state it). Outcomes ending after 2025-12-31 are dropped (2026 untouched).
4. **Reward**: per month, Spearman rank IC of the factor against the forward return, and the top-quintile minus bottom-quintile mean return. Mean IC per cell with t-statistic (Newey-West, lag 11 for 12m, 0 for 1m).
5. **Market state at each month-end (observable then)**: market-wide FII and DII net cash flow from `fii_dii_cash`, summed over the previous 21 sessions, sign of each -> four flow states (FII+/DII+, FII+/DII-, FII-/DII+, FII-/DII-); plus trend (NIFTY 500 above or below its 200-day mean, from `D:/RealityEngine/w3/indices/index_history_2010_2026.parquet`). Cells under 6 months are reported, not used for picks.
6. **Dominant player per stock (2021-25 only, reported, not used for picks)**: promoter share from `shp_index_clean` (known_at), split into high/low promoter terciles; finer FII/MF/retail splits where the stores hold them, with coverage stated.
7. **Test (one counted trial per direction)**: learn the state -> best-factor map (highest mean IC per state, sign fixed by the learn period) on 2016-20, apply it to 2021-25 month by month; compare the realised IC of the picked factor with the unconditional pick (factor with the highest mean IC over all 2016-20 months). Then the reverse (learn 2021-25, apply to 2016-20). **Pass** = conditional beats unconditional in both directions at both horizons, mean IC difference > 0 with t > 2 on 1m (12m reported with its overlap caveat). No parameter changes after the run.
8. **Outputs**: `D:/RealityEngine/factor_reward/plan13_<date>/` (cell table parquet + JSON verdict + post-mortem), results section appended here.

## Results

Run 2026-12-10 (second run; see the join-bug note below). Module: `reality_engine/research/factor_reward_map.py`; tests: `reality_engine/tests/test_factor_reward_map.py` (9 passed). Outputs: `D:/RealityEngine/factor_reward/plan13_20261210/` (`cells.parquet`, `monthly_ic.parquet`, `promoter_cells.parquet`, `verdict.json`, `postmortem.md`). Price convention: signal at the month-end close; entry at the next session's total-return open; exit at the total-return close 21 (1m) or 252 (12m) rows after the entry row in the entity's own series, using the engine loader's `tr_open`/`tr_close` definitions from the period's own snapshot (holdout `truth_2026-12-08`, truth `truth_2026-12-11`). Signals: 54 holdout month-ends (2016-07-29..2020-12-31) and 60 truth month-ends (2021-01..2025-12). No retained outcome window touches a blind period (guard asserted in-run, never raised); outcomes ending after 2025-12-31 do not exist in the end-capped price loads and appear as missing late-2025 12m ICs.

**Verdict: FAIL.** The state -> factor rule does not beat the fixed factor choice out of sample in both directions at both horizons.

| Learn -> apply | Horizon | Unconditional factor | Mean conditional IC | Mean unconditional IC | Diff | NW t (lag) | Months used |
|---|---|---|---|---|---|---|---|
| 2016-20 -> 2021-25 | 1m | `neg_vol_252` | 0.0705 | 0.0624 | +0.0080 | +0.99 (0) | 57/59 |
| 2016-20 -> 2021-25 | 12m | `high52_prox` | 0.1105 | 0.1334 | -0.0229 | -2.03 (11) | 46/47 |
| 2021-25 -> 2016-20 | 1m | `neg_vol_252` | 0.0570 | 0.0690 | -0.0120 | -1.35 (0) | 48/54 |
| 2021-25 -> 2016-20 | 12m | `high52_prox` | 0.0714 | 0.0714 | 0.0000 | undefined (11) | 48/54 |

The 12m reverse leg is degenerate: the learned map picks `high52_prox` in every state, identical to the unconditional pick, so the difference is exactly zero and its t-statistic is undefined. Apply months in states with no learned pick (unseen or <6-month cells) are skipped (1-6 per direction). All learned signs were +1.

Coverage (share of panel entity-months with a factor value; under 60% = not testable):

| Factor | 2016-20 | 2021-25 |
|---|---|---|
| `mom_12_1` | 92.9% | 99.9% |
| `neg_vol_252` | 92.9% | 99.9% |
| `high52_prox` | 92.9% | 99.9% |
| `deliv_shift_20_120` | 53.6% (not testable) | 94.3% |
| `deal_net_63_to_adv` | 100% | 100% |
| `sast_net_126` | 100% | 100% |

Top factor per state per horizon per period (highest mean IC cell; `*` = cell under 6 months, reported but never used for picks):

| Period | Horizon | State | Top factor | Mean IC | NW t | Months |
|---|---|---|---|---|---|---|
| 2016-20 | 1m | FII+/DII+/ABOVE | `high52_prox` | 0.1150 | 3.19 | 7 |
| 2016-20 | 1m | FII+/DII+/BELOW | `neg_vol_252` | 0.0621 | 0.90 | 5* |
| 2016-20 | 1m | FII+/DII-/ABOVE | `neg_vol_252` | 0.0529 | 2.15 | 12 |
| 2016-20 | 1m | FII+/DII-/BELOW | `neg_vol_252` | 0.1417 | n/a | 1* |
| 2016-20 | 1m | FII-/DII+/ABOVE | `neg_vol_252` | 0.0862 | 4.10 | 20 |
| 2016-20 | 1m | FII-/DII+/BELOW | `neg_vol_252` | 0.0384 | 1.07 | 9 |
| 2016-20 | 12m | FII+/DII+/ABOVE | `high52_prox` | 0.1149 | 2.18 | 7 |
| 2016-20 | 12m | FII+/DII+/BELOW | `neg_vol_252` | 0.1036 | 1.56 | 5* |
| 2016-20 | 12m | FII+/DII-/ABOVE | `deal_net_63_to_adv` | 0.0087 | 4.92 | 12 |
| 2016-20 | 12m | FII+/DII-/BELOW | `mom_12_1` | 0.2110 | n/a | 1* |
| 2016-20 | 12m | FII-/DII+/ABOVE | `high52_prox` | 0.1325 | 3.41 | 20 |
| 2016-20 | 12m | FII-/DII+/BELOW | `neg_vol_252` | 0.0407 | 0.58 | 9 |
| 2021-25 | 1m | FII+/DII+/ABOVE | `mom_12_1` | 0.0823 | 3.14 | 13 |
| 2021-25 | 1m | FII+/DII+/BELOW | `deliv_shift_20_120` | 0.0443 | 0.86 | 2* |
| 2021-25 | 1m | FII+/DII-/ABOVE | `high52_prox` | 0.0496 | 1.37 | 6 |
| 2021-25 | 1m | FII-/DII+/ABOVE | `neg_vol_252` | 0.0919 | 3.13 | 32 |
| 2021-25 | 1m | FII-/DII+/BELOW | `high52_prox` | 0.0794 | 1.52 | 7 |
| 2021-25 | 12m | FII+/DII+/ABOVE | `high52_prox` | 0.1562 | 10.70 | 13 |
| 2021-25 | 12m | FII+/DII+/BELOW | `mom_12_1` | 0.1206 | n/a | 2* |
| 2021-25 | 12m | FII+/DII-/ABOVE | `high52_prox` | 0.1299 | 8.38 | 6 |
| 2021-25 | 12m | FII-/DII+/ABOVE | `high52_prox` | 0.1244 | 7.40 | 32 |
| 2021-25 | 12m | FII-/DII+/BELOW | `high52_prox` | 0.1329 | 4.26 | 7 |

FII-/DII- never occurs in either period, so only 6 of the 8 flow x trend states appear. Dominant player (2021-25, reported only): promoter coverage 78.6% of entity-months (cutoffs 50.0 / 64.68); `high52_prox` 12m mean IC is 0.128 (high promoter), 0.143 (low), 0.123 (mid) — rewarded across terciles; full table in `promoter_cells.parquet`.

What could not be done, and caveats:

- **Join bug found and fixed between runs (rules unchanged).** The first run dropped the truth period's `mom_12_1` because `forward_panel` already carries a panel-side `mom_12_1` column that shadowed the Plan 12 feature in the merge (truth mom coverage read 0.0% against 99.9% in W3's file). The join now drops panel-side factor columns so Plan 12 features win, with a regression test; the study was re-run once. First-run verdict was also FAIL on all four legs; only the 2021-25 -> 2016-20 1m numbers moved (diff -0.0099, t -1.26 before; -0.0120, t -1.35 after).
- **Holdout quintile spreads are outlier-dominated.** The unscreened minimal panel includes dormant names whose adjusted-price factors in the 2026-12-08 snapshot imply absurd forward returns (largest 12m return +4,194,303x, INE861A; several are exact powers of two minus one). Rank ICs are robust to this; mean-return spreads in holdout cells are not interpretable at face value. No outlier rule was pre-registered, so none was applied.
- Finer dominant-player splits (FII/MF/retail) could not be reported: `shp_index_clean` holds only promoter and aggregate public percentages.
- 12m ICs overlap by construction; NW lag 11 is used and the leg still fails on the mean difference, so the caveat does not change the verdict.
