# T-260: point-in-time 1-year forward fundamentals store

Module `reality_engine/research/forward_fundamentals_store.py`, tests `reality_engine/tests/test_forward_fundamentals_store.py`.

```
python -m reality_engine.research.forward_fundamentals_store --out D:/RealityEngine/t260_v4 \
    --v1-dir D:/RealityEngine/t260 --v2-dir D:/RealityEngine/t260_v2 --v3-dir D:/RealityEngine/t260_v3 --workers 6
```

Input: `truth_2026-12-05.duckdb`, read-only. Output: `forward_panel.parquet` (76 columns: the 57 v1 columns unchanged, then 6 v2 columns, then 13 v4 columns; one row per company per month-end, sorted by date then company) and `store_summary.json`. Money is in rupees. The code now builds v4 (T-261, section below). v1, v2 and v3 outputs stay in `D:/RealityEngine/t260/`, `t260_v2/` and `t260_v3/`. None is overwritten: `--out` may not equal `--v1-dir`, `--v2-dir` or `--v3-dir`; they are only read, for the comparison.

## v4 build (T-261, 7 Dec 2026)

Build: 99,284 rows, 2,307 companies, 95 month-ends (same grid as v3). `--workers 6`: 357 s (wall 358 s; v3 with 6 workers was 197.6 s, the extra time is the net-debt load and the v4 rank columns, not separately timed), parent peak RAM 2.86 GB, 32.1 MB parquet, 505 MB total process writes (DuckDB spill and pool start-up included, as in v3). Training rows with a target newer than the fit date: 0. `ssd_write_lint`: 0 findings. Tests with an empty `REALITY_DATA_ROOT`: store 69 pass (23 new), `forward_backtest` + `forward_miss_audit` 33 pass.

### `fwd_pe_1y`'s negative IC is not a defect

`fwd_pe_1y` is log(mcap / est PAT). A **negative** IC means a lower forward P/E earns a higher excess return: value works. v3's -0.0833 (Prove, 12 m) is the expected sign; its mirror `fwd_ey_1y` is +0.063. The real gap was that the forward yield (+0.063) ranked returns *worse* than trailing `earnings_yield` (+0.073) and recurring trailing yield (+0.077). v4 targets that gap and the PAT level error.

### What changed (settings fixed in the code before the v4 build; Prove 2021-2025 only was inspected)

| Item | v4 rule |
|---|---|
| `est_pat_1y` | Recurring TTM PAT + `PAT_MODEL_WEIGHT` (0.5) x the v3 model's predicted change, then the v3 margin clips. Equal-weight combination of the model and recurring no-change (the v3 doc's pre-registered candidate: recurring PAT as the level). Revenue and OCF estimators unchanged. |
| Forward valuation guard (`fwd_valuation_guard`) | Blank every forward valuation column (`fwd_pe_1y`, `fwd_ey_1y`, `fwd_ocf_yield_1y`, `implied_pat_growth`, `fwd_vs_ttm_ey_spread`, `fwd_p_sales_1y`, `fwd_ev_ebitda_1y`, `fwd_ebitda_ev_1y`) when abs(`fwd_ey_1y`) > 1.5, or when mcap / previous month-end mcap over tr_close / previous tr_close is outside 1/3x-3x (share count out of line with the price: a split or bonus not yet in the filed count, a missed unit slip; previous month-end only, gap <= 40 days, PIT). Trailing ratios are left as they are. Guarded: 134 rows (102 yield > 1.5, 34 mcap steps). Split-flagged rows guarded: 0, because v2's share adjustment already removed the DHARAN / STEELXIND / NDL traps; the guard is the second line. |
| Net debt / EV | `net_debt` = `BorrowingsCurrent` + `BorrowingsNoncurrent` (else `ShortTermBorrowings` + `LongTermBorrowings`) - `CashAndCashEquivalents`, from the same half-year `results_facts` filings as equity (INR unit, quarantined files dropped), only where the filing has equity and at least one of those items (a missing item is then 0). Non-financials only; 300-day staleness; blanked when abs > 50x mcap (40 rows). `ev` = mcap + net debt, > 0. 18,888 points; coverage 52.3% (`ev` 50.3%). |
| New columns | `earnings_yield_recurring` (recurring TTM PAT / mcap), `pat_accel` (latest quarter PAT YoY minus the previous quarter's, `factor_weights.quarter_facts`, clipped -5..5), `net_debt`, `ev`, `est_ebitda_1y` (`ttm_op` x `est_rev_1y` / `ttm_rev`: trailing EBITDA margin on forecast revenue), `fwd_p_sales_1y` (log mcap / est revenue), `fwd_ev_ebitda_1y` (log EV / est EBITDA, both > 0), `fwd_ebitda_ev_1y` (sign kept), `pat_margin_est` (est PAT / est revenue), `fwd_ey_1y_secz` (date 1/99% winsorised, z within date x sector with >= 5 names, else the date z), `fwd_value_rank` (equal-weight mean of date percentile ranks of `earnings_yield_recurring`, `fwd_ey_1y`, `fwd_ebitda_ev_1y`, `fwd_ocf_yield_1y` for non-financials, `-fwd_p_sales_1y`; >= 2 parts), `value_mom_rank` (mean of the date ranks of `fwd_value_rank` and `mom_12_1`; both needed), `fwd_valuation_guard`. |
| Summary | `estimator_builds` and `build.accuracy` now score Prove rows only (dated before 2026-01-01) and add `median_ape` (= `forward_backtest` stage-1 MdAPE) and the no-change baseline. New `prove_return_ic`: monthly Spearman IC (>= 20 names, Newey-West t, lags 5 / 11) of each valuation factor and each earlier build's stored `fwd_*` against `ret_ex_6m` / `ret_ex_12m`, all and non-financial, plus same-row comparisons. |

### Forecast error, Prove rows (`estimator_builds`; same rows for every build)

| Target | Rows | MdAPE v3 -> v4 | No change | Median err / rev v3 -> v4 | IC of predicted change v3 -> v4 |
|---|---|---|---|---|---|
| Revenue | 54,725 | 0.1135 -> 0.1135 | 0.1294 | 0.126 -> 0.126 | 0.023 -> 0.023 |
| PAT | 53,426 | **0.3386 -> 0.3147** | 0.2919 (recurring) | **0.0328 -> 0.0309** | **0.178 -> 0.185** |
| OCF | 44,506 | 0.4853 -> 0.4853 | 0.5066 | 0.0595 -> 0.0595 | 0.304 -> 0.304 |

PAT is still behind recurring no-change on level (MdAPE 0.315 vs 0.292); the gap is cut by half (v3 +0.047, v4 +0.023), and the change IC is higher. RAJESHEXPO 2023-10-31 (thin-margin collapse): est / realised v3 132.9x -> v4 88.0x (no change 38.7x).

### Forward return IC, Prove 2021-2025 (`prove_return_ic`, all rows)

| Factor | 6 m IC (NW t) | 12 m IC (NW t) |
|---|---|---|
| v3 `fwd_pe_1y` | -0.0658 (-3.79) | -0.0833 (-3.51) |
| v4 `fwd_pe_1y` | -0.0638 (-3.72) | -0.0783 (-3.36) |
| v3 `fwd_ey_1y` | +0.0555 (3.45) | +0.0632 (2.78) |
| v4 `fwd_ey_1y` | +0.0540 (3.40) | +0.0621 (2.89) |
| v4 `fwd_ocf_yield_1y` (non-financial) | +0.0775 (6.03) | +0.0884 (4.58) |
| `earnings_yield` / `earnings_yield_recurring` | +0.0614 / +0.0624 | +0.0730 / +0.0773 |
| `fwd_ebitda_ev_1y` / `fwd_ev_ebitda_1y` | +0.0528 (6.50) / -0.0485 | +0.0653 (8.73) / -0.0605 |
| `fwd_p_sales_1y` | -0.0462 | -0.0677 |
| `pat_accel` / `pat_margin_est` | +0.0113 / +0.0088 | +0.0207 (2.52) / -0.0034 |
| `fwd_ey_1y_secz` | +0.0388 | +0.0412 |
| **`fwd_value_rank`** | **+0.0658 (4.02)** | **+0.0820 (3.85)** |
| **`value_mom_rank`** | **+0.1035 (4.90)** | **+0.1057 (4.55)** |
| `mom_12_1` alone | +0.0679 | +0.0444 |

On the rows both builds hold, v3 -> v4 `fwd_ey_1y` is 0.0616 -> 0.0621 (12 m) and `fwd_pe_1y` -0.0829 -> -0.0815: the PAT blend and the guard leave the forward yield's ranking where it was. The v4 `fwd_pe_1y` all-row move to -0.078 comes from the rows the two builds do not share (`fwd_pe_1y` exists only where est PAT > 0, and the blend changes which rows that is), not from a change in sign or ranking.

### Findings

- The PAT blend is the best PAT level model so far (MdAPE 0.315, error / revenue 0.031) and its change IC rises; it does not beat recurring no-change on level.
- No single forward yield beats `earnings_yield_recurring` (0.077 at 12 m). Sector-neutralising hurts every yield (`fwd_ey_1y_secz` 0.041 vs 0.062): value in this universe is partly a sector bet.
- The equal-weight `fwd_value_rank` (0.082) beats every single yield, and confirming it with 12-1 momentum (`value_mom_rank`) gives 0.106 at both horizons, the highest IC in the store. EBITDA/EV has the steadiest IC (NW t 8.7).
- **Caveat:** the v4 feature list was chosen after looking at v3 feature ICs on the same Prove 2021-2025 months (the brief allowed Prove inspection). The weights are fixed equal weights and nothing was grid-searched, but these ICs are in-sample. 2026 Live was not inspected; it is the test for `fwd_value_rank` and `value_mom_rank`.
- Not done here: `forward_backtest.STAGE2_PIT_FACTORS` does not list the v4 columns yet (outside this ticket's files); a non-lagging revenue anchor (pre-registered in v3) was not built.

## Multicore build: `--workers N` (6 Dec 2026)

`--workers N` (default 1) fits the expanding-window models in a `ProcessPoolExecutor`; `build(..., workers=N)` and `expanding_estimates(..., workers=N)` take the same argument. Tasks are `(month-end, target)` pairs. The design matrices, targets, dates and known-dates go to each worker once, through the pool initializer into module globals (Windows `spawn` would otherwise re-pickle them per task). The initializer sets `OMP_NUM_THREADS`, `MKL_NUM_THREADS`, `OPENBLAS_NUM_THREADS` to 1 (also set in the parent around the pool so children inherit them before importing numpy) and calls `threadpool_limits(1)`. Workers return `(date, target, predict rows, predictions, n_train, max_known)`; the parent applies them in the serial task order, so the log and estimates match `workers=1`. `workers=1` runs in-process, no spawn.

Measured on the laptop, same snapshot as the v3 build (`truth_2026-12-05.duckdb`, 99,284 rows, 63 columns):

| Run | Seconds | Parent peak RAM | Written |
|---|---|---|---|
| v3, `workers=1` (default BLAS threads) | 352.0 | 2.84 GB | 25.3 MB |
| v3, `workers=1`, 1 BLAS thread (check run) | 359.9 | 2.84 GB | 25.3 MB |
| v3, `--workers 6` | **197.6** (1.8x) | 2.86 GB (parent only; each worker holds its own copy of the designs) | 25.3 MB parquet; 498 MB total process writes (includes the DuckDB spill, as in the single run, plus pool start-up; not separated) |

Parity:
- `workers=6` against the 1-BLAS-thread `workers=1` run: `DataFrame.equals` True, all 63 columns, bit for bit.
- `workers=6` against the stored v3 build (`D:/RealityEngine/t260_v3`, default multi-thread BLAS): same shape and NaN pattern; `est_rev_1y` max abs diff 17,990 rupees (max relative 3.9e-9), `est_pat_1y` 11,162 (relative 3.4e-5, worst case a row where a margin clip amplifies the rounding), `est_ocf_1y` 664 (1.6e-7). Derived `fwd_*` columns differ at the 1e-5 level or below. The cause is BLAS summation order with multi-thread against single-thread, not the process split. No other column differs.
- Unit test `test_workers_give_the_same_estimates_as_in_process`: `workers=2` against `workers=1` on the synthetic panel (with variants): `est_*` and the training log identical, exact.

Gain is limited by the serial part (loading and assembly before the fits; its share of the run was not timed separately). Use `--workers 6` for repeat builds; the output is not a new version.

## v3 Build & Estimator Upgrade (6 Dec 2026)

Build: 99,284 rows, 2,307 companies, 95 month-ends (same as v2). Run time 352 s, peak RAM 2.84 GB, 25,254,421 bytes written. Training rows with a target newer than the fit date: 0, across all nine fits. `ssd_write_lint`: 0 findings. Tests: 81 pass (store 53, backtest, miss audit), run with an empty `REALITY_DATA_ROOT`. Same 63 columns, so `forward_backtest.py` and `forward_miss_audit.py` work unchanged. The data cleaning is unchanged from v2 (same filings, shares and equity).

### What changed (settings fixed by the T-260 v3 brief before the run; nothing was tuned on these results or on 2026)

| Estimate | v2 | v3 |
|---|---|---|
| `est_rev_1y` | Huber regression on revenue growth. The features include three date-level columns (market median growth, sector median growth, sector median margin). | Each training row's growth has the median growth of the training rows for the same date subtracted. Only targets already public at the fit date are used, so the median never sees a later target. The design has no column that is the same for every company on a date: sector growth and margin enter relative to the market median on that date, and raw growth and margin are demeaned by date. Estimate = `ttm_rev x (1 + anchor + predicted excess)`, clipped to -50%..+100%. The anchor is the median trailing revenue growth (`ttm_rev_yoy`) of all companies on the row's date, which is public on that date. |
| `est_pat_1y` | Target: change in PAT divided by `ttm_rev`. Clip: the company's own 60-month margin range. | Target: change in recurring PAT divided by `max(abs(ttm_pat_recurring), 2% x ttm_rev)`, which is the company's own PAT scale. The implied net margin must stay inside the v2 own-range clip and within ±10 points of the trailing recurring margin. The PAT is formed only after that clip. |
| `est_ocf_1y` | v2 | Unchanged |

The summary also carries, from the same run: the v2 estimators (`v2_huber`), the anchor alone with zero predicted excess (`anchor_only`), the v1 ridge, and v3 PAT before the margin clips. It also compares this build's estimates with the stored v1 and v2 parquets on the same rows (`estimator_builds`).

### v1 -> v2 -> v3 (each build's stored estimates, scored against v3's realised targets on the same rows)

| Measure | v1 | v2 | v3 | No change |
|---|---|---|---|---|
| Revenue median error / revenue (55,549 rows) | 0.150 | 0.158 | **0.126** | 0.143 |
| Revenue capped mean error | 0.223 | 0.265 | **0.195** | 0.207 |
| Revenue rank IC of the predicted change | 0.025 | **0.054** | 0.027 | - |
| PAT median error / revenue (54,237 rows) | 0.043 | 0.036 | **0.033** | 0.030 (recurring 0.029)* |
| PAT capped mean error | 0.089 | 0.085 | **0.082** | 0.079 (recurring 0.075)* |
| PAT rank IC of the predicted change | 0.169 | **0.197** | 0.180 | - |
| OCF median error / revenue (48,711 rows) | 0.074 | 0.059 | 0.059 | 0.060* |
| OCF rank IC | 0.280 | 0.309 | 0.302 | - |

\* From the in-run comparison (`build.accuracy`: 55,549 revenue / 45,554 PAT / 48,720 OCF rows). On those rows v3 PAT scores median 0.0317, capped mean 0.0789 and IC 0.196, against v2's 0.0356, 0.0834 and 0.205.

Median predicted vs realised 1-year revenue growth, by row year:

| Year | Rows | Realised | v1 | v2 | v3 | Anchor alone |
|---|---|---|---|---|---|---|
| 2021 | 8,209 | +23.8% | -6.1% | -24.8% | **+2.1%** | -1.6% |
| 2022 | 7,615 | +15.4% | -1.2% | -33.2% | +24.6% | +25.1% |
| 2023 | 10,350 | +8.0% | +20.6% | +19.1% | +15.1% | +13.5% |
| 2024 | 14,609 | +8.4% | +12.9% | +12.8% | **+7.6%** | +8.1% |
| 2025 | 13,942 | +10.6% | +10.9% | +9.8% | +8.8% | +9.4% |

Live 2026 preview: median abs(est - actual) / abs(actual) on the few 2026 rows whose target is already realised. This is shown only; nothing was chosen on it.

| Target | Rows | v1 | v2 | v3 | No change |
|---|---|---|---|---|---|
| Revenue | 824 | 0.095 | 0.098 | 0.099 | 0.148 |
| PAT | 811 | 0.321 | 0.251 | 0.255 | 0.279 |
| OCF | 4,205 | 0.504 | 0.466 | 0.466 | 0.492 |

Thin-margin PAT, rows scored in all three builds and grouped by trailing recurring margin (`est / ttm_pat_recurring`, median):

| Margin | Rows | v2 est | v3 est | Realised | Share of estimates above 3x TTM: v2 / v3 | Median error / revenue: v2 / v3 / no change |
|---|---|---|---|---|---|---|
| 0-1% | 1,192 | 3.07x | 2.27x | 2.12x | 50.7% / 30.3% | 0.023 / 0.018 / 0.017 |
| 1-2% | 1,991 | 1.63x | 1.49x | 1.40x | 13.0% / 0.2% | 0.020 / 0.014 / 0.013 |
| 2% and above | 45,969 | 1.07x | 1.10x | 1.11x | 0.2% / 0.0% | 0.034 / 0.031 / 0.028 |

### Findings

- **The revenue level bias is fixed. Revenue now beats no-change on error for the first time** (median 0.126 vs 0.143). The 2020 crash no longer drags down later years: 2021 is +2% (v2 -25%). The new bias comes from the anchor itself. The trailing market growth lags turning points, so 2021 is under the realised growth (anchor -1.6% vs +23.8%) and 2022 is over it (+25% vs +15%). From 2023 on the error is within 7 points.
- **The cross-sectional excess adds almost nothing.** The anchor alone has a slightly lower error (median 0.121, capped mean 0.190) and an IC of 0.00. The full v3 has IC 0.027, the same as v1. v2's higher IC (0.054) came with the level bias. Ranking companies by revenue change remains weak in every build.
- **PAT: v3 is the best model on error** (0.0317 vs v2's 0.0356). It is still behind recurring no-change (0.0286). IC is 0.196 vs v2's 0.205 on the same rows. Thin-margin overshoot is much rarer: among rows with a 1-2% margin, estimates above 3x TTM fall from 13% to 0.2%. The median thin-margin estimate now sits near the realised median.
- **RAJESHEXPO (INE343B) on 2023-10-31 is NOT fixed.** Its trailing recurring margin is 0.39%, `ttm_pat_recurring` is Rs 1,470 crore and the realised PAT is Rs 38 crore, a 97% collapse. Estimate / realised: v1 1,022x, v2 130.6x, v3 132.9x. No change (`ttm_pat_recurring`) is itself 38.7x, so no estimate built only from public facts could have caught it. Why v3 is still high: the model predicts +0.51 on the own-PAT scale. The floor is 2% of revenue = Rs 7,500 crore, so that becomes about +Rs 3,800 crore of PAT. The v2 own-margin clip then binds at about 1.15% of `est_rev_1y`; the ±10-point clip does not bind. Margins below 1% did on average double the next year (realised median 2.12x), so the model learned a real pattern; this company went against it. No symbol is special-cased.

Pre-registered candidates for a v4 test (not run, nothing tuned here): use `ttm_pat_recurring` as the PAT level, keeping the model only for ranking (it has the best PAT level error in every build); and an anchor that does not lag, for example the latest-quarter YoY median.

## v2 Build & Upgrade (6 Dec 2026), estimator superseded by v3

The v2 data cleaning below still applies to v3. The v2 estimator is kept in the build only as the `v2_huber` reference.

Build: 99,284 rows, 2,307 companies, 95 month-ends (same grid as v1). 309 s, peak RAM 2.85 GB, 25,136,767 bytes written. Training rows with a target newer than the fit date: 0 (all seven fits). `ssd_write_lint`: 0 findings. Tests: 68 pass (store, backtest, miss audit) with an empty `REALITY_DATA_ROOT`.

New columns: `ttm_pat_recurring`, `is_exceptional_heavy`, `is_financial`, `split_between_filing_and_date`, `share_adj_factor`, `equity_from_ar`. `forward_backtest.py` and `forward_miss_audit.py` read the parquet by column name, so they work unchanged.

### Fixes (all point in time: every check uses only earlier filings and the corporate action calendar)

| Fix | Rule | Count |
|---|---|---|
| Split / bonus shares | Filed count (paid-up / face value) checked against the last accepted count after the `adj_factor` split / bonus / consolidation events between them. A count filed after the ex-date that already includes it is dated at the filing; one still on the old face value is dated at the last good count. The row's count is then scaled by the events between that date and the row date (`share_adj_factor`). | 1,040 rows rescaled. Rows with an event in (period end, date]: 1,010 (v1: 996). Implied share count within 25% of the next clean month: **97.6% v2 vs 16.5% v1** (936 rows) |
| Share-count glitch | A step outside 0.67x-3x (or not matching an event) is a glitch: the last accepted count is served until two consecutive filings agree on a new level. | 1,154 filings replaced; 396 new levels accepted |
| Unit slips (100x, 1e5) | Whole filing quarantined when its quarter revenue sits >= 1.5 decades and within 0.3 of a whole decade off the median of the last 4 accepted quarters (company >= Rs 1 crore a quarter); PAT likewise when it also exceeds 2x revenue. Its OCF and equity facts go too. Equity points get the same decade check; OCF above 10x year-to-date revenue is dropped (non-financials). Last line: row guards against same-day mcap (revenue > 300x, abs PAT > 10x, abs OCF > 30x non-financial, equity > 50x). | 276 filings (165 revenue, 111 PAT); 19 equity points; 76 OCF rows; row guards 88 / 9 / 18 |
| Recurring PAT | `pat - discontinued (after tax) - exceptional before tax x 0.75 - extraordinary` (after tax for BANKING, x 0.75 otherwise), per quarter and year to date, then the same TTM build. `PBT = PBEIT + exceptional` holds in 99.9% of 15,575 filings, so a positive item is a gain. `is_exceptional_heavy`: abs(reported - recurring) > 25% of max(abs recurring, 1% of revenue). | 17,447 filings carry an item; 6.6% of rows flagged |
| Equity | Coalesce `Equity` -> `EquityAttributableToOwnersOfParent` -> `ShareholdersFunds` (already in v1; 2,741 filing rows come from the second or third). Annual-report fill only where XBRL has no point for that FY end: item in a fixed list, unit parsed (lakh / crore / million / thousand / rupee, else dropped), stated period = the AR's own March year, basis = the company's XBRL basis, all values for the company-year within 2%, and 1/3x-3x of the last equity public before the AR (else 0.2x-5000x of filed paid-up capital). | 3,536 company-years pass, 1,904 fill a gap (1,632 overlap XBRL: 90.6% within 2%); 3,186 fail the magnitude gate |
| FY / H1 cash flow | Span from `results_filings.reporting_quarter` (Yearly / Fourth quarter = FY, Half yearly / Second quarter = H1), not the context dates. Checked: v1's `period_end - fy_start` rule picks the same FY rows (14,144 vs 14,141), so Q4-stamped FourD rows were already right in v1. | - |
| `is_financial` | Sector "Financial Services", or XBRL taxonomy BANKING / NBFC. `op_margin` blanked on these. Stage 2/3 should exclude them from `ocf_yield` / `ocf_to_pat`. | 13.3% of rows |

### v1 -> v2

| Measure | v1 | v2 |
|---|---|---|
| `ttm_rev` / `ttm_ocf` coverage | 81.3% / 73.6% | 80.5% / 73.2% (unit slips removed) |
| `equity` / `roe` coverage | 58.2% / 53.5% | 63.0% / 56.9% (AR fill) |
| `roe` p01 / median / p99 | -0.31 / 0.123 / 0.73 | -0.30 / 0.124 / 0.71 |
| `earnings_yield` p01 / p99 | -0.41 / 0.34 | -0.33 / 0.27 |
| `implied_pat_growth` p99 | 9.25 | 3.97 |
| GEEKAYWIRE max `ttm_rev / mcap` | 62,000 (1e5 slip) | 0.88 |
| IRCTC share counts after the Oct 2021 split | 1e7 (3 months), 1.6e8 (3 months), 8e8 | 8e8 only (1.6e8 before the split) |
| RAJESHEXPO `est_pat_1y` (Nov 2022) | 3.5e11 (32x TTM) | 3.8e10 (3.5x TTM, at the margin cap) |

### Estimator v2 (settings fixed before the run; not tuned on these results)

- `HuberRegressor` (epsilon 1.35, alpha 1e-3, standardised features), refitted monthly from 2021-01 on public targets only, targets clipped at the training 2/98% quantiles as in v1.
- Features: v1 ranks computed on recurring PAT, plus raw trailing revenue growth (clipped -50%..+100%), raw recurring margin and the exceptional share.
- PAT: base = `ttm_pat_recurring`; predicted margin clipped to the company's own range over its last 60 month-ends, padded by half the range (at least 0.5 points; OCF at least 2 points). Revenue growth clipped to -50%..+100%.
- Reference fits in the same run (summary only, not in the parquet): v1 ridge, Huber from reported PAT, Huber without the margin clip.

Same rows per target, error / trailing revenue:

| Target | Rows | Median error: v2 / v1 ridge / no change | Capped mean: v2 / v1 ridge / no change | Monthly rank IC: v2 / v1 ridge |
|---|---|---|---|---|
| Revenue | 55,549 | 0.158 / 0.154 / **0.143** | 0.265 / 0.225 / **0.207** | **0.054** / 0.027 |
| PAT | 45,554 | 0.036 / 0.040 / **0.030** (recurring no-change **0.029**) | 0.083 / 0.085 / **0.079** (recurring 0.075) | **0.205** / 0.187 |
| OCF | 48,720 | **0.059** / 0.071 / 0.060 | **0.134** / 0.143 / 0.137 | **0.309** / 0.273 |

- **OCF**: v2 now matches no-change on error and has the best IC (0.31).
- **PAT**: better than v1 on error and IC, still worse than no-change on error. Recurring base vs reported base (both Huber): median error 0.036 vs 0.042, IC 0.21 vs 0.18, so the recurring base is the cleaner fit. Recurring no-change (`ttm_pat_recurring`) is the best PAT level estimate of all.
- **Revenue: v2 is worse.** Median predicted growth for 2021 rows is -25% (realised +24%; v1 ridge -6%), for 2022 -33% (realised +15%). Cause: standardising gives the date-level features (market and sector median growth) full weight, and Huber follows the 2020 targets. Huber removes single outliers, not a regime shift. From 2023 on the bias is small (2025: +9.8% predicted vs +10.6%).
- Thin margins: the clip bounds RAJESHEXPO to its own margin range plus 0.5 points, still 3.5x its TTM PAT. The change-over-revenue target remains the root cause.

Pre-registered candidates for a v3 test (not run): drop the date-level features or demean targets by date for revenue; scale the PAT change by the company's own margin; use `ttm_pat_recurring` as the PAT anchor.

## v1 build (6 Dec 2026), kept for reference

## Headline: the model estimates do not beat "no change" on error size

Same rows for every method, error divided by trailing revenue. "Capped mean" caps each error at 1.

| Target | Rows | Median error: model / no change / trend | Capped mean: model / no change / trend | Mean monthly rank IC of the predicted change: model / trend |
|---|---|---|---|---|
| Revenue | 56,513 | 0.153 / **0.145** / - | 0.228 / **0.213** / - | 0.03 / - |
| PAT | 46,747 | 0.043 / **0.030** / 0.042 | 0.095 / **0.088** / 0.119 | **0.17** / -0.08 |
| OCF | 49,426 | 0.075 / **0.060** / - | 0.151 / **0.142** / - | **0.28** / - |

- `est_pat_1y` and `est_ocf_1y` order companies by the direction of change better than chance. Their level is worse than `est_*_naive`.
- `est_rev_1y` carries almost nothing (IC 0.03). In a scratch check on an earlier build of this run, last year's revenue growth alone had IC 0.15.
- In the same check the median revenue growth predicted was -6% for 2021 against +23% realised: the training targets then came from the 2020 fall.
- Model settings were fixed before this comparison and were not tuned on it. A later change (median or Huber loss, revenue growth unranked) needs its own pre-registered test.

## Point-in-time rules

| Item | Rule |
|---|---|
| Availability | A filing counts from its first session at or before whose 15:30 IST close it was public. |
| Basis | One basis per company (`factor_weights.pick_basis`); one filing per (company, period), the last filed. |
| Late revisions | A row that becomes public after a later period is already public is dropped from the as-of join. |
| Staleness | Quarterly TTM older than 270 days, OCF or equity older than 300 days: blank. |
| TTM OCF | Year-to-date value. Duration is `period_end - fy_start`: FY 350-380 days (direct), H1 170-195 days (`H1_t + FY_{t-1} - H1_{t-1}`, prior periods matched within 7 days). Public when the last input is. A filed 0 counts as missing. |
| Equity | `Equity`, else `EquityAttributableToOwnersOfParent`, else `ShareholdersFunds`; 0 counts as missing. |
| `roe`, `ocf_to_pat` | `roe` needs equity > 0. `ocf_to_pat` uses PAT of the same period as the OCF, needs PAT > 0, and waits until that PAT is public. |
| `mcap` | Filed capital / face value x close. Blank (with `shares`) when not positive, above Rs 30 lakh crore, or below the 20-day average traded value. |

Why the duration is not read from `period_start`: many FY and H1 cash flow contexts carry the quarter's start date or none. Median |OCF| / year-to-date revenue is 0.11-0.13 (FY) and 0.12-0.15 (H1) for all three taggings, so all hold year-to-date values.

## Universe, returns, price factors

As `factor_weights` (T-118): 60-day median traded value >= Rs 1 crore, >= 250 sessions; `ret_ex_h` is `tr_close` return minus NIFTY 500 TRI over 126 / 252 / 504 sessions; `known_h` is the session that return became known. `adv_20d` is the mean traded value of the last 20 sessions traded. `op_margin*` is blank for financial-sector names.

## Forward targets

- `fwd_1y_rev`, `fwd_1y_pat`: TTM at the period end 330-400 days (nearest 365) after the row's TTM period end.
- `fwd_1y_ocf`: the same window measured from the row's **OCF** period end, because OCF exists only at half-year ends.
- `fwd_1y_known_date`: the latest availability among the targets present on the row. It is a session date. A TTM's availability includes the prior-year quarters used for its YoY, so it can be later than strictly needed, never earlier.
- A target already public on the row's date is blanked.

## Estimates

- `est_*_naive` = trailing value. `est_pat_trend` = `ttm_pat + (ttm_pat - ttm_pat_prev)`.
- `est_*_1y`: ridge (alpha 10, intercept free), refitted at every month-end from 2021-01 on rows with `fwd_1y_known_date <= t`.
  - Target: revenue growth; PAT and OCF change divided by revenue. Clipped at the training 2% and 98% quantiles. Revenue below Rs 1 crore is not modelled.
  - Features: within-date ranks (plus missing flags) of revenue growth, PAT change, latest-quarter PAT growth, margin, margin against sector, own 5-year margin and PAT percentiles, size, ROE, OCF/PAT, OCF margin, accruals; plus sector median growth and margin and market median growth.
  - Needs 500 training rows. Revenue and PAT start 2021-01 (1,221 to 1,268 rows then), OCF 2022-05.
- `fwd_pe_1y` = log(mcap / est PAT), est > 0 only. `fwd_ey_1y`, `fwd_ocf_yield_1y` keep the sign. `implied_pat_growth` = est PAT / TTM PAT - 1, TTM PAT > 0 only. `fwd_vs_ttm_ey_spread` = `fwd_ey_1y - earnings_yield`.

## Build of 6 Dec 2026

99,284 rows, 2,307 companies, 95 month-ends (2019-01-31 to 2026-11-30). 70 s, peak RAM 2.97 GB, 24,988,077 bytes written (the Parquet file; the summary JSON is a few KB more). Training rows with a target newer than the fit date: 0. Rows whose target date is not after the row date: 0.

Share of rows filled, by year:

| Year | Rows | ttm_rev | ttm_ocf | equity | roe | fwd PAT | fwd OCF | est PAT | est OCF | fwd P/E |
|---|---|---|---|---|---|---|---|---|---|---|
| 2019 | 6,204 | .11 | 0 | 0 | 0 | .10 | 0 | 0 | 0 | 0 |
| 2020 | 7,439 | .77 | 0 | 0 | 0 | .79 | 0 | 0 | 0 | 0 |
| 2021 | 11,421 | .90 | .60 | 0 | 0 | .74 | .59 | .86 | 0 | .73 |
| 2022 | 12,039 | .83 | .85 | .17 | .13 | .71 | .82 | .81 | .52 | .67 |
| 2023 | 13,513 | .80 | .89 | .89 | .77 | .87 | .89 | .78 | .78 | .74 |
| 2024 | 17,038 | .88 | .88 | .88 | .85 | .86 | .87 | .86 | .86 | .81 |
| 2025 | 16,124 | .90 | .91 | .91 | .85 | .85 | .89 | .87 | .88 | .81 |
| 2026 | 15,506 | .89 | .91 | .90 | .84 | .05 | .29 | .86 | .87 | .82 |

| Measure | Rows | p01 | p25 | median | p75 | p99 | Negative |
|---|---|---|---|---|---|---|---|
| `ttm_ocf` (Rs crore) | 73,031 | -11,350 | 25 | 149 | 564 | 34,700 | 18.6% |
| `equity` (Rs crore) | 57,770 | -223 | 597 | 1,371 | 3,961 | 94,050 | 1.3% |
| `roe` | 53,146 | -0.31 | 0.067 | 0.123 | 0.183 | 0.73 | 7.8% |
| `ocf_to_pat` | 59,935 | -8.5 | 0.47 | 1.05 | 1.71 | 17.2 | 15.9% |
| `ocf_yield` | 70,802 | -0.46 | 0.008 | 0.031 | 0.071 | 0.65 | 18.3% |

Blanked: stale quarterly TTM 703 rows, OCF 2,686, equity 491; implausible market cap 587. Filings: 110,547 read, 1,446 without a mapped ISIN, 323 with no known time (dropped).

## Annual-report equity check (not used to fill)

`ar_facts` items "total equity" / "net worth" / "shareholders funds" against XBRL equity: 2,567 company-years held by both, 70.6% have an AR value within 1%. This is loose (any AR value for that year may match; AR units are free text). 41,514 panel rows lack XBRL equity; for 25,798 of them the company had an earlier AR equity fact. Filling needs period and unit parsing first. A separate line-by-line audit of the same two sources is at `D:/RealityEngine/t260/ocf_equity_audit.md` (not produced by this module).

## Defects found outside this module (not fixed here)

1. **`factor_weights.quarter_facts` and `promoter_history` use the IST calendar date, not the session.** A filing after 15:30 counts at that day's close. This module shifts timestamps before calling them. Other callers keep the lookahead.
2. **`truth_2026-12-05.symbol_isin_history` is truncated**: it starts 2024-07-01 and most NSE windows start 2026-11 (HDFCAMC: 2026-11-11; the 2026-11-04 snapshot has 2019-01-01). `factor_weights.build_ownership` returns no insider rows on it. This module also reads `nse_symbol_isin`. Other users: `factor_deep.py`, `factor_store91.py`, `factor_weights.py`, `pilot/build_t1.py` call it; `flow_signals.py` reads the table directly. Their results on this snapshot were not checked.

## Known limits (v2)

- Share count is the filed one, cleaned and split/bonus-adjusted (v2 section). Splits missing from `adj_factor` (kind `inferred`, rights) are not applied.
- Not point in time: the choice of basis (uses the company's whole filing history), sector labels (current, 76% of rows), ISIN and entity mapping.
- The last filing per period is used, so a revised quarter appears only from its revision date.
- `insider_net_to_mcap` is filled on 19.7% of rows (blank = no insider trade in 91 days, or none mapped); the source's latest intimation date is 2026-05-02. **Defect (found 8 Dec):** `load_insider` reads only `nse_insider`. NSE moved to XBRL filings, which the snapshot holds in `nse_pit_filings` / `nse_pit_xbrl_facts` (to 2026-12-04). The column is therefore 5% filled in June 2026, 5 rows in July and empty from August, and the `t262_*` books that weight it run without it, with no error.
- Equity before late 2022 is almost absent from XBRL; v2 fills 1,904 company-years from annual reports, served only until 300 days after the FY end (13,031 stale equity rows blanked).
- `ocf_to_pat` and `ocf_yield` still include banks and NBFCs; filter on `is_financial`.
