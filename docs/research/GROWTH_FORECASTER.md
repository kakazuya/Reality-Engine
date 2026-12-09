# W2 Growth Forecaster (`GROWTH_FORECASTER.md`)

**Status:** Stage 2 (`T-281` `growth_forecaster.py` merged, scored table written to `D:/RealityEngine/forecaster/predictions.parquet`; `T-282` attribution & sector × size weights next).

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

## Verification (`T-280`, `truth_2026-12-08.duckdb` + `D:/RealityEngine/t260_v5/forward_panel.parquet`)
- `python -m pytest -q reality_engine/tests/test_forecaster_sources.py` (`REALITY_DATA_ROOT=""`): 17 passed.
- `python -m reality_engine.scripts.ssd_write_lint reality_engine/research/forecaster_sources.py`: 0 findings.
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

*(LOO attribution & sector × size weights `T-282` will be appended upon merge; scores must be re-run on the rebuilt W1 snapshot before final acceptance.)*
