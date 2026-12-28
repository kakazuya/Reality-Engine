# Asking annual reports (model tools)

`reality_engine/scripts/ar_ask.py` gives a model six tools over annual reports: five over the facts
the reader extracted (`ar_facts.db`) and `report_text` over the verbatim text layer of the PDF
itself (fetched from Drive into memory via `reality_engine/scripts/ar_text.py`). The model chooses
the words; the tools return stored facts or verbatim passages with page numbers. They never guess,
compute a change or label a fact.

```
python -B -m reality_engine.scripts.ar_ask TOOL '{"json": ...}'     # or - for stdin, or @file
```

| Variable | Store | Default |
|---|---|---|
| `AR_FACTS_DB` | facts | `ar_facts.db` in the data folder |
| `REALITY_AR_SIDE` | which report counts (`docs/RAW_DATA_FAMILIES.md`) | `ar_side.OUT` |
| `AR_IDENTITY_DB` | company names (the call finder's sidecar) | `D:/RealityEngine/controller/command/identity/companies.sqlite`; a missing file is refused with exit 2 |
| `AR_UNITS_DB` | settled units (`ar_units`, below); a missing file only leaves them out | `D:/RealityEngine/controller/command/ar_side/ar_units_v1.db` |
| `AR_LOCATIONS_DB` | Drive paths | `D:/RealityEngine/drive_index/doc_locations.db` |
| `AR_TEXT_CACHE` | compressed PDF text cache (`.zlib`, 500 MB LRU) | `D:/RealityEngine/controller/command/ar_text_cache` |

All are opened read only.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `find_company` | `text`, `offset`, `limit` | candidates with every ISIN; `confirmation_required` |
| `list_reports` | `company` | per year the one counting report: filed, pages, facts, read, pages without text, pages skipped as repeats, failed page ranges; `report_note` when it replaced a report filed 9+ months earlier (may be another year's report); `years_without_report` with the reason |
| `search_report` | `company`, `year` or `years`, `words` / `any_of`, `offset`, `limit` (pages, 8), `rows_per_page` (6) | matching rows grouped by page, best page first |
| `read_page` | `company`, `year`, `page` or `pages` (max 10), `offset` | every fact of the page in printed order, neighbour pages by name, Drive path of the PDF |
| `follow_item` | `company`, `words` (or `any_of`), `years`, `per_year` (4) | one block per year; `no_line` where no line holds the words |
| `report_text` | `company`, `year`, and either `words`/`any_of` (`offset`, `limit` 1-12) or `pages` (max 3) | verbatim passages (400-900 chars, or whole CARO clause with number and standalone/consolidated basis) or full page text; `pages_without_text`; filing date and Drive path |

`list_reports`, `search_report`, `read_page`, `follow_item` and `report_text` also accept the
`company_id` returned by `find_company` (for example `SEC_INE168A`). Decimals (`2.50`) and section
numbers (`45-IA`) in `words` match as single tokens without altering plain-word ranking.

All take `as_of` (YYYY-MM-DD): a report filed later does not exist, and its filing date is not told.
`year` 2025 or `FY25` = year ending 2025.

`find_company` returns at most 8 (`limit` 1-8). An exact ticker wins over names that hold the same
word (`Sundaram` is the ticker of Sundaram Multi Pap, not Sundaram Brake Linings), with
`confirmation_required: false`: check the full name, or ask by full name or ISIN.

Whole numbers outside their range, `true` and decimals are refused, never clamped: `offset` 0 up,
`limit` 1-30 (search), `rows_per_page` 1-40, `per_year` 1-20, `page` 1-100000. In `follow_item`,
`words` must all stand in the line and, when `any_of` is also given, at least one of those too;
`years: []` is refused.

## Reply fields

- A value row: `item`, `value` (as printed), `unit`, `period`, `basis`, `quote`, `value_check`.
  An empty field says `not given`.
- A yes/no row: `topic`, `quote` and `value_check` (and the negation hint); the quote decides (`topic_note`).
- `quote_has_negation`: the quote has a negating word. A hint to read, not a verdict.
- `words_with_no_hit`, `closest_item_names`, `company_name_words_ignored`, `pages_total`, `how`.
- `unit_note`: the unit is given as printed and never converted. Either it holds a sign a bad font
  makes of the rupee sign (`H crores`, `MT / H crores`, `Amount in K`, `H/share`, or `` ` `` `H` `J`
  `K` alone; any other lone letter only when the same report writes it before a scale word, rule
  `ar_units.true_glyph`), or the same figure (5 digits or more) stands on another page with another
  scale (`Hundred` against `thousand`) on a line sharing a label word (`turnover`, `sales` and
  `revenue` count as one). Check the page. A clash between two different figures is not detected.
- `unit_settled`: the scale the report itself or the filed result supports, beside the printed
  `unit`, with its state and evidence (`Rs crore (settled: ...)`). Absent when nothing supports one.
  `value` and `unit` are never changed or converted.
- `rows_matching`, `rows_shown`, `matching_by_report`, `matching_by_section` (`search_report`), and
  `lines_shown`, `matching_by_section` (`follow_item`): more rows matched than are shown.
- `also_printed`: the same report has another line with a different figure for the same period and
  unit, labelled like the answering line or with one word less (`Total employees` beside `Total
  permanent employees`). It hangs only on the line that answers: the labelled lead row of
  `search_report`, the first line of each `follow_item` year. Page, label and basis are given.
- `unread_pages` (`search_report`) and the same three counts on `read_page`: pages without text,
  pages skipped as repeats, page ranges that failed to read.
- Replies stay under about 6,000 tokens; `how` says how to get the rest.
- Refusals: `refused: true`, exit 2 (an unclear company name and a missing catalogue too). Missing
  facts or side store: `database error`, exit 1.

## Units (`ar_units`)

Some reports draw the rupee sign with a font the reader took as `H`, `K`, `J`, `` ` `` and others,
so `K` can look like thousand. `reality_engine/scripts/ar_units.py` reads `ar_facts.db` and
`results_xbrl.db` (both read only) and writes a side database, one row per
(`doc_id`, `page`, `unit`, `kind`, `figure`): `settled`, `state`, `evidence`, `n_facts`.

```
python -B -m reality_engine.scripts.ar_units count     # unit strings per report (resumable)
python -B -m reality_engine.scripts.ar_units settle    # evidence per unit (resumable; bump VERSION to redo)
python -B -m reality_engine.scripts.ar_units summary
```

| Evidence | Meaning |
|---|---|
| `unit_words` | the unit itself says the scale (`H crores`) |
| `page_header` | the same sign with a scale on the same page (`K in lakhs`), for a sign standing alone |
| `item_words` | a per-share amount is in rupees |
| `same_figure` | the same figure on another page with a plain unit; under 7 digits the lines must share a label word |
| `xbrl` | the filed annual figure of the same line, within 1%, either year |

`settled` = two kinds of evidence agree, `probable` = one, `unknown` = none or they disagree (the
tools then only warn). `per_share` is only a line that names a rate (earnings, book value, dividend per share) and no total or
capital; other rates (`per MT`, `10 each`) are not judged, and a page's scale is never put on a rate.
`page_header` alone never gives `unit_settled`: a page can hold a plain-rupee table beside one in million, so
`ar_ask` only adds the hint to `unit_note`. The name of a company in a label (`Kopran Research Laboratories
Limited`) does not count as a shared label word.
A line naming another currency (USD, JPY, Euro and so on) is never judged.
`kind` is `amount`, `per_share` or `clash` (one figure with two scales,
settled only when the filed result says which). Not used: totals that tie (they show consistency,
not scale) and the PDF's font name (PDFs are not held on the PC). `ar_ask` reads the database
if it exists.

## How to ask

Ranking is BM25 on the words over item, category and quote, with simple plurals only;
`follow_item` searches `basis` (standalone, consolidated) too. There are no
synonyms: `repayment` does not find `repayable`, `key managerial personnel` does not find `KMP`.
So try the report's own words and abbreviations (`any_of`), page on with `offset`, and read the page.
Short, specific words rank better than a whole question.

## Order of rows

BM25, with one change. A row whose own label holds an asked entry, is at least half made of asked
words, has a figure and is not a segment or related-party line is a labelled row. `search_report`
puts the one best labelled page first and leaves the rest in BM25 order; rows cut from a page are
the unlabelled ones; `follow_item` lists labelled lines first.

`reality_engine/query/ar_check.py` finds unknown-kind documents by `company_year` and `document`
indexes, without a full scan. Tests: `reality_engine/tests/test_ar_ask.py`,
`reality_engine/tests/test_ar_units.py`.

## `report_text` and text cache (`ar_text.py`)

Use `report_text` whenever the reader extracted nothing, skipped a page as a repeat of an earlier
report, or omitted a plain "no", reason, board reply, risk paragraph or security. `search_report`,
`read_page` and `follow_item` name `report_text` in `how` when nothing matched or pages were
skipped as repeats.

- **In-memory Drive fetch:** `ar_text.pages(doc_id)` streams the PDF via `rclone cat` (mapping
  `arch17/` through `raw_store.ARCH17_REMOTE` and `--drive-root-folder-id`, and `pdfs/` or
  `D_pdfs/` through `raw_store.ARCHIVE`), checks SHA-256 against `ar_docs.sha256`, and never writes
  the PDF to disk. Timeout is 120 s with `CREATE_NO_WINDOW`. Any fetch, timeout or hash failure is
  returned as a clear refusal (`refused: true`, `fetch_failed: true`, without `invalid_input`),
  never as "not found".
- **Reading order and cache:** PyMuPDF text blocks (`get_text("blocks")`, never `sort=True`) are
  split left-page then right-page on landscape two-page spreads (`width > height * 1.2`), sorted
  vertically (`y0`, `x0`), and split at full-width blocks (`>= 65%` width) so tables above columns
  never fall into later clauses and narrow headings stay above their tables. Bands of prose columns
  are ordered column-by-column using empty vertical gutters. Running header/footer lines repeated
  in the top or bottom 3 lines of 5 or more pages (plus edge page numbers) are stripped from
  passages while staying in the raw cached text for `pages=[...]`. Only the extracted text layer is
  saved, one zlib-compressed JSON file per report (`<doc_id>.zlib`, versioned with `CACHE_FORMAT = 3`,
  keyed and checked by `sha256`), under `AR_TEXT_CACHE`. Older cache versions are ignored and rebuilt.
  Total size is capped at 500 MB with least-recently-used eviction and stale `*.tmp` cleanup (>1 h).
- **Search, word forms, and CARO clauses:** line-end hyphenated words (`statu-\ntory`) are joined
  for matching only with exact character-offset mapping; returned text is always verbatim. Word
  forms match by a shared stem of 5+ letters with valid suffixes (e.g. `resign`/`resignation`,
  `mortgage`/`mortgaged`, `acquire`/`acquiring`/`acquisition`), with exact word matches ranked
  ahead of stem matches. Passages are built from whole blocks: a block break counts as a boundary
  only when the preceding block ends with `.!?:;` and the next does not start lowercase. When a
  multi-word query returns fewer than `limit` hits at the strict term threshold, the 2-term fallback
  runs too (so cross-clause queries like `"cash losses or auditor resignation"` still return the
  CARO page). Inside CARO annexures, clauses `(i)` through `(xxi)` (including `vii.` dot format)
  are labelled only when the marker heads that text or carries over unbroken from the previous
  page, and end at the next marker or new section heading (starting with a capital; a table line such as `balance sheet date` is none). Each hit returns the page's own heading
  verbatim as `page_heading` when present. `basis` (`standalone` or `consolidated`) comes only from
  line-start anchored heading lines (never words inside body sentences) or an annexure heading
  carried through pages with no other heading, else omitted. Clauses or lists containing
  `except the following`, `as follows`, or ending with `:` extend across lines/pages up to 3,600
  chars even when the marker starts inside the window; any cut before completion sets
  `continues: true` and `next_page` (named in `how`). Zero hits state `"not proof of absence"`
  and name `pages=[...]`.
- **Scanned pages:** `pages_without_text` lists 1-indexed pages with fewer than 20 non-whitespace
  characters alongside a note that silence is no proof.

## Limits

- The five extracted-fact tools see only extracted facts. No row does not mean the report lacks it;
  call `report_text` before saying so.
- `report_text` cannot search scanned/image-only pages (`pages_without_text`); open the PDF page
  image or OCR it before concluding an item is absent.
- Stored `period`, `basis` and `unit` in `ar_facts.db` are the reader's and can be wrong (seen:
  TeamLease FY25 director pay stored as FY24). Some pages with bad fonts give unreadable values.
- In the five extracted-fact tools, words of the company's own name are dropped, so for a name
  holding `capital` or `properties` that word does not rank either (the reply lists what was
  ignored).
- Speed: extracted-fact calls take under 0.3 s in one process (largest reports ~1.3 s).
  `report_text` takes ~12-17 s cold (Drive fetch + SHA-256 + PyMuPDF) and ~0.01 s warm from the
  zlib cache (~160-290 KB per report). A new process adds 1.2-1.5 s for imports, name index, and
  opening `ar_facts.db` while its 1.4 GB write-ahead log is not checkpointed.

Tests: `reality_engine/tests/test_ar_ask.py`, `reality_engine/tests/test_ar_report_text.py`,
`reality_engine/tests/test_ar_units.py`.

## Annual report settlement trial

Branch ar-settle. The synthetic contract in `reality_engine/tests/test_ar_settle.py` requires
a unique table column, explicit currency scale, an internal sum and an annual filing.
A row without enough evidence stays unproven. No serving or price test change.

`reality_engine/scripts/ar_settle.py` scans the five most recent sessions before 26 Dec 2026
(traded value only, all five required) in the 26 Dec truth snapshot. It selects the current
annual report via company_year and security_master ISINs for each issuer × FY24–26.
The 25 exact label families are an explicit selection from the brief, not a measured frequency
ranking. Every matching numeric row is counted, including comparatives and missing pages.
A complete revenue + other income, PAT + tax or equity + liabilities check in the stored
page/year/basis group is required to request PDF evidence. The printed sum must be checked again.

Run `python -m reality_engine.scripts.ar_settle DATA_FOLDER AR_SIDE NEW_SCAN`. Pipe
`python -m reality_engine.scripts.ar_settle_pages --requests NEW_SCAN --cache CACHE`
(with AR_FACTS_DB set) to `python ar_settle_pages.py` in a dedicated empty MSI folder
with PyMuPDF and rclone. `reality_engine/scripts/ar_settle_pages.py` streams PDFs to
memory, verifies SHA-256 and saves only requested word boxes in DOC.json.gz. Copy those
back into CACHE. Reuse only files for the same digest containing all requested pages.

For a completed sidecar repeat the command with a fresh target and `--cache CACHE`. Only
the `settlement` table is judged. Its key is the source ar_facts rowid at build time.
Use `reports` (doc, SHA, issuer, ISIN, filing date), then revalidate source rows before reuse.
Do not replace or feed these rows to price tests. The universe is current and not point in time.
`SELECT * FROM coverage ORDER BY line,year` returns both proven shares, over all matching
numeric rows by report year (including comparative columns) and all liquid issuers.

Only explicit current FY rows and standalone/consolidated columns are judged. A page must
have a single local scale and basis header, aligned year columns and at least one exact
check sum in the column. Annual XBRL must agree to within less than half a printed place,
same ISIN and basis, audited and filed by the report, April–March FourD or March-end OneI.
Disagreement among filings, mixed units, unmatched or repeated labels, column swaps,
no filing concept and bare glyphs stay unproven. Value or scale disagreements with the
corroborated cell carry the printed correction, actual header, row, sum inputs and filing
in `proof`. A missing or mislabelled fact never creates a replacement. The audit does not
infer corrections for year or line substitutions. No serving change.

`reality_engine/scripts/ar_settle.py` also rejects non-March month names, interim headings,
bare calendar years without a March or fiscal-year marker and two basis headings positioned
over the same year group. Regression cases are in `reality_engine/tests/test_ar_settle.py`.

### 26 December 2026 page-only trial results (first round)

**Hold for independent review.** Of 30,725 numeric claims across 1,975 reports, 107 were proven
in just nine companies, zero contradicted and 30,618 unproven. All 861 issuers met the
five-session floor on 18 and 21–24 December. 608 issuer-years lacked a counting report.
A refusal does not imply an incorrect stored value. The largest exclusions were 17,259
without the exact current FY label and 8,658 without the three stored lines for a sum.
Of 924 candidates, 764 lacked a unique balanced printed column, 46 lacked an unambiguous
eligible filing and seven disagreed with the filing. None of those seven was corrected.

The prewritten check covered 200 numeric claims from 17 financial tables, 13 line families.
54 proven, zero wrong, 146 refusals. No real correction to grade. The sample favours dense
tables. These are author checks only. No historical eligibility or price outcome was tested.
See D:/RealityEngine/experiments/ar_settle_20261226/README.md for replication and
coverage.csv for the issuer denominator. The matrix gives proven / numeric claims,
grouped by report FY. The same claim can occur in multiple reports or on multiple pages.

| Line | FY24 | FY25 | FY26 |
|---|---:|---:|---:|
| assets | 0/133 (0%) | 0/240 (0%) | 0/162 (0%) |
| audit fee | 0/471 (0%) | 0/666 (0%) | 0/495 (0%) |
| capex | 0/176 (0%) | 0/271 (0%) | 0/202 (0%) |
| cash | 0/339 (0%) | 0/597 (0%) | 0/405 (0%) |
| debt | 0/505 (0%) | 0/754 (0%) | 0/511 (0%) |
| depreciation | 0/225 (0%) | 4/614 (0.651%) | 6/312 (1.923%) |
| director pay | 0/316 (0%) | 0/369 (0%) | 0/279 (0%) |
| ebitda | 0/594 (0%) | 0/1071 (0%) | 0/802 (0%) |
| employees | 0/106 (0%) | 2/258 (0.775%) | 2/130 (1.538%) |
| equity | 0/313 (0%) | 0/483 (0%) | 0/417 (0%) |
| expenses | 0/73 (0%) | 1/154 (0.649%) | 2/85 (2.353%) |
| finance | 0/223 (0%) | 4/560 (0.714%) | 4/282 (1.418%) |
| income | 0/285 (0%) | 8/787 (1.017%) | 7/422 (1.659%) |
| inventory | 0/52 (0%) | 0/120 (0%) | 0/81 (0%) |
| liabilities | 0/84 (0%) | 0/183 (0%) | 0/98 (0%) |
| materials | 0/29 (0%) | 0/88 (0%) | 0/48 (0%) |
| operating cash | 0/957 (0%) | 0/1058 (0%) | 0/1197 (0%) |
| other expenses | 0/61 (0%) | 1/183 (0.546%) | 0/65 (0%) |
| other income | 0/170 (0%) | 8/443 (1.806%) | 8/239 (3.347%) |
| pat | 0/698 (0%) | 8/1578 (0.507%) | 8/1118 (0.716%) |
| pbt | 0/449 (0%) | 6/1067 (0.562%) | 5/714 (0.7%) |
| purchases | 0/25 (0%) | 0/78 (0%) | 2/37 (5.405%) |
| receivables | 0/405 (0%) | 0/769 (0%) | 0/549 (0%) |
| revenue | 0/434 (0%) | 8/1065 (0.751%) | 8/774 (1.034%) |
| tax | 0/147 (0%) | 3/335 (0.896%) | 2/240 (0.833%) |

### Second check against audited filings

`reality_engine/tests/test_ar_filed.py` fixes the separate filing check's contract.
A previous year's column needs its own annual result. A check must involve the requested
line, use every input with sign, and exclude dates without a clear duration for flows.

Run `python -m reality_engine.scripts.ar_filed DATA_FOLDER FIRST_SIDECAR NEW_SIDECAR`
after the page run. `reality_engine/scripts/ar_filed.py` reads the first sidecar, annual facts,
and filed results read-only. It preserves prior decisions and source row IDs. It adds
`prior_reason`, `claim_year`, `route`, and the `reasons` view. The coverage view in
`reality_engine/scripts/ar_settle.py` is shared by both runs. It groups by the report's
year. For a comparative, the claim year can differ. Never add up repeated observations.

* `page_and_filing` retains the original proof of a reported cell, including its local header.
* `filing_only` proves the company's signed monetary figure in the explicitly stated basis
  and fiscal year independently of page layout. It does **not** prove that the cited page
  contains that cell. Cite the XBRL file and its concept for this route. No new corrections.
* Missing or invalid pages, a prior disagreement between the page and filing, uncertain
  dates and absent bases cannot be rescued. Explicit FY spans must be consecutive, in
  FY24–26 and no later than the report. March closing dates apply only to balances.
* Use the latest audited result on the identical ISIN and basis filed by the report.
  Reject conflicting revisions and duplicate concept values. Check the actual context
  dates even for FourD. Some FY24 rows marked FourD started in January. They cannot
  prove an April–March amount. Require INR and strict agreement within half the printed
  place, at least three digits of precision and consistency of raw and numeric values.
* The target must be in a complete exact same-file equation. Examples include operating
  plus investing plus financing flows before FX, assets against equity plus liabilities,
  net profit plus tax, total expenses with all seven components, and matching finance
  or depreciation adjustments across statements. A missing component is never zero.
  The proof records the named total and every input. No equation is assumed for total
  debt, EBITDA, capex, director pay or auditor fees. Keep the output separate from live
  stores, price inputs and as-of backtests pending independent review.

A filing-only proof requires a plain scale or one prefixed by Rs, INR or ₹ (optional
"in"). A single-letter glyph or a longer currency phrase needs local page evidence.
The original audit recognised fewer units than the first implementation. The tests in
`reality_engine/tests/test_ar_filed.py` cover that difference for `ar_filed.py`.

### Combined coverage on 26 December 2026

Hold for independent review. The original 107 page proofs remain intact. Another 4,880
claims have separate filing evidence, giving 4,987/30,725 (16.23%) in 596 of 861 issuers.
Of these, 1,194 are comparative observations. There are 4,215 distinct issuer, claim FY,
basis and line combinations. Do not count multiple appearances as independent facts.
No corrections were made. The two largest first-pass classes yielded 2,938/8,658
without a stored check sum and 1,707/17,259 without the original exact current FY format.
A further 235/764 lacked a unique balanced PDF column. The remaining 25,738 are unproven.

The 200-row author check on 29 different reports first flagged five proven rows. The
printed unit “Rupees in million” was outside the grader vocabulary. The filing route now
requires canonical units. On the same unchanged check, 49 proven, zero wrong, 151
unproven. This is a retest. The original sample gave 91 proven, zero wrong. Five other
reports gave 5 proven of 88, zero wrong, on a supplementary check. No independent
review, no real correction accuracy estimate. Samples favour structured financial tables.
The filing check confirms the economic amount and does not certify PDF transcription.

Proven / numeric claims by report year, both routes. See
D:/RealityEngine/experiments/ar_settle_20261226/r2/final/ for coverage.csv, claims.csv
(by claim FY), routes.csv, transitions.csv and classes.csv. All 4,880 new equations
were checked against their source cells across 1,711 filings.

| Line | FY24 | FY25 | FY26 |
|---|---:|---:|---:|
| assets | 10/133 (7.519%) | 54/240 (22.5%) | 39/162 (24.074%) |
| audit fee | 0/471 (0%) | 0/666 (0%) | 0/495 (0%) |
| capex | 0/176 (0%) | 0/271 (0%) | 0/202 (0%) |
| cash | 57/339 (16.814%) | 185/597 (30.988%) | 171/405 (42.222%) |
| debt | 0/505 (0%) | 0/754 (0%) | 0/511 (0%) |
| depreciation | 0/225 (0%) | 118/614 (19.218%) | 119/312 (38.141%) |
| director pay | 0/316 (0%) | 0/369 (0%) | 0/279 (0%) |
| ebitda | 0/594 (0%) | 0/1071 (0%) | 0/802 (0%) |
| employees | 0/106 (0%) | 36/258 (13.953%) | 39/130 (30%) |
| equity | 71/313 (22.684%) | 163/483 (33.747%) | 199/417 (47.722%) |
| expenses | 0/73 (0%) | 25/154 (16.234%) | 15/85 (17.647%) |
| finance | 0/223 (0%) | 113/560 (20.179%) | 117/282 (41.489%) |
| income | 0/285 (0%) | 105/787 (13.342%) | 112/422 (26.54%) |
| inventory | 3/52 (5.769%) | 29/120 (24.167%) | 12/81 (14.815%) |
| liabilities | 7/84 (8.333%) | 49/183 (26.776%) | 29/98 (29.592%) |
| materials | 0/29 (0%) | 21/88 (23.864%) | 23/48 (47.917%) |
| operating cash | 0/957 (0%) | 259/1058 (24.48%) | 537/1197 (44.862%) |
| other expenses | 0/61 (0%) | 19/183 (10.383%) | 12/65 (18.462%) |
| other income | 0/170 (0%) | 84/443 (18.962%) | 86/239 (35.983%) |
| pat | 0/698 (0%) | 193/1578 (12.231%) | 271/1118 (24.24%) |
| pbt | 0/449 (0%) | 189/1067 (17.713%) | 248/714 (34.734%) |
| purchases | 0/25 (0%) | 23/78 (29.487%) | 15/37 (40.541%) |
| receivables | 54/405 (13.333%) | 257/769 (33.42%) | 216/549 (39.344%) |
| revenue | 0/434 (0%) | 174/1065 (16.338%) | 244/774 (31.525%) |
| tax | 0/147 (0%) | 82/335 (24.478%) | 103/240 (42.917%) |

| Remaining refusal | Rows |
|---|---:|
| outside FY24-26 or unclear period | 6,800 |
| no eligible dated filing cell | 6,412 |
| no direct filed equation | 5,063 |
| unit needs page evidence | 3,046 |
| amount differs from filing | 2,177 |
| missing basis | 1,599 |
| no exact equation including line | 261 |
| low precision | 222 |
| ambiguous amount or scale | 129 |
| conflicting filed values | 13 |
| missing or invalid page | 9 |
| printed evidence conflicts with filing | 7 |
