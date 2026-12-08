# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-08 IST (Claude, WF-01)
History `docs/state_history/` (previous: `STATE_2026-12-06_1554.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: `agavaibh` = main (>=10 Jan 2027), PC helper, agents via T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (other clones stale). `D:` = subst `C:/RealityEngine_D`. MCPs reality-data, code-tools.
- PC T-242 outputs: `C:/RealityEngine/t242/` (e2e passed).
- Factor work: T-211 `factor_rewards_monthly.py`; T-235 flow vetoes only (V1/V2); T-027 `trading_limits.py`; T-257 PIT veto lookup (`flow_signals.py`; H03 failed, `tasks/backtests/H03_report.md`); T-258 `strategy_runner.py` ledger `D:/RealityEngine/backtest_ledger/` (Mon-Fri 19:30 IST, `scheduled-task:5741ec2b`). T-262 4 books pass Prove, NOT promotable (2026 Live trails B5 19-23%). WF-02 logged 276 unlogged sweeps (`sweep_backfill.py`): q `0.964`, DSR `0.035-0.047`, 0 survivors; m=310 after H03.
- T-260 v3 store `D:/RealityEngine/t260_v3/`: Rev `0.113` vs naive `0.130`, OCF `0.483` vs `0.505`; `fwd_pe_1y` IC `-0.0833` (expected sign). T-261 v4 store `D:/RealityEngine/t260_v4/`: PAT MdAPE `0.339`->`0.315` (no-change `0.292`); `value_mom_rank` IC `+0.106`, in-sample (features picked on Prove). Runner still reads v3. Detail `docs/research/T-260_forward_store.md`.
- T-263: code map `docs/DEVELOPER_GUIDE.md` §0.
- Results gates: laptop r3h governs (487-page selector not re-run). Tx statements r3-r9c on main; no reparse. Fix loop `docs/FIX_LOOP.md`.
- 5 Dec: results ckpt6, fund_raise PASS; AR ckpt6 FAIL (r7 merged).
- Readers (T-234 r3): Kilo revoked (401); OpenRouter `:free` 50/day only (`OPS_PAUSED.txt`). OpenCode Go: one key works (8 Dec, Shivam confirms); 5 Dec "Go lapsed" is stale; readers not re-tested on it. read_gate: transcript BLOCKED; deck/AR/results pass.

## Next action
1. T-242 swapped 6 Dec 00:02: `obs_results_fy27.db` <- r4 (ATALREAL p13 126/43), `obs_ar_fy27.db` <- r8 (105 right, 0 broken); backups `*_before_r4/r8_2026-12-06.db`. Reload 636/636 ok (`C:/RealityEngine/t242/load_2026-12-06/load.log`). Pilot stores (u8) still need `_before_` copies + load.
2. Factor studies first (Shivam 5 Dec): Wayfinder map `.scratch/promotable-trading-strategy/`; later T-239, T-229. **Ticket 01: Shivam approved option A 8 Dec ("go ahead"). Next: independent check of `t3/wf-01-isin-match`, merge (compare main's 4 uncommitted maker files with `7fb88e63` first), resolver, new snapshot, `t260_v5`. Until merged: NO `resolve_results_isin`, `run_eod_market.py`, snapshot build.** `db/duck_sqlite.py` builds with Smart App Control on. 12-05 is on Drive. `docs/research/T-260_v2_upstream_fixes.md` §3.
3. T-255 open: `conftest.py` blocks live-store writes; full-suite "no file changed" check not run. Telegram fetching on PC. T-248 SSD: 67 legacy findings.
4. Freehand and WSL removed 8 Dec: `docs/research/freehand_vs_opencode_2026-12-08.md`. Only Go key `_2` answers. Wayfinder skills (mattpocock `b2fb441`, `~/.claude/skills`): `.scratch/` tracker, push nothing.
5. Heartbeat (8 Dec) assigns, verifies, merges+pushes first-pass PASS; Claude first until 9 Dec 03:45 IST: `docs/HEARTBEAT_MANAGER.md`. WF-02, 04 merged; 05 waits for Shivam.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Machines: `machines/VAIBHAV_LAPTOP.md` (main), `machines/PERFECT_MACHINE.md` (helper). Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: from a worktree, `REALITY_DATA_ROOT` empty. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. PC workers: no `isolation: worktree` on the linked PC.
