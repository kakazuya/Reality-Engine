# Dated supplier/customer link coverage, 2019-2025 (`SUPPLY_LINK_COVERAGE.md`)

**Ticket:** `T-315` (2026-12-10)
**Builder changed:** `reality_engine/research/economy_graph.py` (company-to-company
`company_entity_edges` rows are now `peer_analog`, never `supplier_customer`);
**test changed:** `reality_engine/tests/test_economy_graph.py`.
**Graph:** r2, live since 10 Dec 2026 as `D:/RealityEngine/ontology/economy_graph.duckdb` (built as `economy_graph_r2.duckdb`, renamed in place) (counts below).

## Why this exists

The old graph labelled 44,538 undated text-similarity peer rows
`supplier_customer`. The real dated supply sources are thin by comparison.
This note measures, for companies in the 2026-12-11 forward panel
(`D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet`,
2,494 ISINs / 2,305 entities), how many dated company-to-company
supplier/customer links the held stores can give before 2021-01-01,
2023-01-01 and 2025-01-01, and how many existed before 2026 in total.

## Method (read-only, no model calls)

- (a) rows are dated `supplier_customer` edges in the old graph whose
  destination is a company node and whose source ISIN/entity is in the panel.
- (b) rows are script/regex hits in stores the graph does not use for supply
  links: a supply-word regex (customer/supplier/vendor/order-from/work order/
  purchase order/supply agreement/trade payable(s)/etc.) plus a listed-company
  name match against the 7,940 company nodes of the graph (normalised full
  name, optionally without trailing LIMITED/LTD). Source company must resolve
  to a panel ISIN/entity. Dates are each store's own `known_at`/`filed_at`/
  `NEWS_DT`/`call_date`.
- Hand-check: a seeded random sample of 20 resolvable rows per source, read by
  a person. "Real" = the text shows the named counterparty buying from or
  selling to the source company (goods, services, power, rent, a purchase or
  trade payable for goods/services). Loans, deposits, interest, dividends,
  guarantees, mergers, court/tax orders, ratings, and wrong-company name
  matches (e.g. BANK OF INDIA inside "State Bank of India", self-name matches
  where the awarder is an unlisted ministry) count as not real.

## Coverage table

| Source | Rows | Resolvable to listed ISIN | Dated, <2026 | <2021-01-01 | <2023-01-01 | <2025-01-01 | Hand-check precision |
|---|---|---|---|---|---|---|---|
| (a) graph `ar_facts_counterparty` | 2,863 cc edges (panel src) | 2,863 (by construction) | 2,516 | 600 | 1,319 | 2,059 | 7/20 = 35% |
| (a) graph `bse_ann_order_win_headline` | 97 cc edges (panel src) | 97 (by construction) | 77 | 2 | 13 | 46 | 16/20 = 80% |
| (a) graph `tg_orders_customer` | 3 cc edges (panel src) | 3 (by construction) | 0 (all 3 in 2026) | 0 | 0 | 0 | 0/3 verified (name-only evidence, all post-window) |
| (b) `concall_facts.db` `cc_items` | 511,889 pre-2026 rows scanned | 47 | 47 | 3 | 17 | 37 | 12/20 = 60% |
| (b) `bse_announcements.db` `ann` (incremental, excluding graph NEWSIDs) | 77,404 keyword rows pre-2026 | 125 | 125 | 4 | 38 | 100 | 7/20 = 35% |
| (b) `ar_facts.db` incremental category spellings | 30,048 category-family rows pre-2026 | 205 | 205 | 3 | 59 | 162 | 15/20 = 75% |
| (b) `deck_figures.db` `facts` metric text | 132,002 supply-keyword metric rows (all dates) | 187 (293 with a listed-name hit) | 142 | 0 | 72 | 105 | 8/20 = 40% |
| (b) pilot3 `transcript_statement` (tg_build stores) | 52,813 keyword rows in 1,385 of 2,914 stores | 184 | 126 | 0 | 0 | 48 | 10/20 = 50% |

Notes:

- (a) total, company-to-company, panel source, dated before 2026: **2,593 edges,
  327 distinct directed pairs, 134 source companies**. Counting sector-resolved
  destinations too, the old graph holds 4,494 dated `supplier_customer` edges
  before 2026 (all sources, all destinations).
- The `ar_facts_counterparty` hand-check failures are mostly related-party
  financing (loans, ICDs, interest, dividends, guarantees) and merger mentions
  that the graph's name-in-text resolver turned into supply edges. The dated
  supply signal in (a) is therefore thinner than the edge count: at 35%
  sample precision, roughly 900 of the 2,516 pre-2026 ar_facts company-to-company
  edges are real supply links (estimate from the sample, not a recount).
- The incremental BSE rows are dominated by self-name matches where the actual
  awarder is an unlisted ministry or foreign buyer; the real incremental yield
  is about 35% of 123 dated hits.
- `tg_orders` supply links exist only from 2026-09 in the held snapshot, so
  they contribute nothing to 2019-2025.

## Totals across (a) and (b)

Dated, resolvable, company-to-company, panel source (rows, before sample-precision weighting):

| Available before | (a) graph dated | (b) unused stores | Total |
|---|---|---|---|
| 2021-01-01 | 602 | 10 | 612 |
| 2023-01-01 | 1,332 | 186 | 1,518 |
| 2025-01-01 | 2,105 | 452 | 2,557 |
| 2026-01-01 | 2,593 | 645 | 3,238 |

At hand-check precision, the estimated real supply links are roughly 940 of
the (a) pre-2026 edges (mostly ar_facts at 35%) plus roughly 350 of the (b)
hits: about **1,300 real dated company-to-company supply edges before 2026**
in the held stores, for 134 panel source companies in (a) (distinct pairs and
companies for (b) were not deduplicated into pairs). The unused stores add
real but small yield: incremental ar_facts category spellings are the best
of them (205 hits at 75% precision, mostly named key-customer lists), while
deck metrics and incremental BSE headlines are mostly self/group mentions.

Caveats: (b) counts are rows, not deduplicated company pairs; the regex/name
matcher has known false positives (substring matches such as BANK OF INDIA
inside "State Bank of India", negations such as "no customer like Asian
Paints", boilerplate consent lines); dates are each store's own stamp;
deck and pilot3 hits include rows dated in 2026 that the cutoff columns
exclude. No bulk extraction was run and no model was called.

## Graph r2 comparison (T-315)

`reality_engine/research/economy_graph.py` now writes company-to-company
`company_entity_edges` rows as `peer_analog` (derivation
`company_entity_edges_<edge_family>_static_undated`, `known_at` NULL), never
`supplier_customer`. The other three `supplier_customer` writers
(`tg_orders_customer`, `bse_ann_order_win_headline`, `ar_facts_counterparty`)
are unchanged and are the only remaining writers.

r2 (`D:/RealityEngine/ontology/economy_graph.duckdb`, run
`20261210T133038-9150e66a`) was rebuilt from the old build's exact inputs —
snapshot `truth_2026-12-08.duckdb`, panel `t260_v5/forward_panel.parquet`,
the live equity store, default W4 dir — because the code defaults rolled to
the 2026-12-11 snapshot/panel after the old graph was built (T-307). The
equity path is explicit (`C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/equity_intelligence.db`)
because this worktree holds no data files. Edge counts:

| edge_type | old graph | r2 |
|---|---|---|
| supplier_customer | 49,697 | 5,159 |
| peer_analog | 0 | 44,538 (9,370 business_analog + 35,168 financial_analog) |
| competitor_peer | 33,111 | 33,111 |
| policy_exposure | 95,549 | 95,549 |
| policy_instrument | 21,552 | 21,552 |
| import_export_geo | 47,917 | 47,917 |
| input_output_commodity | 30,019 | 30,020 |
| logistics_exposure | 6,656 | 6,656 |
| sector_membership | 3,976 | 3,977 |
| segment_share | 1,987 | 1,987 |
| sector_io | 12 | 12 |
| **total edges** | **290,476** | **290,478** |

Nodes are identical (76,609, same node IDs). `supplier_customer` drops by
exactly the 44,538 `company_entity_edges` rows. One honest exception: 4
old-only and 6 new-only edge rows differ on `company_industry`-sourced
sector labels for three ISINs (INE621I01042 and INE994R01028 move
Information Technology to Media/Entertainment; INE658D01011 gains a Capital
Goods label with its steel/aluminium/copper priors). Cause is input drift,
not the code change: `bse_industry_master_2026-12-09.csv` was rewritten at
2026-12-09 21:36, after the old build finished at 18:06. Economic-link
coverage moves 2,086 to 2,085 entities (99.48% to 99.43%) because
`peer_analog` is not counted as an economic link; sector coverage is
unchanged at 2,086. Audit checks stay clean (`pit_null_unflagged_edges = 0`).

Consumers need no change and were not given `peer_analog`:
`ontology_propagation.py` and `event_spotter.py` load only their listed edge
types and keep dated edges only (`known_at <= t` / `known_at` not null), and
every relabelled row is undated, so 2021-2025 results are unchanged. The
regression test is `test_company_entity_edges_are_peer_analog_not_supplier`
in `reality_engine/tests/test_economy_graph.py` (fails on the old code).
