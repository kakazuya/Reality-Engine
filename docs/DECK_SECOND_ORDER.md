# Second-Order Answering Across Investor Presentations

Design for questions that require two or more investor presentations: multi-period trends and growth for one company,
prior guidance versus later actuals, quarter-over-quarter changes, peer comparisons/rankings, and cross-deck ratios.
First-order reading, checks and lookup live in `docs/DECK_READER.md`; row and slide labels (`period`, `basis`, `scope`,
`nature`, `scale`) are owned by `deck-labels` and consumed here without re-inferring them. Labels with
`source="deck_default"` failed the 95% bar (22 Dec: period 5/20, basis 12/14, scale 13/20) and are ignored in all
calculations. Canonical measure IDs come from `reality_engine/scripts/deck_measure_map.py` and `measure-names`.

## 1. Splitting a question into parts

Every second-order question is parsed into a typed query plan before any calculation:

- **Operations**: `trend` / `delta` / `growth_yoy` / `growth_qoq` / `cagr` (one company, >= 2 periods);
  `guidance_vs_actual` (earlier deck's target for period T vs later deck's actual for T); `quarter_diff` (what
  changed between two decks for matching measures and verbatim commentary); `peer_compare` / `peer_rank` (same measure
  across >= 2 companies); `derived_ratio` / `derived_share` (formula combining two slides or decks).
- **Slots**: each operand specifies `(isin_set, measure_id or printed name, target_periods, nature, basis, scope)`.
- **Point-in-time & restatements**: resolve companies by permanent `isin` (`master_companies` / `symbol_isin_history`)
  and deduplicate decks by `sha256`. When multiple decks report the same `(isin, measure, period, basis, scope, nature)`:
  for trends/comparisons pick the latest deck filed <= `as_of` and emit a restatement note if an earlier deck
  printed a different value (> 0.5%); for `guidance_vs_actual`, require guidance from a deck filed *before* period
  close and actual from the latest deck filed *after* period close.

## 2. Lining up facts across presentations

Two facts align only when all six dimensions match (never using `not_a_fact` rows or unsettled `doubtful` scan figures):

1. **Entity**: same `isin` (single-company) or distinct verified `isin`s (peer group).
2. **Measure**: identical `measure_id` and `unit_family`. Unmapped names (segment/product) align within one `isin` only
   on normalised printed name + same `unit_family`, and never auto-align across peers unless the exact phrase is asked.
3. **Nature**: `actual`, `guidance` (company target), `projection` (third-party/market forecast), `adjusted` never mix
   inside a trend or peer rank; `guidance_vs_actual` pairs company `guidance` (with `ends_after_filing=true` or
   `filed_date < period.end`) against later `actual` (`filed_date >= period.end`), never third-party `projection`.
4. **Basis**: explicit row or slide `standalone` / `consolidated` must match (`null` = unstated). Any label with
   `source="deck_default"` on `period`, `basis`, or `scale` is **ignored** (treated as unresolved -> `not_comparable`).
5. **Scope**: exact match on `scope.value` (`company|segment|geography|product|channel|subsidiary|plant|unknown|null`)
   and `scope.name`; never mix a part with company total.
6. **Period & Unit**:
   - **Period**: align on `(period.type, period.end)` using `deck_labels.py` types (`quarter|half|nine_months|year|span|
     point|year_label|null`, Indian FY ending 31 March unless CY; `base` for "A vs B" growth; `ends_after_filing`). Never
     align `year_label` or `span` as a normal `year`/`quarter` actual. Trends require identical period type; peers align
     on the same `period.end` (flagging fiscal-year offset > 1 quarter unless allowed).
   - **Unit**: deterministic `Decimal` conversion within one `unit_family` only (using `labels.scale`: `crore|lakh|
     million|billion` or unit text -> `INR Cr`; `%` <-> `bps`, with changes in `%` metrics reported in `pp`/`bps`; exact
     SI ratios for physical units). Never convert across currencies without an explicit rate in the decks.

*Upstream label contract (`reality_engine/scripts/deck_labels.py`, commit `149c2512`, `deck-trial-followup`)*: each
reader row carries `not_a_fact` (skip if non-empty) and `labels.{period, basis, scope, nature, scale}`; labelled
278-deck sample at `D:/RealityEngine/experiments/deck_trial_20261222/followup/labels/labelled.jsonl`.

## 3. Calculation and provenance

All arithmetic runs in deterministic Python on a side SQLite database (no production writes, no LLM mental math).
Every answer returns:

- **Result**: `status` (`answered`, `not_comparable`, `not_in_presentations`), exact
  `formula`, computed value, canonical unit, and any restatement note.
- **Inputs**: one row per operand carrying `isin`, `company_name`, `deck_sha256`, `filed_date`, the presentation's own
  `deck_header`, `page`, `slide_heading`, `read_source`, raw printed fields (`metric`, `amount`, `unit`, `period`,
  `basis`, `scope`, `nature`), label provenance (`row`/`column`/`heading`), and normalised value/scale.

## 4. Refusal rules (fail closed)

- **`not_comparable`** (still show the conflicting inputs with their pages and deck headers): basis conflict or missing
  explicit row/slide basis/period/scale (including where only `source="deck_default"` exists); scope mismatch; nature
  mismatch (`actual` vs `adjusted`/pro-forma); period-type mismatch (e.g. `9M` vs `FY`, flow vs `point`); currency/
  unit-family mismatch; unsettled `doubtful` scan figure; same-deck conflicting facts (`ambiguous_same_deck_facts`,
  all conflicting rows returned in `inputs`, including differently named company scopes and differing values for one
  measure/period within a basis or mixed with missing basis); or undefined math (zero denominator, negative-base
  `growth_yoy`/`growth_qoq`, non-positive base for percentage growth, negative-to-positive CAGR — report
  `absolute_delta` and mark the percentage growth/CAGR undefined).
- **`not_in_presentations`** (list searched decks/pages and any labelled `nearest_support`, never substituted): fewer
  than two decks for the company/peers; required measure or period absent after searching both fact and page indexes; or
  no pre-period guidance found for a `guidance_vs_actual` question.

## 5. XBRL basis settlement (implemented on `deck-basis-match`, merged `2d2e0e13`)

Because ~80% of slides omit `standalone`/`consolidated` and `deck_default` failed the 95% bar, a deterministic
pass settles an unstated basis (`basis=null`) against `results_xbrl.db` only when **both** conditions hold
(see `docs/DECK_BASIS_MATCH.md` and `reality_engine/scripts/deck_basis_match.py`):

1. The filed standalone and consolidated figures differ by clearly more than the match tolerance.
2. The presentation matches **exactly one** of the two on **at least two lines** (e.g. revenue and PAT).

Otherwise basis stays `unknown`. Any basis settled this way is labelled `basis_source="matched to filing"`, never
as printed on the slide. `ingest-deck-store --basis-match BASIS_MATCH.db` reads `basis_match_fact` read-only,
overlays **only** rows whose basis is null/empty, stores `basis_filing_date` as the full ISO timestamp
`YYYY-MM-DDTHH:MM:SS` when present, and every downstream PIT query treats that basis as unknown until its
timestamp is on or before `as_of` (a date-only `as_of` is compared against `as_ofT23:59:59`; a date-only filing
date is conservatively `23:59:59`).

## 6. Implemented calculation layer (side SQLite only)

Code lives in the subpackage `reality_engine/scripts/deck_second_order/`:

- `reality_engine/scripts/deck_second_order/__init__.py` — public API exports (`to_jsonable` converts Decimal/date for CLI JSON).
- `reality_engine/scripts/deck_second_order/store.py` — side SQLite schema (migrating new columns onto existing
  stores), ingestion from `deck-labels` JSONL or flat dicts, page-text FTS5, symbol→ISIN resolver, read-only
  `ans2.db` smoke loader, side-path guard (refuses anything under `reality_engine/data/`), and the read-only
  `deck_store.py` adapter **`ingest_deck_store`** (CLI `ingest-deck-store`). The adapter reads `DECKS.db` through
  `connect_ro` (`presentation_fact` view + `deck` + `page`), zlib-decompresses `page.text` into `page_text` and
  `page_text_fts`, stores `deck.replaced_by` + `deck.replacement_filed_date` for PIT supersession, never reads
  `hint_*`/`deck_default` columns, keeps empty `scope_value` as `scope_kind=None` (never `company`), and stores
  `figure_kind`: `growth` is always `measure_allowed=0` with `unit_family='percent'`; `percent` is allowed only
  when the approved `match=same` measure's `unit_family` is in `('percent','ratio','bps')` (e.g. EBITDA Margin),
  and stays `measure_allowed=0` for money measures (`%` on Revenue/PAT/Finance cost). Optional `basis_match_fact`
  overlay (`--basis-match`) applies only to empty-basis rows with `basis_source='matched to filing'` and the full
  `basis_filing_date` timestamp. `fetch_decks`/`fetch_facts` hide a superseded deck once
  `replacement_filed_date <= as_of` (historical `as_of < replacement_filed_date` still sees it), treat a matched
  basis as unresolved when its timestamp is missing or after `as_of`, and project missing bridge columns as
  `NULL` when a pre-bridge side store is opened read-only.
- `reality_engine/scripts/deck_second_order/measures.py` — read-only approved measure registry (`D:/RealityEngine/controller/command/from_hp/measures/names_approved_20261222.csv`); only `match=same` rows may enter a calculation, `near`/`own`/unapproved/`not_a_measure` fail closed, and printed sign-convention names (inventories, stocks, `Net Inc/Increase/(Dec/Decrease) in Cash` variants, exceptional gain/loss) fail as `sign_convention_unverified`. Lookup keys printed names by exact whitespace-normalised lowercase text first; the `clean()` fallback only applies when no exact name exists and resolves collisions to the worst match priority (`not_a_measure > own > near > same`), so no `near`/`own`/`not_a_measure` name can be promoted to `same` (verified 0 promotions across all 5,798 rows of the real list).
- `reality_engine/scripts/deck_second_order/periods.py` — Indian FY period specs (`Q1`–`Q4`, `H1`–`H2`, `9M`, `FY`, `point`, ISO date) and period labels; `year_label` and `span` are never alignable periods.
- `reality_engine/scripts/deck_second_order/units.py` — exact `Decimal` amount/unit normalisation (INR scales → `INR Cr`, `%`↔`bps`, physical SI units, per-unit units, explicit-FX-only cross-currency). Real deck units are parsed in context: `M`/`mns`/`ZAR Mn.` → million in money/currency context (before physical metres), `in L`/`Amt in Lakhs` → lakh, `percentage` → `%`, composite `INR (₹)` and standalone `₹` both normalise to `INR` without a false `currency_mismatch` against an INR row, and standard ISO currency codes (incl. `ZAR`, `AUD`, `JPY`, `AED`, `SGD`, `CHF`) are recognised.
- `reality_engine/scripts/deck_second_order/align.py` — six-dimension alignment checks, PIT group selection (`as_of`), restatement detection (>0.5% vs earlier deck), provenance builder (incl. `basis_filing_date`, `figure_kind`), and same-deck conflict detection: non-empty `scope_name` stays part of the PIT key for every scope kind; `scope_kind=None` is never valid and never matches or aligns as `company`; differently named company scopes in one deck/period/measure fail closed as `ambiguous_same_deck_facts` regardless of basis, while explicit `consolidated` vs explicit `standalone` with at most one company `scope_name` are kept as legitimate separate profiles (value clashes are flagged within one basis, or when a missing basis is mixed with an explicit basis, including empty vs named company scopes). Conflicting groups are discarded individually; unrelated clean profiles remain usable.
- `reality_engine/scripts/deck_second_order/calc.py` — deterministic operations `trend`, `delta`, `growth_yoy`, `growth_qoq`, `cagr`, `guidance_vs_actual`, `quarter_diff`, `peer_compare`, `peer_rank`, `derived_ratio`, `derived_share`. Same-deck conflicts return `not_comparable` `ambiguous_same_deck_facts` with every conflicting row in `inputs` across series, guidance/actual, peer and `quarter_diff` paths. Negative-base growth fails as `undefined_math` with `absolute_delta = b - a` (and percentage growth with base `<= 0`); `quarter_diff` without `--measure` keys facts by `period_type` too, excludes conflicting multi-period same-type rows instead of overwriting by page order, and applies the sign-sensitive gate per measure (the sign-sensitive measure is listed in `excluded` while unaffected measures stay in `matched`/`added`/`dropped`; top-level `not_comparable` is returned only when nothing else matched or changed). Every `fetch_facts` call passes `as_of`; future-deck rows are rejected before `period_deck_default`/`doubtful`/`blocked_measure`/`filtered` classification (so a future doubtful deck yields `no_decks_filed_by_as_of`, never leaked inputs), and the same PIT filter applies in `_measure_blocked_response`, peer discovery and `guidance_vs_actual`. `quarter_diff` `_find_deck` enforces `filed_date <= as_of` on explicit SHAs and only tries prefix fallback for `len(sha) < 64`. Rows with `measure_allowed != 1`, `figure_kind='growth'`, or `figure_kind='percent'` on a non-percent/ratio/bps unit family never enter a level calculation.
- `reality_engine/scripts/deck_second_order/calculate_tool.py` — the deterministic engine behind
  `reality_engine/scripts/deck_ask.py`'s fifth tool, `calculate` (the single tool set; there is no second
  search/reader). Read-only over `decks.db` plus an optional `basis_match.db` overlay (`connect_ro`;
  `matched to filing` basis only when the printed basis is empty and `(fact_id, deck_sha256, page)`
  match with `basis_filing_date <= as_of`, never overriding printed basis). Ops: `delta`, `pct_change`,
  `guidance_vs_actual`, `guidance_pct_diff`, `ratio`, `margin_pct`, `spread_bps`, `rank`,
  `subtract_subperiod`, `quarter_shift`, `days_ratio`, computed in exact `Decimal` over normalised units
  (`units.py`); cross-currency only with explicit `fx_rates`. The gate refuses
  (`comparable: false, refused: true`, no result) on one-sided scope or basis, point-in-time violations, non-printed/estimated
  readings (`reader_status` estimate/unreadable/none, bar-height estimates), basis/scope/nature/
  measure-kind/unit/period-length/company/event-label contradictions, contradictory note/heading units,
  or undefined math (non-positive percentage base with `absolute_delta`, division by zero). Other
  unconfirmed details can still calculate with `not_proven` flags (`basis_not_stated`, `scope_not_stated`, `part_unconfirmed`, `period_not_stated`, `period_length_not_proven`,
  `point_against_period`, `subperiod_difference`, `figure_not_seen_in_text`, `hint_label_unconfirmed`,
  `manual_labels_unverified`, `short_company_name_matched`, `measure_labels_differ_unmapped`,
  `mtpa_metric_vs_million_ambiguous`); `hint_*`/`deck_default`/`labels3` `unsettled` and end-only
  `period_reason="point or unknown"` labels are unconfirmed, never proven (unconfirmed part hints never mix
  with company scope or differing parts across hinted and settled rows). The calculator never says sure
  because it returns derived arithmetic, not a printed figure: every answered comparison has
  `max_confidence: "cautious"` and plain `differences` (one line per differing stored field, e.g.
  `"qualifiers: operand 1 = 'restated'; operand 2 = not stored"`). Every stored column of the
  operand's `fact` row, `presentation_fact_all` view, deck row and read row is compared, so a
  new store column appears by default; raw stored text is folded only at outer blanks, and a
  missing value is named `not stored`. Only `DIFFERENCE_EXEMPTIONS` in `calculate_tool.py` is
  exempt, with its reason: ids/links (row ids, deck/read/record/group ids); deck file
  identity/catalogue metadata (`sha256`/`deck_sha256`, `title`/`deck_header`, `read_source`/
  `source`, `signature`, `context`, `replaced_by`, `live_until`, `added_at`); page/range
  coordinates (`page`, `pages`, `first_page`, `last_page`, `fact_lo/hi`, `page_lo/hi`); and
  reader bookkeeping (`reader`, `read_model`, `read_gateway`, `read_harness`, `prompt_fp`,
  `read_at`, `doubt`, `not_a_fact`). Every reply also carries `comparison`, a
  plain sentence saying what the calculation is meant to compare, including both periods for
  `pct_change` and the other ops. Printed formulas show the operands in the result unit (or
  write out the conversion) and recompute to the printed result; a test checks every operation.
  `check_result` (passed or unchecked) is compared and stands in `inputs_trust` for every operand. What a figure means
  (label, entity, scope, period) comes first in `differences`. `rank` gives equal values the same rank, joined by `=`,
  and prints exact values; `value_exact` appears when `value` is rounded.
  The answering model may quote a figure as printed as sure, but a calculated comparison is
  "calculated from ..." with its comparison and differences.
  Standard SI/mass units (incl. `MnT`)
  convert deterministically (`units.py` also preserves distinct per-unit denominators such as `Rs/coach` vs
  `Rs/wagon` rather than collapsing them to `count`), and identical domain count nouns (e.g. `coaches` vs
  `coaches`, rejecting all ISO currency codes) compute without word lists while differing nouns (`coaches` vs
  `wagons`) refuse; balance-on-date exceptions in `deck_ask.py` and `calculate_tool.py` exclude flow metrics
  such as `Capital expenditure` and cash flows. Adjusted vs reported is tracked independently of `nature`
  (including `guidance_vs_actual`), `period_type` is parsed/contradiction-checked from printed period labels
  when omitted, `quarter_shift` requires `period_type == "quarter"` on both inputs, and `subtract_subperiod`
  requires known flow period types plus strict shared-boundary containment (never overridden by a matching FY
  label when dates contradict). Printed ranges (`"5 to 6"`, `"2.5-3.5"`) and bounds (`"< 4%"`, `">= 15%"`)
  are supported in guidance ops (`range_relation`, `threshold_met`). Four over-refusal fixes (each with >=10
  refusal-trap tests in `test_deck_calc_overrefusal_fixes.py`; none is ever sure):
  (a) an `unconfirmed_part` hint that provably IS the issuer itself — legal-suffix-trimmed name, symbol, verified
  alias, or all-caps acronym of the issuer's own words (`measures.is_issuer_itself`) — is whole-company scope
  with `unconfirmed_part_matched_issuer`; a subsidiary/JV/geography/brand/segment merely sharing a word
  (`Anupam Europe`, `Gland US`, `Grasim Paints`, `Adani Airports`, `Tata Chemicals Europe`, ...) still refuses.
  (b) Operating top-line labels (`revenue`, `revenue_ops`, `Revenue from operations`, `Total operating revenue`,
  `Net Sales`, `Revenue from contracts with customers`) may compare when printed labels differ unproven: compute
  with `comparable: true` and `measure_labels_differ_unproven: '<label A>' vs '<label B>'` naming both.
  `Total Income`/`total_income` (incl. other income), gross/export/segment revenue, other/interest
  income, EBITDA, PAT and operating profit vs revenue still hard-refuse `measure_mismatch`.
  (c) Compact amount+unit strings parse in `units.py` (`split_amount_unit`/`normalize_embedded`): `22MnT` =
  22,000,000 MT (comparable with `21.96 MnT` and `21,960,000 MT`), `22MT` = 22 MT, `22M`/`22 Mn` = million scale
  (never mass), `5.5MTPA`/`120KTPA` as annualised mass; an embedded unit contradicting the unit/scale column
  refuses `unit_contradiction`, and malformed (`22..5MnT`), ambiguous (`22T`) or unknown (`22XCG`) suffixes refuse.
  (d) A range input stays a range in every op (`delta`, `pct_change`, `guidance_vs_actual`, `guidance_pct_diff`,
  `ratio`, `margin_pct`, `spread_bps`, `subtract_subperiod`, `days_ratio`): exact interval arithmetic returns
  `result_range: [low, high]`, `is_range_result: true`, `value: null` (never a midpoint — actual 18 vs guidance
  15–20 gives `[-2, 3]`, `guidance_pct_diff` `[-10.0, 20.0]`), always cautious with `range_input`.
  Inverted ranges, FY spans (`2025-26`), zero-crossing denominators/bases and overlapping `rank` ranges refuse.
  A blank unit on an operational count metric (`Labs`, `Stores`, `Beds`, `Coaches`, ...) is inferred
  (`unit_inferred_from_metric`) only when both metrics prove the exact same count noun and no side states a
  conflicting unit; differing nouns and financial metrics never infer.
  No unit at all (`pct_change` only, `_same_chart_series`): two periods of the same length of one series on one
  chart (same deck, page, region, measure, series, entity, qualifiers; plain numbers; no currency; not a percentage)
  compute with `unit_not_stated_same_chart`, because whatever the unit is, it cancels. Never across charts,
  companies or row names, and never for `delta` or `ratio`.
  A balance under a year heading (`_balance_column_year`): "FY26" over inventories, net worth or net cash read as a
  balance on a date is 31 March 2026 (31 December for CY), not `period_type_contradicts_label`. Only a balance-sheet
  item, a label that is the year and nothing else, the date on that year's last day and over when the deck was filed;
  flows, averages, day counts and "A : B" ratios still refuse.
  `signs_follow_different_conventions` (every op but `quarter_shift`, `_sign_convention_conflicts`): one operand
  below zero and another not is refused by default. It computes only when the item below zero can truly change sign
  (profit or loss at any level, exceptional items, other income, net debt or cash, net worth, other equity, cash
  flow totals, change in working capital or cash, tax, margin, growth, spread, a variance, a price lag, share of
  associates, income/expense net). Standing in one table proves nothing: a bridge step or an outflow stands beside
  levels in one chart. A single payment or receipt (capital expenditure, dividends paid, tax paid, a purchase) is
  not a cash flow total. A line that says it is a deduction, beside one that does not, is always refused.
  `bridge_step_is_not_a_level` (every op, `_bridge_step_conflicts`): a step of a bridge chart takes part in no
  calculation (delta, pct_change, guidance, ratio, margin, spread, rank, subperiod, quarter_shift), against a
  level or another step, same or other deck or company; the reason says its direction may be shown only by
  colour. A figure is a step when (1) on one page, opening figure + the rows between = closing figure of the
  same item and unit, within rounding, the steps carry no single period of their own and at least one sign set
  fits (`_adds_up` / `_bridge_fits`; two or more steps, in reading order), or all steps carry the closing period, stand
  in one named chart with both ends and add up as printed (any sign set if the chart is called a bridge or build-up);
  or (2) its own text says bridge step / component / item / bar (increase or decrease), or its series is the legend
  entry Increase or Decrease, and not opening, closing, subtotal or total; or (3) its period is
  a span ("A to B", "A vs B") and the page shows a bridge, walk or waterfall, and its own text does not say
  opening, closing, subtotal or total; or it has no period and its own text says so. Percentages, margins and
  growth are never steps. Additions to a capacity (beds, stores, branches, fleet too) are treated the same: rows of
  one item and unit, one after another, with no series names, whose first figure + additions = total as
  printed, with three or more additions within one unit of the last digit for rounding (`_capacity_additions`), or a row whose qualifiers say added, further plan, debottlenecking or expansion;
  and an item called an addition never compares with a standing capacity, except as a ratio. `_proven_bridge_signs` works out the sign (+1 or -1) each unsigned step must take when
  opening + steps = closing fits exactly one set of signs within rounding; two or more sign sets prove no
  direction. Stored values are never changed and calculate returns no single-figure quote. Two endpoints
  (opening, closing, subtotals) stay usable, only with equal period length, as everywhere.
  (e) Slide-proven actuals: in `guidance_vs_actual`/`guidance_pct_diff`, an actual-side input tagged
  `nature="guidance"` is accepted only when the slide proves it is an actual — (i) its own label
  (metric/qualifiers/evidence) says actual/achieved/reported with no banned forward-looking word, or
  completed-action evidence (`added`, `opened`, `expanded`, `delivered`, `completed`) in a period already
  ended; or (ii) the period ended before the deck filing date (stored `period_end`, else derived from the
  period label or deck quarter) AND the same slide holds a separate target row for the same base metric.
  Astra-review hardening: strict `period_end < filing date` applies on **every** route (same-day/future
  periods refuse even with an `Actual` label); global denials run **before every route** — a two-target
  slide (`initial/revised/original/updated target|guidance` in heading/text) refuses immediately
  (including the label route), and strong guidance/forecast **stems** (`forecast\w*`, `plan\w*`,
  `project\w*`, `estimat\w*`, `provision\w*`, `revis\w*`, `guid\w*`, `budget\w*`, `outlook\w*`,
  `expect\w*`) in the candidate's own metric/qualifiers/evidence block all routes (`actual forecasted`
  in evidence blocks the sibling route too), with the full stem set incl. `target\w*` additionally
  overriding any `actual` wording (the completion route keeps the incidental `targeting` gerund in
  expansion prose from blocking; a sibling target row's own `target` wording never blocks);
  route (ii) refuses two-target slides (`initial/revised/original/updated target|guidance` in heading/text)
  and requires positive actual/achieved/reported evidence on the slide. Accepted results stay cautious
  (`actual_tagged_guidance_slide_proven`) and return `guidance_cell`, `actual_cell` and
  `slide_proven_actual` (reason, label, headings, derived end, filed date). Period-not-ended, banned wording,
  single-column/no-heading and estimate readings still hard-refuse (`test_deck_calc_slide_proven.py`,
  `test_deck_calc_astra_blockers.py`).
  (f) Full-precision readable scaling: a non-zero result is never rounded to `0.0` (`_out_num` keeps full
  precision below the 4dp display rounding; exact zero stays `0.0`). Tiny money-per-unit results rescale to the
  plain currency unit (`INR Cr per MT` -> `INR per MT`, `<CUR> mn per X` -> `<CUR> per X` when `|value| < 0.01`)
  with the chosen unit stated in both `unit` and `formula` (`_readable_value_unit`), and the
  displayed operands rescaled to that same unit so the formula recomputes to the printed result
  (`_readable_scale`/`_formula_term`).
  (g) General count-unit normalization (`_custom_unit_stem`, no hardcoded nouns): possessive/plural
  abbreviations (`PSC's`/`PSCs` -> `psc`, `ATM's`/`ATMs` -> `atm`, `SKU's`/`SKUs` -> `sku`), parenthesised
  abbreviation units, generic plurals and centre/center equivalence share one `custom:<stem>` dimension;
  metric-derived abbreviation nouns (`No. of PSCs`) feed the blank-unit inference of (d). ISO currency codes in
  possessive/plural dress (`USD's`, `XCG's`, `INR's`, `USDs`) are still rejected as count units
  (`test_deck_calc_precision_count.py`).
  (i) `delta`, `ratio` and `sum` of two companies only with `across_companies: true` (docs/DECK_ASK.md; `sum`
  exists for two companies only): all the op's checks and all rank checks; without it `company_mismatch` as before.
  Total Income against operating revenue follows rule A below, with and without the flag, and says so in line 1.
  Round 5 (25 Dec 2026): **a contradiction refuses; what a slide does not say gives the number with `not_proven`
  first in the reply**, one plain line per point (company, slide, printed words), `say` opening "NOT PROVEN:".
  Unknown, so answered: period dates not confirmed while every printed label, stored or slide-level end date agrees
  (`_period_not_contradicted`; a label naming two years refuses); basis or whole company not said; standalone
  against not said (ratio); a bare "Cr"/"Lakh" beside a rupee figure on a slide with no foreign-currency sign; names
  that differ inside one known money family; "excluding other income" on a revenue line; "incl. <Name>" on a
  consolidated line. A rate (margin, per cent, growth) always says its divisor is not proven the same.
  Still refused: a named or possible part, consolidated against standalone, different periods or lengths, another
  measure (`other_measure_across_companies`: a rate under another name; an amount outside one known family),
  adjusted against reported, and a row without a stated basis when another page of its deck prints this measure and
  period more than 5% apart, segment bars aside (`_other_amount_in_deck`: an unnamed subsidiary's table).
  The same for a margin, also when the reader names the issuer, and through its page: a margin is refused when the
  revenue or profit beside it is not the one other pages print (IndiaMART's Busy slide, Reliance's Oil to Chemicals). Any row
  is refused when its page prints a revenue or profit less than two thirds of another page's for the same period: the
  largest is the company's (Reliance's Media slide).
  Known limits: a subsidiary's table with no name on it and no second figure in the deck would be answered with
  only the "not said to be consolidated or standalone" line.
  (j) Every operation between two companies (`rank`, `ratio`, `pct_change`, `margin_delta`, `delta`) refuses
  `part_against_whole_or_other_part_across_companies` when a row names a part (scope, hint, the reader's `entity`)
  that is neither the issuer nor a word for the whole, unless both rows name the same part; a bare "segment" or
  "plant" names nothing and refuses. The slide title, heading, series and qualifiers must hold only words known to be neutral
  (`_NEUTRAL_HEADING_WORDS`), dates and neutral phrases, and the whole name of the measure, the issuer or the named
  part (single words of the issuer's name are not enough: "Chemicals" may be a segment). Every other word, number or
  letter refuses ("Top 10", "Block A", "Cash sales"), so a missing word costs an answer and never gives a wrong one.
  Never add a word that can also name a place, product, customer, facility or kind of business; add the harmless
  phrase (`_NEUTRAL_PHRASES_RE`). `margin_delta` keeps an unknown qualifier cautious, as before.
  Needless refusals lifted on 24 Dec 2026, each by a positive proof only: the issuer's own initials of three letters or
  more ("AEL: Consolidated ..." in a deck of Adani Enterprises Limited); a slogan as slide title when the same deck
  prints the very same figure (measure, amount, basis, printed period) on a page that is plainly the whole company's
  (`_whole_on_another_page`); "Net Sales" and "Net turnover" beside "Revenue" in a margin (never "Net revenue" or
  "Gross sales"; `measure_labels_differ_unproven` stays); and "Profit for the period (V) = (III - IV)" as profit after
  tax. Production against dispatches stays refused.
  `ebitda_with_and_without_other_income_across_companies`: one EBITDA includes other income and the other leaves it out
  or does not say (`_other_income_in_ebitda`). Proof, in this order: the row's own words; the slide's words around
  "EBITDA" (footnote, definition); the deck's own statements, all alike: total income less total expenses (or less the costs listed between the two lines), or EBITDA
  less interest and depreciation against profit before tax (after a share of joint ventures). Neither side said: cautious.
  `maturity_mismatch_across_companies`: the slide puts one figure under current (short-term) and the other under
  non-current (long-term) items, or says it for one side only. For investments, loans, borrowings, provisions, lease
  liabilities and other assets / liabilities whose row says nothing, the last such heading above the row's own line
  on the slide counts (`_slide_section`); a heading with figures of its own is a subtotal and opens no section, and a
  slide with both headings where the line cannot be placed is refused.
  `deck_contradicts_itself_across_companies`: the same deck prints this money figure (same settled period, same
  measure, whole company) with another value, or the same amount under the other basis on another page
  - whole printed lines are compared, revenue, sales and total income as one, so a chart under a consolidated
  headline whose bars are the standalone statement is refused, while a statement that another page of its basis
  bears out stays -
  (`_printed_otherwise`; 1.4% of whole-company rows in 60 decks).
  Owners' profit and total profit are two lines, not a contradiction (`_minority_bridge`): the same page prints both
  and the minority's share, and total less owners' share equals it. The same figure printed elsewhere as plain "PAT"
  is then accepted too. An owners' figure is let through only when every profit compared says it is the owners';
  when one says so and another does not, `one_profit_is_the_owners_share_and_the_other_is_not_said_to_be` is flagged.
  Without the printed share, or if the arithmetic does not close, it stays refused.
  `note_lost_across_companies`: the reader kept only the mark of a footnote, or the same issuer's same amount and
  period is stored elsewhere (known by `as_of`) with an adjusted / before-exceptional note, or the slide's own text
  says in a sentence or marked footnote that this profit figure leaves out exceptional or one-time items
  (`_slide_note`; a table label such as "Profit before exceptional items" is not a note, and a note about the
  figure printed as "Adjusted" does not touch the reported one). All this holds also when the scope is settled as company, and for the `entity`,
  `region`, `series`, `qualifiers`, `slide_heading` and `other` of a manual input (its slide title is also read from the store). Then positive evidence of the whole company is needed,
  else `whole_company_not_proven_across_companies`: settled company scope; for money consolidated / standalone
  printed on the row or matched to a filing; for a count (beds, MW) the issuer's own name on the row or a company
  hint. `rank` between companies still needs this proof; `delta`, `ratio` and `sum` asked across companies say it
  instead (round 5 above).
  Targets (round 5): `progress: true` also lifts the period-end and period-length refusals when the target's period
  ends after the result's, and a refusal that has an option (`progress`, `across_companies`, `revised_filing`,
  `range_point`) names it in `how` (`_options`). "Target annual revenue" is revenue. A long company name one letter
  off, the issuer's initials and "across all brands and geographies" are the company. A target and result with
  empty or unit-like units that count one noun ("doors", "stores") named in a metric and on both slides are one
  measure (`_same_counted`; any other metric word, such as "franchise" or "production", refuses). A count milestone
  and the total on one slide that says the milestone was met needs no period (`_met_milestone`).
  A figure's own words "vs (PQ)", "B/(W) LY" and "corresponding quarter previous year" are comparisons, not its label.
  (h) `margin_delta` (4 inputs `[a_num, a_den, b_num, b_den]`): `(a_num/a_den*100) - (b_num/b_den*100)` in
  `percentage points`, always cautious with both legs explicit (`leg_a`/`leg_b`: margin %, numerator/denominator
  cells). Plain `differences` lists raw stored field differences. Works same-company across periods and
  cross-company for the same period.
  Hard-refuses: mixed-company legs (`company_mismatch_within_leg`: numerator/denominator from different
  issuers, or unverified issuer), cross-leg basis difference (incl. unstated-vs-explicit), cross-leg
  period-type difference, cross-company period mismatch (exact `period_start` when present, exact
  `period_end`, same quarter/half/FY label part, label-vs-end-date agreement e.g. `Q2 FY26` cannot end
  2025-06-30), intra-leg start/end/label mismatch, denominator contradiction (`revenue_ops` vs `total_income`;
  operating `revenue` vs `revenue_ops` computes cautious with both labels flagged in `differences`),
  conflicting cross-leg metric-label modifiers (gross/net, excluding, geographic/dash-suffix asymmetry;
  different event labels and note/heading contradictions use the shared gate below; differing non-trivial
  denominator wording is named in `differences` with both labels shown),
  numerator contradiction (incl. adjusted-vs-reported via the nature gate), zero/negative denominator,
  intra-leg currency/unit mismatch, segment-vs-company scope, and range **and bound** inputs
  (`test_deck_calc_margin_delta.py`, `test_deck_calc_astra_blockers.py`).
  (i) Over-refusal fixes 3 (only provable loosenings; every case in
  `test_deck_calc_overrefusal2.py` also runs in reversed input order; every answer stays cautious):
  A. `Total Income` vs operating revenue computes for `margin_delta` denominators and cross-company
  `delta`/`ratio`/`rank` only when both operands are verified company scope, canonical issuer scopes,
  explicit agreeing basis, and known identical resolved period dates/type; `comparison` line 1 and
  `differences` entry 0 state the plain difference (`company 1 uses Total Income (includes other
  income), company 2 ...`). Same-company over-time top-line pairs look up the matching measure in
  every involved period by resolved dates in any deck of the same issuer (never by printed label);
  a match refuses naming `topline_matching_measure_fact:<id>`, unsettled dates refuse
  `topline_matching_measure_date_unsettled`. Two issuers never match through equal part/project
  names; other ops, non-operating measures, part scopes, basis/period contradictions still refuse.
  B. Taken back to main: `deck_labels.learn_parts`/`scope_of` and issuer-hint behaviour are as on
  main; parent logo rows cannot override segment tables, and practice-like leading-`The`/parent
  cases stay refused.
  C. Taken back to main: no per-denominator unit fallback; main's unit refusal stands and adds
  `unit_per_denominator_missing_input_<i>: 'per <denominator>'` naming the printed denominator
  phrase (e.g. occupied bed) when one unit carries `<base> per <denominator>`.
  D. Every refusal carries `operands` (operand number, fact id, exact printed name/amount/unit/period,
  metric, nature, entity, deck/page) in input order; counted-addition vs guided-addition and
  production vs dispatch refusals keep refusing while quoting both printed figures.
  E. An unsettled/company entity with one trailing `(consolidated)`/`(standalone)` is accepted only
  when the whole suffix-stripped name equals the deck's registered company name
  (`_registered_name_key`: only case, spacing, `&`/and and the spelling of legal words such as
  Ltd./Limited are neutral; all other punctuation, scripts, place words, numbers and legal forms such as
  LLC count, so they refuse; no short names) and the suffix agrees with the row basis; missing row basis gets
  the suffix basis with `hint_basis_from_entity_name`, conflicting explicit basis refuses
  `*_basis_mismatch`, real parts keep scope, everything else as main.
  F. Same-issuer, same-scope, explicit-same-basis quarter-vs-year `margin_delta` only (margin against
  margin); `comparison` line 1 and `differences` entry 0 state `a quarter against a full year`,
  combined with A on that same line for one company (the same company is never called
  `company 1 / company 2`). Other period pairs, amount ops, cross-company date-hint relaxation,
  and F+A matching-fact refusals still refuse.
  Astra-review hardening also applies suite-wide: `rank` preserves exact `[low, high]` intervals for range
  entries (`value: null`, `value_range`, never a midpoint in entries or the comparison string); refused
  range `pct_change`/`guidance_pct_diff` return `absolute_delta: null` with `absolute_delta_range`;
  one shared `_round_interval`/`_interval_pair` (smallest precision 4–12dp keeping non-zero/distinct
  endpoints distinct, `-0` normalized to `0`; below 1e-12 it falls back to the exact unrounded endpoints
  displayed via repr/significant digits — never `[0.0, 0.0]`, equal endpoints, or `"0 to 0"`) formats both
  numeric interval endpoints and display strings identically, so distinct endpoints never collapse; every `formula` string uses precision-preserving formatting (never
  `0.0000%`/`-0.0000%` for a non-zero value). Approximate printed amounts (`~`, `≈`, `approx.`, `around`,
  `about`, `roughly`, `c.`, `circa` — `units.is_approximate_amount`) add `approximate_input` to
  `not_proven` in **every** op and remain cautious. Bound-vs-range guidance thresholds use exact
  interval logic with no midpoint (`meets_threshold`/`below_threshold`/`above_threshold`/
  `straddles_threshold` with `threshold_met: null` when straddling; range-vs-range straddles report
  `straddles_range`, `threshold_met: null`). A single pre-branch qualifier gate runs for every op
  and each margin leg: known contradictory meanings across inputs refuse, also inside brackets/quotes
  (plants, countries/geographies, currencies, quarters/dates, standalone/consolidated,
  continuing/discontinued, including/excluding and differing exclusion targets, gross/net;
  `guidance_vs_actual` role words guidance/target/outlook/actual/reported do not contradict):
  `qualifier_mismatch` for generic ops, `denominator_qualifier_mismatch` /
  `denominator_exclusion_mismatch` / `margin_delta_*` cross-leg codes for `margin_delta`, and
  `intra_leg_qualifier_mismatch` within a margin leg (the same gate also preserves legacy
  metric-label gross/net/excluding/geo/dash-suffix modifier refusals). A note/heading unit expression
  that contradicts the operand's stored unit/currency/scale refuses `unit_heading_contradiction`
  (e.g. `USD Mn` or `table header: INR crore` on an `INR Mn` fact, `USD` in a note on an `INR` field).
  Labels naming confidently different events refuse `measure_mismatch:different_events` using the
  measure map plus longest-specific-label-first text matching (`installed production capacity` /
  `manufacturing capacity` before generic production) with common variants: despatch/dispatch,
  delivered/delivery, manufactured/production, units, and bracketed `LT` annotations. Dispatch
  and deliveries/despatch share one event category; production/manufactured share another. When
  unsure (unknown pair, ambiguous match, or measure-map/text disagreement) calculate cautiously
  and show both labels in `differences`; never refuse on an unsure event reading. Every differing
  stored field's raw text is reported as `<field>: operand 1 = '<raw>'; operand 2 = '<raw>'` or
  `not stored`, with the plain `comparison` sentence naming what is compared.
  Retired 23 Dec 2026:
  `pilot_packets.py`, `pilot_runner.py` and `deck_tools_thin.py` (and their docs/tests) were removed;
  the fixed-packet arm survives only as historical A/B evidence compared by `ab_compare.py`.
- `reality_engine/scripts/deck_second_order/cli.py`, `reality_engine/scripts/deck_second_order/__main__.py` — CLI entry point (incl. `ingest-deck-store`).
- `reality_engine/scripts/deck_second_order/exam_eval.py` (docs: `docs/DECK_EXAM_EVAL.md`) — deterministic blind-exam answer validator (`validate-answers`, aligned directly with the `deck_ask.py` tools-brief JSON schema, `batches.json` / evidence SHA-256 verification, and timezone-aware PIT citation pre-check), Grader 1 / Grader 2 / Neon `depends_on_totals_check` packet bundler (`build-grading-packets` with fail-closed `FREEZE.sha256` verification), and exact `docs/DECK_ACCEPTANCE.md` asymmetric release-gate scorer (`score` with `--grader2` + `--neon` dual-grading, Cohen's kappa, mandatory raw-slide flags, and `--adjudicated` overrides).
- `reality_engine/tests/test_deck_ask_calculate.py` — pytest suite for `deck_ask.calculate` (dev60 traps D051–D056 shapes, contradiction vs `not_proven` semantics, basis overlay identity/PIT, ranges/bounds, `subtract_subperiod`/`quarter_shift`/`days_ratio`, short company names, compact `read_slides`, CLI trace logging) and the `ab_compare` tools brief/report.
- `reality_engine/tests/test_deck_calc_overrefusal_fixes.py` — the four over-refusal fixes above: positive cautious computations plus >=10 still-refusing trap tests per cause (a) issuer-word subsidiaries/segments, (b) `total_income`/gross/other-income/segment vs operating revenue, (c) ambiguous/conflicting compact units, (d) midpoint/inverted/FY/zero-crossing/differing-noun ranges.
- `reality_engine/tests/test_deck_calc_overrefusal2.py` — over-refusal fixes 3: all review reproductions plus >=6 synthetic cases per rule (stored schema and manual), every case also run in reversed input order; one test asserts status/value/refusal symmetry. Only old test change kept: `test_deck_calc_margin_delta.py`'s third trap uses a second issuer because same-issuer quarter-vs-year margins are now allowed under F; the B/C changes to `test_deck_calc_overrefusal_fixes.py` and `test_deck_calc_astra4_blockers.py` in a3d1bfecf were reverted to main.
- `reality_engine/tests/test_deck_exam_eval.py` — 52-test pytest suite covering all `exam_eval.py` subcommands, timezone PIT, `--neon` totals-check dual-grading, simultaneous gates.
- `reality_engine/tests/test_deck_second_order.py` — 44-test pytest suite (synthetic tests for every operation/alignment dimension/unit conversion, the approved-list collision/promotion regression over the real 5,798-row list, same-deck conflicts including empty-vs-named company scopes, multi-basis `basis=None` profiles, negative-base growth and no-measure `quarter_diff` rules, plus read-only real `labelled.jsonl` adapter and `ans2.db` smoke tests, skipped gracefully when absent).
- `reality_engine/tests/test_deck_second_order_bridge.py` — bridge pytest suite: synthetic `deck_store.py` schema → `ingest_deck_store` (canonical `presentation_fact_all` PIT/supersession, `classify_reader_status` via `deck_answer_store.mark_figure`, `periods.period_label` CY/FY calendars), `basis_match` overlay only on empty basis with full-timestamp `basis_filing_date` PIT, `calc.*` scope/measure gates, future doubtful deck zero-leak, and `quarter_diff` future-deck cutoff.
- `reality_engine/tests/test_deck_basis_match.py` — existing XBRL basis-match suite merged from `main` (`2d2e0e13`), run alongside this layer.

### Scope of calculator inputs (26 December 2026)

`reality_engine/scripts/deck_second_order/calculate_tool.py` checks every resolved operand before returning
arithmetic. This includes both margin legs, rankings, revisions, manual slide inputs and quarter shifts.
The dated filing overlay and issuer identification run first. The calculator calls
`reality_engine/scripts/deck_second_order/page_scope.py` before the existing basis and scope checks.

- One page can hold several businesses. The checker looks for a common printed row or chart,
  named cards, or a shared financial table. A series with one filing match can supply a missing basis
  for the calculation only when the two different values line up with the two different printed periods.
  For a table with the metric down the centre, both period headers and matching subcolumns have to line up.
  Conflicting basis text or a contrary hint prevents that inference. The source is recorded as
  `same printed series as filing match`. The raw basis and stores are unchanged.
- Separate pages need evidence for each operand, such as settled company or named scope, a dated filing
  match, a named business in the body or legend, or a labelled statement with its figure.
  Matching titles and issuer logos alone do not qualify. A guidance table can also show the actual
  from a highlights page beside its target. A comparative row with both amounts under the matching
  periods can establish a shared series across pages of one issuer. It cannot supply a missing filing basis.
  A missing reader hint can match an issuer hint when both stored entities identify that issuer and the
  comparative or both printed, basis-labelled issuer panels corroborate it. This leaves settled scopes,
  named parts and raw fields unchanged.
- A different business, conflicting before/after marks on one-time items, or quarter against YTD
  can veto matching fact labels. The period checks retain the explicit margin contrast and guidance
  rules. Two prints of the same period and metric on different pages of one deck cannot establish growth.
- `_scope_conflicts` still checks effective scope, named parts, titles, panels, series, exclusions and
  printed basis. A nameless hint cannot establish a settled company match. Different wording can still
  withhold a correct answer. The page evidence comes from stored text, without rendering images.

`reality_engine/tests/test_deck_calc_page_scope.py` covers both orders of the six independent challenges,
an additional logo-only pair, six positive controls, and synthetic table, chart and period examples.
The synthetic restatement tests supply company scope on matching lines to isolate the revision check.
The scope and single-company tests supply printed rows for otherwise unlabelled inputs.
`test_deck_calc_overrefusal_fixes.py` supplies a printed consolidated statement for the issuer hint tests.
`test_deck_calc_two_companies.py` prints the unitless chart used by the single-series control.
`test_deck_ask_revisions.py` settles the synthetic company status and aligns page titles and panel
labels so that the test still exercises conflicts between a headline and a table and all alternative ratios.

Coverage in `reality_engine/tests/` includes `test_deck_calc_scope_consistency.py` (the three reported
pairs, both orders, consolidated replacements and synthetic controls), `test_deck_ask_calculate.py`,
`test_deck_calc_overrefusal2.py`, `test_deck_calc_single_company_guards.py` and
`test_deck_calc_two_companies.py`. `test_deck_calc_astra4_blockers.py` preserves the raw differences on
refusal. `test_deck_calc_refusals_p4.py`, `test_deck_calc_refusals_p5.py` and
`test_deck_calc_restatement.py` distinguish scope refusals from prior cautious answers and restatements.

### Page evidence replay (26 December 2026, second round)

The public tool refused all six mixed pairs in both orders. The three previous Gland traps still
refuse and the consolidated replacements answer. Grasim page 30 is labelled Building Materials in
the legend, distinct from Cellulosic Fibres and Other Businesses. The two Reliance pairs lack
positive common business evidence. Bajaj distinguishes before and after one-time actions.
UBL compares quarter and YTD tables with date-only column labels.

| Original answers replayed | Calls | Answered | Refused |
|---|---:|---:|---:|
| Pilot | 1,058 | 876 | 182 |
| Across decks | 337 | 116 | 221 |
| Across companies | 101 | 23 | 78 |
| Open benchmark | 367 | 302 | 65 |
| Total | 1,863 | 1,317 | 546 |

Zero arithmetic discrepancies in 1,317 independent Decimal checks of the printed inputs, using
0.00005 absolute tolerance. No returned value changed from the original replay. The six challenges
are outside these calls. The saved outputs have no comprehensive independent scope grades, so the
number of semantic errors among the 1,317 is unknown. Hold for independent review.

Compared with e497f7a39, 15 calls recovered and 239 more refused. The first refusal reason for 204
was missing positive scope evidence, 28 segment conflicts, six reporting windows and one treatment
difference. The 15 recoveries answered through the uncached public tool in both orders. Of the
reviewer's 40 previously refused examples, all 12 defensible refusals stand. Five of 28 unnecessary
refusals recovered (Gland PAT, Anupam, Exide, Redington and Suzlon). The remaining 23 are a known
coverage loss. The old mismatch checks remain active, including wording differences on headings.

Evidence under `D:/RealityEngine/controller/command/reviews/calc_scope_r2_20261226/`:
run `final_sweep.py branch` from the checkout, then `score.py`, `review40.py`, `arithmetic.py`
and `public.py`. The scorer checks multiplicity across all 2,767 inputs against the earlier folder,
including 904 previous refusals, none newly answered. `results.json` holds the 1,863 outcomes and
`review40.csv` maps the independent sample. The pilot stores were read only.
`same_period.py` replayed the 106 formerly answered same-period probes from the independent
review. All 106 now refuse a percentage change across pages. These probes are separate from the
1,863 calls and do not constitute 106 graded errors.

Verification on Windows passed 1,590 calculator and second-order tests and 166 integration tests
(revisions, fourth period round, measure scope and retrieval). The runner logs are `calculator.log`
and `integration.log` in the same review folder.

### First scope replay at e497f7a39 (historical)

Use the same inputs on the base and the branch. The calculator's final output guard stays on. Store reads
use `connect_ro` and the adjacent `basis_match.db`. The three pilot presentation stores are
`deck_dev60_v2_20261223/dev60_v2_run`, `deck_exam2_answers/run` and `deck_exam3_20261224/run2`
under `D:/RealityEngine/experiments`. No store was copied or modified. Only saved operand IDs were replayed.
Historical tool traces contain input counts but omit the IDs, so these counts describe the saved replay
corpus. They cannot measure all historical traffic or the correctness of every refused pair.
The baseline is canonical main at 079a82281. The later retrieval integration did not change the calculation
engine. The 20 selected refusals were checked again through the public tool without the replay cache.

The four input lists in `D:/RealityEngine/tmp_review` are the prior pilot pairs
(`calc_r3_scratch/count_r3.json`), cross-deck pairs (`cross_deck` rows in
`calc_fix2_scratch/single_fix2_v2.json`), two-company deltas (`p5b/rand800_new.json`), and open
benchmark calls and reconstructed pairs (`calc_fix2_scratch/open_bench_fix2.json`). Use the saved cutoff
for the benchmark and 2027-01-01 otherwise. The review folder
`D:/RealityEngine/controller/command/reviews/calc_scope_20261226/` has the runner `final_sweep.py`
(argument `branch`, run from the checkout), `compare.py`, and the full before/branch results.
The sample rows with prior values and reasons are in `samples.csv` beside `public_check.py`.
Run `compare.py` after replay to check that every input was accounted for.

| Saved inputs | Calls | Answered before | Answered after | Newly refused |
|---|---:|---:|---:|---:|
| Pilot, same deck | 1,200 | 1,058 | 999 | 59 |
| Across decks | 400 | 337 | 164 | 173 |
| Across companies | 800 | 101 | 30 | 71 |
| Open benchmark | 367 | 367 | 348 | 19 |
| All calls | 2,767 | 1,863 | 1,541 | 322 |

Across 2,665 distinct requests (store, operation, ordered IDs, cutoff and peer flag), 318 of 1,761 formerly answered requests now refuse. All 1,443 retained results match exactly. No earlier refusal became an answer.

- dev60 lost 97 of 631 answers in 868 calls.
- exam2 lost 209 of 870 answers in 1,499 calls.
- exam3 lost 16 of 362 answers in 400 calls.

The reported Gland pairs are separate probes. Both orders now refuse for 31330/16889, 41842/31330 and 9038/31350. The consolidated replacements 8961/16889, 41842/8961 and 9038/9042 reproduce all three reviewed results.

Twenty selected old answers now refused, including likely unnecessary refusals. Rows are percentage changes
unless noted. Labels refer to the resolved operands, including any filing match. These are examples of
changed decisions, not twenty independently graded errors. Clear differences include Europe against
the US, Reliance against JioStar, and DCCDL against DLF. Check potential lost answers first where a
panel repeats TEIPL or the Ascent exclusion, and where the title is a registered address or a slogan.

| Store | Fact IDs in input order | Evidence for review |
|---|---|---|
| dev60 | 31587, 17195 | Gland revenue, Europe vs US markets |
| dev60 | 9061, 31254 | Gland total income, Base Business named in only one entity field despite similar titles |
| dev60 | 31245, 16943 | Gland other income, inconsistent Base Business labels on similar pages |
| dev60 | 30146, 5815 | Lloyds Cash PAT, only one panel repeats TEIPL although both titles name it |
| dev60 | 5606, 5410 | Lloyds total income, company scope on one side only |
| dev60 | 9100, 9097 | Gland PAT, only one basis settled as standalone |
| dev60 | 16120, 16058 | Anupam EBITDA, only one scope settled as company |
| dev60 | 34472, 13227 | Lloyds, Iron Ore vs Product Wise Iron Ore panel wording |
| exam2 | 155346, 71976 | KFin ESOP expenses, only one panel repeats the Ascent exclusion in both titles |
| exam2 | 29868, 144493 | Reliance investment income vs JioStar |
| exam2 | 62683, 183322 | Netweb shareholding delta, only second entity names Promoter Group, 2023-08-13 |
| exam2 | 167421, 14933 | Ramkrishna EBITDA, one-sided company scope and differing exclusion descriptions |
| exam2 | 129933, 61474 | Peer EBIT delta, standalone vs unstated |
| exam2 | 80208, 108688 | Peer tax delta, consolidated vs unstated |
| exam2 | 72973, 156436 | KFin expense, different registered office wording in page headings |
| exam2 | 160221, 93314 | PGEL guidance against PAT, only actual has consolidated basis, 2025-08-08 |
| exam3 | 51678, 51589 | DCCDL PAT vs DLF Limited |
| exam3 | 66385, 66386 | Exide EBITDA, only one standalone basis |
| exam3 | 111304, 110687 | Enser EBITDA margin, one-sided basis and scope |
| exam3 | 95014, 94561 | Aeron EBITDA, different promotional titles |

### Guards between two figures of one company (25 December 2026)

`_single_company_guards`, every operation except `quarter_shift`, when all inputs are one company:

- `maturity_mismatch`: current against non-current, or said or placed for one side only. Not for margins; for
  `ratio`, `days_ratio`, `spread_bps` only when both lines have the same name.
- `owners_share_vs_total_profit_mismatch`: one profit after tax is the owners' share (name, qualifier or series,
  `_is_owners_profit`; "after minority interest" counts, the minority's share does not) and another is not said to be.
- `deck_contradicts_itself`: `_printed_otherwise` on the two-company path; for one company (`operands` non-empty)
  it refuses only the cross-basis check (`also_printed_as_<other_basis>`), leaving same-basis second amounts to
  `_twin` as suspected doubts. An owners' figure passes where the deck's statement page prints that same figure
  beside the total, also when no minority line is printed there (Grasim).
- `subsidiary_heading_mismatch`: one slide is headed "<name> (Consolidated|Standalone)" for a name that is not the
  issuer (`P&L` ignored) and the other figure does not name it.
- `ebitda_with_and_without_other_income`: one includes other income, another leaves it out or does not say.
- Suspected doubts (`_twin`, owners' share left open, `note_lost`): ANSWER with `max_confidence: "cautious"`,
  `not_proven`, `alternatives` (amount, page, printed label/heading, and `"the deck prints two amounts for this line;
  it does not say which one this is"`), and `say` beginning `"NOT PROVEN (not sure): "`. `_twin` shares
  `_metric_kind`, skips stored same-page conflicts (`calc_guard_output`), same-page operands, rounding within 5% or
  precision, `impact` columns, cash-flow vs non-cash-flow rows, opposite `incl.`/`excl.` qualifiers, and non-total
  components of a stacked bar chart.

Measured on 25 December 2026 (round 3): five held wrong answers refused (VBL, PRIVISCL, GRASIM, two LLOYDSME), eight
held right answers unchanged (`verify_fix1.py` 13/13); 1,066-pair replay (dev60/exam2/exam3): 1,063 answered, 3 newly
refused (2 rightly), 23 answered with `alternatives` (16 real by independent reading).
800 two-company pairs: 101 answered, 0 newly refused, 0 value diffs; open benchmark `r13` identical to `main`.
Tests: `test_deck_calc_single_company_guards.py` and full calculator suite (`par_tests.sh`): 1,188 passed, 0 failed.

### Side database

Default path: `D:/RealityEngine/experiments/deck_second_order_20261222/calc_db/second_order.db` (override with `--db`; production store paths are refused). Tables:

- `deck(sha256 PK, isin, company_name, symbol, filed_date, deck_header, default_period, default_basis, default_scale, default_currency, source_path, replaced_by, replacement_filed_date)` — deck metadata and cover-note defaults kept for audit only; `replaced_by`/`replacement_filed_date` drive PIT supersession.
- `labeled_fact(id PK, sha256, page, slide_heading, read_source, metric_raw, measure_id, unit_family, measure_match, measure_allowed, measure_note, measure_source, sign_sensitive, amount_raw, amount_dec, unit_raw, currency_raw, period_raw, period_type, period_start, period_end, period_base, period_source, basis, basis_source, scope_kind, scope_name, scope_source, nature, nature_source, scale_value, scale_source, ends_after_filing, is_not_a_fact, is_doubtful, not_a_fact_reason, qualifiers, figure_kind, basis_filing_date)`.
- `page_text(id PK, sha256, page, slide_heading, read_source, text, UNIQUE(sha256,page))` + FTS5 table `page_text_fts`.
- `approved_measure(printed_key PK, printed_name, measure_id, unit_family, how, match, note, source)` — copied from the read-only approved registry at ingest so query-time gating is self-contained.

Loader rules: decks deduplicate by `sha256`; symbols/aliases resolve to permanent `isin` via the read-only controller `companies.csv` (or production DB fallback); nested `labels` from `deck-labels` and flat structured dicts are both accepted; `not_a_fact` and `is_doubtful` gate rows; a label with `source == "deck_default"` (period, basis, or scale) is ignored — stored unresolved with its source kept, and calculations fail closed as `not_comparable` with reason `missing_explicit_period` / `missing_explicit_basis` / `missing_explicit_scale` and a `deck_default_ignored` diagnostic. No response returns `answered_with_deck_default` (`uses_deck_default` is always `false`).

### CLI

```bash
python -m reality_engine.scripts.deck_second_order init --db SIDE.db
python -m reality_engine.scripts.deck_second_order ingest-jsonl --db SIDE.db --jsonl labelled.jsonl [--pages pages.jsonl] [--decks decks.json] [--max-rows N]
python -m reality_engine.scripts.deck_second_order ingest-pages --db SIDE.db --jsonl pages.jsonl
python -m reality_engine.scripts.deck_second_order ingest-ans2 --db SIDE.db --ans2 ans2.db [--max-facts N] [--max-pages N]
python -m reality_engine.scripts.deck_second_order ingest-deck-store --db SIDE.db --deck-store DECKS.db [--basis-match BASIS_MATCH.db] [--isins INE...,...] [--max-decks N]
python -m reality_engine.scripts.deck_second_order stats --db SIDE.db
python -m reality_engine.scripts.deck_second_order trend --db SIDE.db --isin INE144J01027 --measure Revenue --periods Q3FY25,Q4FY25 --basis consolidated --scope-kind company --nature actual
python -m reality_engine.scripts.deck_second_order delta|growth-yoy|growth-qoq|cagr --db SIDE.db --isin ... --measure ... --periods ...
python -m reality_engine.scripts.deck_second_order guidance-vs-actual --db SIDE.db --isin ... --measure ... --period FY25 [--fx USD/INR=83]
python -m reality_engine.scripts.deck_second_order quarter-diff --db SIDE.db --isin ... [--deck-a SHA --deck-b SHA] [--measure ...] [--text-query ...]
python -m reality_engine.scripts.deck_second_order peer-compare|peer-rank --db SIDE.db --isins INE...,INE... --measure Revenue --period FY25 [--allow-latest-fy]
python -m reality_engine.scripts.deck_second_order derived-ratio|derived-share --db SIDE.db --numerator '<JSON or @file>' --denominator '<JSON or @file>'
```

Every response contains `status` (`answered` / `not_comparable` / `not_in_presentations`), `formula`, `value`, `unit`, `reason`, `restatements`, `warnings`, `diagnostics`, `inputs` (full provenance per operand), and `uses_deck_default: false`; `not_in_presentations` also carries `searched_decks`, `searched_pages` and labelled `nearest_support`; `not_comparable` carries conflicting `inputs` with pages and deck headers. Decimals are emitted as exact strings in CLI JSON.

### Tests

```bash
python -B -m pytest -q reality_engine/tests/test_deck_second_order.py \
    reality_engine/tests/test_deck_second_order_bridge.py \
    reality_engine/tests/test_deck_exam_eval.py \
    reality_engine/tests/test_deck_ask_calculate.py \
    reality_engine/tests/test_deck_store.py reality_engine/tests/test_deck_basis_match.py \
    reality_engine/tests/test_deck_answer_store.py
```

### 350-deck live dry run (22 Dec 2026, side folder only)

On `D:/RealityEngine/experiments/deck_trial_20261222/store/decks.db` read-only plus
`D:/RealityEngine/experiments/deck_second_order_20261222/basis_match/basis_match.db` read-only, into
`bridge_test/trial350_so.db`:

- `ingest-deck-store`: **13.31 s**, DB **107,270,144 bytes** (102.3 MiB), **350 decks**, **10,738 pages**,
  **156,705 facts**, **2,436 `basis_overlaid`**.
- 31 synthetic blind dry-run questions (`dryrun_questions_v2_blind.json`, written only from deck metadata/ISINs:
  10 numeric, 8 prose, 5 peer, 3 missing-ISIN, 4 same-day timestamp `as_of`, plus 4-ISIN peer stress `DR031`;
  `trial350` has `max_decks_per_isin=1`, so no multi-deck single-ISIN stress question is possible) →
  `build-packets` **1.617 s**, 2 batches (25 + 6), 31 evidence files: min **368 B**, median **11,783 B**, max
  **24,371 B** (all <= 24,576 B); **2** truncated (`DR023`, `DR031`, notice preserved), **5** packets include
  prose-only slides, **3** show `matched to filing` basis; `batches.json` SHA-256 verified 31/31; **0** asked ISINs
  with held decks starved of slides.
- Before/after packet fixes: `DR004` (K.P.R. Mill) `10,300` → `6,048 B`, slides 4 → 2, cover letter p1 dropped,
  first slide p15 Consolidated P&L; `DR030` Cover Letter p1 dropped, first slide p46 Q2 & H1 FY24 Financial
  Highlights (`11,572` → `13,291 B`); `DR013` first slide cover p1 → P&L p16 (`13,992` → `11,774 B`, 0
  cover/awards pages, 32 → 0 repeated `| page:` fields); `DR022` first slide p8 → p9 Consolidated Financial
  Performance Summary (`24,402` → `23,457 B`, 70 → 0 repeated page fields, Pidilite p5 top row `amount: 5)` →
  clean numeric rows, 8 slides alternating Primo/Pidilite); `DR023` asked-ISIN coverage 2/3 (Annapurna missing) →
  3/3, first slide p9 `JHS)` → p8 Q1 FY23 Consolidated Financial Highlights (`23,023` → `24,371 B`, cover/awards
  pages 3 → 0, 53 → 105 facts shown); stress `DR031` 4-ISIN peer covers all 4 ISINs. Full v2 summary in
  `bridge_test/dryrun_verify_v2.json`.
- **v3 full-timestamp PIT + historical pre-retirement packet check (`bridge_test/v3/`)**: re-ran
  `ingest-deck-store` (350 decks, 10,738 pages, 156,705 facts, 2,436 `basis_overlaid`) and historical
  preflight checks → **8/8 checks PASS** (`blind_clean`, `batches_and_hashes`, `open_close_framing`,
  `brief_contract`, `zero_deck_default_leaks`, `zero_empty_scope_coercion`, `zero_pit_leaks`, `zero_isin_starvation`),
  eliminating 3 legacy same-day future-deck leaks (`DR027`/`DR028`/`DR029`) that pre-timestamp `filed_date` had hidden.
- Leak checks: **0** `deck_default` leaks in side store and packets, **0** empty-scope-as-company coercions
  (source `scope_value` None 69,394 / company 76,378 equals side `scope_kind` None 69,394 / company 76,378),
  **0** future-`as_of` deck leaks and **0** future-`as_of` `basis_filing_date` leaks; no hint columns stored.
- `figure_seen` & `reader_status`/`uncertainty` guards (23 Dec 2026): `store.py` consumes `presentation_fact_all`
  (preserving `figure_seen`, `reader_status`, and `uncertainty`, plus `live_until` supersession even when the
  replacement deck is absent locally). `store.classify_reader_status` delegates to `deck_answer_store.mark_figure`
  (no custom estimate-rehabilitation rule), excludes every `estimate`/`unreadable`/`none` row from calculations
  per `docs/DECK_STORE.md`, preserves printed `uncertainty` and canonical `figure_note` (including `no_text`),
  ranks printed figures ahead of estimates, sets `blocks_calc` for estimates/unreadable/none and `blocks_sure`
  for `picture` or `mark_figure()['sure'] is False` rows so calculations stay cautious.
- 6-way `measure_kind` & company-vs-segment separation (23 Dec 2026): `measures.classify_measure_kind` separates
  `amount`, `percent`, `growth`, `margin`, `per_share`, and `quantity` by unit before alignment or calculation in
  `align.py`, `calc.py`, and `calculate_tool.py` (`deck_ask.py`); `measures.is_company_entity_name` preserves
  issuer-named company totals (e.g. `Adani Power Limited`, `Piramal Pharma Limited`, `AVADH Sugar & Energy Ltd`)
  while keeping subsidiary/segment names separate. Regressions for all 8 `deck_tools_2add2ba1.md` cases live in
  `reality_engine/tests/test_deck_measure_scope_regressions.py`.

## 7. Refusals cured on 24 December 2026 (part 4)

Each rule needs positive proof; without it the pair stays refused. Code: `calculate_tool.py` unless named.
Tests: `reality_engine/tests/test_deck_calc_refusals_p4.py`.

- **Calendar-year quarter.** A column `Q2 2026` is read as April to June 2026 when the deck writes `Q2 CY2026` (the same quarter and the same year), never `Q2 FY...`, the store's quarter hint agrees and the quarter ended before the filing. `Q2 FY2027` against `Q2 CY2026` stays refused.
- **Printed ranges** (`units.py`): `10%-15%`, `+12-15%`, `8.8%-9.0%` are exact intervals. An input may carry `range_point` (`low`, `high`, `midpoint`) when the question asks for it (`delta`, `guidance_vs_actual` and `guidance_pct_diff` only); the result is flagged. A range whose period label is missing or differs from the other figure is refused (`range_period_not_proven_the_same`).
- **Achieved figure on a guidance slide:** only a column headed `Actual FY..` printed on the page, or the base of a printed growth (`over FY25 sales of ...`), with the period ended before filing.
- **Printed percent beats a money table heading.**
- **Table without a unit:** the unit is taken only when at least two lines of the same table, other than the line asked about, print the same amount, period and name elsewhere with one money unit, and the page has no scale word.
- **Revised filing:** `delta` with `revised_filing: true` (`deck_ask.py`, passed on by `deck_ask_store.py`), original first. Allowed only for the same company, metric, period and printed period label where the second filing superseded the first; the result names both filing dates. Without the flag the old filing stays refused.
- **Row reference** such as `(5-6)` after a line name is not a part of the company.
- **Margin name printed with a money unit** is the amount (`Gross Margin 5,290 Mn` is gross profit), only in `margin_pct` and `margin_delta`. Not renamed, and no margin with a gross line is computed, when the page prints either operand's line twice with different amounts (the same stored metric name, period, unit, currency, entity, series and basis; a second copy under any other label is not seen). `gross` is then not a modifier, for one entity or a card whose entity is the line's own name.
- **Margin in a comparison row** (`3.02% ... vs 14.27%`) is a percentage, so two such figures give percentage points.
- **Guided revenue growth against growth of revenue from operations** is allowed in guidance comparisons only, and flagged.
- **Unit words** (stores, outlets): a count and the same count labelled with its unit match only for the same period end, when the LAST operand is the largest figure of its row (the first is not checked).

Still refused on purpose: LTM EBITDA when one company leaves other income out and the other does not say (it needs that company's own definition or statement rows); a single company figure the deck never states as consolidated or standalone.

### What `guidance_vs_actual`, `guidance_pct_diff` and margins answer (review rounds 1 to 3)

These answer only on proof. Anything not proved is refused with the reason.

**Guidance against result**
- Every stored field (name, column, row, each `;` part of the qualifiers, box heading) is read by itself; fields are never joined, so "Current" in one and "FY25" in another do not say "current FY25".
- First figure: proved guidance. A field says guidance, target, outlook, plan, expected, estimate (E), projected, aim, ambition or forecast, or its period ends after its presentation's date. When neither is known, the slide or table heading must say it. A field saying achieved, actual, current (not "current financial year"; "expected to achieve" stays a target), historical, reported, base or "against guidance" removes the proof.
- Second figure: its period had ended when its presentation was filed, AND it is proved a result: its own field or a heading says actual, achieved, reported, delivered, clocked, stood or result, or it stands in a reported-results table, chart or tile (P&L, balance sheet, cash flow, financials, highlights, performance, ratio analysis, snapshot, or a figure the store describes as a tile). An ended period alone proves nothing. A qualifier, column or box that calls it a target, without a result word, refuses it (except a figure the slide itself proves an actual).
- Second figure is not the starting point: refused when the slide puts it in the target's sentence as "from X to Y", "X to Y", "on a base of X", "currently at X" or "vs X in FYnn", or when its own label calls it an opening, starting or initial figure, last year's (PY, LY, previous year) or another year than its period. "Growth vs PY" and "before exceptional items" are no such labels. A figure with no result word of its own is also refused when another figure on the target's slide says it is the result (same measure, part and period, another value); the refusal names that fact id.
- Same measure words, same named segment, region or company, same period and length. A name on one side only refuses, "India" included even when the company's name carries it. Only limited, ltd, group, company, consolidated, standalone are dropped from a name (an entity or series made only of statement-line words such as "Revenue", or a series that is only a column label such as "Actual", names no part). A balance or order book targeted for a year also meets the figure dated on that year's last day (a full date such as "Mar 31, 2026" is read as one). The issuer's symbol is ignored in a measure name and "net profit" is "PAT". `progress: true` allows an actual from before the target's period end; the answer says it is progress, not the result.

**`margin_pct` and `margin_delta`**
- Both figures name the same segment, region or company, or both are the whole company (footnote marks ignored).
- Same period and length. With no period stated, both must stand in one block of one page.
- Same stated consolidated or standalone basis (printed, or taken from the same deck's identical statement line), or one block of one page (cards of one strip are one block).
- A result above 100% either way needs the deck to store that very percentage as a margin of the same measure, period and entity.

**Other pairings refused**
- `delta` and `pct_change` between a quarter, half, nine months and a year (excepted: balances, balance-sheet rows, and the `delta` of two printed margins); profit before against after exceptional items (excepted: `delta` inside one table and period, flagged); one company of a group against the combined figure.
- `ratio` of a standalone figure against one not standalone outside one block; a price per unit with a plain quantity.

**Limits.** The proof reads stored labels. An unlabelled column, a mislabelled figure or an alias the store does not record can still mislead or cause a refusal.

## 8. Tracking targets across presentations (`track_targets` + `nature` filter, Gap 5)

Implemented in `reality_engine/scripts/deck_targets_track.py` and wired into `reality_engine/scripts/deck_ask.py`
(sixth tool `track_targets`, plus optional `nature` allowlist filter on `search_slides` and `read_slides`:
`("actual", "adjusted", "guidance", "projection")`). No separate target store or extraction DB is built: every
query reads directly from `decks.db` via `deck_ask_store.py` (read-only), respecting `as_of` and `replaced_by`
supersession.

- **Status codes**: `inventory` (when `words` omitted/empty), `mentioned`, `possible_rewording_or_update`,
  `no_longer_mentioned_in_later_read_decks`, `not_mentioned_in_read_slides_incomplete_coverage`,
  `cannot_verify_no_topic_tokens`, `incomplete_history_truncated_narrow_dates`,
  `cannot_tell_no_later_decks_held`, `no_earlier_match`.
- **Exact precedence & coverage gate** (when exact earlier match exists):
  1. No later deck held -> `mentioned` (>=2 exact decks) or `cannot_tell_no_later_decks_held` (1 exact deck).
  2. Related-topic hits in later decks take priority -> `possible_rewording_or_update` (`incomplete_later_decks`
     lists incomplete later decks, plus the latest matched deck only when `newer_revision_unread=True`, and is
     omitted when neither condition holds).
  3. Any incomplete coverage -> `not_mentioned_in_read_slides_incomplete_coverage`: requires a positive
     authoritative `deck.pages` integer (missing column, `NULL`, `0`, or invalid fails closed with
     `pages_total_known: false`), exact unique pages `1..N` all in `state == "read"` (zero unread, zero refused
     even when `source='reader'`, zero missing/extra/invalid/duplicate pages — conflicting duplicate rows are
     always inspected; `missing_pages`/`extra_pages`/`invalid_pages`/`duplicate_pages` are emitted when non-empty
     and omitted when empty), and no unstored `replaced_by` revision (`newer_revision_unread`).
  4. Empty topic tokens (numbers/units/periods only, e.g. `"$1 billion by FY27"`, `"200 KL Q3FY27"`) ->
     `cannot_verify_no_topic_tokens` (`no_topic_tokens_warning: true`, requesting a topic word while still
     listing `other_forward_slides`).
  5. Oversized history whose full `later_decks_checked` entries cannot fit within `MAX_CHARS` (23,500) ->
     withholds clean absence as `incomplete_history_truncated_narrow_dates` (`say` and full 64-char `sha256`
     values are never clipped by `_fit`).
  6. Only otherwise -> `no_longer_mentioned_in_later_read_decks`.
- **Rewording protection**: separates topic tokens from numbers, units, and period labels; handles British/US
  spelling variants, singular/plural stems (incl. `-es`), comma-joined numbers, period compaction (`Q4 FY 26` ==
  `q4fy26`), and `<num><unit>` spacing (`2GW` == `2 GW`) without splitting alphanumeric labels like `B2B`. Always
  returns `other_forward_slides` (slide + heading) for every later deck checked. Queries with zero topic tokens
  (only numbers/units/periods, e.g. `"$1 billion by FY27"`) set `no_topic_tokens_warning: true`.
- **Never assert dropped or missed**: no status code, `message`, or `say` asserts that a target was dropped or
  missed as a fact. Every reply carries `say`: *"Absence from later read slides only shows the target was not
  mentioned there; it does not prove the target was dropped or missed."*
- **Tests**: `reality_engine/tests/test_deck_track_targets.py`. Real slide-verified evidence (20 cases):
  `D:/RealityEngine/controller/neon/reviews/deck_track_targets_20cases.md`.

## Single-company identity check (repair round 3, 25 Dec 2026)

`_single_company_guards` refuses only stated differences between one company's operands: maturity (`current` vs
`non-current`), owners' / minority / total share (PAT, profit, TCI, EPS), cross-basis contradiction
(`_printed_otherwise(..., operands)` returning `also_printed_as_...`), named subsidiary heading (`<name>
(Consolidated|Standalone)`), and EBITDA with/without other income. Suspected differences — another amount in the deck
found by `_twin`, owners' share left open, and lost notes
(`note_lost`) — ANSWER with `max_confidence: "cautious"`, `not_proven`, `alternatives` (amount, page, label/heading,
and `"the deck prints two amounts for this line; it does not say which one this is"`), and `say` opening
`"NOT PROVEN (not sure): "`. All 11 older failing tests pass unedited; calculator suite 1,188 passed, 0 failed.

Known limits: B1–B5 (Grasim cross-page bridge edge cases) remain open (B1–B4 occur 0 times, B5 has no closure
evidence). Independent review, 25 Dec (`D:/RealityEngine/controller/command/reviews/calc_r3_review.md`): values unchanged
against the code before, but STILL ANSWERED WITHOUT A WARNING, as before: a figure whose stored entity or row names another
company or part (Jio Platforms against the group, DCCDL against DLF, a fund row against the company), a second amount on
another page whose basis is not stated, a minority share named only in a qualifier, a "Sep-25" cash-flow column stored as
a year. One refusal of three was needless (Krishna, table headed Standalone); 7 of 23 `alternatives` are not the same line.
The 26 December scope guard above compares the stored entity and slide scope.

## Cross-deck comparative restatement check (Fix #2, 25 Dec 2026)

`_restated_in_later_deck` in `calculate_tool.py` runs on single-company calculations (one ISIN, not
`across_companies`, not `revised_filing`, `op != "quarter_shift"`) for every operand that has at least one strictly
newer PIT-visible, non-duplicate (`coalesce(duplicate,'no')='no'`), non-superseded (`replaced_by` as of `as_of`)
deck of the same ISIN (newest first, using `deck.fact_lo`/`fact_hi` PK range seeks when present and full
`deck.known_at` timestamps so equal-timestamp decks are never treated as strictly later).

- **Matching**: clean printed actual scalar facts (`check_result='passed'`, `not_a_fact IS NULL`, `doubt IS NULL`,
  `nature='actual'`, no `_ADJUSTED_HINTS`, no ranges/bounds, `COALESCE(figure_seen,'text')='text'`), same
  `(period_end, period_type)` (and `period_start` when both known), same `measure_kind` and unit dimension/currency,
  same `_is_owners_profit`, `_MINORITY_RE`, `_maturity`, `_BEFORE_EXCEPTIONAL_RE`, `_EXCEPTIONAL_ITEM_RE` (so
  `PBT` never matches `PBT & exceptional Item`), `_CASH_FLOW_RE`, `_incl_excl`, `_signals`
  (`gross_net`, `currency_basis`, `continuation`, `geo`, `plant`), `_entity_set`, `_heading_sub_entity`, and
  `_heading_topic_words` (non-neutral, non-issuer, non-digit slide-heading words, preventing US vs Europe/RoW or
  Base Business/Cenexi vs Consolidated mismatches). Opposite explicit basis or conflicting single-marker slide basis
  is skipped; candidates failing `_printed_otherwise` are skipped; explicit operand IDs are skipped.
- **Rounding / materiality guard**: triggers only when
  `abs(cand_val - item_val) > max(Decimal("0.005") * abs(item_val), tol_a + tol_b)` where
  `tol = Decimal("0.5") * 10**(-decimals) * factor` (`_scalar_money_or_num`).
- **Clear vs probable outcome**:
  - **Clear** (identical measure kind/key, compatible basis with no unstated-vs-explicit gap, compatible scope, no
    ambiguous unlabelled old+new bridge): **refuses** with
    `comparative_restated_in_later_deck:operand {i} (fact_id={old_id}, {old_disp} in {old_sha[:8]}) restated to {new_disp} in later deck {new_sha[:8]} p{new_page} (fact_id={new_id}, filed {new_date})`
    and adds a `how` option in `_options(...)` telling the caller to rerun with the restated `fact_id={new_id}`.
    If a later deck prints both old and new amounts, restated/reclassified/regrouped marks or primary-statement rows
    over reported/bridge rows are preferred.
  - **Probable** (operating-revenue label drift, `company` vs unstated scope, explicit vs unstated basis, or
    unlabelled old+new pair in the later deck): **answers** cautiously (`max_confidence: "cautious"`) with the
    restated amount in `alternatives`, plain line in `not_proven`, and `say` opening `"NOT PROVEN (not sure): "` —
    never silent.
- **After the review (25 Dec 2026)**: names are compared by their words on both sides (a line outside every measure
  group was silently missed); a doubtful match is dropped when that later deck still prints the old amount for the same line (`_same_line`: measure,
  period, company or part, basis where both give one, owners' share, slide topic); an EBITDA
  that differs by the later deck's other income (within 2% of it) is shown as doubt, not refused; when the operand's
  own deck prints the later amount too, the refusal is `own_deck_prints_another_amount` and names that line, not
  "restated"; when that amount stands on another line of the own deck (a segment, another basis), the answer is given
  with the doubt, since the later deck restates nothing. In `_twin` a quarter is never "another amount" for a year (rows without a start date).
  Known gap: `as_of` compares dates only, so a deck filed later on the same day counts as known.
- **Measured (25 Dec 2026, before those changes)**:
  - R1 (`ULTRACEMCO` `dev60` `pct_change` `[4938, 20630]`): refused citing `fact_id=20629`; C1 `[20629, 20630]` =
    `+82.6343%`; C2 `LATENTVIEW` = `+7.9662%`; C3 `LLOYDSME` = `+33.6009%`; C4 `GRASIM` = `-26.9204%`.
  - 1,200 single-company pairs (`dev60`/`exam2`, 800 same-deck + 400 cross-deck, no `exam3`/`sealed_key`):
    1,034 answered, 7 `comparative_restated_in_later_deck` refusals (all 7 differ in print; the
    non-author review found real restatements only in TITAGARH and KRISHNADEF, a misprint in SAILIFE, a changed
    definition in SAHLIBHFI and MITSU, two amounts in one deck in LLOYDSME, no cause found for PRIVISCL), 19 `alternatives`
    (down from 49 after heading-topic and exceptional-line guards). Same-deck vs r3: 5 newly refused (all real),
    1 newly answered (`NR3_SPAL`), 0 value diffs.
  - Open benchmarks (`exam2`, `practice3`, `confirm4`, `confirm5`): 12/12 literal and 355/355 cited-deck
    single-company pairs answered, 0 restatement refusals, 0 restatement alternatives.
  - 800 two-company pairs (`rand.py`): 101 answered vs 101 r3, 0 newly refused, 0 value diffs. Open `r13`: identical
    to r3. Fix #1 checks: `verify_fix1.py` 13/13, `adversarial_fix1.py` unchanged.
  - Tests: `test_deck_calc_restatement.py` 27/27 passed; `test_deck_calc_overrefusal2.py` 97/97 passed (after full
    `deck.known_at` timestamp fix); the two tests that failed since Fix #1 pass again.
