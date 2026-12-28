# Reading investor presentations with the free model

What reads a presentation page, how its reply is checked, and what the 300-deck trial of 22 Dec 2026 has shown so far.
Plan and earlier results: `docs/DECK_BULK_PLAN.md`. Evidence: `D:/RealityEngine/experiments/deck_trial_20261222/`.

## The reader since 24 Dec 2026: two lanes

`subq-savant-1.4-free` was withdrawn on 24 Dec 2026 at 04:15; both laptops stopped by themselves and lost nothing. Its paid
form would read about 7,000 pages a month inside one Go plan. `reality_engine/scripts/deck_two_lane.py` takes its place
behind the same queue, prompt V6, checks and archive (`deck_full_run.py run`). One page per request.

| Lane | Model | Sees | Takes |
|---|---|---|---|
| text | `beam-contributor`, high effort, free on Go (prompts may train it) | text pieces and filled shapes with box, size, colour, in reading order | pages with a usable text layer |
| image | our own slide readers on Colab (`slide_feeder.py`, built 25 Dec, never run live) | the 2048 px picture, through a file queue | scans, picture pages, broken text layers, and every page whose first reply failed a check |

- **Money:** the text lane stops the job at any price or allowance above 0. The paid image lane (`hy4-flash`) and its daily
  budget were removed on 25 Dec 2026 (owner's ruling); no paid model reads pictures.
- **Image reader:** `read_image(page) -> {reply, text, finish, usage, model, requested_at, completed_at, seconds}`, chosen by
  `image_reader.json` in the laptop's folder or the capture folder: `{"queue": "<folder>", "models": ["<name>"]}` (a relative
  folder counts from the file). Without the file every picture page waits.
- **File queue** (how a Colab machine feeds it: see the slide feeder below). No picture is stored.
  - `jobs/<document sha256>.jsonl`: one line a page, under 1 KB: `sha256` (of the picture), `page`, `prompt_sha`, `prompt_id`,
    `doc_sha256`, `path` (the PDF on the reading laptop), `drive`, `render` (PNG, width, height, PyMuPDF version). The same
    picture at the same page number in two filings is one job, read for both.
  - `prompts/<prompt_id>.json`: system note and prompt template, once; `FileQueue.prompt(job)` fills it and checks `prompt_sha`.
  - `deck_two_lane.job_picture(job, pdf=None)` renders the picture in memory and raises `ValueError` if the document or picture
    hash differs (a different PyMuPDF version can do that). Another machine passes the PDF bytes it fetched itself.
  - `FileQueue.pending()` lists the unanswered jobs. The reader appends one line per page with `append_line` to
    `replies/<queue_file>` (the same name as the job file): the eight fields above plus `sha256`, `page`, `prompt_sha`.
  - A line is taken only when all three match a job, `model` is listed and the types fit (`page` a whole number, `seconds`
    finite and not negative, `usage` an object or null, `finish` text or null). Else it is noted in `rejected/` and the page
    waits; the last fitting line wins. An unreadable (cut) line is left alone while the file is younger than 60 s, then noted.
    NaN or Infinity is rejected at once.
  - Nothing is rewritten or deleted; replies are kept. Old `.tmp` files are removed at start. `append_line` locks the file,
    so several processes may append to one file (without the lock Windows lost 15 of 200 lines).
- **PDFs of waiting decks** are kept while the laptop's PDF folder holds under 20 GB (`KEEP_WAITING`); above that they are
  removed (`pdf/parked.txt` lists them) and the job's `path` no longer exists: `job_picture` then fetches the PDF from
  `job["drive"]` in memory, and the reader does the same, so no byte is written or counted twice.
- **SSD writes** (5 real slides, 25 Dec 2026): a job was 426,577 bytes a page with the picture inside, now 631 bytes a page plus
  9 KB of prompt once per queue; one job file and one reply file per deck instead of two files per page. For 400,000 pages the
  job lines are about 0.25 GB (before: about 170 GB of temporary writes).
- **Waiting:** `deck_full_run.py` reopens a deck as soon as any waiting page has a matching reply, a terminal failure
  or a missing job to requeue. `subq_deck_archive.py` leaves other waiting pages in place without rendering them or
  charging an attempt. A deck stays waiting while any page waits. Once all settle, any quarantined page makes it partial.
  With no reader configured the run ends when only waiting pages remain and reports their count.
- **Blank pages** (`reader_input_guard.py`, before every send): a page with nothing but a page number and nothing drawn, or a
  flat picture, gets the batch state `blank`. Nothing is sent and it is never stored as read with no figures. A page with no
  usable text but something drawn goes to the image reader.
- **An image reply is final:** failed checks (an empty reply included) quarantine the page at once and reading goes on.
- **A cut between reply and checkpoint:** `reconcile` adopts valid and quarantined records from the archive, so no page is
  asked twice for the same attempt.
- **A page with a printed number is never stored as read with no rows** (`reader_input_guard.has_figure`; page markers, the
  page's own number and dates do not count): the reply gets `page_missing`, so a text page goes on to the image reader and an
  image reply is quarantined.
- **Verify:** `subq_deck_archive.verify(<capture folder>)` counts `unlisted_model` for image-queue records whose model the
  config does not list. `beam-contributor` records need cost, list cost and allowance all numeric 0. `hy4-flash` records before
  25 Dec 2026 are checked as plan use without money; one of that day, later, or without a time counts as
  `unlisted_model`, and the watch flags it.
  `deck_full_run.py check` looks for `image_reader.json` where `run` does.
- **Status: stopped on 24 Dec 2026 at 04:52.** The provider's page says Go is for coding agents ("Send typical coding agent
  traffic") and that traffic is watched for abuse. No bulk reading on Go until Owner decides (`tasks/DAILY_MEETING.md`).
  The HP also met HTTP 429 with a rest until about 05:30 IST after two minutes.
- The laptop's folder also needs `reader_input_guard.py`. There is no `--image-budget` option any more.
- Filings in a laptop's queue that its list does not hold (decks kept back for tests) get the status `not_listed`.
- **Reply form:** objects with the cell numbers 1 to 15 as keys, empty cells left out; half the output of named cells. The
  record keeps the provider's reply (`raw_reply`) and the same rows in the old form, so the store programs read both.
- **Extra checks on the text lane** (`label_problems`): figures named only "Metric" or "Value", and a half year, nine months or
  year holding less revenue or EBITDA than a quarter inside it. Both send the page to the image reader.

Test, 24 Dec (`D:/RealityEngine/experiments/reader_swap_20261224`): 36 pages of practice set 3 with 120 known figures, then 72
random pages of the development decks (12 without text), first replies only.

| Reader | Known figures of 120 | Replies not usable of 36 | Plan cost of 1,000 pages |
|---|---:|---:|---:|
| `hy4-flash`, no thinking, short form | 120 | 0 | 1.53 |
| `beam-contributor`, page geometry, high | 120 (drawing order), 114 (reading order; 5 of the 6 on one page the checks refused) | 0 and 1 | 0 |
| `beam-contributor`, words only | 111 to 120, some with a wrong quarter | 0 to 2 | 0 |
| `subq-savant-1.4` paid, high | 102 | 2 | 8.17 |
| `muse-ember-1.1`, low | 120 | 0 | 3.14 |

In drawing order Beam swapped half year and quarter on a slide whose right panel was drawn first. In reading order no period
contradicted the image lane on 1,271 figures both had read once on their page. An independent check of 60 of its figures against
the slides found 59 right, 1 incomplete, 0 wrong. Each lane missed about 6% of the other's
figures on text pages. Not shown by this test: small charts whose bars are pictures, and how long either model stays free.

## The first reader (until 24 Dec 2026)

`reality_engine/scripts/subq_deck_archive.py`, prompt `reality_engine/prompts/deck_raw_v6.txt`, model
`subq-savant-1.4-free` on OpenCode Go. Until 22 Dec these files were only on the laptops. The copy here differs from the
laptop copy (sha256 `2ded4677...`):

- **Failed quality checks never stop the reading.** The page goes to quarantine with its full reply and reading goes on.
  More than 25% failures in the last 40 batches prints one warning. The old version wrote `STOPPED.json` and halted.
- The prompt is read as text, so Windows line endings do not change its fingerprint.
- From the review of 22 Dec: a page without a text layer that comes back empty inside a batch is asked for again alone; a
  failed reply that names another model or a charge stops the job; an empty price list sends no request. The laptop
  copy lacks these. Checked on 3,320 pages read by then: no page had been lost this way.

These still stop the job at once: any price that is not 0, another model in the reply, lost access, five refused
requests in a row, a `STOP` file. The live MSI bulk queue (722 decks, stopped 20 Dec) still runs the old copy; replace
it before that queue is started again. Its original notes are on the MSI in `C:\RealityEngine\subq_decks`.

## Second look at failed pages

`reality_engine/scripts/deck_reader_check.py` repeats the check on kept replies, with no model call. The reader's own
check trusts the PDF's text layer, which is wrong on scans, letter-spaced headings and chart axes.

- `check(rows, page)`: ok or not, figures still missing, and `doubtful` figures. On a scan a figure one digit away from
  the hidden OCR text is doubtful and stays out of served facts. Settling it by printed totals is being built on
  branch `deck-totals`.
- `not_a_fact(metric, amount)`: why a row is not a business fact (page number, axis tick, phone, code, logo text, date
  label, no figure). Such rows are kept with the reason and never served.

Measured on the pages that had failed for good by 18:25 on 22 Dec: 76 of 126 recovered, with 21 doubtful figures; 48
still fail, 2 have no usable rows. The first version recovered 92, but an independent review showed it could pass a thin
reply on a small slide, so it was tightened. Damage test (rows removed from good replies): 152 of 152 caught.
On a scan most two-digit figures must be there too; one-digit figures and torn pieces of longer ones are OCR noise.
`not_a_fact` finds all 16 non-facts of the 80 hand-graded rows and flags none of the other 64. On 139,815 rows it leaves
82,660 facts. A name such as "Pin code coverage" or "New logo additions" counts as a measure unless its figure looks
like a phone number, PIN or code (second review, 22 Dec: address, membership and branch-code lines had slipped through;
1 of its 114 cases remains, and that is a real count). The rows set aside stay in the reading archive; the answer store leaves them out.

## Figures read from the picture

Both lookups (the one store, and this side file through `deck_answer_store.evidence`) mark a figure that does not
stand in the slide's own text; an answer resting only on such a figure is never sure. See
[DECK_STORE.md](DECK_STORE.md#figures-that-do-not-stand-in-the-slides-text).

## Which pages need the strong reader

The trial sent only pages with three or more unsure figures, picture pages and a 6% sample: about half. The follow-up
thread wrote 100 questions from slide images and looked the answers up in the stored facts. 93 are graded (by their
author, one fixed word search, so provisional):

| Page read by | Fully right |
|---|---|
| Strong reader | 53 of 57 (93%) |
| Small computer model only | 16 of 36 (44%) |

So the page rule was too thrifty. From 22 Dec evening the laptops also read every other page that has a figure, an image
or a drawing, in separate archives: `capture_c1` (83 decks of the question set, 1,013 pages), `capture_b2` (rest of the
50 extra decks, 674 pages), `capture_c2` (rest of the trial, 2,069 pages). The same questions then show the gain.

50 extra decks (`b/`, 973 chosen pages, companies of the investor question sheet) are the held-out set: a fresh 100
questions, seed 20261224, are written from their slides before any lookup is tried on them. One of the 50 was skipped
by the page rule. The bar stays 95%.

## Finding the slide that answers a question

`reality_engine/scripts/deck_answer_store.py` joins every reading archive of the trial (`arc/<laptop>/<archive>`), the
second look and the small model's rows into one side database, and finds the slides for a question.

- Every fact also carries the slide's heading, so "EBITDA 725" on the slide "Highway Business" can be found by segment.
- Two word searches, one over facts and one over page text, are joined into one ranking. Prose and dates are found
  through the page text. A short list of other names (PAT = net profit, market capitalisation = MCAP) is added.
- Keep the five joined hits and the first two by text, then add the first two by within-deck relevance and
  up to five distinct leaders by facts. Count each slide once. The joined ranking alone can miss a chart
  that is first by facts and has no matching text. Preserve the original fact rows in order, then fill each
  slide's own allowance (12 rows by default), deduplicating by row id.
- The within-deck score discounts words repeated on many slides and rewards headings, adjacent words and
  matching metric labels. Initials come from hyphenated terms and capitalised names. Longer word forms
  can match a stem. No new synonym groups. The trial keeps its existing FTS5 ranks as the starting point.
  The combined store builds a small in-memory FTS5 index of the selected presentation's bodies (same
  tokenizer) for each lookup, so other presentations cannot change those scores.
  Both use `select_evidence`. Lookup supplies evidence only.

Earlier development sample (83 partly read decks, 100 questions) had the key slide in the first three for 96
and returned the right slide and value for 93. The names list used those questions. Six of the seven misses
were slides read only by the small model. In the separate second graded set, ten sentence slides ranked
sixth to eleventh in the joined search, which is why the two text leaders are retained.

### Three graded sets, 22 Dec 2026

Run `python -B -m reality_engine.scripts.deck_lookup_measure D:/RealityEngine/experiments/deck_trial_20261222`.
The read-only script `reality_engine/scripts/deck_lookup_measure.py` counts the exact key page. Characters count
the full evidence JSON with Unicode unescaped. Times cover lookup only. The comparison used base `46429995`.

| Set | Key /100 before → after | Held out /100 | Mean slides | Mean characters | Mean ms |
|---|---|---|---|---|---|
| 1 | 99 → 100 | 99 | 5.02 → 5.85 | 28,499 → 34,574 | 4.2 → 7.0 |
| 2 | 100 → 100 | 100 | 5.17 → 5.85 | 25,212 → 30,019 | 2.9 → 6.4 |
| 3 | 92 → 99 | 99 | 5.36 → 6.43 | 31,210 → 38,668 | 4.0 → 7.8 |

`--splits` selects the shortest fact shortlist (1–5) maximising exact hits on the other two sets.
Lengths chosen for sets 1, 2 and 3 were 1, 5 and 5. Only this setting was held out. The examples were known
during design. These checks measure retrieval only. All 14,563 original trial fact rows survived.
Set 1 question 6 misses slide 26 only with the shorter shortlist. Slide 23 gives the same revenue.
Set 3 question 62 misses a group-logo slide (5). Slide 1 explicitly states the group.

Tests include `reality_engine/tests/test_deck_answer_store.py`, `reality_engine/tests/test_deck_store.py`,
`reality_engine/tests/test_subq_deck_archive.py` and `reality_engine/tests/test_deck_reader_check.py`.

### Slide ranking (T-258, 23 Dec 2026)

`select_evidence` in `reality_engine/scripts/deck_answer_store.py` reranks the same candidate pages with no page added or dropped and keeps main's fact selection in the new order (initial shortlist plus each page's allowance), so evidence size equals main and no page loses fact rows. Fact rows are read only for the chosen presentation: the unified store by `deck.fact_lo/fact_hi` and the top-60 fact-hit ids, a side store by those ids through the primary key; `doubt` and `not_a_fact` rows are excluded where those columns exist. `confidence_check` from the reviewed patch was rejected and left out.
Scoring: question terms (IDF over the deck, one regex pass), 2/3-word phrases, how-many number proximity, and each page's best fact row by metric, canonical period (`Q3'FY26`=`q3fy26`; `FY25` does not match a quarter) and basis. Single-rule ablation on sets 1-4 dropped the CIN rule (removing it changed no count) and the honorific-near-role rule (removing it raised set 3 first-place by 2); how-many proximity stayed (removing it lowered first-place by 2 across sets 3-4).

| Set | Shown main/new | First | Top 3 | Fact rows | Characters |
|---|---|---|---|---|---|
| 1 | 100/100 | 77/77 | 97/97 | 60.3/60.3 | 34,574/34,574 |
| 2 | 100/100 | 70/84 | 82/100 | 53.5/53.5 | 30,019/30,019 |
| 3 | 99/99 | 50/69 | 70/85 | 67.6/67.6 | 38,668/38,668 |
| 4 | 95/95 | 61/63 | 78/89 | 66.7/66.7 | 36,453/36,453 |

Lookup time was within 20% of main (interleaved medians main/new: 9.2/10.3, 9.1/10.0, 10.1/11.3, 11.4/11.9 ms) and flat with store size.

Slides with text and no fact rows enter only the text search (one source in the joined score) and only the top two text hits become candidates; the two set-4 misses are such slides. A top-four no-fact text allowance would show both but grew mean pages by about 3 and characters by about 6,000 on sets 3-4, so it was not added. `n.py` finds no lost key figures.

## Reading all past presentations (prepared 22 Dec 2026, not started)

`reality_engine/scripts/deck_full_run.py`, same prompt, model and price rules as above. Ticket T-257.

**List.** One deck per sha256 of the Drive copy (`gdrive:InfoDiffusion_archive/decks`), with every filing that carries it
and the earliest publication time as `known_at`. Built on the MSI from a fresh Drive listing and the live queue
(read only). Excluded: the 300 trial and 50 extra decks, readings kept in the live and 21 Dec side queues.

| | Decks |
|---|---:|
| Held on Drive (23,596 files) | 23,324 |
| Already read and held | 350 |
| Left | 22,974 |
| MSI list / HP list | 11,487 / 11,487 |
| Only on Drive (no filing names them; MSI list) | 307 |

The 722 readings of the live queue are all of decks published 7 Nov to 18 Dec, newer than the Drive copy. **Not held,
so not in the list:** all of 2020, about 300 BSE filings a year for 2021-2025, about 2,600 BSE filings of 2026, and most
NSE filings by file name (many are the same deck as a held BSE copy; how many is not measured).

**Size** (200 random decks): 32.4 pages a deck, so about 745,000 pages (95%: 700,000 to 790,000) and 256,000 requests
before the same-text rule removes NSE/BSE twins. Practically every page has a figure, image or drawing, so the skip
rule (plain text with none of these) saves almost nothing. PDFs about 57 GB and archive about 9 GB per laptop.

**Order and split.** Newest first. All decks of one company are on one laptop, so the same-text rule works there.

**Sources.** MSI: Drive, else the exchange. HP: the exchange only (its rclone has no access to that folder); bytes
that differ from the Drive hash are refused and the deck ends as `fetch_failed`, to be given to the MSI. A PDF is
deleted when its deck is finished (Drive keeps it) or given up. Each PDF is written once.

**Running unattended for days.** Only these end a run: any price above 0, another model, lost access, five refused
requests in a row, a `STOP` file, and 190 GB written (`capture/STOPPED.json` gives the reason).

- A page that cannot be drawn or read is quarantined with its reason (`capture/archive/errors`); a deck that cannot be
  opened ends as `fetch_failed` after four tries. Reading goes on.
- Below 30 GB free the job waits, a minute at a time.
- A request ends after 660 s in all or 240 s of silence (keep-alive lines do not extend it). A hung request is sent again
  alone, up to 3 times, with nobody else paused. Then the other batches decide who is to blame. At least four of them
  answered for every one that hangs, each counted once by its latest outcome: the pages themselves hang; they are split, tried again and in the end quarantined, and nobody
  else slows. Otherwise the service is in trouble: the workers are halved, at most down to a quarter, with a rest of 30 s
  (a hung request waits for minutes by itself and cannot flood the service). The first 12 such rounds do not count
  against the pages, so an outage does not cost good pages their tries.
  A refusal (429, 5xx, no connection) backs off at once, down to one worker and up to 30 minutes. Once replies
  are good again, a quarter of the workers returns per 20 good replies (`recovery_step` in
  `reality_engine/scripts/subq_deck_archive.py`; it was a sixteenth, and one 503 at a start cost about 17% of that run).
- When the service pushes back, everybody pauses and the workers are halved once per incident: requests already under way
  fail together and count as one. Batches already handed to a worker wait for a free place too, so after the pause only
  the halved number of requests goes out. The workers climb back by a sixteenth of the maximum per 20 good replies to
  requests sent after the refusal.
- A damaged archive record is skipped; the good records before and after it stay visible, so nothing is read twice.
  `STOP` is seen within 5 seconds, also during a one-minute wait.
- An unreadable `written.json` is replaced by an upper estimate from the queue.
- `status` shows `last_10_min` pages. The next decks open while the last batches of earlier ones are still being read.

**Commands** (PC, any shell; each laptop uses its own OpenCode Go key). Start them only after the trial reading has
ended on that laptop.

```
ssh user2@192.0.2.1 "python -X utf8 -B D:\deck_full\deck_full_run.py start"
ssh user2@192.0.2.1 "python -X utf8 -B D:\deck_full\deck_full_run.py status"
ssh user2@192.0.2.1 "python -X utf8 -B D:\deck_full\deck_full_run.py stop"
ssh user3@192.0.2.1 "C:\RE\subq-night-20261221\.venv\Scripts\python.exe -X utf8 -B C:\RE\deck_full\deck_full_run.py start"
ssh user3@192.0.2.1 "C:\RE\subq-night-20261221\.venv\Scripts\python.exe -X utf8 -B C:\RE\deck_full\deck_full_run.py status"
ssh user3@192.0.2.1 "C:\RE\subq-night-20261221\.venv\Scripts\python.exe -X utf8 -B C:\RE\deck_full\deck_full_run.py stop"
```

`start` takes `--workers` (default 48) and starts a windowless process that outlives SSH. It registers no scheduled
task, so after a reboot run `start` again; reading resumes and no finished page is asked twice. Output is in `run.log`,
the small status in `capture/summary.json`, replies in `capture/archive`. A price above 0 writes `capture/STOPPED.json`
and ends the job. The HP depends on the Python environment in `C:\RE\subq-night-20261221`: do not delete it.

**Keeper (23 Dec 2026).** `reality_engine/scripts/deck_keep.py` runs on both laptops every 10 minutes (task
`RealityEngine-DeckKeep`, no window, no model). It starts a reader whose process is gone, at most 3 times an hour (`keep.log`),
never one that was stopped (`STOP`), held for a price or finished. Reason: on 23 Dec one PDF made PyMuPDF crash while drawing a
page (Windows code 0xC0000374, no Python error); the MSI reader died at 04:59 and stood still for an hour. Every start of
`reality_engine/scripts/deck_full_run.py` now tries each waiting PDF in a process of its own first; one that crashes ends as
`pdf_crash` and waits for another drawing program. Its pages are missing until then.

**Moving unread decks** (stop both first): `deck_full_run.py give --count N --out move.json` on one laptop, copy the
file, `take --in move.json` on the other. Pages already read travel with the deck and are not read again.

Tests: `reality_engine/tests/test_deck_full_run.py` (no network, no model call).

## Quality watch for the long reading

A reply cut in mid-stream counts for no page measure and no model: its pages are read again.
`reality_engine/scripts/deck_reading_watch.py [RUN] [--machine MSI|HP] [--out JSON] [--now ISO]` reads a run read-only: the
batch and filing tables, and the last 64 MB at most of the newest archive files. Without RUN it takes the run written last,
so it follows exam -> full by itself. It never stops a reading. Each laptop runs it every hour without a window and writes
`status/reading_watch.json`, which the patrol shows (`working`, or `failed` with the measure as blocker and ten example pages).

| Measure, per hour of 100 pages or more | Normal | Flag |
|---|---|---|
| Valid pages | 213-1,406 | low |
| Refused pages per 1,000 | 0-53 (`low_number_recall` 52, `digit_mismatch` 12, `not_a_json_array` 1.7) | high |
| Rows per valid page | 21.8-37.3 | both |
| Empty pages per 1,000 | 46-169 | high |
| Printed numbers found in the reply | 0.853-0.984 | low |
| Median seconds per reply | 86-272 | high |

A measure is flagged after two such hours running outside its range; another model name, or a stop with presentations left,
at once. The ranges come from 14 capture-hours of one evening (22 Dec) on one laptop, and the "0 false flags" of the replay were
counted on those same hours: learn them again after the first full day. In the replay, half the rows missing or 10% more
empty pages passed 1,083 pages before the flag.

## Blank slides (25 Dec 2026)

The archive reader still sends a blank slide with its batch: its queue knows only "valid" replies, so a skipped page
would make the whole deck look unread. The two-lane reader above uses `reality_engine/reader_input_guard.py` and stores
such a page in the state `blank`, sent to no model.

## Slide rows from Gemma and Paddle (25 Dec 2026)

`reality_engine/scripts/slide_rows.py` turns a slide reading into the 15-field rows. `expand` (Gemma's compact reply) is
the experiment's `expand.py`, changed in these cases (review 4; 17 of 1,114 rows of the 20 test replies differ, all growth
columns):

- A printed tag with "per <anything>" ('Rs per share', 'per tonne') is that figure's unit and never takes the block's
  crore or lakh. A note with a figure before "per" ('Face value: Rs 1 per share') is not a unit. A label that says per share,
  EPS, DPS or BVPS without a tag is left without a unit under a money scale.
- QnQ, HoH and Grw columns are changes: they take no period list and no block period.
- In a range ('400 to 500 Cr') the unit after the second figure counts.
- All row labels of a table are read before a two-unit block ('Rs Cr, %') is resolved; if nothing says which, neither unit
  nor currency is given.
- A block `period=` that lists several periods is left empty.
- 'number', 'nos' or 'count' on a figure whose name says ratio, turnover, days, times, coverage or (x) is no unit and is not
  served. A label per share that loses the block's crore or lakh loses the block's currency with it.
- **Change badges (25 Dec 2026, T-265 repair 3):** a bullet (`- 29% YoY`, `- -5% YoY`) or empty-value pipe row (`| +19% YoY | . | . | . |`)
  under a block with figures becomes a structured row only when **exactly one** eligible comparison is proven: both base and
  compared period are present in the block for the same measure and same period type (quarter/half/9M/year) matching the printed
  comparison word, and the printed figure agrees within its own rounding (keeping the printed sign; an unsigned badge matches
  both directions only when no signed sibling in the block claims the other period). Zero or several matches leave the period
  empty. The all-percentage Paddle cell search and `<=1` allowance are gone: a Paddle chart cell may supply a period only under
  a column heading matching that same comparison word and measure, and only if that period is in the block's eligible set. If
  position alone names an eligible bar within one rounding step (e.g. `4.86%` printed as `4%`), the printed value is kept with
  a `"figures give ... (not arithmetic proof)"` note; if position is absent from the saved replies, the period stays empty and
  cell 13 says so. A stacked chart's `Total` row takes a measure
  (`"Revenue growth"`) only when its whole heading is exactly that measure; every other heading, and all neighbour charts, leave
  `"Total growth"` under the printed heading. Otherwise `measure = "change"` with the
  badge text verbatim and cell 13 `"measure not proven"`. `CAGR`, `share`, `margin`, `target`, `guidance` and `volume` keep
  their printed words as text. Bullet stripping removes only one leading `- ` or `• ` so negative signs survive. `combine()`
  never backfills unit or period from Paddle into an unproven badge row. Computed values are never emitted.
- **Slide titles in their own text row (25 Dec 2026, T-265 repair 3):** `combine` stores the validated slide title ONLY in its
  own text row (`2_region = "slide_title"`, `3_metric = "text"`), never prefixed into figure rows, block names, labels, regions
  or the business filter (`_join_region` is gone; unnamed blocks keep an empty region). A title requires page-heading evidence
  (Paddle `doc_title` or `paragraph_title` at the page top; `figure_title` never counts) AND agreement of the other reader.
  Disagreements, single-reader-only headings, unit notes, dates/periods/comparisons (including `FY 2025-26`, `January 2026`,
  `Q1 & H1 FY26`, `Q2 FY26 vs Q2 FY25`, `(Quarter Ended ...)`), page/section numbers, badges, closing/boilerplate headings,
  trailing colons, sentences/taglines, company/issuer names and aliases (including legal-suffix stems, `company_names` aliases,
  and bare org nouns like `Labs`/`Industries` without a section word) are rejected. A slogan passes only as `doc_title` with
  agreement. `deck_labels.py` retains `_block_region` for legacy `<slide title> > ` rows.
- **Gemma footnote rescue (25 Dec 2026, T-265):** when Paddle has text rows, `combine` still keeps any Gemma text line (other
  than a bare 1-3 digit page number) that carries a figure missing from all already-emitted rows, so footnotes such as
  `* Excluding non-callable deposits of INR 3,960 million.` and cover-letter scrip/ISIN lines are not dropped.

Tests: `reality_engine/tests/test_slide_rows.py`.

## Slide feeder: our own readers on Colab (built 25 Dec 2026, proven on fakes only, never run live)

`python -I -B reality_engine/scripts/slide_feeder.py status|run --capture <folder>` takes the waiting jobs of the image
queue. `<folder>/image_reader.json` must list the model `slide-paddle-gemma`.

- **One lease, many bundles.** `audio_colab.py`'s own allowance, booking, sweeper, machine timer (90 minutes) and stop; its
  `watch` calls the feeder's `tick` after each poll. Both `await_lease` and `one_lease` use `audio_colab.blocking_leases()`:
  a stopped lease stays booked and open until the sweeper closes it at hard end + 30 min, but the next lease may start as
  soon as the last lease has valid `.stopped` proof (abandoned, stop accepted, two good empty account lists at least 60 s
  apart). `Feed.active_lease()` picks the non-abandoned open lease by start time, never by filename order.
- **Bundles** (at most 200 pages, rendered into a tar held in PC memory) go up as `in/<n>.tar` then `in/<n>.ok` (hash and the
  seconds left), by `slide_feeder_put.py` in pieces of 8 MB (one request of a whole 100 MB bundle was cut 3 times out of 4 on 25 Dec; a cut starts the file again, the machine checks the hash); no PNG is written on the PC. While the machine reads bundle n the PC sends the
  next, at most 2 waiting. A page that failed once goes out again in a later bundle. A failed upload is tried at the next
  poll (3 in a row, then no more); it never ends the lease. When nothing is left to send or to wait for, `in/END` stops the
  worker at once. No page is started in the last 10 minutes of the lease.
- **On the machine** (`slide_feeder_worker.py`): PaddleOCR-VL reads every page that has arrived, then Gemma 4 12B the pages
  where Paddle's layout has a chart block, a table it cannot grid, or a table figure without period or unit (a change column,
  YoY, QoQ or Variance, has no period of its own and needs none). Models stay loaded between bundles. `models_together` false
  (the default: not known to fit a T4 together) swaps once a round, and the bundle is made large enough for the swap
  (`swap_s`) to stay under 10% up to the 200-page cap. A crashed reader is loaded again once; a second crash ends the lease.
- **Machine checks:** a model is hashed once and llama.cpp unpacked once a lease; a port already taken or a server that
  answers with another model is refused; the other paddle wheel is uninstalled first and a long install reports every 30 s.
  Paddle reads 16 pages at a time: if a crop fails or is cut, those pages are read again one by one and the one that has it is
  failed. A Paddle process that ends blames the first page it left and goes on with the rest (two starts without a page blame
  the first, a third ends the reader).
- **Estimate:** `slide_feeder.py estimate` prints pages a lease and units per 1,000 pages at 100, 300, 600 and 1,000
  pages/hour. `setup_s` 600, `swap_s` 90 and the speeds are assumptions until a live run.
- **Rows** (`slide_rows.combine`): a figure both read is served once with Gemma's labels, period and unit; a cell Gemma left
  blank is Paddle's and cell 13 says which; what Paddle read otherwise stands in cell 13. Where Gemma did not read the page,
  Paddle's rows are served as they are. A Paddle chart row Gemma's reading has no match for is not served. Cell 15 holds
  `read_by=paddle|gemma; agreed=yes|no|one reader only`, so the reply keeps the 15 fields. In `deck_store.py` the
  `presentation_fact_all` view exposes cell 15 as `other` (required view column), and `deck_ask.py` adds the note
  `read by one reader, not confirmed by the second` beside `agreed=one reader only` figures without changing `printed_sure`
  (old decks with empty cell 15 stay byte-identical).
- **`agreed=yes` is a strict whitelist** (`slide_rows._proof`, `_unit_proof`, `_period_proof`): both readers must state the
  same cell-by-cell labels in cells 3, 9, 10 and 11 (equal after Unicode NFKC, casefold and collapsing spaces; order,
  hyphens, slashes and brackets count), a value matching the strict number pattern (optional minus or full round brackets,
  digits with commas, optional decimals; trailing `%` only when the unit is `%`; no stars, daggers, `~`, words or bracketed
  years), a whole unit and currency present in the explicit unit/currency table (`%`, `bps` and `x` need no currency; money
  requires matching currency), a full-match parsed period with equal type/start/end (never a prefix), and equal basis (or
  neither). Any estimate, projection, target or approx word anywhere in either row blocks `yes`; `grid_fields` also flags
  `est` cells as `estimate`. `no`: the readings differ and cell 13 says unsure. Two different values for one label stay as
  two rows. A Paddle cell `10,737 (34%)` is two figures, the amount never in %.
- **Serial-number columns** (`slide_rows._serial_col` in `grid_rows`): a table column whose non-empty body cells are only
  `1, 2, 3...` in order (rowspan repeats allowed) beside a text column is dropped before reading figures and row labels, so
  it makes no figures.
- **The reply** (`reply`, kept as `raw_reply` in the archive) holds Paddle's blocks, Gemma's own text, lines `expand` could
  not read, Paddle chart rows that are not served, the Gemma prompt hash and the model file hashes. The record's prompt
  hashes are those of the queue's V6 job, which these two models do not see.
- **Cuts:** a reply is appended as soon as its page is complete. Paddle readings of pages still waiting for Gemma are kept in
  `<queue>/feeder/parts` and travel with the next bundle, so they are not read twice. A truncated or unreadable part file
  (`slide_feeder.py` `_read_part`) is moved aside to `.bad` by `adopt()`/`assemble()` and never packed; the worker
  (`slide_feeder_worker.py` `valid_part`) treats an unreadable saved part as absent and reads the page again.
- **Failures:** `slide_feeder.py` reports pages that failed twice in `feeder/failures.jsonl`. The feeder and
  `deck_two_lane.py` share the failure limit and job ID (image hash, page, prompt hash). A matching reply present
  at collection takes priority and faces the usual checks. Otherwise the collector records the loss as a
  `quarantined` batch with the job token and `image_reader_failed` reason. There is no reply to archive, so include
  these losses when counting from the manifest. The feeder run ends on an
  empty queue, a used-up allowance, three leases in a row without a page, less than 2 GB free for the replies, or a guard,
  and prints pages, minutes and units. An uploaded file holds up the watch for 300 s at most (two files a bundle); pages of one document go together.
- **Release gate (Owner, 25 Dec 2026):** no bulk reading before Gemma + Paddle answer investor questions as well as the
  SubQ readings did, from a separate store, judged blind (`D:/RealityEngine/controller/command/briefs/deck_release_gate.md`).
  Until then `slide_feeder.py` `held()` refuses a queue of more than `pilot_pages` (3,000) waiting pages; it opens when
  `release_gate` names a report whose first line is `PASSED`. Do not refill a pilot queue to get round it.
- **Settings:** `reality_engine/scripts/slide_feeder.json` (slots, layout device, image tokens, pinned model files, Gemma's
  drafter) comes from the T4 speed trial of 25 Dec (`D:/RealityEngine/experiments/deck_vlm_speed_20261225`, 17 slides):
  Paddle 429 slides an hour with its layout model on the CPU; Gemma 100 at 1 slot, 197 at 8 slots, 448 at 8 slots with
  the drafter (`models.gemma.draft`), all at 99.3 to 99.4% on the frozen score. 560 image tokens lost accuracy: kept at
  1,120. The layout model on the GPU failed (`paddlepaddle-gpu` breaks Colab's torch), and so did the trial of both models
  loaded together; at 13.2 and 2.8 GB they would fill the card, so they are swapped. Fast against 1-slot replies on the 17
  slides: no printed value differs; labels differ on 10, better on 5, worse on p016 (8 slots, two callouts put into a
  table). Every reading stores the hashes of all model files, the drafter's included.
- **Against the independent judge** (25 Dec, repair 4, 12 slides, 549 figures, saved replies, offline): right with full
  label 451, label missing 36, wrong label or unit 15, no row 47 (39 of them stand only in a text sentence); 5 of the 549
  also appear on a second row. Repair 3 (`a451e156f`): 451, 36, 16, 46 (38), 8 doubled. With the whitelist and `%`/`bps`/`x`
  without currency, 23 figures carry `agreed=yes` (all `%`), 0 wrong (`check_all.py`: 0 / 62 adversarial breaks, was 17 / 62).
  All 22 wrong rows carry `agreed=one reader only` (0 `no`, 0 `yes`). Gemma is asked on 15 of the 20 test slides (same).
  Writes: about 17 KB a page of reply, 3 KB of downloads. After T-265 repair 2 (25 Dec, strict badge measure/period proof +
  no Paddle backfill + strict title agreement): **455 right** (+4 vs `main` 451; `p002` `+17% YoY` matches both `OPD Patients`
  191->223=+16.8% and `Total Patients` 214k->250k=+16.8%, so kept as `change` / `"measure not proven"`), 37 label missing,
  15 wrong, 42 no row (**all 42 in a text sentence**, 0 missed), 5 doubled; `agreed=yes` stays **23** (all `%`), **0 wrong**,
  and all 22 wrong rows stay `agreed=one reader only`.
- **Rebuilding saved archives without Colab (25 Dec 2026, T-265 repair 3):**
  `python -I -B reality_engine/scripts/slide_feeder.py rebuild --src <capture_or_archive> --out <new_folder> [--pdf-dir DIR] [--manifest pdf_manifest.json]`
  re-runs `slide_rows.expand`/`combine` and `subq_deck_archive.validate` on every saved `raw_reply` containing Paddle blocks
  into `<out>.part` and renames to `<out>` on success (source untouched; refuses output inside source, refuses any `.part` folder
  as source **or** destination — including nested paths inside `.part` — and refuses to start if `<out>.part` already exists;
  copies `documents/*.gz`). **Retry after an interruption (one step):** remove `<out>.part` (`Remove-Item -Recurse -Force <out>.part`),
  then re-run the same `rebuild` command. Preserves `record_id`, `doc`, `pages`, `images`, `render`, `prompt`, `model`, `lane`,
  `attempt`, timestamps and `final`. On the first 58 pilot slides (3 Gland Pharma decks, `deck_gate_20261225`): shared numbers
  `1,239 -> 1,296`, only SubQ `76 -> 19` (18 page numbers + 1 SubQ misread `18` vs printed `16`), only ours `52 -> 52`,
  quarantined `12 -> 1` (only `4e7b75d8` p8 remains, due to apostrophes `4 ’342` / `3 ' 971` / `3 '911` in the PDF text layer).

Tests: `reality_engine/tests/test_slide_feeder.py` (500 pages, 40 documents, cuts at each step, bundles, failed
uploads, the deadline, archive rebuild; no Colab).
