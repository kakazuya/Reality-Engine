# Store v2 schema contract (T-131)

Owner: Wolf (Opus). Status: DRAFT, 9 Nov 2026 02:30 IST, waiting for Owner's OK. DDL: `reality_engine/v2/schema_v2.sql`
(applied by `reality_engine.v2.schema.create`, test `reality_engine/tests/test_v2_schema.py`). Plan and lanes:
`D:/RealityEngine/reports/2026-11-09_v2_design_plan.html`.

Every v2 lane (T-132 table store, T-133 label dictionary, T-134 period engine, T-135 calc catalog, T-137 guidance,
T-138 notes, T-140 events, T-141 disclosure map) writes to these tables and nothing else. A change to the contract is
one commit by its owner, with this file and the DDL together.

## 1. Why v2

Today's store extracts the KPIs we have words for, and the answering model reads tables and does sums itself. Of the
pilot10 re-asks (8 and 9 Nov: 136 then 72 questions), the faults that remain fall into five shapes, each a table
below: a printed figure the store has no row for (Stage 2 share, retail CASA, contribution margin, strong-hybrid
share); a label read wrong (Infosys growth and utilisation labels swapped twice); a period the model had to derive
(SBI Life Q3/Q4 APE from 9M and FY, TTM against FY); a computation done by hand (Eternal cash conversion ten times
too large, Wilder RSI, gap fill, fair P/B); and a chain the store cannot hold (policy since a date, rating rationale,
guidance a year ago, parent guarantees). A correct "not disclosed, searched X" counts as right, so non-disclosure is
stored too.

## 2. Layout (T-145)

- **Per-company file** `<root>/company/<ISIN>.db` (SQLite, WAL): every table in `schema_v2.sql`. No question reads
  more than one company's file, so the hot path is a primary-key lookup (1-5 ms) and full-text search stays small.
- **Catalog** `<root>/catalog.db`: company, ISIN history, symbol at time, sector family, file path. Routes a symbol,
  BSE code, ISIN or name to its file.
- **Market and screens**: DuckDB over Parquet split by year (prices, delivery, valuation by day, index, holdings by
  quarter) plus a column export of `fact` for "which companies" screens (0.3-0.8 s).
- **Parsed-once cache** (T-147): each document's parsed tables, sections and statements kept beside the store,
  keyed by `doc.sha256` and `doc.parse_version`, so a schema change re-maps without fetching PDFs from Drive.

## 3. Tables, what each answers, and the failed questions behind it

Each table names at least five real failed or partly-answered questions (qid from
`D:/RealityEngine/reports/2026-11-08_t124_reask_136_partials_answers.csv` and `2026-11-09_t124_reask2_72_answers.csv`).

| Table | Holds | Failed questions it fixes |
|---|---|---|
| `entity`, `entity_alias` (T-149) | the company, its segments, subsidiaries, brands, geographies, JVs; listed ISIN and stake | BAJFINANCE-011 (BHFL share of PAT), HINDALCO-048 (Novelis ratings), HINDALCO-095 (Novelis US mix), ETERNAL-100 (Blinkit margins), ETERNAL-091 (Blinkit customers), HDFCBANK-119 (listed subsidiaries' value), INFY-051 (subsidiary ratings) |
| `period` (T-134) | exact start/end of every value; Q, H1, 9M, FY, TTM, month, point | SBILIFE-081 (Q3/Q4 APE from 9M and FY), SBILIFE-010 (Q3 FY26 left out), KEC-081 (TTM against FY), MARUTI-023 (six months against YoY), BAJFINANCE-118 (year-ago ROE picked from the wrong quarter), ETERNAL-106 (quarterly share-based cost) |
| `doc`, `doc_page` | documents keyed by content hash, page text with section names | HDFCBANK-094 (branches on results p21), HDFCBANK-097 (NPA on p2), KEC-121 (FX table on the AR page), INFY-051 (guarantee on AR p267), HINDUNILVR-045 (ESG agencies) |
| `table_cell` (T-132) | every printed table cell, label and header verbatim, value in base units | BAJFINANCE-098 (Stage 2 share), HDFCBANK-108 (retail CASA), ETERNAL-100 (contribution margin), KEC-011 (business-line mix from the deck), INFY-100 (geography growth table), MARUTI-100 (strong-hybrid share), SBILIFE-119 (group protection) |
| `label_map` (T-133) | printed label to metric per sector family, Opus-approved, with a review queue | INFY-100 and INFY-106 and INFY-108 (reported vs constant-currency, including vs excluding trainees swapped), HDFCBANK-108 (retail CASA), MARUTI-100, SBILIFE-119, ETERNAL-091 |
| `metric_def` (T-133) | what each metric is: `flow`, `stock`, `ratio`, `per_share`, `count` or `price`, with its unit kind, so the period engine sums only flows | SBILIFE-081 (Q3/Q4 APE), BAJFINANCE-005 (TTM PAT), KEC-081 (TTM against FY), ETERNAL-020 (cash conversion), INFY-118 (cumulative payout against target) |
| `fact`, `fact_evidence` (T-146, T-150) | one figure per entity, metric, period, basis, definition; several sources agree or are flagged; base units | MARUTI-127 (other income ten times too large), ETERNAL-020 (operating cash flow scale), HINDUNILVR-053 (standalone RPT against consolidated net worth), MARUTI-083 (net debt without investments), BAJFINANCE-006 (other opex path misread) |
| `derivation` (T-134, T-135) | derived quarters, TTM, YoY, shares, stored with formula and input fact ids | SBILIFE-081, BAJFINANCE-005 (TTM PAT growth), KEC-081, HINDUNILVR-031 (incremental ROCE), ETERNAL-020 (cash conversion), INFY-118 (cumulative payout vs target) |
| `statement` | verbatim quotes with speaker, role, the analyst question, topics, entity | ETERNAL-015 (guidance across four calls), SBILIFE-091 (VNB walk drivers), HDFCBANK-016, KEC-109, INFY-109, SUNPHARMA-103 |
| `guidance` (T-137) | each forward target, the call it was said on, the target it revises, the outcome fact | ETERNAL-015, SBILIFE-099 (year-ago guidance not found), BAJFINANCE-103, HINDUNILVR-015, KEC-109, INFY-109 |
| `event`, `event_entity` (T-140) | dated results, calls, orders, policies, tariffs, rating actions, deals; day 0 precomputed | MARUTI-085 and MARUTI-086 (chain started before the window), HINDALCO-086, ETERNAL-066 (day 0 after a post-close filing), ETERNAL-067 (largest announcements), BAJFINANCE-112 (Allianz completion), KEC-096 (government capex) |
| `note_item` (T-138) | AR notes as typed rows: guarantees, contingent liabilities, related parties, FX sensitivity and exposure, ratings, borrowings by currency, share-based payments | INFY-051, KEC-121, HINDUNILVR-053, HINDALCO-025, HINDALCO-048, MARUTI-051, ETERNAL-106 |
| `disclosure` (T-141) | per entity, metric and period kind: disclosed, not disclosed, not held, stopped; what was searched | SBILIFE-124 (new business strain), SUNPHARMA-108 (NLEM share), SUNPHARMA-129 (US-only specialty), ETERNAL-107 (gig-law cost per order), KEC-052 (covenants), HINDUNILVR-095 (rural share), MARUTI-101 (domestic EV volume), SUNPHARMA-100 (chronic share) |
| `outside_doc` (T-139) | rating rationales, monthly industry data, budget and PIB lines, regulator circulars | BAJFINANCE-046 and MARUTI-051 (rating rationale and triggers), KEC-096 (transmission and railway capex), HINDALCO-048 (Novelis agencies), HINDUNILVR-095 (monsoon, rural) |
| `question_template` (T-151) | question patterns compiled to the facts, calcs and events they need; a script reports which the store can fill before any answering | every class above; first use: the 1,305 pilot10 questions and the pilot20 set (202 questions, 9 Nov) |

Market tables (Parquet, unchanged in content from today's `price_delivery`, `valuation_daily`, `index_price`,
`shp_*`, `bulk_block_deal`, `insider_trade`) answer ETERNAL-133 (gap held by close), KEC-070 (gap fill), KEC-064
(volume against the prior 20 sessions), HDFCBANK-068 and SBILIFE-066 (Wilder RSI), HINDUNILVR-080 (trailing PE with
a one-off), SUNPHARMA-039 (FPI/MF path by quarter). The calculations over them are calc-catalog entries (T-135), not
stored rows.

## 4. Rules the tables enforce

1. **Point in time.** `known_at` on every fact, statement, guidance, note and event; a restatement is a new fact row
   and the old row gets `superseded_at`. `as_of` reads `known_at <= as_of AND (superseded_at IS NULL OR
   superseded_at > as_of)`. Index `(entity_id, metric, period_id, known_at)`.
2. **Base units at write.** `fact.value` is rupees, units, tonnes, percent points; `table_cell` keeps `value_text`,
   `unit_text` and `scale` so the page can be shown. The read side never converts (T-150).
3. **One fact, many sources.** The same figure in deck, results and press release is one `fact` with several
   `fact_evidence` rows; a source printing a different number is kept with `agrees=0` and fails the row check.
4. **Derived rows hold formula and input ids only** (`derivation`), so a restatement of an input re-derives; the
   model never subtracts or sums.
5. **Labels map once, by family.** A `table_cell` becomes a `fact` only through an approved `label_map` row; an
   unmapped frequent label lands in the queue for Opus. Model output may propose a mapping, never a value.
6. **Verbatim first.** Management, officials and regulators are stored as said (`statement`, `note_item.quote`,
   `outside_doc.text`); the model judges at query time.
7. **Not disclosed is a fact.** `disclosure` rows are written by a script that searched named document types and
   periods; the answer cites the search.
8. **Checks.** `fact.check_status` is set by the independent row checks (T-142): parts sum to totals, printed QoQ
   and YoY columns agree with derived rows, XBRL reconciles. A fact that passes is verified without a second source.

## 5. Keys and vocabularies

- `metric`: snake_case ids from `label_map`; financial lines reuse today's `line_item` names (`revenue_from_operations`,
  `pat`, `ebitda`, `finance_cost`...) so pilot3 tools keep working during the move.
- `metric_def.kind`: `flow` (P&L lines, volumes, capex, cash flow) is the only additive kind; `stock` (balance sheet,
  AUM, order book, counts at a date), `ratio`, `per_share`, `count` and `price` are never summed across periods.
  `unit_kind` names the unit without a scale (`inr`, `usd`, `pct`, `count`, `tonnes`, `days`, `x`, `inr_per_share`).
- `dimension`: `key=value` pairs joined by `;` in a fixed order (`geography`, `segment`, `product`, `measure`,
  `currency`), empty for the whole company.
- `basis`: standalone, consolidated, segment, na. `definition`: reported, adjusted, company_stated, plus metric
  variants (incl_trainees, excl_trainees, constant_currency).
- `period_id`: `start/end` (or `/end` for a point). Fiscal labels are derived from dates.

## 6. Order of work after the OK

1. T-132 prototype (Wolf) on three pilot20 decks and one results PDF: `table_cell` rows, bbox, base units.
   (Shipped as `reality_engine/v2/table_cells.py` and `build_cells.py`, section 10.)
2. T-134 period engine and T-135 calc catalog in parallel (two code workers was the cap then; 4 since 10 Nov).
3. T-133 label families for the pilot20 sectors, Opus approval per family (shipped 9 Nov: section 11).
4. Pilot20 v2 build, same questions as the baseline (`D:/RealityEngine/p20/answers/questions_{P,Q}.json`), grade,
   delta report. Then a fresh unseen set (T-144).

## 7. Owner's decisions (9 Nov 2026, 16:50)

- **Contract approved (T-131 OK).** Work order as in section 6; T-134 period engine started first (DeepSeek worker), T-132 table store next.
- **Semantic search runs alongside the table store, not after it.** Page vectors (Nemotron 8B text, `<store>/embed/`) are part of v2: built per `doc.sha256` page at ingest, served by `pilot3_semantic` today and the v2 read tools later. Measured on pilot20 re-asks (A+B, 78 questions): 33 of 54 partly/wrong answers became right, 22 of 24 right answers stayed right; with semantic 28/44, without 5/10 (no clean control).
- **`outside_doc`: free sources only, lean on disk.** Rating rationales from agency sites, industry monthly data (SIAM, cement, DGCA), regulator circulars; keep the text and key figures, not bulk PDFs or full archives; nothing paid without his OK.

## 8. T-132 prototype findings (9 Nov 02:20, Wolf)

Prototype `tasks/v2/T-132_proto_cells.py` (word boxes only, no model, ~0.05 s a page): rows from word y-centres,
numeric tokens merged when the text layer splits them, a table block = a run of rows with two or more numbers,
column anchors = clusters of the numbers' right edges, header = words in the six rows above assigned to the nearest
anchor, a printed row-number column dropped, label = words left of the first column, section rows carried as
`section > label`. On the October pilot20 decks and results:

| Document | Pages | Cells | No column | No header |
|---|---|---|---|---|
| Havells Q2 FY27 information update | 10 | 447 | 0 | 0 |
| Adani Ports Q2 FY27 deck | 58 | 1,234 | 73 | 87 |
| Coal India Q2 FY27 deck | 53 | 676 | 69 | 69 |
| HDFC AMC Q2 FY27 deck | 41 | 351 | 25 | 82 |
| Indian Hotels Q2 FY27 deck | 48 | 447 | 9 | 44 |
| Pidilite Q2 FY27 deck | 42 | 188 | 10 | 10 |
| Asian Paints Q2 FY27 deck | 31 | 25 | 5 | 7 |
| Asian Paints Q2 FY27 results (standalone + consolidated) | 19 | 842 | 40 | 43 |

What it shows for the T-132 brief:
1. Ruled and aligned tables (results statements, segment tables, information updates) come out right: Havells p5
   segment revenue 36 of 36 cells with the right label and period header; Asian Paints results p5 every P&L line with
   its label.
2. `pymupdf.find_tables` is not enough: the default finds no table in the Havells deck (no ruling lines) and the
   `text` strategy splits numbers ('2, | 028').
3. Headers need the full stack: the period row ('30.09.2026') is found, the span row above it ('Quarter ended',
   'Half year ended') sits more than six rows up or spans several columns; a header must be built from every row
   between the previous block and this one, with spanning text assigned to all columns under it.
4. Infographic slides (Asian Paints deck, Indian Hotels p7 call-outs) are not tables: numbers with arrows and labels
   scattered. They need a separate call-out reader (number + nearest label + slide title), or stay page text only.
5. A section label must end where a new numbered row group starts ('Expenses >' stuck to the tax lines).
6. The same deck is often filed twice (Coal India 29 and 30 Oct, identical cells): build by `doc.sha256`, not by filing.

The production version that fixes findings 1-6 and adds units, scale, periods, basis and the build CLI is section 10.

## 9. Period engine (T-134, 9 Nov 2026)

`reality_engine/v2/periods.py` fills `period`, `fact` (kind `derived`) and `derivation`; tests
`reality_engine/tests/test_v2_periods.py`. `period_row(start, end, fy_end_month=3)` returns the `period` row and
`fiscal_label` its label. The Indian FY ends 31 March; `fy_end_month=12` labels a December-year company (there
2026-01-01..2026-03-31 is Q1FY26). A point (`start=None`) is kind POINT and label `30 Sep 2026`; a rolling twelve months that is not the fiscal year is TTM; a span that is no fiscal shape
raises `ValueError` unless `allow_other=True` (kind OTHER).

`derive(conn, entity_id, metric, dimension='', basis='na', definition='reported', additive=True, as_of=None)`
writes derived facts for one key and returns `{"written", "conflicts", "skipped"}` (the caller commits). Formula ids,
inputs in formula order: `Q_FROM_H1_LESS_Q1` (Q2 = H1 - Q1), `Q_FROM_9M_LESS_H1` (Q3 = 9M - H1),
`Q_FROM_FY_LESS_9M` (Q4 = FY - 9M), `H2_FROM_FY_LESS_H1`, `TTM_SUM4Q` (four consecutive quarters),
`TTM_FY_PLUS_YTD_LESS_PRIOR_YTD` (FY + current YTD - prior-year YTD), `YOY_PCT` (same kind of period one year
earlier), `QOQ_PCT` (quarters only). `derivation.input_ids` is the JSON list of input fact ids.

Rules: only additive (flow) metrics get sums and differences; `additive=False` writes only YoY and QoQ. A
reported/stated value for the target period is never replaced: the engine compares, and when the two differ by more
than 0.5% writes `derived X vs reported Y` on that row's `check_detail` only (value and status unchanged). A
conflict -- two current facts for one key and period with different values -- blocks every formula that needs the
period and is returned in `conflicts`; ambiguous derivations are listed in `skipped` with a reason. When two
formulas reach the same period with the same value the second writes nothing (`agrees_with_derivation`); when they
disagree it writes nothing and reports `derives_disagree`. Inputs must
share a unit, and a derived row takes its latest input's `known_at`. YoY and QoQ store percent points in
`unit='pct'`; being a different measure from the level, their fact row carries `definition='<definition>:yoy_pct'`
(or `:qoq_pct`) so it never collides with the reported level. A derived fact feeds no other derivation except
`TTM_SUM4Q`, which may sum derived quarters and records their fact ids. `as_of` reads only the facts visible that
day (`known_at <= as_of` and not superseded then), so a year-ago figure is the one known at that date. Re-running
writes nothing new.

The read-only report `reality_engine/v2/period_report.py`
(`python -m reality_engine.v2.period_report --db <pilot3 store> [--symbol SYMBOL]`) maps
`kpi_series` into an in-memory v2 file (value x scale, period from `fiscal_period`), runs `derive` per key and prints
per-symbol written / conflicts / skipped counts plus the SBILIFE `ape` rows; it opens the store with
`reality_engine.db.readonly.connect_ro` and writes nothing back.

## 10. Table store (T-132, 9 Nov 2026)

`reality_engine/v2/table_cells.py` turns the text layer of a PDF page into `table_cell` rows: no model, no OCR,
no `pymupdf.find_tables` (it finds no table in an unruled deck and splits numbers, section 8). `extract(pdf_path,
filing_date=None, stats=None) -> list[dict]` returns one dict per cell with the `table_cell` columns except
`cell_id`/`doc_key`; `extract_page(page, pno, filing_date=None)` is the page pass and
`period_from_header(header, filing_date=None)` the period resolver. `reality_engine/v2/build_cells.py` reads the
`doc` rows of a pilot3 store read-only (`reality_engine.db.readonly.connect_ro`), hashes each PDF, skips a sha256
already in that company's file (the same deck is often filed twice) and writes `doc`, `period` and `table_cell`
into `<out>/company/<ISIN>.db` (ISIN from the store's `company` table) created with `reality_engine.v2.schema`:

```bash
python -m reality_engine.v2.build_cells --store <pilot3.db> --out <dir> \
    [--since 2025-04-01] [--types deck,results] [--symbols A,B]
```

A page with no text layer is counted, not OCR'd. A PDF that crashes pymupdf is logged and skipped; ten of them stop
the run.

Rules, each fixing a prototype finding in section 8:

- **a. Header stack.** The stack is built upward from the table and a row is kept only when its words lie inside
  the table's x-range (left edge = first column's left edge, right edge = last column anchor + 1.5 column gaps):
  words wholly outside are skipped as call-outs and a word running across the LEFT edge is trimmed (`Unit`), but a
  title that runs in from the left leaves only a fragment and is not a header row. A row is dropped when it is
  prose (one run of eight or more words with no digit, or a line ending in `.`), when it carries a non-date figure
  (a slide call-out such as `Rs 353 crores`), or when it names no date, period, unit or audit status; a wrapped
  date half (`31 2024`, inside a month row) is not a call-out; a `vs.` comparison line is a slide title unless it
  is a `Var.` / `Change` / `Growth` column. Three consecutive dropped rows stop the stack and the stack holds at
  most six rows. A group heading printed over its columns ("Quarter ended", "Nine months ended", "As at") names the
  run of columns on its side of the midpoint between it and the next heading, so two headings over one table never
  both name a column and a 3+2+1 band split (three quarter columns, two nine-month columns, one year) maps by
  position; a single heading applies to every column. A sub-header directly over the period row (`Coal | Other
  Dry | '000 TEUs | MMT`) refines only the columns of the group run it is printed over. **Every header phrase is
  placed by x-position, never by order**: a phrase owns each column centre inside its own x-span (a long heading
  owns two columns), else the nearest column within the column tolerance, else nothing - so a date line the text
  layer split onto a second y-row still lands on its own column. Two header cells the layer merged are split at
  their own separator (`Quarter ended I As of year ended I`), never when one cell intentionally names both
  readings. When a block is too short to sample every column (two of five anchors) and the header prints a full
  date row, those date phrases become the columns. A tall label box shares its TOP EDGE with the figures printed on its
  baseline, so a label whose y-centre sits between two numeric rows joins the row whose numbers share its top edge
  (round 5). `col_header` joins the rows top to bottom with `' > '`, e.g.
  `'Quarter ended > 30.09.2026'`. A statement continued on the next page (or a second table on the page with no header
  of its own) reuses the last header set seen. A measure group row printed over its period sub-columns
  (`REVENUE | EBITDA | EBITDA MARGIN`) is kept when it sits directly above a period header row and enters `col_header`
  as `measure=<text>`, so a legal-entity deck's `UOH Inc. - USA 19` says it is EBITDA. `measure=` is read only from
  header rows over the columns: a one-cell row label (`INCOME`, `Revenue from operations`, `1. Segment Revenue`) is
  the rows' section parent, never their measure (round 9).
- **b. Section labels.** A section label ("Expenses") ends where a new numbered row group starts: the first token is
  a row number (`2`, `II`, `IV`, `(2)`) or a parenthesised roman numeral (`(iv)`) at the same indent; a deeper
  `(i)`/`(ii)` stays inside the section, and lettered sub-labels (`(a)`, `(b)`) always do. The printed row-number
  column is dropped from `row_label` and from the cells. A label line printed under a row, or above the row whose
  numbers sit on its own line, belongs to that row: it is joined into that row's `row_label` (`Debtor Turnover
  Ratio (no. of months of Gross Sales)`), never used as the next row's section.
- **c. Tokens.** Figures split by the text layer merge (`2, 028` -> `2,028`, `1 ,234.5`, a lost thousands separator
  `5 088`); a decimal tail cut off by the layer (`7,601.5` + `1`, `2,016` + `32` whose point glyph is missing) joins
  back into `7,601.51` / `2,016.32` (round 5). `(1,234.5)` and `-1,234.5` are negative; `-` / an en dash is value NULL with `value_text` kept; `12.3%`
  is percent. A comma-grouped figure must follow Western (`1,234,567`) or Indian (`12,34,567`) grouping exactly
  (last group three digits, earlier groups two or three consistently); anything else keeps `value_text` with
  `value` NULL (`860,19`, `44,86`). A date fragment (`31,2026`, `30.09.2026`, `31,`) is not a cell at all.
- **d. Unit and scale.** The scale word is read anywhere in the header rows and the lines above the table, tolerant
  of the text layer splitting the currency (`f Lakhs` from `(₹ in Lakhs)`) and of one stray trailing letter
  (`Croresl`): `Rs. in crore`, `₹ in Crores`, `(Rs in Lakhs)`, `INR Mn`, `Rs. Million`, `(Amount in ₹ crore)`;
  else the page's top 15%, else the row label (`EBIT ( ₹ crores)`). Scale crore 1e7, lakh 1e5, million/mn 1e6,
  billion/bn 1e9, thousand 1e3; percent stays in percent points (`unit_text='%'`, `scale=1`); no unit found means
  `value` and `scale` are NULL, never guessed. A row that names its own unit keeps scale 1 and that unit, and the
  row's own label decides it (not a section heading it sits under): a per-share row is `inr_per_share` (a share
  capital / face value row stays money), a count / `No. of` / tonnes / MW / stores / key row is `count`, a
  ratio / times / turnover / days row is `ratio`, an `in Rs` / `₹ per tonne` row is `Rs`, a per-tonne / per-unit /
  per-key / per-room-night / `ARPU` / `ARR` / `RevPAR` / `realisation` row is `Rs` (money per unit, scale 1), and a
  `US$ Mn` row is `USD million`. A column header that prints its own physical unit sets it: `MMT` / `MT` is
  `unit_text='MMT'`, `'000 TEUs` is `count` at scale 1000 (round 9). The currency a label prints wins over the page's money unit together with the scale
  word beside it: `Average Revenue Per User (ARPU) US$` is USD at scale 1, `(US$ Mn)` USD million, and a section
  prefix `Revenue in ₹ Cr > Marine` is `Rs crore`, not bare `Rs` (round 5).
- **e. Period.** `period_id` comes from the column header and the document date through `periods.period_row`:
  `30.09.2026` / `30-Sep-26` / `Sep 30, 2026` under `Quarter ended` -> that quarter, `Half year ended` -> H1/H2,
  `Nine months ended` -> 9M, `Year ended` -> FY, `As at 30.09.2026` -> POINT; `Q2 FY27` / `H1 FY27` / `FY26`
  labels directly. Wrapped header lines are assembled before the date is parsed (`March 31,` over `2026` gives
  `/2026-03-31`, a month row over a day/year row resolves, `Asat` is `As at`), and `Q1 25-26` / `Q2 26-27` (quarter
  of FY 2025-26 / 2026-27), `FY25-26`, `9M 25-26`, `9M FY27`, `H1 26-27`, `Dec-24`, `Jun-26`, `Mar'24` resolve.
  `YTD FY26` is the fiscal year to the latest quarter end before the filing date (9M FY26 for a January filing). A
  bare date header is the quarter ending that day in a results P&L and a POINT on a balance-sheet page or a deck; a
  bare `9M` / `FY` / `Quarter ended` takes the printed FY range or the latest period ending before the filing date.
  `Year ended` / `Year Ended` / `twelve months` is FY and its text-layer garble `Vear Ended` is FY too; `Nine months`
  is 9M and `Half year` / `Six months` / `6 months` is H1; only a bare date with no span text keeps the quarter rule.
  A span the header stack split into segments (`As > on > 30.06.2025`) is still read as `As on` (round 5). A balance or
  segment asset/liability row (`Segment Assets`, `Segment Liabilities`, `Statement of Assets and Liabilities`,
  `balance sheet`, `Total assets/liabilities/equity`, `Net worth`), or a page titled Balance Sheet, is a POINT on the
  column's own printed date (or the end date of a `Q1 FY27` / `9M 25-26` header), never the quarter's flow.
  The stock/flow word lists are consulted with FLOW FIRST: a balance word inside a flow label (`Return on
  Shareholder's Equity`, `Inventory turnover`, `Gain on investments at FVOCI`, `FX restatement of cash and cash
  equivalents`, `Net loss on FVTOCI equity securities`) never turns the printed quarter/half/year into a point;
  a point is a pure balance under an `As at` header or a stock label with no flow word (round 9). Operating counts
  (`Customer Base`, `Network Towers`, `Co-locations`) and balance ratios (`Long-term debt to working capital`,
  `Current Ratio`, `Debt Equity Ratio`, `Book Value per share`) are points at the column date. On a page titled
  `Key Financial Ratios` the bare period ends decide the kind: a 30-September column is the half year ending that day
  and a 31-March column the fiscal year, so in an H1 filing 30.09.25 / 31.03.25 / 30.09.24 are H1 / FY / H1, never
  quarters (round 9). In a results document a bare month-year header (`Mar-25`) is the quarter, not the fiscal year
  the month ends.
  A header date that does not parse to a real date within three years of the filing date (the file's own date when
  given) is dropped, never guessed. An unresolved header leaves `period_id` NULL, and a cell whose header names no
  resolvable period is not stored.
- **f. Basis.** `standalone` / `consolidated` from the page title text (top 20%) when printed, else NULL.
- **g. Infographic.** A table block needs at least two rows, each with at least two numbers aligned to the column
  anchors; a row whose label is longer than 80 characters or carries a sentence break (`'. '` before a capital)
  drops the row. A page that yields no such block gives no cells and is counted as skipped. A cell with no row
  label, or with a header that names no resolvable period and is not a difference column, is not stored.
- **h. Box and method.** `bbox` is the merged token's `x0,y0,x1,y1`; `method` is `'text_layer'`, or
  `'text_layer;delta'` for a difference / growth / `bps` column (`Inc/Dec`, `Inc/Dec%`, `Change`, `YoY %`,
  `Growth (%)`, `QoQ`, `Q-on-Q`, `Var. vs FY24`). A delta column is stored with `period_id` NULL, so no reader takes
  it as a period's value.
- **i. Rows that are not cells.** A row whose label is punctuation only (`-------`), a two-letter fragment (`St`), a
  long punctuation run (`TOTAL EQUITY ... -----`) or a printed figure (`CT2, Yes 529.40`) is not stored; a
  punctuation-only line does not become the next rows' section, so `Depreciation` keeps its own name.
- **j. Garbled labels and bare ratios.** A broken text layer prints a label that is not words (`l:Jnallocable / el`,
  `Financial riabilities`): the cell is kept with its value and printed label and `method='text_layer;garbled'`
  (`;delta;garbled` when the column is a difference column) when more than 30% of the label's letters sit in tokens
  that are neither dictionary words nor known names - a row number, acronym or capitalised name. The dictionary is
  the repo's business lexicon (`reality_engine/pilot3/lexicon/*.yaml`) plus common statement words, so the flag is
  advisory and never drops a value. A bare ratio printed under a line item (`as a % of NR`, `% of revenue`,
  `margin %`) takes that line item as its parent (`Advertising & Sales Promotion > as a % of NR`), with a printed
  `Add:` / `Less:` prefix stripped. A canonical Roman-numeral row marker is a row number; `CIL` (a Coal India
  subsidiary) is not (round 5).

Measured 9 Nov 2026 for round 5 with `python -m reality_engine.v2.build_cells --store D:/RealityEngine/p20/p20new.db
--out .tmp/v2r5` (all 76 decks and 113 results filed since 2025-04-01, into a **fresh** output directory; 30 further
documents were skipped as duplicate sha256):

| doc type | documents | pages | skipped (no text / no table) | cells | period_id | scale | no header | seconds |
|---|---|---|---|---|---|---|---|---|
| deck | 76 | 3,124 | 2,760 (79 / 2,681) | 14,000 | 83.0% | 80.2% | 0.0% | 56.7 |
| results | 113 | 1,805 | 1,113 (33 / 1,080) | 60,259 | 97.7% | 86.5% | 0.0% | 36.1 |
| total | 189 | 4,929 | 3,873 (112 / 3,761) | 74,259 | 94.9% | 85.4% | 0.0% | 92.8 |

Round 4 measured 74,486 cells (94.9% a period, 81.9% a scale); round 5 stores 227 fewer because the top-edge row
pairing merges a label with its own figures (round 4 stored `2,016` where the printed figure is `2,016.32`, and a
row without its label could drop out) and the scale share rises 3.5 points from the currency labels of class 2.
Round 3 measured 75,394 cells (95.0% a period, 78.4% a scale); round 2 measured 88,941 cells with 64.6% a period and
6.1% no header. The Havells information update p5 still gives 36 segment-revenue
cells (9 rows x 4 columns, all headed `Q2 FY27` / `Q2 FY26` / `Q2 FY27` / `Q1 FY27`) and the Asian Paints results p5
still gives the `Revenue from operations` row with a Q2FY27 cell. Tests:
`python -m pytest -q reality_engine/tests/test_v2_table_cells.py reality_engine/tests/test_v2_periods.py
reality_engine/tests/test_v2_schema.py` (85 tests as of round 9: one fixture per round-1/2/3/4/5/6/7/8/9 defect class, the header
carry-over, the date-anchor repair, the sampler, and real-PDF smoke checks that skip when the files are absent).

The round-5 sampler, for the hand grade:

```bash
python -m reality_engine.v2.cell_sample --store-dir <dir> --n 100 --type deck|results \
    --seed 17 --out .tmp/f5_deck.csv
```

It writes `doc, page, label, header, period_id, value_text, unit_text, scale, value, method, snippet` with a
300-character page-text window around the printed value, so a reviewer can grade a cell without opening the PDF and
can see whether the column is a difference column (`method='text_layer;delta'`, period NULL by design).

**Round 3 (9 Nov 2026).** The six defect classes of the round-2 samples are fixed and each has a test: (1) a point
header (`31-12-2024 > (Unaudited)`, `Mar-26`) resolves to the quarter ending that day in a results P&L and to a
POINT on a balance-sheet page or a deck, and a bare `9M` / `FY` takes the printed FY range (`9M 25-26`) or the
latest period ending before the filing date; (2) a cell with no row label, no column header or a header that names
no resolvable period is not stored; (3) a per-share, count, ratio or own-unit row (`EPS`, `No. of employees`,
`Debt Equity Ratio (in times)`, `Qty.(In Mill. Te)`, `US$ Mn`) keeps scale 1 and its own `unit_text`, and a share
capital / face-value row stays money; (4) a garbled header date (`30.011.2028`) is dropped, never guessed, and its
column is left unheaded; (5) `Inc/Dec`, `Inc/Dec%`, `Change`, `YoY %`, `Growth (%)`, `QoQ` and `bps` columns are
stored with `period_id` NULL and `method='text_layer;delta'`; (6) a label line printed under a row, or above the
row whose numbers sit on its own line, joins that row's `row_label` instead of becoming the next row's section
(`Debtor Turnover Ratio (no. of months of Gross Sales)`), and a column takes the group heading nearest its centre
so `Quarter ended` and `Nine months ended` never both name it. Wolf's own grade of the first 30 rows of each
seed-11 sample (`.tmp/f_results.csv`, `.tmp/f_deck.csv`): **results 27/30 (90%)**, **deck 21/30 (70%)** fully right
(label, header, period and value) against 13/30 and 15/30 in round 2. The deck misses that remain are three
families, none of them one of the six classes: a subset of the Coal India decks prints a row's label on a slightly
different y than its numbers, so the pair is off by one row (`Stripping activity adjustment` takes the row above's
`Inc/Dec`); a six-column `value | % of NR | value | % of NR` deck table still lands the date header on the wrong
half; and a garbled label (`ta)Finarcialliabilities (iJBorrowings`) stays as printed. The 90/100 target is met on
results and not yet on decks; not ready for the 95% accept. The round-1 store is kept at `D:/RealityEngine/v2/p20_r1`;
the round-2 store is `.tmp/v2r2` (seed-9 samples `.tmp/s_results.csv`, `.tmp/s_deck.csv`) and the round-3 build
`.tmp/v2r6`. Opus graded rows 50-79 of each seed-11 sample independently (below).


**Round 4 (9 Nov 2026).** The six defect classes of the round-3 Opus sample are fixed and each has a test in
`reality_engine/tests/test_v2_table_cells.py`: (1) **wrong column** - every header phrase is now placed by
x-position (a date line the text layer split onto a second y-row, as on the Asian Paints results p7, keeps its own
column) and a block too short to sample every column takes the printed date row as its columns (Adani Ports notes
p25: five columns were read as two, 'March 31, 2026' over 'December 31, 2025*'); (2) **'Year ended' read as the
quarter** - `Year ended`, its `Vear Ended` garble and `twelve months` are FY, `Nine months` 9M, `Half year` /
`Six months` H1, and only a bare date keeps the quarter rule; (3) **balance rows under a quarter heading** - a
`Segment Assets` / `Segment Liabilities` / balance-sheet / `Total assets|liabilities|equity` / `Net worth` row is a
POINT on the column date (or the end of a `Q1 FY27` header); (4) **per-unit values at a crore scale** - a per-tonne,
`/te`, per-unit, per-key, per-room-night, `ARPU`, `ARR`, `RevPAR` or `realisation` row is `Rs` with scale 1 (Coal
India's 'Overall Average Realization' was 1,673 crore); (5) **measure group header** - a `REVENUE | EBITDA |
EBITDA MARGIN` row over the period sub-columns enters `col_header` as `measure=<text>` (Indian Hotels deck p28 now
says which of UOH Inc.'s three numbers is EBITDA); (6) **garbled labels** - 'St', '-------' and 'CT2, Yes 529.40'
rows are not stored, and a punctuation-only line no longer becomes the next rows' section. Also fixed on the way:
`in ₹` / `US$` were missed by a word-boundary test, `Q-on-Q` was read as a measure group, and a word ending in 'rs'
followed by 'per' ('Customers per employee') made a count row money.
Wolf's own grade of the first 30 rows of each seed-13 sample (`.tmp/f4_results.csv`, `.tmp/f4_deck.csv`):
**results 27/30 (90%)**, **deck 27/30 (90%)** fully right (label, header, period and value), against 27/30 and
21/30 in round 3. Remaining misses are not from the six classes: a label fragment or two labels merged
(`(₹ per tonne)`, `Dighi ports, Tuna & Goa terminals) South Coast (...)`), a P&L column whose span heading the text
layer lost (`ended e > 31.03.2026` read as the quarter when it is the year column), a bracket merged into a total
(`(201,851)` for total assets) and a quantity row with no unit word ('Overall Sales' 384.55 given a crore scale).
The build is `.tmp/v2r4d` (74,486 cells, period 94.9%, scale 81.9%); the round-3 store stays at
`D:/RealityEngine/v2/p20_r3` and the round-1/2 stores at `D:/RealityEngine/v2/p20_r1` and `.tmp/v2r2`. Opus grades
rows 50-79 of each seed-13 sample independently.

**Round 5 (9 Nov 2026).** The five defect classes of the round-4 Opus sample are fixed and each has a test in
`reality_engine/tests/test_v2_table_cells.py`: (1) **six-month span** - `Six months ended` / `6 months ended` /
`Half year ended` over a date column is H1, so Titan's `6 months ended > 30-09-2025` is H1FY26, not Q2; (2) **label
currency** - the currency a label prints wins with the scale word beside it (`Average Revenue Per User (ARPU) US$`
USD scale 1, `(US$ Mn)` USD million, `Revenue in ₹ Cr > Marine` `Rs crore`); (3) **bare ratio parent** - `as a % of
NR` / `% of revenue` / `margin %` printed under a line item takes that line item's name (`Advertising & Sales
Promotion > as a % of NR`), with `Less:` / `Add:` stripped; (4) **top-edge row pairing** - a tall label box joins the
numeric row whose top edge it shares even when its centre sits nearer another row (the Coal India deck's
`MCL ... CMPDIL` rows), and a canonical Roman numeral is a row number while `CIL` is a subsidiary name; (5) **garbled
labels** - over 30% of a label's letters in non-words keeps the cell and its value with `method='text_layer;garbled'`
(`l:Jnallocable / el`, `Financial riabilities`). Also fixed on the way: a decimal tail cut off by the text layer
(`7,601.5` + `1`, `2,016` + `32`) merges back to `7,601.51` / `2,016.32`, and `As > on > 30.06.2025` is a POINT.
Wolf's own grade of the first 30 rows of each seed-17 sample (`.tmp/f5_results.csv`, `.tmp/f5_deck.csv`): **results
24/30**, **deck 23/30** fully right (label, header, period and value). The remaining misses are not from the five
classes: a header date assigned to the neighbouring year column on a six-column results table (`Profit for the
period` 705 given `30-09-2024` where the printed column is `30-09-2023`; `Finance Costs` 102 given `H1FY25` for the
`H1FY26` column), a span row above the five-row header window lost (`ended > 31.03.2025` read as the quarter), two
printed labels merged (`Bad Debts ... Current Liability Ratio`), a printed value merged into its label (`East Coast
Volume ... 22.4`), and a `12MFY25` column stored as `Q4FY25`. The build is `.tmp/v2r5` (74,259 cells, period 94.9%,
scale 85.4%); the round-4 store stays read-only at `D:/RealityEngine/v2/p20_r4`, the round-3 store at
`D:/RealityEngine/v2/p20_r3` and the round-1/2 stores at `D:/RealityEngine/v2/p20_r1` and `.tmp/v2r2`. Opus grades
rows 50-79 of each seed-17 sample independently.

**Round 6 (9 Nov 2026).** The round-5 **regression** is fixed first: a bare currency in a label (`EBIT Rs`, `Total
Revenue 1 US$`, `Total Assets ₹`) set scale 1 even though the row prints its unit in its own cell or the table title.
Scale now comes, in printed order, from (a) the row's own unit cell (`Rs Mn`, `₹ Cr`, `US$ Mn`, `US$ Bn`, `Mn Min`,
`Nos`), (b) the label's own scale word, (c) the nearest table note / section title (`Amount in US$ Mn, except ratios`,
`Consolidated Financials (Rs Mn)`), (d) the page unit; a per-unit row (ARPU, per share, per tonne, `/unit`) keeps
scale 1, and with no scale printed anywhere the scale is NULL, never 1. Cells with unit Rs/INR/USD at scale 1 and
value >= 1000 fall from **4,548** (round 5; round 4 1,838) to **18**. The eight structural classes each have a test:
(1) **row unit cell** - the cell is split from the label by x-position, and a currency-only cell still supplies the
currency; (2) **table note** - the nearest digit-free row above the table names the unit, so the `Amount in US$ Mn`
table's `Access charges` 61 is USD million, not Rs million; (3) **two-line labels** - a tail line joins its row when
the line above ends in `&`/`and`/`of`/`before`, leaves a bracket open, starts lowercase or is a single word under a
label that filled its column (`Cash profit ... Derivative &` + `Exchange Fluctuations`, `Logistics (other than
Trucking &` + `International Freight Network)`, `[Share capital + other equity]`, `Enterprises`); (4) **measure
rows** - a measure group names only the columns its x-span covers (a `Q-on-Q Growth` pair never names the level column
beside it) and a measure row above the five-row window is still added when it sits directly over the period row; (5)
**periods** - `H1 > FY27` / `Q2 > FY27` printed on two header lines are the half / quarter of FY27, not the full year,
a header segment that is only `Year` is FY, a balance row under `For the Quarter ended` is a POINT and keeps its
`Segment Liabilities` parent, and a cash-flow page titled `for the half year ended` fills a span the header stack
lost; (6) **spaced digits** - `3 1.03 .2025` squashes to `31.03.2025` (only when the whole run is one date) and a
date row the text layer split onto two y-rows still names its columns; (7) **row offset** - in a two-flow table
(labels and figures printed on separate lines) each label line takes the first figures below its baseline, so Coal
India's `Finance Costs` keeps its -290 and `Depreciation ...` its -670; (8) **bullets** - a label starting with a
bullet glyph, or a bracket-less sentence longer than twelve words, is not a row. Measured 9 Nov 2026 with
`python -m reality_engine.v2.build_cells --store D:/RealityEngine/p20/p20new.db --out .tmp/v2r6` (the same 76 decks
and 113 results since 2025-04-01):

| doc type | documents | pages | skipped (no text / no table) | cells | period_id | scale | no header | seconds |
|---|---|---|---|---|---|---|---|---|
| deck | 76 | 3,124 | 2,761 (79 / 2,682) | 13,543 | 83.5% | 79.6% | 0.0% | 80.5 |
| results | 113 | 1,805 | 1,099 (33 / 1,066) | 60,290 | 97.8% | 86.3% | 0.0% | 51.4 |
| total | 189 | 4,929 | 3,860 (112 / 3,748) | 73,833 | 95.1% | 85.1% | 0.0% | 131.9 |

Methods: `text_layer` 69,131, `text_layer;garbled` 1,112, `text_layer;delta` 3,584,
`text_layer;delta;garbled` 6. Wolf's own grade of the first 30 rows of each seed-23 sample (`.tmp/f6_results.csv`,
`.tmp/f6_deck.csv`): **results 26/30**, **deck 24/30** fully right (label leaf, header, period, unit and value),
against 24/30 and 23/30 in round 5. The remaining misses: a header that merges two printed dates into one phrase
(`30.09.2025 30.06.2025`), the class-1 ARPU regression (a bare `US$` unit cell loses its currency and falls back to
the page's Rs), two printed labels merged (`Bad debts ... Current Liability Ratio`), a cut label and a prose fragment
on decks, and the round-5 pairs still open (a span row above the header window, a printed value merged into its
label). The round-5 store stays read-only at `.tmp/v2r5` of the round-5 worktree and the round-4 store at
`D:/RealityEngine/v2/p20_r4`; the round-1/2/3 stores stay at `D:/RealityEngine/v2/p20_r1`, `.tmp/v2r2` and
`D:/RealityEngine/v2/p20_r3`. The sampler for this round:
`python -m reality_engine.v2.cell_sample --store-dir .tmp/v2r6 --n 100 --type results|deck --seed 23 --out .tmp/f6_results.csv`
(deck writes `f6_deck.csv`). Opus grades rows 50-79 of each seed-23 sample independently.

**Round 7 (9 Nov 2026).** The class order of the round-6 grade is fixed, each with a test in
`reality_engine/tests/test_v2_table_cells.py`: (1) **bare currency unit cell** - a unit cell with no scale word
(`US$` beside `Average Revenue Per User (ARPU)`) is that currency, scale 1 when the row is per-unit and scale NULL
otherwise, never the page's Rs; (2) **multi-measure span tables** - a period header printed once over a run of
measure columns (`Q1 FY27` over `Revenue | EBITDA | PAT`) is spread over the columns its group covers, the measure
row is kept on either side of the period row, and a measure may print its unit in brackets (`Total Income (Rs
crores)`), so every cell carries `measure=<text> > <period>`; (3) **labels inside tall figures** - a label whose box
sits inside a 28-point figure box belongs to that figure row, so the Coal India ratios' `Cost of Materials Consumed`
keeps 2,752 and `Changes in inventories` 3,052 (the text layer prints the figures before the label); (4) **merged
header dates** - `31.03.2025 I 31.03.2024` in one phrase is split into two column headers by character position, so
1,637.14 is FY25; (5) **periods** - a table title row (`Q3 FY26 & 9M FY26 key financials`) is not a column header, a
mixed `3 months ended | 6 months ended | Year ended` row is read as group spans (Titan's year column is FY25), a
block that yields no cell keeps its rows in the next block's header context, and a cash-flow table's later column is
the one whose opening cash equals the other column's closing cash (never the same period twice); (6) **units** - a
`bps` column is `bps`, scale 1, and a label printing `(MMT)` is `MMT`, not a bare count; (7) **two rows in one label** -
a roman/letter marker starting mid-label (`ii)`, `ii,`) begins its own printed row; (8) **interleaved dimensions** - a
repeated sub-header over date columns (`HDFC MF | Industry` under `Mar-24 | Dec-24 | Mar-25`) enters `col_header` as
`dimension=<text>`. Measured 9 Nov 2026 with
`python -m reality_engine.v2.build_cells --store D:/RealityEngine/p20/p20new.db --out .tmp/v2r7` (the same 76 decks
and 113 results since 2025-04-01):

| doc type | documents | pages | skipped (no text / no table) | cells | period_id | scale | no header | seconds |
|---|---|---|---|---|---|---|---|---|
| deck | 76 | 3,124 | 2,757 (79 / 2,678) | 13,995 | 83.3% | 82.7% | 0.0% | 81.3 |
| results | 113 | 1,805 | 1,090 (33 / 1,057) | 61,851 | 97.7% | 86.3% | 0.0% | 46.9 |
| total | 189 | 4,929 | 3,847 (112 / 3,735) | 75,846 | 95.1% | 85.7% | 0.0% | 128.3 |

Methods: `text_layer` 70,837, `text_layer;garbled` 1,276, `text_layer;delta` 3,726,
`text_layer;delta;garbled` 7. The round-6 scale regression check (cells whose label is not per-unit, unit Rs/INR/USD,
scale 1 and value >= 1000) is 0; the 150 cells at scale 1 and value >= 1000 are all per-unit rows (ARR/RevPAR in Rs,
`Price (In Rs./Te.)`, `Overall Average Realization`, ARPU), which are rupees per unit by design (d). Wolf's own grade
of the first 30 rows of each seed-29 sample (`.tmp/f7_results.csv`, `.tmp/f7_deck.csv`): **results 28/30**, **deck
26/30** fully right; the drops are a `Total` row whose segment parent is lost, a measure spread onto a level column, a
per-tonne realisation given `%`, an `Inc / (Dec) > Wrt 31.03.26` column read as a point, and one merged label. The r7
store loses **two** rows that an earlier round graded right: Coal India results p20's Key Financial Ratios table (the
two-column ratios-plus-remarks layout prints its header dates left of the figure anchors and the table's rows are
separated by label lines, so the block splits and the second part resolves no header) and Indhotel deck p33's
`Less : Share of Non Controlling Interest` -96% (the row no longer pairs with its value); both are the open merge
gate. No other r6 graded-right row changes label leaf, value, period, unit or scale (checked across `.tmp/f6_*.csv`
and the r5 seed-17 samples; the remaining r5 differences are the round-6 scale/unit fixes, not r7 regressions). The sampler for this
round:
`python -m reality_engine.v2.cell_sample --store-dir .tmp/v2r7 --n 100 --type results|deck --seed 29 --out .tmp/f7_results.csv`
(deck writes `f7_deck.csv`). Opus grades rows 50-79 of each seed-29 sample independently.

**Round 8 (10 Nov 2026).** The structural classes of the round-7 Opus grade are fixed, each with a test in
`reality_engine/tests/test_v2_table_cells.py` (8 new, `test_round8_step*`): (0) **lost right rows** - a word that
crosses only the table's RIGHT edge (the `Remarks` column of Coal India's Key Financial Ratios table) is trimmed
instead of dropping the header row, and the label line printed directly over a block's first figure line is that
row's label, so CIL results p20 gives `Debt Equity Ratio` / `Current Ratio` again; `_title_phrase` now needs three
non-glue words, so Indhotel's `Var. vs FY24` growth column is no longer taken for a table title and its
`Less : Share of Non Controlling Interest` -96% pairs again. (1) **point vs range** - the stock word list of
`label_map.STOCK_METRICS` bounds a POINT row (net debt, borrowings, shareholders'/owners' equity, net worth,
market capitalisation, enterprise value, cash level, AUM, order book, receivables/payables/inventory, population
and coverage), and a flow word in the same label (increase/decrease, adjustments, purchase, proceeds, net cash,
working capital, impairment loss) keeps the column's period; a page titled "... Assets and Liabilities as of and
for the quarter ended" is no longer read as a balance sheet. (2) **measure from a measure row** - a one-cell
measure heading at the left (`1. Segment Revenue`, `2. Segment Results`) names every column of its section,
taken from the label column and from a table title (`Revenue Analysis` -> `measure=Revenue`). (3) **title parent** -
the nearest table/segment title above the header stack is the parent of every row (`Airtel Business > Total
revenues`, `Passive Infrastructure Services > Total revenues`); letterheads (all caps / LIMITED) and statement
titles are rejected. (4) **column alignment** - `Q 2` / `H 1` count as period words, and a row that prints fewer
values than columns keeps the printed x-alignment (Adani p12 `(24.41)` is -24.41 on the Q4FY25 column, not FY25).
(5) **units, scale, sign** - `in 000's` / `000's` is scale 1000, a bare `Bn` on a population/coverage row is a
count and never Rs, `(400` + `bps)` joins to `(400 bps)` = -400 bps, and a decimal-free figure at least 50x both
its column neighbours is stored with `value` NULL and `method` carrying `;junk_suspect` (Havells' OCR 300.78 as
`30078`). (6) **values before labels** - a label printed up to 6 points above its figures pairs with that row
(Pidilite deck p28: `Staff Costs` 471, `Other Expenses` 485, `EBITDA` 2,071). (7) **two ratios on one label** -
the text layer gluing two ratio rows together keeps the row printed second (`Net Profit Margin on Net Sales`).
Measured 10 Nov 2026 with `python -m reality_engine.v2.build_cells --store D:/RealityEngine/p20/p20new.db
--out .tmp/v2r8` (the same 76 decks and 113 results since 2025-04-01):

| doc type | documents | pages | skipped (no text / no table) | cells | period_id | scale | no header | seconds |
|---|---|---|---|---|---|---|---|---|
| deck | 76 | 3,124 | 2,752 (79 / 2,673) | 13,540 | 82.4% | 86.9% | 0.0% | 77.3 |
| results | 113 | 1,805 | 1,096 (33 / 1,063) | 62,126 | 97.7% | 86.2% | 0.0% | 45.2 |
| total | 189 | 4,929 | 3,848 (112 / 3,736) | 75,666 | 95.0% | 86.3% | 0.0% | 122.6 |

Methods: `text_layer` 69,779, `text_layer;garbled` 1,717, `text_layer;delta` 3,705,
`text_layer;junk_suspect` 378, `text_layer;delta;garbled` 79, `text_layer;garbled;junk_suspect` 8. The round-6
scale regression check (cells whose label is not per-unit, unit Rs/INR/USD, scale 1 and value >= 1000) is **0**.
The two rows lost in round 7 are restored: the Coal India Key Financial Ratios table yields `Debt Equity Ratio`
0.13/0.09/0.07 at /2025-09-30, /2025-03-31, /2024-09-30 and the Indhotel `Less : Share of Non Controlling
Interest` row stores -96% / -83% with `period_id` NULL and `method='text_layer;delta'`. The sampler for this
round is
`python -m reality_engine.v2.cell_sample --store-dir .tmp/v2r8 --n 100 --type results|deck --seed 31 --out .tmp/f8_results.csv`
(deck writes `f8_deck.csv`); rows 50-79 are graded by Opus. The round-7 store stays read-only in its worktree.

**Round 9 (10 Nov 2026).** The classes of the round-8 Opus grade and replay check are fixed, each with a test in
`reality_engine/tests/test_v2_table_cells.py` (`test_round9_step1..5`; step 2 also has the HDFC AMC p6 regression):
(1) **flow beats stock** - the column header's printed Quarter / Half year / Nine months / Year ended decides the
kind first; a flow word (return, turnover, gain, loss, margin, income, expense, restatement, effect) inside a
label beats a balance word (equity, investments, inventory, cash), so Bharti's ROE pre/post tax, Titan's inventory
turnover and Havells/Adani's OCI gains, FX restatement and FVTOCI loss keep their quarter/half/year. Operating
counts (customer base, network towers, co-locations) and balance ratios (long-term debt to working capital,
current ratio, debt equity, book value per share) are points at the column date. (2) **measure only from header
rows** - a one-cell row label (`INCOME`, `Revenue from operations`, `1. Segment Revenue`) is the rows' section
parent, never `measure=`; the HDFC AMC standalone results page keeps all five columns (91 cells, round 8: 46) and
901.22 is Q4 FY25, because the wrapped date row ('March 31,' over the year and status rows) is no longer dropped by
a stray call-out figure. (3) **a ratios page's period ends** - on a page titled `Key Financial Ratios` a bare
30-September column is the half year and a 31-March column the fiscal year, so Coal India p20's Net Profit Margin
22% is H1 FY26 (not the July-September quarter) and its remarks column ('Increase in Average Inventory') is no
longer a parent; Debt Equity 0.13/0.09/0.07 stays a point. (4) **multi-level and year-sequence deck tables** - a
group-heading row names the run of columns on its side of the midpoint between headings, a sub-header refines only
the group run it is printed over, a row of period headings longer than 80 characters is still a header row, a
'Unit' cell crossing the derived left edge no longer drops its whole header row, and a dash placeholder is centred
in its cell so it no longer doubles a column's anchors. Adani's balance-sheet snapshot p49 (90 cells) and P&L
snapshot p61 (105) map FY22..FY25/9MFY26 by position; the port-volume tables p33/p42/p43 give 247 cells each with
`dimension=Total | Dry (MMT) | Containers | Liquid (MMT)`, their sub-headings (`Coal`, `Other Dry`, `'000 TEUs`,
`MMT`) and physical units (MMT, count x1000 for TEUs). Deck cells rise 13,995 -> **14,333** (round 8: 13,540),
1,039 round-7 deck cells that vanished are repaired rather than dropped. (5) **junk parents and page numbers** - a
bullet tail, a one-word letterhead, a lowercase title fragment (`th`), a remarks column and a boxed side figure no
longer become a row's parent; `Page 13 of 59` (even split across rows) is not a cell; and a restatement label split
by the text layer keeps both halves (`Regrouped Employee Benefits Expense`). Measured 10 Nov 2026 with
`python -m reality_engine.v2.build_cells --store D:/RealityEngine/p20/p20new.db --out .tmp/v2r9` (the same 76
decks and 113 results since 2025-04-01):

| doc type | documents | pages | skipped (no text / no table) | cells | period_id | scale | no header | seconds |
|---|---|---|---|---|---|---|---|---|
| deck | 76 | 3,124 | 2,755 (79 / 2,676) | 14,333 | 83.4% | 87.2% | 0.0% | 76.9 |
| results | 113 | 1,805 | 1,097 (33 / 1,064) | 62,772 | 97.7% | 86.1% | 0.0% | 45.3 |
| total | 189 | 4,929 | 3,852 (112 / 3,740) | 77,105 | 95.1% | 86.3% | 0.0% | 122.2 |

Methods: `text_layer` 71,355, `text_layer;garbled` 1,543, `text_layer;delta` 3,738,
`text_layer;junk_suspect` 388, `text_layer;delta;garbled` 73, `text_layer;garbled;junk_suspect` 8 (deck:
11,658 / 273 / 2,339 / 16 / 47 / 0; results: 59,697 / 1,270 / 1,399 / 372 / 26 / 8). The earliest-round scale
regression check (cells whose label is not per-unit, unit Rs/INR/USD, scale 1 and value >= 1000) stays **0**.
Replay gate: `.tmp/replay_r9.py` re-checks every row graded right in the r5, r6, r7 and r8 Opus grade files
(136 rows) against `.tmp/v2r9` by doc + page + printed value, comparing label leaf, value, period, unit and scale:
**136 kept, 0 lost** (r5 40/40, r6 33/33, r7 26/26, r8 37/37; one line per row in `.tmp/v2r9/replay.csv`). The
eight rows lost in round 8 and the seven junk-parent rows are all restored; the three rows that needed a
label-prefix or point-period tolerance are listed in the CSV with their old and new values. New seed-37 samples for
hand grading: `.tmp/f9_results.csv` and `.tmp/f9_deck.csv` (100 each, ungraded). Merged 10 Nov 09:45 after the independent Opus grade (seed 37 rows 50-79: results 21/30 strict, deck 22/30; replay 136/136 verified by script; grades `D:/RealityEngine/v2/review/T-132_r9_opus_grades.csv`). The round-9 store is kept read-only at `D:/RealityEngine/v2/p20_r9`; every round's samples (f5-f9), `replay_r9.py` and `replay_r9.csv` are in `D:/RealityEngine/v2/review/samples` (the worktrees are removed).

The full rule set (a-j) was last rewritten for round 5; round 6 adds, under d: the row's own unit cell is split from
the label and read before the label's scale word; under e: a two-line period label, a bare `Year` segment and the page
title's span; under a: the two-flow label/figure pairing and the tail-line join; under g: bullets are not rows.
Round 7 adds, under d: a bare-currency unit cell keeps its currency (scale 1 on a per-unit row, NULL otherwise) and a
`bps` column is `bps`; under a: a label printed inside a tall figure box stays with that row, a measure row may sit
below the period row and a repeated sub-header becomes `dimension=`; under c: a phrase holding two printed dates is
two headers; under e: a table title is not a header, a block that yields no cell leaves its rows to the block below,
and the cash-flow cross-check orders columns; under b: an `ii)` / `ii,` marker starts a new row.

**Opus sample, round 3 (9 Nov 2026, rows 50-79 of each seed-11 sample, unseen by the worker):** results 20/30 strictly
right (24/30 if a segment-asset/liability balance tagged with its quarter instead of a POINT period is accepted), deck
~22/30. Store kept at `D:/RealityEngine/v2/p20_r3` (75,394 cells, period 95.0%). That sample's six misses - a P&L
'Year ended' column read as the quarter, a wrong-column pick when a results page prints two quarters side by side,
balance items under 'Quarter ended' headers given the quarter not POINT, per-tonne realisations given a crore scale, a
'Revenue / EBITDA / margin' group header not carried into the cell, and garbled labels ('St', '-----',
'CT2, Yes 529.40') - are the six classes fixed in round 4 above.

**Opus sample, round 4 (9 Nov 2026, rows 50-79 of each seed-13 sample, unseen by the worker):** results ~25/30,
deck ~27/30 fully right (worker: 27/30 and 27/30). Store `D:/RealityEngine/v2/p20_r4` (74,486 cells). Left: '6 months
ended' column given the quarter, a US$ ARPU labelled Rs, a '₹ Cr' label prefix not turned into a crore scale
('Revenue in ₹ Cr > Marine' 190 'Rs'), a bare 'as a % of NR' label with no parent line, one Coal India row whose value
belongs to the next label, and garbled labels from a broken text layer. Close to the 90% accept on decks, a few points
short on results.

**Opus sample, round 2 (9 Nov 2026, 30 cells the worker did not grade: rows 60-74 of each seed-9 sample):** results 9 of 15
and deck 9 of 15 fully right (~60%, up from ~27% in round 1; the worker graded its own first 30 at 13/30 and 15/30). Remaining
classes: point headers ('31-12-2024', 'Mar-26') and bare '9M' left without a period; cells with no label or no header kept;
per-share rows ('EPS') given a crore scale; garbled text-layer headers ('30.011.2028') parsed as data; 'Inc/Dec' difference
columns read as values. Not yet at the 90% accept.

## 11. Label map (T-133, v8.1 10 Nov 2026)

`reality_engine/v2/label_map.py` turns the printed row labels of the table store and `kpi_series` into one proposed
metric per sector family, and writes the review queue Opus approves from. The whole-label phrases live in
`reality_engine/pilot3/lexicon/*.yaml` (the cross-company statement lines are the phrases in
`reality_engine/pilot3/lexicon/common.yaml`; the common financial lines are `label_map.EXTRA_COMMON` in
`reality_engine/v2/label_map.py`).

Build it with:

```bash
python -m reality_engine.v2.label_map --cells-dir <v2 store dir> \
    --kpi-db <pilot3 db> [--kpi-db <pilot3 db> ...] --out <dir> [--taxonomy-db <equity_intelligence.db>] \
    [--replay <opus grade.csv> ...]
```

The cells store is built first with `python -m reality_engine.v2.build_cells --store <pilot3.db> --out <dir>`
(section 10). A company file is named by its ISIN; `company_family` places it through the same
`company_industry` -> `sector_map.yaml` path as `make_profile`, with `master_companies.industry` as the second
tier and the BSE industry on `board_meetings` as the third (T-214).

**Rule 1 — OCR repair and whole-label matching (v4).** OCR spellings already seen in the cells are repaired
first, one token at a time, through an explicit table (`liabi6ties`/`liabiities`/`fiabilities` -> `liabilities`,
`seoment` -> `segment`, `lncome` -> `income`, `mobife` -> `mobile`, ...; phrases `pro fit` -> `profit`,
`un allocable` -> `unallocable`, `compreh ensive` -> `comprehensive`). A known section name is repaired by edit
distance after its spaces are removed (`segment liabilties`, `segment l iabifties` -> `segment liabilities`), never
by adding the spelling to the table; a section printed without its `>` separator
(`Segment Results a) Switchgears` -> `segment results > switchgears`) still owns the member after it. A word OCR
split across spaces is rejoined when the concatenation is a known word (`Total Com pre hensive Income`, `Own ers`,
`pe riod` -> `total comprehensive income`, `owners`, `period`), so a mis-parented child is matched by its own
wording again. A label is
then normalised and must equal a lexicon phrase whole, or a yaml
`labels` regex must consume the whole label (`re.fullmatch`). A label that carries a metric phrase plus other
words is **not** that metric. v1 matched any substring, which is why "Operating Free Cash Flow (EBITDA - Capex)"
became `capex` (2,062 review rows), "Sales and marketing expenses" became `revenue` and every "non financial
assets" line became `total_financial_assets`; none of those can happen now. Unit/footnote tails (`rs`, `us`,
`mn`, `cr`, `nos`, `000 s`, a trailing digit or column formula `C=A+B`) are stripped before matching, so
"capex 1 US$" is `capex` and "Net Debt US$ mn" is `net_debt`; a single footnote digit glued to a word is that
footnote, so `ebitdaal1` is `ebitdaal` and `mundra1` is `mundra` (v6), and a per-unit denominator is never
stripped (`EBITDA per tonne` stays `ebitda_per_tonne`). A **garbled** label is `status='rejected'` with
`rule='garbled'`, never a proposal: a token with a digit/letter swap ("0ther"), a digit/letter soup
("39l" in "> ?,39L.64"), or - **v8** - the share of its words that are **OCR damage**. The vocabulary is the
built-in label/line words, the common lexicon phrases, **the corpus** (every word the cells print in two or more
documents, collected by `read_cells` and `run` through `set_corpus_vocabulary`) **and, from v8.1, pilot3's
`en_vocab.txt` ordinary-English list**; a word counts as damage only when
it is out of that vocabulary and within edit distance 2 of a word in it, and a label of two or more words is
garbled when at least 40% of its words are damaged. **v8.1** a token shorter than five letters is not damage on
edit distance alone (the unit `mmt` is not `mt`; `west`, `golf`, `teus` are words), a three-letter token counts
only one edit from a **statement-line** word (`lax` for `tax`), and an English-list token is never damage, so
`revenue from golf course operations`, `west coast volume mmt share`, `personal care`, `others` and
`rail container volume teus` queue instead of being rejected; `con sumed` rejoins to `consumed`, and the OCR
measure forms the review named are repaired (`totalexpenses` -> `total expenses`, `lialrilities` -> `liabilities`,
`jnvesunents` -> `investments`, `lnve.1otmc11ts` -> `investments`, `Divider) el received` -> `dividend received`).
"CRAR (standalone)", "purchase of treasury shares", "employee
benefits expense", "revenue from top ten customers", "optic fibre network r kms" and "mundra volume mmt share" are
real lines, so they queue; "iopening balance", "gpwis mmt" and a no-vowel word soup ("xqzt vbnm") are rejected. A
label that matches a lexicon phrase whole is never garbled, a container child (`JVs > ...`) is exempt so an acronym
member survives, and **v6/v7: a label with a clean numeric cell in two periods of one document or in two or more
documents is never garbled** - the evidence is checked before the dictionary, so real members the dictionary lacks
(`krishnapatnam`, `lighting and fixtures`, `lloyd consumer`) and real lines with a date or OCR-damaged numbering
(`Order Book - 31 Mar26`, `Real Estate`, `Non Participating Health`) are proposed, not rejected; **v8:** a trusted
label still has to look like a word (`ddutcd`, one vowel in six letters, is not a member), and a token one edit from
a dictionary word ("lax" for "tax") is damage whatever the trust evidence says; **v8.1** an untrusted `real estate`
queues with no metric rather than being rejected, because both words are ordinary English.
One-edit OCR typos are repaired token by token (`Provisiuns` -> `provisions`), and a truncated label whose
unmatched bracket ends the cell ("`(Excl.`") is rejected as `truncated label`; an OCR footnote inside a whole
label ("`(loss}`", "`(A+B\\`") is not truncation. **v7:** a label whose only damage is a digit glued into one token
is readable when the rest of it is a dictionary line, so `0ther expenses`, `1c1 provisions`, `total rrabi6ties` and
`lec1se liabilities` queue instead of being rejected; only a label with no readable part (`9b bb`, `to1al`) stays
character-level junk. The OCR fixer never rewrites a token the dictionary holds: `consumer` stays `consumer`
(never `consumed`), so `Electrical Consumer Durables` and `Lloyd consumer` keep their member names. A printed date
tail is a column reference, not part of a metric (`Order Book - 31 Mar26` is `order_book`).

**Normalisation.** Lower case; OCR tokens repaired (above); leading numbering (`1.`, `(a)`, `i)`, `iv.`) dropped;
bracketed units and currency (`(Rs crore)`, `(₹ in Lakhs)`, `(%)`, `(as a % of revenue)`) dropped; `%`, currency
marks and punctuation dropped; `&` becomes `and`; `/` becomes a space. A parent is joined with `' > '` only when
the child is ambiguous alone (`Others`, `Other`, `Total`, `Sub-total`); before v2 every generic child kept its
parent, which hid "Total expenses" under "Expenses".

**Rule 2 — seeds.** A `kpi_series` raw label seeds a proposal only when its own label passes rule 1 and the lexicon
does not disagree (the lexicon is the reviewed contract, the seed a usage witness). A failing seed is ignored and
listed in `rejected_seeds.csv` with the metric the new rule would give it. v6 adds one exception: a `total
revenue(s)` seed may say either `revenue` or `total_income`, because rule 8 decides it at the table, so the 1,922
seed rows v5 rejected as "metric conflict" are accepted again (zero total-revenue conflicts in v6). **v7:** the
same whole-label rule is implemented in `reality_engine/pilot3/kpi.py` as `row_label_hits`/`label_text`, but it is
the **dry-run diagnostic**, not the live path: the `table_v1` extraction path stays on `main`'s
`label_matches` + `_own_row_hits` (with `total revenues?` under `revenue` in `common.yaml`), so the next KPI
rebuild loses no right row. `kpi.py` has no table
arithmetic, so the diagnostic maps a `total revenue(s)` row through the restored alias rather than guessing
`total_income`; `seed_changes.csv` lists every row the diagnostic rule would change.

**Rule 3 — qualifiers, members and dimensions (v4).** `pre`/`post` tax, `including`/`excluding` lease obligations
or acceptances, and a definition bracket's basis leave the matched phrase and become `dimension` entries
(`pre_tax`, `post_tax`, `incl_lease`, `excl_lease`, `excl_acceptances`, `basis=ebitda`, `basis=ebitdaal`); an
"excluding access charges and licence fee" list becomes `excl=access_charges,cogs,licence_fee,...` on the base
metric, because the exclusion changes the meaning. A bracketed definition ("(EBITDA - Capex)") is not part of a
metric's name. A **member** row (a segment/port/subsidiary name) becomes metric `from_header` with
`dimension=<member>` only with evidence in the cells: its own column headers carry `measure=`, it sits under a
`segment`/container parent (`JVs`, `Subsidiaries`, `Ports`, `Segments`), or it is a known entity name (the file's
`entity`/`entity_alias`; the p20_r4 build has no entity rows, so the evidence there is the measure headers and the
container/segment context). v2 made every unmatched short row in a table with metric rows or three unmapped peers
a member (629 proposals); 48 of its 67 sampled `from_header` rows were financial statement lines. A **statement
line** is never a member: a leaf that names a line item or a measure (`Inventory`, `Securities premium`, `COGS`,
`Exceptional item refer note`, `micro small and medium`, ...), a heading, or a label used as a section parent in
its own table gets no proposal and sits in the review queue. A parent that names a measure (`Revenue in`,
`Segment Sales`, `Segment Assets`, `Segment Results`, `Segment Liabilities`, `Profit from segments`, OCI sections,
profit attributable) owns the metric of a child that names none, with the child as its dimension
(`revenue in > logistics` is `segment_revenue[logistics]`, never `from_header`); a leaf that is itself a common
metric (CWIP, basic/diluted EPS, "cwip rs cr") keeps its own line over the section and over `from_header`. A key
that carries two meanings (the OCR "items not to be reclassified" section holding both profit and OCI
attributable) queues with no metric, and a member whose name also exists at company level (`Asia > Unallocated`)
keeps its parent in the dimension. **v5:** a generic member named `Others`/`Other` stays in the dimension
(`segment_assets[others]`); only the segment total (`Total`/`Sub total`) is at the empty dimension, so the member
no longer collides with the total. A leaf that is only split-header text (`before finance costs and taxes`,
`after exceptional items`) is the section's total with an empty dimension, not a member. A child whose own
wording names a statement total wins over the mis-parented parent: `total comprehensive income ...` (OCR joined)
is `total_comprehensive_income`, `total income` is `total_income`, `total revenue(s)` is resolved by its own
table (rule 8), `total liabilities` is `total_liabilities`. A parent that says its child is a component of the parent line
(`... comprising of`, `consists of`, `represents`, `details of`, `analysis of`) queues the child; it is a
sub-line, never a `from_header` member. A member row that is a unit-bearing quantity - its own cells carry a
count/tonnes/data/power unit, its printed label states a count (`Tugs 10`), or it is a lone aggregating
adjective (`Cumulative`) - is a KPI row, not a name, and queues. **v6:** a section measure owns its component
rows (`segment results > exceptional item refer note` is `segment_results[exceptional item refer note]`, while
the same words standalone are `exceptional_items`), and a leaf `kpi_series` seed never replaces the section
measure. A `<metric>_mix` row keeps the printed member in the dimension (`Retail` is
`vertical_mix[retail]`, `Liquid` in an AMC AUM table is `aum_mix[asset_class=liquid]`). A quantity label that
carries its channel (`FSA Qty.(In Mill. Te)` -> `volume[fsa]`) keeps it, and a bare `Qty.(In Mill. Te)` takes
the channel of the "`... Price (In Rs./Te.)`" row printed next to it, so FSA/E-Auction/Washed no longer share
one key.

**Rule 4 — unit kind (v5).** `unit_kind` comes from `metric_def` when the lexicon states it (`pcr_stage3` ->
`pct`, `production_kt`/`volume` -> `tonnes`, `employees` -> `count`, `interest_coverage` -> `x`), else from the
metric's own quantity word (`population_covered` -> `count`, `total_gbs_on_network` -> `data`,
`debtors_turnover` -> `x`), else from the majority unit of **that label's numeric** cells (`%` -> `pct`,
`count` -> `count`, `kt`/`tonne` -> `tonnes`, `x`/`days`, currency (`Rs crore`, `Rs million`, `inr_per_share`) ->
`money`, `MW`/`GW` -> `power`, `GB` -> `data`); only a currency unit gives `money`, an unknown or tied unit is
NULL, and a cell with no value is not unit evidence (a `%` column printed but empty does not split the vote).
The metric's quantity word is what stops a scale parser's "Rs billion" on `Population Covered Bn` (a count of
people) or "Mn" on `Total GBs on the network` (data volume) from making the row money. v2 defaulted every
non-pct/x metric to `money`. **v6:** a metric whose definition fixes its unit takes precedence over the cell
majority: `eliminations` is `money` (money cells and % mix cells in one label no longer make the money cells
ratios), `current_liability_ratio` is `x` (printed fractions 0.89/0.73 are not 0.89%), `aum_mix`/`vertical_mix`
are `pct`. A `from_header` row is always NULL because its column header carries the measure and
unit (a segment member with 20-26% margin cells is not a money row), while a currency line item (`Unallocable
Expenses`) keeps `money` from its numeric cells. A money figure's currency still comes from the cell's own unit,
never from the label map (v1 carried `inr` for dollar lines). **v8:** the label's own unit word wins over the
metric definition in `metric_def` (`(Excl. Other Qty.(In Mill. Te)` is `volume` in `tonnes`, `Total Minutes on
Network` is a `count`, `Current Ratio` is `x`); the unit word lives in `Proposal.unit_kind` and `_metric_defs`
takes the majority of the proposals' stated units before `resolve_unit_kind`. A sales row printed in tonnes is
`sales_volume`, not money (`Sales Million Tonne`).

**Rule 5 — statement context (v4).** The cell's `section > label` parent separates rows printed in two
statements: "Interest received" in the cash flow is `interest_received`, on the P&L it is `interest_income`
(dimension `statement=…`); "Owners of the parent" and "Non controlling interest" under an attributable heading
are the attribution lines (`profit_attributable` / `total_comprehensive_income_attributable` /
`other_comprehensive_income`, dimension `attribution=…`; a parent that names profit, including "PROFIT
ATTRIBUTABLE TO", is `profit_attributable` — v2 sent it to OCI), and only an equity section makes it
`owners_equity`. A bare ratio row ("as a % of NR") has no measure of its own: its base is the row above in the
same table, so its key is `<base> > as a % of nr` and its dimension is `base=contribution` /
`base=a_and_p_spend` / `base=other_sga`, never one key for every ratio in the table. A generated `_pct` name comes
from the base metric already mapped for the leaf (`operating_expenses` -> `operating_expenses_pct`,
`cash_profit_from_operations` -> `cash_profit_from_operations_pct`), found whole or as the longest known metric
phrase that starts the leaf; v2 slugged the raw OCR text, so one printed label could yield two metric ids. A
parent's metric is not applied to a leaf that itself carries a known metric phrase of a different kind (a paid-up
equity share capital line under an attributable heading stays in the queue). The brief named `doc_page.section` as
a second source; `p20/p20new.db`'s `doc_page` has no `section` column, so the parent is the only statement context
used. **v6:** a bare `Attributable to:` parent is the P&L attribution
(`profit_attributable[attribution=non_controlling]`), an OCI/reclassified parent is
`other_comprehensive_income`, a total-comprehensive parent is `total_comprehensive_income_attributable`, and only
an equity/balance-sheet parent keeps the stock `non_controlling_interest`; the parent is part of the key, so the
flow and the stock never share a row (v5 queued the bare parent, which hid the flow). A working-capital label
under a cash-flow "Adjustments for increase/decrease in operating assets/liabilities" parent is the *change*
(`change_in_trade_receivables`, `change_in_trade_payables`, `changes_in_inventories`), never the balance-sheet
stock id. **v7 `from_header`:** a parent that names the measure owns its child (`Share of profit of: > Associate
and joint venture` is `share_of_jv_profit[associate and joint venture]`), a child under a cash-flow
movement/adjustment parent is the change (`Changes in assets and liabilities > Provisions` is
`change_in_provisions`), never a member, a one-letter child (`Segment Assets > A`) is a parsing fragment that
queues, and a child of an "attributable to" parent made only of short/OCR fragments is the parent's total. A
`Total ...` row whose qualifier is OCR damage (`Segment Liabilities > Total raabinties`) is the section total, not
a member. `ARR (LFL)`, `Occupancy % (LFL)` and `Cheques, draft on hand` are measures (the `LFL` basis is a
qualifier, the cheque line is a statement line), never `from_header` members. **v8:** a weak member leaf with no
word the vocabulary or the corpus knows queues instead of becoming `from_header` (`Receivables > Jnvesunents`,
`Ddutcd`), while a measure header, an entity name, a container parent or the two-document evidence still carries a
real name (`JVs > AICTPL (CT-3), JV with MSC`, `krishnapatnam`). The parent's own wording decides an attribution
row: `... attributable to > Owners oftl1c Parent Company` is `total_comprehensive_income_attributable`
(`attribution=owners_of_parent`), and a TCI total that names no owner is `total_comprehensive_income`, not the
owners' line. A period note under a measure is the measure (`[b) Deferred Tax > Period/ Year (7'B)` is
`deferred_tax[period year 7 b]`; the scan's `[b)` is read as the numbering mark `(b)`), and an OCR-split "profit
from segments before finance costs..." parent owns its member (`profit from gm nt b f fin n t nd t > Jewellery` is
`segment_results[jewellery]`). **v8.1:** a reporting-basis word (`conso`, `consol`) is a heading, never a member; an
OCR-near measure leaf maps to the measure instead of a member (`Receivables > Jnvesunents` is `investments`,
`Divider el received` is `dividend_received`, `Trade lialrilities` queues); `All-India container` (market share) and
`Cargo (MMT)` (volume) are measures, not members; under `Expenses`, `Food and Beverages Consumed` is a cost line,
not `total_expenses`; a TCI leaf under an OCI parent is `total_comprehensive_income_attributable` (the OCR `tota`
is repaired to `total`); and one OCR-merged row carrying Other Equity plus an EPS line queues (the EPS guard now
reads `EPS` in any case).

**Rule 6 — junk, headings and garbage.** A label of digits/period tokens only, a digit glued to a word
("expe1", "39l"), a value token ("45,000 160% EBITDA"), a sentence fragment ending in an auxiliary verb ("The Parent
Company has"), a truncated label ("`(Excl.`"), or a statement heading ("Financial assets", "Particulars") is
`status='rejected'`, never a proposal; "45 000 160 ebitda" no longer seeds `ebitda`. A trailing footnote digit
is not a glued word (`ebitdaal1`, `mundra1`). A one-edit OCR variant of a one-word heading is that
heading (`Particulats` -> `particulars`), and a heading row whose cells are all dash/blank in a table (`Current
assets` with only "-" at Apollo Tyres) is rejected for that family only: the same label with numbers is that
table's total and stays mapped. **v7:** a digit glued into a readable line is not junk; the rejection is kept for
character-level junk only (`9b bb`, `to1al`, the OCR `39l`), so readable rows go to the review queue instead.
Heading fragments (`Particulars`, `Less`, the OCR `otal`) are `status='rejected'`
with `rule='heading'`. An OCR-garbled label is also `rejected`, with `rule='garbled'` (rule 1). Line-specific
metrics that the label itself does not name stay unmapped in the queue.

**Rule 7 — percent labels and redundant tax qualifiers (v5).** A raw label ending in `%` or `(%)` is a margin,
never the money line: `PBT %` is `pbt_margin`, `EBIT %` is `ebit_margin`, `EBITDA %`/`PAT %` are
`ebitda_margin_pct`/`pat_margin_pct`, each with `unit_kind='pct'`, and the key keeps the suffix (`pbt %`) so the
money row (`pbt`) and the margin row no longer share one key; a percent label with no base metric stays in the
queue. A qualifier that only restates the metric's own definition is not a dimension: `pre_tax` is dropped from
`pbt`/`pbt_before_exceptional` and `post_tax` from `pat`/`pat_before_exceptional`, so one figure no longer sits
under two dimension keys; `return on equity` keeps `pre_tax`/`post_tax` because lenders print both.

**Rule 8 — total revenue is decided by the table (v6).** `total revenue`/`total revenues` is a marker
(`label_map.TOTAL_REVENUE`) in the label tier, never a blanket `total_income`: `resolve_total_revenue` reads the
same table's numeric cells by column and maps the row to `total_income` only when a `revenue` row and an
`other_income` row in that column add up to the total (Indian Hotels 2,425 + 62 = 2,487 Rs crore), otherwise to
`revenue` (Bharti "Total revenues" 494,626 Rs mn is the sum of segment revenues, other income separate). Percent
columns (`Var. vs FY26`) are not proof. The label map stores the family's resolved answer (a proven
`total_income` wins over a default from another of the family's tables) and every cell carries its own table's
answer; a label with no proving table defaults to `revenue`. A child whose own wording names the statement total
still routes before this rule.

**Rule 9 — flow vs stock under one label key (v6).** A working-capital movement under a cash-flow
"Adjustments for increase/decrease in operating assets/liabilities" parent is `change_in_trade_receivables` /
`change_in_trade_payables` / `changes_in_inventories`; the same words under "Financial assets"/"Trade payables"
stay the stock ids. An attribution label under a P&L `Attributable to` parent is `profit_attributable`, under an
OCI/reclassified parent `other_comprehensive_income`, under a total-comprehensive parent
`total_comprehensive_income_attributable`, always `attribution=non_controlling` / `attribution=owners_of_parent`;
`Equity > Non-controlling interests` is the only path to the stock `non_controlling_interest`. The parent is part
of the key, and the NCI alias/plural (`Non Controlling Interest (NCI)`, `non-controlling interests`) normalises
to one phrase. A cash-flow change line that states the movement itself (`Decrease/(Increase) in trade
receivables`) matches the change metric whole.

**Rule 10 — suffixes, evidence, replay honesty and the live path (v6/v7).** A suffix that names the metric's own unit is never
stripped into a broader metric: `EBITDA/ton`, `EBITDA/tonne`, `EBITDA/tonne $/tonne` stay
`ebitda_per_tonne`, and `CASA %` is `casa_ratio` (percent, not the `casa` money line). A seed stands whenever the
lexicon agrees or is silent on the label's own wording (rule 2), so `VoNB margin` keeps `vnb_margin`. The garbled
rule reads evidence first (rule 1). A row the reviewer already graded right is **LOST**, not fixed, when it now
maps to NULL, a queue with no metric or a rejection; the `--replay <grade.csv>` pass (`replay_grade`) applies
that rule, treats a documented v4 id rename (`revenue_from_operations` -> `revenue`,
`cash_generated_from_operations` -> `cash_flow_from_operations`, the two v3 `_pct` slugs) as kept, and treats a
right `from_header` that now has the section's metric as an upgrade, not a loss. Every kept-with-reason and
changed row is carried by the per-row `grade_replay_*.csv`. **v7 splits the two jobs** (the whole-label rule is the map's rule and
the dry-run diagnostic, the live `table_v1` extraction path of `reality_engine/pilot3/kpi.py` stays on `main`'s
`label_matches` + `_own_row_hits`); **v8 corrects v7's claim that the lexicon edits do not reach that live path:**
they do, because `label_matches` reads every yaml. The exclusions therefore sit **in the label pattern**, not in the
`neg` list whose window is 10 characters before and 14 after a match: `net cash(?! ... generated|from|used|flows?|
operating|...)`, `\barr\b` (never "carried"/"arrangement"), `(?<!margin\son\s)revenue from operations?(?! margin)`,
`^(?:net\s+)?working\s+capital\s*$` for the balance and a `working capital ... days|cycle` lookahead for the days
KPI, `^total equity (and|&) liabilities\s*$`, and the `dividend income` / `dividend received` split. `_own_row_hits`
drops a shorter hit that starts where a longer whole label starts, so "Revenue per tower per month" and "Sales and
marketing expenses" no longer store a `revenue` row beside their own metric. **v8.1** `_own_row_hits(hit, label)`
makes a `section > leaf` row the leaf's row: a hit inside the leaf must start the leaf (a numbering mark or a
filler word such as `Total` may precede it, so `> (f) Net profit after tax` and `> Total segment revenue` still
match, while `Note: > ... Total Income include` does not), a leaf that is another line owns the value
(`Dividend income > Finance costs` is `finance_cost`, not `dividend_income`), and a section phrase survives only
before a member leaf (`Segment Liabilities > APMEA`) or a bracketed note leaf (`Debt equity ratio > (i) [Debt
comprises ...]`). The gate is the live A/B (`D:/RealityEngine/v2/review/label_map_v81/live_kpi_ab.py`, output
`D:/RealityEngine/v2/review/label_map_v81/live_kpi_ab.md`): the live matcher over the distinct `table_v1`
labels of the five stores (22,005 rows, 1,083 distinct labels) and the p20_r4 cells (59,326 numeric cells), with
`main`'s lexicon vs the branch's (the review's method) and v8 code + lexicon vs v8.1; every metric
moving more than 10 rows or cells must be right-added or junk-removed. The A/B passes: the lexicon adds
`net_debt_to_ebitda` 36 stored rows (SRF's `Net Debt to EBIDTA`) and nothing else; against v8 the leaf rule adds
`operating_free_cash_flow` 298 cells (the OFCF lines v8 stored as `capex`), removes 23 `dividend_income` junk
cells, 4 `total_income` junk cells, 177 `ebitda` margin cells (`As a % of Total revenues > EBITDA`), 124 `pat`
margin cells and 15 `revenue` cells (4 of them right, `Revenue in Rs Cr > Total` - under 10); no stored row is
lost. The whole-label dry run resolves each company's sector family exactly as the build does (without it every
`sectors:` entry looks lost).

**Outputs** in `--out`: `label_map.db` (the `label_map` and `metric_def` tables, the v2 DDL; `label_map` rows carry
`dimension`, `unit_kind` and `status`), `review_<family>.csv` and `review_common.csv` (label_norm, example raw
labels, frequency, companies, proposed_metric, dimension, unit_kind, reason, **rule**, **confidence**,
**status**; every observed label, mapped or not, sorted by frequency), `coverage.txt` (mapped share of the numeric
`table_cell` rows per family and overall, the rejected count, the mapped-or-queued share, and the 50 most frequent
unmapped labels), `rejected_seeds.csv`, `seed_changes.csv` (the read-only dry run of the new rule over the
`table_v1` rows of the `kpi_series` stores, by `(old, new)` metric pair, with each company's sector family
resolved as the build does), `sample_seed61.csv` (200 proposed
rows at `random.Random(61)`, spread over families, ungraded, for Opus to grade) and `rejected_seed61.csv`
(40 labels that stay rejected, `random.Random(59)`, ungraded, so the garbled rule is reviewed on its rejects, not
only on its proposals). `rule` is the step that proposed the row (`1-match`, `2-seed`, `3-qualifier`, `3-member`,
`5-context`, `8-table`, `section:parent`, `section:total`, `table:total`, `section:change`, `section:channel`,
`percent:label`, `child:total`,
`6-reject`, `heading`, `garbled`); `confidence` is `exact`, `synonym` or `section`. `from_header` has no
`metric_def` row: its kind comes from the header's measure. `--replay <grade.csv>` writes
`grade_replay_seed31.csv`, `grade_replay_seed37.csv`, `grade_replay_seed41.csv`, `grade_replay_seed43.csv` and
`grade_replay_seed47.csv`
(the graded row, its graded metric, every v6 metric the label can take, the kept/changed/unchanged/LOST status and
the reason); the `grade_replay_seed*.csv` files carry the zero-lost summary, every right row kept through a sanctioned rename or
`from_header` upgrade, every changed wrong row with its reason, the wrong rows still unmapped and the families
under 60%. A family-specific
`rejected` row (`current assets` at `tyres_auto_ancillary`) masks a common `*` proposal for that family; a
consumer must read the exact `sector_family` row before the `*` row.

**Sector families.** `reality_engine/pilot3/sector_map.yaml` now carries 27 families: the eleven lexicons (bank, nbfc,
insurance_life, auto_oem, consumer_internet, fmcg, it_services, metals_nonferrous, epc_capital_goods, pharma,
asset_management - the last added in v6 for the AMC AUM mix) plus
cement, retail, airlines, paints_chemicals, consumer_durables, jewellery_lifestyle, hotels, ports_logistics, mining,
tyres_auto_ancillary, telecom, asset_management, metals_ferrous, utilities_power, healthcare_hospitals, realty and
textiles_home. Of the 191 basic industries, 138 map and 53 stay `unknown` (T-214, 15 Nov 2026); none of those 53 is
used by a company in `pilot10.db`, `p20/p20new.db`, `u8/u8.db` or `q12/q12.db` (63 company rows, every one now has
a family; T-214 re-checked: 0 sector changes on those rows; the `master_industry` tier covers TITAN, TRENT,
ULTRACEMCO, SUNPHARMA and WELSPUNLIV, which have no `company_industry` row).

**Measured 10 Nov 2026 (v8.1)** on `D:/RealityEngine/v2/p20_r4` (read-only, 10 company files, 74,486 `table_cell`
rows) and the `kpi_series` of `pilot10.db`, `p20/p20new.db`, `u8/u8.db`, `q12/q12.db` and `n10/n10.db` (34,910 rows;
v7 measured four stores): 5,436 `(label, family)` observations, 2,020 proposed mappings (rule 1 match 709, seed
485, member 231, qualifier 30, context 541, table total 22, label unit 2) and 236 `metric_def` rows (flow 99,
stock 62, ratio 68, per_share 3, price 4; the new one is `net_revenue`, Bharti's net-of-access line). Of the 59,326
numeric table rows, 42,237 (71.2%) map to a proposed metric, 617 are rejected as junk/heading/garbled (290
rejected labels, 57 of them garbled over 105 numeric cells), and 59,172
(99.7%) are mapped or queued in the review CSVs; 154 rows have no label. Before v8.1 (v8, same stores): 42,341
(71.4%) mapped, 882 rejected cells and 431 labels, 197 garbled over 397 cells. The small mapped decrease is
deliberate: the v8.1 guards queue rows v8 mapped wrongly (the Other-Equity+EPS merges, cost lines under `Expenses`,
measure leaves), and the English-vocabulary garbled rule removed 332 rejections. `ports_logistics` is the only
family below the 60% per-family line (59.2%, v8 60.1%); the stop rule (below 60% **overall** coverage) was not hit.
The seed dry run (sector-aware; see rule 10) changes 3,230 of the 22,005
`table_v1` `kpi_series` rows of the five stores in 34 pairs; every metric moving more than 10 stored rows or cells is
right-added or junk-removed in the live A/B of rule 10, which is the merge gate. Output kept at `D:/RealityEngine/v2/review/label_map_v81`
(`label_map.db`, the review CSVs,
`coverage.txt`, `rejected_seeds.csv`, `seed_changes.csv`, `sample_seed61.csv`, `rejected_seed61.csv`,
`grade_replay_seed31.csv` ... `grade_replay_seed53.csv`, `live_kpi_ab.md`, `build.log`); nothing is `approved` until
Opus works through the review files.

**Opus grade replay (v8.1, zero lost right rows).** The v5 replay counted a right row dropped to NULL as "fixed";
v6 counts it LOST (step 8), and v8/v8.1 keep that rule over all six grade files. Seed-31 (139/200 right) keeps all
139, LOST 0 (32 wrong rows change, 9 stay the same, 20 still unmapped); seed-37 (170) keeps all 170, LOST 0 (13
changed, 12 unchanged, 5 unmapped); seed-41 (177) keeps all 177, LOST 0 (4 changed, 14 unchanged, 5 unmapped);
seed-43 (180) keeps all 180, LOST 0 (5 changed, 12 unchanged, 3 unmapped); seed-47 (181) keeps all 181, LOST 0
(8 changed, 6 unchanged, 5 unmapped); seed-53 (184/200 right, the v7 grade) keeps all 184, LOST 0 (9 changed, 6
unchanged, 1 unmapped, the extra changes being the v8.1 member/measure routing). The v8 run first queued seven
graded `from_header` names (mobile services south asia,
tower infrastructure services, benares hotels ltd, p11ssive infrastructure services, appdcl, trucking and
asia > passive infrastructure servi) - a near-word damage test was flagging names the corpus had made neighbours
of ordinary words - so the member guard now reads only a one-edit distance to a **statement-line** word and keeps
the graded members (zero lost restored).
Right rows whose answer changed but stayed right are listed per row in the `grade_replay_*.csv` files: a documented v4
canonical rename (`cash_profit_from_operations_before_derivative_and_pct` ->
`cash_profit_from_operations_pct`, `operating_expenses_excluding_..._pct` -> `operating_expenses_pct`,
`revenue_from_operations` -> `revenue`) and a `from_header` row that now has its section's metric (three seed-31
segment-liability rows). The rule changes the review named all land: the total-revenue table proof (IHCL
`total_income`, Bharti `revenue`), the flow/stock split (`change_in_trade_receivables`/
`change_in_trade_payables`, `profit_attributable` and `other_comprehensive_income` attribution), the unit suffixes
(`ebitda_per_tonne`, `casa_ratio`, `vnb_margin`), the 19 seed-31 NULL rows now mapping (inventories, borrowings,
depreciation, finance costs, cogs, exceptional items, securities premium, sales and marketing, intangible assets,
the cash-flow changes, owners' profit), the mixed unit rows (`eliminations` money, `current_liability_ratio` x),
the channel/mix members (`volume[fsa]`, `vertical_mix[retail]`, `aum_mix[asset_class=liquid]`), the
truncated/OCR/merged-label rejects and `Provisiuns` -> `provisions`. The per-row detail is in
`grade_replay_seed31.csv`, `grade_replay_seed37.csv`, `grade_replay_seed41.csv`, `grade_replay_seed43.csv`,
`grade_replay_seed47.csv`, `grade_replay_seed53.csv` in `D:/RealityEngine/v2/review/label_map_v81`.

Tests: `reality_engine/tests/test_v2_label_map.py` (73 passed) cover the normalisation and unit-tail stripping, the
OCR repair table, the OCR space-join and the fuzzy section repair, rule 1 whole-label matching, garbled
rejection, the seed rule and seed-vs-lexicon conflict, qualifiers/dimensions, the definition basis, the exclusion
qualifier, measure parents and leaf-wins (CWIP/EPS), member -> `from_header` with the v3 evidence and the keep
list, statement lines never becoming members, the profit-attributable/dividend context fixes, the ratio-of-the-
previous-line base, the percent base metric, the section/known-child guard, unit kinds from
`metric_def`/quantity word/cells with NULL unknown and NULL `from_header`, canonical ids, junk/headings, the v5
rules 1-7, every line of the T-133 v2-v5 evidence lists, the review CSV columns and the seed-53 samples, the
`metric_def` check constraint, the sector map over the four pilot stores (skipped when the stores are absent),
one test per v6 step (the table total proof, the flow/stock split, the suffix/seed rules, the garbled evidence
rule, the 18 missed common lines, the `from_header` misuses, the smaller context rows, and the replay LOST rule)
and one test per v7 step (character-level junk only with the two-period evidence, the OCR fixer never rewriting a
dictionary word, `from_header` only for measures with ARR/occupancy/share-of-profit, and the smaller context rows:
net cash, working capital, the exceptional-items qualifier, the damaged total, the one-letter child and the
attributable total) and one test per v8 step (the corpus garbled rule against the 21 over-rejected labels with at
most 4 left, the measure parent / OCR leaf / attributable total / label units, and the live lexicon exclusions)
and one v8.1 test per fix (the 12 seed-59 over-rejected labels with at most 4 still rejected, the split-word and
OCR-leaf repairs, the `from_header` guard's basis/measure/cost/TCI/EPS cases, and `net_revenue` vs `total_revenue`).
`reality_engine/tests/test_pilot3_kpi.py` (108 pass, 6 fail at setup only
because pytest's `tmp_path` is denied in this dsh sandbox) covers `row_label_hits` (whole label, block heading,
plural), `label_text`, the evidence labels, the v7 step-1 test that the live path keeps `Total revenues` and
`ROA–PBT`, the v8 live-lexicon tests (net cash vs cash-flow totals, `arr` anchored, Coal India EBITDA margin
kept, the borrowing rows and the dividend split, the longest-hit rule) and the v8.1 leaf-match tests (the merged
`Dividend income > <line>` rows, the leaf's own metric winning, the Total Income note/sentence guard, SRF's
`EBIDTA` spelling and Bharti's `Net revenues`).

**Opus reviews (9-10 Nov 2026, history).** Families were right for all 40 pilot companies, but no family was
approved: v1's substring matcher produced systematic wrong proposals, v2 (whole-label matching) was graded
139/200 on its seed-31 sample with three structural classes left (member fallback, unit-kind default, a few wrong
metrics), v3 (context/member rules) was graded 170/200 on its seed-37 sample with one right row lost (the
exclusion qualifier in `operating_expenses_pct`), v4 was graded 177/200 on its seed-41 sample with no
previously right row lost, and v5 was graded 180/200 on its seed-43 sample: the Opus replay check found the
blanket `total revenue` -> `total_income` rule wrong for Bharti (1,922 seeds overridden), unit suffixes stripped
into broader metrics (`EBITDA/ton` -> `ebitda`), flow/stock ids sharing one key (cash-flow changes and NCI), the
garbled rule over-rejecting 979 labels / 7,907 cells, 18 common metrics with no map row, and a replay that
counted a right row dropped to NULL as fixed. v6 fixed those classes structurally (rules 8-10) with zero lost
right rows over the four grade files; Opus graded v6 181/200 on seed-47 and confirmed the replay (25/25 kept rows,
the dropped labels mapped again, the total-revenue arithmetic right) but **blocked the merge**: the same
whole-label rule on `kpi.py`'s live `table_v1` path would have dropped ~2,800 right rows on the next rebuild
(3,083 `revenue`, 581 `roa_pct`, 132 `ebitda`, 96 `pat`, 43 `crar_pct`, 41 `debt_to_equity`), the OCR fixer rewrote
`consumer` to `consumed` in 15 rows, 25 of 40 rejected labels were real lines, and ten `from_header` proposals were
measures. v7 fixes that structurally: the live path returns to `main` (`label_matches` + `_own_row_hits`, with
`total revenues?` back under `revenue`), the dry-run rule recovers `Total revenues`/`ROA–PBT`/`EBITDA Pre IND
AS`/`PAT after Minorities`/`CRAR`/`D/E`/`net debt excluding ...`, only character-level junk is rejected (two
periods of one document count as evidence), the OCR fixer leaves dictionary words alone, `from_header` is kept for
measure rows (ARR, occupancy, cheques, share of profit) and the smaller row classes (net cash, working capital,
exceptional items' NCI qualifier, the damaged total, the one-letter segment, the attributable total) are routed -
with zero lost right rows over all five grade files (rule 10). Opus graded v7 184/200 on seed-53 (v6 181),
19/40 true junk (v6 15) and confirmed the replay (0 lost over seeds 31-47, 25/25 kept rows), but **blocked the
merge**: the lexicon edits reach the live matcher, and Opus's live A/B over the 22,005 `table_v1` rows showed
~1,500 right rows gained but ~470 junk rows **added** (`net_cash` cash-flow totals, working-capital borrowing
lines, `dividend income` counted as a receipt, unanchored `arr`, revenue margins, and the old revenue row kept
beside the per-tower/S&M rows). v8 fixes those structurally: every exclusion is in the label pattern (so the live
matcher's short neg window no longer matters), the longer whole label wins in `_own_row_hits`, the corpus vocabulary
halves the garbled rejections (708 -> 431 rejected labels), the measure-parent/OCR-leaf/attribution/unit rules route
the seed-53 errors, and the live A/B gate passes (0 junk added >10, 0 right lost >10; 253 stored rows gain their
own right metric and 302 junk metric hits are removed, while the cells show ~1,000 right hits added and 105 junk
hits removed). Opus's v8 review (10 Nov) passed sample 190/200, rejected 28/40 and replay 0 lost, but named three
fixes before the next KPI rebuild: the new table lines must match the row's **leaf**, the garbled rule must spare
ordinary English words, and the `from_header` guard must keep basis tokens, measure leaves and cost/TCI rows out of
the member bucket. **v8.1 (10 Nov 2026)** lands all three (rules 1, 3 and 10 above): the live A/B passes with the
lexicon adding 36 right `net_debt_to_ebitda` rows and nothing else, and against v8 the leaf rule adds 298 right
`operating_free_cash_flow` cells while removing 23 `dividend_income` junk cells and the margin-in-parent rows; the
build maps 42,237/59,326 cells (71.2%) and rejects 617 cells (v8 882, garbled 397 -> 105), and all six grade files
replay with zero lost right rows. v1's build `D:/RealityEngine/v2/label_map`, v2's
`.tmp/label_map_v2` build
and seed-31 sample, v3's `.tmp/label_map_v3` build and seed-37 sample, v4's/v5's builds, v6's build and v7's build
are superseded by `D:/RealityEngine/v2/review/label_map_v81`.

## 12. Reference pages (T-177, 11 Nov 2026)

Whole-page ground truth for the completeness report (design: `tasks/FABLE_TESTS_2026-11-10.md` section 1). Module:
`reality_engine/v2/reference_pages.py`; test: `reality_engine/tests/test_v2_reference_pages.py`. Uses the free-reader client
from `reality_engine/scripts/extract_deck_figures.py` (`MODELS`, `render_jpeg_b64`), re-imported not copied.

Commands:

```
python -m reality_engine.v2.reference_pages sample --stores <db,...> --out <dir> --seed 20261110
python -m reality_engine.v2.reference_pages transcribe --pages <pages.csv> --reader <MODELS name> --input text|image|layout|layout_image [--format cells|grid] [--pdf-pages <dir>] [--ocr-words <dir>] --out <dir> [--split dev]
python -m reality_engine.v2.reference_pages reconcile --pages <pages.csv> --runs <dirA> <dirB> --out <dir>
```

- `sample` reads `doc`/`doc_page` in p20, u8 and q12 (read-only) and writes `pages.csv`: 60 pages, 30 deck / 20
  results / 10 annual report, only pages with a text layer and >= 15 value-numbers except 4 chart-only/no-text deck
  pages kept and flagged `unread`. Columns: `page_id, store, symbol, doc key, sha256, doc type, page, stratum,
  in_first_build, split`. Split rule: 30 `dev` and 30 `frozen`, balanced by doc type, no company above 4 pages; same
  seed -> byte-identical file (11 Nov: two runs, 60 rows, identical SHA-256 `BEED9B07D7274D24...`, 36.8 s and 40.2 s).
- `transcribe` saves `<page_id>.raw.txt` (every raw reply, also on error), `<page_id>.rows.json` (the grid rows,
  including the `section` heading `parse_grid` reads, T-199 round 3) and
  `transcribe_log.csv` (`page_id, reader, input, seconds, in_tok, out_tok, error, n_rows`). It refuses any reader whose
  `price` is not `(0.0, 0.0)` or whose id carries no free marker, and resumes by skipping existing `.rows.json` files.
  The prompt asks for JSON Lines, one object per cell: `table, row_label, col_header, value, unit`.
- `reconcile` writes `reference_cells.csv` (`page_id, table, row_label, col_header, value_text, unit_text, agreed,
  verbatim, sums_ok, settled_by`) and `disputes.csv` (both readers side by side). A cell is `agreed` when both readers
  give the same normalised value for the same table + row label + column header; `verbatim` when the value string is in
  the page text layer; `sums_ok` when a printed total equals the sum of the parts within 0.5% / 0.5; `settled_by=script`
  only when agreed and verbatim. A row with no table, row label and column header cannot be located in the grid and is
  dropped as `unlabeled` (counted in the per-page print), so prose pages do not collapse into one cell.

Readers tried on 11 Nov 2026 (8 dev pages, same 4 as round 1 plus 4 more: 4 deck, 2 results, 2 annual report; no paid
model called):

| Reader | Input | Pages with rows | Rows | Verbatim share | Mean s/page | Errors |
|---|---|---|---|---|---|---|
| `dots-studio/dots-3-note-preview:free` (Kilo) | text | 8/8 | 233 | 0.987 | 15.5 | 0 |
| `dots-studio/dots-3-note-preview:free` (Kilo) | image | 8/8 | 225 | 0.956 | 15.9 | 0 |
| `nvidia/nemotron-3.5-super-vl:free` (Kilo) | text | 8/8 | 228 | 0.987 | 11.6 | 0 |
| `nvidia/nemotron-3.5-super-vl:free` (Kilo) | image | 6/8 | 367 | 0.608 | 22.5 | 0 |
| `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` (Kilo) | text | 8/8 | 189 | 0.984 | 16.1 | 0 |
| `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` (Kilo) | image | 3/8 | 41 | 0.244 | 5.8 | 0 |
| `nvidia/nemotron-3-ultra-550b-a55b:free` (Kilo) | text | 8/8 | 229 | 0.987 | 26.1 | 0 |
| `nvidia/nemotron-3.5-lightning:free` (Kilo) | text | 8/8 | 320 | 0.678 | 28.5 | 0 |
| `longcat-2.5-preview-free` (Go) | text | 0/1 | 0 | - | 0.4 | HTTP 400 `Upstream request failed: Model is unavailable.` |

Working readers: the Dots model on both inputs, and the four Nemotron models on text. Image input is only worth using
with `nemotron-3.5-super-vl` (6/8). LongCat on Go stays unavailable (HTTP 400 with text input, 11 Nov). Step 5 is paid
now and is not called on any provider; `mimo` (Zen) is skipped because the sandbox denies its log file (EPERM).
`p012` (stratum `unread`, no text layer) and `p041` (results PDF page 4 is an auditor's review in prose, not a table)
are why not every page yields real cells.

Root cause of the round-1 empty replies: the model answered, and the reply was literally `[]` (`out_tok` 2), so the
parser was not dropping rows. The array-of-cells prompt with an explicit "Output [] if the page has no table" fallback
made the small readers take the fallback; the JSON Lines prompt with a two-line example and "output nothing if the page
has no printed numbers" returns rows on all 8 pages for six readers. Fence lines are stripped from the reply before
parsing (JSON array, JSON Lines and single objects all accepted).

Reconcile of the best two distinct readers (Dots text + `nemotron-3.5-super-vl` text) on the 8 pages: 277 cells, 128
agreed (0.462), 275 verbatim (0.993), 126 settled by script (0.455). Per page (cells / agreed / verbatim): p001
10/1.000/1.000, p002 18/1.000/1.000, p011 22/0.455/1.000, p012 0/0/0, p013 55/0.000/1.000, p014 90/1.000/0.978,
p041 20/0.000/1.000, p042 62/0.000/1.000. Agreement is low because the readers key the same printed values to
different table titles, row labels and headers (on p013 both read the EPS column but one anchors the values to `EPS`
and the other to the company name row); `verbatim` only proves the string is somewhere on the page, not that it belongs
to that cell, so it is necessary but not sufficient for a settled cell.

Test runtime: `python -m pytest -p no:cacheprovider reality_engine/tests/test_v2_reference_pages.py -q` -> 5 passed in
0.42 s (fixtures are small SQLite files under `.tmp`; `tmp_path` is not usable in this sandbox because
`.tmp/pytest-of-SYSTEM` is ACL-locked by an earlier SYSTEM session). Two of the five are T-188: the layout CLI writes
UTF-8 on a cp1252 console, and `--ocr-words` builds the layout from word boxes. Typecheck: basedpyright 0 errors on the
module and its test.

**Vote of readers (T-177, 11 Nov 2026).** `python -m reality_engine.v2.reference_vote --pages <pages.csv> --runs
<dirA> <dirB> [<dirC> ...] --out <dir>` replaces the exact-text reconcile for building reference cells: a cell is
(row label key, value, n-th occurrence); settled by script when two or more readers give it and the value is printed
on the page; `label_dispute` marks a value two readers put under different row labels in the same column. Output
columns: page_id, split, row_label, col_header, value_text, unit_text, readers, agree_n, verbatim, label_dispute,
settled_by. Measured on the 60 pages with three free readers: 4,143 candidate cells, 2,063 settled, 1,048 label
disputes (see `tasks/FABLE_TESTS_2026-11-10.md` section 1). Label unification (11 Nov, Eagle): two readers' labels
are one row when the text is a spelling of the same label (one contains the other, or `SequenceMatcher` ratio >= 0.8,
e.g. a garbled text layer "Oeprecintlon nnd nmortisation") AND the two rows carry at least half the same values, and
the pairing is unique both ways; "CSEL" and "VF" over the same numbers stay a dispute. New column `label_aliases`.

**Settled by printed position (T-177/T-180/T-185, 11 Nov 2026, Eagle).** `reality_engine/v2/reference_geom.py`:
`python -m reality_engine.v2.reference_geom --pages <pages.csv> --pdf-pages <dir> --runs <dirA> <dirB> ... --out
<dir>`. `--pdf-pages` holds one single-page PDF per page_id (`D:/RealityEngine/v2/reference_pages/pdf_pages/`, cut
from the source PDF, fetched from Drive where not local). Each reader cell is placed on the page from the PDF word
boxes (sideways pages turned upright; a page-column gutter ends a label): the row holds when the value word sits on a
line whose text left of it spells the row label, joined with up to three number-less lines above and one below at
the label's x-position (a wrapped label); a chart value with no labelled line takes the nearest number-less title
above it in the same x-band as its row and the nearest axis label below as its column. The column comes from a
per-table-block model, not header-word presence: the header band is the nearest strong period/date/unit line above
the value (over earlier rows of the same table, extended through lower header rows such as "Audited"), the number
columns are the x-clusters of the values below it, and each header phrase is assigned to its column (a grouping row
with fewer phrases than columns splits where the lower row's period kind changes, e.g. year columns vs month-date
columns, else at the midpoint between phrases). A cell's column holds when every reader header word printed in the
band also appears in the value's own column stack, fails when those words match another column's stack (a value in
the quarter column given a nine-month header), and only where no header band is found falls back to the old presence
rule. `how` records the row source (`line`, `wrap`, `chart`).

Every output cell also carries `verdict`, which separates a reader error from a checker miss: `confirmed` (row and
column placed), `reader_error_row` (the value sits on a line that a confirmed cell or another reader names as a
different row; given only to a cell that could not be placed on its own label's line, since a placed cell holds its row by definition), `reader_error_column` (it sits under a different column's header stack), `checker_miss` (label and
value are on the page, nothing contradicts them, but the rules could not confirm) and `unplaced` (value or label not
on the page). `settled_by` keeps its old meaning: `script+position` (two or more readers, row confirmed), `position`
(one reader, row and column confirmed), `script` (two or more readers, label or value not locatable, e.g. no text
layer); otherwise empty with `conflict` (`row_elsewhere`, `column_elsewhere`, `two_labels_fit_line`,
`lone_unlocated`, `lone_column_unlocated`, `value_not_printed`). A dash or "nil" is an empty cell.
`unread_numbers.csv` lists numbers printed in a table column (numbers on two or more other lines under it) on a
labelled line that no reader gave: the recall gap. `run()` prints the verdict counts and `page_summary.csv` carries a
per-page `confirmed` count. Measured on the 30 dev pages only (never the frozen sets): run_dots_imggrid 1,900 output
cells, 1,624 located, confirmed share of located 94.6% before / 95.4% after (confirmed 1,550, reader_error_row 5,
reader_error_column 13, checker_miss 173, unplaced 159; how line 1,527 / wrap 24 / chart 73); run_ultra_text 1,395
cells, 1,025 located, 96.1% before / 93.5% after (confirmed 958, reader_error_row 25, reader_error_column 13,
checker_miss 212, unplaced 187; how line 937 / wrap 52 / chart 36). The old 95% was inflated by confirming on any
header word printed above; the checker_miss bucket now holds those cells instead of either confirming them or
calling them reader errors. A 40-cell seed-7 sample of changed cells (page_id, reader label, reader header, value,
printed line text, before/after) is `.tmp/t185_flipped.csv` in the T-185 worktree. Why: a text reader given the text
layer in reading order sees a results table column by column, so a blank cell shifts every later number one row
down, and two readers can make the same shift (IHCL p049: "Exceptional items 45271" where that cell is blank); a
vote cannot see it, word positions can. Test: `reality_engine/tests/test_v2_reference_geom.py` (spanning header,
three-line wrapped label, one-line wrap below, chart panel, and each verdict). Eagle at merge (grader 20261111T103725Z-58b66658): the chart rule no longer confirms a value whose own printed
line carries a row label (that value belongs to that row); the grouping-header split still falls back to the midpoint
when the lower header row's period kind does not change, a known weakness. Against Opus's hand-read truth on 7 unseen
frozen2 pages: confirmed-and-wrong 1 -> 0 (Dots, page image) and 59 -> 26 (Beam), checker misses 199 -> 174.

T-199 round 3 (13 Nov) adds two rules here. **Equal values.** `settle_page`/`place` claim each printed word
(`place(page, cell, taken)`): a cell of the same row under a different column (`col_key` of its header) takes the
next occurrence of its value on the line instead of the claimed word, so "Current ratio 1.23 ... 1.23" keeps both
cells; when no other occurrence exists it stays a loose unverified cell and is never merged into the first. The
blocking only applies between cells of the same label key. **Section.** `parse_grid` (and `_normalize_row`) carry
each row's heading, so every settled cell carries `section` (the reader's heading above the row) and
`label_repeated` (a label printed on two or more lines is two rows); both are appended to `reference_cells.csv`
after the bbox columns (T-199). Tests: `test_v2_reference_geom.py` 11 (equal values with and without a header
band, every settled-cell key present in `COLS`), `test_v2_reference_pages.py` 7 (the segment grid's four sections,
a table with none).

**Checker rebuild, round 1 (T-225, 18 Nov 2026, Eagle).** Measured with `truth_score` on the 30 hand-read frozen2
pages, split at random (seed 225) into a 15-page dev half that drives fixes and a 15-page frozen half scored only
(`D:/RealityEngine/t225_split/split.json`, frozen-half SHA-256 recorded there). Changes in `reference_geom.py`:
(1) `_DATE_TYPO` needs a 2- or 4-digit last group, so an Indian-grouped figure ("1,03,086") is no longer a date and
no longer starts a header band over the rows below it; (2) `_MONTH_YEAR` makes "Dec22", "Mar-23", "March2023" header
words; (3) `header_band` takes a header line only when its period word sits over the value's number columns, so a
wrapped label ending in "year" at the left is not a header; (4) number columns and the value band need a digit (a
"- Owner" dash is not a column); (5) a phrase wholly left of the number columns ("₹ Crores" over the labels) heads no
column; (6) a reader header naming a number printed nowhere in the band ("Mat 37,2020" copied from a misread layer)
confirms nothing; (7) `well_formed` / `layer_garbled`: a malformed value ("206,61", "4,7t186") is never confirmed
(`conflict = malformed_value`), and a page where 15%+ of 5+ figure tokens are malformed confirms nothing
(`garbled_layer`) until OCR words replace the layer. `page_words.quality` returns `jumbled` for such a layer, so the
store path and `page_route` send it to OCR. `truth_score` gains `--ocr-words <dir>` and `--words fallback|ocr|layer`
(fallback = layer unless missing or garbled), and drops a header level that is only a note reference ("(Refer note
2)") before matching columns; that last fix moved 22 right f017 cells out of "confirmed but wrong".
Results, Dots on the page image (`run_dots_imggrid`), right cells confirmed: dev 198/394 -> 372/426 (87.3%, wrong
confirmed 22 -> 0; the 22 were the scorer's note-reference fault); frozen 369/773 -> 501/773 (64.8%, wrong 0). Beam
on the text layer: dev wrong confirmed 24 -> 0, frozen 6 -> 7. Disclosure: frozen totals (never cells) were read about
ten times during the round, and page-level malformed-figure rates were looked at on all 30 pages; the 15% threshold
sits between the dev pages' 4% and 44%. A tie rule (confirm only when no other column fits) was tried and dropped: on
the 60 unlabelled dev reference pages it removed 310 of 1,889 confirmations, mostly right ones, because the column
model merges columns and borrows phrases (title lines inside the band, S.No/Note columns). Open: the column model
itself (dev and frozen gap 87% vs 65%), measured next on the 60-page set by reading flips, not on the frozen half.
Tests: `test_v2_reference_geom.py` (+7), `test_v2_truth_score.py` (+1).
Round 1b (same day): `GARBLED_MIN_FIGURES` 5 -> 20 and `well_formed` drops a glued unit ("₹2.40crore") - the first gate flagged two clean dev reference pages (IHCL p049 on 1 odd token of 5; POWERGRID p005 on glued units). Word headers: where the band test cannot decide, `word_header_state` reads the words printed over the value's own number column above its top data row and matches the reader's lowest header level ("No. of shares", "Amount", "Total other equity", "9M FY20^"); a rival number on the same line whose column carries the same words makes it undecided. On the 60 unlabelled dev reference pages (Dots image runs) confirmed cells 1,889 -> 2,157 of 2,891; the 31 word-header flips were each read against the page layout and are right. Dev truth half: 380/426 right Dots cells confirmed (89.2%), 0 wrong.
Round 1c: `settle_page(..., alt_words=)` takes the page's OCR word boxes; a cell left `value_not_printed` or `lone_unlocated` on a clean-enough layer (a scan layer printing "(359,72)" for 359.72) is placed again on the OCR words and confirmed only when they place its row AND column (`how = ocr`). `page_reader.read_page` passes the stored OCR words when the checker reads the text layer; `truth_score` passes `--ocr-words` pages. Dev truth half: 384/426 (90.1%), 0 wrong.
Round 2 (independent review agy 20261118T155709Z-739f82b1, Hydrogen high, verdict "fix first", 10 defects; its failing inputs are now tests): `_DATE_TYPO` checks day 1-31 / month 1-12 ("45,67,89" is no date); `_MONTH_YEAR` takes ’ and / and counts as a period word and a date kind (a "Mar'23 | Dec22" header now forms a band, and a group row with no period word right above the band - "Consolidated | Standalone" - joins it, so a reader's group name is checked); `well_formed` takes "(12.9%)", "(12.5x)", em/en dash and unicode minus, currency anywhere, footnote marks, braces; `_figure_token` skips clause numbers (2.1.1), YYYY.MM.DD dates and ranges and counts a misread first digit ("l,234.56"); an unconfirmed garbled or malformed cell gets `verdict = unplaced`. `column_state`: a band test that finds a reader number the band never prints returns "blocked" and nothing may confirm it; where the band test is undecided, the word-header test may only CONFIRM (never call a reader error). Word headers are rebuilt: `_word_columns` clusters the number columns of the whole table block, assigns each header PHRASE (split at a gap or where neighbouring words sit nearer different columns) to the nearest column, reads up to ten header lines to a blank gap, stops only at a figure printed over the value's own column, and every column of the block is a rival; `word_header_state` needs the reader's lowest level (single letters and digits count: "Segment B", "Tier 2"), refuses when a reader number is not over the column or an upper level sits over another column; with no band, the old presence rule runs only when the table prints no word headers. `_header_phrases` splits "Q3 FY21  Q3 FY20^" into two phrases. truth_score: `_NOTE_REF` strips only a bracketed "(Refer note 2)" or "refer/see note N" with a 1-3 digit number ("2024 > Note 3" vs "Note 2" no longer scores right); `checker_words` uses `page_words.quality` like `words_for` and survives a bad OCR file; `quality(..., check_figures=False)` for OCR words so a page is never sent to OCR twice. Dev truth half: 378/426 (88.7%), 0 wrong; dev reference pages 2,114 confirmed (round 1b's 2,157 included the paths the review showed can confirm wrong cells). Known: on band pages with a broken column model (merged "Q3 FY20^ | YoY" columns, p028; a split "31 | March 2022", p005) right cells stay unconfirmed.
Round 3 (review round 2, agy 20261118T161741Z-92d10f2d: real pages 87/87 new confirmations right, but 5 synthetic wrong-confirm paths; each is now a test): a grouping row snaps to a period-kind change only within half a column step of the phrases' midpoint; a header phrase restarts only once complete (a sub-period AND a year: "Q3 FY21 | Q3 FY20^", "2024 Q1 | 2023 Q1"); word-header phrases merge only where words overlap or sit nearest the same column, and a phrase over no column heads both neighbours (so decides neither); a column runs past up to three figure-less lines; from an undecided band the word test confirms only when every reader word printed in the band is in the value's own word stack; the OCR second look skips a row+value already confirmed elsewhere and an empty OCR file is no second look; a comma date needs a 4-digit year ("12,03,22" is no date); an empty-cell dash right of the label widens the value band and counts toward its column. Dev truth half 384/426 (90.1%), 0 wrong; dev reference pages 2,130.
Round 4 (review round 3, agy 20261118T162632Z-d592e3d2: 26/26 new real-page confirmations right, 6 synthetic wrong-confirm paths; each is now a test): a grouping row snaps to a period-kind change only when the range holds exactly ONE change (years then dates); `_is_year_part` never takes a bare day number ("31 Mar"); a phrase between columns heads both neighbours only when no sibling phrase on its line sits over either (a shifted "Standalone  Consolidated" heads neither, and its words count as a rival group); header and word-header phrases split where words touch across a column change; a column ends at a blank gap or at a figure-less line printing words over two or more of the value line's columns (or with no label word): a one-column labelled sub-row is passed; an empty-cell mark counts toward the figure column it sits in but never widens or bridges columns. Dev truth half 384/426, 0 wrong; dev reference pages 2,137.
Round 5 (review round 4, agy 20261118T163526Z-72b4b21b: 2 WRONG cells confirmed on real page p023 - a reader copied the section heading "Expected commissioning : FY27" onto each hospital row and the wrap rule joined that heading to rows whose own line prints "Gurgaon, NCR"): `row_wrap` now refuses when the value's own line prints a label the reader's label does not contain. A grouping row snaps to its single kind change only when no group phrase is printed (within a quarter of the narrowest column gap) over a column the snap would hand to the other group. Header-row coverage in `_num_column` is judged against the table's columns on nearby lines. A bracketed token ("(3M)") never restarts a phrase. A between-column phrase heads neither neighbour whenever its line prints another phrase. A group label left of the columns is a rival only when the value's own column prints a group label of its own (a table title beside "Percent" is not). Dev truth half 384/426, 0 wrong; dev reference pages 2,139 (p023's two wrong cells no longer confirmed; 6 p056 cells lost to the stricter wrap rule).

**Title lines (T-225 round 6, 18 Nov 2026, Eagle, after merge).** Found on real data, not by review: HY4 Flash on held store c09 labelled GAYAPROJ's 30.09.2025 comparative column "30.09.2026", and the checker verified it, because the page title "... HALF-YEAR ENDED 30th SEPTEMBER, 2026" sat inside the header band and its "30"/"2026" landed in that column's stack (40 of 48 period-checkable verified HY4 cells in the wrong quarter). `Page.title_line` (a run of four or more letter words, or a company/CIN/office/statement/results word) now keeps such lines out of column stacks and out of the band tokens. After: HY4 c09 0 of 8 checkable wrong, Dots c09 0 of 387; dev truth half 386/426, 0 wrong; dev reference pages 2,135. Test: `test_page_title_date_never_heads_a_column`. Lesson: judge every new reader's verified cells against XBRL periods before trusting the checker on it.
Round 7 (review round 6, agy 20261118T173705Z-b2e30940: the first `title_line` dropped real headers - "For the quarter ended | For the year ended", "Standalone Results | Consolidated Results", p057's "SI. Particulars Quarter Quarter ..." - and so lost right cells and confirmed wrong group columns): a title is now only a CIN/registered line, or a line whose longest phrase has 5+ words and spans 85% of the table's figure columns (figures right of each row label, so serial numbers do not widen the table), or runs in from the label area over half of them; a line starting with Particulars/S.No./Sl./SI./No. or repeating a period word is never a title. After: HY4 c09 0 of 8 checkable wrong, Dots c09 0 of 387; dev truth 384/426, 0 wrong; dev reference pages 2,139.
Round 8 (review round 7, agy 20261118T174950Z-f3c64eb4: round 6 regressions fixed, 3 paths left): a title sentence that repeats "ended" ("... QUARTER ENDED 30.09.2026 AND YEAR ENDED ...") stays a title (the repeated-period exemption needs no sentence word: and/of/statement/results/financial/audited); a line repeating a content word is a group row, and a header phrase splits where a repeated content word shows two headers run together ("Standalone Financial Results  Consolidated Financial Results"); the title span uses figures right of each row's LEFT label, and no figures under a line means no title. KNOWN GAP (review 4.2): a group header over a non-figure Unit column heads no column, so a reader's words for it are ignored; refusing printed-but-unheaded words cost 72 right cells on the dev reference pages, so it stays documented. Dev truth half 386/426, 0 wrong; dev reference pages 2,139; c09 HY4 0/8 and Dots 0/387 wrong quarter.
OPEN after round 8 (dsh review 20261118T181459Z-0d7360da, DeepSeek, verdict fix; real c09 page and the 60 dev pages unchanged and clean): a caption phrase printed over several columns ("Q2 FY27 Highlights", "Half Year Ended 30.09.2026", a two-line sub-table caption) is assigned to every column, so its period can confirm a wrong column; and the repeated-word split cuts one word late on shifted headers. Both are tests marked xfail(strict) in `test_v2_reference_geom.py`. Tried and reverted (19 Nov): blocking a digit token a column holds only through a shared phrase when another column prints it (-84 to -287 right cells: spurious Note/label columns make true headers look shared), and cutting at the repeat (-21). The fix needs the column model reworked (real column x-ranges, no borrowed phrases) first. The reviewer also notes the 60 dev pages contain no such captions, so they cannot see this class: add held-store pages with short deck titles to the truth set.

XBRL line-item judge (T-225, 19 Nov 2026, Wolf). `reality_engine/v2/cell_judge.py` replaces the value-only judge (`.tmp/t225/resettle_c09.py`, which looked a value up across every XBRL fact, so a coincidence on another line raised a false alarm and a right value under a wrong label passed). For one page cell it maps the row label (leaf, then last two levels) to the canonical line with `comparatives.match_line` (`pilot3/lexicon/results_lines.yaml`, the names `fin_quarter_xbrl` uses), reads the period end and the period type from the column header, the basis from the table title and the unit from the cell (per-share lines in rupees), and compares with every XBRL row for that (period end, basis, line): `agree`, `disagree` (`elsewhere` names the XBRL lines the value does match; `near_miss` within 2%, mostly EPS restatement or rounding) or `no_xbrl_line` with a reason (`segment_table`, `label_unmapped`, `not_quarter_column`, `period_type_unprinted`, `no_period_date`, `not_a_number`, `no_xbrl_row`). A header with no period type ("30.09.2025 (Unaudited)" under a dropped "Half year ended" level) only agrees, never disagrees. Per printed column, a disagreement with two or more agreeing cells beside it is a `cell` alarm (that row is wrong); a column with no agreement and three or more disagreements is a `column` alarm (column period misread, or the store's XBRL quarter is not this filing's). Run: `python -m reality_engine.v2.cell_judge --read <read_*.db> --store <store.db> [--status verified|all] [--out x.csv]`. First run, verified cells of `D:/RealityEngine/t225_blend` (agree / disagree / cell alarms / column alarms): c09 Dots 189/9/6/0, HY4 10/108/12/91 (GAYAPROJ Q3FY26 XBRL differs from the printed page on every line); c31 Dots 325/2/2/0, HY4 65/42/2/38 (HY4 put the H1 figures under "Quarter ended 30 June 2024": 75,300 = 34,796 + 40,504); c61 Dots 665/41/19/0, HY4 22/3/1/0; c87 Dots 241/115/22/39, HY4 219/112/24/39; c88 Dots 152/25/15/3, HY4 9/2/2/0. Tests: `reality_engine/tests/test_v2_cell_judge.py`.

Year, half-year and balance-sheet columns (T-225, 19 Nov 2026, Wolf, cell_judge v2). Year and half-year columns of a P&L or cash-flow table are judged against `fin_annual_line` facts (`source_table='facts'`, period_type FY / H1) and balance-sheet date columns against its BS rows. `column_kind` gives quarter / nine / half / year / as_at / unprinted; a bare date takes its kind from a title that names one kind only ("Statement of Profit and Loss for the year ended", "Balance Sheet", "Statement of Assets & Liabilities"); nine-month columns are never judged. Statement by table: a balance-sheet title or an "As at" column uses a whole-label balance-sheet dictionary (`bs_lines`; a label whose current / non-current block is not printed is judged against both lines); a cash-flow title uses the R-025 dictionary `ar_statements.LINES` plus borrowing, lease and cash-generated lines (`cf_line`; an operating adjustment such as "(Profit)/loss on sale of PPE" never names an investing line); other tables use the P&L lexicon. Tables of other entities (Form AOC-1 subsidiaries, associates, joint ventures) are skipped. New disagreement reason `decimal_lost`: the figure agrees once a lost decimal point is put back (HY4 on OCR pages: c13 28 cells, "897592" for 8,975.92; c15 "14277" for 1,427.7). An unprinted period type is tried against quarter, half and year facts and may only agree. Run on 26 reads (t225_haiku c11-c18, t225_blend c09 c31 c61 c87 c88): judged cells rose, for example c17 Haiku 113 to 370 and c09 Dots 198 to 524; FY disagreements cluster where the store's annual XBRL differs from the printed statement (c12 EPS 17.81 printed vs 27.68 XBRL, c87 consolidated FY about 1% apart, c18 other equity 7,586.64 vs 10,086.6 lakh on both the balance sheet and its note).

Misplaced columns (T-225, 19 Nov 2026, Wolf, cell_judge v3). A disagreeing cell's `elsewhere` now searches every held period, not only its own: same-period lines stay `basis:line`, other periods are `KEY:period_end:basis:line` (up to `ELSEWHERE_MAX` = 5, the cell's own line first; per-share and money lines never match each other). A figure that is the cell's own line in another period gets reason `other_period`: the column was misplaced. Found on c19 BODALCHEM p12 (HY4, checker round 10k): 4,202.01 Rs mn verified under "Quarter Ended 30.06.2025" is the standalone Q 30.06.2024 revenue, and 17,232.52 under "Quarter Ended 31.03.2025" is FY25 revenue; 32 such cells on that read. `printed` shows the figure at the scale that matched (or the one nearest the XBRL row), not the first scale tried. v3.1: a zero figure, and a zero XBRL fact, never name a line or period (c87 "0.00" tax was called other_period); a running cash-flow subtotal ("Cash flow after investing activities") maps to no line (c13 p8).
**Silver labels (T-225, 19 Nov 2026).** `reality_engine/v2/silver_score.py` (tests `reality_engine/tests/test_v2_silver_score.py`) measures the page-figure checker at scale across separate reader SQLite stores (`read_dots.db`, `read_hy4.db`, `read_haiku.db`, `read_longcat.db`, `read_beam.db`, opened read-only) without hand-reading every page. A cell is **silver** when two or more distinct readers agree on `(doc_key, page, _norm_value(value_text))`, row label (token Jaccard >= 0.6 or subset containment with >= 2 tokens), and column header (`_header_tokens` set equality, else Jaccard >= 0.6); another reader giving a different value at a silver label+header is `silver_wrong` (disagreements without a silver cluster are `disputed`). CLI:
`python -m reality_engine.v2.silver_score --dirs <store_dir> [...] --out <csv> [--json <file>]`
prints a `store x tag` summary (recall proxy `verified / silver`, `wrong_verified` on `silver_wrong`, and top 15 conflict reasons on unverified silver cells) and writes per-cell rows. Because silver labels are biased toward easy cells where two readers already agree, the silver recall proxy never replaces the frozen hand-read score; `wrong_verified` on `silver_wrong` must stay **0** (on the initial `c87`/`c09`/`c31` blend stores, `wrong_verified` surfaced `c09` HY4 column-shifted rows and `c31` HY4 truncated negatives verified by the checker).

**Layout input for readers (T-180, 11 Nov 2026, Eagle).** `reality_engine/v2/page_layout.py` renders word boxes as
fixed-width text, one output line per printed line with horizontal position kept (`python -m
reality_engine.v2.page_layout <one-page.pdf>`; it writes UTF-8 so a page's rupee sign does not crash a cp1252 console).
`reference_pages transcribe --input layout|layout_image --pdf-pages <dir>` sends that text (plus the page image for
`layout_image`, or the image alone when the page has no text layer) with a note that a blank in a column is an empty
cell. The same renderer takes OCR word boxes, so text-layer and image-only pages reach a reader the same way:
`--ocr-words <dir>` reads `<dir>/<page_id>.json` (`[x0, y0, x1, y1, text, conf]` in PDF points, as
`reality_engine.pilot3.hp_ocr fetch --words-out` writes them) instead of the PDF text layer, so Dots-on-OCR-text and
Dots-on-text-layer run the same prompt over the same pages (T-188).

**Frozen2 OCR arms (T-188, 11 Nov 2026, Eagle).** `python -m reality_engine.pilot3.hp_ocr plan --pdf-dir <dir>` plans
one page per single-page PDF (`page_id` = the stem) through the same `run`/`cleanup`, and `fetch --words-out <dir>`
writes the word boxes instead of a database. Measured on the 30 frozen2 pages: 30/30 pages read, 0 failed, 8,252 word
boxes, 1654 number tokens (34 under 0.9 confidence), 139 pages/min of recognition (101 pages/min including the 300 DPI
render), 27 s end to end with the 10 MB of PDFs copied; `cleanup` left no package, certificate, task or copy. Dots grid
on the PDF text layer: 27/30 pages with rows, 1,416 rows, 19.3 s/page; on the TextRecognizer layout: 26/30 pages,
1,398 rows, 20.6 s/page; both 0 errors after re-running transient 502/400 replies. All 30 pages do have a text layer;
OCR finds more number tokens on 8 (`ocr_vs_layer.csv`). Report: `D:/RealityEngine/v2/reference_pages_frozen2/T188_REPORT.md`;
scoring against the hand-read truth is Opus's step.

**Grid output (`--format grid`, 11 Nov 2026, Eagle).** The cell-per-JSON-line reply costs about 35 output tokens a
cell and every free reader stops at its 8,000-token cap: on wide results pages all three readers ended mid-table
(IHCL p049: 82-93 cells of about 230; Bharti p046: about 155 of about 400). `GRID_PROMPT` asks for `TABLE:`, `UNIT:`,
`COLUMNS: h1 | h2 | ...` and one line per printed row (`label | v1 | v2 | ...`, an empty field for a blank cell);
`parse_grid` turns it back into cells (a COLUMNS list one longer than the row, i.e. naming the label column, drops its
first entry; a field without a digit is not a figure; a row whose first field has no letters takes the label printed on
the line above). Trial on p046 and p049, three readers, layout input: 401 and 229 cells each, 2,100-3,800 output
tokens, 14-68 s a page; position-verified 364-365 of 401 and 199-200 of 229; numbers left unread fell from 292 to 90
(p046) and 158 to 23 (p049). Dots ignores the grid instruction under the cell prompt only; under `GRID_PROMPT` it
complies. When two readers place the same printed word, `reference_geom` takes the column name from a reader whose
column check passed. A row label ending in a footnote digit ("EBITDA 1") also matches without it.

**Word boxes for every page (T-182, 11 Nov 2026, Eagle).** `reality_engine/v2/page_words.py` is the single input of
the layout renderer and the position check: `pdf_words(pdf_path, page_no)` turns the PDF text layer upright for any
page of a multi-page PDF (same logic as `reference_geom.page_words`, now a one-line delegate), `ocr_words(ocr_dbs,
doc_key, page_no)` reads `ocr_page` rows by method priority (`ocr_textrec`, `ocr_rapid`, then the T-242 fill's
`ocr_nemotron_vl` and `ocr_deepseek_flash_vl`) and parses `words_json` into
`(x0, y0, x1, y1, text)` tuples, `quality(words)` returns `("none", reason)` under 20 non-space characters,
`("jumbled", reason)` when the vowel-less 4+ letter word share exceeds 0.3, words longer than 25 characters exceed
0.2, or single-character words exceed 0.6 (thresholds are named constants pending T-175 tuning), else `("ok", "")`,
and `words_for(store_db, doc_key, page_no, ocr_dbs=())` tries the text layer first and falls back to OCR when its
quality is not `ok`. `PageWords(source, words, quality, reason)` carries the verdict; `source` is `"none"` when no
words exist. CLI: `python -m reality_engine.v2.page_words survey --store <db> [--ocr-db <db> ...] --out <csv>` (one
row per document with `text_pages`/`ocr_pages`/`none_pages` from `doc_page.method`, no PDFs opened) and `show
--store <db> --doc-key <k> --page <n>` (prints source, quality and `page_layout.layout_text`). Test:
`reality_engine/tests/test_v2_page_words.py`.

**Scoring reader runs (T-180, 11 Nov 2026, Eagle).** `reality_engine/v2/reader_score.py` (script only, no model call)
turns finished transcription runs into one row per reader+input from the position-settled reference cells:
`python -m reality_engine.v2.reader_score --pages <pages.csv> --pdf-pages <dir> --runs <dir>... [--pair a b]...
--out <xlsx>` writes sheets `readers` (one row per run x split: dev/frozen/all), `by_type` (per doc type) and `pages`
(run, page, rows, verified, recall, unread), plus a CSV of the readers sheet beside the XLSX. Recall = reference cells
(printed words that a position check settles over all runs) on which one of the run's own verified cells sits, divided
by the reference words on the pages the run covered; matching is by word position, so label and header spelling do not
matter and a word counts once (Eagle at merge; the first version matched on label and column text and undercounted); precision_verified = verified cells (settled_by position) divided
by located cells. It also reports pages_done, pages_with_error, rows given, unread numbers, mean seconds per page and
tokens from `transcribe_log.csv`, and pair consistency (share of one run's verified cells that the other also gives) for
each `--pair`.

**Production page reader (T-183, 11 Nov 2026).** `reality_engine/v2/page_reader.py` reads every table page of a store's
documents into `page_read`/`page_cell` (WAL SQLite, created if absent): `select_pages(store_db, symbols=None,
doc_types=("deck","results","annual_report"), limit=None)` picks candidate pages from `doc_page` whose stored text has
at least 8 number tokens (regex, cheap) or whose `method='needs_ocr'` (OCR words may exist), ordered by `doc_key`,
`page`; T-189 (section 15) put `route_page` in front of the reader: only a `table_or_chart` page is read, a page with no
figures is logged `no_figures`, an unusable text layer `no_words` and any other page `no_table`, with no model call;
`is_table_page(words)` is the table test the route uses (true when at least 2 printed lines carry a label and 2+
numbers, or the page has 12+ number words); `read_page(...)` gets
words via `page_words.words_for`, returns `no_words` (reason kept) when quality is not ok and no OCR words exist, builds
layout text, sends the page image too (rendered from the PDF via `raw_store`, as `reference_pages` does) when more than
half the number words sit on lines with no label, or for every routed page under `--input image` (T-189), calls a FREE
reader (refused otherwise) with `GRID_PROMPT` +
`LAYOUT_NOTE` + layout + `>>>`, parses with `parse_grid` (falling back to `_parse_rows`), normalises, and
`settle_page([rows], words)`; a second pass runs when unread >= 5, re-asking once with the distinct unread
`line_text` values plus the layout text, adding rows and re-settling, with `pass=2` recorded. Output:
`page_read(doc_key, page, symbol, doc_type, known_at, word_source, quality, reason, status in
{read,no_table,no_figures,no_words,error}, reader, input in {layout,layout_image,image,image_layout}, passes, seconds,
in_tok, out_tok, rows, cells, verified, unread, error, read_at, PRIMARY KEY(doc_key,page,reader))` and `page_cell(doc_key,
page, symbol, known_at, reader, table_title, row_label, col_header, value_text, unit_text, status ('verified' when
settled_by is position / script+position, 'unverified' otherwise, 'quarantined' when the value's digits occur nowhere on
the page - T-189; never served), conflict, x0, y0, x1, y1)`. `row_label` carries the heading above the row as
`<section> > <label>` when the label starts with a printed list marker ("(a)", "i.", "1.", "a)") or the same label is
printed on two lines; every other label is stored as printed (T-199 round 3). A page already present in `page_read` for that reader is
skipped (resume);
`--workers N` (default 3) runs under `concurrent.futures` with one writer (main thread) committing results and up to 3
tries (10 s, 30 s backoff) on a model error before status `error`. CLI:
`python -m reality_engine.v2.page_reader --store <db> [--ocr-db <db> ...] (--out <db> | --into-store) [--routes <csv>]
[--input layout|image] [--symbols A,B] [--doc-types deck,results] [--limit N] [--reader <MODELS name>] [--workers 3]`.
Test:
`reality_engine/tests/test_v2_page_reader.py`. Eagle at merge (11 Nov): each page is written and committed as it finishes (one writer), a rerun retries pages
whose status is `error`, three free-model quota refusals in a row (HTTP 429 / usage limit) cancel the remaining pages,
and each invocation writes one `page_reader` row to the run ledger (pages, errors, cells, verified, unread, tokens). After the read-only grade (20261111T085743Z-ec6c70f6): a cancelled page is skipped, a failed second pass keeps the
first pass and records its error, a chart page without an image adds that to the word-source reason, `page_cell`
keeps the reader's table title (`reference_vote.cells_of` and `reference_geom` now carry `table`), and a page needs 4
number tokens (was 8) to reach `is_table_page`.

## 13. Completeness report (T-177, 11 Nov 2026)

`reality_engine/v2/completeness.py` answers, page by page and with no model call, how much of what a page prints
reached the store. It is the check that the precision samples cannot be: T-132 round 11 dropped a whole column on
two-level-header tables while a replay test still passed because only old cells were compared; the page's number
coverage falls at once. Test: `reality_engine/tests/test_v2_completeness.py`.

```bash
python -m reality_engine.v2.completeness run --store <pilot3.db> [<pilot3.db> ...] [--cells <v2 root>] \
    --out <dir> [--symbols A,B] [--types deck,results,annual_report]
python -m reality_engine.v2.completeness gate --prev <page_coverage.csv> --new <page_coverage.csv> [--tolerance 0.02]
python -m reality_engine.v2.completeness calibrate --coverage <page_coverage.csv> \
    --reference <reference_cells.csv> --pages <pages.csv> --split dev
```

`--store` takes one or more stores, opened read-only through `reality_engine.db.readonly.connect_ro`; every query is
per document or over one explicit `doc_key` list. `--cells` is a `<out>/company/<ISIN>.db` cell-store root
(section 10). `run` writes `page_coverage.csv` and the sidecar `completeness.db`, replacing `page_coverage` rows for
the stores in the run; the summary prints pages, unread pages, and median and 10th-percentile `number_coverage` per
doc type.

One row per `(store, doc_key, page)`:

| column | meaning |
|---|---|
| `store, symbol, doc_key, sha256, doc_type, page` | the page's identity |
| `unread` | 1 when there is no `doc_page` row, or its text is empty or under 30 characters; counted, never scored |
| `numbers_printed` | distinct value-numbers in the page text (rules below) |
| `numbers_stored` | of those, how many appear as a value in a stored row that cites this document and page |
| `number_coverage` | `numbers_stored / numbers_printed` (empty when the page prints none) |
| `grid_rows, grid_cols, grid_cells_printed` | printed table grid from the PDF's word boxes: runs of two or more consecutive rows each with two or more figures aligned to the same right-edge column anchors, summed over the page's grids |
| `grid_cells_stored` | v2 `table_cell` rows on the page carrying a value |
| `grid_coverage` | `min(1, grid_cells_stored / grid_cells_printed)`; empty when the PDF is missing, the page has no printed grid, or `--cells` does not cover the document |
| `cells_built` | 1 when the document is present in the `--cells` store |
| `sums_checked, sums_closed` | arithmetic closure of stored rows (rules below) |
| `sources` | the tables whose stored values matched a printed value, `+`-joined |
| `stored_values` | the sorted `\|`-joined stored magnitudes the page was scored against (lets `calibrate` work from the CSV alone) |

**Number words, scale words and exclusions.** A printed figure is a value after number words are converted
("twenty-five" -> 25) and a scale word printed right after it is applied ("25 crore" gives the magnitudes 25 and
250,000,000, because the store keeps either the printed magnitude or base units). Scale words: thousand 1e3,
lakh/lac 1e5, crore/cr 1e7, million/mn 1e6, billion/bn 1e9. A number word counts only when a scale word, `%`,
`percent`, `bps` or a physical unit follows it ("one of the largest" is prose). A printed figure is **not** counted
when it is: a date or period (`31.03.2026`, `31/03/26`, `31 March 2026`, `March 31, 2026`, `Mar-25`, `Mar'24`,
`Q2FY27`, `H1 FY27`, `9M 25-26`, `FY2025-26`, `2025-26`); a year standing alone (1900-2100 integer); a page number
(`Page 7`, `Page 7 of 9`, `7 of 9`, a whole line that is the page's own folio); a note or serial number (a
line-leading 1-2 digit row number before a word: `1. Revenue`, `12) Other`; a number named beside `Note`, `Notes`,
`Sr. No.`, `Sl. No.`, `S. No.`, `Clause`, `Section`, `Annexure`, `Schedule`, `Chapter`); a footnote mark (`(1)`,
`(12)` glued to a word); below 1; or a bare year (the `keep` rule of `reality_engine/scripts/extract_deck_figures.py`,
reused by import). A figure printed twice is one printed value.

**Stored values.** Every table that carries both `doc_key` and `page` is discovered from the schema, not assumed: on
p20/u8/q12 that is `kpi_series`, `fin_quarter_printed`, `fin_annual_line`, `guidance`, `transcript_statement`,
`rating_event`, `related_party_txn` and `concentration`; `*_input` tables are extraction inputs and a statement's prose
`quote` is not a value. A row contributes its numeric value columns, the value divided by its printed scale (the
store keeps base units in `fin_*` and printed magnitude with a `unit`/`scale` pair in `kpi_series`), and numbers
parsed from its own printed token (`raw_token`/`raw_value`/`value_text`). With `--cells`, `table_cell` contributes its
`value`, `value/scale` and `value_text`. Numbers are matched as positive magnitudes rounded to 2 decimals.

**Sums.** For a stored `table_cell` whose row label starts with `Total`, `Sub-total` or `Net` (case-insensitive), the
stored cells above it in the same table and column - down to the previous total-labelled row - are added and compared
with it; checked only when the total and at least two parts are stored, closed when within `max(0.5, 0.5% of total)`
(the reference pages' `sums_ok` tolerance). Sections are not modelled, so a total whose parts span a section heading
or a `Less:` row reads as not closed: the closed share is a lower bound.

**Gate.** Pages are keyed by `(store, doc_key, page)`. Exit 1 and list the page when `number_coverage` or
`grid_coverage` falls by more than `--tolerance` (absolute, default 0.02), when a page goes from scored to `unread`,
or when a page in the previous report is missing from the new one; exit 0 otherwise. Pages only in the new report are
counted and never fail. This is the check that catches a dropped column.

**Calibration.** Joins the coverage CSV to `pages.csv` by `(sha256, page)` for the chosen split only; `frozen` is
refused and never read. Reference recall is the share of the page's reference cells whose normalised value is in
`stored_values`. Prints the per-page table, the Pearson correlation of `number_coverage` against recall (and of
`grid_coverage` where measurable), and the 0.8 disagreement counts: hits = coverage < 0.8 and recall < 0.8, misses =
coverage >= 0.8 and recall < 0.8, false alarms = coverage < 0.8 and recall >= 0.8. Writes
`<coverage dir>/calibration_<split>.csv`.

**Measured 11 Nov 2026.** `run` over p20 with its cell store (`--store D:/RealityEngine/p20/p20new.db --cells
D:/RealityEngine/v2/p20_r10`): 27,717 pages, 1,339 unread (4.8%), 26,378 scored, **219.8 s (7.9 s per 1,000 pages)**.
Median `number_coverage` is 0.000 and p10 0.000 for every doc type, because most scored pages were never extracted:
2,603 of the 26,378 scored pages (9.9%) hold any stored value and only 4,929 pages belong to the 159 documents of the
p20_r10 cell store. Among pages with a stored value: deck 781 pages, median 0.250; results 1,459, median 0.477;
annual report 363, median 0.063. Grid was measurable on 7,263 pages and scored on the 1,303 pages that have both a
printed grid and a cell store (median `grid_coverage` 0.894, p10 0.000). Sums: 2,157 checked, 561 closed (26.0%).
`gate` on that report against itself: 0 regressions, exit 0. The test's dropped-column fixture exits 1.

Calibration on the dev split (19 p20 pages, and 11 q12 pages in a separate run restricted to the five q12 companies
that hold them; the q12 run has no cell store, so its coverage comes from the pilot3 fact tables only):

| run | dev pages in report | scored | number_coverage vs recall (Pearson) | grid_coverage vs recall | hits / misses / false alarms |
|---|---|---|---|---|---|
| p20 + p20_r10 cells | 19 | 18 | 0.993 | 0.955 over 4 pages | 16 / 0 / 1 |
| q12, no cells | 11 | 11 | 1.000 | - | 11 / 0 / 0 |

The one false alarm is `p049` (coverage 0.782, recall 0.959); of the 13 pages with recall 0, 12 also have coverage 0
and the thirteenth (`p046`) has 0.005.
q12's `run` took 40.3 s for 19,421 pages (2.1 s per 1,000). u8 has no cell store, so the ticket's p20 fallback was
used for the live run above; a u8 `run` without `--cells` measured 15,335 pages, 832 unread (5.4%), 14,503 scored in
**164.2 s (10.7 s per 1,000 pages)**. The median number coverage is 0.000 for every doc type on u8 too (the same
never-extracted-page effect); its calibration is not computable because all 13 u8 reference pages are in the frozen
split.

Limitations. `fin_annual_line` rows read from `ar_facts.db` carry that store's document id, not the pilot3
`doc_key` (`doc_alias` is empty in p20 and u8), so only 83 of its 233 distinct document keys join and annual-report
coverage is a floor. A page whose PDF is missing on disk (147 of the 542 deck/results/annual-report documents of p20)
has empty grid columns, never zero. Prose figures count as printed, so coverage sits below a table-only recall
measurement. Cross-source XBRL agreement (design item 4 in `tasks/FABLE_TESTS_2026-11-10.md`) is not part of this
report.

Test runtime: `python -m pytest -p no:cacheprovider reality_engine/tests/test_v2_completeness.py -q` -> 4 passed in
0.78 s. The module overrides the builtin `tmp_path` fixture (a plainly created directory under
`tempfile.gettempdir()`), because this sandbox's `.tmp` holds the ACL-locked `pytest-of-SYSTEM` and a `mkdtemp`
directory there is created with an ACL that denies the test's own writes. Typecheck: basedpyright 0 errors on the
module and its test.

## 14. Local readers on the laptop GPU (T-188, 11 Nov 2026)

`reality_engine/v2/local_reader.py` runs three small open vision models under `llama-server` (llama.cpp) on the MSI's
GTX 1050 Ti and writes their page reads in the same run format as every other reader: `<page_id>.raw.txt` (the model's
own reply), `<page_id>.rows.json` (`table, row_label, section, col_header, value, unit`; `section` is the heading
above the row, empty when the converter names none), `run_log.csv`
(`page_id, seconds, prompt_tokens, output_tokens, error`), plus `server.log` and `run_meta.json` (weights, prompts,
backend evidence lines, VRAM peak; the LightOnOCR run predates the `prompts`/`max_tokens` keys and records `prompt`
alone). Test: `reality_engine/tests/test_v2_local_reader.py`.

```bash
python -m reality_engine.v2.local_reader models
python -m reality_engine.v2.local_reader run --model paddlevl --pages <pages.csv> --pdf-pages <dir> --out <run dir> \
    [--split dev] [--only p001,p002] [--bin D:/RealityEngine/tools/llamacpp/cuda12.4] [--prompt <override>]
python -m reality_engine.v2.local_reader convert <page.raw.txt>     # converter only, no GPU
python -m reality_engine.v2.local_reader reconvert <run dir>        # rewrite rows.json from the saved replies
```

**Weights and prompts.** Q8_0 GGUF + the repo's own mmproj for each (repos, sizes and SHA-256 in
`D:/RealityEngine/models/MODELS.md`, 4.18 GB total): `PaddleOCR-VL-1.6` (`PaddlePaddle/PaddleOCR-VL-1.6-GGUF`),
`GLM-OCR` (`ggml-org/GLM-OCR-GGUF`), `LightOnOCR-3-0.8B` (`prithivMLmods/LightOnOCR-3-0.8B-GGUF`). Each model is asked
with its own card's task prompt, and `prompts` is a list tried in order until the converter finds cells:
PaddleOCR-VL `Table Recognition:` then `Chart Recognition:` (OTSL), GLM-OCR `Table Recognition:` (HTML), LightOnOCR-3
the empty prompt of its card (full-page markdown/HTML). All three are region models: the PaddleX / GLM-OCR SDK layout
pass (PP-DocLayoutV3) has no llama.cpp equivalent, so a whole page is one image.

**Backend.** llama.cpp release **b12284**, Windows CUDA builds only: the **13.5** zip + cudart dies on Pascal
(`ggml-cuda.cu:113: CUDA error`, exit `0xC0000409`), the **12.4** zip works - `using device CUDA0 (NVIDIA GeForce GTX
1050 Ti)`, `offloading 19/19 layers to GPU`, `mtmd_backends: using CUDA0 backend`, `-lv 4` keeps those lines in
`server.log`. Vulkan x64 is kept as a backup and not used. Server: `-c 8192 -np 1 -ngl 99 --temp 0 -lv 4`, started with
`CREATE_NO_WINDOW` (no console window, no shell), one model at a time, health-checked, stopped after its pages.
`-b 1`/`-ub 1` breaks the vision batch (`get_sub_batch: failed to add token 0 at index 1`), so the default ubatch stays.
Page image: the single-page PDF at 200 DPI with the long side capped at 1600 px (`render_png`).

**Converter (`convert`).** OTSL tables (PaddleOCR-VL): `<lcel>` repeats its column, `<ucel>/<xcel>` are blank, `<nl>`
ends a row, and a row merged into one banner starts a new panel titled with that text. HTML tables (GLM-OCR,
LightOnOCR): `colspan` repeats and `rowspan` carries down, so a two-level header stays aligned; a reply cut off at
`max_tokens` keeps its finished rows. GFM pipe tables. Header levels join with `' > '`, a printed `Unit`/`Units` row
sets the unit of its columns, a cell without a digit is not a figure, and the value is taken as printed. Blank cells are
kept as absent cells, not shifted: a later number never moves into an empty field.

**Measured on the 30 frozen2 pages** (Q8_0, page image 1600 px, 11 Nov 2026; `run_dots_imggrid` beside them for
scale - the free cloud reader, 1,393 rows on 27 of 30 pages):

| Run | Model prompt(s) | Pages with rows | Rows | Mean s/page | Max s/page | VRAM peak |
|---|---|---|---|---|---|---|
| `run_local_paddlevl_v2` | `Table Recognition:`, then `Chart Recognition:` | 25/30 | 1,367 | 26.3 | 89.3 | 2,773 MiB |
| `run_local_glmocr_v2` | `Table Recognition:` | 26/30 | 1,039 | 27.3 | 56.0 | 2,977 MiB |
| `run_local_lighton` | empty (full-page transcription) | 19/30 | 1,014 | 31.5 | 91.5 | 1,886 MiB |

Zero HTTP errors on all three; a page that yields no rows is a model result, not a crash. GLM-OCR's first run
(`run_local_glmocr`, kept) used the card's **`Text Recognition:`** prompt, which answers in plain lines ("label" on one
line, its figures on the next), so the converter found only 220 rows on 8 pages; `Table Recognition:` returns HTML and
reads 1,039 rows on 26 pages, and gets the higher `max_tokens` of 5500 its wordy markup needs. PaddleOCR-VL's v1 and v2
runs read the same pages (after the converter fixes, applied to both by `reconvert`, both give 1,367 rows on 25 of 30);
the chart task in the chain changes nothing - on a page with no table cells it answers in prose and costs 8-60 s
(`f010` 13.0 -> 20.7 s, `f018` 0 rows, 76 s).

On DEV pages the row counts match Dots where the page is one table: p016 141 against 141 and p050 138 against 138 for
PaddleOCR-VL, p020 65 against 65; GLM-OCR reads 132 on p050 but 52 on p016, where its table task returns only the first
of the three printed column groups. Chart panels stay a gap: `Chart Recognition:` on a whole page answers in prose, so a
chart-only deck page yields no cells (p018: 0 rows against Dots' 12, even with the fallback) - a layout crop would be
needed, which llama.cpp does not provide.

**Speed.** 12-92 s a page on the 4 GB Pascal card at 45-70 tokens/s, generation-bound; PaddleOCR-VL is the fastest and
LightOnOCR the slowest (it writes the whole page as markdown, and its longest page took 91.5 s at 4,096 tokens). Peak
VRAM 1.9-3.0 GiB, so the card has room at Q8_0 without a smaller quant. Test runtime:
`python -m pytest -p no:cacheprovider reality_engine/tests/test_v2_local_reader.py -q` -> 7 passed in 0.33 s;
basedpyright 0 errors on the module and its test.


## 15. Routed page reading (T-189, 11 Nov 2026)

Evidence behind the routing (30 hand-read frozen2 pages, `D:/RealityEngine/v2/reference_pages_frozen2/handread/score_local.csv`):
Dots on the page IMAGE reads P 83.8 / R 89.6, Dots on layout text only 62 / 67, so the image is the input for table and
chart pages. Every reader invented figures on 2-4 pages that print none (cover letters, intimations, contents, auditor
prose), so such pages must never reach a reader. The position check (`v2/reference_geom.py` `settle_page`) misses many
right cells (174 of 264 on 7 truth pages; after T-225 round 1 it confirms 87% of right Dots cells on the dev half and 65% on the frozen half, 0 wrong), so unverified cells are still served, labelled.

**`reality_engine/v2/page_route.py`** (scripts only, no model calls) sends every page of a store's `doc_page` to
exactly one route:

| route | rule | reader? |
|---|---|---|
| `no_figures` | fewer than 4 printed figures (dates, years, page numbers, phones, PINs, CINs and registration codes do not count), or a cover letter / intimation / contents / auditor-prose page (words such as "Dear Sir/Madam", "Sub:", "Pursuant to Regulation", "Table of Contents", "Independent Auditor's Report") with fewer than 8 figures | never |
| `needs_ocr` | `page_words.words_for` gives quality `none` or `jumbled` and the store holds no OCR words for the page. T-238: when `<stem>_ocr.db` holds words, the page is re-routed on them (below) | no, until OCR words exist |
| `table_or_chart` | `page_reader.is_table_page` or `page_reader._chart_like`, or a picture covering 5%+ of the page area with figures on it (pymupdf `get_image_info`, so a logo does not count) | yes, on the PAGE IMAGE |
| `text_ok` | prose with a clean text layer and figures, no table or chart | no, keep the text layer |

The route order matters: a page whose text layer is unusable is re-routed on its OCR words before the figure count,
because its own layer cannot be trusted; every other page reads its numbers from the page text. T-238: `words_for`
finds the store's own `<stem>_ocr.db` beside it (no `--ocr-db` needed), a page with OCR words is routed on them with
the same rules, its `reason` keeps why it needed OCR and `word_source` names the OCR pass (`ocr_rapid`/`ocr_textrec`;
the OCR words' own dictionary score is not a gate: they are the page's only words). Re-run the CLI after the OCR part
writes the database.

```bash
python -m reality_engine.v2.page_route --store <db> [--ocr-db <db> ...] --out <csv>
    [--symbols A,B] [--doc-types deck,results] [--limit N] [--needs-ocr-pdf-dir <dir>]
```

`--out` writes `doc_key,page,doc_type,route,reason,word_source,quality` and prints counts per route and per doc_type.
`--needs-ocr-pdf-dir` exports every `needs_ocr` page as a single-page PDF named `<safe doc_key>__p<page>.pdf` (the safe
name replaces every character outside `A-Za-z0-9._-` with `_`) and writes `route_export.csv` (`stem,doc_key,page`) in
the same folder; `reality_engine/pilot3/hp_ocr.py` `pdf_dir_plan` reads that sidecar, so `plan --pdf-dir` -> `fetch`
-> `write_db` land the OCR words on the real `doc_key`/page instead of page 1 of a synthetic document (a folder without
the sidecar keeps the T-188 behaviour, stem = doc_key, page 1). Each plan row carries `render_page: 1` (T-199, 13 Nov):
the HP driver `tasks/pilot60/proto3_text/hp_ocr_pages.py` renders that page of the one-page PDF while the row keeps
the real page; before the fix it rendered page N of a one-page PDF and 141 of 143 Blue Star pages failed. `write_words` writes the word file under a name Windows
accepts (`<doc_key with \ / : * ? " < > | replaced by _>.json`) and its `ocr_log.csv` row carries both `page_id` and
`file`, so a routed doc_key still maps back to its page.

**Measured on a COPY of `D:/RealityEngine/n10/n10.db`** (50,799 pages, 3,937 documents, 11 Nov 2026):

| route | pages |
|---|---|
| `no_figures` | 10,335 |
| `needs_ocr` | 1,657 (the build marked 1,971 pages `needs_ocr`; 314 of them had a readable PDF text layer after all) |
| `table_or_chart` | 36,425 |
| `text_ok` | 2,382 |

Routing took 1,416 s (2,152 pages/min). By doc_type (no_figures / needs_ocr / table_or_chart / text_ok):
announcement 5,008 / 949 / 19,888 / 1,536; annual_report 2,358 / 151 / 9,428 / 633; deck 1,735 / 364 / 3,008 / 38;
press_release 20 / 0 / 244 / 9; results 556 / 193 / 2,650 / 50; transcript 658 / 0 / 1,207 / 116. `page_words.py`
now keeps the last 3 open PDFs (`open_pdf`), so a page loop opens each document once instead of once per page; the
first (uncached) attempt routed 2,270 pages in 11 minutes, the cached run 50,799 in 24. `reference_pages._page_image_b64`
resolves `doc.source_key` through `raw_store.local` now (a raw-store key, not only a bare local path), which is what lets
the image route and `--input image` find the PDF of a newer store.

**`reality_engine/v2/page_reader.py`** gains `--routes <csv>` (only rows with route `table_or_chart` are read),
`--input layout|image` (default `layout`, T-183's behaviour; with `image` the page image is sent for every routed page
plus the layout text when words exist), and `--into-store` (writes `page_read`/`page_cell` into the store itself, same
schema as `--out`; `--out` still works and both may be given). `--routes` still honours `--doc-types` (default
`deck,results,annual_report`), so a run that must include announcements passes `--doc-types announcement,deck,results,
annual_report,...`. A free-model error is retried 3 times in all
(`RETRY_DELAYS = (10, 30)` seconds); a page still failing is written with `status='error'`, never dropped. The summary
prints pages/min, per-page mean seconds, failed pages and the cell status counts.

**Cell status.** `verified` = the position check settled it (`settled_by` `position` or `script+position`); `unverified`
= served and labelled (recall depends on it); `quarantined` = never served, set when the value's digits occur nowhere
among the page's words or OCR words, or when the page route is `no_figures` (that page is not read at all).

**Serving.** `plugins/reality-data/server/lookups_pilot3.py` `cells(symbol, terms, period=None, as_of=None,
include_unverified=True, limit=20)` reads `page_cell` joined to `doc` (`known_at <= as_of`), matches every term word
against `row_label`, `col_header` and `table_title` (case-insensitive), and returns `value_text`, `unit_text`,
`row_label`, `col_header`, `table_title`, `status`, document `title`/`doc_type`, `page`, `known_at` and provenance like
`kpi`. Quarantined rows are excluded always; `include_unverified=False` keeps only `verified`. A build without the table
returns `{"found": false, "reason": "no page_cell table"}`. MCP tool `pilot3_cells` wraps it (registered in
`plugins/reality-data/server/server.py`), and `pilot3_fact` falls
back to it when no other pilot3 table holds the metric (the answer names `source: page_cell` and keeps the cell's
`check_status`).

Tests: `python -m pytest -p no:cacheprovider reality_engine/tests/test_v2_page_route.py -q` -> 7 passed;
`... reality_engine/tests/test_v2_page_reader.py -q` -> 5 passed; `... plugins/reality-data/tests/test_lookups_pilot3.py
-q` -> 50 passed, 1 skipped (the stdio server test skips in a confined sandbox); basedpyright 0 errors on every changed
.py file.

**T-199 (13 Nov 2026): export -> Haiku -> file reader -> atoms.** The reader no longer has to be an HTTP model.
`page_reader export --store S [--ocr-db D ...] --routes CSV --out DIR [--doc-types ...] [--batch 8]` writes every
`table_or_chart` and `needs_ocr` page as `DIR/b<NNN>/<stem>.jpg` (long side at most 1,280 px, JPEG 85; the render
ratio is `img_scale` in `manifest.csv`) and `<stem>.prompt.txt`, the exact prompt `read_page` sends; identical page
text is exported once (earliest `doc.known_at`) and `duplicates.csv` lists canonical -> duplicate. `--reader
file:<DIR>` reads `<DIR>/b*/<stem>.reply.txt`, returns `status='error'`, `error='no reply'` for a missing file, skips
the second pass and stores `page_read.reader` / `page_cell.reader` as `haiku_sub`; parse_grid, settle_page and the
digit check are unchanged. `python -m reality_engine.pilot3.atoms --store S [--duplicates CSV]` (build part `atoms`,
after `checks`) resolves each non-quarantined cell into `page_atom` (schema v10) and `pilot3_cells`/`pilot3_fact`/
`pilot3_kpi`/`pilot3_topic` read it; the resolution rules (dated results headers, periods printed as rows, growth
columns, the row's own label/header words deciding the unit before the page declaration, a serial row and a year
making no atom, equal values in two columns both kept, the section prefix on a repeated/list-marked row label, the
metric's unit family) and statuses are in `docs/PILOT3_BLUEPRINT.md` section 2 (T-199 block). Tests:
`reality_engine/tests/test_v2_page_reader.py` 11 passed, `reality_engine/tests/test_pilot3_atoms.py` 32 passed,
`reality_engine/tests/test_v2_reference_pages.py` 7 and `test_v2_reference_geom.py` 11 passed,
`reality_engine/tests/test_pilot3_schema_version.py` 8 passed (v10 twice idempotent),
`plugins/reality-data/tests/test_lookups_pilot3.py` 82 passed + 1 skipped.

**Reader smoke (11 Nov 23:59, Dots on the page image).** `page_reader --routes <the 6 table_or_chart rows> --input image
--into-store --reader dots-studio/dots-3-note-preview:free@kilo2 --workers 2` on the n10 copy read 6 of 6 pages with 0
errors: 180 cells (62 `verified` = 34.4%, 118 `unverified`, 0 `quarantined`), 84 unread; 70.2 s wall for 6 pages (5.1
pages/min), 20.6 s/page of model time. `pilot3_cells("AUBANK", "employees jun")` then returned the verified printed
figure `Employees / Jun'25 = 53,235` from page 6 of the FY25 investor presentation (the page text prints
`Employees 11,151 53,235 4.8x`), with `source: page_cell` provenance.




**Eagle's changes at merge (12 Nov).** (1) With `--input image`, a routed page with no usable words (no text layer,
OCR not run) is read from the image alone; its cells cannot be position- or digit-checked, so they are stored
`unverified` and the page_read `reason` says `image only: no usable words`. (2) `cells` terms must start a word
(`us` no longer matches `business`). (3) `p3ask` serves `cells` like the MCP's `pilot3_cells`.

**Known defects, open (grader 20261111T184212Z-0535cf58 + AUROPHARMA measure).** `table_or_chart` over-routes: on
AUROPHARMA (2,595 pages) it took 2,134, including 99 call-transcript pages and an annual-report cover, and 11 of 20
hand-read routed pages print no table (cover letters, thank-you slides, notes prose); `is_table_page` counts any line
with two numbers and a word as a table row. All 10 hand-read `no_figures` pages were right. The quarantine digit test
is a substring of the page's concatenated digits, so `99` passes on a page printing `999`. `figures_in` reads the
store text while `is_table_page` reads word boxes, so the two can disagree.

## 16. Script-first page reading (T-226, 19 Nov 2026, Eagle)

Owner 19 Nov: model quota is finite, so parse as much as possible with scripts; losing a right cell is fine, serving
a wrong one never is. Earlier "scripts 4 of 60" (`reports/2026-11-18_model_vs_script.html`) measured COVERAGE: no
script handled 56 of those pages (no deck reader at all). It said nothing about what a geometry reader could do.

`reality_engine/v2/script_reader.py` (tests `reality_engine/tests/test_v2_script_reader.py`), no model anywhere:
- `read_page(words)`: label = printed text left of the line, header = the header stack
  `reference_geom.Page.columns_for` prints over the figure's column, section = the last figure-less heading inside the
  table. Refused at read: a label that does not start like a row or is OCR debris (`good_label`), an ID label
  (DIN/CIN/PAN/membership/registration/place/date), an identifier figure (leading zero: a DIN "07027180") or one with
  an unbalanced bracket or a lone "(" / ")" beside it (a sign split off: "(19.59)" read as 19.59), a column whose
  header prints two dates, and a whole line with two figures under one column (a split number: "20 971").
- `settled(words)`: `settle_page` places the cells as for a model read; adds basis (first of consolidated /
  standalone in the page's top words), period end and kind (`cell_judge.period_end` / `column_kind` with the page
  title); a label printed twice in one column with the same section is refused (rows cannot be told apart).
- `cross_gate(cells, filed, xbrl)`: the checker shares the reader's geometry, so it cannot catch this reader's own
  column errors. A cell passes only when filings at least 45 days apart (never the same results filed on NSE and BSE)
  print the same value for the same (basis, label [+ section when repeated], period end, kind) and no filing prints
  another value. Refused before grouping: no period, a per-share line without a decimal ("154" for 1.54: a scan
  layer drops the point the same way in every filing), a `year` column naming half/nine/quarter or not ending in
  March (December year-end firms lose these until their year end is known), not a figure. Refused after: any cell of
  the key the XBRL judge calls `disagree` (a mislabel repeated in every filing agrees with itself: c88's
  discontinued-operations "(691)" under a bare "Profit / (Loss) Before Tax").

Measured on every results page (text over 400 chars) of the 10 T-225 blend companies (c01-c05, c09, c31, c61, c87,
c88; 2,745 pages), scored against the model cells (Dots, HY4, Beam, LongCat) the checker verified on the same printed
box, eval scripts `.tmp/sf/eval2.py` + `.tmp/sf/regate.py` (Eagle's checkout):
- Gate-passed cells: 3,836 (round 4). 1,247 equal a model-verified cell (label and period); 27 disagree with a model
  and every one was traced to the model (c09 HY4 column shift, confirmed by XBRL for Sep-2025; HY4 "S.No." headers on
  c61; Dots calling a nine-month figure a quarter); 2,562 sit where no model read.
- Hand reads of gate-passed cells no model or XBRL covers, three fresh samples of 60: round 2 found 4 wrong (DIN
  numbers from a signature block x2, a half-year figure under "Year ended 30 Sep", a split-off minus sign); round 3,
  1 wrong section on a repeated cash-flow label; round 4 (`.tmp/sf/handsample3.txt`): 0 wrong of 60, three doubtful
  cells checked on word positions and right. Each wrong class is now a refusal rule with a test.
- Review r5 (dsh 20261119T143028Z-6e23f738, adversarial, synthetic layouts; every class reproduced by Eagle, fixed,
  and a test in `test_v2_script_reader.py`): F1/F2 a sign in a separate word ("- 19.59" tight to the figure,
  "(Rs. 19.59") -> `_lone_bracket_beside` refuses an unclosed bracket or a tight minus beside the figure; F3 a title
  naming both bases -> `page_basis` = '' and the gate refuses `basis_unknown`; F4 the XBRL veto never saw the
  statement title -> `_xbrl_refuses` passes the page title, and an XBRL agreement only with the sign flipped also
  refuses; F5 "Page 2", phone, fax, PIN under a value column -> wider `_ID_LABEL` and a figure line must be a data
  line of its header band's table block (`Page._block`); F6 a wrapped label served as its last line ("Debts") ->
  `_wrapped_above` refuses a line whose label continues the figure-less line above (full-width line, a line ending
  in a comma or joining word, or a label opening "(Including ..."); F7 "Per equity share" escaped the decimal rule ->
  wider `_PER_SHARE`. Honest negatives: a moving-date column misread always lands in `conflict`.
- After the review (rounds 5-6): fourth fresh sample of 60, 1 wrong (a wrapped cash-flow label, c05 "(Including
  Capital Work In Progress ...)", wider line spacing than the wrap rule allowed; refused only after the re-review fix below); fifth fresh sample of
  60 (`.tmp/sf/handsample5.txt`), 0 wrong values, one bare "Total" whose section was header text (c88 note table) ->
  `generic_unanchored` refuses Total/Others/Net/Less/Add without a real section. Round 6 gate: 3,310 cells passed
  (1,050 equal a model cell, 26 model-disputed all traced to the model, 2,234 no model read); the stricter rules cost
  526 passed cells against round 4. Hand-read wrong rate by round: 4/60, 1/60, 0/60, 1/60, 0/60 (each wrong class
  closed by a rule before the next fresh sample).
- Re-review (dsh 20261119T150452Z-8f05257b) of those fixes: five bypasses reproduced, and it showed the round-5
  wide-spacing test never exercised the branch it named and the old F1/F2/F6 "refused" evidence was vacuous. Fixed
  structurally, layouts kept as `test_rr_*`: `_lone_bracket_beside` now reads EVERY word between the previous figure
  (or the label) and the figure, and up to the next figure: an unclosed "(" anywhere ("( ₹ 19.59"), an unopened ")",
  or a minus not centred inside another column's range (that column's blank cell) refuses; a dash followed by a
  word is a bullet ("- Current Tax Expense" is kept). `_wrapped_above` allows up to 3 line heights and 3 heights of
  indent, ignores a 1-2 digit note number on the first line, and besides the width / comma-or-joining-word /
  "(Including" signals treats a figure-less first line as a wrap unless two or more figure rows follow it (a heading
  heads several rows, a wrap one). `per_share_ok` reads section + label ("Per equity" / "Share (in Rs.)").
  `generic_unanchored` drops list marks and roman numerals and refuses any label made only of total / net / others /
  less / add / balance / opening / closing words ("Total (A)", "Net Total").
- Round 7 (after the re-review fixes): 2,977 cells passed (964 equal a model cell, 26 model-disputed all traced to
  the model, 1,987 no model read); sixth fresh sample of 60 (`.tmp/sf/handsample6.txt`): 0 wrong (one doubtful
  cash-flow dividend checked on word positions: right; only its section heading was stale). Wrong per round of 60:
  4, 1, 0, 1, 0, 0.
- Third review (dsh 20261119T153807Z-302115b9): old repros dead; fixed with `test_r3_*`: a footnote mark between
  a minus and the figure no longer stops the sign scan (`_FOOTNOTE`); a label ending "Note"/"Refer" refuses its line
  (a note number in a value column); "Gross" is generic; `page_basis` reads only a statement phrase
  ("Consolidated Unaudited Financial Results", `_BASIS_PHRASE`), never a company name, and "Standalone and
  Consolidated" stays undecided. OPEN: R3-3 a wrapped label followed by two figure rows still passes as its last
  line (right value, partial label); R3-6 the wrap rule refuses 424 model-verified right cells (0 of them
  mislabelled). The eval scores label and column by the printed box, not the sign. Round 8: 2,621 passed (822 equal
  a model cell, 20 model-disputed, 1,779 no model read); `basis_unknown` now holds 3,071 cells.
- Rule patching converged slowly (three reviews, each finding new synthetic bypasses), so (Owner 19 Nov) a cell
  is now served VERIFIED only on an independent witness (`witness_gate`, after `arith_witness` per page):
  arithmetic, the figure sits in a printed identity (a row = the sum of the rows just above it, or the sum or
  difference of two rows above it, `ARITH_LOOKBACK` 15) that holds over the same printed rows in at least two
  columns of the page, AND its column's period is confirmed by one of the column's own cells through XBRL or a
  second filing (a sum still adds up under a wrong column date: c09 fe68b3 p2 showed the arithmetic alone cannot
  prove the header); or XBRL, the judge finds the line and period and agrees with the sign, at the page's printed
  unit, equal up to the printed rounding, judged on the cell's own basis only (see the two witness reviews below);
  an arithmetic identity witnesses only when one member of it is XBRL-agreed (sign anchor). Cross-filing
  agreement alone is `unverified` (served labelled); every refusal rule still refuses (`refused`). Each served cell
  carries `witness` (arith / xbrl / cross, joined).
- Round 10 (witness gate, `.tmp/sf/eval3.py`): verified 3,587 (1,171 equal a model cell, 24 disputed, 2,392 no
  model read); unverified 1,355. The 24 disputed were each read: OCR label typos ("Employce bencfits expensc"),
  HY4 column shifts (XBRL or the printed page confirms the script), HY4 garbage labels, share capital equal in every
  column. Seventh fresh sample, 54 verified cells no model read (`.tmp/sf/handsample7.txt`): 0 wrong values; one
  label is OCR debris ("Total atai Provision Provi for Taxes", XBRL-verified line). Coverage of model-verified
  cells: 1,171 of 12,158 (10%).
- Witness-gate review (dsh 20261119T181113Z-57f37188), three wrong-verified classes reproduced on real cells and
  fixed with tests: F1 the judge tried every scale when the page title lacked the unit, so a decimal-lost
  "3419685" (34,196.85 lakh) agreed in thousands -> `page_unit` reads the one unit printed anywhere on the page,
  no unit = no XBRL witness, the agreement must come at that unit (rupees on a per-share line), and
  `_decimals_consistent` refuses a figure without decimals in a column whose other figures print them; F2 the
  judge's 0.1 % tolerance verified transposed digits (30,843 for 30,834) -> `_xbrl_agrees` demands equality up to
  the printed decimals' rounding; F3 a period-invariant row (share capital) confirmed any column date and
  `_column_key` ignored the table -> only a row whose values change across columns confirms a column's period,
  and keys carry `table_id` (the header band's first line). Hand read round 11 (54 verified cells) then found a
  fourth: c01's side-by-side balance sheet ("Standalone Standalone & & Consolidated Consolidated") served the
  standalone column as consolidated, XBRL-verified against the standalone fact -> `page_basis` is undecided when
  both words appear on top, `column_basis` takes the basis a column header prints, and the XBRL witness needs the
  agreeing fact's basis to equal the cell's. Round 12: verified 3,288 (1,091 equal a model cell, 24 disputed as
  before), unverified 1,464; ninth fresh sample of 54 verified cells: 0 wrong (one quarter column under a header
  that also names "Half" checked on word positions: right). 48 tests.
- Second witness review (dsh 20261119T183310Z-ddcf03dd), all reproduced on its real-page attack scripts and fixed
  with `test_ww*`: W1 an identity is invariant under a sign flip of a whole block of rows (c03 p11 "Owners of the
  Company", 7 cells whose brackets were dropped stayed verified) -> an identity instance witnesses its members only
  when one member of that same instance is XBRL-agreed with its sign (`arith_groups`, anchored); W2 the XBRL basis
  check above never fired (the cell's basis was appended to the judge's title, so the judge named no other basis;
  the earlier test mocked a verdict the real judge cannot return) -> `_judge_title` strips every basis word from
  the page title and adds only the cell's basis, in the witness and in the veto; W3 a refused misread made a flat
  row look period-varying -> the row test skips hard-refused cells and compares numbers. Round 13's read then found
  an OCR page's "293.2" for 293.25 XBRL-verified (one printed decimal allows 0.05) -> `_decimals_consistent` now
  refuses any figure printing fewer decimals than its column's usual count. Round 14: verified 2,943 (1,054 equal a
  model cell, 18 disputed: OCR label typos, HY4 column shifts, share capital), unverified 1,636; eleventh fresh
  sample, 50 verified cells: 0 wrong (a printed depreciation of 1 lakh checked: right). 52 tests.
- Third witness review (dsh 20261119T190937Z-43133070, 20 Nov), real-page attack scripts kept in
  `.tmp/r3/` of the main checkout, fixed with `test_t3_*`: F1 the title strip missed "Stand Alone" / "Stand-alone",
  so the judge named no basis, read both statements' facts and verified a standalone figure under a consolidated
  column (c01 other equity, +40.6 %) -> the strip takes every spelling `basis_of` reads, and `_xbrl_agrees` requires
  the judge's basis to EQUAL the cell's (a judge naming none is no witness); F2 a key filed with both signs (c31
  basic EPS 2025-06-30: 0.61, 0.61, -0.61) let a lost minus agree -> no XBRL witness when the key's facts hold both
  signs. F3 (a figure rounded to the whole page unit in a whole-unit column agrees within half a unit) is kept: the
  served figure is the printed one at its printed precision, not a wrong number. Refuted: identities across two
  tables, a misdated column through a share-capital anchor; the three earlier attacks still refuse. Round 15 (both
  fixes): verified 2,943, unverified 1,636, the same cells as round 14 (both classes latent in these 10 stores).
  55 tests.
- Units (20 Nov): a cell's unit is the table's own (`table_unit`: the header band and the figure-less lines up to six
  above it; two units there = undecided, no fallback), else the page's single unit, else the document's single unit
  (`doc_unit`: every unit-naming page of the filing names the same one; callers pass it to `settled`). A wrong unit
  can only lose a witness (the XBRL witness needs exact equality at that unit; the veto ignores the unit). Round 16
  (table unit) +10 verified, round 17 (document unit, mostly OCR pages whose own unit word is garbled, "MiIIion")
  +55, none lost: 3,008 verified. Of 23,948 read cells 2,708 had no unit; on the pages checked the limit is XBRL
  coverage (c01 FY24 balance sheet: no XBRL row, labels unmapped), not the unit. 58 tests.
- Period kind (20 Nov): of 6,081 "no period" cells, 1,408 had a date but no kind, mostly OCR-damaged "As at"
  ("As atatst", "Asat3ist", "As at30th") and "Year ended" ("ear ended", "ycar ended"). `script_reader.column_kind`
  reads those from the header itself when `cell_judge.column_kind` finds nothing and the header names no other period
  word ("Months Ended December 31" stays undecided). Round 18: +37 verified, +106 unverified, none lost. Its sample
  found c04 cash-flow cells "1.877" / "12.907" for 1,877 / 12,907 (thousands comma read as a point the same way in
  two filings, so cross-filing passed them) -> `_decimals_consistent` refuses a three-decimal figure in a column whose
  usual decimals are not three, outside per-share lines. Round 19: verified 3,063, unverified 1,712, none lost (the
  six misreads gone; 16 more cells verified once their conflicting misreads left the key; whole-column and
  lakh-grouped misreads were not covered until the fourth review below). Hand read of 9 new
  unverified cells against the page text: 7 right, 2 not locatable by label, 0 wrong. 60 tests. Still open in "no
  period": 4,673 cells with a kind but no date (dates lost by OCR, "Year ended 31, 2024" without a month) and 875
  deck "FY24"/"Q2 FY25" columns; neither is mapped yet (a guessed date could pass two filings garbled alike).
- Fiscal labels (20 Nov): a column named only by "FY24", "Q2 FY25", "H1FY25", "9M FY26" or "FY24-25" (exactly one
  label) takes its period from the company's fiscal year-end month (`fy_end_month`: the one month every XBRL FY fact
  of the store ends in; callers pass it to `settled(fy_end=...)`). Such a cell carries `period_inferred` and a
  printed-style `judge_header` for the XBRL judge, and is served ONLY on its own XBRL witness: cross-filing agreement
  alone refuses it, and it never confirms a column's date for an identity. Round 20: +24 verified (c88 deck results
  slides, all xbrl or arith+xbrl), unverified unchanged, none lost: 3,087 verified. 62 tests.
- Dates lost by OCR (20 Nov): `date_columns_by_xbrl(cells, filed, xbrl)` (call before `witness_gate`) dates a column
  that prints its kind but no readable date ("Quarter Ended December 3 t,", "Year Ended Mmh 31, 2026", "Standalone
  March,| As 2026"): every quarter end of the two years before the filing, limited to the months the kind allows from
  the fiscal year end, is tried on each cell; the column takes a date only when two or more cells agree exactly at
  ONE date and no cell agrees at another. Its cells are `period_inferred` (served on their own XBRL witness only).
  Round 21 showed an inferred cell must not take part in cross-filing: an OCR misread "1,089.17" in an XBRL-dated
  column formed a conflict that refused the right 1,099.17 in two other filings, and inferred cells made 45 other
  cells "pass" -> `cross_gate` gives an inferred cell its own gate (`inferred`, or `xbrl_disagrees` on the veto).
  Round 22: verified 3,311 (+224 over round 20), unverified 1,712, none lost; of the 224, 13 have a model read and all
  13 name the same date; a sample of 12 without one fits its damaged header. 64 tests. Twelfth hand read (`.tmp/sf/handsample12.txt`, 30
  cells verified since round 14 with no model read, read against page text): 27 right, 0 wrong, 1 doubtful (c01
  cash-flow "Income Tax paid 1,280.50": the OCR text order does not show its column; XBRL agrees exactly at FY25),
  2 not legible in the OCR text (XBRL witness only).
- Fourth witness review (dsh 20261119T202714Z-e766fc79, 20 Nov, on round 19's rules), fixed with `test_r4_*`: F1 the
  comma-as-point rule missed a column misread whole (usual decimals 3: c04 p10 "8.702 7.727 18.310 64.708") and lakh
  grouping ("1.73403" for 1,73,403: c01 p2); 111 such cells survived in the 10 stores, 0 served, 29 held back only
  by `single_filing` -> any figure of at most three digits before three to five decimals, outside a per-share line,
  is refused; F2 per-share cells carried the table's unit (386 of 477; 144 served) -> a per-share row's
  `unit_scale` is 1.0 (rupees), the table unit applies to monetary rows only; F3 "as attached" matched the "As at"
  fallback -> `(?!tach)`, a word end on "year ended", `qtr`/`H1`/`FY`/`9M`/`Q1` block the fallback, and it fires only
  on a header that prints a date. Confirmed: a wrong unit can only lose a witness (forced-unit replay over every
  served cell: 0 cells agree at another unit); 117 served fallback-kind cells sit on genuine "As at"/"Year ended"
  columns; its 15-cell hand read: 13 right, 2 not locatable, 0 wrong. Open (pre-existing geometry, F4): c31 p3
  header groups snap one column off ("Half Year ended" over the third quarter column); a cell there is held back
  only by `single_filing`. Round 23: verified 3,316, unverified 1,712, none lost. 67 tests.
- Fifth witness review (dsh 20261119T210332Z-e78fcc3d, 20 Nov, on the two date rules): no wrong cell served in the
  10 stores (48 XBRL-dated columns, every legible header token agrees; 9 two-vote columns hand-read right; 29 fiscal
  label cells each equal their own fact; inferred cells cannot confirm or anchor any other cell; 20-cell hand read 20
  right). Fixed with `test_r5_*`: F1 "HY1 FY25" was read as the full year (c88 p2, 18 cells on the wrong period, 0
  served; one coincident figure away) -> `HY1|HY2|1H|2H` are half-year labels, and a header carrying any other
  period word beside the label is undecided; F2 a label could take a period at or after its own filing ("FY26-27" in a
  May 2026 deck, 12 cells) -> gate `inferred_future` (hard refusal), and "FY26E"/"FY27P" are not labels; F3 the basis
  check in `_xbrl_agrees` could not fire (the judge's title carries the cell's basis) -> the raw page title's single
  basis must equal the cell's unless the column header names its own basis (a first version without that exception
  lost 7 right c88 cells of a "Standalone" note table on a consolidated page); F4 nine-month columns can never be
  served (the judge holds no nine-month facts) -> neither rule infers them. Round 24: verified 3,316, unverified
  1,712, the same cells as round 23. 70 tests.
- Basis by XBRL vote (20 Nov): `basis_columns_by_xbrl(cells, xbrl)` (after `date_columns_by_xbrl`, before
  `witness_gate`) gives a column whose page and header name neither basis (OCR "Cansolldated", "C fidated") or both a
  basis only when two or more of its cells agree exactly as that basis and none agrees as the other (equal figures in
  both statements stay undecided). Its cells are `basis_inferred`; `_inferred(c)` (period or basis inferred) is served
  only on its own XBRL witness and never pairs or conflicts across filings. Round 25: verified 3,544 (+228: c03, c05,
  c61, c88), unverified 1,712, none lost. Sixth witness review (dsh 20261119T215114Z-fa8cf082): 0 wrong cells; 430
  cells on 50 columns stamped, 228 verified; 152 of them on pages naming one basis, all matching; 0 cells under a
  printed basis word contradicting the stamp; the 430 agree at the other basis 0 times even with the raw-title rule
  off (the vote is value-based); attacks on mixed blocks, equal statements, crore rounding and date+basis inference
  refuted; 20-cell hand read 20 right. F1 (reachable, 0 served): with no facts for the other basis, "none agrees"
  proved nothing and a standalone block over equal figures could be voted consolidated -> the vote also needs at
  least one cell refused by the other basis's own facts, and no section caption naming the other basis. F2 (loss
  only, open): the 25 pt x-bin splits one printed column into several vote keys (c61 p10 total revenue);
  keying the vote by header text instead was measured worse (round 27: -16 +8, two date columns sharing one
  damaged header tie), so the bin stays.
- Store writer (T-227, Owner 20 Nov: option 1). `reality_engine/v2/script_cells.py` reads every results page of
  one store, runs the full gate (settled, arith, `date_columns_by_xbrl`, `basis_columns_by_xbrl`, `witness_gate`)
  and replaces the store's own `script_cell` table with the served cells (verified, unverified; refused cells get no
  row), keeping printed fields (row label, section, column header, value text, page box) and resolved ones (period
  end and kind, basis, unit scale, value in rupees, `period_inferred` / `basis_inferred`, status, witness, gate,
  rule-set `version`); one `script_cell_run` row per build. Nothing else in the store changes. `pilot3_cells`
  (`plugins/reality-data/server/lookups_pilot3.py`) now returns `script_rows` beside its page_cell / page_atom rows,
  labelled `reader: script` with witness and `inferred`; `period` (Q2FY26, H1FY26, FY26) maps to a March fiscal
  year end; `as_of` and `include_unverified` apply. Precedence over printed rows (option 2) waits for a frozen-set
  answer test. Written 20 Nov to the 10 measured stores: 5,256 rows (3,544 verified, 1,712 unverified, equal to
  round 26). Tests `reality_engine/tests/test_v2_script_cells.py`, `plugins/reality-data/tests/test_lookups_pilot3.py`.
- Unseen companies (20 Nov, T-227): a dry run on the 81 tg_build stores never measured (12,392 results pages,
  141,121 cells, 0 errors) served 17,188 verified and 14,781 unverified; 23 stores served nothing. Cause: almost all
  are standalone-only filers (quarterly XBRL has no consolidated fact) whose pages never print a basis, so every cell
  was `basis_unknown` and the basis vote could not fire (no contrary facts) -> `single_basis_company`: when the
  store's quarterly XBRL holds standalone facts only, a cell naming no basis is standalone unless its page title
  carries a consolidated word (OCR forms too), `basis_inferred` (own XBRL witness only). Thirteenth hand read
  (`.tmp/sf/handsample13.txt`, 15 verified + 15 unverified cells from 30 unseen companies): 25 right, 3 doubtful (OCR
  order hides the column), 2 with the right value but the wrong period type, both unverified: Dhampur "3. Segment
  Assets: Sugar 1,881.57" under a "Quarter Ended" column served as a quarter and a year, and a cash-flow line under an
  "As at" header served as a balance -> gate `kind_section_mismatch` (hard refusal): a segment-assets, -liabilities or
  capital-employed section under any column but "as at", and "as at" on a cash-flow page that is not also a balance
  sheet. Round 29 on the measured 10: verified 3,544, unverified 1,701 (11 such segment balances gone), no verified
  cell lost; the 10 stores were rewritten with rule set `t227-r29`. 76 tests. Rerun on the 81 with these rules: verified 20,262 (+3,074),
  unverified 14,004; stores serving nothing 23 -> 7. Fourteenth hand read (`.tmp/sf/handsample14.txt`, 15 cells
  verified through an inferred basis + 15 unverified, 30 unseen companies, word positions checked where the text
  order misled): 27 right, 2 doubtful (OCR garbage), 1 right value with the wrong period type (c84 "Standalone
  Balance Sheet" column "Financial Year ended 31.03.2024" typed year) -> `kind_section_mismatch` also refuses any
  kind but "as at" on a page whose title is a balance sheet and names no flow (profit, loss, income, results,
  revenue, cash flow). Round 30 on the measured 10 = round 29. Rule set `t227-r30`. 77 tests.
- Option 2 arm B (T-227, built 20 Nov, off by default): `script_cell` gains `line_item` (the XBRL line the judge
  matched when XBRL agreed, `line_source` xbrl; else the results lexicon's P&L line, `lexicon`) and `fiscal_period`
  (Q2FY26 / H1FY26 / FY26 from the store's fiscal year-end month; rule set `t227-r31`, the table is rebuilt whole on
  each write). With `REALITY_SCRIPT_PRECEDENCE=1`, `pilot3_fin` quarters (`_script_quarters` in
  `plugins/reality-data/server/lookups_pilot3.py`): a verified script cell of the same line, quarter and basis
  replaces every printed row that differs from it by more than half its unit (`replaced_printed` keeps the old
  value and source), fills a quarter neither XBRL nor a printed row holds, and never touches an XBRL row; agreement
  with any printed row keeps the printed rows. Unset, the tool serves exactly what it served before. The frozen-set
  answer test compares the two arms before the switch goes on by default. Measured before any test (10 stores, 20 Nov): every verified
  script quarter that maps to a line item already has its XBRL row, and the 12 that overlap printed rows agree, so
  arm B as built changes no answer. Of the 5,245 served cells, 3,468 equal an XBRL figure the store holds, 656 repeat
  a held fin row, 183 are line-period pairs the fin tables lack and 921 have no canonical line (segments, notes,
  balance sub-lines, nine months). Option 2 is re-aimed (pending Owner): fill gaps, not replace; frozen questions
  drawn from those lines.
- Seventh witness review (dsh 20261120T100157Z-8fa41c0d, 20 Nov, on `t227-r30` over the 81 unseen stores): no
  wrong value and no wrong basis; the standalone-only rule never met a company with consolidated annual facts and
  served inferred cells only above a page's "consolidated" note; hand read 95 cells: 73 right, 3 doubtful, 19 with a
  wrong period type, from two gaps of `kind_section_mismatch`, both unverified only: F1 a balance-sheet block whose
  heading is in the column-header stack below a P&L (c39 Cosmo First "Total assets 3,916.15" served as a quarter,
  36 cells) -> the balance-sheet test also reads the cell's column header; F2 "Segment Assets" printed as a row, not a
  section (c44, 15 cells) -> the segment-balance test reads section and row label. Round 31 on the measured 10 =
  round 30. Rule set `t227-r32`. 79 tests. Round 26 =
  round 25. 71 tests.
- Measurement in the repo (5 Dec 2026, T-226/T-227 close-out): the 19-20 Nov eval scripts lived in
  `.tmp/sf/` of a checkout that is gone, so `reality_engine/v2/script_measure.py` (tests
  `reality_engine/tests/test_v2_script_measure.py`) now scores any store read-only: each served `script_cell` is paired
  with the model `page_cell` row (`status='verified'`, results documents) printed on the same box (centre of one box
  inside the other, 2 pt slack), else with the one model cell on that page printing the same figure (unique on both
  sides; `paired_by_box` counts the box pairs). It reports `agree`, `disagree` (listed for a hand read; either side
  may be wrong), `script_only`, `model_only`, `precision_vs_model` = agree / (agree + disagree) and
  `coverage_of_model` = agree / model-verified cells; `--status verified` scores the verified cells alone.
  `python -m reality_engine.v2.script_measure <store.db>[::<reader.db>] ... --json out.json`. The stores hold no
  `page_cell` (checked 5 Dec on Perfect_Machine: none of the 91 `measure10/cNN/cNN.db`); the model cells sit in the
  T-225 reader DBs (`D:/RealityEngine/t225_blend/<cNN>`), so pass `store::reader`.
- Drive-only PDFs (5 Dec): on Perfect_Machine none of the 1,259 results PDFs of the 91 stores is local, and
  `read_store` downloaded the whole PDF again for every page (~16 s a page, ~67 h a pass). `_page_words` now holds
  one `raw_store.keep()` per document (the `page_route` idiom). `REALITY_RAW_FETCH=0` is no substitute: c01 read
  offline gave 18 verified / 6 unverified against 182 / 203 from the text layer. With the fix c01 reads in 367 s
  (21 downloads, was ~56 min) and gives exactly 182 / 203, 0 errors. All 91 `measure10/cNN` stores already hold
  rule set `t227-r32` (written 20 Nov 15:53-16:36): 23,758 verified, 15,573 unverified, 15,137 pages, 0 errors,
  7 stores serving nothing.
- Measured 5 Dec against the model cells (`D:/RealityEngine/t226_measure/measure_pairs*.json` on Perfect_Machine):
  40 reader DBs with `page_cell` match 20 stores (T-225 blend c01-c05, c09, c31, c61, c87, c88: Dots, HY4, Beam,
  LongCat; T-225 Haiku c09-c19: Haiku, Dots, HY4; every match 100% of the reader's documents). Totals are per
  store-reader pair (a store with three readers counts three times). Verified script cells: 1,873 agree with a
  model-verified cell on the same box, **0 disagree**; coverage of the model-verified cells 7.4%. All served cells
  (verified + unverified): 2,537 agree, 2 "disagree", coverage 10.1%. The 2 were one unverified c16 KRYSTAL cell
  (page 9, "(c) Catering and Related services" 337.43, Q2FY26) against two readers; a hand read of the word
  positions found the script cell right (2,453.40 + 45.07 + 337.43 - 1.90 = the printed 2,834.00) and both models
  holding the same 337.43 on the identical box. The tool had paired it with the first box touching it, the 45.07
  line above (a 12 pt glyph box reaches 2 pt into it); `pair_page` now takes the largest shared area. So no
  script cell, verified or unverified, disagrees with a model-verified cell. 98.5% of pairs were made on the box (`paired_by_box`), so the
  model boxes and the script boxes share one coordinate space. Coverage stays the script reader's limit: most
  model-verified cells sit in single-filing columns the cross-filing gate cannot witness.
- SSD protocol (T-248, 5 Dec): `write_store` loads the rows sorted by (symbol, period_end, basis) and builds the
  two `script_cell` indexes after the load (`INDEXES`), as `ssd_write_lint` requires.
- Recurrence (`.tmp/sf/recur.py`, every run's passed/verified cells by the signature of each class found wrong): ID
  numbers, half-years as years, unbalanced brackets, wrapped "(Including" fragments, bare "Total", note references
  and per-share figures without a decimal each fell to 0 from the run after their rule and stayed 0 through round
  10, and the basis class (23 verified cells in rounds 9-11, from the basis-blind XBRL witness) fell to 0 in round 12;
  the c05 dropped digit "293.2" (verified in rounds 9-13) fell to 0 in round 14.
  The c61 "discontinued operations 19.59" counted wrong in the round-2 hand read was a misread by the reader
  of the stored text: the page prints 19.59 and (695.78) + 19.59 = (676.19). Losses: one filing only 13,094 cells,
  no period 7,368 (OCR-garbled dates, deck "FY24" columns, balance sheets without a printed kind), key conflicts
  2,815, year-kind doubt 970. Next lever measured: XBRL exact agreement as the second witness would pass 2,584 more
  single-filing cells (867 equal a model cell; 24 model-disputed, to be read before it is used).

## 17. Observation schema for visuals (T-230 stage A, 21 Nov 2026, Wolf)

Owner's T-230 (promotes I-016): deck and annual-report visuals (maps of plants/ports, capacity bars, revenue-mix pies,
plant lists) must be stored so their figures can feed a factor study: **one row per printed quantity WITH its
meaning**. The flat `page_cell` (`row_label`, `col_header`, `value_text`) loses the slide's groups, the chart a number
belongs to, and whether a figure is the company's or the industry's; it also carries no period kind, stage or scope.

The two evidence pages, checked in the stores: c08 NAVKARCORP deck
`D:/RealityEngine/raw/pilot60_history/NAVKARCORP/investor_presentation/20792b21-8723-4898-8e7c-16788527e1a0.pdf` p14 is
JSW Infrastructure's 2030 road map: project capacities in mtpa under **Projects Approved / Projects Under Review /
Pipeline of Potential Projects**, plus a FY25 177 -> FY28E 292 -> FY30E 400 capacity path. The flat hy4 read got 12 of
14 values right but swapped LPG at Jaigarh 2.0 / Container (New Mangalore) 1.8 and kept no group. c26 NELCAST deck
`.../f95278f2-78d1-4c6d-9322-6c1cc9d23785.pdf` p20 prints two industry charts (Indian Tractor Industry 705, 899, 842,
945, 874; Indian M&HCV Industry 2.2, 1.6, 2.4, 3.6, 3.7); the flat store has one label "Sale units (in Thousands)" for
both charts, no series identity and no scope. (Both are industry figures, not Nelcast's.)

Writer: `reality_engine/v2/observations.py` (DDL is its `SCHEMA` constant; tests
`reality_engine/tests/test_observations.py`). It writes a **separate output DB** (`--out`, default
`.tmp/t230/obs.db`), never a store:

- `observation` -- one row per printed quantity: `observation_id`, `symbol`, `doc_key`, `page`, `region`
  (`x0,y0,x1,y1` in PDF points when the value's own text-layer word box is unambiguous; empty otherwise), `known_at`,
  `measure` (id in `measure_dict`; an unmapped id is kept, never dropped), `printed_label` and `printed_axis`
  (verbatim), `value` (parsed by the script from `value_text`), `value_text`, `unit`, `unit_family`, `scale`,
  `adjusted` (1 = hypothetical/adjusted figure, never the reported measure), `period` and `period_kind` (`actual` /
  `estimate` / `target`), `period_source` (`deck_asof` when the period is the deck's own as-of quarter, `slide_title`
  when the page's title line names it, `column_header` when the printed header over the value does, `label_instant`
  for an "as at <date>" label, else empty), `basis` (`standalone` / `consolidated` / empty), `basis_source`
  (`deck` when every basis word the deck prints names that one basis, `page_heading` when a printed AR page heading
  names it, `previous_page_heading` when an AR continuation page with no basis word of its own and no new
  statement/note/section title takes the one basis the page before it heads, `page_footnote` when a deck footnote
  pairs the row's period with its basis, else empty),
  `series_kind` (`level` / `bridge`),
  `segment`, `product`,
  `geography`, `plant`,
  `customer`, `group_path` (verbatim, e.g. "Projects Under Review"), `group_source` (`printed` / `legend_inferred` /
  empty), `group_check` (`path_sum` when the running-path check passed), `stage` (`operating` / `under_construction` /
  `approved` / `under_review` / `potential` / empty), `series_id` and `series_title` (which chart/panel on the page),
  `entity_scope` (`company` / `subsidiary` / `parent` / `industry` / `country` / `customer` / `peer` / `jv` /
  `associate` / empty), `status`
  (`verified` / `unverified` / `quarantined`), `status_reason`, `reader`, `read_at`.
- `measure_dict` -- `id`, `name`, `unit_family`, `driver_node` (the T-228 driver tree: `revenue.volume`,
  `revenue.price`, `revenue.total`, `revenue.order_book`, `revenue.mix`, `cost.raw_material`, `cost.employee`,
  `cost.power_fuel`, `cost.other`, `margin.ebitda`, `margin.gross`, `capex.amount`, `capacity.add`, `debt.level`,
  `debt.cost`, `equity.shares`, `equity.dividend`, `working_capital.days`, or `none: <reason>` for a line with no
  driver node). Seeded with 69 measures at stage A, 259 after stage G, 276 after stage K, 305 after T-238 stage N,
  **306 after stage N2** (29 deck driver measures: return on assets, the yoy/qoq growth lines, shareholding and
  ownership stake, payout and per-share levels, footprint counts, the receivables/payables cash-flow changes; N2 adds
  `order.quantity` for units ordered, so an order size is never stored as sales volume); a new axis name is kept in
  `observation.measure` and marked unverified until a dictionary row is approved.
- `dim_vocab` -- `kind`, `canonical`, `aliases`; seeded stage, geography and product aliases. A printed dimension is
  replaced by the canonical token only on an exact alias match (`Domestic` -> `India`); an unknown value stays
  verbatim, never guessed.
- `measure_proposal` -- one hy4 proposal per distinct unmapped printed label: `printed_label`, `measure`, `reason`,
  `source`, `proposed_at`. Stored for review and never applied automatically; an unmapped row stays verbatim and
  unverified. Curated mappings live in the script table `observations.SCRIPT_LABELS` (label -> measure id, applied
  before the dictionary check).
- `http_429` -- every rate-limit reply with its IST time, doc_key, page and message; the reader retries 429/5xx with
  exponential backoff (up to 6 retries) and the run reports the count.
- `measure_alias` -- near-duplicate model ids -> one dictionary id (seeded from `observations.MEASURE_ALIASES`); applied
  before the dictionary check so `order_book_growth_yoy` and `order.book_growth_yoy` are one measure.

One reader call (`hy4-flash-free`, free on Go; `reasoning_effort: "none"`, `max_tokens` 16000) gets the page image
(long side 1280 px via `page_reader._page_image`) and the page's text layer laid out as printed, and returns JSON Lines
with exactly the fields above plus `is_total` (used only by the parts-sum check, not stored). `page_reader._call`
supplies the retry/backoff and the stable Go session id
(`go_session.session_id`); the model-table entry `hy4-flash-free@obs` sends the model id `hy4-flash-free`.

Script checks, independent of the model:
1. `known_at` is copied from the store's `doc` row and `value` is parsed by `parse_number` from `value_text`; a
   `value` or `known_at` in the model reply is ignored.
2. `value_text` must occur as a number **token** (`30` is not found in `2030`) in the page's text layer or in the
   OCR of its image (stage H). A value found only in the OCR verifies with `text_source='ocr'`; a value neither
   source carries is `unverified` reason `image_text`, never quarantined; a page with neither is `unverified`
   (nothing to check against).
3. `printed_label`, `printed_axis` and `group_path` must be verbatim substrings of the page text (whitespace
   normalised), and each `' > '`-joined heading of a `group_path` is checked as its own heading; a value with no
   label, axis or series title is `unverified`. A printed sentence (>=4 words ending in `.`) is a footnote, not a
   label, and is dropped; page numbers, phones, addresses, PINs, CIN/DIN, signature dates and other letterhead data
   are dropped by measure id.
4. The unit must map to a family (`capacity`, `count`, `money`, `money_per_unit`, `percent`, `length`, `area`,
   `time`, `ratio`) and that family must agree with `measure_dict.unit_family` (a physical quantity's `count` /
   `capacity` may swap; a money-per-unit accepts money). The scale is the factor the unit itself prints (`Rs in Crs`
   is crore, `thousand units` is 1000, `Cr Ltrs.` is a crore of litres); a percentage, multiple or duration is never
   scaled. A model scale is kept only when the page prints that scale word, else it is reset to 1 and the row is
   `unverified`.
5. `entity_scope` must be stated and must be one of the nine scopes; an industry or country figure is kept with its
   scope and never looks like the company's. The annual-report row gates assign `jv` / `associate` from a printed
   JV/associate heading (never verified unless the row's label or segment names the entity) and reset a
   `subsidiary`/`parent` scope the page does not back to `company` (`docs/DEVELOPER_GUIDE.md`, the T-242 r4 entry).
6. `stage` is taken from the model only when it names a stage; else derived from a printed group heading
   ("Projects Approved" -> `approved`, "Under Review" -> `under_review`, "Pipeline of Potential Projects" ->
   `potential`). It is never inferred from outside knowledge.
7. A series group (`series_id`, `group_path`, `period`, `unit`, `scale`) with exactly one value the reply marks as a
   printed total (`is_total`) and 2-10 printed parts must sum to it within 0.5% (or 0.51 absolute): pass -> those
   parts `verified` with the reason; a mismatch -> `unverified`, never repaired and never quarantined. A part must
   share the total's measure root (`capacity.total` with `capacity.add`, `revenue.value` with `revenue.mix`), so a
   financial-highlights chart holding revenue, EBITDA and PAT in one series never fires; an unmarked or multi-total
   group never fires either.
8. `region` comes from the text-layer word boxes, never from the model; when the same number is printed more than once
   it is left empty.
9. `group_source` is `printed` only when the group heading is printed as text beside/above the value and
   `legend_inferred` when it comes from a bar/box colour or a legend. A script check overrides a model `printed`
   claim when two or more group names are left-aligned and stacked as a legend list. A `legend_inferred` group (and
   the stage derived from it) never makes a row `verified`.
10. A printed running path (177 -> 292 -> 400) is checked against the component rows: in one series/unit/scale/
    measure root the non-path rows must sum to end - start; when a printed box total sits beside its parts (85 over
    seven projects adding to 85.3), the subset that double-counts the box is collapsed first. Passing rows get
    `group_check='path_sum'`; the status is never changed by this check.
11. (C2) A money/quantity row with no unit inherits the unit printed in its `printed_axis`, `series_title` or label
    (`Particulars (INR Mn)` -> `INR mn`, `Rs in Crs` -> `Rs crs`, `spindles` -> count); with no printed unit it is
    `unverified` reason `no_unit`. A `count.*` row is the exception (stage H): the count is the unit, so it never
    fails this gate. A row with no period inherits a fiscal label, month-year or date printed in those
    same fields; else it is `unverified` reason `no_period`.
12. (C1) A deck whose filing letter or cover names another listed company than the store's company (e.g. NAVKARCORP's
    filing letter: "released by the Ultimate Holding Company of Navkar Corporation Limited i.e. JSW Infrastructure
    Limited") gets `entity_scope='parent'` on every company/subsidiary row; it is never presented as the store
    company's. Industry/country/customer/peer rows keep their scope.
13. (C3) Disbursement rows are `loans.disbursement*`, not the `loans` stock; a hypothetical/adjusted phrase ("would
    have been", "but for", "pro forma", "excluding one-offs", "adjusted") sets `adjusted=1` and never verifies as the
    reported measure; a spindle count on a capex chart is `capacity.spindles`; near-duplicate ids are canonicalised
    through the `measure_alias` table (`order_book_growth_yoy` -> `order.book_growth_yoy`) before the dictionary check.

Faithful to the T-230 stop line: a model-computed number (a sum, a share the slide did not print) is never verified;
an industry/country figure keeps `entity_scope`; an unmapped measure is kept and marked, never guessed.

Stage-A CLI (since T-253 a reading run also needs `--reader <name>`; there is no default):

```bash
python -m reality_engine.v2.observations --stores-root D:/RealityEngine/tg_build/measure10 \
    --sample 5 --ensure c08,c26 --seed 11 --limit 150 --workers 10 \
    --require "20792b21:14,f95278f2:20" --out .tmp/t230/obs.db
```

`--stores` takes store names/dirs/`.db` paths, `--stores-root` + `--sample` + `--seed` + `--ensure` pick a
reproducible sample, `--require doc_key-substring:page` forces evidence pages in, `--doc-types` defaults to `deck`,
`--limit` caps pages, `--resume` skips pages already written to `--out`. A page that is rerun replaces its own rows.
The resume reads the `page_read(doc_key, page, outcome, rows, read_at)` ledger: `rows`, `empty` (every reply row the
script dropped), `skip` (nothing to read) and `no_rows` (T-242: a page of a transcript window whose call reply parsed
but which named no row on this page -- a cover, disclaimer or signature page) are done and are not read again, while a
whole reply that is empty or unparsable and a cut-off tail (the reply at the 16,000-token cap, on a page at or after
the last page that gave rows) stay unrecorded and are retried. `reply_fail_share` divides those failures by the pages
attempted (`read + no_rows + parse_failures + errors`), not by the selected count. Code
`reality_engine/v2/observations.py`; tests `reality_engine/tests/test_transcript_window.py`.
`--skip-statements` drops an annual report's financial-statement and notes pages from the stored text layer before
any model call (stage F, below). The run stops (exit 2) when more than 20% of pages give an empty/non-JSON reply,
more than 10% of observations are quarantined, or the reader hits a quota window (after writing what it already read).

Stage-A pilot (21 Nov 2026, under the stage-A rules before Wolf's review): the command above on c08, c26 and the
seed-11 stores that hold routed deck pages (c47, c59, c85), 150 pages, 10 workers, 276 s: **3,001 observations --
2,397 verified (79.9%), 589 unverified, 15 quarantined (0.5%)**; 0 empty/non-JSON replies; 20 pages (cover letters)
had every row dropped as letterhead.
53 rows were verified by parts-sum. Still unverified: 534 unmapped measure ids (cash-flow, tax and ESG lines), 30
unit-family mismatches, 21 labels the model composed instead of copying. Evidence pages: c08 p14 holds the three
groups ("Projects Approved / Projects Under Review / Pipeline of Potential Projects") with `stage` set
(approved / under_review / potential), the FY25 177 -> FY28E 292 -> FY30E 400 path with `period_kind='estimate'`, and
all 16 values verified; LPG at Jaigarh 2.0 and Container (New Mangalore) 1.8 are now right (the flat read swapped
them). c26 p20 gives two series (`s1` tractor, `s2` M&HCV), `entity_scope='industry'`, FY20-FY24, all 10 values
verified. OPEN: on c08 the project-to-group assignment moved between pilot runs (Keni Port and Slurry Pipeline changed
group), so a group heading is verbatim-checked but its assignment to a map marker is not yet verified -- the group is
stored, never promoted to fact by a reader. Full detail `.tmp/t230/report_a.md`; tests
`python -m pytest -q reality_engine/tests/test_observations.py` (74 pass after stage F).

### Stage B (Wolf's review, 21 Nov 2026)

Wolf checked c08 p14 against the image: Container (New Mangalore) 1.8 and LPG at Jaigarh 2.0 are right (the earlier
"swap" note was wrong) and the box adds to 85.3 ~ 85. The groups come from **bar colour**: the 85 box and Jatadhar 30
are approved (177+30+85 = 292), Keni 30 is approved, Murbe 33 is under review and "Potential Projects 45" is
potential (292+30+33+45 = 400). Stage B adds/changes:

- `group_source` and `group_check` columns (above). The model must say whether a group is `printed` or
  `legend_inferred`; a script legend detector (two or more group names left-aligned and stacked within 140 pt) forces
  `legend_inferred` even when the model says `printed`, and a legend-inferred group or stage never verifies.
- The running-path check (rule 10): on c08 it flags the path rows and the stage components with `group_check='path_sum'`
  when the components add up, collapsing the 85 box against its 85.3 parts.
- `printed_axis` is checked verbatim like the label (rule 3).
- The measure dictionary grew to 112 measures (standard P&L, balance-sheet, cash-flow, tax, ratio and ESG lines) plus
  the then 72-entry `SCRIPT_LABELS` table (129 after stage G); labels still unmapped get one hy4 proposal each, stored with its reason and never
  applied.
- The reader retries 429/5xx with exponential backoff and logs every 429 with its IST time to `http_429`; it honours
  the `Retry-After` header. A `Retry-After` over 300 s is the shared Go key's quota window, not a burst: the reader
  stops, the page is not counted as a failure, and the run reports `stopped` with the seconds left. `--resume`
  skips every page that already has observation rows in `--out`, so a stopped run continues where it stopped.
  Workers default to 20.
- Scope: every routed `table_or_chart` page of doc_type `deck`/`investor_presentation` across all 91 stores is 4,702
  pages; adding the routed annual-report pages (39,845) gives 44,547, above the 15,000 cap, so stage B ran decks
  only; stage F (below) filters the annual-report pages and reads those.
- Full run (21 Nov 2026): 4,702 routed deck pages of the 91 stores (decks only; the routed annual reports were read
  in stage F after the statement filter). The first pass stopped at **1,892 pages** when the shared key hit its quota window at 02:55
  IST (`Retry-After` 8,832 s) with 44,012 observations; at 05:35 IST the same command plus `--resume` read the
  remaining 2,810 pages in 2,000 s with **0 errors and 0 429s** after the reset (1,892 pages skipped as already
  written). Total: **101,849 observations on 4,405 pages -- 42,101 verified (41.3%), 57,568 unverified, 2,180
  quarantined (2.1%)**; 297 pages gave no row (letterhead/cover). `group_source`: 28,248 printed, 715
  legend_inferred, 72,886 no group; `group_check='path_sum'`: 162 rows on 27 pages; 599 rows verified by parts-sum.
  The 3,218 logged 429s are all from the quota window; the resume logged none. 600 distinct unmapped labels got an
  hy4 proposal (21 with a measure), none applied. Report `.tmp/t230/report_b.md`.

### Stage C (Wolf's independent read B, 21 Nov 2026)

Wolf's seed-71 read of the stage-B verified sample: 24 right, 10 minor, 6 wrong (15% wrong). Stage C closes those
classes with script rules only (no new model trust):

- **C1 parent deck.** A subsidiary's store can hold the parent's deck (NAVKARCORP files "JSW Infrastructure Investor
  Presentation" under its own store; its filing letter says "released by the Ultimate Holding Company of Navkar
  Corporation Limited i.e. JSW Infrastructure Limited"). `doc_owner` reads three printed sources -- the filing letter's
  holding-company phrase, the cover line "<Company> Investor Presentation ...", and company names from the stores'
  `company` tables -- and sets `entity_scope='parent'` on the company/subsidiary rows of that document; such a row is
  never presented as the store company's. Industry/country/customer/peer keep their scope.
- **C2 unit and period gates.** A money/quantity row with no unit inherits it from `printed_axis`/`series_title`/label
  (`Particulars (INR Mn)` -> `INR mn`, `Rs in Crs` -> `Rs crs`, `spindles` -> count) or is `unverified` `no_unit`; a
  row with no period inherits a fiscal label/month-year/date from those same printed fields or is `unverified`
  `no_period`. A percentage/multiple/duration is never given a crore scale.
- **C3 measures.** `loans.disbursement*` is split from the `loans`/AUM stock (a "Disbursements Mix" axis no longer
  verifies as stock); `adjusted=1` on a hypothetical/adjusted phrase ("would have been", "but for", "pro forma",
  "excluding one-offs", "adjusted") and such a row never verifies as the reported measure; a spindle count on a capex
  chart is `capacity.spindles`; `measure_alias` canonicalises near-duplicate ids (`order_book_growth_yoy` ->
  `order.book_growth_yoy`) before the dictionary check. At stage C the dictionary held 120 measure ids and 18 aliases (259 ids and 108
  aliases after stage G).
- **C4 stage.** `stage` is set from a printed stage phrase in `group_path`; a legend/colour group still makes the row
  unverified, so a stage read off a coloured box never verifies.
- **C5 axis prompt.** The reader is asked for ONE printed axis line (no "Particulars (INR Mn) | FY22" joins); the
  period stays in its own field. `printed_axis` remains a verbatim check.
- **C6 `--recheck`.** A model-free pass over an existing DB re-applies C1-C3, the unit/period gates and every earlier
  check to the stored rows: only an inherited printed unit/period, a measure mapping or the grown dictionary may
  upgrade a row; a row that would verify with no new printed source keeps its stage-B status and the pass stops.
  860 pages whose rows were hit by C3 or C5 were deleted and re-read with the new prompt (`--resume`, 1,157 pages
  including the 297 empty ones), then rechecked. Results are in `.tmp/t230/report_c.md`. T-233 scopes the pass:
  `--only <selector.json>` (with `--baseline <db>`) rechecks or re-reads only the selected stores/doc_keys/pages or
  SQL row predicate into a copy of the baseline; `reality_engine/scripts/regress.py` gates the copy against the
  golden sets (`docs/FIX_LOOP.md`).

Stage-C results (21 Nov 2026). Recheck on a copy of `.tmp/t230/obs_91.db`: 153 rows upgraded from a printed source
(unit/period/measure), 9,648 downgraded, **0 unproven upgrades** (241 rows kept their stage-B status on a hard
reason: parts-sum or scale), 2,124 parent rows. The 860 C3/C5 hit pages were deleted and re-read with the new prompt
(1,157 pages including the 297 empty ones): 45,115 observations, 0 errors, 0 429s, then a second recheck (0 upgrades,
49 downgrades). Final `.tmp/t230/obs_91_c.db`: **102,398 observations on 4,453 pages -- 65,700 verified (64.2%),
34,489 unverified, 2,209 quarantined (2.2%)**; before stage C the same DB had 42,101 verified of 101,849. The axis
failure class fell from 39,474 rows to 1,179; 16 verified rows keep a printed line containing "|" because the page
prints that line verbatim. C1:
2,116 rows across 20 NAVKARCORP documents set `parent` (no other store changed). C2: 5,600 rows unverified `no_unit`,
12,554 `no_period`. C3: 536 rows `adjusted=1`; 611 rows had their measure remapped; disbursements now
`loans.disbursement*` (475 verified).
Verified share before -> after: capacity.* 2,428/3,055 -> 1,072/3,051 (the C2 gates take map values with no period);
order.* 408/659 -> 335/666; revenue.* 3,480/4,693 -> 3,525/4,661; loans* 1,386/1,846 -> 1,657/2,051; mix.*
2,198/2,467 -> 1,466/2,394. The cited rows: 27237 parent/verified; 94503 and 42244 parent/unverified `no_period`
(their group is a coloured box, no printed `group_path`, so no stage is invented); 59840's page re-read gives
`loans.disbursement_mix` Agricultural loans 185 Q2FY24 (id 112041) verified; 52167's page re-read gives the
hypothetical 7.1% as `adjusted=1`, unverified (id 125001); 13600 `capacity.spindles`, unverified `no_unit`/`no_period`;
4329 unverified `no_unit`/`no_period`. Tests: 51 in `test_observations.py`.

### Stage D (Wolf's independent read C, 21 Nov 2026)

Wolf's seed-113 read: 44 right, 2 minor, 4 wrong of 50 verified (8%, from 15%). Stage D:

- **D1 scale from the unit text.** 'in M', 'Mn', 'Mio', 'Million' -> 1e6; 'Cr'/'Crore' -> 1e7; 'Lakh'/'Lac' -> 1e5;
  'Bn' -> 1e9; `'000`/'thousand' -> 1e3, read from the unit, `printed_axis`, series title and the page header line. A
  money row whose unit names a scale but whose stored scale is 1 is `unverified` `scale_unread`. 388 rows with "in M"
  (1,933 money rows in all) had their scale fixed; id 16451 (₹ in M) is ₹20.0 M and verified.
- **D2 basis.** `basis` is standalone/consolidated from the column header, series title or page title; when both words
  are printed it is read from the header x-position against the value's word box. Two values with the same
  measure/label/period/series must differ in basis or all are unverified `basis_conflict`. 40,324 rows got a basis
  (10,328 standalone, 29,996 consolidated); 2,378 conflict groups (6,036 rows) downgraded; ids 137487 (660.65
  standalone) and 137489 (678.70 consolidated) are both verified.
- **D3 bridge/waterfall.** `series_kind='bridge'` when the page prints a bridge/walk cue (or the first row is a
  "Reported" level); the steps are stored as `<base>.delta` (`ebitda.delta`, `ebitda_margin.delta`, `revenue.delta`,
  `pat.delta`) and unverified "bridge step of <base>, not a level". 622 bridge rows, 564 unverified; id 77964 is
  `ebitda_margin.delta`, not a segment's margin.
- **D4 subsidiary.** A page/series title naming a subsidiary ("AGPL's Standalone P&L") or another known company sets
  `entity_scope='subsidiary'`; 748 rows changed, 1,457 subsidiary rows in total, id 7731 is subsidiary and verified.
- **D5 stock as-of period.** For stock measures only (`capacity.*`, `aum.*`, `gnpa`/`nnpa`, `loans` stock,
  `order.book`, `count.*` outlets/plants/branches) an empty period takes the period printed in the page header, deck
  title or cover (`period_source='deck_period'`; renamed `deck_asof` by T-238 stage N), never the filing date; flows
  stay `no_period`. 3,130 stock rows got
  the deck period; `capacity.*` verified 1,072 -> 1,886. Director/tenure rows are `quarantined` `not_a_measure`, and a
  value that only appears on an axis-tick line is `unverified` `axis_tick`. Stage H replaces stage D's
  multiple-of-1000 test (which missed a labelled value that happened to equal a tick) with the page's own tick
  ladder: the longest run of bare-number lines with a constant step (>=4 numbers), and any value that is one of
  those ticks and appears nowhere else is a tick, while one printed data label settles it as a value. A
  `count.plants` row stated in a sentence ("All 3 plants are within ...") no longer takes the deck period.

Recheck into `.tmp/t230/obs_91_d.db`: 1,484 upgrades, 2,969 downgrades, 0 unproven, 148 kept on a hard stage-C
reason. Final: 102,398 rows / 4,453 pages -- **64,215 verified (62.7%), 35,954 unverified, 2,229 quarantined**. Report
`.tmp/t230/report_d.md`; tests 61.

### Stage E (Wolf's independent read D, 21 Nov 2026)

Wolf's seed-131 read: 42 right, 6 minor, 2 wrong of 50 verified (4%); the deck-period sample was 3 right, 2 minor,
5 wrong. Stage E narrows and corrects the deck-period/basis/CAGR classes:

- **E1 deck-period scope.** A row takes the deck period only for a true stock (`capacity.total`/`add`,
  `count.*` outlets/branches/plants, `gnpa`/`nnpa`, `loans` stock, `order.book`, `aum.*`) and a `capacity.*` row only
  when its stage is operating, or its stage is empty and the page prints installed/existing/current/commissioned; a
  potential/approved/under-construction/planned/"can be further enhanced"/"being set up"/"under progress" row, a
  capacity.utilisation/growth_multiple (a rate) or an EPC track-record row ("executed/commissioned for", "projects
  completed", "qualification") gets no deck period. **123 of the 865 verified deck-period capacity rows with an
  empty stage survive**; 1,294 deck-period rows were cleared.
- **E2 deck-period source.** The presentation's own cover/title page (pages 2-6, filing letters skipped by their
  "BSE Limited / Dear Sir / Sub: / Regulation 30 / To," lines) or the page header, never the filing letter date;
  1,434 rows were re-dated from the cover and 1,294 cleared. Since the change, `deck_period` verified falls
  1,193 -> 404. (T-238 stage N renamed the stored value to `deck_asof` and recheck renames old rows.)
- **E3 basis from a heading/footer line.** `basis` also reads a group heading or a page footer line with the word
  ("Consolidated (in INR Cr.)", "Standalone- (Figures in Crores)"); 43,847 rows now carry a basis (1,293 more), 2,342
  conflict groups remain unverified. A10 (NELCAST "Consolidated (in INR Cr.)" in group_path) is consolidated and
  verified.
- **E4 CAGR.** A growth row on a two-point multi-year span (or a printed "CAGR") becomes `*_growth_cagr` with
  `period_kind='span'` and the printed span (`FY21-FY24`), never `*_yoy`; 194 rows converted. A12 (DIVGIITTS +12%
  FY21-FY24) is `revenue_growth_cagr`, span, verified.
- **E5 `MT` scale.** A bare `MT` verifies only when the page prints million tonnes/MMT/MTPA (-> 1e6) or
  tonnes/metric tonnes (-> 1); otherwise `unverified` `scale_ambiguous`. 174 MT rows resolved, 399 remain ambiguous
  (A46 NAVKARCORP 1.8 MT is unverified). The rules' stop gate held: 0 rows verified without a printed source
  (143 kept on a hard reason).

Recheck into `.tmp/t230/obs_91_e.db`: 56 upgrades, 1,150 downgrades. Final: 102,398 rows / 4,453 pages --
**63,121 verified (61.6%), 37,048 unverified, 2,229 quarantined**. Report `.tmp/t230/report_e.md`; tests 68.

### Stage F (annual-report pages kept: operating only, 21 Nov 2026)

The goal: spend the spare hy4-flash-free quota on the annual-report visuals that hold capacity, plant, segment,
volume and order figures, not on the statements the stores already hold from XBRL (of the 1,837 verified rows of the
300-page pilot only 47 were operating measures). `--skip-statements` drops a page before any model call when its
stored text layer prints a financial-statement or notes heading: Balance Sheet, Statement of Profit and Loss, Cash
Flow Statement, Statement of Changes in Equity, Notes to (the) (Standalone|Consolidated) Financial Statements,
Notes on Accounts, Schedules to the Financial Statements, Note No., Independent Auditor's Report (and its
annexures), Form AOC-1, MGT-9 / extract of the annual return, Section 197(12) remuneration / particulars of
employees, CSR spend, shareholding pattern, share price data, plus the sibling statutory-report headings the same
pilot pages carry: notice / AGM / e-voting / explanatory statement, Secretarial Audit Report / Form MR-3, corporate
governance report / code of conduct, related-party tables, and the BRSR section. Two carve-outs keep the operating
pages: a notes page that prints a segment-reporting table (segment information, geographical segment, revenue by
location/customer, customer concentration, sale of goods/services) and a BRSR page that prints the plant-location
table. The test is line-based: a printed heading starts its line and is short (<= 14 words), so an MD&A sentence
that mentions the balance sheet, a lowercase sentence fragment, or a line ending in a full stop is not a heading; a
page with no text layer is kept. Code: `statement_page_reason`, `page_texts`, `filter_statement_pages`,
`pages_from_store(..., skip_statements=True)`; the run reports kept/dropped counts and the reason mix as
`statement_filter` in the stats JSON plus one stderr line.

`seed_stores` now receives `--doc-types`; it was seeded on decks before, so `--sample 91 --doc-types annual_report`
picked only the 61 stores that hold routed deck pages. With the fix all 88 stores that hold routed annual-report
pages are picked (91 store dirs, 3 with no routed annual-report page).

Measured on the 290 pilot pages (`.tmp/t230ar/obs_ar_pilot.db`, the seed-11 300-page pilot): **kept 152, dropped
138 (47.6%)** -- notes 81, governance 8, notice 6, profit_and_loss 5, note_no 5, changes_in_equity 5,
secretarial_audit 5, audit_report 5, csr_spend 4, brsr 3, related_party 3, cash_flow 2, balance_sheet 2,
share_price 1, aoc1 1, remuneration 1, shareholding 1. Pages with a verified operating row (capacity/order/volume/
production/mix, plant/outlet/customer counts, revenue rows carrying a segment/product/geography) **17 of 18 kept
(94%), rows 69 of 71 (97%)**; the one dropped page (MANINFRA p142) is a related-party note whose two `mix.share`
rows are not operating measures. Under the brief's literal measure-name list (any `count.*`/`revenue.*` row,
including board-meeting counts and statement revenue lines) 25 of 27 pages are kept (93%). The brief's 70% drop
target is NOT met on this page set (47.6%): about half of the routed annual-report pages are BRSR/governance/notice/
statutory tables (kept for their plant counts or not a statement) or notes continuation pages whose stored text
carries no printed heading; a heading filter cannot identify those without dropping operating pages. On all 88
stores' **39,845** routed annual-report pages the filter kept **22,586** and dropped **17,259 (43.3%)** (notes 9,744,
note_no 1,242, governance 1,135, balance_sheet 714, profit_and_loss 622, notice 523, audit_report 480,
changes_in_equity 468, brsr 463, cash_flow 430, secretarial_audit 361, csr_spend 328, related_party 282,
remuneration 237, aoc1 123, shareholding 94, share_price 7, mgt9 6). Tests:
`test_observations.py` 74 passed (6 new stage-F tests).

Run (21 Nov 2026): `python -m reality_engine.v2.observations --stores-root D:/RealityEngine/tg_build/measure10
--sample 91 --doc-types annual_report --skip-statements --limit 100000 --workers 20 --resume
--out .tmp/t230ar/obs_ar_91.db` (`--limit` is raised from its 150 default; the kept pages are 22,586). The selection
was 22,442 pages after `--resume` skipped the 144 already written by the 150-page smoke pass. The worker's time
budget stopped the pass after **2,217 pages / 44,897 rows -- 8,518 verified (19.0%), 34,993 unverified, 1,386
quarantined (3.1%)** from 271 documents: 1,235 verified operating rows, 1,068 of them core operating (capacity /
order / volume / production / mix, plant-outlet-customer counts, revenue with a segment/product/geography). No 429
and no failed reply were logged; the quarantine gate held. The remaining 20,225 pages are resumable with the same
command. Report `.tmp/t230ar/report_f.md` (30 random core-operating rows with their page excerpts, seed 51).




### Stage G (dictionary expansion, applied 21 Nov 2026 after Wolf's review)

Owner: grow the KPI dictionary before more decks are read. Stage G mined `obs_91.db` and `deck_figures.facts`,
wrote the proposal (`.tmp/t230g/dictionary_proposal.csv`), Wolf reviewed it with corrections, and it is now in
`observations.py`; stage H keeps away from the dictionary tables.

- Applied: **259 measures (128 + 131)**, **108 aliases (18 + 90)** and **129 label maps (72 + 57)**. Every measure
  now carries a T-228 driver-tree node or `none: <reason>` -- the 131 new rows and the pre-existing 128, whose
  `balance.assets`/`profit.pat`-style nodes were not the tree. Node counts over the 259: cost.other 25,
  capacity.add 17, margin.ebitda 16, revenue.total 14, revenue.volume 13, debt.level 11, working_capital.days 11,
  capex.amount 9, revenue.order_book 7, equity.shares 5, cost.raw_material 5, revenue.price 4, debt.cost 4,
  cost.employee 4, margin.gross 3, revenue.mix 2, cost.power_fuel 1, equity.dividend 0 (no dividend measure yet),
  `none:` 108. The `none:` reasons: 40 balance-sheet lines, 8 cash-flow lines, 7 accounting results, 7
  non-financial metrics, 5 market-level metrics, 4 below-EBITDA profit lines, 4 tax lines, 4 balance-sheet totals,
  3 lending flows, 3 accounting totals, 3 return ratios, 2 geographic footprint, 2 asset stocks, 2 efficiency
  ratios, and one each for geography, loan ticket size, collection ratio, regulatory capital, regulatory filing,
  regulatory approvals, regulatory registrations, cash collection, unsold inventory, accounting line, share of
  associates, tax liability, working-capital stock, PAT margin.
- Units: **two families added** -- `energy` (MU/MWh/GWh/kWh; `generation.volume` is energy, not count) and `bps`
  (`ebitda_margin_change_bps`, `pat_margin_change_bps`, not percent). `percent` still accepts a printed bps unit
  (`CONVERT_FAMILY`) so stage-C rows stored with `unit_family='percent'` do not regress, while a `bps` measure
  does not accept `%`; `energy` requires a printed unit. The `*_days` ids are `time` (the family a printed `days`
  resolves to), checked: working_capital_days, inventory_days, debtor_days, payable_days, cash_conversion_cycle.
- Split-by-family routing (Wolf's correction): `gnpa`/`nnpa` are `gnpa_pct`/`nnpa_pct` (percent) beside
  `gnpa.value`/`nnpa.value` (money); a mixed-family id is never aliased wholesale. `gross_npa` aliases to
  gnpa.value and the label maps "gnpa"/"gross npa"/"gross npas at the end of period/year" route its percent rows
  to gnpa_pct through the unit guard (same for nnpa and "net npa"). `net_debt_equity_ratio`, `debt_to_equity_ratio`
  and `carpet_area` have no alias: their labels map only when the unit fits, so the money rows stay unmapped
  ("not this measure"), never merged into a ratio.
- The label-map unit guard (`_label_unit_fits` in `canonical_measure`) applies a label map only when the printed
  unit's family fits the mapped measure; without it 63 verified percent rows labelled
  "Net Profit"/"Sales Revenue" would be downgraded. `is_stock_measure` now covers `outlets|branches|atms|stores`
  and both GNPA/NNPA ids (D5 deck period).
- Coverage: rows whose measure names a dictionary id rise 83,487/102,398 (81.53%) -> 93,266 (91.08%). The 429
  verified rows that changed measure (0.68% of 63,121, under the 5% stop line) are all alias/label reasons, checked
  row by row with 0 unexplained: 271 Polyplex "Crude Oil - $/Barrel" (revenue.price -> crude_oil_price), ~126
  deferred-tax-asset rows (deferred_tax/current_tax_assets_net -> deferred_tax_assets_net), 62 "Cost of revenues",
  1 "Operating Revenue".
- **Recheck** (`--recheck` into `.tmp/t230g/obs_91_g.db`, 122 stores holding the pages, no model call): **7,203
  upgrades, 0 downgrades, 0 unproven upgrades**; verified **63,121 -> 70,324 (61.6% -> 68.7%)**, unverified 37,048
  -> 29,845, quarantined 2,229 unchanged; 111 of the 131 new measures carry stored rows (7,364 verified on them);
  4,786 rows had a measure mapped; 143 kept their stage-E status on a hard reason (parts-sum / scale).
- **Regress gate** (`regress observations --db .tmp/t230g/obs_91_g.db --baseline obs_91.db`): 117 still right,
  14 fixed, 41 still wrong, 8 changed (all intended: spindles, disbursement, outlet-count and GNPA ids) and **1
  newly broken -- the known RSYSTEMS `ebitda.delta` row 118618, identical in the baseline, which stage H fixes**,
  so the gate passes under its exception.
- Evidence, unchanged: 102,398 observations on 4,453 pages (63,121 verified, 37,048 unverified, 2,229
  quarantined), 2,870 distinct measure ids, 10,637 normalised labels; `deck_figures.facts` 13,569,583 facts /
  1,578,040 distinct free-text metric strings; `measure_proposal` unusable (300 of 600 rows OSError, 279 with no
  measure, 21 named); the sector field is "General Diversified" for 52 of 61 observed symbols and blank for 9, so
  the proposal's `sector_set` is the measure's own sector meaning.
- Not mapped on purpose (kept unverified): page/slide/section/letter references, tenure/years-of-experience, ESG
  scores and reduction percentages, rankings/awards, shareholding percentages, real-estate unit counts printed
  under a "Sub-total" label, packaging PCR wording, tariff rates.
- `norm_label` fix applied with this change: the list-mark regex now requires a bracketed or space-terminated mark,
  so the 15 previously dead `SCRIPT_LABELS` entries (cost of goods sold, inventories, cash generated from
  operations, diluted eps, lease/direct-tax/deferred-tax lines, ...) fire and a bare leading letter is kept.
- Tests: 83 in `test_observations.py`, 9 of them stage G (a node for every measure, aliases and label maps resolve
  to a dictionary id, the family-split aliases, the label-map unit guard, `norm_label` list marks, energy/bps
  families, outlets/atms/stores deck period, an energy row's unit gate, and the seeded dictionary/aliases).



### Stage H (picture-reading fixes, 21 Nov 2026)

Wolf's visual audit (`D:/RealityEngine/t230/wolf_visual_audit.md`) graded 24 deck pages by picture type: recall is
93-98% on every type, precision is not -- maps 61/131 correct (47%; 71% without CONFIPET's three-map page),
unlabelled/sparse charts 68/112 (61%), diagrams 48/51 (94%), labelled bars 110/116 (95%) -- and 3 of 11 graded page
defects (22 rows) were invented values. Stage H fixes the reader before the 403-company deck reading (T-232):

- **Prompt** (`PROMPT`): never estimate a value that is not printed (a bar/line/slice with no number is left out, never
  read off the gridlines; axis ticks, legend years and scale-line numbers are not data); a forecast/guidance case
  (E/F suffix, "Guidance"/"Target"/"Est.", shaded/hatched bar) keeps its printed number with `period_kind`
  `estimate`/`target`, never `actual`; one `series_id` per map panel with that panel's printed title as `series_title`,
  and a map value gets a `geography` only from the place name printed next to it (a pin with no printed name has
  neither); a stacked bar's segment label is the part's `printed_label`/`segment` and never the total (`is_total` only
  for a printed "Total"); a waterfall's first and last bars are levels; a rank ("top 10 customers") is a count, not a
  share; text inside an image is copied where readable, never estimated.
- **Axis ticks (H2, `page_tick_values`, `is_axis_tick`)**: a value whose only text-layer match is a tick ladder cannot
  verify. A PDF often extracts each tick as its own word/line ("0", "1,000", "2,000" ...), so the ladder is read
  across the page: the longest run of bare-number lines with a constant step (>=4 numbers) is the axis; a value that
  is one of those ticks and appears nowhere else on the page is `unverified` reason `axis_tick` (POLYPLEX p51's seven
  "verified" bar-height estimates, MANINFRA p94, AFCOM p25). One printed data label anywhere on the page settles it.
- **Image-only text (H5)**: `evaluate_status(row, text, measures, raw_text, ocr_text)` checks the text layer first and
  the page image's OCR second; a value found only in the OCR verifies with the new column
  `observation.text_source='ocr'` (otherwise `text_layer`). A value neither source carries is `unverified` reason
  `image_text`, **never quarantined** (CONFIPET p34: 37 correct rows had been quarantined). OCR comes from the store's
  own `<store>_ocr.db` words first (`page_words.sibling_ocr_db`, no call); T-238 makes a page whose text layer is
  unusable read from those words (section 17.w), and drops the dead Kilo Dots default (the id answered 404 on 21 Nov):
  no OCR model is called unless `T230_OCR_READER` names one, and a failed call leaves the page `image_text`.
- **Maps (H3)**: `split_panels` makes each printed panel title its own `series_id` (and its `segment`) on a map-like
  series (>=5 distinct places among `count.*` rows), so three maps on one slide stop being one series.
  `apply_geography` re-reads each map pin's place from the text-layer word boxes: the nearest printed place name within
  the call-out gap (14 pt, `reference_geom`'s label gap) wins -- which also un-swaps neighbouring call-outs -- and a
  pin whose place is not printed next to it loses its geography and is `unverified` (`geography_not_printed`).
  `apply_map_orphans` drops a `count.*`/`capacity.*` value with no printed label, axis or place that sits in a bare
  list of >=5 such rows (ESAF p28's 25 state-less pins; POLYPLEX's unlabelled bar heights).
- **Waterfall (H4, `apply_series_kind`)**: the bridge cue must be printed on **this series** (title or first label),
  never anywhere on the page -- RSYSTEMS p7 has an "Adj. EBITDA Bridge" panel beside its revenue trend, and the
  page-wide word had turned every multi-row series into a bridge (row 118618, a level, became `ebitda.delta`). Only
  the middle bars become `*.delta`; the first and last bars stay levels of the walked measure, and a step the old rule
  stored on a series that no longer qualifies goes back to its level measure.
- **Stacked bars (H4, `apply_stacked_parts`)**: in one series/period/unit/scale the row equal to the sum of the others
  is the printed total and every other row is a part (`_part`); a part with no label takes its `segment` as the label
  and a part carrying the total's own `*.total` measure is `unverified` (`stacked_part`). A rank is a count
  (`apply_rank_count`): a percent measure whose label says "top N" and whose value is that N (no % printed) becomes
  `count.customers` and never verifies as a share.
- **CAGR (H4)**: a growth row whose printed phrase is "<value> CAGR" (e.g. "27.8% CAGR") is a CAGR, not a YoY.
- **Counts (Wolf, 21 Nov)**: a `count.*` row needs no printed unit -- the count is the unit -- so it no longer fails
  the C2 `no_unit` gate (1,161 `count.outlets` rows; 115 verified). A `count.plants` row stated in a sentence ("All 3
  plants are within 15-110KM ...") does not take the deck's as-of period: it is not a dated stock row.

T-233 fix loop: one selector of the audit pages plus every page with the same defect signature (SQL on the baseline:
bridge steps, stacked `capacity.total`+`capacity.add`, per-state pins, top-N shares, >=5-place map pages, verified
bare-number capacity rows) -- 359 (document, page) pairs over 234 documents; the recheck iterated 1,932 pages / 8,127
rows. Commands, baseline `D:/RealityEngine/t230/obs_91_g.db` (stage G):

```bash
python -m reality_engine.v2.observations --recheck --out .tmp/t230h/obs_91_h.db \
  --baseline D:/RealityEngine/t230/obs_91_g.db --only .tmp/t230h/sel_script.json --stores <the 91 stores>
python -m reality_engine.scripts.regress observations --db .tmp/t230h/obs_91_h.db \
  --baseline D:/RealityEngine/t230/obs_91_g.db
```

Scoped recheck: 1,932 pages / 8,127 rows, 196 verified upgrades, 106 downgrades, 262 map orphans dropped, 1,209
geographies re-read/cleared, 267 stacked parts, 1 rank count, 212 bridge measures corrected, 39 deck periods
cleared from plant counts stated in a sentence, 0 unproven upgrades, 6 rows kept behind a hard reason. Gate:
**still right 118, newly broken 0, fixed 18, still wrong 37, changed 8** (baseline diff added 204 / removed 410 /
status changed 462). Scoped re-read of the 24 audit pages (the selector's document x page product is 90 pages,
400 s, 1,738 observations, 0 errors): **still right 118, newly broken 0, fixed 18, still wrong 36, changed 9**.

The 11 graded audit page lines: **7 fixed** -- ESAF p28 (25 state-less pins gone), POLYPLEX p51 (7 verified bar-height
estimates -> 0), POLYPLEX p31 (top-10 rank no longer a 10% share), POLYPLEX p11 (waterfall closing 24.5 a level),
TCC p17 (blueprint 100 MW no longer carries an unprinted FY27), OCCLLTD p26 (stacked segments no longer a bare
`capacity.total` list), NELCAST p17 (plant count no longer takes the deck period). **4 still wrong**: POLYPLEX p56
(an unlabelled guidance bar stored as `ebitda` 26 -- the prompt now omits unlabelled bars; the row is from the old
read), AFCOM p25 (9 y-axis ticks still stored, now `unverified` as the brief requires, not dropped), JGCHEM p4
(99.25% still bound to India: the page has fewer than five count places, so the map rule does not fire), KROSS p13
(27.8% is a CAGR but the word is only in the arrow image; the text layer prints the number alone). Audit pages in
all: rows 417 -> 380, verified 110 -> 104, with the map pages' wrong bindings cleared rather than kept, and 108
rows flagged `image_text` instead of quarantined.

Tests: `reality_engine/tests/test_observations.py` -- 97 passed (15 stage-H tests: tick ladder, one tick per line,
image_text + OCR verify, waterfall opening/closing levels, a page bridge not leaking to another series, un-converting a
stale step, stacked part + label, rank count, map call-out binding/unbinding, map orphan drop, three panels split,
printed CAGR, count row without a unit). `reality_engine/tests/test_regress.py` 17 passed. Typecheck clean
(`code-tools typecheck` on `observations.py` and `test_observations.py`).

### Stage I (generalisation fixes from the first new-company read, 21 Nov 2026)

Wolf's first independent read of the 394-company deck set (`D:/RealityEngine/t232/wolf_read_decks394_a.md`) graded
50 verified rows (37 right / 7 minor / 6 wrong, 12%) plus 10 unverified (9 right values, 6 held by a check) and showed
that the rules tuned on the 91 companies do not all generalise. Stage I is script-side only: no model call, every fix
applied by `--recheck` and gated by the golden sets.

- **I1 per-unit scale.** A measure whose dictionary family is `money_per_unit` (EPS, Rs/kWh, Rs/sq ft, per tonne,
  book value per share ...) never takes a crore/lakh/million scale: `apply_per_unit_scale` resets it to 1 after the
  scale is read, and the `scale_unread` gate now applies to `money` measures only (a per-unit unit's scale word belongs
  to its numerator, not to the value). `tn`/`trillion` read as 1e12 (`SCALE_WORDS`, `MONEY_SCALE_RE`, `D_SCALE`,
  `UNIT_SCALE`). Ids 974 (`revenue.price` 5.53 Rs/kWh) and 20613 (`eps` 4.57) come out scale 1; 22406
  (`market.value` 38.5 Rs tn) comes out 1e12.
- **I2 axis ticks only on charts.** `is_statement_table` (a statement page via `statement_page_reason`, or a
  series/axis titled Balance Sheet / P&L / cash flow / "Particulars") suppresses the tick-ladder check, so a table
  cell is never an axis tick (id 27274 ASTRAMICRO "Intangible assets 3" now verifies). `statement_page_reason` is
  `lru_cache`d because every row of a page asks it.
- **I3 a comparison word is not a period.** `NOT_A_PERIOD_RE` / `period_is_printed` reject "Y-O-Y", "YoY", "QoQ",
  "YTD", "growth", "CAGR", "Present", "Current", "vs", "total". A stored comparison word is cleared and the period is
  re-read from the printed axis/series/group/label (and, only for a cleared comparison column, the page header); else
  it is `no_period`. A row with no period at all keeps the old rule, so a page header never invents one (id 12734
  BRAHMINFRA comes out unverified `no_period`).
- **I4 unit families.** `area` is matched before `money` ("lakh sq ft", "mn sq. ft." are area, not money) and `energy`
  gains `BU`, `MU`, "million units", "billion units"; the recheck recomputes `unit_family` from the printed unit on
  every row (previously only a row with no unit was inferred). Ids 18095/22215 (area) and 7916 (billion units,
  generation) now verify.
- **I5 Unicode dashes.** `norm_match` reads U+2010-U+2015 and U+2212 as "-" (NBSP already collapsed by `\s`); the
  value and label/axis/group checks use it, so a model-written ASCII hyphen matches a printed Unicode one (id 527).
- **I6 dictionary.** `area.delivered`, `area.under_construction`, `water_intensity`, `water_intensity_reduction`,
  `energy_intensity`, `energy_intensity_reduction` (ESG and real-estate, driver node `none: ...`) and
  `demand.peak` ("Peak demand (power)", capacity) -- 266 measures. Only the model ids observed in the two stores are
  added as `MEASURE_ALIASES` (`area_delivered_recognized_for_revenue`, `area.carpet_delivered`,
  `water_consumption_intensity_reduction`, `peak_demand`, ...), plus the observed printed labels "peak demand",
  "area delivered", "area under construction", "water intensity", "energy intensity".
- **I7 lower bound and entity scope.** A printed threshold sets the new column `value_kind='lower_bound'` and the row
  never verifies as the actual figure: "crossed ..." anywhere on the row's label, or a label ending in
  "more than / over / exceeds <number>" ("over Rs. 40,000 Cr"). A cue inside a longer sentence ("bank balances other
  than above", "more than doubled to 816.89") is not a bound on this figure -- the first draft flagged 536 verified
  rows on the 91 and was tightened to 67 (48 verified), the intended class. A market-size / peak-demand row whose own
  printed words name India takes `entity_scope='country'` (geography alone does not: AFCONS' industry figure keeps
  `industry`). Ids 18288 (TAKYON "Crossed revenue milestone of Rs 35 Crores") and 20160 (peak demand 243 GW ->
  `demand.peak`) are fixed.
- **I8 footnote basis.** `footnote_basis` reads a printed note such as "FY23 & FY24 financial numbers are on Standalone
  basis" and overrides the page basis for that period only (id 20120 RAJESH FY24 -> standalone; 77 rows here).
  T-242 deck: a footnote that pairs two or more periods with their own bases ("FY26 CONSOLIDATED, FY25 STANDALONE",
  or two lines "FY26 Consolidated" / "FY25 Standalone") gives each number row its period's basis with
  `basis_source='page_footnote'` (`page_footnote_bases`; fiscal years normalise FY26 / FY2026 / FY 2025-26 -> '26,
  and only an annual period matches, so "Q1 FY26" is untouched; one pairing or none is left to the rule above and
  the page rules).
- **Schema:** `observation.value_kind TEXT NOT NULL DEFAULT ''` (SCHEMA + `MIGRATIONS`, so an old output DB migrates).
  Golden lines may gate on it because `diff_fields` reads any row column.
- **Build/recheck parity:** `build_observations` now takes `head = page_head(page_text)` from the raw page text; the
  collapsed whole-page `page_head(text)` had made a fresh read and `--recheck` disagree about basis, subsidiary and
  header scale for every row.

Golden: the read's 60 graded rows are appended to `reality_engine/tests/golden/observations.jsonl` (241 lines: 230
rows + 11 pages; RIGHT 159, MINOR 44, WRONG 27) keyed as T-233 does (`key` from the page's printed identity, `identity`
without the fields a fix changes). Stage L appended 24 annual-report rows (`t230/stageK_read/grade{1,2,3}.md`), so the
file now holds **265 lines: 254 rows + 11 pages; RIGHT 170, MINOR 53, WRONG 31**. The three right-to-hold unverified
rows carry `status: "unverified"` and expect only
the fields Wolf verified; SBCL's image-only CAGR row is a MINOR (period span), the other six unverified rows are MINOR
false negatives the fixes above close. One pre-existing golden line was corrected: read B #26 (VIDHIING eps) was
parsed with scale 1e7 although the same read prints scale 1 -- the line contradicted its own source, it was not
re-keyed by a fix.

Recheck (model-free, full DB -- every rule is global, so no page selector), baselines copied first:

```bash
python -m reality_engine.v2.observations --recheck --out .tmp/t230i/obs_decks394_i.db --stores <104 decks403 stores>
python -m reality_engine.v2.observations --recheck --out .tmp/t230i/obs_91_i.db --stores <91 measure10 stores>
python -m reality_engine.scripts.regress observations --db .tmp/t230i/obs_decks394_i.db \
  --baseline <obs_decks394.db> --golden <the 60 new lines>
python -m reality_engine.scripts.regress observations --db .tmp/t230i/obs_91_i.db \
  --baseline D:/RealityEngine/t230/obs_91_h.db --golden <the 181 existing lines>
```

The two DBs hold disjoint companies, so each run is gated with its own golden subset (`regress --golden`); the
shipped file holds both. New companies: 1,071 pages / 27,801 rows, **verified 16,284 -> 17,683**, unverified 11,480 ->
10,081, quarantined 37, 1,808 upgrades / 409 downgrades, 0 unproven: 327 per-unit scales (+27 trillion), 838 table
ticks kept, 145 comparison periods cleared, 1,432 unit families, 264 measures remapped, 142 dashed labels matched, 77
footnote bases, 45 country scopes, 13 lower bounds. Gate: **still right 40, fixed 14, still wrong 6, newly broken 0**
(baseline diff added 239 / removed 239 -- the measure renames -- status changed 1,792). The 91-company base: 4,453
pages / 102,074 rows, verified 70,387 -> 69,926, unverified 29,760 -> 31,997, **quarantined 1,927 -> 151** (1,776 rows
held by the superseded "value_text not in the layer" rule become `image_text` unverified, as stage H intended; the
stage-H recheck was scoped and never re-evaluated them), 426 upgrades / 887 downgrades, 0 unproven: 908 per-unit
scales (+201 trillion), 440 comparison periods cleared, 1,252 dashed labels, 632 unit families, 18 table ticks, 67
lower bounds, 162 country scopes, 1 footnote base. Gate: **still right 118, fixed 18, still wrong 34, changed 11,
newly broken 0**.

Known effects of a full recheck (not stage-I regressions, no golden row moves): the axis-tick and parts-sum losses
noted here are fixed by stage J below.

### Stage J (the two review findings, 21 Nov 2026)

Stage I's two remaining losses were rows that had been right: an axis-tick ladder read from only four evenly spaced
data values, and parts-sum proofs dropped because the total flag lived only in the model reply. Both are fixed
script-side:

- **Axis-tick ladder (J1).** `TICK_LADDER_MIN = 5` (was 4) in `_tick_ladder` and `page_tick_values`: POLYPLEX p48's
  0.20/0.21/0.22/0.23 run is not an axis. Two structural gates join it: `_is_table_rows` treats a page with three or
  more runs of five-plus consecutive bare cells as a label-then-column table (FAZE3Q p13 "Key Ratios Summary"), and
  `_label_beside_value` treats a printed text line directly above/below the value as its data label (FAZE3Q's
  "11%" then "ROE^"), never an axis tick. On obs_91 **523 of the 543 verified rows stage I lost to axis_tick come
  back**; the 20 that stay are values still inside a chart ladder with no label beside them.
- **Parts-sum proof survives a recheck (J2).** `observation.is_total INTEGER NOT NULL DEFAULT 0` (SCHEMA +
  `MIGRATIONS`, written by `write_rows`) records the model's printed-total flag at read time. `--recheck` now calls
  `apply_parts_sum` (it never did) with `_is_total` derived by `derive_is_total`: the stored column, else a printed
  label "Total"/"Overall"/"Consolidated total"/"... total", else the row the stacked-parts arithmetic picks. Rows the
  parts sum re-proves get `_proof`, so they count as upgrades and survive the refusal gate. Restored: **129 of the 141
  rows on decks394** and 86 on obs_91 -- **135 of the 144 known losses now verify**; the 9 SAIL "Total Sales" groups
  stay unverified because unrelated sibling rows join their sum (and their unit is the ambiguous "MT"). A fresh read
  persists the model's flag, so a future recheck needs no derivation at all.
- **regress serves several DBs (J3).** `regress` grades only the golden lines about companies the DB holds (symbols
  read from the DB's own `symbol` column) and reports the rest as `skipped_other_db`; an empty DB keeps every line.
  Both gates now run the whole shipped golden file with no `--golden` subset: decks394 grades 60 lines (181 skipped)
  and obs_91_h 181 (60 skipped).

Recheck (same commands as stage I, holder store lists so the still-running deck build cannot move the company index):
decks394 1,071 pages / 27,801 rows, **verified 16,284 -> 18,008**, unverified 11,480 -> 9,756, 2,004 up / 280 down /
0 unproven, 1,106 tick flags cleared, 2,480 totals stored, 129 parts sums restored. Gate (whole golden file):
**still right 40, fixed 14, still wrong 6, newly broken 0** (181 lines skipped). obs_91_h 4,453 pages / 102,074 rows,
**verified 70,387 -> 70,578**, unverified 29,760 -> 31,345, quarantined 1,927 -> 151, 565 up / 374 down / 0 unproven,
630 tick flags cleared, 8,632 totals stored, 86 parts sums restored. Gate: **still right 118, fixed 18, still wrong
34, changed 11, newly broken 0** (60 lines skipped).

The six still-wrong new-company rows are unchanged (NAZARA's Smaash/Funky Monkeys revenue scope, BRAHMINFRA's period
text, VASCONEQ's lender line stored as borrowings, MALLCOM's under-construction floor, TVSSCS' sub-business mix, and
SBCL's image-only CAGR span).

Tests: `test_observations.py` 110 passed (stage-J: a four-value run is not a ladder, the stored total survives a
recheck, the label derivation) and `test_regress.py` 18 passed (a golden line for another company is skipped, not
broken). Typecheck clean on `observations.py`, `test_observations.py`, `scripts/regress.py`, `test_regress.py`.

### Stage K (annual-report observations: measure aliases, basis and period from the printed header, 22 Nov 2026)

The 91-company annual-report read (main checkout `.tmp/t230ar/obs_ar_91.db`, rechecked copy
`.tmp/t230ar_rc/obs_ar_91_rc.db`: **98,624 verified / 319,266 unverified / 6,300 quarantined** of 424,190 rows on
21,401 pages) is the largest single read. Wolf's breakdown of the unverified reasons on the rechecked copy: measure
not in the dictionary **221,411** rows (23,250 distinct invented names; the top 500 are 100,908 of them),
`basis_conflict` **94,108** (67,742 with an empty basis), `no_period` **86,094**, printed axis/label not in the text
layer ~40k, `no_unit` **19,812**. Most invented names are governance, compliance and BRSR disclosures; stage K
recovers only driver figures and leaves those unverified. Script-side only: no model call, `--recheck` and a scoped
T-233 `--only` run.

- **K1 one alias review of the top 500 names.** `D:/RealityEngine/t230/stageK_aliases.csv` (one row per invented name:
  rows, companies, action, target, reason) is the table Wolf reviews; the worker sandbox cannot write `D:`, so it
  ships in `.tmp/t230k/stageK_aliases.csv`. Of the 500: **23 `map`** (same meaning as a dictionary measure, e.g.
  `interest_cost` -> `finance_cost`, `net_block` -> `property_plant_and_equipment`, `employee_turnover_rate` ->
  `attrition`, `return_on_net_worth` -> `roe`, `equity_shares_outstanding` -> the new `count.shares`), **20 `keep`**
  (already a dictionary id; the stored reason was stale and the recheck re-evaluates the row), **457 `leave`**
  (governance / shareholding / share price, board and auditor disclosures, CSR, section and rule references, BRSR
  employee and worker welfare, ESG, actuarial assumptions, macro context, page furniture). Ten driver measures join
  `MEASURES` (**276 ids**, 17 new aliases -> **145**), each with an observed alias only: `dividend_per_share`,
  `gross_block`, `accumulated_depreciation`, `count.shares`, `dscr`, `inventory_turnover`, `receivable_turnover`,
  `payable_turnover`, `net_capital_turnover`, `other_operating_revenue`. A governance count is never mapped onto a
  driver measure (`count.workers` stays unmapped; `count.permanent_employees` is the BRSR word for the company's own
  employees, so it maps to `count.employees`).
- **K2 basis from the printed column header.** `column_basis` joins `detect_basis`: when the page head/tail and the
  row's own axis/series/label name no basis, the basis is the printed `Standalone`/`Consolidated` header nearest
  above the value's text-layer box (`region`). A page printing both takes the header over the value's own column; a
  page printing one of them as a section heading applies it to the rows beneath. No value box, or no such header
  above the value, leaves the basis empty and the basis conflict stands: the word is never guessed from an
  image-only header or from a header below the value.
- **K3 period from the printed column header.** `column_period` reads the year a column is headed with ("31 March
  2025", "FY 2024-25", "2024-25") only from a short header line over the value's box, only when the row has no
  period, and stores `period_source='column_header'`. A paragraph that mentions a year is not a header: the matched
  span must be at least half the header line's characters, and the header must sit over the value's column.
- **K4 the recheck still needs a printed source.** A header basis or period counts as that source (`basis_changed`,
  `period_inherited`, and the new `basis_header`/`period_header` stats), so the row verifies only when every other
  check already passed; a row whose basis/period is still unprinted does not move.

The final selector is `status='unverified' AND (reason LIKE '%not in the dictionary%' OR '%basis_conflict%' OR
'%no_period%' OR '%no_unit%')`: **292,425 rows on 19,780 pages** of the rechecked copy. A verified row must never be
in a `where` selection -- a first 10-store run selected verified rows whose `status_reason` still carried an earlier
reason (the parts-sum proof overrides the dictionary failure), and with its siblings outside the selection the proof
could not be re-made, so **35 verified rows fell back to unverified**. Measured on that 10-store scoped run
(`c01`-`c10` into `.tmp/t230k/obs_ar_10.db`, 2,021 pages / 25,688 rows selected): **verified 98,624 -> 99,769 on the
copy, +1,180 upgrades** (alias 280, stale dictionary / restored parts / dash labels 616, column-basis 261, column
period 11, mixed 12). The 91-store run completed later as `.tmp/t230k/obs_ar_91_k.db`: **105,008 verified / 6,384
stage-K upgrades** (`.tmp/t230k/recheck91.log`). With the stage-L per-document golden skip (17.z) `regress` on it
grades its own 24 annual-report rows: **still right 11, still wrong 13, newly broken 0** (241 deck lines skipped as
documents this DB does not hold). Stage L rechecked the copied DB (section 17.z). The decks gate is green: `regress
observations --db D:/RealityEngine/t230/obs_91_i.db` still right 118, fixed 18, still wrong 34, changed 11, **newly
broken 0**.

Tests: `python -m pytest reality_engine/tests/test_observations.py -q` **120 passed** (10 stage-K tests: the new
measures and nodes, same-meaning aliases only and governance left alone, the column basis per column and under one
section heading, no header above the value is no basis, the column period, a paragraph is not a header, the FY span
keeps both years, and the two build-integration rows), `test_regress.py` 18 passed, `test_typecheck` clean on
`observations.py` and `test_observations.py`.

### Stage L (proof and label gates after the annual-report read, 22 Nov 2026)

Wolf's independent read of 24 random stage-K annual-report upgrades (`t230/stageK_read/grade{1,2,3}.md`, rows in
`batch{1,2,3}.jsonl`) graded **11 RIGHT / 9 MINOR / 4 WRONG** against the page images. The four wrong rows were all
verified through defects the stage-K script checks did not catch, and the fix is model-free: `build_observations`
and `--recheck` share every rule below, no new model call.

- **L1 a parts-sum proof is not degenerate.** A printed total may prove its parts only when the group has at least
  two non-zero parts, at least two distinct part values, and a total that is not itself one of the parts. An all-zero
  group (DIVGIITTS p125 "Other" = 0, MANINFRA p111 complaints 0, NELCAST p61), an all-equal group, or a "total" that
  is one of its own rows is no proof: the rows keep their other reasons (`parts_degenerate` in the recheck stats).
- **L2 a generic label is not the measure.** A printed label that is only a category word ("Male", "Female", "Other",
  "Total", "Total Employees", "Wages", "Interest Cost") verifies only when every category word in it is one the
  measure names and every measure word is printed in the row's `group_path` or `printed_axis`; otherwise the reason is
  `generic_label` and the row stays unverified. A gratuity/defined-benefit "Interest Cost" never verifies as
  `finance_cost` even under a named group. A valid parts-sum proof still verifies the bare printed "Total" row (the
  arithmetic is its proof) but never a generic *part*. Counted as `generic_labels`.
- **L3 the page heading names the basis.** When `detect_basis` and `column_basis` find none, `page_basis` reads a
  section heading anywhere on the page: "Notes to Consolidated Financial Statements"/"the Group" -> consolidated,
  "Standalone Financial Statements" -> standalone. A page that prints both bases proves neither (KRYSTAL p185 and
  COSMOFIRST notes). Counted as `basis_page`.
- **L4 comparative dates and as-at periods.** A period printed only inside an inline comparative bracket
  ("(31 March 2024 : NIL)", ESTER p196) is dropped and the remaining headers are read again (`comparative_periods`);
  `apply_instant_period` turns a closing "as at <date>" row whose stored period is the year's flow (BLKASHYAP p55)
  into the printed date with `period_kind='instant'` -- a new value in `PERIOD_KINDS` and the reader prompt
  (`instant_periods`).

The 24 graded rows are appended to the observations golden file (see the golden paragraph above), so the annual-report
path now has hand-graded coverage for the first time. Effects of the scoped recheck and the gate are in section 17.z.

#### 17.z Stage L scoped recheck and gates (22 Nov 2026)

Model-free rechecks ran on copies with a selector over the target page set (the rows of the stage-K upgrades and of
every verified parts-sum row, plus their sibling rows on the same pages); the baselines were never written. Rule
counters are the recheck's `parts_degenerate`, `generic_labels`, `basis_page`, `comparative_periods`,
`instant_periods` and `parts_sum_restored`.

| copy | pages / rows rechecked | verified before -> after | rule counts | gate |
|---|---|---|---|---|
| `.tmp/t230l/obs_ar_91_l.db` (copy of `.tmp/t230k/obs_ar_91_k.db`) | 21,401 / 98,661 | **105,008 -> 101,468** (287 up / 3,827 down) | parts_degenerate 764, generic_labels 10,848, basis_page 7,546, comparative_periods 92, instant_periods 38, parts_sum_restored 5,601 | 24 AR rows: **still right 10, fixed 10 (all 4 WRONG), still wrong 2, changed 1, newly broken 1** |
| `.tmp/t230l/obs_91_full_l.db` (copy of `D:/RealityEngine/t230/obs_91_i.db`) | 4,453 / 2,037 | **70,578 -> 70,574** (0 up / 4 down) | parts_degenerate 8, generic_labels 2, basis_page 18, parts_sum_restored 83 | still right 118, fixed 18, still wrong 34, changed 11, **newly broken 0** |
| `.tmp/t230l/obs_decks394_l.db` (copy of `.tmp/t232read/obs_decks394.db`) | 46,746 rows on the parts-sum pages selected; the full page loop did not finish in the worker window (see the command below) | not finished | not finished | not run to completion |

The 24 AR rows: the four WRONG rows (KITEX "Male" workers, MANINFRA "Total Workers" training headcount, DIVGIITTS
"Other" = 0, NAVKARCORP gratuity "Interest Cost") are all now unverified; six MINOR rows are fixed (BLKASHYAP
instant, KRYSTAL/COSMOFIRST basis, AVADHSUGAR/RANEHOLDIN/MANINFRA generic labels); ESTER's wrong comparative period
is cleared but the column header did not recover "31 March 2025", so it is a MINOR still open. RSYSTEMS (unit glyph)
and SURYODAY (cost of deposits) are MINOR unchanged. NELCAST is the one RIGHT row that moves: its 0 was verified
only by the all-zero parts sum L1 removes, and its measure `complaints_filed` is still absent from the dictionary
(the grade note itself says the proof was trivial). The row keeps its graded measure/period/value; adding
`count.complaints_filed` to the dictionary is the one-line follow-up if it should verify on its own label.

One row in the AR copy (`DHANBANK` `provisions`) would have upgraded through a bridge-step reason without a new
printed source; the recheck stopped it and kept its old status (`unproven_upgrades: 1`), so the stats above are the
committed state.

The decks394 copy did not finish inside the worker window; run it (model-free, about 2 h on the loaded MSI with the
day's deck reader competing) and gate it with:

```bash
python -m reality_engine.v2.observations --recheck --out .tmp/t230l/obs_decks394_l.db \
  --stores <the 394 decks403 stores> --only .tmp/t230l/sel_394.json
python -m reality_engine.scripts.regress observations --db .tmp/t230l/obs_decks394_l.db \
  --baseline .tmp/t232read/obs_decks394.db
```

Tests: `python -m pytest reality_engine/tests/test_observations.py -q` **128 passed** (8 stage-L tests: the
degenerate parts sum, the generic label under a named/un-named heading, the gratuity interest cost, the page basis,
the inline comparative and the as-at instant period, and the recheck downgrade), `test_regress.py` **19 passed**
(the new per-document golden skip), `test_filing_events.py` + `test_driver_claims.py` 148 passed;
`typecheck` clean on `observations.py` and `test_observations.py`.

#### 17.x Wolf's independent reads (21 Nov 2026)
Verified-row samples graded against page text and images by a separate Opus reader: stage B 40 rows 24 right / 10
minor / 6 wrong (15%); stage C 50 rows 44/2/4 (8%); stage D 50 rows 42/6/2 (4%; scale, basis, bridge, subsidiary
rules hold). Stage D deck_period rows were 3/2/5 of 10, which stage E narrowed to true operating stocks (1,193 -> 404
verified). Detail: `D:/RealityEngine/t230/wolf_read_{b,c,d}.md`. Treat verified rows as model-read input with a
known ~4% error, labelled as such in any factor study.

#### 17.y T-234 reader option and the free-model bake-off (22 Nov 2026)

`reality_engine/v2/observations.py` reads with another MODELS entry: `--reader <name>` (since T-253,
5 Dec, there is no default: a reading run must name one, because `hy4-flash-free` is paid; at T-234 it was the default
and a recheck of 5 pages reproduced every stored status). It creates
`<name>@obs` from the registry entry's own body with `max_tokens` 16000, and the entry's optional `timeout` is
honoured in `post_once` (Gemma needs 900 s). `--text-only` sends the stored text layer and no page image. A run's
stats now carry `in_tok`, `out_tok`, `latencies` (per successful call), `median_seconds` and `p90_seconds`; the
`reader` column and every `measure_proposal.source` name the reader actually used.

Registry entries added to `reality_engine/scripts/extract_deck_figures.py` (MODELS): `google/gemma-4-31b-it`
(Google AI Studio OpenAI-compatible endpoint, `GEMINI_API_KEY`; its compat route puts the thought text inside
`content` and cannot switch thinking off), `inclusionai/ling-3.2-flash:free`, `particle-ai/particle-1:free`,
`baidu/ernie-5.5-flash-preview:free`, plus `@kilo2` clones of the five Kilo candidates (`KILO_API_KEY_2`; on 22 Nov
the first Kilo key answered 429 "Free model usage limit reached" on every free model while key 2 still served).

`reality_engine/scripts/reader_bakeoff.py` (`pages` -> `run` -> `score` -> `report`; tests
`reality_engine/tests/test_reader_bakeoff.py`) drives the bake-off: the 228 golden pages (`--only`-style selection
uses its own exact `(doc_key, page)` `PageSet`, because a T-233 `Selector` would take the document x page cross
product) and a 60-page annual-report text set (`hy4 >= 3 rows`, good text layer, seed 234, saved as
`text_pages.json`). The run disables the Dots OCR fallback (the bake-off measures one reader); `score` reuses
`regress`'s golden grading, compares with hy4 on `(measure, period, value within 0.5%)`, measures the share of rows
whose `value_text` is printed in the page text layer, and writes 40 seeded disagreement rows per model (model-only +
mismatched) for Wolf's hand-read.

Measured 22 Nov (Kilo free tier exhausted mid-run; artifacts `.tmp/t234/`, D: writes denied to the sandbox):
Nemotron 3.5 VL read **120 of 228 golden pages**: golden RIGHT **54/86** reproduced, accuracy **71/130 (55%)**,
WRONG/MINOR fixed 17/44 while 6/44 stay wrong; vs hy4 on those pages **5,163/6,786 (76%)** rows matched, 1,623
model-only, 1,925 hy4-only; status **5,558 verified / 1,228 unverified / 0 quarantined** (46.3 verified rows/page);
text-layer match **6,772/6,786**; **20.9 pages/min** at 16 workers, median 55.2 s, p90 97.3 s, 195 429s and 108 failed
calls; **7,969 input / 8,808 output tokens per page** (956,315 / 1,057,001 total). Gemma 4 31B completed 1 page
(240-300 s/page, then Google free-tier 429). Ling, Particle, ERNIE and Nemotron Ultra were unavailable (Kilo 429
before their first page). The text set did not run.

Round 2 and review (Wolf, 22 Nov; `D:/RealityEngine/t234/`, hand-reads `read/summary.md`, `read2/grade*.md`):
`score` now matches and pairs rows **only on the same `(doc_key, page)`** (`same_page`; round 1 could pair a model row
with an hy4 row of another document, so round-1 "hy4 wrong on mismatches" grades are void; matched counts barely moved:
Nemotron VL 5,156/6,786). On `KILO_API_KEY_2` (`@kilo2` entries): Particle-1 on 60 golden pages kept golden RIGHT
**33/40**, hy4 matched 2,621/3,124, 7.6 pages/min at 4 workers, 7,833 in / 7,460 out tokens per page; Opus graded its
40 disagreement rows 20 right / 4 minor / 16 wrong (Nemotron VL: 16 / 16 / 8). Nemotron Ultra (text only, 60 AR
pages) matched hy4 on only 335/1,170 rows. ERNIE needs reasoning on (Kilo 400 "Reasoning is mandatory"): its entries
no longer send `reasoning: {enabled: false}`.

Round 3 (5 Dec, Perfect_Machine, $0; `D:/RealityEngine/t234/r3`, `r3b`, `r3c`, each with `results.md`). Go hy4 is no
longer free (3 Dec), so the question was which free reader can restart the loops. **Routes:** both Kilo keys and
OpenCode's stored Kilo login answer chat with 401 INVALID_TOKEN (the JWTs run to 2031, so the keys were revoked;
Kilo `/models` answers 200 even without a key and proves nothing). OpenCode Go answers 403 "subscription ended" (the
stored Go login gets 401); `beam-free`, `longcat-2.5-free` and `hungerg-free` are 410 deprecated. Google AI Studio:
Gemma 4 31B read 1 page in 532 s, then 30 x 429 over 34 min; Gemma 4 26B gave no JSON in 362 s. **OpenRouter `:free`
is the only live route.** The account is free tier (`is_free_tier`, `X-RateLimit-Limit: 50`): **50 requests/day**,
reset 05:30 IST, 20/min; 1,000/day needs 10 credits bought, which is Owner's call. Usage stayed at its starting value
throughout. **Truncation:** at `max_tokens` 16000 a dense page ended `finish_reason=length`; reasoning effort low
cut verified rows 241 -> 207 on 3 pages; the registry entries `<id>@openrouter` therefore use 32000 with reasoning off
(0 length stops, 0 reasoning tokens). **Scores, Nemotron 3.5 Super VL `:free` on OpenRouter:** golden RIGHT kept
5/8 (r3b, 12 pages) + 3/5 (r3c, 13 pages before the daily cap), against 8/8 + 5/5 for hy4's stored rows on the same
pages. In r3c 373 of 442 rows matched hy4 (84.4%), with 308 verified, 134 unverified and 0 quarantined; 437/442 values
are in the text layer. It runs at 1.9 pages/min with 3 workers (median 15.9 s, p90 60.8 s) and uses 9,608 in / 5,151 out
tokens per page. Particle-1 `:free` kept 4/8 at 1.1 pages/min. Only 199 of 228 golden pages can be scored on this PC:
`tg_build/decks403` was replaced by `full394`, losing 29 pages (60 golden lines). Hand-read by a non-author grader (Hydrogen high, page images, `r3c/grade/grade.md`). Of Nemotron VL's 40
disagreement rows, 15 were RIGHT, 18 MINOR and 7 WRONG, with 0 invented numbers. On the 4 rows where hy4's value
differed, hy4 was RIGHT 4/4. The WRONG rows are label or scope errors: an ASEAN export macro figure stored as revenue,
140+ tools stored as a plant count, gas reserves stored as production, and "Other current financial assets" taken
for "Other current assets". **Verdict:** Nemotron VL `@openrouter` is the best free reader alive, but it is below
hy4 on quality and its capacity is 50 pages/day, so the loops cannot restart on it. The next step needs Owner:
re-issued Kilo keys (Nemotron VL read 20.9 pages/min on Kilo, 22 Nov) or 10 OpenRouter credits (1,000/day).

#### 17.w T-238: the OCR-routed pages (22 Nov 2026)

The T-237 Opus deep read found hy4 reading only 56 of SOMANYCERA's 172 deck pages: 72 skipped pages were routed
`needs_ocr` although `c48_ocr.db` already held their words, and Opus read 2,005 numbers on them from the page images.
On the pages both read, hy4 and Opus agree on 2,155 values, so the reader is fine; the router dropped half the figure
pages. The route counts: 91-company set (`D:/RealityEngine/tg_build/measure10`) deck `needs_ocr` 5,338 vs
`table_or_chart` 4,702 (+ 2,853 annual-report `needs_ocr`); decks403 set `needs_ocr` 35,311 vs 30,802 read.

Changes (all model-free unless a reader is named):

- **Route.** `page_words.words_for` finds the store's own `<stem>_ocr.db` beside it (`page_words.sibling_ocr_db`), so
  `page_route`, the observation reader and `--recheck` see a page's OCR words with no `--ocr-db` argument.
  `page_route.route_detail` re-routes a page that has OCR words on those words with the same rules
  (`table_or_chart` / `no_figures` / `text_ok`); the CSV keeps why it needed OCR and names the OCR pass:
  `reason = "needs_ocr: text layer unusable, OCR words <quality>; re-routed on OCR words (<method>): <new reason>"`
  and `word_source = ocr_rapid | ocr_textrec`. The OCR words' own dictionary score is **not** a gate: they are the
  page's only words (SOMANYCERA's deck OCR words score `jumbled` at 0.40-0.74 on the dictionary and are readable).
- **Reader.** `v2/observations.py process_page` sends the OCR text layout (not the jumbled text layer) with the page
  image to hy4, and every script check (value token, `printed_label`/`printed_axis`/`group_path`, period, basis,
  `region` word boxes) runs on the OCR words; every row of such a page carries `text_source='ocr'`. `--recheck`
  re-forms the same text and word boxes from the store's OCR db, so a recheck is parity with the read.
  `pages_from_store` also takes a `needs_ocr` row when the store's OCR db holds the page, so a `routes.csv` built
  before the OCR arrives is still readable. The dead Kilo Dots OCR fallback is gone (the id answered 404):
  `ocr_page_text` calls no OCR model unless `T230_OCR_READER` names one.
- **Build.** `scripts/tg_measure_build.py` gains the on-request part `--parts ocr` (runs `pilot3 build --part ocr`
  after `pages`, never part of the default 13-part recipe), `--ocr-max-seconds` (default 540, resumable), and passes
  `<stem>_ocr.db` to the route step. Per store the resumable unit is the build part itself:

```bash
python -m reality_engine.scripts.tg_measure_build --root D:/RealityEngine/tg_build/decks403 \
    --universe D:/RealityEngine/tg_build/decks403/universe.csv --doc-types deck --parts pages,ocr --force
python -m reality_engine.pilot3.build --profile D:/RealityEngine/tg_build/decks403/d001/d001_profile.json \
    --out D:/RealityEngine/tg_build/decks403/d001/d001.db --part ocr --ocr-max-seconds 3600
```

Measured (22 Nov):

| item | result |
|---|---|
| c48 SOMANYCERA deck routes after OCR | 172 pages: `needs_ocr` 72 -> 0, `table_or_chart` 57 -> 129, `no_figures` 43 (all 72 re-routed as table/chart) |
| 91-set deck pages with OCR words | 17,553 deck pages, 5,338 `needs_ocr`, **all 5,338** have OCR words (60 stores) |
| scoped read: 72 SOMANYCERA + 300 random `needs_ocr` deck pages, copy of `D:/RealityEngine/t230/obs_91_i.db`, hy4, 20 workers | 372 pages in 520 s: **7,524 observations -- 4,246 verified (56.4%), 3,274 unverified, 4 quarantined (0.05%)**; 7,396 rows `text_source='ocr'`, 124 `image_text`; 1 read timeout, 0 parse failures, 0 429s |
| SOMANYCERA 72 pages | 2,065 rows, 1,122 verified (54.3%); the baseline's 57 `table_or_chart` pages of the same decks: 1,864 rows, 1,057 verified (56.7%) -- the OCR pages read at the same verified share |
| vs Opus (`D:/RealityEngine/t237/opus_facts.db`, 72 pages) | 2,004 number rows; 2,002 have an hy4 row on the same page; 1,995 of those values are printed in the OCR words (99.65%); 1,131/2,002 hy4 matched rows verified (56.5%); measure id exact 1,333 (66.6%), same root 1,448 (72.3%) -- mismatches are granularity (`revenue.mix` vs `revenue.value` 110, exceptional-items PBT 81, `pbt_growth_yoy` vs `profit_growth_yoy` 61) |
| regress gate on the copy | **newly broken 0**, added 7,174, removed 0, status changed 0, 4.5 s |
| OCR speed (RapidOCR, CPU, one process, 20 unusable SOMANYCERA deck pages) | 6.47 s/page, 0.155 pages/s (p25/p50/p75 5.83/6.62/7.27 s, engine load 15 s); 35,311 decks403 pages at 4 processes ~15.9 h ideal (63 h at one) |

The run is resumable: `pilot3.ocr.run` skips pages already in `<stem>_ocr.db` and stops cleanly at
`--ocr-max-seconds`, so a batch of stores continues where it stopped. Tests:
`python -m pytest reality_engine/tests/test_v2_page_route.py reality_engine/tests/test_observations.py
reality_engine/tests/test_tg_measure_build.py -q` **155 passed, 1 error** (the error is `test_v2_page_route.py`'s
`tmp_path` fixture: this dsh sandbox cannot scan `.tmp/pytest-of-SYSTEM`, not the code; the merged tree also carries
the stage-M transcript tests of section 17.v) -- the synthetic OCR db re-route, the OCR reading input and
`text_source='ocr'` row, and the OCR part in build order; `typecheck` clean on the changed files. The scoped read and
the Opus comparison artifacts are under `.tmp/t238/` (`obs_ocr_read.db`, `measure_compare.py`, `ocr_speed.py`).

#### 17.v Stage M: call transcripts and the dictionary-or-NEW measure contract (T-238, 22 Nov 2026)

Owner 22 Nov: the reader must put every fact into the dictionary, and create a labelled new measure only when
nothing fits. T-237's Opus deep read found both holes: the reader never read a call transcript (SOMANYCERA's 122
transcript pages gave Opus 1,197 numbers and 589 verbatim management statements), and a bare invented measure id was
accepted with no definition (the annual-report read coined 23,250 names). `reality_engine/v2/observations.py` now
enforces the contract and reads transcripts.

**The contract.** A reply row's `measure` is a dictionary id, or `NEW:<snake_case>` **with** `new_definition` (one
line) and `new_driver_node` (`revenue|cost|margin|capex|capacity|debt|equity|working_capital|none`). A bare id that is
not in the dictionary is kept verbatim and made `unverified` reason `undeclared_new`; a NEW id without its
definition/node is `new_definition_missing` / `new_driver_node_missing`; a non-id is `new_id_bad`; a letterhead id
(`postal_code`, `page_number`, `digital_signature_date`, ...) is dropped as junk at build and never verifies
(`junk_measure`). The reader often copies the prompt's placeholder brackets, so `NEW:<id>` is normalised to `NEW:id`
(`canonical_new_measure`) rather than rejected. `observation` carries `new_definition`/`new_driver_node`; the new
`measure_new` table holds one row per declared id (`new_id`, `definition`, `driver_node`, `observations`, `pages`,
`examples`, `first_known_at`) and is rebuilt after every run (`index_new_measures`).

**The measure-choice prompt.** The old rule ("pick the closest id; else a snake_case id") let hy4 force-fit: on the
40 T-237 cases where both readers took the same number, hy4 mislabelled about half (13 RIGHT, 7 synonym, 11 loose, 9
wrong) while Opus was 39 RIGHT / 1 synonym. Both prompts now state the rule from the Opus instructions -- "pick a
dictionary id only when the meaning is the same; never force-fit; else `NEW:<id>` with a definition and a driver
node" -- and name the traps the grading found: a segment slice is `revenue.mix` not `revenue.value`; a "Total
Liabilities" that includes equity is `total_equity_and_liabilities`; a pre-exceptional "Profit Before Tax" row is
`profit_before_exceptional_items_and_tax`; a cash-flow change in trade payables is not the `trade_payables` stock; a
combined "Loans & Investments" line is neither `loans` nor `investments`; an industry export growth % is not
`volume.sales`; "cash profit" is `cash_profit`; a JV's PBT is not the company's `profit_before_tax`; "PAT -
Controlling Interest" is not `pat`.

**Record types.** `observation.record_type` is `number` (every earlier check unchanged), `statement` or `guidance`;
statements/guidance skip the number path's unit/period/axis gates and are never touched by the parts-sum, path-sum,
map, panel or basis-conflict passes. New columns: `statement` (verbatim sentence), `speaker`, `direction`
(`up|down|flat`), `value_high`.

- **Statement** (management's own sentence(s), speaker, direction): verifies when the sentence is in the page text
  (whitespace-normalised) and its measure is a dictionary id or a declared NEW id; the reason otherwise is
  `statement_not_printed` / the contract reason. Greetings, safe-harbour text, operator notes and a question are not
  statements.
- **Guidance** (period, low/high, unit, direction, the sentence that states it): verifies when the sentence is
  printed, every printed value token (low/high) is in that sentence, and the period's own words are in it
  (`period_in_text`: "FY27" also reads "2027"/"FY 27"). Worded guidance without a number is stored as a statement.
  `period_kind` defaults to `target`.
- A transcript's prose period ("currently", "this quarter", "corresponding quarter last year") is not a period
  (`NOT_A_PERIOD_RE` extended); a value printed with a currency/`%`/`+` marker ("₹85.50", "246.97%", "850-plus")
  verifies against the page's bare number token (`value_forms`), which lifted the transcript `image_text` rows.

**Transcript doc type.** `--doc-types transcript` selects every text-bearing page of the store's `doc_type
='transcript'` documents straight from `doc_page` (routes.csv is not consulted: a call page routed `no_figures` still
holds management statements), the statement filter never drops a transcript page, `process_page` sends the text
layer only (no image, no Dots OCR) with `PROMPT_TRANSCRIPT`, and `deck_asof` is not read for them.

**NEW-id merge proposals.** `new_measure_clusters` is model-free: two `NEW:<id>`s are proposed as one when their
normalised names are equal, their definition tokens overlap by 0.6 (Jaccard), or they share a name token with
definition overlap 0.4 and the same unit family; `write_new_merges` writes a review CSV beside `--out`
(`<out>.new_merges.csv`) and nothing is applied.

Runs (22 Nov, `D:/RealityEngine/tg_build/measure10`, hy4 cap 300 pages; artifacts `.tmp/t238/`):

```bash
python -m reality_engine.v2.observations --stores-root D:/RealityEngine/tg_build/measure10 \
  --stores c48,c77,c87 --doc-types transcript --only .tmp/t238/sel_transcripts.json \
  --out .tmp/t238/obs_transcripts_m.db --workers 12 --propose-limit 0
python -m reality_engine.v2.observations --stores-root D:/RealityEngine/tg_build/measure10 \
  --stores c48 --doc-types transcript --only .tmp/t238/sel_somanycera.json \
  --reader deepseek-v4.1-flash --text-only --out .tmp/t238/obs_ds_transcripts.db --workers 8 --propose-limit 0
python -m reality_engine.v2.observations --stores-root D:/RealityEngine/tg_build/measure10 \
  --stores c48 --doc-types deck,annual_report --require "<the 23 graded pages>" --limit 23 \
  --out .tmp/t238/obs_measure_m.db --workers 8 --propose-limit 0
```

| run | pages | numbers / statements / guidance | NEW ids / merge clusters | status | tokens per page (in/out) | time |
|---|---|---|---|---|---|---|
| hy4, transcripts (c48 166 + c77 74 + c87 74 pages, 15 calls) | 240 | 2,190 / 1,969 / 149 | 1,102 / 94 clusters (288 ids) | 4,308 rows: 1,578 verified (464 numbers, 1,043 statements, 71 guidance), 2,730 unverified, 0 quarantined; 3 undeclared_new; 0 errors, 0 parse failures, 0 429 | 6,440 / 1,518 | 175.4 s, median 7.5 s/page |
| DeepSeek V4.1 Flash (`deepseek-v4.1-flash`, text-only) | 166 (SOMANYCERA only) | 1,138 / 945 / 91 | 323 / 31 clusters (87 ids) | 2,174 rows: 1,302 verified (426 numbers, 832 statements, 44 guidance), 872 unverified, 0 quarantined; 1 undeclared_new; 6 letterhead pages fully dropped; 0 errors; 7 short 429s retried | 6,470 / 1,348 | 232.6 s, median 9.43 s/page |

Versus Opus on SOMANYCERA's transcript pages (Opus: 741 numbers, 456 statements, 118 target-typed numbers on 144
pages; same page for a value match, within 0.5%):

| reader | numbers found | Opus numbers reproduced | of ours matched | measure agrees on matched | statement sentences found (Opus side) | guidance rows (matched to Opus targets) | undeclared_new |
|---|---|---|---|---|---|---|---|
| hy4 | 1,578 | 644 (86.9%) | 40.8% | 266 (41.3%) | 275 of 456 (60.3%) | 105 (88) | 2 |
| DeepSeek | 1,138 | 623 (84.1%) | 54.7% | 302 (48.5%) | 291 of 456 (63.8%) | 91 (75) | 1 |

Both readers reproduce four fifths of Opus's numbers and 60%+ of his statement sentences (the T-238 stop line was
under 40%). Measure agreement is exact id equality against Opus's own names, many of which are his coinages, so the
per-reader NEW ids (1,102 hy4 / 323 DeepSeek for the transcript corpus) are not errors: they are the declared ids the
clustering step proposes to merge, and DeepSeek's smaller, cleaner set (64 junk ids in hy4's first run vs 4) is the
strictest honouring of the contract. The hy4 transcript run predates the bracket/junk/value normalisations (1,501
measures stored as `NEW:<...>`); the DeepSeek run is the first with all of them, and a `--recheck` of the hy4 DB is
the cheap way to re-apply the number-row checks.

**The 40 graded measure cases, re-read with the new prompt** (23 pages, hy4; every printed value was found; the
matching rows on the page are listed, since both cells of a value collision are legitimately read):

Counts: **12 keep Opus's exact measure, 7 declare a NEW id equal to Opus's coinage, 9 declare a NEW synonym of it
(70% of the 40 now carry Opus's graded meaning), 7 keep the old hy4 id (3 receivables/payables swaps and 4
pre-exceptional PBT rows, still loose/wrong), 5 carry a new id that is still loose or wrong (RPT purchase without the
related-party scope, industry export growth without the industry scope, ESOP balance for the P&L expense, payable
days for the trade-payable stock, a whole working-capital change for the trade-payables change), 0 values not
found.** Opus was 39 RIGHT / 1 synonym on the same 40; the old hy4 read was 13 RIGHT / 7 synonym / 11 loose / 9
wrong.

| # | page | value | opus_measure (graded RIGHT) | new label | verdict |
|---|---|---|---|---|---|
| 1 | c1b66894 p7 | 141.94 | revenue.mix | revenue.mix | opus_measure_kept |
| 2 | 5d070fbf p11 | 8 | loans_and_investments | new:loans_and_investments / equity_share_capital | declared_new_equivalent |
| 3 | da994ca8 p11 | 1545 | total_equity_and_liabilities | total_assets / total_equity_and_liabilities | opus_measure_kept |
| 4 | aec64964 p381 | 4.18 | rpt_purchase_of_goods | new:purchase_of_goods_and_other_transactions | other |
| 5 | aec64964 p88 | 2.1 | macro.real_gdp_growth | new:gdp_growth_rate | other |
| 6 | d6399f5f p12 | 8 | loans_and_investments | new:loans_and_investments / equity_share_capital | declared_new_equivalent |
| 7 | 5d070fbf p11 | 8 | loans_and_investments | new:loans_and_investments / equity_share_capital | declared_new_equivalent |
| 8 | c1b66894 p8 | 0.39 | net_debt_equity | net_debt_equity | opus_measure_kept |
| 9 | d6399f5f p12 | 108 | other_non_current_liabilities | non_controlling_interest / other_non_current_liabilities | opus_measure_kept |
| 10 | 23277d3b p15 | 3 | loans_and_investments | new:loans_and_investments | declared_new_equivalent |
| 11 | c1b66894 p8 | 262 | trade_receivables | trade_payables | old_hy4_measure_kept |
| 12 | d02438bc p8 | 230 | trade_payables | trade_receivables | old_hy4_measure_kept |
| 13 | fb9c06b1 p7 | 296 | trade_payables | trade_receivables | old_hy4_measure_kept |
| 14 | 22fcece3 p3 | 51 | industry_export_volume_growth_yoy | volume_growth_yoy | other |
| 15 | 22fcece3 p11 | 48 | debtor_days | debtor_days | opus_measure_kept |
| 16 | da994ca8 p11 | 8 | loans_and_investments | new:loans_and_investments / equity_share_capital | declared_new_equivalent |
| 17 | 23277d3b p15 | 108 | other_non_current_liabilities | non_controlling_interest / other_non_current_liabilities | opus_measure_kept |
| 18 | da994ca8 p13 | 1130 | ppe_incl_cwip | new:property_plant_and_equipment_including_cwip | other |
| 19 | 23277d3b p14 | 95 | profit_before_exceptional_items_and_tax | profit_before_tax | old_hy4_measure_kept |
| 20 | 402bd65c p13 | 1967 | total_equity_and_liabilities | total_assets / total_equity_and_liabilities | opus_measure_kept |
| 21 | 22fcece3 p11 | 139 | cash_profit | cash_profit | opus_measure_kept |
| 22 | da994ca8 p13 | 1984 | total_equity_and_liabilities | total_assets / total_equity_and_liabilities | opus_measure_kept |
| 23 | 23277d3b p14 | 126 | profit_before_exceptional_items_and_tax | profit_before_tax | old_hy4_measure_kept |
| 24 | aec64964 p227 | 297.85 | esop_expense | employee_stock_option_outstanding | other |
| 25 | 22fcece3 p7 | -5 | jv_pbt | new:jv_profit_before_tax | other |
| 26 | c1b66894 p8 | -0.03 | net_debt_equity | net_debt_equity | opus_measure_kept |
| 27 | 03ddcfca p10 | 126 | profit_before_exceptional_items_and_tax | profit_before_tax | old_hy4_measure_kept |
| 28 | d6399f5f p12 | 2011 | total_equity_and_liabilities | total_assets / total_equity_and_liabilities | opus_measure_kept |
| 29 | da994ca8 p8 | 334 | trade_payables | payable_days | other |
| 30 | 03ddcfca p10 | 145 | profit_before_exceptional_items_and_tax | profit_before_tax | old_hy4_measure_kept |
| 31 | 402bd65c p11 | 251 | total_debt | new:total_debt | declared_new_equivalent |
| 32 | 5d070fbf p11 | 108 | other_non_current_liabilities | non_controlling_interest / other_non_current_liabilities | opus_measure_kept |
| 33 | aec64964 p107 | 6.5 | macro.real_gdp_growth | new:real_gdp_growth | other |
| 34 | aec64964 p303 | 450.2 | interest_received_cf | new:interest_received | other |
| 35 | aec64964 p303 | -195.06 | profit_on_sale_of_ppe | new:loss_on_sale_of_property_plant_and_equipment_net | other |
| 36 | 4ae724d7 p305 | -525 | intercorporate_deposits_given | new:inter_corporate_deposits_given | other |
| 37 | aec64964 p227 | -190.56 | profit_on_sale_of_ppe | new:profit_loss_on_sale_of_property_plant_and_equipment_net | other |
| 38 | aec64964 p303 | 1989.53 | change_in_trade_payables_cf | changes_in_working_capital | other |
| 39 | 5d070fbf p11 | 8 | loans_and_investments | new:loans_and_investments / equity_share_capital | declared_new_equivalent |
| 40 | 03ddcfca p10 | 89 | pat_attributable_to_owners | new:pat_controlling_interest | other |

Regression: `--recheck` of the stage-L `.tmp/t238/obs_91_m.db` copy (4,453 pages, 102,074 rows; 58 upgraded, 12
downgraded, model-free) gated with `python -m reality_engine.scripts.regress observations --db
.tmp/t238/obs_91_m.db --baseline D:/RealityEngine/t230/obs_91_i.db`: **still right 118, fixed 18, still wrong 34,
changed 11, newly broken 0 -- gate pass**. Tests: `python -m pytest reality_engine/tests/test_observations.py -q`
**138 passed** (8 stage-M tests: the declared-NEW contract, the statement and guidance checks, the bracket/junk
normalisation, the value-token markers, the prose period, the measure_new index and the cluster CSV, and transcript
page selection from `doc_page`; the two T-238 gap-1 OCR tests of section 17.w are in the same file); `typecheck`
clean on `observations.py` and `test_observations.py`
(`extract_deck_figures.py` carries its 8 pre-existing stub-class errors at lines 720, 778, 817, 818, 908, 1169; the
only change there is the `deepseek-v4.1-flash` MODELS entry).

**Stage O: statements as whole management passages (T-238, 23 Nov 2026).** The T-238 gap doc matched 340 of 456 Opus
statements on SOMANYCERA's transcripts at row level (the stage-O scorer reproduces 342 under the same 60% rule), but
79 of the 116 misses were the same sentences split over 2-3 hy4 rows and sentence-level matching put 92.3% of Opus's
sentences in hy4 rows: the row was the wrong unit, not the reading. A
statement is now one management speaker's continuous passage on one topic, verbatim from its first word to its last
full stop -- normally 2-5 sentences, never split into single sentences, never cut at a PDF line break or mid-sentence,
and when the page itself ends mid-sentence the statement stops at its last complete sentence. A passage that crosses a
page is stored on the page where it starts. Management speakers only: the analyst's question, the operator and another
speaker's words are never spliced in; when the answer alone needs its question ("Yes. 2.5%", "It's going to be about
the same.") the answer stays verbatim and the topic goes in the new `observation.question_context` column (migration,
additive). Every guidance row, and every number row whose sentence says what will happen or why (will, should, expect,
guidance, target, because, due to, continue, next N months/quarters), must also emit that same sentence as a statement
row.

Script checks: a statement with no terminal punctuation or ending on and/the/of/to/in is **quarantined**
(`statement_cut`); a passage with no noun anywhere beyond pronouns/function words and no measure is **unverified**
`no_subject` (the diagnosis's "It's going to be about the same."; a whole passage that names anything, even with a
pronoun opening, is not flagged); a guidance row whose value no statement row on its page carries is **flagged**
`guidance_without_statement` in its reason for a re-read -- its own printed check still decides its status. The
sentence-level scorer (`.tmp/t238/score_statements.py`) counts an Opus sentence as matched when one hy4 statement on
the same document and page +/-1 holds >= 80% of its word tokens, and drops Opus statements whose speaker is an analyst
(derived from the call's question turns, plus the `(analyst)` marker). On this gold set all 456 Opus statements are
management-spoken, so none are dropped.

Scoped re-read of the 166 SOMANYCERA transcript pages (hy4, `.tmp/t238/obs_somanycera_o.db`, command as stage M with
`--only .tmp/t238/sel_somanycera.json`): 2,356 rows -- 1,336 numbers, 912 statements, 108 guidance; 31 quarantined
(1.3%), 0 errors, 0 parse failures, 0 429; 241 s, median 7.9 s/page; 6,709 input / 1,532 output tokens per page
(stage M: 6,440 / 1,518).

| metric (SOMANYCERA, 456 Opus statements, 1,201 sentences) | stage M | stage O |
|---|---|---|
| sentence recall (80% of an Opus sentence in one row, page +/-1) | 1,108/1,201 = 92.3% | **1,170/1,201 = 97.4%** |
| statement recall (every sentence of the Opus statement covered) | 398/456 = 87.3% | **438/456 = 96.1%** |
| row recall (gap-doc rule: 60% on the same page) | 342/456 = 75.0% | **434/456 = 95.2%** |
| statement rows / pages | 1,484 / 144 = 10.3 | 912 / 144 = 6.3 |
| fragments (statement_cut + no_subject) | not checked | 33/912 = 3.6% (31 cut, 2 no_subject) |
| guidance_without_statement | not checked | 6/108 |

Tests: `python -m pytest reality_engine/tests/test_observations.py -q` **142 passed** (4 stage-O tests: a whole
passage verifies while a line-break cut and a function-word ending are quarantined; a pronoun-only passage with no
measure is `no_subject` while a named or measured passage verifies; a guidance row is flagged until its statement row
is on the page; `question_context` is stored and in the prompt). Regress gate: `python -m
reality_engine.scripts.regress observations --db D:/RealityEngine/t230/obs_91_i.db` -- still right 118, fixed 18, still
wrong 34, changed 11, **newly broken 0, gate pass**. `typecheck` clean on `observations.py` and
`test_observations.py`. Artifacts: `.tmp/t238/obs_somanycera_o.db`, `score_statements.py`, `sel_somanycera.json`.
### Stage N (T-238: the deck read's coined measures, slide-title period, deck basis, force-fit vetoes, 23 Nov 2026)

The 394-company deck read (`.tmp/t232read/obs_decks394.db`) was written before stage M, so most of its unverified
rows carry a free-coined measure id: 761,306 rows -- 480,459 verified (63.1%), 279,488 unverified (of which 112,622
carry a non-dictionary id), 1,359 quarantined. Stage N recovers the right rows by rules and never loosens a check.

- **N1 the coined-id map.** `.tmp/t238n/stageN_aliases.csv` (17,206 ids, 124,850 rows over this copy and
  `D:/RealityEngine/t230/obs_91_i.db`) records, per id, its rows, companies, sample printed labels, action, target
  and reason: 22 ids alias to an existing dictionary measure (3,187 rows, 239 companies), 26 clusters add a stage-N
  driver measure (4,678 rows, 302 companies; the dictionary goes 276 -> 305), and the rest stay unmapped
  (experience/rank/ESG/award names -- the stage-K governance ruling) or drop as document metadata (reference
  numbers, letter/quarter dates, CIN/SEBI citations). Wolf's guards bind every mapping: a level never merges with
  its change, a percent never with money (`dividend_payout` prints both and stays unmapped), a share of revenue
  never with a share of cost (the base is kept), different entities stay apart (JV/subsidiary vs company), a stock
  never with a flow (debt vs debt maturity), value never with volume, a yoy change never with a from-peak change.
  14 candidate pairs were rejected: value-vs-volume 4, level-identity 3, percent-vs-money 2, stock-vs-flow 2,
  level-vs-change 1, share-base 1, governance 1 (the entity and yoy-vs-from-peak guards had no candidate here).
- **N2 period from the slide title / the deck's as-of (revised by stage N2 after Wolf's hand grade).** `slide_period`
  takes the fiscal label only from the page's own title line, never the first three lines: the line must be short
  (<=12 words, <=90 chars), carry at least one word besides the label, and not be page furniture (page number, nav
  strip, "Investor's Highlights ..." footer, footnote marker) or a bare label ("9M 2025-26" over one column). A page
  printing two fiscal labels has no single period, so its flows stay `no_period` (`period_source='slide_title'`).
  `fiscal_periods` keeps the printed fiscal-year suffix ("9M 2025-26", never the truncated "9M 2025"). The deck-as-of
  rule (E1/D5) covers only a closed list of snapshot measures -- `capacity.*` (not utilisation/growth multiples),
  `shareholding_pct`, `count.shares`, and plant/outlet/branch/store/location counts -- never a count of customers,
  countries, employees or orders, and never a ratio or a growth; its stored value stays `deck_asof` (recheck renames
  the old `deck_period` rows and clears a non-stock deck-as-of). A growth/change row takes the later label of its
  printed pair, never the earlier one (IRCON "FY23 FY24 Y-o-Y" stored FY23 -> FY24).
- **N3 basis from the deck.** `deck_basis` reads every printed basis word in the document; when they all name one
  basis, a money row with no printed basis takes it with `basis_source='deck'` (new column). A deck printing both
  keeps its unlabelled rows unbased -- a conflict, never a guess.
- **N4 force-fit vetoes (T-237's hand grade).** `force_fit_veto` rewrites a printed pre-exceptional profit
  ("Profit before exceptional items" stored as `profit_before_tax`) to `profit_before_exceptional_items_and_tax`,
  and a cash-flow "change/increase/decrease in trade receivables/payables" stored as the balance to
  `changes_in_receivables` / `changes_in_payables` (both new dictionary ids); a plain trade-receivables level stays
  put.
- **N5 scoped recheck and gates.** `--recheck --only <selector>` over the rows carrying the seven reasons above
  (`no_period`, `measure not in the dictionary`/`undeclared_new`, `basis_conflict`, `no_unit`, `image_text`,
  `printed_label/axis not in the page text layer`), run as four store shards (29,048 pages, 249,992 rows) and
  merged back into `.tmp/t238n/deck_n.db`:

  | | before | after |
  |---|---|---|
  | deck copy verified | 480,459 (63.1%) | **490,408 (64.4%)** |
  | deck copy unverified | 279,488 | 269,508 |
  | deck copy quarantined | 1,359 | 1,359 (unchanged) |

  9,949 upgraded, **0 downgraded, 0 upgrades without a new printed source**; 81 further upgrades kept their old
  hard reason (`parts sum to`/`geography_not_printed`/`scale` -- the hard reasons then in force; T-242 on 26 Nov 2026
  added `not_company` and `subsidiary_unnamed` and the `gate_not_company` invariant, DEVELOPER_GUIDE). By the reason
  that blocked each row: measure
  6,398, period 1,857, printed text/OCR source 1,327, basis 367. After the pass 8,133 rows carry
  `period_source='deck_asof'`, 3,910 `slide_title`, 20,104 `basis_source='deck'`; **zero verified rows changed
  measure** (the 2% stop rule). The stop-rule sample: 300 random upgraded rows, every value printed in the page
  text (or on an OCR-routed page) and every stored `slide_title` period printed on its page.

  Regression: `--recheck` of `D:/RealityEngine/t230/obs_91_i.db` into `.tmp/t238n/obs_91_n.db` (4,453 pages,
  27,606 selected rows: 461 upgraded, 0 downgraded, 0 unproven) gated with `python -m reality_engine.scripts.regress
  observations --db .tmp/t238n/obs_91_n.db --baseline D:/RealityEngine/t230/obs_91_i.db`: **still right 118, fixed
  18, still wrong 34, changed 11, newly broken 0 -- gate pass**. That copy's stats: `slide_title_periods` 154,
  `deck_asof` 20, `basis_deck` 1,914, `measure_mapped` 177, `deck_asof_renamed` 2,078. Tests:
  `python -m pytest reality_engine/tests/test_observations.py -q` **145 passed** (6 stage-N tests: the slide-title
  period and its multi-period refusal, the shareholding/share-count deck as-of, the deck basis and its recheck
  rename, both force-fit vetoes, and the coined-id aliases/guards); `typecheck` clean on `observations.py` and
  `test_observations.py`).
### Stage N2 (T-238: the hand-read fixes to stage N's period, scope and order rules, 23 Nov 2026)

Wolf's independent read of 20 stage-N upgrades (`D:/RealityEngine/t238/stageN_grade.md`) graded measure remap 9/10
and basis 3/5 but period fill-in **0/5** (4 minor, 1 wrong), plus three rows that read as company totals though
they are a country/market figure or one client's order. N2 tightens the rules; it never loosens a check.

- **The four rules.** (1) `slide_period` reads only the page's title line (N2 bullet above): not the first three
  lines, not footer/header furniture, not a footnote marker, and not a bare column label on a multi-period page
  (N3 below: a bare single-period title is a title). (2) `is_stock_measure` is a closed list (capacity.*, shareholding_pct, count.shares,
  plant/outlet/branch/store/location counts); a customer/country/employee/order count, a ratio or a growth never
  takes the deck's as-of date. (3) `growth_change_period` moves a growth/change row to the later label of the page's
  printed pair (a page printing one pair of fiscal labels; a three-year trend prints no pair and the row keeps its
  own period). (4) `scope_cue` gives a country/industry/customer scope instead of the company's, and fills
  `observation.customer` from the printed client ("2 Orders from Nesco Limited"); a market/demand figure keeps a
  market scope the reader already gave it and is country only when its own heading names the country; a project
  named on an order-book case-study page is the client's, not company land. `force_fit_veto` maps an order quantity
  ("manufacturing and supply of 697 ... Wagons" under a secured contract) to `order.quantity` (dictionary 305 -> 306,
  aliases 180 -> 183) and never when the row also prints sold/dispatched/shipped.
- **Recheck and gates.** `--recheck` of the stage-N deck copy is run as a scoped pass (the pages carrying a
  slide-title/deck-as-of period, a growth/change row with a fiscal period, a market/demand measure, or a volume row
  with order wording) and merged back; rows outside those pages keep their stage-N values, so per-rule reverts are
  read by diffing against the stage-N copy. Regression on `D:/RealityEngine/t230/obs_91_i.db` into
  `.tmp/t238n2/obs_91_n2.db` (4,453 pages, 102,074 rows: 500 upgraded, 95 downgraded, 0 upgrades without a printed
  source) gated with `python -m reality_engine.scripts.regress observations --db .tmp/t238n2/obs_91_n2.db
  --baseline D:/RealityEngine/t230/obs_91_i.db`: **still right 118, fixed 18, still wrong 34, changed 11, newly
  broken 0 -- gate pass**. That copy's N2 stats: `slide_title_periods` 153, `slide_title_cleared` 0, `deck_asof`
  25, `deck_asof_cleared` 0, `growth_periods` 27, `customers_named` 171, `scope_cues` 290, `measure_mapped` 527.
- **Deck recheck (T-238 N2, 23 Nov 2026).** Scope = the 9,439 pages of `D:/RealityEngine/t238/deck_n.db` that carry
  a slide-title/deck-as-of period, a growth/change row with a fiscal period, a market/demand measure, or a volume row
  with order wording (56,406 rows). The pass is a `--recheck --out <copy>` over the affected pages only (no
  `--baseline`: that would overwrite the reduced copy), and each rechecked page is merged back wholesale into
  `.tmp/t238n2/deck_n2.db`, a copy of the stage-N deck DB, so pages outside the pass keep their stage-N values.
  **This job rechecked a seeded 300-document sample of the scope plus every document holding one of the 8 graded
  cases: 1,213 pages / 31,948 rows** (`.tmp/t238n2/sub_*.db`, merged by `.tmp/t238n2/merge_subs.py`). The other
  ~2,562 documents are a 6-14 GB Drive download and did not fit the 2 h budget; finish with `DOCS = 2862` in
  `.tmp/t238n2/build_subset.py`, then `python .tmp/t238n2/run_subset.py 0..5` and `merge_subs.py` (on a DSH-sandboxed
  host the fetch needs a 0777 temp root: a 0700 `mkdtemp` directory rejects raw_store's rclone list file, and
  `run_subset.py` installs one). Results on the rechecked pages: verified 490,408 -> **490,029** (442 verified rows
  reverted, 63 upgraded), unverified 269,508 -> 269,887, quarantined 1,359 unchanged. By rule (rows whose field
  changed / verified rows reverted): slide-title period 153/67, deck-as-of period 304/186, growth-pair period
  484/31, scope (country/industry/customer) 268/29, order quantity 18/0, other measure 31/0, other period 29/21.
  108 further reverts carry no period/measure/scope change: basis conflict 20, re-derived parts-sum mismatch 89,
  generic label 7, bridge step 2 -- all re-derived arithmetic refusals, not period fills. **Measure stop rule:
  measures changed on 42 of 19,607 verified rows on the rechecked pages = 0.21% (limit 2%)**. The 8 graded cases
  pass in `.tmp/t238n2/deck_n2.db` (KPIL/REPL/INFOBEAN slide-title periods cleared, IRCON 28.50% growth FY24,
  JWL 697 wagons `order.quantity` with no `volume.sales` left, ADANIPOWER 708 GW country, NISMGMT ₹1.94 Cr
  customer=Nesco): `python .tmp/t238n2/verify_cases.py`. Gate:
  `python -m reality_engine.scripts.regress observations --db .tmp/t238n2/deck_n2.db` **still right 40, fixed 4,
  still wrong 15, changed 1, newly broken 0 -- gate pass** (the one changed row is the known decks394
  `demand.peak` -> `capacity.total` measure line). The 20-row period sample with page refs is
  `.tmp/t238n2/sample20.md` (515 period-rule changes: slide-title 153, deck-as-of 304, growth pair 58).
- **Recheck CLI (T-238 N2 fix).** `--recheck --out X --baseline Y` now copies Y to X before reading (it used to
  ignore `--baseline` unless `--only` was given, so a recheck with only `--baseline` rechecked a fresh empty DB and
  exited 0: that is how the 04:00 run "finished" with 0 changes); a recheck that reads 0 pages exits 2 instead of
  reporting a clean pass; and `recheck_db` holds one `raw_store.keep()` per document, so each deck PDF is fetched
  once per recheck instead of once per page.
- **Tests.** `python -m pytest reality_engine/tests/test_observations.py -q` **161 passed** (12 N2 tests: the title
  line vs tile/footnote/column label and the un-truncated 9M label, the deck as-of closed list, the growth pair and
  the three-year refusal, the order-quantity veto, the client heading and customer name, the client-project land on
  an order-book page, the peak-demand scope, the recheck clearing a stale slide title and a non-stock deck as-of,
  the recheck rewriting an order quantity and a growth period, plus `--recheck --baseline` applying the N2 rule, a
  zero-page recheck exiting 2, and one raw-store keep per document); `typecheck` clean on `observations.py` and
  `test_observations.py`.
### Stage N2 round 4 / N3 (T-238: round 3's three rules finished, 23 Nov 2026)

Round 3 (`ec69d466`) added three rules but timed out before its recheck; Wolf's review of that commit found two
defects and round 4 fixes them, then finishes the recheck and the gates. The multi-period vetoes of N2 stay; the two
review fixes only restore periods (`slide_title`, deck as-of) that the over-broad rules had cleared.

- **Deck as-of closed list and forward vetoes.** `is_stock_measure` now also accepts `order.book`, `aum.value`,
  `loans`, `deposits`, `borrowings`, `net_worth` and `total_equity` (capacity.*, shareholding_pct, count.shares and
  the plant/outlet/branch/store/location counts stay). A row may take the deck's as-of date only when its label
  names no plan: `DECK_ASOF_TARGET_RE` matches forward phrasing only -- `to reach|touch|be`, `target*`, `aspir*`,
  `guidance`, `expected to`, `by FY<year>`, and a `<measure> to <number>` label ("NNPA to 0.18%", "YoY to reach
  Rs. 445 crore") -- so a plain "to" before a noun ("Loans to MSME", "Exposure to power sector") keeps the as-of.
  A page headed by a past programme (`COVID`, `Resolution Framework`) still refuses it. Corpus effect on the
  rechecked pages: 16 deck-as-of rows print a " to " in the label (all 16 refused by round 3's WIP regex, e.g.
  GRPLTD p20 "installed capacity to handle around"); the fixed regex refuses none of them, and no label matching
  the forward list holds the as-of (0 rows).
- **A bare fiscal title is a title.** `slide_period` no longer refuses a bare fiscal title because the next line is
  a bare number: AJMERA p17 prints "H1 FY26" over its project table (Marina, area.sold 1,49,229) and round 2 had
  cleared that row. The vetoes that stay are the multi-period table: a line printing two labels, or a page printing
  two distinct labels, dates nothing. `FISCAL_PERIOD_RE` still keeps the printed label whole, so "9M 2025-26" and
  "FY 2023-24" are stored as printed; `_fiscal_year` reads a range's closing year ("FY 2023-24" = FY24 = 2024).
- **A money change line is not a growth row.** `GROWTH_CHANGE_RE` matches only `_growth_yoy|_growth_qoq` and
  `_change_pct|_change_pp` rows, so `growth_change_period` no longer moves `cash_flow.net_change` to the later
  printed label (NAVINFLUOR p17 keeps -7.40 at FY24 and 1.37 at FY25; round 2 moved both to FY25 and unverified
  them). A true growth row still takes the later member of an adjacent printed pair.
- **Recheck (T-238 N3).** The same corpus round 2 rechecked: its 1,213 page-runs are 1,182 distinct pages / 331
  documents (its extra pass re-ran 31 pages), 31,152 stage-N rows from `D:/RealityEngine/t238/deck_n.db`. The
  CLI's `--only` selector has no per-document page pairs, so the pass drives the same `recheck_db` path with the
  exact pair set in six parts (`.tmp/t238n3/run_part.py`, 0777 temp root for the sandbox) and merges the parts
  into `.tmp/t238n3/deck_n3.db` (`.tmp/t238n3/merge_parts.py`); no model call. Part stats: `deck_asof` 29 +
  `deck_asof_fixed` 467 = 496 deck as-of periods set or repaired, `slide_title_periods` 77, `growth_periods` 20,
  `scope_cues` 268, `customers_named` 149, `measure_mapped` 50, `unproven_upgrades` 1 (POONAWALLA row 90428 kept
  at its stage-B status: the only refusal-to-verify).
  Verified 490,408 -> **490,268** (227 verified rows reverted, 87 upgraded; round 2: 442 / 63), unverified
  269,508 -> 269,648, quarantined 1,359 unchanged. By rule (rows changed / verified reverted): deck-as-of period
  112/78 (round 2: 304/186), slide-title period 34/14 (153/67), period replaced (growth pair or a printed label
  now stored whole) 576/19 (growth pair 484/31), scope (country/industry/customer) 268/5 -- round 2 counted 29,
  including the 24 deck-as-of and 5 slide-title reverts listed there -- order quantity 18/0, other measure 31/0,
  other period 29/21. 95 further reverts carry no period/measure/scope change (basis
  conflict, re-derived parts-sum mismatch, generic label, bridge step) and 82 upgrades are status-only recoveries.
  **Measure stop rule: 42 of 19,607 verified rows changed measure = 0.214% (limit 2%).** The 8 graded cases pass
  (`python .tmp/t238n2/verify_cases.py .tmp/t238n3/deck_n3.db`: KPIL/REPL/INFOBEAN periods cleared, IRCON FY24,
  JWL 697 `order.quantity`, ADANIPOWER country, NISMGMT customer), AJMERA p17 Marina is `H1 FY26`/`slide_title`,
  NAVINFLUOR p17 keeps FY24/FY25 verified, and INFOBEAN p5 (20240507) stores the whole "FY 2023-24" (FY24).
  Gate: `python -m reality_engine.scripts.regress observations --db .tmp/t238n3/deck_n3.db` **still right 40,
  fixed 4, still wrong 15, changed 1, newly broken 0 -- gate pass** (the known decks394 row `demand.peak` ->
  `capacity.total`).
- **Tests.** `python -m pytest reality_engine/tests/test_observations.py -q` **165 passed** (the N3 target-word
  test: "Loans to MSME"/"Exposure to power sector" keep the as-of, "NNPA to 0.18%"/"YoY to reach..."/"by FY27"/
  "aspire to 10 GW" do not; the AJMERA-shaped bare title with a bare number under it gets `H1 FY26` and
  `slide_title` while the one-line and two-line multi-period pages still refuse; the growth/money change pair;
  the whole "FY 2023-24" label); `typecheck` clean on `observations.py` and `test_observations.py`.

## Empty-input guard (25 Dec 2026)

`reality_engine/reader_input_guard.py` is wired into `reality_engine/v2/observations.py` (`process_window` and
`process_page`), `reality_engine/scripts/extract_deck_figures.py` (`Client._post`, `process`),
`reality_engine/research/filing_events.py` (`ask`, `run_model`), and `reality_engine/research/driver_claims.py`
(`process_batch`). Inputs with no readable text or numbers after stripping page headers/markers (and, for vision calls,
only when the page picture is also blank) are refused before any model call and recorded as `"no text on the page"`
(`skip` / `skips` / drop counter), never counted as read. Tests: `reality_engine/tests/test_reader_input_guard.py`.


