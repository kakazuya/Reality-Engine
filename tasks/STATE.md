# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-10 IST (Hydrogen)
History `docs/state_history/` (previous: `STATE_2026-12-06_1554.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: `agavaibh` = main (>=10 Jan 2027), PC helper, agents via T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (OneDrive/`C:/Users/agarw/Reality-Engine` stale). `D:` = subst `C:/RealityEngine_D`. MCPs: reality-data, code-tools.
- Factor work: T-211 `factor_rewards_monthly.py`; T-235 flow vetoes only (V1/V2); T-027 `trading_limits.py`; T-257 PIT veto lookup (`flow_signals.py`; H03 failed, `tasks/backtests/H03_report.md`); T-258 `strategy_runner.py` ledger `D:/RealityEngine/backtest_ledger/` (Mon-Fri 19:30 IST, `scheduled-task:5741ec2b`). T-262 4 books pass Prove, NOT promotable (2026 Live trails B5 19-23%). WF-02 logged 276 unlogged sweeps (`sweep_backfill.py`): then q `0.964`. Now (m=426, with H03, WF-05): q `1.000`, DSR `0.027-0.037`, 0 survivors. Defect (WF-05): `forward_fundamentals_store.py`/`info_speed.py` read only `nse_insider`, so `t262_*` lose `insider_net_to_mcap` from mid-2026.
- T-260 v3 store `D:/RealityEngine/t260_v3/`. T-261 v4 store `D:/RealityEngine/t260_v4/`: `value_mom_rank` IC `+0.106`, in-sample (features picked on Prove). Runner still reads v3. Detail `docs/research/T-260_forward_store.md`.
- Results gates: laptop r3h; fix loop `docs/FIX_LOOP.md`. 5 Dec: results, fund_raise PASS; AR r7 merged.
- Readers (T-234 r3): Kilo revoked (401); OpenRouter `:free` 50/day (`OPS_PAUSED.txt`); OpenCode Go one key works (8 Dec). read_gate: transcript BLOCKED; deck/AR/results pass.
- T-275 `factor_loop.py` (`FACTOR_LOOP.md`): T-289/291/292/293/295/304+clean-room merged; 206 trials. v1 LOCKED on `truth_2026-12-11` (`w3/locks/v1.json`, prove +29.9%/-14.2% 5/5); blind 2026 W3-0206 -9.9%, 0/5: FAILED; v2 from 2021-25 only (gate re-entry, `corr_skip`, composite gate, event sleeve merged).
- T-314 annual forecaster variant (branch `t3/annual-forecaster-variant`, not merged): `reality_engine/research/annual_forecaster.py` + tests, outputs `D:/RealityEngine/forecaster/annual_2026-12-11/` (panel 419,747 rows 2015-12..2025-12, 5,738 entities incl. 812 delisted; fit_log 0 leak rows). Validation 2021-25 in `docs/research/GROWTH_FORECASTER.md` "Annual variant (T-314)": beats naive 8/8 cells; rev IC loss vs quarterly score on same annual target -0.104/-0.187. 2016-2020 coverage is survivor-only today (W4 quarterly, delisted target cov 0.000 in 2016-19); re-run with `--ar-store` when T-313 lands.

## Next action
1. T-242 swapped 6 Dec: `obs_results_fy27.db` <- r4, `obs_ar_fy27.db` <- r8 (0 broken); backups `*_before_r4/r8_2026-12-06.db`; reload 636/636 ok.
2. Factor studies first (5 Dec): map `.scratch/promotable-trading-strategy/`; later T-239, T-229. Ticket 01 merged/pushed: `truth_2026-12-08` + `t260_v5/` (12-05 frozen); WF-08 `mcp:3a43092e` running Prove only; data audit (40 findings) -> W1 rebuild approved; `5741ec2b` -> 12-08. Open: T-264 BSE div, 2 `INE477B`.
3. T-255: `conftest.py` blocks SQLite writes to live stores; full-suite check not run, open. T-248/W6 SSD: 67 findings; PC 9%/83.1G.
4. 9 Dec: Ember free to 15 Dec. Objective (`tasks/OBJECTIVE.md`): W1 rebuilt (`truth_2026-12-11`: F20 catch-up + BSE insider, 46/46; `checks/F20_catchup.md`); deck reader: failed readers' facts not-final + snapshot-excluded; re-read with mimo-v2.6-flash-free@zen (T-307), W2 (`T-279..282`, `T-305`, `T-306` merged; `T-310` re-run PASS 12/12; `T-311` stable score merged), W3 (`factor_loop.py`, `strategy_check.py`, `strategy_cleanroom.py`, `insider_features.py`; `TRIAL_SYNTHESIS.md`), W4 (T-283..288, T-299..303), W5, W7 (`T-296..298` merged; `ONTOLOGY_PROPAGATION.md`).
5. Heartbeat restarts orchestrators on paid lanes by `harness_quota` (`neo_claude` 50%), hand-over <15% 5h (10 Dec); `usage_report.py` (`docs/HEARTBEAT_MANAGER.md`). W8 Colab `docs/COLAB.md`: AR+forecaster merged (`T-308`, `T-309` pin `911be8e3`); notebook on rebuilt inputs (`T-310`, fixes `T-312`); T-313 AR vLLM extraction (grade-gated bulk).

## Standing pointers
Telegram T-214/218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`. Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: from a worktree, `REALITY_DATA_ROOT` empty. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. No `isolation: worktree` on the linked PC.
