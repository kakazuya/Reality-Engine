# Rebuild 2026-12 (W1): one rebuild for every audit finding

Owner: W1 orchestrator (9-15 Dec 2026). Contract: `tasks/OBJECTIVE.md` section 3 W1. Findings: `D:/RealityEngine/t3_wf08/db_audit/findings.csv` (34) plus F35-F39 in `DB_AUDIT_REPORT.md`. Log: `D:/RealityEngine/objective/W1_log.md`. Builds go in `D:/RealityEngine/rebuild_2026-12/<silo>_<date>/` by `docs/SSD_WRITE_PROTOCOL.md` section A.

## Method
1. Read-only tests first: `reality_engine/tests/data_audit/test_F<nn>_*.py` (harness `conftest.py`, opt-in with `W1_AUDIT=1`; `W1_SNAPSHOT`/`W1_PANEL` point it at the data under test). Each test fails on `truth_2026-12-08` / `t260_v5` and must pass on the rebuilt data.
2. Audit trail (`reality_engine/research/build_run.py`, T-274): a `build_run` table in every rebuilt store, `run_id` plus `src_doc`/`src_page` (or `src_row`) on every rebuilt row.
3. Silos (T-269 prices and corporate actions; T-270 fundamentals and reporting basis; T-271 holdings, insider and labels) then one assembly into `truth_<date>.duckdb` plus panel; T-272 scoped hygiene of the other stores.
4. Acceptance: every finding test passes; every `audit_*.py` re-runs clean; counts and spot values reconciled against 12-08 (section "Differences" below, filled in at the end); a checker on another model recomputes ten sampled values from raw source.

## Differences against truth_2026-12-08
(filled in when the rebuilt snapshot is assembled)
