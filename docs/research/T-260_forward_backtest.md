# T-260: Two-Stage Forward Fundamentals, Classic Technicals & FRAMEWORK Book Backtest

**Code & Tests:** `reality_engine/research/forward_backtest.py`, `reality_engine/tests/test_forward_backtest.py`  
**Snapshot:** `truth_2026-12-05.duckdb` (read-only)  
**Panel:** `D:/RealityEngine/t260/forward_panel.parquet` (99,284 rows, `leak_rows=0`)  
**Outputs:** `D:/RealityEngine/t260/backtest/` (`technicals_standalone_ic.csv`, `stage1_ic.csv`, `stage1_accuracy.csv`, `stage2_ic.csv`, `stage2_ic_nosplitgap.csv`, `stage3_books.csv`, `stage3_books_nosplitgap.csv`, `summary.json`)

---

## 1. Standalone Classic Technicals (`truth_2026-12-05.duckdb`)

Computed strictly up to each month-end session (`100,745` rows across `2019-01-01..2026-12-04`; `med_value_60 >= Rs 1 cr`, `n_hist_250 >= 250`, zero look-ahead) and evaluated on `6m` (`excess_126`, NW lags `5`) and `12m` (`excess_252`, NW lags `11`) total-return excess over `NIFTY 500` TRI with BH `q=0.10` and 20-draw same-date cross-sectional placebos.

Notes: `tech_vol_ratio_20_200` uses `adj_volume` (split/bonus invariant) with per-row fallback to `volume`; `tech_atr_pct_14` uses `adj_high`/`adj_low`/`adj_close` Wilder 14-session ATR; `tech_breakout_20d` compares `adj_close[t]` against `max(adj_close[t-20..t-1])` strictly excluding `t`. Per `FRAMEWORK.md §5`, `overall` covers `2021-2026` (excluding `2019-2020` warm-up).

### Overall (`2021–2026`, `n_months = 64` for 6m, `57` for 12m; Prove `2021–2025` shown alongside)

| Horizon | Indicator | Prove IC | Prove NW t | Overall IC | Overall NW t | BH q (Overall) | BH | Placebo p | Q5–Q1 |
|---|---|---:|---:|---:|---:|---:|:--:|---:|---:|
| `6m` | `tech_52w_high_prox` | +0.1143 | +8.83 | +0.1103 | +8.88 | 1.77e-11 | yes | 0.048 | +7.70% |
| `6m` | `tech_dist_sma200` | +0.0813 | +4.72 | +0.0795 | +4.93 | 2.14e-05 | yes | 0.048 | +9.63% |
| `6m` | `tech_breakout_20d` | +0.0548 | +4.63 | +0.0514 | +4.43 | 1.07e-04 | yes | 0.048 | +2.56% |
| `6m` | `tech_dist_sma50` | +0.0414 | +3.53 | +0.0398 | +3.61 | 1.36e-03 | yes | 0.048 | +4.50% |
| `6m` | `tech_rsi_14` | +0.0368 | +3.58 | +0.0366 | +3.79 | 8.29e-04 | yes | 0.048 | +4.03% |
| `6m` | `tech_vol_ratio_20_200` | -0.0271 | -2.39 | -0.0265 | -2.49 | 2.21e-02 | yes | 0.095 | -2.25% |
| `6m` | `tech_atr_pct_14` | -0.0539 | -1.55 | -0.0451 | -1.34 | 2.34e-01 | no | 0.381 | +2.49% |
| `12m` | `tech_52w_high_prox` | +0.1264 | +10.90 | +0.1264 | +10.90 | 6.16e-14 | yes | 0.048 | +12.34% |
| `12m` | `tech_dist_sma200` | +0.0909 | +3.57 | +0.0909 | +3.57 | 1.57e-03 | yes | 0.048 | +18.11% |
| `12m` | `tech_breakout_20d` | +0.0756 | +5.52 | +0.0756 | +5.52 | 4.13e-06 | yes | 0.048 | +5.58% |
| `12m` | `tech_dist_sma50` | +0.0719 | +6.74 | +0.0719 | +6.74 | 6.31e-08 | yes | 0.048 | +11.96% |
| `12m` | `tech_rsi_14` | +0.0639 | +6.52 | +0.0639 | +6.52 | 1.23e-07 | yes | 0.048 | +9.48% |
| `12m` | `tech_atr_pct_14` | -0.0626 | -1.41 | -0.0626 | -1.41 | 2.16e-01 | no | 0.381 | +5.87% |
| `12m` | `tech_vol_ratio_20_200` | -0.0092 | -0.65 | -0.0092 | -0.65 | 5.85e-01 | no | 0.714 | +0.31% |

Note: Standalone `technicals_standalone_ic.csv` across `2019-2026` (`88` / `81` months including warm-up) matches closely (`tech_52w_high_prox` `6m` IC `+0.1132`, `12m` IC `+0.1070`). In `2026 Live` (`4` months with realised `6m` returns), `tech_dist_sma200` (`+0.0519, NW t +2.81`) and `tech_52w_high_prox` (`+0.0512, NW t +1.68`) remained positive.

---

## 2. Stage 1 — Fundamental Forecasting Backtest (`2021–2025` Prove vs `2026` Live)

### 2.1 Forecast Error (`MdAPE`), Direction Hit Rate & Paired Improvement vs Naive TTM / Trend

| Phase | Metric | Baseline | n | Model IC | Base IC | Model MdAPE | Base MdAPE | ΔMdAPE (Base−Model) | Paired Win % | Paired NW t | Model Hit % | Base Hit % | ΔHit |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `prove` | `rev` | `naive_ttm` | 55,681 | 0.980 | 0.981 | 14.01% | 13.11% | -0.91 pp | 47.7% | -1.07 | 63.4% | 23.2% | +40.2 pp |
| `live` | `rev` | `naive_ttm` | 832 | 0.979 | 0.978 | **9.64%** | 14.89% | **+5.25 pp** | **74.8%** | **+12.75** | **81.5%** | 16.8% | +64.7 pp |
| `prove` | `pat` | `naive_ttm` | 54,382 | 0.822 | 0.847 | 41.29% | 30.30% | -10.99 pp | 41.5% | -3.22 | **58.7%** | 36.7% | +22.0 pp |
| `prove` | `pat` | `trend` | 46,001 | 0.825 | 0.756 | **41.43%** | 41.62% | **+0.19 pp** | **51.7%** | +0.86 | **58.9%** | 52.4% | +6.5 pp |
| `live` | `pat` | `naive_ttm` | 819 | 0.837 | 0.789 | 32.10% | 27.92% | -4.18 pp | 46.2% | -1.05 | **61.9%** | 31.1% | +30.8 pp |
| `live` | `pat` | `trend` | 746 | 0.823 | 0.609 | **30.92%** | 33.63% | **+2.71 pp** | **55.8%** | **+2.87** | **62.5%** | 51.6% | +10.9 pp |
| `prove` | `ocf` | `naive_ttm` | 45,150 | 0.607 | 0.654 | 59.22% | 51.19% | -8.03 pp | 45.0% | -3.26 | **59.6%** | 45.1% | +14.5 pp |
| `live` | `ocf` | `naive_ttm` | 4,276 | 0.706 | 0.658 | 51.03% | 49.48% | -1.55 pp | 49.0% | -2.74 | **60.4%** | 43.9% | +16.5 pp |

**Size & Sector findings (`stage1_accuracy.csv`):**
- `est_rev_1y` beats `naive_ttm` on **both** MdAPE (`11.66%` vs `12.42%`) and direction hit (`69.3%` vs `16.6%`) in **large caps**, and beats `naive_ttm` strongly in **2026 Live** (`9.64%` vs `14.89%`, `74.8%` win rate).
- `est_pat_1y` outperforms `est_pat_trend` across small (`ΔMdAPE +4.11 pp`, hit `55.1%` vs `50.3%`) and mid caps (`+0.51 pp`, `58.1%` vs `51.2%`), and improves PAT direction hit over `naive_ttm` in 21 of 22 sectors (led by Diversified `+42.1 pp`, Financial Services `+37.4 pp`, Auto `+33.5 pp`).
- `naive_ttm` keeps lower median level APE in Prove for cyclical PAT/OCF because zero-growth avoids forecast overshoot on volatile small-cap earnings.

### 2.2 Stage 1 Rank IC vs Realised `t+1y` Fundamental Targets (`overall 2021–2026`)

Top BH-surviving PIT predictors (`placebo_p = 0.048` unless noted):
- **`realised_rev_growth_1y`:** `tech_dist_sma200` (`+0.234`, `t=+17.12`), `tech_52w_high_prox` (`+0.227`, `t=+13.20`), `tech_dist_sma50` (`+0.154`, `t=+11.13`), `tech_rsi_14` (`+0.142`, `t=+11.53`), `op_margin_pctile` (`+0.064`, `t=+6.56`).
- **`realised_pat_growth_1y`:** `tech_dist_sma200` (`+0.217`, `t=+15.01`), `tech_52w_high_prox` (`+0.195`, `t=+10.21`), `tech_dist_sma50` (`+0.151`, `t=+11.35`), `tech_rsi_14` (`+0.137`, `t=+11.91`); `roe` (`-0.192`) and `fwd_ey_1y` (`-0.162`) mean-revert.
- **`realised_ocf_growth_1y`:** `tech_52w_high_prox` (`+0.033`, `t=+4.14`), `tech_rsi_14` (`+0.023`, `t=+4.22`); `ocf_yield` mean-reverts strongly (`-0.327`, `t=-22.61`).
- **`realised_ocf_pat_1y`:** `ocf_yield` (`+0.277`, `t=+8.18`), `est_ocf_1y` (`+0.207`, `t=+4.59`), `est_rev_1y` (`+0.129`, `t=+7.20`), `promoter_chg_4q` (`+0.086`, `t=+8.78`).

Market-price technicals strongly lead `t+1y` revenue and PAT growth (`IC +0.19` to `+0.23`), confirming that price discovery anticipates fundamental acceleration ahead of quarterly filings.

---

## 3. Stage 2 — Price-Action & Re-rating Backtest (`6m` & `12m` Excess vs NIFTY 500 TRI)

### 3.1 Side-by-Side: Forward vs Trailing Valuation, Technicals & Ex-Post Surprise

| Factor | Type | Prove 6m IC (NW t) | Live 6m IC (NW t) | Overall 6m IC (NW t) | Overall 12m IC (NW t) | BH 6m | Placebo p (6m) | Q5–Q1 (6m / 12m) |
|---|---|---:|---:|---:|---:|:--:|---:|---|
| `fwd_ey_1y` | PIT Fwd | +0.0489 (+3.02) | -0.0144 (-2.62) | +0.0450 (+2.90) | +0.0536 (+2.72) | yes | 0.143 | +2.97% / +5.35% |
| `fwd_pe_1y` | PIT Fwd | -0.0530 (-2.85) | +0.0286 (+4.02) | -0.0479 (-2.64) | -0.0647 (-2.60) | yes | 0.048 | -4.51% / -10.03% |
| `earnings_yield` | PIT Trail | **+0.0602 (+4.77)** | -0.0111 (-1.67) | **+0.0558 (+4.45)** | **+0.0695 (+5.13)** | yes | 0.048 | +4.11% / +7.11% |
| `fwd_ocf_yield_1y` | PIT Fwd | +0.0357 (+3.06) | +0.0029 (+0.87) | +0.0330 (+2.99) | +0.0364 (+2.03) | yes | 0.095 | +1.78% / +2.87% |
| `ocf_yield` | PIT Trail | **+0.0508 (+7.08)** | +0.0102 (+0.78) | **+0.0481 (+6.74)** | **+0.0601 (+7.53)** | yes | 0.048 | +3.03% / +6.37% |
| `op_margin_pctile` | PIT | +0.0533 (+4.30) | +0.0285 (+1.48) | +0.0517 (+4.26) | +0.0688 (+5.61) | yes | 0.048 | +3.78% / +8.28% |
| `promoter_chg_4q` | PIT | +0.0375 (+3.45) | +0.0169 (+0.71) | +0.0363 (+3.48) | +0.0534 (+3.20) | yes | 0.048 | +4.03% / +8.29% |
| `implied_pat_growth` | PIT | -0.0029 (-0.22) | +0.0091 (+0.90) | -0.0022 (-0.17) | +0.0034 (+0.23) | no | 0.762 | -2.14% / -2.12% |
| `roe` | PIT | +0.0076 (+0.23) | +0.0050 (+0.45) | +0.0073 (+0.25) | -0.0085 (-0.16) | no | 0.762 | -2.04% / -9.50% |
| `tech_52w_high_prox` | PIT Tech | **+0.1143 (+8.83)** | +0.0512 (+1.68) | **+0.1103 (+8.88)** | **+0.1264 (+10.90)** | yes | 0.048 | +7.70% / +12.34% |
| `tech_dist_sma200` | PIT Tech | +0.0813 (+4.72) | **+0.0519 (+2.81)** | +0.0795 (+4.93) | +0.0909 (+3.57) | yes | 0.048 | +9.63% / +18.11% |
| **`surprise_pat`** | **EX-POST UPPER-BOUND** | +0.2714 (+20.53) | +0.1131 (n=2) | **+0.2663 (+18.96)** | **+0.3057 (+17.24)** | excl. | excl. | **+24.88% / +45.39%** |
| **`surprise_rev`** | **EX-POST UPPER-BOUND** | +0.2477 (+26.90) | +0.2134 (n=2) | **+0.2466 (+27.28)** | **+0.2700 (+23.71)** | excl. | excl. | **+21.97% / +38.18%** |
| **`surprise_ocf`** | **EX-POST UPPER-BOUND** | +0.0649 (+6.67) | +0.0680 (n=2) | **+0.0650 (+6.93)** | **+0.0788 (+6.02)** | excl. | excl. | **+5.42% / +9.98%** |

Key takeaway: Trailing `earnings_yield` and `ocf_yield` beat 1y forward `fwd_ey_1y` and `fwd_ocf_yield_1y` in overall IC (`+0.056` vs `+0.045`; `+0.048` vs `+0.033`) and placebo resilience, while **large caps** slightly favour `fwd_ey_1y` (`+0.066` vs `+0.053`) and `fwd_ocf_yield_1y` (`+0.052` vs `+0.029`). The ex-post surprise ceiling (`+0.27` to `+0.31` IC) shows why improving `est_pat_1y` / `est_rev_1y` precision has massive alpha headroom, but current PIT estimates do not yet capture it (`implied_pat_growth` IC ≈ `0`).

---

## 4. Stage 3 — FRAMEWORK Book Backtest (`trading_limits.py`)

Rules enforced on every run: cash-only long-only, ₹1 cr capital, `10%` strategy allocation (`₹10 lakh`), `<= 10%` of causal 20-session ADV per position, raw price `>= Rs 10` penny gate (unless `structural_shift` proxy `implied_pat_growth >= 0.25` AND `technical_confirm`), `0.30%` round-trip cost, FIFO within-sale ST/LT netted post-tax (`sip_backtest.TAX_SCHEDULE` with annual FY LTCG exemption), monthly pre-chosen best-of-5 benchmark (`choose_benchmark`, **+12.02%** post-tax/cost CAGR in Prove, **+18.97%** in Live), permanent `> 8%` strategy drawdown kill, `5%/8%` portfolio breach, one-sided BH `q=0.10`, and `deflated_sharpe` (`n_trials = 6`). Note: `vetoed_count` drops top-N slots to cash without backfilling rank `N+1`, matching H03.

| Phase | Book | Strat CAGR | B5 CAGR | Excess CAGR | Max DD | Kill Date | Vetoed | Costs (₹) | Taxes (₹) | Excess NW t | BH q | Deflated SR |
|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|
| `prove` | `fwd_ey_only` | +2.40% | +12.02% | -9.62% | 8.40% | 2021-03-25 | 0 | 4,672 | 27,088 | -1.25 | 0.895 | 0.073 |
| `prove` | `fwd_ey_margin` | +2.40% | +12.02% | -9.62% | 8.40% | 2021-03-25 | 0 | 4,672 | 27,088 | -1.25 | 0.895 | 0.073 |
| `prove` | `fwd_ey_margin_v12` | **+2.86%** | +12.02% | -9.16% | **8.29%** | **2021-08-20** | 51 | 9,785 | 47,161 | -1.21 | 0.895 | 0.077 |
| `prove` | `fwd_ey_ocf_tech` | +2.62% | +12.02% | -9.40% | 8.92% | 2021-03-25 | 0 | 4,539 | 28,929 | -1.23 | 0.895 | 0.076 |
| `prove` | `fwd_ey_ocf_tech_v12` | **+2.82%** | +12.02% | -9.20% | **8.21%** | **2021-08-11** | 51 | 9,940 | 46,345 | -1.21 | 0.895 | 0.076 |
| `prove` | `tech_momentum_only` | +5.07% | +12.02% | -6.95% | 12.20% | 2021-08-10 | 0 | 24,135 | 122,536 | -0.92 | 0.895 | 0.133 |
| `live` | `fwd_ey_only` | -8.75% | +18.97% | -27.73% | 9.32% | 2026-01-20 | 0 | 2,879 | 312 | -1.43 | 0.929 | 0.071 |
| `live` | `fwd_ey_margin` | -6.08% | +18.97% | -25.05% | 9.06% | 2026-01-21 | 0 | 2,916 | 397 | -1.30 | 0.929 | 0.091 |
| `live` | `fwd_ey_margin_v12` | **-5.81%** | +18.97% | -24.79% | **8.51%** | **2026-03-04** | 15 | 4,325 | 5,538 | -1.37 | 0.929 | 0.085 |
| `live` | `fwd_ey_ocf_tech` | -9.53% | +18.97% | -28.51% | 8.81% | 2026-01-20 | 0 | 2,868 | 138 | -1.46 | 0.929 | 0.070 |
| `live` | `fwd_ey_ocf_tech_v12` | **-7.90%** | +18.97% | -26.88% | **8.49%** | **2026-03-09** | 13 | 4,827 | 9,606 | -1.47 | 0.929 | 0.075 |
| `live` | `tech_momentum_only` | -6.42% | +18.97% | -25.40% | 8.60% | 2026-01-21 | 0 | 2,772 | 4,660 | -1.34 | 0.929 | 0.087 |

**Key findings:**
1. **T-235 V1/V2 vetoes consistently improve risk & survival:** In every matched pair across both Prove and Live (`fwd_ey_margin` vs `_v12`, `fwd_ey_ocf_tech` vs `_v12`), V1+V2 vetoes reduce max strategy drawdown, improve CAGR (`+46 bps` / `+20 bps` Prove; `+26 bps` / `+163 bps` Live), and delay the kill date from March to August in 2021 and from January to March in 2026.
2. **Structural finding on `> 8%` permanent kill:** An unhedged, 100%-invested 20-stock monthly equity book experiences normal `8.3%–12.2%` market pullbacks within its first 1–8 months (`2021-03-25` / `2021-08-20` in Prove; `2026-01-20` / `2026-03-09` in Live), triggering permanent liquidation into cash. No candidate book beats B5 (`bh_survive = False`, `deflated_sharpe <= 0.133`), showing that FRAMEWORK books targeting `<= 8%` strategy drawdown need volatility-scaled cash buffers or per-position trailing risk exits rather than full-equity monthly holds.

---

## 5. Quality Check: Split-Share Sensitivity (`1,144` flagged rows)

Using `flag_split_between_filing_and_rebal` (`adj_factor` split/bonus `ex_date` strictly between the latest PIT filing `period_end` and rebalance `date`), **1,144 of 99,284** panel rows (`1.15%`) were flagged and excluded in `stage2_ic_nosplitgap.csv` and `stage3_books_nosplitgap.csv`:
- **Stage 2 (`6m` overall IC):** Maximum absolute IC shift across all 20 factors is `0.0028` (`tech_atr_pct_14` `-0.0451 -> -0.0423`; `fwd_ey_1y` `+0.0450 -> +0.0458`; `earnings_yield` `+0.0558 -> +0.0575`; `surprise_pat` `+0.2663 -> +0.2676`). All BH survival flags are unchanged.
- **Stage 3 (`stage3_books_nosplitgap.csv`):** In `Prove`, strategy CAGRs shift by `0.00 bps` to `+3.20 bps` (`tech_momentum_only` `+5.07% -> +5.10%`); in `Live`, CAGRs shift between `-203.6 bps` (`fwd_ey_ocf_tech_v12` `-7.90% -> -9.94%`) and `+72.4 bps` (`fwd_ey_margin_v12` `-5.81% -> -5.09%`), with zero change to BH survival or kill conclusions.

---

## 6. Verification

- `python -m reality_engine.scripts.ssd_write_lint reality_engine/research/forward_backtest.py`: `0 finding(s)`.
- `python -m pytest reality_engine/tests/test_forward_backtest.py -v` (with `REALITY_DATA_ROOT` set to an empty temp directory): **11 passed in 18.30s** (covering technical formulas, zero look-ahead, Wilder RSI/ATR edge cases, split-adjusted volume, Stage 1 error/hit math, Stage 2 ex-post surprise BH exclusion, `forward_panel.parquet` aliases, Stage 3 ADV/penny/cost/tax/V1/V2/kill/breach/B5 switch-back, and DuckDB loaders).
- Full CLI run (`python -m reality_engine.research.forward_backtest --stage3-only` after B5 switch-back fix, following full Stages 1–2 run on `D:/RealityEngine/t260/forward_panel.parquet`): completed cleanly, peak Python RAM ~1.4 GB (`<= 4 GB`), zero writes to live SQLite/DuckDB stores.

---

## 7. T-260 v2 Extensions & Pre-Registered Vol-Scaled Books (Code & Test Ready)

`D:/RealityEngine/t260_v2/forward_panel.parquet` and `D:/RealityEngine/t260_v2/store_summary.json` are not yet present on disk (`t260-v2-store` pending), so `forward_backtest.py` and `test_forward_backtest.py` are implemented, linted, and unit-tested ready for execution once the v2 store finishes.

### 7.1 What Changed in `forward_backtest.py`
- **v2 Schema Compatibility (`prepare_forward_panel`):** Accepts `is_financial`, `is_exceptional_heavy`, `split_between_filing_and_date`, and `ttm_pat_recurring` (deriving `earnings_yield_recurring = ttm_pat_recurring / mcap` when positive `mcap` exists) with graceful fallback when absent on v1 parquets (inferring `is_financial` from `Financial Services` / banking / finance sectors if `is_financial` is absent). Preserves all v1 CLI flags (`--snapshot`, `--panel`, `--out`, `--technicals-only`, `--stage3-only`, `--placebo-draws`) and adds `--books {all,v1,v2}` (default `all`).
- **Stage 2 Financial vs Non-Financial OCF Slice (`run_stage2`):** Evaluates `ocf_yield` and `fwd_ocf_yield_1y` separately on `financial_slice` (`non_financial` vs `financial`) and `financial_slice_phase` (`non_financial_prove`, `non_financial_live`, `financial_prove`, `financial_live`) alongside `overall/all`, preserving the full Stage-2 PIT `bh_m_total` multiple-testing burden.
- **Stage 3 Pre-Registered v2 Books (`V2_BOOKS`, total `n_trials = 10` across `V1_BOOKS + V2_BOOKS`):**
  1. `v2_tech_ey_volscaled`: equal percentile-rank blend of `tech_52w_high_prox` + `earnings_yield` + `ocf_yield` (`is_financial` masked from OCF ranks; excludes `split_between_filing_and_date` and `is_exceptional_heavy`), T-235 V1+V2 vetoes, causal `target_ann_vol = 0.08` cash scaling (`gross_weight = min(1.0, 0.08 / trailing_20d_portfolio_vol)` strictly over `[t-20..t-1]`).
  2. `v2_tech_fwd_ey_volscaled`: equal rank blend of `tech_52w_high_prox` + `fwd_ey_1y` + `op_margin_pctile` with cleanliness filters, V1+V2 vetoes, and causal `0.08` vol-targeted cash scaling.
  3. `v2_combo_tranche_stop`: equal rank blend of `tech_52w_high_prox` + `tech_dist_sma200` + `earnings_yield` + `fwd_ey_1y` with cleanliness filters, V1+V2 vetoes, causal `0.08` vol-targeted cash scaling, and causal EOD per-position trailing stop (`min(0.08, 2.5 * ATR_14 / price)` from entry peak, executing at next session open and keeping stopped cash in cash until the next monthly rebalance).
  4. `v2_pure_tech_volscaled`: equal rank blend of `tech_52w_high_prox` + `tech_dist_sma200` with V1+V2 vetoes and causal `0.08` vol-targeted cash scaling.
- **FRAMEWORK Compliance:** Every v2 book runs through `trading_limits.py` (`CAPITAL_INR`, `STRATEGY_ALLOCATION`, `10%` ADV cap, `Rs 10` penny gate, `0.30%` RT cost, post-tax STCG/LTCG via `sip_backtest.TAX_SCHEDULE`, `choose_benchmark`, permanent `> 8%` strategy kill and `5%/8%` portfolio breach, one-sided BH `q = 0.10`, and `deflated_sharpe` with `n_trials = 10`).

### 7.2 v2 Verification & Next Run Command
- `python reality_engine/scripts/ssd_write_lint.py reality_engine/research/forward_backtest.py`: `0 finding(s)`.
- `python -m pytest reality_engine/tests/test_forward_backtest.py -v` (with `REALITY_DATA_ROOT` set to an empty temp dir): **17 passed in 20.62s** (11 v1 tests + 6 new v2 tests covering v1 fallback/v2 normalization, `non_financial` vs `financial` OCF slice, cleanliness/financial-OCF masking, `[t-20..t-1]` vol-scaling causality, `-8%` & `2.5 * ATR_14` trailing stops staying in cash until rebalance, and `n_trials = 10`).
- Full CLI run (`python -m reality_engine.research.forward_backtest --panel D:/RealityEngine/t260_v2/forward_panel.parquet --out D:/RealityEngine/t260_v2/backtest`): **completed cleanly in `976.99 s`** (`stage3_book_rows = 20`, `panel_rows = 99,284`, `is_financial_rows = 13,174`, `is_exceptional_heavy_rows = 6,543`).

---

## 8. v2 Execution Results (`D:/RealityEngine/t260_v2/backtest`, 6 Dec 2026)

### 8.1 Stage 1 Forecast Accuracy (v1 -> v2)
- **`2026 Live PAT`:** Model MdAPE dropped from `32.10%` (v1) to **`25.07%`** (v2), beating both `naive_ttm` (`27.92%`, `paired_win = 57.8%`, `IC = 0.837 vs 0.780`, dir hit `66.8% vs 30.8%`) and `trend` (`24.45% vs 33.63%`, `paired_win = 63.0%`, `NW t = +2.99`, `IC = 0.823 vs 0.681`).
- **`2021-2025 Prove PAT`:** Model MdAPE improved from `41.29%` (v1) to **`38.74%`** (`trend` `40.47%` overall).
- **`overall OCF` (`2021-2026`):** Model MdAPE dropped to **`48.54%` vs `naive_ttm` `50.50%`** (`IC = 0.676 vs 0.658`, dir hit `60.4% vs 44.9%`; Prove `48.75% vs 50.65%`; Live `46.59% vs 49.18%`, `NW t = +6.43`).
- **`2026 Live Revenue`:** `9.78%` MdAPE vs `14.79%` `naive_ttm` (`76.5%` paired win, `NW t = +8.22`), though 2021-2022 Prove Huber revenue remains slightly worse than v1 Ridge (`14.59%` vs `14.01%`) per `T-260_forward_store.md`.

### 8.2 Stage 2 Price Action: Non-Financial OCF Breakthrough & Recurring PAT (`stage2_ic.csv`)
- **Banks/NBFC separation (`is_financial`):** On `financial` rows (~117/mo), `ocf_yield` carries zero predictive signal (`6m IC = -0.0039`, `12m IC = +0.0049`, `BH no`). Removing financials raises `non_financial` (`~843`/mo) **`ocf_yield`** to **`+0.0614` (6m, `t = +6.51`) / `+0.0803` (12m, `t = +8.82`, 100% hit, `Q5-Q1 = +9.00%`, `BH yes`)**, and elevates **`fwd_ocf_yield_1y` to `+0.0710` (6m, `t = +4.95`) / `+0.0890` (12m, `t = +4.46`, `Q5-Q1 = +9.03%`, `BH yes`)** — beating trailing `ocf_yield`.
- **Clean `fwd_ey_1y` / `fwd_pe_1y` & recurring EY (`overall all`):**
  - `earnings_yield_recurring` achieves **`+0.0581` (6m, `t = +4.50`) / `+0.0773` (12m, `t = +5.72`, `Q5-Q1 = +8.43%`)**, outperforming raw `earnings_yield` (`+0.0565` / `+0.0730`).
  - `fwd_pe_1y` sharpens from `-0.0479 / -0.0647` (v1) to **`-0.0628 (t = -3.57) / -0.0809 (t = -3.40`, `Q5-Q1 = -10.83%`)**; `fwd_ey_1y` improves to `+0.0521` (6m) / `+0.0602` (12m) and now clears the `placebo_p = 0.048` gate on both horizons (failed `0.143` in v1).

### 8.3 Stage 3 FRAMEWORK Books (`stage3_books.csv`, `n_trials = 10`, B5 `+12.02%` Prove / `+18.97%` Live)
- **Clean data impact on `V1_BOOKS`:** Fixing split shares & scale glitches lifted `fwd_ey_only` / `fwd_ey_margin` Prove CAGR from `+2.40%` (v1) to **`+8.41%`** (raw Sharpe `1.08`, kill delayed `2021-03-25 -> 2021-08-20`), though max DD `9.53%` still triggered the `> 8%` permanent kill.
- **Pre-registered `V2_BOOKS` (vol scaling + trailing stops):**
  - `v2_combo_tranche_stop` (`Tech + EY + Clean Fwd EY + V1/V2 + 8% causal vol target + -8%/2.5xATR stop`, `avg_gross_weight = 0.656`, `stopped_out = 362`) **survived all of 2021–2024** (`+3.80%` Prove CAGR, `max_strategy_dd = 8.13%`), breaching `> 8%` only on **`2025-02-03`** (`13 bps` shy of full Prove survival). In `2026 Live`, it again posted the lowest loss of all 10 books (`-5.54%`, `max_dd = 8.26%`, kill **`2026-06-08`** vs Jan-Mar for every unfiltered book). Note: `kill_missing_quote = 448` occurred on stopped/daily MTM checks over the 5-year span.
  - `v2_tech_ey_volscaled` (`max_dd = 8.74%` Prove kill `2022-05-12`, Live `-8.64%` kill `2026-03-16`), `v2_tech_fwd_ey_volscaled` (`9.00%` Prove `2022-02-21`, Live `-6.97%` `2026-03-23`), and `v2_pure_tech_volscaled` (`9.05%` Prove `2021-08-23`, Live `-10.21%` `2026-03-13`) also failed to stay under `8%` drawdown or beat B5 (`bh_survive = False`, `deflated_sharpe <= 0.123`).
- **Interpretation for `T-258`:** A `target_ann_vol = 0.08` + trailing-stop architecture brings 5-year max drawdown to ~`8.1%`, but `362` stop-outs create turnover drag (`₹54,027` costs, `₹178,935` taxes) and long-only small/mid exposure still dips >8% in 2025/2026 corrections without regime/index cash gating or `target_ann_vol ~ 0.06–0.07` + non-financial `fwd_ocf_yield_1y`.

---

## 9. T-260 v3 Results & Code Readiness (`Reg-30 Vetoes + Regime Cash Gate + 6.5% Vol Books`)

`D:/RealityEngine/t260_v3/forward_panel.parquet` and `D:/RealityEngine/t260_v3/bse_reg30_vetoes.parquet` are not yet present on disk (`t260-v3-a` / `t260-v3-b` pending), so `reality_engine/research/forward_backtest.py` and `reality_engine/tests/test_forward_backtest.py` are implemented, linted, and unit-tested ready for execution once both parquets land.

### 9.1 What Changed in `reality_engine/research/forward_backtest.py`
- **BSE Reg-30 PIT Vetoes (`--reg30-vetoes`, `apply_reg30_veto`):** Added optional `--reg30-vetoes` CLI argument (auto-disabled cleanly when omitted or absent on disk) accepting the frozen `t260-v3-a` schema (`entity_id`, `isin`, `date`, `veto_default_distress`, `veto_demerger_break`, `veto_regulatory_tax`, `veto_any_reg30`). When `BookSpec.apply_reg30_veto=True`, flagged candidates matching `(entity_id, s_date)` or `(isin, s_date)` are dropped cleanly (slot stays in cash per H03) and logged as `reg30_vetoed_count` in `stage3_books.csv` and `summary.json`.
- **Strictly Causal Benchmark Regime Cash Gate (`BookSpec.regime_gate`):** Extended `load_index_closes_from_duckdb` to also return `NIFTY 500` (`BENCHMARK`) within its single `index_tri` query (zero duplicate SQL; `tl.choose_benchmark` continues to select solely from `BENCHMARK_CANDIDATES`). Added `_parse_benchmark_series` and `_causal_regime_scale_weight`: using only `NIFTY 500` TRI daily closes strictly `< exec_day` (`<= s_date`, trailing 200 sessions `[t-200..t-1]`), whenever `NIFTY 500 TRI[s_date] < SMA_200(NIFTY 500 TRI, s_date)`, gross portfolio allocation is scaled by `regime_bear_scale = 0.50` (`gross_weight = vol_weight * regime_weight`), parking remaining capital in 0% cash and recording `regime_bear_rebalances`.
- **Pre-Registered `V3_BOOKS` (`target_ann_vol = 0.065`, `n_trials = 14` across `V1 + V2 + V3`, `--books {all,v1,v2,v3}`):**
  1. `v3_nonfin_fwd_ocf_regime`: equal rank blend of `tech_52w_high_prox` + `fwd_ocf_yield_1y` (`is_financial` masked from OCF) + `earnings_yield_recurring`, cleanliness filters (`split_between_filing_and_date`, `is_exceptional_heavy`) + `apply_reg30_veto=True` + T-235 `V1+V2` vetoes + `target_ann_vol = 0.065` + causal `NIFTY 500 SMA200` regime gate (`0.50` bear scale).
  2. `v3_combo_ey_ocf_regime`: equal rank blend of `tech_52w_high_prox` + `tech_dist_sma200` + `earnings_yield_recurring` + `fwd_ocf_yield_1y` (non-financial) + `fwd_ey_1y`, same cleanliness + `reg30` + `V1+V2` + `0.065` vol target + causal regime gate (no tight trailing stop).
  3. `v3_combo_stop_regime`: same as `v3_combo_ey_ocf_regime` plus wide trailing stop (`trailing_stop_pct = 0.12`, `trailing_stop_atr_mult = 3.5`).
  4. `v3_pure_tech_regime`: equal rank blend of `tech_52w_high_prox` + `tech_dist_sma200` + `reg30` + `V1+V2` + `0.065` vol target + causal regime gate.
- **Audit Fix (`kill_missing_quote = 448` in v2 `v2_combo_tranche_stop`):** Investigated the `448` count after `kill_date = 2025-02-03`: there are exact `224` NSE trading days in `2025-02-04..2025-12-31`, so `pending_kill` stayed `True` while 2 unquoted entities remained in `lots`, incrementing `kill_missing_quote += 1` once per entity on every single post-kill session (`2 * 224 = 448`). Fixed by: (1) tracking unique unquoted kill entities via `kill_missing_quote_entities` so `kill_missing_quote` counts distinct entities (`len(...)`), not repeated daily MTM loops; and (2) guarding `_sell_fifo`, rebalance full exits (`tgt_val <= 0.0` sells exact `cur_qty`), `pending_stop_sells`, `pending_kill`, and terminal liquidation against `<= 1e-9` float-dust lots.

### 9.2 Verification & Execution Results (`D:/RealityEngine/t260_v3/backtest`, 6 Dec 2026)
- `python -m reality_engine.scripts.ssd_write_lint reality_engine/research/forward_backtest.py`: `0 finding(s)`.
- `python -m pytest reality_engine/tests/test_forward_backtest.py -v` (with `REALITY_DATA_ROOT` set to an empty temp dir): **20 passed in 25.88s** (`178 passed` across all 8 factor/T-260 test files on `main`).
- **Full CLI run** (`python -m reality_engine.research.forward_backtest --panel D:/RealityEngine/t260_v3/forward_panel.parquet --reg30-vetoes D:/RealityEngine/t260_v3/bse_reg30_vetoes.parquet --out D:/RealityEngine/t260_v3/backtest`): **completed cleanly in `1228.2s` (`20m 29s`)**, `reg30_vetoes_loaded = true` (`99,284` rows), `stage3_book_rows = 28`:
  - **Stage 1 Forecast Accuracy (`stage1_accuracy.csv`):**
    - **`overall Rev` (`2021-2026`, `n=55,549`):** **`11.32%` MdAPE beats `naive_ttm` (`12.99%`, `NW t = +1.94`, dir hit `71.7% vs 22.5%`, `paired_win = 57.7%`)**; `2026 Live` (`n=824`): `9.91% vs 14.79%` (`NW t = +13.54`, `82.6%` dir hit).
    - **`overall PAT`:** `33.62%` MdAPE beats `trend` (`40.47%`, `NW t = +2.80`); `2026 Live PAT`: `25.50%` beats `naive` (`27.92%`) and `trend` (`33.63%`, `NW t = +2.68`).
    - **`overall OCF`:** `48.33%` MdAPE beats `naive_ttm` (`50.50%`, dir hit `60.3% vs 44.9%`).
  - **Stage 2 Price Action (`stage2_ic.csv`):** `non_financial` `fwd_ocf_yield_1y` leads valuation factors at **`+0.0713` (6m, `t = +4.99`) / `+0.0890` (12m, `t = +4.50`, `Q5-Q1 = +9.16%`)**; `fwd_pe_1y` sharpens to **`-0.0833` (12m, `t = -3.51`, `Q5-Q1 = -11.49%`)**; `earnings_yield_recurring` holds `+0.0581 / +0.0773`.
  - **Stage 3 Book Survival & `2026 Live` Milestone (`stage3_books.csv`, `n_trials = 14`, B5 `+12.02%` Prove / `+18.97%` Live):**
    - **`2026 Live` (first full zero-kill sweep):** **ALL FOUR `V3_BOOKS` survived all of `2026 Live` (`strategy_killed_flag = False`, `max_dd = 4.76%–5.65%`)** while **every single one of the 10 `V1` + `V2` books (`16–25`) tripped permanent `> 8%` drawdown kill (`-5.54%` to `-10.21%`)**:
      - `v3_pure_tech_regime`: **`+3.17%` CAGR**, `max_dd = 5.12%`, `7` bear regime rebalances (`reg30_vetoed = 15`).
      - `v3_combo_ey_ocf_regime`: **`+0.79%` CAGR**, `max_dd = 5.12%`, `7` bear regime rebalances (`reg30_vetoed = 8`).
      - `v3_combo_stop_regime`: `-0.67%` CAGR, **`max_dd = 4.76%`**, `43` wide stops.
      - `v3_nonfin_fwd_ocf_regime`: `-1.78%` CAGR, `max_dd = 5.65%`, `reg30_vetoed = 9`.
    - **`2021–2025 Prove`:** `v2_combo_tranche_stop` on the clean `v3` store improved to `+4.72%` CAGR (`max_dd = 8.06%` — **`6 bps`** from zero-kill 5y survival; `kill_missing_quote = 2` confirmed fixed from `448`). The 4 `V3_BOOKS` kept max DD tight (`8.16%–9.17%`), surviving to `2022-02-21..2022-05-12`, though still trailing `B5` (`+12.02%` Prove, `bh_survive = False`) because `NIFTY 500 SMA200` (`regime_bear_rebalances = 0..1`) only flipped bear after the `2022-02` pullback began (`v2_combo_tranche_stop` + `reg30_veto` + `stage3_books_nosplitgap.csv` confirm identical conclusions).

## 9.3 Multicore Verification

- **Implementation (`reality_engine/research/forward_backtest.py`):**
  - Added `--workers` (int, default `1`) threaded through `main()` -> `run_cli(..., workers=...)` -> `run_stage3_comparison(..., workers=...)` using `concurrent.futures.ProcessPoolExecutor` with Windows-safe `spawn` initializer `_init_stage3_worker` (`_STAGE3_CTX` module-level worker context) and `_run_stage3_task` dispatching compact `(phase, spec_idx)` tuples.
  - Precomputes shared Stage 3 market, causal 20d ADV, Wilder ATR_14, B5 benchmark, T-235 V1/V2 veto, BSE Reg-30 veto, and NIFTY 500 regime series ONCE in `_build_stage3_market_context` (dense `(n_entities, n_days)` NumPy matrices; zero-spawn in-process fast path when `workers <= 1` or `len(tasks) <= 1`), shared across both `stage3_books.csv` and `stage3_books_nosplitgap.csv` in `run_cli`.
  - Sets `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1` both around worker spawn and inside `_init_stage3_worker` to avoid BLAS oversubscription, and deterministically sorts per-phase outputs by original `books` index before BH FDR & Deflated Sharpe post-processing.
- **Measured Speedup & Bit-Exact Parity (`t260_v3`, `2,962,411` daily market rows, `28` books per comparison):**
  - **28-book Stage 3 comparison (`run_stage3_comparison` on `DEFAULT_BOOKS`, shared `_Stage3MarketContext`):** `workers=1` = **`18.27s`** vs `workers=6` = **`5.12s`** (**`3.57x` speedup**, `exact_df_parity = True`).
  - **End-to-end `--stage3-only --workers 6` CLI run** (`python -m reality_engine.research.forward_backtest --panel D:/RealityEngine/t260_v3/forward_panel.parquet --reg30-vetoes D:/RealityEngine/t260_v3/bse_reg30_vetoes.parquet --stage3-only --workers 6 --out D:/RealityEngine/t260_v3/backtest_mc_bench`, running DuckDB loads + split-gap flag + all `56` books across `stage3_books.csv` and `stage3_books_nosplitgap.csv`): completed in **`202.52s`** (`3m 23s` vs `1228.2s` / `20m 29s` prior full run).
  - **CSV parity vs `D:/RealityEngine/t260_v3/backtest/` (`stage3_books.csv` and `stage3_books_nosplitgap.csv`):** exact `(phase, book)` order, exact `kill_date` match, and **`max_abs_diff = 0.0`** across `strategy_cagr`, `max_strategy_dd`, `costs_inr`, `taxes_inr`, `bh_q`, and `deflated_sharpe` (temporary `backtest_mc_bench` output directory removed after verification).
- **Lint & Unit Tests:**
  - `python reality_engine/scripts/ssd_write_lint.py reality_engine/research/forward_backtest.py`: `0 finding(s)`.
  - `python -m pytest reality_engine/tests/test_forward_backtest.py -v` (with `REALITY_DATA_ROOT` set to an empty temp dir): **21 passed in 26.78s** (including `test_stage3_comparison_workers_parity` proving `workers=1` vs `workers=2` produces identical DataFrames, book order, `bh_q`, and `deflated_sharpe` across both `prove` and `live`).

---

## 10. Causal Market-Breadth Regime Gate (`T-258`)

- **`BookSpec` fields (backward-compatible defaults; `V1_BOOKS`, `V2_BOOKS`, `V3_BOOKS` unchanged):**
  - `breadth_gate: bool = False`
  - `breadth_low_thresh: float = 0.45`
  - `breadth_low_scale: float = 0.40`
- **Causal breadth calculation & shared Stage 3 context:**
  - `_compute_breadth_by_date(signals_df)` computes `breadth_above_200` on each signal date `s_date < exec_day` as the share of finite `tech_dist_sma200` rows in `signals_df[date == s_date]` with `tech_dist_sma200 > 0.0` (requiring `>= MIN_SPLIT_NAMES = 15` finite rows, else fallback `1.0`), with zero extra SQL and zero look-ahead.
  - Precomputed once in `_build_stage3_market_context` when any book sets `breadth_gate=True` and stored on `_Stage3MarketContext.breadth_by_date` for multicore sharing across `ProcessPoolExecutor` workers.
- **Portfolio scaling & reporting (`run_portfolio_book`):**
  - Computes `breadth_weight = spec.breadth_low_scale` when `spec.breadth_gate and breadth_above_200 < spec.breadth_low_thresh` else `1.0`, combining causally as `gross_weight = vol_weight * min(regime_weight, breadth_weight)` and logging `breadth_bear_rebalances` in the Stage 3 result dict / `stage3_books.csv`.
- **Verification:**
  - `python reality_engine/scripts/ssd_write_lint.py reality_engine/research/forward_backtest.py`: `0 finding(s)`.
  - `python -m pytest reality_engine/tests/test_forward_backtest.py -v` (empty `REALITY_DATA_ROOT`): **22 passed in 26.92s** (including `test_stage3_causal_breadth_gate_and_backward_compatibility`).

