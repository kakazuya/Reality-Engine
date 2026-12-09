# W2 Growth Forecaster (`GROWTH_FORECASTER.md`)

**Status:** Stage 3 complete (`T-279`..`T-282` merged; `T-305` W4 sources and `T-306` 13-source retrain done: `panel_features.parquet`, `predictions.parquet`, `attribution_loo.csv`, and `source_weights_sector_size.csv` rebuilt on `truth_2026-12-08` + `t260_v5` + `D:/RealityEngine/w4_sources`, 85,559 prediction rows, 0 `fit_log` leak rows); pending final re-score once W1 announces the rebuilt snapshot. Independent PIT leak audit (`T-294`, `docs/research/FORECASTER_PIT_AUDIT.md`): **CLEAN WITH FINDINGS** — no target/training/2026 leak; upstream `t260_v5` pass-through valuation/ratio columns carry the known F01/F08 basis caveat and must be re-checked on the W1 rebuilt snapshot.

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
  The W4 groups read `D:/RealityEngine/w4_sources/*.db` (`build_source_features(..., w4_root=...)`, `--w4-root`; NaN when a store is missing). Contract, rules and caveats: `docs/W4_DATED_SOURCES.md` (Forecaster ingestion section). The retrain and 13-source attribution on all 12 groups plus `results_history_surprises` are `T-306` (below).

## Verification (`T-280`, `truth_2026-12-08.duckdb` + `D:/RealityEngine/t260_v5/forward_panel.parquet`)
- `python -m pytest -q reality_engine/tests/test_forecaster_sources.py` (`REALITY_DATA_ROOT=""`): 17 passed.
- `python -m reality_engine.scripts.ssd_write_lint reality_engine/research/forecaster_sources.py`: 0 findings.

## Verification (`T-305`, 4 W4 groups, `truth_2026-12-08.duckdb` + `t260_v5/forward_panel.parquet` + `D:/RealityEngine/w4_sources`)
- `REALITY_DATA_ROOT='' python -m pytest -q reality_engine/tests/test_forecaster_sources.py`: 31 passed (14 new W4 tests: 15:30 IST cutoff on news and RBI, Bank of India and CRISIL false-tag guards, CRISIL upgrade/downgrade and 1y roll, RBI/SEBI sector map and circular vs order split, 62-to-22 NSDL map, no `Total Financial Services` double count, 2024-03-31 report unusable on 2024-03-28, mislabelled 2023-02-28 NSDL report). `ssd_write_lint`: 0 findings.
- Real-data run (read-only, nothing written, 99,284 rows x 82 columns): 154 s build. Not-NaN coverage 2021-2025 / 2026: `w4_news` counts 100% / 100%, tone 1m 40.2% / 45.6%, tone 3m 62.6% / 75.3% (NaN with no items); `w4_crisil` 100% / 100% (non-zero on 5.6% of rows); `w4_reg_actions` 100% / 100% (non-zero 12-71%); `w4_nsdl_fpi_sector` 76.0% / 76.7% (the other ~24% of rows have no panel sector). All 4 groups non-zero.
- False-tag checks: `INE007A01025` rows 21,591 tagged vs 0 CRISIL-named; 2,076 CRISIL events over 1,391 entities, 0 on the CRISIL Ltd entity (max `w4_crisil_action_count_1y` on its panel rows 0). Bank of India news: 1,472 tagged rows -> 434 pass the guard -> 432 events after de-duplication. All 62 NSDL names mapped (142 reports, 22 sectors; the mislabelled 2023-02-28 report now sits on its own date with 22 sectors).
- Independent checker (`c9465b2e`, OpenCode Muse Ember): **PASS** (237.1s runtime; 70,135 rows in 2021–2025, 15,506 in 2026; 33.4% concall sentiment coverage; 10.67% Aug–Nov 2026 insider buy rate; zero look-ahead).

- **Expanding-Window 2Q/4Q/8Q Forecaster (`reality_engine/research/growth_forecaster.py`, tests `reality_engine/tests/test_growth_forecaster.py`, `T-281`):**
  Ensemble (`0.7 * HistGradientBoostingRegressor` + `0.3 * Ridge`) trained expanding-window monthly on strictly within-date cross-sectional percentile ranks (`[-0.5, +0.5]`) across all 13 sources (`ALL_SOURCES`, 104 features + `sector_code` + `size_code`; `T-306` retrain adds the 4 W4 groups, 18 features), predicting within-date rank of winsorized growth (`[2%, 98%]` of `train` only). Hard cutoff `FIT_CUTOFF = "2026-01-01"` clamped at API level (`known_date < 2026-01-01`, `0` 2026 rows ever fitted; `fit_log_max_known_date = 2025-12-30`, 426 `fit_log` rows, 0 rows with `max_known_date >= 2026-01-01` or `> fit_date`).
  - Output: `D:/RealityEngine/forecaster/predictions.parquet` (`85,559` rows `2021-01-29`..`2026-11-30`, sorted by `date, entity_id`), `D:/RealityEngine/forecaster/score_report.json`.
  - Independent checker (`007c413a`, OpenCode Muse Ember): **PASS** (`8/8` tests, `0` SSD lint findings, scipy recompute diff `0.0`).

- **Leave-One-Source-Out Attribution & Covered-Subset Scoring (`reality_engine/research/forecaster_attribution.py`, tests `reality_engine/tests/test_forecaster_attribution.py`, `T-282` / `T-306`):**
  Quarterly-refit (`refit_step=3`, `known_date < 2026-01-01`) LOO ablation (`compute_loo_attribution`) over all 13 `ALL_SOURCES` groups, sector × size positive-clipped lift weights (`compute_sector_size_weights`), and point-in-time covered-subset LOO scoring (`compute_covered_subset_loo`).

### Model vs Naive Baseline (`truth_2026-12-08.duckdb` + `D:/RealityEngine/t260_v5/`)

| Period | Target | Months | Model IC (NW-t) | Naive IC | ΔIC | Model Q5 Hit | Naive Q5 Hit | Model Q1 Hit | Naive Q1 Hit |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2021–2023 | `rev_2q` | 36 | **0.525** (18.06) | 0.230 | +0.295 | **80.6%** | 64.6% | **79.9%** | 63.1% |
| 2021–2023 | `rev_4q` | 36 | **0.264** (3.91) | 0.091 | +0.173 | **63.2%** | 56.7% | **66.6%** | 56.0% |
| 2021–2023 | `rev_8q` | 36 | **0.044** (1.19) | -0.010 | +0.054 | **51.3%** | 48.8% | **52.5%** | 49.3% |
| 2021–2023 | `pat_2q` | 36 | **0.530** (17.60) | 0.109 | +0.420 | **82.6%** | 57.2% | **82.5%** | 52.7% |
| 2021–2023 | `pat_4q` | 36 | **0.339** (5.13) | -0.054 | +0.393 | **70.0%** | 49.4% | **71.1%** | 41.2% |
| 2021–2023 | `pat_8q` | 36 | **0.144** (2.68) | -0.170 | +0.313 | **59.3%** | 41.2% | **58.5%** | 35.8% |
| 2024–2025 | `rev_2q` | 24 | **0.593** (72.98) | 0.343 | +0.249 | **84.1%** | 72.8% | **85.0%** | 66.4% |
| 2024–2025 | `rev_4q` | 24 | **0.440** (50.89) | 0.239 | +0.201 | **77.7%** | 66.2% | **76.2%** | 60.9% |
| 2024–2025 | `rev_8q` | 13 | **0.281** (16.01) | 0.234 | +0.047 | **64.8%** | 64.5% | **68.0%** | 60.1% |
| 2024–2025 | `pat_2q` | 24 | **0.494** (56.16) | 0.093 | +0.400 | **80.2%** | 56.8% | **79.3%** | 51.3% |
| 2024–2025 | `pat_4q` | 24 | **0.374** (44.97) | -0.033 | +0.407 | **73.8%** | 49.9% | **73.8%** | 43.4% |
| 2024–2025 | `pat_8q` | 13 | **0.305** (132.27) | -0.059 | +0.364 | **69.2%** | 46.7% | **69.2%** | 43.6% |
| 2026 (live) | `rev_2q` | 7 | **0.553** (55.45) | 0.318 | +0.235 | **82.6%** | 72.1% | **83.4%** | 63.5% |
| 2026 (live) | `rev_4q` | 1 | **0.378** (-) | 0.194 | +0.184 | **75.8%** | 62.9% | **75.8%** | 62.9% |
| 2026 (live) | `pat_2q` | 7 | **0.497** (49.00) | 0.115 | +0.383 | **79.5%** | 59.7% | **79.7%** | 50.6% |
| 2026 (live) | `pat_4q` | 1 | **0.323** (-) | -0.046 | +0.369 | **73.3%** | 55.7% | **67.9%** | 40.5% |

`T-306` 13-source retrain (`D:/RealityEngine/forecaster/score_report.json`): model Rank IC beats naive on all 12 cells in 2021–2023 and 2024–2025, with Q5/Q1 hit rates above naive in every cell. Against the 9-source run the changes are small (IC within ±0.01 on most cells; `rev_8q` 2021–2023 eases 0.053 → 0.044 while `pat_4q` 2024–2025 holds at 0.374): the W4 groups add breadth (especially in `Financial Services`, `FMCG`, `Power`, `Capital Goods`, `Chemicals`, and `Large`), not a step-change. Mean LOO ΔIC across the 6 targets (`2021–2023` / `2024–2025` / `2021–2025`): `w4_crisil` `+0.0001 / +0.0018 / +0.0005`, `w4_news` `-0.0003 / -0.0007 / -0.0004`, `w4_nsdl_fpi_sector` `+0.0000 / -0.0013 / -0.0006`, `w4_reg_actions` `-0.0016 / -0.0022 / -0.0017`.

<!-- T-282:LOO_ATTRIBUTION:START -->
## LOO Source Attribution & Sector × Size Weights (`T-282`)

Leave-one-source-out over all 13 sources (quarterly refit, `known_date < 2026-01-01`). Positive Δ means removing the source hurt the forecast, i.e. the source helps. Weights are positive-clipped normalized marginal Rank-IC lifts (mean over the 6 targets), summing to 100% per cell.

### Overall LOO Attribution (mean Δ across rev/pat 2Q/4Q/8Q)

| Source | ΔIC 2021–2023 | ΔIC 2024–2025 | ΔIC 2021–2025 | ΔQ5 hit 2021–2025 | ΔQ1 hit 2021–2025 | ΔSpread 2021–2025 |
|---|---|---|---|---|---|---|
| results_history_surprises | +0.091 | +0.086 | +0.089 | +4.4pp | +5.4pp | +0.180 |
| price_momentum | +0.055 | +0.048 | +0.051 | +3.2pp | +4.0pp | +0.094 |
| insider_buying | +0.003 | +0.000 | +0.002 | -0.0pp | +0.1pp | +0.000 |
| guidance_calls | +0.001 | +0.002 | +0.001 | +0.1pp | +0.1pp | -0.000 |
| fund_raises | +0.001 | +0.001 | +0.001 | +0.1pp | +0.2pp | +0.001 |
| w4_crisil | +0.000 | +0.002 | +0.001 | -0.0pp | +0.1pp | +0.001 |
| w4_news | -0.000 | -0.001 | -0.000 | -0.1pp | +0.0pp | +0.001 |
| w4_nsdl_fpi_sector | +0.000 | -0.001 | -0.001 | -0.1pp | -0.1pp | +0.001 |
| promoter_selling | -0.001 | +0.000 | -0.001 | -0.2pp | +0.1pp | +0.001 |
| w4_reg_actions | -0.002 | -0.002 | -0.002 | -0.0pp | -0.1pp | -0.000 |
| order_wins | -0.003 | +0.000 | -0.002 | -0.1pp | -0.1pp | -0.004 |
| holdings_flows | -0.003 | -0.002 | -0.003 | +0.0pp | -0.1pp | -0.008 |
| policy | -0.005 | -0.001 | -0.004 | -0.6pp | -0.1pp | -0.023 |

### Source Weights by Size Bucket (%)

| Size | insider_buying | promoter_selling | order_wins | fund_raises | guidance_calls | holdings_flows | price_momentum | policy | w4_news | w4_crisil | w4_reg_actions | w4_nsdl_fpi_sector | results_history_surprises |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Large | 0.2 | 2.6 | 0.0 | 0.0 | 0.6 | 0.0 | 36.0 | 0.0 | 0.0 | 0.6 | 0.0 | 2.5 | 57.5 |
| Mid | 1.8 | 0.0 | 0.0 | 0.0 | 3.6 | 0.0 | 29.6 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 64.9 |
| Small | 2.0 | 1.0 | 0.0 | 0.3 | 0.7 | 0.0 | 38.8 | 0.0 | 0.0 | 0.3 | 0.0 | 0.0 | 56.8 |
| Micro | 1.5 | 0.0 | 0.0 | 0.7 | 1.4 | 0.0 | 43.1 | 0.0 | 0.0 | 0.1 | 0.0 | 0.0 | 53.2 |

### Source Weights by Sector (%)

| Sector | insider_buying | promoter_selling | order_wins | fund_raises | guidance_calls | holdings_flows | price_momentum | policy | w4_news | w4_crisil | w4_reg_actions | w4_nsdl_fpi_sector | results_history_surprises |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Capital Goods | 0.0 | 0.0 | 0.0 | 0.5 | 2.1 | 0.0 | 43.6 | 0.0 | 0.0 | 0.5 | 0.0 | 0.0 | 53.3 |
| Financial Services | 2.8 | 3.0 | 0.9 | 1.6 | 0.0 | 0.0 | 27.0 | 0.0 | 0.0 | 0.0 | 0.4 | 2.3 | 62.0 |
| Chemicals | 1.9 | 0.0 | 1.3 | 3.3 | 1.4 | 0.0 | 31.0 | 4.2 | 0.0 | 0.0 | 0.0 | 0.3 | 56.6 |
| Healthcare | 2.1 | 1.9 | 0.5 | 0.0 | 3.9 | 2.1 | 50.5 | 0.0 | 1.1 | 0.8 | 0.0 | 0.0 | 37.1 |
| Fast Moving Consumer Goods | 5.8 | 2.0 | 1.5 | 2.1 | 3.0 | 3.7 | 40.1 | 0.2 | 0.2 | 1.2 | 0.0 | 0.0 | 40.1 |
| Automobile and Auto Components | 0.0 | 4.6 | 0.0 | 1.1 | 4.1 | 3.0 | 24.3 | 1.2 | 0.8 | 0.1 | 0.0 | 2.4 | 58.2 |
| Consumer Durables | 0.0 | 0.1 | 0.0 | 3.5 | 0.9 | 0.0 | 65.4 | 0.0 | 0.0 | 2.3 | 0.4 | 0.0 | 27.4 |
| Information Technology | 0.0 | 0.0 | 0.0 | 0.0 | 2.6 | 0.0 | 64.9 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 32.4 |
| Consumer Services | 0.0 | 0.0 | 0.0 | 0.0 | 1.5 | 0.0 | 49.1 | 0.0 | 0.0 | 0.0 | 0.0 | 0.4 | 49.1 |
| Services | 4.4 | 0.0 | 1.1 | 0.0 | 0.0 | 0.0 | 38.2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 56.3 |
| Unknown | 1.3 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 53.1 | 0.0 | 0.0 | 0.0 | 0.0 | 0.8 | 44.8 |
| Textiles | 1.8 | 0.0 | 0.0 | 0.0 | 3.8 | 0.0 | 42.4 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 52.0 |
| Construction | 2.0 | 1.4 | 0.0 | 1.5 | 0.0 | 3.8 | 3.5 | 2.6 | 0.0 | 0.0 | 0.0 | 0.0 | 85.3 |
| Realty | 1.0 | 0.0 | 0.0 | 0.0 | 5.6 | 4.1 | 46.5 | 0.0 | 0.4 | 0.4 | 0.0 | 1.5 | 40.7 |
| Metals & Mining | 0.4 | 0.0 | 0.3 | 2.4 | 0.0 | 0.0 | 23.4 | 2.3 | 0.6 | 1.6 | 0.0 | 0.0 | 69.0 |
| Oil Gas & Consumable Fuels | 0.0 | 0.0 | 0.0 | 0.0 | 11.9 | 0.0 | 20.1 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 68.0 |
| Construction Materials | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 6.4 | 0.0 | 0.0 | 0.0 | 3.8 | 0.0 | 0.0 | 89.7 |
| Power | 4.3 | 0.0 | 0.0 | 0.0 | 9.2 | 0.0 | 0.0 | 0.0 | 0.0 | 1.2 | 0.0 | 4.1 | 81.1 |
| Media Entertainment & Publication | 1.3 | 0.0 | 0.0 | 0.0 | 8.6 | 0.0 | 45.6 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 44.5 |
| Telecommunication | 2.4 | 1.8 | 0.0 | 2.8 | 0.0 | 5.2 | 28.6 | 1.7 | 0.0 | 0.0 | 1.0 | 0.0 | 56.5 |
| Forest Materials | 0.0 | 7.9 | 0.4 | 1.6 | 3.6 | 2.1 | 16.1 | 1.9 | 0.0 | 2.7 | 0.0 | 0.0 | 63.6 |
| Utilities | 12.7 | 0.0 | 0.0 | 35.2 | 0.0 | 0.0 | 48.5 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 3.6 |
| Diversified | 0.2 | 3.4 | 14.6 | 20.5 | 0.0 | 0.0 | 52.1 | 0.0 | 0.0 | 0.0 | 0.0 | 9.2 | 0.0 |

### Source Weights by Sector × Size (%)

Top 25 populated cells shown; full table in `D:\RealityEngine\forecaster\source_weights_sector_size.csv`.

| Sector — Size | insider_buying | promoter_selling | order_wins | fund_raises | guidance_calls | holdings_flows | price_momentum | policy | w4_news | w4_crisil | w4_reg_actions | w4_nsdl_fpi_sector | results_history_surprises |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Capital Goods — Micro | 0.8 | 0.0 | 0.0 | 0.4 | 0.0 | 0.0 | 57.1 | 0.0 | 0.0 | 0.4 | 0.0 | 0.0 | 41.3 |
| Chemicals — Micro | 2.5 | 0.0 | 2.3 | 3.1 | 0.0 | 0.0 | 28.4 | 5.7 | 0.0 | 0.0 | 0.0 | 0.0 | 58.1 |
| Financial Services — Micro | 4.9 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 30.4 | 0.0 | 0.7 | 0.0 | 0.0 | 1.2 | 62.9 |
| Fast Moving Consumer Goods — Micro | 6.1 | 5.7 | 2.9 | 0.3 | 4.6 | 6.5 | 55.3 | 0.0 | 0.2 | 0.7 | 0.0 | 0.8 | 16.9 |
| Healthcare — Micro | 4.2 | 7.6 | 0.3 | 0.7 | 4.5 | 0.0 | 37.1 | 1.2 | 1.1 | 0.8 | 0.1 | 0.0 | 42.5 |
| Capital Goods — Small | 1.6 | 0.0 | 0.0 | 1.0 | 4.5 | 0.0 | 32.6 | 0.0 | 0.0 | 0.8 | 0.0 | 0.5 | 59.0 |
| Consumer Durables — Micro | 0.0 | 0.0 | 0.0 | 5.4 | 0.0 | 8.3 | 45.1 | 0.0 | 0.0 | 2.9 | 0.0 | 0.0 | 38.3 |
| Information Technology — Micro | 0.0 | 0.0 | 0.0 | 0.0 | 3.8 | 0.6 | 62.4 | 0.0 | 0.7 | 0.0 | 0.0 | 0.0 | 32.5 |
| Automobile and Auto Components — Micro | 0.0 | 7.0 | 1.4 | 3.0 | 3.5 | 0.9 | 10.5 | 2.4 | 0.0 | 0.2 | 0.9 | 4.8 | 65.4 |
| Unknown — Micro | 1.8 | 0.0 | 0.0 | 0.0 | 0.6 | 0.0 | 51.5 | 0.0 | 1.4 | 0.0 | 0.0 | 0.0 | 44.6 |
| Textiles — Micro | 0.0 | 0.0 | 0.0 | 0.0 | 3.2 | 0.0 | 51.6 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 45.2 |
| Financial Services — Mid | 8.2 | 2.7 | 1.3 | 3.9 | 0.0 | 1.6 | 18.0 | 0.2 | 0.0 | 0.0 | 0.0 | 3.2 | 61.1 |
| Services — Micro | 6.2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 35.1 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 58.6 |
| Financial Services — Small | 0.9 | 3.6 | 0.0 | 0.0 | 5.2 | 1.4 | 36.9 | 0.0 | 0.0 | 0.0 | 0.3 | 2.6 | 49.2 |
| Consumer Services — Micro | 6.8 | 1.6 | 0.0 | 0.0 | 9.0 | 0.0 | 29.7 | 0.0 | 0.0 | 0.1 | 0.0 | 2.6 | 50.3 |
| Construction — Micro | 0.8 | 1.3 | 0.0 | 0.7 | 0.0 | 0.7 | 17.9 | 0.2 | 0.0 | 0.0 | 0.0 | 0.0 | 78.4 |
| Chemicals — Small | 2.9 | 0.0 | 0.0 | 1.5 | 1.2 | 0.0 | 26.5 | 2.7 | 0.7 | 0.3 | 0.0 | 2.9 | 61.4 |
| Healthcare — Small | 0.0 | 2.4 | 2.7 | 0.0 | 4.2 | 9.3 | 58.3 | 1.2 | 4.1 | 3.2 | 3.5 | 0.0 | 11.2 |
| Realty — Micro | 0.0 | 0.0 | 0.0 | 0.0 | 3.0 | 0.0 | 22.2 | 0.0 | 0.1 | 0.4 | 0.0 | 3.7 | 70.5 |
| Financial Services — Large | 0.0 | 13.8 | 0.3 | 17.7 | 0.0 | 0.6 | 19.4 | 0.0 | 4.1 | 2.6 | 0.0 | 10.1 | 31.5 |
| Capital Goods — Mid | 0.4 | 0.0 | 3.4 | 1.6 | 9.6 | 7.5 | 12.9 | 1.1 | 0.0 | 0.0 | 1.6 | 0.0 | 61.9 |
| Consumer Durables — Small | 0.0 | 9.4 | 0.0 | 4.9 | 2.0 | 0.0 | 75.9 | 1.9 | 0.0 | 1.7 | 4.1 | 0.0 | 0.0 |
| Media Entertainment & Publication — Micro | 0.8 | 5.1 | 0.0 | 0.0 | 5.1 | 0.0 | 51.6 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 37.4 |
| Healthcare — Mid | 3.2 | 0.0 | 0.0 | 0.2 | 8.1 | 0.0 | 35.6 | 0.0 | 1.7 | 0.0 | 0.0 | 0.2 | 51.0 |
| Fast Moving Consumer Goods — Small | 2.1 | 5.0 | 0.0 | 0.9 | 0.0 | 0.0 | 34.4 | 0.9 | 0.0 | 0.7 | 0.0 | 0.0 | 56.0 |

<!-- T-282:LOO_ATTRIBUTION:END -->

## Why `insider_buying` shows +0.002 ΔIC on growth yet is W3's strongest price signal (Covered-Subset Test)

In the 13-source LOO table above, `insider_buying` adds `+0.0020` mean Rank-IC lift (`+0.0028` in 2021–2023, `+0.0003` in 2024–2025), yet it is W3's strongest standalone equity alpha signal (`FACTOR_LOOP.md`). Testing `2021–2025` (`n = 70,053` panel rows; Aug–Nov 2026 `n = 5,868`) splits this into coverage vs tail concentration:

- **Coverage:** `ins_buy_val_mcap_3m > 0` fires on `15.00%` of `2021–2025` rows (`10,509 / 70,053`) and `10.67%` in Aug–Nov 2026 (`626 / 5,868`); `ins_buy_val_mcap_12m > 0` fires on `31.74%` (`22,238 / 70,053`); W3's `buy_to_prior_holding_3m > 0` fires on `10.08%`.
- **Standalone Rank IC (`ALL` vs `COV > 0`, `2021–2025`):**

| Feature (`2021–2025`) | `ret_ex_6m` ALL / COV | `ret_ex_12m` ALL / COV | `rev_2q` ALL / COV | `rev_4q` ALL / COV | `pat_2q` ALL / COV | `pat_4q` ALL / COV |
|---|---|---|---|---|---|---|
| `ins_buy_val_mcap_3m` (`15.0%` cov) | `+0.0000` / **`+0.0329`** | `-0.0068` / **`+0.0548`** | `+0.0509` / `+0.0114` | `+0.0496` / `+0.0020` | `+0.0183` / `+0.0253` | `+0.0127` / **`+0.0347`** |
| `ins_buy_val_mcap_12m` (`31.7%` cov) | `+0.0026` / `+0.0042` | `+0.0001` / `+0.0166` | `+0.0613` / `+0.0042` | `+0.0646` / `+0.0011` | `+0.0170` / `+0.0085` | `+0.0197` / `+0.0217` |
| W3 `buy_to_prior_holding_3m` (`10.1%` cov) | `+0.0202` / **`+0.0328`** | `+0.0206` / `+0.0190` | `+0.0466` / `+0.0267` | `+0.0433` / `-0.0143` | `+0.0252` / **`+0.0413`** | `+0.0155` / `+0.0271` |

- **Covered-Subset LOO (`FULL` vs `NO_insider_buying`, `2021–2025`, 6-target mean):** `ALL` (`n = 70,053`) `0.3162` vs `0.3142` (`ΔIC = +0.0020`); `COV_3m (> 0)` (`n = 10,509`, `16.68%` of finite) `0.3032` vs `0.3031` (`ΔIC = +0.0001`, led by `pat_8q +0.0022`, `pat_4q +0.0016`, `rev_2q +0.0010`); `COV_12m (> 0)` (`n = 22,238`, `35.29%` of finite) `0.3106` vs `0.3106` (`ΔIC = +0.0000`, `pat_4q +0.0032`); `UNCOV_12m (== 0)` (`n = 40,775`) `0.3146` vs `0.3145` (`ΔIC = +0.0002`).
- **Takeaway:** Full-universe growth rank forecasting is dominated by ~100%-coverage `results_history_surprises` (`+0.089` ΔIC) and `price_momentum` (`+0.051` ΔIC), and tree splits on the zero/non-zero boundary plus correlated features already explain most cross-sectional growth rank even inside `COV`. Conversely, W3's concentrated top-20 portfolio trades directly inside the active `~10–15%` insider-buying tail, capturing valuation/rerating excess-return alpha (`+0.033` to `+0.055` IC on `ret_ex_6m/12m`) that does not show up in full-panel growth ΔIC.

## GPU engine, W7 group and placebo batch (T-307, W8 Colab item 1)

- **Engines (`growth_forecaster.py`, `forecaster_attribution.py`):** `--engine default` is the unchanged HGB ensemble. `--engine xgb-gpu` swaps only the tree learner for XGBoost histogram trees (`device="cuda"` when a GPU is usable via torch/nvidia-smi probe, else CPU; falls back to HGB when XGBoost is missing or a fit fails, with the CUDA failure cached per process) and forces serial fits (`workers=1`). Features, targets, walk-forward and the hard `FIT_CUTOFF` 2026-01-01 are identical; `score_report.json`/`attribution_summary.json` record `engine`, `start` and the resolved device. Attribution threads the engine through `fit_predict_schedule`/`compute_loo_attribution` and ablates every group in `ALL_SOURCES` dynamically.
- **W7 group (`forecaster_sources.py`):** `w7_quantities` (`order_book_to_rev`, `capacity_yoy_pct`, `capacity_utilisation_pct`, `volume_yoy_pct`, `inventory_to_rev`, `raw_material_to_rev`) is now a 14th source group. Correction to the W8 brief's premise: W7 was wired into factor_loop books (extra-feature parquet), **not** into `panel_features.parquet` (0 W7 columns there), so the group is all-NaN/absent until the PIT `w7_quantity_features` parquet is joined on `(date, entity_id)` — the Colab notebook stage 0 does this; `build_source_features` does not read the W7 store and leaves the group NaN. Panels without the columns produce identical default-engine predictions.
- **`--start` / 2010 history:** both CLIs accept `--start` (default `2021-01-01`; `2010-01-01` works the day a panel reaches back). Not fed yet: the current panel starts 2019-01-31 and the W4 2010–2020 stores cover results/holdings/flows for 371 filers only, not the full PIT universe grid or the other eleven source groups — a results-only join would silently change the universe. Assessed 2026-12-10; rationale in `docs/COLAB.md`.
- **Placebo batch (`placebo_batch.py`, `colab/placebo_books.json`):** N=1000 same-date-shuffle replications per book in one parquet per book, resumable per wave, joblib-parallel (fork shares EngineData on Linux; loky chunk-pickle fallback). Each replication is one `factor_loop.compute_placebos(draws=1, seed=...)` call — no maths reimplemented, same `pre_tax_cost_only` basis and caveats. Six books with spec hashes verified against post-mortems (W3-0115 `3f109b818db6`, W3-0169 `4b42721d696a`, W3-0170 `0983b77956f2`, W3-0171 `7e2b0a3f793e`, W3-0180 `696bac321127`, W3-0184 `7eef346ad8bc`). Colab builds EngineData from exported frames (`export_frames`: px cache + index closes + tax rules) so the 11 GB snapshot is never uploaded. Live/2026 windows refused; no ledger writes.
- **Notebook:** `colab/forecaster_gpu.ipynb` (Drive copy in `InfoDiffusion_archive/colab/`), runtime A100, ~24–48 units estimated of the ~100 budgeted. How-to, resume and inputs: `docs/COLAB.md`. Local CPU smoke (tiny slice, all stages): pass; tests `test_growth_forecaster_gpu.py` + `test_placebo_batch.py` pass with the existing forecaster/attribution suites (25 passed).
