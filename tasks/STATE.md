# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-05 15:22 IST (Claude, agavaibh, T-253 switchover)
History `docs/state_history/` (previous: laptop `STATE_2026-12-05_1313.md`, PC `STATE_2026-12-04_2012.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253 (5 Dec, one month): laptop `agavaibh` is main, PC helper, agents only through T3 Code. Repo `C:/Users/warri/Downloads/Info_Diffusion_Model`. PC `main` merged. Data copy running (`C:/RealityEngine/move_2026-12-05/`: pull.py, manifest.json, junctions.py).
- 5 Dec: dsh/agy/gemini plugins retired (`plugins/dsh-worker` stays, data-gather imports it). Merged: ops_gate checkable rules only, SSD budget 82 GB/day (assumed), no default or paid-by-accident hy4 reader, Go calls use whichever key answers. Keys (51) moved; remove them and the data when the laptop is returned.
- Results gates: the PC's and the laptop's r3h rounds are merged. The laptop r3h governs; the PC fixes kept are Fixed Assets, period headers and nearest-entity auditor scope (`docs/DEVELOPER_GUIDE.md`). The merged code has not been regressed on the 487-page selector yet.
- Tx statements r3-r9c on main (r9c from the PC: 15 right / 0 wrong on 4,548 real statements); no reparse yet.
- T-233 fast fix loop: 1,675 golden lines; `regress --baseline` gates only lines the baseline held right (`docs/FIX_LOOP.md`).
- Grades 5 Dec: results ckpt6 PASS 47/10/3/0; AR ckpt6 FAIL 40/8/10/2 -> r7; fund_raise fresh10 PASS -> `VERIFIED_KINDS` = order_win + fund_raise.
- PC, 4 Dec: T-249 beam-contributor defaults (`driver_claims.MODEL` still hy4). T-251/T-252 OpenVINO OCR: laptop 1,456 pages/h, PC DirectML 5,426/h. T-250 speech: turbo for English; Trelis + `processing/roman_hinglish.py` for Hindi.
- Readers: Go HY4 Flash is not free. Reading uses Kilo free models that passed the bake-off (5 Dec). DeepSeek jobs may start when needed. `OPS_PAUSED.txt` is still set. read_gate: transcript BLOCKED; deck, AR, results pass.

## Next action
1. After PC results recheck r2 ends (about 15:40 5 Dec; `C:/RealityEngine/t242/full_recheck_r2_2026-12-05/`): final-pass copy, size-verify pass (`pull.py 10.77.0.1 copy-now`), `junctions.py`, quick_check all DBs, bring PC untracked files and `.tmp` scripts, delete PC key bundle, stop PC rclone servers, tests, T-253 accept, review sheet to Shivam. Then Kilo reading; new reader rows load unverified until graded.
2. Regress the merged results gates against main's baseline on the 487-page selector. Then regress the r2 recheck -> swap -> load_symbols. Then AR r7 for the ckpt6 kinds, then the transcript full reparse -> fresh grade.
3. Events (T-231): free `nvidia/nemotron-3-ultra-550b-a55b:free` passed the bake-off at the bar (81/90, 3 newly broken); the PC is reading the 673 uncached candidates (`C:/RealityEngine/t231/kilo_2026-12-05/`). Then rebuild with the new gate, rerun T-229 D2 (`docs/research/T-229_factor_store91.md` 11.5), non-author look at the 3 broken lines, trial 3 (T-239).
4. Golden drift: re-grade or re-key the `broken_before` lines. T-254 (fill printed gaps from script_cell) is Shivam's call.
5. T-248 SSD: 67 legacy findings, worst first; MSI cleanup after Shivam's OK.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Laptop main, PC helper (`machines/PERFECT_MACHINE.md`, `machines/VAIBHAV_LAPTOP.md`). Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (copy_db refuses a live `-wal`; use sqlite backup). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. PC workers: no `isolation: worktree` on the linked PC; run code from `git archive` exports, move files via `gdrive:InfoDiffusion_archive/handoff_2026-12-05/`.
