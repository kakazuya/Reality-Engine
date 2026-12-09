# Decisive information and the 2%-of-volume rule (Shivam's ruling of 9 Dec 2026, OBJECTIVE section 7 item 2)

**Ruling.** A position is built at most 2% of a day's traded value per session by default. When the information is decisive (a policy change, a company pivot, a large new order; his example: API makers such as Divi's and Laurus in COVID) the engine may buy the whole position at once. The engine sets the criterion itself, statistically; every break is logged with its reason.

**What was done.** A family of candidate criteria was tested as an event study by `reality_engine/research/decisive_trigger_study.py` (snapshot `truth_2026-12-08`, read-only): for each trigger and month-end, the forward return of the triggered names from the next session's close over 5, 20 and 60 sessions, minus the equal-weight mean of all eligible names (ADV20 >= Rs 50 lakh, price >= Rs 10) on that date, split 2021-23 and 2024-25. Triggers (each defined statistically, not by hand): the W2 forecaster's one-month change in predicted 4-quarter revenue growth divided by the robust (MAD) historic forecast error known at that date, top 2% and top 10%; insider conviction buying (`buy_to_prior_holding_3m`) top 1% and 5%; an insider cluster buy; an announced order worth at least 5%, 10% and 25% of market cap (event features, classifier not certified); profit acceleration top 1%. CSV: `D:/RealityEngine/w3/specs/decisive_trigger_study.csv`.

**A mistake caught.** The first run benchmarked against the mean of every name, including illiquid ones that dominate the average, and made every trigger look like a loser (for example -4.7% at 60 days for forecast jumps, -15% for the top 1% insider conviction). With the eligible-universe benchmark the picture changed, so the study uses it.

## Result (mean excess return in percent over the eligible universe; 2021-23 / 2024-25)
| Trigger | 5 sessions | 20 sessions | 60 sessions |
|---|---|---|---|
| Forecast jump top 2% | +0.28 / +0.16 | +0.12 / +0.14 | +1.26 / +0.79 |
| Forecast jump top 10% | +0.06 / +0.27 | -0.20 / +0.67 | +0.49 / +0.78 |
| Insider cluster buy | +0.03 / +0.14 | +1.10 / +0.89 | +3.01 / +1.13 |
| Insider conviction top 5% | 0.00 / +0.69 | +0.43 / -0.80 | +0.75 / -4.65 |
| Insider conviction top 1% (62 / 10 events) | -0.19 / +2.36 | +0.06 / -2.48 | -3.26 / -1.37 |
| Order value >= 10% of market cap | +0.57 / -0.35 | +1.53 / -0.20 | +7.00 / -1.24 |
| Order value >= 25% of market cap | +0.14 / -0.36 | +0.82 / +0.15 | +5.91 / -2.27 |
| Profit acceleration top 1% | +0.28 / +0.13 | +0.67 / +0.49 | +1.89 / +0.48 |

## Finding and decision
1. No trigger shows a large, same-sign excess in the first 5 to 20 sessions in both halves. A full-size buy on the first day only helps if the move happens in those first days; the measured 5-session excess is at most +0.6% and changes sign between halves for the order and insider triggers. Against that, buying the whole position at once costs market impact above the 0.30% round-trip cost the backtest assumes, and the engine has no impact model.
2. The slow triggers that do pay (forecast jump, cluster buy, profit acceleration: +0.5 to +3% over 60 sessions, positive in both halves) are the same information the monthly book already ranks on; they do not need a break.
3. The strong order-value result in 2021-23 (+6 to +7% at 60 sessions) reverses in 2024-25: a regime effect, not a stable criterion.
4. **Decision (logged): no break rule is adopted; the 2%-of-volume default stays for v1.** Each tested criterion and the reason it was not adopted is in the table above. No break was taken in any backtest, so there are no break logs to keep; the engine's staged execution reports every order that needed more than one session.
5. Not tested, and why: policy-change and company-pivot triggers (the COVID API example) need the W4 policy/news stores mapped to companies and sectors with source timestamps; they are the right next test once W4 and W7 (economy ontology) provide that mapping. A full-fill engine option (`execution.break_column`) is not built because no criterion passed.
