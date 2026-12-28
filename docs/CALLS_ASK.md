# Asking the call store (model tools, T-263)

`reality_engine/scripts/call_ask.py` gives a model five tools over a `call_turns` store
(`docs/CALLS_READER.md`, Store/Lookup). The model interprets; the tools return exact stored
words with speaker, page and date, and never guess, compute a figure, or label a promise/fact.

```
python -B -m reality_engine.scripts.call_ask TOOL '{"json": ...}'
echo '{"words":["margin"]}' | python -B -m reality_engine.scripts.call_ask search_calls -
```

Set `CALL_STORE` to the store file (default `out/calls.db`); `db` in the JSON overrides it.
Set `CALL_IDENTITY_DB` to the SQLite sidecar built below. The JSON key
`identity_db` (or `identity`) overrides it. An empty string disables it.
Company queries refuse a missing or invalid sidecar. Word search and direct
turn reads still work. Question tools open SQLite read-only and need no DuckDB.
The second argument is JSON, `-` for stdin (UTF-8 bytes, PowerShell-safe) or `@file`.
Replies are bounded to about 6,000 tokens (`deck_ask` `MAX_CHARS`); every cut says
`shown`/`total`/`remaining` and how to get the rest. Invalid words/dates exit 2
(`refused: true`); a missing/unreadable store exits 1 (`database error: ...`); missing
rows inside a valid store are `not found: ...`.

Before enabling dated answers on the HP v2 store, finish the rebuild and
run this once from an HP checkout containing the reviewed scripts. The
review itself made no store writes. Use the returned row and filing counts
to verify the import before enabling dated use.

```powershell
C:\RE\subq-night-20261221\.venv\Scripts\python.exe -B -c "from reality_engine.scripts.call_ask import add_filing; print(add_filing('C:/RE/calls_full/filing.csv', 'C:/RE/calls_full/calls_v2.sqlite'))"
```

A dated reply on a store with no matching filing times includes
`filing_warning`, even when no calls match. The 30-day estimate can expose
a call before filing. The HP review found 72 filings later than that
estimate. A partially populated store still needs individual checks for
`filed_at_unknown`. Topic continuations in `more_how` carry the cutoff.

`add_filing(csv, db)` reads `doc_hash,symbol,isin,exchange,filed_at,source_url,announcement_id,how,sure,reason`
(also seen spellings) into `filings(doc_hash PRIMARY KEY, ...)`. Dev18: 215 rows, 209 with
`filed_at`, 7 with `sure=0`.

## Sealed exam (25 Dec 2026, answered once)

168 sealed questions on the live store, answered by DeepSeek V4.1 Flash with the five tools only (1,451 calls, 43 minutes).
15 controls for key readers are left out. Of 153: 150 right (14 of 14 traps refused), 2 wrong and sure, 1 question ambiguous.
The script settled 135; 18 disputed ones and 14 it had passed were judged blind by another model family (GPT). The questions name company and
call, so they are easier than an investor's loose wording. Both wrong answers were the reader's: full-year EBITDA given for the
quarter (Welspun Enterprises), total order book for the international backlog (Tejas). So a reader compares period and scope
words of the quoted turn with the question before it says "sure". Files: `D:/RealityEngine/experiments/calls_exam_20261225_answers`.
The set is now open and cannot serve as an exam again.

## The new store (24 Dec 2026)

Reader v6 store: 20,710 calls, 2,291,213 turns, 20,560 readable (live on the HP since 25 Dec 2026, 00:22;
220 more calls added 10:12 by `apply_add235.py`, undo `add235_fix/undo_add235_live.json` there with `--catalogue companies.sqlite`, not yet tried:
`C:/RE/calls_full/calls.sqlite` with `companies.sqlite`; undo in `live_switch.json` there). The tools apply both the `as_of` date rules and the company confirmation rules below.
Known weak points: a second speaker's label can sit inside a turn, so words get the wrong name
(272 split and 554 marked not sure on 25 Dec: `docs/CALLS_READER.md`, "Unsplit labels"); page headers still sit inside 375 flagged turns (941 turns repaired 25 Dec:
`docs/CALLS_READER.md`, "Page headers and footers"), and 116 calls have no sure speaker (counted 25 Dec). The
reader's other weak points are in `docs/CALLS_READER.md`, "Code of the live store".

## Settled call dates (23 Dec 2026, round 2)

The reader collects every printed date and `settle_call_dates(db)` chooses the call day after
`add_filing` (see `docs/CALLS_READER.md`, "Two-witness call dates"). The four states are
`checked by filing`, `printed only`, `not sure` and `unknown`. Refresh steps: run `add_filing`,
then settle with `call_ask.settle_call_dates(db, today=...)` or the CLI
`python -B -m reality_engine.scripts.call_turns settle --db DB [--today YYYY-MM-DD]`
(`call_turns settle` is the same settlement; it never touches turns). In the tools:

- `call_date` is the date kept by settlement: the settled date for `checked by filing`, or the
  printed date for `printed only` (printed, not checked); for `not sure` and `unknown` it is
  null and `call_date_printed` still shows the printed text when one was kept. Every call/hit carries
  `call_date_state`, `call_date_reason`, `call_date_page`, `call_date_words`, `reader_date`,
  `order_date` and `date_order_basis` when settled fields are present; `call_date_printed` rides
  beside `call_date` when it differs (the reader date is kept for comparison).
- Every ordering (`list_calls`, `search_calls`, `follow_topic`), `from`/`to` filter, latest/previous
  choice and follow-up uses the settled date (state `checked by filing`). Without one (`printed only`,
  `not sure`, `unknown`) the filing time decides the place in the order (clamped so no call is placed
  after its own filing or after today) and the reply adds `order_note` and per-call `date_note`
  saying so. A `printed only` call with no filing time stands at its printed date (basis "printed call
  date, not checked by filing", 25 Dec 2026; 1,391 calls stood in hash order before); a call with no
  usable date is placed last. Build the company list with `--master`: without it codes such as BAROEXT
  are not found. `call_turns.lookup` filters and sorts by `call_date_iso` (the settled or
  printed-only date; calls with null `call_date_iso` stay visible only without a date filter).
- `as_of` still compares with `known_at`; settlement never changes `as_of`. A `printed only` call's
  `known_at` is its printed call date + 30 days even when an unsure filing row exists, and the
  reply says so with `known_at_basis: "printed call date + 30 days"` and `known_at_note`.
- `as_of` never silently drops calls that have neither a filing time nor a call date:
  `list_calls`, `search_calls`, `follow_topic` and `find_company` return
  `without_any_date_left_out: n` and `known_at_note` ("n calls without any date left out ...") in
  the reply when n > 0. A direct `read_turns` on such a call with `as_of` refuses with the same
  reason, `known_at: null`, `without_any_date_left_out: 1` and `known_at_note`; a call known only
  later than the cutoff states its `known_at` (and the printed-only note when applicable).

## Known on a day (`as_of`)

`as_of` is compared with `known_at`, never the crawl/built date:

- filing row with `filed_at`: `known_at` is that date; `sure=0` adds
  `filed_at_note` ("matched unsure") and `filed_at_sure: false`.
- state `printed only`: `known_at` is the printed call date + 30 days even if an unsure filing
  row exists, with `known_at_basis` and `known_at_note` saying so (`filed_at_unknown` stays true
  when no filing time is present).
- no `filed_at` and a call date: `known_at` is the call date + 30 days and the call carries
  `filed_at_unknown: true`.
- no filing time and no call date either: `known_at` is null; an `as_of` question cannot serve it.
  The tools count these calls as `without_any_date_left_out` with a `known_at_note` instead of
  dropping them silently (see above).

## Company assignment (23 Dec 2026)

Build a fresh SQLite file on a machine with DuckDB. The input call store and
identity catalogue are opened read-only. Use an unused output path. The builder
writes a temporary file, then renames it after committing both tables.

```powershell
python -B -m reality_engine.scripts.call_company calls.sqlite D:/RealityEngine/research/identity/identity.duckdb companies.sqlite --filings filing.csv --master reality_engine/data/equity_intelligence.db
$env:CALL_IDENTITY_DB = (Resolve-Path companies.sqlite).Path
```

Omit `--filings` to use the store's filings table if present. The CSV supplies
identity evidence for the builder only. The reader still needs filing times in
the call store for filing-based `as_of`. Rebuild after changing documents,
filings or the catalogue. A different store can reuse assignments for identical
document hashes only. Keep the sidecar separate from the reading jobs.

- `reality_engine/scripts/call_company.py` writes `call_company` keyed by
  document hash with company ID, today's name, method or refusal reason, and
  sure flag. A sure filing ISIN must have one owner. Otherwise, for absent
  or unsure filings, require one dated symbol/code owner at filing date or,
  when missing, call date. Bounds are inclusive. An undated master entry
  alone proves no historical ownership. Conflicting evidence, an unknown
  sure ISIN, and a missing current name stay unresolved.
- `alias` retains all owners. ISIN selects its owner.
- Names people use (24 Dec). `call_company --master
  reality_engine/data/equity_intelligence.db` adds, resolved by ISIN, the
  current NSE symbol and company name from `master_companies` and the dated
  tickers of `symbol_isin_history` (a ticker seen in its last ten days stays
  open). Names printed on the transcripts are added too, used only as a whole
  name and only where all their sure calls have one owner. These aliases never
  assign a call. A sidecar built without `--master` lacks them: rebuild it.
- **Used without asking (only these two):**
  (a) the current ticker (any case), or the ticker's owner on the `as_of` day.
  It opens at once, even when other companies' names, initials or former names
  match the same letters. The chosen company then carries `namesakes` (up to 8
  by calls held, with `namesakes_total` and `namesakes_note`): companies whose
  name matches, and earlier holders of the ticker. INDIGO, APOLLO and OIL show
  it every time. Two companies holding one ticker today still ask.
  (b) the full current name, or the name valid on the `as_of` day, when no
  other company matches exactly. A single bare word names a company only with
  Ltd/Limited; without it, it is a ticker.
- When the reply asks, today's ticker holder is listed first, then an ended
  ticker's holder that has calls, then by calls held. An ended ticker always
  asks (25 Dec: 18 symbols of the store, such as HDFC, MINDTREE, ICICIPRULI,
  HEG and OCCL, have no current holder in the catalogue).
- **Always confirmed, listed first with `"exact": true` and `calls_total`:**
  former names, printed names, the nickname file, ended tickers, and initials
  of the full name. Initials count only when one listed company has them
  (shared ones are offered when nothing else matches).
- A ticker the exchange changed (ICICIPRULI to ICICILIFE, HEG to HEGAM) still
  asks, lists its company first and says "this ticker is now X" (`ticker_note`,
  and `ticker_now` on the choice). Not on an `as_of` day. These are real
  renames recorded in the catalogue, not a catalogue gap.
- Namesakes that match only by initials are not listed (ACC, BHEL, BCSSL are
  among about 50 such tickers, from the 25 Dec review).
- On an `as_of` day, a company whose ticker or name is dated outside that day
  is no rival to the one dated on it. A name history with no dates cannot
  prove this, so it asks.
- A bare word or part name also asks when a company whose name begins with the
  same words has calls held.
- Choices rank exact first, then by calls held. A choice's `isin` is the
  current one.
- A dated ticker must cover `as_of` or today. For this catalogue, 2026-12-04
  is the NSE price snapshot end; treat that endpoint as open. Recheck
  `_TICKER_SNAPSHOT` when replacing the catalogue. Matching preserves word
  boundaries, treats & as and, and compares contiguous whole words.
- **Measured 24 Dec** (500 Nifty 500 companies, HP-store sidecar; used / asks /
  wrong): symbol 466 / 29 / 0, full name 481 / 14 / 0, first word 120 / 371 / 4
  (the word is another company's ticker or whole name: Kalpataru, NMDC, NTPC,
  Oil). One-letter typos (120,424): 0 silent picks except where the typo is
  another company's current ticker (271).
- `reality_engine/scripts/company_aliases.json` holds 37 sourced spellings.
  Three merger entries add a successor choice only. INOX Leisure, Capital
  First and Vijaya Bank require an ISIN to distinguish the old issuer from
  its successor, including a literal Vijaya Bank query. No histories merge.
- If strict lookup has no selection and no name covers the query, offer
  suggestions only. Join initials, ignore general words such as company
  and require each remaining word in one name. Prefixes work in either
  direction from three characters. Shorter initials match exactly.
  A close spelling can beat a short stem. Words of four or more characters
  allow one insertion, deletion, substitution or adjacent transposition.
  Suggestions show “closest match, confirm” and rank companies with more
  known calls first. A suggestion never authorizes a company filter.
- `confirmation_required` means choose an ISIN before filtering. Even one
  partial match returns “closest match, confirm”. The first eight choices
  prioritize whole names and codes, then higher known call counts. A
  catalogue-only choice has zero calls and no printed hint. Choices include
  ISINs and up to ten former names with available dates. Future validity
  starts are omitted and future ends hidden at the cutoff. Use the
  continuation offset for additional choices. Filters select by one ID.
- The printed line enters lookup only as a whole-name alias. Each call or hit labels it as
  `company_printed_hint`. `company_name_as_of: "today"` distinguishes today's
  catalogue name from the name on a historical call. Unresolved documents
  remain searchable by words, with empty company and a reason. Speaker hints
  stay separate from speaker attribution. New headers expose `call_date_reason`.
- Changed expectations in `reality_engine/tests/test_call_ask.py` since the
  original reader and first catalogue attempt include no printed-only matches
  or printed-name suggestions, no ambiguity caused by a printed collision, and no
  symbol-only lookup without a sidecar. Fixtures now build the sidecar, give
  the undated cover filing evidence and rebuild after changing assignments.
  A dated query omits hidden counts, future hints and future call evidence.
  Alias choices alone do not establish that a call exists. Today's aliases
  are lookup keys, not historical proof. The reader no longer echoes the
  alias list. Oversized metadata or question echoes that cannot fit even one
  result return a bounded refusal. The compact JSON limit is 23,500 characters.

### Full-store check

Read-only export of 18,107 document hashes, symbols and call dates from the
HP old store joined to 18,107 distinct filing hashes in its CSV. Built on PC
against the 23 Dec catalogue. Of 17,976 sure assignments, 17,105 used filing
ISIN and 871 used dated symbol. All 131 unresolved cases fall into four
reasons, with no further reasons for a top ten.

| Reason | Calls |
|---|---:|
| No dated symbol match | 124 |
| Conflicting dated owners | 3 |
| No filing or call date | 2 |
| Unknown filing ISIN | 2 |

Sampled 30 sure rows with Python `random.Random(263).sample` after sorting
by document hash. Checked the PDF title on page 2 or covering letter on
page 1. All 30 agreed (29 ISIN, one dated symbol), including SeQuent Scientific
under today's Viyash Scientific via the same catalogue ID. This small check
does not establish the error rate of the full set. List and word searches
were tested on the old store. Word search opened all four sample40h parts.
The running v2 rebuild was excluded.

### Fixed name regression (23 Dec 2026)

Run `python -B -m reality_engine.scripts.audit_call_names companies.sqlite`.
The 200 typed names and intended issuers in
`reality_engine/tests/golden/call_names.json` come from review two,
`calls_company_fix_2.md`, seed 20280609. The reviewer supplied names, and
we mapped them to catalogue ISINs. Group prompts require choices and use
a representative ISIN for first-page coverage. The script checks that
every alias and fixed-case ISIN has one owner. It exercises the same
lookup and ranking used by all four company tools.

The second fixed list is the reviewer's unchanged
`reality_engine/tests/golden/names_20280611.csv` (seed 20280611). Its N, T
and B labels separate ordinary names, typing mistakes and brands. For the
earlier JSON list the explicit brand and typo annotations define those
subsets. Only RIL was added to the alias file after review three.

On the HP v2 sidecar, coverage counts the target ISIN in a direct answer
or the first eight choices. The audit used the same ranking function as
the tools. The ordinary-name bar is 97%. Wrong single answers must be zero.

| List and category | Covered | Singles | Choices | Empty | Wrong singles |
|---|---:|---:|---:|---:|---:|
| Review 2 ordinary | 189/190 | 83 | 107 | 0 | 0 |
| Review 2 typing | 1/1 | 0 | 1 | 0 | 0 |
| Review 2 brand | 9/9 | 9 | 0 | 0 | 0 |
| Review 3 ordinary | 164/164 | 88 | 76 | 0 | 0 |
| Review 3 typing | 15/15 | 1 | 14 | 0 | 0 |
| Review 3 brand | 12/21 | 10 | 4 | 7 | 0 |
| Draw, first two words | 300/300 | 154 | 146 | 0 | 0 |
| Draw, shortened words | 300/300 | 23 | 277 | 0 | 0 |

The draw uses seed 20280612 on sorted catalogue IDs with ISINs and at
least two current name words after suffix removal. It excludes issuers
from either fixed list and all curated aliases. The same 300 companies
supply both probes. The second keeps the first five characters of each
word. This checks mechanical shortening, not new investor or brand intent.

The first list missed Tata Steel among 27 Tata choices. The second missed
nine brand queries. Both lists informed development and overlap. All
1,591 unique full names of held companies selected their owner. Dalmia
Bharat and Gallantt Ispat share their names with other catalogue entries
and explicitly require an ISIN.

Command's fresh check of 705b1f3b5 (170 other names, written before the run, not from any list): 0 wrong single companies, 166 of 170 offered or answered. Missed: Astral Pipes, JSPL, Narayana Health, Nalco. Pure brand names stay weak (12 of 21 in the third review). The names overlap with well-known companies only; small companies are covered by the seeded draw.

## Tools

1. **`find_company`** `{"text","as_of"?,"offset"?,"limit"?}` returns matching
   companies, their IDs, available ISINs, a representative call
   symbol and printed hint, known call count and matching alias dates.
   Use `offset` to page choices for ambiguous filters.
2. **`list_calls`** `{"company","from"?,"to"?,"as_of"?,"offset"?,"limit"?}` - one row per
   call: `doc_hash`, `call_date`/`call_date_printed`, `quarter` as printed, `filed_at`,
   `filed_at_known`/`filed_at_unknown`/`filed_at_sure`, `known_at`, `pages`, `turns`,
   `state` (the store `status`; unsplittable calls are listed with `status_reason`,
   never hidden), `management_participants` (name/designation/firm from the printed
   participants list, management only). `from`/`to` filter the call date; `as_of`
   filters `known_at` first. With `as_of`, calls that have no filing time and no call
   date are counted in `without_any_date_left_out` with `known_at_note`; `printed only`
   rows add `known_at_basis`/`known_at_note` (printed call date + 30 days).
3. **`search_calls`** `{"words","any_of"?,"company"?,"role"?,"kind"?,"from"?,"to"?,"as_of"?,"limit"?,"offset"?}`
   — best turns for the caller's words. Words alone work (no company needed). `words`
   are all required; beside them, `any_of` is a list of alternative wordings of which
   any one may stand instead (`{"words":[],"any_of":["capex","capital expenditure"]}` or
   `{"words":["margin"],"any_of":["capex","capital expenditure"]}`; a list of lists is
   several such groups). There are no built-in synonyms: variants such as
   `defence`/`defense` are the caller's to give. Numbers match with and without
   thousands commas, western and Indian grouping (`1000`, `1,000`, `100000`,
   `100,000`, `1,00,000` are one term). Words that are empty or only operators are
   refused. Hits carry `snippet` (exact stored substring around the place where most
   of the words stand together), `speaker`, `role`, `kind`, `page`, `turn_no`,
   `question_no`/`answers_question`, `call_date`, `quarter`, `known_at`. Selection is
   one fixed ranked pool — most distinct terms first, then earliest call — counted
   before slicing: walking `offset` pages serves every selected turn exactly once, the
   printed next offset is the offset really passed, and an offset past the end says
   "past the end, N in all". `total` is the selected pool (at most 5,000, `rank_note`
   says when more matched); `matches_total` counts every match. Role `unknown`
   stays unknown; an analyst turn carries `said_by: "analyst"`.
4. **`read_turns`** `{"call","turns"|"question_no"|"words","text_from"?,"text_max_chars"?,"turn_from"?,"as_of"?}`
   — full stored text in order. `call` is a `doc_hash` prefix of 8–64 hex characters
   (from `list_calls`/`search_calls`) or a `doc_id`. `question_no` serves the question
   WITH all its answers (`answers_question` links); `words` there only marks matches,
   it never drops an answer. Long reads serve whole turns until the size limit, then
   the rest by `turn_from` continuation (the printed continuation carries the same
   `turns`/`question_no`/`words` and is accepted as printed; following it to the end
   joins to the store text). A single turn longer than the limit pages by
   `text_from`/`text_next_from`. A served turn's text is never emptied by the size
   limit, and a cut is announced, never silent.
5. **`follow_topic`** `{"company","words","any_of"?,"as_of"?,"per_call"?,"limit_calls"?,"offset"?}`
   — the best few places for the words in each call of one company, calls in time
   order (`calls_total`, `matched_turns`), so a promise and later words stand side by
   side. Calls are selected and counted first (exact `matches` per call), then paged
   by `offset` (past the end says so); each call reports `shown` and `left_out` with
   `more_how` naming the `search_calls` call that reaches every place in that call.
   No verdict and no kind judgement beyond the stored fields.

Speaker trust on every turn: `speaker_sure=0` is served as `speaker: "unsure"` with
`speaker_reason` and the guess only as labelled `speaker_guess`; role unknown stays
`unknown`. Text is returned exactly as stored (`text`), never a computed figure.

## Speed before catalogue-wide name lookup (23 Dec 2026)

Warm medians in seconds on the HP old store. One warmup followed by three
measurements, GREENPANEL for company, margin for words, unfiltered word
search and default topic settings. The baseline is 02840c15c. The first
catalogue trial used preloaded maps because HP lacks DuckDB. The repair
opened its SQLite sidecar on every call.

| Tool | Baseline | First catalogue trial | Repair |
|---|---:|---:|---:|
| find_company | 0.0802 | 0.1753 | 0.1263 |
| list_calls | 0.1837 | 0.2158 | 0.1268 |
| search_calls | 1.6877 | 1.9463 | 1.5989 |
| follow_topic | 18.5325 | 17.4792 | 0.7122 |

Topic lookup previously repeated the full-text match for every selected
document after counting. It now streams matching turn IDs once in call
order, counts all matches, and fetches text for the same bounded candidate
set on the requested page by primary key. GREENPANEL had 550 matches in
28 calls. No store index change was needed.

## Own try (23 Dec 2026, not the examination)

40 questions written from the 18 companies' PDFs (extracted page text), covering all ten
`CALLS_PLAN` part-3 types; 10 over several calls; 5 with no answer in the PDFs (verified
absent by grep). Answered only with these tools, then compared with the PDF passages:
**32 right, 0 wrong, 3 not found** of the 35 with an answer; all 5 no-answer questions
correctly returned not found. Evidence: `D:/RealityEngine/experiments/calls_ask_20261223/`
(`owntry.py`, `owntry_out.txt`, `owntry_grade2.py`).

Faults found, worst first:

- **Snippet misses the figure in long opening turns (9 of 35).** The snippet centres on
  the first matched word; the asked number often sits later in the same turn
  (INDHOTEL ₹1,200 cr capex; DATAPATTNS ₹880 cr order book; BIOCON GLP launch). The turn
  itself was right — `read_turns` on it answered. Read the turn before concluding.
- **Number format (1).** `1000` does not match printed `1,000`; other words found it.
- **Spelling (1).** `defence` did not match printed `defense`; the US spelling found it.
- **Answer in the next turn (1).** Search returned only the analyst's copper-plant
  question; management's answer is the following turn, which does not carry all three
  search words. Read the turns after a question hit.

Round 2 (23 Dec 2026, after independent review): paging now selects and ranks one fixed
pool in SQL before counting and slicing (walking `margin` pages on the dev store gives
1,850 turns once each; an offset past the end says so); `read_turns` serves whole turns
and its printed continuation joins to the store text turn for turn; `follow_topic`
reports per-call `matches`/`left_out`/`more_how`; `any_of` alternative wordings and
number comma-groupings match in `search_calls` and `follow_topic` (no built-in
synonyms); snippets centre on the densest place. Harmlessness held: quotes, `-`, `*`
and the rupee sign in words return a refusal or a result, never a crash (tests).

When a `search_calls` page is cut for size, `shown`, `remaining`, `how` and `truncated.next_offset`
all speak of what is really in the reply, so following `next_offset` gives every matching turn once
(walked on the development store, 23 Dec: 352, 664, 357, 357 and 90 turns, none skipped or repeated).

## How to answer

Use `find_company` first for a name. Check `confirmation_required` before using the returned ISIN. For a topic,
`search_calls` with a few words plus `any_of` alternative wordings/spelling variants, then `read_turns` on the
hit — and on the turns after a question — before quoting any figure. Use `list_calls`
to see what calls exist, their printed quarter and filed time, and which calls could not
be split. Use `follow_topic` for "what changed over time" and put the dated places side
by side without a verdict. Pass `as_of` for any past-day question and trust `known_at`,
not the call date alone. Say a figure is management's only when the turn's role says so;
an analyst's figure carries `said_by: "analyst"`. Where `speaker` is `"unsure"`, name the
reason and do not attribute the words as certain. Say **"not in the calls"** only after
searching with synonym/spelling variants and checking `list_calls` for the company and
period; report how many matches were cut and how to page them when a truncation note shows.

## A printed title that names another listed company (25 Dec 2026)

A call is filed under the company of its filing ISIN. Some transcripts are of
another company (an Ambuja call filed by ACC) or of two (Gateway and Snowman).
Every reply that shows such a call carries `title_also_names` and `title_note`
(`list_calls`, `search_calls`, `read_turns`, `follow_topic`). The call is never
moved. It is worked out when asked, from the stored title rows, so no store or
sidecar rebuild is needed.

- Read: title blocks on the first pages: a row with an event word (call,
  webinar, webcast, meet, meeting, conference, discussion, transcript) joined
  with the heading rows it wraps over, any length. A title ends at its date or
  closing quote, so logos under it are not read.
- Not read: letter prose, web links, attendee and moderator rows (a person's
  employer after a dash, colon, comma or bracket, or on the next line), the
  reader's `company_printed` line, "hosted by ...", "meeting with ...",
  "facilitated by ..." and "subsidiary of ...". A firm named in a moderator row
  is the host. Company names that start with "Dr." (possessive form such as
  "Dr. Reddy's", a listed name in `names`, or a short corporate-suffix line)
  are kept as titles and do not suppress the following row as an employer;
  "Dr." person/attendee rows remain excluded. In `_PERSON_FIRM`, a dash needs
  whitespace on at least one side (so `FY-25` or `Tower-1` is not split), and
  unambiguous event words or a period may sit on either side of the separator
  (so `"IHCL Earnings Call - Q3 FY 2022/23"` is kept while
  `"Meet Shah - Zed Securities"` stays excluded).
- A name counts only if it belongs to a company with a ticker, is not part of
  the owner's own name, and (for a one-word name, or one of only two-letter
  words) has Ltd/Limited behind it.
- Counted 25 Dec on 20,121 calls with a sure owner (of 20,490): 141 flagged.
  All 23 flags new over the first rule were read against the title rows and the
  title does print the name (one, a JK Lakshmi call headed "JK Cement Limited",
  looks like a misprint). Five broker-host flags of the first rule are gone.
  The other 118 are unchanged from the first rule. 40 random unflagged calls of
  companies with a namesake or group company: no second company in the title.
- Still missed: a second company the title does not name, such as "HT Media
  Group" calls filed under HT Media that also speak for Hindustan Media
  Ventures; a name only in a management or speech line; a title only in a
  picture, garbled, or spelled unlike the catalogue; a company without a ticker.

Page headers and footers inside a speech are counted and not repaired: 4,086
turns in 389 calls (HP diagnosis, 25 Dec).
