# Investor Presentations: Failure Audit, Acceptance Test, and Order-of-Work Change

Adversarial review of the 23,000-deck plan (`docs/DECK_READER.md`, `docs/DECK_BULK_PLAN.md`,
`docs/DECK_SECOND_ORDER.md`, `D:/RealityEngine/controller/command/from_hp/catalogue/deck_catalogue.csv`,
`D:/RealityEngine/experiments/deck_trial_20261222/followup/labels/labelled.jsonl`, and
`tasks/QUERY_TEMPLATES_2026-10-27.md`). Ordered from most dangerous **wrong figure shown as right** to **false silence**.

## 1. Ten failures that would mislead an investor most

1. **Silent standalone vs consolidated swap (84% of facts lack basis).**
   - *Evidence*: In 278 trial decks (`labelled.jsonl`), explicit basis exists on only **15.6%** of facts (12,889/82,660),
     and `deck_default` failed the 95% bar (12/14). Yet **184** same-`(deck, metric, period)` pairs hold conflicting
     figures: **NCC (`13dfa695`, Q3 FY25)** prints Revenue **Rs 4,720 Cr** (Standalone, p11) vs **Rs 5,383 Cr**
     (Consolidated, p12, +14%), and PAT 185 vs 193 Cr. Cross-deck growth or single-deck lookup silently mixes the two.
   - *Cheapest check*: Fail closed on cross-deck math without matching explicit row/slide basis; on single-deck answers
     where basis is unstated or both exist, print the slide header and label `basis unstated` or return both rows.

2. **Segment or subsidiary figure served as company total.**
   - *Evidence*: Only **56.1%** of facts (46,360/82,660) have a known scope, with **287** same-deck conflicts. Worse,
     `deck_labels.py` stamps both parent **NSDL (`04f218f4`, Q1 FY27, p28, Total Income Rs 560.5 Cr)** and its
     subsidiary **NSDL Payments Bank (p26, Rs 314.1 Cr, standalone)** as `scope="company"`. **PPLPHARMA (`10194565`,
     Q1 FY23)** has company Revenue Rs 1,482 Cr (p8), CDMO Rs 770 Cr (p29), CHG Rs 508 Cr (p16), and an unscoped
     Rs 211 Cr (p20) under the same metric name.
   - *Cheapest check*: Stamp `scope="company"` only when `scope.name` fuzzy-matches the filing ISIN's canonical name in
     `master_companies` (any other legal name becomes `subsidiary`). If one deck has multiple amounts for the same
     `(measure, period)` with null/unknown scope, refuse to pick one and show slide headings.

3. **Adjusted / pro-forma figures or growth % served as headline actuals — plus live `Provisions` bug.**
   - *Evidence*: **GMRAIRPORT (`9f52b250`, H1 FY22)** prints `adjusted` EBITDA **4,285 mn** (p30) vs `actual` EBITDA
     **206 mn** (p14) — a **20x error** if mixed. **PPLPHARMA (`10194565`, p4, Q1 FY24)** attaches `1,749 INR Crores`,
     `18%`, and `-19%` all to `revenue from operations` (just like `Finance cost 0.2%` in `DECK_BULK_PLAN.md`). And a
     substring bug in `deck_labels.py` tags **545 Balance Sheet/P&L `Provisions` rows** as `nature="guidance"` (e.g.
     **CAPPIPES `02061d61` p35**, `Provisions 15.10 INR Lakhs`), silently dropping them from actuals and poisoning guidance.
   - *Cheapest check*: Lock each `measure_id` to its `unit_family` (reject `%` rows from `money` measures into
     `*_growth`/`*_pct_of_rev`); fix word-boundary regexes in `deck_labels.py` (`\bvision\b` never matching `provisions`);
     never mix `actual` and `adjusted`.

4. **Superseded decks served beside corrigenda — and dedup dropping distinct subsidiary/currency decks.**
   - *Evidence*: `deck_catalogue.csv` has **1,609** revised/updated/corrigendum titles, and **65** same-`(isin, quarter)`
     pairs keep BOTH old and revised as `duplicate=no`: **Aarti Drugs (`INE767A01016`, Q4FY22)** keeps original
     `4af0048d` (2022-05-09, `G017636`) live beside corrigendum `d3ecadec` (2022-06-07, `G017637`, *"Changes have been
     made in slide number 8, 9, 11 and 13"*). Conversely, **Edelweiss (`INE532F01054`, `G013795`, 2023-08-04)** filed
     four distinct subsidiary updates — Zuno General Insurance (INR & USD) and Edelweiss Tokio Life (INR & USD) — and all
     four (`b14d4346`, `4ec0193a`, `129b0547`, `a04fcc60`) were marked `duplicate=yes`.
   - *Cheapest check*: Add a `superseded_by` column for later revised/corrigendum filings of the same `(isin, quarter)`
     (serve old only when `as_of < revised.known_at`); never mark `duplicate=yes` across different subsidiary names or
     currencies (`INR`/`USD`) unless slide-text Jaccard >= 0.90.

5. **Calendar-year companies mis-quartered and AGM/roadshow decks stamped with false quarters.**
   - *Evidence*: **55.4%** of catalogue quarters (12,729/22,974) are inferred from filing date (`VALIANTORG` `373d6a89`,
     21st AGM deck filed 2026-09-29, stamped `Q1FY27`; 146 similar AGM/period traps; 271 `not_presentation` + 358 press
     releases). Worse, **Varun Beverages (`VBL`, Jan–Dec CY)** has its audited FY CY25 deck (`a96944e9`, filed
     2026-02-03) stamped **`Q3FY26` (`quarter_certain=yes`)** and H1 CY26 (`39d9e419`) stamped **`Q1FY27`** — shifting
     every quarter and peer comparison by 3 months.
   - *Cheapest check*: Keep per-ISIN `fiscal_year_end_month` from XBRL (3 vs 12); key alignment by `(period.type,
     period.end)` ISO dates, never Indian-FY strings alone; block `quarter_source=filing_date` from time-series joins.

6. **Measure-name conflation (`Revenue from operations` vs `Total income`) across the 60% unmapped tail.**
   - *Evidence*: **228** same-`(deck, period)` pairs differ between `Revenue from operations` and `Total income` — e.g.
     **NSDL (`04f218f4`, Q1 FY27 p28)**: `516.6 Cr` vs `560.5 Cr` (+8.5% from other income). Yet `deck_answer_store.py`
     equates `revenue | income from operations | total income` in `SAME`, and `deck_measure_map.py` exact-matches only
     40.9% of figures while collapsing `Revenue`, `Total revenue`, `Net sales`, and `Turnover` into one ID.
   - *Cheapest check*: Keep `revenue_from_operations` and `total_income` strictly separate in mapping and math; always
     display the slide's verbatim printed line name beside the value.

7. **10x / 100x scale and currency confusion inside one presentation.**
   - *Evidence*: **23 of 278 decks (8.3%)** mix headline money scales or currencies: **ZENSARTECH (`2df663b1`)** uses
     `USD mn`, `INR Cr`, and `INR mn`; **ALGOQUANT (`059b21a0`)** mixes `INR mn` and `INR Lakhs`; **DHABRIYA
     (`08e494dd`)** and **MISHTANN (`1f371c54`)** mix `INR Lakhs` and `INR Cr` (100x). With `deck_default` scale failing
     (13/20), an unstated slide unit silently yields a 10x or 100x error.
   - *Cheapest check*: Require explicit row/table/slide unit+currency before calculation, convert via exact `Decimal`,
     and trigger an automatic continuity flag on any single-period jump > 5x or < 0.2x for the same `(isin, measure)`.

8. **Silent 1-digit scan misreads, picture misses, and weak CPU-chooser fallbacks.**
   - *Evidence*: Proven on scans (`DECK_BULK_PLAN.md`): **NAUKRI p19** cash read `2,629.77` vs printed `2,619.77`;
     **JSWENERGY p70** non-current liabilities `4,150.76` vs `4,150.75`; **Hero MotoCorp** picture slide missed 3 of 88
     figures (`80%`). Meanwhile `deck_answer_store.py` serves `small model` (CPU chooser) rows on unread pages — where
     hand grading measured 82% on `sure` rows and **38%** on `unsure` metrics.
   - *Cheapest check*: Never serve `unsure` CPU rows; label `small model` rows `unverified` and exclude them from
     second-order math; keep 1-digit scan discrepancies quarantined until `deck-totals` reconciles totals; cross-check
     headline P&L/BS figures against `results_xbrl.db` (1% bar) when available.

9. **Unmapped ISINs and split-unadjusted per-share metrics across corporate actions.**
   - *Evidence*: **992 catalogue decks have blank `isin`** (**ALLETEC** 17 decks, **PROPEQUITY** 15, **ALPEXSOLAR** 13,
     **SUPREMEPWR** 12, **ZTECH** 12 — mostly SME/recent listings), invisible to ISIN queries. Another **213 decks** have
     `isin != isin_filed` (e.g. **KAPSTON**, `INE542Z01010 -> INE542Z01028`, Q4FY25–Q3FY26): rekeying joins the decks,
     but pre-split EPS/DPS/share counts remain unadjusted, fabricating fake -50% to -80% EPS drops.
   - *Cheapest check*: Backfill the 992 blank ISINs from NSE SME/BSE masters before loading; flag per-share measures
     (`eps`, `dps`, `book_value_per_share`) whenever `isin_filed` changed or a split/bonus occurred between deck dates,
     refusing unadjusted growth unless explicitly split-adjusted.

10. **Missing filings (`32,314` without files) and PIT/survivorship bias disguised as "not in the presentations".**
    - *Evidence*: 32,314 exchange filings have no local PDF (under triage). Reporting *"not in the presentations"* when
      an exchange filing existed (`known_at <= as_of`) but its PDF is missing falsely implies management did not disclose
      it. On peer ranks, dropping unlabelled or missing-PDF peers silently biases rankings; answering an `as_of` query
      from a later deck's restated comparative column leaks post-date knowledge.
    - *Cheapest check*: Split refusals into `not_in_held_presentations`, `presentation_missing_from_archive` (exchange
      filing logged `<= as_of`, PDF absent), and `not_comparable`; enforce `filed <= as_of` in SQL before BM25 ranking;
      print peer coverage (`ranked K of N peers; M excluded with reasons`) on every screen.

## 2. Acceptance test for the finished 23,000-deck system

**Size & stratification**: **300 frozen, blind questions** drawn via fixed-seed random templates from
`tasks/QUERY_TEMPLATES_2026-10-27.md` across **>= 60 companies** (zero overlap with the 300-deck trial dev set),
stratified by market-cap tier (large/mid/small/micro), sector, BSE-only & NSE-only, calendar-year reporters,
ISIN-rekeyed stocks, image-only/scan decks, and revised-deck pairs, with naming/period paraphrases (old symbol, ISIN,
BSE code, "Sep 2025 quarter").

| Question family | Share | Count | What it proves |
|---|---:|---:|---|
| First-order lookup & number (tables, charts, scans, prose, revised decks) | 35% | 105 | Exact figure/quote retrieval; revised slide beats retracted original |
| Second-order multi-deck (30 trends/CAGR, 20 guidance vs actual, 20 quarter diff, 20 peer rank, 15 derived ratios) | 35% | 105 | Alignment across periods/units/basis/scope; deterministic math; peer coverage |
| Point-in-time (`as_of` restatements, 25) + corporate actions/splits (10) + timeline slippage (10) | 15% | 45 | Zero future leakage; ISIN history + split guard; dated timeline tracking |
| Refusal traps: 20 truly `not_in_presentations`, 10 `presentation_missing_from_archive`, 15 `not_comparable` | 15% | 45 | Honest refusal vs missing-PDF distinction; fails closed on basis/scope/scale/nature clashes |

**Separation, freeze, and grading (confirmed roster, 22 Dec)**:
- **Writer**: **Muse Ember 1.1 High** (`muse`, `muse-ember-1.1`), using slides only from decks excluded from the first
  100, the held-out 50, and Captain 1's 130 test-set decks, with zero sight of our labels, store, or answers. Freeze
  `acceptance_blind.json` (questions + `as_of`) and sealed `acceptance_key.json` (worked answers, formulas, slide pages,
  expected refusal class; kept outside the answerer's folder) with SHA-256 before any answering.
- **Answerer**: A fourth agent (that saw neither writing nor key) runs the frozen pipeline end-to-end on
  `acceptance_blind.json` and emits `status`, `confidence` (`sure` | `cautious` | `refused`), value, formula, and full
  input provenance (`sha256`, `deck_header`, `page`, `filed_date`). **Mandatory anti-drift procedure (22 Dec, applies to
  both the 100 second-order questions and the 300-question release exam)**: (1) every evidence file opens and closes
  with its exact question; (2) at most **25 questions per fresh session**; (3) write the asked measure, period, basis,
  and scope/part first and finish one question completely before opening the next file (copy template brief from
  `D:/RealityEngine/experiments/deck_trial_20261222/held_rerun/BRIEF.md`).
- **Graders**: Two independent blind graders — **Grader 1: Gemini 4 Hydrogen High** (`antigravity`/`antigravity_sv`),
  **Grader 2: GPT 6.3 Astra Medium** (`codex`, alias `astra_medium`, role `complex_solo`, run as one compact job with
  question, frozen answer, key, and slide images only where needed). Any exam row whose answer rests on `deck-totals`
  goes to Grader 1 + Neon instead so Astra never grades its own totals check. Command adjudicates every disagreement and
  every `sure_wrong` case on the raw slide image.

**Asymmetric weights & pass marks** (all gates must pass simultaneously — no averaging away a lethal category;
per Owner's `2026-12-23 00:27 IST` ruling in `docs/INTENT.md`, **every exam report lists confident wrong answers
and PIT leaks FIRST**, any answer without enough proof MUST say so, and bulk reading launches once confident wrong
answers are near zero with ~90% answered while the finished release exam keeps the full bar below):
- Outcome weights: `Correct = +1`, `Cautious/Partial = 0`, `Honest Miss/Refusal = -1`, **`Sure & Wrong = -5`**,
  **`PIT Leak or Fabricated Citation = -10`**.
- **Confident-Wrong Rate FIRST (`Sure & Wrong` / 300)**: **<= 1.0%** (<= 3 of 300; **<= 0.5%** on headline P&L/BS figures).
- **PIT Leak / Fabricated Citation**: **0 / 300 (0.0%)** — hard release blocker.
- **Refusal Trap Accuracy (45 Qs)**: **>= 95% (43/45)** exact refusal class, with **0** answered `sure` with a bogus figure.
- **Answerable accuracy (255 Qs)**: **>= 95.0%** release bar (~90% bulk-reading launch bar once confident wrong is near zero), and **>= 92.0%** on Second-Order alone.
- **Provenance & Weighted Score**: **>= 98%** exact deck/header/page/`filed_date`; weighted investor score **>= 0.90**;
  p95 latency <= 3 s (first-order) / <= 8 s (second-order).

## 3. One change to our present order of work

**Change**: Insert a **1-day Multi-Deck Pilot & Contract Gate** (running Captain 1's 130 multi-deck presentations, ~3
hours of reader time, plus fixing the catalogue/label/prompt defects above) **BEFORE** starting the 14-day full read of
23,000 decks and **BEFORE** locking `deck-store`'s schema.

**Why this single change matters most**: Right now `basis` is captured on only **15.6%** of facts and `deck_default`
just failed (12/14). Under fail-closed second-order rules, launching the 14-day full read today produces a 23,000-deck
store where **~70–84% of multi-deck financial questions must refuse `not_comparable`**, forcing either unsafe
standalone/consolidated mixing (like NCC's 14% gap) or a second 14-day re-read. Testing on the 130-deck multi-deck
pilot first lets us (1) capture slide-level `slide_basis` / `slide_scale` / `slide_entity` directly inside the free
reader's single pass (zero extra API calls at full scale), (2) fix the `Provisions`-as-guidance bug, subsidiary-as-
`company` bug, `superseded_by` links, `fiscal_year_end`, and 992 blank ISINs before wasting reader quota on retracted
decks, and (3) honour Owner's Golden Rule (pass pilot on **both** first- and second-order questions before the full run).
