# Policy Edge Plan ("Who Gains, Who Loses")

Design and data-quality audit for Layer 2 (`docs/INTENT.md`, Owner's answers of `2026-12-23 00:27 IST` and `00:51 IST`, `d76474f1`): profile every listed BSE/NSE company — **including dead/delisted companies traded since 2019 (`694` of `6,264`) for zero-survivorship historical tests** — and turn official policy releases plus free Indian and global business news feeds (no market-chatter channels) into a point-in-time **"who gains, who loses"** feed with **reason, direction, confidence, and daily-updated probability** for Dashboard Tab 1 (`Leads`), putting **near-zero confident wrong answers first** before coverage.

No bulk run and no production store writes occur under this plan. Every number below was read directly from local SQLite stores via `reality_engine.db.readonly.connect_ro` on `2026-12-23`.

---

## 1. What the stores already hold

> **Naming mismatch**: `policy_register` does **not** exist as a table in `equity_intelligence.db` or any sibling `.db`. Live policy data sits in `policy_events` (`21,552` rows from `3,054` `policy_docs`), `policy_eni_history` (`5,470` rows, 100% one-shot `backfill`), `regulatory_political_risks` (`5,470` rows), and `macro_events` (`30` rows).

| Store / Table | Location | Rows | Keyed by | Live coverage & structural issues |
|---|---|---:|---|---|
| `business_model_profiles` | `equity_intelligence.db` | 2,652 | `company_id`, `isin` | `2,646` distinct ISINs (`3` synthetic `INE_AUTO%`); **90.6%** (`2,404`) stamped `Asset-Heavy OEM`; scores have only `4` distinct values; `80%` boilerplate notes |
| `company_entity_edges` | `equity_intelligence.db` | 73,513 | `src_symbol` (no ISIN!) | `50,180` `financial_analog`, `14,410` `business_analog`, `2,365` `industry`, `2,364` `sector`, `2,158` `policy` (`616` syms), `2,036` `supply` (`405` syms) |
| `ripple_effects` | `equity_intelligence.db` | 61 | `ripple_id`, `event_id` | `6` quarantined (`3` demo, `3` unresolvable), `55` live (`L1: 37`, `L2: 23`, `L3: 1`); `target_sector_id` & `target_industry_id` 100% `NULL`; constant `elasticity=1.0`; unquarantined demos remain |
| `policy_events` *(live policy store)* | `equity_intelligence.db` | 21,552 | `id`, `source_id` | `20,970` `quote_ok=1` (`97.3%`); `10,585` rows dated `2024`–`2026` (`2024: 4,142`, `2025: 3,536`, `2026: 2,907`); `21,525` `doc` vs only `27` `pib`; **0% ISIN**, only `510` (`2.4%`) have `companies`; `effective_date` is free prose (`1,131` strings) |
| `regulatory_political_risks` & `policy_eni_history` | `equity_intelligence.db` | 5,470 each | `isin` / `symbol` | **59.2%** (`3,239/5,470`) are `'__NO_POLICY_TEMPLATE__'`; only `45` coarse policy templates; `policy_eni_history` is one static `2026-09-24` backfill |
| `master_companies` & `company_industry` | `equity_intelligence.db` | 6,940 / 2,055 | `isin` | `5,358` active + `1,582` inactive (`is_active=0`, `1,370` synthetic `INE_AUTO%`, `1,363` quarantined); **`694` of `6,264` companies traded since 2019 are dead** (`498` ISINs in `daily_price_delivery` last traded `< 2026-09-01`; `corporate_status_flags` has `0` rows); **67.6%** lack a real sector (`1,981` `General Diversified` + `2,710` `NULL`); `company_industry` covers `2,055` NSE ISINs across `191` `basic_industry` buckets |
| `geographic_exposure` | `equity_intelligence.db` | 3,568 | `company_id` | `3,474` companies (`~1.03` rows/company -> overwhelmingly single-country India default, not real export splits) |
| Presentation segment/part facts | `deck_trial_20261222/store/decks.db` (350 decks) | 8,082 usable | `deck_id`, `isin` | `product` `3,202` (`129` decks), `segment` `1,677` (`83`), `plant` `1,365` (`139`), `geography` `1,355` (`77`), `subsidiary` `338` (`37`), `channel` `145` (`10`) |
| Raw extraction stores (future profile fuel) | `reality_engine/data/*.db` | — | `isin` / doc | `ar_facts.db` (`33,705` ARs, `32.4M` facts), `concall_facts.db` (`9,293` calls, `647k` items), `bse_announcements.db` (`1.98M` rows), `daily_price_delivery` (`3.08M` rows, `1,233` trading days `2021-10-27`..`2026-10-23`) |

---

## 2. By-eye accuracy audit (40 random rows per store, `seed=20261223`)

All 200 rows (`40` per store, fixed deterministic seed `20261223`) were inspected directly by eye against company business reality and source context.

| Store (40 random rows) | Clean & usable | Partial / vague | Wrong / junk / demo | Verdict |
|---|---:|---:|---:|---|
| `business_model_profiles` | **0 / 40 (0%)** *(12 plausible archetype stubs)* | **0 / 40 (0%)** | **28 / 40 (70%)** blatantly wrong archetype + `32/40` boilerplate notes | **Discard & rebuild** |
| `company_entity_edges` | **0 / 40 (0%)** *(1 coincidental same-sector pair)* | **0 / 40 (0%)** | **39 / 40 (97.5%)** stopword/ratio noise or generic bucket | **Discard & rebuild** |
| `ripple_effects` *(40 of 61)* | **16 / 40 (40%)** *(all from 4 hand-seeded events)* | **0 / 40 (0%)** | **24 / 40 (60%)** (`4` wrong sign/mechanism + `20` junk/demo `-5.0`) | **Quarantine `MEV_*`; rebuild** |
| `policy_events` *(live policy store)* | **22 / 40 (55%)** market-actionable (`36/40 = 90%` factually right) | **14 / 40 (35%)** social/admin or retrospective mentions | **4 / 40 (10%)** encoding/date/blank/direction defects | **Keep & clean; add live feeds** |
| Presentation segment facts (`decks.db`) | **20 / 40 (50%)** | **7 / 40 (17.5%)** missing `scope_name` or prose-blob amount | **13 / 40 (32.5%)** company-as-segment, macro-as-company, bad scope | **Keep; add 4 deterministic filters** |

### Concrete failures observed by eye

1. **`business_model_profiles` (`0/40` usable profile)**: `39/40` rows are stamped `Asset-Heavy OEM` (`50/3/3/3`), including **NSDL** (`INE301O01023`, India's depository tollbooth), **Anand Rathi Share & Stock Brokers** (`INE549H01021`), **BLS E-Services** (`INE0NLT01010`), **GTPL Hathway** (`INE869I01013`), **MOIL** (`INE490G01020`, commodity miner), and **PC Jeweller** (`INE785M01021`); the sole `Tollbooth` row (`AMBER`, `INE371P01015`, AC contract manufacturer) is inverted. `32/40` notes literally read `'Derived from financials+industry heuristics FY26'`; `5/8` DRHP-extracted notes are legal/glossary garbage (e.g. `DEVX`: `'USD / U.S.$ United States Dollars VAT Value added tax'`).
2. **`company_entity_edges` (`0/40` usable policy/adjacency link)**: All `8/8` `business_analog` rows matched on concall/DRHP stopwords (`ANANTRAJ -> CARRARO` `w=0.9465` on `["question","moderator","thank"]`; `KIRLPNU -> AETHER` `w=0.9504` on `["aman","moderator","question"]`; `BRIGHOTEL -> MVGJL` on `["prospectus","operations"]`). `28/29` `financial_analog` rows link unrelated businesses with similar D/E or EBITDA margin (`KPI Green Energy -> MAS Financial`, `Star Cement -> ITDC`, `Waaree Energies -> Bajaj Auto`; only `HSCL -> SUMICHEM` was same-sector). Generic `supply` edges (`PROTEAN -> theme_supply:vendor`, `RAJPUTANA -> theme_supply:commodity`) carry no product/input specificity. *(Diagnostic check of the small `policy` slice — `2.9%` of rows — showed sensible hand-seeded links like `HAL/BEL -> Defence Indigenization DAP` and `TITAGARH -> Rail Capex`, confirming only curated/grounded links work.)*
3. **`ripple_effects` (`16/40` plausible; `24/40` wrong/junk)**: All `20/40` `MEV_*` / `PHASE5_DEMO*` rows are defective — raw filenames as events (`MEV_69: 20250313968835291`), state budgets hitting `Railways` (`MEV_71 Telangana Budget -> Railways mag=-3.2`), constant `mag=-5.0, p=1.0`, and **unquarantined demos** (`id=366 PHASE5_DEMO_MILESTONE`, `id=355 PIB Circular (static direct sample)`). Worse, inside the 4 hand-seeded events, **3 rows have an inverted sign** (`id=191 WagonMakers`, `id=202 TITAGARH`, `id=203 TEXRAIL` under `STEEL_SAFEGUARD_DUTY` marked `+0.9` positive `wagon_demand_pull`, when a 12% steel import duty raises steel input cost for wagon makers!) and **1 row has the wrong mechanism** (`id=374 CottonGrowers` labelled `input_cost_relief` under `US_TARIFF_TEXTILE_RELIEF`).
4. **`policy_events` (`36/40` factually accurate, `22/40` market-relevant)**: Quote grounding is strong (`97.3%` `quote_ok=1`, e.g. `id=309` Bihar Irrigation Rs 11,500 cr, `id=7011` caprolactam BCD `7.5%->5%`, `id=11157` MSME Fund of Funds `900->1,900 cr`). Four real errors in 40 rows: `id=1752` broken KrutiDev Hindi mojibake attributing paddy MSP (`2183/2203`) to sugarcane per tonne; `id=6704` blank `policy_name`; `id=20412` unchanged 4.0% repo marked `positive` while identical `id=20060` is `neutral`; `id=3494` suspect `published_at=2024-11-11` for a $15B Vizag AI data centre deal. Three rows (`id=1046`, `5050`, `7680`) are **retrospective mentions** inside later Economic Surveys/Budgets — a severe PIT hazard if treated as news on `published_at`.
5. **Presentation segment facts (`20/40` clean, `7/40` partial, `13/40` wrong scope)**: High-value rows already exist (`id=348607/349017` Happiest Minds `BFSI 12.2%` / `IMSS 21.2%`; `id=268165` Arisinfra `Services 4%`; `id=396223` Cosmo Ferrites `Europe 28%`; `id=271626` Info Edge `Real estate 663 mn`; `id=237776` Sportking `3,12,672 Spindles`). The `13/40` errors fall into 4 deterministic buckets: (a) whole company labelled as segment/channel (`Siyaram's` x3, `EID Parry group`, `Bharat Parenterals bpl`); (b) industry/macro slides labelled as company figures (`SAIL product:India Finished Steel Consumption=152 mtpa`, `EMS geography:India Water stress=66%`); (c) non-segment buckets (`Justo segment:< 90 Days` AR ageing, `Asian Granito Chart section heading`); (d) wrong scope kind/metric (`Hyundai geography:Sedan`, `Megastar Installed Capacity (MTPA)=85%`).

---

## 3. Smallest viable company profile record

One permanent-ISIN, point-in-time record per listed company (all `~5,358` active BSE/NSE ISINs in `master_companies`, excluding `substrate_quarantine`), stored as versioned JSON/SQLite rows keyed by `(isin, as_of_period_end, known_at)`. Never impute missing shares to `0`; every field carries explicit provenance and `status: verified | partial | unknown`.

```json
{
  "isin": "INE123A01016",
  "known_at": "2025-05-14T18:30:00+05:30",
  "as_of_period": "FY25",
  "identity": {
    "company_name": "Exact legal name",
    "nse_symbol": "...",
    "bse_code": "...",
    "own_sector": "Derived from largest revenue segment (Decision 8)",
    "bse_nse_coarse_industry": "company_industry.basic_industry or null",
    "business_summary": "2-3 factual sentences: what it makes/sells, to whom, and how it earns money",
    "archetype": "regulated_utility | tollbooth_exchange | bank_nbfc | commodity_upstream | converter_oem | branded_consumer | epc_infra | software_services | pharma_cdmo | trading_distribution | holding_co | unknown"
  },
  "segments": [
    {
      "name": "Printed segment/product name",
      "canonical_activity": "Normalized taxonomy tag (e.g. mmf_technical_textiles, shrimp_feed, solar_modules)",
      "revenue_share_pct": 42.5,
      "ebitda_share_pct": null,
      "basis": "consolidated | standalone | unknown",
      "provenance": {"store": "decks.db", "doc_ref": "<sha256>", "page": 18, "filed_date": "2025-05-14"}
    }
  ],
  "market_position": [
    {
      "market": "Specific product/niche (e.g. Indian shrimp feed)",
      "share_pct": 48.0,
      "rank": 1,
      "scope": "India | Global | State",
      "claim_source": "management_presentation | annual_report | third_party_cited",
      "provenance": {"store": "...", "doc_ref": "...", "page": 7, "filed_date": "..."}
    }
  ],
  "geography_exposure": [
    {
      "region": "India | US | EU | State:Karnataka | ...",
      "revenue_share_pct": 38.0,
      "role": "sales | manufacturing | sourcing",
      "provenance": {"store": "...", "doc_ref": "...", "page": 20, "filed_date": "..."}
    }
  ],
  "adjacencies": {
    "key_inputs": [{"item": "hot_rolled_coil_steel", "cost_share_pct": 55.0, "import_dependent": true, "pass_through": "contract_indexed | lagged | none | unknown", "provenance": {}}],
    "customer_industries": [{"industry": "indian_railways", "revenue_share_pct": 65.0, "provenance": {}}],
    "capacity_assets": [{"asset": "Unit III Spinning", "metric": "312672 spindles", "location": "Punjab", "provenance": {}}],
    "regulatory_hooks": ["steel_customs_bcd", "pli_mmf_textiles", "us_apparel_tariff", "rbi_eblr_repricing"],
    "direct_peers_and_substitutes": [{"isin": "...", "relation": "direct_peer | upstream_supplier | downstream_customer | substitute", "basis": "same canonical_activity + product overlap"}]
  },
  "data_quality": {
    "sources_used": ["decks", "ar_notes", "xbrl_segments", "concalls"],
    "segment_sum_pct": 98.4,
    "missing_fields": ["market_position", "key_inputs.cost_share_pct"],
    "confidence_cap": "high | medium | low"
  }
}
```

**Why this is the smallest workable record**:
- **Minimum fields that actually flip policy sign**: `segments` (revenue share -> materiality), `geography_exposure` (US/EU/state exposure -> tariffs & state rules), `key_inputs` + `pass_through` (turns a supplier tariff tailwind into a customer cost headwind!), `customer_industries` (2nd-order demand pull), `market_position` (who captures a niche shift), and `regulatory_hooks` (deterministic recall index).
- **Source priority (no new crawl needed to start)**: (1) cleaned presentation `segment`/`product`/`geography`/`plant` facts (after the 4 deterministic filters from Section 2); (2) Ind AS 108 segment & export-revenue notes from `ar_facts.db` (`33,705` ARs) and `results_xbrl.db`; (3) management commentary from `concall_facts.db` (`9,293` calls, keeping management claims separate from analyst opinions per `docs/INTENT.md`).
- **Degradation discipline**: If `segments` or `geography_exposure` is absent for a company, `confidence_cap` drops to `low` and the policy engine cannot emit a high-confidence call on it.

---

## 4. Turning a new policy text into a ranked company list

Five deterministic-plus-typed stages (Pydantic contracts, zero free-text graph mutation, strictly point-in-time `<= policy.first_announced_at`):

```
Policy text ─► [1. Structure] ─► [2. Mechanism & 1st/2nd-order channels]
                                             │
   [5. Abstention & Calibration] ◄─ [4. Net Direction & Materiality] ◄─ [3. Whole-Universe PIT Profile Match]
```

1. **Stage 1 — Policy & Free Business News Structurer (typed extraction)**:
   - **Approved sources (Owner `00:51 IST`)**: official releases (central/state budgets, CBIC/DGFT/RBI/SEBI/ministry circulars, PIB, exchange filings) **plus free Indian and global business news feeds** (deduplicated against official primary sources; official primary text wins whenever both exist). **Excluded**: market-chatter / Telegram / social rumour channels.
   - Extract `policy_id`, `source_tier` (`official | free_business_news`), `first_announced_at` (reject or tag retrospective mentions in surveys/speeches!), `instrument` (`customs_duty | tariff_trade | pli_incentive | tax | subsidy | price_control | monetary | capex_sanction | regulation | industry_news`), `stage` (`proposal_signal | announced | notified | enacted`), `magnitude` (`old -> new`, `amount_inr_crore`), `scope_items` (HS codes / products / states / eligibility thresholds), **`explicit_exceptions`** (e.g. *"excluding stainless steel"*, *"vehicles <= Rs 20 lakh"*), and verbatim quote check (`quote_ok`).
   - Output `no_market_impact` early for purely social/administrative items (scholarships, honoraria, helplines).
2. **Stage 2 — Mechanism & Value-Chain Expansion (1st & 2nd order, sign-enforced)**:
   - Map the policy's exact economic mechanism into structured **channels** (never hardcoded `mag=-5.0`!):
     - **1st-order direct**: `import_protection` (domestic producers `+`, importers `-`), `input_duty_cut` (domestic users `+`, domestic producers of that input `-`), `export_tariff_cut` (exporters to that destination `+`), `outlay_or_pli_change` (eligible domestic manufacturers `+` on hike, `-` on cut), `price_cap` (capped sellers `-`), `rate_cut` (fixed-rate borrowers/NBFCs `+`, EBLR floating lenders short-term NIM `-`).
     - **2nd-order ripples** (explicit sign flip rules!):
       - *Downstream cost shock*: if 1st-order raises domestic price of input `X` (e.g. 12% steel safeguard duty), downstream industries where `X` is a `key_input` with `pass_through in (lagged, none)` get **`negative`** (never `+`!), while `pass_through == contract_indexed` gets `neutral / mixed`.
       - *Upstream demand pull*: if 1st-order expands volume of `Y` (e.g. US apparel tariff cut), upstream suppliers of `Y` (`yarn`, `textile machinery`) get **`positive`** with explicit lag (`1–3 quarters`).
       - *Substitute / competitor shift*: tariff on competitor country or competing material benefits local/exempt substitutes (`positive`).
       - *Balance-sheet / valuation knock-on*: e.g. gold duty cut creates short-term inventory write-down (`negative`, weeks) vs structural demand/formalization gain (`positive`, 6–12m) — explicitly split by **horizon** (`1–5d`, `1–3m`, `6–12m`).
   - **Pre-computed scenario playbook** (per Owner's *"work out ahead"*): maintain a versioned library of ~50 recurring India policy templates (customs/BCD on key commodities, US/EU tariffs, RBI repo/CRR/LTV, Union/State capex, PLI revisions, GST slabs, agri export bans/MEPs) pre-linked to canonical `canonical_activity` / `regulatory_hooks`, so a live headline resolves to candidates in **seconds** (well inside the 1–2 day window).
3. **Stage 3 — Whole-Universe, Zero-Survivorship PIT Profile Retrieval**:
   - Query **every non-quarantined `isin` that was listed/trading on `first_announced_at`** (live today: `~5,358` active ISINs; historical tests: all `6,264` companies traded since 2019 **including the `694` dead/delisted companies** — NEVER filter backtests by today's `is_active=1`!), using only profiles with `known_at <= first_announced_at` and never restricting to Nifty 500. Match on `canonical_activity`, `geography_exposure`, `key_inputs`, `customer_industries`, and `regulatory_hooks` + exception exclusion (e.g. stainless-steel-only producers excluded from flat-steel safeguard).
   - Attach liquidity metadata (`20d` median daily `turnover_lacs` from `daily_price_delivery <= t0`) as a **separate column** (Owner wants whole-universe discovery *and* explicit liquidity awareness, never silently dropping small-caps from research).
4. **Stage 4 — Company-Level Exposure, Net Direction & Dashboard Tab 1 (`Leads`) Record**:
   - For each matched `isin`, compute `exposed_revenue_share_pct` (or `exposed_cost_share_pct`), check for **conflicting channels** (e.g. gold jeweller: inventory `-` short-term vs demand `+` medium-term; vertically integrated steelmaker vs re-roller), and emit a Dashboard Tab 1 (`Leads`) record:
     - `isin`, `company_name`, `order` (`1st` | `2nd`), `direction` (`gain` | `lose` | `mixed` | `insufficient_proof`), `horizon` (`short_1_20d` | `medium_1_4q` | `long_1y_plus`), `confidence` (`high` | `medium` | `low`), **`probability`** (`0.00–1.00`, calibrated probability of outperforming/underperforming benchmark over the stated horizon, updated daily from new official + free business news; capped `<= 0.55` when `confidence == low` and `null` on `insufficient_proof`), `exposed_share_pct` (with `unknown` if missing), `reason` (1-sentence causal chain citing exact policy/news clause + clickable provenance into `decks.db`/`ar_facts.db`), and `liquidity_tier`.
5. **Stage 5 — Confident-Wrong-Near-Zero Abstention Gate (Owner's Rule #1)**:
   - **`high` confidence** is **FORBIDDEN** unless ALL 5 hold: (a) policy `stage` is `announced/notified/enacted` (not vague `signal`), (b) `exposed_share_pct >= 20%` (or direct pure-play input/customer >= 20%) backed by a cited PIT filing/presentation, (c) zero unquantified offsetting channel (`mixed`), (d) company does not fall inside a policy `exception`, and (e) horizon matches market transmission (multi-year R&D missions like 2047 SMRs are capped at `medium`/`low` for near-term impact — *"too early counts as wrong"*).
   - **`medium` confidence** requires verified business linkage (`>= 10%` or qualitative primary segment) with minor pass-through or timing uncertainty.
   - **2nd-order confidence cap (adopted 2026-12-23 after dev-10 baseline)**: until verified `key_inputs.cost_share_pct` and `pass_through` exist from full presentations/calls/ARs, all `order == "2nd"` directional predictions MUST stay capped at `confidence: "low"` (`probability <= 0.55`).
   - Everything else — missing segment/geo share, conflicting channels, generic sector match without product proof, or `confidence_cap == low` — **MUST emit `direction: insufficient_proof` or `confidence: low`** (never guessed as confident `gain`/`lose`).
   - Every issued prediction is logged with predicted direction, confidence, and probability so daily post-event tracking computes **probability tracking error & factor weights** (Owner's Screen 3 Bayesian loop).

---

## 5. Development test (10 past Indian policies, 2024–2026) & proving-set rules

> **Evidentiary status (War Room ruling, 2026-12-23)**: P01–P10 are **development material only** (`evidence_status: promising_not_shown`). The 2nd-order low-confidence cap and narrower confounder filter came from inspecting P01–P10, so P01–P10 cannot prove either. Before any hit rate is quoted as proven: (1) freeze a fresh unseen proving set of **at least 20 policies** once calls and annual reports are extracted (Owner's order); (2) **count by policy, not by row**; (3) prove blindness against the maker model's **knowledge cutoff** (policies strictly after cutoff, or names & dates masked); and (4) beat both the **evaluated sector's own move** and a **simple naive sector rule** on the exact same rows, not only Nifty 500.

All 10 policies exist in our local `policy_events` / `macro_events` tables, span **9 distinct policy instruments** (positive, negative, and two-sided 1st-vs-2nd-order reversals), and have complete pre- and post-event prices in `daily_price_delivery` (`2021-10-27`..`2026-10-23`, verified **`178` to `558` post-`t0` trading days** for every event).

| ID | Date (`t0`) | First TD | Post TD | Source ID | Policy / Shift | Primary test stress |
|---|---|---|---:|---|---|---|
| **P01** | `2024-07-23` | `2024-07-23` | 558 | `policy_events` #771/#8534 | Union Budget: Gold & silver BCD cut `15% -> 6%` | Two-sided: jeweller demand (`+`) vs unhedged inventory/gold-loan LTV (`-`) |
| **P02** | `2024-07-23` | `2024-07-23` | 558 | `policy_events` #589 | Union Budget: Prawn/shrimp & fish feed BCD cut `15% -> 5%` | Non-index small/mid-cap discovery + feed vs exporter pass-through |
| **P03** | `2024-07-23` | `2024-07-23` | 558 | `policy_events` #601/#763 | Union Budget: Solar cell/module capital goods BCD `7.5% -> Nil` | Module/cell makers (`+`) vs 2nd-order glass/EPC & importers |
| **P04** | `2025-02-01` | `2025-02-03` | 424 | `macro_events` `NUCLEAR_MISSION` | Union Budget: Nuclear Energy Mission (`Rs 20,000 cr` SMRs, 100 GW/2047) | 1st/2nd-order nuclear EPC/alloys + long-horizon timing cap |
| **P05** | `2025-02-07` | `2025-02-07` | 420 | `policy_events` #21223/#21296 | RBI MPC: Policy repo rate cut `25 bps` (`6.50% -> 6.25%`) | Opposite signs: EBLR banks (NIM `-`) vs fixed-rate NBFCs / realty (`+`) |
| **P06** | `2025-03-07` | `2025-03-07` | 401 | `policy_events` #5158 | Karnataka Budget: `Rs 200` cap on cinema ticket prices | Pure negative + state-level geography share (Karnataka screens only) |
| **P07** | `2025-04-21` | `2025-04-21` | 375 | `macro_events` `STEEL_SAFEGUARD_DUTY` | 12% Safeguard Duty on flat steel imports (stainless excluded) | 1st-order steelmakers (`+`) vs **2nd-order wagon/auto OEMs (`-`)** & exception |
| **P08** | `2026-01-29` | `2026-01-29` | 181 | `policy_events` #13598 | PLI MMF & Technical Textiles thresholds halved (`300->150 cr`, `25%->10%`) | Segment specificity: MMF/tech-textiles (`+`) vs pure cotton spinners (none) |
| **P09** | `2026-02-01` | `2026-02-02` | 179 | `policy_events` #8769/#10507/#10511/#10518 | Union Budget: Electronics Components (`22.9k->40k cr`), White Goods & Auto PLI hiked; MeitY PLI cut (`7k->1.5k cr`) | Within-sector contrast: component makers (`+`) vs mobile-assembly taper (`-`) |
| **P10** | `2026-02-03` | `2026-02-03` | 178 | `macro_events` `US_TARIFF_TEXTILE_RELIEF` | India–US interim trade deal: US tariff cut `50% -> 18%` | Geography share: US-export apparel/home-textiles (`+`) + 2nd-order yarn/machinery; domestic peers excluded |

### Blindness, price-move sealing, and scoring rules

1. **Strict isolation & zero survivorship bias**:
   - The **maker** receives ONLY (a) the raw official policy/news text as published at `t0`, and (b) PIT company profiles built strictly from filings/presentations with `filed_date <= t0` across **all companies trading on `t0` — explicitly including the `694` dead/delisted companies since 2019** (database under independent check; `is_active` as of today is forbidden as a filter, and any stock delisted after `t0` keeps its true post-`t0` delisting/terminal return rather than being dropped). Zero access to `daily_price_delivery` after `t0`, zero post-`t0` news/concalls/filings, and zero sight of the evaluator script.
   - Freeze the 10 blind policy inputs and each run's predictions (`predictions.json`, including `direction`, `confidence`, and `probability`) by SHA-256 **before** unsealing post-`t0` prices.
2. **Realized price-move ground truth (hidden during prediction)**:
   - From `daily_price_delivery` (adjusted for splits/bonuses via DuckDB snapshot / corporate-action log), compute benchmark-adjusted **abnormal returns** (`AR = R_stock - R_benchmark`, using equal- and cap-weighted Nifty 500 + broad sector index) over `t+1`, `t+5`, `t+20`, and `t+60` trading days (`t0` close or prior-day close `t-1` when announced before/during market hours; `t0` close when announced after 15:30 IST).
   - Apply each stock's **learned pre-`t0` noise floor** (`sigma_60d * sqrt(horizon)`): a move inside `±1.0 * noise_floor` is scored `flat/noisy` (neither hit nor miss), and stocks with a confounding corporate event (earnings release, M&A, promoter block, SEBI action in `[t-1, t+5]` from `bse_announcements.db`) are flagged and evaluated both *all* and *ex-confounders*.
   - Also compute **negative controls**: for each policy, verify the maker did NOT assign `high`/`medium` confidence to non-exposed sector peers (e.g. stainless steel on P07, pure cotton on P08, zero-Karnataka multiplex/media on P06, domestic-only apparel on P10).
3. **Confident-wrong-first scorecard & gate** *(aligned with `docs/INTENT.md`)*:
   - Report metrics in **mandatory order**:
     1. **Confident Wrong Rate FIRST** (`high`/`medium` predictions whose realized ex-confounder abnormal return moves `> 1.0 * noise_floor` in the **opposite** direction, or predicts `gain`/`lose` on an excluded exception): target **`<= 5%` on `high` confidence** (hard fail if `> 10%` or any inverted 2nd-order sign like `STEEL_SAFEGUARD_DUTY -> wagon makers +`), and **`0` PIT leaks** (hard blocker).
     2. **Exception / Negative-Control False-Positive Rate**: **`0`** `high`-confidence calls on explicitly excluded/unexposed controls.
     3. **Directional Hit Rate & Spread** (separate for **1st-order** and **2nd-order**, at `t+5` and `t+20`): `high`/`medium` `gain` basket outperforms `lose` basket (positive mean `AR` spread on `>= 7/10` policies, directional hit rate `>= 65%` on non-flat `high`-confidence calls).
     4. **Coverage & Calibration**: share of realized top-decile policy movers discovered (whole universe, not just Nifty 500) + Brier score / calibration gap by confidence bucket (`high` hit rate > `medium` > `low`).

---

## 6. Build order (no bulk run until the 10-policy test passes)

1. **Fix `decks.db` segment filters & build PIT profile prototype** on a bounded sample covering the companies touched by P01–P10 + negative controls (~150–250 companies, strictly `<= t0`, from cleaned presentations + `ar_facts.db` segment/geo notes + `company_industry`), writing only to a side DB (`D:/RealityEngine/experiments/policy_edge_20261223/`).
2. **Quarantine unquarantined junk in `ripple_effects`** (`MEV_*`, `id=366`, `id=355`) and do not consume `business_model_profiles` or `company_entity_edges` until rebuilt.
3. **Run the blind 10-policy test** (maker sees only policy text + PIT profiles `<= t0`; independent evaluator unseals `daily_price_delivery` returns and reports confident wrong answers first).
4. **Only after the 10-policy blind test meets the confident-wrong-first bar**: scale company profiling across all `~5,358` active BSE/NSE ISINs (presentations + ARs + concalls), build the ~50 pre-computed policy playbooks, and plug live CBIC/DGFT/PIB/RBI/SEBI feeds into the daily 9 p.m. monitor.
