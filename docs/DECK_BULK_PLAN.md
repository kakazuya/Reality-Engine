# Reading all past investor presentations at low cost (T-256, 22 Dec 2026)

Reader since 24 Dec 2026: two lanes (`docs/DECK_READER.md`): `beam-contributor` for text, and for pictures our own image reader
through a file queue (none configured yet, so picture pages wait). The paid `hy4-flash` lane was removed on 25 Dec 2026.
The queue holds no pictures, about 630 bytes a page and one job and one reply file per deck (`docs/DECK_READER.md`).

Status: tested on 99 decks. **No bulk run has started and no store was written.** Owner decides after review.
Report: `D:/RealityEngine/reports/2026-12-22_deck_bulk_plan.html`. Working files: `D:/RealityEngine/experiments/deck_bulk_20261222/`.

## Recommended route

1. **Script on CPU, every page.** `deck_local_read` copies every printed figure with its position. `deck_label_chooser` picks metric, period and unit from the text around it and gives each label a certainty. Free, about 0.1 s a page on one core.
2. **OCR for pages that are pictures** (316 of 3,677 pages here, 9%), then the same chooser.
3. **A strong reader for the pages where the chooser is unsure.** Pages with three or more uncertain figures are 31% of all pages and hold 90% of the uncertain figures.

```
python -m reality_engine.scripts.deck_label_chooser read D:/RealityEngine/models/deck_label_chooser/v1_20261222.pkl OUT_DIR deck.pdf ...
python -m reality_engine.scripts.deck_label_chooser train MODEL.pkl ROWS.json     # ROWS.json: docstring of the module
```

Each output row has `v, metric, per, unit, sure_metric, sure_per, sure_unit, sure, bbox, note`. `sure` means the metric certainty is 0.7 or more. Load rows below that as `unverified`.

## Accuracy

Yardstick: the V6 readings of 99 decks. Scored figures are those printed once on their page in both readings (26,556). Each deck was scored by a chooser trained without it (five-way split by deck).

| | Right |
|---|---|
| Metric | 76.5% |
| Period | 85.5% |
| Unit | 91.1% |
| All three, where V6 gives all three (15,584) | 70.0% |
| Metric when `sure` (60% of figures) | 92.6% |
| All labels when `sure` | 79% |

"Right" for a metric means at least half word overlap with V6, or the same known measure. Naming differences count as wrong and a few wrong names count as right. V6 itself can be wrong. No large hand grading was done.
More V6 decks do not help: 12 training decks gave 78%, 79 gave 80% on the same test decks.

Same unseen pages, same rule (133 pages of ten decks, first version of the chooser):

| | Metric | Period | Unit | Speed |
|---|---|---|---|---|
| Position script alone | 61% | 92% | 65% | about 10+ pages/s on one core |
| Chooser | 72% | 92% | 95% | about 10 pages/s on one core |
| Qwen3.5 4B on a Colab L4, with script hints | 61% | 84% | 61% | 0.2 pages/s |

The 4B speed includes timed-out requests that were repeated; its steady rate looked nearer 0.6 pages/s.

Qwen3.5 9B on BDL, HFCL and BPCL (no hints): metric 63%, period 45%, unit 79%, against 78%, 96% and 85% for the chooser. On the 119 figures where the chooser was unsure it got 57 right, the chooser 54.
Picture deck (VGINFOTECH, CPU OCR, 3 s a page): metric 62%, period 86%, unit 94%. That deck was in the training set, so expect less on a new one.

## Machines tried

| Machine | Measured | Verdict |
|---|---|---|
| User2_HP (Snapdragon X, 15.6 GB) | 2B model on CPU: 328 tokens/s reading, 68 writing. 4B: 220 and 34 | too slow for bulk model reading; keep for OCR |
| MSI (GTX 1050 Ti 4 GB) | 2B model: 57 s for one slide including loading. 4B: 116 s | too slow for bulk model reading; good for the CPU step (757 GB free on D:) |
| Colab L4 | 4B: 0.2 pages/s in practice; one GPU session at a time on this plan; 2.73 units an hour | about 1.4 units used, machine deleted |
| Muse Glimmer 1.5 30B INT4 | not supported by vLLM 0.35.0 yet | not tested |

## Size and time

55,601 filings are listed, about 36,000 after removing same-company same-day repeats. About 26,000 decks are held, near 10 lakh pages at 38 pages a deck.

| Step | Pages | Time | Basis |
|---|---|---|---|
| CPU step, four processes | 10 lakh | about 8 to 10 hours | 251 pages in 26 s on one process |
| OCR on User2_HP | about 90,000 | about 10 to 12 hours | 126 to 160 pages a minute, earlier project measurement, not repeated |
| Strong reader | 3.1 to 4 lakh | 15 to 19 days | 864 pages in one hour on 19 Dec with 24 workers on `subq-savant-1.4-free` |

The strong reader's rate is one measured hour. It was not called for this ticket, so whether it is still free and can hold that rate for weeks is unknown. Without it, the CPU rows stand with their certainty and Muse can cover about 110 decks a week.
Download time from Drive (116 GB) was not measured. This PC has under 100 GB free on each disk, so stage PDFs on the MSI or in batches.

## Not solved

- Segment or product owner, nature (target or actual), basis and printed reasons are not chosen by the CPU step. The strong reader gives them on its pages; elsewhere the figure's sentence and page text remain searchable.
- Growth figures get the measure's name without the word growth. The unit (%) and the text around the figure show it.
- Period is the weak label on some decks; the worst deck has none right.
- Project order: a bulk run comes only after a pilot passes. Run a few hundred decks first and grade by hand.

Tests: `reality_engine/tests/test_deck_label_chooser.py`, `reality_engine/tests/test_deck_local_read.py`.

## Corrections from the 300-deck trial, 22 Dec 2026 (T-257, still running)

- The V6 archive on the MSI already held 722 decks and 23,206 valid pages, not 99 decks. It stopped on 20 Dec when 11 of its last 40 batches failed the checks.
- 9,052 pages of 300 unread decks (2021 to 2026, one per company) took 277 s on four CPU processes. 47 to 48% of pages have three or more unsure figures, not 31%. Five or more: 37% of pages, 90% of the unsure figures.
- 1,259 pages had almost no text. OCR took 1,315 s on three processes here, and 781 of them hold no figure, so OCR goes before the strong reader.
- Both Go accounts together read about 1,240 pages an hour on the afternoon of 22 Dec.
- `deck_figures.db` (15.1M model-read figures, October, never hand-checked) covers all 300 trial decks. On 1,035 pages its metric agrees with the strong reader on 83% of comparable figures and its period on 90%. Where chooser and old store agree the chooser is right 95% (sure) or 78% (unsure) of the time, against the strong reader; where they differ, 50% and 20%. Using it as a second opinion would cut the strong reader's text pages from 47% to 39% (three or more open figures) or 28% (five or more). Estimated on 150 decks.
- Drive download: 300 files, 1.63 GB, in about 140 s.

## Old store as a free second opinion (T-258 job 1, 22 Dec 2026)

`reality_engine/scripts/deck_page_rule.py` chooses the pages for the strong reader. `deck_figures.db` is opt-in (`--old`). Test: `reality_engine/tests/test_deck_page_rule.py`. Measured on 3,545 reader pages (2,248 planned
pages were still unread). **These are agreement with the reader, not accuracy.**

```
python -m reality_engine.scripts.deck_page_rule OUT.json CHOOSER_DIR [OCR_DIR] [--min-open 3] [--old OLD.db]
```

Where chooser and old store agree, the match with the reader is 94.6% (sure metric, 14,530), 77.7% (unsure, 6,075);
period 99.8% / 99.2%, unit 100% / 99.7%. Where they differ, chooser and old match: sure metric 51% / 46%, unsure metric
21% / 62%, sure period 24% / 69%, unsure period 7% / 61%, sure unit 81% / 17%, unsure unit 3% / 77%. So the rule takes
the old label for an unsure metric, any period and an unsure unit, and marks it in `from_old`.
On random check pages (under three unsure figures) sure and agreeing rows matched on metric 99.9% (995), period 100%
(824), unit 100% (813).

All 9,058 chooser pages of the 300 decks. A page is sent when it has at least k open figures (unsure metric and not
confirmed by the old store). Check pages are weighted up to stand for the unsent pages. "Captured" is the share of the
reader's figures present in the output.

| Rule | Pages sent | Metric | Period | Unit | Captured |
|---|---|---|---|---|---|
| Chooser only, 3+ unsure (old rule) | 49.9% | 99.0% | 95.8% | 96.5% | 94.1% |
| Chooser only, 5+ | 38.1% | 97.5% | 94.3% | 95.9% | 92.6% |
| Old store, 1+ open | 65.1% | 99.7% | 98.4% | 99.1% | 95.4% |
| **Old store, 3+ open** | **43.6%** | **98.0%** | **97.4%** | **98.5%** | **93.3%** |
| Old store, 5+ open | 31.7% | 96.5% | 96.7% | 98.1% | 91.6% |
| Old store, 8+ open | 21.6% | 94.4% | 96.0% | 97.5% | 90.2% |
| Old store, no reader at all | 0% | 84.6% | 94.0% | 95.7% | 85.0% |

**Recommended: chooser only, 3+ unsure (49.9%), old store off.** The table favoured the old store (43.6%), but hand
grading (next section) showed agreement with it is weak evidence, so it does not excuse a page from the reader and its
labels are not filled in.

Picture pages: OCR runs first. On 533 read pages where OCR found no figure the reader listed 210 figures (only 4 pages
had three or more). On 352 pages where OCR found figures it had 1,817 of the reader's 2,198 (83%). Skipping the
no-figure pages is cheap; OCR's misses on the other picture pages are the larger loss.

## Hand grading against the slides (T-258 job 2, 22 Dec 2026)

209 figures on 198 pages from 138 decks, frozen with seed 20261222 before any page was looked at
(sha256 `6164f7db...f9b4da`); route and certainty hidden while grading. One grader (the worker model, which wrote
neither route), and a row's fields could hint at its route. Right / (right + wrong), 95% Wilson interval; "all fields"
counts a "cannot tell" as not right. At most two rows per deck per group; groups are not weighted to the deck population.

| group | rows | decks | value | metric | period | unit | entity | all fields right | value+metric+period right |
|---|---|---|---|---|---|---|---|---|---|
| reader, hard pages | 40 | 37 | 39/40 98% [87%-100%] | 40/40 100% [91%-100%] | 38/39 97% [87%-100%] | 39/39 100% [91%-100%] | 29/29 100% [88%-100%] | 36/40 90% [77%-96%] | 37/40 92% [80%-97%] |
| reader, picture pages | 40 | 27 | 38/40 95% [83%-99%] | 40/40 100% [91%-100%] | 37/37 100% [91%-100%] | 40/40 100% [91%-100%] | 28/28 100% [88%-100%] | 36/40 90% [77%-96%] | 36/40 90% [77%-96%] |
| CPU sure, not sent | 40 | 35 | 39/40 98% [87%-100%] | 37/40 92% [80%-97%] | 35/40 88% [74%-95%] | 37/40 92% [80%-97%] | - | 31/40 78% [62%-88%] | 33/40 82% [68%-91%] |
| CPU unsure, not sent | 40 | 38 | 38/40 95% [83%-99%] | 15/39 38% [25%-54%] | 35/39 90% [76%-96%] | 35/40 88% [74%-95%] | - | 13/40 32% [20%-48%] | 14/40 35% [22%-50%] |
| CPU unsure but old store agrees | 40 | 36 | 38/40 95% [83%-99%] | 29/40 72% [57%-84%] | 32/38 84% [70%-93%] | 37/40 92% [80%-97%] | - | 20/40 50% [35%-65%] | 22/40 55% [40%-69%] |
| CPU sure, not sent, after old-store fill | 40 | 35 | 39/40 98% [87%-100%] | 37/40 92% [80%-97%] | 36/40 90% [77%-96%] | 37/40 92% [80%-97%] | - | 32/40 80% [65%-90%] | 34/40 85% [71%-93%] |
| CPU unsure, not sent, after old-store fill | 40 | 38 | 38/40 95% [83%-99%] | 16/39 41% [27%-57%] | 35/39 90% [76%-96%] | 35/40 88% [74%-95%] | - | 12/40 30% [18%-45%] | 14/40 35% [22%-50%] |

- The reader is right on value, metric and period 90-92% of the time; the CPU chooser's sure rows 82% (33/40). Neither
  reaches 95% per row.
- CPU unsure metrics are right only 38% of the time, so they must not be loaded as labelled facts.
- Old-store fill on the 9 rows it changes: fully right 3 before, 3 after. No measured gain.
- 15 whole pages: about 106 printed figures, none missed by every route (digits only, not labels). The draw had one
  picture page, without figures, so missed figures on charts and picture pages are **not** measured.
- Every wrong row with its page: `D:/RealityEngine/experiments/deck_trial_20261222/followup/job2_wrong_rows.md`;
  grades in `grades.txt`, sample in `sample.json`, scorer `score.py` beside it.

### Lead check of the grading (22 Dec 2026)

- 21 rows graded without a wrong field, drawn at random (seed 77) from groups a, b, c and e, were looked at again on the slides: all 21
  grades hold. One is debatable: "Finance cost 0.2%" is a share of revenue printed under the plain name.
- **16 of the 80 reader rows are not business facts**: slide numbers, phone numbers, a CIN, a branch code, axis ticks, a
  logo, title years. All were graded right. Without them the reader is right on value, metric and period in 57 of 64
  (89%); 4 of the 7 others are wrong and 3 could not be told. Such rows must be filtered before loading.
- The earlier estimate that the old store could cut reader pages to 28% rested on agreement only and is withdrawn. With
  the recommended rule 26,000 decks need about 14 days at the measured 1,240 pages an hour on both accounts
  (estimate: 30 pages a deck, about 53% sent including the 6% check).

## Reader stop and why pages failed (T-257, 22 Dec 2026)

- The HP reader halted itself from 17:44 to 18:23 because 11 of its last 40 batches failed the checks. Owner's rule: a
  failed check quarantines the page with its reply and reading goes on; the cause is found alongside. The trial runner
  `trial.py` (evidence folder) now does this on User2_HP. MSI has the new file too, but its running process loaded the
  old one, so `watch3.sh` on the PC restarts it if the old stop trips. Price, model, access and refused-request stops
  stay. **The archive reader of the full run (`subq_deck_archive.py`, copies on the laptops, not in git) still has the
  old stop and must get the same change first.**
- 126 finally failed pages at 18:25 (about 3% of pages read): 46 are scans whose hidden OCR text is wrong, 48 lack only
  one- or two-digit marks (letter-spaced "Q 1 F Y 2 4", list and page numbers), 32 are mixed (axis ticks, hidden text).
  On 12 slides looked at, no business figure was missing: the page text used by the check was wrong, not the reading.
- **Scans are different: they hold real misreads.** Four scan slides were looked at and two balance sheets compared
  figure by figure. Every line was returned, but one digit is wrong in at least two figures, proved by the printed totals:
  NAUKRI p19 cash 2,629.77 (slide 2,619.77) and JSWENERGY p70 non-current liabilities 4,150.76 (slide 4,150.75).
- Next: ignore letter-spaced text and axis ticks in the check, and re-check the kept replies offline; no page needs a new
  reading for that. On scans, keep single figures that differ by one digit from the hidden text set aside, and settle
  them by the printed totals; never waive the whole page. Script: `diag/fails.py`, list: `diag/final.json`.

## One list of measure names (T-258 job 3, 22 Dec 2026)

`reality_engine/scripts/deck_measure_map.py` maps printed names to the ids of `observations.py` (not edited).
Lists: `docs/measures/deck_measure_names_v1.csv` and `deck_measure_ids_proposed_v1.csv` (6 proposed ids, not in the
schema). Test: `reality_engine/tests/test_deck_measure_map.py`. Facts table proposal: `docs/DECK_FACTS_TABLE_PROPOSAL.md`.

- Input: reader rows plus sure chooser rows on pages not read: 16,538 printed names, 99,093 figures. Unsure chooser
  labels are left out (38% right).
- Covered: **40.9% of figures** (id or title 23.5%, judged 15.3%, proposed id 1.1%, alias 1.0%); 5.2% are not measures
  (page, registration and phone numbers); 53.9% stay as printed: segment and product names, one-off chart labels, and
  words that mean two things (Tax, Interest, Equity, Operating margin). Reader rows alone: 61% as printed.
- Hand check of 100 random mapped names (seed 20261222): 94 right. The six wrong kinds (revenue mix, revenue
  contribution, collections, advances, operating profit margin, NNPA) were then removed; the fixed list was not
  re-sampled.
- One id still covers different scopes: `revenue.value` takes "Revenue", "Total revenue", "Turnover", "Net sales".

## Question test, frozen and not yet run (T-258 job 4, 22 Dec 2026)

`D:/RealityEngine/experiments/deck_trial_20261222/followup/questions_frozen.json`, 100 questions, seed 20261222,
sha256 `582693aa4d761f0a31426d33ffd7965ec8506ccd992767b75a0d56950dd1da85` (script `questions.py` beside it). Only 3,709 of
5,793 planned reader pages (64%) had been read, under the 80% needed, so **no question has been answered**.

- The sheet shares 21 companies with the trial; 984 of its 11,095 questions are about them; 187 have a period that fits.
  Only **6 companies** qualify, so this set cannot show how the route does across sectors.
- Period fit: a named period must be completed before the deck's filing date and reach the last or previous fiscal
  year; an undated question needs a deck filed from 1 July 2025. A first draw capped at two per company gave 12
  questions and was redrawn before any answer (kept as `questions_frozen_first_cap2.json`).

Answer rules:
1. Every figure carries deck, page and period. No outside knowledge.
2. "Not in this deck" states the search done: words searched, pages opened, and that picture pages were checked.
3. Mark each: answered, partly answered, in the deck but missed, or not in the deck. "Not in the deck" is never an
   extraction failure; "missed" always is. The lead grades independently.
4. The project bar is 95% answered before any full run.

## Missed figures on picture pages, and a second name check (T-258, 22 Dec 2026)

- 12 picture pages with 8 or more reader rows (seed 20261223, `followup/pics.py`); 7 show data figures, 88 in all.
  The reader missed 3 (the "80%" charging figures on one Hero slide); OCR had them, so none is missed by both.
- The reader also copies text from phone screenshots (clock, "Ends in 3 days", dates) as rows. The not-a-fact filter
  should cover these.
- Measure list, second sample of 100 fresh mapped names (seed 20261223): 99 right, 1 doubtful ("Net Block" mapped to
  property, plant and equipment). Graded by the list's author, not independently.

## First 40 frozen questions answered (T-258, 22 Dec 2026)

- 2 answered, 16 partly answered, 22 not in the deck, 0 missed by extraction. 95% bar not met.
- Every planned reader page of the six decks was in, so the 80% gate across all decks did not apply.
- Cause: results-call questions ask for reasons, plans and terms a single deck does not print. A deck-only test on them
  measures the source, not the extraction. An extraction test needs questions whose answers are on the slides.
- Answers: `followup/answers_first40.md`, sha256 67819aa8c72a384154adb6893d1c45e2e6543d17bee985f4f5d08b30c7809832,
  figures checked against cited pages by `followup/check_answers.py`. Author-graded; independent grading pending.

## Extraction test with answers on the slides: "before" result (T-258, 22 Dec 2026)

100 questions from slide images, 83 decks, seed 20261223, `followup/extract/questions_extract_frozen.json` (sha256
06119b843cd469fb5587b1dbd25c5b324c957bcfcbf2e2d096fffa7085563dfb). Answered from extracted rows only, by one frozen
query (`followup/extract/query.py`, top 8 rows of the deck, no page number). 93 graded by the author; 7 pages are still
unread. Ranges are 95% Wilson intervals.

| Pages | Fully right |
|---|---|
| All | 69/93, 74% (64-82) |
| Read by the strong reader | 53/57, 93% (83-97) |
| Computer labels only | 16/36, 44% (30-60) |
| Route: unsure / picture / computer-only / check | 41/43 (95%), 11/12 (92%), 16/36 (44%), 1/2 |

- 24 not right: 17 missing, 6 partly, 1 wrong. Causes: 9 unclear label or basis, 7 query ranking, 7 not extracted
  (6 computer-only chart, prose or table footer; 1 check page), 1 period.
- The page rule was too thrifty: pages kept off the strong reader fail more than half the time. The lead now sends
  every page with a figure, image or drawing to the strong reader for the decks under test.
- Limits: the author wrote and graded; the strong-reader group is not a random sample of all pages.

## Held-out 100, frozen and not yet answered (T-258, 22 Dec 2026)

`followup/held/questions_held_frozen.json`, seed 20261224, sha256
0ba68c188bf27fea7a2df164fedbac9c07e3c2c3fb256ff52fa6f1cd91eccd67. 43 of the lead's 50 extra decks, at most 4 per deck
(48 unsure, 36 computer-only, 14 picture, 2 check). Written from slide images; the lead's lookup stores were not opened.
Frozen lookup: `deck_answer_store.py` on branch `deck-reader-check`, commit 9c79195a (content sha256
46e4ad1d96b703cc6f586f4631103427c91104b147a6a98a61ce12485b7d64aa, replaces 3f9d2996 after an independent review), 5
pages per question. A fresh agent that has seen neither slides nor answers gets only number, deck and question
(`held/questions_only.json`, sha256 a9d450e790ae0eb0cb7cc15ec2796f0fd7960adccfd8ca877cad1d20720456d0); the author grades
its frozen answers and the lead samples.

## Period, basis and scope labels on reader rows (T-258, 22 Dec 2026)

`python -m reality_engine.scripts.deck_labels ROWS.jsonl OUT.jsonl` (tests `test_deck_labels.py`). It adds `labels`
beside the reader's words, never over them, with where each value came from (row, column, table heading, slide
heading) or why it is unresolved. The deck's filing date stays in `filed`. Each row also gets `not_a_fact` from
`deck_reader_check.py` (taken unchanged, with `test_deck_reader_check.py`, from `deck-reader-check` commit 9c79195a). No model calls; 139,815 rows take 11 s.

- `period`: type (quarter, half, nine_months, year, point), start and end on the Indian fiscal year. The first of
  row, column, table heading, slide heading that names a period wins. "Quarter ended" without a date, a bare month
  column, a bare year and "A vs B" stay unresolved; a month keeps its end date.
- `basis`: standalone or consolidated only when the row or a heading says so.
- `scope`: segment, subsidiary, plant or company. Another company's name alone is not `subsidiary`.

Coverage on 80,227 figure rows of 278 decks (the 50 held-out decks left out): period 55% (an end date on 62%; the
reader's own period field is filled on 73%), basis 16%, scope 29%.

Hand check, 100 random figure rows, 82 decks, seed 20261225, graded by the author against the slide images
(`followup/labels/`). "Right when given" counts assigned labels; "found" counts assigned-right over every row where
the slide settles the answer. 95% Wilson ranges.

| Label | Right when given, first run | After fixes (same rows) | Found, after fixes |
|---|---|---|---|
| period | 43/51, 84% (72-92) | 45/50, 90% | 45/65, 69% (57-79) |
| basis | 15/15 | 15/15 | 15/15 |
| scope | 26/31, 84% (67-93) | 25/25 | 25/72, 35% (25-46) |

The second column reuses the rows that exposed the faults, so it flatters; a fresh sample has not been drawn.

Causes. Wrong period: a heading or date from another box on the slide, a balance-sheet column typed as a year instead
of a point. Missed period: growth columns "A vs B" (the current period is not kept), balance-sheet month columns,
dates stated inside a sentence or footnote. Wrong scope (first run): four of five were another company name read as
`subsidiary`. Missed scope: geography, product and channel names, branches, and company-wide figures where nothing
says "company"; this needs a per-deck list of segment names, not more patterns.

### Round 2 (Command, 22 Dec; code frozen at cf746c1d)

Rules added:
- "A vs B" growth keeps two periods (`start`/`end` and `base`).
- A balance-sheet month or year column is a `point`.
- A date inside a sentence is read only when exactly one period is named.
- A heading comes only from the row's own region or the slide title.
- Segment, geography, product, channel, subsidiary and plant names are learned from each deck's own rows; a
  recurring name under no such heading is `unknown`.

Coverage on 80,260 figure rows: period 60% (an end date on 65%), basis 16%, scope 62% (company 32,839 rows).

Fresh 100 rows, seed 20261226, 86 decks, no row from the first sample, drawn after the freeze, graded by the author
against the slides (`followup/labels/sample2.json`, `grades2.txt`), not tuned on afterwards:

| Label | Right when given (aim 95%) | Found of what the slide settles |
|---|---|---|
| period | 58/62, 94% (85-97), missed | 58/74, 78% (68-86), aim 85%, missed |
| basis | 17/18, 94% (74-99) | 17/18 |
| scope | 54/58, 93% (84-97), missed | 54/78, 69% (58-78), aim 60%, met |

Causes. Period left unresolved (12): a bare calendar year 5 (timelines, targets, market forecasts; counting it as
rightly unresolved would give 58/69, 84%), month columns not taken 3, short forms (`JQ'21`, `Q2 '25`) 2, a
calendar-year company's table 1, a table-wide trailing year 1. Period wrong (4): "Dec22", "historically", "during
the quarter" given the comparison quarter, and a two-quarter column called one quarter. Scope wrong (4): the company's
own name or brand read as a part 2, a peer company 1, an industry figure 1. Scope missed (20) is mostly company-level
rows that name no company. Basis wrong (1): a note says consolidated only from a later year.

### Round 3 (Command and Neon, 22 Dec; code frozen at 149c2512)

Added: short period forms (`JQ'21`, `Q2 '25`, `Dec22`), month columns that the slide gives a length, calendar-year
decks, multi-quarter columns, a bare year as `year_label`; own name and peer no longer read as parts; a `nature`
label (actual, guidance, projection, adjusted); a `scale` label; and deck-wide defaults (`deck_context`: reporting
period from title and slides 1-3, basis, money scale), marked `source = deck_default`. No default on a clash.

Fresh 100 rows, seed 20261227, 83 decks, graded by the author and, blind, by Muse Ember 1.1
(`followup/labels/sample3.json`, `grades3.txt`, `blind3/`). Agreement: period 90/100, basis 98/100, scope 90/100,
nature 98/100, defaults 49/54. Disagreements were settled by the author.

| Label | Right when given | Found | Second grader (right, found) |
|---|---|---|---|
| period | 64/66, 97% | 64/74, 86% | 89%, 79% |
| basis (row or slide) | 10/10 | 10/11 | 9/9, 9/10 |
| scope | 46/51, 90% | 46/80, 57% | 94%, 55% |
| nature | 92/100 | | 92/100 |

| Deck default (54 rows that took one) | Right |
|---|---|
| period | 7/20, 35% |
| basis | 9/14, 64% |
| money scale | 13/20, 65% |

**The defaults fail the 95% bar: they are hints only and no calculation may use them.** Period defaults land on
static facts, cumulative figures and ratios; scale defaults on counts, ratios and per-unit rupees. Scope is below
both aims this round (60% found, 95% right); period passes by the author's grade but not by the second grader's.

## Label faults from the second-order audit, fixed (T-258, 22 Dec 2026)

Rows: `DECK_ACCEPTANCE.md` (Neon). Counts on the 278 labelled decks, before -> after.

| Fault and fix | Rows |
|---|---|
| Nature words match whole words (`vision` matched Provisions); "will not be reclassified" plans nothing; a bare year is guidance only when past the filing year | guidance 5,357 -> 3,573 (1,801 removed, 26 added by the other changes) |
| Signature date stamps, and a sentence standing as a measure's value, are `not_a_fact` | 272 and 224 |
| Only words left after the company's name change the scope; a longer legal name is a subsidiary | "company" 34,720 -> 33,490 |
| `figure_kind` for percentages; against a base period or with growth words it is `growth` | 5,598 growth, 15,306 other percentages |
| A slide title row's basis reaches the slide's rows that have none (`source` `slide`) | +53 rows; basis stays at 16% |

On the three hand-graded samples: no correct guidance label lost. One row graded correct as "company" is now
`subsidiary` (Emkay; its entity cell names three subsidiaries, so the earlier grade looks wrong). Another 1,163 rows
lack a basis on slides where a note or section heading states one; they are left unset.

## Whole-word patterns (T-258, 22 Dec 2026, branch `deck-store-2`)

Every word pattern in `deck_labels.py` now matches whole words only (`deck_store.py` has none), each with a test.
Real faults found: "ratio" in operations, "rate" in corporate, "product" in productivity, "consolidat" in
"cargo consolidation", month names inside personal names. Words the accident used to reject as part names
(operations, continuing, shareholders, cash flow) are now listed outright; `production` is kept as its own word.
On 80,260 figure rows: scope changed on 553 rows (given 49,063 -> 49,091), basis on 19, nature on 3, period on 1.
Hand-graded samples: one label graded right is now wrong (Motilal "Home Finance", `product` -> `geography`).

## Basis from a section or note heading: hint only (T-258, 22 Dec 2026)

A slide whose section heading or note states one basis, with no row naming the other: 841 rows with no basis of their
own, 37 decks, 72 slides. 60 drawn (seed 20261222, 37 decks), graded by the author against the slide images:
**28 right of 60; the bar was 58.** So it is stored in `hint_basis` only. The 32 errors:

| Why the statement does not cover the figure | Rows |
|---|---:|
| A figure with no accounting basis (certificates, states, farmers, rank, dates of founding, legal text) | 13 |
| The note marks only its own figures (asterisk, superscript, a projection or net-debt footnote) | 8 |
| It heads one chart or panel, not the others on the slide | 6 |
| The figure belongs to another company or a market (NRL, a joint venture, a peer, disease funding) | 4 |
| The note says a different basis (subsidiaries included, one company only) | 1 |

Review of `145c53ac` returned four label faults, now fixed: a longer legal name whose extra word only describes
("X Technology Limited") is not the company; "up by 69%" and "FY24 P&L" are not guidance (a real year after "by";
an estimate letter attached to the year, or a spaced E); every EBITDA/EBIT/PBIDT spelling is matched; "(15)%" and
"15 percent" are percentages. Also: "timestamp of signature" is a stamp; "target audience" and "Outlook mail" are not
guidance; a bps or ratio measure keeps its unit. On 278 decks 1,115 rows change: nature 196, scope 618 (all none to
company, bare EBITDA rows), sentence set aside 51, percent 8, and period 142, basis 150, scale 74 (deck-wide hints
only; no period, basis or scale given by the row itself changes).
The second review (22 Dec, 40 of the 618 rows) found 2 that belong to a division and to an acquired company. An account
line that names no part is therefore no longer settled as the company's: on 278 decks 2,761 of 139,815 rows go from
company to unsettled with the reason "probably the whole company, not stated"; no other scope changes.

## Four label repairs after the merge (T-258, 22 Dec 2026, branch `deck-store-2`)

- A geography or channel kind is not given to a financial product's own name (loan, finance, insurance, deposit, card,
  lending): "Home Finance" on a branch map is what is sold there.
- A name of more than five words that is a place's works ("... at Dhamra in Odisha") or ends in Limited is not the
  whole company; it stays unsettled. Section names such as "cash flow from operating activities" stay the company's.
- A heading that writes "Name Ltd (ABC)" makes a row whose entity uses ABC that unit's: `subsidiary` when the name shares
  a word with the company, else `unknown`.
- A row whose metric is only "Slide title", "Page title", "Section heading", "Column period" and the like is
  `a heading, not a value` when its text states no claim (a bare title, a section name, a date, a slide or unit
  number). One that states a figure about something ("Power Demand grew by 10% in FY23") is kept. The row is never
  deleted, so a set-aside title can still give a basis.

On the 139,815 rows the first version (every heading row set aside) changed 965; 40 random ones were right by that
rule. The War Room then ruled that headline claims are facts: 64 rows came back. Of 40 sampled from the rows that came
back, one was a bare section label with a percentage ("Institutional Holders (More than 1%)") that is still kept, and
one rollout year, since set aside again.
