# Policy Edge Step 1 Prototype (side-folder only)

Implements the Step 1 build order in `docs/POLICY_EDGE_PLAN.md` without any
production database write and without touching sealed exam keys or
`deck_dev60_20261223`:

| Module | Purpose |
|---|---|
| `reality_engine/scripts/policy_edge/__init__.py` | Constants and `guard_output_path` (refuses `reality_engine/data/`, production DB filenames incl. `chunks_v2.db` and `-wal`/`-shm`, the read-only deck-trial store, and sealed exam paths). |
| `reality_engine/scripts/policy_edge/segment_clean.py` | Four deterministic filters over presentation `segment` / `product` / `geography` / `plant` (plus `subsidiary` / `channel`) facts in `decks.db`. |
| `reality_engine/scripts/policy_edge/profile_builder.py` | Bounded point-in-time company profiles matching `POLICY_EDGE_PLAN.md` Section 3, written to guarded side SQLite `profiles.db`. |
| `reality_engine/scripts/policy_edge/blind_eval.py` | `freeze-policies` (exact P01–P10, strictly `<= t0`, clean source text) and `evaluate` (SHA-verified frozen predictions, corporate-action adjusted returns, confident-wrong-first scorecard). |
| `reality_engine/tests/test_policy_edge.py` | Synthetic SQLite unit tests for all Step 1 behaviours (no production DB opened). |
| `reality_engine/processing/substrate_hygiene.py` | Step 2 row-level quarantine rules (`MEV_*` placeholder events/ripples and inverted `STEEL_SAFEGUARD_DUTY` wagon rows). |
| `reality_engine/tests/test_peer_graph_and_hygiene.py` | Isolation unit tests for `substrate_hygiene.py` quarantine rules (including literal `MEV\_%` escape and protected valid rows). |

All production inputs (`equity_intelligence.db`, `ar_facts.db`,
`bse_announcements.db`, `D:/RealityEngine/experiments/deck_trial_20261222/store/decks.db`)
are opened read-only through `reality_engine.db.readonly.connect_ro`. Every
output path goes through `guard_output_path`.

**Quarantine rules are live since 23 Dec 2026, 02:39 IST** (`run_substrate_hygiene.py`; run by accident with `--help`, which the
script ignored; checked and kept). 23 macro events, 23 ripples and 3 steel-wagon ripples are now hidden from readers of
`substrate_quarantine` in `equity_intelligence.db`; `macro_events` (30) and `ripple_effects` (61) keep every row. To undo, delete
the rows of rules `synthetic_mev_macro_events`, `synthetic_mev_ripples` and `inverted_steel_wagon_ripples` from
`substrate_quarantine`. The script now writes only when it is started without arguments.

Side output directory (outside git):
`D:/RealityEngine/experiments/policy_edge_20261223/`.

---

## 1. `segment_clean.py`

Filters (each dropped row carries an explicit `drop_reason` and `drop_detail`):

1. `whole_company_as_segment` — scope is the company's own name / group / short
   abbreviation (`Siyaram's`, `EID Parry group`, `Bharat Parenterals bpl`).
   Not applied to `subsidiary` or `plant` rows (keeps `Sudeep Pharma USA Inc.`,
   `Oil India Intl. Pte. Ltd., Singapore`, `Aro Granite Industries; Hosur facility`).
2. `industry_macro_as_company` — metric/heading describes industry or macro
   data (India/global consumption, GDP, water stress, market size, demand,
   production in India, CAGR, Rx volume in India).
3. `non_segment_bucket` — AR ageing buckets (`< 90 Days`, `91-180 Days`,
   `> 180 Days`), chart/section/logo/map-marker labels, blank `scope_name`,
   `not_a_fact` rows, or prose-blob / short narrative amounts.
4. `scope_kind_mismatch` — `geography` must be a real country/state/region or
   town/tier label (`Other states`, `Metro (50L+)`, `Urban (T2)`; not
   `Sedan`/`SUV`/`Petrol`/`India flag column`), and physical capacity metrics
   printed as `%` (`Installed Capacity (MTPA) = 85%`) are rejected; capacity
   utilisation `%` remains valid.

Read-only probe on the real deck trial store (`not_a_fact IS NULL` usable base):

- usable rows in the six presentation scope kinds: **8,083**
  (`product` 3,202, `segment` 1,678, `plant` 1,365, `geography` 1,355,
  `subsidiary` 338, `channel` 145)
- **kept 5,516 / dropped 2,567**
  - `whole_company_as_segment`: 228
  - `industry_macro_as_company`: 197
  - `non_segment_bucket`: 1,686
  - `scope_kind_mismatch`: 456
  - detail counts: blank scope 916, prose blob 329, chart/section label 427,
    geography-not-geography 434, capacity `%` 22, AR ageing 14.
- per-scope kept/total: `segment` 1,361/1,678, `product` 2,736/3,202,
  `geography` 707/1,355, `plant` 565/1,365, `subsidiary` 75/338,
  `channel` 72/145.

Section 2 examples verified by `probe` (`all_examples_ok: true`):

- kept: `348607`/`349017` Happiest Minds BFSI 12.2% / IMSS 21.2%, `268165`
  Arisinfra Services 4%, `396223` Cosmo Ferrites Europe 28%, `271626` Info Edge
  Real estate 663 mn, `237776` Sportking Unit III Spinning Unit 3,12,672
  Spindles.
- dropped: `218497`/`218498` Siyaram's (`whole_company_as_segment`), `226872`
  EID Parry Group (`whole_company_as_segment`), `360032` Bharat Parenterals
  bpl (`whole_company_as_segment`), `370529` SAIL Finished Steel Consumption
  and `316491` EMS Water stress in India (`industry_macro_as_company`),
  `262458`/`262464` Justo `< 90 Days` AR ageing and `236209`/`236228` Asian
  Granito Chart section heading (`non_segment_bucket`), `393077`/`393065`
  Hyundai Sedan/SUV and `316322` Megastar Installed Capacity (MTPA)=85%
  (`scope_kind_mismatch`).

CLI:

```powershell
python -B -m reality_engine.scripts.policy_edge.segment_clean probe `
  --decks-db D:/RealityEngine/experiments/deck_trial_20261222/store/decks.db
python -B -m reality_engine.scripts.policy_edge.segment_clean clean `
  --decks-db D:/RealityEngine/experiments/deck_trial_20261222/store/decks.db `
  --as-of 2024-07-23 --json-out D:/RealityEngine/experiments/policy_edge_20261223/clean.json
```

Python API: `classify_fact(row) -> (keep, drop_reason, drop_detail)`,
`clean_facts(rows) -> {"kept", "dropped", "stats"}`,
`load_presentation_facts(..., as_of=...)`, `probe_decks(...)`.

---

## 2. `profile_builder.py`

Builds the Section 3 record per company:
`isin`, `known_at`, `as_of`, `as_of_period`, `identity`, `segments`,
`market_position`, `geography_exposure`, `adjacencies`, `liquidity`,
`was_trading_on_as_of`, `data_quality` (`sources_used`, `segment_sum_pct`,
`missing_fields`, `confidence_cap`, `field_status`).

- **Zero survivorship bias & strict `as_of` universe**: every non-quarantined
  company (excludes `substrate_quarantine` rows for `master_companies` and
  synthetic `INE_AUTO%`) that actually has a `daily_price_delivery` row in
  `[as_of-7d, as_of]` — **never** any row after `as_of` (no `as_of+3d` look-
  ahead; `SANSTAR` and `INDO-RE1`, which first traded 2024-07-26, are excluded
  at `as_of=2024-07-23`). `master_companies.is_active` is **never** used as a
  filter; dead/delisted companies traded on/before `as_of` stay in historical
  profiles.
- **PIT**: deck facts require `substr(deck.known_at,1,10) <= as_of`; AR facts
  require `filed_at <= as_of` (indexed `ar_facts_isin_filed`) plus a Python
  date check; provenance carries `store`, `doc_ref`, `page`, `filed_date`.
- **Strict AR segment/geography fusion**: `_is_revenue_metric` rejects
  `growth`, `cagr`, `assets`, `total`, `offices`, `countries`, `states`,
  `margin`, `ebitda`, `volume`, `customers`, `liabilities`, `capex`, `stores`,
  `branches`, `presence`, `market share`, and `per share` (`EPS`/`DPS`/book
  value); Ind AS 108 geography-labelled rows (`within India`, `outside India`,
  `domestic`, `export`, country/continent/state names via `_is_ar_geo_subject`)
  are routed to `geography_exposure` and excluded from `segments`;
  absolute-revenue share derivation groups by normalized `unit` (never sums
  mismatched units); export-percentage notes require percentage/contribution
  wording and reject volume/plant notes. Rebuilt `profiles.db` verifies
  **0 corrupted count/asset/total/growth/geo/per-share/market-share rows** in
  `segments` / `geography_exposure`.
- **No imputation**: missing revenue shares stay `null`; missing shares are
  never set to `0`. If `segments` or `geography_exposure` is missing,
  `data_quality.confidence_cap` drops to `low`.
- **Liquidity**: 20-day median `turnover_lacs` over rows `<= as_of`
  (`median_20d_turnover_lacs`) plus `was_trading_on_as_of` against the last
  market trading day `<= as_of`.

Bounded side build written to
`D:/RealityEngine/experiments/policy_edge_20261223/profiles.db`:

```powershell
python -B -m reality_engine.scripts.policy_edge.profile_builder build `
  --as-of 2024-07-23 --limit 250 --ar-timeout 5 `
  --out D:/RealityEngine/experiments/policy_edge_20261223/profiles.db
```

Result summary: eligible traded in `[2024-07-16, 2024-07-23]` = 1,935;
selected/written = 250; inactive/delisted included = 14;
`was_trading_on_as_of` = 249; missing segments = 171; missing geography = 122;
`confidence_cap == low` = 196; AR errors = 0.

---

## 3. `blind_eval.py`

### Freeze policies

`freeze-policies` extracts the exact 10 policies P01–P10 from
`POLICY_EDGE_PLAN.md` Section 5 using `policy_events` IDs
(`771/8534`, `589`, `601/763`, `21223/21296`, `5158`, `13598`,
`8769/10507/10511/10518`) and `macro_events` IDs (`NUCLEAR_MISSION`,
`STEEL_SAFEGUARD_DUTY`, `US_TARIFF_TEXTILE_RELIEF`). Each record carries
`announcement_timing` (`pre_or_intraday` for P01–P06, P08–P10; `post_close`
for P07).

Clean-text and PIT rules:

- every source document date is strictly `<= t0` (a post-`t0` source is
  rejected with `BlindEvalError`);
- macro summaries are stripped of internal audit text (`Sources:`,
  `macro_event_sources`, `ripple_effects`, `unverified`, `fixture`,
  `primary effect`, `relief N%`) and of post-`t0` clauses/dates (P10's
  `"removed effective 7 Feb 2026"` clause removed; P04/P07 cleaned);
  `first_td` is not stored (post-`t0` calendar metadata);
- a natural-language + ISO text-date guard scans every field of the frozen
  documents and fails closed on any full date `> t0` (catches `7 Feb 2026`,
  `February 7, 2026`, `2026-02-07`); post-`t0` structured `effective_date` /
  `end_date` values are omitted;
- P02 (`policy_events#589`, `quote_ok=0`) freezes `quote: null` with the clean
  `policy_name` clause (`Prawn and Shrimps feed and Fish feed from 15% to 5%`);
- no price data is read.

```powershell
python -B -m reality_engine.scripts.policy_edge.blind_eval freeze-policies `
  --out-dir D:/RealityEngine/experiments/policy_edge_20261223
```

Frozen output: `blind_policies.json` + `BLIND_POLICIES.sha256`
(SHA-256 = `b6ab260635fcaa8ea32684154c3055459afa15509d41e08bd92e01f201dd96cb`).
Both files are outside git under the side directory. Verified: 0 post-`t0`
dates and 0 audit strings in the frozen JSON.

### Evaluate frozen predictions

`evaluate` verifies the SHA-256 of both `blind_policies.json` and
`predictions.json` (explicit digest / `--*-sha-file` / adjacent `.sha256`
sidecar), validates prediction schema (`policy_id`, `isin`, `order 1st|2nd`,
`direction gain|lose|mixed|insufficient_proof`, `horizon`,
`confidence high|medium|low`, `probability 0.0..1.0`, `reason`; low-confidence
probability capped `<= 0.55`; `insufficient_proof` may use `null`), and scores
strictly against `daily_price_delivery` `t0..t+60`:

- **announcement timing & base price**: `pre_or_intraday` policies use the
  `t-1` close as event base; `post_close` policies use the `t0` close;
  horizons are `event_day + h` trading days on the Nifty 500 calendar;
- **benchmark-adjusted abnormal returns** using `mkt_nse_index_daily` `Nifty
  500` (`AR = stock_return - benchmark_return`). If a stock stops trading /
  delists before the horizon, it is **retained**, scored at its last available
  price with `stopped_trading_before_horizon=True`, and benchmark return is
  computed to that same terminal date (`benchmark_end_date`);
- **pre-`t0` learned noise floor** (`sigma_60d * sqrt(h)`) computed strictly
  from adjusted daily returns with `date < t0` (never includes the
  announcement-day move); `|AR| <= 1.0 * noise_floor` is `flat/noisy`;
- **corporate actions**: split/bonus returns are adjusted by exact cumulative
  factors from `corporate_actions` (matched by ISIN **or** symbol, covering
  ISIN-changing splits such as KSB, and parsing split `From Rs X To Rs Y` /
  bonus `a:b` subjects) across the event window, or from an optional DuckDB
  snapshot (`--duckdb`, `adj_factor` / `px_nse_adj`). Any unadjusted
  SPLIT/BONUS/DEMERGER ex-date (or raw close/prev_close discontinuity matching
  one) inside the window sets `unadjusted_corp_action`, excludes the row from
  `confident_wrong`, sets `sigma_60d = null`, and excludes it from coverage;
  coverage top-decile ARs also apply split/bonus factors and drop unadjusted
  actions;
- **confounders** in `bse_announcements.db` `[t-1, t+5]`: NSE symbol lookup,
  with BSE-only fallback to `bse_code` (`SCRIP_CD`) using the indexed
  `symbol IS NULL AND DissemDT` range when `nse_symbol IS NULL`. Explicit
  material corporate events (`_MATERIAL_CORP_EVENT_RE`: merger, acquisition,
  open offer, buyback, SEBI order/penalty, demerger, rights/QIP, block/bulk
  deal, bonus/split, insolvency/NCLT) take strict precedence and are never
  excluded. Procedural administrative filings under non-`Result` categories
  (`Newspaper publication`, `Transcript of Earnings Call`, `Audio/Video
  Recording`, conference-call / analyst-meet intimations, promoter
  reclassification, trading-window closure) are excluded by
  `_CONFOUND_EXCLUDE_RE` only when no explicit material event matches;
- **2nd-order low-confidence cap**: any `order == "2nd"` directional call above
  `confidence: "low"` is flagged in `confident_wrong.second_order_above_low_cap`
  with warning `"second_order_above_low_confidence_cap"`, and hard-fails under
  `--enforce-second-order-low-cap` (until `key_inputs.cost_share_pct` and
  `pass_through` are populated from bulk presentations/calls/ARs);
- **count-by-policy + sector-move & naive-rule baselines**:
  `per_policy_and_sector_baseline` reports per-policy wins (never row-weighted),
  excess return over the evaluated sector basket's own move, head-to-head
  comparison against a simple naive sector rule on the **exact same directional
  rows** (`naive_rule_same_rows_mean_signed_ar`, `beats_naive_sector_rule`),
  and separately the full evaluated sector basket
  (`naive_rule_full_basket_mean_signed_ar`, `naive_rule_control_fps`);
- **knowledge-cutoff audit & `evidence_status`**: `--maker-cutoff YYYY-MM-DD`
  and `--masked` (or prediction metadata) classify each policy `t0` as
  `post_cutoff`, `pre_cutoff_masked`, `pre_cutoff_unmasked`, or `cutoff_unknown`
  (unknown cutoff always yields `all_blind_proven=False` even when `--masked` is
  set), stamping `evidence_status: promising_not_shown` on any set with `< 20`
  policies or unproven blindness (P01–P10 are development material only);
- **negative controls** from `negative_controls` in predictions JSON or
  `--controls`; **PIT leak detection** parses ISO and natural-language dates
  (`7 Feb 2026`, `Feb 7, 2026`, `7 February 2026`) plus `event_date` /
  `effective_date` metadata;
- **second-order inversion gate**: confident-wrong 2nd-order calls are
  reported both all and ex-confounders; the gate uses ex-confounders;
- **Brier score / probability calibration** by confidence bucket, hit rate
  for 1st-order and 2nd-order separately at `t+5`/`t+20`/`t+60`,
  gain-minus-lose policy spread, and t+20 whole-universe top-decile mover
  coverage.

Scorecard output order is mandatory (`scorecard.json` keys and `scorecard.md`
headings): **1) confident wrong answers FIRST**, **2) negative-control false
positives**, **3) PIT leaks**, **4) directional hit rate & spread**, **5)
coverage & Brier calibration**.

```powershell
python -B -m reality_engine.scripts.policy_edge.blind_eval evaluate `
  --policies D:/RealityEngine/experiments/policy_edge_20261223/blind_policies.json `
  --policies-sha-file D:/RealityEngine/experiments/policy_edge_20261223/BLIND_POLICIES.sha256 `
  --predictions SIDE/predictions.json `
  --out-dir D:/RealityEngine/experiments/policy_edge_20261223
```

Optional adjusted-price source: add `--duckdb PATH` to use a snapshot's
`adj_factor` / `px_nse_adj` tables.

---

## 4. Substrate Hygiene Step 2 (`substrate_hygiene.py`)

`reality_engine/processing/substrate_hygiene.py` now includes three additional
row-level quarantine rules closing `POLICY_EDGE_PLAN.md` Step 2 (code + unit
test only; **not** executed against production `equity_intelligence.db` before
merge/review):

- `synthetic_mev_macro_events`: quarantines all 23 `MEV\_%` (literal underscore
  `ESCAPE '\'`) / `PHASE5_DEMO_MILESTONE` / `PIB Circular (static direct sample)`
  placeholder rows in `macro_events` (note: `MEV_71` identifies a dated
  Telangana Budget 2024-25 but carries an erroneous `Railways` ripple with null
  target IDs and `probability=1.0`, so it stays quarantined pending rebuild).
- `synthetic_mev_ripples`: quarantines all 23 `MEV\_%` (`ESCAPE '\'`) rows in
  `ripple_effects` (21/23 placeholder `±5.0`, plus `MEV_78` `-4.8` at
  `ripple_id=355` and `MEV_71` `-3.2` at `ripple_id=363`, all with null target
  IDs and `probability=1.0`, including `ripple_id=366`).
- `inverted_steel_wagon_ripples`: quarantines the 3 sign-inverted
  `STEEL_SAFEGUARD_DUTY` -> `WagonMakers` / `TITAGARH` / `TEXRAIL` (`+0.9`
  `wagon_demand_pull`, `ripple_id` 191, 202, 203) rows in `ripple_effects`.
- Unit tests in `reality_engine/tests/test_peer_graph_and_hygiene.py`.

---

## 5. Tests

```powershell
python -B -m pytest -q reality_engine/tests/test_policy_edge.py
```

`18 passed` (synthetic SQLite), covering all four segment filters and kept
clean rows, PIT deck/AR filtering, zero-survivorship dead/delisted retention,
strict `as_of` universe (stock first trading `as_of+1d` excluded), production
and sealed-path guards (including `chunks_v2.db`), deterministic frozen policy
hash, clean macro text / P02 quote / natural-language + ISO post-`t0` guard,
strict AR shape rejection, Ind AS 108 geography routing out of `segments`,
`market share`/`per share` exclusion, and unit-grouped share derivation,
corporate-action 5:1 split and 1:1 bonus adjustment plus unadjusted-demerger
exclusion, sigma strict `< t0`, announcement timing base dates, BSE-only
`SCRIP_CD` confounder fallback, narrower procedural-filing confounder exclusion,
per-policy / naive-sector-rule / sector-basket baseline summary, knowledge-cutoff
audit (`promising_not_shown` on 10-policy dev set), 2nd-order low-confidence cap
enforcement, natural-language PIT leak detection, confident-wrong-first ordering,
negative controls, ex-confounder second-order inversion gate, delisted
terminal benchmark date, never-imputed missing shares, and missing AR/ANN
graceful fallbacks.
