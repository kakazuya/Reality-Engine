# deck_ask model-tools proof (T-258)

Four typed tools over the presentation store (`find_company`, `list_slides`, `search_slides`, `read_slides`);
the old cross-period shortcut is removed with everything only it used. These tools find and show slides; the
model reading the slide chooses the figure. Questions over several presentations belong to the second-order
tools.

## Second-review repairs (23 Dec 2026, deck-tools)

Store: `D:/RealityEngine/experiments/deck_tools_20261223/decks.db`, 350 presentations, 10,738 pages, read-only,
with the default identity DuckDB read-only. Code lines: `deck_ask.py` 1960 before -> 1849 after;
`deck_ask_store.py` 1728 -> 1779; together 3688 -> 3628.

- Point 1: the old shortcut, `_metric_rank`, `_cap_facts`, scope-selection helpers and row trimming are gone
  from code, `TOOLS`, CLI and docs; invoking that name on the CLI exits 2 listing the four tools.
- Point 2: facts show `metric` (as printed), `amount`, `unit`, `kind` (amount/percent/growth/per share/
  quantity/ratio/other), `scope` (company/named part/not stated), `period` with `period_source`, and trust
  fields with `printed_sure` (transcription only) and `printed_sure_reason`.
- Point 3: upstream `deck_labels.year_end_month` and `deck_store` store `fiscal_calendar` and label fiscal
  years/quarters with the company's year end (Dec FY 2025 -> 2025-12-31). On a stale store, `046e6118` p7
  shows Revenue from operations 8784 Mn as printed FY 2025 with `date_not_settled: true`, no `period_end`, and
  `period_note: "date not settled: ..."`; both `FY25` and `CY25` filters show it with that note. A row that
  prints "Year ended March 31, 2025" keeps period_end 2025-03-31 with no note.
- Point 4: counts before slicing (`presentations_total`/`presentations_shown`, `hits_total`/`hits_shown`,
  `facts_total`/`facts_shown`, `slides_total`/`slides_shown`, `candidates_total`/`candidates_shown`), with
  offsets `presentation_offset`, `offset`, `fact_from`, `slide_from` and `find_company` `offset`; the FTS
  500-row limit runs after the date cut-off in SQL and reports `fts_limit_reached`.
- Point 5: word lists empty after cleaning or only FTS operators (`" OR *`, `%`, `OR`) are refused with
  `ValueError` (CLI exit 2, `refused: true`); database failures propagate as errors, never empty results.
- Point 6: an unseen figure says "not found in the slide's text"; it never claims the slide has no text.

## Reviewer's 25 calls replayed with the four tools

Every call that spanned periods became `search_slides` + `read_slides` on the top hit; the other calls use the
named tool. Every reply showed the requested figure with its printed kind, scope and period, or an honest
note; 0 wrong without a warning.

| # | Call | Reply |
|---:|---|---|
| 1 | ACI EBITDA Q1FY25 | f722450f p5 EBITDA 848.6 Rs. in mn, amount, company, Q1 FY25 row, printed_sure false (small model), cautious |
| 2 | ACTIVE EBITDA Q2FY26 | 86173542 p5 EBITDA 7.39 ₹ Cr, amount, not stated, Q2 FY26 row; p7 also hit; period_not_held note (deck Q3FY26) |
| 3 | AEGISVOPAK EBITDA Q2FY26 | 18e20c36 p28 EBITDA 1,374.47 INR mn, amount, company, Q2 FY26 row, printed_sure false (small model), cautious |
| 4 | ALGOQUANT EBITDA Q2FY23 | 059b21a0 p8 EBITDA 398.26 ₹ in Lakhs, amount, company, Q2FY23 row, printed_sure true |
| 5 | ANDHRAPAP EBITDA Q1FY25 | 7c667565 p35 EBITDA 59 ₹ in Crores, amount, company, Q1FY25 row, printed_sure false (small model), cautious |
| 6 | HCC EBITDA Q1FY25 | 95c098c3 p6 only EBITDA margin 12.6%, kind percent, company, Q1 FY25 row; no EBITDA amount on the slide |
| 7 | KPRMILL sales FY20 | 2b7b0aa2 p19 Yarn & Fabric Sales 66,526 MT quantity scope yarn & fabric; Garment Sales 980 quantity not stated; amount lines 1416/1,413 Crore; no company total; period_not_held note |
| 8 | AGARIND revenue Q4FY24 | 42a2e9c6 p6 Revenue growth 17.88% kind growth; Revenue 778.20 Crs. kind amount scope company Q4 FY24 row |
| 9 | BEPL revenue Q4FY26 | c3774997 p7 Revenue growth -1.0% growth; Revenue 341.6 crores amount company Q4 FY26 row |
| 10 | DHRUV EBITDA Q1FY26 | c62cf2fd p5 EBITDA growth 26.9% growth; EBITDA 358 lakh amount not stated Q1 FY26 row |
| 11 | ADANIPOWER revenue Q1FY27 | 57ce536c p11 Revenue 19,322 Cr amount company Q1 FY27 row; growth +33% growth |
| 12 | PPLPHARMA revenue Q1FY24 | 10194565 p8 Revenue 1,749 INR Crore amount company Q1FY24 row; CDMO/CHG/ICH named parts; growth 18% growth |
| 13 | AVADHSUGAR revenue Q4FY26 | 1ddf4914 p11 Revenue 671 Rs Cr amount company Q4FY26 row |
| 14 | SANOFI lunar ore tonnage Q1CY24 | no hits, weak true, unread slides coverage before no facts; honest refusal |
| 15 | list_slides SANOFI Q3 CY25 | no presentation for Q3CY25; held Q1CY24 87f02aae shown; year_end Dec note |
| 16 | read 04e6a704 p9 | ADXATE strength 500 mg, other, scope ADXATE, 2022-03-31 table heading, printed_sure false: figure not found in the slide's text |
| 17 | find_company Aventis Pharma 2026-12-22 | SANOFI India INE058A01010, former name |
| 18 | read 86173542 p7 Q2FY26 standalone | not found for standalone; nearest Net Sales 82.77 another_basis, company, Q2 FY26, presentation Q3FY26 |
| 19 | read 01b3faa7 p11 FY24 | refused slide 11 named before no facts (9 printed figures missing); no_period_slide 11 |
| 20 | read 1040d18a p14 FY24 | Production volume 03 MMTPA quantity company FY24 row; guidance bullet says volumes up from 02 to 03 by FY24 |
| 21 | read 87f02aae p2 | cover found, Q1CY24, year_end Dec, period_note; no facts on cover |
| 22 | read 046e6118 p7 | Revenue from operations 8784 Mn amount company, period FY 2025 as printed, date_not_settled true, no period_end, date not settled note |
| 23 | read 87f02aae p1 as_of 2000-01-01 | excluded: presentation is known after as_of |
| 24 | SINTERCOM revenue FY16 | 2e3e3b00 p7 Segment Wise Revenue – Engine 379.18 Mn amount scope Engine; no company revenue; period_not_held note |
| 25 | find_company Apollo | five candidates: APOLLO FINVEST, APOLLO TYRES, APOLLO SINDOORI, APL APOLLO, GUJ APOLLO; no silent choice |

## Tests and speed

Parallel parts, cache disabled: `test_deck_ask.py` 15 passed in 28.0 s; `test_deck_ask_fix5.py` 9 passed in
10.2 s; `test_deck_ask_fix6.py` 6 passed (one per repair point, each fails on 2add2ba1) in 28.0 s. Related
store/label suites: 46 + 135 + 95 passed. In-process max on the 350-presentation store: find_company 397 ms,
list_slides 19 ms, search_slides 172 ms, search_slides global 580 ms, read_slides 4 ms. Every reply stays
within the 23,500-character bound; cuts carry counts and an offset continuation.

The earlier 30-question exercise was run on the removed five-tool build; its results are not valid for this
four-tool build and are replaced by the 25-call replay above.
