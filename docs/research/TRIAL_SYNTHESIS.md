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

## Synthesis 2: trials W3-0070 to W3-0114 (9 Dec 2026, night)

Specs: `D:/RealityEngine/w3/specs/phase06_g.json` to `phase09_j.json`. Engine v2 daily rules (T-289) are merged; all books below use the same cost, tax and universe rules.

### Results

| Batch | Trials | What was tried | Result |
|---|---|---|---|
| G | 0070-0076 | single monthly-resolution protections on W3-0069 | none lowers the drawdown below -17.8% |
| H | 0077-0087 | daily gates, brake, vol target, breadth gate on the conviction signal | W3-0077 (NIFTY 500 / 200-day daily gate): learn +40.1%, check +17.1%, prove +30.3%, Sharpe 1.70, DD -14.4%, beats all 5 indices on every leg. W3-0080 (100-day gate): +27.9%, 1.68, -12.5%, also 5/5. |
| I | 0088-0103 | neighbours of W3-0077, signal swaps, other signals under the gate, random book under the gate, W2 forecaster scores | 5/5 for 15, 25, 30 names and a 3-close confirm; fails at 150 and 250-day gates (DD -19.7%, -18.5%); random book with the gate: +15.5%, Sharpe 0.90 (the signal does the work); W2 forecast revenue growth with the gate: +39.9%, Sharpe 1.84, DD -18.1% (4/5) |
| J | 0104-0114 | forecaster variants and combinations | forecast revenue growth is the highest-return signal (33-40% prove, check 24-34%), all beat 4 of 5 and fail only the Sensex drawdown by 0.3 to 4.7 points; adding the insider score to it diluted both |

### Recurring strengths
1. The daily index gate is the first protection that works: on three different signals it cut the drawdown by 9-14 points and kept or raised the CAGR (profit growth -28.4% to -19.0%; conviction insider -17.8% to -14.4%; revenue forecast -18.1%).
2. Two independent information sources pass the return and Sharpe legs in learn, check and prove: insider conviction buying (Shivam's known signal) and the W2 revenue-growth forecast (Shivam's anchor: predict revenue growth 6 months to 2 years ahead).
3. The gate is not the cause: a random book under the same gate makes +15.5% with a -21.7% drawdown.

### Recurring mistakes
1. Mixing the scores of two good signals: W3-0103, 0104, 0112 are all worse than the better component. Sleeves (separate picks, capital split) are the untested alternative (T-292).
2. Expecting the gate to be smooth in its length. 100 and 200 days pass the drawdown leg; 150 and 250 days fail it. The drawdown depends on the exact timing of two or three episodes (2022 and February-March 2025), so a pass here is weaker evidence than the headline numbers; the stress window and rolling starts (T-291) test this.
3. Piling protections: gate plus brake, gate plus breadth, gate plus vol target mostly cost return without lowering the drawdown further.

### Statistical position
Unchanged: Newey-West p for excess over the strongest index stays near 0.1-0.2, so the strict all-trial BH and deflated Sharpe cannot pass (question queued). 114 trials counted.

### Flaw check
Not a flaw in the approach: two signals beat the whole index set on the return and risk-adjusted legs, and one (W3-0077, with five neighbours) also meets the drawdown leg. Open risks: gate-timing fragility; execution realism (the engine fills each order at one open, the rule is 2% of a day's traded value: T-291 stages it); the forecaster has had one checker pass but not a trading-side leak audit; all numbers are on the 8 Dec snapshot.

### Next
T-291 (staged execution, 2019-2020 stress window, rolling starts), T-292 (sleeves), independent checker T-278 for the lock candidate, a forecaster leak audit, W1 rebuilt snapshot re-run.

## Synthesis 3: trials W3-0115 to W3-0137 (9 Dec 2026, 23:30 IST)

Specs: `D:/RealityEngine/w3/specs/v1_candidate.json`, `phase10_k.json` (provisional T-277), `phase11_l.json` (v2 staged sleeves, breadth gates, remaining Phase 1 isolated signals). All staged runs enforce 2% of previous-session traded value per session (max 10 sessions).

### Results

| Batch | Trials | What was tried | Result |
|---|---|---|---|
| v1 | 0115 | W3-0077 + staged 2% execution | **5/5** all legs: learn +38.9% (2.09/-14.2%), check +18.2% (1.11/-11.9%), prove +30.2% (1.70/-14.2%), positive all 5 years |
| K (provisional) | 0116-0123 | T-277 BSE event features (order wins, capex, QIP, preferential, adverse veto) under NIFTY 500/200 gate | Order-win count 6m +35.0%/1.61/-19.9% (4/5), order value/mcap +35.9% (3/5), recency +30.8%/-17.3% (4/5); fails Sensex DD; parked pending T-277 classifier fix round 4 |
| L (v2 sleeves) | 0124-0128 | D3 (60/40 insider + `score_rev_4q` 10+10) and D2 (50/50 20+20) under staged 2% execution | **4 of 5 pass 5/5 all legs**: W3-0124 (D3) **+34.9% / 1.80 / -16.1%** (check +22.6%, placebo p=0.048); W3-0126 (D3 100d gate) +28.7% / 1.63 / -12.7%; W3-0127 (D3 inv_vol) +29.2% / 1.64 / -15.2%; W3-0128 (D3 sector_cap=4) +32.6% / 1.73 / -16.1% (avg build 1.99d). D2 (0125) +36.4% / 1.87 / -15.9% (4/5, misses Sensex check DD) |
| L (gates) | 0129-0133 | Standalone `breadth_gate` (200d/100d) and `NIFTY SMALLCAP 250 / 200d` | Standalone breadth gates (0129-0131, 0133) sit scaled <1 for 291-417 days and fail 2025 (-5.8..-10.6%, 0-2/5). Smallcap 250/200d (0132) gets -12.6% DD / +25.5% prove (4/5, misses Midcap check CAGR by 0.6pp) |
| L (Phase 1 / perm) | 0134-0137 | `score_rev_4q` 25 inv_vol (0134), `delivery_3m` (0135), `promoter_chg_1q` (0136), `fwd_ey_1y_secz` (0137) under NIFTY 500/200 staged | `score_rev_4q` 25 inv_vol: +36.1% / 1.83 / -17.6% (check +32.1%, 4/5). `delivery_3m`: +30.1% / -27.3% (2022 -17.3%, 1/5). `promoter_chg_1q`: +11.1% (446 cash days, 0/5). `fwd_ey_1y_secz`: +15.5% / -21.7% (identical to random gated book) |

### Recurring strengths
1. **Orthogonal sleeves beat score-blending.** `buy_to_prior_holding_3m` and `score_rev_4q` overlap on only 0.4% of names (0.1/rebalance) and split P&L roughly equally in `W3-0124` (Rs 19.55M vs Rs 16.25M) with additive drawdown (+8.8% and +7.1%), lifting prove CAGR +4.7pp over v1 (+34.9% vs +30.2%) and check CAGR +4.4pp (+22.6% vs +18.2%) while clearing 5/5 under realistic 2% staged execution.
2. **Staged 2% execution is non-destructive.** Cost is ~0.1pp CAGR on v1 (30.3% -> 30.2%) and ~0.1pp on D3 (35.0% -> 34.9%); `sector_cap=4` (`W3-0128`) trims build time to 1.99 sessions and cash drag by 45% (Rs 32.0L vs Rs 57.9L).
3. **Forecaster PIT audit passed (`T-294`)** and 13-source W2 retrain (`T-306`) is in progress.

### Recurring mistakes and open gaps
1. **Standalone universe `breadth_gate` is not an adequate replacement for index SMA gates**: it stayed scaled <1 for 291-417 days (vs 199 for NIFTY 500/200) and lost -6% to -11% in 2025.
2. **Regime / pre-2021 generalisation (T-304 adverse finding, check pending)**: on 2016-2020 with a Sensex 200d gate, v1 lost -3.4% with BSE-shard rows and made +8.6% without (DD -52%..-60%, vs Sensex +13.9% / IPO +21.0%) because Sensex missed the 2018-19 small-cap bear. `NIFTY SMALLCAP 250 / 200d` (`W3-0132`, DD -12.6%) is the cleanest small-cap-aware gate on 2021-2025; `BSE 250 SmallCap` starts Dec 2017 and remains untested on 2018-2020.
3. **Decisive-information 2% break (`decisive_trigger_study.py`)**: tested as a family across forecast jumps, insider extremes, order wins, and profit acceleration; none yielded consistent positive 5-20d excess over the eligible universe in both halves, so the 2% default remains.

### Statistical position
Per `docs/research/MULTIPLE_TESTING.md` (10 families, family-wise BH and strict all-trial control): neither v1 (`W3-0115`: NW p=0.197, global BH q=1.0, DSR 0.05) nor any family clears statistical multiple-testing on 5 years alone (best family Sidak p=0.345, q=1.00). Confirmation depends on 2019-2020 stress, 2016-2020 holdout (for v2), and the single blind 2026 look after lock. 137 W3 trials counted (m_total ~711).

### Next
1. Finish T-304 check and merge holdout infrastructure; test `D3` staged with `NIFTY SMALLCAP 250 / 200d` and test small-cap/mid-cap-aware gates (e.g. `BSE 250 SmallCap` / `BSE IPO` / composite) on 2018-2020 + 2019-2020 stress + rolling 24m/36m.
2. Test W2 13-source `predictions.parquet` (`T-306`, once W2 checks PASS) inside `D3` and `score_rev_4q` sleeves.
3. Finish T-277 classifier fix round 4 + check; re-run v1 (`W3-0115`) and v2 (`W3-0124`) on the W1 rebuilt snapshot when announced, then lock v1 and run its single blind 2026 look.

## Synthesis 4: trials W3-0138 to W3-0160 (10 Dec 2026, 01:30 IST)

Specs: `D:/RealityEngine/w3/specs/phase12_m.json`, `phase13_n.json`, `phase13_n_breadth.json` (plus non-ledger rolling diagnostics `run_v2_rolling.py` and holdout diagnostics `holdout_diag*.py` -> `D:/RealityEngine/w3/robustness/`).

### Results

| Batch | Trials | What was tried | Result |
|---|---|---|---|
| M (gates) | 0138-0140 | D3 staged under `NIFTY SMALLCAP 250` (200d, 150d) and `NIFTY MIDCAP 150` (200d) gates | **All 3 pass 5/5**: Smallcap 250/200d +28.8%/1.57/-13.9%; Smallcap 250/150d +31.0%/1.69/-12.8%; Midcap 150/200d **+34.0%/1.77/-14.1%** |
| M (perms) | 0141-0145 | D3 with `rank_buffer=20` (0141), `tax_aware_hold=30` (0142), `rev+pat` sleeve blend (0143), `50/50` (0144) and `40/60` (0145) sleeve weights | Only `tax_aware_hold=30` passes (0 deferred sells = 0124). `50/50` (-16.40%), `40/60` (-16.8%), `rank_buffer=20` (-16.40%) and `rev+pat` (-17.7%) all fail Sensex DD (4/5) |
| M, N (Phase 1) | 0146-0147, 0152-0156 | Remaining isolated Phase 1 signals under `NIFTY 500/200` + staged 2%: `roe`, `ocf_to_pat`, `q_pat_yoy`, `pat_accel`, `ttm_rev_yoy`, `op_margin_chg`, `-vol_12m` | **0/7 pass**: `ttm_rev_yoy` +29.5%/-17.9% (2/5), `pat_accel` +26.3%/-16.4% (1/5), `q_pat_yoy` +25.8%/-19.5% (1/5), `op_margin_chg` +27.8%/-22.3% (0/5), `ocf_to_pat` +15.2% (0/5), `roe` +10.7% (0/5), `-vol_12m` +9.9% (0/5) |
| N (D3 perms) | 0148-0151 | `D3 + sector_cap=4` on Smallcap 250/150 (0148) and Midcap 150/200 (0149); `score_rev_2q` sleeve (0150); `15+15` names (0151) | **All 4 pass 5/5**: `0148` +28.8%/1.63/-12.8% (avg 1.92d, drop Rs 27.8L); `0149` +31.8%/1.70/-14.1% (avg 2.05d); `0150` +31.3%/1.64/-12.8%; `0151` +32.0%/1.76/-15.5% (mean 1.3d) |
| N (breadth) | 0157-0160 | Warmed (`extended_warmup=True`) 200d universe breadth gate (`0.38/0.45 all_cash`) ± daily brake (`8/16/20d`) on `v1` and `D3` | **0/4 pass**: `D3 + breadth 0.38/0.45` (0159) +27.6%/1.46/-16.1% (4/5, misses Midcap check on 2025 -9.9%); `v1 + breadth` (0157) 0/5 (2025 -12.3%); adding daily brake causes 7k-9k trades and drops CAGR to +20.9%..+22.8% |

### Recurring strengths
1. **D3 architecture robustness across gates, horizons and capacities:** 11 distinct D3 variants (`0124`, `0126`-`0128`, `0138`-`0140`, `0142`, `0148`-`0151`) now pass `5/5` on all legs under staged 2% execution, across three different index gates (`NIFTY 500`, `Midcap 150`, `Smallcap 250`), three SMA lengths (`100d`, `150d`, `200d`), `2q` and `4q` revenue forecasts, `10+10` and `15+15` holdings, equal and `inv_vol` weights, and `sector_cap=4`.
2. **Non-ledger rolling 24m/36m confirmation (`run_v2_rolling.py`):** All four tested finalists pass 9/9 rolling 36-month windows (`5/5` indices): `D3 NIFTY 500/200` min 36m `+40.4%/-16.1%`, `D3 Midcap 150/200` min 36m `+40.0%/-14.4%`, `D3 Smallcap 250/150` min 36m `+35.9%/-12.8%`, `v1_0115` min 36m `+28.8%/-15.2%` (vs 24m `9-10/13` passing).
3. **Rolling/implementation speed & liquidity:** `sector_cap=4` consistently halves dropped-buy cash drag (~Rs 63L -> Rs 28-31L) and trims build time to ~2.0 sessions without losing `5/5`.

### Recurring mistakes and open gaps
1. **The 2016-2020 vs 2021-2025 gate split:** On 2016-2020 holdout (`T-304` + `holdout_diag2.out`), `v1` with `Sensex 200d` lost in 2018-19 (`+8.6% / -52.2% DD`, `0/2`), whereas `breadth_gate 200d (0.38/0.45 all_cash)` + `brake (8/16/20d)` made `+21.1% / Sh 1.57 / DD -15.97%` (`2/2` beaten). Yet on 2021-2025 (`W3-0157..0160`), that exact `0.38/0.45` breadth gate lagged the 2025 small/mid-cap chop (`-9.8%` to `-12.3%` in 2025) while index SMA gates made `+2.6%` to `+7.8%` in 2025.
2. **W2 forecaster history stops at `2021-01-29`:** D3 cannot be evaluated on 2019-2020 stress or 2016-2020 holdout until W2 extends historical predictions back using the W4 2010-2020 stores (`T-299..303`).
3. **Quality and realised-growth standalone signals fail:** None of `roe`, `ocf_to_pat`, `op_margin_chg`, `q_pat_yoy`, `pat_accel`, or `ttm_rev_yoy` clears `5/5` under the daily gate — forward revenue growth (`score_rev_4q`) and insider conviction (`buy_to_prior_holding_3m`) remain the only two proven standalone engines.

### Statistical position and next
160 W3 trials counted (`m_total = 734`). Strict multiple-testing controls remain unreachable on 5 years alone (`p ~ 0.13-0.26` on D3 variants vs Midcap 150), making the W1 rebuilt snapshot re-run, blind 2026 look, and W2 historical extension the decisive tests.
1. Merge `T-277` (BSE announcement features) upon Check 4 PASS.
2. Re-run `v1` (`W3-0115`) and `D3` candidates (`0124`, `0139`, `0140`, `0148`, `0149`) on the W1 rebuilt snapshot once announced (and test W2 13-source `predictions.parquet` once `T-306` passes check).
3. Lock `v1` (or `D3` if W2 + W1 pass before lock) and run the single blind 2026 check (`strategy_check` + `strategy_cleanroom`).

## Synthesis 5: trials W3-0161 to W3-0180 (10 Dec 2026, 01:48 IST)

Specs: `D:/RealityEngine/w3/specs/phase14_o.json`, `phase15_p.json` (W2 13-source forecaster `T-306`), `phase16_q.json` (W7 PIT `monthly_quantity_panel` `T-297`), `phase17_r.json` (3-sleeve `D3` + W7 order book).

### Results

| Batch | Trials | What was tried | Result |
|---|---|---|---|
| O (controls/Phase 1) | 0161-0165 | `nonprom_dir_kmp` (0161), `n_buyers_3m` (0162), `implied_pat_growth` (0163), `-reversal_1m` (0164), `-size` (0165) under NIFTY 500/200 | **0/5 pass**: `-size` control +9.1%/-27.7% (placebo 0.952, 0/5); `implied_pat_growth` +15.9% (0/5); `-reversal_1m` +15.4%/-32.5% (0/5); `nonprom_dir_kmp` +25.6%/-23.7% (1/5); `n_buyers_3m` +26.6%/-18.9% (1/5) |
| O (D3 `score_rev_2q`) | 0166-0167 | `D3 score_rev_2q` under Smallcap 250/150 (0166) and Midcap 150/200 (0167) | **Both pass 5/5**: `0166` +26.7%/1.50/-12.5% (all 5y positive); `0167` +30.0%/1.59/-12.4% (shallowest DD yet) |
| P (W2 13-src) | 0168-0172 | W2 13-source `score_rev_4q` (`T-306`) standalone (0168) and inside `D3` on N500/200 (0169), MC150/200 (0170), SC250/150 (0171), SC250/150+`sector_cap=4` (0172) | **3/4 D3 pass 5/5**: `0169` **+34.45%/1.78/-15.95%** (check **+26.4%**, 2025 +11.7%, p=0.084); `0170` +33.6%/1.75/-14.2% (check +24.6%); `0171` +29.9%/1.65/-14.3% (check +24.2%, 2025 +10.0%). Standalone `0168` +35.2%/-19.1% (4/5); `0172` +28.3% (3/5) |
| Q (W7 quantities) | 0173-0179 | Isolated W7 `economy_quantities` (`T-297`): `order_book_to_rev` (0173), `capacity_yoy_pct` (0174), `capacity_utilisation_pct` (0175), `volume_yoy_pct` (0176), `-inventory_to_rev` (0177), `-raw_material_to_rev` (0178), `+raw_material_to_rev` (0179) | **0/7 pass standalone**: `order_book_to_rev` +27.2%/-21.4% (1/5, 2023 +78%) and `capacity_utilisation_pct` +24.7%/-19.1% (0/5, placebo 0.048) beat random (+15.5%); others +12.4%..+22.8% |
| R (3-sleeve) | 0180 | `50%` insider + `35%` 13-src `score_rev_4q` + `15%` W7 `order_book_to_rev`, N500/200 | **PASS 5/5**: +32.9%/1.73/-16.1% (check +24.1%, 2025 +10.0%, placebo p=0.048) |

### Recurring strengths
1. **Size confounding decisively ruled out (`W3-0165`):** Pure small-cap size (`-size`) under the identical NIFTY 500/200 gate earns only `+9.1%` prove (`-27.7% DD`, `2024: -0.5%`, `2025: -12.8%`, `p=0.952`). Likewise sell-side consensus growth (`implied_pat_growth`, `W3-0163`) earns `+15.9%` (`0/5`). Both `buy_to_prior_holding_3m` (`+30.2%`) and W2 ML `score_rev_4q` (`+35.2%..+39.9%`) represent genuine information edges, not size or consensus growth exposure.
2. **W2 13-source retrain (`T-306`) boosts out-of-sample check window:** Swapping 9-source for 13-source `score_rev_4q` lifted 2024-2025 check CAGR by **+3.7 to +4.0pp** across all three D3 index gates (`+22.6% -> +26.4%`, `+20.6% -> +24.6%`, `+20.5% -> +24.2%`), pushed `2025` to `+7.1%..+11.7%`, and lowered `W3-0169` prove DD to `-15.95%` (`p=0.084`).
3. **Rolling 36m confirmation extended (`run_v2_rolling2.py`):** All five tested Batch L/N D3 variants (`0128`, `0148`, `0149`, `0150`, `0151`) pass **9/9** 36-month rolling windows (`5/5` indices).
4. **W7 ontology (`order_book_to_rev`) integrates cleanly:** Standalone order-book backlog (`+27.2%`) beats random by +11.7pp and passes `5/5` as a 15% third sleeve (`W3-0180`: `+32.9%/-16.1%`, check `+24.1%`).

### Recurring mistakes and open gaps
1. **Isolated sparse-coverage signals (`15-35%` non-null) still fail drawdown alone:** W7 quantity features (`order_book_to_rev`, `capacity_utilisation_pct`) improve over random (`+24.7..+27.2%`) but lack cross-sectional breadth to pass `5/5` standalone; they belong inside multi-sleeve books.
2. **Pre-2021 history for W2/W7:** Neither W2 (`2021-01+`) nor W7 (`2020-01+`) covers `2016-2020` yet, leaving `v1` (`W3-0115`) as the only candidate currently tested on the `2016-2020` holdout and `2019-2020` stress window until W2 extends backward.

### Statistical position and next
180 W3 trials counted (`m_total = 754`). **16 distinct D3/3-sleeve v2 configs** now pass `5/5` on all legs (`0124`, `0126`-`0128`, `0138`-`0140`, `0142`, `0148`-`0151`, `0166`-`0167`, `0169`-`0171`, `0180`).
1. Merge `T-277` (BSE event features) after fix round 5 + Check 5 PASS.
2. When W1 announces the rebuilt snapshot, run `v1` (`W3-0115`) and top v2 candidates (`W3-0169`, `0170`, `0171`, `0124`, `0139`, `0140`) on the rebuilt snapshot, then lock `v1` (or v2 if W2/W1 pass and beat `v1` across tests) and execute the single blind 2026 run.

## Synthesis 6: trials W3-0181 to W3-0199 (10 Dec 2026, 07:20 IST)

Specs: `D:/RealityEngine/w3/specs/phase18_s.json`, `phase19_t.json` (12-08 snapshot); `v1_rebuilt_20261210.json`, `v2_rebuilt_20261210.json`, `phase20_u.json` (W1 rebuilt snapshot `truth_2026-12-10`, panel `panel_2026-12-10`).

### Results

| Batch | Trials | What was tried | Result |
|---|---|---|---|
| S/T (12-08) | 0181-0189 | 3-sleeve and 4-sleeve v2 on Midcap/Smallcap gates; capacity utilisation as third sleeve; D3 + sector cap; 13-src `score_pat_4q` alone and in D3 | 7/9 pass 5/5: 4-sleeve `0184` +33.9%/1.77/-15.3%, `0188` (MC150) +33.2%/1.75/-14.0%, `0189` (SC250) +29.6%/-12.5%; `score_pat_4q` fails (0186 1/5, 0187 3/5 DD -21.3%): revenue, not profit, is the forecaster target |
| v1 rebuilt | 0190 | v1 (insider conviction) on `truth_2026-12-10` | **5/5: +29.9%/1.68/-14.2%** (12-08: +30.2%/1.70/-14.2%); `strategy_check` identical, clean-room -0.34 pt |
| v2 rebuilt | 0191-0193 | D3 (insider + W2 13-src forecaster re-scored on the rebuild) on N500, MC150, SC250 gates | DD deepens: 0191 -19.6% (4/5), 0192 -17.3% (4/5), 0193 -16.3% (5/5, 0.1 pt margin) |
| U (rebuilt) | 0194-0199 | T-277 BSE event features in isolation; v1 + adverse veto | `order_win_n_6m` +32.8%/1.52/-21.5% (3/5, check +20.8%); order value/mcap +35.5% but 2025 -9.0% (2/5); capex count +29.1% (2021 only); fund-raise size both signs ~random (0/5); 0199 was a spec error (inverted veto rule = v1 restricted to adverse-event names, +23.7%) |

### Recurring strengths
1. **v1 is robust to the rebuild.** The insider-conviction book moved 0.3 point after every audit fix (duplicates, issuer mapping, dates), and three independent computations agree. Its edge does not come from data defects.
2. **Order frequency is a real, separate signal.** `order_win_n_6m` (T-277) beats random by 17 points and holds up in the 2024-25 check (+20.8%), unlike the order value ratio.

### Recurring mistakes and open gaps
1. **The forecaster sleeve is fragile.** Re-scoring W2 on the rebuilt data kept rank correlation high (0.87-0.96) but changed half the monthly top-10 picks (overlap 5.6/10), and the D3 books lost 2-3.5 points of drawdown margin. Results that rest on a top-10 cut of a model score must be re-run on corrected data before they are believed; a wider sleeve would average the tail noise.
2. **Veto rules are keep-conditions.** 0199 and 0202 were written inverted (`>= 1`) and measured the wrong book; `FACTOR_LOOP.md` now states the rule. Corrected (0203/0204, Batch V/W below): broad adverse veto +29.2%/-14.7% with 2025 -1.0%; narrow veto (default, fraud, auditor resignation) +28.8%/1.63/-13.9%, 2025 +8.7%, 5/5: a small drawdown gain for 1.1 points of CAGR, not a clear improvement on v1.
3. **Gate-hopping.** 0181-0189 show each index gate trades drawdown for return in a predictable way; further gate variants would only fit the past and were stopped.

### Statistical position and next
204 W3 trials (Batch V/W 0200-0204 added after this synthesis: wider 20-name forecaster sleeve 0200 +33.4%/1.79/-17.9% 4/5 and 3-sleeve with `order_win_n_6m` 0201 +33.4%/1.79/-17.9% 4/5 do not restore the Sensex drawdown bar; corrected vetoes 0203/0204). Family-wise BH (11 families) still passes no family (best forecast family Sidak p 0.41); v1 is judged on returns, risk, both halves, rolling 36m and the one blind 2026 run.
1. Lock v1 and take the one blind 2026 look when W1 announces F20 freshness passed (`V1_LOCK_RUNBOOK.md`).
2. v2 ideas, justified on 2021-25 only and run after the lock: wider forecaster sleeve (20 names); `order_win_n_6m` as a 15% sleeve; a narrow adverse veto (default, fraud, auditor resignation). W7 quantity store must be rebuilt after F20 before the 3/4-sleeve books are re-run.

## Synthesis 7: v2 after v1's failed blind 2026 run (trials W3-0205 to W3-0222, 10 Dec 2026, written for Shivam)

Context: v1 (insider conviction) was locked on `truth_2026-12-11` and failed its one blind 2026 run (-9.9%, 0/5; `V1_POSTMORTEM.md`). v2 was rebuilt forecaster-first (W2 revenue forecast as the core ranking, insider buying as a tilt, order-win count as a 15% sleeve, a narrow veto on defaults, fraud and auditor resignations) and tested only on 2021-2025: decided on 2021-23, checked on 2024-25, against all five indices and the Sensex's worst fall (-16.4%). Every fix below was fixed in the log before its run; no parameter was swept.

### Return against worst fall, every v2-era book on the rebuilt data

Sorted by worst fall (prove 2021-25, after cost and tax). Bar: worst fall no deeper than -16.4% AND all five indices beaten in learn, check and prove. Source table: `D:/RealityEngine/w3/robustness/v2_tradeoff_20261210.csv`.

| Trial | Book | 2021-25 / yr | Worst fall | 2021-23 / yr | 2024-25 / yr | Indices beaten |
|---|---|---|---|---|---|---|
| W3-0204 | v1 + narrow veto | +28.8% | -13.9% | +35.7% | +19.1% | 5/5 |
| **W3-0205** | **v1 (locked)** | **+29.9%** | **-14.2%** | +38.3% | +18.2% | **5/5** |
| W3-0203 | v1 + broad adverse veto | +29.2% | -14.7% | +37.7% | +17.5% | 5/5 |
| W3-0221 | forecaster book + vol target (E1) | +29.3% | -15.3% | +43.1% | +10.7% | 2/5 |
| W3-0193 | 60% insider / 40% forecaster, Smallcap gate | +30.4% | -16.3% | +37.4% | +21.0% | 5/5 (no margin) |
| W3-0192 | 60/40, Midcap gate | +33.7% | -17.3% | +42.8% | +21.4% | 4/5 |
| W3-0216 | forecaster book, Smallcap 250 gate | +27.5% | -17.3% | +40.1% | +10.4% | 2/5 |
| W3-0217 | forecaster book, Midcap 150 gate | +32.1% | -17.3% | +46.7% | +12.6% | 3/5 |
| W3-0222 | forecaster book, segment gate (E2) | +30.6% | -17.6% | +46.2% | +10.0% | 2/5 |
| W3-0200 / 0201 | 60/40 with 20 forecaster names (+ order sleeve) | +33.4% | -17.9% | +40.5% | +24.0% | 4/5 |
| W3-0212 | forecaster (2Q) + insider tilt | +33.0% | -18.7% | +48.4% | +12.7% | 3/5 |
| W3-0219 | forecaster book + sector cap | +32.2% | -18.7% | +45.8% | +14.1% | 3/5 |
| W3-0214 | forecaster (2Q) + tilt + order sleeve + veto | +33.5% | -18.9% | +47.9% | +14.3% | 3/5 |
| W3-0220 | W3-0214 + correlation skip | +34.3% | -18.9% | +49.0% | +14.8% | 3/5 |
| W3-0215 | forecaster + strong insider tilt | +28.0% | -19.1% | +42.0% | +9.0% | 1/5 |
| W3-0191 | 60/40, NIFTY 500 gate | +34.6% | -19.6% | +43.2% | +23.0% | 4/5 |
| W3-0213 | forecaster (4Q) + tilt + order sleeve | +31.5% | -20.9% | +43.7% | +14.7% | 3/5 |
| W3-0218 | forecaster within size buckets | +20.5% | -21.2% | +24.8% | +14.7% | 1/5 |
| W3-0211 | forecaster (4Q) + tilt | +30.8% | -22.0% | +43.7% | +13.1% | 3/5 |

(W3-0191..0204 ran on `truth_2026-12-10`, the rest on `truth_2026-12-11`; v1 is identical on both.)

### The binding constraint

1. **Return comes with drawdown, and the forecaster does not move that line up.** Books that pass the drawdown bar earn about +29-30% a year; every book that earns +33% or more falls 17-22%. No v2 book lies above v1 on both return and worst fall.
2. **The real constraint is the forecaster's stock selection in 2024-25, not risk control.** Every forecaster-first book earns +43% to +49% a year in 2021-23 and only +9% to +15% in 2024-25, below the Midcap 150's +14.5% and the Sensex's risk-adjusted return. Exposure control fixed the drawdown (E1: -15.3%) and the segment gate fixed 2021-23 (E2: -14.9%), but both left 2024-25 at +10%: cutting risk cannot add the return the picks did not make.
3. **What does hold in 2024-25 is insider buying.** The only books with a 2024-25 return of +17.5% or more and all five indices beaten are insider-led (v1 and its vetoes), and the 60/40 insider/forecaster books earn +21% to +24% in 2024-25 but fall 16.3-19.6%. Yet v1 itself failed 2026. So no signal we hold carries both 2024-25 and 2026.
4. **The co-fall is market-wide segment risk.** Size buckets, sector caps and correlation skipping changed nothing; only exposure control (E1) moved the worst fall inside the bar.

### What this means for v2

- No v2 candidate beats locked v1 on the 2021-25 tests; nothing replaces v1, and no new 2026 look is due.
- The forecaster needs to rank better in 2024-25, and its top picks need to stop changing when the data is corrected; this is W2's stability task (averaged refits, history from 2016, top-pick churn), now under way. When W2 delivers, re-test once: the W3-0214 book with E1 vol targeting (the only lever that met the drawdown bar), decided on 2021-23 and checked on 2024-25 and the 2016-20 holdout.
- Placebo evidence (N=1000, `D:/RealityEngine/w3/placebo_2026-12-10_laptop/`): v1 and the five earlier candidates all sit at about the 97th percentile of their shuffled-date nulls (p about 0.03), a conservative bound because a price-data defect (delisted DHFL joined to Piramal Finance under one entity, `price_anomalies_truth_2026-12-11.csv`) inflates the null's upper tail; W1 owns that fix.

## Plan 8 (pre-registered 10 Dec 2026, before any run): growth the price does not yet reflect

Why: the W2 forecaster still ranks future growth well in 2024-25 (rank IC about 0.59 for 2-quarter revenue), yet its top picks earned only +9% to +15% a year there (Synthesis 7). Accurate forecasts that do not pay suggest the market already prices the expected growth, so the edge to test is the part of growth the price has not yet absorbed.

Features (file `D:/RealityEngine/w3/features/growth_vs_price_features_20261210.parquet`, built from W2 predictions `D:/RealityEngine/forecaster/2026-12-10/` (expanding-window monthly refits, out of sample) and panel `panel_2026-12-11`; 99,281 rows, no duplicate keys):
- **R1 forecast revision** `r1_rev2q_revision` = `pred_rev_2q` at this month-end minus `pred_rev_2q` at the previous month-end for the same company (only when the two are 25-35 days apart). Higher = newly upgraded. Median 1,057 names a month in 2021-25.
- **R2 growth against price** `r2_growth_per_pe` = `pred_pat_4q` / trailing `pe_ratio` (panel, same month-end); loss-makers (P/E <= 0) and non-positive profit forecasts are dropped. Higher = more forecast profit growth per unit of price. Median 782 names.
- **R3 surprise against the forecaster** `r3_rev2q_surprise_rank` = percentile rank of the realised 2-quarter revenue growth (`target_rev_2q`) minus the percentile rank of the forecaster's own earlier prediction (`pred_rev_2q`), both ranked within the prediction month; one value per company and realised window (the earliest prediction for that window); usable from the first month-end strictly after the window's results date (`known_date_2q`) for at most 92 days. Ranks, not raw growth, because the forecaster is trained on ranks and raw targets have extreme outliers. Median 824 names; 0 rows used before their results date.

Trials (all on `truth_2026-12-11`, `panel_2026-12-11`; decided on learn 2021-23, checked on 2024-25; judged against all five indices and the Sensex's -16.4% worst fall):
1. Each of R1, R2, R3 in isolation: top 20 by the feature, equal weight, monthly, NIFTY 500 200-day all-cash gate, orders staged at 2% (same frame as v1); no tilt, veto or sleeve.
2. The best of the three, chosen by a rule fixed now: the highest learn-window Sharpe among those that beat all five indices in learn; if none does, the highest learn Sharpe. That book is then run once with E1's volatility targeting (`vol_target` 0.1735, lookback 60, at most 100% invested).
3. For every trial, log the decay ratio = 2024-25 CAGR / 2021-23 CAGR (level-of-growth books: about 0.3; v1: 0.48).
4. The 2016-2020 holdout is run when W2 extends predictions back to 2016 (not possible now: predictions start 2021-01).
No parameter is changed after a run; no sweeps.

### Plan 8 results (10 Dec 2026; trials W3-0223 to W3-0226, all pre-registered above)

| Trial | Book | 2021-23 / yr | 2024-25 / yr | 2021-25 / yr | Worst fall | Indices beaten (learn / check / prove) | Decay ratio |
|---|---|---|---|---|---|---|---|
| W3-0223 | R1 forecast revision | +11.2% | +9.4% | +10.7% | -27.6% | 0 / 1 / 0 | 0.84 |
| W3-0224 | R2 growth / P/E | +40.7% | +13.9% | +29.4% | -19.1% | 4 / 3 / 3 | 0.34 |
| W3-0225 | R3 surprise vs forecaster | +17.9% | +17.4% | +18.0% | -22.5% | 1 / 4 / 1 | 0.97 |
| W3-0226 | R2 + E1 vol target | +34.8% | +10.7% | +24.7% | -15.8% | 4 / 2 / 1 | 0.31 |
| v1 (W3-0205), reference | insider conviction | +38.3% | +18.2% | +29.9% | -14.2% | 5 / 5 / 5 | 0.48 |

Findings:
1. **Growth against price (R2) decays exactly like the level of growth** (0.34 vs about 0.30): cheap forecast growth paid in the 2021-23 rally and did not re-rate in 2024-25. Volatility targeting again fixed the drawdown (-15.8%) but not the 2024-25 return.
2. **Forecast revisions (R1) carry no edge**: month-to-month changes of a monthly-refit model are mostly refit noise, consistent with the earlier decisive-trigger study.
3. **Surprise against the forecaster (R3) is the only growth signal that does not fade** (decay 0.97; 2024 +31.7%), and in 2024-25 it beats four of five indices; it fails the 2021-23 decision half, so it is not promoted. Its pattern (weak in the broad 2021-23 rally, strong in the narrower 2024-25 market) is the opposite of level-of-growth, and like insider buying it held in 2024-25.
4. No Plan 8 book beats locked v1; nothing replaces v1 and no new 2026 look is due.

Proposed next family (to be pre-registered before running, decided on 2021-23): combine the two signals that held in 2024-25, insider conviction and R3 surprise (for example a 50/50 sleeve book), with and without E1; then the 2016-20 holdout once W2 extends history.

## Plan 9 (pre-registered 10 Dec 2026, before any run): insider buying + surprise against the forecaster

Why: insider conviction (v1) and R3 surprise against the forecaster (W3-0225) are the only signals that held in 2024-25 (+18.2% and +17.4% a year); v1 failed 2026 alone; R3 failed 2021-23 alone. Shivam (8 Dec): month-end core holdings plus event-triggered entries such as earnings surprise and promoter buying. All books: `truth_2026-12-11`, `panel_2026-12-11`, insider features `insider_features_truth_2026-12-11.parquet`, R3 from `growth_vs_price_features_20261210.parquet` (definition in Plan 8), NIFTY 500 200-day all-cash gate, orders staged at 2% of traded value, Rs 1 crore, cost and tax as v1.

- **P9a** sleeves, rebalanced at month-end: 50% insider conviction (`buy_to_prior_holding_3m`, top 10, equal weight) + 50% R3 (`r3_rev2q_surprise_rank`, top 10, equal weight); 20 names in all.
- **P9b** = P9a + E1 volatility targeting (`vol_target` 0.1735, lookback 60, at most 100% invested).
- **P9c** insider sleeve 50% at month-end as in P9a, plus an EVENT-TRIGGERED R3 sleeve (50% of capital) that needs a new engine option, fixed now:
  - Entry: a company enters on the first trading session after the session that publishes the result completing its realised 2-quarter window (`known_date_2q`, 15:30 IST cutoff as elsewhere) when its surprise value is in the top fifth, i.e. at or above the 80th percentile of all surprise values whose results became known in the trailing 92 calendar days up to and including that session (point in time).
  - Hold: 63 trading sessions from entry (about 3 months), then exit at that session's open; no re-entry for the same realised window; a later window can re-trigger.
  - Size: the sleeve's capital is split equally among its open positions, at most 10 at once (a trigger with 10 open is skipped and counted); unused sleeve capital stays in cash.
  - It obeys the same eligibility (ADV, price), the 2% staged execution and the NIFTY 500 gate (when the gate is off the sleeve goes to cash like the core; triggers that arrive while it is off are skipped and counted).
- Decision: learn 2021-23 must beat all five indices on CAGR, Sharpe and drawdown, with the worst fall within the Sensex's -16.4%; then check 2024-25. Every run is counted. No parameter is changed after a run.
- If one book passes both halves it becomes the v2 candidate: recompute independently, lock per `V1_LOCK_RUNBOOK.md` and take its one blind 2026 run. The 2016-20 holdout waits for W2's earlier history (R3 needs predictions).

### Plan 9 results (10 Dec 2026; trials W3-0227 to W3-0229, all pre-registered above)

| Trial | Book | 2021-23 / yr (decides) | 2024-25 / yr (checks) | 2021-25 / yr | Worst fall | Beaten learn / check / prove |
|---|---|---|---|---|---|---|
| W3-0227 | P9a insider + R3, month-end | +30.8% | +23.3% | +27.6% | -15.5% | 2 / 5 / 5 |
| W3-0228 | P9b = P9a + vol target | +29.4% | +17.7% | +24.5% | -13.8% | 2 / 5 / 5 |
| W3-0229 | P9c insider + event-triggered R3 | +35.6% | +11.7% | +25.4% | -16.2% | 5 / 2 / 5 |
| W3-0205 | v1 (locked), reference | +38.3% | +18.2% | +29.9% | -14.2% | 5 / 5 / 5 |

Findings:
1. **No Plan 9 book passes both halves, so there is no v2 candidate and no new 2026 run.** P9a/P9b fail 2021-23 (they lose the small and mid-cap indices in the 2021 rally: +25.9% vs about +46%); P9c fails 2024-25.
2. **Month-end insider + surprise (P9a) is the strongest 2024-25 book tested** (+23.3% a year, all five indices beaten, worst fall -12.1%) and beats all five over 2021-25, but it is weaker than v1 in 2021-23.
3. **The event sleeve fills on a first-come basis**: with 10 slots and about 700 qualifying events a year it entered only 167 of 3,532 and skipped 2,562 because it was full, so it held early reporters rather than the strongest surprises. That design, fixed in advance, was not changed after the run.
4. Every v2 family so far shows the same split: what wins the 2021-23 rally (insider conviction, forecast growth) fades in 2024-25, and what holds in 2024-25 (surprise against the forecaster) lags the 2021-23 rally. v1 remains the only book that passed both halves, and it failed 2026.

## Plan 10 (pre-registered 10 Dec 2026, before any run): ranked event entry and regime diversification

Same data, frame and decision rule as Plan 9 (`truth_2026-12-11`, `panel_2026-12-11`; NIFTY 500 200-day all-cash gate; staged 2%; decide on learn 2021-23 = beats all five and worst fall within -16.4%; then check 2024-25; 2021-25 reported; every run counted; nothing changed after a run).

- **P10a ranked event sleeve** (mechanism fix for P9c's first-come fill; needs an engine option, built and checked before the run): 50% insider conviction (top 10, month-end) + 50% event sleeve on R3 surprise, entered in **results-season batches**. Season for quarter end Q: results with `known_at` in (Q, Q + 45 days] for June, September and December quarters and (Q, Q + 60 days] for March quarters (the SEBI filing deadlines). On the first trading session after the season closes, rank that season's surprises (only events whose `known_at` falls in the season, known by then), and fill the sleeve's 10 slots from the top among eligible names (eligibility at the month-end strictly before the entry session). Slots are 10 and the planned hold is 63 trading sessions as in P9c; the previous batch's positions that are still open at the next batch entry are exited at that entry session (so a batch is never blocked by the one before). Equal split of the sleeve's capital; no top-fifth threshold (the rank does the selecting).
- **P10b regime blend**: a fixed 50/50 blend of v1 (insider conviction, top 20) and P9a (insider top 10 + R3 top 10), with monthly target weights summed: sleeves insider top 20 at 50%, insider top 10 at 25%, R3 top 10 at 25% (a name in both insider sleeves holds both weights). No switching rule.
- **P10c** = P10b + E1 volatility targeting (0.1735, 60).

## Standing note: we have tested only two market regimes (written 10 Dec 2026)

Every v2 result so far rests on 2021-23 (a broad small and mid-cap rally) and 2024-25 (a narrower, choppier market), and v1's blind 2026 run added a third, V-shaped year that it failed. Signals that win one regime fade in the other (Plans 7-9). The 2016-2020 period adds the 2018-19 small-cap fall and the 2020 crash and recovery; the 2010-2015 history adds more. Testing across them needs these inputs back to at least 2016 (what the stores hold now in brackets):

| Family | Needs back to 2016 | Held now | Owner |
|---|---|---|---|
| v1 insider conviction (W3-0205), insider sleeves of P9/P10 | insider trades (NSE, BSE), prices, ADV, market cap, the NIFTY 500 TRI for the gate | NSE insider from 2015-11, BSE insider 2017-02..2022-07, prices from 2010; NIFTY 500 / Midcap 150 / Smallcap 250 TRI only from 2019-01 (holdout used a Sensex gate) | W1 (index TRI back to 2016), W4 |
| Forecaster books (D3, Plans 7, 8: R1, R2) | W2 predictions from 2016, which need quarterly results, annual reports, decks and calls from about 2013 for training history and year-on-year inputs | W2 predictions from 2021-01; results from 2017-06; annual-report facts from 2019-07; deck facts from 2021-01 | W2 (history extension), W8 (annual-report text and open-model extraction), W4 |
| R3 surprise against the forecaster (Plans 8-10) | W2 predictions and realised targets with results dates from 2016 | from 2021-01 | W2 |
| Event features (order wins, fund raises, adverse filings; W3-0194..0204) | BSE announcements from 2016 | from 2020-01 | W4 backfill |
| W7 quantities (order book, capacity use) | annual-report and deck facts from 2016 | 2019-07 / 2021-01 | W8, W7 |
| Composite segment gate (E2) and Midcap/Smallcap gates | NIFTY Midcap 150 and Smallcap 250 TRI from 2016 | from 2019-01 | W1 |
| Volatility targeting (E1) | Sensex TRI | from 2010 (enough) | none |

Priority for cross-regime tests: (1) NIFTY 500, Midcap 150 and Smallcap 250 TRI back to 2016 (cheap; unblocks every gate test in the 2018-19 fall); (2) BSE insider coverage after 2022-07 and before 2017-02; (3) W2 predictions back to 2016 (largest; unblocks the forecaster, R3 and Plan 9-10 holdouts).

## The drawdown bar changed after the v2 results were seen (10 Dec 2026)

Shivam changed acceptance item 2 on 10 Dec 2026 (`24ad5ec4`, `tasks/OBJECTIVE.md` section 2, FRAMEWORK amendment): the worst fall is now compared with the shallower of the NIFTY Midcap 150 and NIFTY Smallcap 250 falls over the same period (2021-23 -21.1%, 2024-25 -20.9%, 2021-25 -21.1%: Midcap 150 each time), not with the Sensex (-16.4%). Raw and risk-adjusted return must still beat all five indices in both halves after cost and tax. **This change was made after the v2 trial results had been seen**, so it can favour books already known to fall 16-21%; the blind 2026 run stays the deciding test for any candidate, and every trial is still reported against the Sensex bar too.

All 225 trials with full window tables were re-judged from their post-mortems (`D:/RealityEngine/w3/robustness/rejudge_new_dd_bar_20261210.csv`): 41 pass both halves under the old Sensex bar, 68 under the new bar. Most are on the retired `truth_2026-12-08` snapshot and are not acceptance evidence. Those on the rebuilt data:

| Trial | Snapshot | Book | 2021-23 | 2024-25 | 2021-25 / Sharpe / worst fall | Old bar (both halves) | New bar (both halves) |
|---|---|---|---|---|---|---|---|
| W3-0205 | 12-11 | v1 (locked; failed 2026) | +38.3% | +18.2% | +29.9% / 1.68 / -14.2% | pass | pass |
| W3-0207 | 12-11 | v1 + re-entry above 50-day mean | +38.5% | +15.0% | +28.6% / 1.60 / -17.8% | fail | pass |
| W3-0230 | 12-11 | P10b blend (12-10 R3) | +35.0% | +20.6% | +29.0% / 1.63 / -13.8% | pass | pass |
| W3-0231 | 12-11 | P10c blend + vol target | +34.3% | +16.7% | +26.9% / 1.62 / -13.3% | pass | pass |
| **W3-0232** | 12-11 | **P10b-S blend (W2 stable surprise)** | +37.8% | +21.1% | **+30.8% / 1.74 / -13.5%** | pass | pass |
| W3-0191 | 12-10 | 60% insider / 40% forecaster, NIFTY 500 gate | +43.2% | +23.0% | +34.6% / 1.79 / -19.6% | fail | pass |
| W3-0192 | 12-10 | 60/40, Midcap gate | +42.8% | +21.4% | +33.7% / 1.76 / -17.3% | fail | pass |
| W3-0193 | 12-10 | 60/40, Smallcap gate | +37.4% | +21.0% | +30.4% / 1.68 / -16.3% | pass | pass |
| W3-0200 / 0201 | 12-10 | 60/40 with 20 forecaster names (+ order sleeve) | +40.5% / +40.2% | +23.9% / +24.2% | +33.4% / 1.79 / -17.9% | fail | pass |
| W3-0203 / 0204 | 12-10 | v1 + broad / narrow adverse veto | +37.7% / +35.7% | +17.5% / +19.1% | +29.2% / 1.63 / -14.7%; +28.8% / 1.63 / -13.9% | pass | pass |

v2 candidate (rule logged before its run): **P10b-S (W3-0232)**, which passes both halves under both bars and beats v1 on 2021-25 return, Sharpe and worst fall. It is locked and gets its one blind 2026 run once the independent checker supports sleeve books. Whether the other new-bar passers also get a 2026 run is put to the orchestrator: several are v1 variants whose 2026 path is already partly known from v1's look, and each extra 2026 look weakens 2026 as a test.

### Plan 10 results and the 2026 lock queue (10 Dec 2026)

| Trial | Book | 2021-23 | 2024-25 | 2021-25 / Sharpe / worst fall | Both halves, old bar | Both halves, new bar | 2026 look |
|---|---|---|---|---|---|---|---|
| W3-0230 | P10b blend (12-10 R3) | +35.0% | +20.6% | +29.0% / 1.63 / -13.8% | pass | pass | no (superseded by P10b-S) |
| W3-0231 | P10c blend + vol target | +34.3% | +16.7% | +26.9% / 1.62 / -13.3% | pass | pass | no (overlay not needed) |
| **W3-0232** | **P10b-S blend, W2 stable surprise** | +37.8% | +21.1% | **+30.8% / 1.74 / -13.5%** | pass | pass | **yes: insider + surprise family** |
| W3-0233 | 60/40 insider + W2 stable forecaster | +41.7% | +25.8% | +34.9% / 1.79 / -17.8% | fail (drawdown) | pass | **yes: insider + forecaster family** |
| W3-0234 | P10a season-batch surprise sleeve | +41.1% | +17.3% | +30.9% / 1.69 / -14.0% | pass | pass | no (same family as P10b-S, chosen first; event sleeves cannot be independently recomputed yet) |

Ranking each results season's surprises (P10a) fixed P9c's first-come fill (2024-25 +17.3% vs +11.7%). Two books are queued to lock, one per family (orchestrator decision): P10b-S and W3-0233. Both are sleeve books, so the lock waits for the independent checker's score-sleeve support. P10b-S's lock note will state that half of it is v1, whose 2026 path is already known (-9.9%); its 2026 result will be reported per sleeve as well as for the blend.

### Pre-registered 10 Dec 2026 (before the run): smoothed forecaster score in the insider + forecaster family

W2 merged 3-month smoothed scores (`40bf282f`; `score_*_smooth3` = mean of t, t-1, t-2 in `forecaster_scores_stable_truth_2026-12-11.parquet`; top-50 overlap 55% to about 71%). One counted trial: W3-0233's spec exactly, with `score_rev_4q` replaced by `score_rev_4q_smooth3`. It replaces W3-0233 in the lock queue only if, before W3-0233's 2026 look, it (a) passes both halves under the new bar and (b) beats W3-0233 on 2021-25 on CAGR and on Sharpe with a worst fall no deeper (W3-0233: +34.9% / 1.79 / -17.8%). Otherwise W3-0233 stays. The two queued lock specs (W3-0232, W3-0233) are not changed.

Result (W3-0235): +42.1% / +24.3% / +34.4% (2021-23 / 2024-25 / 2021-25), Sharpe 1.80, worst fall -14.6%; passes both halves under both bars. It does **not** replace W3-0233 under the rule above: 2021-25 CAGR is 0.5 point lower (+34.4% vs +34.9%), although its Sharpe is 0.01 higher and its worst fall 3.2 points shallower. W3-0233 stays in the lock queue.

### Blind 2026 runs of the two v2 locks (10 Dec 2026)

| Lock | Book | 2021-25 / Sharpe / worst fall | 2026 (to 4 Dec) / Sharpe / worst fall | Indices beaten in 2026 | 2026 P&L by sleeve (Rs) |
|---|---|---|---|---|---|
| v1 (W3-0206) | insider top 20 | +29.9% / 1.68 / -14.2% | -9.9% / -0.93 / -14.7% | 0/5 | one sleeve |
| v2a (W3-0236) | P10b-S: v1 50% + insider top 10 25% + stable surprise 25% | +30.8% / 1.74 / -13.5% | -11.2% / -1.11 / -16.1% | 0/5 | v1 half -4,07,562; insider top 10 -75,339; surprise -4,75,852 |
| v2b (W3-0237) | insider top 10 60% + stable forecaster 40% | +34.9% / 1.79 / -17.8% | -5.8% / -0.47 / -13.1% | 0/5 | insider -1,05,289; forecaster -3,37,554 |

2026 indices: NIFTY Smallcap 250 +9.4%, BSE 250 SmallCap +6.8%, NIFTY Midcap 150 +2.3%, BSE Sensex -0.9%, BSE IPO +33.1%. Both v2 results were recomputed independently by `strategy_check` (identical); v2a's v1 half was not blind (v1's 2026 path was known). All three locked versions lost money in 2026 while the small and mid-cap indices rose; the shared elements are the small/mid growth exposure and the NIFTY 500 200-day gate, which held cash through both 2026 rebounds. Combining the 2021-23 signal (insider) with the 2024-25 signals (surprise, forecaster) did not produce a book that survives a third regime. Next versions need evidence from more regimes (the 2016-2020 inputs in the standing note), not more combinations tested on the same two.

## Gate study 2016-20 (descriptive, no trial; 10 Dec 2026)

The NIFTY 500 200-day all-cash gate is the element shared by all three failed 2026 looks. Studied on the new index TRI history (`D:/RealityEngine/w3/indices/index_history_2010_2026.parquet`, `INDEX_HISTORY.md`); state at the close, traded at the next open as in the engine. It is studied here only; it is never tuned on 2026.

| Episode | NIFTY 500 trough | Gate back on | Days after trough | Rise missed before re-entry: NIFTY 500 / Smallcap 250 / Midcap 150 |
|---|---|---|---|---|
| 2018-19 small-cap fall | 2018-10-26 | 2018-12-19 | 54 | +9.9% / +9.7% / +10.6% |
| 2020 crash | 2020-03-23 | 2020-07-17 | 116 | +42.9% / +41.6% / +39.4% |
| 2026 (for reference only) | 2026-03-30 | 2026-05-06 | 37 | +12.7% / +20.6% / +16.1% |

Gate off on 273 of 1,096 sessions in 2016-07-29..2020-12-31, 199 in 2021-25 and 111 in 2026 (to 4 Dec). Findings:
1. **It misses small-cap-only falls.** In 2018-19 the Smallcap 250 fell 42% (Jan 2018 to Aug 2019) while the NIFTY 500 gate stayed mostly on (its long off spell began only on 2018-09-24): a NIFTY 500 trend does not see a small-cap bear, the failure mode of v1's 2016-20 holdout (-60.6%).
2. **It re-enters late after V-shaped bottoms.** After the 2020 crash it waited 116 days and missed about +40% across all three indices; in 2026 it missed +13% to +21%.
3. These are properties of a slow trend filter in fast regimes; any gate change for v3 must be justified on 2016-20 and 2021-25 under the multi-regime protocol (`FACTOR_LOOP.md`), never on 2026.

Next (for v3, pre-register before running): engine holdout runs need the 2016-20 indices in the snapshot `index_tri` (requested from W1) or a `factor_loop --index-history` override; then test, on 2016-20 + 2021-23 + 2024-25 together, a small/mid-segment gate (composite of Midcap 150 + Smallcap 250, already an engine option) against the NIFTY 500 gate with v1's signal and with price / delivery / NSE insider / SAST signals.

## Plan 11 (pre-registered 10 Dec 2026 18:45 IST, before any run): v3 gate family under the multi-regime protocol

Rules: `FACTOR_LOOP.md` "Multi-regime protocol for v3 and later". Signal and economics fixed to v1 (`D:/RealityEngine/w3/specs/v1_final_20261211_single.json`: `buy_to_prior_holding_3m` top 20, equal weight, staged 2% / 10 sessions); only the gate differs.

| Member | Gate (`index_gate`, all_cash, confirm 1) |
|---|---|
| P11a | NIFTY 500, 200-day SMA (v1 as locked) |
| P11b | composite [NIFTY MIDCAP 150, NIFTY SMALLCAP 250], 200-day SMA |

Periods, all three required to pass the 10 Dec bar (CAGR and Sharpe above all five indices after cost and tax; worst fall no deeper than the shallower of Midcap 150 / Smallcap 250):
1. Holdout 2016-07-29..2020-12-31 (`phase="holdout"`): snapshot `truth_2026-12-08`, panel `D:/RealityEngine/w3/features/minimal_panel_2015_2020.parquet`, features `insider_features_holdout_2015_2020.parquet`, indices from `--index-history D:/RealityEngine/w3/indices/index_history_2010_2026.parquet` (or the snapshot `index_tri` if W1 has ingested it first; the verdict names which). Proxies and price-only series labelled as in `INDEX_HISTORY.md`. Sub-periods 2018-01-01..2019-08-31 and 2020 reported, not bars.
2. Learn 2021-23 and check 2024-25: snapshot `truth_2026-12-11`, panel `panel_2026-12-11`, insider features `insider_features_truth_2026-12-11.parquet`.

Decision: a member is a v3 candidate only if it passes all three. If both pass, take P11a (base) unless P11b beats it on CAGR and Sharpe in both 2016-20 and 2021-23 with no deeper worst fall. If neither passes, the gate family is closed for v1's signal and the next family is price / delivery / deal / NSE insider + SAST signals on 2016-20 (fundamentals pre-2021 = survivor-only). No 2026 look unless all three pass; any 2026 look states that 2026 has been seen three times by this family. Each run counts as one trial.

### Plan 11 results so far (10 Dec 2026)
| Member | Trial | Learn 2021-23 (CAGR / Sharpe / worst fall) | Check 2024-25 | Prove 2021-25 | 2016-20 holdout |
|---|---|---|---|---|---|
| P11a NIFTY 500/200 | W3-0205 (2021-25, existing run, same spec and data); W3-0239 (holdout) | +38.3% | +18.2% | +29.9% / 1.68 / -14.2% | +2.6% / 0.24 / -51.1%, 0/5 |
| P11b Midcap150+Smallcap250/200 | W3-0238 (2021-25); W3-0240 (holdout) | +38.4% / 2.10 / -12.3%, 5/5 | +14.9% / 0.93 / -12.4%, 5/5 (Midcap 150 +14.5%) | +28.5% / 1.63 / -12.4% | +5.0% / 0.41 / -46.2%, 0/5 |

Holdout indices 2016-07-29..2020-12-31 (from `index_history_2010_2026.parquet`, sha256 e8bb58c6…; BSE 250 SmallCap spliced to NIFTY Smallcap 250 before 2017-12-01): Smallcap 250 +6.6% / -59.8%, BSE 250 SC +7.2%, Midcap 150 +12.5% / -43.1%, Sensex +13.9%, BSE IPO +21.0%. Bar for the worst fall: -43.1% (Midcap 150); both books are deeper.

Sub-periods (after cost and tax, return / worst fall):
| Period | P11a | P11b | Smallcap 250 | Midcap 150 | Sensex |
|---|---|---|---|---|---|
| 2018-01..2019-08 small-cap fall | -42.0% / -46.9% | -26.7% / -32.7% | -37.4% / -42.0% | -20.5% / -24.4% | +12.2% / -14.1% |
| 2020 crash and recovery | +22.2% / -15.6% | +13.0% / -20.6% | +25.5% / -43.5% | +25.1% / -38.5% | +16.6% / -38.0% |

**Decision (pre-registered rule): Plan 11 CLOSED, no v3 candidate.** Neither gate passes 2016-20 (0/5 each). The segment gate cuts the 2018-19 loss by 15 points but still loses more than Midcap 150 and misses part of the 2020 rebound. The binding problem in 2016-20 is v1's insider signal itself, not the gate: with either gate it earns +2.6% to +5.0% a year against +6.6% to +21.0% for the indices. The gate family is closed for v1's signal; next, per the pre-registration, is price / delivery / deal / NSE insider + SAST signals tested on 2016-20 first (fundamentals before 2021 = survivor-only). No 2026 look.

## Plan 12 (pre-registered 10 Dec 2026 19:30 IST, before features are built or any run): non-fundamental signals, 2016-20 first

Why: Plan 11 showed v1's insider signal fails 2016-20 under either gate. Rules: `FACTOR_LOOP.md` multi-regime protocol. Data held from 2010 (checked on `truth_2026-12-08`): NSE delivery % 2010-2026 (7.1M rows), NSE deals 2010-2026 (214k), BSE deals 2010-2026 (285k), NSE SAST from 2015-04 (52k). No fundamentals (survivor-only before 2021).

Features, one value per (entity, panel date), using only data known on or before that date (`known_at_utc` where the table has it, else the trade date), same code on both snapshots:
| Member | Feature | Definition (sessions) |
|---|---|---|
| S1 | `mom_12_1` | adjusted close return from t-252 to t-21 |
| S2 | `neg_vol_252` | minus the standard deviation of daily adjusted returns over 252 (low volatility scores high) |
| S3 | `high52_prox` | adjusted close / max adjusted close over 252 |
| S4 | `deliv_shift_20_120` | mean NSE delivery % over 20 minus mean over 120 (EQ series) |
| S5 | `deal_net_63_to_adv` | (bulk + block buy value minus sell value, NSE + BSE, by ISIN) over 63, divided by 63 x `adv_20d` |
| S6 | `sast_net_126` | count of NSE SAST acquisition disclosures minus disposal disclosures over 126 |

Book for every member: v1 economics (top 20, equal weight, staged 2% / 10 sessions, cost and tax), direction +1, gate = composite [NIFTY MIDCAP 150, NIFTY SMALLCAP 250] 200d all-cash (the Plan 11 gate with the smaller 2016-20 worst fall; fixed now, not tuned per member). Periods: holdout 2016-07-29..2020-12-31 (`truth_2026-12-08`, `minimal_panel_2015_2020`, `--index-history`), learn 2021-23 and check 2024-25 (`truth_2026-12-11`, `panel_2026-12-11`).

Decision: a member is a v3 candidate only if it passes all three periods under the 10 Dec bar. If several pass, take the highest of min(2016-20 Sharpe, 2021-23 Sharpe); 2024-25 only checks. A feature with under 60% coverage of panel entity-months in any period is reported as not testable, not run. Six trials, counted in the family-wise BH test. No combination trials until single signals are read; no 2026 look unless all three periods pass.

### Plan 12 amendment (10 Dec 2026 20:45 IST, before any Plan 12 run; no outcome seen)
The independent feature check (task c6a040a4) found broken adjusted prices in the source series: six holdout entities with `cum_price_factor` swinging up to 12 orders of magnitude with no corporate action (INE861A, INE655I, INE292A, INE213M, INE744I, INE533D; INE861A, INE292A, INE224E also in `truth_2026-12-11`), an unapplied consolidation (INE462D, 2019-02-21) and relisting splices after 379-396-day gaps (INE551C, INE140C). A top-20 `mom_12_1` list would hold such a name on 35-58 of 60 holdout month-ends. Data-hygiene rule added to all six features (not a tuning choice; same for every member): a feature value is NaN (so the name cannot be picked) when, inside that feature's lookback window, (a) any single observation-to-observation adjusted return is above +900% or below -90%, (b) any gap between observations exceeds 60 calendar days, or (c) the entity's `cum_price_factor` changes more than 3 times in the window with no `corp_action` row. Names whose prices break after purchase remain a residual risk, reported in each post-mortem. W1 is asked to fix the series in the next snapshot.

## Plan 14 (pre-registered 10 Dec 2026 21:50 IST, before any run): W7 sector event feature (Shivam approved the trial)

Feature: `D:/RealityEngine/ontology/w7_sector_event_feature.parquet` (merged 1e39ef04, PIT check 2 PASS; `EVENT_SPOTTER.md`), column `w7_sector_event_12m`, 2019-01..2025-12. It has no 2016-18 rows, so the multi-regime protocol's 2016-20 period cannot be tested: these are research trials, **not v3 candidates**, and no 2026 look follows whatever the result. Book: v1 economics (top 20, equal weight, staged 2% / 10 sessions, cost and tax), composite [NIFTY MIDCAP 150, NIFTY SMALLCAP 250] 200d gate, snapshot `truth_2026-12-11`, panel `panel_2026-12-11`.
| Member | Score |
|---|---|
| P14a | `w7_sector_event_12m` alone (+1) |
| P14b | composite of `w7_sector_event_12m` (+1, weight 1) and `buy_to_prior_holding_3m` (+1, weight 1) |
Read: learn 2021-23 and check 2024-25 against the 10 Dec bar; P14b is compared with P11b (W3-0238, same gate and insider signal alone). Two trials, counted.

Timing note: the Plan 14 text above was written to this file at 21:50 IST before the runs, but its commit collided with W7's staged Plan 13 merge (b8ecd9ae carries the Plan 14 message but W7's merge content), so the text is committed only now, after the runs. Spec file `D:/RealityEngine/w3/specs/plan14_w7_sector.json` matches it.

### Plan 14 results (10 Dec 2026)
| Member | Trial | Learn 2021-23 (CAGR / Sharpe / worst fall) | Check 2024-25 | Prove 2021-25 | Placebo p |
|---|---|---|---|---|---|
| P14a sector event 12m alone | W3-0241 | +16.0% / 0.92 / -16.5%, 0/5 | -2.4% / -0.05 / -17.0%, 0/5 | +8.5% / 0.55 / -17.0% | 0.95 |
| P14b sector event + insider | W3-0242 | +22.6% / 1.43 / -12.8%, 0/5 | +5.0% / 0.39 / -14.5%, 0/5 | +15.2% / 1.00 / -17.7% | 0.38 |
| reference P11b insider alone | W3-0238 | +38.4% / 2.10 / -12.3% | +14.9% / 0.93 / -12.4% | +28.5% / 1.63 / -12.4% | 0.05 |

Both fail: the W7 sector event exposure does not make a monthly top-20 book (P14a loses to every index; placebo p 0.95), and adding it to the insider signal cuts the insider book's return by about 16 points in 2021-23 and 10 in 2024-25. W7's event-study edge (24-month neutralised returns) does not carry into this book format. Closed; no further trials on this feature without a new pre-registered design from W7.

### Plan 12 amendment 2 (10 Dec 2026, before any Plan 12 run; no outcome seen)
The re-check (task cdbe6eab) found amendment 1 implemented exactly but still leaky: defect names led the holdout top-20 `mom_12_1` on 25 of 60 month-ends through two mechanisms below its thresholds: consolidations recorded in `corp_action` with no factor and never applied (a +450% to +900% one-print jump, e.g. INE713D, INE365S), and one to three factor steps with no corporate action (e.g. INE005D x4 then x5, INE414B x2). Rule (c) is replaced and a rule (d) added, both by mechanism, not by tuning a threshold: (c') any `cum_price_factor` change with no `corp_action` ex-date within 3 sessions either side trips; (d) any `corp_action` row (any kind) with a null or missing factor whose ex-date lies in the window trips. (a) and (b) unchanged. Rows with fewer than 252 observations apply the rules to the observations they have (stated in `PLAN12_FEATURES.md`). If a re-check still finds a defect name leading top-20 picks on more than 5 of 60 month-ends, Plan 12 waits for W1's fixed price series instead of a third rule change.

### Plan 12 amendment 2, correction (10 Dec 2026, before any Plan 12 run; only coverage counts seen, no outcome)
Rule (d) as worded ("any kind") also trips on every dividend: `corp_action.factor` is null for all 22,408 dividends, 690 rights and 224 restructures since 2014, so it blanked 48% of holdout rows and 70-79% of recent rows. That was a wording error; the defect mechanism found was share-count actions never applied. Corrected (d): a `corp_action` row of kind `consolidation`, `split` or `bonus` with a null factor whose ex-date lies in the window trips (since 2014: 64 consolidations and 2 bonuses, 0 splits). Rule (c') still covers any unexplained factor step. Dividends are carried separately (`div_factor`) and are not price defects.

## Synthesis 8: trials W3-0223 to W3-0242 (10 Dec 2026, every-20-trials review)

**What ran.** Plan 8 (W3-0223..0226, growth-signal variants), Plan 9 (0227..0229, insider + surprise sleeves), Plan 10 (0230..0235, blends, season batches, smoothing), the two v2 locks and their blind 2026 looks (0236 v2a -11.2%, 0237 v2b -5.8%; both 0/5), Plan 11 (0238..0240, v3 gate family) and Plan 14 (0241..0242, W7 sector event feature).

**Recurring strengths.**
1. Insider conviction (`buy_to_prior_holding_3m`) is the only signal that keeps passing 2021-23 and 2024-25 in isolation (v1, P11b W3-0238: +38.4% / +14.9%, worst fall -12.4%).
2. The checking chain works: every lock recomputed exactly by an independent checker, every engine change merged only after a non-author check; nine defects caught before any result depended on them today alone.

**Recurring mistakes.**
1. **Fitting to two regimes.** Everything that passed 2021-25 failed 2026 (v1, v2a, v2b) and, tested now, v1's signal fails 2016-20 (W3-0239 +2.6%, W3-0240 +5.0% a year vs indices +6.6% to +21.0%; worst falls -51% / -46%). The 2021-25 edge of the insider signal is regime-bound, not a law.
2. **Combining before isolating.** Plans 8-10 and 14 stacked sleeves and overlays on one signal; adding W7's sector feature to insider cut returns by 10-16 points (W3-0242). Combinations of an unproven second signal only dilute.
3. **Trusting the price series.** Plan 12's checks found broken adjusted prices in the small, illiquid tail (factors swinging by up to 1e12, unapplied consolidations, a 1.5:1 bonus stored as 5:1). Any top-N ranking on price features picks these first. Earlier price-feature trials on the 12-08 snapshot (W3-0001 `mom_12_1` and later momentum books) may have been affected; they are not relied on.

**The flaw in the approach.** We searched for a strategy that beats indices in 2021-25 and only afterwards asked whether it survives other regimes. The multi-regime protocol (FACTOR_LOOP.md, 10 Dec) fixes the order: decide on 2016-20 and 2021-23 together, check on 2024-25, blind periods held back. The next family (Plan 12: momentum, low volatility, 52-week high, deals, SAST) is waiting only for W1's repaired price series; its features are built and verified.

Counts: W3 trials 242; 2026 looked at 3 times by one family; blind periods 2010-15 and H1 2027 untouched.
