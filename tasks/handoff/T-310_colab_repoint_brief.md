# T-310 worker brief: re-point the W8 Colab forecaster notebook to the W1 rebuilt inputs

Ticket: T-310. Orchestrator: W2 (log `D:/RealityEngine/objective/W2_log.md`). Write IST times from python
(`python -c "import datetime as d;print(d.datetime.now(d.timezone(d.timedelta(hours=5,minutes=30))).strftime('%F %H:%M'))"`), never `TZ=... date`.

## Why
W1 rebuilt the truth snapshot (`D:/RealityEngine/rebuild_2026-12/truth_2026-12-10.duckdb`) and the forward panel
(`D:/RealityEngine/rebuild_2026-12/panel_2026-12-10/forward_panel.parquet`). The Colab notebook `colab/forecaster_gpu.ipynb`
(T-309) still reads the 12-08 inputs from `gdrive:InfoDiffusion_archive/colab/inputs/` under fixed names. Shivam runs it
on Colab in the morning; it must read the rebuilt inputs. Old inputs stay on Drive untouched (comparison).

## Evidence (checked by the orchestrator, 10 Dec 06:20 IST)
- Drive `colab/inputs/` now holds: `panel_features.parquet`, `forward_panel.parquet`, `insider_features_truth_2026-12-08.parquet`,
  `forecaster_scores_13src_20261210.parquet` (12-08 basis), `w7_quantity_features_20261210.parquet`, `placebo_books.json`, `frames/`,
  `ar_2010_2020_worklist.parquet` (another notebook's; leave it). Drive `colab/outputs/` does not exist yet (never run).
- The notebook hard-codes those input names in cells 3, 5, 7, 9 (`LOCAL / "inputs/<name>"`).
- Pinned code commit `911be8e344714c48e009d8a0954c53b2f4cdeaf1`: the forecaster, attribution and placebo code is unchanged on
  `main` since then except doc-string path defaults; the Round 7 changes in `forecaster_targets.py` / `factor_weights.py` only
  affect panel *building*, and Colab takes the panel as an input file. So **do not change `PINNED_COMMIT`**.

## Rebuilt files to upload (new names; never overwrite the old names)
| Drive name in `colab/inputs/` | Local source |
|---|---|
| `panel_features_truth_2026-12-10.parquet` | `D:/RealityEngine/forecaster/2026-12-10/panel_features.parquet` |
| `forward_panel_2026-12-10.parquet` | `D:/RealityEngine/rebuild_2026-12/panel_2026-12-10/forward_panel.parquet` |
| `insider_features_truth_2026-12-10.parquet` | `D:/RealityEngine/w3/features/insider_features_truth_2026-12-10.parquet` (built by W3 at 06:12 on the rebuilt snapshot) |
| `forecaster_scores_13src_truth_2026-12-10.parquet` | build from `D:/RealityEngine/forecaster/2026-12-10/predictions.parquet`: keep only `date, entity_id, isin, sector, size_bucket` and `score_*`, `pred_*`, `naive_*` columns; **drop every `target_*` column** (forward outcomes). Write the local copy to `D:/RealityEngine/w3/features/forecaster_scores_13src_truth_2026-12-10.parquet` too. Check it has the same columns as the 12-08 file `D:/RealityEngine/w3/features/forecaster_scores_13src_20261210.parquet`. |
| `frames_truth_2026-12-10/` (px_cache.parquet, index_closes.parquet, tax_rules.json) | `python -c "from reality_engine.research.placebo_batch import export_frames; export_frames('D:/RealityEngine/rebuild_2026-12/truth_2026-12-10.duckdb', 'D:/RealityEngine/colab_inputs/frames_truth_2026-12-10', 'D:/RealityEngine/w3/cache')"` (reads `D:/RealityEngine/w3/cache/px_truth_2026-12-10.parquet`, already built by W3; read-only on the snapshot) |
| `w7_quantity_features_20261210.parquet` | unchanged (built from the W7 store, not the truth snapshot); keep using the existing Drive file |

Upload with `rclone copyto <local> gdrive:InfoDiffusion_archive/colab/inputs/<name>` (and `rclone copy <dir> gdrive:.../inputs/frames_truth_2026-12-10`), then
`rclone lsl gdrive:InfoDiffusion_archive/colab/inputs/` and confirm each size equals the local size.

## Notebook change (`colab/forecaster_gpu.ipynb`, worktree branch)
1. In cell 1 add one input-set block, overridable by env, default = rebuilt:
   `INPUT_TAG = os.environ.get("FORECASTER_INPUT_TAG", "truth_2026-12-10")` and a dict `INPUTS` mapping
   `panel_features`, `forward_panel`, `insider`, `scores`, `w7`, `frames` to the rebuilt names above; with
   `FORECASTER_INPUT_TAG=truth_2026-12-08` it maps to the old names (`panel_features.parquet`, `forward_panel.parquet`,
   `insider_features_truth_2026-12-08.parquet`, `forecaster_scores_13src_20261210.parquet`, `frames`).
2. `DRIVE_OUT` becomes `.../colab/outputs/forecaster_gpu_<INPUT_TAG>` so a 12-08 run and a rebuilt run can never skip each
   other's stages through the Drive marker files.
3. Cells 3, 5, 7, 9 read every input through `INPUTS[...]`. Nothing else in the stages changes (engine, workers, start,
   refit step, placebo N, pinned commit).
4. Update the cell-0 markdown and the final markdown cell: input tag, new output folder.
5. Validate: `python -c "import json;json.load(open('colab/forecaster_gpu.ipynb',encoding='utf-8'))"`, and a local smoke run
   of cell 1 + cell 3's path resolution only (no stages) with `REALITY_COLAB_DRIVE_ROOT` pointed at a temp folder holding
   empty placeholder files is enough; do not run the forecaster stages.
6. Upload the edited notebook over `gdrive:InfoDiffusion_archive/colab/forecaster_gpu.ipynb` only after the inputs are
   verified (Shivam opens the Drive copy).

## Docs (same commit; no docs, no merge)
- `docs/COLAB.md` "Forecaster GPU + placebo batch" section: input table gets the rebuilt rows and sizes, a line that the
  default input set is `truth_2026-12-10` (`FORECASTER_INPUT_TAG` switches back), the new output folder in "Resume" and
  "Bringing results back", and that the pin stays `911be8e3` (why: above). Note that stage (c) observed excesses now come
  from the rebuilt panel and scores, so they will not equal the 12-08 ledger values of W3-0115/0169-0171/0180/0184 until W3
  re-runs those books on the rebuilt snapshot.
- Do not touch `tasks/STATE.md` or `docs/research/GROWTH_FORECASTER.md` (the orchestrator does).

## Limits
- Read-only on the snapshot and every `D:/RealityEngine` source; new files only under `D:/RealityEngine/colab_inputs/` and the
  scores copy above. Never delete or rename anything on Drive. No keys printed. `docs/SSD_WRITE_PROTOCOL.md` applies (all
  writes here are small).
- Commit on your worktree branch with message `T-310: re-point Colab forecaster notebook to truth_2026-12-10 inputs`; do not
  merge or push `main`.

## Acceptance (report each with its output)
1. `rclone lsl gdrive:InfoDiffusion_archive/colab/inputs/` listing showing the 4 new files + `frames_truth_2026-12-10/` with sizes matching local.
2. Scores file: row count, column list, `0` `target_*` columns, max `date`.
3. Notebook JSON loads; `git diff --stat main` shows only `colab/forecaster_gpu.ipynb` and `docs/COLAB.md`; `PINNED_COMMIT` unchanged.
4. `python reality_engine/scripts/doc_gate.py` clean on the branch.

## Stop rule
If an upload fails twice, a size mismatches, or export_frames cannot find the px cache: stop, report the exact error, change nothing else.
