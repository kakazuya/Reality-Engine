# W2 Growth Forecaster (`GROWTH_FORECASTER.md`)

**Status:** Stage 3 complete (`T-279`..`T-282` merged; `predictions.parquet`, `attribution_loo.csv`, and `source_weights_sector_size.csv` built on `truth_2026-12-08` + `t260_v5`); pending final re-score once W1 announces the rebuilt snapshot. Independent PIT leak audit (`T-294`, `docs/research/FORECASTER_PIT_AUDIT.md`): **CLEAN WITH FINDINGS** — no target/training/2026 leak; upstream `t260_v5` pass-through valuation/ratio columns carry the known F01/F08 basis caveat and must be re-checked on the W1 rebuilt snapshot.

## Architecture

- **PIT 2Q/4Q/8Q Targets & Results History/Surprises (`reality_engine/research/forecaster_targets.py`, tests `reality_engine/tests/test_forecaster_targets.py`, `T-279`):**
  Strictly point-in-time targets and trailing results/surprise features (`RESULTS_FEATURES`) on the equity panel grid (filtered to `pos 7-8 == '01'`, 99,202 rows across 95 month-ends `2019-01`..`2026-11`), enforcing:
  - 15:30 IST close session cutoff via `factor_weights.pit_sessions`.
  - Bitemporal restatement isolation (F08 fix): snapshots at month-end `date` see only filing versions with `avail_date <= date`.
  - Causal reporting basis (F01 fix): Consolidated iff `>= 4` Consolidated periods are public by `date`, else Standalone (71,754 Consolidated / 21,372 Standalone / 6,076 blank).
  - Normalized sector backfill (`sector` null = 0; Unknown = 3,855) and cross-sectional `size_bucket` (`Large` top-100, `Mid` 101–250, `Small` 251–500, `Micro` >500).
  - Forward targets `target_rev_{2q,4q,8q}` and `target_pat_{2q,4q,8q}` (recurring PAT scaled by `max(|pat|, 2% rev)`), stamped with `known_date_{2q,4q,8q}` and blanked unless `known_date > date` (0 leak rows across all horizons).
  - Naive baselines (`naive_rev_{2q,4q,8q}`, `naive_pat_{2q,4q,8q}`): last year's trailing growth carried forward.
  - Causal `pead_car_5d` (5-session excess return over NIFTY 500 TRI, populated only when `q0_avail + 5 sessions <= date`, 83,448 rows).
  - Independent checker (`072d6cb9`, OpenCode Muse Ember): **PASS** (11/11 tests, 0 SSD lint findings, 284.9s recompute; 2021–2025 target rows: rev_2q 57,295 / rev_4q 51,575 / rev_8q 36,894; pat_2q 57,245 / pat_4q 51,519 / pat_8q 36,884).

- **PIT 8-Source Feature Extractor (`reality_engine/research/forecaster_sources.py`, tests `reality_engine/tests/test_forecaster_sources.py`, `T-280`):**
  Strictly point-in-time feature extraction across 8 non-results information sources keyed by `(date, entity_id)`, enforcing the 15:30 IST close session cutoff via `factor_weights.pit_sessions`:
  1. `insider_buying`: combines `nse_insider` (through 2026-05-02, date-windowed symbol->ISIN mapping, deduplicated, open-market price-validated against close) and `nse_pit_filings` + `nse_pit_xbrl_facts` (2026-05-02 onward, Revision superseding Original via `prev_app_id`). Features: `ins_buy_val_mcap_3m`, `ins_buy_val_mcap_12m`, `ins_buy_count_3m`, `ins_buy_cluster_91d`, `ins_nonprom_sell_mcap_3m`. Aug–Nov 2026 non-zero rate (`ins_buy_val_mcap_3m > 0`) verified at 10.67% (626/5,868 rows).
  2. `promoter_selling`: `shp_index` (calendar quarter-ends 3/6/9/12, `promoter_pct` <= 100, 75–110d / 345–385d gap checks) + promoter sell and pledge creation/revocation from NSE/PIT/BSE insider feeds (BSE depository date + 7d conservative lag, deduplicated against NSE).
  3. `order_wins`: `bse_ann` (`Award of Order / Receipt of Order` + order-win press releases) + `tg_orders`, deterministic INR amount parser (`parse_inr_amount`).
  4. `fund_raises`: `bse_ann` equity raises (`Raising of Funds`, `Preferential Issue`, `Allotment of Equity Shares`, `Allotment of Warrants`, excluding ESOP/ESPS; QIP/Rights cues) and debt raises.
  5. `guidance_calls`: `cc_docs` + deduplicated `cc_items` (coalescing `direction` and `signal`, filtered on `cc_item_checks.direction_supported != 0`, excluding mis-dated `filed_at < period_end`) + `bse_ann` transcript/investor-meet counts.
  6. `holdings_flows`: `nse_deals` + `bse_deals` (total and institutional bulk/block net/mcap), `nse_sast`, `nse_short`, `px_daily` delivery & volume spikes, `fii_dii_cash` + `nsdl_fpi_daily` trailing 3m market flows.
  7. `price_momentum`: `mom_12_1`, `mom_6_1`, `mom_3_1`, `reversal_1m`, `vol_12m`, `size`, `tech_52w_high_prox`, `tech_dist_sma200`, `tech_dist_sma50`, `tech_rsi_14`, plus panel valuation ratios (`earnings_yield_recurring`, `ps_ratio`, `pe_ratio`, `ocf_yield`) with outlier blanking.
  8. `policy`: `policy_events` matched strictly PIT by canonical sector and direct company lookup (`policy_sector_net_6m/1y`, `policy_sector_pos_6m`, `policy_sector_neg_6m`, `policy_direct_net_1y`).
  9. `w4_news` (`T-305`): headline tone and counts from `news_dated.db` (`w4_news_count_1m/3m`, `w4_news_tone_1m/3m`, `w4_news_tone_chg_1m_3m`); Bank of India false tags from Reserve/State/Union/Central Bank of India titles removed.
  10. `w4_crisil` (`T-305`): CRISIL rating upgrades/downgrades per rated listed company over 1y (`w4_crisil_net_1y`, `_upgrade_1y`, `_downgrade_1y`, `_action_count_1y`); the false `INE007A01025` (CRISIL Ltd) tag on 21,591 rows is stripped and the issuer recovered by company name.
  11. `w4_reg_actions` (`T-305`): RBI and SEBI actions per panel sector (`w4_reg_rbi_count_3m`, `w4_reg_rbi_tone_3m`, `w4_reg_sebi_policy_count_6m`, `w4_reg_sebi_enf_sector_6m`, `w4_reg_sector_total_3m`).
  12. `w4_nsdl_fpi_sector` (`T-305`): NSDL FPI fortnightly sector net equity flow / AUC and AUC share (`w4_nsdl_fpi_sec_net_1m/3m/6m`, `w4_nsdl_fpi_sec_auc_share`), 62 NSDL sector names mapped to 22 panel sectors.
  The W4 groups read `D:/RealityEngine/w4_sources/*.db` (`build_source_features(..., w4_root=...)`, `--w4-root`; NaN when a store is missing). Contract, rules and caveats: `docs/W4_DATED_SOURCES.md` (Forecaster ingestion section). The attribution and retrain on all 12 groups are `T-306`.

## Verification (`T-280`, `truth_2026-12-08.duckdb` + `D:/RealityEngine/t260_v5/forward_panel.parquet`)
- `python -m pytest -q reality_engine/tests/test_forecaster_sources.py` (`REALITY_DATA_ROOT=""`): 17 passed.
- `python -m reality_engine.scripts.ssd_write_lint reality_engine/research/forecaster_sources.py`: 0 findings.

## Verification (`T-305`, 4 W4 groups, `truth_2026-12-08.duckdb` + `t260_v5/forward_panel.parquet` + `D:/RealityEngine/w4_sources`)
- `REALITY_DATA_ROOT='' python -m pytest -q reality_engine/tests/test_forecaster_sources.py`: 31 passed (14 new W4 tests: 15:30 IST cutoff on news and RBI, Bank of India and CRISIL false-tag guards, CRISIL upgrade/downgrade and 1y roll, RBI/SEBI sector map and circular vs order split, 62-to-22 NSDL map, no `Total Financial Services` double count, 2024-03-31 report unusable on 2024-03-28, mislabelled 2023-02-28 NSDL report). `ssd_write_lint`: 0 findings.
- Real-data run (read-only, nothing written, 99,284 rows x 82 columns): 154 s build. Not-NaN coverage 2021-2025 / 2026: `w4_news` counts 100% / 100%, tone 1m 40.2% / 45.6%, tone 3m 62.6% / 75.3% (NaN with no items); `w4_crisil` 100% / 100% (non-zero on 5.6% of rows); `w4_reg_actions` 100% / 100% (non-zero 12-71%); `w4_nsdl_fpi_sector` 76.0% / 76.7% (the other ~24% of rows have no panel sector). All 4 groups non-zero.
- False-tag checks: `INE007A01025` rows 21,591 tagged vs 0 CRISIL-named; 2,076 CRISIL events over 1,391 entities, 0 on the CRISIL Ltd entity (max `w4_crisil_action_count_1y` on its panel rows 0). Bank of India news: 1,472 tagged rows -> 434 pass the guard -> 432 events after de-duplication. All 62 NSDL names mapped (142 reports, 22 sectors; the mislabelled 2023-02-28 report now sits on its own date with 22 sectors).
- Independent checker (`c9465b2e`, OpenCode Muse Ember): **PASS** (237.1s runtime; 70,135 rows in 2021–2025, 15,506 in 2026; 33.4% concall sentiment coverage; 10.67% Aug–Nov 2026 insider buy rate; zero look-ahead).

- **Expanding-Window 2Q/4Q/8Q Forecaster (`reality_engine/research/growth_forecaster.py`, tests `reality_engine/tests/test_growth_forecaster.py`, `T-281`):**
  Ensemble (`0.7 * HistGradientBoostingRegressor` + `0.3 * Ridge`) trained expanding-window monthly on strictly within-date cross-sectional percentile ranks (`[-0.5, +0.5]`) across all 9 sources (`ALL_SOURCES`, 86 features + `sector_code` + `size_code`), predicting within-date rank of winsorized growth (`[2%, 98%]` of `train` only). Hard cutoff `FIT_CUTOFF = "2026-01-01"` clamped at API level (`known_date < 2026-01-01`, `0` 2026 rows ever fitted; `fit_log_max_known_date = 2025-12-30`).
  - Output: `D:/RealityEngine/forecaster/predictions.parquet` (`85,559` rows `2021-01-29`..`2026-11-30`, sorted by `date, entity_id`), `D:/RealityEngine/forecaster/score_report.json`.
  - Independent checker (`007c413a`, OpenCode Muse Ember): **PASS** (`8/8` tests, `0` SSD lint findings, scipy recompute diff `0.0`).

### Model vs Naive Baseline (`truth_2026-12-08.duckdb` + `D:/RealityEngine/t260_v5/`)

| Period | Target | Months | Model IC (NW-t) | Naive IC | ΔIC | Model Q5 Hit | Naive Q5 Hit | Model Q1 Hit | Naive Q1 Hit |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2021–2023 | `rev_2q` | 36 | **0.524** (17.42) | 0.230 | +0.294 | **80.4%** | 64.6% | **80.5%** | 63.1% |
| 2021–2023 | `rev_4q` | 36 | **0.266** (3.74) | 0.091 | +0.175 | **63.1%** | 56.7% | **66.8%** | 56.0% |
| 2021–2023 | `rev_8q` | 36 | **0.053** (1.28) | -0.010 | +0.063 | **51.2%** | 48.8% | **53.5%** | 49.3% |
| 2021–2023 | `pat_2q` | 36 | **0.531** (17.70) | 0.109 | +0.422 | **82.9%** | 57.2% | **82.0%** | 52.7% |
| 2021–2023 | `pat_4q` | 36 | **0.335** (5.13) | -0.054 | +0.389 | **69.8%** | 49.4% | **70.8%** | 41.2% |
| 2021–2023 | `pat_8q` | 36 | **0.142** (2.69) | -0.170 | +0.312 | **59.5%** | 41.2% | **58.2%** | 35.8% |
| 2024–2025 | `rev_2q` | 24 | **0.594** (77.65) | 0.343 | +0.251 | **84.4%** | 72.8% | **84.8%** | 66.4% |
| 2024–2025 | `rev_4q` | 24 | **0.443** (61.36) | 0.239 | +0.204 | **77.8%** | 66.2% | **76.4%** | 60.9% |
| 2024–2025 | `rev_8q` | 13 | **0.281** (18.39) | 0.234 | +0.047 | **65.6%** | 64.5% | **67.8%** | 60.1% |
| 2024–2025 | `pat_2q` | 24 | **0.495** (55.93) | 0.093 | +0.402 | **80.2%** | 56.8% | **79.6%** | 51.3% |
| 2024–2025 | `pat_4q` | 24 | **0.375** (47.09) | -0.033 | +0.408 | **73.7%** | 49.9% | **73.3%** | 43.4% |
| 2024–2025 | `pat_8q` | 13 | **0.310** (116.61) | -0.059 | +0.369 | **70.1%** | 46.7% | **70.6%** | 43.6% |
| 2026 (live) | `rev_2q` | 7 | **0.550** (54.44) | 0.318 | +0.232 | **82.7%** | 72.1% | **82.4%** | 63.5% |
| 2026 (live) | `rev_4q` | 1 | **0.378** (-) | 0.194 | +0.185 | **73.5%** | 62.9% | **73.5%** | 62.9% |
| 2026 (live) | `pat_2q` | 7 | **0.494** (49.51) | 0.115 | +0.379 | **79.2%** | 59.7% | **79.8%** | 50.6% |
| 2026 (live) | `pat_4q` | 1 | **0.310** (-) | -0.046 | +0.356 | **71.8%** | 55.7% | **64.1%** | 40.5% |

<!-- T-282:LOO_ATTRIBUTION:START -->
## LOO Source Attribution & Sector × Size Weights (`T-282`)

Leave-one-source-out over all 9 sources (quarterly refit, `known_date < 2026-01-01`). Positive Δ means removing the source hurt the forecast, i.e. the source helps. Weights are positive-clipped normalized marginal Rank-IC lifts (mean over the 6 targets), summing to 100% per cell.

### Overall LOO Attribution (mean Δ across rev/pat 2Q/4Q/8Q)

| Source | ΔIC 2021–2023 | ΔIC 2024–2025 | ΔIC 2021–2025 | ΔQ5 hit 2021–2025 | ΔQ1 hit 2021–2025 | ΔSpread 2021–2025 |
|---|---|---|---|---|---|---|
| results_history_surprises | +0.083 | +0.080 | +0.082 | +4.0pp | +4.8pp | +0.174 |
| price_momentum | +0.057 | +0.047 | +0.052 | +3.4pp | +4.0pp | +0.092 |
| insider_buying | +0.002 | +0.000 | +0.002 | -0.1pp | +0.1pp | -0.004 |
| fund_raises | +0.001 | +0.001 | +0.001 | +0.2pp | +0.1pp | -0.001 |
| guidance_calls | +0.001 | +0.000 | +0.001 | +0.1pp | +0.1pp | -0.003 |
| promoter_selling | -0.002 | +0.000 | -0.001 | -0.2pp | -0.0pp | -0.002 |
| order_wins | -0.003 | +0.000 | -0.002 | -0.1pp | -0.3pp | -0.008 |
| holdings_flows | -0.003 | -0.001 | -0.003 | -0.0pp | -0.2pp | -0.011 |
| policy | -0.005 | -0.003 | -0.004 | -0.6pp | -0.2pp | -0.027 |

### Source Weights by Size Bucket (%)

| Size | insider_buying | promoter_selling | order_wins | fund_raises | guidance_calls | holdings_flows | price_momentum | policy | results_history_surprises |
|---|---|---|---|---|---|---|---|---|---|
| Large | 1.6 | 3.3 | 0.0 | 1.2 | 0.7 | 0.0 | 35.5 | 0.0 | 57.6 |
| Mid | 2.4 | 0.0 | 0.0 | 0.7 | 4.2 | 0.0 | 29.9 | 0.0 | 62.7 |
| Small | 1.7 | 0.3 | 0.0 | 0.7 | 0.2 | 0.0 | 41.6 | 0.0 | 55.6 |
| Micro | 1.3 | 0.0 | 0.0 | 0.8 | 1.1 | 0.0 | 45.6 | 0.0 | 51.2 |

### Source Weights by Sector (%)

| Sector | insider_buying | promoter_selling | order_wins | fund_raises | guidance_calls | holdings_flows | price_momentum | policy | results_history_surprises |
|---|---|---|---|---|---|---|---|---|---|
| Capital Goods | 0.0 | 0.0 | 0.0 | 0.4 | 2.3 | 0.0 | 43.0 | 0.0 | 54.3 |
| Financial Services | 1.5 | 2.1 | 0.3 | 0.9 | 0.0 | 0.0 | 28.0 | 0.0 | 67.2 |
| Chemicals | 0.2 | 0.0 | 0.3 | 3.2 | 1.4 | 0.0 | 30.9 | 4.2 | 59.9 |
| Healthcare | 2.6 | 2.2 | 0.0 | 0.1 | 3.7 | 2.8 | 50.5 | 0.0 | 38.1 |
| Fast Moving Consumer Goods | 5.3 | 0.0 | 0.0 | 2.8 | 2.1 | 3.8 | 43.9 | 0.0 | 42.1 |
| Automobile and Auto Components | 2.2 | 3.0 | 0.0 | 1.7 | 4.5 | 2.2 | 24.2 | 0.0 | 62.1 |
| Consumer Durables | 0.0 | 0.4 | 0.1 | 3.8 | 3.5 | 0.0 | 64.7 | 0.0 | 27.5 |
| Information Technology | 0.0 | 0.0 | 0.6 | 0.6 | 4.2 | 0.0 | 60.4 | 0.0 | 34.3 |
| Consumer Services | 0.0 | 0.0 | 0.0 | 0.0 | 2.5 | 0.0 | 48.9 | 0.0 | 48.5 |
| Services | 2.5 | 0.0 | 1.6 | 0.0 | 0.0 | 0.0 | 39.2 | 0.0 | 56.8 |
| Unknown | 3.3 | 0.9 | 0.0 | 0.0 | 0.1 | 0.0 | 50.2 | 2.0 | 43.5 |
| Textiles | 1.2 | 0.0 | 3.2 | 0.0 | 3.3 | 0.0 | 41.0 | 0.0 | 51.4 |
| Construction | 4.0 | 2.1 | 0.0 | 2.7 | 0.0 | 2.7 | 1.8 | 2.1 | 84.7 |
| Realty | 0.0 | 0.0 | 0.0 | 0.0 | 4.7 | 5.3 | 47.3 | 0.0 | 42.7 |
| Metals & Mining | 1.4 | 0.0 | 0.0 | 0.5 | 0.0 | 0.0 | 23.9 | 2.5 | 71.7 |
| Oil Gas & Consumable Fuels | 0.0 | 0.0 | 0.0 | 0.0 | 0.2 | 0.0 | 0.0 | 0.0 | 99.8 |
| Construction Materials | 0.0 | 0.0 | 0.0 | 4.4 | 2.4 | 11.5 | 0.7 | 0.0 | 81.0 |
| Power | 2.4 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 97.6 |
| Media Entertainment & Publication | 3.2 | 4.4 | 2.1 | 0.0 | 6.7 | 0.0 | 41.3 | 0.0 | 42.2 |
| Telecommunication | 4.1 | 0.0 | 0.0 | 2.8 | 0.0 | 3.0 | 28.2 | 1.4 | 60.5 |
| Forest Materials | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 18.2 | 0.0 | 81.8 |
| Utilities | 20.1 | 3.4 | 5.2 | 31.8 | 7.5 | 0.0 | 19.3 | 2.4 | 10.3 |
| Diversified | 3.0 | 7.5 | 12.8 | 15.7 | 0.4 | 12.1 | 42.1 | 6.2 | 0.0 |

### Source Weights by Sector × Size (%)

Top 25 populated cells shown; full table in `D:\RealityEngine\forecaster\source_weights_sector_size.csv`.

| Sector — Size | insider_buying | promoter_selling | order_wins | fund_raises | guidance_calls | holdings_flows | price_momentum | policy | results_history_surprises |
|---|---|---|---|---|---|---|---|---|---|
| Capital Goods — Micro | 0.4 | 0.0 | 0.0 | 0.6 | 0.0 | 0.0 | 55.7 | 0.1 | 43.1 |
| Chemicals — Micro | 1.9 | 0.0 | 1.8 | 3.2 | 0.0 | 0.0 | 28.6 | 5.3 | 59.2 |
| Financial Services — Micro | 3.3 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 33.2 | 0.0 | 63.5 |
| Fast Moving Consumer Goods — Micro | 4.5 | 4.6 | 0.0 | 0.3 | 2.8 | 6.2 | 60.6 | 0.8 | 20.3 |
| Healthcare — Micro | 4.7 | 8.4 | 0.2 | 0.7 | 3.8 | 0.0 | 36.3 | 0.1 | 45.8 |
| Capital Goods — Small | 0.0 | 0.0 | 0.0 | 0.9 | 3.9 | 0.0 | 34.1 | 0.0 | 61.2 |
| Consumer Durables — Micro | 1.6 | 0.0 | 0.0 | 3.3 | 0.8 | 9.3 | 46.1 | 0.0 | 38.9 |
| Information Technology — Micro | 0.0 | 0.0 | 0.0 | 0.8 | 4.2 | 1.2 | 60.9 | 0.0 | 32.9 |
| Automobile and Auto Components — Micro | 0.0 | 5.4 | 2.7 | 1.4 | 6.2 | 1.9 | 8.2 | 0.0 | 74.2 |
| Unknown — Micro | 4.3 | 1.2 | 0.0 | 0.0 | 3.0 | 0.0 | 49.2 | 0.0 | 42.4 |
| Textiles — Micro | 0.0 | 0.0 | 4.0 | 0.0 | 3.6 | 0.0 | 48.5 | 0.0 | 43.9 |
| Financial Services — Mid | 4.4 | 0.0 | 0.0 | 0.0 | 0.0 | 1.6 | 15.8 | 0.3 | 77.9 |
| Services — Micro | 0.4 | 0.0 | 1.7 | 3.8 | 0.0 | 0.0 | 36.7 | 0.0 | 57.5 |
| Financial Services — Small | 0.0 | 2.7 | 0.0 | 0.0 | 6.3 | 0.7 | 35.4 | 0.0 | 54.9 |
| Consumer Services — Micro | 4.8 | 3.4 | 0.0 | 2.6 | 10.4 | 0.0 | 31.2 | 0.0 | 47.6 |
| Construction — Micro | 1.1 | 2.8 | 0.0 | 1.6 | 0.0 | 0.0 | 15.4 | 0.0 | 79.0 |
| Chemicals — Small | 0.0 | 0.0 | 0.0 | 0.0 | 2.5 | 0.0 | 26.4 | 2.2 | 68.9 |
| Healthcare — Small | 0.0 | 2.5 | 0.0 | 0.4 | 7.0 | 8.4 | 75.9 | 0.0 | 5.7 |
| Realty — Micro | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 18.9 | 0.0 | 81.1 |
| Financial Services — Large | 1.1 | 21.4 | 1.8 | 20.6 | 0.0 | 4.0 | 14.9 | 0.0 | 36.2 |
| Capital Goods — Mid | 2.5 | 0.0 | 4.0 | 0.8 | 7.3 | 10.1 | 14.3 | 2.8 | 58.2 |
| Consumer Durables — Small | 3.3 | 8.5 | 0.0 | 5.0 | 3.6 | 0.0 | 74.1 | 5.5 | 0.0 |
| Media Entertainment & Publication — Micro | 0.0 | 7.6 | 0.0 | 0.0 | 5.1 | 0.0 | 48.6 | 0.0 | 38.6 |
| Healthcare — Mid | 1.5 | 0.0 | 0.0 | 2.7 | 6.6 | 5.8 | 37.4 | 0.0 | 46.0 |
| Fast Moving Consumer Goods — Small | 5.8 | 2.7 | 0.0 | 2.0 | 0.0 | 0.0 | 34.0 | 0.0 | 55.5 |

<!-- T-282:LOO_ATTRIBUTION:END -->
