# T-259: how fast and how much each piece of information moves the price

Shivam, 5 Dec 2026: "focus our efforts now into factor study and how each information is processed into the
market, in the pricing, how fast, and by what magnitude. This is our core crux of the whole objective."

Module `reality_engine/research/info_speed.py`; tests `reality_engine/tests/test_info_speed.py`.
Run: `python -m reality_engine.research.info_speed --snapshot <truth_*.duckdb> --out <dir>`.

## 1. Pre-registration (written 5 Dec 2026 before any number was computed)

Everything in this section is fixed before the first run. A change after the first run is listed in section 4
with its date and reason, and the first run's numbers stay in the report beside the new ones.

### 1.1 Events (all from the read-only truth snapshot, point in time)

| Type | Source | Direction |
|---|---|---|
| `results` | `results_key` quarterly rows (period 80-100 days), consolidated where filed else standalone, first filing per company and quarter; time = the earlier of the XBRL `known_at_utc` and the first BSE `Result` / `Outcome of Board Meeting` announcement for that ISIN in the 3 days before it | sign of the surprise (1.2) |
| `order_win`, `credit_rating`, `acquisition`, `mgmt_change`, `director_resign`, `clarification`, `press_release`, `investor_meet`, `equity_allotment`, `call_transcript`, `dividend` | BSE announcements (`bse_ann` subcategory, through `events`) | none (unsigned) |
| `promoter_buy` / `promoter_sell` | `nse_insider`, person category Promoters / Promoter Group, market purchase / market sale | +1 / -1 |
| `bulk_deal`, `block_deal` | `nse_deals`, net buy minus sell value per company and day; known after that day's close | sign of the net |
| `sast_acq` / `sast_sale` | `nse_sast`, open-market acquisition / sale | +1 / -1 |

One event per company, type and day 0. A non-results event within 1 session of the same company's results day 0
is dropped from the clean sample and counted. Companies resolve ISIN -> price entity through `px_daily`.

### 1.2 Results surprise
Seasonal change in quarterly profit after tax over the same quarter a year earlier, same basis, scaled by market
value at the close before day 0: `(PAT_q - PAT_q-4) / (close_-1 x shares)`; shares = paid-up capital / face value
from the latest filing known before day 0. Quintiles within each calendar quarter of day 0. Banks file no PAT in
`results_key` and are not in this cell.

### 1.3 Day 0 and the clock
`pit_sessions` (factor_weights): a time at or before 15:30 IST on a trading day is that session, otherwise the next
session. Time bucket: `pre_open` (before 09:15 IST), `market` (09:15-15:30), `post_close` (after 15:30, weekends,
holidays). For `market` events day 0's return includes the part of the session before the event.

### 1.4 Returns
Prices are the stock's own sessions in `px_daily` (NSE where the stock trades there, else BSE), total-return close
`tr_close`; benchmark NIFTY 500 TRI on the same dates. Path `P(k)` = stock total return from the close before day 0
to the close of session k minus the benchmark's, k = 0, 1, 2, 3, 5, 10, 20, 40, 60. Run-up `R` = the same from
session -21 to -1. Gap = adjusted open of day 0 / adjusted close of session -1 - 1; intraday = adjusted close /
adjusted open on day 0 - 1 (raw, no benchmark: the index open is not held). Each `P(k)` and `R` is winsorised at
0.5% / 99.5% pooled over events and placebos.

### 1.5 Placebo
Per event, 5 same-stock sessions drawn uniformly from the stock's sessions within 250 sessions either side of day 0,
at least 11 sessions from day 0, fixed seed 20261205. Every metric is computed on the placebo too.

### 1.6 Metrics, per type and split
- **Information content (magnitude of day 0):** mean `|P(0)|` and its ratio to the placebo's.
- **Signed path (signed types):** mean `s x P(k)`, Newey-West t (lags min(k, 20) by day-0 order), hit rate.
- **Speed:** absorption `mean sP(k) / mean sP(60)` at k = 0, 1, 5, 20; half-life = first k with
  mean sP(k) >= 0.5 x mean sP(60) (reported only when mean sP(60) > 0 with t >= 2); gap share =
  mean s x gap / mean sP(0).
- **Leakage:** mean `s x R`.
- **Drift after day 0 (all types):** signed by day 0's own move, `D(k) = sign(P(0)) x (P(k) - P(0))`, k = 5, 20,
  60; event minus placebo mean, and the continuation slope `beta(k)` of `P(k) - P(0)` on `P(0)` estimated per
  calendar month and averaged (Fama-MacBeth, Newey-West t over months, lags 2). beta > 0 = the market
  under-reacts on day 0 (slow), beta < 0 = it over-reacts, compared with the placebo's beta.
- **Results by surprise quintile:** all of the above, plus the per-quarter slope of `P(k)` on the surprise rank.

Splits: size tercile (market value at session -1 within the calendar year), time bucket, period (2019-2022 vs
2023-2026), regime (NIFTY 500 TRI above / below its 200-session mean at session -1). A cell needs 30 events.

### 1.7 What counts as a finding
A type "moves price" when mean |P(0)| / placebo >= 1.2 with n >= 100. Drift is "slow information" when the
event-minus-placebo `D(60)` and `beta(60)` - placebo `beta(60)` both have t >= 2 and hold in both periods. All
cells are reported; Benjamini-Hochberg at 10% over the drift and signed-path p-values of every type x split.
Nothing here is a trade: a drift that passes goes to the FRAMEWORK harness (T-258) as an idea card.

## 2. Results, run r1 (5 Dec 2026, laptop, `truth_2026-12-05`)

Output `C:/RealityEngine/t259/r1_2026-12-05/` (REPORT.md, summary.csv with every split, results_quintiles.csv,
events.csv.gz, counts.csv). 298,940 events after dedupe and the results-day cleaning, 1,352,206 placebos; 53 s.
"Minus placebo" = the event's signed excess return less the same stock's own placebo sessions, same sign.

### 2.1 How much moves on day 0 (|day-0 excess| / placebo)
Results 1.79x; BSE clarifications 1.65x (the exchange asks after a move, so the cause runs backwards); bulk deals
1.49x; dividends 1.35x; order wins 1.33x; press releases 1.29x. Promoter trades, SAST, acquisitions, management
changes, allotments, director resignations: 1.06-1.13x. Credit ratings, call transcripts and investor meets:
1.03-1.05x, i.e. no measurable price information on the day.

### 2.2 Results: fast for bad news, slow for big good news
By surprise quintile (seasonal PAT change / market value, cut within each calendar quarter):

| | run-up -20..-1 | gap | day 0 | day 1 | day 5 | day 20 | day 60 |
|---|---|---|---|---|---|---|---|
| Q5 minus Q1 | 3.31% | 2.21% | 3.05% | 3.66% | 4.20% | 5.46% | 8.32% |
| slope per quintile (t) | | | 0.78% (23.1) | 0.93% (23.2) | 1.08% (17.5) | 1.35% (12.9) | 2.03% (14.3) |

- Of the top-minus-bottom move from session -20 to +60 (11.6%), about 28% is in the price before the filing,
  26% on day 0 and 46% over the next 60 sessions: the market prices results slowly.
- The slow part is the good news. Q5 is +1.22% on day 0 and +7.50% by day 60; Q1 falls to -2.81% by day 5 and
  then recovers to -0.82%: bad news is priced within a week and partly over-done.
- 88% of the day-0 move is in the opening gap (most results come after the close).
- Drift after day 0 (event minus placebo) holds in both periods (t 5.6 in 2019-2022, 7.5 in 2023-2026), in small
  and mid caps; large caps finish on day 0 (minus-placebo day 60 -0.29%, t -1.3). Continuation beta 0.68 vs 0.12
  on placebo days.

### 2.3 Promoter and acquirer trades: little on the day, more later
- **Promoter buys** (12,612): +0.49% on day 0 (t 15), +1.41% by day 60 minus placebo (t 3.8); 35% of it on day 0,
  56% by day 1, 79% by day 5. Small caps +3.08% (t 5.0), large caps nothing. In a falling market (NIFTY 500 TRI
  below its 200-session mean) +4.98% (t 7.7). Holds in both periods (t 2.1, 3.6). The regime split leaves out a
  bad `na` bucket (section 5).
- **Promoter sells** (6,144): nothing on day 0 (+0.08%), then the stock lags its placebo by 2.86% over 60 sessions
  (t 5.1), almost all of it after session 20; both periods (t 3.8, 3.5), small caps 4.4% (t 4.6). The market does
  not price a promoter sale when it is disclosed.
- **SAST open-market acquisitions** (8,087): +0.35% day 0, +2.20% by day 60 minus placebo (t 4.5), half-life 10
  sessions; both periods (t 2.6, 4.2); small caps. SAST sales: not significant at 60 (t 1.7).

### 2.4 Announcements priced on the day vs drifting
- **Order wins** (6,032): 1.33x on day 0 and then nothing: drift -0.09% (t -0.3), continuation beta -0.07 vs 0.36
  placebo, in both periods and every size. Priced at once.
- **Press releases** (25,952): day-0 move continues, drift +0.79% minus placebo (t 4.2), both periods (t 3.4, 2.6).
- **Dividends**: drift +1.86% (t 4.1) but only in 2019-2022 (2023-2026 t 0.7): not stable.
- **Director resignations**: continuation beta 1.15 vs 0.33, drift t 3.7, only in 2023-2026: not stable.
- **Bulk deals** (32,869): the deal's net side says nothing about the direction (day 0 +0.02%), but whatever the
  stock did on day 0, the session after the deal (section 5), continues (drift +1.61% minus placebo, t 6.7, both
  periods). Block deals: 94 events, too few.

### 2.5 What passes the section 1.7 bar
Moves price (>= 1.2x, n >= 100): results, clarification, bulk deal, dividend, order win, press release.
Slow information (drift and beta both, both periods): results (good-news side), press releases, bulk deals;
and on the signed path minus placebo, promoter buys, promoter sells and SAST acquisitions. Each goes to the
FRAMEWORK harness (T-258) as an idea card before anything is called a strategy.

## 3. Limits
- Results surprise is the seasonal profit change, not a surprise against analysts' estimates (none are held); the
  3.3% run-up shows part of it is expected.
- Quintile cut points use the whole calendar quarter's filings, which a trader on day 0 does not yet have. A
  tradable version must cut on the previous quarter's distribution.
- No trading costs, impact or liquidity screen; most of the slow effects sit in small caps, where costs are
  highest. These are measurements of speed, not returns anyone has earned.
- Announcement kinds are BSE's own subcategories, with no reading of the text: an order win of 0.1% of revenue
  and one of 50% count the same. Reading the size (T-231 events) is the next refinement for order wins.
- 25% of results rows (and many announcement rows) fall in size "na" because the market value needs a share count
  from a filing; they stay in the all-events cells.
- Benchmark NIFTY 500 TRI; the minus-placebo columns remove each stock's own drift, the quintile table does not
  (read the Q5 minus Q1 row).

## 4. Changes after the first run
- 5 Dec 22:44, before any number was read: promoter trade values used `coalesce(buy_value, ...)`, but unfilled
  values are 0, not NULL, so every net was 0 (1 event). Fixed with `nullif(..., 0)`; 29,063 events.
- 5 Dec 22:46, after the first report: signed paths now subtract each event's own placebo sessions (the raw signed
  path of every type rose with the small-cap market, e.g. promoter buys +4.84% raw vs +1.41% minus placebo).
  Absorption, half-life and gap share are blank unless the base move has |t| >= 2. The first report was overwritten;
  its raw signed means remain in summary.csv as `sp<k>` beside the new `xp<k>`.

## 5. Corrections (8 Dec 2026, WF-05 audit; run r1 numbers above are unchanged)
- **2026 data was used.** r1 includes events whose close before day 0 runs to 2026-08-13, so the pooled cells and the
  "2023-2026" split see 2026. FRAMEWORK section 5 requires strategy choices on data to 2025-12-31. A re-run with
  every price path ending by 2025-12-31 (245,922 events) keeps the headline measures: day-60 drift minus placebo t
  9.5 (results), 3.6 (press releases), 7.6 (bulk deals); signed 60 minus placebo +1.34% t 3.3 (promoter buys),
  +2.69% lag t 4.6 (promoter sells), +1.99% t 3.8 (SAST acquisitions). That re-run (71 distinct rows) and 45
  after-day-0 cells are counted in the strategy ledger (`docs/research/T-258_strategy_runner.md`, WF-05); run r1 is not.
- **Bulk-deal day 0 is the session after the deal**, not the deal day. Deals are known at 23:59 IST, so the close
  before day 0 is the deal day's close (99.96% of events).
- **The regime split has an `na` bucket** (no 200-session index mean yet; events of Jan to Oct 2019) that sections
  2.3 and 2.5 leave out. Promoter buys there (1,973): -5.59% signed 60 minus placebo (t -8.2), against +4.98% in a
  falling market. SAST acquisitions (963): -4.07% (t -3.4).
- **Promoter events stop at 2026-05-02.** `load_promoter_trades` reads only `nse_insider`. NSE moved to XBRL filings,
  which the snapshot holds in `nse_pit_filings` / `nse_pit_xbrl_facts` (to 2026-12-04) and the module does not read.
- Also: size terciles are cut over the whole calendar year, so a size split is not tradable as written. The
  prior-quarter surprise cut of section 3 is still not part of this module.
