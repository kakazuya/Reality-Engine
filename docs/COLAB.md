# Colab runs (T-307, W8 item 1)

Paid Colab compute units live on the Antigravity Neo account (OBJECTIVE §9:
200 units, expiring 2026-12-13; about 100 for this notebook, about 40 in
reserve to re-run it on the W1 rebuilt snapshot). Shivam presses Run all;
nobody else runs the notebook. Notebooks live in
`gdrive:InfoDiffusion_archive/colab/` and contain no secrets (repo public).

## Runtime to pick

**A100** (about 12 units/hour). Stages (a) and (b) use the GPU; stage (c)
is CPU placebo work on the same runtime's cores. Do not use a CPU-only
runtime for the full run (the forecaster/attribution stages would take
hours); A100 or L4 both work, A100 is the budgeted choice.

## The notebook: `colab/forecaster_gpu.ipynb`

One notebook, three stages plus a stage 0. It clones
`https://github.com/kakazuya/Reality-Engine` at a pinned commit, installs
only `xgboost duckdb joblib`, copies inputs from Drive to local disk, and
copies outputs back to Drive after each stage. Each stage prints elapsed
minutes and an estimated units used (hours × 12).

- **Stage 0 — panel + W7 join.** Merges `w7_quantity_features` (PIT monthly
  quantities, T-297) into `panel_features.parquet` on `(date, entity_id)`.
  The joined panel is what stages (a)/(b) read, so the `w7_quantities`
  source group (added to `forecaster_sources.SOURCE_GROUPS` in T-307) is
  really present there. The laptop `panel_features.parquet` itself does not
  carry W7 columns; panels without them are unaffected (the feature matrix
  only picks columns that exist, and the default engine on the current
  panel is unchanged).
- **Stage (a) — forecaster walk-forward.** `python -m
  reality_engine.research.growth_forecaster --engine xgb-gpu --workers 1
  --start 2021-01-01` on the joined panel. XGBoost histogram trees on CUDA
  when usable, CPU when not, HistGradientBoosting fallback if XGBoost is
  missing/fails; only the tree learner changes — features, targets,
  walk-forward and the hard `FIT_CUTOFF` 2026-01-01 (no 2026 fits, ever)
  are identical to the default engine. Outputs `predictions.parquet`,
  `fit_log.parquet`, `score_report.json` (the report records the engine
  and resolved XGBoost device).
- **Stage (b) — LOO attribution.** `python -m
  reality_engine.research.forecaster_attribution --engine xgb-gpu
  --workers 1` (quarterly refit). Leave-one-source-out over every source in
  `ALL_SOURCES`: the 8 original groups, `results_history_surprises`, the 4
  W4 groups (news, CRISIL, RBI/SEBI actions, NSDL FPI sector) and
  `w7_quantities`. Outputs `attribution_loo.csv`, sector/size/sector×size
  weight CSVs, `attribution_summary.json`, and a doc copy.
- **Stage (c) — placebo batch.** `python -m
  reality_engine.research.placebo_batch --n 1000 --n-jobs -1` for the six
  books in `colab/placebo_books.json` (W3-0115 v1; W3-0169/0170/0171 D3
  13-source on three gates; W3-0180 3-sleeve and W3-0184 4-sleeve — spec
  hashes verified against their post-mortems). One
  `<book_id>_placebo.parquet` per book (one row per replication: null
  excess CAGR, seed, observed excess, basis) plus `placebo_summary.json`
  with the batch p-value per book. All shuffle maths is factor_loop's
  `compute_placebos` (cost-only fast path, `placebo_basis=
  pre_tax_cost_only` — the ledger placebo basis, read its caveats in
  `docs/research/FACTOR_LOOP.md`). Observed excesses use the uploaded
  13-source forecaster scores so they match the stored ledger books; the
  stage-(a) GPU predictions are a separate deliverable and are *not* fed
  back into these books (that would be new trials, run on the laptop).

## Cost estimate (about 100 units budgeted)

Rough wall-time on A100, to be read off the printed per-stage estimates:
forecaster ~10–25 min (570 small fits), attribution ~30–90 min (~15 arms ×
quarterly refits), placebo ~30–90 min wall across cores (6,000
replications; each is one fast cost-only NAV loop, parallel via joblib).
Total ≈ 2–4 hours ≈ **24–48 units**. If a stage runs long, the printed
estimate says so; the reserve stays untouched unless Shivam re-runs.

## Resume after a disconnect

Outputs land on Drive after every stage (and the placebo batch writes
after every wave):

- `InfoDiffusion_archive/colab/outputs/forecaster_gpu/stage0/`
- `.../stage_a_forecaster/`, `.../stage_b_attribution/`,
  `.../stage_c_placebo/`

Press Run all again on a fresh runtime: stages whose marker files are on
Drive are skipped (copied back to local disk), the placebo stage copies
its Drive parquets back and continues from the last written replication.
Nothing needs to be re-run by hand.

## Inputs (Drive `colab/inputs/`, uploaded with T-307)

Copied to local disk by the notebook; the 11 GB truth snapshot is **not**
uploaded — stage (c) rebuilds `EngineData` from exported frames
(px cache + index closes + tax rules), exactly the frames `build_engine_data`
would load from the snapshot.

| File | Size |
|---|---:|
| `panel_features.parquet` | 30.9 MB |
| `forward_panel.parquet` (t260_v5) | 32.2 MB |
| `insider_features_truth_2026-12-08.parquet` | 3.6 MB |
| `forecaster_scores_13src_20261210.parquet` | 10.2 MB |
| `w7_quantity_features_20261210.parquet` | 1.0 MB |
| `placebo_books.json` | 8 KB |
| `frames/px_cache.parquet` | 105.7 MB |
| `frames/index_closes.parquet` | 0.1 MB |
| `frames/tax_rules.json` | <1 KB |

Total ≈ 184 MB. No keys, no `.env`, nothing from `D:/Shivam_Private`.

## The 2010 start: exposed, not yet fed

Both CLIs take `--start` (default `2021-01-01`) and `fit_predict_expanding`/
`fit_predict_schedule` accept any earlier `start_date`; predictions then
begin at the panel's earliest date. The current panel does **not** reach
2010, and extending it cheaply was assessed and declined (2026-12-10):
`panel_features.parquet` starts 2019-01-31 because the t260_v5 grid and
`forecaster_targets` build start there. The W4 2010–2020 stores
(`quarterly_results` for 371 Nifty500/FnO filers, `shp_history`,
NSDL flows — see `D:/RealityEngine/objective/W4_log.md`) carry results/
holdings/flows for a subset of names, but a PIT monthly panel needs the
full universe grid (prices/mcap/sector) plus the other eleven source
groups (insider pre-2015, guidance calls, deals, policy…) which those
stores do not cover. Joining only results would silently train on a
different universe. When W1/W2 build a genuine 2010 panel, the same
notebook runs it with `--start 2010-01-01` (set `FORECASTER_START`).

## Bringing results back to the laptop

1. Download `outputs/forecaster_gpu/` from Drive (rclone:
   `rclone copy gdrive:InfoDiffusion_archive/colab/outputs/forecaster_gpu
   D:/RealityEngine/colab_outputs/forecaster_gpu`).
2. Verify before trusting: `score_report.json` shows `engine=xgb-gpu` and
   `leak_rows=0` with `fit_log_max_known_date < 2026-01-01`;
   `placebo_summary.json` shows `n_done=1000` per book; observed excesses
   for W3-0115/0169+ match the ledger placebo basis.
3. Merge study outputs into the laptop stores only through the normal
   reviewed path (new predictions are new evidence, not a store swap;
   placebo batches are descriptive statistics for the named trials, not
   new ledger trials). Re-running on the rebuilt W1 snapshot uses the
   reserve units and the same notebook with rebuilt inputs.

## Code map (T-307)

- `reality_engine/research/growth_forecaster.py` — `--engine`,
  `--start`, `_fit_tree`/`_xgb_device` (CUDA → CPU → HGB fallback).
- `reality_engine/research/forecaster_attribution.py` — `--engine`,
  `--start` threaded through every LOO arm.
- `reality_engine/research/forecaster_sources.py` — `w7_quantities` group.
- `reality_engine/research/placebo_batch.py` — resumable joblib placebo
  batch; `--snapshot` (laptop) or `--frames-dir` (Colab) EngineData;
  `export_frames` builds the frames dir from a snapshot + w3 px cache.
- `colab/placebo_books.json` — the six book specs (hashes verified).
- `colab/forecaster_gpu.ipynb` — the notebook above.
- Tests: `reality_engine/tests/test_growth_forecaster_gpu.py`,
  `reality_engine/tests/test_placebo_batch.py` (tiny synthetic, CPU only).
