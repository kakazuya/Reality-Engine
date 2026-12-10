# Fast trial engine for the factor loop (T-275)

`reality_engine/research/factor_loop.py` runs one factor hypothesis as a
full Rs 1 crore cash-equity book, scores it after cost and tax against each
of the five FRAMEWORK indices separately, appends one row to the shared
T-258 ledger, and writes a post-mortem skeleton. It exists so hundreds of
W3 trials and W5 books can run against the same honest accounting instead
of one-off scripts.

## Run it

```powershell
$env:PYTHONPATH = '.'
python -m reality_engine.research.factor_loop run specs.json `
  --snapshot D:/.../truth_2026-12-08.duckdb `
  --panel D:/RealityEngine/t260_v5/forward_panel.parquet `
  --extra-feature extra.parquet `
  --index-history D:/RealityEngine/w3/indices/index_history_2010_2026.parquet   # optional
```

`--index-history` is **default off**; with it off, spec hashes, the engine
fingerprint, ledger rows/schema, locks and NAVs are unchanged (see
"Index-history override" under the multi-regime protocol below).

`specs.json` is a list of trial objects (or `{"specs": [...]}`). In Python:

```python
from reality_engine.research import factor_loop as fl
results = fl.run_trials(specs, workers=1, snapshot=snap, panel_path=panel)
one = fl.run_trial(spec, data)          # data pre-built once for a batch
done = fl.postmortem_complete("W3-0001")
```

Inputs are explicit: snapshot (read-only DuckDB), panel parquet, optional
extra feature parquets keyed `(date, entity_id)` or `(date, isin)`. Extra
features join point-in-time: the latest row with `known_at <= signal date`
(`date` when `known_at` is absent) is used, so a value known after the
month-end signal never leaks into that month's selection. Available extra
feature: the W7 sector event feature
(`D:/RealityEngine/ontology/w7_sector_event_feature.parquet`, columns
`w7_sector_event_6m`, `w7_sector_event_12m`, `w7_sector_event_n12m`; see
`docs/research/EVENT_SPOTTER.md`, "Monthly sector event feature for W3").

Future-outcome columns are refused everywhere a signal input is taken
(`TrialSpec` construction, signal preparation, filter/veto masks and
extra-feature joins all raise `ValueError`): `ret_ex_6m/12m/24m`,
`known_6m/12m/24m`, `fwd_1y_rev/pat/ocf`, `fwd_1y_known_date`, the
derived `realised_*_1y` family and `excess_126`/`excess_252`, matched by
the patterns `ret_ex_*`, `known_*`, `fwd_1y_*`, `realised_*`, `excess_*`,
`surprise_*` and any other `fwd_*` name. Engine v4 (T-292) widens this
with the W2 forecaster prediction file's realised-future columns
`target_rev_2q/4q/8q` and `target_pat_2q/4q/8q` (patterns `target_rev_*`,
`target_pat_*`, refused in scores, per-sleeve scores, filters, vetoes and
extra-feature joins); the point-in-time prediction columns `score_*`,
`pred_*` and `naive_*` stay allowed. They may be used only as the
evaluation target. Point-in-time estimate columns stay usable:
`fwd_ey_1y*`, `fwd_pe_1y`, `fwd_ocf_yield_1y`, `fwd_p_sales_1y`,
`fwd_ev_ebitda_1y`, `fwd_ebitda_ev_1y`, `fwd_value_rank`,
`fwd_vs_ttm_ey_spread`, `fwd_valuation_guard` and `est_*` (checked
against `STAGE2_V2_OPTIONAL_FACTORS` and the panel schema; every
legitimate `fwd_*` column in the schema is allowlisted).

## TrialSpec

Frozen dataclass; `spec_hash()` is a stable 12-hex hash over every economic
field, and `to_dict`/`from_dict` round-trip through JSON. `trial_id`
(`W3-<NNNN>`) is allocated by the engine under the ledger lock, never
chosen by the caller, and is excluded from the hash.

| Field | Meaning |
|---|---|
| `hypothesis`, `expected` | Free text carried into the ledger and post-mortem |
| `score` | List of `(column, sign, weight)`; percentile ranks per date, signed weights folded in exactly like `forward_backtest.compute_composite_score` |
| `filters`, `vetoes` | `{column, op, value}` rules (`>= <= > < == != in`); filters restrict the ranked pool, vetoes drop names at selection (slots backfill). Both are KEEP-conditions: a name stays only if it passes every rule (`eval_rule_mask`), so "veto names with an adverse event" is written `{"column": "adverse_any_6m", "op": "==", "value": false}`, not `>= 1` (that inverted form made W3-0199 and W3-0202, 10 Dec) |
| `n_stocks` | 15 to 30 (validated) |
| `weighting` | `equal`, or `inv_vol` capped (reuses `forward_backtest` capped inverse-vol weights) |
| `rank_buffer` | 0 = off; else hold a name until its rank falls below this (at least `n_stocks`) |
| `cash_rule` | `none`, `regime` (NIFTY 500 vs 200-day mean, reuses `_causal_regime_scale_weight`), or `drawdown` (reuses `_causal_dd_brake_scale` at rebalance) |
| `stop_rule` | Optional `{"pct": ...}` and/or `{"atr_mult": ...}` trailing stop (reuses `_compute_trailing_stop_dist`) |
| `phase` | `learn`, `check`, or `prove` (one 2021-2025 path, sliced for the verdict); `live` needs `lock_id` |
| `index_gate`, `breadth_gate`, `dd_brake_daily`, `vol_target`, `sector_cap`, `tax_aware_hold` | Engine v2 daily risk rules, all default off; see "Engine v2" below. `index_gate` takes an optional `reentry_sma_days` (int, `< sma_days`) for an asymmetric re-entry; absent/`None` is off and byte-identical. Its `index` may also be a list of 2–5 names (composite gate, see below); a single string (the default form) is unchanged |
| `sleeves` | Engine v4 (T-292), default off (`None`): tuple of `{score, filters, vetoes, n_stocks, weight[, weighting, rank_buffer]}` dicts, weights summing to 1; when set, top-level `score` must be `()` and `n_stocks` must be `None` (top-level filters/vetoes must also be empty); see "Engine v4" below. A sleeve may instead be an event-triggered sleeve `{event, weight}` (P9c, default off); see "event-triggered sleeves" below. `strategy_check` recomputes score sleeves independently (equal weighting only; per-sleeve `inv_vol`/`rank_buffer`, `corr_skip` and event sleeves stay refused there); see "Independent check of sleeve books" below |
| `corr_skip` | W3/W5 v2 engine option, default off (`None`, dropped from `spec_hash()`/`locked_signature()`): `{lookback, max_mean_corr, min_obs}` (missing keys default to 60 / 0.5 / 40); correlation-aware selection inside `_select` (and per sleeve), see "corr_skip" below |

## Money, universe and sizing

- Capital Rs 1 crore, long-only cash equities, monthly review: signal on
  the month-end close, trade at the next session's open. Cash earns 0%.
- Eligible only with 20-session average daily traded value at least
  Rs 50 lakh (causal, from the cached ADV matrix), backed by at least
  15 valid sessions, and raw price at least Rs 10 on the signal date.
  The shared `trading_limits` ADV helper still uses its minimum of
  5 valid sessions for other callers; 15 is this engine's universe test
  only (`ENGINE_ADV_MIN_SESSIONS`).
- Each position is at most `0.10 * ADV20`. The engine also records how
  many sessions building it at 2% of ADV per day would need (in the
  trial result and post-mortem); execution itself is at the rebalance open.
- Cost is 0.30% per round trip (0.15% a side on traded value).
- Tax: FIFO lots, short/long split at 365 days. Each realised gain is
  taxed at the rate in force on its own sale date — snapshot `tax_rules`
  rows `stcg_rate` (0.15 to 2024-07-22, then 0.20), `ltcg_rate` (0.10,
  then 0.125) and `ltcg_exemption_inr` (Rs 1,25,000 from 2024-04-01),
  else the `sip_backtest` schedule (same split at 2024-07-23, exemption
  Rs 1,00,000 then Rs 1,25,000) — so the 2024-07-23 change never
  re-taxes earlier FY gains at the new rate. Fragments are pooled per
  FY by bucket and sell-date rate regime and the FY total is
  re-totalled on each sale (a later loss still refunds tax already
  taken that year): losses net within the same bucket first (ST vs ST,
  LT vs LT; a loss pool offsets the latest other-regime gain pools
  first), an excess short-term loss then offsets long-term gains in the
  same FY before the LT exemption, and a long-term loss never offsets
  short-term gains. The LT exemption is consumed chronologically on the
  remaining LT gains up to the largest cap in force that year. The
  `cess_rate`/`surcharge_cap_cg` rows in `tax_rules` are ignored, by
  this engine and by the repo schedule alike — no cess is charged.
  Both after-tax and pre-tax (cost-only) NAVs are reported.
- Deliberate differences from `run_portfolio_book`: full capital instead
  of the 10% allocation slice, veto backfill instead of wasted slots,
  drawdown brake applied at rebalance only, no strategy-kill liquidation
  (the verdict's drawdown leg replaces it).

## Verdict, statistics and ledger

For learn (2021-2023), check (2024-2025) and prove (2021-2025) the engine
reports strategy CAGR, annual Sharpe (rf = 0, daily), Sortino and maximum
drawdown after cost and tax, beside each index's `tri` (pre-tax) numbers
and an information column: the index's CAGR after buy-and-hold tax on
Rs 1 crore. An index is **beaten** only if strategy CAGR and Sharpe are
higher and maximum drawdown no deeper in learn **and** check **and**
prove. Output is `n_beaten` (0-5) and `passes_all_five`.

Per trial: a one-sided Newey-West p-value on daily excess return over the
strongest index by CAGR in the ledger window; 20 same-date score shuffles
(placebo p on cost-only excess CAGR — fast path reuses the observed cash
scales and runs without trailing stops or tax, so read it as a selection
null, not a full re-simulation); and a shuffled-month-order test (20
recompositions of monthly pre-tax returns, p on maximum drawdown).
The shuffle is recorded in the ledger and post-mortem as
`placebo_basis=pre_tax_cost_only`. The placebo p-value is
anti-conservative when after-tax excess is small, because tax drag is
absent from both the observed and null placebo paths.

Every trial, failed ones included, appends one row to
`D:/RealityEngine/backtest_ledger/trials.csv` in the existing schema
(`book` = trial id, `book_key` = `trial@spec_hash`, `book_set` recorded in
`runs.jsonl` as `w3_factor_loop`), so `recompute_global_stats` counts it
in `m_total_cumulative`, global BH q-values and deflated Sharpe. Appends
take the `.lock` file in the ledger directory, allocate the trial id
inside the lock, and replace files atomically. A re-run of the same spec
gets a new trial id and a new row.

## Post-mortems and the 2026 guard

Each trial writes `tasks/backtests/postmortems/<trial_id>.md`: hypothesis
and expected, the 5×3 results table, by calendar year, by NIFTY 500
regime, by sector and size tercile (top contributors and detractors by
P&L), month hit rate, five best and five worst holdings, placebo result,
and empty `## Why it worked or failed` / `## Next trial and why` sections
marked `TODO`. `postmortem_complete(trial_id)` is False while any TODO
remains.

Any window touching 2026 (`phase="live"`) is refused unless `--lock-id`
names a record under `D:/RealityEngine/w3/locks/`; each live look is
logged to `D:/RealityEngine/objective/live_looks.jsonl`. A refused look
writes no ledger row.

## Multi-regime protocol for v3 and later (pre-registered 10 Dec 2026, before any v3 trial)

Why: three locked versions (v1, v2a, v2b; one family of insider / growth / surprise books) passed 2021-25 and all failed the same blind 2026 run (-9.9%, -11.2%, -5.8% vs small/mid indices +2% to +9%). Signals that won 2021-23 faded in 2024-25 and the reverse; two regimes are not enough evidence (`TRIAL_SYNTHESIS.md`, Synthesis 7 and the standing note).

Rules for any v3 candidate:
1. **Three test periods, all required**: 2016-07-29..2020-12-31 (holdout window, `phase="holdout"`), learn 2021-23 and check 2024-25, each beating all five indices on CAGR and Sharpe after cost and tax with the worst fall no deeper than the shallower of NIFTY Midcap 150 and NIFTY Smallcap 250 over the same period (10 Dec bar). For 2016-20 the indices come from `D:/RealityEngine/w3/indices/index_history_2010_2026.parquet` (`docs/research/INDEX_HISTORY.md`): any index that is a price series or a stated proxy there is reported with that label, and the verdict states it.
2. **Sub-periods reported separately, not as extra pass bars**: the 2018 small-cap fall (2018-01-01..2019-08-31) and the 2020 crash and recovery (2020-01-01..2020-12-31): book vs each index, return and worst fall.
3. **Decide on 2016-20 and 2021-23 together; check on 2024-25.** No parameter is changed after a run; every run is counted.
4. **Data honesty**: fundamentals before 2021 are survivor-biased until W1 joins W4's `results_2010_2020.db` / `shp_2015_2020.db` with delisted ISINs into a truth snapshot (W2 T-314: FY coverage 3-7%, delisted coverage 0). Any 2016-20 result that uses fundamentals on today's data is labelled "survivor-only, not a pass". Price, volume, delivery, deal, corporate-action and NSE insider / SAST signals (insider from 2015-11) are usable now.
5. **2026 is no longer fully blind for this family**: it has been looked at three times (v1, v2a, v2b). A v3 that passes 1-3 gets one 2026 run; its report states that discount, and the family-wise BH test counts all 2026 looks.
6. **The NIFTY 500 200-day gate** (the shared element of the three 2026 failures, which held cash through both 2026 rebounds) is studied on 2016-20 only; it is never tuned on 2026.
7. **Blind periods held back (Shivam, 10 Dec 2026: "yeah, held it back")**: (a) historical blind 2010-01-01..2015-12-31 and (b) forward blind 2027-01-01..2027-06-30. No factor-loop trial or checker/cleanroom recomputation computes returns, ICs, spreads or any other outcome over them, and no rule is chosen by looking at them. Features may read 2010-15 data only as warm-up for dates from 2016 (e.g. 12-1 momentum on 2016-07-29, the existing 2014-01-01 holdout warm-up). Each locked version gets one look per blind period, only after passing rules 1-3, logged in `D:/RealityEngine/objective/live_looks.jsonl` with the count of earlier looks; the 2027 look waits until the period has ended. The report states the survivorship of the 2010-15 data used. Enforcement lives in `factor_loop` (periods defined once in `reality_engine/research/blind_periods.py`, imported by `factor_loop`, `strategy_check` and `strategy_cleanroom`, never copied): `check_blind_guard` (called in `_run_book` after cheap window validation but before any outcome is computed, the check+append held under the looks `.lock`, so `run_trial`/`run_trials`/CLI `run` and `run_rolling` all refuse first) refuses an outcome window overlapping a blind period unless the spec's `lock_id` record exists with a matching `engine_signature` and no earlier look for that lock in that period is logged; the allowed look is logged by `log_blind_look` in `live_looks.jsonl` with its `blind_period` and `earlier_looks` count, and the 2027 look refuses while today is on or before 2027-06-30. A blind look never covers a window overlapping the 2026 live year. Warm-up reads (e.g. the 2014-01-01 holdout starts) are unaffected. The 2026 live look is also re-checked and logged under the same looks `.lock` in `run_trial`, and the live counter fails closed on a malformed looks file, like the blind counter. Known limits: an entry with an empty `blind_period` counts as a live look, and a lock holder older than 600 s can be stolen. `forward_backtest` and `strategy_runner` carry no blind guard (their fixed internal windows make blind windows unreachable there), so enforcement is the factor loop and its checker/cleanroom recompute paths only, not system-wide.

### Index-history override (`--index-history`, optional, default off)

`factor_loop run --index-history <parquet>` (Python: `run_trials(...,
index_history_path=...)` / `run_trial(...)` / `build_engine_data(...,
index_history_path=...)`; `run_grid` forwards it) reads every index series
the engine loads — the five FRAMEWORK indices plus NIFTY 500 (the gate) —
from the parquet instead of the snapshot's `index_tri`. The parquet
(`index_name, date, value, kind, source, proxy`; names `NIFTY 500`,
`NIFTY MIDCAP 150`, `NIFTY SMALLCAP 250`, `BSE Sensex`, `BSE 250 SmallCap`,
`BSE IPO`; shipped file
`D:/RealityEngine/w3/indices/index_history_2010_2026.parquet`, see
`docs/research/INDEX_HISTORY.md`) is loaded in full; the legacy warm-up
slices downstream still apply to non-extended specs.

Overlap is asserted at build time and fails loudly: on dates both sources
cover in 2019-01-01..2026-12-04 the parquet must equal `index_tri` exactly
(no tolerance; the parquet may fill snapshot gaps, e.g. the NIFTY
2026-10-16..11-11 gap). Non-TRI rows, unknown/duplicate/missing series
also raise. With the override off, spec hashes (locked v1 keeps
`a4f7ee96ceb7` / `e451befc97e3ff85`), the engine fingerprint, ledger
rows/schema, the locks `v1.json`/`v2a.json`/`v2b.json` and NAVs are
unchanged.

**Holdout verdict (5 indices when covered).** For `phase="holdout"` the
verdict counts all five indices when every one has data for the whole
2016-07-29..2020-12-31 window (series starts on/before 2016-07-29, ends
on/after 2020-12-31, no gap over 31 days measured from the last date
on/before the window start through the first date on/after its end — true for the shipped
parquet, false for legacy snapshot coverage). Otherwise the legacy rule
stands: only BSE SENSEX and BSE IPO count (`n_indices=2`, BSE 250 SmallCap
information only), and `n_indices` always states how many were assessed.
Proxy rows are recorded in the verdict (`index_proxies`) and the
post-mortem: BSE 250 SmallCap before 2017-12-01 is the stated
`NIFTY SMALLCAP 250` proxy (1,967 rows in the shipped file), with its
first/last proxy dates and row count.

**Sub-periods (information only).** Every holdout verdict also carries
`sub_periods` — 2018-01-01..2019-08-31 and 2020-01-01..2020-12-31, book vs
each of the five indices (total return and worst fall) — mirrored as a
"Holdout sub-periods (information only, not pass bars)" table in the
post-mortem. They never count toward `n_beaten`/`passes_all_five`.

**Binding the file.** When the override is used, its sha256 is recorded in
the trial fingerprint parts (hence the ledger fingerprint and the
`runs.jsonl` components), in the ledger row (`index_history_path`,
`index_history_sha256` columns, added only when used), in the verdict and
post-mortem, and — for `factor_loop lock --index-history <parquet>` — as an
`index_history` file record sealed into the lock's `record_sha256`
(`strategy_check verify` then also checks that file's hash/size; legacy
locks without the field keep their exact sealed payload). At a live run
the guard binds the file the same way — `check_live_guard(...,
index_history_path=...)` in the engine and `strategy_check check
--window live --index-history <parquet>` in the checker: a lock made
with the override refuses a run with no file, an absent file, or a
different-hash file (a same-hash copy at another path passes), and a
lock made without the override refuses a run that passes one; a lock
whose `index_history` entry has no sha256 is refused as a broken seal, and
a directory passed as the file is refused as a guard error; legacy
locks plus no-override runs are unchanged. Passing
`index_history_path` together with pre-built `data` raises instead of
being silently ignored.

## Speed and cache

Price, ADV and return matrices build once per snapshot and cache as one
parquet file (`px_<snapshot>.parquet`, about 100 MB for the 2026-12-08
snapshot over panel entities) under `D:/RealityEngine/w3/cache/`; later
runs read it and only fetch entities the panel adds. Measured on this
machine: cold build plus two demo trials 94 s wall; warm single trials
9.2 s (value) and 14.3 s (momentum) including 20 placebos — inside the
15 s target, with little headroom on the momentum trial.

## Demo trials (truth_2026-12-08, panel t260_v5)

Both are top-20 equal-weight monthly books, no filters, vetoes, cash rule
or stop. Neither beats any index in all three windows.

| Trial | Score | Prove CAGR (after tax) | Prove Sharpe | Prove maxDD | NW p | Placebo p | Costs + tax (Rs) |
|---|---|---|---|---|---|---|---|
| W3-0001 | `fwd_ey_1y_secz` | +16.3% | 0.79 | -32.8% | 0.772 | 0.667 | 9,87,882 + 28,45,897 |
| W3-0002 | `mom_12_1` | +23.6% | 1.11 | -36.8% | 0.467 | 0.048 | 14,41,374 + 45,13,303 |

Strongest index on prove is NIFTY MIDCAP 150 (+23.8% CAGR, Sharpe 1.39,
maxDD -21.1%). The value book was strong in learn (+34.8%, Sharpe 1.50)
and collapsed in check (-7.4%, Sharpe -0.22). The momentum book was weak
in learn (+22.0% against +30% to +33% for the smallcap indices) and strong
in check (+26.5%, Sharpe 1.19), finishing just behind the strongest index
on CAGR but well behind on Sharpe and drawdown. Ledger `m_total_cumulative`
moved 459 to 461 with these two rows. Researcher conclusions belong in
the two post-mortems' TODO sections, not here.

### Fix round 1 re-run (T-275, 2026-12-09, temp ledger copy only)

After the future-column refusal, the sale-date tax fix (with
cross-bucket set-off) and the 15-session ADV universe test, both demo
specs were re-run into a temporary copy of the ledger (allocated
W3-0003/W3-0004 there; the real `D:/RealityEngine/backtest_ledger/` was
not written — logging these re-runs is a separate decision). Neither
re-run beats any index (0/5), as before.

| Demo spec | Window | Original CAGR | Re-run CAGR | Original tax (Rs) | Re-run tax (Rs) |
|---|---|---|---|---|---|
| W3-0001 `fwd_ey_1y_secz` | learn / check / prove | +34.8% / -7.4% / +16.3% | +34.78% / -7.26% / +16.38% | 28,45,897 | 27,77,312 |
| W3-0002 `mom_12_1` | learn / check / prove | +22.0% / +26.5% / +23.6% | +21.97% / +26.94% / +23.78% | 45,13,303 | 43,17,024 |

Costs moved only with the cash path (W3-0001 Rs 9,87,882 to Rs 9,88,676;
W3-0002 Rs 14,41,374 to Rs 14,45,755). For W3-0002 the rate fix alone is
worth Rs 198,432 on the original fragments (5% of the Rs 39,68,648
pre-change FY25 ST net); the re-run tax falls by Rs 196,279, the small
difference being intra-FY25 cash knock-on once earlier gains keep their
15% rate. W3-0001's Rs 68,585 tax fall includes the FY25 cross-bucket
set-off (a short-term loss year against long-term gains). Re-run
placebo p-values are unchanged in substance (0.667 and 0.048) and now
recorded with `placebo_basis=pre_tax_cost_only`.

## Engine v2: daily-evaluated risk rules (T-289)

All v2 rules are new `TrialSpec` fields, **default off** (`None`): a spec
that sets none of them hashes, selects, trades and scores exactly as
before (unset v2 fields are dropped from `spec_hash()`, so stored trial
hashes such as W3-0013's `e4e7ec0bd718` are unchanged). The daily rules
are evaluated at every session close on closes up to that day only and
trade at the **next session's open**, pro rata; a daily scale landing on
a monthly rebalance day folds into that rebalance instead of trading
twice. Combined daily exposure is the product of the active rule
scales. Costs and tax apply to every v2 trade (same FIFO/FY tax path).
Pending trailing stops still execute first at the open.

| Field | Shape | Semantics |
|---|---|---|
| `index_gate` | `{index, sma_days, mode, confirm_days[, reentry_sma_days]}` | `index` is one of `NIFTY 500`, `NIFTY SMALLCAP 250`, `NIFTY MIDCAP 150`, `BSE Sensex`, `BSE 250 SmallCap`, `BSE IPO` (any case accepted in spec) given as a single string, or a list of 2–5 distinct such names (order as given, never sorted) for the composite gate (see the composite note below). Off after `confirm_days` consecutive closes below the trailing `sma_days` mean (full window required), on again after that many closes at/above it — or, when `reentry_sma_days` is set, after that many closes at/above the shorter trailing `reentry_sma_days` mean instead (see the re-entry note below). Off scale: `mode="all_cash"` → 0, `"half"` → 0.5. On re-entry the book is re-bought at the next open into the most recent month-end target weights (stored pre-fold), re-checked at the prior close for ADV ≥ Rs 50 lakh with 15 sessions, price ≥ Rs 10, and no pending stop. |
| `breadth_gate` | `{sma_days, off_below, on_above, mode}` | Daily share of names (full finite window in the close matrix) closing above their own trailing `sma_days` mean. Off when share `< off_below`, on when `> on_above`, holds state between (hysteresis); `mode` as above. |
| `dd_brake_daily` | `{start, full, min_scale, power, recover_frac, cooldown_days}` | Daily scale from the existing convex `_causal_dd_brake_scale` on after-tax drawdown from the running peak. At `full` it latches at `min_scale` until drawdown recovers to `(1 - recover_frac)` of the worst latched drawdown or `cooldown_days` sessions pass (first wins), then returns to the convex scale. |
| `vol_target` | annual vol float, or `{target_vol, lookback}` | Scale `min(1, target_vol / trailing realised vol)`, vol = std of the book's last `lookback` (default 20) daily after-tax NAV returns × √252. 1.0 until 5 returns exist. |
| `sector_cap` | int or `{max_per_sector}` | At most that many selected names per panel `sector` at a rebalance; unknown sector counts as its own per-name group. Applied inside `_select`, so the fast placebo path sees it too. |
| `tax_aware_hold` | bool / int days / `{days}` (default True = 30) | At a monthly rebalance, a sell/trim is deferred when the oldest lot is within `days` of the 365-day long-term line, the position gain at the exec price is positive, no stop is pending/triggered, and the name is still in the ranked eligible pool (ADV + price pass at the signal date). Counted in the result. Daily gate/brake sells override the hold. |

Asymmetric re-entry (`index_gate.reentry_sma_days`, optional, default
off): a whole number with `1 <= reentry_sma_days < sma_days` (bools,
fractional values such as `50.5` and values `>= sma_days` are refused; a
whole-number float such as `50.0` is accepted and stored as `50`). The gate turns off exactly as
above — after `confirm_days` consecutive closes below the trailing
`sma_days` mean, full window required. Once off, it turns back on after
`confirm_days` consecutive closes at or above the trailing
`reentry_sma_days` mean (full window required for that mean, too)
instead of waiting to clear the `sma_days` mean; a close below the
re-entry mean resets that count. Confirmation counting restarts at each
transition, so closes above the re-entry mean seen while the gate was
still on do not count towards re-entry. There is no latch: while on,
the off rule above applies unchanged, so a price that stays below the
`sma_days` mean after a re-entry can turn the gate off again after
`confirm_days` further closes below it. Timing is the daily rules'
timing: the state for a day uses closes up to that day only (strictly
causal, no look-ahead), the legacy/extended warm-up slicing is the same
slice the `sma_days` gate uses, and the resulting scale trades at the
next session's open. The key is emitted in `to_dict()` only when set, so
an absent or explicit-`None` value leaves behaviour, `spec_hash()` and
`locked_signature()` byte-identical — the locked v1 spec keeps
`spec_hash` `a4f7ee96ceb7`, `engine_signature` `e451befc97e3ff85` and
checker `spec_sha256`
`bf2d6a91c77da1d0800904316124497bed6ea5cfe6cb7b5e2ff82280ccd91759`.
This is an option for a future version (OBJECTIVE section 2: justified
on 2021-2025 data only); it changes no locked spec on its own.

Composite index (`index_gate.index` as a list, optional, default off):
`index` may be a list of 2–5 distinct non-empty index names from the same
set as a single gate (each entry canonicalised exactly like a single
name; order is stored as given and never sorted — order is part of the
spec and changes `spec_hash()`/`locked_signature()`; duplicates after
canonicalisation, empty/non-string entries, lists outside 2–5 and unknown
names are refused). The gate is then computed on a daily-rebalanced
equal-weight composite of the members' TRI series, built by
`_composite_index_series` from each member via `_index_series_for`
(`EngineData.index_closes`):

- Only dates on which **every** member has a value enter the composite,
  in date order. The composite level is 1.0 on the first such date; each
  later kept date multiplies the level by `1 + mean(member returns since
  the previous kept date)` — the members' daily TRI returns averaged
  equally that day (daily rebalancing of returns, not an average of
  index levels).
- A date where any member is missing is **dropped**: it contributes no
  return, and the next kept date's return for every member is measured
  from the previous kept date (spanning the gap). Members are never
  averaged over a subset. The composite series is then aligned to trading
  days exactly as a single index is (forward-filled, causal), so timing
  is unchanged: `_index_gate_states` with the same `sma_days`, `mode`,
  `confirm_days` and optional `reentry_sma_days`, the same legacy slice
  from `LEGACY_MARKET_START` (or full history under `extended_warmup`),
  evaluated at the close and traded at the next session's open, strictly
  causal (a day's level uses member values up to that day only).

A string `index` (the default form) takes today's path exactly — same
alignment, same gate, byte-identical `spec_hash()`, `locked_signature()`,
checker `spec_sha256` and NAVs (locked v1 keeps `a4f7ee96ceb7` /
`e451befc97e3ff85` / `bf2d6a91c77da1d0800904316124497bed6ea5cfe6cb7b5e2ff82280ccd91759`).
Every allowed member is already loaded wherever a single gate index is
loaded today: `build_engine_data` loads all five benchmarks plus
`NIFTY 500` via `forward_backtest.load_index_closes_from_duckdb` (the
frames path takes `index_closes` as given), the fast placebo path loads
no gate index at all (it reuses the observed daily scales, so it inherits
the composite gate unchanged), and `strategy_check` loads all six series
and mirrors this composite rule for list specs (its string specs and
hashes are unchanged). Real-data check (10 Dec 2026, read-only
`truth_2026-12-11`, `NIFTY SMALLCAP 250` + `NIFTY MIDCAP 150`): composite
first date 2019-01-01 (both members start there, identical calendars,
1,950 kept dates); the 200-day mean is first full at the 200th kept date,
2019-10-25, on full history — under the legacy default warm-up slice it
is first full at 2021-06-21; the 200-day/`confirm_days=1` composite gate
is off on 191 days in 2021-2025 under either warm-up.

Reporting: every result carries `result["v2"]` — days in cash (no
holdings at close), days cash over half, turnover (traded value / mean
NAV), total daily-rule trades and a per-rule breakdown (`trades`,
`events`, `off_days`), sector-cap rejections, tax-aware deferred
sells, the executed daily trade log and the daily scale by date. The
post-mortem gains an `## Engine v2 daily risk rules` section with the
same numbers; the ledger row gains `v2_days_in_cash`, `v2_gate_trades`
(index + breadth), `v2_brake_trades`, `v2_vol_trades`, `v2_turnover`,
`v2_deferred_tax_sells`. Trade attribution is shared: when several
rules change scale the same night, that open's trade count is credited
to each changed rule. The cost-only fast placebo path still reuses
observed monthly scales only and does not re-simulate daily trades.

Batch research: `fl.run_grid(base_spec, variants, data=...)` runs
dict-overrides or `TrialSpec` variants in one process over one shared
`EngineData` (price cache built once); extra kwargs forward to
`run_trials`.

Demo evidence (9 Dec 2026, temp ledger copy only — real
`D:/RealityEngine/backtest_ledger/` untouched; `placebo_draws=0`, warm
cache, ~1 s per trial). Base spec is W3-0013 (`ttm_pat_yoy` top-20
equal-weight prove; its stored hash reproduces, and default-off prove
numbers reproduce to the displayed rounding: CAGR +33.0%, Sharpe 1.40,
maxDD −28.4%).

| Variant (prove 2021-2025, after tax) | CAGR | Sharpe | maxDD | Costs (Rs) | Tax (Rs) | Daily trades | Days in cash |
|---|---|---|---|---|---|---|---|
| baseline (v2 off) | +33.0% | 1.40 | −28.4% | 15,47,191 | 63,55,783 | 0 | 0 |
| (a) index_gate NIFTY 500 sma200 | +33.2% | 1.58 | −19.0% | 19,25,729 | 68,62,631 | 360 | 199 |
| (b) index_gate NIFTY SMALLCAP 250 sma100 | +29.7% | 1.56 | −19.8% | 23,98,969 | 58,09,765 | 780 | 348 |
| (c) breadth gate sma50 (off <35%, on >45%) | +24.9% | 1.40 | −20.9% | 17,47,376 | 43,91,387 | 620 | 374 |
| (d) dd_brake_daily start 4% full 12%, `cooldown_days=20`, `recover_frac=0.5` (default), `min_scale=0.10`, `power=1.5` (defaults) | +14.4% | 1.14 | −14.3% | 9,77,429 | 19,65,514 | 9,932 | 0 |
| (e) vol_target 15% | +23.4% | 1.26 | −22.0% | 19,44,922 | 39,26,572 | 17,794 | 0 |

Caveats: demo (d) needs `cooldown_days=20`; with the default (`cooldown_days` unset) the same brake gives +12.2% / -13.4% (second check, own loop). Index and breadth SMA windows count market sessions from `MARKET_START` 2020-09-01, so a 200-day gate has no signal until about June 2021 and the first months of 2021 are ungated. The ledger placebo reuses the monthly scales and gives the null no daily protection, so `placebo_p` is biased toward passing for v2 trials; `passes_all_five` does not use it. `sector_cap` treats each unknown-sector name as its own group, so unknowns are effectively exempt. (d) and (e) change scale most days, so their trade counts are
inflated by many tiny pro-rata trims (turnover stays 38x/61x — the
trades are small); a minimum-trade band for those two rules is a
follow-up if they are promoted. W3-0040's exact stored spec text was
not recoverable from the ledger (hypothesis string truncated), so its
reproduction is covered by the hash-preserving default-off tests and
the W3-0013 real-data reproduction above, not a direct re-run.

## Engine v3: staged execution, stress window, rolling starts (T-291)

All v3 additions are **default off**: `execution=None` and
`extended_warmup=False` are dropped from `spec_hash()`, so stored specs
(W3-0013 `e4e7ec0bd718`, W3-0077 `edbcaa2c1ad6`) keep their hashes and,
with the legacy warm-up below, their numbers.

### Staged execution (`execution`)

`{"participation": 0.02, "max_sessions": 10}` implements Shivam's rule: a
position trades at most 2% of a day's traded value per session. Every buy
or sell — monthly rebalance, daily gate/brake entry or exit, trailing
stop — becomes a pending order executed in slices at each session's open.

- **Cap value choice:** the slice traded at day *t*'s open is capped by
  `participation ×` the **previous** session's traded value (`value_inr`,
  close × volume as held in the snapshot), because day *t*'s traded value
  does not exist yet at the open. The previous session's ADV20 is the
  fallback when no value matrix is present (frames built outside
  `build_engine_data*`).
- Unfilled quantity carries to the next session at that session's open.
  Cost (0.15% a side) and FIFO/FY tax apply per executed slice, as today.
- After `max_sessions` sessions the remainder is **dropped for buys**
  (it stays in cash — reported as cash drag) and **force-sold at the
  open for sells**. Counts and Rs values are in `result["v3"]` and the
  ledger columns `v3_dropped_buy_orders`, `v3_forced_sell_orders`,
  `v3_dropped_buy_value_inr`.
- Gate/brake decisions made while an order is in progress apply to the
  remaining quantity: a new daily scale recomputes the pending order
  against that day's desired target (a scale of 0 cancels a pending buy
  and sells what was already bought). Session counts carry over when an
  order is resized on the same side; opposite-side replacement counts
  as cancelled. Final book liquidation at the last close is not staged.
- Per-trial reporting (`result["v3"]`, post-mortem section, ledger):
  average and maximum sessions per order, share of orders needing more
  than one session, buy/sell/cancelled/dropped/forced counts, and cash
  drag (dropped buy value at the drop-day open).

### Stress window and extended warm-up

`phase="stress"` runs signals 2019-07-31..2020-12-31 (window
2019-07-31..2020-12-31) with the usual single-window verdict logic
against the five indices. It needs engine data built from the early
starts — `run_trial`/`run_trials` select them automatically for a stress
or `extended_warmup=True` spec when building data themselves
(`market_start=EARLY_MARKET_START` 2018-01-01, `index_start=
EARLY_INDEX_START` 2017-12-01; the market cache file is keyed by start
date so legacy rows are never reused for an early build). Passing
pre-built legacy data to a stress spec raises an error naming this.

Earliest valid signals (measured on truth_2026-12-08): the panel starts
2019-01-31 and `px_daily` is far older, so ADV20 is valid well before
2019-07-01 from the 2018-01-01 cache. Index SMA200 is valid at
2019-07-01 for BSE Sensex / BSE IPO (history from 2010) and BSE 250
SmallCap (from 2017-12-01), but **not** for the NIFTY series, which start
2019-01-01 in `index_tri`: their first full 200-session window ends
2019-10-25, so a NIFTY SMA200 gate is inactive (on) until then. The
stress window therefore still tests 2019 H2, with NIFTY gates warming up
inside it.

`extended_warmup=True` counts SMA windows (index gate, breadth gate,
monthly regime bench) from the data start. The default (`False`) counts
only from the legacy starts (market 2020-09-01, indices 2019-01-01) even
on early-built data, so stored trials reproduce exactly. The price of
extended warm-up on prove: a 200-day gate can now turn off in
2021 H1, where the legacy gate was still warming up. That delta is
reported as its own line in the demo evidence below; use
`extended_warmup=False` (the default) to reproduce stored rows.

### Rolling starts and the neighbourhood grid

`fl.run_rolling(base_spec, starts, length_months, data=..., out_csv=...)`
runs one fixed spec over windows starting in 2021-01..2024-12 (24- and
36-month windows; a window that would touch 2026 is refused) and reports
after-cost-and-tax CAGR, Sharpe, max drawdown and the number of the five
indices beaten per window. **These rows are descriptive analysis of a
fixed spec, not ledger trials**: no ledger row is written and no placebo
is computed. `expand_variants(base_spec, {field: [values]})` builds the
cartesian product over named fields — plain fields directly, `sma_days`
into `index_gate`, `signal_window` into `score`, dotted names into dict
fields — and `fl.run_grid_expanded(..., out_csv=...)` runs them (each
variant **is** a counted ledger trial when the ledger is on) and writes
a compact CSV with the fields that differ across variants.

Demo evidence (9 Dec 2026, **temp ledger copy only** — real
`D:/RealityEngine/backtest_ledger/` untouched; `placebo_draws=0` so
ledger placebo columns are empty; snapshot truth_2026-12-08, panel
t260_v5 plus insider features extra). Base spec W3-0077: top-20 by
`buy_to_prior_holding_3m`, equal weight, `cash_rule=none`,
`index_gate` NIFTY 500 SMA200 `all_cash` confirm 1, phase prove; all
other TrialSpec fields at their defaults (rank_buffer 0, no stop, no
filters/vetoes, regime_bear_scale 0.50, regime_sma_window 200). Stored
W3-0077 prove: CAGR +30.3%, Sharpe 1.70, maxDD −14.4%, 5/5 beaten.

Reproduction on legacy data (default-off v3, `placebo_draws=0`, no ledger
write) matches the stored ledger rows exactly at ledger rounding:

| Trial | Spec hash | Prove CAGR | Sharpe | MaxDD | Costs (Rs) | Tax (Rs) | Final NAV (Rs) |
|---|---|---|---|---|---|---|---|
| W3-0013 (`ttm_pat_yoy` top-20 equal, cash none) | `e4e7ec0bd718` | +33.0% | 1.40 | −28.4% | 15,47,191 | 63,55,783 | 4,20,07,442 |
| W3-0069 (`buy_to_prior_holding_3m` top-20 equal, cash `regime`) | `915f56faa489` | +29.5% | 1.55 | −17.8% | 16,11,855 | 54,05,972 | 3,66,37,238 |
| W3-0077 (base spec above) | `edbcaa2c1ad6` | +30.3% | 1.70 | −14.4% | 20,11,042 | 57,87,181 | 3,78,88,455 |

Extended-warm-up delta (separate line, temp trial W3-0115): W3-0077 with
`extended_warmup=True` on early-built data (2018-01-01 market /
2017-12-01 indices) gives **identical** prove numbers to the stored row
above — CAGR +30.3%, Sharpe 1.70, maxDD −14.4%, 360 daily trades, same
costs/tax/final NAV. For this spec the full 200-session window changes
no 2021 H1 gate decision, so 2021–2025 numbers do not change; legacy
warm-up on the same early data also reproduces the stored row exactly.

| Demo (temp ledger) | Non-default parameters vs W3-0077 base | CAGR | Sharpe | MaxDD | Beaten | Costs (Rs) | Tax (Rs) | Final NAV (Rs) |
|---|---|---|---|---|---|---|---|---|
| W3-0116 staged | `execution={"participation": 0.02, "max_sessions": 10}` (warm-up legacy) | +30.2% | 1.70 | −14.2% | 5/5 | 18,82,124 | 57,59,908 | 3,76,98,275 |
| W3-0117 stress | `phase="stress"` (window 2019-07-31..2020-12-31; execution off; extended warm-up implied by phase) | +17.7% | 0.95 | −16.2% | 0/5 | 2,09,803 | 6,32,263 | 1,27,97,581 |

Staged detail (W3-0116): 1,663 orders (963 buys, 700 sells, 52 cancelled
by later decisions); average 2.98 sessions per order, maximum 10, 41.9%
of orders needed more than one session; 3,999 executed trades vs 1,743
unstaged. 222 buy orders hit `max_sessions` with Rs 76,96,483 never
invested (cash drag, 0% in this engine); 3 sell orders were force-sold
(Rs 13,34,826). It still beats all five indices on prove; CAGR is 0.1
point lower and costs Rs 1.3 lakh lower than unstaged (less invested
after dropped buys), drawdown slightly shallower.

Stress detail (W3-0117, 408 trades, 93 days in cash): the book loses on
CAGR to every index in 2019-07-31..2020-12-31 (index CAGRs +19.6%
Sensex to +42.6% BSE IPO, strategy +17.7%) but its −16.2% drawdown is
far shallower than the indices' −38% to −45% through the 2020 crash.
The inherited hypothesis text in this spec still says SMA windows count
from 2020-09-01; under v3 stress the NIFTY 500 SMA200 window counts from
the index's first close (2019-01-01) and is first full at 2019-10-25.

Neighbourhood grid (temp ledger, `run_grid_expanded` on the W3-0077 base,
CSV at `D:/RealityEngine/w3/robustness/t291_w3_0077_grid_sma.csv`):
variants `sma_days` ∈ {100, 150, 200, 250} in `index_gate` (index NIFTY
500, mode `all_cash`, confirm_days 1 in every variant; all other fields
at base defaults; legacy warm-up; execution off).

| Temp trial | `sma_days` | Spec hash | Prove CAGR | Sharpe | MaxDD | Beaten | Costs (Rs) | Tax (Rs) |
|---|---|---|---|---|---|---|---|---|
| W3-0118 | 100 | `290247647769` | +27.9% | 1.68 | −12.5% | 5/5 | 21,24,356 | 52,21,050 |
| W3-0119 | 150 | `4a4ed2e750c2` | +28.4% | 1.66 | −19.7% | 3/5 | 23,02,571 | 53,69,712 |
| W3-0120 | 200 | `edbcaa2c1ad6` (= W3-0077) | +30.3% | 1.70 | −14.4% | 5/5 | 20,11,042 | 57,87,181 |
| W3-0121 | 250 | `2ebe1f1a725a` | +28.9% | 1.60 | −18.5% | 3/5 | 19,62,076 | 52,45,515 |

The stored sma200 variant remains the best of the four on CAGR/Sharpe
and passes all five; sma100 passes all five with the shallowest
drawdown (−12.5%) at lower CAGR.

Rolling tables (descriptive, not ledger trials) are written to
`D:/RealityEngine/w3/robustness/t291_w3_0077_rolling24.csv` and
`..._rolling36.csv`. Starts are quarterly; 24-month starts run
2021-01..2024-01 and 36-month starts 2021-01..2023-01, because a later
start's window would touch 2026 and is refused.

Rolling 24-month windows (W3-0077 base spec, descriptive — **not ledger
trials**; quarterly starts, legacy warm-up, execution off). The
2022-07..2023-01 starts beat only 1–2 indices because those windows
contain windows where the smallcap indices' rebound outruns the gated
book on CAGR/Sharpe despite its shallower drawdown; every other start
beats 5/5.

| Start | Window end | CAGR | Sharpe | MaxDD | Indices beaten |
|---|---|---|---|---|---|
| 2021-01 | 2022-12-31 | +34.5% | 1.74 | −14.4% | 5/5 |
| 2021-04 | 2023-03-31 | +28.7% | 1.55 | −14.4% | 5/5 |
| 2021-07 | 2023-06-30 | +28.4% | 1.49 | −15.4% | 5/5 |
| 2021-10 | 2023-09-30 | +28.5% | 1.54 | −15.4% | 5/5 |
| 2022-01 | 2023-12-31 | +32.7% | 1.87 | −15.4% | 5/5 |
| 2022-04 | 2024-03-31 | +37.0% | 2.22 | −12.4% | 5/5 |
| 2022-07 | 2024-06-30 | +45.5% | 2.35 | −12.5% | 1/5 |
| 2022-10 | 2024-09-30 | +52.8% | 2.58 | −12.5% | 2/5 |
| 2023-01 | 2024-12-31 | +41.1% | 2.07 | −12.6% | 1/5 |
| 2023-04 | 2025-03-31 | +39.4% | 2.00 | −12.6% | 5/5 |
| 2023-07 | 2025-06-30 | +36.2% | 1.85 | −12.7% | 5/5 |
| 2023-10 | 2025-09-30 | +25.2% | 1.38 | −12.8% | 5/5 |
| 2024-01 | 2025-12-31 | +17.8% | 1.05 | −12.6% | 5/5 |

Rolling 36-month windows (same spec and conventions): every quarterly
start 2021-01..2023-01 beats 5/5, with CAGR +28.3%..+39.5%, Sharpe
1.64..2.11 and maxDD −12.4%..−15.4% (full rows in the CSV above).

## Engine v4: sleeves and a wider future-column blocklist (T-292)

`sleeves` is **default off** (`None`, dropped from `spec_hash()`), so stored
specs keep their hashes. When set, each sleeve is
`{score, filters, vetoes, n_stocks, weight}` (optional `weighting`,
`rank_buffer`; a sleeve without `weighting` uses the top-level weighting;
a top-level `rank_buffer` is the per-sleeve default). Sleeve weights must
sum to 1, each sleeve `n_stocks` is 1..30, and top-level `score`/`n_stocks`
must be empty (`()` / `None`) — set them per sleeve. At each monthly
rebalance every sleeve selects its own top-`n_stocks` names with its own
filters/vetoes (the usual ADV ≥ Rs 50 lakh / 15 sessions and price ≥ Rs 10
tests apply inside each sleeve). A name picked by two sleeves gets the sum
of its sleeve contributions `sleeve_weight × within_weight` (equal:
`1/n_stocks` per name; inv-vol: the capped helper at the sleeve's
`n_stocks`, so rejected slots stay in cash exactly as in a plain book).
The merged unique count is kept within 15–30: below 15, fill in ranked
order from the largest-weight sleeve's remaining eligible candidates
until 15 (that sleeve's within-weights rescale over its enlarged
membership, so its capital share is unchanged); above 30, keep the 30
largest combined raw weights (tie-break entity asc), drop the rest from
every membership and rescale the kept raw weights proportionally to the
pre-trim total. The combined target is then ADV-capped once per name
(10% of ADV20) and passes through the index gate, daily brake, stops,
staged execution and every other v2/v3 rule exactly as a single-score
book; a top-level `sector_cap` caps each sleeve and the merged book
(largest sleeve first, excess memberships removed). A one-sleeve spec
(weight 1.0) reproduces the equivalent plain spec's NAV, costs, tax and
trade count exactly (its placebo seed differs, because the spec hash
differs). The fast placebo shuffles each sleeve's scores independently.

Attribution (`result["v4"]` and the post-mortem `## Engine v4 sleeves`
section; no new ledger columns): per sleeve, realised P&L, names ever held
and average membership size; average overlap between sleeves (mean over
rebalances of names in ≥2 sleeves / unique names, plus the mean count);
and drawdown contribution. Method, stated plainly: sleeve P&L splits the
engine's realised entity P&L (sale proceeds net of sell cost and tax,
minus buy principal — the same convention as the sector/size tables;
buy-side cost stays in cash unallocated) pro-rata to each sleeve's raw
target-weight contribution for the name at its most recent selection.
Daily sleeve mark-to-market splits each holding's close value by the
current selection's contributions (overlap split pro-rata). A sleeve's
drawdown contribution is its attributed holdings value lost between the
peak day of the book's worst drawdown episode and that episode's trough
day, as a share of the book NAV on that peak day (the sleeve values sum to
the book's worst drawdown, less the unattributed residual of cash, costs,
tax and unattributed holdings). A first version divided by the all-time
peak NAV and understated the contributions about threefold; the second
check found it (T-292).

Independent check of sleeve books (`strategy_check`, 10 Dec 2026):
the independent checker now recomputes score-sleeve specs with its own
code (no engine imports). Supported subset: equal weighting only
(top-level and per sleeve; a sleeve weighting of `inv_vol` or any
non-zero `rank_buffer`, top-level or per sleeve, and any `corr_skip`
are refused, as are `sector_cap`/breadth/dd/vol/tax-aware rules as
before). Each sleeve ranks with its own score (several
`(column, sign, weight)` entries percentile-composited exactly like the
one-score path), filters and vetoes; its eligible stream applies the
usual ADV/price tests and takes the first `n_stocks` (1..30) names at
within weight `1/n_stocks`. Contributions `sleeve_weight x within`
sum per name; below 15 unique names the book fills from the
largest-weight sleeve's remaining eligible candidates (its within
weights rescale over the enlarged membership); above 30 it keeps the
30 largest combined raw weights (tie entity asc), drops the rest from
every membership and rescales to the pre-trim total; the combined
target is ADV-capped once per name, then runs through the checker's
own daily index gate, staged 2% execution, costs and tax exactly as a
single-score book. Top-level `score`/`n_stocks`/`filters`/`vetoes`
must be empty when sleeves are set, sleeve weights must sum to 1
(within 1e-6), and future-outcome columns are refused in sleeve scores,
filters and vetoes too. Sleeves serialise in the checker record
exactly as `TrialSpec.to_dict()` serialises them, and the checker's
`spec_hash`/`locked_signature` mirror functions reproduce the engine's
`TrialSpec.spec_hash()`/`locked_signature()` byte-for-byte on the
supported subset (unit-tested for sleeve and plain specs and for all six gate indices; the checker's upper-case BSE gate names are mapped back to the engine's spelling in the hash payload, `strategy_check._engine_gate`), so
`factor_loop lock` (checker lock plus the engine signature) and
checker `verify`/`verify --recompute` work unchanged for sleeve specs.
Agreement on real inputs (checker vs engine, after cost and tax):

P10b / W3-0230 (`D:/RealityEngine/w3/specs/v2_p10b_single.json`:
insider20 50% + insider10 25% + R3 10 25%, NIFTY 500/200 gate, staged;
snapshot `truth_2026-12-11`, panel_2026-12-11, insider features
2026-12-11 + growth_vs_price features; checker spec_hash
`eec778b5b954`, locked signature `3df9cf35535d4e05`):

| Window | Engine CAGR / Sharpe / MaxDD (beaten) | Checker CAGR / Sharpe / MaxDD (beaten) |
|---|---|---|
| Learn 2021-2023 | +35.0% / 1.93 / −13.8% (5/5) | +34.989% / 1.925 / −13.85% (5/5) |
| Check 2024-2025 | +20.6% / 1.20 / −11.6% (5/5) | +20.580% / 1.197 / −11.62% (5/5) |
| Prove 2021-2025 | +29.0% / 1.63 / −13.8% (5/5) | +28.956% / 1.627 / −13.85% (5/5) |

Checker prove costs Rs 18,46,498, tax Rs 53,63,279, 4,962 trades
(2,424 staged orders, 380 dropped buys); every cell matches the
engine at its displayed rounding (learn Sharpe 1.9250 sits on the
1.93 rounding boundary).

W3-0191 (first spec of `D:/RealityEngine/w3/specs/v2_rebuilt_20261210.json`:
insider10 60% + 13-source forecaster10 40%, same gate/staged; snapshot
`truth_2026-12-10`, panel_2026-12-10, insider features 2026-12-10 +
`forecaster_scores_13src_rebuilt_20261210`; checker spec_hash
`b370b813cd59`, locked signature `d3757013a175e0d6`): prove engine
+34.6% / 1.79 / −19.6% vs checker +34.580% / 1.790 / −19.63% — exact
at display rounding (checker learn +43.239% / 2.156 / −19.63%, 4/5;
check +22.965% / 1.263 / −13.05%, 5/5). Locked v1 is byte-identical:
`strategy_check verify D:/RealityEngine/w3/locks/v1.json --recompute`
PASS with `numbers_sha256`
`a9502e95f07c8fde83bef77e62530cefb57800eac368f27d666f1b9c73ec7dd8`
before and after this change.

Demo evidence (9 Dec 2026, **temp ledger only** — real
`D:/RealityEngine/backtest_ledger/` untouched; `placebo_draws=0`;
snapshot truth_2026-12-08, panel t260_v5 plus insider, forecaster-score
and announcement extras). Every demo row's non-default parameters versus
`TrialSpec` defaults are listed; all other fields are defaults
(`weighting="equal"`, `cash_rule="none"`, `phase="prove"`, no stop,
`rank_buffer=0`, `regime_bear_scale=0.50`, `regime_sma_window=200`):

Reproduction checks first (no ledger write; hypothesis text reconstructed
for this check, so hashes differ from stored rows, but prove numbers and
Rs costs/tax reproduce to the displayed rounding / rupee):

| Check | Non-default parameters | Prove CAGR | Sharpe | MaxDD | Costs (Rs) | Tax (Rs) |
|---|---|---|---|---|---|---|
| W3-0013 | `score=ttm_pat_yoy`, `n_stocks=20` | +33.0% | 1.40 | −28.4% | 15,47,191 | 63,55,783 |
| W3-0077 | `score=buy_to_prior_holding_3m`, `n_stocks=20`, `index_gate` NIFTY 500/200 `all_cash` confirm 1 | +30.3% | 1.70 | −14.4% | 20,11,042 | 57,87,181 |
| W3-0101 | `score=score_rev_4q`, `n_stocks=20`, same `index_gate` | +39.9% | 1.84 | −18.1% | 26,71,970 | 95,06,559 |

| Demo (temp trial) | Non-default parameters | Learn CAGR / Sharpe / MaxDD (beaten) | Check CAGR / Sharpe / MaxDD (beaten) | Prove CAGR / Sharpe / MaxDD (beaten) |
|---|---|---|---|---|
| D1 `W3-0001` | `sleeves`: insider `buy_to_prior_holding_3m` 10 names weight 0.5 + `score_rev_4q` 10 names weight 0.5; `index_gate` NIFTY 500/200 `all_cash` confirm 1 | +44.6% / 2.12 / −16.5% (4/5) | +21.8% / 1.21 / −12.6% (5/5) | +34.8% / 1.75 / −16.5% (4/5) |
| D2 `W3-0002` | `sleeves`: insider 20 names weight 0.5 + `score_rev_4q` 20 names weight 0.5; same `index_gate` | +46.5% / 2.30 / −15.6% (5/5) | +22.6% / 1.23 / −16.2% (4/5) | +36.5% / 1.86 / −16.2% (5/5) |
| D3 `W3-0003` | `sleeves`: insider 10 names weight 0.6 + `score_rev_4q` 10 names weight 0.4; same `index_gate` | +44.9% / 2.16 / −16.0% (5/5) | +21.9% / 1.24 / −11.5% (5/5) | +35.0% / 1.79 / −16.0% (5/5) |
| D4 `W3-0004` (**provisional** — announcement classifier not certified) | `sleeves`: insider 10 names weight 1/3 + `score_rev_4q` 10 names weight 1/3 + `order_win_n_6m` 10 names weight 1/3; same `index_gate` | +45.4% / 2.21 / −17.8% (4/5) | +20.9% / 1.13 / −13.6% (5/5) | +35.0% / 1.77 / −17.8% (4/5) |

Beaten counts apply the verdict criterion (CAGR and Sharpe higher,
drawdown no deeper) against all five indices in that window; the
strongest prove index in every row is NIFTY MIDCAP 150. Sleeve detail:
D1/D3 held 15–20 unique names (1 of 60 rebalances needed the under-15
fill), average overlap share 0.004; D2 merged counts hit the 30 cap in 59
of 60 rebalances (trim path exercised), overlap share 0.020; D4 held
20–30 unique names, overlap share 0.010. Sleeve realised P&L splits
(D1: insider Rs 1,64,25,604, forecaster Rs 1,91,99,725; D4 adds order
wins Rs 1,15,51,598 provisional) are in the temp post-mortems. Against
the blended-score book W3-0104 (+31.8% CAGR, −21.4% DD prove), D1–D4 all
improve both CAGR and drawdown; against the single sleeves, prove CAGR
sits between insider-only (+30.3%) and forecaster-only (+39.9%) and
drawdown between theirs (−14.4% / −18.1%) — diversification is partial,
not a free lunch.

## Engine v4 event-triggered sleeves (P9c option)

Optional and **default off**: a sleeve dict with `"event"` instead of
`"score"` selects nothing at month-end; instead it enters and exits
positions on daily event triggers. An absent/`None` event sleeve (plain
and score-sleeve specs) is unchanged: locked v1 keeps `spec_hash`
`a4f7ee96ceb7`, `engine_signature` `e451befc97e3ff85`, checker
`spec_sha256` `bf2d6a91c77da1d0800904316124497bed6ea5cfe6cb7b5e2ff82280ccd91759`
and byte-identical NAVs (`strategy_check verify D:/RealityEngine/w3/locks/v1.json`
PASS). `strategy_check` does **not** support event sleeves: `parse_spec`
refuses any spec whose sleeves carry `event` with a clear
"checker refuses event sleeves" error (score sleeves are supported
there; see "Independent check of sleeve books" above).

Spec shape (pre-registered in Plan 9, `docs/research/TRIAL_SYNTHESIS.md`):

```json
{"event": {"file": "D:/RealityEngine/w3/features/r3_surprise_events_20261210.parquet",
           "value_col": "surprise", "top_pct": 0.2, "lookback_days": 92,
           "hold_sessions": 63, "max_positions": 10},
 "weight": 0.5}
```

`_norm_event_cfg` canonicalises it: `file` (required, non-empty events
parquet path) and `value_col` (default `"surprise"`) are strings;
`top_pct` (default 0.2) must satisfy `0 < top_pct <= 1`; `lookback_days`
(default 92), `hold_sessions` (default 63) are ints `>= 1`;
`max_positions` (default 10) is an int in 1..30; bools, fractional ints
and unknown keys are refused. An event sleeve must set exactly one of
`score`/`event` (both, or a score sleeve without `score`, is refused),
must not set `n_stocks`/`filters`/`vetoes`/`weighting`/`rank_buffer`
(their empty defaults are accepted, for round-tripping), and needs
`weight`; sleeve weights still sum to 1. The normalised sleeve stores
`score=()`, `filters=()`, `vetoes=()`, `n_stocks=None`,
`weighting=None`, `rank_buffer=0` plus the `event` dict, so
`to_dict`/`from_dict`, `spec_hash()` and `locked_signature()` round-trip
(JSON) and the event config is part of both hashes. The events parquet
needs columns `entity_id`, `known_at`, `value_col`; rows with a missing
date/value/entity are dropped. The engine does not PIT-join the events
file into the panel: it is read by the trigger rules below only, and
`value_col` is not passed through the future-outcome score blocklist
(the value is the realised surprise known at `known_at`, which is the
point-in-time trigger itself).

Exact trigger rules (fixed for P9c; no other reading):

1. **Entry session.** `known_at` is taken at DATE precision (its
   calendar-date part; stored midnights). An event fires on the first
   trading session **strictly after** its `known_at` date — the session
   after the results date. An event with no later trading session never
   fires.
2. **Threshold (point in time).** The event qualifies iff its value is
   `>=` the `(1 - top_pct)` quantile — the 80th percentile for
   `top_pct=0.2`, numpy linear-interpolation percentile — of **all**
   event values in the file whose `known_at` date falls in the trailing
   `lookback_days` calendar days up to and including its own date, i.e.
   the inclusive window `[known_at - (lookback_days - 1), known_at]`
   (92 calendar dates for the default). Only events known by then enter
   the pool; later events never move an earlier threshold
   (`_qualify_event_records`, monotone two-pointer over date groups).
3. **Hold and exit.** Entry is at the entry session's open through the
   normal staged execution (rule 5). The position is held for
   `hold_sessions` trading sessions counting the entry session as the
   first, then exits at the open of the session after the last held
   session (`entry_index + hold_sessions`). No re-entry for the same
   event. A later event for the same company can re-trigger after the
   exit; while still held it is skipped as already-held and the hold is
   **not** extended. On a session with both an exit and entries, exits
   are processed first (the freed slot can be reused that same open).
   Entries on one session are processed value-descending, then
   entity ascending, then `known_at` ascending (the order in which
   `max_positions` slots are consumed).
4. **Sizing and rebalancing.** The sleeve's capital (`weight × NAV`) is
   split equally among its open positions, at most `max_positions` at
   once; a qualifying event when `max_positions` positions are open is
   skipped and counted; unused sleeve capital stays in cash. Equal
   weight is recomputed **only on sessions where the event position set
   changes** (an entry or an exit at that open, after that session's
   exits and entries are processed): every open position's stored weight
   becomes `sleeve_weight / n_open`, capped at `0.10 × entry-ADV / NAV`
   at that open. Between those sessions the stored weights persist;
   trades on other days (monthly rebalances, daily gate trades) apply
   the stored weights to that morning's NAV, they do not re-equalise.
   A qualifying event when `max_positions` are open is skipped and
   counted (rule 7). A trailing stop, when configured, overrides the
   event hold for the whole merged holding (existing stop path).
5. **Eligibility, costs, tax, staged execution, gate.** Eligibility is
   the monthly-selection test taken at the panel row of the latest
   month-end (latest panel date) strictly before the entry session (the
   entry trades at the open, so a month-end that is itself the entry
   session is not yet closed; changed from "on or before" at merge, 10 Dec
   2026, after the independent check found 7 of 3,532 entries flip
   eligibility on same-day close data): the
   company must have a panel row at that date, ADV20 there (≥ 15 valid
   sessions) at least Rs 50 lakh, and raw price there at least Rs 10
   (`_event_eligibility`); that ADV is also the position's 10% ADV cap.
   Cost (0.15% a side), FIFO/FY tax and, when `execution` is set, staged
   2% execution are the normal paths (`_trade_to` with
   `origin="event"` on event-only days; the hold clock runs from the
   entry session whether or not staged fills have completed). The daily
   rules scale the sleeve like the rest of the book: the gate scale for
   an entry session is the combined daily scale set at the previous
   close (the `pending_scale` traded at that open — `index_gate` alone
   in P9c, plus any breadth/brake/vol scales when those are also set;
   1.0 when no daily rule is on), folded with the monthly cash-rule
   scale on a monthly day for the TARGETS. Targets are `weight × NAV ×
   scale`. The skip test uses the daily combined scale only (not the
   monthly cash-rule scale): an event firing while that daily scale is
   exactly 0 is skipped and counted (gate);
   an open position scaled to 0 by the gate is sold to cash like the
   core but stays conceptually open until its exit session, so it is
   re-bought if the gate scale recovers inside the hold.
6. **Month-end sleeves and overlap.** Score sleeves are unchanged and
   select at month-end as before; when any event sleeve is present the
   merged 15-name floor (`_select_sleeves` under-15 fill) is suspended
   for the score sleeves, so a P9c 10-name monthly sleeve stays 10 names
   (the >30 merged trim still applies to the score sleeves). A name held
   by both a score sleeve and an event sleeve is held as **separate
   sub-positions summed into one holding**: the combined daily target is
   the sum of the sleeve targets, lots are merged (FIFO lots are not
   tagged by sleeve, so a sale consumes the oldest lots of the merged
   holding), and v4 attribution splits the holding pro-rata to the
   sleeve target contributions. `tax_aware_hold`, when set, can defer a
   sell on a monthly day exactly as for score sleeves (it never applies
   on event-only days, daily gate trades, or stops).
7. **Reporting.** Each run's result carries `result["event_sleeves"]`
   (list, empty when off) and `result["event_sleeve"]` (first entry or
   `None`); each entry has `index`/`sleeve_index`, `weight`, `config`
   (alias `event`), `events_seen`, `qualified`, `entered`,
   `skipped_max_positions`, `skipped_gate`, `skipped_ineligible`,
   `skipped_already_held` (also nested under `skipped` as
   `max_positions`/`gate`/`ineligible`/`already_held`),
   `average_holding_count` (aliases `average_holdings`, `avg_holdings`;
   mean over book days of conceptually open event positions),
   `rebalance_log` (`{date, open_positions, weights}` per
   position-change session) and `placebo`. `events_seen` counts events
   in the file whose entry session falls inside the book window;
   `qualified` is the subset passing rule 2. Skip precedence for a
   qualified event: already held → gate fully off → ineligible →
   max_positions. The v4 per-sleeve entry mirrors `event` config and
   `n_stocks=None`; the post-mortem `## Engine v4 sleeves` section gains
   one event line per event sleeve. No new ledger columns.
8. **Placebo.** The fast cost-only placebo path **holds the event sleeve
   as observed**: `_fast_placebo_nav` replays the observed rebalance
   weight snapshots (`rebalance_log`) unchanged in every draw — on the
   observed entry/exit sessions, at the observed gate/exec scales —
   while only the score sleeves' same-date scores are shuffled.
   `compute_placebos` records this as
   `event_sleeve_placebo=held_as_observed` (present only when an event
   sleeve is set). It is the same cost-only, pre-tax fast approximation
   as the rest of the placebo basis, not a re-simulation of event entry.
   Known limitation (independent check, 10 Dec 2026, accepted): event
   weights are added only on the snapshot days, so on intervening monthly
   rebalance days the null sells event names that the real book still
   holds; the placebo p-value of an event-sleeve book is therefore
   approximate and is reported, never used for a verdict. Fix if needed:
   carry the last event-weight snapshot forward onto every monthly day in
   `_fast_placebo_nav`.

### Engine v4 event-triggered sleeves, `season_batch` mode (P10a option)

Optional and **default off**: an event sleeve whose config sets
`"mode": "season_batch"` enters in ranked results-season batches instead
of first-come (Plan 10, `docs/research/TRIAL_SYNTHESIS.md`). Absent `mode`
is today's first-come mode above and is byte-identical: the normalised
config carries no `mode`/`season_days` keys, so `spec_hash()`,
`locked_signature()`, checker `spec_sha256` and NAVs are unchanged
(locked v1 keeps `a4f7ee96ceb7` / `e451befc97e3ff85`;
`strategy_check verify D:/RealityEngine/w3/locks/v1.json` PASS). As with
every event sleeve, `strategy_check` refuses the spec (its error names
event sleeves).

Spec shape (pre-registered in Plan 10):

```json
{"event": {"file": "D:/RealityEngine/w3/features/r3_surprise_events_20261210.parquet",
           "value_col": "surprise", "mode": "season_batch",
           "season_days": {"3": 60, "6": 45, "9": 45, "12": 45},
           "hold_sessions": 63, "max_positions": 10},
 "weight": 0.5}
```

`_norm_event_cfg` canonicalises it: `file`/`value_col`/`hold_sessions`/
`max_positions` are reused unchanged from the first-come mode.
`season_days` keys are quarter-end months (`3`, `6`, `9`, `12`; int,
whole-float or string keys accepted), values are ints `>= 1` of calendar
days after the quarter end; a missing month takes the default above
(`60` for March, `45` otherwise), a month given twice (e.g. `"3"` and
`3`) is refused, as are other months and values `< 1`. `season_batch`
must not set `top_pct` or `lookback_days` (there is no percentile
threshold in this mode), `season_days` without `mode="season_batch"` is
refused, and any other `mode` value is refused (absent is the only
first-come spelling). The normalised config is part of `spec_hash()` and
`locked_signature()` and round-trips through `to_dict`/`from_dict`.

Exact rules (fixed for P10a; no other reading):

1. **Seasons.** For each calendar quarter end Q (Mar 31, Jun 30, Sep 30,
   Dec 31) the season holds the events whose `known_at` DATE lies in
   `(Q, Q + season_days[month of Q]]` — strictly after Q, up to and
   including the close date. Events after a season's close and on/before
   the next Q belong to no season. A season whose batch entry session
   (rule 2) is not in the engine's trading days has no batch; a season
   with an entry session but no events still forms an (empty) batch.
2. **Batch entry and ranking.** The batch entry session is the first
   trading session strictly after the season close. There is one ranked
   name per company: a company's highest-value event in the season (its
   earliest `known_at` on a same-value tie). Names rank by value
   descending, ties by `entity_id` ascending. Every ranked name counts
   as qualified — there is no percentile threshold. Eligibility is
   today's test unchanged: a panel row at the latest panel date
   strictly before the entry session, ADV20 there (≥ 15 valid sessions)
   at least Rs 50 lakh, raw price there at least Rs 10
   (`_event_eligibility`). The walk takes eligible names in ranking
   order until `max_positions` are taken; for counting, eligibility is
   evaluated for every ranked name in the batch, so eligible names past
   the fill count as `skipped_max_positions` and ineligible names count
   wherever they rank.
3. **Exits.** On a batch entry session, hold-expiry exits due that
   session run first and count as expiry exits; then every still-open
   position of the previous batch is exited at that session's open and
   counts as a replacement exit; then the new batch is entered. On any
   other session a position exits after `hold_sessions` exactly as in
   the first-come mode (`entry_index + hold_sessions`, at that open).
   The final book liquidation is neither kind of exit and is not
   counted. Exits by expiry and by replacement are reported separately
   (rule 5).
4. **Sizing, gate, overlap.** Equal split of the sleeve's capital over
   its open positions, recomputed only on position-change sessions as
   today; same cost, FIFO/FY tax, staged 2% execution and month-end
   overlap (summed sub-positions, merged lots) — the existing
   event-sleeve machinery is reused throughout. If the gate's combined
   daily scale traded at the batch entry open is exactly 0, the whole
   batch is skipped and counted (`batches_skipped`, plus one
   `skipped_gate` per ranked name); the previous batch has still been
   exited (rule 3), so the sleeve stays empty until the next batch.
   Open positions scaled to 0 by the gate behave as today (sold to cash,
   conceptually open until their exit session).
5. **Reporting.** The sleeve's `result["event_sleeves"]` entry gains, in
   this mode only: `mode="season_batch"`, `seasons_seen` (batch entry
   sessions in the book window, empty seasons included),
   `batches_entered` (gate-on batch sessions processed, including one
   that enters no name), `batches_skipped` (alias
   `batches_skipped_gate`), `names_ranked_per_season_median` (alias
   `median_names_ranked_per_season`; numpy median of
   `ranked_per_season`, 0.0 when no season was processed),
   `ranked_per_season` (alias `ranked_counts`; ranked names per season
   in entry order), `ineligible_skips` (alias of
   `skipped_ineligible`), `exits_expiry` (alias `exits_by_expiry`),
   `exits_replacement` (alias `exits_by_replacement`), `exits`
   (`{expiry, replacement}`) and `season_log` (one `{entry_day,
   quarter_end, season_close, ranked, entered, ineligible,
   skipped_gate, gate_off, exits_expiry, exits_replacement}` per
   processed batch). `events_seen`/`qualified` count ranked names in
   processed batches (a gate-off batch counts in both, with its names
   also in `skipped_gate`), `entered` counts names entered across
   batches. The post-mortem gains one season-batch line per such
   sleeve. No new ledger columns.
6. **Placebo.** Same treatment as the first-come sleeve, held as
   observed: the fast cost-only placebo replays the observed
   `rebalance_log` weight snapshots (batch entry, replacement/expiry
   exits and gate-off empty batches included) unchanged in every draw,
   and `compute_placebos` records `event_sleeve_placebo=held_as_observed`.
   The known limitation in rule 8 above applies unchanged.

Dry count (10 Dec 2026, no trial run; `_season_batch_plan` over
`r3_surprise_events_20261210.parquet` with the trading days of
`px_truth_2026-12-11.parquet`): 20 seasons have a batch entry in
2021-2025 — median 805.5 raw events and 804.0 ranked names per season
(the Dec 2020 season is empty: the file's first `known_at` is
2021-02-15, after its 2021-02-14 close). Entry dates: 2021-02-15,
2021-05-31, 2021-08-16, 2021-11-15, 2022-02-15, 2022-05-31, 2022-08-16,
2022-11-15, 2023-02-15, 2023-05-31, 2023-08-16, 2023-11-15, 2024-02-15,
2024-05-31, 2024-08-16, 2024-11-18, 2025-02-17, 2025-06-02, 2025-08-18,
2025-11-17. Counting instead the 20 seasons whose quarter ends fall in
2021-2025 (last entry 2026-02-16, outside a prove book), the medians are
873.5 raw events and 871.5 ranked names.

## corr_skip: correlation-aware selection (W3/W5 v2 engine option)

`corr_skip` is **default off** (`None`): unset, it is dropped from
`spec_hash()` and `locked_signature()`, builds no returns matrix and
changes no selection, NAV, ledger row or locked signature — the locked
v1 spec keeps `spec_hash` `a4f7ee96ceb7`, `engine_signature`
`e451befc97e3ff85` and checker `spec_sha256`
`bf2d6a91c77da1d0800904316124497bed6ea5cfe6cb7b5e2ff82280ccd91759`
(`strategy_check verify D:/RealityEngine/w3/locks/v1.json` PASS). When
set it must be a dict; missing keys take the defaults
`{"lookback": 60, "max_mean_corr": 0.5, "min_obs": 40}`. Validation:
`lookback` an int ≥ 20 (a whole-number float such as `60.0` is stored as
an int), `0 < max_mean_corr < 1`, `min_obs` an int with
`10 ≤ min_obs ≤ lookback`; unknown keys, bools and non-dict values are
refused.

Exact rule (applied at every monthly selection, inside `_select`, so
the fast cost-only placebo path sees it exactly as it sees
`sector_cap`):

1. Walk the ranked eligible stream in order (with `rank_buffer`, the
   retained-then-fresh stream `_select` already uses), after the usual
   veto / ADV ≥ Rs 50 lakh (15 sessions) / price ≥ Rs 10 tests.
2. For a candidate, compute the **mean** of the pairwise Pearson
   correlations of daily close-to-close returns (`ctx.close_mat`,
   total-return close) over the last `lookback` return observations up
   to and including the signal date, against each name **already
   selected in this same selection**. The first name is never skipped.
3. If that mean **exceeds** `max_mean_corr`, the candidate is skipped
   and its slot backfills from the next ranked name.
4. A pair with fewer than `min_obs` overlapping valid returns (both
   names finite on the same sessions), or with zero variance on the
   overlap, is left out of the mean; a candidate with no valid pair is
   not skipped.
5. Strictly causal: only closes on or before the signal date are read.

Ordering and sleeves:

- With `sector_cap`: the sector cap is checked **first**, correlation
  second. In a plain (non-sleeve) book, and in the under-15 fill, a name
  skipped by either rule backfills and consumes neither a book slot nor
  a sector slot (sector counts count selected names only). In sleeves
  (engine v4) the per-sleeve eligible stream (`_sleeve_eligible_stream`)
  applies the sector cap BEFORE the correlation walk, so a corr-skipped
  name does use up that sleeve's sector quota, and same-sector names
  beyond the quota never enter the sleeve's list; the merged-book sector
  cap still counts selected names only.
- With sleeves (engine v4): the rule applies **within each sleeve's
  own selection only** — while building a sleeve's membership, a
  candidate is compared with names already chosen in that sleeve,
  never with other sleeves' names, so a name skipped in one sleeve may
  still be chosen by another. The per-sleeve sector cap in the
  eligible stream is checked first, then correlation; the merged-book
  sector cap still applies afterwards, and the under-15 fill checks
  correlation against the filler sleeve's current membership (sector
  cap first there too).

Reporting: the selection diagnostics carry `corr_skipped` and
`corr_skipped_names`; the trial result aggregates them as
`result["counts"]["corr_skipped"]` and
`result["corr_skip"] = {enabled, config, skipped, skipped_names}` for
the whole run. No new ledger column is written.

Performance: daily returns are precomputed from `ctx.close_mat` **once**
per `EngineData` (lazily, on the first corr-enabled selection, then
cached and reused by every rebalance and placebo draw; default-off
specs build nothing). Measured on this machine (synthetic):
`_close_returns` on a 2000 × 1250 close matrix took 107 ms (median of
3); one candidate-vs-14-selected mean-correlation call took 195 µs
(lookback 20, median of 200); a 20-name synthetic trial took 151 ms
with `corr_skip` vs 156 ms without (`placebo_draws=0`, median of 3 —
no measurable overhead at that size), and 279 ms with the default 20
placebo draws. On a 60-rebalance 2021-2025 run the added cost is the
one-off matrix build plus one pairwise computation per candidate that
passes the ADV/price/sector tests before the book fills (15 chosen
plus any skips per month), so it is expected to add well under a
second to the ~5 s run unless the threshold skips very large numbers
of candidates.

## Holdout 2016-2020 (T-304)

The locked v1 candidate (conviction insider buying
`buy_to_prior_holding_3m`, top 20 equal weight, daily NIFTY 500 / 200-day
gate to cash, staged fills at 2% of the previous session's traded value,
at most 10 sessions — the stored W3-0115 staged spec) was chosen on
2021-2025. This section tests the same economic book on 2016-07..2020-12,
a window it was not selected on. These runs are descriptive evidence, not
new selection; they ran into a **temp ledger only** (real
`D:/RealityEngine/backtest_ledger/` untouched; the orchestrator writes
the real rows later), `placebo_draws=0`.

### Minimal panel and insider features on the extended grid

`reality_engine/research/minimal_panel.py` builds a month-end panel for
2015-12-31..2020-12-31 from `px_daily` alone (snapshot
`truth_2026-12-08`, read-only): the last trading session of each month,
one row per entity with a valid close that day, columns exactly
`entity_id` (ISIN prefix, as in the main panel), `isin`, `date`, `close`,
`adv_20d` (mean `value_inr` of the last 20 valid sessions to that date —
the engine's own causal ADV rule). 175,997 rows, 61 month-ends, 4,649
entities (2016: 33,893 rows; 2017: 35,148; 2018: 35,138; 2019: 34,239;
2020: 34,654; Dec 2015: 2,925). No market cap: `px_daily` has no shares
outstanding, and the conviction feature does not need it —
`buy_to_prior_holding_3m` is a sum of `qty / before_shares` over market
buys in `insider_features.build_monthly_features`, proven by unit test
(`test_conviction_feature_needs_no_mcap`); the `*_to_mcap` ratio features
are NaN on this grid (share known 0.0 every year, below).

Insider features were built on this grid with the existing
`insider_features` rules (known_at cutoff 15:30 IST, dedupe preferring a
published row over a BSE shard row, ISIN resolution via symbol windows),
twice: **with** all sources (368,013 deduped events in the snapshot;
`nse_insider` known_at from 2015-11-19, `bse_insider` shards
2017-02..2022-06, the XBRL source only from 2026) and **without**
BSE-shard-only rows (48,419 deduped `bse_insider` rows dropped; a
published duplicate always won in dedupe, so these are rows whose only
source is a BSE shard).

| Year | Events (with BSE) | Companies | Share of month-end rows with event in 6m | Share with `buy_to_prior_holding_3m > 0` | Same share without BSE-only rows |
|---|---|---|---|---|---|
| 2016 | 39,769 | 759 | 18.1% | 4.7% | 4.7% (no BSE rows yet) |
| 2017 | 62,135 | 1,434 | 30.7% | 8.8% | 5.0% |
| 2018 | 64,309 | 1,388 | 34.5% | 11.7% | 7.4% |
| 2019 | 43,007 | 1,320 | 33.6% | 11.3% | 7.8% |
| 2020 | 35,125 | 1,257 | 30.0% | 11.4% | 8.0% |

Events are by `known_at` year (deduped); shares are over panel rows.
Without BSE-only rows the event counts are 39,769 / 52,706 / 54,675 /
35,127 / 27,762 and companies 759 / 892 / 923 / 937 / 896. The earliest
month-end where `buy_to_prior_holding_3m` is meaningful is **2016-03-31**
(the 3-month window reaches back to before the first known event,
2015-11-19, at Dec 2015 (2.8% positive) and Jan-Feb 2016; holdout signals
start 2016-07-29 in any case). BSE-only rows change the feature on 9,240
panel rows and replace on average about 11 of the top-20 conviction
names each month from 2017 (mean top-20 overlap 9.3 of 20 over the 54
holdout signal dates) — the with/without-BSE pair below is therefore a
real sensitivity, not a footnote.

Files (written once): panel
`D:/RealityEngine/w3/features/minimal_panel_2015_2020.parquet`, features
`insider_features_holdout_2015_2020.parquet` and
`..._no_bse.parquet` (coverage JSON beside them), random scores
`random_scores_holdout_2015_2020.parquet` (column `rand_seed20261209`,
`default_rng(20261209)` over the panel sorted by date/entity).

### Engine changes (`phase="holdout"`)

`WINDOWS["holdout"] = ("2016-07-29", "2020-12-31")`; signals trade from
the next session exactly as in prove/stress. Holdout specs imply extended
warm-up and, when the runner builds data itself, market/index starts of
2014-01-01 (`HOLDOUT_MARKET_START`/`HOLDOUT_INDEX_START` — one new cache
`px_truth_2026-12-08_2014-01-01.parquet` in `D:/RealityEngine/w3/cache/`),
so the Sensex 200-day mean and ADV20 are full by 2016-07-29. The verdict
uses the same beaten logic restricted to the two indices that exist for
the whole window, `BSE SENSEX` and `BSE IPO` (`n_indices=2`;
`passes_all_five` keeps its literal meaning, so a holdout book can at
most beat 2 and never passes all five). `BSE 250 SMALLCAP` (from
2017-12-01) is reported under `info_indices` over 2017-12-01..2020-12-31
and never counted. Identity: the stored specs reconstruct to their exact
stored hashes (W3-0013 `e4e7ec0bd718`, W3-0077 `edbcaa2c1ad6`, W3-0115
`3f109b818db6` — post-mortem texts) and, re-run on legacy data into the
temp ledger, reproduce the stored prove rows to the rupee (W3-0013:
+33.0% / 1.40 / −28.4%, costs Rs 15,47,191, tax Rs 63,55,783, final NAV
Rs 4,20,07,442; W3-0077: +30.3% / 1.70 / −14.4%, Rs 20,11,042 / Rs
57,87,181, Rs 3,78,88,455; staged W3-0115-style: +30.2% / 1.70 / −14.2%,
Rs 18,82,124 / Rs 57,59,908, Rs 3,76,98,275).

### Results (after cost and tax; temp ledger trials W3-0006..W3-0014)

All rows: every `TrialSpec` field at its default unless listed —
`weighting="equal"`, `cash_rule="none"`, `rank_buffer=0`, no stop, no
filters/vetoes, `regime_bear_scale=0.50`, `regime_sma_window=200`,
`extended_warmup=False` (holdout implies extended warm-up by phase).

| Run | Non-default parameters | Window CAGR | Sharpe | MaxDD | Beaten | Costs (Rs) | Tax (Rs) | Final NAV (Rs) |
|---|---|---|---|---|---|---|---|---|
| H1 v1, Sensex gate, staged, **with BSE** | `score=buy_to_prior_holding_3m`, `index_gate` BSE Sensex/200 `all_cash` confirm 1, `execution={0.02, 10}`, `phase="holdout"` | −3.4% | −0.12 | −60.6% | 0/2 | 9,91,076 | 9,78,234 | 85,93,507 |
| H2 v1, Sensex gate, staged, **no BSE-only rows** | as H1, features without `bse_insider` shard-only rows | +8.6% | 0.58 | −52.2% | 0/2 | 11,89,538 | 20,34,706 | 1,44,51,083 |
| H3 random, Sensex gate, staged | `score=rand_seed20261209` (seed 20261209 on the extended grid), gate/execution as H1, `phase="holdout"` | −11.1% | −0.59 | −59.0% | 0/2 | 13,24,997 | 5,29,520 | 58,88,573 |
| H4 liquid (`adv_20d`), Sensex gate, staged | `score=adv_20d`, gate/execution as H1, `phase="holdout"` | −3.9% | −0.17 | −47.4% | 0/2 | 8,37,564 | 3,58,796 | 83,27,591 |
| H5 v1, **no gate**, staged | `score=buy_to_prior_holding_3m`, `index_gate=None`, `execution={0.02, 10}`, `phase="holdout"` | +3.8% | 0.29 | −68.4% | 0/2 | 7,53,484 | 13,31,567 | 1,18,37,361 |
| PB v1, Sensex gate, staged, prove (comparison) | as H1 but `phase="prove"`, main panel + existing insider features, legacy warm-up | +32.0% | 1.74 | −15.8% | 4/5 | 20,19,637 | 62,87,094 | 4,02,79,203 |

Holdout indices over 2016-07-29..2020-12-31: BSE Sensex +13.9% CAGR,
Sharpe 0.81, maxDD −38.0%; BSE IPO +21.0%, 1.03, −45.0%; BSE 250 SmallCap
(info, from 2017-12-01) −1.9%, 0.02, −59.2%. **No holdout variant beats
either assessed index.** Calendar years (strategy after tax vs Sensex /
IPO, total return; 2016 is 2016-07-29..year-end on Rs 1 crore capital base, +0.8% from first-session NAV):

| Year | H1 with BSE | H2 no BSE | BSE Sensex | BSE IPO | BSE 250 SmallCap |
|---|---|---|---|---|---|
| 2016 (from 29 Jul) | +1.0% | +1.0% | −4.6% | −3.2% | n/a |
| 2017 | +48.4% | +64.1% | +29.2% | +45.1% | n/a |
| 2018 | −36.5% | −28.6% | +6.9% | −9.6% | −23.9% |
| 2019 | −26.2% | −20.3% | +15.5% | +42.7% | −8.7% |
| 2020 | +22.2% | +53.3% | +16.8% | +28.0% | +27.8% |

March 2020 crash (2020-02-26 close to 2020-03-31): H1 −4.7% (worst
in-window drawdown −5.1%), H2 −6.5%, against Sensex −26.1%, BSE IPO
−40.9%, BSE 250 SmallCap −36.2% — the Sensex gate did its crash job; the
books then lagged the rebound and lost heavily in 2018-2019 while the
gate was mostly on (H1: 15 days with no holdings; H2: 127). Staged
execution dropped 217 (H1) / 128 (H2) buy orders at `max_sessions=10`
(cash drag Rs 34,14,069 / Rs 53,58,397 at drop prices).

Caveats, plainly:

- **Survivorship.** Checked: `px_daily` keeps names after they stop —
  1,251 of 7,044 entities end before 2024, and 528 entities present in
  the 2015-12-31..2020-12-31 panel window have their last `px_daily` row before 2021-01-01; in the
  minimal panel 1,403 entities have their last month-end before
  2020-12-31 (459 before 2019-01-01). The panel is point-in-time listed
  (a name appears only at month-ends where it has a close), so delisted
  names are in the 2016-2020 signals while listed. Residual risk: a name
  suspended for months has no close and drops out silently, and fills on
  names that vanish mid-hold rely on the engine's stale-close handling —
  same conventions as prove, not new ones.
- **BSE shard timing.** BSE rows carry no published time; their
  `known_at` is the shard month-end 23:59 IST, which is **not** a
  guaranteed upper bound on true publication (a row can become known to
  the feature before it was actually published). H1 includes that risk;
  H2 removes every BSE-shard-only row and is the timing-clean variant —
  and it does materially better (+8.6% vs −3.4%). The difference is
  therefore partly a data-timing artefact, not only signal strength.
  Either way both lose to both indices over the window.
- **Sensex gate, not NIFTY 500.** NIFTY 500 TRI starts 2019-01-01, so
  the holdout gate is BSE Sensex 200-day (the PB row above is the same
  Sensex gate on prove: +32.0%, 4/5 — it fails only the Sensex drawdown
  leg in check, −15.8% vs −14.6%). Gate-index and warm-up (extended for
  holdout, legacy for PB) both differ from the stored v1 row; they are
  stated per row above.
- Insider coverage in 2016 is thin (759 companies ever in the year,
  4.7% of month-end rows with a positive conviction feature), and the
  2016 signal months are the first with a full trailing window. The
  2018-2019 losses occur with full coverage, so thin 2016 coverage does
  not explain the holdout result.

Reading: on pre-2021 data the v1 book does not replicate — it beats
neither Sensex nor BSE IPO in either BSE variant, and the random and
liquid baselines under the same gate are worse, so the gate alone does
not explain the prove-window result either. This is descriptive
evidence against the signal generalising unchanged to 2016-2020; it is
not a new selection (nothing here was tuned on the holdout).

## Verification

`python -m pytest -q reality_engine/tests/test_factor_loop.py
reality_engine/tests/test_strategy_runner.py
reality_engine/tests/test_forward_backtest.py
reality_engine/tests/test_minimal_panel.py` (89 tests, empty
`REALITY_DATA_ROOT`): brief index numbers reproduce on `index_tri`;
holdout (T-304) window dates, Sensex/IPO-only verdict with BSE 250
information-only, 2014 warm-up starts and loud refusal on legacy-built
data; minimal-panel hand case (month-end grid, hand-computed ADV20,
NSE-duplicate preference, listed-at-date membership), point-in-time
(future rows change no earlier month-end) and the no-mcap conviction
hand case;
engine v3 hand checks — a Rs 5 lakh order at Rs 1 lakh/session fills in
exactly 5 sessions with hand-computed NAV/cost/tax, unfilled buys drop
at `max_sessions` (Rs 45 lakh cash drag on the synthetic), sells
force-sell at the cap, a gate decision mid-build cancels the unfilled
remainder and sells the built part, staged stops work, stress window
dates and legacy-truncation reproduction on early-built data, rolling
window validation (2026-touching windows refused) and grid expansion;
v3 default-off identity (hash and NAV unchanged);
a synthetic 20-stock panel with one doubling winner reproduces the
hand-computed NAV, cost and tax to the rupee; FY tax netting, the
2024-07-23 rate-change hand checks (ST and LT, cess row ignored) and
cross-bucket set-off check by hand; every future-outcome column is
refused as score/filter/veto and in extra-feature joins while every
legitimate estimate column is accepted; engine v4 hand checks — a
two-sleeve overlap case and an under-15 fill case with hand-computed
target weights, a one-sleeve spec equal to the plain spec numerically,
hand-computed sleeve P&L attribution on the synthetic winner, and the
`target_rev_*`/`target_pat_*` blocklist against the real
`predictions.parquet` column list (`score_*`/`pred_*`/`naive_*` allowed);
independent-checker sleeve hand checks — summed sleeve contributions
with the under-15 fill on a 16-name synthetic (hand NAV, costs, tax and
trade count), event/inv_vol/rank_buffer/corr_skip/future-column sleeve
refusals, checker `spec_hash`/`locked_signature` equality with the
engine for sleeve and plain specs, a sleeve lock + `verify
--recompute` round-trip on tiny inputs, and the P10b/W3-0191 real-data
recomputations above;
`corr_skip` hand checks — an identical-returns candidate (correlation
exactly 1) is skipped and the next ranked name backfills (exact held
names, direct `_select` and full run), closes after the signal date
change no selection, a pair under `min_obs` overlaps is left out of
the mean (taken at `min_obs` 15, skipped at 10 on the same 12-overlap
data), absent/`None` keeps the v1 hashes
(`a4f7ee96ceb7` / `e451befc97e3ff85`) and a byte-identical NAV,
sector-cap-before-correlation slot accounting, per-sleeve application
(a name skipped in sleeve A is still held via sleeve B), and the
per-run skip count/names in `result["counts"]`/`result["corr_skip"]`;
the engine ADV test needs
15 sessions while the shared helper stays at 5; the 2026 guard refuses
without a lock record; ledger appends allocate W3 ids atomically,
record `placebo_basis=pre_tax_cost_only` and `recompute_global_stats`
counts them; `known_at` after the signal date is never used; errored
trials still get a row. Live stores under `reality_engine/data/*.db`
are not touched; the snapshot is read-only.

## Fix log
- 10 Dec 2026 (No-ticket, W3/W5 merge of the lock-guard round, check PASS with 5 minor findings fixed in the merge): engine guard refuses an `index_history` lock entry without sha256 and a directory as the file (checker too); `_index_covers_window` also measures a gap straddling the window end; the checker's live recomputation is bind-only for `--index-history` (reads snapshot `index_tri`), now stated in its docstring; the code comment's unscoped "byte-identically" claim scoped like the docs.
- 10 Dec 2026 (No-ticket, W3/W5 multi-regime fix round, D1-D3): `factor_loop --index-history` lock guard — `check_live_guard` and `strategy_check.check_live_lock` bind the override parquet's sha256 to the lock at live runs (`strategy_check check --index-history`, honoured only with `--window live`): a lock made with the override refuses no file / absent file / different hash (same-hash copy at another path passes), a lock made without it refuses a run that passes one; `_index_covers_window` seeds its gap check from the last index date on/before the window start, so a gap at the window start no longer passes as covered; the default-off identity claim is scoped to spec hashes, the engine fingerprint, ledger rows/schema, locks and NAVs. Locked v1/v2a/v2b still verify PASS, unchanged.
- 10 Dec 2026 (No-ticket, W3/W5 v2 lock): independent checker (`strategy_check`) score-sleeve support (equal-weight sleeves only; summed `sleeve_weight x within` contributions, under-15 fill from the largest sleeve, over-30 trim/rescale, one ADV cap, then its own gate/staged/cost/tax book; event/`inv_vol`/`rank_buffer`/`corr_skip` sleeves refused, as before for plain specs). Checker `spec_hash`/`locked_signature` mirror equals the engine's for sleeve and plain specs, and sleeves serialise exactly as `TrialSpec.to_dict()`, so `factor_loop lock` + checker `verify` work for sleeve specs (the v2 lock). Locked v1 byte-identical (`verify --recompute` PASS, `numbers_sha256` `a9502e95…ec7dd8` before and after). P10b/W3-0230 and W3-0191 recomputed to the engine's displayed rounding in every compared window (see "Independent check of sleeve books"). See `docs/research/STRATEGY_CHECK.md`.
- 10 Dec 2026 (No-ticket, W3/W5 v2 engine option): optional event-sleeve `"mode": "season_batch"` for pre-registered trial P10a — ranked results-season batches (`season_days` by quarter-end month, defaults 60/45/45/45), one ranked name per company, eligibility strictly before the batch entry session, previous batch exited at the next batch entry, hold-expiry vs replacement exits counted, gate-off batch skipped; absent `mode` is the P9c first-come mode byte-identical (locked v1 hashes unchanged). See "`season_batch` mode (P10a option)" above.
- 10 Dec 2026 (No-ticket, W3/W5 v2 engine option): `index_gate.index` may be a list of 2–5 distinct names for a daily-rebalanced equal-weight composite gate (dates with any member missing dropped, returns spanning the gap, same SMA/mode/confirm/re-entry logic and next-open timing; order stored as given). A string index is byte-identical, so locked v1 `spec_hash`/`engine_signature`/checker `spec_sha256` and NAVs are unchanged (see the composite note under Engine v2).
- 10 Dec 2026 (No-ticket, W3/W5 v2 engine option): optional `corr_skip` correlation-aware selection (`{lookback, max_mean_corr, min_obs}`, defaults 60 / 0.5 / 40; default off, dropped from both hashes when unset, so locked v1 `spec_hash`/`engine_signature`/checker `spec_sha256` and NAVs are unchanged) — mean pairwise return correlation vs already-selected names in `_select`, sector cap first, per-sleeve application with sleeves, skip counts reported in the result (see "corr_skip" above).
- 10 Dec 2026 (No-ticket, W3/W5 v2 engine option): optional `index_gate.reentry_sma_days` (int, `< sma_days`, default off) — symmetric off rule, asymmetric re-entry on the shorter mean, next-open timing, counters restart at each transition; key emitted only when set, so locked v1 `spec_hash`/`engine_signature`/checker `spec_sha256` and NAVs are unchanged (see the re-entry note under Engine v2).
- 10 Dec 2026 (T-304, holdout): `phase="holdout"` (2016-07-29..2020-12-31, 2014-01-01 warm-up starts, verdict restricted to BSE Sensex/BSE IPO with BSE 250 SmallCap information-only) and `reality_engine/research/minimal_panel.py` (2015-2020 month-end grid from `px_daily` alone, own ADV20, no-mcap conviction proof) with insider features built on that grid with and without BSE-shard-only rows. Stored prove hashes/numbers unchanged (identity re-runs to the rupee). See "Holdout 2016-2020" above.
- 9 Dec 2026 (T-292, engine v4): sleeves (per-sleeve score/filters/vetoes/names, capital split, overlap summed, under-15 fill from the largest sleeve, over-30 trim, combined ADV cap, per-sleeve P&L/overlap/drawdown attribution in result and post-mortem; default off, stored hashes unchanged) and the `target_rev_*`/`target_pat_*` future-column blocklist (`score_*`/`pred_*`/`naive_*` allowed). See "Engine v4" above.
- 9 Dec 2026 (T-291, engine v3): staged execution at 2% of previous-session traded value with `max_sessions` drop/force-sell, stress phase 2019-07-31..2020-12-31 with opt-in extended warm-up (legacy default reproduces stored trials), `run_rolling` descriptive windows and `expand_variants`/`run_grid_expanded` grid helper. See "Engine v3" above.
- 9 Dec 2026 (T-275): extra-feature joins sort both sides on the time key only (`merge_asof` rejected the earlier entity-then-date order with many entities) and now normalise `known_at` and the signal date to `datetime64[ns]` before `merge_asof` (a parquet written at microsecond precision raised a merge-key dtype error on the first batch run); test `test_extra_feature_join_accepts_mixed_datetime_precision`. Also: the future-outcome blocklist is case-insensitive, and an engine built without the ADV sessions matrix fails closed (no name tradable).

## Rules written down after the clean-room check (T-293, 10 Dec 2026)
The clean-room reimplementation (`strategy_cleanroom.py`, written from the rules only) first gave +2.1 points of CAGR over the engine because two engine conventions were not in the rules. They are rules now:
1. **No leverage.** A buy executes only for the value that cash on hand can pay including its fee; cash never goes negative. On a day, sells settle first (proceeds net of the fee and of the tax charged by that sale), then buys; the engine skips a buy slice it cannot pay for and carries it, and after `max_sessions` the unfilled part is dropped.
2. **Tax basis.** Gain = quantity x (sell price - buy price); fees are neither added to the basis nor deducted from proceeds for tax (gains gross of fees, the conservative choice).
3. **Residual not written as a rule:** how a day's orders are sized to cash at creation (the engine drops mostly-filled orders, Rs 0.77 crore over 5 years; the clean-room's pro-rata scaling drops cash-starved orders, Rs 4.98 crore). Effect: clean-room prove +29.90% / Sharpe 1.669 / drawdown -14.25% against the engine's +30.23% / 1.698 / -14.23%; both beat all five indices in every window. See `docs/research/STRATEGY_CLEANROOM.md` for the 20 ambiguity decisions and the measured effect of each variant (18 variants rerun by a checker: none fails the verdict).

## Placebo batch (T-307, W8 Colab)

`reality_engine/research/placebo_batch.py` runs N same-date-shuffle replications per spec from `colab/placebo_books.json` (W3-0115, W3-0169/0170/0171, W3-0180, W3-0184) and writes one parquet per book plus `placebo_summary.json`. Each replication is one `compute_placebos(draws=1, seed=...)` call on this engine's fast cost-only path (observed exec scales reused, `placebo_basis=pre_tax_cost_only`, staged execution not re-simulated in the null — same basis/caveats as the ledger placebo above), so batch p-values are the ledger placebo test with more draws. Parallel via joblib (fork shares EngineData; loky fallback), resumable per wave (existing reps skipped), no ledger or post-mortem writes, `phase="live"` and any window ending in 2026 refused. EngineData comes from a duckdb snapshot (`--snapshot`, laptop) or exported frames (`--frames-dir`: px cache + index closes + tax rules, built by `placebo_batch.export_frames`) for Colab, where the snapshot is not uploaded. Runbook: `docs/COLAB.md`.

## Locking a strategy and the one 2026 look (T-275, 10 Dec 2026)
`python -m reality_engine.research.factor_loop lock SPEC.json --version v1 --snapshot ... --panel ... [--extra-feature ...]` runs the independent checker's lock command (`strategy_check lock`: spec hash, input file hashes, recomputed learn/check/prove numbers) and adds `engine_signature`, a hash of the spec's economic fields (text, phase, lock id and trial id are excluded), to the record `D:/RealityEngine/w3/locks/<version>.json`. The 2026 guard (`check_live_guard`) refuses a live run unless that record exists, carries an `engine_signature` equal to the live spec's, no live look has been logged for the lock id in `D:/RealityEngine/objective/live_looks.jsonl`, and — for a lock made with `--index-history` — the run passes that parquet with its sha256 equal to the locked `index_history` sha256 (a lock made without the override refuses a run that passes one); a second look at 2026 needs a new locked version. `phase="live"` runs also write the usual ledger row. Score-sleeve specs
lock the same way (the v2 candidate P10b/W3-0230): the checker
recomputes the sleeve book (`spec_sha256` over its canonical spec,
sleeves serialised exactly as in `TrialSpec.to_dict()`), and its
`spec_hash`/`locked_signature` mirror equals the engine's for the same
spec, so the `engine_signature` this command adds is the signature a
checker-only computation would produce (see "Independent check of
sleeve books").

## Plan 12 feature builder (10 Dec 2026, no trial run)

`reality_engine/research/plan12_features.py` builds the six pre-registered
Plan 12 signals (`mom_12_1`, `neg_vol_252`, `high52_prox`,
`deliv_shift_20_120`, `deal_net_63_to_adv`, `sast_net_126`) as one
extra-feature parquet per snapshot/panel pair, point-in-time as of each
panel date, with a coverage JSON beside it. Definitions, sources,
entity mapping, blind-period guard (no holdout rows before 2016-01-01),
output paths and coverage numbers: `docs/research/PLAN12_FEATURES.md`.
No `factor_loop run` was made by the builder. Fix rounds (Plan 12
amendments 1-2): the builder applies the price-hygiene NaN rules
(single returns beyond +900%/-90%, gaps over 60 days, unexplained
`cum_price_factor` changes with no `corp_action` ex-date within 3
sessions, and null-`factor` consolidation/split/bonus corp_action rows
in the window) to all six
features, adds `px_hygiene_fail`, and loads prices/delivery from
2014-01-01; both parquets were rebuilt in place at the same paths.
