# T-311 worker brief: a stable, longer-lived W2 forecaster score

Ticket: T-311. Orchestrator: W2 (log `D:/RealityEngine/objective/W2_log.md`). IST times from
`python -c "import datetime as d;print(d.datetime.now(d.timezone(d.timedelta(hours=5,minutes=30))).strftime('%F %H:%M'))"`.

## Why
Strategy v1 failed its blind 2026 run (-9.9%) and its 2016-2020 holdout. v2 is forecaster-first. The W2 forecaster
(`reality_engine/research/growth_forecaster.py`, doc `docs/research/GROWTH_FORECASTER.md`) has strong growth skill
(rank IC 0.27-0.59 at 2Q/4Q) but its top picks churn: books hold the top names, so churn at the top is what costs money.

## Evidence (orchestrator, 10 Dec 11:55 IST; files in `D:/RealityEngine/forecaster/stability_2026-12-10/`)
`stability_baseline.csv` (mean over month pairs; top50 = share of the top-50 names that stay top-50):

| score | period | consecutive-month rho | consecutive top50 | 12-08 vs 12-10 rho | 12-08 vs 12-10 top50 (min) |
|---|---|---:|---:|---:|---:|
| score_rev_4q | 2021-23 | 0.812 | 0.531 | 0.895 | 0.633 (0.38) |
| score_rev_4q | 2024-25 | 0.865 | 0.652 | 0.955 | 0.739 (0.62) |
| score_pat_4q | 2021-23 | 0.809 | 0.522 | 0.888 | 0.645 (0.40) |
| score_rev_2q | 2021-23 | 0.835 | 0.591 | 0.961 | 0.766 (0.60) |
| score_rev_8q | 2021-23 | 0.791 | 0.513 | 0.808 | 0.509 (0.30) |

`feature_diff_0812_vs_1012.csv` (share of 2021-25 rows whose value changed between the 12-08 and 12-10 panels):
`guidance_calls` cc_* features 22-33% (20-33% flip between NaN and a value), `w4_reg_actions` 19-44%, `w4_nsdl_fpi_sector`
17% and `sector` 17% (sector relabel moves every sector-mapped feature), `price_momentum` 13% (mom_12_1 / vol_12m 30%: rebuilt
adjusted prices), `roe`/`ocf_to_pat` 22-27%. PAT targets changed on ~7% of rows (W1 Round 7). Note the loud groups add
almost no skill: leave-one-out says `results_history_surprises` (+0.091 IC) and `price_momentum` (+0.063) carry nearly
all of it; every other group is within +-0.002 (`D:/RealityEngine/forecaster/2026-12-10/attribution_loo.csv`).

## Inputs (read-only)
- 12-11 panel (latest snapshot; runner defaults already point at it): `D:/RealityEngine/forecaster/2026-12-11/panel_features.parquet`
  (99,281 x 136, built from `D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb` + `panel_2026-12-11`).
- 12-10 and 12-08 runs: `D:/RealityEngine/forecaster/2026-12-10/` and `D:/RealityEngine/forecaster/` (predictions, panel_features).

## Do
1. New module `reality_engine/research/forecaster_stability.py` + tests `reality_engine/tests/test_forecaster_stability.py`:
   - `rank_stability(pred, col, k=50)`: per month pair, Spearman rho and top-k overlap (also bottom-k), and the same between
     two runs on the same date. Report by period 2021-23 / 2024-25 / 2026.
   - Churn decomposition:
     a. **refit noise vs new information**: at each month t, predict t's rows with the model fitted at t and with the model
        fitted at t-1 (same features). Overlap between those two = model churn; the rest of the consecutive churn is new data.
     b. **12-08 vs 12-10 by feature group**: fit once (e.g. the 2023-12 and 2025-06 fits) on the 12-10 panel; predict the
        12-10 rows, then swap in the 12-08 values of one source group at a time (plus `sector`/`sector_code`, plus targets
        by refitting) and count how much of the top-50 change each swap restores. Name the 20 entities with the largest
        top-50 rank moves and the features that moved for them.
2. Stabilisers, opt-in in `growth_forecaster.py` (keyword arguments + CLI flags; **the default path stays byte-identical**,
   prove it with the existing tests and a hash of the default predictions on a small panel):
   - `n_seeds` / bagging: average K fits with different `random_state` and row subsamples.
   - `refit_avg`: average the predictions of the fits at t, t-1, ..., t-m+1 (each still point in time).
   - `score_smooth`: mean of the model's own last m monthly scores for the entity (past scores only).
   - monotone constraints (HGB `monotonic_cst`) only for features whose sign is stated in advance in the doc
     (e.g. trailing growth, surprise, momentum), never chosen by looking at results.
   - `min_history`: NaN score for an entity with fewer than q filed quarters or fewer than 12 months of prices at t.
   - optional `core_only`: only `results_history_surprises` + `price_momentum` (+ sector/size codes); test it because the
     other groups add little skill and most of the churn.
3. Selection, written in the doc BEFORE running the grid: choose on **2021-2023 only**, using forecast skill and stability,
   never returns. Rule: among configs whose mean rank IC over the 6 targets on 2021-23 is >= baseline minus 0.005 (and whose
   `rev_4q` and `pat_4q` IC each drop by at most 0.01), pick the highest mean consecutive top-50 overlap of
   `score_rev_4q` + `score_pat_4q` on 2021-23; ties go to the simpler config. Keep the grid small (at most about 12 configs;
   use `--workers 4`, the laptop has 14 cores and other jobs). Report 2024-25 and 2026 numbers only after the choice, as confirmation.
   Do not open or compute anything from returns, backtests or the ledger.
4. Run the chosen config on the 12-11 panel; write `D:/RealityEngine/forecaster/stable_2026-12-11/` with
   `predictions.parquet`, `fit_log.parquet` (0 rows with max known date >= 2026-01-01), `score_report.json`,
   `stability_report.json` (baseline vs chosen, all periods), `grid.csv` (every config tried: IC and stability), and a
   stripped copy for W3: `D:/RealityEngine/w3/features/forecaster_scores_stable_truth_2026-12-11.parquet` (columns exactly
   `date, entity_id, score_*, pred_*`, no `target_*`).
5. Doc: new section in `docs/research/GROWTH_FORECASTER.md` (stability numbers, churn explanation, the pre-written rule,
   grid, chosen config, IC and stability vs baseline) and the code map lines for the new module.

## Limits
Fit cutoff stays `known_date < 2026-01-01`. Read-only on snapshots and every existing output; new files only in the folders
named above and your worktree. `docs/SSD_WRITE_PROTOCOL.md` applies (outputs are small parquet). At most 4 worker
processes. Commit on your worktree branch, message prefix `T-311:`; do not merge or push `main`.

## Acceptance (report each with command output)
1. `REALITY_DATA_ROOT= python -m pytest -q reality_engine/tests/test_growth_forecaster.py reality_engine/tests/test_forecaster_stability.py` all pass; default-path predictions unchanged (hash shown).
2. `python -m reality_engine.scripts.ssd_write_lint reality_engine/research/forecaster_stability.py reality_engine/research/growth_forecaster.py`: 0 findings.
3. The grid table and the chosen config with: mean IC 2021-23 (baseline vs chosen), rev_4q/pat_4q IC, consecutive top-50 overlap and rho for score_rev_4q/score_pat_4q (2021-23, 2024-25, 2026), and the refit-noise share.
4. Output files above exist, row counts, 0 fit leaks, 0 `target_*` in the stripped file.
5. `python reality_engine/scripts/doc_gate.py` clean.

## Stop rule
If the default-path hash changes, or a run exceeds 90 minutes, stop and report. Never pick a config by return or backtest numbers.
