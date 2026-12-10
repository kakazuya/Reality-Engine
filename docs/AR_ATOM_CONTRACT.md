# AR atom contract v2 (T-313, 2026-12-10)

Every printed fact in a 2010-2020 annual report is stored as an **atom**: one
row per printed value, carrying what the value is, where it was printed, when
it became public, who read it (model/gateway/harness/prompt/time), and
script-stamped market context. The model reads; scripts stamp, convert and
compare. Unsure = no row. Code: `reality_engine/ingestion/ar_extract_vllm.py`
(prompt `ar_extract_v2.2026-12-10`); notebook core is a verbatim copy.

Why v2: the 12-report random label test (seed 313, gold checklist in
`D:/RealityEngine/rebuild_2026-12/checks/T313_atom_contract.md`) measured the
v1 design at **19/111 gold facts reachable (17.1%)**: only 41/111 were on
v1's closed 18-measure list and only 42/111 sat on pages v1 selection
delivered. Cash-flow, balance-sheet detail, per-share, bank/insurer,
governance and related-party facts were mostly unreachable by construction.

## Read-time row (model output, gate-checked)

Existing v1 fields all kept (identity `doc_id/scripcode/year/file_key/isin/
symbol/page`, value `measure/printed_label/value/value_text/unit/scale/
period/period_kind/basis/basis_source/entity_scope/segment/is_total/
value_kind/record_type`, evidence `snippet`, provenance
`reader/read_model/read_gateway/read_harness/prompt_fp/prompt_version/
model_name/model_version/extracted_at/read_at`, PIT `known_at`, `status`).

New fields per row:

| Field | Rule |
|---|---|
| `measure` | Closed v2 list (86 codes: P&L 12, balance sheet 13, cash flow 6, per-share 7, banking 13, insurance 5, operating 16, segment 3, governance/audit 5, related-party/contingent 6) **or** `NEW:<words>` for a printed off-list fact (words from the printed label; kept, labelled, never for an on-list fact). Unknown code drops the row. |
| `statement` | `pnl\|balance_sheet\|cash_flow\|notes\|segment\|mdna\|directors_report\|auditor_report\|other` (closed; off-list drops). |
| `period_end_date` | ISO `YYYY-MM-DD` from the printed column header when it states a date; else `""` **and** `period_end_date_reason` (e.g. `not_stated_on_page`). Bad format drops. |
| `fiscal_year_end` | `MM-DD` as implied by the printed year-end header (e.g. `03-31`), else `""`. Bad format drops. |
| `table_or_text` | `table` or `text` (closed; off-list drops). |
| `value_inr` | **Script-computed** `value × printed scale` (lakh 1e5, crore 1e7, million 1e6, billion 1e9, thousand 1e3) when unit/scale is INR-based; `NULL` for %, counts, physical units, non-INR. Never model output. |
| `restated` | **Loader-stamped**: `1` when this previous-period figure differs >0.5% from the same company/measure/basis/segment/period-end figure printed as current-period in the earlier report; `0` when it matches; `""` when no earlier report exists. Model never emits it. |

Gates (unchanged in spirit, widened in list): snippet verbatim on the cited
page; value inside snippet; measure on list or valid `NEW:`; statement and
table/text on closed lists; basis standalone/consolidated for statements
(prose about the company in mdna/directors/notes may carry `not_stated`);
unit printed (TEXT measures — auditor name/opinion etc. — and `NEW:` facts
may carry `""`); value parses or is a printed text fact. Arithmetic
mismatches stay soft flags. `free_cash_flow_printed` and `ebitda` are taken
only when the page itself prints them — never computed.

## Page selection v2 + wide selector (T-313 r2, 10 Dec 2026)

Named configs in `SELECTOR_CONFIGS` (`ar_extract_vllm.py`), selectable by
name via `select_pages(..., selector="v2"|"wide")`; explicit keyword
arguments override the named config. The default is now **wide**:
financial (20), cash-flow (8), notes (12), auditor (6), operating (20),
plus a dedicated **prose bucket (top 8)** for directors'/MD&A/highlights/
dividend pages (`PROSE_PATTERNS`: section headings + narrative signals —
"your directors", "during the year under review", dividend — deliberately
no generic profit/EPS phrases, which statement pages saturate), neighbours
of each bucket's top 2, capped at 120,000 chars/doc. **v2** stays selectable
by name: fin8/cf3/notes4/audit2/op8, no prose bucket, cap 52,000.

Measured on the 12 gold reports (seed pseudo-pages; valid denominator 110
after excluding the one invalid gold row found in check 1). Evidence:
`checks/t313_atom/delivery_r2.json`.

| config | pseudo-page delivery (fact's page selected) | occurrence delivery (value text in selected pages) | avg selected chars/doc |
|---|---:|---:|---:|
| v2 | 54/110 = 49.1% | 82/110 = 74.5% | 49,590 |
| wide, no prose bucket | 86/110 = 78.2% | 99/110 = 90.0% | 103,907 |
| wide + prose top8 (default) | **91/110 = 82.7%** | **103/110 = 93.6%** | 107,049 |

Occurrence delivery is the operationally real measure: a fact whose first
occurrence sits on an unselected page is still readable when the same
printed value appears in a selected directors'-report highlights table
(check 1 found 12 dry-run rescues exactly this way). The wide widening
doubles prompt size versus v2 (~109k prompt chars/doc with head), which
the Colab unit budget alone cannot cover — hence the Ember bulk path
below (T-313 r2). Trial must report overflow (`model_error` from context
length). A selector switch changes the fingerprint, voiding any grade
marker for the old selector.

## Script-stamped `atom_context` (loader-built, never model-read)

One row per `(isin, doc_id)` in the extraction store. Built by
`build_atom_context_rows` with lookups from `fetch_atom_context_lookups`
(truth snapshot, read-only DuckDB; CLI `--atom-context --truth-snapshot`):

| Column group | Source |
|---|---|
| identity/PIT: `isin, symbol, doc_id, known_at, published_date/at` | the doc row (`known_at` = 15:30 IST rule) |
| sector: `sector_own` (decision-8 own label), `sector_bse_coarse`, `basic_industry_bse`, `sector_source` | `company_industry` in `truth_2026-12-11.duckdb`, PIT by `effective_from/to` else `known_at`, resolved by ISIN |
| price: `close_on_known_at, close_date_used, close_prev_trading_day/date, market_cap_inr_cr_at_known_at, price_source` | `px_daily` rows with `date <= known_at` only (market cap stays empty: `px_daily` has no shares column — fill only when a shares lookup is supplied) |
| liquidity: `adv60_shares, adv60_window_start/end` | mean daily `volume` over the last ≤60 trading rows ≤ known_at |
| index: `index_membership_at_known_at, index_source` | `index_membership_pit` **only** when the row is genuinely PIT for the doc date; current-only rows stamp `""` (honest gap) |
| filing timing: `fiscal_year_end_date, days_fye_to_publication, filing_late_flag` | FYE = max current-period `period_end_date` of the doc's atoms; late = published >180 days after FYE |
| audit: `context_asof_max_date` | newest source date actually used; test asserts ≤ `known_at` |
| future flag: `delisted_after_known_at, ..._source, ..._uses_future` | `security_master_clean` (status + `last_trade` > known_at); **separate columns marked `uses_future=1`** — exclude in backtests |

Verified 2026-12-10 on the 12-report sample against
`truth_2026-12-11.duckdb`: closes stamped for 11/12 (KOTAKBANK has no
`px_daily` history ≤ its known_at), BSE sector for 5/12, `sector_ours` empty
for all 12 in this snapshot, index membership empty (current-only table).
Empty means "not in that source", never invented.

## Two readers + confidence (Addendum 1, step 8)

Ember (free, OpenCode) and the Colab Qwen read the same selected pages for
the priority set (Ember newest priority first, as far as free limits allow).
Both raw reads stay in `extracted_rows` (loader dedupe now keys on reader).
`merge_two_readers` matches on `(doc_id, page, measure, basis, period_kind,
segment, entity_scope)` and writes:

- `atoms`: one derived row per key with `reader_count`, `readers_agree`
  (1/0/""), `agreement` (`agree|disagree|single` — agree = numeric values
  within 0.5% **and** same unit; text facts must match word-for-word),
  `value_a/value_b`, both value texts/units, and `confidence`.
- `review_queue`: every `disagree` (value/unit/text mismatch) with reason.

**Confidence formula** (deterministic, documented in code):
base `agree .90 / single .45 / disagree .20`, minus `.10` per distinct
arithmetic flag type (max −.20), plus `.05` when both readers are
numerically exact-equal; clamped `[.05, .97]`. A model's self-reported
confidence is stored (`self_confidence_a/b`) but never drives the score.

Loader: `--second-reader-dir DIR` with `--shards-dir` (Ember shards) writes
`atoms` + `review_queue` into the same new store.

## Ember bulk path (T-313 r2, 10 Dec 2026)

Code: `reality_engine/ingestion/ar_extract_ember.py`. Shivam 10 Dec: the
Colab unit budget no longer caps page delivery — Colab (Qwen) reads what
its units cover, free Muse Ember 1.1 reads the rest (free until 15 Dec).

- **Assignment** (`build_assignment`, deterministic): worklist order with
  P0 first (stable sort by priority over `build_worklist` order); the
  first `colab_docs` (default 790 = all of P0, the strategy universe) go
  to Colab, the rest to Ember. Written as CSV
  (`doc_id, scripcode, year, file_key, isin, symbol, priority,
  assigned_to, order_index`) via `--make-assignment`. Generated for W1:
  36,365 rows — 790 Colab, 35,575 Ember
  (`checks/t313_atom/assignment_w1.csv`).
- **Runner** (`run_ember_extraction`): reads the selected pages of
  Ember-assigned docs through three lanes in rotation order **Go → Zen →
  Muse Code** (`LANES`), rotating to the next lane only on a free-limit
  error (`FreeLimitError` / free-limit text detection); exhausting every
  lane on free limits is a retryable `model_error`, never terminal.
  `--workers N` threads, `--per-lane-ceiling` (default 3) caps concurrent
  calls per lane. Resumable: terminal outcomes already in the shards-dir
  manifests are skipped; shard writing is incremental per chunk, and
  rotations/timings append to `ember_run_log.jsonl` in the shards dir.
  Replies are salvage-parsed (`parse_model_json_salvage`, shared with
  the Colab paths): complete atoms around a JSON break survive with
  retryable outcome `partial` and per-chunk counts in the manifest —
  prompt bytes and the Ember fingerprint are unchanged.
- **Transports** are injectable `(lane, messages, doc) -> reply`:
  `OpencodeCliTransport` (one `opencode run -m <provider/model#max` per
  doc, prompt file attached with `-f`, no tools, stdout is the reply —
  the deck/AR-queue pattern), `ReplyFileTransport` (pre-written reply
  file per doc; the agent-in-loop trial mode and how a supervised
  Muse Code session supplies reads — the `muse` CLI has no verified
  headless syntax in this repo, so `MuseCliTransport` probes for it and
  otherwise reports retryably), and fakes in tests.
- **Shards + provenance**: identical shard format to Colab
  (`--shards-dir` takes Ember shards directly; `--second-reader-dir`
  merges them as the second reader). Row provenance is Ember's own:
  `reader=ar-extract-ember`, `read_model` subdomain
  (`opencode-go/muse-ember-1.1-free`, `opencode-zen/...`,
  `muse-code/muse-ember-1.1`), `read_gateway`, `read_harness`,
  `model_name`, the shared `prompt_fp`, and `read_at`/`extracted_at`
  read times, stamped through `validate_rows` provenance parameters
  (Colab defaults unchanged). Default reads real pages from
  `ar_2010_2020_text.db` (`docs_from_text_db`).
- **Trial before bulk** (rule: labels on random ARs first):
  `pick_trial_docs` (seed 23, 20 docs from the worklist with real pages,
  gold 12 excluded) + `prepare_prompts` (full chunk + numeric-line digest
  per doc). Trial result (10 Dec, live Go lane): 20/20 docs ok, 1,063
  rows, hand grade R55/P5/W0/J0 of 60 (W 0%); throughput 110 docs/h at
  workers 3 and 191 docs/h at workers 8 (ceiling = workers), 0 free-limit
  errors. **Statement-page recall is the open blocker**: on 5 docs × 3
  statement pages, page-level recall 26/114 (22.8%), doc-level (value
  found anywhere in the doc) 40/114 (35.1%) — the CLI Ember reader
  extracts cleanly from directors/MD&A highlights tables but largely
  skips XBRL-layout statement pages whose text layer dislocates labels
  from values. Bulk Ember must not scale until that is fixed (prompt or
  text-layer column ordering); the Colab RECALL ≥90% gate is unaffected.
  Full numbers: `D:/RealityEngine/rebuild_2026-12/checks/T313_selector_ember.md`.

## T4 second-reader profile (T-313, 10 Dec 2026)

Ember (free) is the main reader. The Colab **T4** profile
(`PROFILE = "t4"` in `colab/ar_extract_vllm.ipynb`, generated by
`colab/make_ar_extract_notebook.py` from `ar_extract_vllm.py`) is a
second reader only: it supplements Ember, never gates it, and carries
no `read_gate` entry. Runbook: `docs/COLAB.md` (T4 subsection).

- **Serving**: `Qwen/Qwen3-14B-AWQ` (fallback `Qwen/Qwen3-8B-AWQ` via
  `T4_MODEL_ID`/`AR_EXTRACT_T4_MODEL_ID`) with `dtype="half"` + fp16 KV
  on sm75; `gpu_memory_utilization` computed from free memory at start
  (`t4_memory_plan`, <= ~13.5 GB, OCR keeps ~1 GB, refuse when free
  memory cannot hold weights + min KV; under the KV margin fixes the 14B
  refuses at every T4 level, 8B serves at full free memory only); preflight aborts on any GPU
  other than T4/sm75 (`check_t4_gpu`). Model pick + memory math:
  `docs/COLAB.md`.
- **Same pages, chunked requests**: the wide selector's single prompt
  (~109k chars) cannot fit one T4 request beside a useful KV pool, so
  selected pages are split into <= 40,000-char requests
  (`chunk_selected_pages`) and replies merged before the gates run once
  per doc. Page delivery is identical to the Ember read, so
  `merge_two_readers` pairing (doc/page/measure/basis/period/segment)
  is unchanged. A chunk-caused context overflow cannot occur: head +
  40k chunk + 6,144 completion tokens stay under the 32,768 serving cap.
- **Provenance**: `reader=ar-extract-vllm-t4`, `read_gateway=colab-t4`,
  `read_model=colab-t4/<model>`, `read_harness` names the T4 background
  runner, `prompt_fp` at the T4 fingerprint
  (`fingerprint_for_profile("t4")` — model/dtype/chunking hashed; the
  A100 fingerprint is byte-identical to before). Same shard format;
  outputs `outputs/ar_extract_t4_trial/` / `outputs/ar_extract_t4/`
  load via `--second-reader-dir` beside the Ember main shards. Its
  grade marker is `GRADE_PASS_T4.json` at the T4 fingerprint (same
  R/P/W/J + RECALL bars, separate file; the A100 marker never counts).
- **Background control**: launched by `nohup` subprocess (cell returns),
  `heartbeat.json` progress + `run_log.txt` in the output folder, `STOP`
  file halts between 40-doc chunks, re-launch resumes (terminal docs
  skipped). Order is P0 first (`order_documents`). Estimate (labelled):
  ~220 docs/h, P0 (~790) ~3.6 h / ~18 units at 5 units/h — trial
  measurement replaces both.

## L4 queue-job second reader (T-313, 10 Dec 2026)

Ember (free) is the main reader. The Colab **L4** profiles (qwen14b =
profile `l4`, bonsai = profile `bonsai` in `ar_extract_vllm.py`, run as
the Drive-queue job `reality_engine/colab/jobs/ar_extract_l4.py` behind
`--model qwen14b|bonsai`, default qwen14b unchanged) are second readers
only, like T4 but submitted pinned by SHA through `colab_jobs.py`
instead of driven from a notebook cell. Runbook: `docs/COLAB.md`
(L4 subsection).

- **Serving**: NVIDIA L4 (sm89, ~23 GB) only — preflight refuses
  anything else. `Qwen/Qwen3-14B-AWQ` (fallback `Qwen/Qwen3-8B-AWQ` via
  `AR_EXTRACT_L4_MODEL_ID`), `dtype="half"`, `kv_cache_dtype="float16"`,
  `max_num_seqs=4`. `l4_memory_plan` keeps ~7 GiB free for the OCR
  process on the same card (`budget = min(free − 0.5 GiB, total − 7 GiB)`),
  caps `max_model_len` (ceiling 32,768) to the funded KV pool and shrinks
  the per-request chunk to fit with the completion budget reserved;
  below the minimum viable pool it refuses to start. Funded KV is 0.9x
  the raw pool rounded down to 256 tokens after a 2.0 GiB
  activation+graph reserve (KV margin fixes, 10 Dec 2026: two L4
  engine-start failures — 24,393 tokens needed 3.73 GiB KV / 3.52 GiB
  available, then 18,944 needed 2.89 GiB / 2.49 GiB available, vLLM
  keeping 1.6 GiB for transient activations + CUDA graphs after
  warmup, graphs on). Fix 3 (same day) sizes the 14B entry from
  measured kernel weights 9.44 GiB + 0.69 GiB residual runtime derived
  from the second failure log, reserve separate — the old ~11.7 GB
  total-footprint estimate double-counted overhead beside the
  reserve; at those inputs the plan now funds 14,592 (≥ 14,000 and
  ≤ 16,320), chunk 27,528, head+chunk+completion fitting exactly.
  `--max-model-len N` caps the funded
  length, never raises it.) The plan arithmetic
  is the shared `_memory_plan` core the T4 plan also uses (T4 numbers
  unchanged; A100 fingerprint byte-identical).
- **Bonsai serving** (`--model bonsai`): Ternary Bonsai 2.5 27B Q2_0
  GGUF (`prism-ml/Ternary-Bonsai-27B-gguf:Q2_0`, ~5.9 GB; only Q2_0 runs
  on stock llama.cpp — smaller quants need PrismML's fork and are not
  used) via stock llama-server pinned `b11556`, OpenAI-compatible
  endpoint, temperature 0, thinking off. `bonsai_memory_plan` spends
  the same funded budget (7 GiB OCR reserve kept) on slots × per-slot
  context (desired slot 18,432 = head + 40,000-char chunk + 6,144
  completion; est. weights 6.9 GB, KV 262,144 B/token fp16); below the
  minimum viable slot it refuses. The job ensures llama-server from
  the GitHub release API listing (one ubuntu CUDA zip; guessed names
  404 at b11556) else a server-only cmake build at bounded `-j4`
  (`--build-jobs`), full log to `build_log.txt` beside the
  heartbeat, first 20 error lines + free RAM/VRAM reported on
  failure (bonsai build fix 2); UI provisioning pinned fully off
  (`LLAMA_BUILD_UI` + `LLAMA_USE_PREBUILT_UI` OFF, stale build-dir
  UI dist cleared — empty embedded UI, HTTP API only; bonsai build
  fix 3). Vendor benchmarks unverified — the
  same-5-docs smoke decides (see Provenance).
- **Same pages, chunked requests**: selected pages are split into
  plan-sized requests (`chunk_selected_pages` via
  `extract_documents(max_request_chars=)`) and replies merged before the
  gates run once per doc, so page delivery and two-reader pairing are
  identical to the Ember read. Order is priority (P0 first) by default;
  `--reverse` reads from the back for a slice disjoint from a
  front-reading Ember, `--doc-ids FILE` restricts to listed docs.
  Scoped runs open only the shards holding the requested docs via the
  `outputs/_doc_shard_index.parquet` index (built once from `doc_id`
  columns, reused until a shard's mtime/size changes;
  `docs_from_shards(doc_ids={...})` filter pushdown); requested docs
  with no shard are logged and carried in the heartbeat as
  `missing_doc_ids` (startup fix, T-313 follow-up).
- **Provenance**: `reader=ar-extract-vllm-l4`, `read_gateway=colab-l4`,
  `read_model=colab-l4/<model>`, prompt fingerprint
  `fingerprint_for_profile("l4")` (separate from A100/T4; no `read_gate`
  entry; qwen14b fingerprint unchanged by the bonsai addition).
  Background-safe entry (`__main__` guard; vLLM spawn-safe, llama.cpp
  server killed on exit/STOP/SIGTERM). Outputs are per-model:
  `outputs/ar_extract_l4_trial/<model>/` /
  `outputs/ar_extract_l4/<model>/` with `heartbeat.json`, `run_log.txt`,
  loader-format shards/manifests every 40 docs, `STOP` honoured between
  chunks, resume skipping terminal docs, so the two smoke runs never
  mix. Shards load as the second reader via `--second-reader-dir`.
  Bulk requires `GRADE_PASS_L4.json` at that model's fingerprint in its
  bulk folder (same R/P/W/J + RECALL bars as the grade gate below).
  Bonsai provenance: `reader=ar-extract-bonsai-l4`,
  `read_gateway=llama.cpp`,
  `read_model=llama.cpp/prism-ml/Ternary-Bonsai-27B-gguf:Q2_0`,
  `read_harness` carries the llama.cpp tag, `model_version` = GGUF
  sha256, own fingerprint `7163263933c3` (first landing). Claude main
  runs both models on the same 5 smoke docs
  (`reality_engine/colab/jobs/ar_l4_smoke_docs.txt`); W1 grades both
  and only the winner goes to the 40-doc trial.

## Grade gate v2: precision **and** recall

Bulk runs need the Drive marker at the current fingerprint with **both**:
R/P/W/J ≥70% R and ≤5% W+J (60-row non-author grade), **and** RECALL ≥90%
(found/total gold facts on selected pages, listed by a non-author grader on
sampled pages). `check_grade_marker` refuses markers without a recall check.
A model switch (Qwen4 ↔ Qwen3 fallback), prompt bump or chunk change voids
the marker (fingerprint covers model, prompt, measures, chunk, context).

Reader config: `MODEL_ID` preferred `Qwen/Qwen4-35B-A3B-FP8`, fallback
`Qwen/Qwen3-32B-AWQ`, env override `AR_EXTRACT_MODEL_ID`. Probe first:
`colab/qwen4_probe.ipynb` (not run in T-313; handed to the Colab driver).

## Units and priority (measured on the 12, planning rates)

v2 selection averages 56,168 prompt chars/doc (head + chunk) → at the
COLAB.md planning rates about **3.9 units per 790 priority-0 docs** and
**~177 units for all 36,365** — over the ~120 remaining (expiring 13 Dec).
Priority proposal (do not cut fields silently): priority 0 all; then
priority 1 (mapped) in worklist order until the unit meter nears the budget
(~24k docs at this rate); priority 2 (unmapped) only if units remain or the
36k-cap fallback is adopted after the trial overflow reading. The Qwen4
probe's measured tokens/s replaces these planning rates before bulk.

## Known limits

- Seed texts (T-303) have no page boundaries; the 12-report test used
  equal-char pseudo-pages. Real Colab page shards will differ (statement
  pages are denser) — delivery % is a stress-test estimate, not a promise.
- The Ember dry run was run by the gold author (same agent): recall on
  selected pages is optimistic. The Colab trial grade must be non-author.
- `restated` needs the earlier report's atoms; first run per company stamps `""`.
- Snapshot gaps above (`sector_ours`, index PIT, some px history) are data
  gaps in current sources, stamped honestly empty.

Tests: `reality_engine/tests/test_ar_extract_vllm.py` (20 tests: gates,
NEW:, value_inr, restated, context no-lookahead incl. callable PIT lookups,
two-reader matcher + confidence, recall verdict, widened buckets, notebook
sentinels, SSD lint) and `reality_engine/tests/test_ar_extract_ember.py`
(15 tests: wide/v2 named selectors + prose bucket, Ember provenance vs
unchanged Colab defaults, assignment determinism, seed-23 trial picker,
lane rotation on free limits, per-lane ceiling, resume, shard load through
the real loader, CLI transport parsing, text-db docs + prompt prep).
T4 profile: `reality_engine/tests/test_ar_extract_t4_profile.py` (16 tests:
profile config/fingerprints incl. env override, memory plan refuse/accept,
GPU precondition, chunking, chunked merge + colab-t4 provenance, heartbeat/
STOP, unit estimate, notebook regeneration byte-equality via
`colab/make_ar_extract_notebook.py`, core-slice pin, runner compile).
Generation drift found and fixed by the generator: the committed notebook's
core carried the old PAT-weighted prose patterns; it now matches the module
(narrative-only prose bucket).
L4 queue job + bonsai: `reality_engine/tests/test_ar_extract_l4_job.py`
(49 tests: l4/bonsai profile config + fingerprints incl. the qwen14b pin,
funded memory plans, bonsai slot/KV math + server argv, validated-row
provenance for both models, per-model output/marker paths, arg parsing
incl. `--model`, todo/resume/STOP, smoke doc-ids file, dry refusal,
shard-index build/reuse/invalidation, scoped-load filter, missing-doc
heartbeat, KV-margin measured cases, chunk-fit at funded/15,000,
max-model-len cap/flag, llama cmake/UI-detection + Drive-cache
version gate, bonsai build fix 2 (-j flag, build_log capture +
error extraction, API asset selection, failure memory report,
bonsai build fix 3 (both UI switches pinned OFF, stale-dist clean),
parse fix (atom salvage + partial outcome, structured-output binding
fallbacks, bonsai payload schema, per-chunk token logging)).
