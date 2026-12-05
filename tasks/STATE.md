# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-05 14:50 IST (Claude, agavaibh, T-253 pc/main merge)
History `docs/state_history/` (previous: laptop `STATE_2026-12-05_1313.md`, PC `STATE_2026-12-04_2012.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253 (5 Dec, one month): laptop `agavaibh` is main, PC helper, agents only through T3 Code. PC `main` (25 unpushed commits) merged into laptop `main`. Data copy from the PC in progress (manifest `C:/RealityEngine/move_2026-12-05/`).
- 5 Dec 14:55: dsh/agy/gemini worker plugins retired (merged; `.mcp.json` = reality-data + code-tools). `plugins/dsh-worker` stays on disk (data-gather runner imports it). Hooks installed. Owed: ops_gate rules, SSD budget for agavaibh, hy4 default reader, llm_go key choice.
- Results gates: the PC's and the laptop's r3h rounds are merged. The laptop r3h governs; the PC fixes kept are Fixed Assets, period headers and nearest-entity auditor scope (`docs/DEVELOPER_GUIDE.md`). The merged code has not been regressed on the 487-page selector yet.
- Tx statements r3-r9c on main (r9c from the PC: 15 right / 0 wrong on 4,548 real statements); no reparse yet.
- T-233 fast fix loop: 1,675 golden lines; `regress --baseline` gates only lines the baseline held right (`docs/FIX_LOOP.md`).
- Grades 5 Dec: results ckpt6 PASS 47/10/3/0; AR ckpt6 FAIL 40/8/10/2 -> r7; fund_raise fresh10 PASS -> `VERIFIED_KINDS` = order_win + fund_raise.
- T-226/T-227 done (script_cell on 91 stores, 1,873 agree / 0 disagree). Option 2 (fill printed gaps) is T-254, Shivam's call.
- PC, 4 Dec: T-249 beam-contributor defaults (`driver_claims.MODEL` still hy4). T-251/T-252 OpenVINO OCR: laptop 1,456 pages/h, PC DirectML 5,426/h. T-250 speech: turbo for English; Trelis + `processing/roman_hinglish.py` for Hindi.
- Readers: Go HY4 Flash is not free. Reading uses Kilo free models that passed the bake-off (5 Dec). DeepSeek jobs may start when needed. `OPS_PAUSED.txt` is still set. read_gate: transcript BLOCKED; deck, AR, results pass.
- Go key ruling (5 Dec): use whichever key answers. `reality_engine/llm_go.py` still takes key 2, then key 1 only if key 2 is unset; changing it waits for review.

## Next action
1. PC: full results recheck r2 (plus AR) finishes about 15:40 IST 5 Dec (`C:/RealityEngine/t242/full_recheck_r2_2026-12-05/`, copies only). After it, run the final-pass data copy to the laptop, check the manifest, then run T-253's accept (quick_check).
2. Regress the merged results gates against main's baseline on the 487-page selector. Then regress the r2 recheck -> swap -> load_symbols. Then AR r7 for the ckpt6 kinds, then the transcript full reparse -> fresh grade.
3. Events: rebuild fresh5-10 and the 91 (`T228_STORE_ROOT=D:/RealityEngine/tg_build/measure10`) cache-only with the new gate. T-229 D2 was inconclusive: 673 of 1,096 candidates are uncached and need a free Kilo reader. Then trial 3 (T-239). Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.
4. Golden drift: re-grade or re-key the `broken_before` lines.
5. T-248 SSD: 67 legacy findings, worst first; MSI cleanup after Shivam's OK. T-247 (PC as main) is superseded by T-253: close it with Shivam.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Laptop main, PC helper (`machines/PERFECT_MACHINE.md`, `machines/VAIBHAV_LAPTOP.md`). Steady outputs graded every 5th ckpt (T-246).

## Recipes
Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (copy_db refuses a live `-wal`; use sqlite backup). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. PC workers: no `isolation: worktree` on the linked PC; run code from `git archive` exports, move files via `gdrive:InfoDiffusion_archive/handoff_2026-12-05/`.
