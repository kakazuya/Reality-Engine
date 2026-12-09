# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-10 IST (Hydrogen)
History `docs/state_history/` (previous: `STATE_2026-12-06_1554.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: `agavaibh` = main (>=10 Jan 2027), PC helper, agents via T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (OneDrive/`C:/Users/agarw/Reality-Engine` stale). `D:` = subst `C:/RealityEngine_D`. MCPs: reality-data, code-tools.
- Factor work: T-211 `factor_rewards_monthly.py`; T-235 flow vetoes only (V1/V2); T-027 `trading_limits.py`; T-257 PIT veto lookup (`flow_signals.py`; H03 failed, `tasks/backtests/H03_report.md`); T-258 `strategy_runner.py` ledger `D:/RealityEngine/backtest_ledger/` (Mon-Fri 19:30 IST, `scheduled-task:5741ec2b`). T-262 4 books pass Prove, NOT promotable (2026 Live trails B5 19-23%). WF-02 logged 276 unlogged sweeps (`sweep_backfill.py`): then q `0.964`. Now (m=426, with H03, WF-05): q `1.000`, DSR `0.027-0.037`, 0 survivors. Defect (WF-05): `forward_fundamentals_store.py`/`info_speed.py` read only `nse_insider`, so `t262_*` lose `insider_net_to_mcap` from mid-2026.
- T-260 v3 store `D:/RealityEngine/t260_v3/`. T-261 v4 store `D:/RealityEngine/t260_v4/`: `value_mom_rank` IC `+0.106`, in-sample (features picked on Prove). Runner still reads v3. Detail `docs/research/T-260_forward_store.md`.
- Results gates: laptop r3h; fix loop `docs/FIX_LOOP.md`. 5 Dec: results, fund_raise PASS; AR r7 merged.
- Readers (T-234 r3): Kilo revoked (401); OpenRouter `:free` 50/day (`OPS_PAUSED.txt`); OpenCode Go one key works (8 Dec). read_gate: transcript BLOCKED; deck/AR/results pass.
- T-275 `factor_loop.py` (`FACTOR_LOOP.md`): T-289/291/292/293/295/304+clean-room merged; 180 W3 trials (`TRIAL_SYNTHESIS.md` #5): v1 W3-0115 (+30.2%/-14.2%), 16 D3/3-sleeve pass 5/5 (13-src 0169 +34.45%/-15.95%, MC150 0170, SC250 0171, W7 order-book 0180 +32.9%); -size 0/5; T-277 r5 running.

## Next action
1. T-242 swapped 6 Dec: `obs_results_fy27.db` <- r4, `obs_ar_fy27.db` <- r8 (0 broken); backups `*_before_r4/r8_2026-12-06.db`; reload 636/636 ok (`C:/RealityEngine/t242/load_2026-12-06/load.log`).
2. Factor studies first (5 Dec): map `.scratch/promotable-trading-strategy/`; later T-239, T-229. Ticket 01 merged/pushed: `truth_2026-12-08` + `t260_v5/` (12-05 frozen); WF-08 `mcp:3a43092e` running Prove only; data audit (40 findings) -> W1 rebuild approved; `5741ec2b` -> 12-08. Open: T-264 BSE div, 2 `INE477B` (`T-260_v2_upstream_fixes.md`).
3. T-255: `conftest.py` blocks SQLite writes to live stores; full-suite "no file changed" check not run, stays open. T-248/W6 SSD: 67 findings; PC 9%/83.1G.
4. 9 Dec: Ember free to 15 Dec. Objective (`tasks/OBJECTIVE.md`): W1 silos A-D + assembly script merged; real assembly next (`objective/W1_log.md`), W2 (`T-279..282`, `T-305` W4, `T-306` 13-source retrain merged; `D:/RealityEngine/forecaster/`, re-run on W1 snapshot pending), W3 (`factor_loop.py`, `strategy_check.py`, `strategy_cleanroom.py`, `insider_features.py`; `TRIAL_SYNTHESIS.md`), W4 (T-283..288, T-299..303 done), W5, W7 (`T-296` graph + `T-297` merged; `T-298` merged as honest fail, `ONTOLOGY_PROPAGATION.md`; Shivam decides).
5. Heartbeat restarts orchestrators on paid lanes by `harness_quota` budget, hand-over <15% 5h (10 Dec); `usage_report.py` for Shivam's 11 Dec Ember-orchestration review: `docs/HEARTBEAT_MANAGER.md`. W8 Colab `docs/COLAB.md`: AR notebooks merged (T-308); forecaster notebook building.

## Standing pointers
Telegram T-214/218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`. Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: from a worktree, `REALITY_DATA_ROOT` empty. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. No `isolation: worktree` on the linked PC.
