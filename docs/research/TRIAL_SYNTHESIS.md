# W3 trial synthesis

One section per 20 trials. Each post-mortem is in `tasks/backtests/postmortems/<trial_id>.md`; the specs run are in `D:/RealityEngine/w3/specs/`; every trial is a row in `D:/RealityEngine/backtest_ledger/trials.csv`. All results are on `truth_2026-12-08` with the t260_v5 panel and are provisional until re-run on the W1 rebuilt snapshot.

## Synthesis 1: trials W3-0001 to W3-0069 (9 Dec 2026)

Bar being tested (OBJECTIVE section 2): beat each of the five indices on 2021-2025 (learn 2021-23, check 2024-25, prove both) after 0.30% cost and tax, on CAGR and Sharpe, with worst drawdown no deeper than the index beaten. Binding numbers: Midcap 150 prove CAGR 23.8% and Sharpe 1.39; BSE Sensex worst drawdown -16.4% (learn -16.4%, check -14.6%).

### What the 69 trials show

| Batch | Trials | What was tried | Result |
|---|---|---|---|
| A | 0003-0026 | baselines (liquid, large, 3 random books), 17 single factors from the panel, re-runs of 0001/0002 | no book beats all five; random books make +15..17% prove with -26..-27% drawdown, so every factor must clear that |
| B | 0027-0037 | regime cash gate (NIFTY 500 vs 200-day) on top single factors, and combinations | gate trims drawdown by about 6 points for about 2 points of CAGR; combinations are not better than the best single signal |
| C, D | 0038-0051 | size filter, 30 names, inverse-vol, 20% stop, rank buffer, monthly drawdown brake | stacked mild protections (size filter + inverse-vol + stop) reach -17.3% / +24.0%; the monthly brake costs 10-15 points of CAGR |
| E | 0052-0062 | the new point-in-time insider features (T-276) singly and combined | conviction buying (buy value relative to the buyer's prior holding) is the best single signal: +31.6%, Sharpe 1.54, check +16.5% |
| F | 0063-0069 | stacked protections on the insider signal | the protections hurt the insider book; the best book of all is the conviction signal with only the regime gate (W3-0069) |

Best book, W3-0069 (top 20 by `buy_to_prior_holding_3m`, equal weight, regime gate, no size filter):
learn +39.7% (Sharpe 2.00, DD -17.8%), check +15.6% (0.89, -17.1%), prove +29.5% (1.55, -17.8%). It beats Nifty Smallcap 250, BSE 250 SmallCap, Nifty Midcap 150 and BSE IPO in learn, check and prove on CAGR, Sharpe and drawdown. It fails only BSE Sensex, and only on the drawdown leg (-17.8% vs -16.4% learn and prove, -17.1% vs -14.6% check). It is positive in every calendar year (2025: +1.3%).

### Recurring strengths
1. Information that carries price information in this universe: insider buying sized against the buyer's own holding (W3-0058, 0069), buying by non-promoter directors and KMP (0054), recency of the last insider buy (0057), trailing profit growth (0013) and latest-quarter profit growth (0012, with the best month hit rate, 71.7%). Each of these beat the random books by 10-17 points of prove CAGR.
2. The learn window (2021-23) is easy for almost anything: even random 20-name books made 22-27%. A factor is only evidence if it also works in check (2024-25).
3. Protection by selection helps more than protection by timing: low volatility (0022) and growth + low volatility (0034, drawdown -15.0%) cut the drawdown at no timing cost, but also cut return.

### Recurring mistakes
1. Treating drawdown as a portfolio-construction problem when most of it is market: 23 of the first 26 books drew down -25% to -45%, mostly on the ~199 days NIFTY 500 sat below its 200-day average, and in calendar 2025, when every book lost 1-29% (three random books -8..-15%) while the strongest index gained 6%.
2. Using monthly-only risk rules. The monthly regime gate and monthly drawdown brake act after the damage and re-enter late (W3-0046..0051: +11..+18% CAGR for little drawdown gain). Engine v2 (T-289) adds daily rules.
3. Assuming protections transfer between signals. The size filter helped the growth book (0040) and cost the insider book a third of its return (0063): the insider signal lives in smaller names.
4. Adding a distinct-sounding signal to a good one and expecting a better book. Growth + value (0033), growth + value + insider (0035), growth + margin (0036), growth + value + low volatility (0037), insider + growth (0060, 0067), conviction + non-promoter (0065) and conviction + recency (0066) were all worse than the better component alone; none of the nine combinations beat its best single signal (0034, growth + low volatility, traded return for a lower drawdown).
5. Spec errors cost counted trials: three drawdown-brake trials errored for missing parameters (0038, 0041, 0045) and count in the ledger.
6. Choosing among books using prove (which contains the check window). Every variation made after seeing check numbers is counted, but the selection pressure is real: W3-0069 was chosen as the best of 69.

### The statistical bar is a different problem from the return bar
- W3-0069's Newey-West p for excess return over Midcap 150 is 0.17 (t about 0.9); its global BH q-value is 1.00 and its deflated Sharpe is about 0.1, with m about 530 distinct specs counted. The same holds for every book: the best have p near 0.09 and DSR 0.2.
- Arithmetic: with 1,239 daily observations, a 5.7-point CAGR edge over the strongest index has a t-statistic near 1 because the tracking error is large. Passing BH at q < 5% with m near 530 needs p below about 1e-4, i.e. a t-statistic near 4. No book in this universe will reach that on five years of data, whatever the signal.
- So the section 2 requirement "survives the multiple-testing control with every trial counted" cannot be met by any realistic strategy as the test is currently defined (excess over the strongest index, correlated variants each counted as an independent test). The honest options: (a) keep the test and accept that v1 can pass only on blind 2026; (b) define the family by independent hypotheses (the 11 information sources of the pre-registration) and apply BH to those, with variants of one source nested inside it; (c) make the 2026 blind run and a 2019-2020 stress window the confirmatory evidence. A question for Shivam is queued with this recommendation (`D:/RealityEngine/objective/QUESTIONS_FOR_SHIVAM.md`); work continues on the return and drawdown legs.

### Is the approach flawed?
Not on the evidence so far: a book exists that beats four of five indices on every return, risk-adjusted and drawdown leg in all three windows, and its 2025 loss is small. What is missing is (1) 1.4 to 2.5 points of drawdown against the Sensex, which the daily rules of T-289 target, and (2) statistical confirmation, which no amount of further trials will give and which only fresh data (2026 blind, 2019-2020) can. Risks that could still make it a flaw: the signal's edge may be concentrated in a few small, thinly traded names (the engine caps position size at 10% of ADV and requires Rs 50 lakh ADV, but fill quality on small names is not modelled beyond the 0.30% cost); the insider features have no BSE publish times, so BSE-only rows use a month-shard fallback time; and everything here is on the 8 Dec snapshot, which the W1 rebuild will replace.

### Next
1. T-289 engine v2 (daily index gate, breadth gate, daily drawdown brake, vol target, sector cap, tax-aware hold), then apply to W3-0069 and W3-0058.
2. A 2019-2020 stress window (includes the March 2020 crash) as independent evidence.
3. Event features (T-277: order wins, fund raises, capex) as the next information source in isolation.
4. W2 forecaster scores when ready; re-run every accepted result on the W1 rebuilt snapshot before it counts.
