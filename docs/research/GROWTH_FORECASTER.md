# W2 Growth Forecaster (`GROWTH_FORECASTER.md`)

**Status:** Stage 1 complete (`T-279` `forecaster_targets.py` and `T-280` `forecaster_sources.py` merged; `T-281` model and `T-282` attribution next).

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

*(Target builder `T-279`, 2Q/4Q/8Q model scores vs naive baseline `T-281`, LOO attribution & sector × size weights `T-282` will be appended upon merge.)*
