# Multiple-testing control for the W3 factor loop (10 Dec 2026)

Shivam's ruling (9 Dec, OBJECTIVE section 7 item 5): apply Benjamini-Hochberg (BH) per information family (about 11), with variants nested inside each family; confirm with the blind 2026 run and a 2019-2020 stress window; keep reporting the strict all-trials test beside it.

## Method (`reality_engine/research/family_multiple_testing.py`)
- Families are information sources: insider, forecast (W2 forecaster), growth/PEAD, value, momentum, quality, flows/ownership, size/volatility controls, events (order wins, fund raises, capex; classifier not certified), and combinations of families. Random baselines are excluded.
- A trial's p-value is the ledger's one-sided Newey-West p for the daily excess return over the strongest index in the prove window.
- Inside a family, variants are nested: the best variant's p is adjusted for the family's number of variants (Sidak: 1 - (1 - p_min)^n). BH at 5% is then applied across the 10 families. The strict test (best p over all 120 prove-window trials, Bonferroni) is printed beside it.

## Result (120 trials with a prove-window ledger row, 10 Dec 2026)
| Family | Variants | Best p | Family p (Sidak) | BH q | Best trial |
|---|---|---|---|---|---|
| forecast | 13 | 0.032 | 0.345 | 1.00 | W3-0101 |
| events (provisional) | 6 | 0.086 | 0.416 | 1.00 | W3-0117 |
| value | 6 | 0.184 | 0.704 | 1.00 | W3-0009 |
| flows/ownership | 2 | 0.486 | 0.736 | 1.00 | W3-0020 |
| combinations | 12 | 0.110 | 0.753 | 1.00 | W3-0123 |
| quality | 4 | 0.312 | 0.776 | 1.00 | W3-0019 |
| growth/PEAD | 22 | 0.089 | 0.872 | 1.00 | W3-0013 |
| momentum | 4 | 0.461 | 0.916 | 1.00 | W3-0026 |
| insider | 43 | 0.091 | 0.983 | 1.00 | W3-0058 |
| size/vol controls | 4 | 0.940 | 1.000 | 1.00 | W3-0023 |

Strict all-trials: best p 0.032 (W3-0101), Bonferroni p 1.0. The locked candidate W3-0115 has p 0.20, global BH q 1.0 and deflated Sharpe 0.05 (574 specs counted at the time).

## Reading
- No family passes, with or without nesting. The first family would need an adjusted p below 0.005. A book that beats the strongest index by 5 to 10 points of CAGR still has a daily-excess t-statistic near 1 to 2 over five years, because the tracking error against that index is large; no amount of nesting changes that. The test therefore cannot confirm any edge of this size from the 2021-2025 sample.
- That is a statement about statistical power, not evidence for or against the edge. The honest evidence for v1 is the set of confirmations that do not reuse the selection sample: (1) the blind 2026 run, once, after the lock; (2) the 2019-2020 stress window (W3-0077 stress run: +17.7%, Sharpe 0.95, drawdown -16.2%, against indices at +19.6% to +42.6% with drawdowns of -38% to -45%: the book protects capital in the crash and lags the rebound, 0 of 5 beaten on return); (3) rolling start dates (all 36-month windows beat all five indices; 24-month windows starting 2022-07, 2022-10 and 2023-01 beat 1 to 2 of 5); (4) the 2010-2018 extension Shivam allowed once the W4 backfill of older fundamentals, insider and delivery data lands.
- v1 therefore does **not** meet acceptance item 4 of OBJECTIVE section 2 on the strict or the family-wise statistic. It is reported as FAIL there, and it is judged on returns, risk, the stress and rolling evidence and the blind 2026 result.
