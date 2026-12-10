# Plan 12 features (W3/W5, pre-registered 10 Dec 2026)

Definitions are binding from `docs/research/TRIAL_SYNTHESIS.md` section
"Plan 12" (commit `18adcb06`). This builder changes none of them and runs
no trial (`factor_loop run` is a separate, later step).

Builder: `reality_engine/research/plan12_features.py`
(CLI: `--snapshot --panel --out [--coverage] [--min-date]`, snapshot opened
read-only, outputs written once unless `--overwrite`).
Tests: `reality_engine/tests/test_plan12_features.py` (13 synthetic tests:
hand-computed values per feature, point-in-time exclusion, deal sign,
SAST sign mapping, blind-period row filter).

Output keys match `insider_features_holdout_2015_2020.parquet` exactly:
`entity_id` (string), `date` (`datetime64[us]`, the panel month-end),
one row per panel entity-month, plus `sast_net_126` as `int64` and the
other five features as `float64`. Builder provenance is stored in the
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
S5/S6 where no event in the window is a true 0 (S5 NaN only when the
panel `adv_20d` is missing or not positive). The signal at panel date D
uses the last observation on or before D.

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

Coverage JSON per build: load stats (mapped/excluded deal and SAST rows,
sessions, delivery entities) and, per period (2016-07..2020-12, 2021-23,
2024-25), the share of panel entity-months with a non-null value per
feature plus min/median/max. A feature under 60% coverage in any period
is reported as not testable under Plan 12, not run.

Built rows: holdout 173,072 (panel 175,997 minus the 2,925 rows dated
2015-12-31 dropped by `--min-date 2016-01-01`; 4,636 entities,
2016-01-29..2020-12-31, no duplicate keys); recent 99,281 (all panel
rows; 2,305 entities, 2019-01-31..2026-11-30, no duplicate keys).

Share of panel entity-months with a non-null value, by period. The
holdout panel ends in 2020 and the recent panel starts in 2019, so the
empty cells are out of panel range (coverage JSON records them null).
Min/median/max per feature and period are in the coverage JSONs.

| Build | Period | Panel months | mom_12_1 | neg_vol_252 | high52_prox | deliv_shift_20_120 | deal_net_63_to_adv | sast_net_126 |
|---|---|---|---|---|---|---|---|---|
| Holdout | 2016-07..2020-12 | 156,521 | 92.87% | 92.87% | 92.91% | 53.59% | 100% | 100% |
| Holdout | 2021-23 / 2024-25 | 0 / 0 | — | — | — | — | — | — |
| Recent | 2016-07..2020-12 | 13,645 | 99.96% | 99.96% | 99.97% | 98.63% | 100% | 100% |
| Recent | 2021-23 | 36,972 | 99.91% | 99.91% | 99.94% | 96.03% | 100% | 100% |
| Recent | 2024-25 | 33,158 | 99.85% | 99.85% | 99.90% | 92.26% | 100% | 100% |

Testability under the Plan 12 rule (under 60% in any period = not
testable, not run): `deliv_shift_20_120` is 53.59% on the holdout grid,
so S4 is not testable for 2016-20 from this file; it clears 60% in every
recent-panel period. Every other feature clears 60% wherever its panel
has rows. S5/S6 are 100% by construction (a true zero when no event is
in the window; S5 is null only if panel `adv_20d` is missing, which did
not occur). Delivery covers 1,906 of 4,636 holdout entities (2,053 of
2,305 recent): `px_nse` EQ delivery rows resolve only for those names.

Load/mapping counts (coverage JSONs carry the full stats). Holdout:
NSE deals mapped 138,633 of 213,940 rows (2,164 entities), BSE deals
35,861 of 284,839 (1,947 entities); no excluded deal types, no unpriced
rows. Recent: NSE 130,543 mapped, BSE 12,733 mapped. Unmapped rows are
keys with no ISIN window covering the known day or no `isin_entity` row;
they are excluded, never guessed. SAST mapped 48,057 of 52,454 rows
(holdout; 1,887 entities) and 43,099 (recent; 1,714 entities); sign
counts in both snapshots: +1 31,103, -1 18,623, 0 2,728.

Extreme values come from the source adjusted-price series itself (for
example holdout `mom_12_1` max 786,431 and `neg_vol_252` min -6.53):
the builder applies the pre-registered definitions to
`forward_backtest`'s `tr_close` series with no extra cleaning, so those
rows are faithfully carried and visible in the coverage JSON min/max.

Run example:

    python -m reality_engine.research.plan12_features \
        --snapshot <truth_*.duckdb> --panel <panel.parquet> \
        --out <features.parquet> --min-date 2016-01-01
