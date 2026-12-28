# Asking the presentation store (model tools)

`reality_engine/scripts/deck_ask.py` gives a model seven small typed JSON tools over the main presentation store — the single tool set, with no second search or reader. The original six tools take typed inputs. The seventh, `retrieve`, accepts one plain financial question and returns the two cited facts to pass to `calculate`. The first four tools find and show slides; the fifth, `calculate`, does deterministic second-order arithmetic over the facts `read_slides` emitted (its engine is `reality_engine/scripts/deck_second_order/calculate_tool.py`); the sixth, `track_targets`, tracks stated targets and forward-looking disclosures chronologically across presentations without a separate target store (engine: `reality_engine/scripts/deck_targets_track.py`). CLI:

```
python -m reality_engine.scripts.deck_ask TOOL '{"json": ...}'
python -B -m reality_engine.scripts.deck_ask calculate -   # JSON on stdin (PowerShell-safe)
python -B -m reality_engine.scripts.deck_ask read_slides @args.json --trace-log trace.jsonl --question-id D001
```

The JSON argument may be `-` (stdin) or `@file` so Windows PowerShell never mangles it. Optional
`--trace-log PATH` / `--question-id QID` flags (or `DECK_ASK_TRACE_LOG` / `DECK_ASK_QUESTION_ID` env
vars) append `{ts, question_id, tool, elapsed_ms, output_bytes, est_tokens}` JSONL per call, so bytes
and tokens per question are measured accurately.

Set `DECK_STORE` to the store file (default: `out/decks.db` in the worktree/current folder). `db` may also be passed in the JSON. Every tool returns compact JSON with `found` and, when nothing is found, a plain `message` starting `not found: ...`. All tools read the store read-only and never let a presentation known after `as_of` in.
Every reply is bounded to about 6,000 tokens; every cut says how many exist, how many are shown and how to get the rest (`shown`, `total`, `remaining`, a continuation argument). The date limit is applied first; counts come before slicing and do not change with limit or offset. Reported counts include `presentations_total`/`presentations_shown`, `hits_total`/`hits_shown`, `facts_total`/`facts_shown`, `slides_total`/`slides_shown`, `candidates_total`/`candidates_shown`, `did_you_mean_total`, `nearest_total`/`speaking_total`, `held_total` and `found_on_slides_total`.

## Periods and the company calendar

`period` is typed and mapped by dates from the store's catalogue quarter and the company's own year end,
never from a parser that assumes March. Accepted forms: `Q1FY27`, `Q3CY25`, `Q3 CY25`, `H1FY26`,
`9MFY26`, `FY26`, `CY25`, `quarter ended Sep 30, 2025` (also half/year/nine months ended a date),
`Mar'24`, compound `Q4 & FY24`, and `YYYY-MM-DD`. A bare `Q1`, `1Q`, `H1`, `1H` or an unmappable form is
refused with `ValueError` naming the input and the accepted forms (CLI exit 2, `error`, never `not found`).
Dates in `as_of`, `from`, `to` are compared with their time zone.

A company whose year does not end in March gets `year_end` and `period_note` in replies, e.g.
`"year_end": "Dec", "period_note": "FY24 = Jan-Dec 2024"`. A store quarter keeps its catalogue calendar and
certainty (`period_certain: false` when the catalogue marks it uncertain). New stores label fiscal years from
the catalogue `fiscal_calendar`. When an older store holds a March-style end that contradicts a non-March
company (`"FY 2025"` stored ending 2025-03-31 for a December year), the date is withheld: the fact is shown
as printed with `date_not_settled: true` and a `period_note` starting `date not settled`, no `period_end`,
and both `FY25` and `CY25` filters show it with that note. A date printed on the slide itself (a month or
date in the row text) is never overridden.

## Companies and names

`find_company` searches companies with presentations held; two different ISINs with the same name are
separate candidates, never merged (entries merge only on proven ISIN identity). Exact symbol, ISIN, name,
former symbol, former name, short name and exchange name match a company; British/American spelling variants
and all words of a name also match. An exact symbol does not hide another company (other ISIN) whose name
holds the same words: both are returned and `list_slides`/`search_slides` refuse as ambiguous until one is
chosen (an ISIN, or a full exact name only one company has, still opens directly). Words compare equal after
lower case and punctuation with British/American spelling variants (and the matching plural s/ies forms)
only; repeated letters are never collapsed. A misspelling or near spelling never opens a company:
`find_company`, `list_slides` and `search_slides` return `found: false` with `did_you_mean` suggestions
(identity only, no presentations or slides); pass an explicit suggestion to open it. Name changes after
`as_of` are not shown or matched. Results page with `offset` and `limit`: `candidates_truncated` gives
`remaining`, `next_offset` and `how`.

`identity_db` points at the identity DuckDB (default: `D:/RealityEngine/research/identity/identity.duckdb`). The tools read it read-only: `security_name(security_id, attr, value, valid_from, valid_to, exchange, source)` with its real columns and dates, mapping `security_id` to ISIN through dated `security_isin_observed` (and `attr = 'isin'` rows).
Names (`attr = 'name'`) and symbols (`attr = 'nse_symbol'`) count for their own validity windows; ended names are shown in `former_names` and former symbols in `former_symbols`. Without a readable identity file the tools still work and return `former_names_searched: false` with `former_names_note` saying former names were not searched.

## Facts as printed and trust fields

Every fact is shown as the slide prints it: `metric` (label), `amount` (number), `unit` and `currency` where
present, plus its store `fact_id` (pass it straight into `calculate` inputs). A derived `measure_kind`
(`amount`/`percent`/`growth`/`margin`/`per_share`/`quantity`) is added by
`reality_engine/scripts/deck_second_order/measures.py` `classify_measure_kind` purely so kinds are never
mixed; the printed metric/unit/currency stay exactly as read. Each returned fact also carries `say`: a
ready phrase built only from that fact's stored amount, currency and unit (`INR 1,317 Mn`, `₹32.75 per
share`, `15.1%`); see "Ready figure strings" below.
`scope` is `company`, the named part (with `part` and `scope_kind`), or `not stated` (with `scope_reason`). `period` carries its own `period_source` (`row`, `column`, `table heading`, `slide heading`, `sentence`, `deck_default`); `period_len`, `basis`, `nature`, `period_reason` and `presentation_period` (a comparative figure shows both periods) are shown where known.

Every fact and nearest offer carries the store view's `figure_seen`, `reader_status`, `uncertainty` and
`printed_sure`. `printed_sure` speaks only of the transcription, never of the choice of measure, part or
period: it is true only when the figure is **(printed, seen in the slide's text, no uncertainty)**,
(`reader_status == "printed"`, `figure_seen == "text"`, `uncertainty == ""`). Otherwise `printed_sure` is
false with `printed_sure_reason` naming every failed condition; an unseen figure says it was "not found in
the slide's text" (never claims the slide has no text). An estimate read from a chart height
(`reader_status == "estimate"` with bar/axis wording or not printed) is also `chart_read: true` with
`reader_note: "read from the height of a bar, not printed"`.

## Tools

1. **`find_company`** `{"text","as_of"?,"identity_db"?,"offset"?,"limit"?}` — candidates with `company`,
   `symbol`, `isin`, `former_names`, `short_names`, `matched`, `year_end`/`period_note` where non-March,
   `former_names_searched`, and `presentations` held (`sha256`, `date`, `period`, `period_certain`, `read`).
   `candidates_total`, `candidates_shown` and offset continuation are always reported. A misspelling returns
   `did_you_mean` with `found: false` and no presentations. When no company matches, returns companies
   whose slides carry the word, marked `matched: "found on slides, not a company name"` (`on_slides_only:
   true`, `found_on_slides`, up to 10 pages with `found_on_slides_total`/`found_on_slides_truncated`); this
   fallback searches the cutoff-filtered top 300 slide pages (`brand_slide_pages_capped` when hit) and pages
   candidates with `offset`/`limit`.
2. **`list_slides`** `{"company","presentation"?,"period"?,"from"?,"to"?,"as_of"?,"slide_from"?}` — table
   of contents of one presentation. `presentation` accepts only a hex sha256 prefix of 8 to 64 characters;
   `as_of` filters before any ambiguity/candidate list. `slide_from` (or `offset`) continues a truncated
   list. Returns `sha256`, `date`, `period`, `period_certain`, `read`, `slides_total`, `slides_shown` and
   slides (`slide`, short `heading`, `hint`, `read`). No match for the period/range lists `held` with
   `held_total`, `held_shown` and `held_truncated`.
3. **`search_slides`** `{"company"?,"words":[...],"period"?,"from"?,"to"?,"as_of"?,"limit"?,"offset"?,
   "presentation_offset"?,"basis"?,"part"?,"nature"?}` — main slide ranking for the words supplied. FTS text is
   literal: each word is a quoted phrase after normalization, never FTS operators or wildcards. Words that
   are empty after cleaning or only operators (`OR`, `AND`, `NOT`, `NEAR`, quotes, `*`, `%`) are refused
   (`refused: true`, CLI exit 2). Optional `nature` filters `fact.nature` against the allowlist
   `("actual", "adjusted", "guidance", "projection")` (single string or list; invalid values raise `ValueError`,
   CLI exit 2; `None` keeps all rows). Up to 8 presentations are searched at a time; `presentation_offset` pages
   them; `presentations_total`/`presentations_shown` and `presentations_truncated` always say how many
   exist. When a period is asked, later presentations whose slides carry that period's figure are also
   searched and returned with their own date; if no presentation has that own period, `period_not_held`
   lists `nearest` and `speaking` with `nearest_total`/`nearest_shown`/`nearest_truncated` and
   `speaking_total`/`speaking_shown`/`speaking_truncated`. The whole match pool of the searched
   presentations is counted and ranked before paging: `offset` pages hits; `hits_total`/`hits_shown`/
   `hits_truncated` say how many and `next_offset`, and `hits_total` does not change with limit or offset.
   The internal FTS row limit (500 per table) is applied after the date cut-off and reported as
   `fts_limit_reached` when hit. Hits have `sha256`, `slide`, `date`, `period`, `heading`, `read`,
   `matched`, `snippet`; `weak` is true when none of the words is on a returned slide. Basis/part filters
   return `found: false` with `nearest_other` marked `another_basis`/`another_part`. When nothing is found,
   unread/refused slides among the searched presentations are named before "no facts".
4. **`read_slides`** `{"sha256","slides":[...],"as_of"?,"period"?,"basis"?,"part"?,"nature"?,"text_from"?,
   "fact_from"?,"compact"?,"words"?,"text_max_chars"?,"basis_db"?}` — all facts and page text of those slides. `sha256` must be 8 to 64 hex characters;
   `as_of` filters before any ambiguity and candidate list. Optional `nature` filters `fact.nature` against
   `("actual", "adjusted", "guidance", "projection")` (marking non-matching rows `another_nature` in `nearest`
   and reporting `nature_filter` when active). Repeated slide numbers are removed once
   (`duplicate_slides_removed`). Facts are as printed above (each with `fact_id`); filters return `found: false` with `nearest`
   marked `another_basis`/`another_part`, each offer showing its own `period` and `presentation_period`.
   `facts_total`/`facts_shown` are reported; `fact_from` continues a slide's fact list and `facts_truncated`
   gives `next_fact_from`. Page text is bounded; `text_truncated` gives `text_remaining_chars`,
   `text_next_from` and `text_how`; `text_from` returns the rest. Unread, refused or read-but-empty slides
   are named before any no-facts message (`unread_slides`, `refused_slides`, `partly_read_slides`). A slide
   with no dated fact for an asked period is `no_period_slide`. Invalid inputs are refused (`invalid_input`
   with `found: false`). With `"basis_db"` (a `basis_match.db` path, read read-only), a `matched to filing`
   basis overlays a fact only when its printed basis is empty and `(fact_id, deck_sha256, page)` match with
   `basis_filing_date <= as_of`; printed basis is never overridden. With `"compact": true`, per-slide
   `sha256`/`date`/`period` (already on the outer reply) and default `printed_sure: true`/empty fact
   fields are omitted, facts matching `"words"` are ranked first and kept (`facts_total`/`facts_shown`/
   `facts_truncated` say what was cut), and slide text is bounded to `text_max_chars` (default 800) with
   `text_truncated`/`text_next_from` continuation — a typical compact reply is 1.5–4 KB.
5. **`calculate`** `{"op","inputs":[{...}],"as_of"?,"basis_db"?,"fx_rates"?,"across_companies"?}` — deterministic
   scope-checked calculation (engine: `reality_engine/scripts/deck_second_order/calculate_tool.py`).
   Inputs are `{"fact_id": ...}` from `read_slides` or manual slide inputs verified against the slide
   text. Ops: `delta`, `pct_change`, `guidance_vs_actual`, `guidance_pct_diff`, `ratio`, `margin_pct`,
   `annualised_pair` (earlier quarter then next quarter, sum times two),
   `per_unit` (currency amount then a count printed in millions, returns currency per item),
   `spread_bps`, `rank`, `subtract_subperiod`, `quarter_shift`, `days_ratio`, `sum` (two companies). The two new formulas require
   positive evidence from stored facts (see docs/DECK_SECOND_ORDER.md). All operations refuse
   (`comparable: false, refused: true`, no result) on inconsistent or one-sided scope or basis, contradictions or invalid math (point-in-time
   violations, estimated/bar-height readings, basis/scope/nature/measure-kind/unit/period/company/event-label
   contradictions, contradictory note/heading units, non-positive percentage base, division by zero).
   `delta`, `ratio` or `sum` between two companies needs `"across_companies": true`, meaning the question itself
   asks for it (`delta` is second input minus first; `sum` exists only here). Without it: `company_mismatch`, with
   `how`. The calculator checks the printed business, reporting window and one-time
   treatment. A shared heading alone cannot establish scope. A single dated filing match can identify the
   basis of a common series only when both amounts align with their printed period positions. See
   `docs/DECK_SECOND_ORDER.md` for the evidence rules. Other open details (for example, currency beside
   a bare "Cr") appear in `not_proven`, placed first in the
   reply, and `say` opens "NOT PROVEN:". Read those lines to the person asking (docs/DECK_SECOND_ORDER.md, round 5).
   Between two figures of one company these refuse (docs/DECK_SECOND_ORDER.md): `maturity_mismatch`,
  `owners_share_vs_total_profit_mismatch` (PAT, profit, TCI, EPS), `deck_contradicts_itself` (cross-basis only:
  `also_printed_as_...`), `subsidiary_heading_mismatch`, `ebitda_with_and_without_other_income`. Suspected
  differences (another amount in the deck for the same line and period, owners’ share left open, `note_lost`) answer with `alternatives`, `not_proven`, `max_confidence: "cautious"`, and `say` opening
  `"NOT PROVEN (not sure): "`.
  A refusal that has an option (`progress`, `across_companies`, `revised_filing`, `range_point`) names it in `how`.
   Other unconfirmed details can still calculate with `not_proven` flags (e.g.
   `basis_not_stated`, `scope_not_stated`, `period_not_stated`,
   `point_against_period`, `figure_not_seen_in_text`, `hint_label_unconfirmed`,
   `manual_labels_unverified`, `short_company_name_matched`, `mtpa_metric_vs_million_ambiguous`).
   Every answered comparison has `max_confidence: "cautious"` and plain `differences`
   (one line per differing stored field, e.g.
   `"qualifiers: operand 1 = 'restated'; operand 2 = not stored"`). Every field the store holds
   for the operands is compared: all `fact`, `presentation_fact_all`, deck and read columns,
   including a new column added later (default-on); raw stored text is folded only at outer
   blanks and missing values read `not stored`. Only `DIFFERENCE_EXEMPTIONS` in
   `calculate_tool.py` is exempt, with its reason: ids/links (row ids, deck/read/record/group
   ids); deck file identity/catalogue metadata (`sha256`/`deck_sha256`, `title`/`deck_header`,
   `read_source`/`source`, `signature`, `context`, `replaced_by`, `live_until`, `added_at`);
   page/range coordinates (`page`, `pages`, `first_page`, `last_page`, `fact_lo/hi`,
   `page_lo/hi`); and reader bookkeeping (`reader`, `read_model`, `read_gateway`, `read_harness`,
   `prompt_fp`, `read_at`, `check_result`, `doubt`, `not_a_fact`). Every reply also has a plain
   `comparison` sentence naming what is compared, including both periods for `pct_change`
   and the other ops. It never says sure because it returns derived arithmetic, not a printed
   figure. The answering model may quote a figure as printed as sure, but a calculated
   comparison is "calculated from ..." with its comparison and differences (printed formulas
   show operands in the result unit, or write the conversion out). Manual inputs
   always carry `manual_labels_unverified`, adjusted vs reported is checked independently of guidance,
   `quarter_shift` requires quarter periods, and `subtract_subperiod` requires known flow period types
   with strict shared-boundary containment). Printed ranges/bounds (`"5 to 6"`, `"< 4%"`) are supported
   in guidance ops with `range_relation`/`threshold_met`. Four calculator over-refusal fixes (never
   sure; see `docs/DECK_SECOND_ORDER.md` and `test_deck_calc_overrefusal_fixes.py`):
   (a) an `unconfirmed_part` hint naming the issuer itself (trimmed name/symbol/verified alias/acronym) is
   whole-company scope with `unconfirmed_part_matched_issuer`, while issuer-word subsidiaries/segments/geographies
   still refuse; (b) operating-revenue labels (`revenue` vs `revenue_ops`, `Net Sales`, `Revenue from contracts
   with customers`, ...) compare cautiously with `measure_labels_differ_unproven` naming both printed labels,
   while `Total Income`/`total_income` vs revenue still hard-refuses; (c) compact amounts (`22MnT` = 22,000,000 MT,
   `22MT` = 22 MT, `22M`/`22 Mn` = million scale) parse their embedded unit, contradicting unit columns refuse
   `unit_contradiction`; (d) range inputs stay ranges in every op — exact interval results
   (`result_range`, `is_range_result: true`, `value: null`, never a midpoint, e.g. 18 vs 15–20 → `[-2, 3]`) with
   `range_input`, plus conservative same-count-noun `unit_inferred_from_metric` for blank-unit operational metrics.
   (e) In guidance ops, an actual-side input tagged `guidance` is accepted only when the slide proves it actual
   (own label actual/achieved/reported with no banned forward-looking word, completed-action evidence in an
   ended period, or ended period plus a same-slide sibling target row) — always cautious with
   `actual_tagged_guidance_slide_proven` and both cells/headings returned; banned wording, period-not-ended and
   single-column cases still refuse. Details: `test_deck_calc_slide_proven.py`.
   (f) Non-zero results are never rounded to `0.0`; tiny money-per-unit values rescale to a readable plain-currency
   unit stated in `unit`/`formula` (e.g. `INR per MT`). (g) Count units normalize morphologically with no hardcoded
   nouns (`PSC's`/`PSCs`, `ATM's`/`ATMs`, `SKU's`/`SKUs`, centres/centers share one stem), including metric-derived
   abbreviation nouns for blank units; ISO currencies with `'s` still refuse as count units.
   Details: `test_deck_calc_precision_count.py`.
   (h) `margin_delta` takes exactly 4 inputs `[a_num, a_den, b_num, b_den]` and returns the margin difference
   in `percentage points` with both legs explicit (`leg_a`/`leg_b`), always cautious with `differences`.
   Hard-refuses: mixed-company legs, cross-leg basis/period (exact start/end/label)/denominator/numerator
   contradictions including gross-vs-net, excluding, geographic and dash-suffix modifiers, zero denominators,
   intra-leg currency mismatch, segment-vs-company scope, range/bound inputs, confidently different
   event labels (longest specific label first, with common variants: production/manufactured,
   dispatch/despatch/deliveries, sales/offtake, orders received, order book, installed
   production/manufacturing capacity before generic production, utilisation, units and bracketed LT;
   unsure or unknown label pairs calculate and show both labels in `differences`), and one pre-branch qualifier gate used by every op and
   each margin leg: known contradictory meanings across inputs refuse, also inside brackets/quotes
   (plants, countries/geographies, currencies, quarters/dates, standalone/consolidated,
   continuing/discontinued, including/excluding and differing exclusion targets, gross/net;
   `guidance_vs_actual` role words guidance/target/outlook/actual/reported are not contradictions) ->
   `qualifier_mismatch`, or margin-leg codes (`denominator_qualifier_mismatch`,
   `denominator_exclusion_mismatch`, `margin_delta_*`, `intra_leg_qualifier_mismatch`; conflicting
   metric-label modifiers keep the legacy margin-leg modifier refusals). A note/heading unit that
   contradicts the stored unit/currency refuses `unit_heading_contradiction` (e.g. `USD Mn` in a note on
   an `INR Mn` fact, `table header: INR crore`, `USD` in a note on an `INR` field). Unknown or differing
   qualifier/other text never refuses: every stored field's raw text is compared after outer-blank
   folding only and reported as `<field>: operand 1 = '<raw>'; operand 2 = '<raw>'` (missing
   = `not stored`), with `comparison` naming what is compared; unknown label pairs calculate
   with both labels named there. Printed formulas show operands in the result unit or write
   the conversion out and recompute to the printed result.
   Suite-wide, approximate amounts (`~2000`, `approx.`, …) add
   `approximate_input` and remain cautious; `rank` preserves exact intervals (never midpoints), refused
   range percentage changes return `absolute_delta_range` with `absolute_delta: null`, bound-vs-range
   thresholds are exact intervals (`straddles_threshold`, `threshold_met: null`), and one shared
   interval-rounding helper keeps numeric endpoints and display strings identical and uncollapsed —
   below 1e-12 it falls back to exact unrounded endpoints (never `[0.0, 0.0]` or `"0 to 0"`).
   Slide-proven actuals additionally run global denials before every route: strictly ended periods,
   two-target slides refuse immediately, and strong guidance/forecast stems in the candidate's own
   fields override `actual` phrasing. Details: `test_deck_calc_margin_delta.py`,
   `test_deck_calc_astra_blockers.py`, `test_deck_calc_astra2_blockers.py`,
   `test_deck_calc_astra4_blockers.py`. `measures.py` provides the strict six-way
   `measure_kind` separation (`EPS growth` vs `EPS` always fails closed) and safe issuer-prefix company
   matching in `is_company_entity_name` (non-issuer parts such as `CDMO`, `Sugar`,
   `Adani Power Payments Bank`, `NSDL Payments Bank` never match the issuer total); `units.py` provides
   exact `Decimal` normalisation incl. `MTPA`/`KTPA`/`MMTPA`, `TPD`, `msf`/`mn sq ft`, and a separate
   `pieces_count` dimension. Tests: `reality_engine/tests/test_deck_ask_calculate.py` and
   `reality_engine/tests/test_deck_measure_scope_regressions.py`.

6. **`track_targets`** `{"company","words"?,"from"?,"to"?,"as_of"?,"limit"?,"offset"?}` — chronological
   target tracking directly over `decks.db` via `reality_engine/scripts/deck_targets_track.py` (no separate target
   store). Walks PIT-visible, supersession-resolved presentations oldest -> newest and computes exact page
   coverage (`pages_total`, `pages_read`, `unread_slides`, `refused_slides`, `missing_pages`, `fully_read`).
   - **Inventory mode** (`words` omitted/empty): returns coverage, bounded `guidance_facts`
     (`fact.nature IN ('guidance','projection')`, excluding `not_a_fact`), and `forward_slides` (guidance/projection
     facts or explicit forward-looking markers).
   - **Topic mode** (`words` supplied): separates topic tokens from numbers, units, and period labels (with
     spelling variants, singular/plural stems incl. `-es`, comma-joined numbers, period compaction, and `<num><unit>`
     spacing such as `2GW` == `2 GW`, keeping acronyms like `B2B` intact) and returns `tracking_status` in
     `{"mentioned", "possible_rewording_or_update", "no_longer_mentioned_in_later_read_decks",
     "not_mentioned_in_read_slides_incomplete_coverage", "cannot_verify_no_topic_tokens",
     "incomplete_history_truncated_narrow_dates", "cannot_tell_no_later_decks_held", "no_earlier_match"}`
     plus `earliest_match`, `latest_match`, `later_decks_checked` (each naming full `sha256`, `date`, `period`,
     `pages_read`, `pages_total`, `fully_read`, `unread_slides`, `refused_slides`, plus `missing_pages`/
     `extra_pages`/`invalid_pages`/`duplicate_pages` when non-empty, `related_mentions`, `other_forward_slides`),
     and `say`. Capped defect lists emit `<key>_total`, `<key>_shown`, and `<key>_truncated`. Under compact
     trimming on long histories (e.g. 99+ decks), per-deck defect and `related_mentions`/`other_forward_slides`
     lists may be compacted/omitted on summary refs (`later_decks_details_compacted: true`,
     `incomplete_later_decks_details_compacted: true`), with counts and `_total`/`_shown`/`_truncated` (`how`
     pointing to narrow `from`/`to` dates or call `read_slides`/`list_slides`).
   - **Strict precedence & rules**:
     1. No later deck held -> `mentioned` (>=2 exact decks) or `cannot_tell_no_later_decks_held` (1 exact deck).
     2. Related-topic hits in later decks -> `possible_rewording_or_update` (also naming any incomplete later decks
        or unstored `replaced_by` revisions in `incomplete_later_decks`).
     3. Incomplete coverage (unread, refused, missing/extra/invalid page, missing/NULL/0/invalid `deck.pages`
        where `pages_total` must be a positive integer covering exact pages `1..N`, or `newer_revision_unread`) ->
        `not_mentioned_in_read_slides_incomplete_coverage`.
     4. Empty topic tokens (numbers/units/periods only, e.g. `"$1 billion by FY27"` or `"200 KL Q3FY27"`) ->
        `cannot_verify_no_topic_tokens` (`no_topic_tokens_warning: true`, requesting a topic word while still
        listing `other_forward_slides`).
     5. Oversized history whose full `later_decks_checked` list cannot fit within `MAX_CHARS` (23,500) ->
        withholds clean absence as `incomplete_history_truncated_narrow_dates` (never clipping `sha256` or `say`).
     6. Only otherwise -> `no_longer_mentioned_in_later_read_decks`.
     No status, message, or `say` ever asserts that a target was dropped or missed as a fact; `say` always warns:
     *"Absence from later read slides only shows the target was not mentioned there; it does not prove the target was
     dropped or missed."*
   Tests: `reality_engine/tests/test_deck_track_targets.py`.

## Filtered results, round 6 (23 Dec 2026)

A settled label confirms only the field it describes. A settled end date with `period_reason = point or unknown`
matches that end date. It does not prove a period length. Except for recognised balances on a date, the figure
carries `cautious: true` and `length of the period not proven`. Never infer a full quarter or year from it.
Hints are separate `unconfirmed` leads. Never rank them with settled matches, sum them or use them in comparisons.
`printed_sure` describes transcription only.

`deck_ask_store.py` matches settled fields first. If a requested field is missing, a matching hint can
supply a lead. It cannot override a conflicting settled value. An entity printed in a reader row without
an established business role may supply a `reader_entity` text lead only.

`deck_ask.py` keeps `found`, `hits` and filtered `slides[].facts` independent of these leads.
`unconfirmed` contains the figure, source slide, `slide_words`, `hints` and a caution flag. On slides without
extractable text, `words_source` marks the reader or heading fallback. Raw unfiltered readings still show
the original entity and series. The caller can advance `offset` for search or `fact_from` for reads by the
number of leads shown. If no primary result matches, `without_filters` reports the row count and first
three slides within the searched pages, retaining company and date cut-offs. Search counts rows matching
the supplied words. Read has no words argument and counts all eligible rows on the requested slides.

On the reviewer's 25 questions, 16 primary results and 6 separate leads contained the requested figure.
No primary match had a wrong requested figure. The 23 original PDFs were checked by hash, rebuilt into
three temporary stores and checked against the slide figures. Two leads used only a reader entity (Amber
and Carysil). Arvind shows both the three-month and 1.8-month margin, each labelled. Two Rain questions
ask for Q3 on Q4 slides. The IGI question asks for CY25 equity on a Q4 CY24 performance slide.
These are development checks. The earlier review counted only primary matches and checked metric names.

`test_deck_ask.py` provides two corroborating pages for the positive part test. `test_deck_ask_fix5.py`
and `test_deck_ask_fix6.py` cover single-page hints, explicit company scope, a filing after the requested
period and the fiscal mapping on an annual slide. The original mixed FY/Q4 control remains in
`test_deck_label_round6.py`.

## Five small repairs after labels round 6 (T-258, 23 Dec 2026)

A bare printed year that is not settled (for example the axis label `2022` under
"Yearly trend (Jan - Dec)") never settles a period. `fact_matches_period` refuses it for
both `CYyy` and `FYyy` of that year, and `matching_hints` instead offers it in
`unconfirmed` with `bare_year` and `period_rule: "bare_year"` for either calendar of the
same year. No new way to settle a label was added.

`search_slides` now matches `unconfirmed` rows against the slide heading, the row region
and the row together, as `read_slides` does, so a part named only in the heading is not
missed.

An earlier version of this round also returned `other_values` for the same measure and
period on another slide. That field was removed in round 4 (below) after an independent
check found it paired different period lengths; only the once-per-slide
`both_bases_in_presentation` flag remains. `EBITDA` and `EBITDA%` are different measures.

A figure with no stored unit returns only `unit: null`; the unit words printed on that
slide (unassigned to any figure) appear once on the slide as `unit_words_on_slide` when
at least one returned figure has no unit, and once per slide in `search_slides` hits and
in nearest/unconfirmed facts. Lone lakh/lac spellings and `Cr.`/`Crs` are recognised as
unit words. A stored unit, and a stored currency including `INR`, always comes back with
the value in every tool; `search_slides` hits also carry the slide's stored `units` and
`currencies`. Compact reads keep `unit: null`.

On the CLI, a second argument of `-` reads the JSON from stdin as UTF-8 bytes, so quotes,
apostrophes and the rupee sign survive a Windows shell; the result is the same as passing
the JSON as an argument.

Proof: `reality_engine/tests/test_deck_ask_small.py` (six tests). Items 4 and 5 were also
checked on ten presentations chosen by seed 258 from the round-6 store: 187 facts, every
stored unit/currency returned, 102 unit-less facts, 12 `other_values` rows each verified
against the store rows. Replaying the 50 round-5/6 lookups gives 33 right as primary,
0 wrong as sure, and 3 missed (CASTROLIND `CY22` is now an `unconfirmed` lead in both
`read_slides` and `search_slides`).

Round 2 (same day): `other_values` gained rounding/scale exclusions (same number rounded
to the shorter printed decimals, or the same money at another stored scale, is not a
second basis). Seed 259 (ten presentations, page-by-page) produced 40 `other_values`
pairs classified against the page text in `reviews/small1_scratch/pairs.csv`: 2 true
second values, 38 false (different segments, quantity-vs-currency units, totals against
parts, and prose scale repeats) — those 40 pairs covered only the presentations read
page-by-page in that sample, which the round-4 check below revisits for round 3.
Measured over the 50 replayed lookups (read + search JSON), round 2 was 536,580
characters against main's 529,120 (+1.4%). Tests:
`reality_engine/tests/test_deck_ask_small2.py`.

Round 3 (same day) tightened `other_values` to standalone-against-consolidated pairs
only, and added the flag: when a returned figure has no settled basis but the
presentation's headings hold both bases, the slide carries
`both_bases_in_presentation: true` once, with no value and no guess. The real IGIL
presentation's slides 10 and 13 both carry the flag; MSTC has no held deck, so its
slides 9/11 shape is fixture-covered in `reality_engine/tests/test_deck_ask_small3.py`.

Round 4 removes `other_values`, its note and all code serving only it (its tests are
deleted; the flag stays). An independent check found the round-3 count overstated: the
40 seed-260 pairs in `reviews/small1_scratch/pairs3.csv` came from only 2 presentations
(SERVOTECH and JSL, capped at 40), and three JSL pairs compared a quarter with nine
months because an unknown length fell back to the end date alone. Round 4 also fixes:
the caller's `words` are never overwritten by unit-word lists in either loop (search
reports only the caller's words, a slide with no unit words suppresses nothing, compact
reads keep filtering by the caller's words); a bare year with a settled end matches as
on main again (null type with "point or unknown" and a December end, the VBL shape),
while rows with no settled end and explicit `year_label` rows stay leads for both
calendars; and heading words widen only `unconfirmed`, never confirmed hits (the India/
Europe case is a slim heading-words lead, not a hit). Proof: seeds 262 and 263 (30
presentations each from the exam store, 16,285 and 13,984 facts, every fact against its
own year) — main 6,876/5,762 matches, branch the same, 0 lost and 0 won on both seeds.
Replay stays 33 right, 0 wrong as sure, 3 missed; characters are 537,961 against main's
529,120 (+1.7%, inside the +2% bound). Tests:
`reality_engine/tests/test_deck_ask_small4.py`.

Round 5: a bare printed year with a settled end now answers only a year target of the
same end, or that exact date — never a quarter, half, nine months or month ending the
same day (the VBL annual rows no longer answer Q4CY25; main has the same fault, so
quarter targets lose those rows against main). Against main over seeds 262, 263 and
265 (30 presentations each; 16,285 / 13,984 / 14,033 facts; FY, CY, Q4FY and Q4CY
targets per fact), every lost row — 24, 1 and 34 respectively, all bare-year rows asked
for Q4CY — is a bare-year row asked for a shorter period, with 0 won and 0 other losses.
Search `unconfirmed` leads are now selected before counting and slicing (at most one
heading-only lead per slide), so the count, `more` and the next offset speak of the same
list: walking pages yields each selected lead exactly once (the India/Europe fixture,
and a real VBL CY25 `performance` walk: 15 selected leads, 15 unique). Replay stays
33 right, 0 wrong as sure, 3 missed; characters 538,910 against main's 529,120 (+1.8%).
Tests: `reality_engine/tests/test_deck_ask_small5.py`.

## Ready figure strings (`say`, 23 Dec 2026)

Every returned fact (`read_slides` facts, `nearest`, `unconfirmed`, compact reads and slim search leads)
carries `say`, made only from that fact's stored fields: `amount` as printed, stored `unit` (kept whole
when it carries a currency, for example `$/MT`, `Rs. per ton`, `€/MWh`, `INR/kg`, `₹ per pcs`), and
stored `currency`. It never adds a sign, never drops a stored currency and never decides from the kind
of measure: `%`, `bps` and `x` appear only when they stand in the amount or unit. Repeated unit words
from the amount and unit (`Mn Mn`, `bps%`) are printed once. Examples: `INR 1,317 Mn`,
`₹32.75 per share`, `25,292 $/MT`, `1,74,821 Rs. per ton`, `27 €/MWh`, `121 INR/kg`,
`133.0 ₹ per pcs`, `INR (165) Mn`, `₹68,323.99 Lakhs`, `INR 2,082.2 Crs`, `USD 100 million`,
`-85 bps`, `~2.3 Mn rooms`, `1,250 shops`.

Three fixed notes can follow the figure: `(unit not stored)` when no unit stands in the amount or unit
(a unitless ratio prints the bare amount and this note); `(currency not stored)` when a unit is stored
but no currency is; and `(scale of the table heading not applied)` when a per-share figure's stored
unit carries a table scale such as `INR Crs` (it prints `INR 8.65 (scale of the table heading not applied)`).
A unit or currency printed only in a heading or elsewhere on the slide is never borrowed;
`unit_words_on_slide` stays separate. Amounts are never converted or rounded.

The how-to rule below tells the model to copy `say` word for word. On 200 invented calls over `exam.db`
(read-only; seed 20280613; 40 `find_company`, 40 `list_slides`, 60 `search_slides`, 60 `read_slides`
including 10 compact), reply JSON was 1,238,068 bytes against main's 1,214,748 (+1.92%; `read_slides`
+3.11%, other tools 0). No field was dropped.

A check script over all 188,312 facts in `exam.db` (mode=ro) and all 191,755 facts in the
300 trial decks (`store_fast_check2/fast300.db`): 0 violations of either rule (every stored currency
appears in `say`; every sign, unit word and digit in `say` stands in a stored field or one of the fixed
notes). On 2,000 random figures (seed 20280613, `exam.db` mode=ro): 968 carry a stored currency and all
968 show it in `say`; 96 say `currency not stored`; 111 say `unit not stored`; 936 carry no currency
wording. Thirty new slide pictures (seed 20280614; 10 per-unit, 10 per-share and 10 unitless figures,
rendered with PyMuPDF) were checked against the stored fact and `say`: 0 wrong currency. Some unitless
rows sit under a slide heading with a unit (for example Cyient `All Figures in ₹ Mn`, Seamec `Cash
Profit` with no printed unit); the store did not tie a unit or currency to those facts, so `say` keeps
the cautious note and claims nothing.

Worded amounts ("almost 200", "Σ1.3", "40x2500") keep their stored unit too, unless the amount already prints it
or the unit field only names the kind of value (`date`, `rank`, `count`...). Against the version before, 105 of the 188,312
figures of `exam.db` change; a few repeat a word (`10-year years`), none loses a unit.

Tests: `reality_engine/tests/test_deck_ask_say.py` (the ten exam unit-missing facts as stored facts,
units carrying a currency, no invented percent/bps/x, unitless ratio note, per-share heading scale,
currency not stored, double units once only, counts, EPS, bracket negatives, foreign currency, text
amounts) and `reality_engine/tests/test_deck_ask_say_store.py` (heading currency never borrowed, two
currencies on one slide with an unassigned figure, review cases through the store, compact/search/
nearest `say`).

## Revised filings and same-deck printed conflicts (23-24 Dec 2026; repair 5)

`reality_engine/scripts/deck_ask_store.py` links a later presentation as replacing an older one only
when **all** of these are positively proven (a later filing that fails any one is at most a possible
revision; both decks stay live and the reply only shows the short line): both decks are read and
stored (a catalogue-only filing never replaces or hides anything; the stored older deck keeps its
facts and shows `another version may have been filed on DATE` until the newer one is read); same
canonical ISIN; strictly later filing timestamp; same deck kind; **period** end AND length
(`quarter`, `half`, `nine_months`, `year`) each proven from title or first page (period codes such
as `Q4 FY25`, `Q1FY26`, `H1 FY26`, `9M FY26`, `FY25`, `CY25`, or an `<kind> ended <date>` phrase;
a period proven on one side only, unknown, or a different end/length is not enough); **subject**
words left in both titles and first-page headings (heading/slide heading) after removing revision
words, the company's registered name and symbol, dates, period words and a short closed neutral
list (`investor`, `earnings`, `results`, `presentation`, `financial`, `unaudited`, `audited`,
grammar/legal suffix words, exchange letter boilerplate) must be IDENTICAL on both sides — unknown
one-side words such as `Power`, `Cement`, `East`, `Logistics`, `division`, `annual` cost a
replacement; **figures** at least 8 real printed figures from the older deck's slide body lines
must be compared and at least 50% found again by number with label overlap, where dates, years,
period labels, page numbers and note numbers are not figures; and **revision evidence**: the later
title, first page or exchange notice carries presentation-naming revision words (`revised`,
`corrected`, `amended`, `updated`, `rectified`, `re-issued`, `resubmitted`, `resubmission`,
`corrigendum`, `revision ... presentation`) or a dated continuation/supersedes pointer to the
older filing day plus a revision word, OR almost all real figures are equal (>=90% or at most 3
missing with >=8 compared). `_REV_SKIP_RE` strips `as amended` and `amended from time to time`;
revised guidance, price correction, amended rules and words only on later pages never count.
Image-only decks and unknown period lengths can only be a possible revision, never a link.
Consecutive corrections A->B->C keep every step with its own date (each deck links to its earliest
later validated candidate); as of a day between B and C, B is in force, after C only C; the same
result comes from a fresh build or decks added one at a time in any order. A catalogue link with
the newer filing missing never links; the stored older deck shows the possible-revision line
until the newer one is read. `as_of` bounds the chain, `list_slides` opens an earlier filing by
explicit `presentation` sha and `find_company`/`list_slides` expose `revised_from`, `replaced_by`
and `newer_revision_unread`.

A pair that is not fully proven but looks like a possible revision (revision words, almost all
figures equal, >=80% body alike and >=80% figures the same, or period+subject+figures positive) is
stored in `possible_revision` both ways and every reply (`find_company`, `list_slides`,
`search_slides`, `read_slides`) carries one short line: `another version may have been filed on
DATE`. Both decks stay open, nothing is hidden, blocked or replaced (`replaced_by`, `revised_from`
and `revision_group` stay absent), and the line is cut off by `as_of` like every other stored date.

Links, possible revisions, same-deck conflicts and revised value changes are computed once at build
(`deck_store.py build` -> `plan_metadata()` / `apply_metadata()`) and by `python -m
reality_engine.scripts.deck_store refresh-links --db PATH [--write]`: dry run by default (prints counts and
link diff, writes nothing), `--write` writes only the given store and refuses live stores (`_live_store_path`
checks repo/cwd `out/`, `reality_engine/data/`, `Downloads/Info_Diffusion_Model`, `C:/RE` and any
`exam.db`). Stored metadata: `replaced_by` (validated links from both stored decks only), `possible_revision`,
`revision_change` and `deck_conflict`, plus index `replaced_by_new`. At question time `_links`,
`revision_next`, `revision_chain`, `revision_context`, `possible_revision` and `same_deck_conflicts` only
read stored rows and apply the cutoff; no page/fact derivation runs. The old question-time derivation and
the unused `_revision_fact_notes`, `_conflict_fact_dict`, `_FLOW_TYPES` and duplicate period branch are
removed.

When a later filing prints the same normalized metric, period (including comparison direction for
growth/change figures), basis, scope and canonical unit/kind with a value outside the printed rounding
interval, `revision_value_changes` lists both slides, amounts, units, dates and full sha256 files, latest
filing first (and changes sorted newest first), and `revision_note`/`revision_notes` carry a plain note
saying neither value is called wrong. A swapped-period extraction pair is not reported as a change.
**Details only on changed figures**: a returned `read_slides` fact whose figure changed carries
`revision_note` and `say` with both values, slide numbers and dates; `search_slides` hits carry detailed
fields only when their matched fact row changed. Every other reply, hit or deck gets one short
`revision_pointer`/`revision_note` per deck (`a revised version was filed on DATE; n figures changed`);
unchanged facts carry no per-fact note and keep their confidence. `list_slides` marks affected decks and
slides (`revision`, `revision_pointer`, `conflict`, `cautious`, slide `revision_changed`/`conflict`) and
`find_company` summaries carry `revision`/`revision_pointer` and `conflict` flags (plus the one-line
`possible_revision` when stored). On `exam.db` the stored catalogue has 210 links: only 6 have both decks
stored; the other 204 trial catalogue links are NOT validated (203 lack both decks and one lacks the old
deck) and are never accepted. A fresh metadata plan on the 227 stored decks has 3 linked pairs
(Shalibhadra, JSL, Prevest; all both decks stored, `words+content`), 12 possible pairs, 4 decks with
stored conflicts and 2 value-change pairs. Of the 14 page-checked right pairs, 3 stay replaced and 11
drop to possible: Cyient, IGI, Netweb, Mitsu, Tataconsum, Pricol, Redington, SpaL (subject differs),
ABB, Castrolind (period proof differs) and Iris Doremé (period); Latent View is also possible (subject).
None is lost; Ramkrishna Forgings (d9cb70dc -> 137e4151) is neither linked nor possible (`as amended`
stripped).

`same_deck_conflicts()` (read by `deck_ask.py`) reads stored `deck_conflict` rows built by
`plan_metadata()` (or computed by `_compute_deck_conflicts()` only while refreshing). It finds one deck
printing the same metric, period, basis, scope, canonical unit/kind and comparison direction twice with
rounding-disjoint values. Printed-sure facts only; context must agree on heading residual, basis cues,
scope phrases, row labels, entity, series, qualifiers, currency, parents/section and same-kind region
residual, and cross-slide unstated-scope pairs need a chart side (segment prose/table pages are not
paired). Facts, clusters and conflict notes carry the filing `date`; each fact's `say` holds both printed
values with slide and date. `read_slides` (normal and `compact`), `search_slides` and `list_slides` expose
both warning types; rounded-equal values (e.g. 100 and 100.4) are not conflicts.

**Calculator hook (repair 3).** `reality_engine/scripts/deck_second_order/calculate_tool.py` calls
`deck_ask_store.calc_guard_output()` once after an answered calculation. An operand with a same-deck
conflict or a revised-filing change carries its note, both values, slides and dates into the resolved
operand and `inputs`, and into `differences` and `say` (latest filing first for revisions). A conflict
inside one deck computes the result with each other printed value as `alternatives` (`max_confidence:
cautious`, `cautious: true`, never a silent choice); when two operands both conflict, all operand
combinations are shown (base plus one-change and both-change combinations, capped at 3 alternatives / 4
results total, each labelled with its `operands`). The output's other fields and refusals are unchanged
when no operand is affected.

**Real pairs and speed (repair 3).** On the reviewer's exam.db and 20 questions (5 companies x find, list,
search, read), a 3-rep run gives median total 441.5 ms vs 468.4 ms on main (-5.7%), with no kind more than
0.6 ms slower at the median (search 28.2 ms faster). Page-table reads per question (stored
metadata path vs e65fc2f2e, synthetic two-deck company): find 1/0 vs 5/4 (all SQL / text-bearing SQL),
list 2/1 vs 6/5, search 5/4 vs 12/11, read 2/2 vs 6/6; `_deck_pages()` calls are 0 for every question
(old code 6, 6, 12, 6). No PDF or sealed exam folder was written into the repo.

Tests: `reality_engine/tests/test_deck_ask_revisions.py` (17 tests: true/false words, as-amended, dated
pointers, image-only possible, series exclusion, catalogue same-period checks, possible line on all
replies and cutoff, stored metadata + page-table read counts, refresh-links dry run/write/live refusal,
two-conflict operand combinations, and exam.db true pairs/Ramkrishna control),
`reality_engine/tests/test_deck_ask_revisions_fix4.py` (6 tests: 40 scoped false replacements gone,
unknown periods never match, scope/no-word strictness, catalogue-only keeps 100 and warns until read,
three-step chain fresh and incremental in any order, exam.db right pairs in link or possible with no
wrong new pairs) and `reality_engine/tests/test_deck_ask_revisions_fix5.py` (5 tests: review-4 hidden
9 cases, review-3 40 cases, 10 mixed period/subject/figure cases, figure date/year/period/page/note
exclusions, strict subject words). All 58 `test_deck*.py` files in four parallel pytest runs: 221 +
378 + 677 + 507 = 1,783 passed. Search-only median on exam.db (20 queries, 5 alternating blocks
against 87a59771d): 375.8 ms vs 360.9 ms (+4.1%). Author checks applied and witnessed: lines 13-15 of
`D:/RealityEngine/controller/command/briefs/AUTHOR_CHECKS.md`.

## How to answer

Use `find_company` first for a company name (not needed if you have its symbol/ISIN or a `sha256`). Use
`search_slides` with a few English words and synonyms; read its hits with `read_slides`; use `list_slides`
when words are uncertain, `weak` is true, or you need to pick the right slide. You choose the figure: check
`metric`, `scope`/`part`, `period` and `period_source` on the slide yourself; copy `say` for its amount,
currency and unit. Pass `period`, `basis`
and `part` whenever the question names them; do not call a quarter a year or a standalone figure
consolidated. Say **"not in the presentations"** only after `search_slides` and `list_slides` (with the
company and/or period narrow enough) show nothing, and report the nearest offers plainly. When
`find_company` or a shared name returns several candidates, do not guess: show them or choose by ISIN/symbol
from the question. A `did_you_mean` suggestion is not a match: pass an explicit candidate choice. Any fact with `date_not_settled: true` has no settled date; state "date not settled" and
the printed period. `printed_sure` is transcription confidence only; when `chart_read: true`, say so plainly
and never use it in a calculation. If a truncation flag appears, fetch the rest with its offset/continuation
or state how many items were left and how to get them. State `period_note` for a non-March year end.

Rules from the release exam (23 Dec 2026, 183 questions; these caused 7 of its 9 faults given as sure):
- Copy every figure's `say` word for word; it holds the stored currency and unit or one of the fixed notes (`currency not stored`, `unit not stored`, `scale of the table heading not applied`).
- `both_bases_in_presentation: true` and the question names no basis: name the basis you give, and give the other too if you have it.
  Without the basis settled, answer `cautious`.
- The same words can stand on two slides with different figures (total assets net of current liabilities and total assets). Take the row whose
  printed name is the question's; if two fit, give both with their slides.
- Answer every part of the question, and cite the slide that prints the figure.

## Fresh one-presentation exam (25 Dec 2026)

179 valid questions on 130 companies, none used before, key read from the slide pictures by another author and hashed first,
scorer run once: **178 right, 1 partly right, 0 wrong**; all 25 traps handled rightly. 113 answers and 23 refusals matched by script; 43 went
to judges who looked at the slides. Judge 1 (60 items, blind to the source) found one key wrong (Q058: DLF's own deck prints the
figure). Judge 2 saw the 43 with 17 script-matched controls, 14 of them changed by us (digit, unit, basis): it caught 14 of 14, called no true control
wrong and agreed on all 43. Partly right: Q151 Groww, rounded 55% given where the deck also prints 54.6%.
Limits: the decks were read by the reader that is no longer free, so a new reader needs its own check; both judges are Gemini models.
Files: `D:/RealityEngine/experiments/deck_exam3_20261224` (`judge2_planted.json`), `deck_exam3_judge`, `deck_exam3_judge2`.
Release exam of 23 Dec for comparison: 183 questions, 9 faults given as sure.

## Period not proven by the figure's own label (25 Dec 2026)

A fact with `period_reason` "period not from the row's own label" (docs/DECK_STORE.md, title-only) is never a
period match — `fact_matches_period` vetoes it before `period_conflict` resolution, so it is never confirmed
under a period filter in `search_slides`, `read_slides` or `list_slides`/`has_period` even when a non-March
company's stored `period_end` contradicts the printed fiscal label. It is not hidden when consistent: with a
period filter whose end equals its `period_end` and with no conflicting end date (neither a fiscal-calendar
conflict nor a parsed printed end that differs from `period_end`), `deck_ask_store.py` (`unproven_label_lead`,
used by `matching_hints` and `has_period`) offers it in `unconfirmed` with `hints.period_rule: "not_own_label"`.
A printed length that disagrees with the target across `month`, `quarter`, `half`, `nine_months` and `year`
(including explicit duration phrases such as `3 months ended ...` and trailing parenthetical qualifiers such
as `Q4FY26 (Consolidated)`) is rejected as a lead; exact `date` targets remain separate. When the printed
length cannot be read, the row stays a lead marked `hints.period_length_unknown: true` and
`period_note: "length of the period unknown"` (cautious). Unsettled rows are excluded in `has_period` as well
(it now selects `f.period_status`).

`deck_ask_store.format_cautious_period` is the single shared cautious period formatter used by `deck_ask.py`
(`_fact_out`, covering `search_slides` and `read_slides`) and both `guidance_facts` output paths of
`deck_targets_track.py` (`presentations[].guidance_facts` and topic `matched_all[].guidance_facts`).
`track_targets` selects `period_end`, `period_type`, `period_reason`, `period_status` and `period_rule` from
`fact`, so unconfirmed or conflicting guidance/projection rows carry `(not confirmed)`, `cautious: true`,
`period_reason`, `date_not_settled` and `period_note` identically across tools while confirmed rows stay plain.

A bracket in the printed period counts when it prints a length or an end date: "FY26 (9M)" is a nine-month
figure, "Q4FY26 (ended 31 Dec 2025)" contradicts itself and is no lead, "(Consolidated)" changes nothing.
A deck is ranked only by leads the answer would really show (same end and same length).
Ordinary hint decks (`hint_period_end` / unsettled bare year) are ranked ahead of weak-only (`not_own_label`)
hint decks before `search_slides` slices `presentation_offset` (via `has_period(..., weak_hint_decks)`).
Both `search_slides` and `read_slides` collect and rank all leads with `_lead_rank` (ordinary hints first,
known-length `not_own_label` next, unknown-length `not_own_label` last) before slicing `offset` or
`fact_from`, so walking pages returns every lead exactly once. Tests: `test_deck_ask_leads_fix.py`,
`test_deck_ask_small4.py`, `test_deck_ask_fix6.py`.

**Before merging a change** to `deck_labels.py`, `deck_label_evidence.py`, `deck_store.py`, `deck_ask.py` or
`deck_ask_store.py`, run every `reality_engine/tests/test_deck_ask*.py` (not only the files the branch edits), about
12 minutes one after another. The 25 Dec period-length merge skipped five of them and left seven tests failing.

## CLI errors

An invalid period or argument, or search words that are empty of words or only operators, exits 2 with
`{"found": false, "refused": true, "error": "..."}` and the accepted forms. A missing or unreadable store,
or a database failure, exits 1 with `{"found": false, "error": "database error: ..."}` and is never reported
as empty or `not found`. Missing rows inside a valid store still use `not found: ...`.

Proof and the tool-use exercises are in [DECK_ASK_PROOF.md](DECK_ASK_PROOF.md).

Scope check (26 Dec 2026). Every `calculate` operation in `reality_engine/scripts/deck_ask.py` checks all inputs.
Missing basis or scope on just one side, differing named parts and inconsistent business labels refuse with
`checks_failed` and no arithmetic result. Check the slide, panel, series and exclusions even if the company
or basis agrees. A refusal can reflect different wording. Read the cited slides before choosing replacement facts.
See `docs/DECK_SECOND_ORDER.md` for the replay and limits.

Cross-deck comparative restatement check (Fix #2, 25 Dec 2026): on single-company calculations (except `quarter_shift`, `across_companies`, and `revised_filing`), `calculate_tool.py` checks strictly newer PIT-visible, non-duplicate, non-superseded decks (full `deck.known_at` timestamp) for restated comparatives beyond both `0.5%` and display rounding (`tol_a + tol_b`). Clear restatements (stated fact, matching measure, scope, basis, and slide heading topic) refuse with `comparative_restated_in_later_deck` citing the newest restated `fact_id` and a `how` rerun hint; probable matches (operating-revenue label drift, unstated vs explicit basis/scope, or ambiguous unlabelled old+new rows) answer cautiously with `alternatives`, `not_proven`, and `say` beginning `"NOT PROVEN (not sure): "`. Details and measured replay counts: `docs/DECK_SECOND_ORDER.md`. A refusal `own_deck_prints_another_amount` means the operand's own deck prints two amounts: read both pages.

## Plain-question retrieval contract (26 Dec 2026)

`reality_engine/tests/test_deck_retrieve.py` starts from a sentence and a cutoff.
It checks both source pages and operand order, including a calculator round trip,
and requires an explicit refusal without partial inputs on ambiguity.

```
python -B -m reality_engine.scripts.deck_ask retrieve -
{"question":"How did PRIVISCL consolidated revenue from operations change from Q4FY25 to Q4FY26?", "as_of":"2026-06-01"}
```

Set `DECK_STORE` or supply `db`. The optional `identity_db` works as in
`find_company`. An omitted cutoff uses 19 October 2026. On success pass
`op`, `inputs` and `as_of` to `calculate` against the same store. Inspect
`facts` for the ordered printed lines, units, basis, filing timestamps,
PDF hashes and page numbers. Retrieval makes no arithmetic claim. The
calculator can refuse or flag differences. A null basis means unstated.

`reality_engine/scripts/deck_second_order/retrieve.py` parses the whole
question. Ask for a change from A to B, growth from A to B, YoY or QoQ
growth in B, an annualised run rate for adjacent quarters A and B, a
ratio of X to Y in B, or revenue per patient or sample in B. Use FY labels
and one held name, symbol or ISIN. For example, "For Tega Industries, what
was the ratio of consolidated finance costs to gross profit in Q1 FY26?"

Only supported whole financial lines, March fiscal years and actuals with
a matching row period, passed checks and a printed figure seen in text
qualify. An issuer name on the row can establish company scope. A basis in
the question requires a settled match. Revenue, revenue from operations,
total income and total revenue stay distinct. No segment, adjusted, target,
peer or open-ended trend inference. The search checks visible presentations
after revision filtering, newest first, up to 100 decks and 10,000 actuals
per deck. Equal values with equivalent scales may repeat. Different values
or bases refuse the pair. Missing matches are retrieval failures, never
evidence that a fact is absent from a PDF.

Initial rehearsal at 42090dc31, rows 67 and 69, exposed two wrong choices.
An unusable alternative had disappeared before checking for multiple bases.
The added tests in `test_deck_retrieve.py` keep the ambiguity and exercise
the boundary between a company statement and a subsidiary heading.

The resolver in `deck_second_order/retrieve.py` now checks competing
standalone and consolidated labels across both slots before discarding
unusable actuals. An unnamed statement needs a full neutral title with
matching basis and table evidence. A chart series may repeat the period
verbatim after fiscal label normalisation. Formatting notes stay visible.
`test_deck_retrieve.py` checks both series cases and the ambiguity order.

`retrieve.py` also checks an explicit scale quoted in a table header or
panel caption against one printed unit. The two must agree even when the
amount is zero. On a Financial Snapshot page the entity field may repeat
the basis if the full panel caption matches basis, unit and measure. A
named subsidiary heading cannot take this path. See `test_deck_retrieve.py`.

A dated Financial Snapshot title in `retrieve.py` must end with a parsed
quarter ending on or after the fact period and no later than filing.
`test_deck_retrieve.py` covers both dated and plain titles.

### First-round author rehearsal on dev60 v2

Before the round-two repairs, 10 of 20 pairs retrieved, zero wrong in
30 and all ten traps refused. The ten misses involve issuer/basis labels
and unresolved statement scope. Do not extrapolate this to free-form
questions, calculator accuracy or deployment readiness. Earlier sets,
after fixes, retrieved 46/60 and 21/30 with all 30 traps refused. The
initial 80 had two errors on unspecified basis. No independent grade yet.

Proof and replay commands in `D:/RealityEngine/tmp_review/astra21-proof/grade.md`.
The review report is `D:/RealityEngine/controller/command/reviews/retrieval.md`.
The calculator-only scores in `docs/DECK_SECOND_ORDER.md` used supplied IDs.

### Round two, 26 December 2026

Ten eligible questions missed on the previous 30, counted once per pair.
Rows 1–4 span two tables with footnoted group columns. Rows 5–8 combine
issuer and reporting basis in the entity field. Rows 19–20 omit the entity,
but the page prints the legal name, unit and statement title. The new
`test_deck_retrieve.py` cases require independent matching of the printed
cell and preserve contradictory names, headers, scale and footnote traps.

`deck_second_order/retrieve.py` calls `deck_second_order/statement_cells.py`
only for an otherwise rejected company label. It removes the generated
search suffix before reading the text, then checks a unique line, printed
amount, period column, statement heading and unit factor. Composite names
require a unique catalogue match to the issuer and a matching basis.
Mirrored columns require both subheaders, a starred group column and the
same group elimination footnote. An unnamed statement needs the complete
issuer printed on the page. The checked cell carries `cell_proof` and
original qualifiers. The usual value, date, trust and conflict gates remain.

`statement_cells.py` also checks table coordinates against title, measure
and period. It refuses a shorter neighbouring block unless that row has
matching left and right widths. `test_deck_retrieve.py` checks those
conditions, ambiguous short names and synthetic search text.

A first disjoint-page check retrieved 20/30, zero wrong including ten
traps. None of the 20 used the new proof. In `retrieve.py` a footnote
can now trigger the same cell check independently of the entity. In
`statement_cells.py` a repeated header can supply the basis when the
catalogue confirms the full issuer on an otherwise unnamed-scope row.
A short name alone still fails. See `test_deck_retrieve.py`.

#### Round-two results on dev60 v2

The prior 30 now return 20/20 eligible pairs, with all 10 traps refused.
The older 80 and 40 keep the same successful IDs. On the disjoint-page
40 the final replay returns 23/30, with three gains on group columns.

The final fresh 40 improved from 3/30 to 19/30, with zero wrong and all
10 traps refused. New operands on familiar tables account for all 16 gains.
Only 3/14 on previously unused pages worked. Seven questions on operational
tables and four on half-year charts still refused. These are author checks
of source pairs, with no arithmetic or broad generalisation claim.

See `D:/RealityEngine/tmp_review/astra21-proof-r2/grade.md` for first runs,
cutoffs, sources and replay commands. Independent review pending in
`D:/RealityEngine/controller/command/reviews/retrieval_r2.md`.
