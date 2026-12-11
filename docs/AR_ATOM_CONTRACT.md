# AR atom contract v2 (T-313, 2026-12-10)

Every printed fact in a 2010-2020 annual report is stored as an **atom**: one
row per printed value, carrying what the value is, where it was printed, when
it became public, who read it (model/gateway/harness/prompt/time), and
script-stamped market context. The model reads; scripts stamp, convert and
compare. Unsure = no row. Code: `reality_engine/ingestion/ar_extract_vllm.py`
(prompt `ar_extract_v4.2026-12-11`, round 4); notebook core is a verbatim copy.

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
table/text on closed lists; basis standalone/consolidated for statements —
since round 3 a statement row may carry `not_stated` only when the cited
page itself nowhere states a basis (script scan of that page; prose about
the company in mdna/directors/notes may always carry `not_stated`);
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

Ember (free, OpenCode) is the main reader (Shivam ruling 10 Dec, round 3);
the Colab Qwen is only a later second reader on the same selected pages,
never a gate. The split option stays for those later second reads.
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
  first `colab_docs` go to Colab, the rest to Ember. Shivam ruling
  10 Dec (round 3): Ember is the main reader and Colab only a later
  second reader, never a gate — the W1 assignment is generated with
  `--colab-docs 0`, so **all 36,365 docs go to Ember** (P0 strategy
  universe 790 first, then P1, then P2)
  (`checks/t313_atom_r3/assignment_ember_all.csv`); `--colab-docs N`
  remains the second-reader split option. Written as CSV
  (`doc_id, scripcode, year, file_key, isin, symbol, priority,
  assigned_to, order_index`) via `--make-assignment`.
- **Runner** (`run_ember_extraction`): reads the selected pages of
  Ember-assigned docs through two lanes in rotation order **Go →
  Muse Code** (`LANES`; OpenCode Zen `opencode/...` is never used, not
  even as a fallback — Shivam ruling 10 Dec 2026, main 9a7c5508; the r2
  Zen lane was removed in r3), rotating to the next lane only on a free-limit
  error (`FreeLimitError` / free-limit text detection); exhausting every
  lane on free limits is a retryable `model_error`, never terminal.
  `--workers N` threads, `--per-lane-ceiling` (default 3) caps concurrent
  calls per lane. Resumable: terminal outcomes already in the shards-dir
  manifests are skipped; shard writing is incremental per chunk, and
  rotations/timings append to `ember_run_log.jsonl` in the shards dir.
- **Transports** are injectable `(lane, messages, doc) -> reply`:
  `OpencodeCliTransport` (one `opencode run -m <provider/model#max` per
  doc, prompt file attached with `-f`, no tools, stdout is the reply —
  the deck/AR-queue pattern), `MuseCliTransport` (T-313 r4: the verified
  headless form `muse exec --json --model muse-ember-1.1
  --reasoning-effort max --prompt-file <f>` with the lean preset
  `--preset empty --no-session-log --disable-reminders --disable-write
  --disable-shell`; the reply is the terminal JSONL event's text; the
  old `muse run -m` form exited rc 2 and is gone), `ReplyFileTransport`
  (pre-written reply file per doc; the agent-in-loop trial mode), and
  fakes in tests. Per-lane timeouts (Go 300 s default, Muse Code
  1200 s): a free-limit reply ("Rate limit exceeded") or a call timeout
  rotates to the next lane at once, and after 2 consecutive such
  failures a lane is benched for the rest of the run (`--lane-bench-after`).
- **Shards + provenance**: identical shard format to Colab
  (`--shards-dir` takes Ember shards directly; `--second-reader-dir`
  merges them as the second reader). Row provenance is Ember's own:
  `reader=ar-extract-ember`, `read_model` subdomain
  (`opencode-go/muse-ember-1.1-free`,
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

## Runner reader kinds (T-326, 11 Dec 2026)

`run_ember_extraction` now takes `reader_kind` (any object exposing the
extractor names above plus `READER`, `pdf_to_doc(doc, pdf_path)` and
`MANIFEST_EXTRA`; `None` is the AR module, byte-for-byte the previous
behaviour), `lanes` (`--lanes`; unknown/Zen names refused via
`resolve_lanes`), `stop_file` (`--stop-file`; no new doc starts once it
exists, in-flight docs finish and flush) and `slots` (a semaphore-like
object acquired around each doc so an outside watcher can bound live
concurrency). The earnings-call reader
(`reality_engine/ingestion/call_extract_ember.py`) runs on these hooks;
its contract is `docs/CALL_EMBER_CONTRACT.md`. The shards-dir guard also
refuses paths listed in `D:/RealityEngine/stores.json`
(`REALITY_STORES_JSON` overrides the registry path).

## Statement-page recall fix (T-313 r3, 10 Dec 2026)

Round-2 diagnosis (re-measured in r3): all 15 recall pages were selected
and reached the reader; the model emitted nothing from 9 statement
pages. Gate drops were secondary. Two binding causes: (1) the stored
text layer dislocates statement tables (labels and values in separate
blocks; a few PDFs overprint every word ~5×), so pairing label↔value
was "unsure" and unsure means no row; (2) prompt rule 3 (omit statement
rows whose page does not state standalone/consolidated) silenced every
basis-free statement page — most statement pages print no basis heading.

Fixes, in order tried (same 12 pages, then the same seed-23 docs):

- **(a) Layout text** (`reality_engine/ingestion/ar_layout_text.py`):
  rebuild page text from PDF word coordinates (rows by y, x-sorted,
  overprinted copies dropped within a 10pt band). Wired into the runner
  as `--layout-pdf-dir` (`<file_key>.pdf` per doc; rebuilt pages were
  stamped `text_layer_layout` as `text_source` in r3/r4 — since r5 the
  stamp is `pdf_layout`, and a missing PDF keeps the stored text marked
  `stored_text`, never silently; see the r5 section below). Alone it
  changed recall little (26/114) — text was necessary but not binding.
  PDFs: all 36,365 worklist rows carry a BSE `pdf_url`; locally held
  today are only the 2,789 seed `pdf_bytes` (plus the separate decks
  corpus), so bulk needs a fetch/cache step (`fetch_pdf` in the same
  module) before `--layout-pdf-dir` covers all.
- **(c) Prompt v3 + basis gate** (`ar_extract_v3.2026-12-10`): statement
  completeness (one row per line item × period column, subtotals
  included), unit copied from the header line even when garbled, and
  basis taken from the page or the surrounding pages. The gate accepts
  statement `not_stated` only when the cited page itself states no
  basis (script scan); a reader that dodges a printed page basis still
  drops. Row cap 120 → 250 (completeness emits whole statements).
- **(b) Page images** (measured, not yet a bulk lane): where the PDF
  text layer itself lacks the labels (PAISALO 2013 balance sheet: 107
  words on the page), Ember reads the rendered page image (`opencode
  run -f png`, the deck-reader pattern; `render_page_png` in
  `ar_layout_text`) at 38/38 full-list recall with no invented values
  in the probe. The snippet-verbatim gate still needs OCR gate text
  for image-read pages before this becomes a bulk lane; see the r3
  report's open risks.

Deciding re-trial (T-313 r4, 11 Dec 2026): **PASS on the Muse Code
lane.** The Go lane was still down (trivial-prompt probes timed out
at 100 s and 240 s; the orchestrator's probe saw "Rate limit
exceeded"), so the re-trial ran Muse Code only through the fixed
`muse exec` transport: 20/20 docs ok, 3,601 rows, 0 lane errors
(workers 4: 71 docs/h; workers 8: 84 docs/h). Page recall at prompt
v3 was 80/114 strict (70.2%) but 106/114 anywhere (93.0%): the
directors' highlights table is printed twice (directors' report
and audited statement) and the reader cited the statement printing.
One targeted sentence became prompt rule 9 (emit EACH printing on
its own page; `ar_extract_v4.2026-12-11`); re-measuring only the
affected pages (KAMATH p11/p32, REGAL p36/p37) gave combined page
recall **108/114 strict (94.7%)**, 112/114 (98.2%) under
numeric-core matching — both ≥ the 90% gate (brief-sanctioned
affected-page protocol; the other 42 facts stand from the v3 run).
60-atom hand grade at v3: **R47/P13/W0/J0 (W 0% ≤ 2.5%)** — the 13
P rows are printed "-" nils (7), EPS unit stamps (2), stock/flow
kind stamps (3) and one missing unit (1). Evidence:
`checks/t313_atom_r4/`; full numbers and the bulk command in
`checks/T313_selector_ember.md` Round 4. Bulk still needs the PDF
fetch/cache step (`--layout-pdf-dir` coverage) before it starts.

## Streaming PDF fetch, dash-nil, stored-text redo (T-313 r5, 11 Dec 2026)

Sources (measured 11 Dec): the worklist carries a BSE `pdf_url` for
all 36,365 docs (`downloadable=1`); the text store holds `pdf_sha256`
for all 33,758 docs it covers — the other 2,607 worklist docs have no
stored pages and no known sha. `corporate_documents` local paths point
at another host's disk (0 of its annual-report overlaps exist on this
host; its mirror is on Drive, `gdrive:InfoDiffusion_archive/pdfs/
<SYMBOL>/`), and on this disk only the 20 r3 trial PDFs exist. The
bulk source is therefore per-doc BSE fetch, sha-verified where known.

`StreamingPdfCache` in `ar_extract_ember.py` (CLI `--pdf-cache-dir`,
bulk default `D:/RealityEngine/pdf_cache_ar`): one prefetch thread
keeps the next K docs' PDFs resident (K = `--pdf-prefetch-ahead`,
default 2x workers; `--pdf-cache-max-gb` default 3 GB retained cap,
committed PDFs never exceed it — oldest unpinned evicted first);
each PDF is deleted in the runner's shard `flush` once its doc's
shard is written. Fetch is polite: 0.5 s minimum between fetch
starts, 3 retries with exponential backoff on transient errors, a
generic browser user-agent with a same-origin Referer (BSE returns
403 to non-browser agents — measured; no personal details). Resumable
is unchanged: terminal docs are skipped on rerun, except under
`--redo-stored-text` below.

No silent fallback: a doc whose PDF cannot be fetched (or whose
rebuild yields no text — scanned/image PDFs) is read from stored text
with `text_source='stored_text'` on its rows (layout pages carry
`'pdf_layout'`; the r3/r4 `text_layer_layout` stamp is superseded),
listed in `needs_layout_redo.jsonl` in the shards dir, and counted in
the run stats (`fallback_fraction`, `text_source_docs`). Docs with no
stored pages (worklist-only) are rebuilt from every PDF page when
their PDF arrives; with no text layer at all they stay
`no_candidate_pages` + redo-listed — those need the OCR/image lane
(r3 open risk, still unbuilt).

Dash-nil (check-2 decision): an atom whose printed value is `-`,
`--`, `–`, `—` or `Nil` is kept with `value` NULL (never 0, never
dropped for being a dash) and `value_kind='nil_dash'`; graders treat
`nil_dash` rows as P-not-W. Check-2 censused 251/3,815 such rows in
the v4 run.

Redo: `--redo-stored-text` (runner `redo_stored_text=True`) makes
docs whose existing shard rows are ALL `text_source='stored_text'`
redo-eligible in the same shards dir — a rerun re-reads them from
their PDFs instead of skipping them as terminal, and the loader's
dedupe prefers the `pdf_layout` re-read over the stored row for an
identical key. Docs with no rows cannot prove stored-text provenance
and are not redo-eligible by this rule.

Smoke (11 Dec, Muse Code lane only, workers 4, scratch shards under
`%TEMP%/t313_r5_smoke`, cache `D:/RealityEngine/pdf_cache_ar`): the
literal P0 first 10 (assignment order) fetched 9/10 (1 HTTP 404) at
1.71 s/fetch, peak cache 141,100,140 bytes — but 0/10 were readable:
all 9 fetched PDFs have no text layer at all (scanned/image PDFs;
verified 0 extracted words on sampled pages), so outcomes were
`no_candidate_pages` x10, all marked `stored_text` + redo-listed,
0 model calls. The first 10 P0 docs WITH stored pages ran end to
end: fetch 10/10 (sha256 verified 10/10, 0 mismatch) at 2.52
s/fetch (25.2 s total, overlapped with reading), peak cache
291,184,823 bytes at K=8, every PDF deleted after its shard (cache
empty at rest), `pdf_layout` 10/10, fallback fraction 0.0; outcomes
`ok` x9 + `parse_error` x1 (retryable), 1,586 rows from 1,263,506
prompt chars in 708.0 s = 50.9 docs/h at workers 4 (check-2 measured
124.7/h at workers 8 on its 20-doc set; fetch is not the bottleneck).
Scanned PDFs like the literal first 10 need the OCR/image lane before
they can be read at all — the streaming fetch itself worked.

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
- Image-read statement pages (labels absent from the PDF text layer) are
  probe-measured only in r3; bulk needs the OCR gate-text design before
  those pages can pass the snippet gate.
- Snapshot gaps above (`sector_ours`, index PIT, some px history) are data
  gaps in current sources, stamped honestly empty.

Tests: `reality_engine/tests/test_ar_extract_vllm.py` (gates incl. the
round-3 page-level `not_stated` basis rule, NEW:, value_inr, restated,
context no-lookahead, two-reader matcher + confidence, recall verdict,
widened buckets, notebook sentinels, SSD lint),
`reality_engine/tests/test_ar_extract_ember.py` (wide/v2 named selectors
+ prose bucket, Ember provenance vs unchanged Colab defaults, assignment
determinism, seed-23 trial picker, lane rotation on free limits/timeouts
with lane benching, per-lane ceiling, resume, shard load through the real
loader, CLI transport parsing incl. the r4 `muse exec --json` command
form and JSONL reply parsing against a fake executable, text-db docs +
prompt prep) and
`reality_engine/tests/test_ar_layout_text.py` (row grouping, overprint
dedup, layout wiring into the runner) and
`reality_engine/tests/test_ar_pdf_stream.py` (r5: cache cap/eviction,
sha mismatch, fetch retries/rate limit, prefetch window, delete-after-
shard, stored-text fallback marking + redo list, dash-nil rows,
stored-text redo in the same shards dir). 60 tests pass (11 Dec 2026).
