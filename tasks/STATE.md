# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-05 14:45 IST (Claude, agavaibh, T-233/T-242/T-231)
History `docs/state_history/` (previous: `STATE_2026-12-05_0534.md`, `STATE_2026-12-03_2120.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- Never block reading (26 Nov): XBRL + arithmetic check layers move status at load; `docs/CONTINUOUS_STORE_ARCHITECTURE.md`.
- T-233 fast fix loop (`docs/FIX_LOOP.md`): 28 graded T-242 packs became 1,675 golden lines (`tests/golden/*.t242_*.jsonl`, `scripts/golden_from_grades.py`); `regress --baseline` now gates only lines the baseline (main's code, same selector) held right; drift since the grades shows as `broken_before`.
- Grades 5 Dec (agy Hydrogen high, in read_gate): results ckpt6 PASS 47/10/3/0; AR ckpt6 FAIL 40/8/10/2 (scope: related-party/named person/subsidiary; subset as total; label year as period) -> r7; fund_raise fresh10 PASS 55/2/3/0 -> `VERIFIED_KINDS` = order_win + fund_raise (share counts in crore and offer-for-sale no longer read as the raise).
- Results gates r3g+r3h on main 5 Dec (r3h: 0 newly broken vs main's code, 146/150 verified kept). r9b transcript statements merged to main 5 Dec (no golden-visible change vs main).
- T-226/T-227 DONE 5 Dec (on main): script reader + `script_cell` on all 91 tg_build stores (`t227-r32`); vs model-verified cells 1,873 agree / 0 disagree, coverage 7.4%; option 2 (fill printed gaps) = T-249, Shivam's call. V2 s16.
- `OPS_PAUSED.txt` still set (27 Nov); Go HY4 Flash not free (3 Dec): no hy4 reading until a free reader is picked. read_gate: transcript BLOCKED; deck, AR, results pass.

## Next action
1. Merge branch `t3/t242-t233-fast-fix-loop-unblock` to main on the PC.
2. Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`: full results recheck (5 Dec, copy, PC) FAILED 3 golden lines: cash-flow title rule fixed on the branch (`tasks/t242_results_measure.md` last section); full results recheck r2 + AR full recheck RUNNING on PC since 12:40 IST (`C:/RealityEngine/t242/full_recheck_r2_2026-12-05/`, ~7 h; copies only) -> regress -> swap -> load_symbols; AR r7 for the ckpt6 kinds; transcript full reparse -> fresh grade.
3. Events: T-229 D2 cache-only (5 Dec) was inconclusive: 673 of 1,096 candidates uncached, no ev_* factor reaches coverage (`docs/research/T-229_factor_store91.md` 11.5). Free Kilo reader bake-off (5 Dec, PC) picked `nvidia/nemotron-3-ultra-550b-a55b:free`: 81/90 RIGHT kept (90.0%, exactly at the bar), 3 newly broken, no invented amounts; ernie-5.5 88.9% and glyph-cluster 42.2% failed. It is reading the 673 now (`C:/RealityEngine/t231/kilo_2026-12-05/`, Drive `handoff_2026-12-05/kilo_events/`), then D2 rerun. Next: non-author look at its 3 newly broken lines, then trial 3 (T-239).
4. Golden drift: re-grade/re-key `broken_before` lines so the strict count falls toward 0.
5. T-248 SSD: 67 legacy findings worst-first; MSI cleanup after Shivam OK.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Retrieval audit10 (26 Nov) 34R/2P/4W/7M: `C:/RealityEngine/t242/retrieval_audit10/report.md`. PC is main (`machines/PERFECT_MACHINE.md`). Steady outputs graded every 5th ckpt (T-246).

## Recipes
Store copy: checkpoint -> copy to D:/RealityEngine/<set>/ -> `PRAGMA journal_mode=DELETE` (copy_db refuses a live `-wal`; use sqlite backup). Merge: grader row first; merge_worker; tests per file; docs; remove worktree; log in worker_reviews.jsonl. PC workers: no `isolation: worktree` on the linked PC; run code from `git archive` exports, move files via `gdrive:InfoDiffusion_archive/handoff_2026-12-05/`.
