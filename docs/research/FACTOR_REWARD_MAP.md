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

Pending.
