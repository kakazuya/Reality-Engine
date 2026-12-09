# Strategy clean-room recomputation (T-293)

Clean-room reimplementation of locked candidate v1 ("W3-0115" in the
ledger): `reality_engine/research/strategy_cleanroom.py`, built only
from the written brief in
`D:/RealityEngine/objective/briefs/T-293_cleanroom.md`, `tasks/OBJECTIVE.md`
§2, `tasks/FRAMEWORK.md` §§2–3, the money/universe/tax/engine-v2/engine-v3
sections of `docs/research/FACTOR_LOOP.md`, and the data (snapshot
`px_daily`/`index_tri`/`tax_rules`, panel parquet, insider-feature
parquet). The forbidden engine/checker files listed in the brief were
not opened, read, grepped, diffed or imported. The real ledger and
live stores were not written; the snapshot is opened read-only.

Run:

```powershell
$env:PYTHONPATH='.'
python -m reality_engine.research.strategy_cleanroom run `
  --snapshot <truth_2026-12-08.duckdb> --panel <forward_panel.parquet> `
  --features <insider_features_truth_2026-12-08.parquet> --out result.json
```

Tests (hand-computed two-stock staged book, FY tax refund, ADV20):

```powershell
python -m pytest -q reality_engine/tests/test_strategy_cleanroom.py
```

## Primary (literal) result

Capital Rs 1 crore, top-20 equal weight by `buy_to_prior_holding_3m`,
daily NIFTY 500/200-day gate, staged fills at 2% of previous-session
traded value over at most 10 sessions, 0.15% a side, FIFO FY tax.

| Window | CAGR | Sharpe | Max DD | Final NAV (Rs) |
|---|---|---|---|---|
| Learn 2021–2023 | +42.3228% | 2.0998 | −15.3690% | 2,87,79,870 |
| Check 2024–2025 | +18.8126% | 1.1030 | −12.1675% | 4,06,17,322 |
| Prove 2021–2025 | +32.3810% | 1.7125 | −15.3690% | 4,06,17,322 |

Costs Rs 20,17,629.43; tax Rs 66,73,280.08; orders 1,717 (885 buys,
832 sells); executed slices 2,653; dropped buys 4; forced sells 6.
All five indices are beaten in all three windows under this reading
(CAGR and Sharpe higher, drawdown no deeper): `passes_all_five=True`.

## Comparison with the engine ledger row (W3-0115, prove)

Engine row: CAGR +30.2338%, Sharpe 1.6977, max DD −14.2258%,
costs Rs 18,82,123.62, tax Rs 57,59,907.81, 1,663 orders,
1,239 return observations, final NAV Rs 3,76,98,275 (1,240 sessions;
my session count and return count match exactly).

| Metric (prove) | Clean-room primary | Engine | Difference | Tolerance | Breach? |
|---|---|---|---|---|---|
| CAGR | +32.3810% | +30.2338% | +2.1472 pp | 0.05 pp | yes |
| Sharpe | 1.7125 | 1.6977 | +0.0148 | 0.005 | yes |
| Max DD | −15.3690% | −14.2258% | −1.1432 pp (deeper) | 0.05 pp | yes |
| Costs (Rs) | 20,17,629 | 18,82,124 | +135,506 | 100 | yes |
| Tax (Rs) | 66,73,280 | 57,59,908 | +913,372 | 100 | yes |
| Orders | 1,717 | 1,663 | +54 | — | — |

## Decisions where the rules were ambiguous

Primary column = most literal reading of the written spec, recorded
before any comparison. "Variant effect" = prove-window change from
primary when only that decision is flipped (measured, not tuned).

1. **Price series.** The snapshot has no total-return open column.
   Primary: execution at `tr_open = adj_open × cum_div_factor`,
   valuation at `tr_close` (both from `px_daily`); verified
   `adj_close = close × cum_price_factor` and
   `tr_close = adj_close × cum_div_factor` hold on every row.
   Variant `adj` (adj_open/adj_close): CAGR −0.68 pp, Sharpe −0.030,
   tax −Rs 2.22 lakh. Engine is closer on tax with `tr`, closer on
   Sharpe with `adj`; neither closes the gap.
2. **ADV20 (own computation).** Primary: last 20 *valid* sessions of
   the name (value_inr finite and > 0) up to and including the signal
   date, mean over the valid count, at least 15 valid sessions,
   threshold Rs 50 lakh. Variants divide-by-20 and last-20-market-
   sessions (≥15 valid inside) change nothing (identical selections:
   every selected name has 20 valid sessions in the window).
3. **Raw price test.** `px_daily.close` on the exact signal date
   ≥ Rs 10; a name with no px row that date is ineligible. (Panel
   `close` equals px raw close where sampled.)
4. **Ranking ties.** Feature descending, tie-break `entity_id`
   ascending. No material ties occurred.
5. **First signal and window edges.** Primary includes the
   2020-12-31 month-end signal because its trades execute on the
   first January 2021 session; the path starts 2021-01-01 with
   Rs 1 crore cash. Variant first-signal-in-window: CAGR −0.04 pp,
   orders −30. No fills after 2025-12-31; no final liquidation;
   final NAV is cash plus holdings at the last 2025 session.
6. **Targets.** Equal weight = NAV at the signal close ÷ number
   selected (20, or fewer if fewer eligible), per-name cap
   10% × ADV20 at the signal; capped-off money stays in cash and is
   not redistributed. Gate re-entry keeps 1/N of the *stored* list
   (variant renormalise-over-survivors: identical results — stored
   names always still passed at re-entry).
7. **Order quantity.** Primary: quantity fixed from the event-close
   price, `qty = (target value − holding value at event close) /
   event-close tr_close`; the remaining *quantity* carries between
   sessions. Variants: size at first exec open (CAGR +1.04 pp,
   orders 2,455 — worse); remaining-value orders (−0.19 pp, slices
   3,376 — still below the engine's 3,999 trades).
8. **Cash funding of staged buys (largest gap).** The written spec
   never states a cash constraint, so the primary fills buys whether
   or not cash covers them (cash account reaches −Rs 41.7 lakh).
   Variant `cash_limit_buys` (a buy slice is limited to cash on hand
   after that session's sell slices and tax): CAGR −2.59 pp, Sharpe
   −0.042, max DD +1.23 pp shallower, costs −Rs 1.998 lakh,
   tax −Rs 7.438 lakh, dropped buys 4 → 141. This single decision
   accounts for almost the whole CAGR/cost/tax gap and the drawdown
   overshoot. Variant funding buys only from *opening* cash is far
   too strict (−4.75 pp vs engine) and is rejected.
9. **Session counting.** Primary: an order's session count advances
   every market session (1,240 sessions, matching the ledger).
   Variant counting only sessions where the name has a px row gives
   identical money results; it only changes how often unsellable
   names are marked forced (see 13).
10. **Order replacement.** A new desired portfolio (monthly signal or
    gate flip) recomputes each name's delta against current holdings.
    Same-side pending orders are resized with session count and
    forced state carried over; opposite-side orders are cancelled and
    replaced; zero delta cancels. A gate-off decision cancels pending
    buys and sells what is held; monthly signals while the gate is
    off only update the stored target list. Sells fill before buys
    each session, names in `entity_id` order.
11. **Gate.** Trailing 200-session mean of `index_tri.tri` for
    NIFTY 500 including the decision close; full window required,
    gate on until then; one close below ⇒ sell at next session open,
    one close at/above ⇒ re-enter at next open. Variant counting
    SMA windows only from 2020-09-01: identical results (no flip
    differs in 2021 H1, and trailing windows coincide afterwards).
12. **Participation cap.** Per session at most
    2% × the name's previous-session `value_inr` (its own previous
    px row), valued at that session's exec price. After 10 sessions
    unfilled buys are dropped; unfilled sells are forced out
    unlimited at the next session's open.
13. **Missing prices.** NAV carries the last `tr_close` for held
    names with no row that session. Two held names never trade again
    (INE939D after 2021-04-09, INE974H after 2021-05-17); primary
    carries them at their last price and their sell orders can never
    fill. Variant valuing missing-price holdings at 0 on the day:
    Sharpe −0.147 (engine Sharpe is near the primary, so the engine
    carries last prices like the primary).
14. **Fractions.** Fractional shares throughout; no lot rounding.
15. **Costs and tax timing.** Cost 0.15% per slice deducted from cash
    at the slice. FY tax deducted from cash at each sell slice as the
    FY total rises (later same-FY losses refund). Variant deducting
    the session's tax after all fills: +0.04 pp CAGR under the
    closest combo — small.
16. **Tax basis.** Primary: realised gain excludes transaction costs
    (buy cost is not in lot cost, sell cost is not deducted from
    proceeds). Variant costs-in-basis both sides (lot price
    ×1.0015, sell price ×0.9985): under cash-limited buys, tax
    −Rs 2.630 lakh and CAGR +0.33 pp; one-sided variants tax
    +Rs 35–43k vs engine (overshoot the other way less).
17. **Holding period.** Long-term iff `(sale − buy).days > 365`
    (literal "more than 365 days"). Variant ≥365: identical (no
    sale lands exactly on day 365).
18. **Tax pooling.** Fragments pool per fiscal year (1 Apr–31 Mar) by
    bucket × rate regime in force on the sale date (`tax_rules`):
    losses net inside their bucket first, a loss pool offsets the
    latest other-regime gain pools first, excess short-term loss
    then offsets long-term gains of the same FY before the exemption,
    long-term losses never offset short-term gains, and the
    long-term exemption is the largest cap in force that FY consumed
    chronologically. No cess. (This pooling paragraph is the written
    rule in FACTOR_LOOP.md; the brief states the same set-off order
    less precisely.)
19. **Metrics.** Years = `(end − start).days / 365.25` (prove:
    1,825/365.25 = 4.9966, matching the ledger's `years`); CAGR from
    the last NAV/tri value before the window to the last inside it;
    daily returns between successive observations *inside* the window
    (boundary return excluded; prove n=1,239 matches the ledger);
    Sharpe = mean/std (ddof=1) × √252, rf 0; max drawdown over the
    window series including the pre-window baseline point. An index
    is beaten only with higher CAGR, higher Sharpe and no deeper
    drawdown in learn, check and prove (brief/OBJECTIVE §2 reading,
    superseding the single pre-chosen benchmark in FRAMEWORK §3).
20. **Order counting.** One order per (name, side, creation);
    same-side resizes are not new orders. Mine: 1,717 orders,
    2,653 slices. Engine: 1,663 orders, 3,999 trades. The engine's
    trade count is not the same quantity as my executed-slice count
    under any tested variant (value-basis orders reach 3,376
    slices); this counting convention is not written down.

## Attribution: which decision causes each breach

Effects below are one-at-a-time from the primary, except the combo
row. The closest tested combination to the engine is
**cash-limited buys + costs in tax basis** (both are unwritten
conventions the brief does not state): prove CAGR +30.1164%
(−0.117 pp vs engine), Sharpe 1.6853 (−0.012), max DD −14.1342%
(+0.092 pp shallower), costs Rs 18,31,080 (−Rs 51,044),
tax Rs 56,66,521 (−Rs 93,387), orders 1,711, dropped buys 138,
forced sells 5. It still beats all five indices in all windows.

| Breach (primary − engine) | Cause 1: cash funding (#8) | Cause 2: tax basis (#16) | Residual under combo |
|---|---|---|---|
| CAGR +2.1472 pp | cash-limit −2.5933 pp | cost-basis +0.3286 pp | −0.1174 pp |
| Sharpe +0.0148 | −0.0423 | +0.0151 | −0.0124 |
| Max DD −1.1432 pp | +1.2283 pp | +0.0066 pp | +0.0916 pp |
| Costs +Rs 1,35,506 | −Rs 1,99,828 | +Rs 13,279 | −Rs 51,044 |
| Tax +Rs 9,13,372 | −Rs 7,43,847 | −Rs 2,63,005 | −Rs 93,387 |

Residuals after the combo are within 0.12 pp CAGR / 0.013 Sharpe /
0.10 pp DD but still outside the brief tolerances (0.05 pp / 0.005 /
0.05 pp, Rs 100). No tested variant closes them; the remaining
candidate conventions are the exact intraday fill sequencing against
cash (sells-first is mine), the engine's trade/order counting (#20),
dropped-buy remainders (engine: 222 buys, Rs 76,96,483 dropped;
combo: 138 buys, Rs 4,92,59,418 dropped — the engine's buys mostly
fill before dropping, mine starve whole orders when cash is locked
in staged sells), and selection edge cases (the ledger logs 5 penny
rejections and 36 ADV caps; my counts of those diagnostics are not
comparable). Writing the cash-funding rule (#8) and the tax-basis
rule (#16) into the specification would remove most of the gap.

## Verification

- `test_strategy_cleanroom.py`: 5 hand-computed tests pass —
  staged buy (Rs 20,000/session cap, 3 sessions) then staged sell
  with hand-computed NAV Rs 1,09,925 after day 3, costs and ST tax
  to the rupee; buy dropped at the session cap; FY tax netting with
  refund and LT exemption by hand; 365/366-day boundary; ADV20
  valid-count mean by hand.
- Real-data run reproduces the ledger's session count (1,240) and
  return count (1,239); index MIDCAP prove CAGR from my metric
  definition is the ledger's strongest-index leg within the
  baseline-choice difference documented in #19.
- Snapshot opened read-only; no ledger, lock or live-store writes.
