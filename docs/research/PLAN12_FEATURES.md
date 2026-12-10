# Plan 12 features (W3/W5, pre-registered 10 Dec 2026)

Definitions are binding from `docs/research/TRIAL_SYNTHESIS.md` section
"Plan 12" (commit `18adcb06`) as amended by Plan 12 amendments 1 and 2
(commits `6d47d06f` and `f645c841`, price-hygiene NaN rules). This
builder changes none of them and runs no trial (`factor_loop run` is a
separate, later step).

Builder: `reality_engine/research/plan12_features.py`
(CLI: `--snapshot --panel --out [--coverage] [--min-date]`, snapshot opened
read-only, outputs written once unless `--overwrite`).
Tests: `reality_engine/tests/test_plan12_features.py` (22 synthetic tests:
hand-computed values per feature, point-in-time exclusion, deal sign,
SAST sign mapping, blind-period row filter, hygiene (a)/(b)/(c')/(d)
including the rule-(d) kind predicate, the short-history clamp, the
S4-S6 hygiene mask, and the widened 2014 lookback).

Output keys match `insider_features_holdout_2015_2020.parquet` exactly:
`entity_id` (string), `date` (`datetime64[us]`, the panel month-end),
one row per panel entity-month. All six features are `float64`
(`sast_net_126` is float because hygiene can make it NaN), plus the
boolean `px_hygiene_fail`. Builder provenance is stored in the
parquet metadata (`plan12_builder`).

## Features S1-S6

| Member | Column | Definition (sessions = entity observations for S1-S4, market sessions for S5-S6) | Source |
|---|---|---|---|
| S1 | `mom_12_1` | adjusted close return t-252 -> t-21 | `tr_close` via `forward_backtest.load_daily_market_from_duckdb` (factor_loop's own loader; its SQL falls back `tr_close -> adj_close -> close`) |
| S2 | `neg_vol_252` | minus sample stdev of daily adjusted returns over 252 | same |
| S3 | `high52_prox` | adjusted close / max adjusted close over 252 incl. t | same |
| S4 | `deliv_shift_20_120` | mean `delivery_pct` over 20 minus mean over 120, series EQ | `px_nse` |
| S5 | `deal_net_63_to_adv` | (BULK+BLOCK buy value - sell value, NSE+BSE) over 63 / (63 x panel `adv_20d`) | `nse_deals` by symbol, `bse_deals` by `sc_code` |
| S6 | `sast_net_126` | acquisition disclosures minus disposal disclosures over 126 | `nse_sast` |

Full windows are required: shorter history is NaN (never padded), except
S5/S6 where no event in the window is a true 0. The signal at panel date D
uses the last observation on or before D.

Price hygiene (Plan 12 amendments 1 and 2): a feature value is NaN
when, inside that feature's own lookback window of price observations,
(a) any observation-to-observation adjusted return is above +900% or
below -90% (strict), (b) any gap between consecutive observations
exceeds 60 calendar days, (c') any `cum_price_factor` change has no
`corp_action` ex-date within 3 sessions either side of the change
(sessions are snapshot market sessions from `px_daily`; the change is
dated at the first observation carrying the new factor), or (d) any
`corp_action` row of kind consolidation, split or bonus with a null
`factor` column has its ex-date inside the window (amendment 2
correction: the first wording, any kind, also tripped on dividends,
whose null `factor` is by design). Windows (observation indices
relative to
the last observation on/before D; transitions are those strictly
inside the window): `mom_12_1` [t-252, t-21], `neg_vol_252` [t-252, t],
`high52_prox` [t-251, t]. For `deliv_shift_20_120`,
`deal_net_63_to_adv` and `sast_net_126` the 252-observation price
window ending at D applies. Rows with fewer than 252 observations
apply all four rules to the observations they have: windows are
clamped at the series start, so `px_hygiene_fail` (and S4-S6 through
it) can trip on short history even though the price features
themselves are NaN there for lack of a full window. `px_hygiene_fail`
is true exactly when (a)/(b)/(c')/(d) trips on that 252 window, and is
counted per period in the coverage JSON. Factors come from `px_daily`
(`cum_price_factor`, same NSE-preferred dedupe as the price loader);
corporate actions from `corp_action` by entity (`ex_date`, and
`factor` for rule (d)).

Loads start 2014-01-01 for prices, delivery, factors, sessions and
deals (MINOR-2: widened from the old panel-relative windows so sparse
names with >=253 observations since 2014-01-01 get values; no reads
before 2014-01-01).

BSE mapping limit (MINOR-1): `bse_code_isin` windows start 2019-01-01
in both snapshots, so `deal_net_63_to_adv` is effectively NSE-only for
2016-18. The independent check counts 1,155 of the 4,636 holdout
entities as always 0 on the first build (no mapped NSE or BSE deal ever
reaches them in the window logic). Current mapped-entity counts are in
the coverage JSONs.

Point in time: an event counts at D only when its known day is on or
before D and lies in the last N market sessions including D (sessions =
distinct `px_daily` dates in the snapshot). Known day is the IST date of
`known_at_utc`, falling back to the trade date (SAST additionally falls
back to `disseminated_at`, IST wall-clock, when `known_at_utc` is null;
the fallback count is in the coverage JSON).

Entity mapping (matches the panel's `entity_id`): deals and SAST rows
resolve key -> ISIN through the snapshot validity windows
`nse_symbol_isin` (symbol) / `bse_code_isin` (`sc_code`), with the known
day inside `[first_date, last_date]` and overlapping windows keeping the
latest `last_date` (the `insider_features` rule), then ISIN -> entity via
`isin_entity`. Delivery rows resolve in order: row ISIN via
`isin_entity`, the stored `px_nse.entity_id`, then the symbol window on
the row date. Only panel entities are kept.

SAST sign mapping (`nse_sast.sale_or_acq`, case-insensitive, observed
labels in both snapshots): `Acquisition` and the typo `Acqisition` -> +1;
`Sale`/`sale` and `Disposal` -> -1; `Both` and `Others` -> 0 (neither is
counted in the net). Counts by sign are recorded in the coverage JSON.

Deal sign: `buy_sell` BUY -> +value, SELL -> -value, value =
`quantity x price`; only `deal_type` BULK/BLOCK count, other types and
unpriced rows are excluded and counted in the coverage JSON.

Blind period (ruling 10 Dec 2026): 2010-01-01..2015-12-31 data is read
only as warm-up lookback for panel dates from 2016 on. The holdout build
passes `--min-date 2016-01-01`, so it writes no row dated before
2016-01-01 (the panel's single 2015-12-31 month-end is dropped, counted
in the coverage JSON as `before_min_date_dropped`). No outcome or return
statistics are computed by this builder.

## Outputs

| Build | Snapshot | Panel | Features parquet | Coverage JSON |
|---|---|---|---|---|
| Holdout | `C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/truth_2026-12-08.duckdb` | `D:/RealityEngine/w3/features/minimal_panel_2015_2020.parquet` | `D:/RealityEngine/w3/features/plan12_features_holdout_2015_2020.parquet` | `..._coverage.json` beside it |
| Recent | `D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb` | `D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet` | `D:/RealityEngine/w3/features/plan12_features_truth_2026-12-11.parquet` | `..._coverage.json` beside it |

Coverage JSON per build: load stats (history start, corp-action counts,
mapped/excluded deal and SAST rows, sessions, delivery entities,
`px_hygiene_fail` true rows) and, per period (2016-07..2020-12, 2021-23,
2024-25), the share of panel entity-months with a non-null value per
feature plus min/median/max, and the `px_hygiene_fail` count/share. A
feature under 60% coverage in any period is reported as not testable
under Plan 12, not run.

Built rows: holdout 173,072 (panel 175,997 minus the 2,925 rows dated
2015-12-31 dropped by `--min-date 2016-01-01`; 4,636 entities,
2016-01-29..2020-12-31, no duplicate keys); recent 99,281 (all panel
rows; 2,305 entities, 2019-01-31..2026-11-30, no duplicate keys).

Share of panel entity-months with a non-null value, by period. The
holdout panel ends in 2020 and the recent panel starts in 2019, so the
empty cells are out of panel range (coverage JSON records them null).
Min/median/max per feature and period are in the coverage JSONs.

| Build | Period | Panel months | mom_12_1 | neg_vol_252 | high52_prox | deliv_shift_20_120 | deal_net_63_to_adv | sast_net_126 | px_hygiene_fail |
|---|---|---|---|---|---|---|---|---|---|
| Holdout | 2016-07..2020-12 | 156,521 | 88.59% | 88.22% | 88.25% | 52.78% | 93.39% | 93.39% | 6.61% (10,353) |
| Holdout | 2021-23 / 2024-25 | 0 / 0 | — | — | — | — | — | — | — |
| Recent | 2016-07..2020-12 | 13,645 | 99.88% | 99.88% | 99.88% | 98.60% | 99.91% | 99.91% | 0.09% (12) |
| Recent | 2021-23 | 36,972 | 99.78% | 99.77% | 99.80% | 95.99% | 99.86% | 99.86% | 0.14% (51) |
| Recent | 2024-25 | 33,158 | 99.77% | 99.76% | 99.81% | 92.19% | 99.89% | 99.89% | 0.11% (38) |

Testability under the Plan 12 rule (under 60% in any period = not
testable, not run): `deliv_shift_20_120` is 52.78% on the holdout grid,
so S4 is not testable for 2016-20 from this file; it clears 60% in every
recent-panel period. Every other feature clears 60% wherever its panel
has rows. S5/S6 are true zeros when no event is in the window, and NaN
where hygiene trips (or, for S5, when panel `adv_20d` is missing).
Delivery covers 1,905 of 4,636 holdout entities (2,055 of 2,305
recent): `px_nse` EQ delivery rows resolve only for those names.

Load/mapping counts (coverage JSONs carry the full stats; deal loads
start 2014-01-01). Holdout: NSE deals mapped 124,829 of 176,336 rows
(2,131 entities), BSE deals 35,861 of 199,704 (1,947 entities); no
excluded deal types, no unpriced rows. Recent: NSE 122,234 mapped
(1,978 entities), BSE 12,733 mapped (839 entities). Unmapped rows are
keys with no ISIN window covering the known day or no `isin_entity` row;
they are excluded, never guessed. SAST mapped 48,057 of 52,454 rows
(holdout; 1,887 entities) and 43,099 (recent; 1,714 entities); sign
counts in both snapshots: +1 31,103, -1 18,623, 0 2,728. Corp actions
loaded from 2014-01-01: 23,592 rows / 2,761 entities (holdout panel;
66 rule-(d) rows), 19,006 / 1,907 (recent panel; 17 rule-(d) rows).

Hygiene effect (amendment 2 as corrected): every checker-named defect
series is NaN on its defect dates in the holdout file — amendment 1
names INE861A, INE655I, INE292A, INE213M, INE744I, INE533D, INE462D,
INE551C, INE140C and amendment 2 names INE713D, INE365S, INE005D,
INE414B, INE040F, INE647N, INE186Q, INE472B, INE529F, INE819A, INE255E,
INE882C (spot checks verified per name/date at build time). Holdout
`mom_12_1` max is 90.12 (INE377E, 2019-02-28). No checker-named entity
is ranked first by `mom_12_1` at any holdout month-end, and none
appears in a monthly top-20 with `mom_12_1 > 9`; named entities do
appear in some monthly top-20s after their defect has left the
252-session window, with values at most 8.0. Per-month top-20 detail
is recomputable from the parquet; min/median/max per period are in
the coverage JSONs.

Run example:

    python -m reality_engine.research.plan12_features \
        --snapshot <truth_*.duckdb> --panel <panel.parquet> \
        --out <features.parquet> --min-date 2016-01-01

## Status (10 Dec 2026, after the third independent check)
Builder code verified exact by the third check (task 494eecf2: 0 hygiene/NaN mismatches on both full files). The 2026-12-08 source prices still carry one defect the rules cannot see: INE486Y bonus 1.5:1 stored as factor 0.166667 (5:1), an adjusted +151% step that puts it in the holdout `mom_12_1` top-20 on 8 of 60 month-ends. Under the pre-registered rule (TRIAL_SYNTHESIS.md, Plan 12 amendment 2) Plan 12 does not run on these files; it waits for W1's fixed price series, then the features are rebuilt on that snapshot and re-checked. Also noted: the holdout low-volatility top-20 is led by stale-pinned penny prints (Rs 0.08-0.49, median traded value below Rs 0.15 lakh a day) on 52 of 60 month-ends; ADV eligibility in the engine excludes them from a real book.
