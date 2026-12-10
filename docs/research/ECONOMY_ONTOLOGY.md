# W7 Economy Ontology Graph (`ECONOMY_ONTOLOGY.md`)

**Ticket:** `T-296`  
**Builder / Script:** `reality_engine/research/economy_graph.py`  
**Tests:** `reality_engine/tests/test_economy_graph.py` (`9 passed`, incl. the T-315 regression test `test_company_entity_edges_are_peer_analog_not_supplier`)  
**Output Store:** `D:/RealityEngine/ontology/economy_graph.duckdb` = T-315 r2 since 10 Dec 2026 (`51,654,656` bytes, run `20261210T133038-9150e66a`, peer_analog relabel); pre-r2 build kept as `economy_graph_before_r2_2026-12-10.duckdb` (`52,965,376` bytes)  
**Summary JSON:** `D:/RealityEngine/ontology/economy_graph_summary.json` (r2; pre-r2: `economy_graph_before_r2_summary_2026-12-10.json`)

## Overview & Design Rules

`economy_graph.py` builds a compact, deterministic, strictly point-in-time (`known_at`) graph connecting NSE/BSE listed companies (resolved permanently by ISIN / `entity_id` via `symbol_isin_history` windows, never raw current ticker) to sectors, business segments, commodity/raw-material inputs, customers/suppliers, peers, geographies, logistics themes, and policy/regulatory instruments.

- **Sector Resolution (AGENTS.md Decision 8):** Reuses `reality_engine.research.silo_holdings` (`_segment_label_frame`, `canonical_sector`, `segment_sector_of`, `bse_kw_known_at`, `taxonomy_known_at`, `load_bse_industry_master`):
  1. `segment_revenue` (`ar_facts` reportable segments, `label_pit=1`),
  2. `bse_industry_keyword` (`board_meetings` / `corporate_actions`, `label_pit=1`),
  3. `nse_label` (`company_industry` + `D:/RealityEngine/t260_v7/company_industry_extra.csv`, `label_pit=0`),
  4. `xbrl_taxonomy` (`results_key`, `label_pit=1`),
  5. `bse_macro` (`label_pit=0`),
  6. `bse_master` (`D:/RealityEngine/raw/raw_market/bse_industry/bse_industry_master_2026-12-09.csv`, `label_pit=0`),
  7. `master_companies_static` (`label_pit=0`).
  BSE `bse_sector` and `bse_industry` are kept in separate columns.
- **Audit Trail (T-274 `build_run`):** Every node and edge carries `run_id` (`20261209T175549-5e58fe94`), `src_table`, and `src_row` / `src_doc` (`src_page` where stated).
- **Point-in-Time Safety:** Every dated edge carries its source row's `known_at`; undated static priors/fallbacks keep `known_at IS NULL` and explicitly suffix `derivation_method` with `_static` or `_static_undated` (`pit_null_unflagged_edges = 0`).
- **Trust & Hygiene (Rule 13):** `substrate_quarantine`, `PHASE5_*` / `TEST_*` fixtures, `INE_AUTO*` synthetic ISINs, `__NO_POLICY_TEMPLATE__`, and acronym false positives (`"ITC (HS)"` -> `ITC`) are excluded.
- **SSD Protocol A:** Written to `<out>.tmp` in sorted single-load order and atomically renamed; live `reality_engine/data/*.db` and `truth_2026-12-08.duckdb` are never modified.

## Build Metrics (`truth_2026-12-08.duckdb` + `w4_sources`, `2026-12-09`)

- **Total Nodes:** `76,609` (`company`: `7,940`, `policy_theme`: `66,999`, `segment`: `1,510`, `commodity`: `89`, `sector`: `28`, `supply_theme`: `20`, `instrument`: `16`, `geography`: `7`)
- **Total Edges:** `290,476`
  - `policy_exposure`: `95,549` (`policy_events`, `w4_sources/{policy,rbi,sebi,pib_nsdl}_dated.db`, `regulatory_political_risks`; `0` `ITC (HS)` / `ITC HS` / `ITC (US)` false-positive edges to ITC Ltd — verified 9/9 remaining ITC edges are genuine)
  - `supplier_customer`: `49,697` (`tg_orders`, `bse_ann` order wins via `pilot3.order_wins.parse`, `ar_facts` `customer_concentration`/`related_party`, `company_entity_edges`; `0` same-entity or `"in order to"` edges)
  - `import_export_geo`: `47,917` (`ar_facts` `foreign_exchange`/`exports`/`revenue_geography`, `cc_items` `demand_commentary`, `geographic_exposure`)
  - `competitor_peer`: `33,111` (`company_business_graph`, `company_peer_graph`)
  - `input_output_commodity`: `30,019` (`1,905` ISINs itemized via `ar_facts` + `cc_items`, weighted by `CostOfMaterialsConsumed / RevenueFromOperations` from `results_key`, plus `4,226` sector I/O priors)
  - `policy_instrument`: `21,552`
  - `logistics_exposure`: `6,656`
  - `sector_membership`: `3,976`
  - `segment_share`: `1,987`
  - `sector_io`: `12`
- **Strategy Universe Coverage (`2021-2025`, `adv_20d >= 5e6`, `2,097` entities / `2,251` ISINs):**
  - `sector_membership` coverage: **`2,086 / 2,097` (`99.48%`)**
  - Economic-link (`>= 1` edge in `input_output_commodity`, `supplier_customer`, `import_export_geo`, `policy_exposure`, `logistics_exposure`, `competitor_peer`) coverage: **`2,086 / 2,097` (`99.48%`)**
- **Audit Checks:**
  - `audit_missing_run_or_source_edges`: `0`
  - `audit_missing_run_or_source_nodes`: `0`
  - `quarantine_fixture_nodes`: `0`, `quarantine_fixture_edges`: `0`
  - `pit_null_unflagged_edges`: `0`

## T-315 relabel: text-similarity peers are not supply links (2026-12-10, r2)

`reality_engine/research/economy_graph.py` no longer writes
company-to-company `company_entity_edges` rows as `supplier_customer`. Those
rows are transcript text-similarity analogs (`business_analog` /
`financial_analog`; evidence shows cosine similarity over shared words such
as "question" and "moderator"), so they are now edge type **`peer_analog`**,
undated, with derivation `company_entity_edges_<edge_family>_static_undated`.
`supplier_customer` is written only by the three dated supply sources:
`tg_orders_customer`, `bse_ann_order_win_headline`, and
`ar_facts_counterparty`. Regression test:
`test_company_entity_edges_are_peer_analog_not_supplier` in
`reality_engine/tests/test_economy_graph.py` (fails on the old code). Edge
type lists in `ontology_propagation.py` and `event_spotter.py` deliberately
do not include `peer_analog`; both consumers keep dated edges only, so all
relabelled (undated) rows were already excluded from 2021-2025 results.
Coverage measurement: `docs/research/SUPPLY_LINK_COVERAGE.md`.

r2 was rebuilt from the old build's exact inputs (snapshot
`truth_2026-12-08.duckdb`, panel `t260_v5/forward_panel.parquet`, live equity
store by explicit path, default W4 dir) because the code defaults rolled to
the 2026-12-11 snapshot/panel after the old build (T-307). Counts by edge
type: `supplier_customer` 49,697 -> 5,159 (drop of exactly 44,538);
`peer_analog` 0 -> 44,538 (9,370 `business_analog` + 35,168
`financial_analog`); every other type unchanged except `input_output_commodity`
30,019 -> 30,020 and `sector_membership` 3,976 -> 3,977. Nodes identical
(76,609); total edges 290,476 -> 290,478. The +2 net edge difference is input
drift, not the code change: 4 old-only and 6 new-only `company_industry`
sector-label edges for three ISINs, because
`bse_industry_master_2026-12-09.csv` was rewritten at 2026-12-09 21:36, after
the old build finished at 18:06. Economic-link coverage 2,086 -> 2,085
entities (99.48% -> 99.43%) because `peer_analog` is not an economic link;
sector coverage unchanged; `pit_null_unflagged_edges = 0`. Changed code files
for T-315: `reality_engine/research/economy_graph.py` and
`reality_engine/tests/test_economy_graph.py`.

## CLI

```bash
python -m reality_engine.research.economy_graph \
    --snapshot reality_engine/data/snapshots/truth_2026-12-08.duckdb \
    --equity-db reality_engine/data/equity_intelligence.db \
    --w4-dir D:/RealityEngine/w4_sources \
    --panel D:/RealityEngine/t260_v5/forward_panel.parquet \
    --out D:/RealityEngine/ontology/economy_graph.duckdb
```
