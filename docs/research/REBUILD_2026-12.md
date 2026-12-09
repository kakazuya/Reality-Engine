# Rebuild 2026-12 (W1): one rebuild for every audit finding

Owner: W1 orchestrator (9-15 Dec 2026). Contract: `tasks/OBJECTIVE.md` section 3 W1. Findings: `D:/RealityEngine/t3_wf08/db_audit/findings.csv` (34) plus F35-F39 in `DB_AUDIT_REPORT.md`. Log: `D:/RealityEngine/objective/W1_log.md`. Builds go in `D:/RealityEngine/rebuild_2026-12/<silo>_<date>/` by `docs/SSD_WRITE_PROTOCOL.md` section A.

## Method
1. Read-only tests first: `reality_engine/tests/data_audit/test_F<nn>_*.py` (harness `conftest.py`, opt-in with `W1_AUDIT=1`; `W1_SNAPSHOT`/`W1_PANEL` point it at the data under test). Each test fails on `truth_2026-12-08` / `t260_v5` and must pass on the rebuilt data.
2. Audit trail (`reality_engine/research/build_run.py`, T-274): a `build_run` table in every rebuilt store, `run_id` plus `src_doc`/`src_page` (or `src_row`) on every rebuilt row.
3. Silos (T-269 prices and corporate actions; T-270 fundamentals and reporting basis; T-271 holdings, insider and labels) then one assembly into `truth_<date>.duckdb` plus panel; T-272 scoped hygiene of the other stores.
4. Acceptance: every finding test passes; every `audit_*.py` re-runs clean; counts and spot values reconciled against 12-08 (section "Differences" below, filled in at the end); a checker on another model recomputes ten sampled values from raw source.

## Silo A (T-269, prices and corporate actions)

Phase 1 only: tests and code, dry run on a slice, no full build. Builder:
`python -m reality_engine.scripts.build_truth_snapshot --silo prices --out <path> [--symbols A,B] [--date-from YYYY-MM-DD] [--date-to YYYY-MM-DD]`.
The silo writes ONLY these tables into one new DuckDB file, `run_id` + `src_row` on every row,
`build_run` via `reality_engine/research/build_run.py`: `px_nse`, `px_bse`, `px_nse_adj`, `px_bse_adj`,
`px_daily`, `px_primary_raw`, `entity`, `isin_entity` (priced subset; assembly replaces it with the
full map), `corp_action_raw`, `corp_action`, `adj_factor`, `div_factor`, `adj_factor_cum`,
`div_factor_cum`, `unexplained_jumps`, `delisting_events` (new), `trading_calendar` (new),
`missing_nse_sessions` (new), `nse_master`, `bse_master`, `nse_symbol_isin`, `bse_code_isin`,
`truth_report`, `build_run`. Existing table and column names are unchanged; added columns only
(`run_id`, `src_row`, `quality_flag` on px_daily, `terminal_tr_close`/`symbol` on delisting_events).

| Finding | What was wrong | Code changed (file:function) | Data test | Unit test | Status |
|---|---|---|---|---|---|
| F02 | Demergers (309) and unparsed BSE rights (374) had `factor_status='n/a'`, leaving fake 1-day drops in adj_close/tr_close (33 liquid jumps >45%/<-80%; 357 actions with observed drop <0.90 unfactored) | `build_truth_snapshot.py:parse_action` (restructure subtype; rights premium without the word "premium"), `build_truth_snapshot.py:derive_prices/price_factor` (`inferred_from_price_demerger`/`inferred_from_price_rights` from ex-open/pre-close, bounds 0.02-0.90 / 0.02-1.0), inferred-jump step (gap <=10d, volume <=5x 20d, log tol 0.10, wider clean ratios) | `test_F02_unexplained_jumps.py` (0 unfactored drops; liquid jumps <=10, tolerance = 3 genuine crashes + headroom) | `test_w1_prices.py:test_adjusted_closes`, `test_factor_statuses` | DONE (phase 1) |
| F11 | 95 panel entities stopped before 2026-10-01; no terminal table; 380 Prove ret_ex_12m NULL | `build_truth_snapshot.py:derive_prices` (new `delisting_events`: entity_id, isin, symbol, last_trade_date, exit_kind merger/voluntary/suspended/unknown, terminal_price, terminal_tr_close, src_row); `forward_fundamentals_store.py:apply_truncated_returns` (called from `assemble` only; factor_weights untouched) | `test_F11_delisting_truncation.py` | `test_w1_prices.py:test_delisting_events_and_audit_trail`, `test_truncated_returns_fill_only_exited_entities` | DONE (phase 1) |
| F14 | NSE 2022-08-08 and weekend specials 2019-10-27/2020-02-01/2020-11-14 missing; 912 sec_type 20 rows in px_nse; 150 liquid NSE/BSE closes differ >50% (all -RE rows) | `build_truth_snapshot.py:build` (old-format `20` filter, full-format resolved-ISIN/`-RE` filter), `build_truth_snapshot.py:load_missing_nse_bhavcopy` + `parse_bhavcopy_frame` (raw CSV backfill of missing sessions only; `missing_nse_sessions` table) | `test_F14_calendar_and_exchange_divergence.py` | `test_w1_prices.py:test_entitlement_and_non_equity_rows`, `test_bhavcopy_loader_backfills_only_missing_session`, `test_parse_bhavcopy_old_layout` | DONE (phase 1); sessions BLOCKED on files below |
| F15 | `EQUITY_ISIN` admitted any security type: 3,124 non-equity ISINs in isin_entity, 12,109 non-'01' px_daily rows incl. 1,714× INE111111111 | `build_truth_snapshot.py:EQUITY_ISIN_SQL` ('01' only), entity assignment (type-'13' kept only when the issuer has a '01' line: HDFC/WF-01), `bse_code_isin` '01'-only, `snapshot_research_tables.py:add_isin_entity` ('01'-only `other` branch), master counts/mtimes in truth_report | `test_F15_equity_isin_only.py` | `test_w1_prices.py:test_entitlement_and_non_equity_rows` (existing `test_truth_snapshot_picks.py` still passes) | DONE (phase 1) |
| F23 | 206 delivery_pct >100, 1,294 deliverable_qty > volume, 202 unflagged OHLC inversions (all pre-2021) | `build_truth_snapshot.py:build` + `derive_prices` (NULL impossible delivery_pct/qty at source), px_daily `quality_flag` (close/open vs high/low, nonpos open/value; rows kept) | `test_F23_price_quality_flags.py` | `test_w1_prices.py:test_delivery_cleaning_and_quality_flag` | DONE (phase 1) |

F14 inputs still needed (not in `D:/RealityEngine/raw/raw_market/`; searched `nse_full/`, `nse_cm_isin/`,
the live DB and `tasks/DATA_INVENTORY.md`): 4 free NSE archive files — `cm08AUG2022bhav.csv.zip`
(2022-08-08, full format), `cm27OCT2019bhav.csv.zip`, `cm01FEB2020bhav.csv.zip`,
`cm14NOV2020bhav.csv.zip` (weekend specials, old CM format; the loader accepts both layouts).
Restore them under `raw_market/nse_bhavcopy/` and the next silo build backfills those sessions and
empties `missing_nse_sessions`. NSE MTO delivery files for the ~10% NULL delivery_pct rows are
likewise not held; delivery_pct NULLs already in the live DB stay NULL (not invented).

Dry run (phase 1, slice VEDL,ABFRL,HDFC,RELIANCE 2023-01-01..2026-12-08 into %TEMP%): see worker report.

## Differences against truth_2026-12-08
(filled in when the rebuilt snapshot is assembled)
