# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-06 00:10 IST (Claude, agavaibh, T-242/T-234)
History `docs/state_history/` (previous: `STATE_2026-12-05_1615.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: laptop `agavaibh` is main until at least 10 Jan 2027, PC helper, agents only through T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (T3 "Reality-Engine (laptop main)"); OneDrive and `C:/Users/agarw/Reality-Engine` clones are stale (hook prints WRONG CHECKOUT). D: = subst `C:/RealityEngine_D`. MCPs: reality-data, code-tools.
- End-to-end check 5 Dec 19:00 passed (`machines/VAIBHAV_LAPTOP.md`): junctions, D:, Python, gh, rclone, reality-data, git hooks. PC's final T-242 outputs copied to `C:/RealityEngine/t242/` (`ar_full.db`, `results_r3.db`, REPORTs), quick_check ok.
- Factor work merged 5 Dec: T-211 `research/factor_rewards_monthly.py` (month-end sections 10-30, 11-30 on `truth_2026-12-05`; `docs/research/FACTOR_REWARDS_MONTHLY.md`); T-235 capital flow r3: vetoes only (V1 bad quarter, V2 after volume spike), no long trigger; H03 book run = T-257 (`tasks/backtests/H03_flow_veto_preregistration.md`); T-027 `processing/trading_limits.py` (FRAMEWORK 2-5), strategy runner = T-258.
- Results gates: laptop r3h governs; merged code not yet regressed on the 487-page selector. Tx statements r3-r9c on main; no reparse yet.
- T-233 fast fix loop: 1,675 golden lines; `regress --baseline` gates only lines the baseline held right (`docs/FIX_LOOP.md`).
- Grades 5 Dec: results ckpt6 PASS 47/10/3/0; AR ckpt6 FAIL 40/8/10/2 -> r7 merged to main 5 Dec (scoped gate pass 0 newly broken; 356 tests); fund_raise PASS -> `VERIFIED_KINDS` = order_win + fund_raise.
- Readers (T-234 r3 merged 5 Dec, `D:/RealityEngine/t234/r3c/results.md`): Kilo keys revoked (401), Go sub lapsed (403); only OpenRouter `:free` (free tier, 50 req/day); Nemotron VL golden RIGHT 8/13 vs hy4 13/13. `OPS_PAUSED.txt` set. read_gate: transcript BLOCKED; deck, AR, results pass.

## Next action
1. T-242 swapped 6 Dec 00:02 on the laptop: `obs_results_fy27.db` <- results r4 full (regress: only disputed r5#31/#33; ATALREAL p13 back to 126/43) and `obs_ar_fy27.db` <- AR r8 full (regress pass, 105 right, 0 newly broken); backups `*_before_r4_2026-12-06.db`, `*_before_r8_2026-12-06.db`; exit 2 = expected unproven-upgrade stop. Reload done 00:23: 636/636 symbols into tg_build stores, 0 failed (`C:/RealityEngine/t242/load_2026-12-06/load.log`). Pilot stores (e.g. u8) not reloaded and are served first for their symbols: need `_before_` copies + load.
2. Factor studies first (Shivam 5 Dec). T-259 info speed r1 done (`docs/research/T-259_info_speed.md`, `C:/RealityEngine/t259/r1_2026-12-05/`): results priced slowly on good news (Q5-Q1 3.1% day 0 -> 8.3% day 60), order wins at once, promoter buys/sells and SAST buys drift; next: tradable cut points + idea cards to T-258, order-win size from T-231. Then T-239, T-229, T-257.
3. T-255 (tests write live DB) before tests in the main checkout. Telegram fetching runs on the PC.
4. T-248 SSD: 67 legacy findings, worst first.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Machines: `machines/VAIBHAV_LAPTOP.md` (main), `machines/PERFECT_MACHINE.md` (helper). Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: until T-255, only from a worktree with `REALITY_DATA_ROOT` set to an empty folder. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (use sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. PC workers: no `isolation: worktree` on the linked PC.
