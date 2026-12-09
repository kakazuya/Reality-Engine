# W3 factor loop: pre-registered trial plan (written 9 Dec 2026, before any trial is run)

Purpose: fix the order and the rules of the loop before results exist, so no trial is chosen after seeing Prove numbers without being logged. Engine: `reality_engine/research/factor_loop.py` (T-275). Data: `truth_2026-12-08` and `D:/RealityEngine/t260_v5/forward_panel.parquet` until W1 announces the rebuilt snapshot; every accepted result is re-run there.

## Fixed rules for every trial
- Long only, ₹1 crore, 15-30 names, monthly review, ADV20 >= ₹50 lakh, price >= ₹10, position <= 10% of ADV (2% a session over 5 sessions), cost 0.30% round trip, tax per `tax_rules`.
- Windows: learn 2021-2023, check 2024-2025, prove = both. 2026 untouched until a version is locked.
- Verdict against each of the five indices separately: CAGR, Sharpe, max drawdown, in learn, check and prove. Bar to pass: all five.
- Each trial: ledger row (engine), post-mortem with Why and Next filled (no TODO), and every 20 trials a synthesis in `docs/research/TRIAL_SYNTHESIS.md`.
- Decisions made on learn (2021-2023) first; check (2024-2025) is looked at after the choice, and a variation made after seeing check numbers is a new, counted trial.
- Features are used only if known at the signal date (`known_at`).

## Phase 0: baselines (what "no skill" looks like)
- B0 liquid universe, equal weight, top-N by ADV; B1 random 20 names each month (average of 20 seeds is one trial); B2 equal weight of the whole eligible universe.

## Phase 1: each information source alone (top-20 by one score, equal weight)
1. insider net buying / market cap, 3 and 6 months (T-276 features); insider cluster flag.
2. promoter net selling as a veto on B0 (promoter_chg_4q, T-276 flag).
3. earnings surprise / PEAD: `pat_accel`, `q_pat_yoy`, `ttm_pat_yoy`.
4. value: `fwd_ey_1y_secz`, `earnings_yield_recurring`, `fwd_value_rank`.
5. momentum: `mom_12_1`; reversal `reversal_1m`.
6. quality: `roe`, `ocf_to_pat`, `op_margin`, `op_margin_chg`.
7. growth: `ttm_rev_yoy`, forecast growth (`est_pat_1y` / ttm).
8. flows and ownership: `delivery_3m`, `promoter_chg_1q`, FII/DII regime as a cash gate.
9. order wins, fund raises, capex events (T-277).
10. W2 growth-forecaster scores (when `D:/RealityEngine/objective/W2_log.md` says they are ready).
11. size and low volatility (`size`, `vol_12m`) as controls.

## Phase 2: combinations of the Phase 1 winners (score = average percentile; veto = hard filter)
Pairs, then triples of sources whose isolated post-mortems show a distinct reason to work (different information, low overlap in holdings). Each combination states why it should add something the parts lack.

## Phase 3: permutations
Number of names (15-30), rank buffer, weighting, rebalance timing, cash rule, trailing stop, holding period; remove one data point at a time from the best combination. Each is a counted trial; none is tuned on check or 2026.

## What counts as a flaw in the approach (Shivam: if nothing beats the benchmark, the approach is flawed, not the trial count)
If after Phase 1 and 2 no trial beats even the Sensex on both Sharpe and drawdown, stop adding trials and write the flaw analysis in the synthesis: likely suspects are the universe (ADV cut leaves too few small names), costs and tax on turnover, the learn window being a bull run the indices already captured, forward fundamentals not predicting price, or point-in-time loss in the data.
