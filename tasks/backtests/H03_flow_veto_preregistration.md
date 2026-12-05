# H03 flow-veto pre-registration (declared before any book outcome)

Written 2026-12-05 by Claude (T-249, from T-235 round 3). No H03 book has been run. The
source evidence is event-level only: `docs/research/T-235_capital_flow.md` sections 11.2-11.5.

**Snapshot.** `truth_2026-11-04.duckdb`, read-only.

**Flow signals.** `flow_signal.csv` from `python -m reality_engine.research.flow_signals
--snapshot <extended snapshot> --start 2010-01-01`, with the thresholds of T-235 section 3 and
no changes.

**Windows (FRAMEWORK §5).**
- Evidence: entries 2021-01-01..2025-12-31.
- Live: 2026 entries, reported separately and never used to choose.
- Warm-up: 2019-2020.

**What H03 is.** H03 is a shared entry filter, not a new idea card. FRAMEWORK §2: "a trade is
triggered by either a fundamental or a technical reason; the other must confirm or veto it."
It tests whether two flow vetoes improve the long books the harness already holds.

## Vetoes (fixed)

`e` is an event's entry decision session, the session its card already uses for the t+1 open.

- **V1, bad quarter.** Veto when a `bad_quarter` signal for the same company has
  `date_known` in sessions `[e-5, e]`. The rule is TTM PAT YoY <= -25% or TTM operating
  margin -3pp YoY.
- **V2, volume spike no-chase.** Veto when a `volume_spike_up` signal for the same company
  has `date_known` in sessions `[e-20, e]`. The rule is volume >= 3x the prior-200 mean,
  Rs 1 crore floors, and an up day.
- **V12.** Veto when V1 or V2 fires.

A vetoed event is dropped. It is not delayed or replaced. Signals are used only from their
`date_known` session; no signal after `e` is read.

## Base legs (unchanged from their own pre-registrations)

- **H01.** Positive PAT surprise, both-known entry, 180-session hold (`H01_signal_assessment.md`).
- **H02 M1.** Net institutional bulk/block buy >= Rs 1 crore, 60-session hold
  (`H02_preregistration.md`).

The same costs (0.30% round trip), tax, benchmark (FRAMEWORK §3), liquidity cap, penny rule
and book rules (`reality_engine/harness/book.py`) apply.

## Tests, exactly six, all pooled in one BH at 10%

| id | leg | veto | primary statistic |
|---|---|---|---|
| T1 | H01 | V1 | contrast: mean excess of kept events minus vetoed events, stock-clustered (`h02_combine.cluster_diff`) |
| T2 | H01 | V2 | same |
| T3 | H02 M1 | V1 | same |
| T4 | H02 M1 | V2 | same |
| T5 | H01 | V12 | book: filtered vs unfiltered H01 book, after tax, CAGR, max drawdown, kill date |
| T6 | H02 M1 | V12 | book, as T5 |

**Placebo for T1-T4.** Each veto's signal dates are shuffled within stock and calendar year
(`h02_deals.shuffle_dates_within_stock_year`), 199 draws with a fixed seed of 20261205. p is
the share of draws with a contrast >= the observed contrast.

**Pass bar.** A veto passes only with all of the following:
- BH q <= 0.10 and placebo p <= 0.10;
- the expected sign (kept > vetoed) in at least 4 of the 5 evidence years;
- the expected sign in both market regimes (index above and below its 200-session mean);
- for T5/T6, a filtered book that does not lose on both CAGR and max drawdown.

**Live.** 2026 is reported per test with n. The live year cannot promote a veto; it can only
flag a sign reversal for review.

## Fixed in advance

- No veto window, threshold, horizon or hold search.
- No other T-235 signal is added. Ownership-down signals, the pairs and `delivery trend up` were
  rejected in T-235 section 11. `delivery_trend_down + promoter_down` (candidate V3) needs its
  own month-null test first, under a separate pre-registration.
- If an event-level contrast has fewer than 30 vetoed events in the evidence window, that test
  is reported as "insufficient n" and counts as a fail. Overlap between H01 entries and V1 is
  expected to be small, because a positive single-quarter surprise rarely coincides with a -25%
  TTM PAT.
- Anything outside these six tests is exploratory and excluded from promotion and from BH.
