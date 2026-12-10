# W2 Growth Forecaster (`GROWTH_FORECASTER.md`)

**Status:** Stage 3 complete and re-scored on the W1 rebuilt snapshot (`T-310`, 10 Dec 2026): `truth_2026-12-10.duckdb` + `panel_2026-12-10` + `D:/RealityEngine/w4_sources`, 13 sources, outputs in `D:/RealityEngine/forecaster/2026-12-10/` (12-08 outputs kept in `D:/RealityEngine/forecaster/` for comparison). Beats naive in 12/12 Prove cells; independent recompute PASS. Independent PIT leak audit (`T-294`, `docs/research/FORECASTER_PIT_AUDIT.md`): **CLEAN WITH FINDINGS** on 12-08; W1 reports the upstream F01/F08 basis findings it named fixed in the rebuilt snapshot (`D:/RealityEngine/rebuild_2026-12/checks/assembly_check_final.md`, 45/46 audits pass; only the F20 raw-freshness lag stays open); not re-audited here.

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

### Model vs Naive Baseline, rebuilt snapshot (`T-310`: `truth_2026-12-10.duckdb` + `panel_2026-12-10`) — acceptance basis

Output `D:/RealityEngine/forecaster/2026-12-10/` (`predictions.parquet` 85,636 rows, `fit_log_max_known_date` 2025-12-30, 0 leak rows; panel 99,281 x 136). Independent Muse Ember recompute: **PASS** (`CHECK_scores.md`, 72 numbers exact). Hit rates are the mean over months of the share of top-/bottom-fifth names landing above/below that month's median target.

| Period | Target | Months | Model IC (NW-t) | 12-08 IC | ΔIC vs 12-08 | Naive IC | Model Q5 Hit | Naive Q5 Hit | Model Q1 Hit | Naive Q1 Hit |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2021–2023 | `rev_2q` | 36 | **0.530** (20.05) | 0.525 | +0.005 | 0.231 | **81.1%** | 64.8% | **80.1%** | 63.6% |
| 2021–2023 | `rev_4q` | 36 | **0.270** (3.98) | 0.264 | +0.005 | 0.095 | **62.8%** | 56.8% | **67.2%** | 56.6% |
| 2021–2023 | `rev_8q` | 36 | **0.077** (2.12) | 0.044 | +0.033 | 0.001 | **53.9%** | 49.2% | **55.7%** | 50.4% |
| 2021–2023 | `pat_2q` | 36 | **0.536** (21.88) | 0.530 | +0.006 | 0.105 | **83.2%** | 56.5% | **81.9%** | 52.7% |
| 2021–2023 | `pat_4q` | 36 | **0.333** (5.31) | 0.339 | -0.006 | -0.056 | **68.8%** | 48.7% | **71.5%** | 42.0% |
| 2021–2023 | `pat_8q` | 36 | **0.167** (3.94) | 0.144 | +0.024 | -0.162 | **59.6%** | 40.8% | **62.2%** | 37.1% |
| 2024–2025 | `rev_2q` | 24 | **0.591** (74.90) | 0.593 | -0.001 | 0.346 | **84.1%** | 72.9% | **85.0%** | 66.5% |
| 2024–2025 | `rev_4q` | 24 | **0.438** (57.64) | 0.440 | -0.003 | 0.243 | **77.4%** | 66.4% | **76.0%** | 61.1% |
| 2024–2025 | `rev_8q` | 13 | **0.276** (15.83) | 0.281 | -0.005 | 0.241 | **66.3%** | 65.3% | **68.4%** | 60.1% |
| 2024–2025 | `pat_2q` | 24 | **0.491** (58.58) | 0.494 | -0.003 | 0.097 | **80.0%** | 57.0% | **78.4%** | 51.7% |
| 2024–2025 | `pat_4q` | 24 | **0.374** (47.76) | 0.374 | +0.000 | -0.035 | **74.2%** | 50.1% | **73.2%** | 43.2% |
| 2024–2025 | `pat_8q` | 13 | **0.305** (45.46) | 0.305 | -0.001 | -0.070 | **68.6%** | 45.9% | **68.8%** | 42.8% |

Model beats naive on IC, Q5 and Q1 hit in **12/12** Prove cells. Changes vs 12-08 are within ±0.006 IC except gains on the 8Q targets in 2021–2023 (`rev_8q` +0.033, `pat_8q` +0.024). Cause: revenue targets are identical wherever both runs have a value (only row membership changes, e.g. `rev_8q` 2021–2025: 576 rows only in 12-08, 433 only in 12-10); PAT targets differ on 2,527 of 35,773 overlapping `pat_8q` rows and 3,484 of 50,118 `pat_4q` rows, and 1,108 `pat_8q` rows drop out, because W1 Round 7 no longer reads a quarantined finance cost / depreciation as zero (those PAT windows become NaN). Comparison table: `D:/RealityEngine/forecaster/2026-12-10/score_compare_vs_2026-12-08.csv`.

LOO on the rebuilt snapshot (section below, `attribution_loo.csv` 252 rows): `results_history_surprises` (+0.091 mean ΔIC 2021–2025) and `price_momentum` (+0.063, up from +0.051) still carry the forecast; every other group is within ±0.002. `policy` moves from -0.004 to +0.001 and `insider_buying` from +0.002 to +0.001. `w7_quantities` is listed as a 14th arm with ΔIC 0.000 because the laptop panel carries no W7 columns (only the Colab stage 0 joins them).

### Model vs Naive Baseline, superseded 12-08 run (`truth_2026-12-08.duckdb` + `D:/RealityEngine/t260_v5/`)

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

Leave-one-source-out over all 14 sources (quarterly refit, `known_date < 2026-01-01`). Positive Δ means removing the source hurt the forecast, i.e. the source helps. Weights are positive-clipped normalized marginal Rank-IC lifts (mean over the 6 targets), summing to 100% per cell.

### Overall LOO Attribution (mean Δ across rev/pat 2Q/4Q/8Q)

| Source | ΔIC 2021–2023 | ΔIC 2024–2025 | ΔIC 2021–2025 | ΔQ5 hit 2021–2025 | ΔQ1 hit 2021–2025 | ΔSpread 2021–2025 |
|---|---|---|---|---|---|---|
| results_history_surprises | +0.094 | +0.087 | +0.091 | +4.4pp | +5.8pp | +0.189 |
| price_momentum | +0.072 | +0.049 | +0.063 | +3.6pp | +4.8pp | +0.145 |
| guidance_calls | +0.001 | +0.001 | +0.001 | +0.3pp | +0.1pp | +0.004 |
| policy | +0.003 | -0.002 | +0.001 | -0.2pp | +0.1pp | +0.002 |
| fund_raises | +0.001 | +0.002 | +0.001 | +0.2pp | -0.0pp | +0.004 |
| insider_buying | +0.001 | +0.001 | +0.001 | -0.1pp | +0.0pp | -0.002 |
| w4_crisil | -0.000 | +0.000 | +0.000 | +0.0pp | +0.0pp | +0.000 |
| w7_quantities | +0.000 | +0.000 | +0.000 | +0.0pp | +0.0pp | +0.000 |
| w4_news | -0.000 | -0.000 | -0.000 | +0.0pp | -0.1pp | -0.001 |
| w4_reg_actions | -0.001 | +0.000 | -0.000 | +0.1pp | -0.1pp | -0.000 |
| order_wins | -0.002 | +0.002 | -0.001 | +0.0pp | -0.0pp | -0.000 |
| w4_nsdl_fpi_sector | +0.000 | -0.003 | -0.001 | -0.0pp | -0.1pp | -0.003 |
| promoter_selling | -0.002 | +0.001 | -0.001 | -0.1pp | -0.1pp | +0.002 |
| holdings_flows | -0.004 | +0.001 | -0.002 | -0.1pp | -0.2pp | -0.008 |

### Source Weights by Size Bucket (%)

| Size | insider_buying | promoter_selling | order_wins | fund_raises | guidance_calls | holdings_flows | price_momentum | policy | w4_news | w4_crisil | w4_reg_actions | w4_nsdl_fpi_sector | w7_quantities | results_history_surprises |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Large | 2.6 | 1.7 | 0.0 | 0.9 | 3.3 | 0.0 | 40.5 | 0.0 | 0.1 | 0.0 | 0.3 | 1.8 | 0.0 | 48.9 |
| Mid | 0.0 | 0.0 | 0.0 | 0.1 | 1.9 | 1.0 | 30.2 | 0.0 | 0.3 | 0.3 | 0.0 | 0.0 | 0.0 | 66.1 |
| Small | 0.0 | 0.9 | 0.0 | 0.0 | 1.0 | 0.0 | 43.2 | 2.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 52.7 |
| Micro | 0.5 | 0.0 | 0.0 | 0.5 | 0.7 | 0.0 | 48.0 | 0.1 | 0.0 | 0.1 | 0.0 | 0.0 | 0.0 | 50.1 |

### Source Weights by Sector (%)

| Sector | insider_buying | promoter_selling | order_wins | fund_raises | guidance_calls | holdings_flows | price_momentum | policy | w4_news | w4_crisil | w4_reg_actions | w4_nsdl_fpi_sector | w7_quantities | results_history_surprises |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Capital Goods | 0.3 | 0.8 | 0.0 | 0.3 | 0.0 | 0.3 | 48.4 | 2.4 | 0.0 | 0.0 | 0.4 | 0.0 | 0.0 | 47.1 |
| Financial Services | 0.2 | 0.0 | 0.0 | 0.1 | 0.0 | 0.0 | 33.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.3 | 0.0 | 66.5 |
| Healthcare | 0.6 | 0.0 | 0.0 | 0.0 | 3.8 | 0.0 | 51.1 | 0.0 | 0.3 | 0.3 | 0.0 | 0.0 | 0.0 | 43.9 |
| Chemicals | 0.0 | 0.0 | 0.0 | 0.5 | 2.5 | 0.0 | 28.4 | 5.2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 63.5 |
| Fast Moving Consumer Goods | 7.2 | 0.0 | 0.9 | 2.1 | 0.3 | 0.0 | 55.9 | 4.5 | 0.5 | 0.5 | 0.0 | 0.0 | 0.0 | 28.2 |
| Construction | 3.4 | 0.0 | 0.5 | 0.0 | 0.0 | 0.0 | 33.3 | 1.5 | 0.6 | 0.0 | 0.4 | 1.3 | 0.0 | 59.1 |
| Automobile and Auto Components | 0.9 | 0.0 | 0.0 | 1.4 | 5.1 | 4.7 | 31.1 | 0.2 | 0.2 | 0.1 | 0.0 | 2.3 | 0.0 | 54.0 |
| Information Technology | 0.0 | 1.0 | 0.4 | 0.0 | 3.8 | 0.0 | 55.7 | 0.0 | 0.0 | 0.0 | 0.0 | 0.3 | 0.0 | 38.7 |
| Metals & Mining | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 1.5 | 41.4 | 0.3 | 0.0 | 0.3 | 0.4 | 0.9 | 0.0 | 55.1 |
| Consumer Durables | 0.0 | 1.5 | 0.0 | 1.1 | 1.5 | 4.1 | 27.7 | 0.6 | 0.5 | 1.1 | 0.0 | 0.0 | 0.0 | 62.0 |
| Textiles | 0.9 | 0.0 | 0.0 | 0.0 | 3.2 | 0.0 | 48.5 | 2.2 | 0.3 | 0.0 | 1.1 | 0.0 | 0.0 | 43.8 |
| Power | 2.9 | 0.0 | 0.0 | 3.3 | 0.0 | 0.0 | 24.8 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 69.0 |
| Consumer Services | 2.0 | 0.0 | 2.2 | 3.2 | 2.5 | 1.2 | 40.1 | 2.8 | 0.6 | 0.8 | 1.0 | 1.5 | 0.0 | 42.3 |
| Services | 0.0 | 0.0 | 1.0 | 0.0 | 0.0 | 0.0 | 36.2 | 0.2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 62.7 |
| Oil Gas & Consumable Fuels | 0.0 | 0.0 | 0.1 | 1.4 | 1.4 | 1.0 | 38.9 | 1.8 | 0.0 | 0.6 | 0.7 | 1.3 | 0.0 | 52.8 |
| Construction Materials | 0.0 | 4.6 | 0.2 | 1.9 | 6.0 | 2.1 | 0.0 | 0.0 | 0.0 | 0.5 | 0.0 | 1.1 | 0.0 | 83.6 |
| Media Entertainment & Publication | 0.0 | 0.0 | 4.0 | 1.7 | 3.8 | 0.0 | 75.0 | 0.0 | 0.0 | 0.4 | 2.0 | 1.6 | 0.0 | 11.4 |
| Telecommunication | 2.0 | 1.7 | 0.0 | 0.1 | 0.0 | 4.1 | 25.5 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 66.6 |
| Realty | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 41.5 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 58.5 |
| Forest Materials | 0.0 | 1.1 | 1.0 | 2.1 | 0.0 | 0.0 | 18.7 | 3.0 | 0.2 | 2.1 | 1.7 | 0.0 | 0.0 | 70.1 |
| unknown | 8.3 | 3.3 | 6.8 | 6.0 | 9.0 | 5.4 | 29.8 | 9.0 | 0.0 | 2.8 | 5.4 | 4.3 | 0.0 | 9.9 |

### Source Weights by Sector × Size (%)

Top 25 populated cells shown; full table in `D:\RealityEngine\forecaster\2026-12-10\source_weights_sector_size.csv`.

| Sector — Size | insider_buying | promoter_selling | order_wins | fund_raises | guidance_calls | holdings_flows | price_momentum | policy | w4_news | w4_crisil | w4_reg_actions | w4_nsdl_fpi_sector | w7_quantities | results_history_surprises |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Capital Goods — Micro | 0.3 | 0.9 | 0.0 | 0.5 | 0.0 | 0.8 | 56.3 | 2.5 | 0.4 | 0.4 | 0.7 | 0.0 | 0.0 | 37.2 |
| Chemicals — Micro | 0.0 | 0.0 | 0.0 | 0.3 | 1.1 | 0.0 | 31.0 | 4.8 | 0.1 | 0.0 | 0.0 | 0.0 | 0.0 | 62.7 |
| Financial Services — Micro | 0.0 | 0.0 | 0.0 | 0.0 | 0.6 | 0.0 | 31.8 | 0.0 | 0.7 | 0.0 | 0.0 | 0.0 | 0.0 | 67.0 |
| Fast Moving Consumer Goods — Micro | 4.6 | 1.2 | 1.2 | 0.8 | 0.0 | 0.0 | 82.3 | 3.1 | 0.0 | 0.4 | 0.3 | 0.4 | 0.0 | 5.6 |
| Healthcare — Micro | 0.7 | 0.0 | 0.0 | 0.0 | 0.7 | 0.0 | 49.6 | 0.0 | 1.1 | 0.2 | 0.0 | 0.0 | 0.0 | 47.6 |
| Construction — Micro | 0.7 | 0.0 | 0.0 | 0.0 | 0.5 | 0.0 | 34.5 | 2.0 | 0.4 | 0.0 | 0.0 | 0.4 | 0.0 | 61.5 |
| Automobile and Auto Components — Micro | 0.5 | 1.1 | 0.0 | 0.6 | 4.4 | 6.0 | 27.6 | 0.0 | 0.0 | 0.2 | 0.0 | 0.1 | 0.0 | 59.5 |
| Information Technology — Micro | 0.0 | 0.0 | 0.0 | 0.0 | 2.0 | 1.1 | 59.8 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 37.2 |
| Textiles — Micro | 0.0 | 0.0 | 0.0 | 0.0 | 3.4 | 0.0 | 64.2 | 1.0 | 0.5 | 0.0 | 1.4 | 0.0 | 0.0 | 29.6 |
| Financial Services — Mid | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 22.8 | 0.0 | 0.2 | 1.5 | 0.0 | 0.0 | 0.0 | 75.4 |
| Financial Services — Small | 0.0 | 0.6 | 0.0 | 0.0 | 2.2 | 0.0 | 42.1 | 1.1 | 0.0 | 0.0 | 2.2 | 0.7 | 0.0 | 51.0 |
| Consumer Durables — Micro | 2.4 | 0.0 | 0.0 | 0.0 | 0.0 | 6.9 | 28.2 | 0.0 | 2.2 | 0.8 | 0.0 | 0.0 | 0.0 | 59.5 |
| Capital Goods — Small | 0.0 | 0.4 | 0.0 | 0.9 | 1.6 | 0.0 | 44.7 | 2.3 | 0.0 | 0.0 | 1.0 | 0.7 | 0.0 | 48.3 |
| Metals & Mining — Micro | 0.0 | 0.0 | 1.2 | 0.0 | 0.8 | 0.0 | 37.8 | 1.0 | 0.4 | 0.0 | 1.4 | 0.7 | 0.0 | 56.7 |
| Services — Micro | 0.0 | 0.0 | 2.4 | 3.3 | 0.0 | 0.0 | 35.7 | 5.5 | 0.0 | 0.0 | 0.7 | 0.0 | 0.0 | 52.4 |
| Healthcare — Small | 0.0 | 0.1 | 2.0 | 0.0 | 7.3 | 0.0 | 55.3 | 0.0 | 0.0 | 0.0 | 2.1 | 0.0 | 0.0 | 33.2 |
| Consumer Services — Micro | 0.0 | 3.3 | 0.0 | 0.0 | 0.9 | 0.0 | 27.5 | 0.0 | 0.2 | 0.0 | 0.0 | 2.1 | 0.0 | 66.1 |
| Financial Services — Large | 0.0 | 29.4 | 2.2 | 11.7 | 0.0 | 0.0 | 4.1 | 0.0 | 0.0 | 0.5 | 0.0 | 0.0 | 0.0 | 52.0 |
| Fast Moving Consumer Goods — Small | 6.4 | 0.1 | 0.0 | 0.2 | 0.0 | 0.0 | 43.7 | 0.6 | 1.3 | 2.4 | 0.0 | 0.0 | 0.0 | 45.3 |
| Construction — Small | 1.2 | 6.7 | 0.5 | 3.3 | 2.4 | 0.0 | 20.2 | 1.8 | 0.3 | 0.0 | 1.0 | 1.3 | 0.0 | 61.5 |
| Chemicals — Small | 0.9 | 3.3 | 2.5 | 0.0 | 3.0 | 0.0 | 16.3 | 6.6 | 0.0 | 0.1 | 0.0 | 0.0 | 0.0 | 67.4 |
| Healthcare — Mid | 0.0 | 0.0 | 0.0 | 0.0 | 1.6 | 0.0 | 28.4 | 0.0 | 0.0 | 1.2 | 0.0 | 0.0 | 0.0 | 68.8 |
| Construction Materials — Micro | 0.0 | 0.0 | 0.0 | 0.0 | 0.6 | 0.0 | 9.9 | 0.0 | 0.7 | 0.2 | 0.0 | 0.4 | 0.0 | 88.3 |
| Power — Micro | 5.7 | 0.0 | 0.0 | 2.4 | 0.0 | 0.0 | 22.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 69.9 |
| Capital Goods — Mid | 4.5 | 0.6 | 2.4 | 4.6 | 1.9 | 14.7 | 6.5 | 2.9 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 61.9 |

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

## Stability and stabilisers (`T-311`, written 2026-12-10 11:59 IST, before any grid run)

> **Check (10 Dec, Muse Code, `D:/RealityEngine/forecaster/stable_2026-12-11/CHECK_T311.md`): PASS.** Every IC in this section and in `score_report.json` uses the W2 scoring convention since `T-281`: per month-end, model and naive are scored on the same rows, i.e. rows with a target AND a naive value (`score_predictions`). Scoring all rows with a target instead gives 2021-23 mean IC 0.308 (chosen) vs 0.301 (baseline); the eligibility and the choice are the same under both definitions.

Code: `reality_engine/research/forecaster_stability.py` (rank-stability measures, refit-noise and feature-swap churn decomposition, grid evaluation and the selection rule below) and opt-in stabilisers in `reality_engine/research/growth_forecaster.py`; tests `reality_engine/tests/test_forecaster_stability.py`. The default path of `growth_forecaster.py` (no stabiliser arguments) is unchanged; the stabilisers are keyword arguments plus CLI flags (`--n-seeds`, `--refit-avg`, `--score-smooth`, `--monotone`, `--min-history`, `--core-only`).

### Stabiliser definitions (fixed before the grid)

- `n_seeds` (bagging): average `n_seeds` ensemble fits per (fit-date, target); fit `s` uses `random_state = 42 + s`, an 80% row subsample without replacement seeded deterministically from (fit-date, target, `s`), for both the tree and Ridge legs. `n_seeds=1` is the original single fit.
- `refit_avg` (`m`): at month `t`, average the scores of the fits made at `t, t-1, ..., t-m+1` (each fit still uses only rows with `known_date <=` its own fit date and `< 2026-01-01`; for 2026 months the last `m` pre-2026 fits are averaged). The prediction column uses the current fit's median/IQR mapping of the averaged score.
- `score_smooth` (`m`): `score_*` at `t` is the mean of the model's own scores for that entity at `t, t-1, ..., t-m+1` (past scores only, NaN-aware; a NaN current score stays NaN). `pred_*` is unchanged.
- `monotone`: HistGradientBoosting `monotonic_cst` only for these features, signs stated here in advance and never chosen from results: `+1` for trailing growth and surprise (`ttm_rev_yoy`, `ttm_pat_yoy_rec`, `q_rev_yoy`, `q_pat_yoy_rec`, `q2_rev_yoy`, `q2_pat_yoy_rec`, `rev_accel`, `pat_accel`, `q_rev_surprise_yoy`, `q_pat_surprise_yoy`, `pead_car_5d`) and for momentum (`mom_12_1`, `mom_6_1`, `mom_3_1`); `-1` for `vol_12m`. All other features (including `sector_code`/`size_code`) are unconstrained (`0`). Rationale stated in advance: higher trailing growth/surprise/momentum should not lower the forecast growth rank, and higher 12-month volatility should not raise it.
- `min_history`: NaN `score_*` and `pred_*` for an entity at `t` with fewer than 4 distinct filed quarters (`period_end` values at or before `t`) or fewer than 12 months of panel presence with a finite price feature (`mom_12_1`/`vol_12m` where present, else panel rows) at or before `t`. A criterion whose source column is absent from the panel is skipped and documented in the run output.
- `core_only`: exclude every source group except `results_history_surprises` and `price_momentum` (`sector_code`/`size_code` kept).

### Selection rule (fixed here, before the grid; returns and backtests are never used)

Choose on **2021-2023 only**, using forecast skill (Rank IC against the growth targets) and rank stability only. No return, backtest or ledger number is opened or computed for selection.

1. Eligibility: mean Rank IC over the 6 targets on 2021-2023 is at least baseline minus 0.005, **and** the `rev_4q` IC drop versus baseline is at most 0.01, **and** the `pat_4q` IC drop versus baseline is at most 0.01.
2. Among eligible configs, pick the highest mean consecutive top-50 overlap of `score_rev_4q` and `score_pat_4q` on 2021-2023 (mean of the two scores' mean overlaps).
3. Ties (stability equal to 1e-12) go to the simpler config: lower `complexity` first, then earlier config id. `complexity = (number of stabilisers switched on) + (n_seeds-1) + (refit_avg-1) + (score_smooth-1)`, with `core_only`/`monotone`/`min_history` counting 1 each when on.

Predeclared grid (at most 12 configs; fit-level runs use `--workers 4` on the 12-11 panel; `score_smooth`/`min_history` variants are post-processings of the same fits and are computed by the same helpers the CLI calls, so they are not refitted):

| config | settings | complexity |
|---|---|---:|
| `baseline` | defaults | 0 |
| `bag3` | `n_seeds=3` | 3 |
| `refit3` | `refit_avg=3` | 3 |
| `smooth3` | `score_smooth=3` on baseline | 3 |
| `smooth6` | `score_smooth=6` on baseline | 6 |
| `core` | `core_only=True` | 1 |
| `core_smooth3` | `core_only=True`, `score_smooth=3` | 4 |
| `monotone` | `monotone=True` | 1 |
| `refit3_smooth3` | `refit_avg=3`, `score_smooth=3` | 5 |
| `bag3_refit3` | `n_seeds=3`, `refit_avg=3` | 5 |
| `min_history` | `min_history=True` on baseline | 1 |

### Results (filled after the grid, using the rule above)

Grid on the 12-11 panel (`D:/RealityEngine/forecaster/stable_2026-12-11/grid.csv`, full IC/stability per config and period); fit-level configs at `--workers 4`, `score_smooth`/`min_history` variants derived by the same post-processing helpers the CLI calls. Eligible = the pre-written IC gates; chosen = highest 2021-2023 mean top-50 overlap among eligible.

| config | complexity | mean IC 2021-23 | `rev_4q` IC | `pat_4q` IC | mean top-50 2021-23 | eligible |
|---|---:|---:|---:|---:|---:|---|
| `baseline` | 0 | 0.319 | 0.270 | 0.333 | 0.527 | yes |
| `bag3` | 3 | 0.322 | 0.273 | 0.339 | 0.535 | yes |
| `refit3` | 3 | 0.310 | 0.254 | 0.323 | 0.569 | no (mean IC) |
| `smooth3` | 3 | 0.304 | 0.246 | 0.320 | 0.705 | no (mean IC) |
| `smooth6` | 6 | 0.270 | 0.205 | 0.291 | 0.771 | no (mean IC) |
| `core` | 1 | 0.318 | 0.275 | 0.342 | 0.542 | yes |
| `core_smooth3` | 4 | 0.302 | 0.252 | 0.325 | 0.703 | no (mean IC) |
| **`monotone` (chosen)** | 1 | **0.330** | **0.288** | **0.348** | **0.547** | **yes** |
| `refit3_smooth3` | 5 | 0.292 | 0.225 | 0.307 | 0.712 | no (mean IC) |
| `bag3_refit3` | 5 | 0.313 | 0.254 | 0.328 | 0.573 | no (mean IC) |
| `min_history` | 1 | 0.311 | 0.268 | 0.319 | 0.560 | no (mean IC) |

**Chosen config: `monotone`** (predeclared signs only; complexity 1). It is eligible and has the highest eligible stability (0.547 vs baseline 0.527, `bag3` 0.535, `core` 0.542), and its 2021-2023 mean IC is higher than baseline (0.330 vs 0.319). Smoothing buys far more stability (top-50 0.70-0.77) but fails the pre-written IC gate (mean IC drop 0.015-0.049), so it is not chosen — the rule, not the stability number alone, decides. Confirmation after the choice (never used for selection): mean IC baseline vs chosen is 0.412 vs 0.413 on 2024-2025 and 0.447 vs 0.441 on 2026. Per-target 2021-2023 IC, baseline → chosen: `rev_2q` 0.530 → 0.534, `rev_4q` 0.270 → 0.288, `rev_8q` 0.077 → 0.092, `pat_2q` 0.536 → 0.539, `pat_4q` 0.333 → 0.348, `pat_8q` 0.167 → 0.176.

**Stability, baseline → chosen** (consecutive-month mean rho / top-50 / bottom-50; full pairs in `stability_report.json`):

| score | period | baseline | chosen (`monotone`) |
|---|---|---|---|
| `score_rev_4q` | 2021-2023 | 0.812 / 0.531 / 0.591 | 0.818 / 0.546 / 0.614 |
| `score_rev_4q` | 2024-2025 | 0.865 / 0.654 / 0.620 | 0.866 / 0.663 / 0.630 |
| `score_rev_4q` | 2026 | 0.875 / 0.718 / 0.636 | 0.875 / 0.695 / 0.673 |
| `score_pat_4q` | 2021-2023 | 0.809 / 0.522 / 0.591 | 0.822 / 0.547 / 0.610 |
| `score_pat_4q` | 2024-2025 | 0.846 / 0.618 / 0.629 | 0.846 / 0.645 / 0.633 |
| `score_pat_4q` | 2026 | 0.860 / 0.656 / 0.622 | 0.862 / 0.662 / 0.622 |

**Why the scores churn.** (1) *Refit noise is about half the churn.* Predicting month `t` with the `t` fit vs the `t-1` fit (same `t` data) keeps only 0.771 of the top-50 (`rev_4q`, 2021-2023) while the observed consecutive overlap is 0.531: refit-noise share `mean(1-model)/mean(1-consecutive)` = **0.49** for `rev_4q` and **0.48** for `pat_4q` on 2021-2023 (0.38 / 0.34 on 2024-2025). The rest is new data arriving. (2) *The learner alone moves the top-50.* Orchestrator evidence (verified here from `D:/RealityEngine/colab_outputs/forecaster_gpu_truth_2026-12-10/stage_a_forecaster/predictions.parquet`): the XGBoost-CUDA run on identical 12-10 data agrees with the HGB run at same date at rho 0.936 / top-50 0.699 (`rev_4q` 2021-2023) and 0.950 / 0.771 (`pat_4q`) — i.e. ~23-30% of the top-50 is learner noise with no data change. Extra non-selected line: averaging the HGB and GPU scores gives a top-50 that overlaps each learner at 0.836-0.886 (2021-2023; 0.92-0.94 on 2024-2025), versus 0.699-0.771 between the learners themselves — averaging removes learner-specific churn, which is exactly what `bag3`/`refit_avg` attempt inside one learner (they were eligible/stable but did not beat `monotone` under the rule). (3) *12-08 vs 12-10 panel swaps restore little.* Cross-run top-50 is 0.633 (`rev_4q` 2021-2023), 0.739 (2024-2025); swapping one source group's 12-08 values into the 12-10 fit (2023-12-29 and 2025-06-30 fits) restores on average `price_momentum` +0.025, `results_history_surprises` +0.015, `w4_nsdl_fpi_sector` +0.010, everything else within ±0.005, and refitting on 12-08 targets restores 0.000. So no single loud group explains the rebuild disagreement; it is joint small changes plus model refit noise. Largest single-fith-date effect: at 2025-06-30, `price_momentum` restores +0.06 (`rev_4q`) / +0.04 (`pat_4q`).

Largest top-50 rank movers between the 12-08 and 12-10 runs at 2025-06-30 (`score_rev_4q`; full 20+20 for both example dates with all moved features in `stability_report.json` → `feature_swap.top_movers_rev_4q`): INE839M (old rank 37 → new 159; sector, cc_* guidance features, …), INE271C (11 → 128; sector, `vol_12m`, policy sector features, …), INE671H (46 → 139), INE276G (129 → 41), INE0BWX (39 → 123), INE056I (99 → 22), INE348L (87 → 35), INE262H (34 → 85), INE320B (85 → 37; `vol_12m`, `tech_dist_sma200`), INE397D (22 → 69), INE011E (26 → 71), INE069I (51 → 7), INE118H (50 → 93), INE040H (43 → 81), INE510W (25 → 63), INE922K (61 → 25), INE940H (54 → 20), INE027H (66 → 33), INE0ALR (36 → 64), INE864I (1 → 29). Common moved-feature themes: `guidance_calls` cc_* flips (NaN↔value), sector relabels, and `vol_12m`/`mom` rebuild changes — consistent with the orchestrator feature-diff table in the T-311 brief.

**Revisions (addition A).** `predictions.parquet` gains `rev1m_<col>` / `rev3m_<col>` for `pred_rev_2q`, `pred_rev_4q`, `pred_pat_2q`, `pred_pat_4q`, `score_rev_2q`, `score_rev_4q`, `score_pat_2q`, `score_pat_4q`: value at `t` minus the same entity's value 1 (resp. 3) calendar months earlier, NaN on a month gap. Past rows only, so known at `t`. Non-null share 2021-2025: `rev1m_*` 94.9%, `rev3m_*` 86.4%.

**Realised vs forecast surprise (addition B).** Verified: `pred_*` are growth levels in the same units as `target_*` (2021-2025 medians `pred_rev_4q` 0.125 vs `target_rev_4q` 0.119), while targets carry extreme outliers (max `target_rev_4q` 1,315x, `target_pat_4q` 79,585x). `realised_vs_forecast.parquet` (232,568 rows: rev_2q 64,869, rev_4q 52,097, pat_2q 64,283, pat_4q 51,319) has one row per realised (entity, origin, horizon, metric) with `realised`, `predicted`, `score`, `naive`, `surprise = realised − predicted`, `surprise_rank` (within-known-month — pit session month per metric/horizon — average-rank percentile `(rank−0.5)/n`, robust to outliers) and `surprise_winsorized` (surprise clipped to that known month's [1%, 99%]). `surprise_panel.parquet` joins PIT at each month-end: the latest event with `pit_known_date <= m` (`pit_sessions` 15:30 IST rule re-applied to the stored known date, which `forecaster_targets` already stamps as the first usable session) gives `fc_surprise_<metric>_<h>` (winsorized), `fc_surprise_rank_<metric>_<h>` and `fc_surprise_age_days_<metric>_<h>`, plus `fc_surprise_age_days` for the most recent of the four. Non-null share 2021-2025: 2q columns 76.8-77.0%, 4q columns 62.7-63.4%. The stripped W3 file carries `score_*`, `pred_*`, all `rev1m_/`rev3m_` columns and all `fc_surprise_*` columns, and no `target_*` (realised values appear only via `fc_surprise_*` at/after known date).

**Outputs** (`D:/RealityEngine/forecaster/stable_2026-12-11/`): `predictions.parquet` (85,636 rows, chosen `monotone` config, plus revision columns), `fit_log.parquet` (426 rows, 0 rows with `max_known_date >= 2026-01-01`), `score_report.json`, `stability_report.json` (baseline vs chosen all periods, refit-noise decomposition, feature-swap decomposition with top movers, cross-run 12-08 vs 12-10, GPU averaging extra line, revision/surprise coverage), `grid.csv` (11 configs), `realised_vs_forecast.parquet`, `surprise_panel.parquet`; stripped W3 copy `D:/RealityEngine/w3/features/forecaster_scores_stable_truth_2026-12-11.parquet` (85,636 rows, 43 columns, 0 `target_*`). Code: `reality_engine/research/forecaster_stability.py` (`rank_stability`, `cross_run_stability`, `refit_noise_decomposition`, `feature_swap_decomposition`, `top_rank_movers`, `add_revisions`, `build_realised_vs_forecast`, `build_surprise_panel`, `gpu_averaging_comparison`, `evaluate_predictions`, `choose_config`, grid driver CLI) and opt-in stabilisers in `reality_engine/research/growth_forecaster.py`; tests `reality_engine/tests/test_forecaster_stability.py`. Run defects found and fixed: bagging subsamples could leave a sparse column single-valued and crash HGB binning — columns are now refiltered per seed (regression test `test_bagging_sparse_column_does_not_crash`). Default-path proof: predictions hash on a small real panel (rows before 2022) is identical old-vs-new code, `d84c7bf8f40d3a28794e4db5e5ccb994f9e133daa84cb2f7ad3bf93ed0123060`.

### Extra 3-month smoothed scores (`score_*_smooth3`, T-311 follow-up)

The six `score_<t>_smooth3` columns (`rev`/`pat` × `2q`/`4q`/`8q`) are now appended to both output files above (`predictions.parquet` 85,636 × 51; stripped W3 file 85,636 × 49, still 0 `target_*`), computed by `add_smooth3_scores` / `add_smooth3_to_outputs` in `reality_engine/research/forecaster_stability.py` via `--add-smooth3` (reads the existing files, no refit, tmp + `os.replace`). They are an **extra input for W3, not the selected score**: `score_*` stays the chosen `monotone` score, and `pred_*`, revisions and surprise columns are untouched (verified value-identical per pre-existing column).

Definition (`SMOOTH3_DEFINITION`): at month `t`, the mean of the entity's own finite `score_<t>` at calendar month-ends `t`, `t-1`, `t-2` present in the panel — a missing calendar month contributes nothing and is never filled from a later row or from a row older than `t-2`. NaN when the current score is non-finite or fewer than 2 of the 3 months are finite; with exactly 2 finite months, the mean of those 2. Past rows only. This is a separate helper because `growth_forecaster.smooth_scores` (unchanged, so the grid above stands) takes the last `m` *rows* per entity and allows a 1-row mean; the calendar rule differs on gaps.

Measured on the chosen (`monotone`) run itself — unsmoothed → `smooth3` (mean rank IC by the W2 convention, consecutive-month top-50 overlap / Spearman; full values in `stability_report.json` → `smooth3_extra`):

| score | period | mean rank IC | top-50 overlap | rho |
|---|---|---|---|---|
| `rev_4q` | 2021-2023 | 0.288 → 0.272 | 0.546 → 0.714 | 0.818 → 0.944 |
| `rev_4q` | 2024-2025 | 0.438 → 0.421 | 0.663 → 0.768 | 0.866 → 0.954 |
| `rev_4q` | 2026 | 0.379 → 0.367 | 0.695 → 0.809 | 0.875 → 0.958 |
| `pat_4q` | 2021-2023 | 0.348 → 0.344 | 0.547 → 0.715 | 0.822 → 0.946 |
| `pat_4q` | 2024-2025 | 0.373 → 0.356 | 0.645 → 0.727 | 0.846 → 0.944 |
| `pat_4q` | 2026 | 0.341 → 0.335 | 0.662 → 0.755 | 0.862 → 0.951 |

Smoothing the chosen scores buys top-50 overlap 0.55 → 0.71 on 2021-2023 at a small IC cost (`rev_4q` −0.016, `pat_4q` −0.004) — the same trade the grid measured on baseline. The 2026 IC rests on 1 scored month (targets realised so far); its overlap/rho use 11 month pairs. Tests: `test_smooth3_calendar_gap_and_min_months`, `test_smooth3_never_uses_future_rows`, `test_smooth3_existing_columns_unchanged_all_targets`, `test_smooth3_cli_roundtrip_preserves_columns` in `reality_engine/tests/test_forecaster_stability.py`.

## Annual variant (T-314)

Code map: `reality_engine/research/annual_forecaster.py` (panel builder + CLI), tests `reality_engine/tests/test_annual_forecaster.py`. Outputs: `D:/RealityEngine/forecaster/annual_2026-12-11/` (`panel_features.parquet` 419,747 rows, `predictions.parquet` 416,683 rows from 2016-01, `fit_log.parquet` 480 rows, `score_report.json`, `coverage_by_year.csv`, `fy_conflicts.csv` 145 rows).

**Why:** the quarterly panel starts 2019-01 because `truth_2026-12-11` holds no quarterly results known before 2019-01-11. The annual variant rebuilds the same expanding rank forecaster on fiscal-year lines so 2016-2020 regimes (2018-19 small-cap fall) can be scored. It reuses `growth_forecaster.fit_predict_expanding`/`score_predictions` unchanged (`FIT_CUTOFF` 2026-01-01; the 10 Dec run is non-monotone -- the predeclared T-311 `MONOTONE_SIGNS` apply to the reused column names if `--monotone` is set).

**Inputs.** Universe grid: month-end sessions 2015-12..2025-12, every entity with >=100 trading days in `px_daily` (snapshot, read-only) over the prior 12 months -- 5,738 entities, 812 delisted before 2026 (`is_delisted`, a reporting flag only, never a feature). FY lines (44,059 kept): (a) 4-quarter sums from snapshot `results_key` via `forecaster_targets._load_filings`/`_quarantine` (bitemporal as-of emission: an FY is emitted at the first session its 4 quarters are all public, later restatements never rewrite it; PAT is recurring PAT) and from W4 `quarterly_results` (`results_2010_2020.db`, values in crore -> INR, earliest published version per quarter); (b) T-313 AR lines via `--ar-store` (adapter reads `extracted_rows`, measures `revenue_from_operations`/`profit_after_tax`, unit-scaled to INR, only `status` in {accepted, verified}; the loader writes `unverified`, so the adapter returns nothing until rows are independently promoted; absent store -> no AR lines).

**PIT rules.** `known_at` of an FY line = the session the 4th quarter became public (`factor_weights.pit_sessions`, 15:30 IST rule; naive W4 stamps read as IST). Per (entity, basis, FY, metric) the earliest public value wins; a later source differing by >2% is kept out and written to `fy_conflicts.csv` (145 rows today, mostly PAT snapshot-vs-W4). Basis is causal exactly as `forecaster_targets`: Consolidated iff >=4 Consolidated quarters are public by the month-end, else Standalone; growth/targets never mix bases and need consecutive fiscal years (keyed by actual `fy_end` date, so March/December year-ends do not collide). Features at month-end `t` see only lines with `known_at <= t` (stale if known >450 days ago). Targets: `target_*_4q` = next FY over last known FY, `*_8q` = FY+2 (PAT scaled by `max(|pat0|, 2% rev0)`); `known_date_4q/8q` = when the realising FY became public (max over metrics present, conservative); targets blank unless `known_date > t` (0 leak rows in the built panel; `fit_log` max known 2025-11-19, 0 rows >= 2026-01-01). Naive = last FY growth carried forward (8Q naive as in `forecaster_targets`). Feature columns reuse quarterly names so the quarterly feature matrix consumes them: `ttm_rev_yoy`/`ttm_pat_yoy_rec` = last FY growth, `rev_accel`/`pat_accel` = growth change (second leg also stored as `fy_rev_g2`/`fy_pat_g2`), `pat_margin_rec`/`pat_margin_chg`, `log_ttm_rev`, `mom_12_1`/`mom_6_1` (NSE adj_close, `_px_features` definitions), `size` = log mcap (`share_counts_clean` as-of period-end +60d), `ps_ratio`/`pe_ratio`/`earnings_yield_recurring` on annual sales/PAT, insider buying (`forecaster_sources` NSE helpers + price validation; NSE feed from 2015-11), `promoter_pct`/`promoter_chg_1q`/`_4q` from W4 `shp_history`, `mkt_fii_net_3m`/`mkt_dii_net_3m` trailing 91d.

**Survivorship (plain statement).** The grid keeps delisted names (812 entities; 2016 grid rows: 6,893 delisted of 35,834). But today's inputs cannot fill them: pre-2021 FY lines come from W4 quarterly results (355 survivor-mapped entities, 0 delisted before 2026) plus snapshot XBRL (known from 2019-01-11, and Jun/Sep-2018 quarters are sparse, so FY2018/FY2019 lines are thin). Of 1,152 entities with a known FY revenue line by end-2020, 73 are delisted and 1,079 survive; `target_rev_4q` coverage for delisted rows is 0.000 in 2016-2019 and 0.101 in 2020 (vs 0.052-0.199 surviving). **Today's 2016-2020 run is survivor-only wherever it relies on W4 quarterly data** and must not be used as a strategy holdout until the T-313 AR store lands. Two further holes: `size` and the insider-mcap ratios need shares, and `share_counts_clean` only reaches back to late 2018 for most entities, so `cov_size` is 0.000 in 2016-2017 and 0.9% in 2018 (43.9% in 2019).

**Validation first (2021-2025, annual variant vs naive; `score_predictions` rows).** Model beats naive on IC in 8/8 cells:

| Period | Target | Months | Model IC | Naive IC | Model Q5 | Naive Q5 | Model Q1 | Naive Q1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 2021-2023 | rev_4q | 36 | 0.236 | 0.013 | 66.1% | 50.9% | 63.2% | 49.9% |
| 2021-2023 | rev_8q | 36 | 0.202 | -0.044 | 61.6% | 45.0% | 61.5% | 48.2% |
| 2021-2023 | pat_4q | 36 | 0.384 | -0.142 | 73.9% | 40.4% | 75.7% | 35.7% |
| 2021-2023 | pat_8q | 36 | 0.284 | -0.181 | 67.2% | 41.8% | 72.8% | 35.3% |
| 2024-2025 | rev_4q | 24 | 0.372 | 0.187 | 73.0% | 59.7% | 73.5% | 57.8% |
| 2024-2025 | rev_8q | 18 | 0.382 | 0.161 | 73.6% | 57.0% | 73.2% | 58.5% |
| 2024-2025 | pat_4q | 24 | 0.395 | -0.054 | 73.2% | 47.7% | 77.9% | 41.8% |
| 2024-2025 | pat_8q | 19 | 0.369 | -0.145 | 67.6% | 41.4% | 79.1% | 38.6% |

Same-rows comparison vs the quarterly stable model (`stable_2026-12-11/predictions.parquet`, intersection rows with both targets+scores finite; each score also read against the annual FY target so the target is identical):

| Period | Target | Rows | Annual score IC (vs annual target) | Quarterly score IC (vs annual target) | Quarterly score IC (vs own target) | Annual naive IC |
|---|---|---:|---:|---:|---:|---:|
| 2021-2023 | rev_4q | 21,653 | 0.306 | 0.410 | 0.286 | 0.038 |
| 2021-2023 | pat_4q | 21,170 | 0.444 | 0.322 | 0.340 | -0.095 |
| 2024-2025 | rev_4q | 25,001 | 0.381 | 0.568 | 0.429 | 0.244 |
| 2024-2025 | pat_4q | 24,494 | 0.418 | 0.375 | 0.366 | -0.006 |

Read: on revenue the annual-only inputs lose IC vs the quarterly score scored on the same annual target (-0.104 in 2021-23, -0.187 in 2024-25) -- that gap is the IC cost of annual-only inputs for revenue. On PAT the annual model beats the quarterly score against the annual target (+0.122, +0.043), because it is trained on the FY-PAT target definition itself; do not read that as annual inputs beating quarterly inputs for PAT. (Intersection subsets are the quarterly panel's larger, better-covered names; all-rows annual ICs above are lower for rev_4q.)

**Coverage 2016-2020 and IC by year** (from `coverage_by_year.csv` / `score_report.json`; IC = mean monthly Spearman IC, model/naive, months with >=20 target rows):

| Year | Grid rows | Delisted rows | cov rev growth | cov PAT growth | cov PAT margin | cov mom_12_1 | cov size | cov promoter% | cov target rev_4q (surv/delist) | cov target pat_4q | rev_4q IC | pat_4q IC | rev_8q IC | pat_8q IC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2016 | 35,834 | 6,893 | 6.8% | 6.8% | 7.6% | 49.7% | 0.0% | 43.3% | 9.0% / 0.0% | 7.3% | 0.058 / 0.107 | 0.315 / 0.027 | -0.125 / -0.059 | 0.312 / -0.070 |
| 2017 | 36,578 | 6,100 | 7.0% | 7.1% | 7.8% | 50.5% | 0.0% | 46.3% | 7.8% / 0.0% | 6.5% | 0.104 / 0.049 | 0.356 / -0.049 | 0.043 / -0.064 | 0.255 / -0.187 |
| 2018 | 36,508 | 4,850 | 7.0% | 7.0% | 7.5% | 52.2% | 0.9% | 48.4% | 5.5% / 0.0% | 4.8% | 0.220 / 0.286 | 0.382 / -0.056 | 0.178 / 0.082 | 0.364 / -0.182 |
| 2019 | 35,526 | 4,103 | 5.5% | 5.5% | 6.7% | 56.2% | 43.9% | 50.9% | 5.2% / 0.0% | 4.6% | 0.223 / 0.226 | 0.326 / -0.010 | 0.239 / -0.038 | 0.233 / -0.161 |
| 2020 | 35,100 | 3,167 | 2.9% | 2.9% | 20.7% | 57.6% | 54.9% | 51.5% | 19.9% / 10.1% | 18.0% | 0.158 / -0.065 | 0.308 / -0.126 | 0.189 / -0.160 | 0.228 / -0.166 |

Early-year ICs rest on the survivor subset above (target coverage 5-9% of grid rows) and on fits trained from a few hundred rows; PAT ICs are positive every year, revenue ICs are not reliable before 2020 (rev_4q loses to naive in 2016 and 2018).

**Re-run with the T-313 AR store** (unchanged code; needs no panel rebuild flag -- a full rebuild is the point once AR lines exist):

    python -m reality_engine.research.annual_forecaster --ar-store D:/RealityEngine/w4_sources/ar_extract_vllm_2010_2020_<day>.db --out-dir D:/RealityEngine/forecaster/annual_2026-12-11 --workers 4

`--panel-features <parquet>` reuses a built panel for the fit/scoring stage only. Verification: `REALITY_DATA_ROOT='' python -m pytest -q reality_engine/tests/test_annual_forecaster.py reality_engine/tests/test_growth_forecaster.py` (11 new tests: FY invisible before `known_at`, target blank unless `known_date > t`, delisted row kept with NaN features, causal basis switch, AR adapter absent/status/scale, >2% conflict keeps earlier, Dec year-end `fy_end`); `ssd_write_lint` 0 findings; `fit_log` 0 rows with `max_known_date >= 2026-01-01`.

