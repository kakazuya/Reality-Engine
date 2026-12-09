# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-09 IST (Muse)
History `docs/state_history/` (previous: `STATE_2026-12-06_1554.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: `agavaibh` = main (>=10 Jan 2027), PC helper, agents via T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (OneDrive/`C:/Users/agarw/Reality-Engine` stale). `D:` = subst `C:/RealityEngine_D`. MCPs: reality-data, code-tools.
- PC T-242 outputs in `C:/RealityEngine/t242/`.
- Factor work: T-211 `factor_rewards_monthly.py`; T-235 flow vetoes only (V1/V2); T-027 `trading_limits.py`; T-257 PIT veto lookup (`flow_signals.py`; H03 failed, `tasks/backtests/H03_report.md`); T-258 `strategy_runner.py` ledger `D:/RealityEngine/backtest_ledger/` (Mon-Fri 19:30 IST, `scheduled-task:5741ec2b`). T-262 4 books pass Prove, NOT promotable (2026 Live trails B5 19-23%). WF-02 logged 276 unlogged sweeps (`sweep_backfill.py`): then q `0.964`. Now (m=426, with H03, WF-05): q `1.000`, DSR `0.027-0.037`, 0 survivors. Defect (WF-05): `forward_fundamentals_store.py`/`info_speed.py` read only `nse_insider`, so `t262_*` lose `insider_net_to_mcap` from mid-2026.
- T-260 v3 store `D:/RealityEngine/t260_v3/`. T-261 v4 store `D:/RealityEngine/t260_v4/`: `value_mom_rank` IC `+0.106`, in-sample (features picked on Prove). Runner still reads v3. Detail `docs/research/T-260_forward_store.md`.
- Results gates: laptop r3h governs; fix loop `docs/FIX_LOOP.md`. 5 Dec grades: results, fund_raise PASS; AR r7 merged.
- Readers (T-234 r3): Kilo revoked (401); OpenRouter `:free` 50/day (`OPS_PAUSED.txt`); OpenCode Go one key works (8 Dec). read_gate: transcript BLOCKED; deck/AR/results pass.
- T-275 trial engine (`docs/research/FACTOR_LOOP.md`); demos beat 0/5. Fix round 1 (9 Dec): future columns refused as signals, sale-date tax, ADV 15 sessions, placebo basis set; re-runs temp ledger only.

## Next action
1. T-242 swapped 6 Dec 00:02: `obs_results_fy27.db` <- r4 (ATALREAL p13 126/43), `obs_ar_fy27.db` <- r8 (105 right, 0 broken); backups `*_before_r4/r8_2026-12-06.db`. Reload 636/636 ok (`C:/RealityEngine/t242/load_2026-12-06/load.log`). Pilot stores (u8) still need `_before_` copies + load.
2. Factor studies first (5 Dec): map `.scratch/promotable-trading-strategy/`; later T-239, T-229. **Ticket 01 merged 8 Dec (check 4 PASS), pushed 9 Dec: new data `truth_2026-12-08` + `D:/RealityEngine/t260_v5/`; 12-05 frozen. WF-08 `mcp:3a43092e` told to run (Prove only). 9 Dec: data audit done (40 findings, `D:/RealityEngine/t3_wf08/db_audit/`); rebuild approved (W1). Task `5741ec2b` moves to 12-08. Open: BSE dividend amounts unparsed (T-264), 2 wrong `INE477B` dividends (`docs/research/T-260_v2_upstream_fixes.md`).**
3. T-255: `conftest.py` blocks live-store writes; full-suite check not run. T-248 SSD: 67 legacy findings.
4. 9 Dec: workers on free Muse Ember (`opencode/muse-ember-1.1-free`) until 15 Dec, no DeepSeek; Claude may merge+push. Week objective set 9 Dec (`tasks/OBJECTIVE.md`, FRAMEWORK 9 Dec amendments): W1 rebuild (34 findings, silos), W2 growth forecaster, W3 factor loop with post-mortems, W4 dated sources, W5 books; orchestrators started 9 Dec.
5. Heartbeat (8 Dec) assigns/verifies/merges first-pass PASS; Claude first until 11 Dec 23:30 IST (`docs/HEARTBEAT_MANAGER.md`). WF-02, 04, 05 merged. WF-08 books: `t3/wf-08-candidate-books`.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: from a worktree, `REALITY_DATA_ROOT` empty. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. No `isolation: worktree` on the linked PC.
