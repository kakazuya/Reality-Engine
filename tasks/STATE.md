# STATE: the one live state. Max 4,000 chars, overwrite in place. Updated 2026-12-05 05:30 IST (Claude on agavaibh, T-027)
History `docs/state_history/` (previous: `STATE_2026-12-03_2120.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md` (sections 12-15); run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now (Shivam 11 Nov: settle extraction for every page; DeepSeek ~USD 100-200/month, free models first)
- 26 Nov Shivam: never block reading; XBRL (`v2/xbrl_crosscheck.py`) + arithmetic (`v2/arith_checks.py`) check layers move status at load; provenance columns; ledgers `docs/ledgers/`. `docs/CONTINUOUS_STORE_ARCHITECTURE.md`.
- Extraction: `v2/page_words.py`->`page_layout.py`->`page_route.py`->`reference_geom.py` (T-185)->`page_reader.py` -> `page_cell` verified/unverified/quarantined, served by `pilot3_cells`. T-199 atoms (`page_atom` v10): `PILOT3_BLUEPRINT.md`.
- Retrieval audits 4-10 (`docs/grading/`); audit10 (26 Nov, first after results/AR loads, 48 q): 34R/2P/4W/7M, statements 16/16; next: asked-duration match, AR NEW-code reach, auditor-note scope (`C:/RealityEngine/t242/retrieval_audit10/report.md`).
- Tx statements r3-r8b merged (27 Nov): stored anchored 11,296 (r6 10,190); r9 failed; no reparse yet (detail `docs/state_history/STATE_2026-11-27_0950.md`).
- 26 Nov results gates r2-r3f merged (two-values-one-date, component/total, CF section, BS no duration, note scope, OCR brackets/split digits, garbled quarantine, change vs balance); full --recheck owed after cleanup (`tasks/t242_results_measure.md`).
- AR gates r4 swapped; r5+r6 merged (subset-as-total, related-party scope, other-entity blocks, column periods); live AR DB not rechecked (6 h) - swap after a fresh recheck; r7 for ckpt_0004 kinds.
- XBRL check covers `fin_quarter_xbrl` + `fin_annual_line`; match only at the printed digit (`xbrl_near` otherwise).

## Next action (Shivam 15 Nov: Telegram companies first, on-demand build; fix known issues in 1-2 days, then build)
0000000. T-247 (3 Dec): PC is main (`machines/PERFECT_MACHINE.md`); handoff done and checked (1,413 items, 7 stores ok, MCPs up, 3 worker branches restored for review). Go HY4 Flash not free: pick a reader before hy4 restarts (OPS_PAUSED kept). T-248: `docs/SSD_WRITE_PROTOCOL.md` enforced (commit lint, shell guard, budget); next: 67 legacy findings worst-first, MSI cleanup after PC check + Shivam OK.
000000. T-245 done 27 Nov (~128 GB to Drive). Keep reading AND fixing AR (ckpt3-5 W+J 20/27/30%, unverified). T-246: steady outputs graded every 5th ckpt (read_gate.grade_needed). Operations STOPPED 27 Nov 07:45 (loops; `hy4_ctl start` resumes with --resume, then delete `D:/RealityEngine/hy4_out/OPS_PAUSED.txt`). Waiting review after cleanup (Eagle): results r3g `Wolf-agy-20261127T012253Z-120563ac`, tx r9b `Wolf-agy-20261127T014801Z-13e37148`; grades AR+results ckpt_0006 (packs `C:/RealityEngine/t242/{ar_grade_ckpt6,results_ckpt6}`). Then: results/AR --recheck + swap, tx reparse with r8b+ (count FY20-type span misreads), load.
00000. T-027 done 5 Dec: `trading_limits.py` = FRAMEWORK §2-5 limits + T-211/T-235 signal gate; desk/sip backtests break them (`docs/research/T-027_trading_limits.md`); next T-249. fund_raise fresh10 grade next.
0. Roles (16 Nov): Claude writes store design and code; DeepSeek and Flash 3.8 medium boilerplate only; agy runs the model Shivam names. Go key 1 only.
1. T-214/T-218 Telegram build: plan `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, stores `tg_build/measure10/c01..c91`; repair notes `tasks/store_repair/INDEX.md`, grid `reports/store_repair_grid.xlsx`.

## Recipes
Store copy: checkpoint -> copy to D:/RealityEngine/<set>/ -> `PRAGMA journal_mode=DELETE`. Merge: grader row first; merge_worker; drop root PROGRESS_NOTES.md; tests per file; docs; remove worktree; log in worker_reviews.jsonl. 
26 Nov handoffs: `tasks/handoff/T-242_wolf_handoff_2026-11-26.md`, `T-242_eagle_handoff_2026-11-26_1300.md`.
