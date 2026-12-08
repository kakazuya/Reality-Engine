# T-260 v2: upstream fixes in `factor_weights.py`

Date: 2026-12-06. Ticket: T-260. Code: `reality_engine/research/factor_weights.py`. Tests: `reality_engine/tests/test_factor_weights_pit.py`.
Closes the two defects listed under "Defects found outside this module" in `docs/research/T-260_forward_store.md`.

## 1. Session cutoff (15:30 IST) in `quarter_facts` and `promoter_history`

**Defect.** Both set `avail_date` with `ns_to_date`, which returns the IST calendar date of the latest `known_at_utc`. A filing at 15:31 IST therefore counted at that day's close.

**Fix.** New `ns_to_avail_date(values, sessions=None)`; `ns_to_date` stays for other users.
- At or before 15:30:00 IST (`CLOSE_IST_SECONDS`): same day. After it: next day.
- With `sessions`: the first trading session on or after that moment (`pit_sessions`; weekends and holidays roll forward; NaT past the last session).
- Without `sessions` the rule is the IST day, +1 after the close. This gives the same as-of visibility as the session date for every rebalance date that is a session (tested), so `attach_asof` needs no calendar.
- `quarter_facts(fin, sessions=None)` and `promoter_history(shp, sessions=None)`: new optional argument. `build_facts` and `build_ownership` pass the calendar sessions, so their `avail_date` is a session date.

Effect on stored numbers: a fact filed after 15:30 IST now appears one day later. Dates before the change are not rewritten anywhere; panels built earlier keep the old lookahead until rebuilt.

## 2. Truncated `symbol_isin_history` in `build_ownership`

**Defect.** `build_ownership` mapped insider symbols through `symbol_isin_history` alone. In `truth_2026-12-05.duckdb` the table starts 2024-07-01, so almost every insider trade failed the window test and `insider_net_3m` came back empty.

**Fix.** New `nse_symbol_windows(con)` and `symbol_windows(*maps)`: `symbol_isin_history` (NSE rows; the `exchange` filter only if the column exists) plus `nse_symbol_isin` when the snapshot holds it. One window per (symbol, ISIN): earliest first_date, latest last_date, largest `n_days`. `nse_symbol_isin` rows count `n_days` as their span when `src = 'observed'`; its `nse_listing` rows (a guessed 2019-01-01 to today window) get 0, so they fill gaps but never outrank an observed ISIN. Same fallback as `forward_fundamentals_store.load_insider`.

Behaviour change to note: the old query had no exchange filter; NSE rows only now (BSE codes are not NSE symbols).

### Root cause of the truncation (fixed in live `equity_intelligence.db` on 2026-12-08; frozen snapshot unchanged)

- **Historical state (6 Dec):** `equity_intelligence.db` `symbol_isin_history` NSE rows (`3,223`) all started on or after `2026-11-11` because `build_security_master.py` previously ran `DROP TABLE` and rebuilt strictly from on-disk bhavcopy zips (`nse_cm`, `nse_cm_isin`). `truth_2026-12-05.duckdb` copied that truncated table (`snapshot_research_tables.py`, `DIRECT`, `SELECT * FROM ei.symbol_isin_history`).
- **Live fix (8 Dec):** `build_security_master.py` now merges prior/seeded NSE runs (`mkt_nse_eq_daily`, `truth_2026-11-04.duckdb` seed, and on-disk zips) incrementally without double-counting, and live `equity_intelligence.db` `symbol_isin_history` was rebuilt (`4,782` NSE rows `2011-06-22..2026-12-04`, `5,359` BSE rows, `8,746` `security_master` ISINs, `PRAGMA quick_check=ok`).
- **Frozen snapshot & downstream status:** `build_truth_snapshot.py` builds `nse_symbol_isin` from `mkt_nse_eq_daily` and `daily_price_delivery` plus exchange listings (`2011` on). `truth_2026-12-05.duckdb` stays frozen with its pre-rebuild `symbol_isin_history` / `events` / `results_filings` / `results_key` tables, and `results_xbrl.db` `filings_isin` remains stale (`1,082` unresolved files) until `resolve_results_isin` runs prior to any new snapshot. Readers querying `symbol_isin_history` on `truth_2026-12-05.duckdb` still need the `nse_symbol_isin` fallback (`nse_symbol_windows`).

## Callers checked

| Caller | Uses | Status |
|---|---|---|
| `factor_weights.build_facts`, `build_ownership` | `quarter_facts`, `promoter_history` | updated: pass session calendar |
| `factor_weights.build_ownership` (called at two places in the file) | `symbol_isin_history` | uses `nse_symbol_windows` |
| `flow_signals.py:747` | `quarter_facts(pick_basis(raw))` | no calendar passed, so it takes the calendar-day +1 rule; `test_flow_signals.py` passes |
| `flow_signals.py:454, 541` | reads `symbol_isin_history` directly | **still truncated on this snapshot; not edited (not owned by this change)** |
| `factor_deep.py`, `factor_store91*.py`, `factor_rewards*.py`, `pilot/build_t1.py` | import `factor_weights` | tests pass; their snapshot results were not re-run |
| `forward_fundamentals_store.py`, `forward_backtest.py`, `forward_miss_audit.py` | own handling | not edited. `forward_fundamentals_store` may drop its pre-shift and own `load_insider` once it takes this version. |

## Verification

All with `REALITY_DATA_ROOT` set to an empty temp folder.

- `test_factor_weights_pit.py`: 12 passed (15:29 vs 15:31 IST for the helper, `promoter_history`, `quarter_facts`; Friday after close to Monday; Saturday, Sunday, holiday; calendar rule equals session rule; truncated history with and without `nse_symbol_isin`; `nse_listing` rows never outrank observed; after-close insider trade on the rebalance day not counted).
- Existing: `test_factor_weights.py`, `test_factor_deep.py`, `test_flow_signals.py` with the new file: 68 passed. `test_factor_rewards*.py`, `test_factor_store91*.py`: 44 passed.
- `python reality_engine/scripts/ssd_write_lint.py` on `factor_weights.py` and `test_factor_weights_pit.py`: `0 finding(s)`.
- No live store or snapshot was written. The snapshot and live SQLite were opened read-only to confirm the truncation (HDFCAMC: `symbol_isin_history` 2026-11-11 to 2026-12-04; `nse_symbol_isin` 2018-08-06 to 2026-10-23).
