# T-260: point-in-time 1-year forward fundamentals store

Module `reality_engine/research/forward_fundamentals_store.py`, tests `reality_engine/tests/test_forward_fundamentals_store.py`.

```
python -m reality_engine.research.forward_fundamentals_store --out D:/RealityEngine/t260
```

Input: `truth_2026-12-05.duckdb`, read-only. Output: `forward_panel.parquet` (57 columns, one row per company per month-end, sorted by date then company) and `store_summary.json`. Money is in rupees.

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

## Known limits

- Share count is the filed one. 996 rows have a split, bonus or consolidation between the period end and the row date: their `mcap` and every yield on it can be wrong by the split factor.
- Not point in time: the choice of basis (uses the company's whole filing history), sector labels (current, 76% of rows), ISIN and entity mapping.
- The last filing per period is used, so a revised quarter appears only from its revision date.
- `insider_net_to_mcap` is filled on 19.7% of rows (blank = no insider trade in 91 days, or none mapped); the source's latest intimation date is 2026-05-02.
- Equity before late 2022 is almost absent from XBRL, so `roe` starts there.
- `ocf_to_pat` and `ocf_yield` include banks and NBFCs, where OCF has a different meaning.
