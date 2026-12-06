# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-07 IST (Claude, agavaibh, T-263)
History `docs/state_history/` (previous: `STATE_2026-12-05_1615.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: `agavaibh` = main (>=10 Jan 2027), PC helper, agents via T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (OneDrive/`C:/Users/agarw/Reality-Engine` stale). `D:` = subst `C:/RealityEngine_D`. MCPs: reality-data, code-tools.
- 5 Dec e2e check passed; PC T-242 outputs in `C:/RealityEngine/t242/`.
- Factor work 5 Dec: T-211 `factor_rewards_monthly.py`; T-235 flow r3 vetoes only (V1/V2), H03 = T-257; T-027 `trading_limits.py`. T-258 done 6 Dec (`strategy_runner.py`, `T-258_strategy_runner.md`, `forward_backtest.py` `breadth_gate`): 18-book ledger (`D:/RealityEngine/backtest_ledger/`, idempotent `--if-stale`); Mon-Fri 19:30 IST cron (`scheduled-task:5741ec2b`). `t258_breadth_pure_tech` Live `+4.63%`, `2.96%` DD (`0` kills), `t258_low_vol_quality` `8.07%` Prove DD.
- T-260 v3 + multicore done 6 Dec (`factor_weights.py`, `bse_reg30_vetoes.py`, `forward_*.py`, `D:/RealityEngine/t260_v3/`; `--workers 6` `352->197.6s`, `0.0` diff): Rev `0.113` beats naive `0.130`, OCF `0.483` beats naive `0.505`, `non_financial fwd_ocf_yield_1y` `+0.0890`, `fwd_pe_1y -0.0833`; Reg-30 gate (`8.99%`); 4/4 `V3` books survived `2026 Live` (`4.76-5.65%` DD, `+3.17%`), vs 10/10 v1/v2 killed (`v2_combo_tranche_stop` `8.06%` Prove DD).
- T-263 7 Dec: docs realigned to code at `c0a34a66` (`docs/DEVELOPER_GUIDE.md` §0): FTS5 = `intelligence_fts`; `search_docs` local dense = bge-small 384-d, Nemotron/Qwen 4096-d only via `seed_dense`; OCR caller `content_classifier.py`; `forward_backtest` default panel `t260/` vs runner `t260_v3/`. Code maps: `.ua/knowledge-graph.json` + Archify html (paths in `AGENTS.md`).
- Results gates: laptop r3h governs (merged code not yet regressed on 487-page selector). Tx statements r3-r9c on main; no reparse yet. T-233 fast fix loop: 1,675 golden lines (`docs/FIX_LOOP.md`).
- 5 Dec grades: results ckpt6 PASS 47/10/3/0; AR ckpt6 FAIL -> r7 merged (356 tests); fund_raise PASS (`VERIFIED_KINDS` = order_win + fund_raise).
- Readers (T-234 r3): Kilo revoked (401), Go lapsed (403); OpenRouter `:free` 50/day only (`OPS_PAUSED.txt`). read_gate: transcript BLOCKED; deck/AR/results pass.

## Next action
1. T-242 swapped 6 Dec 00:02: `obs_results_fy27.db` <- r4 (ATALREAL p13 126/43), `obs_ar_fy27.db` <- r8 (105 right, 0 broken); backups `*_before_r4/r8_2026-12-06.db`. Reload 636/636 ok (`C:/RealityEngine/t242/load_2026-12-06/load.log`). Pilot stores (u8) still need `_before_` copies + load.
2. Factor studies first (Shivam 5 Dec). T-259 info speed done; T-260 + T-258 continuous ledger running (`D:/RealityEngine/backtest_ledger/scoreboard.md`, daily 19:30 IST check) -> next: widen breadth threshold (`<0.55`) or tune causal drawdown brake in Prove `2021-2025` to clear `8.07% -> <=8%` DD & `B5` (`+12.02%`), optional T-260 v4 store anchor, and `build_security_master.py` live rebuild under SSD protocol. Then T-239, T-229, T-257.
3. T-255 done 7 Dec: `reality_engine/tests/conftest.py` autouse session guard redirects `REALITY_DATA_ROOT`/`REALITY_ENGINE_DATA_DIR` to a scratch dir at import and blocks `sqlite3.connect` writes into live roots (`reality_engine/data`, `D:\RealityEngine`); tests `reality_engine/tests/test_conftest_db_guard.py`, docs `docs/DEVELOPER_GUIDE.md` §2A "Test isolation". Main-checkout pytest runs are safe now. Telegram fetching on PC. T-248 SSD: 67 legacy findings.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Machines: `machines/VAIBHAV_LAPTOP.md` (main), `machines/PERFECT_MACHINE.md` (helper). Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: from a worktree; `reality_engine/tests/conftest.py` (T-255) redirects `REALITY_DATA_ROOT` to a scratch dir and blocks writes to live stores. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (use sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. PC workers: no `isolation: worktree` on the linked PC.
