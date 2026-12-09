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
full map), `corp_action_raw`, `corp_action`, `corp_action_exceptions` (new), `adj_factor`, `div_factor`,
`adj_factor_cum`, `div_factor_cum`, `unexplained_jumps`, `delisting_events` (new), `trading_calendar` (new),
`missing_nse_sessions` (new), `nse_master`, `bse_master`, `nse_symbol_isin`, `bse_code_isin`,
`truth_report`, `build_run`. Existing table and column names are unchanged; added columns only
(`run_id`, `src_row` on **every** table incl. `build_run`, `quality_flag` on px_daily,
`terminal_tr_close`/`terminal_reason`/`symbol` on delisting_events, `isin` on corp_action,
`status`/`reason` on missing_nse_sessions).

| Finding | What was wrong | Code changed (file:function) | Data test | Unit test | Status |
|---|---|---|---|---|---|
| F02 | Demergers (309) and unparsed BSE rights (374) had `factor_status='n/a'`, leaving fake 1-day drops in adj_close/tr_close (33 liquid jumps >45%/<-80%; 357 actions with observed drop <0.90 unfactored: 153 restructure + 204 rights) | `build_truth_snapshot.py:parse_action` (restructure subtype incl. hyphenated "De-Merger"; rights premium from real texts "@ PREMIUM/PRM RS n/-" or "at par" - dead "@ Rs" fallback matched 0/383 real texts, removed), `build_truth_snapshot.py:derive_prices/price_factor` (`inferred_from_price_demerger`/`inferred_from_price_rights` from ex-open/pre-close, bounds 0.02-0.90 / 0.02-1.0), inferred-jump step (gap <=10d, volume <=5x 20d, log tol 0.10, wider clean ratios), new `corp_action_exceptions` for accepted residuals (INE919I non-equity Bonus Ncrps, observed 0.8015) | `test_F02_unexplained_jumps.py` (equity unexplained minus exceptions = 0 AND exceptions <= 5; liquid jumps <=10 = 3 genuine crashes + headroom; blanked-rebuild guards) | `test_w1_prices.py:test_adjusted_closes`, `test_factor_statuses`, `test_parse_rights_on_real_texts` (20 real texts) | DONE (phase 1) |
| F11 | 95 panel entities stopped before 2026-10-01; no terminal table; 380 Prove ret_ex_12m NULL | `build_truth_snapshot.py:derive_prices` (new `delisting_events`: entity_id, isin, symbol, last_trade_date, exit_kind merger/voluntary/suspended/unknown_exit, terminal_price, terminal_tr_close, terminal_reason, src_row - evidence at or before last trade only; HDFC has no merger action in held data and BSE 'Delisted' does not distinguish merger from voluntary, so HDFC is `unknown_exit` with NULL terminal price and a reason, never guessed); `forward_fundamentals_store.py:apply_truncated_returns` (called from `assemble` only; factor_weights untouched) | `test_F11_delisting_truncation.py` (entities 90..2000; HDFC unknown_exit/NULL terminal; panel NULLs <=60 each + no garbage fills) | `test_w1_prices.py:test_delisting_events_and_audit_trail` (merger/voluntary/unknown cases), `test_truncated_returns_fill_only_exited_entities` | DONE (phase 1) |
| F14 | NSE 2022-08-08 and weekend specials 2019-10-27/2020-02-01/2020-11-14 missing; 912 sec_type 20 rows in px_nse; 150 liquid NSE/BSE closes differ >50% (all -RE rows) | `build_truth_snapshot.py:build` (old-format `20` filter, full-format resolved-ISIN/`-RE` filter), `build_truth_snapshot.py:load_missing_nse_bhavcopy` + `parse_bhavcopy_frame` + `_bhavcopy_date`/`_read_bhavcopy` (real layouts: `OPEN_PRICE` etc. headers, `cmDDMONYYYYbhav.csv.zip` names, a file whose DATE1 disagrees with its filename is a stale duplicate (held 2026-11-10 and 2026-11-24 are copies of the previous session) and is listed `held_unreadable`, never loaded; CSV and ZIP backfill of missing sessions only; `missing_nse_sessions` lists held-unreadable files and the 4 not-held targets with expected filenames) | `test_F14_calendar_and_exchange_divergence.py` (per target date: rows present OR explicitly listed not_held with the needed file; missing tables fail) | `test_w1_prices.py:test_entitlement_and_non_equity_rows`, `test_bhavcopy_loader_backfills_only_missing_session` (real full layout), `test_bhavcopy_loader_reads_cm_zip_filename` (real zip name/layout), `test_parse_bhavcopy_old_layout` | DONE (phase 1); 4 sessions BLOCKED on files below (2022-08-08 not held anywhere in raw tree, searched 9 Dec 2026) |
| F15 | `EQUITY_ISIN` admitted any security type: 3,124 non-equity ISINs in isin_entity, 12,109 non-'01' px_daily rows incl. 1,714× INE111111111 | `build_truth_snapshot.py:EQUITY_ISIN_SQL` ('01' only), entity assignment (type-'13' kept only when the issuer has a '01' line: HDFC/WF-01), `bse_code_isin` '01'-only, `snapshot_research_tables.py:add_isin_entity` ('01'-only `other` branch), master counts/mtimes in truth_report | `test_F15_equity_isin_only.py` | `test_w1_prices.py:test_entitlement_and_non_equity_rows` (existing `test_truth_snapshot_picks.py` still passes) | DONE (phase 1) |
| F23 | 206 delivery_pct >100, 1,294 deliverable_qty > volume, 202 unflagged OHLC inversions (all pre-2021) | `build_truth_snapshot.py:build` + `derive_prices` (NULL impossible delivery_pct/qty at source), px_daily `quality_flag` (close/open vs high/low, nonpos open/value; rows kept) | `test_F23_price_quality_flags.py` (non-NULL delivery minimum so blanking fails; zero unflagged inversions - flagging or correcting both pass) | `test_w1_prices.py:test_delivery_cleaning_and_quality_flag` | DONE (phase 1) |

### Silent behaviour changes kept (checker defect 8, each tied to a finding)

1. **Residual filter also drops parsed rights/restructure factors with |residual| >= 0.35** (previously
   only split/bonus/consolidation were filtered; rights always applied). Justification (F02): a factor
   contradicting the observed ex-date move by >42% in log terms is a wrong factor and corrupts the whole
   pre-ex series. Count on truth_2026-12-08 recomputed 9 Dec 2026: **0** rights/restructure rows would
   change (17 split/bonus/consolidation rows already dropped under the old rule stay dropped).
2. **Inferred-jump eligibility narrowed: gap <= 10 days and volume <= 5x trailing-20 mean**
   (previously any gap/volume). Justification (F02): a price after a long suspension, or a crash on
   5x volume to a clean-looking ratio, is not a missed split. Effect measured on the slice/mini tests:
   long-gap and volume-spike jumps stay in `unexplained_jumps` unadjusted (mini: CRS 100x volume and
   GGG 5-month gap cases). Long-suspension splits therefore stay unadjusted by design.
3. **delivery_pct is nulled whenever deliverable_qty > volume, even when the pct itself is in
   [0,100]** (previously only pct outside [0,100] was nulled). Justification (F23): the pair is
   impossible, so at least one of the two values is corrupt. Count on truth_2026-12-08: **1,097** rows
   have qty > volume with an in-range pct; those pct values (previously kept) now read NULL.
4. **CLEAN_RATIOS widened and inferred-jump tolerance 0.06 -> 0.10** (already in the F02 row above).
   Justification (F02, findings.csv): late-2026 splits with noisy opens (e.g. ratio 9.4 for a 10:1
   consolidation) must be caught. No other behaviour change is kept.

F14 inputs still needed (not held anywhere in `D:/RealityEngine/raw/`; searched `nse_full/`,
`nse_bhavcopy/`, `nse_cm_isin/`, the live DB and `tasks/DATA_INVENTORY.md` on 9 Dec 2026; held
`nse_full/` has only Nov-Dec 2026 files): 4 free NSE archive files (never fetched in phase 1) —
`cm08AUG2022bhav.csv.zip` (2022-08-08), `cm27OCT2019bhav.csv.zip`, `cm01FEB2020bhav.csv.zip`,
`cm14NOV2020bhav.csv.zip` at
`https://nsearchives.nseindia.com/content/historical/EQUITIES/{YYYY}/{MON}/cm{DD}{MON}{YYYY}bhav.csv.zip`
(equivalently the full-format `sec_bhavdata_full_DDMMYYYY.csv` at
`https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{DDMMYYYY}.csv`).
Restore them under `raw_market/nse_bhavcopy/` and the next silo build backfills those sessions and
empties `missing_nse_sessions` for them. NSE MTO delivery files for the ~10% NULL delivery_pct rows are
likewise not held; delivery_pct NULLs already in the live DB stay NULL (not invented).

Dry runs (phase 1, slice VEDL,ABFRL,HDFC,RELIANCE 2023-01-01..2026-12-08 into %TEMP%):
checker run on 41c7707c took 713s / 869MB out (full sqlite copy before slicing, DuckDB sqlite
extension unavailable on this machine). After checker defect 7 (filtered copy for sliced builds,
`duck_sqlite.py:load_filtered`): **167s / 14.4MB**, px_daily 3,046 rows / 4 entities, VEDL demerger
2026-04-30 and ABFRL demerger 2025-05-22 inferred from price, HDFC delisting row `unknown_exit`
with NULL terminal price, all 25 tables audit-clean (`run_id`/`src_row` non-NULL).

## Differences against truth_2026-12-08
(filled in when the rebuilt snapshot is assembled)

Silent-change counts measured by the A_check_2 checker (9 Dec): inferred-jump narrowing (gap <= 10 d, volume <= 5x) excludes 129 of 1,548 old inferred jumps; tolerance 0.10 gives a clean ratio to 406 of 788 null-clean old jumps (46 at 0.06). Held NSE files 2026-11-10 and 2026-11-24 are stale duplicates (identical OHLCV to the previous session; 24-Nov md5 equals 23-Nov) and are not loaded. Known minor residual: slice mode loads the BSE/SME corporate-action JSONs unfiltered (439 entities); full builds are unaffected.
