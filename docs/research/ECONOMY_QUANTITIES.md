# W7 Quantitative Supply, Demand, Cost & Trade Layer (`T-297`)

Point-in-time quantitative store (`D:/RealityEngine/ontology/economy_quantities.duckdb`, `34,615,296` bytes, `run_id = 20261209T185609-94ed888a`) produced by [economy_quantities.py](../../reality_engine/research/economy_quantities.py) and tested offline in [test_economy_quantities.py](../../reality_engine/tests/test_economy_quantities.py).

## Purpose

Supplies causal (`known_at <= date`) quantitative company and macro inputs for W7 shock propagation (`T-298`) across the `ADV >= Rs 50 lakh` universe (`2,097` entities in `2021-2025` from `D:/RealityEngine/t260_v5/forward_panel.parquet`; `2,466` `(entity_id, isin)` pairs across `2020-01-31..2026-11-30`).

## Tables & Observed Counts

| Table | Total Rows | Entities / Series | ADV >= 50L (2021-2025) | Source Tables |
|---|---:|---:|---:|---|
| `company_cost_trade_structure` | 87,563 | 2,031 entities | 1,875 / 2,097 (89.41%) | `results_key`, `results_facts`, `ar_facts` |
| `company_capacity_volume` | 485,605 | 1,966 entities | 1,821 / 2,097 (86.84%) | `ar_facts`, `deck_facts` (`cc_items` queried, 0 numeric rows) |
| `company_order_book` | 15,476 | 765 entities | 713 / 2,097 (34.00%) | `ar_facts`, `cc_items`, `tg_orders`, `bse_ann` |
| `macro_commodity_series` | 66,740 | 94 series | Global / FX | `fetch_commodity_series`, `mkt_commodity_daily`, `mkt_commodity_monthly` |
| `monthly_quantity_panel` | 189,572 | 2,284 entities | 2,097 / 2,097 (100.00%) | Causal as-of panel derived from the tables above |

### Physical & Order Breakdowns

- **`company_capacity_volume` by `kind`**: `capacity` `241,418` (`1,876` entities), `volume` `182,770` (`1,336` entities), `realisation` `25,677` (`303` entities), `utilisation` `25,082` (`1,054` entities), `other` `10,658` (`652` entities).
- **`company_order_book` by `kind`**: `backlog_ar` `12,721` (`630` entities), `backlog_cc` `1,513` (`293` entities), `inflow_bse` `1,135` (`184` entities), `inflow_tg` `107` (`78` entities).
- **`macro_commodity_series` by `src_table`**:
  - `fetch_commodity_series` (World Bank CMO Pink Sheet workbook fetched `2026-12-02` saved in `D:/RealityEngine/raw/commodity_series/commodity_series.csv`): `7,106` rows, `22` series, `2000-01-31` to `2026-11-30`.
  - `mkt_commodity_daily` (held daily closes including `daily_usdinr`, `daily_crude_brent`, metals, coal, gas): `52,010` rows, `13` series, `2010-01-01` to `2026-11-22` (stamped `obs_date + 1d`).
  - `mkt_commodity_monthly` (held non-overlapping Pink Sheet series): `7,624` rows, `59` series, `2015-01-31` to `2025-12-31` (stamped `month_end + 7d`).

### `monthly_quantity_panel` Non-Null Counts (`189,572` entity-month rows, `2020-01-31..2026-11-30`)

- `revenue_inr`: `125,878`
- `raw_material_to_rev`: `125,110`
- `capacity_yoy_pct`: `65,111`
- `capacity_utilisation_pct`: `52,221`
- `volume_yoy_pct`: `37,721`
- `inventory_to_rev`: `37,426` (from XBRL `Inventories` under `context IN ('OneD', 'OneI')`)
- `order_book_to_rev`: `29,579`
- `capex_to_rev`: `6,217` (`OneD` PPE cash outflow; quarterly-only filings emit `FourD` more often than `OneD`)
- `import_share`: `5,568`, `export_share`: `5,209`, `net_fx_share`: `3,597`, `top_customer_share`: `3,415`
- `order_inflow_6m_to_rev`: `3,683`, `order_inflow_12m_to_rev`: `3,683`

## PIT, Audit & Hygiene Guarantees

- Every row across all 5 tables carries `run_id`, `src_table`, and `(src_doc OR src_row)` + `derivation_method` (`0` missing across all tables).
- `monthly_quantity_panel` has `0` rows where `known_at > date` and `0` rows with `known_at IS NULL` carrying any non-null feature (`49,063` grid rows where no disclosure was known by `date` carry `NULL` feature values and `NULL` `known_at`).
- `macro_commodity_series` has `0` rows with `known_at > 2026-12-09`.
- Causal reporting basis rule matches [forecaster_targets.py](../../reality_engine/research/forecaster_targets.py): `Consolidated` is chosen only once `>= 4` distinct `Consolidated` `period_end` dates have `known_at <= date`, otherwise `Standalone`. Filings older than `270` days (`STALE_DAYS = 270`) are blanked rather than carried forward stale.
- `bse_ann` order-win headlines exclude court/tax/regulator orders (`order_wins.NOT_A_WIN` plus `_NON_WIN_ORDER_RE`, without `WIN` override) and extreme outliers (`> Rs 5,00,000 crore`), and resolve `SCRIP_CD` / `symbol` -> `(isin, entity_id)` via `bse_code_isin`, `entity`, and `nse_symbol_isin`.
- AR trade disclosures exclude projection/forecast/Crisil/prior-year rows (`_AR_TRADE_EXCLUDE_RE`) and extreme values (`> Rs 5,00,000 crore`), bounding `export_share` and `top_customer_share` to `[0, 1]` and `import_share` to `[0, 1.5]`.

## Known Limits

- Live FRED HTTP fetch timed out from this environment; `daily_usdinr` and daily commodities come from held `mkt_commodity_daily` (`2010-01-01..2026-11-22`), while World Bank CMO Pink Sheet monthly series (`22` core series through `2026-11-30`) come from the downloaded `2026-12-02` official workbook.
- Physical capacity/volume/utilisation units are normalised for punctuation/whitespace (`clean_unit`) without cross-unit conversion (e.g. `MT` vs `MTPA`); YoY ratios are computed only within matching normalised units.
