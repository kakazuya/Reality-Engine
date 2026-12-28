# Settle an unstated standalone/consolidated basis by XBRL filing match (T-258)

`reality_engine/scripts/deck_basis_match.py` decides, slide by slide, whether an investor
presentation's unstated figures are standalone or consolidated, by matching them to the
company's exchange XBRL filings in `results_xbrl.db`. No model call. The XBRL store is read
only through `reality_engine.db.readonly.connect_ro`; no presentation store is written.

```
python -X utf8 -m reality_engine.scripts.deck_basis_match validate \
    --store T/store/decks.db --xbrl results_xbrl.db --out report.json
python -X utf8 -m reality_engine.scripts.deck_basis_match apply \
    --store T/store/decks.db --xbrl results_xbrl.db --out side/basis_match.db
```

`validate` hides every printed basis label and runs the gold test + coverage report.
`apply` writes the blind decisions into a side DB (`basis_match`, `basis_match_fact`),
never into the trial store or `deck_answer_store.py`.

## Matching rules

1. **Deck lines**: a presentation fact is matchable when it has a `measure_id`, no
   `figure_kind` (level figure, not growth/percent), a rupee currency (non-INR skipped), a
   parseable amount (formulas, words and `+` ranges rejected) and a known scale. Scales
   `crore`/`cr` -> `1e7`, `lakh`/`lac` -> `1e5`, `mn`/`million` -> `1e6`,
   `bn`/`billion` -> `1e9`, `trillion` -> `1e12`, plain rupees -> `1`; conversion to raw
   INR rupees. Duration measures use contexts `OneD` (filing reporting period) and
   `FourD` (`fy_start..period_end`, i.e. 9M/year cumulative; the `facts` table's own
   `period_start/end` is not trusted for `FourD`). Balance-sheet (point) measures use
   `OneI`/`FourI` where `instant == period_end`. `eps` uses `INRPerShare`.
2. **Both bases must exist and separate (all opposite revisions)**: for a given
   `(isin, period)` both a standalone and a consolidated filing must have values on the
   compared concept, and **every** opposite-basis revision must differ clearly from the
   matched value: `|sa - co| >= 3% * max(|sa|, |co|)` **and**
   `|sa - co| > 3 * rounding_margin` (deck last-digit rounding + XBRL `decimals` rounding).
   One near-equal opposite revision invalidates the line; equal or near-equal bases never
   distinguish a line. A zero deck figure or zero matched XBRL value is never evidence.
3. **Canonical line families + distinct values + latest period + zero conflicts**:
   - Alias `measure_id`s map to canonical accounting line families before counting lines:
     `revenue_from_operations` / `revenue.value` / `total_income` -> `revenue_income`;
     `total_equity` / `net_worth` -> `equity`; `total_assets` /
     `total_equity_and_liabilities` -> `balance_sheet_total`; `other_equity` /
     `reserves_and_surplus` -> `other_equity`; `current_assets` / `total_current_assets`;
     `non_current_assets` / `total_non_current_assets`; `current_liabilities` /
     `total_current_liabilities`; `non_current_liabilities` /
     `total_non_current_liabilities`. A single figure read under two aliases counts once.
   - A deck line matches a basis when `|deck - xbrl| <= max(1% * max(|deck|, |xbrl|),
     rounding_margin)`. A matched line votes for exactly one basis; a line matching
     neither is ignored; a line matching both separated bases is ambiguous.
   - A slide (page) is settled only when **its latest period** has at least two distinct
     line families and at least two distinct matched XBRL values voting for one basis and
     no line on the slide votes for the other basis. All older-period votes are vetoes
     only: an older-period opposite-basis match blocks settlement, while older-period
     same-basis votes do not by themselves let an older period settle when the latest
     period has no qualifying evidence. Any opposite vote, ambiguous line or conflict
     leaves the slide `unknown`. Decision is per slide: one deck can settle p11 standalone
     and p12 consolidated.
4. **Single-basis-only refused**: a filing period with only standalone or only
   consolidated XBRL never settles a slide; those stay unknown and are reported as a
   diagnostic count.
5. **Point-in-time window**: a filing's public timestamp is the earliest full timestamp
   among `broadcast_ts`, `filing_ts`, `dissem_ts`; a date-only `board_meeting` fallback is
   end of day `23:59:59` (never `00:00:00`). A filing is eligible only if
   `filing_date <= deck.known_at + 72h`. The decision stores `filing_date` as the
   **maximum** public timestamp over every matched AND opposite filing used in the
   decision (all revisions checked in the separation test), and `delta_hours =
   (filing_date - known_at)/3600` from that maximum, on both page decisions and
   `basis_match_fact`. `basis_source` is always `"matched to filing"`.

### Measure map (summary)

Duration: `revenue_from_operations` (`RevenueFromOperations`/`Revenue`), `revenue.value`
(`RevenueFromOperations`/`Income`), `total_income` (`Income`), `pat`
(`ProfitLossForPeriod`/`ProfitLossForThePeriod`/`ProfitOrLossAttributableToOwnersOfParent`/
banking equivalent), `profit_before_tax`, `finance_cost`, `depreciation_and_amortisation_expense`,
`employee_benefits_expense`, `total_expenses`, `other_income`, `other_expenses`,
`total_tax_expense`, `current_tax`, `deferred_tax`, `raw_material_cost`,
`purchases_of_finished_goods`, `changes_in_inventories`, `exceptional_items`,
`profit_before_exceptional_items_and_tax`, `share_of_profit_of_jv_and_associates`,
`total_comprehensive_income`, `interest_income`, `operating_expenses`, `net_interest_income`,
plus `eps` (basic/diluted Ind-AS and banking EPS concepts).

Point: `total_assets`, `total_equity`, `net_worth`, `total_liabilities`,
`total_equity_and_liabilities`, current/non-current assets and liabilities, `borrowings`
(direct or current+non-current sum), long/short borrowings, `trade_receivables`,
`trade_payables`, `inventories`, `property_plant_and_equipment`, `cash_and_cash_equivalents`,
`cash_and_bank_balances`, investments, `equity_share_capital`, `other_equity`,
`reserves_and_surplus`, `non_controlling_interest`, `goodwill`, `capital_work_in_progress`,
other current/non-current/financial assets and liabilities, provisions, tax assets/liabilities
(net), `loans`.

No derived EBITDA/EBIT or ratios are matched: company definitions differ too much.

## Measured on the 350 trial decks (22 Dec 2026)

Store: `experiments/deck_trial_20261222/store/decks.db` (300 + 50 `b` decks), XBRL:
`results_xbrl.db` read-only, after the blocker review fixes (`B1`–`B5`, `B6`, `B7`).

### Hidden-basis gold test

Printed labels on matchable figure lines were hidden from the matcher and compared after.

| Measure | Value |
|---|---:|
| Slides with a printed basis on matchable figure lines | 533 |
| Printed bases among gold slides | 389 consolidated, 144 standalone |
| Mixed-basis slides skipped (both bases printed) | 7 (0 settled) |
| Decided blind | **160** (111 consolidated, 49 standalone) |
| Right | **160** |
| Wrong | **0** |
| **Precision when it decides** | **100.0%** (95% Wilson CI 97.66%–100%) |

No settled slide disagreed with its hidden printed basis.

### Coverage on all 350 trial decks

| Measure | Value |
|---|---:|
| Decks with at least one settled slide | **105 / 350** (30.0%) |
| Decks with previously unstated facts settled | **60** |
| Slides settled (blind) | **254** (186 consolidated, 68 standalone) |
| Slides with previously unstated facts settled | 100 |
| Previously unstated presentation facts settled | **2,436** |
| ... matched-period-only facts | **1,630** |
| ... same-table comparative facts | **806** |
| ... of those, matchable figure facts (money/EPS) | 1,163 |
| Decks that settled both bases on different slides | 24 (e.g. NCC p11 standalone, p12 consolidated) |
| Decks whose XBRL has only single-basis filings (diagnostic, never settled) | 37 |
| Settled slides skipped for stamping (page prints opposite basis on a row) | 2 |

Decks with no settled slide: **245**, by primary reason:

| Reason | Decks |
|---|---:|
| No XBRL filing for the ISIN | 87 |
| Single-basis-only XBRL for the deck periods | 50 |
| No P&L/balance-sheet line in deck (`no_measure_lines`) | 35 |
| Fewer than 2 separating lines of the latest period | 32 |
| No filing for the deck periods (old periods absent) | 20 |
| No line matched either basis | 10 |
| Conflicting / ambiguous both-basis evidence | 9 |
| Both bases existed but blocked by PIT window | 2 |

All 1,468 pages with matchable lines: settled 254, no match 260, few lines same period 198,
no XBRL filing 364, single-basis-only 213, no period filing 137, conflict 36, PIT blocked 6.

### PIT distribution (`filing_date - deck.known_at`, settled slides)

`filing_date` is now the max public timestamp over every matched and opposite filing used
in the decision (it was the earliest matched filing before the B3 fix).

| Measure | Value |
|---|---:|
| Settled slides | 254 |
| Filing at/before `known_at` (`delta_hours <= 0`) | 164 |
| Filing after `known_at` (`delta_hours > 0`) | **90** (includes late opposite filings) |
| > 24 h | 2 |
| Maximum positive | **+24.41 h** |
| Median | -1.46 h |
| Minimum | -12,864.23 h |

Examples fixed by B3: `BAJAJCON` p19 now stores `2026-04-17T22:41:04` (+9.52 h; an
opposite filing is later than the matched seed) and `ARIS` p14/p15 store
`2025-11-07T23:01:20` (+8.55 h). With a strict `delta_hours <= 0` rule only 164 slides
settle (63 decks; 96 gold decisions, all right) versus 254 slides / 105 decks at 72 h.
Investor presentations are often filed in the morning/evening before the XBRL XML lands.
The 72 h window captures the measured same-evening lag (max +24.41 h) without opening
lookahead; every decision stores `filing_date` and `delta_hours` so a downstream
point-in-time query can enforce `filing_date <= as_of` (or filter `delta_hours <= 0`).

### Why only the latest period qualifies (ESCORTS p27 restatement mechanism)

`ESCORTS` p27 (May 2025) showed restated Q4 FY24 comparatives whose PAT 243.4 / EPS 22.17
accidentally fell within 1% of the **originally filed** Q4 FY24 standalone (242.07 / 22.33)
even though the slide's truth was consolidated. Older-period votes cannot be allowed to
settle a slide: if the current/latest-period filing is missing or late, an older restated
comparative can coincide with the opposite basis. Therefore only the slide's latest
`period_end` may qualify a settlement; all older periods are **vetoes only** (any
opposite-basis older-period match blocks settlement). In the 350-deck run `ESCORTS` p27
now stays `unknown`, while real current-period slides still settle.

## Side DB stamping (Neon scoping ruling, B4)

`basis_match` has one row per settled `(deck_id, page)`. `basis_match_fact` stamps **only**
previously unstated serveable facts that satisfy **all** of:

- (a) `scope_value in ("company", "", None)` — never segment, subsidiary, product,
  geography, channel or plant rows.
- (b) INR / non-USD facts — USD and other foreign-currency rows skipped.
- (c) the page has **zero** rows printing the opposite basis on that page (the 2 trial
  slides with a printed opposite-basis row are skipped; the page decision stays in
  `basis_match`, but no facts are stamped from it).
- (d) `period_end` non-null and `nature in ("actual", "adjusted")` — never period-less,
  guidance or projection rows.
- (e) the row's `(period_type, period_end)` is the slide's matched period, OR it is a
  comparative-period column in the exact same `region` (same table box, non-null
  `period_end`, no opposite-basis XBRL vote). Stamps are reported separately as
  `matched_period_only_facts` (1,630) vs `same_table_comparative_facts` (806).

`basis_match` columns: `deck_id`, `sha256`, `page`, `basis_value`, `basis_source`
(`matched to filing`), `filing_file`, `filing_date`, `delta_hours`, `period_start`,
`period_end`, `n_lines`, `matched_lines` JSON, `reason`, `known_at`, `isin`, `symbol`.
`basis_match_fact` carries the same `filing_date` and `delta_hours` as its page row.

Trial run wrote 254 page rows and 2,436 fact rows to
`experiments/deck_second_order_20261222/basis_match/basis_match.db` (not in git). Checked
on the side DB + trial store: all stamped rows are company/blank scope, actual/adjusted,
non-null `period_end`, INR-only, 0 on printed-opposite pages, and fact/page
`filing_date`/`delta_hours` match exactly.

## Known limits

- 87 trial decks have no XBRL filing for their ISIN in `results_xbrl.db`; older periods
  (mostly pre-2022) are absent for some companies.
- Standalone and consolidated figures that differ by <3% or <=3x rounding stay unknown;
  zero figures are never evidence; alias measures or identical XBRL values do not count
  twice.
- A slide mixing standalone and consolidated tables stays unknown (conflict).
- Derived lines (EBITDA/EBIT, ratios, percentages, order book, net debt) are not matched.
- `revenue.value` may match either `RevenueFromOperations` or `Income` (total income) as
  decks use both labels; PAT may match profit for the period or attributable to owners.
  Conflicting evidence across bases is always refused.

## Tests

```
python -B -m pytest -q reality_engine/tests/test_deck_basis_match.py
```

23 tests: unit conversion Cr/Lakhs/Mn -> INR, separation, two lines same period,
opposite-line conflict, single-basis-only refusal, mixed standalone p11 + consolidated
p12 slides, PIT window/stored filing date, FourD 9M/year periods, point balance-sheet
matching, read-only `connect_ro`, side DB apply, hidden-basis gold blindness, and
dedicated regressions for B1 alias/duplicate values, B2 zero evidence, B3 max
matched+opposite `filing_date` in page and fact rows, B4 stamping scope (scope, USD,
opposite-printed page, period-less, matched-period vs same-table comparative), B5
latest-period qualification and older-period veto, B6 board_meeting `23:59:59` fallback,
B7 all opposite revisions separation.
