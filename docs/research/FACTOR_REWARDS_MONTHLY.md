# Factor rewards, monthly (T-211)

One section per month-end: the factors the trailing IC window rewarded at that date, the 70% statistical mode, and what changed since the previous month-end. Newest section last.
Thresholds, windows and split definitions are in `docs/research/T-207_factor_rewards.md`; each section is generated, never hand-edited.
Read these as a description of what paid, not a selector: in T-207's walk-forward, choosing factors by their trailing reward (DYNAMIC) was ahead of the fixed equal-weight score at 12m without significance (t 1.5) and lost to it at 24m (2026-11-30 run: 24m DYNAMIC IC -0.052 vs EQUAL +0.013 over 9 months).

```bash
python -m reality_engine.scripts.build_truth_snapshot --date <today>   # full, never --prices-only
python -m reality_engine.research.factor_rewards --snapshot <truth_today.duckdb> --end <month-end> --rebuild-panel --out D:/RealityEngine/factor_monthly/<YYYY-MM>/t207
python -m reality_engine.research.factor_rewards_monthly --run-dir D:/RealityEngine/factor_monthly/<YYYY-MM>/t207 --snapshot <truth_today.duckdb>
```

## Month-end 2026-10-30 (run 2026-12-05, snapshot truth_2026-12-05.duckdb)

Main window 24 months of realised ICs. Rewarded = |Newey-West t| >= 2 and the mean IC's sign in >= 60% of IC months; fewer than 12 known months is not rated. Rules: `docs/research/T-207_factor_rewards.md`.

### 6m

| Factor | Sign | Mean IC | NW t | IC months | Sign share | Rewarded share (sign) | Rated months | Stable 70 |
|---|---|---|---|---|---|---|---|---|
| log market cap | + | +0.106 | +2.1 | 23 | 69.6% | 21.2% | 52 | no |
| TTM operating margin percentile, own 5 years | + | +0.066 | +3.2 | 23 | 91.3% | 93.2% | 44 | yes |
| TTM PAT percentile, own 5 years | + | +0.061 | +4.1 | 23 | 87.0% | 68.2% | 44 | no |
| TTM operating margin | + | +0.051 | +2.3 | 23 | 69.6% | 13.5% | 52 | no |
| TTM revenue YoY | + | +0.050 | +3.1 | 23 | 87.0% | 30.8% | 52 | no |
| 12-1 month momentum | + | +0.045 | +2.1 | 23 | 78.3% | 51.9% | 52 | no |
| TTM earnings yield | + | +0.037 | +3.2 | 23 | 73.9% | 86.5% | 52 | yes |
| latest-quarter PAT YoY | + | +0.030 | +3.5 | 23 | 78.3% | 51.9% | 52 | no |
| log P/E change, 12 months | + | +0.013 | +2.2 | 23 | 69.6% | 46.2% | 52 | no |
| log P/E change, 3 months | - | -0.032 | -2.6 | 23 | 69.6% | 30.8% | 52 | no |
| 12-month volatility | - | -0.114 | -2.1 | 23 | 78.3% | 19.2% | 52 | no |

Rated 34 factors, rewarded 11, not rated 0.

### 12m

| Factor | Sign | Mean IC | NW t | IC months | Sign share | Rewarded share (sign) | Rated months | Stable 70 |
|---|---|---|---|---|---|---|---|---|
| log market cap | + | +0.163 | +5.7 | 24 | 100.0% | 19.6% | 46 | no |
| TTM operating margin percentile, own 5 years | + | +0.076 | +3.7 | 24 | 100.0% | 100.0% | 38 | yes |
| TTM PAT percentile, own 5 years | + | +0.072 | +4.7 | 24 | 95.8% | 94.7% | 38 | yes |
| TTM operating margin | + | +0.065 | +7.2 | 24 | 87.5% | 8.7% | 46 | no |
| TTM revenue YoY | + | +0.061 | +6.0 | 24 | 83.3% | 13.0% | 46 | no |
| 12-1 month momentum | + | +0.054 | +2.4 | 24 | 79.2% | 30.4% | 46 | no |
| sector median log P/E change, 12 months | + | +0.053 | +2.1 | 24 | 79.2% | 19.6% | 46 | no |
| TTM earnings yield | + | +0.053 | +5.6 | 24 | 95.8% | 100.0% | 46 | yes |
| PAT growth top tercile x margin percentile > 80% | + | +0.048 | +6.2 | 24 | 91.7% | 39.5% | 38 | no |
| latest-quarter PAT YoY | + | +0.040 | +9.5 | 24 | 91.7% | 50.0% | 46 | no |
| log P/S change, 6 months | + | +0.035 | +2.1 | 24 | 62.5% | 32.6% | 46 | no |
| TTM PAT YoY | + | +0.029 | +2.9 | 24 | 75.0% | 58.7% | 46 | no |
| promoter % change, 4 quarters (pp) | + | +0.027 | +4.4 | 24 | 83.3% | 100.0% | 29 | yes |
| 12m price move from sales growth (share) | + | +0.024 | +5.7 | 24 | 75.0% | 50.0% | 46 | no |
| log P/S change, 3 months | + | +0.024 | +3.2 | 24 | 62.5% | 71.7% | 46 | yes |
| log P/E (positive TTM PAT only) | - | -0.026 | -3.1 | 24 | 79.2% | 89.1% | 46 | yes |
| 12m price move from P/S re-rating (share) | - | -0.026 | -4.7 | 24 | 79.2% | 50.0% | 46 | no |
| 1-month reversal | - | -0.043 | -7.1 | 24 | 70.8% | 95.7% | 46 | yes |
| 12-month volatility | - | -0.153 | -4.7 | 24 | 87.5% | 13.0% | 46 | no |

Rated 34 factors, rewarded 19, not rated 0.

### 24m

| Factor | Sign | Mean IC | NW t | IC months | Sign share | Rewarded share (sign) | Rated months | Stable 70 |
|---|---|---|---|---|---|---|---|---|
| log P/S change, 12 months | + | +0.115 | +5.0 | 24 | 95.8% | 29.4% | 34 | no |
| log market cap | + | +0.109 | +2.7 | 24 | 79.2% | 8.8% | 34 | no |
| TTM earnings yield | + | +0.095 | +9.0 | 24 | 100.0% | 100.0% | 34 | yes |
| log P/S change, 6 months | + | +0.095 | +3.7 | 24 | 87.5% | 44.1% | 34 | no |
| TTM operating margin percentile, own 5 years | + | +0.086 | +9.0 | 24 | 100.0% | 100.0% | 26 | yes |
| 12-1 month momentum | + | +0.082 | +5.9 | 24 | 83.3% | 11.8% | 34 | no |
| log P/S change, 3 months | + | +0.072 | +3.5 | 24 | 83.3% | 44.1% | 34 | no |
| PAT growth top tercile x margin percentile > 80% | + | +0.070 | +5.9 | 24 | 87.5% | 34.6% | 26 | no |
| TTM PAT percentile, own 5 years | + | +0.069 | +5.6 | 24 | 95.8% | 100.0% | 26 | yes |
| sector median log P/S change, 36 months | + | +0.065 | +13.3 | 24 | 87.5% | 100.0% | 13 | yes |
| TTM PAT YoY | + | +0.056 | +4.6 | 24 | 95.8% | 17.6% | 34 | no |
| latest-quarter PAT YoY | + | +0.055 | +14.1 | 24 | 91.7% | 26.5% | 34 | no |
| log P/E change, 12 months | + | +0.055 | +6.3 | 24 | 91.7% | 14.7% | 34 | no |
| sector median log P/S change, 12 months | + | +0.052 | +7.4 | 24 | 75.0% | 100.0% | 34 | yes |
| promoter % change, 4 quarters (pp) | + | +0.047 | +2.5 | 24 | 87.5% | 100.0% | 17 | yes |
| log P/E change, 6 months | + | +0.046 | +5.2 | 24 | 83.3% | 20.6% | 34 | no |
| 12m price move from sales growth (share) | + | +0.045 | +11.5 | 24 | 87.5% | 23.5% | 34 | no |
| log P/E change, 3 months | + | +0.034 | +2.6 | 24 | 66.7% | 26.5% | 34 | no |
| TTM operating margin YoY change | + | +0.029 | +11.4 | 24 | 87.5% | 41.2% | 34 | no |
| sector median log P/E change, 12 months | + | +0.017 | +4.0 | 24 | 70.8% | 8.8% | 34 | no |
| delivery % 3-month mean | - | -0.021 | -3.7 | 24 | 75.0% | 55.9% | 34 | no |
| 12m price move from P/S re-rating (share) | - | -0.047 | -10.5 | 24 | 91.7% | 20.6% | 34 | no |
| 1-month reversal | - | -0.074 | -8.3 | 24 | 87.5% | 52.9% | 34 | no |
| log P/E (positive TTM PAT only) | - | -0.094 | -3.5 | 24 | 100.0% | 100.0% | 34 | yes |
| 12-month volatility | - | -0.096 | -2.6 | 24 | 79.2% | 70.6% | 34 | yes |

Rated 34 factors, rewarded 25, not rated 0.

### Statistical mode

| Horizon | Factor | Sign | Share | Rated months |
|---|---|---|---|---|
| 6m | TTM operating margin percentile, own 5 years | + | 93.2% | 44 |
| 6m | log P/E (positive TTM PAT only) | - | 88.5% | 52 |
| 6m | TTM earnings yield | + | 86.5% | 52 |
| 6m | promoter % change, 1 quarter (pp) | + | 72.5% | 40 |
| 12m | TTM earnings yield | + | 100.0% | 46 |
| 12m | TTM operating margin percentile, own 5 years | + | 100.0% | 38 |
| 12m | promoter % change, 4 quarters (pp) | + | 100.0% | 29 |
| 12m | 1-month reversal | - | 95.7% | 46 |
| 12m | TTM PAT percentile, own 5 years | + | 94.7% | 38 |
| 12m | promoter % change, 1 quarter (pp) | + | 91.2% | 34 |
| 12m | log P/E (positive TTM PAT only) | - | 89.1% | 46 |
| 12m | log P/S change, 3 months | + | 71.7% | 46 |
| 24m | TTM earnings yield | + | 100.0% | 34 |
| 24m | TTM operating margin percentile, own 5 years | + | 100.0% | 26 |
| 24m | TTM PAT percentile, own 5 years | + | 100.0% | 26 |
| 24m | log P/E (positive TTM PAT only) | - | 100.0% | 34 |
| 24m | promoter % change, 4 quarters (pp) | + | 100.0% | 17 |
| 24m | sector median log P/S change, 12 months | + | 100.0% | 34 |
| 24m | sector median log P/S change, 36 months | + | 100.0% | 13 |
| 24m | TTM finance cost / revenue | + | 94.1% | 34 |
| 24m | promoter % change, 1 quarter (pp) | + | 86.4% | 22 |
| 24m | PAT growth acceleration | + | 85.3% | 34 |
| 24m | log P/S minus sector median | - | 85.3% | 34 |
| 24m | log P/S (market cap / TTM sales) | - | 82.4% | 34 |
| 24m | TTM sales yield | + | 82.4% | 34 |
| 24m | TTM revenue YoY | - | 73.5% | 34 |
| 24m | 12-month volatility | - | 70.6% | 34 |

### Changes since 2026-09-30

**6m**: entering: none; leaving: TTM finance cost / revenue (-); flipping: none.
**12m**: no changes.
**24m**: entering: sector median log P/E change, 12 months (+); leaving: PAT growth acceleration (+); flipping: none.

| Group | Horizon | Factor | Change | From -> to |
|---|---|---|---|---|
| Automobile And Auto Components | 6m | delivery % 3-month mean | leave | + -> 0 |
| Automobile And Auto Components | 6m | log P/E (positive TTM PAT only) | leave | - -> 0 |
| Automobile And Auto Components | 12m | TTM operating margin percentile, own 5 years | leave | + -> 0 |
| Automobile And Auto Components | 12m | TTM revenue YoY | leave | + -> 0 |
| Automobile And Auto Components | 24m | delivery % 3-month mean | leave | - -> 0 |
| Automobile And Auto Components | 24m | latest-quarter PAT YoY | enter | 0 -> - |
| Capital Goods | 6m | TTM PAT percentile, own 5 years | leave | + -> 0 |
| Capital Goods | 12m | PAT growth acceleration | leave | + -> 0 |
| Capital Goods | 12m | promoter % change, 4 quarters (pp) | leave | + -> 0 |
| Capital Goods | 12m | log P/S (market cap / TTM sales) | enter | 0 -> + |
| Capital Goods | 12m | log P/S minus sector median | enter | 0 -> + |
| Capital Goods | 12m | TTM sales yield | enter | 0 -> - |
| Capital Goods | 24m | log P/E change, 3 months | leave | + -> 0 |
| Capital Goods | 24m | promoter % change, 1 quarter (pp) | leave | + -> 0 |
| Capital Goods | 24m | TTM PAT YoY | enter | 0 -> + |
| Capital Goods | 24m | 12-month volatility | leave | + -> 0 |
| Chemicals | 24m | TTM PAT percentile, own 5 years | enter | 0 -> + |
| Chemicals | 24m | PAT growth top tercile x margin percentile > 80% | enter | 0 -> + |
| Chemicals | 24m | promoter % change, 1 quarter (pp) | leave | + -> 0 |
| Construction | 6m | TTM finance cost / revenue | enter | 0 -> - |
| Construction | 6m | log P/E change, 3 months | enter | 0 -> - |
| Construction | 6m | log market cap | enter | 0 -> + |
| Consumer Durables | 6m | TTM operating margin | enter | 0 -> + |
| Consumer Durables | 12m | latest-quarter PAT YoY | enter | 0 -> + |
| Consumer Durables | 24m | log P/E change, 3 months | leave | + -> 0 |
| Consumer Services | 6m | 12-1 month momentum | enter | 0 -> + |
| Consumer Services | 6m | log P/S change, 3 months | enter | 0 -> - |
| Consumer Services | 6m | log market cap | leave | + -> 0 |
| Consumer Services | 6m | TTM revenue YoY | enter | 0 -> + |
| Consumer Services | 24m | TTM finance cost / revenue | leave | - -> 0 |
| Fast Moving Consumer Goods | 6m | log P/E change, 3 months | enter | 0 -> - |
| Fast Moving Consumer Goods | 12m | TTM operating margin percentile, own 5 years | enter | 0 -> - |
| Fast Moving Consumer Goods | 12m | promoter % change, 1 quarter (pp) | enter | 0 -> + |
| Fast Moving Consumer Goods | 12m | log P/S change, 3 months | leave | + -> 0 |
| Fast Moving Consumer Goods | 12m | 1-month reversal | enter | 0 -> - |
| Fast Moving Consumer Goods | 12m | 12-month volatility | leave | - -> 0 |
| Fast Moving Consumer Goods | 24m | 12m price move from sales growth (share) | leave | - -> 0 |
| Financial Services | 6m | delivery % 3-month mean | leave | + -> 0 |
| Financial Services | 6m | log P/E change, 12 months | leave | - -> 0 |
| Financial Services | 6m | promoter % change, 4 quarters (pp) | enter | 0 -> - |
Showing 40 of 91 changes in these splits.

## Month-end 2026-11-30 (run 2026-12-05, snapshot truth_2026-12-05.duckdb)

Main window 24 months of realised ICs. Rewarded = |Newey-West t| >= 2 and the mean IC's sign in >= 60% of IC months; fewer than 12 known months is not rated. Rules: `docs/research/T-207_factor_rewards.md`.

### 6m

| Factor | Sign | Mean IC | NW t | IC months | Sign share | Rewarded share (sign) | Rated months | Stable 70 |
|---|---|---|---|---|---|---|---|---|
| log market cap | + | +0.106 | +2.1 | 23 | 69.6% | 22.6% | 53 | no |
| TTM operating margin percentile, own 5 years | + | +0.066 | +3.2 | 23 | 91.3% | 93.3% | 45 | yes |
| TTM PAT percentile, own 5 years | + | +0.061 | +4.1 | 23 | 87.0% | 68.9% | 45 | no |
| TTM operating margin | + | +0.051 | +2.3 | 23 | 69.6% | 15.1% | 53 | no |
| TTM revenue YoY | + | +0.050 | +3.1 | 23 | 87.0% | 32.1% | 53 | no |
| 12-1 month momentum | + | +0.045 | +2.1 | 23 | 78.3% | 52.8% | 53 | no |
| TTM earnings yield | + | +0.037 | +3.2 | 23 | 73.9% | 86.8% | 53 | yes |
| latest-quarter PAT YoY | + | +0.030 | +3.5 | 23 | 78.3% | 52.8% | 53 | no |
| log P/E change, 12 months | + | +0.013 | +2.2 | 23 | 69.6% | 47.2% | 53 | no |
| log P/E change, 3 months | - | -0.032 | -2.6 | 23 | 69.6% | 32.1% | 53 | no |
| 12-month volatility | - | -0.114 | -2.1 | 23 | 78.3% | 20.8% | 53 | no |

Rated 34 factors, rewarded 11, not rated 0.

### 12m

| Factor | Sign | Mean IC | NW t | IC months | Sign share | Rewarded share (sign) | Rated months | Stable 70 |
|---|---|---|---|---|---|---|---|---|
| log market cap | + | +0.166 | +6.0 | 23 | 100.0% | 21.3% | 47 | no |
| TTM operating margin percentile, own 5 years | + | +0.078 | +3.8 | 23 | 100.0% | 100.0% | 39 | yes |
| TTM PAT percentile, own 5 years | + | +0.073 | +4.8 | 23 | 95.7% | 94.9% | 39 | yes |
| TTM operating margin | + | +0.068 | +9.1 | 23 | 91.3% | 10.6% | 47 | no |
| TTM revenue YoY | + | +0.063 | +5.9 | 23 | 87.0% | 14.9% | 47 | no |
| sector median log P/E change, 12 months | + | +0.055 | +2.1 | 23 | 78.3% | 21.3% | 47 | no |
| TTM earnings yield | + | +0.053 | +5.5 | 23 | 95.7% | 100.0% | 47 | yes |
| 12-1 month momentum | + | +0.049 | +2.4 | 23 | 78.3% | 31.9% | 47 | no |
| PAT growth top tercile x margin percentile > 80% | + | +0.046 | +6.9 | 23 | 91.3% | 41.0% | 39 | no |
| log P/S minus sector median | + | +0.042 | +2.1 | 23 | 65.2% | 2.1% | 47 | no |
| latest-quarter PAT YoY | + | +0.041 | +8.4 | 23 | 91.3% | 51.1% | 47 | no |
| TTM PAT YoY | + | +0.028 | +2.6 | 23 | 73.9% | 59.6% | 47 | no |
| promoter % change, 4 quarters (pp) | + | +0.026 | +4.3 | 23 | 82.6% | 100.0% | 30 | yes |
| 12m price move from sales growth (share) | + | +0.023 | +4.8 | 23 | 73.9% | 51.1% | 47 | no |
| log P/S change, 3 months | + | +0.023 | +3.0 | 23 | 60.9% | 72.3% | 47 | yes |
| TTM finance cost / revenue | - | -0.022 | -2.4 | 23 | 87.0% | 2.1% | 47 | no |
| sector median log P/S change, 12 months | - | -0.023 | -2.6 | 23 | 60.9% | 2.1% | 47 | no |
| log P/E (positive TTM PAT only) | - | -0.024 | -2.6 | 23 | 78.3% | 89.4% | 47 | yes |
| 12m price move from P/S re-rating (share) | - | -0.025 | -4.3 | 23 | 78.3% | 51.1% | 47 | no |
| 1-month reversal | - | -0.041 | -7.0 | 23 | 69.6% | 95.7% | 47 | yes |
| 12-month volatility | - | -0.160 | -5.4 | 23 | 91.3% | 14.9% | 47 | no |

Rated 34 factors, rewarded 21, not rated 0.

### 24m

| Factor | Sign | Mean IC | NW t | IC months | Sign share | Rewarded share (sign) | Rated months | Stable 70 |
|---|---|---|---|---|---|---|---|---|
| log market cap | + | +0.120 | +3.2 | 24 | 83.3% | 11.4% | 35 | no |
| log P/S change, 12 months | + | +0.114 | +4.1 | 24 | 91.7% | 31.4% | 35 | no |
| TTM earnings yield | + | +0.093 | +9.3 | 24 | 100.0% | 100.0% | 35 | yes |
| log P/S change, 6 months | + | +0.092 | +3.3 | 24 | 87.5% | 45.7% | 35 | no |
| TTM operating margin percentile, own 5 years | + | +0.090 | +12.6 | 24 | 100.0% | 100.0% | 27 | yes |
| 12-1 month momentum | + | +0.085 | +6.6 | 24 | 87.5% | 14.3% | 35 | no |
| TTM PAT percentile, own 5 years | + | +0.075 | +8.4 | 24 | 100.0% | 100.0% | 27 | yes |
| PAT growth top tercile x margin percentile > 80% | + | +0.075 | +8.1 | 24 | 91.7% | 37.0% | 27 | no |
| log P/S change, 3 months | + | +0.072 | +3.3 | 24 | 83.3% | 45.7% | 35 | no |
| sector median log P/S change, 36 months | + | +0.063 | +13.0 | 24 | 87.5% | 100.0% | 14 | yes |
| TTM PAT YoY | + | +0.059 | +5.8 | 24 | 100.0% | 20.0% | 35 | no |
| log P/E change, 12 months | + | +0.057 | +5.5 | 24 | 95.8% | 17.1% | 35 | no |
| latest-quarter PAT YoY | + | +0.055 | +12.8 | 24 | 91.7% | 28.6% | 35 | no |
| 12m price move from sales growth (share) | + | +0.048 | +8.8 | 24 | 87.5% | 25.7% | 35 | no |
| sector median log P/S change, 12 months | + | +0.045 | +8.9 | 24 | 70.8% | 100.0% | 35 | yes |
| log P/E change, 6 months | + | +0.044 | +5.2 | 24 | 83.3% | 22.9% | 35 | no |
| promoter % change, 4 quarters (pp) | + | +0.044 | +2.4 | 24 | 87.5% | 100.0% | 18 | yes |
| TTM operating margin | + | +0.041 | +2.2 | 24 | 75.0% | 2.9% | 35 | no |
| log P/E change, 3 months | + | +0.036 | +2.7 | 24 | 66.7% | 28.6% | 35 | no |
| TTM operating margin YoY change | + | +0.031 | +18.6 | 24 | 91.7% | 42.9% | 35 | no |
| sector median log P/E change, 12 months | + | +0.021 | +3.6 | 24 | 75.0% | 11.4% | 35 | no |
| delivery % 3-month mean | - | -0.024 | -3.8 | 24 | 79.2% | 57.1% | 35 | no |
| sector median log P/E change, 36 months | - | -0.033 | -3.5 | 24 | 79.2% | 7.1% | 14 | no |
| 12m price move from P/S re-rating (share) | - | -0.051 | -8.7 | 24 | 91.7% | 22.9% | 35 | no |
| 1-month reversal | - | -0.070 | -9.4 | 24 | 87.5% | 54.3% | 35 | no |
| log P/E (positive TTM PAT only) | - | -0.088 | -3.4 | 24 | 100.0% | 100.0% | 35 | yes |
| 12-month volatility | - | -0.104 | -2.8 | 24 | 79.2% | 71.4% | 35 | yes |

Rated 34 factors, rewarded 27, not rated 0.

### Statistical mode

| Horizon | Factor | Sign | Share | Rated months |
|---|---|---|---|---|
| 6m | TTM operating margin percentile, own 5 years | + | 93.3% | 45 |
| 6m | TTM earnings yield | + | 86.8% | 53 |
| 6m | log P/E (positive TTM PAT only) | - | 86.8% | 53 |
| 6m | promoter % change, 1 quarter (pp) | + | 70.7% | 41 |
| 12m | TTM earnings yield | + | 100.0% | 47 |
| 12m | TTM operating margin percentile, own 5 years | + | 100.0% | 39 |
| 12m | promoter % change, 4 quarters (pp) | + | 100.0% | 30 |
| 12m | 1-month reversal | - | 95.7% | 47 |
| 12m | TTM PAT percentile, own 5 years | + | 94.9% | 39 |
| 12m | log P/E (positive TTM PAT only) | - | 89.4% | 47 |
| 12m | promoter % change, 1 quarter (pp) | + | 88.6% | 35 |
| 12m | log P/S change, 3 months | + | 72.3% | 47 |
| 24m | TTM earnings yield | + | 100.0% | 35 |
| 24m | TTM operating margin percentile, own 5 years | + | 100.0% | 27 |
| 24m | TTM PAT percentile, own 5 years | + | 100.0% | 27 |
| 24m | log P/E (positive TTM PAT only) | - | 100.0% | 35 |
| 24m | promoter % change, 4 quarters (pp) | + | 100.0% | 18 |
| 24m | sector median log P/S change, 12 months | + | 100.0% | 35 |
| 24m | sector median log P/S change, 36 months | + | 100.0% | 14 |
| 24m | TTM finance cost / revenue | + | 91.4% | 35 |
| 24m | PAT growth acceleration | + | 82.9% | 35 |
| 24m | log P/S minus sector median | - | 82.9% | 35 |
| 24m | promoter % change, 1 quarter (pp) | + | 82.6% | 23 |
| 24m | log P/S (market cap / TTM sales) | - | 80.0% | 35 |
| 24m | TTM sales yield | + | 80.0% | 35 |
| 24m | TTM revenue YoY | - | 71.4% | 35 |
| 24m | 12-month volatility | - | 71.4% | 35 |

### Changes since 2026-10-30

**6m**: no changes.
**12m**: entering: TTM finance cost / revenue (-), log P/S minus sector median (+), sector median log P/S change, 12 months (-); leaving: log P/S change, 6 months (+); flipping: none.
**24m**: entering: TTM operating margin (+), sector median log P/E change, 36 months (-); leaving: none; flipping: none.

| Group | Horizon | Factor | Change | From -> to |
|---|---|---|---|---|
| Capital Goods | 24m | TTM operating margin percentile, own 5 years | leave | + -> 0 |
| Capital Goods | 24m | log P/E change, 6 months | leave | + -> 0 |
| Capital Goods | 24m | promoter % change, 1 quarter (pp) | enter | 0 -> + |
| Capital Goods | 24m | 12m price move from P/S re-rating (share) | leave | + -> 0 |
| Chemicals | 12m | TTM operating margin | enter | 0 -> + |
| Chemicals | 24m | TTM PAT percentile, own 5 years | leave | + -> 0 |
| Construction | 24m | latest-quarter PAT YoY | leave | + -> 0 |
| Consumer Durables | 24m | log P/S (market cap / TTM sales) | leave | - -> 0 |
| Consumer Durables | 24m | log P/S minus sector median | leave | - -> 0 |
| Consumer Durables | 24m | TTM sales yield | leave | + -> 0 |
| Consumer Services | 12m | latest-quarter PAT YoY | leave | + -> 0 |
| Fast Moving Consumer Goods | 24m | TTM operating margin percentile, own 5 years | enter | 0 -> - |
| Fast Moving Consumer Goods | 24m | TTM PAT percentile, own 5 years | leave | - -> 0 |
| Financial Services | 12m | TTM revenue YoY | enter | 0 -> + |
| Healthcare | 12m | promoter % change, 4 quarters (pp) | leave | - -> 0 |
| Healthcare | 24m | TTM operating margin | enter | 0 -> + |
| Healthcare | 24m | log P/E (positive TTM PAT only) | enter | 0 -> + |
| Healthcare | 24m | log P/S change, 6 months | leave | + -> 0 |
| Healthcare | 24m | TTM PAT YoY | enter | 0 -> + |
| Information Technology | 24m | promoter % change, 4 quarters (pp) | enter | 0 -> + |
| Information Technology | 24m | log P/S change, 3 months | enter | 0 -> + |
| Other (merged) | 12m | TTM operating margin YoY change | enter | 0 -> + |
| Other (merged) | 12m | promoter % change, 4 quarters (pp) | enter | 0 -> - |
| Other (merged) | 12m | TTM revenue YoY | enter | 0 -> + |
| Services | 12m | delivery % 3-month mean | leave | - -> 0 |
| Textiles | 24m | 1-month reversal | leave | - -> 0 |
| large | 12m | log P/S change, 12 months | enter | 0 -> - |
| large | 24m | delivery % 3-month mean | leave | + -> 0 |
| large | 24m | TTM operating margin | enter | 0 -> + |
| large | 24m | log P/S change, 6 months | leave | + -> 0 |
| large | 24m | sector median log P/E change, 36 months | enter | 0 -> - |
| mid | 12m | log P/E (positive TTM PAT only) | leave | - -> 0 |
| mid | 24m | PAT growth acceleration | leave | + -> 0 |
| small | 12m | 1-month reversal | leave | - -> 0 |
| small | 24m | TTM finance cost / revenue | leave | + -> 0 |
| small | 24m | log P/S change, 12 months | leave | + -> 0 |
| small | 24m | sector median log P/E change, 36 months | leave | + -> 0 |
| above_up | 12m | sector median log P/S change, 12 months | enter | 0 -> - |
| above_up | 24m | TTM operating margin | enter | 0 -> + |
| above_up | 24m | sector median log P/E change, 36 months | enter | 0 -> - |
