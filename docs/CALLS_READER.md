# Reading conference calls: exact speaker turns by script (T-258 / T-263)

Measured 23 Dec 2026 on branch `calls-reader`. Code: `reality_engine/scripts/call_turns.py`; tests
`reality_engine/tests/test_call_turns.py`. Evidence: `D:/RealityEngine/experiments/calls_turns_20261223/`
(`round7/`, `round6/`, `round5/`, `round4/`, `pilot500/`). No model is called by this pipeline; no live store was touched.

## Printed notes and timed/generic speaker labels (25 Dec 2026)

Branch `calls-gaps150`, code `reality_engine/scripts/call_turns.py`, `reality_engine/scripts/call_ask.py` and
`reality_engine/scripts/replace_calls.py`; tests `reality_engine/tests/test_call_turns.py`, `test_replace_calls.py`.

Rule since repair 5: **flag, never cut and never refuse for a closing note.** Deciding where a closing note starts
either cut speech or refused good calls in four checks, so the reader no longer decides it.

- **Every word stays in a turn**, in page order, with its span. There is no `transcriber_note` leftover any more.
  Note rows after the last speaker label belong to the last turn. `Contact Information`, `Declaimer` and
  `End of Transcript` headings are never read as speaker names.
- **`turns.maybe_note_from`** (character offset or NULL; last turn only): the first closing-note phrase with no `?`
  and no `Name:` label after it (contact fields such as `Email:` do not count). A hint; text and speaker are unchanged.
- **`turns.closing_note`** (reason or NULL): a note phrase (end of transcript, edited for readability, disclaimer,
  contact block, meeting duration) in one of the last three turns.
- **`turns.check_text`** (reason or NULL), the doubtful kind: note or stamp text in an earlier turn, list of names,
  clock time or time label, speaker label form, sentence-long or ordinal speaker, front-matter turn, glued words,
  and **large text outside turns (N% of characters)**, set on every turn of the call when the title bucket is over 30%.
  No flag refuses a call. `call_ask.py` passes all three fields to the answer when set. `build` needs a fresh store.
- **`replace_calls.py`** refuses a target that lacks a column of the new build and names it; `--add-columns` adds the
  missing nullable columns in the same transaction (NOT NULL or key columns are refused). Undo keeps them, empty.
- **Still refused**: only the older "this is not a split transcript" checks: no speaker label, fewer than 3 turns,
  one speaker, turns under 20% of text, too short, interview / complaints / remarks / presentation, no supported
  dialogue, broken or missing text layer.
- **Timed and generic-voice labels**: `Name [HH:MM:SS]:` (including `[00:25: 18]`), `[HH:MM] Name:`,
  `Name (HH:MM:SS - HH:MM:SS) speech`, `Name HH:MM:SS - HH:MM:SS (Topic)`, `Name HH:MM:SS` / `bt MM:SS`.
  Speaker is the name without its time. **`printed_label` stays as printed, timestamps included**, and a time tag
  never moves into the turn text. A label whose words hold no speaker name gets the placeholder `Unknown Speaker`
  and its words stay in the text. Generic voices stay role `unknown` / unsure.
- **Proof** (`D:/RealityEngine/experiments/calls_fix5/`): 200 live calls (seed 606, PDFs copied from the HP),
  1,619,287 words in turn rows and labels, 0 lost, 0 doubled, 0 refused. All 377 calls parsed: the only mismatches
  are the `Unknown Speaker` placeholder words (3 calls). Of 145 calls refused in the live store, 42 now come in.
  On the 20,565 live `ok` calls' stored turns: 3,526 carry `closing_note`, 174 `check_text` (36 both).
- **Outside text is speech**: 6362 (47%), 16521 (34%), 18140 (63%) and 18727 (38%, OCR text) stay `ok` with the
  flag. In each, the pages before the first recognised speaker label hold dialogue. It is searchable as `title`
  leftovers, without a speaker.

## Recovered calls repair round 2 and atomic replace (25 Dec 2026)

Branch `calls-gaps150`, code `reality_engine/scripts/call_turns.py` and `reality_engine/scripts/replace_calls.py`;
tests `reality_engine/tests/test_call_turns.py` and `reality_engine/tests/test_replace_calls.py`.
Fixes the review findings from `gaps150` by structure only (no company names or doc IDs):

- **Empty stamp & `Speaker 0`**: `_boundaries` restores `"Unknown Speaker"` when the name before `[HH:MM:SS]` is empty;
  `parse_label` rejects `Speaker 0`.
- **Bidi marks with real word gaps**: `_bidi_fix_dict` runs inside `extract_lines` only on pages containing bidi marks
  (`U+202A–U+202E`, `U+2066–U+2069`), rebuilding span text and visible bboxes from PyMuPDF `rawdict` char gaps
  (`> 0.17 * size`) so words are never glued (normal pages take zero extra work).
- **Front matter never speech**: `FIELD_RE` excludes `DIN`/`GSTIN`/`Caution`/`File Name`/`Presentation Link`/
  `Meeting Video`/`Meeting Audio`/`Video Link`/`Audio Link`/`Recording Link`/`Webcast`/`Transcript Link`/
  `Replay Link`/`Duration`; `_looks_like_entry` strips leading bullets; `new_stamp` skips `•`/`·` agenda bullets;
  the pre-dialogue trimmer drops leading metadata, signature blocks (lookahead for `Date: YYYY.MM.DD`/`DIN`/`Digitally signed`),
  `Transcript:` agenda lines, and dash/pipe roster entries with no spoken sentence (never dropping a bare URL under a
  role word such as `Moderator:`, preserving Round 15's link guard). `beverages` is added to `HEADING_TOKENS`.
- **Early dialogue & inline labels**: `_boundaries` allows timestamped labels before `title_page` when followed by speech,
  preserves `nt=1` presentation turns before the first non-timed label, accepts parenthesized role openings
  (`(Moderator) ...`) followed by speech, and splits lowercase timed inline names (`[m:ss] name:`, `m:ss name -firm:`)
  when the document has at least three timed colon lines. `ORDINAL_STOP` (`first`..`tenth`, `last`, `next`, `final`)
  rejects ordinal words as single-word speakers.
- **Future scheduled guard**: `_STRONG_A`/`_STRONG_B` reject `is/are/will be/shall be/would be/to be scheduled|held|...`
  so future call invitations are never treated as held dates.
- **Universal quality gate (`quality_gate_reason`)**: refuses a split (`unsplittable`) rather than admitting a broken call
  on any of: speaker name `> 55` chars; ordinal speaker; front-matter/metadata turn in turns 1–4; `>= 10` non-URL alpha
  tokens `>= 25` chars (glued text); or `title` leftover `> 30%` of non-header/footer text and `> 2000` chars.
  Read-only check across the live HP store (20,560 `ok` calls): flags **64** live `ok` calls (`long_spk`: 38,
  `front_meta_turn`: 31, `ordinal_spk`: 18, `glued_10plus`: 9, `title_gt_30pct`: 4; live store untouched).
- **Atomic replace (`reality_engine/scripts/replace_calls.py`)**: dry run by default. `--apply --undo-db <undo.sqlite>`
  snapshots full old rows (plus overlapping `furniture_cuts` and `applied_plans`) into an fsynced undo SQLite file,
  deletes exact old FTS5 rows (`turns_fts`, `leftovers_fts`, contentless `statements_fts` via `substr(...)`) **before**
  deleting base rows, retires overlapping live-only rows, inserts new rows preserving existing `doc_id`s (`MAX(doc_id)`
  unchanged) and `filings`, rebuilds FTS5 entries, and checks `PRAGMA quick_check`, FTS5 `integrity-check`, and sample
  FTS probes inside one `BEGIN IMMEDIATE` transaction. `--undo <undo.sqlite>` restores exact original rowids, FTS5
  entries, and retired `furniture_cuts`/`applied_plans`.
- **Proof (25 Dec 2026)**: `311 passed, 22 skipped` across all `test_call_*.py` + `test_replace_calls.py`.
  Rebuilt target calls on HP (live store untouched): 46/47 previously won calls + 2 side-effects clean (all 8 bidi docs
  `glued=0`, `bad_spk=0`; all 9 RELIANCE, 6 ROLEXRINGS, 2 SEDEMAC, TNPL, VIRAT, HBEL, RMC, BHARATROHAN, PAKKA 9616/9617,
  VGL clean; all 15 previously right docs and 17 dates + `17084 not sure` kept); `9345` EDELWEISS stays closed by the
  quality gate (`title` 43%, 44,323 chars); 7 `RAIN` stay `unsplittable`. 600 normal calls (`ok`, `live`, `n_turns>=8`,
  seeds 77 and 4, 595 unique): `diffs_s4=0`, `diffs_s77=3`, `errs=0` — all 3 diffs fix bogus `main` turns (`18309`
  BELRISE roster, `14341` CNL signature block, `34` RELIANCE 2 URL turns -> 146 clean turns). `replace_calls.py` proved
  dry-run + apply + exact undo roundtrip on a 78-doc extract of the live HP store schema (`furniture_cuts=4`,
  `applied_plans=8`, `quick_check=ok`, `fts_integrity_check=ok`).

## Unsplit labels (25 Dec 2026)

`reality_engine/scripts/call_unsplit.py`, hooked into `reality_engine/scripts/call_turns.py`; tests `reality_engine/tests/test_call_unsplit.py`.
Cause: the label rules (`call_turns._boundaries`) accept a row only when its own shape passes
(a column pair needs a 45 pt gap or two hits, a bare name must be bold and rebuilt, a dash heading
must recur three times), so one odd row of a document stays inside the previous speech.

A split is marked sure only on positive proof, for every label shape:

- the whole name is proved by a sure turn or the attendee list (unsure turns are never evidence
  for a name, role, firm or pattern; a tied role is unknown);
- at least two labels of sure turns in this document have the same shape, indent and weight
  (bare names and dashes need three; bare names must be bold);
- the page layout shows the words before ended: full stop (never after a short capitalised
  abbreviation such as "Ltd.", "Rs.", "No.", "Assoc.", a dotted abbreviation such as "e.g."/"i.e.",
  or — when followed by no new paragraph — any short word up to 6 letters with a full stop) and
  then a new paragraph, a step back to the label margin, or a previous row short enough to have
  held the label's first word;
- what follows is speech (sentence end or closed-class verb/contraction clause, never a bare
  firm/title phrase), and the row is not an entry among other name rows (of any length);
- in "Name, firm:" or "Name (firm):" the firm matches whole tokens (never a 1-2 letter piece or a
  substring; moderator/operator never match announced analyst firms). Words in brackets that are
  neither a designation nor a firm shape are no label.

A wrapped name with no new sentence after it stays a mention whatever `alike` says, and the turn
keeps its sure flag (`bare`/`designation` with no new sentence after it, or non-colon with neither
a sentence end before nor a new sentence after). Anything else that fails proof keeps the text
whole and marks the speaker unsure ("a speaker label may stand unsplit in the speech"). A split
never makes an unsure turn sure. One-word replies ("Sorry", "Yeah", "CCS") read as list entries
and stay unsure.

Build: `parse_document` splits before kinds, numbering and statements. Stored calls:

    python -B -m reality_engine.scripts.call_unsplit plan  --db DB --plan FILE [--docs 1,2]
    python -B -m reality_engine.scripts.call_unsplit apply --db DB --plan FILE
    python -B -m reality_engine.scripts.call_unsplit undo  --db DB --plan FILE

`plan` only reads. `apply`/`undo` are one transaction and refuse if any turn of any planned call
differs from what the plan saw (text, speaker, sure flag, role, struck and the rest). The label
moves to `printed_label`; later turns are renumbered and their statements and pages follow. A
statement that runs across a split, or falls to a non-management speaker, keeps its row with an
empty position (never a shortened one). No new statements are extracted for a new management
piece, and `documents.turn_chars` is not recomputed.

Undo order: both repairs record their calls in `applied_plans`, and the header repair's undo
refuses while a later label repair stands on the same call. Undo the label repair first.

Measured on the live store (25 Dec, 20,490 calls, plan only, HP `C:/RE/calls_full/split_fix2/plan.json`,
apply/undo checked on an in-memory copy of all affected calls, `undo_identical=true`, 0 non-management
statements): 1,178 calls change, 272 turns added, 554 turns newly unsure (down from 1,640 in
`split_fix1`), 27 statements emptied, 0 failed. Against `split_fix1` (292 splits, 1,640 newly
unsure): 267 kept, 25 lost (14 short-word + full-stop without paragraph gap, 9 stricter `_speech()`,
1 bracketed `(A)`, 1 skipped `Parag Vyavahare;`), 5 new (5/5 right against page rows). Seed-11
audit of 40 newly unsure turns against page rows: 37/40 (92.5%) right doubts, 3/40 false doubts
(slide bullet, roster line, host intro); all 6 previously graded real unsure docs kept.
Known limits: the 1-6 letter full-stop rule without a paragraph gap turns 14 valid `split_fix1`
splits (including `doc=18806` x2 `when.`/`sir.`) unsure; a single capitalized 3+ letter word ending
in `.` at line start (e.g. `"Railways. So,"`) can still match `_NAME_ROW`.

## Page headers and footers inside speech (25 Dec 2026)

`reality_engine/scripts/call_furniture.py`, tests `reality_engine/tests/test_call_furniture.py`.
A row is furniture when the same words (page counters ignored, other figures not) stand at the same
height on more than half the pages (at least 3) and everything between it and the page edge is
furniture too. Never taken: questions, sentences without a figure, `Moderator:`-style lines, lines
over 200 characters, labels `call_turns.py` knows to be a speaker's. No list of names.

- **Build:** `call_turns.parse_document` files these rows as `page_header_footer` leftovers.
- **Stored calls:** `python -B -m reality_engine.scripts.call_furniture plan|apply|undo --db <store>
  --plan <file> [--docs 1,2]`. `plan` only reads (it re-extracts each PDF, so pass `--docs`). `apply`
  rewrites turn text, strike marks, statement positions and FTS in one transaction and records every
  removed string in `furniture_cuts`; `undo` restores them. A cut needs the rows printed before and
  after it; otherwise the turn is flagged and kept. `documents.turn_chars` is not recomputed.
  A statement that was only furniture keeps an empty position; `get_statements` does not return it.
- **Applied** to the live HP store 25 Dec 2026, 05:55: 941 turns in 84 calls (39,054 characters; 375 turns
  flagged and kept). Plan and undo file: `C:/RE/calls_full/furniture_plan_20261225.json`.
- **Speaker-label split applied** to the live HP store 25 Dec 2026, 08:58 (`call_unsplit.py`): 1,178 calls, 272 new
  turns, 554 turns now "not sure", 27 statements emptied. Plan `C:/RE/calls_full/split_fix2/plan.json`; undo with
  `split_fix2/call_unsplit.py undo --db ... --plan ...`, and always BEFORE undoing the page-header repair.
- **Dry run** on the live store (the 389 suspect calls + 30 others): 918 turns in 83 calls,
  38,389 characters, 0 turns in the 30 others; 404 flagged. 63 random cuts read against page rows:
  0 wrong. None of 613 quotes in the sealed exam files stands in a changed turn.
- **Build effect** (those 83 + 30 calls, this branch's reader with and without the rule): 82 calls
  change, false speakers such as `Data Classification: Public` go, sure turns 6,584 -> 7,200,
  turns 8,086 -> 7,945; no status change; the 30 others identical. One regression: doc 2546 gains one
  unsure turn labelled by an OCR logo.
- **Not fixed:** most other suspect turns hold a speaker label the reader did not split (who spoke,
  so never cut), or a header whose height or wording varies.

### Letter-spaced `P a g e`, cover/Safe Harbour front matter, and `apply_add235.py` (25 Dec 2026)

- `reality_engine/scripts/call_furniture.py` now treats letter-spaced `P a g e` and pipe/slash page
  counters (`P a g e 2 | 13`, `1 | P a g e`, `2 | P a g e`) as page marks and counters in `_PAGE_MARK`
  and `_COUNTER`. On a read-only check over the live HP store (20,490 calls), 16 calls gained
  furniture rows (22 docs have live turns cut by the new `plan_document`); all 16 footer-cut calls
  were inspected and are genuine footers. Still unmatched: 3 OCR/format variants (`1/56 | P a g e`,
  `1 of 22 | P a g e`, `P a g e 2 o f 2 0`).
- `reality_engine/scripts/call_turns.py` drops a `management` roster heading and any `Safe Harbour`
  / `Safe Harbor` notice (or preceding cover-list entry with no speech before the notice) before the
  first spoken line (`title_page + 1`). Spoken safe-harbour statements are kept. `_BOARD_RECORD_RE`
  also excludes `"Board of Directors in their meeting"` so a board-meeting mention inside speech no
  longer blocks a printed page-1 call date; the quarter-end rule is unchanged.
- `reality_engine/scripts/apply_add235.py` replaces the earlier merge script to write matching
  `call_company` rows to `companies.sqlite` first (same `call_company._decide` rules, reading
  the sidecar `alias` table or a DuckDB identity store), then insert calls, FTS rows and `filings` in
  one `BEGIN IMMEDIATE` transaction (reading ID bases and checking `documents`/`filings` `doc_hash`
  clashes inside the lock, no full 2 GB copy, undo JSON flushed and fsynced before commit). `--undo`
  removes both stores by `doc_hash`, `--restore` refuses missing/empty `.sha256` sidecars, and all
  output JSON paths come from `--out-dir`. Tests: `reality_engine/tests/test_call_furniture.py`.

## Two-witness call dates (23 Dec 2026, round 2)

The reader collects, the store settles. Until this change the reader chose ONE printed date without
knowing when the paper was filed, so wrong years survived and right dates with weak wording were
dropped. Now:

- `extract_date_candidates(raw_pages)` (also kept in `header_json.call_date_candidates`) records
  EVERY printed date of the first four pages and running page headers with its page, `printed` text,
  `date_iso`, `words` around it and a cue class: **strong** (an explicit call/meet held-on phrase
  with on/at/for or a weekday, e.g. "conference call held on ..."), **weak** (title, header, subject
  line or a transcript note), or **other event** (board meeting, quarter/period end, record date,
  letter date, page footer, speech date). Speech rows are never call-cue candidates. Date matches
  may wrap across two rows. Extractor fixes include ordinal suffixes and spacing, webinar / press
  conference / concall / earnings release wording, strong cues requiring on/at/for or a weekday,
  footer threshold 760, wider title-near window, plural letter/intimation patterns, hex-signature
  pseudo-date rejection, and `dated` reference codes ending in `/` excluded. No choosing happens
  here. The old reader choice stays in `documents.reader_date` and `reader_date_printed` (and in
  `reader_date`/`reader_date_printed` in the header); `extract_header` still returns it as
  `call_date_iso`/`call_date_printed` for compatibility.
- `build_store` writes the candidates to `call_date_candidates(doc_id, doc_hash, page, printed,
  date_iso, year, month, day, cue_class, cue_subtype, words)` without touching turns.
- `settle_call_dates(db)` (callable from `call_turns` or `call_ask`; run after `add_filing`) settles
  with the filing time as second witness. Only filings with `sure=1` supply a filing day; there is
  no fixed day window. Rules:
  - a printed day is impossible only when it is after the sure filing, a calendar quarter end,
    before the end of the reported quarter (from the printed quarter label or quarter-ended cue),
    has a printed weekday mismatch, or is tied to a letter, board/record date or another call
    (`our letters dated X` and other letter/event dates are never call-date candidates);
  - one possible day of title/header/held-on evidence is settled: `checked by filing` when a sure
    filing time exists (reason gives the bounds and any excluded days), otherwise `printed only`
    (printed, not checked; no filing time plus a single plain title date is never `unknown`);
  - several possible days on the same day agree; different possible days for title/running header
    versus a letter "held on" line, or two own-title days, are `not sure` showing both dates in
    `call_date_printed` and the reason; a call's own title wins over running-header-only days
    (the ignored header is named); several transcripts in one filing follow the same own-title rule;
  - year rescue uses only another printed title/header/held-on occurrence of the same day and month
    that fits the bounds; an other-event date is never used to rescue a year and no year is invented;
  - only other-event or excluded dates, or no candidates, is `unknown`.
  The result columns are `call_date` (`documents.call_date_iso`), `call_date_printed`,
  `call_date_state` (checked by filing / printed only / not sure / unknown), `reason`
  (`call_date_reason`), `page` (`call_date_page`) and `words` (`call_date_words`), plus the
  `call_dates` view. `call_date` is NULL for not sure/unknown; the printed text stays in
  `call_date_printed` when known. Turns, speakers and the reader date are not rewritten. Nobody
  loses the old reader date silently: whenever the settled date differs or is NULL, the reason ends
  with `old reader date <date> not used: <cause>`.
- CLI settle: `python -B -m reality_engine.scripts.call_turns settle --db DB [--today YYYY-MM-DD]`
  runs the same settlement and prints the counts per state. Run it after `add_filing` when
  refreshing the store; `call_ask.settle_call_dates` calls the same function.
- Tests: `test_date_candidates_*` and `test_settle_rules_with_invented_candidates` in
  `test_call_turns.py`; store-level `test_settle_call_dates_states_and_turns_untouched`,
  `test_call_ask_settled_order_filters_as_of_and_printed` and `test_cli_settle_subcommand` in
  `test_call_ask.py`.

## Code of the live store: reader v6 (24 Dec 2026)

`call_turns.py` is the HP v6 reader that built the new store, plus the audio-text guard already on
`main` (`guard_audio` on `lookup`, `get_statements`, `store_stats`). The round-2/3 speaker-doubt
changes of the dates patch are not in it: the independent store check found the store was built
without them (`controller/command/reviews/calls_v2.md`). v6 adds the label cure
(`cure_turn_labels`), printed `Question:` lines as unsure turns, dialogue ending non-speech buckets
(a second conference in one file gets its own turns), and the unlabelled-welcome turn. Build check:
`call_build_check.py`.

Store (live on the HP since 25 Dec 2026, 00:22, the added 2,310 calls included; undo in `live_switch.json`):
20,490 calls, 2,263,153 turns, 20,340 readable.

Known weak points:
- Page headers can sit inside speech text.
- 116 calls (counted 25 Dec) have no sure speaker.
- The store's v6 rows are v4 turns with cures applied, so a fresh parse with this code can differ.
- A sample read beside the PDFs found 1 bad label in 40, and slide rows stored as trailing turns
  in 1 of 40 added calls (HINDALCO).
- `test_call_v6_fix.py` runs only on the HP (v4 store and PDFs); elsewhere it is skipped.

### Main's label rules inside v6 (25 Dec 2026)

The repeated-pattern rules decide first. v6's `Name - Role` heading and bold name-line labels
(`_heading_or_name_label`) apply only to lines no such rule labelled, and not to bulleted labels.
A one-word bold line seen once is speech unless the two lines before hand over to it: "from",
"from the line of", "over to", "hand/pass ... to", with or without Mr/Ms/Mrs/Dr/Shri; a bare "to"
("turn to Refining") does not count. On a whole bold line `Name: words`, the words are cleared from
speech only when the call's participant list gives that person those words as firm; otherwise they
stay in the text and the turn is unsure ("words after a bold name not proven an affiliation").
`Section: Name` just before `Name:` is not a turn. The presentation rescue keeps the question-mark,
link and signature guards. These changes are not in the stored rows.

Known weak points:
- Without a participant entry, a real firm stays at the start of the speech (APOLLOTYRE doc 8025).
- PYRAMID (doc 3023): 11 moderator turns unsure. `INVESTOR RELATION:` is not read as a new section,
  so Soumya stays listed as management. No general cure: a new section would make Soumya an analyst.
- `_label_valid` loads the label checker from `call_build_check.py` (repo), or from the same file beside the reader on a
  build machine (`call_build_check.py` or its old name `build_check.py`). If none is there the build stops; before 25 Dec
  2026 a missing checker passed every label without a word.
- A firm printed after a bold name is cleared only when the participant list gives exactly that firm; a part of it
  ("Nomura" for "Nomura Securities") stays in the speech and the turn is unsure. "Move over to Refining" hands over to nobody.

## Fresh check after round 14, 23 Dec 2026 - turns and dates pass, printed company name fails (T-263)

Speakers: 0 of 160 turns wrong on 40 fresh calls (Sonnet, sample40g, round 13; round 14 changed no speaker). Dates: 0 wrong in 128 fresh calls (Muse, sample40h, own dates written first), 5 left empty although printed ("Meeting held on 18th July 2025", "held on August 11, 2023", "Friday, 14th August, 2026", "conference call … on Friday, February 14, 2020", "MONDAY, AUGUST 7, 2023"). Quarter: 0 of 40 wrong. One turn of 160 carries scan junk from a page foot. No sentence missing at 12 page changes.

**`company_printed` FAILED: 4 of 40 (bar 1)**: "Industries Limited" for Greenpanel (a regression), "India Limited. The" for Anupam Rasayan, a garbled Alkyl Amines, an empty 5paisa. Ruling: this field is only a hint. The company of a call is its symbol and ISIN from the filing; tools must show the catalogue name. The rebuilt store does not go live before that is done and checked. Reviews: `D:/RealityEngine/controller/command/reviews/calls_check40g.md`, `calls_check40h.md`.

## Round 16, 23 Dec 2026 — printed call dates left empty (T-263)

Command's check of the date rule (23 Dec, f47cf14bc): 19 invented cover letters, 15 right, 4 wrong dates; main before it had 7 wrong. Known limits: "As stated in the call, the new plant was commissioned on <date>", "The analyst meet was cancelled on <date>", "our letter for the earnings call dated <date>", "our letter dated <date> on the investor call hosted on <date>" (the letter's date is taken). None was seen in 61 fills and 2,779 dated calls replayed on the HP. A call date is therefore evidence from the letter, checked against the filing date, not proof.

`extract_header` in `reality_engine/scripts/call_turns.py` (date part only; speaker, turn and footer logic untouched) now takes five wordings the fresh check found printed but empty: "meeting held on 18th July 2025", a long "Conference Call … was held on August 11, 2023" (the call word may sit three lines back, up to 300 characters, with no sentence break between), "conference call … on Friday, February 14, 2020", and a lone "MONDAY, AUGUST 7, 2023" line on the title page. A weekday printed directly before a date must match that date: a mismatch leaves the date empty with `call_date_reason` naming the mismatch, never a guessed date. Quarter-end, letter, signature and accounting dates are still never taken, and the 0–45 day filing check is unchanged.

Replayed old against new on all 1,026 PDFs of samples 40–40h (three parallel parts, same extracted rows). Six rows changed, each read on its page image: four filled correctly (40h/44 = 2025-07-18, 40h/88 = 2023-08-11, 40h/159 = 2020-02-14, 40h/205 = 2023-08-07); 40h/136 stays empty because the text layer reads the body year as 2025 against the printed Friday (the page itself prints 2026 consistently); 40h/98 keeps 2025-05-20 with only the printed rendering changed (its letter prints a wrong weekday, "Thursday", so the title-page occurrence now wins). Zero new wrong dates. No turn, speaker or role changed in any replayed call (parsed old and new for every changed call). 142 tests pass in `reality_engine/tests/test_call_turns.py` and `reality_engine/tests/test_call_reader.py`, including six new round-15 date tests. No production store was rebuilt.

Review fixes (Sonnet, 23 Dec 2026, findings B1–B5): the three-line lookback now serves only "held on / conducted on / organised" forms with the call named; the bare "on" form matches on one line only (or a previous line ending in "on"/weekday when the date wraps) and never with a bare meeting; a strong cue (earnings/conference/investor call named) outranks a weak meeting cue, so a cover letter's "earnings call held on …" is never replaced by a later board-meeting date; the cue is rejected when another event (Board, AGM/EGM, general or shareholders' meeting, record date, dividend, investor day, plant/site visit) or a figure stands between the thing-word and its verb/"on", when the sentence is future ("will host", "is scheduled", "is to be held", "next call"), when it is a balance-sheet amount dated "on …", or when it says the call was conducted after a Board meeting (a transcript header stating the date on its own still counts); the lone title-page date shortcut now requires a printed weekday. Every review table row is a test (round16), plus counter-cases that must still fill.

Second review fixes (23 Dec 2026): the event check now reads the whole text the cue used (all lines, not just the previous one), and the thing-word nearest the verb with clean between-text wins over an earlier heading mention. The bare "on" form additionally allows at most three plain words between the call word and "on" (company names and parentheticals do not count), and none of results, published, stood, scheduled, intimation, next, to, be. A wrong printed weekday is rescued when the same date is printed again as the call/meeting date without it (BASF 40h/098 fills 2025-05-20 again). All second-review rows are round17 tests. Replays: locally 1,026 PDFs (two processes) — 40c/088's letter date emptied (it was wrong) and 40h/098 rescued, turns unchanged. On the HP (read-only, three processes, `round17/`): the 61 reviewed fills are reproduced exactly (same hashes and dates); of the 1,779 dated calls, APOLLOTYRE and DUROPLY fill (right, as before) and FSL's wrong board-meeting date (main 2023-05-04) becomes empty; the reviewer's other 1,000 dated calls (seed 20280610) are unchanged. 166 tests pass. No store was written.

Replays after the fixes: locally all 1,026 PDFs (two processes) against the pre-fix merged code — two changes: 40c/151 keeps 2026-05-11 with the numeric rendering from its stronger cover occurrence, and 40h/98 is now empty (its letter's weekday is wrong and its title occurrence is a bare meeting); turns unchanged in both. On the HP (stores read-only, three processes, output in `C:/RE/calls_full/empty_dates/round16/`): 61 of the 257 empty-date calls filled, every fill's page text read — one shareholders'-meeting fill found in the first pass (SKFINDIA) is fixed by the guard above and now stays empty; of the 1,779 dated calls sampled (the reviewer's 300 + 1,500 union), three changed against main: APOLLOTYRE filled 2023-05-10 and DUROPLY filled 2025-05-15, both right on their pages, and BASF emptied (the same wrong-weekday letter as 40h/98). Zero new wrong dates. 158 tests pass. No store was written.
## Round 15, 23 Dec 2026 — read doubtful exchanges (T-263)

`reality_engine/scripts/call_turns.py` at main 02840c15c refused 76 of the lost calls for “no supported dialogue”. In 68 a repeated missed label made every speaker unsure. Eight others lacked even one certain turn with sentence punctuation, including unpunctuated speech, merged columns and partial labels. The remaining call (PRIMEFRESH) had no recognized start. It uses recurring names, sometimes lower-case surnames, followed by dashes.

After ordinary detection fails, the reader can recognize dash dialogue with two names each returning after a different speaker and a question. For the unsupported-dialogue refusal only, require a question, at least 350 words, no initial URL or signature, and either that recurring dash pattern, a call-wide layout warning or at least two question-bearing turns with known roles. This threshold is a heuristic. Other refusal checks, including the broken-text check, remain in force. Recovered speech is searchable with uncertain attribution. Do not treat the displayed name as proof. In particular, mixed turns and split surnames remain possible.

HP read-only replay of lost92.json returned **77/77** formerly unsplittable calls, all turns unsure. Compared three turns per call with extracted PDF page text in 20 recovered calls (zero-based lost-list positions 0–4, 7, 9–19, 21, 22, 90; random sample within each with seed 20280707 plus position). No wrong-and-certain turns in 60. There were no certain turns to estimate precision from. SUSAN and RECODE still have detached surnames, SCHAND has wrapped designation fragments. The English function-word filter still refused all 15 others. Middle-page inspection showed spaced letters in DMCC (three files), character substitution in PIDILITIND and damaged OCR in DOLLAR. Some other refusals are slides. AMTECH contains readable Hindi-English speech and merits separate language handling.

Compared deterministic parser output byte for byte (sorted JSON including turns, statements, header, participants, leftovers, line accounting and row assignments in source order instead of memory addresses). Same PDF extraction for both versions. All 1,018 accepted among 1,026 PDFs in samples 40–40h matched. Six refusals recovered, two unreadable remained refused. On HP all 300 accepted calls randomly sampled from calls_v2.sqlite ordered by doc_id with seed 20280707 matched. Four processes per machine. No store writes. This tests parser results, not database file bytes or build timestamps.

An extra review of previously refused files found three weak admissions where only one or zero known-role turns carried questions. Tightened only this previously refused path. Rechecked all 92 losses, six local recoveries and the three controls. RAMCOSYS, VIRAT and 20MICRONS remained refused. The accepted comparisons preceded this last restriction, which cannot affect those calls. 140 tests passed in `reality_engine/tests/test_call_turns.py` and `reality_engine/tests/test_call_reader.py`. No production rebuild.

Independent review (Sonnet, 23 Dec, approved): 1,018 local and 300 HP accepted calls identical byte for byte on the final commit; 40 turns of 20 other recovered calls: none wrong and sure, 3 wrong but unsure. Known limits: AHLUCONT (18 pages, scrambled columns) is now read although its text is garbled, all turns unsure; in GRANULES, 360ONE, BHARATROHAN, RECODE, LGT and SHREETNB several speakers are merged into one unsure turn. Condition for going live: the search tools never show an unsure name as the speaker.

## Round 14, 23 Dec 2026 — call dates and repeated footers (T-263)

`reality_engine/scripts/call_turns.py` uses event dates, transcript headers, title blocks and opening call cues. A notice explicitly saying when the call was held can establish that date. A letter's own date, signature, reporting period and accounting adoption date cannot. Manifest items pass `known_at` or `filing_date` through to the reader. The first ten ISO characters give the local filing day. A call must be 0–45 days before filing, inclusive. Outside that window both call date fields stay empty and `call_date_reason` in `header_json` records why. An absent filing date skips the check. A filing never supplies a missing event date. Existing stored documents are not rewritten. (Historical round-14 old-reader behaviour; superseded by the two-witness settlement above.)

Three parallel parts compared bb3a033a9 and the revision on 859 PDFs in 40–40g. SHA-256 joined 624 PDFs to filing dates in the HP calls catalogue (earliest dated match). 235 lacked that check. Outside the window before **6/621** dated pairs, after **0/617**. Two old errors corrected, four dates withheld. The other seven matched files with no call date were not scored as passes.

Page review of all 16 changed ISO dates (sample/call). Corrected 40c/169, 40d/208, 40e/108,174,177, 40f/94,154 and 40g/19,36,83. Intellect was 26 July 2024 and Pfizer 7 November 2016. Filled 40g/50,232. Withheld printed dates in 40d/141,185,225 and 40e/9 because filing minus call was 56, 88, −365 and 62 days. These are catalogue conflicts, not proof the printed dates are false. Equivalent date renderings changed in 40b/13, 40c/147, 40d/68,88,112,184, 40e/27,80,214 and 40f/174,198.

Seven company changes checked on the pages. 40d/148 restored Protean eGov Technologies Limited. 40d/208 and 40e/204 removed M/s. from Star Housing Finance Limited. 40f/11 uses the printed Kims Hospital title instead of the signatory's legal name. 40g/118 Ador Welding Limited, 174 Chtrbox Technologies Limited and 236 ZIM Laboratories Limited now follow the titles. A sign-off needs a legal suffix and corroboration elsewhere. 40g/68 restored Q3 FY19 from matching spoken and printed forms. No worse transcription found.

96,835 turns. No speaker, role, printed label, turn count or start/end page changes. All 55 changed texts differ only by 57 repeated numbered footer lines at the same height (40f/150 and 40g/10,11,111). Of 47 certainty changes, 46 became sure after footer removal. Only Venus Pipes 40g/26 turn 49 became unsure for a glued speaker label. It remains unsplit. All line accounting checks passed. 136 tests passed in `reality_engine/tests/test_call_turns.py` and `reality_engine/tests/test_call_reader.py`. No production store build or independent fresh check.


## Round 13, 23 Dec 2026 — doubt across a call (T-263)

**The frozen warning check missed the 90% goal on the later samples.** It caught 4/7 with 11/313 right turns unsure (3.51%). These are historical checks, not a blind test. The earlier 40e repairs and 40f review were known before implementation. The signs and thresholds were chosen on 40–40d before scoring 40e–40f. The first score below is preserved separately from the subsequent repair.

In `reality_engine/scripts/call_turns.py`, `_layout_doubt` checks for embedded label lines, adjacent fragments of a stacked name, isolated unknown label formats, an unfulfilled handover between hosts, consecutive different questioners with no reply, a long mixed question and answer, and an unusually long host turn. Local signs flag the affected turns. The same missed label in two turns flags the whole call. The reasons go into `speaker_reason`. The later repair also checks rejected furniture for the same dash label at three different heights. This last check was added **after** reading the later score. It catches the three old 40e/13 failures and flags one additional right turn.

Replayed the original readers (40 at a8710ca57, 40b–f from each sample) on PDF rows and applied current doubt to the original turns before repairs. Every sampled text matched its available prefix. Count one wrong per picked turn marked wrong for speaker or text, excluding role and question-link judgements. Includes existing uncertainty and earlier doubt checks. Historical scores measure warnings, not how many mistakes the new parser still makes.

| Sample | Wrong caught, frozen | Right unsure, frozen | Wrong caught after repair | Right unsure after repair |
|---|---:|---:|---:|---:|
| 40–40d | 14/14 | 28/626 | 14/14 | 28/626 |
| 40e | 0/3 | 8/157 | 3/3 | 9/157 |
| 40f | 4/4 | 3/156 | 4/4 | 3/156 |
| All | 18/21 | 39/939 | 21/21 | 40/939 |

Replayed 510e092d5 and the revised parser on all 703 PDFs with three processes and the same extracted rows. The seven calls with speaker, label, role or speech changes improved by source-text review. No worse change found in those fields. In 40e/212 and 40f/177 the analyst heading travels with the following label and keeps its role. In 40f/9 the 46 joint replies stay joint and unsure. Repeated answers to analyst questions support the management role, never an individual attribution. In 98 the two opening remarks separate from the moderator. In 110 and 206 recurring dated footers no longer open or contaminate turns. In 184 OCR scraps above repeated issuer/date headers stay outside speech. Confidence changes elsewhere have no independent correctness grade.

All six company changes checked against titles in 40f. 9 KSB Limited, 38 GE Power India Limited, 62 Ambuja Cements Ltd., ACC Ltd., and Sanghi Industries Ltd. (joint title), 81 ideaForge Technology Limited, 116 CG Power and Industrial Solutions Limited, 150 Rossari Biotech Limited. No date or quarter changes. The two date gaps noted by the reviewer remain outside this repair.

All 703 accounting checks passed. Six calls triggered whole-call doubt. The revised parser marked 3,851/79,760 turns unsure (4.83%). Matching the 939 previously right turns by opening text and page, 38 were unsure (4.05%). Tests in `reality_engine/tests/test_call_turns.py` and `reality_engine/tests/test_call_reader.py` passed, 125 total. A different reviewer needs to judge fresh calls before any rebuild.


## Round 12, 23 Dec 2026 — keep the printed speaker (T-263)

In `reality_engine/scripts/call_turns.py`, `speaker` is the name component of the page label. `printed_label` retains the label including its designation and punctuation after PDF row normalization. No canonical spelling, moderator repair or automatic surname replaces the name. FTS indexes the printed speaker. A unique management surname with supporting roster evidence may have nullable `turns.speaker_hint` and `speaker_hint_reason`. Lookup exposes both on hits. Hints are excluded from role, question and certainty decisions. Old stores remain readable with absent hints. Build a fresh store for the new schema. Never append to a pre-round-12 store.

The reader learns repeated speaker columns by font, weight, indentation and colon position. A matching left label can push speech right by a tab. Dash labels use distinct names at the same indent. A question invitation stays local to the exchange. A spelling variant can borrow a role with its proof, without changing the name. Matching is heuristic, particularly on OCR. Repeated margin text, page numbers and repeated signature blocks are separated from dialogue. Single unproved notices, role lines and empty intervening labels remain in the text with doubt where appropriate. A spoken list stays with its host. Page and line accounting alone cannot prove the right attribution.

### Replay against 67c90eabc

Three processes, 536 PDFs (40, 82, 145, 140, 129 in samples 40 and 40b–e under `D:/RealityEngine/experiments/calls_full_20261223`). Same extracted PDF rows for the final comparison, with font metadata added. Sorted turns aligned by page and printed label. A changed name with the same normalized tokens counts equal. Restoring different printed tokens counts better for transcription, including OCR spellings. This does not establish the person's real identity. Compared each changed label with extracted page text, grouped repeated forms and inspected exceptions. In 40d/240 and 40e/13 the label is on the previous page. No visual inspection of every page image or independent grading of all role-only, confidence or text changes.

Changed speaker fields, grouped by call. A call can have both kinds. 595 better, 179 equal, zero worse for printed fidelity.

| Sample | Better | Equal |
|---|---|---|
| 40 | 20, 32, 40 | 9, 23 |
| 40b | 3, 6, 11, 12, 14, 15, 27, 40, 46, 60, 81, 143, 148, 176, 273, 324 | 1, 16, 25, 36, 38, 67, 83, 176, 281 |
| 40c | 9, 13, 14, 29, 32, 36, 43, 56, 69, 84, 113, 118, 120, 121, 122, 127, 130, 132, 139, 144, 150, 155, 167, 178, 179, 196, 202, 210, 227, 232, 240 | 14, 17, 24, 29, 36, 47, 63, 78, 111, 122, 123, 127, 129, 137, 139, 178, 184, 205, 213, 227 |
| 40d | 5, 14, 41, 55, 58, 67, 74, 90, 92, 96, 98, 113, 125, 128, 129, 143, 153, 163, 165, 178, 183, 191, 200, 201, 233, 239 | 13, 21, 29, 36, 42, 62, 98, 105, 112, 125, 156, 181, 185, 189, 221, 222, 224, 233, 240 |
| 40e | 13, 17, 18, 24, 34, 44, 52, 56, 64, 76, 86, 96, 117, 127, 130, 131, 137, 143, 147, 148, 164, 174, 182, 186, 187, 188, 199, 200, 203, 206, 211, 215, 236 | 13, 14, 19, 22, 26, 52, 96, 127, 136, 141, 161, 164, 165, 169, 198, 200, 209 |

Boundary review found 123 better, zero equal, zero worse. Of 118 restored starts, 93 are the recurring dash dialogue in 40e/13. The others are 40b/60 (reply beside a signature), 40c/5, 29, 178, 40d/7, 8, 86, 96, 183, 211 and 40e/10, 147, 170, 189, 195. Five false starts removed were two signature fragments in 40b/60, an attendance list in 40d/112 and two spoken introductions in 40e/14. These counts are changed records, not independent test questions. The 1,191 additional role changes on unchanged names and 423 text differences on aligned turns are outside that tally.

The only header changes were restorations in 40e. Companies in 7, 226, 235 and periods in 9, 48. Dates unchanged. In 40e/11 the invitation stays spoken. In 13 the welcome and disclaimer are back and the three replies start at new turns 47, 79 and 119. In 14 the host reads the executive list. In 170 all six interruptions separate, and in 195 the CMD reply separates. In 131 the investor retains the analyst role. Cases 24, 76, 143, 206 and 236 retain questioner evidence. Cases 64, 137 and 200 keep the printed names.

Tuned replay only. Matched the 800 picked turns by page and opening text against the five calls_check40 CSV reviews, checking changed splits separately. Among 783 previously right speaker/text turns, 28 are unsure (3.58%). All 17 previous speaker/text failures were repaired or unsure. They were 40/38, 40b/3 (four broken-font turns still unsure), 40c/9 and 21, 40d/7, 37 and 38, and 40e/13. For 40d/7 the old greeting crosses several new turns, so check turns 72–74 together. All 536 accounting checks passed. This measures neither question links nor independent accuracy.

Tests in `reality_engine/tests/test_call_turns.py` and `reality_engine/tests/test_call_reader.py` passed (118). Two expectations that required overwriting names changed, round 9 spelling variants and round 10 misread moderator. Round 11's single copyright notice conflicted with the repetition rule. Its test now requires retention with doubt and separately checks removal when repeated. No production rebuild. Next check is an independent fresh sample.


## Round 11, 23 Dec 2026 — prove it or mark it unsure (T-263)

`speaker_sure = 1` now also needs `_doubt()` (in `call_turns.py`) to find nothing. A failed test keeps the text and speaker, sets `speaker_sure = 0` and names the reason.

Repairs: single-name "Name, Analyst" labels (also across a page break); copyright lines are furniture; a short first name grows to a fuller one only when the introduced firm does not differ and the fuller name came earlier; rosters and attendance tables are participants, not turns; fiscal ranges and printed quarter lists stay whole; a title quarter the call contradicts is empty (the title is no witness for itself); "quarter and the half year ended Month YYYY" is a last resort; dotted-initial and ®/™ company names.

Measured on the 640 judged turns (checks 40, 40b, 40c, 40d; 14 wrong):

| test (reason stored) | wrong caught | right turns flagged |
|---|---|---|
| speech ends mid-sentence | 3 | 6 |
| broken font | 4 | 0 |
| a speaker's name stands alone in the speech | 2 | 1 |
| a role line stands in the speech | 2 | 0 |
| name completed from elsewhere | 1 | 1 |
| footer inside speech | 1 | 0 |
| management turn asks or greets the management | 1 | 0 |
| next label is a bare line at the top of a page | 1 | 0 |

Together: 13 of 14 caught (missed: check 40c call 21 turn 10, whose label the round 10 stacked-label repair now reads); 8 of 612 right, previously sure turns newly unsure (1.31%).

Rejected: turn crosses a page break (3 caught, 53 right); analyst answers for the company (0, 5); gibberish share (nothing new, 3); any name change (0, 6); host goes on after "go ahead", host asks, self-thanks, greetings mid-turn (caught nothing); halves of a printed name (false alarms).

Limits: the tests were tuned on the same 640 turns, with no held-out set. On 367 PDFs (samples 40b-40d, 42,831 turns) unsure turns rose from 618 to 1,387 (3.2%); the two largest reasons are mid-sentence end (478) and name completed (302, concentrated in 28 calls), and a random look shows many of these turns are right. The 77 speaker or text differences from round 10 (12 calls) read as better or equal; in the long AlphaStreet call they were checked by turn split and length, not line by line.

## Round 10, 23 Dec 2026 — check40c repairs (T-263)

General structural rules; no company names or call ids in code. Round 9 and round 10 were both
replayed on the 227 sample40b + sample40c PDFs; differences were judged from the parsed output and
the page text rows, not rendered page images. Not yet judged on fresh calls.

- **Stacked labels.** A name wrapped down a narrow left column (two to four rows) is one label and
  its speech is not cut. Proof needed: the stack repeats, its first line is mid-sentence, or a name
  stands alone on a row below.
- **Headings and logos.** In a two-column transcript a label alone at the speech column is a heading,
  unless that name also speaks from the label column. A name that only ever stands in the top two
  rows of two or more pages is a logo (its running company name and date go with it). A top-of-page
  label whose "speech" is the company name is a page header. `Speakers:`/`Participants:` are list
  headings. A misread `Moderator` is the moderator; `I'm X:` in a sentence is not a label.
  A spelling spoken in a hand-over beats a misprinted label.
- **Company.** Title / page header leads. The sign-off confirms it, completes a truncated title,
  expands initials, or (when the title name is unproved) wins only if its words are on the title
  page. A title that only drops a plural "s" yields to the sign-off. Other near-identical spellings go to the one the document repeats. Otherwise empty.
  This replaces the round 9 order (sign-off first).
- **Quarter.** A print with a year stands as before. Otherwise the title decides (two different
  quarters in the title = empty), then the call naming itself ("earnings call for our Q4 FY24").
  Reference lines are not titles. `CY`, OCR `FV` and `2Q & 1HFY26` are read.
- **Follow-ups.** A question behind "Right.", "Sir," or "Okay." gets a question number.

Replay: speaker changes in 13 calls, all better. Company changed in 8: 4 better, 4 equal (spacing
variants such as "MM" / "M M"). Quarter changed in 15:
12 better, 3 equal. One call (Capacite) now has an empty company: every printed form on its title
page and sign-off is OCR-damaged. Not run: basedpyright (not on PATH).

## Round 9, 23 Dec 2026 — company proof tiers, check40b repairs (T-263)

Round 8 replayed on 340 unseen calls: speakers and words held, company got worse. Round 9
repairs the company picker and the check40b faults (`reviews/calls_check40b`). Old main,
round 8 and round 9 replayed on every PDF held here (82 from sample40b + the 255 of round 8
= 337, 0 errors, word accounting equal in all).

**Company.** Most-substantive-wins is gone. Proof tiers now decide: the cover letter's
`For <Company>` sign-off (exact legal name, wrapped lines joined) first, then a candidate
proved by a title-keyword or quoted title line — a fuller proved title name containing the
sign-off (Gateway/Snowman) beats it — then a single unproved candidate. Two distinct
unproved candidates leave the company empty. Fragment starts (`&`, `of`, `securities`,
`stock brokers` — the host firm's wrapped second line) and spaced-letter rubbish
(`C H O R L L`) are rejected outright. All seven round-8 casualties verified on their pages
(KPRMILL, MMFL, SUPRAJIT, MCX, SEAMECLTD, KOPRAN, ABSLAMC). Of 57 company diffs across the
three versions: 0 wrong (one l/I text-layer spelling residual, AIAENG), 1 empty (a Himadri
call whose candidates conflict), the rest right or printed-form variants.
**Unreadable text (A).** Function-word share over the first 30,000 characters of speech
below 0.22 (500+ words) quarantines the call cold: status `unreadable_text` with the share
in the reason, no turn certain. Sample40b call 3 (PIDILITIND, share 0.039) is the only one
flagged in 337; the whole-store list sits in `sample40b/gibberish.json`.
**Spoken lines in leftovers (B).** `Management: Mr. Bansal, its early days...` and
`Moderator: Mr. Chief Executive Officer, thank you...` were bucketed as participants.
A header word followed by a sentence is now a dialogue turn (`_speech_rest` gate in the
participants detection and the body loop); the same gate split moderator speeches back out
of analyst tails in a dozen replay docs.
**Quarter and date discipline (C).** The quarter comes only from the title page or cover
pages before the participants list, never from an answer; two different quarters there
leave it empty, compatible forms (Q3 with 9-Month FY26) take the most complete printed
form. The covering letter's date is excluded; title-page scoring counts only the first
lines of a page. Named cases verified: call 36 (Q1 FY2023-24, 8 Aug), call 10 (no quarter
printed, empty), call 12 (Q3 and 9-Month FY26 complete).
**Turns (D, E).** Same-person spellings join only on token containment or fuzzy
first+last match with exactly one fuller fit ("Yash" in "Suyash" and "Raj Mehta" in
"Viraj Mehta" explicitly do not join); a first name belonging to exactly one listed
non-moderator keeps his role (DELHIVERY Sandeep restored; Avinash still analyst). Short
interventions stay speakers (RACLGEAR Roop restored — a round-8 false merge); short
all-heading-word chunks still merge (GHCL rating definitions). `Agri Schemes:` and
`Disbursements:` headings merge into their speech; `E&OE`, `ESG@LTF`, the `Firational`
logo column, `Web:` contact lines and digital-signature stamp blocks are never speakers.
Flagged round-8 turn changes judged on their pages: KTKBANK `PCR`, KANPRPLA signature
speaker, LTF headings and PIDILITIND `ahead.` restorations all true; the two false ones
(Roop, Sandeep) repaired above. Residues: `PLANET App` heading still stands as an unsure
speaker in one call; signature stamps are furniture, so their words sit in leftovers.

## Round 8, 23 Dec 2026 — check40 repairs (T-263)

Independent check of 40 random store calls (`reviews/calls_check40`) found correct speakers
but six faults. All are fixed in `call_turns.py`; replayed main vs branch on the 40 sample
PDFs plus the 215 `dev18` calls (255 total, 0 errors).

1. **Headings taken for speakers** ("Consumption:", "Turnover:", "Operational Focus:", …).
   A label now merges into the previous speaker's turn, marked unsure (`heading in speech`),
   only with structural proof of no speaker behind it: not in the participants list, never
   introduced/handed over to, never addressed by name as printed, no introduction sentence
   naming it as subject/addressee — and either it stands in a consecutive run of distinct
   such labels inside the proven previous speech, or every token is a common heading word
   (list derived from `speakers_all.json`, where these words occur in 1–5 calls each and
   never as people; the list alone never demotes). `Name - Firm/Role` webinar labels are
   speaker evidence, never headings; a question up front or a courtesy opener also protects
   a turn. 12 bogus heading turns merged in the replay (sample calls 11, 26, 28; Biocon
   Biologics, IZMO Studio, Novel Biologics, North America in dev18), each verified on its page.
2. **Call date was the quarter end.** A date inside a period-end phrase ("quarter ended
   June 30, 2023", including wrapped lines) is never a candidate; an explicit
   `Event Date/Time:` line wins over title distance. 9 of 255 dates changed, all
   quarter-end → event date (sample 23 verified on p2).
3. **Quarter cut before the year.** Patterns now take the printed year in `Q1 FY-24`,
   `Q3 & 9M FY 2022-23`, `Q4'FY23`, `Q2 FY2021-2022`, `THIRD QUARTER 2015-16`; a bare
   `Q1` still prints `Q1` — a year is never invented. 17 of 255 changed.
4. **Company line fragments.** Candidates come from consecutive title-page lines (a wrapped
   name joins its real next line: IRCTC, Gateway/Snowman), scored by distinct substantive
   words so a logo tail ("LIFESTYLE LIMITED") never beats the full printed name; a
   suffix-only candidate ("Limited") is rejected and the company left empty; commas,
   spaced hyphens, trailing full stops and designation/title words reject participant-grid
   fragments. 9 of 255 changed (sample 3, 23, 27, 38 verified on p2).
5. **Last word lost** (sample 38 turn 27, "Please go / ahead."). Cause: the standalone
   `ahead.` line repeats on 7 of 22 pages, so the generic repeated-line furniture rule
   filed it as a page header. A continuation guard now rescues a short lowercase fragment
   on the same page, below the header band, framed by speech lines, never a contact/URL
   fragment. The old accounting could not show it: every line lands in some bucket, so the
   bucket sum is equal by construction. Accounting now counts `continuation_lost_chars`
   (continuation-shaped lines bucketed as furniture) and `equal` requires it to be 0;
   51 turns across 13 replay docs regained their last word this way ("ahead."/"proceed.").
6. **Analyst stored as moderator through a first name** (sample 3 turn 50). A first name
   alone no longer joins a listed person in `role_proof` (a surname-only label still does);
   "Avinash:" then takes analyst from the introduction evidence ("next question from the
   line of Avinash from Motilal Oswal"). 6 turns in sample 3 corrected, none lost.
   Also: garbled dated running headers (sample 40, "CART OAR BT SAA)") are no longer column
   speakers — unbalanced brackets reject the column candidate and a repeated dated header
   line is stamped furniture; the speech under it stays with its speaker.

Replay verdict (255 docs): 20 docs have turn changes — 17 bogus turns removed
(12 headings, 4 CART headers, 1 signature), 51 turns with words restored, 3 turns with
garbled header text removed (sample 40), 7 role-only changes (6 Avinash true, 1 signature
fragment honestly unknown). Every changed turn was looked at on its PDF page: **0 false,
0 words lost** (baseline turn+leftover token multiset is contained in the new one in every
doc; new accounting equal in 255/255). Headers changed in 35 docs (9 company, 17 quarter,
9 date), each verified on the page. Question numbers renumber where a garbled turn was
removed (sample 40). Known residues: a segment heading repeated twice in one call can stay
a separate unsure speaker (dialogue-return protection), and a signature block can land in
the previous turn's text (sample c11f…/Surya Roshni closing), marked unsure.

## Released for the full run, 23 Dec 2026

- Two fresh checks by another model on 110 unseen calls: 0 of 210 places with a wrong speaker given as certain, no word lost.
- Last rule (`_page_furniture`): the same words at the same height on at least 60% of the pages, five pages or more, are the
  page header and never a speaker, also a logo word such as "CONCOR". On 1,391 calls it changed 16. Only company names and
  header marks left the speech, no spoken word; every other call stayed identical.
- Known gaps: an analyst may still be called moderator (ALKEM); scans wait for text recognition; the store holds the call
  date, not yet the filing time, so a question for a past day must not use it alone.

## Round 7, 23 Dec 2026 — speaker evidence and page furniture

- A certain speaker needs a printed role, participant or introduction evidence, honorific,
  designation, named handover or a return after a different speaker. Repeating adjacent labels
  cannot prove dialogue. Organization labels and contact details remain unverified.
- Section headings stay in place inside the current speech, with `speaker_sure=0` and
  `heading in speech`. Printed speaker boundaries remain separate. Thanks trigger review only
  when the name thanked matches the current speaker. A shared first name can still trigger review.
- Short team grids before the opening no longer start dialogue. Recurring page marks are removed
  from speech. A majority of stamp labels without a moderator or evident dialogue gives a refused
  `presentation`, excluded from lookup and management statements. Refused files carry no sure turns.
- Verified BIOCON and APLLTD headings stayed with their speakers, ANGELONE starts on PDF p3 and
  ASIANPAINT is refused as a presentation. GLOTTIS Notes is flagged in place.

### Round 7 replay

- 1,101/1,300 usable, 1,212/124,267 unsure turns (0.98 per 100, previously 2.72).
  Replays used the same inputs as round 6. They measure regressions, not unseen accuracy.
- Judge100 retained all names, words, roles and kinds versus round 6. Only 73 and 86 changed
  certainty. Both thanked somebody else. The restored spaces at 22 and 46 remain.
- All 180 places matched the reviewed names and speech, one unsure (93), zero wrong and certain.
- Replayed 150 places against the review CSV using frozen extracted PDF rows. 147 served passages
  matched, four unsure, zero wrong and certain. CMSINFO places 91–93 remain refused. Place 1 uses
  the preceding PDF page in both parses. ALKEM 137 still shows analyst Tushar Manudhane as moderator.
- Local evidence in `round7/` includes `judge.json`, `compare.json`, `150.json`, `bulk.jsonl`,
  `bulk_labels.tsv` and `rarest60.csv`. Screened all 6,249 distinct certain labels for non-person patterns
  and inspected the 60 least frequent (ties alphabetical). No clear non-person among those 60.
  Printed spelling artifacts remain, including a trailing letter on Anil Sharma. This sample
  does not certify every label. The 60 re-fetched PDFs were hash-checked and removed.

## Reader and storage

The current reader first finds boundaries from the label column, font weight, colon, timestamp,
repeated name and designation, or Q/A prefix. It protects those boundaries before removing page headers.
A doubtful label starts a separate turn. The name check can lower confidence but cannot join turns.
Inspect `printed_label`, `speaker_sure` and `speaker_reason`. A role can remain unknown even for a reliable
printed name. A zero means review before attributing words, including on linked questions and statements.
Lookup also prints an unsure-speaker note. Candidate review signals include a participant line inside
speech, self-addressed thanks, conflicting self-introduction, moderator language and apparent self-answers.
These flags are screening signals. A polite handoff can be a false alarm.

PyMuPDF whitespace spans and visual gaps restore spaces. On fragmented pages coincident boundary
glyphs are deduplicated by position. Only repeated aligned bullet patterns in bullet-labelled dialogue
permit stripping a leading marker before alphabetic text. Numeric signs stay. Line accounting measures
assignment of the extracted rows. It cannot prove the PDF was read correctly.
Interview, complaints, presentation and remarks are refused with a format and excluded from lookup. Scans need OCR.
Build a fresh scratch file for this schema. On restart the builder compares per-hash counts of turns,
statements and leftovers before skipping. A mismatch appears in `failed` and needs a fresh build.
Counts do not prove index integrity or guarantee crash recovery with journaling disabled.

### Historical round 6 replays

- 1,101/1,300 usable, 199 refused. On usable calls 3,386/124,620 turns need review (2.72 per 100).
  All files including refusals gave 3,909/125,174 (3.12 per 100). Mean parse time 0.253 s/file
  across six processes, 55.48 s elapsed excluding downloads and store writes.
- Gained DIGISPICE, GSFC, ADANIGREEN, APOLLOFI and FILATEX. Lost BANARBEADS. The last file
  has wrapped speaker names and a narrated Q&A summary. Keep it out of live answers pending review.
- All 180 reference places matched speaker and normalized speech, zero wrong and certain.
  Six unsure places (12, 21, 64, 114 addressed thanks, 93 unknown, 141 unverified label).
  The eight joined turns now split and all four HPL timestamped places are recovered.
  The six image-only files remain refused. This is the repair set, not an unseen score.
- Judge100 against the 40-call baseline retained 100 speakers, roles, kinds and word sequences.
  All changes follow. 22 ASIANTILES p14 restored spaces after “tiles.” and “continued.”.
  46 CEINSYS p13 restored a space after “opportunity.”. 73 FRACTAL p18 and 86 GAYAPROJ p10
  flagged addressed thanks in round 6. The other 96 are unchanged.
- Local evidence in `round6/` includes `bulk.jsonl`, `totals.txt`, `refs.log`, `compare.json` and `judge.json`.
  The 60 downloads were checked against catalogue hashes and removed. No store was copied.

## What it does

- Each turn carries speaker, role evidence, page spans, struck offsets and kind evidence.
  Statements and word tags help search. Check the original passage before using a figure.
- Kind rules (round 4): a relay or courtesy/backchannel turn ("next question please", "thank you",
  "Yes.", "am I audible?") gets no question or answer link; `opening remarks` only for management
  turns before the first question; an answer links only to a question it is adjacent to (a moderator
  turn or non-backchannel other speaker breaks adjacency); analyst courtesy turns in Q&A are not
  numbered questions; a wrapped continuation line ("... from <Firm>. Please go ahead.") stays in the
  turn instead of becoming an `analyst_heading` leftover; a slide-like heading
  ("Technology-driven Innovations:") is not a speaker.

## Store (scratch; SSD protocol A)

- One SQLite file per batch: new file, `journal_mode=OFF`/`synchronous=OFF` during build, indexes
  created after the load, then `journal_mode=DELETE`.
- Text is stored once: `turns.text`, `leftovers.text`. No `text_marked` copy (rebuilt from
  `struck_json` at read time), statements store only `offset_start, offset_end` in the turn text
  (`get_statements` derives sentence/prev/next/figures/triggers), integer `doc_id` keys, word tags
  are computed by `word_tags` and not stored.
- FTS5: `turns_fts` and `leftovers_fts` are external-content over their tables; `statements_fts` is
  contentless; all `detail=none, columnsize=0` (no content copies, no docsize table).
- Size: 40 calls = 17,195,008 bytes (419.8 KB/call) frozen -> 3,821,568 bytes (93.3 KB/call)
  rebuilt, under 100 KB/call.
- No-other-movement proof (`round4/proof_hash.json`, `round4/SUMMARY.md`): sha256 of ordered
  `[speaker, text]` identical for 36/40 calls. 4 calls differ only at repair turns: ACTIVE's bogus
  slide-heading speaker removed (its text merged into the preceding management turn, 113 -> 112
  turns); wrapped continuation lines restored in GAYAPROJ turns 43, 77, 117 (judge turn 86 = stored
  turn 117) and AEGISLOG turn 6, ASALCBR turn 5. Roles unchanged except unknown 95 -> 94 (ACTIVE
  bogus turn). Kinds: none 1,027 / answer 1,532 / opening remarks 98 / question 1,606 (was
  682 / 1,813 / 102 / 1,667); 0 answers point forward.

## Lookup

`python -m reality_engine.scripts.call_turns lookup --db DB [--company CO] [--date-from D]
[--date-to D] [--words W] [--role R] [--kind K] [--quarter Q] [--limit N] [--offset N]`

- Every hit prints `call_date` and `quarter` first. With `--quarter` asked, hits from another
  quarter say so (`quarter_match: false`, `quarter_note: "from another quarter: hit is ..., asked ..."`,
  top-level `other_quarter_matches`); same-quarter hits sort first.
- Leftovers (slide pages, notes, dropped words) are searchable by words and served with
  `part_of_turn: false`, `note: "not part of a turn"`, `leftover_bucket` and page. Role/kind filters
  search turns only.
- Turn hits carry speaker, role, kind, question_no/answers_question, pages, text, `text_marked` and
  the question before them, plus `total_matches` / `shown` / `not_shown`. CLI stdout is UTF-8.
- Model tools over this store (find/list/search/read/follow, `as_of` by filing time via
  `add_filing`): `reality_engine/scripts/call_ask.py`, see `docs/CALLS_ASK.md` (T-263).
- CLI: `python -m reality_engine.scripts.call_turns extract|build|lookup|stats|settle` (`settle --db DB [--today YYYY-MM-DD]` re-settles dates after filings; see "Two-witness call dates").

## Pilot 500 (seed 20271001, gdrive_neo call_transcripts)

Evidence: `D:/RealityEngine/experiments/calls_turns_20261223/pilot500/` (`candidates.json`, `parsed_candidates.json`,
`selected500.json`, `store.sqlite`, `report.json`, `report.md`, `odd20.json`, `odd20_details.txt`,
`odd20_review.md`, `unusable_candidates.tsv`).

- Sampled 1,000 unused paths of 7,268 (seed 20271001, 416 symbols) from the gdrive_neo `call_transcripts`
  listing; downloaded all 1,000 (~0.65 MB each, 3 min). Parsed 1,000 in 4.78 min (0.29 s/call): **820 usable
  calls, 180 not splittable (listed)**: no speaker label line 116, only 1 turn 36, no text layer (image-only
  scan) 11, only 2 turns 10, too short cover letter/notice 6 (now guarded), turns cover <20% 1. No PDF errors
  or missing files.
- **Selected 500 calls** (stratified by year then maker, max 2 per symbol, seed 20271001): 12 years
  2015-2026 (1/6/7/8/20/15/31/63/92/76/94/87), 213 maker strings, 340 symbols, 199 quarters, all 500 dates
  known, 0 unsplittable.
- **Turns** 55,880; median 106.5 a call (range 3-412); **unknown speakers** 2,983 = **5.34%** (267 calls have
  any unknown, 35 calls >25% unknown; the 40-call frozen set was 2.23%).
- **Characters covered** 21,201,975 / 23,031,974 = **92.05%** of text (mean per call 91.66%, median 91.8%,
  min 68.4%); accounting equal 500/500; 4 calls with no question, 11 with no answer.
- **Size / time**: store 46,460,928 bytes = **90.74 KB per call** (under 100 KB); build 2.24 min for 500 calls
  (0.27 s/call; parse 500 2.76 min).
- **Oddest 20** by simple signs (one speaker only/dominant, very long turn, no question, many unknown, low
  coverage, very short, no answer) listed in `odd20.json` and looked at one by one in `odd20_review.md`.
  Faults they show for a later round: role proof fails on older transcripts (unknown/inline hosts, spelling
  or middle-name variants, dot-collapsed initials; no analyst speech given management role), inline/hyphen
  dialogue and compiled Q&A not split, and slide headings/title lines still promoted to turns or speakers
  (e.g. ICICIPRULI "Source", ASIANPAINT "Packaging Change", AURUM designation lines); company/quarter parse
  misses on some. 2 of 20 were clean calls with only a genuinely long opening.

## Frozen check pack (round 3)

- Independent judge: 0 wrong speaker of 100, 29/30 lookup questions right, 0 wrong-and-sure; files
  in `D:/RealityEngine/experiments/calls_turns_20261223/judge100/`, `questions30.json`,
  `answers30_sealed.json`; repairs and verdict in
  `D:/RealityEngine/controller/command/reviews/calls_turns.md`.
- Old round 1-2 `call_reader.py` (model labels on windows) is untouched development material,
  superseded by the 23 Dec decision: a call is text; script knows turns, only two labels are served,
  each with proof.

## Historical round 5 (23 December 2026): speaker evidence, old formats, the 300 new calls, HP catalogue

Implemented in `reality_engine/scripts/call_turns.py` (16 tests, see Tests below).

**A slide heading is never a speaker.** Every candidate speaker (grouped by name key) now needs evidence,
checked after role proofing and before kinds: on the participants list (name variants included), introduced
in the text (title/firm/question context), speaking at least twice with another speaker in between
(dialogue, not one consecutive slide block such as the 12 "Source:" turns in ICICIPRULI), or one/two
colon-labelled prose turns in a document with other dialogue speakers. Footnote and section words
(`source`, `annexure`, `productivity`, `questions`, `answers`) are never label names, and the slide-title
shape "Packaging Change : Interior Emulsions" (space before the colon, short heading rest) is not a label.
Round 5 reassigned some rejected labels to the preceding turn. Round 6 removed this behavior.

**Name variants join one listed person only when unambiguous.** Dotted initials without spaces
(`K.DIVI`, `P.R.HARI`) tokenise correctly, initials match full tokens, first+last match with middle
names dropped (`Aditya Malkani` against `Aditya Tarachand Malkani`), and one-letter spelling variants
(`Chowdary`/`Choudary`) match — but a variant joins the participants list only when every matching
entry agrees on the role; matches spanning roles stay unknown rather than guessing a person.

**Old formats now split.** (a) Name-on-its-own-line dialogue ("Moderator\nLadies and gentlemen…",
"Vikram Rajput\nThank you…"), including "Name, Designation, Company" heading lines and bracket headings
("DARSHIL JHAVERI (CROWN CAPITAL)"); accepted when the name is a role word, matches a participant/known
speaker, recurs in the document, is introduced in the preceding line, or carries a bracket designation,
and the previous line ended a sentence (abbreviation endings like "Mr." do not count). (b) Inline
name+speech on one extracted line ("Moderator Ladies and gentlemen…"), only in documents without an
established colon dialogue. (c) Hyphen-bullet dialogue ("- Mr. X - Chief Financial Officer, Firm:" with
"- speech" lines; bullets stripped only in this format). Repeated name lines are no longer stripped as
page headers when they occur on ≥30% of pages (the company name itself as a running header still is).
This unlocked the name-line and hyphen files that were "no speaker label line found" (360ONE ×2, 5PAISA,
AARTIIND, AZTEC, BANARBEADS, BANKINDIA chat format, BASF, BAYERCROP, BIRLANU, COLPAL, EIHOTEL ×2, EKI,
EVEREADY, FIRSTCRY, GLOBUSSPR, GRANULES, ADVENZYMES, APOLLOFI, FILATEX) and fixed the EKI/AURUM shapes
from the odd-20 review (repeated headings were being stripped as headers; AURUM designation lines no
longer become turns).

**Compiled documents are marked, not served as live.** `documents.call_format` is `compiled` when a
`Questions:`/`Answers:`/`Q&A` heading is present, at least 3 question turns exist, no answer turn is
attributed, and the turns from the first question onward are ≥80% question or moderator turns (a pooled
list, not a live exchange whose answers merely failed to link — the earlier GRSE/APOLLOTYRE shapes).
No document in the 1,300 below met the rule; the mechanism is covered by a synthetic test.

**Analyst-as-management is zero, checked by a second method.** An independent audit over the 500 + 300
(re-parsing and testing every management turn for an analyst-participant name match by string similarity,
a courtesy/first-person question opening, or kind=question) found 0 hits in 755 usable documents. It
caught one real case during development — a securities-firm equity-desk head (`- Head Institutional
Equities, SKP Securities`) labelled management from the word "head" — now analyst by designation+firm.

**The 180 unusable, classified.** 40 files were read by eye (stratified by reason and page count;
`round5/unusable_sample40.txt`): 1-page files are cover letters/intimations carrying a transcript link,
never transcripts. With the new classifier the pilot 1,000 now reads: usable 820 → 841; unusable 180 →
159 = cover letter/intimation with link 138, no text layer (image scan) 11, no speaker label 7, only
1 turn 2, only one speaker 1. The 11 scans (9 multi-page, 153 pages) are listed with page counts in
`round5/ocr_scans.tsv` for OCR; at full-run scale the catalogue's 65 unreadable files (51 mostly scans,
7 partial/encrypted, 7 empty) are decided the same way by the parser itself (`no text layer` reason).

**Before/after (same files, round-4 code → round-5 code).** Selected 500: usable 500 → 499 (ICICIPRULI's
only "turns" were slide headings; it is now honestly 1 turn), unknown-role 5.34% → 4.42% (2,983 → 2,489 of
56,265 turns), characters in turns 94.59% → 94.61% (line-accounting definition; the round-4 store-text
figure was 92.05%). Pilot 1,000 pool: usable 820 → 841 (+22 gained, −1 lost), unknown 5.12% → 4.39%.
New 300 (seed 20271301, never used for tuning): 256 usable, unknown 5.41%, coverage 94.72%, unusable =
cover/intimation 41, no label 3. Parse rate 0.45 s/doc single process (1,300 docs measured).

**Preservation.** The 100 judged turns are identical to the round-4 baseline in speaker, text, role and
kind (100/100; the 13 differences against the frozen round-3 pack are the judge-named round-4 repairs
already in that baseline). The 40-call store differs only where named above: HMVL's bogus designation
turn to leftovers, and HOMEFIRST's Nutan Patwari (9 turns) unknown → management by participant-list
variant proof (`MS.NUTAN GABA PATWARI`), which also supplies her kinds. No judged turn changed.

**HP catalogue comparison.** Against `calls_catalogue.csv.gz` (20,163 files) on our 1,300: 1,284 agree
(including 12 catalogue-blank files our parser decides: 11 scans, 1 cover), 16 disagreements, all 16
judged by eye (`round5/catalogue_disagreements.tsv`). Ours right: 3 (GVT&D, INDIANB, ASIANPAINT — real
transcripts the catalogue filed as AGM/cover). Both exclude: 5 (ARIES AGM speech, ICICIPRULI slides,
ATAM release, CHOLAFIN intimation, AHLUCONT complaints — catalogue label finer, our refusal correct).
Catalogue right: 7 (GSFC and DIGISPICE real transcripts with column-scrambled text layers we cannot yet
split safely; HATSUN is a TV interview, transcript by kind but not a call; ADANIGREEN, APOLLOFI 2025,
BAJFINANCE and ACLGATI transcripts in shapes we still miss). FILATEX: catalogue kind wrong (real
transcript, garbled extraction), our refusal right. Remaining fault classes, honestly: column-order
garbled text layers (3 in 1,300), 4 missed transcript shapes, and first-name-only chat questioners whose
role cannot be proved (ADOR/CHATHA long tail; unknown there is honest, turns are still split).

**Full run (forecast from the catalogue, not yet run).** Transcripts only, each duplicate group read
once: 14,723 transcript rows − 130 exact-duplicate copies − 76 same-call peers = **14,517 units**
(266,806 pages). The 2,984 catalogue-blank files are not pre-judged: the run downloads and the parser
decides each itself by the same rules (in our 1,300, blank = 11 scans to OCR + 1 cover). Exact command,
after downloading the unit paths once with
`rclone copy gdrive_neo:InfoDiffusion_archive/call_transcripts <local-root> --files-from fullrun_files_from.txt`
(manifest template and file list in `round5/fullrun_manifest_template.json` / `fullrun_files_from.txt`,
paths rewritten to the local root):

```
python -m reality_engine.scripts.call_turns build --db <store.sqlite> --manifest <manifest.json>
```

Round 5 restart (hash alone, superseded above), bounded memory (one call parsed at a time,
sequential), writes each call once (one transaction per document, `UNIQUE(doc_hash)`). Forecast at the
measured 0.45 s/doc: ~108 minutes parse-only single-process, ~2 hours with writing and download;
store ≈1.26 GiB at the pilot's 90.74 KB/call. Evidence for every number above:
`D:/RealityEngine/experiments/calls_turns_20261223/round5/` (parsed1000_r5.json, new300/parsed300_r5.json,
status_flips.json, analyst_as_mgmt_audit.json, catalogue_disagreements.tsv, ocr_scans.tsv,
fullrun_forecast.json).

## Tests

`python -m pytest -q reality_engine/tests/test_call_turns.py` -> 68 passed (exact turns/accounting,
round-8 heading/group merges, webinar name-firm labels, event-date vs quarter-end, quarter
printed years, wrapped company lines, wrapped last word, first-name role proof, garbled
dated headers, round-9 company proof tiers, unreadable text quarantine, speech-rest
header lines, quarter/date source discipline, same-person variant joins,
name mid-sentence vs two speakers in one line, roles, statements, scanned strikethrough, incremental
store, relay/courtesy/opening rules, continuation/slide heading, leftovers/quarter lookup, text-once
store schema, short cover-letter guard, slide footnote/title labels not speakers, name-line format and
name-variant participant joins, hyphen-bullet dialogue and bracket headings, inline name+speech lines,
compiled questions marking, layout boundaries, unknowns, timestamp and Q/A labels, span gaps, minus signs,
lookup uncertainty, restart after missing rows in each child table, headings, team grids, page stamps,
turn exchanges and self-addressed thanks).

## Audio text stores

A store of machine-heard call audio (folder `call_audio_search`, name `*.search_only.db`, or holding the table `audio_search_only`) is for finding passages only. `call_ask` marks its replies `search_only` with a note that it is no source for figures or speakers. See docs/CALLS_AUDIO.md.

Every record of such a reply also says `sure: false`, added (with the warning) inside the five `call_ask` readers and `call_turns.lookup`, `get_statements` and `store_stats`, so a direct call is marked like a dispatched one (details: `docs/CALLS_AUDIO.md`).

**Repair 3 (25 Dec).** `call_turns.py` refuses a call that keeps a clock time inside a turn (timed transcripts) or non-speech text (editing note, end-of-transcript, duration, roster). A date in a future or changed-call sentence, or a list of letter dates, is never strong or weak. Undo (`replace_calls.py`) refuses rows edited since apply and keeps `furniture_cuts` rowids. Tests: `test_call_turns.py`, `test_replace_calls.py`.

## Replacing calls that are already live (25 Dec 2026)
`reality_engine/scripts/replace_calls.py --target calls.sqlite --source rebuilt.sqlite` is a dry run; `--apply --undo-db NEW.sqlite` replaces the calls with the same `doc_hash` in one transaction (search tables too, doc ids kept) and `--undo NEW.sqlite` restores them; undo refuses when a replaced row was edited since. The source must hold only the calls to replace, their `filings` rows included.
Live on the HP since 25 Dec 16:20: 5 calls recovered (16553, 16556, 17802, 17806, 18375), 6 faulty ones replaced (6462, 19564, 3272, 2122, 19453, 13405), 17 missing call dates set. Undo: `C:/RE/calls_full/gaps150_r3/undo_live11.sqlite` (tool) and `undo_dates17.json` (old values of the six date columns, old candidate rows, ids inserted).
Open: 58 flagged live calls stay as they are; in 26 of 200 normal calls an editing or closing note stands inside somebody's speech; transcripts with clock times and labels such as "Male Speaker" are not split. The newer `call_turns.py` on branch `calls-gaps150` refuses such calls instead of cutting the note, so it is not merged.
