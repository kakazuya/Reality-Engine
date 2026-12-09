# T-294: Independent point-in-time leak audit of the W2 growth forecaster scores

**Verdict: CLEAN WITH FINDINGS**

No target leak, no training leak, and no 2026 fit leak found. The 4-quarter revenue
score (`score_rev_4q`, W3-0101: prove +39.9% CAGR) is not explained by future
information in the target stamp or the expanding-window fit. Its lag and placebo
behaviour is that of a persistent forecast, not a leak. The findings are upstream
`t260_v5` pass-through features (valuation and a few results ratios) whose basis
selection is not causal, already disclosed in `D:/RealityEngine/objective/W2_log.md`
as the inherited F01/F08 caveat. Those columns must be re-checked on the W1 rebuilt
snapshot before any reliance; they do not overturn the target/training verdict.

Audited 2026-12-09 (worktree branch `t3/forecaster-pit-leak-audit`). Auditor code was
read-only on `truth_2026-12-08.duckdb`
(`C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/`),
`D:/RealityEngine/forecaster/panel_features.parquet` (99,202 rows, 112 cols),
`predictions.parquet` (85,559 rows, 2021-01-29..2026-11-30) and `fit_log.parquet`
(426 rows), with own session conversion (15:30 IST rule) and own recomputations.
All samples use seed 294 unless stated. Scratch was under 100 MB and was deleted.

## Findings

1. **Upstream pass-through features are not PIT-recomputed (main finding).**
   `ps_ratio`, `pe_ratio`, `earnings_yield_recurring`, `ocf_yield` (price-momentum
   group) and `roe`, `ocf_to_pat`, `op_margin_pctile`, `pat_pctile`,
   `net_debt_to_rev` (results group) are taken from `t260_v5/forward_panel.parquet`,
   not rebuilt point-in-time in T-279/T-280. Verified exactly: panel `roe` equals
   forward-panel `roe` on all 56,583 both-finite rows; panel
   `earnings_yield_recurring` equals forward-panel `ttm_pat_recurring / mcap`
   (max diff 0.0). In the 40-row sample, `ps_ratio` matches raw PIT recomputation
   on only 26/40 rows (see Test 3) because the forward panel's TTM revenue uses a
   different, whole-history basis choice (F01 in `docs/research/REBUILD_2026-12.md`)
   and serves stale TTMs that T-279 blanks after 270 days. In checked mismatches
   the forward-panel TTM equals the standalone-basis PIT TTM to the rupee while
   T-279's causal basis is Consolidated (e.g. INE805C 2022-04-29, INE079A
   2026-03-30): the underlying filings were public at the date, but *which* basis
   is served was picked with whole-history information. Population size: of
   76,851 rows with both `ps_ratio` and PIT `ttm_rev_0`, 48,888 (63.6%) match
   exactly, 14,744 (19.2%) differ by more than 0.1 log points; `ps_ratio` is
   finite on 2,260 rows where PIT `ttm_rev_0` is stale/NaN. This is a basis/PIT
   defect in inherited columns, not a realised-target leak (Test 6). Re-run on
   the W1 rebuilt snapshot is required, as already planned in `W2_log.md`.
2. **Target values are final-vintage, stamped conservatively.** `known_date_4q`
   equals the maximum over the next four quarters of the *latest* filing version's
   session date (Test 1, exact on all 66,447 known rows). On 2,101 rows (3.2%)
   that date is later than first publication (max 535 days) because a later
   version exists. Training eligibility uses this stamp, so fits never use a
   value before its final version was public. Targets are therefore
   as-finally-restated growth, not as-first-published growth.
3. **Sector label is current, not point-in-time.** T-279 backfills `sector` from
   the snapshot's `company_industry` (2026 classification applied to all dates);
   `sector_code` in the forecaster is a global ordinal over all sector labels.
   Minor: no outcome information, but sector-conditioned uses inherit it.
4. **Lag-book returns are noisy.** Lag-1 book CAGR falls more than lag-1 IC
   (Test 4) and lag-3 book beats lag-1 book. A 20-name gated book is too noisy
   to read alone; the IC decay below is the stable evidence.

## Test 1 — target known dates (4Q revenue)

Method: own PIT session conversion of `results_key.known_at_utc` (15:30 IST rule,
NSE sessions from `px_daily`). For each panel row, periods are the sorted unique
`period_end`s for its (entity, `basis`); the true 4Q known date is the max over
the next four periods (gap 330–400 days from base) of (a) earliest version avail
and (b) latest version avail per period.

- Sample: 60 random rows with finite `target_rev_4q` and `known_date_4q`
  (seed 294, of 58,145 eligible). **0 rows panel-earlier than earliest publication;
  0 earlier than latest version.** 55/60 panel = earliest, 5 panel later
  (max 90 days); 60/60 panel = latest-version date.
- Full population (stronger than the sample): all 66,447 rows with
  `known_date_4q` match the bulk derivation. Panel minus earliest: min 0,
  median 0, 64,346 equal, 2,101 later, max 535 days, **0 earlier**. Panel minus
  latest: 0 on every row.

## Test 2 — training set at the fit date

10 random pre-2026 fit dates for `rev_4q` (seed 294), training rows reconstructed
as `known_date_4q <= t < 2026-01-01` with finite target, checked against own
derived true known dates and against `fit_log.parquet`:

| fit date | n_train (panel = fit_log) | max known (panel = fit_log = true) | rows true-known > t |
|---|---:|---|---:|
| 2021-05-31 | 2,780 | 2021-05-31 | 0 |
| 2021-09-30 | 4,531 | 2021-08-26 | 0 |
| 2021-10-29 | 5,127 | 2021-10-29 | 0 |
| 2022-08-30 | 12,294 | 2022-08-30 | 0 |
| 2022-11-30 | 14,011 | 2022-11-24 | 0 |
| 2023-07-31 | 17,976 | 2023-07-31 | 0 |
| 2023-09-29 | 19,316 | 2023-09-01 | 0 |
| 2023-12-29 | 21,117 | 2023-11-21 | 0 |
| 2024-06-28 | 25,076 | 2024-06-18 | 0 |
| 2024-08-30 | 27,981 | 2024-08-29 | 0 |

`n_train` and `max_known_date` match `fit_log` exactly on all 10; the five
training rows closest to each fit boundary also have true latest-version dates
on or before the fit date.

## Test 3 — features at signal date (40 rows × 6 families)

40 random rows dated ≥2021-01-01 (seed 294; 39 entities), each feature recomputed
from raw snapshot tables using only versions with session avail ≤ signal date.
Match = both NaN, or both finite within 1e-9 + 1e-6·|value|.

| Family | Feature | Match | Notes |
|---|---|---:|---|
| Price momentum | `mom_3_1` (`px_daily.adj_close`, 21v63 sessions) | 40/40 | max diff 0.0 |
| Filings growth | `ttm_rev_yoy` (`results_key`, PIT versions, causal basis) | 40/40 | max diff 0.0; 10 both-NaN (stale/insufficient) |
| Insider/promoter | `promoter_pct` (`shp_index`, latest quarter avail ≤ t) | 40/40 | max diff 0.0; 15 both-NaN |
| Holdings | `delivery_3m` (`px_daily.delivery_pct`, 63-session mean) | 40/40 | max diff 1.4e-14 |
| Order/announcement | `order_win_count_3m` (`bse_ann` order subcats + press releases, windowed scrip→entity, + `tg_orders`, trailing 91d) | 40/40 | max diff 0.0 |
| Valuation | `ps_ratio` = log(mcap / PIT TTM revenue) | 26/40 | Finding 1: 20 both-finite match, 12 both-finite differ, 2 panel-finite/recomputed-NaN (stale), 6 both-NaN |

Order counts are non-zero on only 2 of the 40 sampled rows, so that family's
match is mostly zeros; the other families have 25–38 both-finite rows each.
No sampled feature uses a later-known value: the five raw-recomputed families
match a strictly as-of recomputation exactly, and the valuation mismatches are
explained by the forward panel's basis/stale rule (Finding 1), with the served
TTM in checked cases equal to a basis whose filings were public at the date.

## Test 4 — lag test (decisive experiment)

Clone of W3-0101 (top-20 equal weight, daily NIFTY 500/200 all-cash gate,
`factor_loop.py run`, `--no-ledger`, post-mortems to scratch, trial ids
`T294-LAG0/1/3`). Lagged scores use the same entity's score 1 / 3 panel months
earlier (NaN if absent that month). Lag 0 reproduces W3-0101 exactly
(+39.9% prove, Sharpe 1.84, DD −18.1%; learn +46.7%, check +30.1%).

| Score | Prove CAGR | Sharpe | MaxDD | Learn | Check | Index-beaten |
|---|---:|---:|---:|---:|---:|---:|
| lag 0 | +39.9% | 1.84 | −18.1% | +46.7% | +30.1% | 4/5 |
| lag 1 month | +20.3% | 1.05 | −19.8% | +22.7% | +17.0% | 1/5 |
| lag 3 months | +26.5% | 1.43 | −17.8% | +23.6% | +31.0% | 1/5 |

The book falls by half at lag 1 — not the near-zero decay a leaked signal would
show — but then rebounds at lag 3, so the book alone is noisy (score Spearman
vs lag 0: 0.84 at 1 month, 0.61 at 3 months; top-20 overlap 57% / 32%; gate
cash-days differ). The stable measure is rank IC against `target_rev_4q`
(2021–2025 mean monthly): lag 0 **0.325**, lag 1 **0.291** (−10%), lag 3
**0.224** (−31%); 2021–2023: 0.255 / 0.221 / 0.158; 2024–2025: 0.431 / 0.392 /
0.315. Smooth decay of a persistent forecast; no plateau that a leak would leave.

## Test 5 — shuffle placebo

Scores shuffled within each month across names (seeds 294/295/296), same book:

| Seed | Prove CAGR | Sharpe | MaxDD | Learn | Check | Index-beaten |
|---|---:|---:|---:|---:|---:|---:|
| placebo 294 | +23.3% | 1.25 | −22.3% | +36.3% | +6.0% | 0/5 |
| placebo 295 | +18.2% | 1.09 | −17.4% | +21.8% | +13.4% | 1/5 |
| placebo 296 | +14.0% | 0.84 | −18.3% | +23.0% | +1.5% | 0/5 |

Mean prove +18.5%, range +14.0% to +23.3% — the random gated baseline
(W3-0099 random+gate is +15.5% prove) with wide 20-name sampling variance.
Placebo IC vs target is ≈0 (−0.004). Every seed is far below lag 0 (+39.9%)
and beats at most 1 of 5 indices.

## Test 6 — target-only features

Pooled Spearman of every one of the 86 feature columns in `ALL_SOURCES` against
`target_rev_4q`, plus mean within-month Spearman. Largest absolute values:

| Feature | Pooled | Within-month mean |
|---|---:|---:|
| `q_rev_yoy` | +0.352 | +0.339 |
| `q_rev_surprise_yoy` | +0.308 | +0.312 |
| `q2_rev_yoy` | +0.272 | +0.263 |
| `rev_accel` | +0.266 | +0.253 |
| `tech_dist_sma200` | +0.249 | +0.251 |

**No feature exceeds |0.6|** pooled or within-month. The top features are
trailing growth/momentum series (verified as-of in Test 3 for `ttm_rev_yoy`;
the others share the same T-279 PIT snapshot machinery), correlated with future
growth by persistence, not by construction from realised future quantities.
Reading their builders found no use of `fwd*`/`target_*` columns.

## Test 7 — 2026 rows (frozen model)

All 66 fit-log rows for 2026 predict dates (11 months × 6 targets) have
`fit_date = 2025-12-31`, the last pre-2026 date, with constant `n_train` per
target (rev_2q 57,586; rev_4q 44,639; rev_8q 27,988; pat_2q 57,558; pat_4q
44,592; pat_8q 27,966). Maximum `max_known_date` over the whole fit log is
2025-12-30; **0 rows have known date ≥ 2026-01-01**. No 2026-known target enters
any fit, consistent with the hard `known_date < 2026-01-01` clamp in
`growth_forecaster.py`.

## What was not checked

- Numeric PIT recomputation of the pass-through ratios themselves
  (`roe`, `ocf_to_pat`, `op_margin_pctile`, `pat_pctile`, `net_debt_to_rev`,
  `pe_ratio`, `ocf_yield`, `earnings_yield_recurring` numerator) beyond proving
  they equal the `t260_v5` forward-panel columns; their equity/AR/recurring-PAT
  inputs were not rebuilt. Finding 1 covers their provenance.
- Numeric recomputation of the remaining feature families
  (`ins_buy_*`, `deal_*`, `sast_*`, `short_*`, `cc_*`, `policy_*`, `fr_*`,
  promoter sell/pledge amounts). Their builders were read: all event avail dates
  go through the 15:30 IST session rule, symbol mapping is date-windowed, and
  BSE insider uses depository date + 7 days. Not sampled.
- `score_*` behaviour in 2026 beyond the frozen-fit stamp (4Q targets for most
  2026 months are not yet knowable, so 2026 IC is truncated by construction).

## Reproduction sketch

Snapshot `truth_2026-12-08.duckdb` read-only; seeds 294 (samples), 294–296
(placebos). Lag/placebo books: `python -m reality_engine.research.factor_loop run`
with the W3-0101 spec cloned per score column, `--extra-feature` a
`date, entity_id, audit_lag0/1/3, audit_placebo1/2/3` parquet built from
`predictions.parquet` (lag = same entity 1/3 panel months earlier; placebo =
within-month permutation), `--panel D:/RealityEngine/t260_v5/forward_panel.parquet`,
`--no-ledger`, post-mortems to a temp dir (never the real ledger). Lag 0 must
reproduce W3-0101 (+39.9% / 1.84 / −18.1%) before reading lag 1/3.
