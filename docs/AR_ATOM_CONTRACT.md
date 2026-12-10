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

## Page selection v2

Keyword buckets: financial (top 8), cash-flow (3), notes (4), auditor (2),
operating/MD&A (8), plus neighbours of each bucket's top 2, capped at
52,000 chars/doc (was 36,000, financial+operating only). On the 12-report
pseudo-page simulation this lifts gold page delivery 37.8% → 48.6%
(56k cap / top-10 buckets reach 55.0% but do not fit the unit budget; see
units below). Trial must report overflow (`model_error` from context length);
fallback is cap 36,000 with fin/op top 6 (v1-equivalent delivery) — a config
change that changes the fingerprint via `max_chunk_chars`.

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
sentinels, SSD lint).
