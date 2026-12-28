# Conference calls: what we hold, what investors ask, and the first test

Measured 23 Dec 2026, read-only on all stores. Evidence and scripts: `D:/RealityEngine/experiments/calls_plan_20261223/`
(`coverage.py`, `questions300.json`, `read_test.py`, `grade.py`, `read10/`, `audio/`). One grader (the author). Nothing
here is loaded into any store.

## 1. What we hold

A company-quarter is one company and one results quarter, taken as the last quarter ended before the exchange received
the announcement. Quarters ended Dec 2019 to Sep 2026 (28 quarters), from the BSE announcement feed (`bse_announcements.db`).

| Company-quarters with evidence of a call | Count | Share |
|---|---|---|
| Transcript text held | 9,491 | 42% |
| Transcript PDF listed in `corporate_documents`, no text | 8,874 | 39% |
| Transcript announced on BSE, not in our table | 1,331 | 6% |
| Audio announced, no transcript | 300 | 1.3% |
| Only the call announced | 2,682 | 12% |
| **Total (1,669 companies of 5,306 BSE codes mapped)** | **22,678** | |

- An audio or recording announcement exists for 14,909 company-quarters.
- Matching uses headline words and the first date printed in the call; 662 texts had no readable date and 1,000 held
  company-quarters had no matching announcement. Treat each row as about ±5%.
- NSE-only announcements and YouTube calls are not counted.
- Before 2022 most rows are "only the call announced"; transcripts were not routinely filed.

**Raw files.** `drive_index/doc_locations.db` lists transcript PDFs under `raw/concall_pdfs` and on Drive
(`arch17/InfoDiffusion_to_upload/pdfs/<SYMBOL>/CONCALL_TRANSCRIPT/`). On this PC I found **no** transcript PDF on disk,
so the paths in `corporate_documents` and the index are stale here. Drive copies were not checked. 21,778 rows, 20.3 GB.

**Stored text is not good enough to quote.** `document_chunks` holds 15,619 call documents (1,365 companies). Of a
random 1,200: 16% are cover letters or stubs; of the 1,004 long ones 749 (75%) are lower-cased with spaces put inside
numbers ("8, 880"), and chunks overlap. Fine for search, not for quotes. **Read again from the PDF.** A normal call is
17 pages, about 52,000 characters.

**Dates.** `doc_date`/`published_date` is often the crawl date (a FY19 Cipla call dated 2026-08-28). Use the exchange
dissemination time.

### Old rows: `concall_facts.db` (720,692 rows, 7,504 calls read, 1,264 companies)
40 random rows judged against the page:

| Check | Result |
|---|---|
| Quote stands in the call, word for word | 40 of 40 |
| Figure matches the quote | all 40 checked, no wrong figure |
| Speaker wrong (an analyst, or "Moderator", recorded for management's words) | 2 of 40 |
| Management's forecast stored as a plain key number, no certainty | 2 of 40 |
| Speaker's role unknown | 22 of 40 |
| Analyst's own words kept | 0 (a paraphrase in `item_json` only) |

Over all rows the role is `unknown` for 383,765 and `analyst` for only 2,853. **Reuse:** quotes and figures as a
recall check and a comparison set. **Do not reuse** speaker, role or kind.

### Pilot stores (781 registered: 365,377 `transcript_statement`, 3,006 `guidance` rows)
- `guidance`, 12 random rows: **7 are wrong and look confident** (current margin stored as a target; "22% margin" stored
  as revenue growth; a share of revenue stored as growth; order book and order bookings stored as revenue growth; a PAT
  margin stored as EBITDA margin; a material-to-sales ratio stored as revenue growth). Do not serve this table.
- `transcript_statement`, 12 rows: verbatim sentences, many filler ("Look forward to seeing you again"), management
  mostly tagged `md`. Raw sentences, not facts. Speakers not checked against pages.

## 2. Gap

- No usable text: 10,205 company-quarters have a transcript to fetch or re-extract; the 75% of held texts above also need
  re-extraction. In practice: **extract every transcript again from its PDF** (about 20,000 calls).
- Audio only: 300 calls. Only-announced: 2,682 more, of which an unknown share has a recording online. **Not checked.**
- Hours, at 53 minutes a call (mean of 3 recordings): **about 270 h certain, up to about 2,600 h** if every
  only-announced call has audio. My working figure is 1,000 h.
- Recording links are on company sites; 3 of 6 direct links tried downloaded (the others returned a web page or a
  certificate error).

## 3. What analysts ask

300 questions, 3 from each of 100 companies, 22 sectors, small to large (`questions300.json`), typed by hand. Ten types,
in the order that matters for 6-24 months ahead:

| Type | n of 300 | Needs more than this call |
|---|---|---|
| Demand and growth outlook | 39 | check against later results |
| Margin, input cost, price | 47 | check against later results |
| Capex, capacity, utilisation | 30 | earlier calls (timeline slips) |
| Order book, deal pipeline | 15 | results (order book against revenue) |
| Delivery against earlier promise | 10 | earlier calls, always |
| New products, businesses, acquisitions | 35 | filings, later calls |
| Competition, market share | 19 | peers' calls, industry data |
| Policy, regulation, geopolitics | 14 | policy documents, peers |
| Balance sheet, cash, asset quality | 19 | results and annual report |
| What is behind this period's figure (one-off or lasting) | 57 | results filing, previous quarter |

Also governance 8 (rare, but a red flag) and 7 with no real question. The extractor that found the questions needs a
"next question is from X from Y" introduction, so calls run otherwise are under-sampled.

## 4. The record for one statement

`company, call_doc, known_at, page or mm:ss, turn, speaker, role, kind (fact / expectation / view / question),
certainty (committed / expected / aspiration / possible / declined), topic, measure, scope (company, segment, brand,
plant, geography), low, high, unit, period, condition, quote, answers_turn, check_result, read_id`

- `speaker`, `role`, `page`, `turn` come from the script, never the model.
- `scope` is required: the test's main fault was dropping the segment or brand.
- "35% plus" is `low=35`, `high` empty. `answers_turn` links an answer to the analyst's question.
- An analyst's figure is never `fact` or `expectation`.

| # | Company, filed, page | Speaker (role) | Kind, certainty | Topic / measure / scope | Value | Period | Quote |
|---|---|---|---|---|---|---|---|
| 1 | APARINDS, 2024-09-04, p109 | Ramesh Iyer (management) | expectation, expected | capex / capex / company | 300-350 INR crore a year | next few years | "Capex we are likely to spend about INR300 crores to INR350 crores year- on-year" |
| 2 | RADICO, 2025-11-06, p12 | Abhishek Khaitan (management) | expectation, expected | margin / EBITDA margin change / company | +125 bp a year | next 2 years | "in the next 2 years, we expect the margin to increase by 125 basis points year-on-year" |
| 3 | RADICO, 2025-11-06, p3 | Abhishek Khaitan (management) | fact | growth / volume / brand After Dark | 1.9 million cases | last year | "Last year, it delivered volume of 1.9 million cases" |
| 4 | UJJIVANSFB, 2025-10-21, p3 | unnamed "Management" | expectation, committed | growth / book growth / secured book | low 35% | FY26 | "on track to meet the FY '26 guidance of 35% plus secured book growth" |
| 5 | CIPLA, filed date to be taken from the exchange, p18 | Kedar Upadhye (management) | expectation, expected | other / effective tax rate / company | 27-29% | next year | "we will be somewhere between 27% to 29%" |
| 6 | CIPLA, same call, p5 | Umang Vohra (management) | expectation, expected | new business / product filings / respiratory | 2 | FY20 | "we are expecting to file 2 respiratory products in FY 20" |
| 7 | PWL, 2026-02-12, p17 | Diwakar Shukla (analyst) | question | new business / acquisitions | - | - | "are you planning like what is the road map for the M&As piece of PW?" |
| 8 | PWL, 2026-02-12, p18, answers 7 | Prateek Boob (management) | expectation, expected | new business / acquisitions / India | 2 | next two quarters | "we will announce a couple of M&As in the next two quarters" |
| 9 | HFCL, filed date to be taken from the exchange, p25 | Mahendra Nahata (management) | fact | orders / order intake / company | 400 INR crore | Q1 FY21 | "in the quarter one roughly we have received 400 crores of order" |
| 10 | APARINDS, 2024-09-04, p4 | Kushal Desai (management) | view | growth / energy consumption / world, not the company | about 2x | 2020-2050 | "the energy consumption is likely to double" |

## 5. Reading method and test

Script: read the PDF, split into speaker turns, give each a role (speakers before the first question are management; a
later speaker named by the host is an analyst; anyone else unknown, never guessed). Model: labels statements by turn
number and copies a quote. Checks without a model: quote stands in that turn; figures stand in the quote; kind agrees
with role. Failures are held.

10 calls, 10 sectors (one is a 111-page investor day):

| | Gemini 3.1 Flash-Lite, one request a call | Gemini 3.8 Flash, windows of 14,000 characters |
|---|---|---|
| Requests answered | 9 of 10 | 8 of 51 (the rest refused: overloaded, rate limit, dead keys) |
| Rows | 93 (about 10 a call) | 238 (about 30 a window) |
| Held by the checks | 14 (15%) | 26 (11%) |
| Graded by eye among passed rows | 25: 2 wrong value or meaning, 2 more with an invented period | 30: 5 wrong meaning (segment or brand dropped, or wrong measure name) |
| Analyst questions captured | 0 | 37 rows |
| Quotes on the page | all passed rows | all passed rows |

- **Neither is good enough yet.** Wrong-and-passed is 1 in 6. Flash-Lite whole-call misses most statements.
- Speaker roles: the script's rule failed on several calls at first and was fixed; "unknown" remains on 0-28 turns a
  call, and letterhead lines are sometimes read as speakers. It needs its own graded check.
- Gemma 4 31B was tried on one call and refused all requests (overloaded).
- **14 of the 37 Gemini keys are dead** ("API key not valid"). This also affects other jobs using the pool.
- About 95 requests sent, none paid.

**Next route test** (before any build): the same 10 calls with windows on (a) `subq-savant-1.4-free`, the presentation
reader, run beside the decks on a second lane only if its refusals do not rise, otherwise after the decks finish in
about a week; (b) Gemma 4 31B (518,000 requests a day on the pool); (c) Flash-Lite in windows. Fixed prompt with
`scope`. Pick by wrong-and-passed first, then recall against rows graded by hand on 3 calls.

## 6. Audio

Two 5-minute clips from the question part of Concord (Q1 FY27) and Goodluck (Q4 FY26), scored against the filed
transcripts. Transcripts are tidied, so the error rates overstate the true ones; compare them with each other.

| Way | Word error | Figures right | Speakers | Minutes per audio hour | Cost |
|---|---|---|---|---|---|
| Whisper large-v3-turbo, CPU (`faster-whisper`, int8) | 15.4%, 16.9% | 17/18, 22/25 (the 3 misses look like number formatting) | none | about 23-30 | 0 |
| Gemini 3.1 Flash-Lite, free API | 18.7% (one clip; the other hit a dead key) | 16/18 | **wrong**: 3 labels for 5 people, two pairs merged, no names | about 1 | 0 |
| Gemini 3.8 Flash, free API | no result (overloaded, rate limit) | - | - | - | 0 |
| Colab units | not tried | - | - | - | units |

Recommendation: Whisper for words; speakers from a second pass. Speaker separation was **not** tested with any working
tool. Test next: full recordings (names are announced at each question, a 5-minute clip often has none) with Gemini
when its keys are fixed, and `pyannote` or `sherpa-onnx` on CPU. At 26 min an hour, 1,000 h is about 18 days on one
machine, 9 on the two laptops.

## 7. Plan for the trial

| Step | Who | Done when |
|---|---|---|
| 1. Replace or remove the 14 dead keys | War Room (Owner only if new keys are needed) | pool all valid |
| 2. Fetch 300 transcripts (spread by sector, size, year, layout), extract page text with PyMuPDF | captain, script | 300 with pages |
| 3. Speaker-turn script, graded on 30 calls | captain + 1 worker | 98% of turns right, no guessed names |
| 4. Route test above; freeze prompt and model | captain | wrong-and-passed under 3% on 3 hand-graded calls |
| 5. Read the 300 calls | script, free route | all windows answered or quarantined |
| 6. Unseen test: 100 questions written from page images by a second model, in the ten types; two graders, stricter grade counts | Astra writes the key, a different model grades with it | confident wrong near 0, then 90% answered |
| 7. Full run, newest first; audio after text | laptops | |

Forecast (model work at $0; windows of 14,000 characters, about 3,500 tokens in and 3,600 out each):

| | Trial (300 calls) | Full (about 20,000 calls + about 1,000 h audio) |
|---|---|---|
| Requests | about 1,400 | about 93,000 |
| Time at the route's pace | 1-2 h on Flash-Lite or Gemma | 9 days on Flash-Lite with 23 live keys (11,000 a day); unknown on SubQ or Gemma. 3.8 Flash cannot carry it |
| PDF fetch | 0.3 GB | 20 GB, temporary (delete after extract; Drive keeps it) |
| Kept on disk | about 60 MB | about 3-4 GB (page text 1.1, replies compressed 0.3, facts about 2) |
| Money | 0 | 0 |

## Not checked
Drive copies of the PDFs; how many only-announced calls have audio; NSE-only and YouTube calls; speaker separation;
pilot statement speakers; transcript-announcement false positives; a second grader on anything here.
