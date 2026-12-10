# Strategy v1: what happened, why it faded, and what v2 changes

Written for Shivam, 10 Dec 2026. Trial-level detail is in
`tasks/backtests/postmortems/W3-0205.md` (the final test before the lock),
`W3-0206.md` (the blind 2026 run) and `W3-0207..0210.md` (the gate fix that
was tried and rejected).

## What v1 was

Every month, v1 bought the 20 stocks where insiders had recently put the
most new money in relative to what they already held ("conviction insider
buying"), in equal amounts. It went to cash when the NIFTY 500 closed below
its 200-day average and bought back when the index closed above it again.
Orders were spread so that no buy exceeded 2% of a day's traded value.
Capital Rs 1 crore, after 0.30% round-trip cost and after tax.

It was locked on 10 Dec 2026 on the final rebuilt data (`truth_2026-12-11`;
lock record `D:/RealityEngine/w3/locks/v1.json`, code commit `46b67f3c`)
before anyone looked at 2026.

## The results

| Period | What it is | v1 per year | Worst fall | Verdict |
|---|---|---|---|---|
| 2021-2023 | learning half | +38.3% | -14.2% | beat all 5 indices |
| 2024-2025 | checking half | +18.2% | -11.9% | beat all 5 indices |
| 2021-2025 | full test | +29.9% (Sharpe 1.68) | -14.2% | beat all 5 indices; fall shallower than the Sensex's -16.4% |
| 2026 (1 Jan to 4 Dec) | **the one blind run** | **-9.9%** (Sharpe -0.93) | -14.7% | **beat 0 of 5** |
| 2016-2020 | older holdout (Sensex gate) | -3.4% | -60.6% | beat 0 of 2 |

The 2026 run against each index:

| Index | 2026 return | 2026 worst fall | Did v1 beat it? |
|---|---|---|---|
| NIFTY Smallcap 250 | +9.4% | -15.4% | No |
| BSE 250 SmallCap | +6.8% | -16.2% | No |
| NIFTY Midcap 150 | +2.3% | -13.9% | No |
| BSE Sensex | -0.9% | -15.9% | No |
| BSE IPO | +33.1% | -13.2% | No |

Three separate computations (the engine, an independent checker and a
clean-room rebuild that shares no code with the engine) agree on these
numbers to within 0.1 point.

## Why it faded

1. **The signal was weakening before 2026.** Insider conviction earned
   +38% a year in 2021-23, +18% in 2024-25 and only +7.6% in 2025, just
   1.6 points above the Midcap index. 2026 continued that slide. The edge
   was real (it beat random picks by about 14 points a year in 2021-25: +29.9% against +15.5%) but
   it was strongest in the broad small-cap rally of 2021-23.
2. **The stock picks lagged when the book was invested.** January 2026:
   v1 -6.7% while the indices fell 3-6%. February and August: v1 lost money
   while the market rose.
3. **The market switch was late both ways in a V-shaped year.** It did its
   job in the falls (March: v1 -4.3% against -10% to -11% for the indices;
   September: +0.1% against -3% to -7%). But it only buys back once the
   index is above its 200-day average again, so it sat in cash through
   April's rebound (indices +10% to +17%) and bought back too late for
   November (NIFTY 500 +9.6%, v1 -1.0%).
4. **The older holdout shows the weak spot.** In 2018-19 small caps fell
   hard while the Sensex did not; a Sensex-based switch never went to cash,
   and v1 fell 60%.

We tried one fix for point 3 without looking at 2026 again: buy back when
the index clears a faster average (50 or 100 days). On 2021-25 it made the
strategy worse (falls of -17.8% and -18.9%, more false re-entries), so it
was rejected. The 200-day switch stays.

## What v2 changes, and why

Your thesis is that the edge is predicting revenue and profit growth 6
months to 2 years ahead. v2 is built around that:

- **Core ranking: the growth forecaster (W2).** It predicts each company's
  revenue growth over the next 2-4 quarters from 13 data sources. Its
  ranking held up in the 2024-25 checking half where insider buying
  weakened (rank correlation with actual growth 0.59 for the next 2
  quarters and 0.44 for 4 quarters in 2024-25).
- **Insider buying becomes a confirming tilt, not the trigger.** It still
  adds information, but v1 showed it cannot carry the book alone.
- **Order-win count as a small second sleeve.** Companies that keep
  announcing orders held up in 2024-25 (+20.8% a year in the checking half
  on their own).
- **A narrow veto on serious bad news:** no stock with a default, fraud or
  auditor resignation filed in the last 6 months.

The open risk is that the forecaster's top picks moved a lot when the data
was rebuilt (about half of each month's top 10 changed), so v2 needs a
steadier forecaster score from W2 before it can be trusted. Until then we
run exploration trials with the current scores, every one counted.

**How v2 will be judged:** on 2021-2025 (both halves) and on the 2016-2020
holdout as a stress test of the cash switch in a small-cap bear market;
2026 is not used for any choice. It replaces v1 only if it beats it on
those same tests, and then gets its own single blind 2026 run.

One limit to state now: the forecaster's data starts in 2021, so the
2016-2020 holdout can test v2's cash switch and its insider and order
parts, but not the forecaster itself until W2 extends it backwards.
