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
- **Frozen snapshot & downstream status:** `truth_2026-12-05.duckdb` stays frozen with its pre-rebuild `symbol_isin_history` / `events` / `results_filings` / `results_key`, and live `results_xbrl.db` `filings_isin` is still the old resolution. **Do NOT run `resolve_results_isin`, `run_eod_market.py` or a snapshot rebuild until the WF-01 company match below is merged and Shivam has picked an option in ticket 01.** The code before it would take the company link from 393 filings (50 companies). Readers of `symbol_isin_history` on the frozen file still need the `nse_symbol_isin` fallback (`nse_symbol_windows`).

## 3. WF-01: old and new ISINs are one company (8 Dec, tested on copies, not merged)

**Cause of the 393.** The resolver moves a filing to the ISIN valid on its date; `px_daily` holds only the ISINs that traded in it, and the research joins matched ISIN exactly.

**Rule.** Same company = same 7-character issuer code (the price layer's `entity_id`), never the symbol (`reality_engine/identity.py`).

**Where, and why both places.**
- Resolver (`resolve_results_isin.py`): stores the company's current ISIN, keeps the dated one in `isin_at_date`. Many readers match one ISIN. Against today's table this rewrites 174 ISINs inside the same company; storing the dated ISIN would rewrite 6,311.
- Snapshot (`snapshot_research_tables.py`): new `isin_entity` table; `events` rows from symbol / BSE-code sources carry the current ISIN. The resolver alone still loses 50 filings, because the price layer lacks the newest ISIN of some companies.
- Readers: `factor_weights.py`, `flow_signals.py`, `forward_backtest.py`, `info_speed.py` use `isin_entity_sql`; `query/planners/facts.py` and `compare.py` match any ISIN of the company. Without `isin_entity` (frozen files) the old join is used: this code on the frozen snapshot reproduces stored `t260_v4` with 0 cells different.
- Not changed: `pilot3/registry.py`, `forward_miss_audit.py`, `forward_ocf_check.py` still match exact ISIN. (`pilot/build_t1.py` events and `query/planners/event.py` were fixed after the 8 Dec check, below.)

**Measured** (before = frozen 12-05; after = this code on it, price layer unchanged). Reproduce with `reality_engine/scripts/verify_isin_match.py` (command in its docstring); saved output `D:/RealityEngine/reports/2026-12-08_wf01_isin_match/`.

| Filings, `period_end` 2016 on (110,547) | Result |
|---|---|
| Linked before / after | 109,101 / 110,268 |
| **Lost** | **0** (all years, 111,727 filings: also 0) |
| Gained | 1,167 filings, 74 companies (all years: 1,202, 84) |
| Against the old 1,088 / 72 | all 1,088 included; 79 more (32 had a stored ISIN with no price rows, 47 had none) |
| Of the 393 that a plain re-run would lose | 392 stay on their company; 1 is the move below |
| Still unlinked | 279: 184 have no ISIN from any rule, 95 belong to a company with no price rows |
| Moved to another company | 1 |

- **The move:** `INTEGRATED_FILING_INDAS_1573586_13112025050829_WEB.xml` (symbol SRPL, 2025-09-30) goes from `INE614Z` (Giriraj Civil Developers) to `INE008Z` (Shree Ram Proteins). The filing names Shree Ram Proteins and reports its paid-up capital 214,200,000 at face value 1; it carries Giriraj's ISIN by mistake.
- **New links whose filed ISIN names another issuer** (32 filings, typos; company names match): BLUEBLENDS 21, GBGLOBAL 9, TULSI 2. 49 gained filings have a blank filed ISIN and rest on symbol or code history alone (`new_links_by_company.csv`).
- **`events`** (3,469,188 rows, same count): 0 rows and 0 companies lost in any of the 14 kinds. Gains: circuit_hit 87,156 (to 239,857 linked), insider 51,730, deal_nse 50,145, board meetings 7,106, SAST 5,170, announcement 3,442, shareholding 3,114, results 1,202, BSE deals 242, annual report 87, deck 27, concall 10. Only move: the SRPL filing.
- **Panels:** `t260_v3` and `t260_v4` (2,307 companies, 99,284 rows each): no company or row missing, none has fewer filings, 31 have more, 14 go from none to some. Value-level rebuild is v4 code only (v3 was built by older code): 24,444 cells filled, **59 emptied on 19 companies**.

| Emptied cells | Why | Real loss? |
|---|---|---|
| 17, `fwd_pe_1y`, 15 companies | refit estimate of profit went from small positive to negative, so no P/E | no |
| 15, `fwd_*` and ranks, `INE752P` 2021-09-30, `INE221H` 2023-04-28 | refit estimate crossed the existing forward-valuation guard | no |
| 10, `equity` / `roe`, `INE754A` 2021 | the old value was 100x too big (annual report "Rs crore" for lakh); now rejected | no |
| 17, year-on-year, `pat_accel`, `est_pat_trend`, `INE619A` (Ruchi Soya) 2021-2022 | with earlier quarters now present, the existing unit-slip guard rejects its 2019-12 quarter (a large one-off profit that looks genuine) | **yes**; guard not changed |

The same guard now rejects 9 filings it accepted (or did not have) before and accepts 2 it rejected. Input values change (not just fill) on 4 companies. Estimates change on almost every row because the expanding-window fits get more training data, so rank-based results will not be identical.

**Not tested in the matching check.** `results_filings` / `results_key` were emulated by swapping `trading_isin`; `events` and `isin_entity` ran the real SQL. No real snapshot was built: Smart App Control blocked DuckDB's `sqlite_scanner` extension.

**Builds without that extension (later on 8 Dec, `db/duck_sqlite.py`, `docs/DB_BUILD_GUIDELINES.md` section 19).** Tested into a temporary file, now deleted, against `truth_2026-12-05`:
- **Price layer** (`build_truth_snapshot.py`): same schemas; `px_nse`, `px_bse` identical; `px_daily` 13,895,853 rows with the same keys. It differs in 1 price row and in the total-return factor of 5 companies (12,406 rows).
- **Cause: ties the existing SQL breaks at random**, not the new reader. `INE729D` 2025-08-04: the share and its rights entitlement have equal turnover (this also removes a 0.2 / 5.0 pair of inferred factors the frozen file has). 22 company-days have two NSE dividends of different amounts and only one is counted. 33 SME corporate actions got another ISIN serial of the same company. Fixed afterwards, see below.
- **Research tables** (`snapshot_research_tables.py`, all but `ar_facts`, `results_facts`, `results_key`, `deck_facts`): same column types; row counts equal except `security_master` and `symbol_isin_history` (live master rebuilt since) and the new `isin_entity`; `bse_ann`, `corporate_actions`, `nse_insider`, `cc_docs`, `ar_docs`, `deck_pages` rows all found in the frozen file; no count or time-parse failure.
- **Not tested:** the four largest tables (declared types of three match the frozen ones), the `fts` item index (blocked too; skipped), `build_flow_snapshot.py` end to end, and the extension path (cannot load here).
- `reality_engine/tests/test_duck_sqlite.py` passes. A wider run of 565 tests had 9 failures: 8 also fail on `main` at `383f9bd6`, and the 9th (`test_hp_worker`, a module-name clash) fails only in the combined run, with or without the new test file.

### After the failed check of 8 Dec (verify thread `...62ddf1b63`)

- **Event timeline (blocking).** `events` rows now carry the current ISIN while `query/planners/event.py` still asked for one exact ISIN (BAJFINANCE `INE296A01024`, announcements Jul 2024 to May 2025: 127 rows before, 0 after). It now matches the issuer (`isin_bounds`) for both `events` and `event_day0`. `pilot/build_t1.py` `build_events` does the same, and keys its returns, insider and deal flows by company. Two tests in `test_isin_company_match.py`. The price window of `event.py` still matches one ISIN, as before this branch.
- **Company master lags.** For 21 issuers the newest traded ISIN is not in `master_companies` yet. A resolver run puts their filings on the newest ISIN (the checker counted 49 filings, INTERARCH and VGL, leaving a master-listed ISIN), so a reader joining filings to `master_companies` by exact ISIN misses them. Not changed here: it is a master refresh.
- **Random picks (Shivam, 8 Dec: fix them).** Rules in `docs/DB_BUILD_GUIDELINES.md` section 20. Frozen 12-05 had 2 company-days of equal turnover (share against rights entitlement), 19 company-days with two NSE dividend amounts, and 301 company-days on which an entitlement line stood for a traded share.

### Real snapshot `truth_2026-12-08.duckdb` (built 8 Dec 22:22-23:02 IST; frozen 12-05 untouched)

- Resolver first, on the live store: 1,082 filings gain a company, 174 change ISIN inside it, 1 moves (SRPL), 0 lose. Old table: `D:/RealityEngine/backups/filings_isin_before_2026-12-08.db`.
- Build: 2,423 s, 88.3 GB written by the process (estimate was 60-70), 41 research tables with no count or time-parse failure, `ar_facts` item index skipped, `dk.pages.doc_id` copied as text, no old snapshot removed.
- The first file ranked ISIN security type `01` above all others and moved 2,205 days of HDFC, SRTRANSFIN, RHFL and one more to BSE. Found in the comparison; repaired with `derive_prices` + `add_isin_entity` (4.7 GB, 181 s) before the file was offered to readers.
- Against 12-05 after the repair: `px_daily` 13,895,736 rows (117 entitlement-only days gone, 1 company with them, 0 duplicate keys); 301 closes changed, all former entitlement lines; whole-market adjusted day moves beyond 0.6/1.7x fall 2,067 -> 1,868 and none is new on a touched company; 128 inferred factors gone, 0 added; recorded split, bonus and rights factors unchanged; 20 dividend company-days changed; total-return factor differs on 15 companies, price factor on 68.
- Links: 0 filings lose their company, 1 moves (SRPL); no event kind loses a company; filings with an ISIN 110,457 -> 111,539.
- Label only: 1,265 GPIL days carry `INE177H01039` where 12-05 has `INE177H01021` (two windows in the symbol map start on 2021-10-27); price and turnover identical.
- `security_master` and `symbol_isin_history` are larger because the live master was rebuilt after 12-05. BSE announcements end 16 Nov.

### Panel and veto file on the new data: `D:/RealityEngine/t260_v5/` (8 Dec; v3 and v4 untouched)

```
python -m reality_engine.research.forward_fundamentals_store --snapshot <truth_2026-12-08.duckdb> --out D:/RealityEngine/t260_v5 --v1-dir D:/RealityEngine/t260 --v2-dir D:/RealityEngine/t260_v2 --v3-dir D:/RealityEngine/t260_v3 --workers 4
python -m reality_engine.research.bse_reg30_vetoes --snapshot <truth_2026-12-08.duckdb> --panel D:/RealityEngine/t260_v5/forward_panel.parquet --out D:/RealityEngine/t260_v5
```

Against `t260_v4`: 99,284 rows and 2,307 companies in both, 24,466 cells filled and 59 emptied (the 24,444 above came from the earlier emulation on the 12-05 price layer). Veto totals unchanged against `t260_v3`. Newly linked filings switch 7 companies between consolidated and standalone accounts (`factor_weights.py` picks the basis; JB Chemicals revenue is now standalone, about 7% lower). **Check 4 (8 Dec): PASS** (verify thread `...d9c6a6d6`).

**Known wrong or missing in the new data (found by check 4, not fixed):**
- `INE477B` (Dhunseri Ventures): the exchange feed carries another company's dividend, now added: 2017-07-28 shows 10 (should be 2), 2025-08-01 shows 6 (should be 5).
- An interim and a final dividend of the same amount on one day count once (4 cases found).
- No BSE dividend amount is ever parsed (`build_truth_snapshot.py` `parse_action`): 785 of 3,036 dividend payers have no amount, so their total returns omit dividends. Same in 12-05. Cause (9 Dec): BSE writes `Dividend - Rs. - 3.5000` and the amount pattern does not skip the second dash; 0 of 26,977 raw BSE dividend rows parse. Open as T-264.
- `truth_report.source_db` of 12-08 names a database path that does not exist (the build was launched from the worktree); the build log shows it read the main checkout's store.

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
- Sections 1-2: no live store or snapshot was written. The snapshot and live SQLite were opened read-only to confirm the truncation (HDFCAMC: `symbol_isin_history` 2026-11-11 to 2026-12-04; `nse_symbol_isin` 2018-08-06 to 2026-10-23).
