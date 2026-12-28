# The one store for all presentations (T-258)

`reality_engine/scripts/deck_store.py` puts every presentation into one SQLite file:
reader archives (valid, rejected) and small-model rows -> reader checks -> row labels -> measure names -> catalogue.
No model call. Test builds go beside the trial (`experiments/deck_trial_20261222/store/decks.db`), never in
`reality_engine/data`.

```
python -X utf8 -m reality_engine.scripts.deck_store build --trial T --out T/store/decks.db \
    --catalogue deck_catalogue_v2.csv --catalogue trial_catalogue.csv --names names_approved.csv --companies equity_intelligence.db [--archive DIR ...]
python -X utf8 -m reality_engine.scripts.deck_store ask --db T/store/decks.db --sha SHA --question "..."
```

## Tables

| Table / view | Holds |
|---|---|
| `presentation_fact_all` (view) | The same with originals that were later revised, with `replaced_by` and `live_until` |
| `presentation_fact` (view) | What answers and calculations read: business facts without unsettled figures, with company, filing, slide, labels, measure and provenance. Column names follow `DECK_SECOND_ORDER.md` (on its own branch) |
| `deck` | One per file hash: catalogue fields (ISIN, `known_at`, quarter and its certainty, duplicate group, kind), deck-wide statements, signature, run of row ids |
| `fact` | Every reader row in the reader's own 14 fields, `check_result`, `doubt`, `not_a_fact`, then the label columns |
| `page` | Slide headings, compressed text, who read it, why a reply was rejected |
| `read` | Once per reply: reader, model, gateway, harness, prompt fingerprint, time |
| `measure_name` | Printed name -> measure id. Replaced from the names file without touching any presentation |
| `replaced_by` | Original presentation -> the revised one, and from when (the revision's own filing time) |
| `total_check` | Empty. For the totals check (branch `deck-totals`), one row per row id and rule |
| `fact_fts`, `page_fts` | Word search, no copy of the text |

- `check_result`: `passed`, `passed second look`, `doubtful` (scan figure that disagrees with the hidden text; never
  served or searched), `unchecked` (small model).
- A deck-wide default (`deck_default`) goes only to the `hint_` columns. The same holds for every rule not proven on
  the judged rows: its label moves to the `hint_` columns (`hint_period_*`, `hint_basis`, `hint_basis_rule`,
  `hint_scope_value`, `hint_scope_name`, `hint_scope_rule`), the settled column is cleared, and `period_status` /
  `basis_status` / `scope_status` is `unsettled` (reason `unsettled rule: <rule>`). Only a `settled` label is served as confirmed. See round 6 below for separate leads.
- A percentage under a money measure has `figure_kind` `growth` or `percent` and no `measure_id`; a growth figure names
  its measure in `growth_of`. So a lookup for a level never returns it.
- `scope_value` empty means unsettled. It never means the whole company. An account line that names no part (revenue, EBITDA, PAT) under
  no results-statement heading stays empty with the reason "probably the whole company, not stated" (22 Dec: as a settled label it was
  wrong on 2 of 40 rows checked, a division and an acquired company). Since 23 Dec a company scope settles only through the
  fail-closed whole-company statement proof below; all other company claims stay hints with the same reason.

## Figures that do not stand in the slide's text

At build time each row gets `figure_seen`, comparing the numbers of its amount with the slide's own text layer
(never our OCR of the picture). No model.

| `figure_seen` | Meaning | Shown by the lookups |
|---|---|---|
| `text` | every number of the amount is printed | nothing |
| `picture` | the slide has text, a number is not in it | "read from the picture, not in the slide's text", `sure: false` |
| `no_text` | not all found and the slide has under 15 words | "slide has no text to compare with"; `check_result` and `doubt` rule as before |
| empty | no number in the amount | nothing |

An answer resting only on `picture` figures is never sure. Numbers are compared whole (12 is not in 1,123), without
sign, brackets, % or unit; any digit grouping, trailing decimal zeros, ligatures and a space or line end after a
comma or point are allowed. A number of four or more digits may also be broken by spaces. FY24 does not print 24.
The lookups also show a `reader_status` other than `printed` with its `uncertainty` text. An `estimate` whose
uncertainty speaks of a bar, axis or line, or whose figure is not in the slide's text, is shown as "read from the
height of a bar, not printed" and is never sure (the number may stand elsewhere on the slide, so `figure_seen`
alone can say `text`). Any other estimate is "marked as an estimate by the reader".

The views carry `figure_seen`, `reader_status`, `uncertainty` and `other` (cell 15, e.g. `read_by=...; agreed=...`):
a calculation leaves out rows whose `reader_status` is `estimate` (in the trial archives about 1,170 of 349,000 rows are
heights read off a chart). When `other` carries `agreed=one reader only`, `deck_ask.py` adds the note
`read by one reader, not confirmed by the second` to `reader_note` without changing `printed_sure`; old decks without
`agreed=one reader only` stay byte-identical. `_REQUIRED_VIEW` includes `other`.
Code: `deck_reader_check.figure_seen`, `deck_store.py`, `deck_ask.py`; tests: `test_deck_figure_seen.py`, `test_deck_store.py`, `test_deck_ask.py`.
A finished store built before this column (or with older view columns) is refused by a subset build and rebuilt
whole by a full build: the build writes a new `<name>.building` file with every presentation and `figure_seen`
filled, then atomically replaces the old store when complete. Until that rename the old store stays intact and is
never left with half-empty `figure_seen` rows. A hot journal left by a killed build is rolled back before the
schema is inspected, and an inspection error stops the build; it is never read as an old schema.

Proof, 23 Dec 2026, trial store of the 130 second-opinion presentations (served rows with a number, 96,226):
`text` 92.9%, `picture` 1.9%, `no_text` 5.2% (an earlier script, stricter about glued numbers, gave 91.2 / 2.8 / 5.5).
Of 40 `picture` rows (seed 20270401) checked on the slide, 38 are not in the slide's text and 2 are false marks,
both where the slide mistypes a separator ("11.515" for 11,515; "2,34" for 2.34). The check takes
about 0.01 s per presentation; the store grew 6 KB per presentation. Not measured: figures marked `text` that stand
elsewhere on the slide but not where the reader took them.

## Adding presentations

A presentation is skipped when its signature is unchanged: the code version, catalogue fields, small-model file contents
and mtimes, and every reply's record id, kind, reader, model, gateway, harness, prompt fingerprint, read time, page span
and a SHA-256 fingerprint of its parsed rows. A changed archive row or reader metadata therefore rewrites that one
presentation even under the same record id; a changed `cpu`/`ocr` file rewrites it too (its mtime is stored as `read_at`).
Otherwise its rows alone are deleted and written again in one transaction. **Nothing is ever removed by absence.**
The deck lists, catalogues and archives are read under the output lock before the store is touched; a missing list,
catalogue or archive, or a list shorter than the stored presentations, stops the build with the store untouched.
Presentations leave the store only when `--remove FILE` (a JSON list of sha256 values) names them. `--decks` is a
subset run and leaves the others alone. A shortened input never silently replaces good rows either: if a presentation
would lose replies or facts, its ISIN or its filing time against the store, the stored version is kept, the deck is
named in the result (`kept`, reason `kept, input shrank`) and recorded in `build_error`, and the command exits 1;
`--allow-shrink` is the one explicit way to accept the smaller input. A code change replaces every presentation (the reading is not repeated). A
first build is written to `<name>.building` and renamed when complete, one transaction per 1,000 presentations; later
additions are one transaction per 100. A killed or powered-off build keeps every committed block and carries on from
there on the next run, but a `.building` file is resumed only when the inputs recorded beside it
(`<name>.building.meta.json`) are the same as today's; otherwise it is set aside under another name, never deleted and
never published. Writing uses a rollback journal (it holds only the old pages a transaction changes), so a reader can
be blocked briefly while a block commits.

The build hashes its plan first, then computes each changed presentation in a child process of its own
(`--workers N` or `DECK_BUILD_WORKERS`, default CPU count capped at 8; only when at least 8 presentations need work).
One child process per presentation, not a pool of threads, so a presentation whose PDF kills the drawing program
cannot end the build: the child is marked failed, the reason is recorded in the store's `build_error` table (created
only when a failure happens) and returned in the build result, the other presentations are built, and the command
exits 1. A presentation that succeeds on a later retry has its old `build_error` row deleted. A child that cannot
start at all (`OSError`, e.g. insufficient memory) is retried and then retried with fewer workers, down to one;
only then is the presentation marked failed — the build never ends with a part-built store. Tasks and results travel
as compressed pickles over the child's stdin/stdout, not as temporary files; messages of the PDF program go to
stderr, so they cannot spoil a result. A failed schema upgrade (a deck of the older-schema store failed or shrunk; a PDF
that never could be read does not count) publishes nothing: the old store stays as it was and the `.building`
file is kept for the retry. Children only compute rows; the parent is the single writer and inserts in sorted sha256 order, so row ids
and every table are identical to a single-process build. An interruption rolls back the open transaction; committed
blocks stay. A lock file `<name>.lock` serializes builds of one output path: two builds started together run one
after the other, and the second then either adds what is missing or skips every presentation, never corrupting either
file. Reply rows are held compressed in the parent while building and unpacked per presentation in the child. Per
page the build keeps one text page (`flags=195`) for text and words; headings come from the same native
`page.get_text("dict")` extraction main uses, byte for byte. On a shared laptop, `--workers 2` or `3` keeps memory
and CPU well below the full reading's workers while producing the same rows; the worker count never changes the
output or the single writer.

The code version covers `deck_store.py`, `deck_label_evidence.py`, `deck_labels.py`, `deck_reader_check.py` and the two things the build takes
from `deck_answer_store.py` (slide heading, reply cell names). Lookup code (`deck_store_lookup.py`, the rest of
`deck_answer_store.py`) is left out, so editing it rewrites nothing.

## Speed and proof, 23 Dec 2026 (repair of the fast build)

Measured beside each other on this laptop (loaded), the original 300 presentations of the trial
(`experiments/deck_trial_20261222/all.json`, the separate 50 under `b/` excluded), six reader archives, both v3
catalogues, no names or companies file:

| Build | Wall | Store file |
|---|---:|---:|
| Main's code, one process (`main300.db`) | 519.1 s | 80,441,344 bytes |
| This branch, `--workers 3`, one child process per presentation (`fast300.db`) | 206.7 s; 300 added, 9,058 pages, 191,755 rows, no errors | 80,441,344 bytes |

- **Same rows as main, table by table:** every table and view compared row by row (191,755 facts, 9,058 pages,
  3,772 reads, 215 revision links, 126,619 `presentation_fact_all` / 125,671 `presentation_fact` rows): zero
  differences, excluding `deck.added_at` and `deck.signature`. The FTS shadow tables also matched. The three
  decks whose headings the dropped XML path changed now match main, as does the deck whose page the XML path
  could not read at all.
- **280 + 20:** first 280 in sha256 order (224.3 s), then the full 300 list (27.3 s; 280 skipped, 20 added):
  resolved by hash, every table equals main's.
- **Kill in the middle:** a fresh build killed after 25 s left no store under the output name; the `.building`
  file was intact (`integrity_check ok`, nothing committed yet: the first-build block is 1,000). Resuming the
  same build finished in 197.4 s and equals main row by row.
- **Repeated unchanged run:** all 300 skipped in 10.1 s, 0 process write bytes sampled in the parent, file
  size and mtime unchanged.

Not proven here: the 23,000-presentation scale (the earlier scale figures measured the withdrawn XML path and
are removed), a real power cut (only a killed process), physical NAND writes, peak memory, and a presentation
that actually crashes a child process (none of the 300 failed; crash isolation is covered by unit tests).
The native dictionary extraction is main's own cost; how much of the remaining time it is, separately from the
per-presentation child processes, was not isolated.

Round 3 (same day, after the second review): the reviewer's independent 60 rebuilt beside main
(`store_fast_check2/round3/`; six longest by pages, the four regression hashes, BHILSPIN, `Random(623)` fill):
main 117.6 s, this branch 52.7 s at `--workers 3`, both 18,878,464 bytes, zero row differences on every table
and view (44,522 facts, 1,924 pages, 808 reads). Process-tree write bytes sampled while running: main 19.1 MB,
this branch 23.9 MB (1.25x, was 2.34x when each child wrote its result to a temporary pickle file; tasks and
results now travel compressed over stdin/stdout, and that temporary-file traffic was the largest removable
cause). Sampled peak memory of the whole process tree was about 939 MB at three workers. The four faults from
the second review (shrunk archive/catalogue replacing stored rows, a failed upgrade publishing a partial store,
a worker that cannot start, a stale error after a successful retry) are covered by tests in
`test_deck_store.py`; still not proven: a real memory-exhaustion launch failure (injected `OSError`) and a real
crashing PDF.

## Catalogue and revised presentations

Repeat `--catalogue` for each input on every build. In `deck_store.py` the last row for a hash wins, including
for revision matching. On 22 Dec, `deck_catalogue_v2.csv` plus `trial_catalogue.csv` supplied kind and group for
346 of 350 trial decks. 314 have a quarter, 135 marked certain. 32 matched filings lack a quarter and four hashes
are absent. A revised title links only within the same ISIN, certain quarter and kind, with one preceding duplicate
group within 180 days.

`deck_store_lookup.py` distinguishes the latest filing (`live_sha`) from the latest stored filing (`evidence`).
With the original hash, before a validated revision's filing time the original answers; after it a stored
validated revision answers. A catalogue-only newer filing never replaces or hides the stored deck: its facts
keep answering and `deck_ask` replies carry the possible-revision line until the newer filing is read. A
legacy stored link to an unread newer file still reports `newer_revision_unread: true`. A direct hash filed
after the cutoff gives no evidence. The current SQL view still excludes superseded originals. For historical
calculations use `presentation_fact_all` with the filing window above. Regression tests in
`test_deck_store.py` cover both catalogue order and the cutoff.

`deck_ask_store.plan_metadata()` / `apply_metadata()` work out revision links, possible revisions,
same-deck conflicts and revised value changes once at build, or on an existing store with
`python -m reality_engine.scripts.deck_store refresh-links --db PATH [--write]` (dry run by default; writes
only the given non-live store, refusing live paths and `exam.db`). A later presentation replaces an older
one only when both decks are read and stored (a catalogue-only filing never replaces or hides anything; it
shows the possible-revision line until read), same ISIN, strictly later timestamp, same deck kind, same
period end AND length proven from title or first page, identical leftover subject words from title and
first-page headings after revision/company/date/period/closed-neutral words (the company only as its whole
name or symbol: one word of it, "Power" or "Cement", stays a subject; the periods in both titles, or else in
title and first page together, must be the same set: a shared comparative period proves nothing; every length
named - Q2, H1, 9M, quarter, year, also as 9MFY26 or QIII - must agree in the titles, in the headings, in the first page's text and in all), and, whatever the spelling, the stored figures of the newer deck must
cover every length (quarter, half, nine months, year) the older figures give for the period it reports
(`_figures_keep_their_spans`), at least 8 real printed
figures compared with at least 50% returned (dates, years, period labels, page and note numbers are not
figures), and either presentation-naming revision words (or a dated continuation/supersedes pointer plus
a revision word) in the later title/first page/exchange notice, or almost all real figures equal (>=90%
or at most 3 missing). Anything else that looks like a possible revision is only possible: >=80% slide
body alike and >=80% figures is not a link by itself, image-only decks cannot link, and `as amended` or
similar noise never counts. Consecutive corrections A->B->C keep every step with its own date. Weaker
matches are stored in `possible_revision` (both directions) and shown as the short line `another version
may have been filed on DATE`; both decks stay open with no `replaced_by`.
Replacement works figure by figure (24 Dec 2026): a figure of the older deck leaves `presentation_fact` only when a later
deck of the chain prints the same measure, basis and part for the same span (or, without a printed period, the same signed
number). Another sign, another region (`_REGION_WORDS`, also when only one side names one) or two different part names are another
figure; the measure goes by its approved id ("GNPA" is "Gross NPA"; a percentage is never an amount); a name on one side only, or a misspelt company name, is the reader's spelling and proves nothing (`_may_be_one_figure`).
Every other one stays live through the table `still_live(fact_id, until)`, so a wrong link cannot lose a figure; genuine
revisions do drop history (Prevest: revenue of 2016 and 2017). Such a row keeps `replaced_by`, and the calculator adds
`figure_only_in_the_older_version_of_a_revised_filing`. `refresh-links --write` adds the table and renews both views.
Metadata lives in `replaced_by`, `possible_revision`, `revision_change` and `deck_conflict`; question time
only reads stored rows and applies the cutoff (no page/fact derivation; `_revision_fact_notes`,
`_conflict_fact_dict`, `_FLOW_TYPES` and the duplicate period branch are gone). Replies from either filing
carry `revision_group` (latest first), `revised_from`, `replaced_by`, and detailed
`revision_value_changes`/`revision_note` (both values, slides, dates, full sha files, latest first, never
calling the older value wrong) only at changed figures; other replies/facts get one short per-deck
pointer. Same-deck printed conflicts are read from `deck_conflict` and returned with both slides/values,
filing date and `cautious: true`, on every reply route (including compact); the calculator hook in
`deck_second_order/calculate_tool.py` carries those notes and alternatives into `differences`/`say`,
showing all combinations (at most 3 alternatives plus the base result) when two operands conflict.
Details, schema fields, real-pair audit and counts: [DECK_ASK.md](DECK_ASK.md).

## Lookup

`reality_engine/scripts/deck_store.py` uses the shared slide selection in `deck_answer_store.py` (see
[DECK_READER.md](DECK_READER.md#finding-the-slide-that-answers-a-question)).
`deck_store_lookup.evidence` first resolves the filing at the requested cutoff (`as_of`, default latest): the
latest revision filed by the cutoff that is stored, otherwise the original with `newer_revision_unread: true`.
It then calls `answers.select_evidence(db, question, chosen_sha, k, facts, unified=True)` once on that hash.
Revision flags, `presentation_fact_all` rows and label reasons stay in the caller. There is no second copy of
the ranking.

`ranked_in_deck` builds a small in-memory FTS5 index of the chosen presentation alone, with the store's
tokenizer (`porter unicode61`) and the same fact and page bodies (heading, fields, decompressed page text).
Words and adjacent pairs match in that small index; the weight `log((hi - lo + 2) / matches)` and sort keys are
unchanged. Rows it cannot reconstruct (e.g. fixtures with NULL page text) fall back to the shared-index query.
This removes the dependence on unrelated presentations' posting lists that made common neighbouring word pairs
cost about 50 ms at 23,000 presentations. On a 23,000-presentation synthetic store (30-slide, 600-row selected
deck at the end) `select_evidence` averaged 5.9 ms (max 7.4 ms, 20 queries). On the 350-presentation trial
store warm `evidence` averaged 12.5 ms (median 11.5 ms) over the 100 held questions. Results are unchanged:
the new ranking matched the shared-index ranking exactly on 800 queries (600 on an earlier 350-store build,
200 on the rebuilt store; 0 differences). Lookup edits still rewrite nothing (`code_version` excludes them).

Proof, 22 Dec 2026, on the 350-presentation store built from the trial archives and both catalogues
(98,107,392 bytes, 597.7 s, 238,445 raw rows, `code_version 33f351d54d2bfe61`; deleted afterwards):

| Held set | Questions held in store | Key slide shown | Pages identical to shared `select_evidence(unified=True)` |
|---|---:|---:|---:|
| 1 | 100/100 | 100/100 | 100/100 |
| 2 (store built from `held2_run`) | 100/100 | 100/100 | 100/100 |
| 3 (store built from `held3_run`) | 100/100 | 99/100 (miss 62, the group-logo slide 5) | 100/100 |

The frozen `held_run/held.db`, `held2_run/held2.db` and `held3_run/held3.db` were read only; `deck_answer_store.evidence`
there (its existing `unified=False` mode, unchanged by this merge) also gives 100/100/99 right slides.
Its page order differs from the combined store's `unified=True` order (e.g. held question 1: 13,2,14,3,15 vs
3,15,2,13,14), since the two modes score differently by design.

## Settling an unstated basis (side DB only)

`deck_basis_match.py` matches slide figures to standalone/consolidated XBRL filings in `results_xbrl.db` and settles a
slide only on >= 2 distinct line families with >= 2 distinct matched XBRL values on the slide's latest period, with
every opposite revision clearly separated and no opposite-basis line anywhere on the slide (older periods are vetoes
only; zero figures are never evidence). It writes a side DB with tables `basis_match` and `basis_match_fact`
(`basis_source = "matched to filing"`, matched file, max matched+opposite `filing_date`, `delta_hours`), stamping only
company/blank-scope, INR, actual/adjusted, non-null-period facts of the matched period or the same table's comparative
columns, and skipping pages printing an opposite basis row. It never writes the presentation store or the frozen
lookup. On the 350 trial decks it settled 105 decks / 254 slides (60 decks had previously unstated facts settled:
1,630 matched-period-only + 806 same-table comparative) and matched the hidden printed basis on 160 of 160 decisions
(100%, Wilson 95% CI 97.7%–100%). Rules, PIT window and measured results: `docs/DECK_BASIS_MATCH.md`.

## Figures (trial archives, 350 presentations)

| Figure | First layout | Now | Frozen lookup's own side file |
|---|---:|---:|---:|
| File size | 103.6 MB | 67.7 MB | 64.0 MB |
| Bytes written to build | 145.3 MB | 90.8 MB | 76.2 MB |
| Build time | 636 s | 593 s | 327 s |

- The change between the first two: rows carry a deck number, not the 64-character hash, and need no index on it.
- Per presentation (30 pages on average): 193 KB stored, 259 KB written. **23,000 presentations: about 4.4 GB stored,
  6.0 GB written, 11 hours of one processor.** This is a floor: only about a third of trial pages had a strong-reader
  reading, and each further reading adds rows.
- A second run with nothing new: 3 seconds, 0 bytes written, all 350 skipped.

### Kill safety and writes (22 Dec, branch `deck-store-2`, 350 presentations; the table above is an earlier build)

| Case (kill after 100 committed presentations, block of 100) | Written per presentation | After the kill and rerun |
|---|---:|---|
| Clean first build, block of 1,000 | 279 KB (98 MB for a 97 MB file) | |
| First build, rerun after the kill | 345 KB | no file under the store's name until complete; integrity `ok`; 100 skipped, 250 added |
| Later addition of 200, up to the kill and after it | 294 KB before, 369 KB rerun | integrity `ok`; 250 committed at the kill; 100 skipped by the rerun were added |

- Both ends: 350 presentations, 153,138 rows served, no orphan rows. For 23,000 presentations: about 6.4 GB stored
  and written.
- Replacing a single presentation costs 3.4 MB (593 rows) to 4.6 MB (3,984 rows), 8 s: the index pages it touches are
  journalled. After a code change, build a new file.
- Not tested: a real power cut (only a killed process), and blocks of 1,000 on more than 350 presentations. The block
  is held in a 256 MB cache; a block that does not fit is written more than once.
### Repair after review, 22 Dec 2026 — returned after two attempts

The store runs `deck_label_evidence.py` once per page after candidate labels. PDF words and positions stay
in memory for one deck. Raw fields, FTS selection, reader prompt and schema are unchanged. In `fact`, read
`period_reason` and `scope_reason` for abstentions. A conflicting basis is cleared and `basis_source` starts
with `unsettled:`. The lookup in `deck_store_lookup.py` includes these reasons on returned facts. A raw period
or entity can still be present when the corresponding settled field is empty. Never sum by a raw label.

1. A small-model date must align to a unique amount and unambiguous column among spaced headers.
   Split fiscal tokens are joined. Filling a missing date also requires the metric on that line. Repeated
   amounts, misplaced callouts and conflicts can therefore cost coverage. Repeated pairs of equal date
   columns under two basis headers can identify a basis. Scans without positioned text cannot use these checks.
2. A comparison needs both endpoints. Explicit YoY or QoQ in a reader row and on the page can supply the
   previous interval from the dated current one. A corroborating pair of parenthetical dates can resolve a
   comparison. Bare changes and ambiguous CAGR anchors stay unresolved. Consecutive months on a repeated
   metric override a quarter inferred from spacing. Balance sheet half-year balances are snapshots.
3. Sibling entities or stacked series printed on the page can retain a name with kind `unknown`.
   A heading or a mix axis alone cannot prove which part owns the number. Different panels can still share a
   metric. Names and comparison signals matched across a page may come from another panel.

**Diagnostic only.** 350 trial PDFs, both catalogues, 152,286 current facts. Cached original `rows_of` results
from 44a24780, replayed each pass over PDF words and built a separate SQLite file each time. Freeze the original
40 ids below before sampling, as the reinstated headings change the population. Use Python
`random.Random(20261225).sample([i for i in sorted(current_ids) if i not in excluded], 60)`.

```
excluded = {48764,163623,203018,211521,114593,12983,130440,212169,71458,1611,230809,33,86440,35814,
96364,127290,126601,206616,85581,225113,96761,57136,182100,134310,53433,55304,190130,213230,15347,
57277,132490,219498,18464,103047,68183,134196,160107,34010,85873,49222}
```

| Same PDF sample, in draw order | Correct | Wrong | Empty despite printed support |
|---|---:|---:|---:|
| 44a24780 | 34 | 9 | 17 |
| First attempt | 33 | 8 | 19 |
| Second attempt | 42 | 2 | 16 |
| Required | | ≤3 | ≤12 |

Checked PDF text in order and rendered pages for ambiguous cases. Wrong takes precedence over missing.
An unstated dimension may be blank. A printed name with no stated category can be enough, but a missing
printed category or comparison endpoint counts empty. A bad raw association counts wrong even when its
labels look plausible. Same rows regraded after repairs, no independent acceptance claim.

- Wrong on pass two: 6 UNIONBANK p4 (1917 read from anniversary logo, unsupported), 39 ESCORTS p23
  (Construction Equipments performance attributed to the whole company).
- Empty: 1 OIL NE, 4 UNIONBANK Self Help Group, 8 BODALCHEM issuer, 10 MCX options category,
  20 SIGMA service category, 32 MOTILALOFS business, 37 BANSWRAS power panel, 38 GROWW product and
  consolidated basis, 40 ROUTE channel, 50 ACMESOLAR project SPV, 52 MINDACORP issuer, 59 CHOLAFIN
  loan segment and 60 HYUNDAI vehicle panel. 7 VERTOZ lacks the paired chart periods, 31 ANANTRAJ lacks
  launch date and 48 SIGMA lacks the CAGR interval.
- Price against 44a24780: 24,766 current rows lost at least one settled label on pass one, 23,044 on pass two.
  Overlapping pass-two losses: 12,984 end dates, 12,481 period types, 358 bases, 9,671 scope kinds
  (2,221 became unknown). Already unknown scope is not counted as settled. Recovered 280 end dates
  and 139 bases. The scope guard also drops valid qualifiers such as parenthetical subgroups.
- Both runs showed 99/100 key pages, missing question 6 as before. Second file integrity ok.
  173 tests passed across `test_deck_label_evidence.py`, `test_deck_store.py`, `test_deck_labels.py` and
  `test_deck_answer_store.py`, including forced exit, revision and edit checks. No new power-cut test.
  Temporary outputs occupied 252 MB before cleanup. No hardware write counter measurement.

Next review should examine panel boundaries and explicit table associations, including the lost scope on
CHOLAFIN p57. For raster-only charts where text positions cannot decide, the useful additional reader field
would be a **source cell locator** linking the value to its panel, row, legend and column header boxes.
The prompt remains unchanged.

### Independent review, 22 Dec 2026 — return for label repairs

From the review worktree, run `python -B -m pytest -q reality_engine/tests/test_deck_store.py reality_engine/tests/test_deck_labels.py`.
For the trial use the build above without optional names or companies, with both catalogues and the default archives.
Results below compare main 991b6844, 7511065c with catalogue support, and the review fixes. No live store was changed.

- The same 238,445 raw facts yielded 154,118 served on main. Before review fixes, 898 headings were set aside,
  0 gained, leaving 153,220 before revisions. Of those, 2,177 rows changed labels or hints (1,469 basis hints,
  556 scope values, 36 basis values, 4 natures, no period type changes). Replaying the final rules in memory
  restored 14 numeric claims (e.g. 13 facilities, 5 languages, 12L customers). Net loss 884 heading rows,
  no gains versus main. All remain in `fact` with reason `a heading, not a value`. The heading heuristic is
  incomplete by construction. The 153,234 historical rows include 878 AEGISVOPAK and 70 LEHAR originals
  excluded by the current view, leaving 152,286. Each unread replacement produced a warning only from filing.
- Final versus main, 3,252 shared rows changed at least one label, reason or hint. Overlapping counts include
  1,469 basis hints from note and word matching, 1,095 scope values from part names and company initials,
  490 period types from explicit durations and balance dates, 53 basis values from wording and 4 natures.
- Kill check before label edits used real `rows_of` output cached in RAM. With 100 per transaction, exit the
  writer via `os._exit(77)` after insert 110 of 150, repeat on addition 110 of 200. Committed 100 then 250,
  resumed to 150 then 350. Integrity ok at all four points. Exact 350 distinct hashes, zero orphan facts,
  pages or reads. Process write bytes including restarts were (25,899,562 + 19,575,164)/150 = 303,165
  and (30,180,582 + 37,386,875)/200 = 337,837 per deck. File 97,239,040 bytes. Unchanged run skipped 350.
  The edit regression skipped both fixtures on a lookup edit and replaced both on a label edit.
- `deck_answer_store.build` on the same 350 and `evidence` on the first 100 questions both showed 99 key
  slides. Both missed question 6, PDF page 26. Ordered pages identical 98/100 (lower ranks changed on 2 and 51).
  Common slide text matched after trimming trailing whitespace. Ordered common fact fields matched exactly
  on 65/100 after normalizing empty values and ignoring ids, currency and extra labels. Of 66 displaced rows,
  24 headings, 7 signatures and 6 sentences were filtered, 29 remained stored but outside the returned selection.
  The two indexes rank different corpora. The exact rank cause of each displacement was not isolated.

#### PDF check of the frozen sample

On the 7511065c labels with both catalogues, take `random.Random(20261224).sample(ids, 40)` where ids are
`SELECT fact_id FROM presentation_fact ORDER BY fact_id`. Check the original PDF page (one-based), including
chart labels, headers and notes. A blank passes when the page does not state that dimension. A named part
missing from settled scope fails even if the raw entity survives. A wrong chart association fails.
**24/40 before fixes, 28/40 on the same rows after replay, below 38.** This is a diagnostic regrade, no fresh sample.
The fixes are in `deck_labels.py` with regressions in `test_deck_labels.py`.

| Sample / fact | PDF page | Failed rule and finding |
|---|---|---|
| 2 / 163623 | OIL 21 | Portfolio vocabulary taught product for Downstream, a business vertical. |
| 3 / 203018 | TREL 14 | Small model assigned a 97 gain note to Q1FY25 profit. The bar says 5. |
| 4 / 211521 | MOTILALOFS 31 | Investment exclusion missed the Fund Based Investments business. |
| 5 / 114593 | UNIAUTO 10 | Facilities heading assigned plant. 40,000 is total capacity after installing RHINO. |
| 8 / 212169 | CENTENKA 12 | Small model lost the FY22 column above finance cost 12. |
| 9 / 71458 | UNIONBANK 10 | GNPA change lacks endpoints. 4,553 to 3,073 spans FY24 to Q1 FY27. |
| 11 / 230809 | ZEEL 5 | Small model missed the ZEE5 logo identifying the revenue scope. |
| 13 / 86440 | NAUKRI 6 | Fixed three months ended in previous year parsed as point instead of quarter. |
| 15 / 96364 | ZOTA 20 | Fixed missed standalone abbreviation in Stand Quarterly Financial Highlights. |
| 17 / 126601 | SATIN 38 | Small model lost the Q1FY22 vs Q1FY21 YoY columns for 52.7%. |
| 24 / 134310 | GMRAIRPORT 17 | Others excluded as a name despite a distinct segment in the mix legend. |
| 27 / 190130 | VISHNU 5 | Fixed four-word threshold skipping the explicit FY21 in a short revenue claim. |
| 28 / 213230 | JTLDEFENCE 3 | Company at a Glance financial panel left company scope unsettled. |
| 32 / 219498 | UCOBANK 36 | Fixed quarter to point. Agriculture loan category still missing from scope. |
| 33 / 18464 | MASFIN 20 | Fixed quarter to point. On-book slice still inherits company from Financial Performance. |
| 39 / 85873 | SHBAJRG 11 | Fixed unknown SBAL by matching all initials of Shri Bajrang Alliance Limited. |

Remaining repairs need visual and table context in `deck_store.py:259` (small-model columns),
`deck_labels.py:419` (part, panel and legend scope), and `deck_labels.py:475` (comparison endpoints).
A global keyword override would also change unrelated slides. Do not promote these rows to settled facts by default.

## Historical round 3 candidates before the final settlement check (T-258, 23 Dec 2026)

`deck_labels.py` and `deck_label_evidence.py` now carry the round-3 wrong-label fixes and the coverage rules. They are still deterministic (no model call) and keep raw reader fields untouched.

**Round 3 periods.** `1Q FY27`, `1QFY26`, `2QFY25`, `Q1 FY27` and `Q1'26` parse as quarters; `9M`/`H1` stay part-years; `YTD` with no month is left unsettled, never a full year. `=>FY29`, `FY27 & beyond`, `by FY30` and `post FY27` are open/target periods with a reason, never a plain year. Month-to-month ranges (`Jan to Mar 2020-21`, `Apr to Jun 2020-21`) parse to the quarter ending in the calendar year the months fall in inside the named financial year (`Jan to Mar 2020-21` = Jan-Mar 2021, `Apr to Jun 2020-21` = Apr-Jun 2020); a span that leaves the named FY (`Jan to Jun 2020-21`, `Oct to Jun 2020-21`) is refused with a reason. `Apr to Mar 2019-20` is the full FY. a bare month column on a P&L/cash-flow statement is a year, a monthly column with a year series is a month. A quarter/half/9M/YTD mark in the governing period, column or title that names the same fiscal year stops a full-year label. A row stated as achieved whose period ends after the presentation was filed is left unsettled (`period ends after the presentation's filing date`); rows that say target, guidance, aspiration, announced/launch/commissioning are exempt. `Cash and cash equivalents` and `(Net debt end)/ Net Cash` rows stay points; `... beginning` rows are left unsettled rather than dated at the year end. `12 months ended ...` is a year; `2025 (Sep 4th)` is a point; a two-digit span (`17-18`, `09-10`) is used only for account metrics or FY-deck series; bare account-chart years are FY only without aspiration/Jan-Dec/calendar words; a cash-flow year is never coerced to point by a balance-sheet heading.

**Non-March fiscal years.** `learn_calendar(rows, filed_year=None)` accepts a non-March filed year (a CSV row with `fy_start`/`fy_end`, a `(start, end)` pair or an end date) and wins over the slide guess, returning `fy-06`, `fy-09`, `fy-12`, etc. (March stays `fy`, calendar decks stay `cy`). Years shorter than 11 or longer than 18 months are ignored as stubs/typos. `parse_period`, `period_of`, `_two_year`, `deck_context(..., year_kind=...)` and the evidence column check follow that year end, so March is never assumed for those companies. The catalogue supplies the filed year; source list: `inputs/labels_round3/fiscal_years_not_march.csv` (29 companies after ignoring short stubs).

**Parts (scope).** First the amount must be a business quantity: page/slide/cover headings, subtitles, presentations, taglines, logos, signatures, PIN/registration numbers, serials, legends/scales, captions, callouts, map/diagram markers, award/recognition rows, descriptions and long note/bullet/paragraph text get no part and no whole company (`not a business quantity`, and their period/basis stay empty). A company's own name, initials or trade name (`tdps`, `KIMS Hospitals`) is the whole company only beside a financial or operating measure; a chart series or column is a part only with evidence of its kind on the slide or a known part in the deck (a known part token inside a series such as `Consolidated O2C` counts). Shareholder/shareholding names, customer lists, issuer brand/vertical names of an unsettled kind, generic/cut-off words (`KPI`) and chart series without kind evidence stay unsettled with a reason, and evidence no longer promotes printed sibling rows over an explicit no-part reason. Metric text is read for parts too (`Segment revenue: Zinc`, `Segment revenue - Zinc`); trial-only words (unit, bullion, real estate, pumped storage) are no longer part vocabulary; industry/market/SIAM/ACMA production data is outside the issuer. Whole-company result rows are filled only on company-level results slides with no part heading/name, no named entity and a business metric; evidence clearing on panels/legends stays.

**Tests and proof.** `reality_engine/tests/test_deck_label_round3.py` adds the round-3 wrong cases first (leading-digit quarters, YTD, open/target periods, after-filing achieved rows, net-debt end/beginning, two-year guard, aspiration/Jan-Dec, issuer short name, shareholder/customer/chart series/KPI, metric-named segment, issuer brand vertical, company-result fills, non-March fiscal years, month ranges/P&L columns, long-text nonbusiness rows) and load-bearing checks for the logo/masthead, event and market/outlook guards. See round 6 below for current settlement rules.

On the 231 HP trial presentations (7,509 pages, 211,520 raw rows; 124,101 eligible reader rows) the final rules changed 77,609 of all 211,520 rows. Among the 124,101 eligible rows 27,180 changed: period +1,223 / -5,163 / date-or-type changed 1,135; scope value gains 3,249 (2,502 company, 474 unknown, 143 geography, 75 segment, 54 product, 1 subsidiary) and losses 7,986, kind changed 5,129 (1,816 unknown->company, 986 segment->unknown, 672 segment->company, 478 company->unknown, 472 product->company); basis changed 422; nature 1,032. Eligible coverage after precision cleanup: period_end 92,265 -> 88,325 (74.35% -> 71.17%), scope 87,850 -> 83,113 (70.79% -> 66.97%), any label 110,728 -> 103,064 (89.22% -> 83.05%), all3 27,259 -> 27,405 (21.97% -> 22.08%). The fall is mostly wrong labels removed from non-business rows (3,407 eligible period losses and 5,630 eligible scope losses name `not a business quantity`), after-filing achieved rows (826), part-year marks (479), comparison endpoints (190), YTD (86), open/target periods (85), opening balances (64), and chart-series/shareholder/customer/generic/cut-off names; unchanged settled values are left alone. Fresh proof on 10 presentations not used before (4,390 shared eligible rows): 60 changed + 100 unchanged rows, seed 20271102, truth written from the slide page text/geometry before labels were opened. **First run before repairs: 75 wrong rows on main, 60 on the patch** (fails `<=2`). **After repairs, same 160 rows: 2 wrong rows (period 1, scope 1)** — one is a truth-sheet slip (`Q2-22` written as Q1; the label ends Sep-2021), the other an old trade name (`ATFL`) left as an unsettled part instead of company; 99 of the 160 rows changed vs main and 34 stated labels stayed blank (changed group 1 wrong, unchanged group 1 wrong; main 75 wrong). Full rows: `out/labels_round3/truth.csv`, `sample_judged.csv`, `score_first.txt`, `score_final.txt`, `counts_by_change.json`.

## Round 5 baseline (T-258, 23 Dec 2026)

`deck_store.py` passes the catalogue fiscal year, slide calendar evidence and the presentation's part names to
`deck_labels.py` and `deck_label_evidence.py`. The final check runs after PDF reconciliation. Raw readings stay intact.
Use settled columns for filters and comparisons. A settled end alone does **not** establish a duration or permit
adding amounts across periods. Hints keep their value and source for inspection.

- A start requires a named flow (revenue, sales, income, expense, profit, EBITDA, PAT, cash flow, capex spent,
  volume sold or produced, order intake, disbursement or dividend). Percentages, counts and point words block it.
  The end remains with reason `point or unknown`. Keep `point` only where the observation was identified as a point.
  A comparison loses the base start too. Growth "since" a year gives only a base, so the current period stays empty.
- By, till, target for, roadmaps and E/P years give an end with reason `deadline` when the calendar is known.
  A bare quarter or year needs an unambiguous FY or CY marker on the same slide. The deck calendar alone can
  supply a hint. Explicit Fiscal years use the filed year end. Explicit CY quarters use December.
- `printed_rows` and `column_series` need the same normalised name on two **other** pages in this presentation.
  Count checked numeric business figures under segment, product, plant or geography headings. Ignore repeated
  cells on one slide, people, experience, holders, customers, cohorts and external market categories.

### Development replay

Compared round 4 (`d38b6faa` plus main's catalogue plumbing) to round 5 on the same 620 rows. Includes both random
and changed groups of labels3_judged (160), HP truth/sample_judged (160), labels_scratch (140) and labels4_judged
(160). The HP files describe the same rows. In-memory replay used deck context and reconciled the sampled pages.
For 16 HP rows from `5102f856`, reader replies were missing. Reconstructed only the fields saved in the judged CSV
and used the original PDF, so cross-page support there is incomplete. These are development results. A fresh
independent sample still decides acceptance.

| Wrong settled per 100 rows | Round 4 | Round 5 |
|---|---:|---:|
| Period | 1.77 (11) | 0.32 (2) |
| Basis | 0 (0) | 0 (0) |
| Part or company | 0.65 (4) | 0.16 (1) |
| Any | 2.42 (15) | 0.48 (3) |

| Settled rule | Before right / wrong | After right / wrong |
|---|---:|---:|
| row_period | 336 / 9 | 330 / 2 |
| snapshot_point | 39 / 2 | 41 / 0 |
| balance_sheet_point | 16 / 0 | 16 / 0 |
| month_column | 13 / 0 | 13 / 0 |
| row_basis | 153 / 0 | 153 / 0 |
| row_company_name | 121 / 1 | 121 / 1 |
| row_issuer_name | 25 / 0 | 25 / 0 |
| statement_company | 53 / 0 | 53 / 0 |
| results_slide_company | 18 / 0 | 18 / 0 |
| slide_heading_part | 2 / 0 | 2 / 0 |
| printed_rows | 26 / 2 | 1 / 0 |
| column_series | 17 / 1 | 0 / 0 |
| bare_year_fy, table_heading_basis | 0 / 0 | 0 / 0 |

Rules outside the table were hints in round 5. The previous eligibility check was 95% right on at least 10 judged rows,
with manual trial checks for rare rules. Sparse counts here cannot establish precision independently.
Round 4's reviewer credits a correct end with no unsupported start or type. Applying that standard to all sets,
the remaining misses are the SAIL company/segment, HP's Q2-22 date and a by-FY27 deadline marked unsettled
in the old key. The older labels3 and HP checks also require a matching duration or type.
They flag 101 additional fields across 100 more rows, giving 103 wrong rows with those legacy checks. No frozen keys were changed.
The 40 supplementary round-4 rows were checked against their truth strings, including the acquisition cash
and deferred-tax benefit wrongly called snapshots. Both now carry only an end.

Settled starts fell from 329 to 110. Rows missing at least one stated field rose from 238 to 275. Missing periods rose from 65 to 79 and missing
parts from 190 to 226. Missing bases stayed at 3. On the prior 120 random rows, wrong rows fell from 10 to 0
and rows with omissions rose from 48 to 54.

### Non-March check

Only three eligible presentations were present among 476 distinct trial archive document hashes. Matched by
ISIN and filing year to `deck_catalogue_v2_years.csv` as these three hashes were outside the catalogue. Four
Ambuja decks were already on March years. Checked 40 numeric rows by eye against the originals, sampling
within each page with seed 1223. All 14 settled dates matched. The other 26 were hints.

| December issuer | PDF pages | Rows | Settled dates | Date hints |
|---|---|---:|---:|---:|
| Schaeffler India | 16, 17 | 9 + 5 | 14 | 0 |
| R Systems International | 6, 13 | 7 + 7 | 0 | 14 |
| Sanofi India | 10, 11 | 8 + 4 | 0 | 12 |

That check fell two decks short of five. The next review supplied 30 additional December rows. June has synthetic tests only.
`test_deck_label_round5.py` exercises the boundaries through `rows_of`. The earlier fixtures in
`test_deck_label_round4.py` and `test_deck_label_evidence.py` now distinguish a hint from a settled part and use
a named flow to check monthly cadence.


## Current settlement rules, round 6 (23 Dec 2026)

A settled label confirms only the field it describes. A settled end date with `period_reason = point or unknown`
matches that end date. It does not prove a period length. Except for recognised balances on a date, the figure
carries `cautious: true` and `length of the period not proven`. Never infer a full quarter or year from it.
Hints are separate `unconfirmed` leads. Never rank them with settled matches, sum them or use them in comparisons.
`printed_sure` describes transcription only.

A bare month-end column (`Sep-25`, `30.09.2025`) in a flow table keeps its end date and has no length, even where
the page title names that month: the column may be a half-year cash flow, not a year (Jain, 25 Dec;
`tests/test_deck_period_bare_month.py`). Stores built before the round 4 and 5 proofs (dev60 of 23 Dec, exam2 of
24 Dec 08:36) still hold such columns as `year` or `quarter` through `month_column` and must be rebuilt. The
calculator still returns a value across two such columns, naming `period_length_not_proven` in `not_proven` only.

`deck_labels.py` and `deck_label_evidence.py` apply three further restrictions after the round 5 checks.

- `row_company_name` and `row_issuer_name` give hints, except that a row on a proven whole-company statement
  (P&L, balance sheet or cash-flow) is upgraded to `statement_company`. All other whole-company candidates need the same proof;
  "company-level financial results" wording and segment-table totals are no longer enough.
- `table_heading_basis` needs a numeric money amount from the statement measure list. Notes, dates,
  standards, ratios and percentages fail this check.
- `row_period` gives a hint for external market or sector figures and when slide text limits the period,
  including acquisition dates, a single month, annualisation or exclusions until a date. A limiting
  footnote can withhold dates for the whole slide, even for other series.

### Development checks

No wrong settled fields remained on labels4 plus labels5 (0/310, limit 1.5 per 100). This includes the
40 supplementary changed rows and 30 December-year rows. The two March random samples alone scored 0/240.
Replayed labels4 through the store on the sampled pages. For labels5 applied the restrictions to the
reviewer's saved labels, row fields and slide text. The original PDFs for that review were no longer in its
folder. All seven reviewed errors became hints. This also removed 39 previously correct part labels and two
correct period labels in that sample. The independent fresh check is still pending.

Across all 770 development rows, the end-only convention above gives 1 wrong settled field, a by-FY27
deadline that the HP key marks unsettled. The older strict duration checks flag 82 additional rows, or 83/770
in all. On the earlier 620, rows missing a stated field rose from 275 to 467. The same 16 reconstructed HP
rows described in round 5 are included. No frozen key changed.

`test_deck_label_round6.py` covers the restrictions, conflicting filters, exact ends and separate hint results.
`test_deck_label_round4.py` now checks the demoted names. See [DECK_ASK.md](DECK_ASK.md) for retrieval.

### Whole-company statement scope proof (23 Dec, review repair 4)

The proof is fail-closed and stands on the row's own table. `deck_labels.py` (`whole_company_statement_proof`,
`_known_account_label_ok`, `_table_layout_evidence`) checks the slide title, table heading and the reader's
location tail separately; markers are validated, never dropped before the check. `deck_label_evidence.py`
`reconcile` accepts `page_text` and passes it into the proof, and `deck_store.py` `rows_of` supplies the
stored page text from the deck's pages.

The proof settles `scope = company` only when all of these hold:

1. **Nothing is thrown away before the check.** Every word in any script from the slide title, table heading,
   location tail, row, column, series, qualifiers, entity, scope name, period and basis is checked. Only the
   short layout-marker set (`row`, `rows`, `column`, `columns`, `col`, `cols`, `cell`, `cells`, `section`,
   `sections`) may enter `ignored`; any other word in any script blocks the claim and is named in
   `word_reason`. Text after `Right table,`, non-Latin words (Devanagari and other scripts), `From
   Discontinued Operations`, and names outside the measure list no longer disappear. Written forms such as
   `P&L`, `W-I-P`, `y-o-y`, `q-o-q` and `h-o-h` are joined; single-letter formula notation is tagged as a
   checked token allowed only in account labels, never silently erased. Dates are full-token matches only:
   exact month names and usual abbreviations (`jan`…`dec`, including `sep`/`sept`), `FY`/`CY`, `Q`/`H` and
   `9M` forms and plain years; brand-like mixes (`Novartis2024`, `Decor25`, `Mayur25`, `Junior25`, `H2O`,
   `3M`) are unknown words, never dates. Tests inject every month abbreviation with random letter endings,
   plus Latin and Hindi words, into the title, sub-title, column, row, series and qualifiers.
2. **Every line matches a known account label as a whole.** `_statement_line_metric_reason` and
   `_known_account_label_ok` require the whole row label to be a known account label after only the written
   forms and account vocabulary are accepted. `Cement depreciation`, `Zenith staff cost`, attached names
   (`CementRevenue`, `PATEurope`) and other unnamed lines leave that line not proved. Part words
   (`discontinued`, `discontinuing`, `associate(s)`, `joint venture`/`JV`, `minority`, `excl`/`excluding`/
   `ex`, `share of`, `segment`, `subsidiary`, `other(s)`, `sub`, and the earlier part vocabulary) block in
   the title, table heading, region tail, row fields and account lines. One written list of whole-line
   exceptions (`Share of profit of associates`, `Minority Interest`, `EBITDA excluding Other Income`,
   `Other Income`, `Other Expenses`, `Total Other Income`, standard Other/PP&E balance-sheet and
   comprehensive-income lines) allows the exact whole line only, ignoring list numbering, `Add:`/`Less:`
   sign prefixes, footnote/formula marks and treating `&`/`+` as `and`; adding extra words still blocks.
   `PAT from continuing operations` keeps its line name and is not counted as plain PAT (never a core/neutral
   PAT line); `Other`, `Others` and `sub` block outside those exceptions. `Main`, `top` and `Total` stay
   neutral; bare footnote marks (`* † # ^ (1) ® ™`) and `&`/`+` joiners are neutral but stay in the shown
   label, and both words joined by `&`/`+` are checked. A neutral Highlights / Performance / Key / Annexure /
   Parameters table also requires every label in the table to be known.
3. **Neutral `Highlights`, `Performance`, `Key`, `Annexure` and `Parameters` only on a real table.** The
   title or table heading must name an explicit Consolidated or Standalone basis, the table must belong to
   one issuer, carry matching numeric core rows (revenue/total income, EBITDA or operating profit/EBIT, and
   PAT/net profit), have all labels known, be part-free, and be a numeric table rather than a chart or
   banner. Direct chart/banner words in the heading, region, evidence or qualifiers block; `page_text` is
   also checked for label-before-value row order and table structure, rejecting chart-only tick layouts. A
   bare `Profit & Loss Statement` or `Consolidated Financial Highlights` fails without these conditions.

`deck_label_evidence.reconcile` computes the proof per table-heading group after the per-row labels and
printed-row promotion, then `deck_labels.apply_rule_gate` verifies every row: a company claim on a proven
statement is upgraded to `scope_rule = statement_company`, `scope_status = settled` (row `company`/issuer
names included) only if the row reads like an account line; every other company claim is demoted to the
`hint_scope_*` columns with its reason. Known part indicators and learned parts still veto. `deck_store.rows_of`
passes the deck's learned parts, company name, symbol and stored page text into `reconcile`.

Tests: `reality_engine/tests/test_deck_whole_company_scope.py` has 308 tests: every row of the review table
(subsidiary under group title, subsidiary's own P&L, side-by-side entities, geography/business, excluding,
pro forma, division-like name, business/arm, segment metric lines) with a valid twin beside each; the time
rule 1 injection matrix (Latin and Hindi across title, sub-title, row, column, series, qualifiers; layout-only
`ignored`; formula notation; exact month abbreviations and dates, and brand-like words); rule 2 whole-line
label negatives and numbered/prefix exception positives; rule 3/4 neutral valid core tables (including
operating profit/EBIT and operating EBITDA), missing basis/core/label/issuer/part cases, chart/banner markers
and `page_text` chart-vs-table structure, footnote marks and `&`/`+`; balance-sheet and cash-flow positives
(including IndAS); and the per-table mixed page. `test_deck_ask_fix6.py` keeps one mixed company+segment
page test. `test_deck_label_round4.py`, `round5`, `round6`, `test_deck_ask_fix5.py` and `test_deck_ask_fix6.py` pass.
All 46 `test_deck*` test files pass in 3 parallel parts: 569 + 206 + 368 = 1,143 passed, 0 failed.

300 trial deck measurement (outside git, `D:/RealityEngine/experiments/pnl_scope_fix4_20261223/`; the 300
fresh `all.json` SHAs, never `exam.db`): 300 decks, 0 errors, 7,327 slides with facts, 169,142 rows. Settled
company rows: main 10,563, 620ffe357 10,107, new 9,960. Against main: 3,246 rows on 151 slides lose company
scope, 2,643 rows on 45 slides gain it. Against 620ffe357: 175 rows on 26 slides lose it, 28 rows on 4 slides
gain it (all 4 gained slides are numbered list lines such as `b) Other equity` now matching the written
exceptions; 0 neutral-gain slides in the trial). The 4 gained slides (fewer than 40, so all taken; seed
`20291224` recorded) were checked on page pictures under `pictures_final/`: two Fermenta Biotech balance
sheets (standalone and consolidated), OK Play's historical consolidated balance sheet and Puravankara's
consolidated P&L. All 4 are whole-company tables on the issuer; 0 wrong, 0 parts found (0 allowed), no charts
or banners. Manifest and verdicts: `sample_4.json`.

## Period length from the slide's own label (24 Dec)

Read in `deck_labels.py` (`_length_proof`, `_point_proof`, `_limit_duration`) and `deck_label_evidence.py`
(`_title_only`); tests `test_deck_period_length.py`, `test_deck_period_round4.py`, `test_deck_period_round5.py`.

- **Words.** "nine month(s)", "9 months", "six months", "half year", "twelve months" and "(Qn)" or "Qn" beside a year give the length. Without a year beside them they change nothing. Two printed endpoints ("Jan-Mar 2025", "Apr'24 to Mar'25", "01.04.2024 to 31.03.2025") are read first; when days are printed they are a full period only from day 1 to the last day of the month (else the printed start/end days are kept, never a quarter), and impossible days or months are refused. A label naming two lengths ("Quarter and Year Ended", "Q4 & FY 25") or "Q1-Q4 YTD" is not settled.
- **One gate (round 4).** Only two proofs make a length or a point sure; whatever an earlier step inferred is dropped.
  - *Length:* the figure's own `period` or `series` label states the duration (words, codes or both endpoints) for the held end date, AND the whole cleaned measure label is in `FLOW_MEASURES` (closed list; margins, growth and per-unit values of a listed flow count). A bare month, date or year is never a length (no 12-month default on any statement).
  - *Point:* the whole label is in the closed list `_BALANCE_LABEL`, a printed date gives the end date, and there is no cash-flow, movement or adjustment context. In a cash-flow statement only closing cash is a point; "changes in", increase / decrease, proceeds and repayments never are.
  - Everything else keeps `period_end` and the printed label with a reason, usually `at_the_date_or_over_the_period_not_proven`; lookups still find it by date and serve it "not confirmed". The calculator does not restore a length from the label.
- **Title-only.** `period_source` is the reader's claim. A length is sure only with a local proof at the figure: the period on its own line or right beside it, its own column or row header (a period-only label aligned over/below the column), the title of the same chart panel or table (above, spanning the figure, naming its measure or a panel word), or a printed QoQ/YoY variation column whose header row also prints the period; the slide title, footer, footnote and neighbouring panel headings never prove. Without local proof the reason is "period not from the row's own label". Pages with no text layer (image-only scans), amounts absent from the text layer and multi-word split column headers fail closed to uncertain.
- **Not one statement.** Notes, footnotes, events (bonus issue, split, record date), bridge and walk charts, Price/Mix bars and labels holding two statements are uncertain: "note, event, bridge or more than one statement".
- **Comparison base (round 6).** In this order: (1) the row's own label, series, measure or column header names two periods: the earlier is `period_base` (the second name in the usual "A vs B"), and it beats any QoQ/YoY heading, which some slides print over year-on-year figures; (2) one period named and current / earlier of the same row equals the printed percent change: that earlier period (`"reading": "arithmetic"`); (3) a printed QoQ/Q-o-Q/QnQ (quarter before) or YoY (year before) heading (`"reading": "heading", "sure": false`); (4) otherwise empty. No calculator operation reads `period_base`; it only appears in provenance output. A month before a year range ("Feb 2020-21", `deck_labels.periods`) belongs to the April-March year: January to March take the second year; this holds also when the deck writes CY somewhere else (Pricol, 12 facts, 25 Dec 2026). A month range ("Jan - Mar 2020-21") and a percentage ("Jan 2020 - 21%") are left alone.
- **Removed (round 4):** the statement-title route (any line in a P&L or cash-flow table counted as a flow), the balance-sheet-title route for off-list points, the "added / opened / signed" suffix rule, the fiscal-year-end `flow_duration` rule, the 12-month default for a bare month, and "keep the start if the metric looks like a flow". Off the flow list because they are not flows in every reading: orders, raw material, investment in non current investments, current tax, deferred tax, tax, taxes, interest, dividend, dividend per share, capex, capital expenditure, unrealised fx gains and losses, sales, sales and marketing, selling and marketing, technology and content, general and administration, g and a, sg and a, production.
- **Summable.** `labels.is_summable` is false for ratios, margins, per-unit values, rates and shares: the length holds, but `calculate subtract_subperiod` refuses them (`subtract_subperiod_requires_summable_amounts`). No stored column.
- **Measured (227 trial presentations).** Sure facts: main 27,681, round 3 47,050, round 4 39,669 (30,733 lengths, 8,936 points), round 5 39,106 (30,170 lengths, 8,936 points). Round 5 changed 9,342 facts vs round 4: 3,754 title-only length demotions, 3,001 restorations (2,988 title-only, 13 comparison endpoints), 2,490 comparison bases cleared (2,352 neither printed, 138 label-only qualifier not on the page), 19 QoQ bases corrected (10 PREVEST p10 rows), 37 date-range facts (27 printed-day/month ranges keep printed days, 10 spans over 24 months refused) and 41 other comparison/future changes; full samples in `tmp_review/period_fix5/`.
- **AUM.** Every spelling (AUM, AAUM, QAAUM, MAAUM, assets under management) stays uncertain: closing or average is not printed.
- **Counts at a date.** Headcount, stores, rooms, customers, capacity and other stocks are not listed flows or balances, so they stay unproven.
- **Targets, guidance, timeline and future dates.** Target, guidance, outlook, aspiration, projected, forecast, estimate, expected, proposed, planned ("we plan", "plans to"; not "benefit plans"), and BE or RE beside a year, in the label, column, heading or region, give "target or guidance, not a reported period". Timeline, milestone, commissioning, journey and start-period words give "timeline event, not a reporting period". Future starts give "future date, not a reported period", as does any period ending after the presentation was filed. "FY27 P" / "FY28 E" stay deadline. "Nine months" beside quarter or year makes a two-length label, which is not settled.
- **Event years.** A bare year beside founded, launched or commissioned gets `period_reason = event year, not a reporting period`.
- **Presentation quarter.** When the title does not state it, the store takes the latest quarter column (3 or more sure facts, ended before filing); `quarter_source` reads `slides`, or `slides; filing_date gave Q2FY25` when they disagree. `quarter_certain` is left as it was.
- **Company year end.** `deck_store build` applies the filed years of `results_xbrl.db` (`--results`, default the file beside `--companies`) over the catalogue's `fiscal_calendar`, which is only a guess from titles and defaults to March (Castrol India is January-December). A company with no filed year keeps the catalogue's value and is unproved.

## Text chunks for embedding (23 Dec)

Chunks (round 2, 23 Dec): `document_parser.chunk_text` never decodes token ids for chunk text (an uncased
tokenizer's decode lower-cases and re-spaces); the tokenizer only counts window lengths, and the special
tokens ([CLS]/[SEP]) are **budgeted inside** the window (last round: 510 content tokens + 2 specials = 512,
with a verify-and-shrink pass so every encoded chunk fits the embedder's limit, overlap kept). Each body is a slice of the cleaned
original by source offsets (`DocumentChunk.char_start`/`char_end`), with every boundary extended past
combining marks — BGE offsets really do end before them (verified on the real tokenizer: a Hindi sentence's
last offset ends at char 85 of 87, a Tamil word's at 4 of 5) — and the final boundary pinned to the true end
of the text. Without offsets, word-prefix counting is the fallback, and long text without spaces re-bisects
over grapheme-cluster ends instead of collapsing to one chunk. `load_deck_chunks.chunk_deck` maps chunks to
pages from those offsets, not by searching for the body (repeated page text mapped every window to page 1).
Tests: `test_document_parser_chunk_slice.py` (fake lower-casing tokenizers with/without offsets, combining
marks, unspaced text, special tokens) and `test_deck_chunk_load.py`, all passing with and without the local
BGE tokenizer injected from the main folder's models.

Honest position on the stored lower-case chunks: live `document_chunks` has 2,939,096 rows; a 300-row random
probe (23 Dec, read-only) again found 184 bodies (61%) with no uppercase letter. That share in the stored
bodies is real, but attributing it to the old decode is **not verified against source text**: the source PDFs
named by `raw_documents.local_file_path` are absent on this PC (0 of 6,000 sampled chunk files found under
either pdfs root; both trees are empty directory skeletons). The mechanism is proven (the real uncased
tokenizer's decode lower-cases; checked directly), and the chunker no longer decodes, so a rebuild re-slices
from source. No live rows were changed.

Lost minus signs: the automatic marks were right in 1 of 30 cases and are not merged; held-back pages are read again by
the reader and never released by a rule (3 of 224 would have been freed). The code stays on branch `signs` (ee7f8947a).
