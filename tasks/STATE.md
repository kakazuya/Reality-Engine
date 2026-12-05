# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-05 19:10 IST (Claude, agavaibh, T-253)
History `docs/state_history/` (previous: `STATE_2026-12-05_1615.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: laptop `agavaibh` is main until at least 10 Jan 2027, PC helper, agents only through T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (T3 "Reality-Engine (laptop main)"); OneDrive and `C:/Users/agarw/Reality-Engine` clones are stale (hook prints WRONG CHECKOUT). D: = subst `C:/RealityEngine_D`. MCPs: reality-data, code-tools.
- End-to-end check 5 Dec 19:00 passed (`machines/VAIBHAV_LAPTOP.md`): junctions, D:, Python, gh, rclone, reality-data, git hooks. PC's final T-242 outputs copied to `C:/RealityEngine/t242/` (`ar_full.db`, `results_r3.db`, REPORTs), quick_check ok.
- Factor work merged 5 Dec: T-211 `research/factor_rewards_monthly.py` (month-end sections 10-30, 11-30 on `truth_2026-12-05`; `docs/research/FACTOR_REWARDS_MONTHLY.md`); T-235 capital flow r3: vetoes only (V1 bad quarter, V2 after volume spike), no long trigger; H03 book run = T-257 (`tasks/backtests/H03_flow_veto_preregistration.md`); T-027 `processing/trading_limits.py` (FRAMEWORK 2-5), strategy runner = T-258.
- Results gates: laptop r3h governs; merged code not yet regressed on the 487-page selector. Tx statements r3-r9c on main; no reparse yet.
- T-233 fast fix loop: 1,675 golden lines; `regress --baseline` gates only lines the baseline held right (`docs/FIX_LOOP.md`).
- Grades 5 Dec: results ckpt6 PASS 47/10/3/0; AR ckpt6 FAIL 40/8/10/2 -> r7 merged to main 5 Dec (scoped gate pass 0 newly broken; 356 tests); fund_raise PASS -> `VERIFIED_KINDS` = order_win + fund_raise.
- Readers: Go HY4 Flash not free; reading uses Kilo free models that passed the bake-off; both Kilo keys hit the free limit 5 Dec. `OPS_PAUSED.txt` set. read_gate: transcript BLOCKED; deck, AR, results pass.

## Next action
1. Switchover tail done 5 Dec: PC rclone servers stopped, key bundle gone, main pushed. T-255 (tests write live DB) before any test run in the main checkout. Telegram fetching runs on the PC (Shivam 5 Dec).
2. Results: scoped r3 gate pass 97 right / 2 disputed (r5#31, #33) -> swap + load_symbols on the LAPTOP from `C:/RealityEngine/t242/results_swap_2026-12-05/results_r3.db`. AR full r2: not swap-ready, 8 newly broken (`full_recheck_r2_2026-12-05/REPORT.md`) -> fix -> regress. Transcript full reparse -> fresh grade.
3. Events: ultra-550b free read 672/673 (81/90 RIGHT); D2 rerun no signal (`docs/research/T-229_factor_store91.md` 11.5). Next: trial 3 (T-239).
4. Golden drift: re-grade or re-key `broken_before` lines. T-254 (fill printed gaps from script_cell) is Shivam's call.
5. T-248 SSD: 67 legacy findings, worst first; MSI cleanup after Shivam's OK.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Machines: `machines/VAIBHAV_LAPTOP.md` (main), `machines/PERFECT_MACHINE.md` (helper). Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: until T-255, only from a worktree with `REALITY_DATA_ROOT` set to an empty folder. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (use sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. PC workers: no `isolation: worktree` on the linked PC.
