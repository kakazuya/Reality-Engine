# Colab runs

How-to for the Google Colab compute-unit runs (OBJECTIVE section 9, units
expire 13 Dec 2026). Shivam presses **Run all** under the Neo account; every
notebook is resumable and holds no secrets (the repo is public).

## Drive folder: resolved in every notebook (T-312)

All three notebooks (`forecaster_gpu.ipynb`, `ar_2010_2020_text.ipynb`,
`ar_2010_2020_ocr.ipynb`) find the shared `InfoDiffusion_archive/colab`
folder with the same resolver (the marked `COLAB DRIVE RESOLVER (T-312)`
block in each notebook's config cell). The folder is shared from another
Google account, so on some Colab sessions Drive mounts it under a
shortcut-target path instead of `MyDrive`. Resolution order:

1. `REALITY_COLAB_DIR` — points straight at the `colab` folder.
2. `REALITY_COLAB_DRIVE_ROOT` — points at the Drive root; the colab folder
   is `<root>/InfoDiffusion_archive/colab` (the forecaster notebook's
   original env var, still honoured by all three).
3. Auto-detect, in order: `/content/drive/MyDrive/InfoDiffusion_archive/colab`,
   then
   `/content/drive/.shortcut-targets-by-id/17bo9HqA30jsgPkdFkNNU6_X_FAEFmDeB/colab`.

If none exists, the notebook stops with a `FileNotFoundError` listing every
path tried. Every input/output path derives from the resolved folder
(`inputs/`, `outputs/...`); the AR notebooks resolve right after their
mount cell, the forecaster notebook in its config cell (after its mount).

## AR 2010-2020 annual-report text + OCR (T-308, W8 item 2)

Code (laptop): `reality_engine/ingestion/ar_colab_loader.py`. Tests:
`reality_engine/tests/test_ar_colab_loader.py`,
`reality_engine/tests/test_ar_colab_worklist.py` (offline, tiny fixtures).
Notebooks: `colab/ar_2010_2020_text.ipynb` (CPU runtime) and
`colab/ar_2010_2020_ocr.ipynb` (L4 GPU runtime), also copied to
`gdrive:InfoDiffusion_archive/colab/`.

### What runs, in order

1. **Worklist (already exported).**
   `gdrive:InfoDiffusion_archive/colab/inputs/ar_2010_2020_worklist.parquet`
   — 36,365 reports: every `ar_index` row of `D:/RealityEngine/w4_sources/ar_2010_2020.db`
   not already `ok` in `ar_texts` (39,105 pointers, 2,740 read by T-303).
   Priority order: 0 = strategy-liquid universe (Nifty500 or F&O per the T-303
   join; 790 reports), 1 = other mapped companies with an ISIN (29,590),
   2 = unmapped (5,985); dated before undated, then by publication date.
   Columns: `doc_id` (`scripcode|year|file_key`, the T-303 `src_row`),
   `scripcode, year, file_key, pdf_url, isin, symbol, company_name,
   published_date, published_at` (BSE `dt_tm`), `is_nifty500, is_fno_eligible,
   strategy_universe, priority, seed_status, downloadable`. `seed_status`
   carries T-303 knowledge: 43 `no_text` (scanned) go straight to the OCR
   queue; `fetch_error` rows (6) are retried.
   Regenerate any time with
   `python -m reality_engine.ingestion.ar_colab_loader --export-worklist PATH --upload-worklist`
   (reads `ar_2010_2020.db` read-only via `connect_ro`).
2. **Text notebook (CPU).** Mounts Drive, downloads each PDF **into memory
   only** (never written to disk or Drive, so no PDFs ever sit on Drive),
   at most 2 requests/second (0.55 s spacing), retries with backoff,
   `Retry-After` honoured, generic browser User-Agent with no personal
   details. Per page: usable text layer (>= 20 non-blank chars) -> shard
   row; otherwise -> OCR queue row. Shards of 500 documents (sorted by
   `(doc_id, page)`) go to `outputs/ar_text/shard_NNNNN.parquet` with
   columns `doc_id, scripcode, year, file_key, isin, symbol, page,
   text_zlib` (zlib level 6), `method=text_layer`, `pdf_sha256, pdf_url,
   fetched_at` (UTC), `published_date, published_at, notebook_version`.
   Queue shards (`page`, `reason=seed_no_text_all_pages|no_text_layer`)
   go to `outputs/ar_ocr_queue/queue_NNNNN.parquet`; a per-batch
   `manifest_NNNNN.parquet` records every outcome (`ok, ocr_queue, no_url,
   http_404, parse_error` are never retried; `fetch_error` is retried next
   run). Re-running skips doc ids already in shards, the queue, or a
   finished manifest. Set `PILOT_DOCS = 500` for a first pilot batch.
3a. **OCR queue job (10 Dec 2026, preferred).** `colab/ar_ocr_worker.py` runs one OCR worker per Drive-queue job (`--worker k --workers N --colab-dir <shared colab folder>`): docTR on the GPU (5.3x RapidOCR on the T4 benchmark), most-useful-first order (whole-report scans 2015-20, then partial docs 2015-20, then 2010-14), resume from every shard/manifest, shards `shard_L<k>_NNNNN.parquet`, `method = ocr_doctr`; it execs the notebook's cell 3 helpers so the polite-fetch rules stay in one place (per-worker interval 0.55 s x N, so <=2 requests/s in total).
3. **OCR notebook (L4 GPU).** Reads the queue (`page = 0` means every page
   of that report), re-downloads only those PDFs (memory only), renders
   queued pages at 200 dpi and OCRs them (PaddleOCR on CUDA when available,
   else RapidOCR; the engine actually used is recorded). Same shard shape
   and folders under `outputs/ar_ocr/`, `method = ocr_<engine>`, resumable
   per page. Same polite limits and block stop rule as the text notebook.
4. **Stop rule (both notebooks).** If more than 20% of the last 200 requests
   fail with 403/429/5xx (armed after 50 requests), the run stops, writes a
   partial batch, drops `outputs/ar_text/BLOCKED.txt` (or `ar_ocr/`), and
   prints why. Never work around a BSE block from that address; wait and
   press Run all again later.
5. **Loader (laptop).**
   `python -m reality_engine.ingestion.ar_colab_loader` rclone-copies both
   shard folders to a temp folder, builds the new store
   `D:/RealityEngine/w4_sources/ar_2010_2020_text.db` by SSD Protocol A
   (fresh `.tmp`, journal off, sorted, indexes after load, `build_run` row,
   `run_id` on every row), deletes the temp shards, and prints the size.
   `--shards-dir PATH` loads a local folder instead (tests, pilots);
   `--keep-shards` keeps the temp pull. See `docs/W4_DATED_SOURCES.md`
   (AR 2010-2020 Colab text store) for the schema.

### Local hand-check before the first Colab run (2026-12-10)

The download+extract path (the loader helpers the notebooks carry) ran
locally on 10 worklist PDFs at 1 request/second, 0 blocked requests:

- 6 mapped reports across 2010-2020 extracted cleanly: 96-100% usable
  pages; symbol/company-name and report year found in the extracted text;
  zlib round-trip exact (e.g. TCS 2019: 255 pages, 252 usable).
- 2 unmapped reports (no symbol/ISIN in the index) extracted cleanly and
  verified against their own covers (`GAJRA BEVEL GEARS LIMITED` 2013,
  `N. R. INTERNATIONAL LIMITED` 2020).
- 2 scanned reports (GOLECHA 2013, BEML 2011 seed) had no usable text
  layer on any page and route to the OCR queue exactly as designed.
- Side findings: 5 dead URLs confirmed 404 (4 of them are T-303's known
  `fetch_error` rows; the notebooks record `http_404` and never retry
  them); the 230 MB Dr Reddy's 2013 report (T-303's over-cap failure)
  downloads and extracts fine under the raised 400 MB cap (extracted in
  18 s locally).

### Time and units

Measured anchors: T-303 read 2,789 reports in about 107 minutes locally
(2.3 s/report including checkpoint writes). This run's 0.55 s spacing on
Colab plus Google-IP download speeds put the text stage at roughly
3-5 s/report: **priority 0 (790 reports, the liquid universe) in about
1 hour of session time**, the full 36,365 in roughly 30-50 session-hours
across resumable Run-alls. The OCR stage (unknown queue size until the
text run lands; T-303's scanned-page rate was about 1.5% of documents,
2-3% of pages) is roughly 3-8 L4 session-hours. Compute units burn per
session-hour at the account's plan rate, so watch the unit meter after
the 500-document pilot (each notebook prints elapsed minutes per shard
batch): within the approved ~60 units, priority 0 lands first by design,
then as much of priority 1 as the units allow. Expected store size:
about 150 KB compressed text per report on T-303's measure, so the full
run is roughly 6-7 GB — total queried stores stay near 110 GB, far under
the 300 GB cap.

## AR vLLM extraction (T-313, W8 item 4)

Shivam approved the remaining Colab units (about 120 of 199, A100, expiring
13 Dec 2026) for an open-weight model over the 2010-2020 AR texts, as the free
Muse Ember lanes hit limits. Code (laptop):
`reality_engine/ingestion/ar_extract_vllm.py` (candidate-page selection,
prompt, deterministic splice gates, shard contract, grade-gate helpers and the
loader); tests `reality_engine/tests/test_ar_extract_vllm.py` (offline, mock
model call). Notebook: `colab/ar_extract_vllm.ipynb` (A100 runtime, no
secrets), also copied to `gdrive:InfoDiffusion_archive/colab/`. Its extraction
core is a verbatim copy of the tested module (a test pins the sentinels and the
prompt fingerprint), so the notebook needs no repo clone.

### Model choice

Reader is config (T-313 Addendum 1): preferred **`Qwen/Qwen4-35B-A3B-FP8`**
(39.7 GB FP8 + 20.5 GB N-gram table in host RAM; vLLM ≥0.36 nightly; Hopper/
Blackwell listed, A100 sm80 not — KV cache fp16 on sm80), fallback
`Qwen/Qwen3-32B-AWQ`. **Probe Qwen4 first** with `colab/qwen4_probe.ipynb`
(GPU check, load, 5 sample pages, tokens/s; thinking off via both
`enable_thinking=false` and `reasoning_effort=none`). A model switch changes
the fingerprint: fresh trial + grade either way.

Fallback build: **`Qwen/Qwen3-32B-AWQ`**, the official Qwen AWQ 4-bit build
(https://huggingface.co/Qwen/Qwen3-32B-AWQ): Apache-2.0 licence (commercial
research use permitted, keep the notice), 32.8B parameters in 4-bit AWQ
weights (about 18-20 GB), served by vLLM (`vllm>=0.8.5` per the model card).
On an A100 40 GB that leaves roughly half the card for KV cache and batched
decoding at a 16,384-token context. It runs with thinking disabled
(`enable_thinking=False`) and temperature 0: this is verbatim table
extraction, and reasoning tokens would only spend units and break JSON. The
14B AWQ sibling is the fallback if the trial measures too slow (about twice
the speed, weaker basis/period discrimination); switching model changes the
prompt fingerprint, so the grade below must then be redone. Planning rates on
A100 for this AWQ build, to be replaced by the trial's own measurement:
prefill about 8,000-12,000 tokens/s aggregate, decode about 3,000-4,000
tokens/s aggregate at batch 16 (the shared prompt head is prefix-cached).

### What runs, in order

1. **Inputs (Drive, read-only).** `outputs/ar_text/` and `outputs/ar_ocr/`
   page-text shards (T-308), plus `inputs/ar_text_seed/` when present.
   Checked 2026-12-10: neither `outputs/ar_text/` nor a seed copy existed on
   Drive yet, so run the text notebook's priority-0 batch first (or upload
   the seed export below). The 2,740 T-303 seed texts live only in the laptop
   `ar_2010_2020.db` (`ar_texts`, pages joined without boundaries); export
   them as whole-document page-0 shards with
   `python -m reality_engine.ingestion.ar_extract_vllm --export-seed-shards <dir> --seed-db D:/RealityEngine/w4_sources/ar_2010_2020.db`,
   then `rclone copy <dir> gdrive:InfoDiffusion_archive/colab/inputs/ar_text_seed`.
   Seed rows cite page 0 (page honestly unknown) and say so in their manifest.
2. **Candidate pages (script, no model; contract v2, T-313).** Keyword-scored
   buckets — financial (top 8), cash-flow (3), notes (4), auditor (2),
   operating/MD&A (8) — plus neighbours of each bucket's top 2, capped at
   52,000 characters per document with page markers. The model never reads a
   whole report. See `docs/AR_ATOM_CONTRACT.md`.
3. **Extraction (vLLM).** One prompt per document, contract v2 (`docs/AR_ATOM_CONTRACT.md`):
   the v1 P&L/balance lines **plus** balance-sheet detail, cash-flow lines,
   per-share (EPS/dividend/shares/face value), bank/NBFC and insurance sets,
   segment detail, governance/audit text facts, related-party/contingent
   lines and operating additions — 86 codes, plus `NEW:<words>` for printed
   off-list facts (kept, labelled). Every row also carries `statement`,
   `period_end_date` (+reason when unstated), `fiscal_year_end`,
   `table_or_text`; `value_inr` is script-computed and `restated` is
   loader-stamped (previous figure vs earlier report), never model-read.
   The loader stamps a script-built `atom_context` table (PIT sector by ISIN,
   close on/before `known_at`, ADV60, filing-late flag; later-delisted kept
   in separate `uses_future=1` columns).
   `other_income`/`tax_expense` are supporting lines so the arithmetic below
   can run. Every row carries doc id, page, verbatim snippet, model
   name/version, prompt version + fingerprint, extraction `run_id` and time,
   plus the row-contract set (period/basis/unit/scale as printed, known_at,
   reader/read_model/read_gateway/read_harness/prompt_fp/read_at).
4. **Deterministic gates (script, not the model).** A row is dropped when its
   snippet is not verbatim on the cited page, its value text is not inside
   the snippet, the measure is off the closed list, basis is not
   standalone/consolidated, a unit is missing, or the value does not parse.
   Unsure means no row. Arithmetic mismatches (PBT − tax ≠ PAT,
   revenue + other income ≠ total income, EBITDA reconciliation) are soft
   flags on the rows, never corrections.
5. **Outputs (resumable).** Trial: `outputs/ar_extract_trial/`. Bulk:
   `outputs/ar_extract/`. Shard + manifest pairs of 160 documents, terminal
   outcomes skipped on re-run, `parse_error`/`model_error` retried.

### The 40-document trial and the grade gate (before any bulk run)

1. Set `RUN_MODE = "trial"` (the default), Run all: the first 40
   strategy-universe documents with candidate pages. If the grade pack below
   comes out under 60 rows or with no operating rows, run again with
   `TRIAL_DOCS = 80` (resume appends; grade the combined pack).
2. Load the trial on the laptop (below) into a trial store, then build the
   seeded 60-row pack (at most 2 rows per document, each with its cited page
   text and same-bucket sibling values for the arithmetic):
   `python -m reality_engine.ingestion.ar_extract_vllm --grade-pack pack.jsonl --extract-db D:/RealityEngine/w4_sources/ar_extract_trial.db --text-db D:/RealityEngine/w4_sources/ar_2010_2020_text.db --seed 312`
   (seed docs cite the page-0 whole text).
3. A **non-author** grader (T3 delegate, read-only; never the prompt author)
   grades R/P/W/J per `docs/grading/number_rubric.md`, recomputing the
   arithmetic and checking period, basis and unit against the page. Bar
   (>= 70% R and <= 5% W+J of 60, checkpoint-grade skill).
3b. **RECALL check (T-313 step 5, mandatory).** The same non-author grader
   lists every gold fact on N sampled trial pages (5-10 pages across the
   trial docs) that the selected-page chunk delivered, and counts how many
   the extraction actually produced. Bar: **>= 90% recall** of gold facts on
   selected pages. Record `recall_found`/`recall_total` in the grade marker
   (`write_grade_marker(..., recall_found=, recall_total=)`); the bulk gate
   refuses a marker without a passing recall check. R/P/W/J alone gates
   nothing in v2 — a reader can be precise on a narrow slice and still miss
   whole categories (v1 measured 17.1% reachable on the 12-report test).
4. Record a pass two ways: the notebook's marker cell writes
   `outputs/ar_extract/GRADE_PASS.json` (fingerprint, counts, reviewer,
   evidence), and on the laptop
   `python -m reality_engine.v2.read_gate record --doc-type ar_vllm_extract --verdict pass --reviewer <grader> --author <author> --evidence <pack> --rows 60`
   (the fingerprint is `ar_extract_vllm.py:prompt_fingerprint()`, wired into
   `read_gate.fingerprint`). A fail gets a structural fix (prompt/gate/model),
   a `PROMPT_VERSION` bump, and a fresh trial + grade.
5. Only then `RUN_MODE = "bulk"`: the notebook refuses to start without a
   passing marker at the current fingerprint.

### Time and units (planning estimate, trial replaces it)

Contract v2 (T-313, measured on the 12-report sample): about 56,000 prompt
characters per document at the widened 52k chunk cap, which at the planning
rates above is **priority 0 (790) in about 4 units**, but the **full 36,365
at roughly 177 units — over the ~120 remaining (expiring 13 Dec)**. Priority
proposal (no silent field cuts): priority 0 all, then priority 1 (mapped)
in worklist order until the unit meter nears the budget (~24k docs), with
priority 2 only if units remain; the 36k-cap fallback (v1-equivalent
selection) is quoted in `docs/AR_ATOM_CONTRACT.md` if the trial shows
context overflow. The Qwen4 probe's measured tokens/s replaces the planning
rates before bulk. The notebook prints elapsed minutes per shard and an
`estimate_units` projection from the manifests it has written. Two readers:
Ember (free) reads the same selected pages for the priority set in
parallel; the loader matches both reads into `atoms` with a documented
confidence score and a `review_queue` for disagreements
(`--second-reader-dir`), never overwriting either raw read.

### Bringing results back (laptop loader)

`python -m reality_engine.ingestion.ar_extract_vllm` rclone-pulls
`outputs/ar_extract/` and builds a **new dated store**
`D:/RealityEngine/w4_sources/ar_extract_vllm_2010_2020_<date>.db` by SSD
Protocol A (fresh `.tmp`, journal off, sorted insert, indexes after load,
`build_run` row; `--shards-dir` for local shards, `--remote` for the trial
folder). Schema: `docs/W4_DATED_SOURCES.md` (AR vLLM extraction store).

**Rule for using these rows.** Every row loads as `status = 'unverified'`,
labelled as a model read over the BSE PDF. They are never served as verified
filed numbers: promotion needs an independent check against filed
results/XBRL within 1% (row contract), which this ticket deliberately does
not do. Forecasts that use them must carry the unverified label.

## Colab MCP server (laptop, 10 Dec 2026)

T3 gives agents on the laptop Google's Colab MCP server (`colab-mcp`), registered with `t3_mcp_server_update`: `uvx --from git+https://github.com/googlecolab/colab-mcp@b9ab3899e0f1fa493390b1fd6d54aa2e464ecdf1 colab-mcp` (`uv` 0.13.1 installed with `pip install --user uv`; `uvx.exe` in `C:/Users/agarw/AppData/Roaming/Python/Python314/Scripts/`). It lets an agent add, run and read cells of a Colab notebook that is open in a browser tab (Chrome or Edge) signed in to the Antigravity Neo Google account, so agents can run and resume these notebooks without Shivam pressing Run all. It needs a client that refreshes its tool list while running (Claude Code is named by Google; OpenCode and Antigravity are untested). The first start was blocked by Windows Smart App Control; Shivam turned Smart App Control off on 10 Dec. **Superseded as the preferred path by the Drive job queue below (10 Dec 22:00 IST: colab-mcp browser-driving proved unreliable); colab-mcp is now the fallback only.**

## Drive job queue (preferred over colab-mcp) (W8, 10 Dec 2026)

Shivam opens one Colab tab and runs ONE cell once; after that any agent
(Claude, OpenCode, Antigravity, laptop or PC) submits and monitors Colab
jobs with rclone only — no MCP, no browser driving. Code:

**Queue folder (11 Dec fix):** the runner started by `colab/colab_restart.ipynb` reads `colab/q/jobs/` (Drive path `InfoDiffusion_archive/colab/q`), so `colab_jobs.py` now defaults `--base` to `InfoDiffusion_archive/colab/q`. Before this fix the default was `InfoDiffusion_archive/colab`, and a job submitted there (`t322-ar-ocr-p2`) sat unseen for 8 hours; it was moved to `q/jobs/inbox/` and the stray copy kept in `colab/jobs/misfiled/`. Jobs that read inputs from the shared colab folder must pass `--colab-dir /content/drive/.shortcut-targets-by-id/17bo9HqA30jsgPkdFkNNU6_X_FAEFmDeB/colab`, because the runner sets `REALITY_COLAB_DIR` to the queue folder for its children.

- `colab/colab_runner.ipynb` — markdown header + one code cell: mounts
  Drive, resolves the shared folder, writes the runner to
  `/content/colab_runner.py` and starts it with `nohup` in the
  background, then returns immediately. The resolver is the
  content-aware variant of the T-312 one above: `REALITY_COLAB_DIR`
  (then `REALITY_COLAB_DRIVE_ROOT`), then the shortcut-contents target,
  then MyDrive — a candidate counts only when populated, so an empty
  MyDrive decoy never wins over the real shared folder.
- `reality_engine/colab/colab_runner.py` — the runner (standard library
  only, so it runs alone in Colab). The notebook embeds this exact text;
  a test asserts the two match. Polls every 20 s, writes the heartbeat
  `jobs/runner.json` every 20 s and each job's `jobs/status/<job_id>.json`
  every 30 s (state queued/running/done/failed/killed, pid,
  started/ended in UTC and IST, exit code, last 40 log lines, GPU/CPU/RAM).
- `reality_engine/colab/__init__.py` — package marker for the runner.
- `reality_engine/scripts/colab_jobs.py` — the agent CLI (below).
- `reality_engine/tests/test_colab_runner.py` — offline tests (temp
  folder stands in for Drive; `runtime.unassign` mocked).

### One-time setup (Shivam, about 2 minutes)

1. Open `colab/colab_runner.ipynb` in the Neo Google account (the copy
   in `gdrive:InfoDiffusion_archive/colab/`).
2. Pick any runtime (A100/L4/T4 as the coming jobs need; change the
   runtime type only between sessions, never under a running queue).
3. Run the one code cell. It mounts Drive, resolves the shared folder,
   writes the runner and starts it in the background.
4. **Keep the tab open.** Colab Pro without background execution needs
   the tab open while jobs run; closing it can reclaim the runtime.
   After this one cell, nobody touches the browser again.

### How agents submit, monitor and stop

```
python -m reality_engine.scripts.colab_jobs submit --script path/to/script.py --job-id X --gpu heavy --arg 2021-01-01 --pip xgboost --env K=V
python -m reality_engine.scripts.colab_jobs submit --script colab/x.py@<commit-sha> --job-id X
python -m reality_engine.scripts.colab_jobs status [job_id] [--json]
python -m reality_engine.scripts.colab_jobs logs <job_id> --tail 100
python -m reality_engine.scripts.colab_jobs stop <job_id>
python -m reality_engine.scripts.colab_jobs unassign
```

- Layout under `<colab>/jobs/`: `inbox/` (specs), `running/` (specs
  claimed atomically), `scripts/` (uploaded scripts), `logs/<job_id>.log`,
  `status/<job_id>.json`, `control/`, plus `runner.json` (heartbeat:
  IST time, jobs running/queued, GPU/CPU/RAM, runtime type).
- Job spec: `job_id`, `submitted_by`, `script` (a name under
  `jobs/scripts/`, uploaded by `submit`, or `{"repo_commit", "path"}` for
  a pinned repo checkout), `args`, `env`, `pip` (installed once per
  package set, cached), `gpu` (`heavy`/`light`/`none`), `max_hours`,
  `priority` (`P0` primary, `P1` default, `P2` filler; T-322 below).
  Queue order is priority first, then submission time. GPU rule: at
  most one `heavy` job at a time; `light`/`none` jobs run alongside.
- Control files in `jobs/control/`: `<job_id>.STOP` (SIGTERM, then
  SIGKILL after 60 s), `RUNNER.STOP` (runner exits after the current
  jobs finish), `UNASSIGN` (the runner calls `runtime.unassign()` once
  no job is running, so units stop burning). `stop`/`unassign` CLI
  commands just drop these files.
- Remotes: reads use `gdrive_ro:` (readonly scope; it sees the shared
  folder), writes use `gdrive:` (drive.file scope — the writable laptop
  remote for the shared folder). Both are flags: `--remote` (writes,
  default `gdrive:`) and `--read-remote` (reads, default `gdrive_ro:`).
  Exit codes: 0 ok, 1 named job failed/killed, 2 usage/transfer error,
  3 runner heartbeat missing (see the CLI docstring).
- Secrets are never printed or stored: env values are never logged
  (only env keys land in status files), and no personal details go in
  any request. The queue holds no keys.

### Priorities and the blind guard (T-322, 11 Dec 2026)

`submit --priority P0|P1|P2` (default `P1`) sets the spec's `priority`
field (`reality_engine/scripts/colab_jobs.py:build_spec` validates it;
`reality_engine/colab/colab_runner.py` carries the same vocabulary,
and the runner notebook `colab/colab_runner.ipynb` embeds the updated
runner verbatim). The runner starts the highest-priority queued job
first, submission time breaking ties within a priority, still under
the one-`heavy`-at-a-time GPU rule. Specs queued before T-322 have no
`priority` field and run as `P1` (runner fallback; the CLI itself
rejects unknown labels).

Yield rule: a running **P2 `heavy`** job yields its GPU slot to a
queued P0/P1 `heavy` job — the runner SIGTERMs it at the next poll
(SIGKILL after 60 s if ignored), moves its spec from `jobs/running/`
back to `jobs/inbox/` under the same `job_id`, and marks it `queued`
(never failed); when the slot frees, the same job resumes. The runner
cannot see a job's internal checkpoint, so a yielded job loses only
work since its last flush — the OCR worker
(`colab/ar_ocr_worker.py`, the intended filler) flushes shards every
`--docs-per-shard` documents and resumes from shards/manifests, which
is its checkpoint. P0/P1 jobs never yield, and `light`/`none` jobs
never force a yield (they run alongside anyway). A queue-uploaded
OCR worker may omit `--colab-dir` (it auto-detects the shared folder
and falls back to the copy of `ar_2010_2020_ocr.ipynb` on Drive for
its helpers).

**Re-run needed:** priority ordering and yielding live in the runner
process already running in Colab, so they take effect only after
Shivam re-runs the one cell of the updated
`colab/colab_runner.ipynb`. Until then a restarted old runner ignores
the `priority` field harmlessly and queues by submission time.

Blind guard: `reality_engine/research/blind_periods.py` is the one
home for the blind periods (2010-2015, H1 2027, the 2026 live year)
and for the T-322 helpers `assert_train_window(dates,
lo="2016-01-01", hi="2025-12-31")` and `assert_no_outcome_join(...)`,
which raise `BlindGuardError` (a `ValueError`) on any 2010-2015, 2026
or 2027 date; `reality_engine/research/blind_guard.py` re-exports
them for job scripts. Wired into the exact CLI entrypoints the
forecaster notebook stages call: `growth_forecaster.main` (in
`reality_engine/research/growth_forecaster.py`) asserts the `--start`
date is in-window and the fit log's `max_known_date` outcome join is
clean, and `forecaster_attribution.main` (in
`reality_engine/research/forecaster_attribution.py`) asserts its
`--start`. Library callers of `fit_predict_expanding` are unchanged
(feature warm-up reads of pre-2016 rows stay legal; outcomes/labels
still never use them through these jobs). The forecaster notebook's
`PINNED_COMMIT` must point at a commit containing the guard for the
wiring to be active on Colab. Tests:
`reality_engine/tests/test_colab_priority_and_blind_guard.py`.

### Optional SSH path (documented only — do not enable)

If interactive access is ever needed while units remain: in Colab,
install `openssh-server` and `cloudflared`, disable password auth
(key-only, Shivam's public key), start `sshd`, open a cloudflared
quick tunnel to `localhost:22`, and publish the tunnel host to
`jobs/ssh.json`. From Windows, connect with:

```
ssh -o ProxyCommand="cloudflared access ssh --hostname %h" <user>@<tunnel-host>
```

Implemented as a queue job (10 Dec 2026, Shivam: "let's try this"): `colab/ssh_tunnel.py` (submit with `--gpu none --max-hours 60 --env "PUBKEY=<public key>"`; the laptop's key is `~/.ssh/colab_ed25519`). It prints `SSH_HOST=<name>.trycloudflare.com` in the job log (and writes `jobs/ssh.json` when `REALITY_COLAB_DIR` is set). Connect: `ssh -i ~/.ssh/colab_ed25519 -o ProxyCommand="cloudflared access ssh --hostname %h" root@<host>` (cloudflared on the client: `winget install Cloudflare.cloudflared`). Stop it with `colab_jobs stop <job_id>`; never run it after the units expire on 13 Dec 2026.

Colab's FAQ allows SSH/remote control only while the account has a
positive compute-unit balance. The Neo account's units expire
**13 Dec 2026**; after that this path is not allowed. It is not enabled
by default — the Drive queue above is the supported path.

## Forecaster GPU + placebo batch (T-309, W8 item 1)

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

- **Stage 0 — panel + W7 join.** Drops all-NaN W7 placeholder columns from
  the panel first (T-312): the rebuilt `truth_2026-12-10` panel carries six
  all-NaN placeholder W7 columns (`raw_material_to_rev, inventory_to_rev,
  capacity_utilisation_pct, capacity_yoy_pct, volume_yoy_pct,
  order_book_to_rev`, written because `SOURCE_GROUPS` gained a
  `w7_quantities` group), and merging those would suffix-clash (`_x`/`_y`)
  and hide the real W7 values. Present-and-all-NaN placeholders are dropped
  (the dropped list is printed); a present W7 column holding real data
  stops stage 0 with a clear error — real data is never silently
  overwritten. After the merge it asserts no `_x`/`_y` column remains and
  every W7 column is present exactly once. Then it merges
  `w7_quantity_features` (PIT monthly quantities, T-297) into
  `panel_features.parquet` on `(date, entity_id)`. The joined panel is what
  stages (a)/(b) read, so the `w7_quantities` source group (added to
  `forecaster_sources.SOURCE_GROUPS` in T-309) is really present there.
  Panels without W7 placeholder columns (e.g. the 12-08 panel) are
  unaffected (the feature matrix only picks columns that exist, and the
  default engine on the current panel is unchanged).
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
  13-source forecaster scores (the rebuilt `truth_2026-12-10` set by
  default), so they match the stored ledger books only for the 12-08
  input set — see the caveat under Inputs; the stage-(a) GPU predictions
  are a separate deliverable and are *not* fed back into these books
  (that would be new trials, run on the laptop).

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

- `InfoDiffusion_archive/colab/outputs/forecaster_gpu_<INPUT_TAG>/stage0/`
  (default `forecaster_gpu_truth_2026-12-10/`; the tag suffix keeps a
  12-08 run and a rebuilt run from skipping each other's stages)
- `.../stage_a_forecaster/`, `.../stage_b_attribution/`,
  `.../stage_c_placebo/`

Press Run all again on a fresh runtime: stages whose marker files are on
Drive are skipped (copied back to local disk), the placebo stage copies
its Drive parquets back and continues from the last written replication.
Nothing needs to be re-run by hand.

## Inputs (Drive `colab/inputs/`, uploaded with T-309)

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
| `panel_features_truth_2026-12-10.parquet` (rebuilt) | 30.8 MB |
| `forward_panel_2026-12-10.parquet` (rebuilt) | 32.8 MB |
| `insider_features_truth_2026-12-10.parquet` (rebuilt) | 4.0 MB |
| `forecaster_scores_13src_truth_2026-12-10.parquet` (rebuilt; same 14 columns as the 12-08 file, no `target_*`) | 10.3 MB |
| `frames_truth_2026-12-10/px_cache.parquet` (rebuilt) | 107.5 MB |
| `frames_truth_2026-12-10/index_closes.parquet` (rebuilt) | 0.1 MB |
| `frames_truth_2026-12-10/tax_rules.json` (rebuilt) | 1.7 KB |

Rebuilt set total ≈ 186 MB (12-08 set ≈ 184 MB, still on Drive untouched
for comparison). No keys, no `.env`, nothing from `D:/Shivam_Private`.

The notebook's default input set is `truth_2026-12-10` (T-310, the W1
rebuilt snapshot inputs); set `FORECASTER_INPUT_TAG=truth_2026-12-08`
to switch every input back to the 12-08 names above. All stages resolve
inputs through the `INPUTS` dict in cell 1, and outputs land under
`outputs/forecaster_gpu_<INPUT_TAG>/`. The code pin stays `911be8e3`:
the forecaster/attribution/placebo code is unchanged on `main` since
then except doc-string path defaults, and the Round 7 changes in
`forecaster_targets.py` / `factor_weights.py` only affect panel
*building* — Colab takes the panel as an input file.

Stage (c) caveat: observed excesses now come from the rebuilt panel and
scores, so they will not equal the 12-08 ledger values of
W3-0115/0169-0171/0180/0184 until W3 re-runs those books on the rebuilt
snapshot.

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

1. Download `outputs/forecaster_gpu_truth_2026-12-10/` from Drive (rclone:
   `rclone copy gdrive:InfoDiffusion_archive/colab/outputs/forecaster_gpu_truth_2026-12-10
   D:/RealityEngine/colab_outputs/forecaster_gpu_truth_2026-12-10`).
2. Verify before trusting: `score_report.json` shows `engine=xgb-gpu` and
   `leak_rows=0` with `fit_log_max_known_date < 2026-01-01`;
   `placebo_summary.json` shows `n_done=1000` per book; observed excesses
   for W3-0115/0169+ match the ledger placebo basis.
3. Merge study outputs into the laptop stores only through the normal
   reviewed path (new predictions are new evidence, not a store swap;
   placebo batches are descriptive statistics for the named trials, not
   new ledger trials). The default input set is now the rebuilt W1
   snapshot (`truth_2026-12-10`); set
   `FORECASTER_INPUT_TAG=truth_2026-12-08` to reproduce the 12-08 run
   (outputs then land under `forecaster_gpu_truth_2026-12-08/`).

## Code map (T-309)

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
- T-312: all three notebooks (`forecaster_gpu.ipynb`,
  `ar_2010_2020_text.ipynb`, `ar_2010_2020_ocr.ipynb`) resolve the shared
  Drive `colab` folder via `resolve_colab_dir` (env overrides
  `REALITY_COLAB_DIR` / `REALITY_COLAB_DRIVE_ROOT`, then MyDrive, then the
  shortcut-target path — see "Drive folder" above), and forecaster stage 0
  drops all-NaN W7 placeholder columns before the merge (`drop_w7_placeholders`,
  see the Stage 0 bullet). The forecaster pin stays `911be8e3`; no repo
  forecaster code changed.
- Tests: `reality_engine/tests/test_growth_forecaster_gpu.py`,
  `reality_engine/tests/test_placebo_batch.py` (tiny synthetic, CPU only),
  `reality_engine/tests/test_colab_notebooks.py` (T-312: execs the marked
  resolver/stage-0 blocks from the notebook JSON against temp folders and
  tiny parquets; offline, no Colab imports).

## Colab is driven from the PC (Shivam, 10 Dec 2026, about 13:00 IST)

**Switched off on the PC too (Shivam, 10 Dec 22:55 IST): use the Drive job queue; re-enable colab-mcp only as a last resort with his OK.** History: the laptop's lid stays closed, so Colab jobs were driven from the PC (Perfect_Machine): `colab-mcp` was registered there for T3 agents (`C:/Users/warri/AppData/Roaming/Python/Python314/Scripts/uvx.exe`, same pinned commit), and switched off on the laptop. The Colab tab opens in the PC's default browser, which must be signed in to the Neo Google account. Notebooks write their results to the shared Drive folder; the laptop pulls them from Drive and builds its stores. Nothing is stored on the PC's SSD.

Every MCP connection opens the same Colab "scratchpad" notebook, so all drivers share one notebook and one runtime: run one Colab job at a time, and change the runtime type only between jobs. On 10 Dec a runtime switch for one job stopped another job running in the same scratchpad.

**One tab only (Shivam, 10 Dec 18:20 IST).** Every `open_colab_browser_connection` call opens a NEW browser tab with its own proxy port, so a driver must not call it when Shivam already has the scratchpad open (authuser=6): reuse the live connection through the run/add/update cell tools. The editing tools (`add_code_cell`, `run_code_cell`, ...) appear only after `open_colab_browser_connection` succeeds in the driver's own MCP process, and a tab opened by an earlier connection cannot be re-attached (its proxy port no longer listens). So per job: Shivam closes old Colab tabs, the driver calls it exactly once, uses the tab it opens for the whole job, and stops on `false` without retrying. **One folder only (Shivam, 10 Dec 23:00 IST):** every Colab input, output and job file lives under the shared `InfoDiffusion_archive` folder (Drive id `17bo9HqA30jsgPkdFkNNU6_X_FAEFmDeB`), the only folder shared between the Neo account (Colab sees it at `/content/drive/.shortcut-targets-by-id/17bo9HqA30jsgPkdFkNNU6_X_FAEFmDeB/`) and the account rclone uses (`gdrive:` writes, `gdrive_ro:` reads, both as `InfoDiffusion_archive/...`). Never write to Neo's own MyDrive (its `InfoDiffusion_archive/colab` there is an empty decoy). `colab_jobs` prints job logs with undecodable characters replaced (Colab progress bars are UTF-8; a Windows console is cp1252), 10 Dec. **Measured queue lag (10 Dec 2026, job `lagprobe-1`, L4):** laptop submit -> job running on Colab 37 s; submit -> result visible on the laptop 65 s (runner polls every 20 s; Drive sync is seconds). Jobs with `--pip` look slower only because the runner writes `running` after the pip install (vLLM ~5-8 min). Poll every 1-2 min; send STOP about 1 min before you need it. **After a disconnect (10 Dec):** open `colab/colab_restart.ipynb` (Drive copy `InfoDiffusion_archive/colab/colab_restart.ipynb`) in the Neo account, reconnect, Runtime > Run all: it mounts Drive, fetches `colab_runner.py` from GitHub main and restarts the runner on `colab/q`. Agents cannot do this themselves: Google blocks sign-in inside T3's built-in browser ("not secure"), and colab-mcp is off. A laptop watcher alerts Shivam when `jobs/runner.json` goes stale. **Git Bash:** set `MSYS_NO_PATHCONV=1` before `colab_jobs submit --arg=/content/...`, or Git Bash rewrites `/content/...` into `C:/Program Files/Git/content/...` (seen 10 Dec). **Queue folder:** use `--base InfoDiffusion_archive/colab/q` (rclone's `gdrive:` remote sees only folders it created, so the laptop pre-creates `q/jobs/{inbox,control,scripts,status,logs,running}`; the runner runs with `--colab-dir <shared colab>/q`). **Sharing one runtime (Shivam 10 Dec ~19:00 IST: no A100 soon, use the T4 High-RAM beyond OCR).** Long jobs run as background processes (`nohup python script.py > <Drive>/outputs/<job>/run_log.txt 2>&1 &`) so the kernel stays free and several jobs share the runtime: at most one GPU-heavy job plus CPU/RAM jobs. The driver unassigns only when `ps aux` shows no job left. Ember remains the main AR reader; a Colab reader only supplements it (ruling d7829d94). Drive mounting cannot be done through colab-mcp (the permission popup needs a click): Shivam mounts Drive once from the Files sidebar.

### Opening Colab in the Neo account (10 Dec 2026)

`colab-mcp` opens the scratchpad with no account in the URL, so the browser used its first Google account instead of Neo. `reality_engine/scripts/colab_mcp_launcher.py` adds `?authuser=<COLAB_AUTHUSER>` (Neo is account 6 in the PC's browser) and then starts the server unchanged. The PC's T3 config runs the same few lines inline, so it needs no file on the PC: `uv.exe run --no-project --python 3.14 --with git+https://github.com/googlecolab/colab-mcp@b9ab3899e0f1fa493390b1fd6d54aa2e464ecdf1 python -c "<the launcher's main() body>"`, with env `COLAB_AUTHUSER=6`. Keep the inline code and `colab_mcp_launcher.py` identical; change both together. `--python 3.14` is required: colab-mcp needs Python 3.13 or newer, and without it uv picked the PC's Python 3.12. After any change to an MCP server, restart T3 Code on that machine, because OpenCode loads MCP servers only when it starts. Test: `reality_engine/tests/test_colab_mcp_launcher.py`.


`growth_forecaster.py --live-eval` (added at merge, 11 Dec): the CLI's outcome-join guard normally refuses any fit whose known outcomes reach 2026; `--live-eval` allows 2026 for Shivam-approved Live-window evaluation only (never tuning) and still refuses 2010-2015 and 2027.

## Colab CLI (12 Dec 2026): direct GPU machines without the notebook runner
Google's official `google-colab-cli` (`pip install google-colab-cli`, command `colab`) starts Colab machines from the laptop. Tested 12 Dec: `colab run [--gpu T4] x.py` (one-shot), `colab new -s NAME --gpu L4|T4`, `colab exec -s NAME -f x.py --timeout 0`, `colab ls/stop/usage`. The account allows 2 machines at once (a third returns "precondition failed"); A100 gave 503 or hung, H100 is not entitled, G4 hung. Sign-in is a one-time OAuth code paste. Drive on a machine needs `colab drivemount -s NAME` plus one browser consent click per machine; the shared folder then lives at the usual `.shortcut-targets-by-id/...` path.
How a long job runs: start the worker detached inside the machine (`subprocess.Popen(..., start_new_session=True)`, log in `/content/ocr.log`), since a streamed `exec` loses its connection. A local monitor runs a trivial `exec` every 5 minutes (kernel activity) and reads the log. The OCR worker needs about 60-80 minutes at start to read every existing shard and manifest over the Drive mount before the first document.
12 Dec use: the OCR job `t322-ar-ocr-p2` had died on 11 Dec at 14:02 IST (runner heartbeat stale, 7,470 of 26,543 documents, the idle L4 it left burned 2.7 units/hr). The same worker script now runs as 2 slices (`--workers 2 --prefix C`; slice 0 on an L4 at about 140 pages/min, slice 1 on a T4 at about 77) so shard names never collide with the earlier `L`/`w` shards. Do not start the notebook runner's old 0-of-1 job beside them. Compute units expire about 13 Dec, so the monitor stops machines below 20 units.

Result (13 Dec 04:20 IST): the read finished and both machines were stopped (at most 13 of 26,543 documents may be unread; not fully counted). Sideways pages (mostly tables) had read badly with the default docTR settings; 2,816 were re-read with `straighten_pages=True` into `outputs/ar_ocr_repair` (script outside the repo: `D:/RealityEngine/rebuild_2026-12/ocr_bakeoff/repair/`). Before loading this text, `ar_colab_loader` must prefer those `ocr_doctr_straight` rows over the originals and drop duplicate doc+page rows (not yet done). Rupee-sign misreads (`₹` read as `7`) remain.
