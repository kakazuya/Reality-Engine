# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-08 IST (Claude, agavaibh, WF-05)
History `docs/state_history/` (previous: `STATE_2026-12-06_1554.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: `agavaibh` = main (>=10 Jan 2027), PC helper, agents via T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (OneDrive/`C:/Users/agarw/Reality-Engine` stale). `D:` = subst `C:/RealityEngine_D`. MCPs: reality-data, code-tools.
- PC T-242 outputs in `C:/RealityEngine/t242/`.
- Factor work: T-211 `factor_rewards_monthly.py`; T-235 flow vetoes only (V1/V2); T-027 `trading_limits.py`; T-257 PIT veto lookup (`flow_signals.py`; H03 failed, `tasks/backtests/H03_report.md`); T-258 `strategy_runner.py` ledger `D:/RealityEngine/backtest_ledger/` (Mon-Fri 19:30 IST, `scheduled-task:5741ec2b`). T-262 4 books pass Prove, NOT promotable (2026 Live trails B5 19-23%). WF-02 logged 276 unlogged sweeps (`sweep_backfill.py`): then q `0.964`. Now (m=426, with H03, WF-05): q `1.000`, DSR `0.027-0.037`, 0 survivors. Defect (WF-05): `forward_fundamentals_store.py`, `info_speed.py` read only `nse_insider` (ends 2 May 2026), not NSE's XBRL tables `nse_pit_*`, so `t262_*` lose `insider_net_to_mcap` from mid-2026.
- T-260 v3 store `D:/RealityEngine/t260_v3/`. T-261 v4 store `D:/RealityEngine/t260_v4/`: `value_mom_rank` IC `+0.106`, in-sample (features picked on Prove). Runner still reads v3. Detail `docs/research/T-260_forward_store.md`.
- T-263: docs match code (`docs/DEVELOPER_GUIDE.md` section 0).
- Results gates: laptop r3h governs (487-page selector not re-run). Tx statements r3-r9c on main; no reparse. Fix loop `docs/FIX_LOOP.md`.
- 5 Dec grades: results, fund_raise PASS; AR ckpt6 FAIL, r7 merged.
- Readers (T-234 r3): Kilo revoked (401); OpenRouter `:free` 50/day only (`OPS_PAUSED.txt`). OpenCode Go: one key works (8 Dec, Shivam confirms; 5 Dec "lapsed (403)" stale); reader scripts not re-tested on it. read_gate: transcript BLOCKED; deck/AR/results pass.

## Next action
1. T-242 swapped 6 Dec 00:02: `obs_results_fy27.db` <- r4 (ATALREAL p13 126/43), `obs_ar_fy27.db` <- r8 (105 right, 0 broken); backups `*_before_r4/r8_2026-12-06.db`. Reload 636/636 ok (`C:/RealityEngine/t242/load_2026-12-06/load.log`). Pilot stores (u8) still need `_before_` copies + load.
2. Factor studies first (Shivam 5 Dec): Wayfinder map `.scratch/promotable-trading-strategy/`; later T-239, T-229. **Ticket 01 (failed 2nd check): do NOT run `resolve_results_isin`, `run_eod_market.py` or a snapshot rebuild: 393 filings (50 companies) would lose their company mapping.** Code uncommitted.
3. T-255: `conftest.py` blocks SQLite writes to live stores; full-suite "no file changed" check not run, stays open. Telegram fetching on PC. T-248 SSD: 67 legacy findings.
4. Freehand removed (`docs/research/freehand_vs_opencode_2026-12-08.md`). Wayfinder skills in `~/.claude/skills`: local `.scratch/` tracker, push nothing.
5. Heartbeat (8 Dec) assigns, verifies, merges+pushes first-pass PASS; Claude first until 9 Dec 03:45 IST: `docs/HEARTBEAT_MANAGER.md`. WF-02, 04 merged; 01 waits for Shivam. WF-05 (Shivam 8 Dec: third fix+check, its tests count in m). Table fixed, tests in ledger, on `t3/wf-05-v4-infospeed-audit`. Next: third check.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Machines: `machines/VAIBHAV_LAPTOP.md` (main), `machines/PERFECT_MACHINE.md` (helper). Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: from a worktree, `REALITY_DATA_ROOT` empty. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. No `isolation: worktree` on the linked PC.
