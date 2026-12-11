# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-11 12:50 IST (Claude)
History `docs/state_history/` (previous: `STATE_2026-12-06_1554.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: `agavaibh` = main (>=10 Jan 2027), PC helper, agents via T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (OneDrive/`C:/Users/agarw/Reality-Engine` stale). `D:` = subst `C:/RealityEngine_D`. MCPs: reality-data, code-tools.
- Factor work: T-211 `factor_rewards_monthly.py`; T-235 flow vetoes only (V1/V2); T-027 `trading_limits.py`; T-257 PIT veto lookup (`flow_signals.py`; H03 failed, `tasks/backtests/H03_report.md`); T-258 `strategy_runner.py` ledger `D:/RealityEngine/backtest_ledger/` (Mon-Fri 19:30 IST, `scheduled-task:5741ec2b`). T-262 4 books pass Prove, NOT promotable (2026 Live trails B5 19-23%). WF-02 logged 276 unlogged sweeps (`sweep_backfill.py`): then q `0.964`. Ledger 11 Dec: 816 trials, 701 books, 0 survivors. Defect (WF-05): `forward_fundamentals_store.py`/`info_speed.py` read only `nse_insider`, so `t262_*` lose `insider_net_to_mcap` from mid-2026.
- T-260 v3 store `D:/RealityEngine/t260_v3/`. T-261 v4 store `D:/RealityEngine/t260_v4/`: `value_mom_rank` IC `+0.106`, in-sample (features picked on Prove). Runner still reads v3. Detail `docs/research/T-260_forward_store.md`.
- Results gates: laptop r3h; fix loop `docs/FIX_LOOP.md`. Results, fund_raise PASS; AR r7 merged.
- Readers (T-234 r3): Kilo revoked (401); OpenRouter `:free` 50/day (`OPS_PAUSED.txt`); OpenCode Go one key works (8 Dec). read_gate: transcript BLOCKED; deck/AR/results pass.
- T-326 call Ember reader built on branch `t3/concall-ember-transcript-read` (unmerged): trial then non-author grade; bulk to 15 Dec only after pass. Contract `docs/CALL_EMBER_CONTRACT.md`.
- T-275 `factor_loop.py` (`FACTOR_LOOP.md`). Locks v1/v2a/v2b ALL failed blind 2026 (-9.9/-11.2/-5.8%, 0/5; `e9a7612f`); 2026 seen 3x. v1 fails 2016-20. Plan 12: check W1 price fixes in `truth_2026-12-12`, then rebuild features (handover `W3W5_log.md`).

## Next action
1. T-242 swapped 6 Dec: `obs_results_fy27.db` <- r4, `obs_ar_fy27.db` <- r8 (0 broken); backups `*_before_r4/r8_2026-12-06.db`; reload 636/636 ok.
2. Factor studies first (5 Dec): map `.scratch/promotable-trading-strategy/`; later T-239, T-229. Ticket 01 merged/pushed: `truth_2026-12-08` + `t260_v5/` (12-05 frozen); WF-08 `mcp:3a43092e` running Prove only; data audit (40 findings) -> W1 rebuild approved; `5741ec2b` -> 12-08. Open: T-264 BSE div, 2 `INE477B`.
3. T-255: `conftest.py` blocks SQLite writes to live stores; full-suite check not run, open. T-248/W6 SSD: 67 findings; PC 9%/83.1G.
4. Model pick in RULINGS (T-316). Objective (`tasks/OBJECTIVE.md`): W1: F40 prices, deck readers, ISIN map, 2010+ history merged; `truth_2026-12-12` released (defaults 12-11); W1 handover 11 Dec 03:24 in W1_log (AR bulk PID 26452, deck PID 13120), W2 (`T-279..282`, `T-305/306/314` merged; `T-310` PASS 12/12; `T-311` stable+smooth3), W3 (`factor_loop.py`, `strategy_check.py`, `strategy_cleanroom.py`, `insider_features.py`; `TRIAL_SYNTHESIS.md`), W4 (T-283..288, T-299..303), W5, W7 (`T-315`: round 3 `7c1afc37` unmerged, placebo irreproducible; W7_log HANDOVER).
5. Orchestration = Blueprint + Tripwire (`docs/ORG_TREE.md`, 11 Dec); heartbeat paused; status in ORG_TREE. fb01: repair prices first (Shivam 11 Dec): Neon spec, Ember repairs, then trials. W8 Colab `docs/COLAB.md`: AR+forecaster (`T-308`,`T-309` pin `911be8e3`); `T-310`,`T-312`; queue `colab/q`, OCR P2 running; T-313 atoms (`docs/AR_ATOM_CONTRACT.md`): Ember bulk (P0 first); L4 41c3f99d unchecked.

## Standing pointers
Telegram T-214/218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`. Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: from a worktree, `REALITY_DATA_ROOT` empty. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. No `isolation: worktree` on the linked PC.
