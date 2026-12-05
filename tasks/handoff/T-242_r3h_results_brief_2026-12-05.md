# T-242 results gates r3h brief (Claude, 5 Dec 2026)

Ticket: T-242. Branch under repair: r3g `Wolf-agy-20261127T012253Z-120563ac` (PC repo `refs/bundle/*`). Author of
r3g must not grade r3h; Claude (or another non-author) runs the gate.

## Evidence (scoped recheck, 487 pages / 15,357 rows, `C:/RealityEngine/t242/t233_r3g_r9b/`, reports on
`gdrive:InfoDiffusion_archive/handoff_2026-12-05/t233_out/`)
- Same selector, main's code vs r3g's code, same baseline copy of `obs_results_fy27.db`:
  main still_right 49 / newly_broken 32; r3g 47 / 34. The two lines only r3g breaks:
  - `t242/results_pilot#22` status `verified` -> `unverified` (graded RIGHT).
  - `t242/results_pilot_r5#28` segment `''` -> `current`, status -> `unverified` (graded RIGHT).
- Row diff r3g vs main (312,025 common rows): status 150 (all `verified` on main -> `unverified` on r3g),
  segment 448, measure 57, entity_scope 12, period 4 (`Year ended 31.03.2025` -> `31.03.2025` style).

## Steps
1. Export r3g tree; rebuild the main-code control (`--recheck --baseline <copy> --only sel_results.json`) and
   r3g's; list the 150 status rows (symbol, doc_key, page, measure, printed_label, value_text, which gate demoted).
2. Status: a gate may demote only on a stated structural reason it can show on the page. If a demotion comes
   from a new rule that lacks such evidence (e.g. "section unknown"), keep the row's status and record the reason
   in a note column instead. Target: 0 of the 150 lost unless each has a page-visible defect (list them).
3. Segment `current` / `non_current`: do not write it when the measure name already carries the section
   (`other_current_liabilities`, `non_current_investments`, ...). Where the measure is bare (`provisions`,
   `borrowings`) a section segment is the intended fix from the ckpt5 notes: keep it, and list the golden lines
   that change so Claude re-keys them (golden_from_grades source + reason), never by editing the gate.
4. Tests: one per rule change (a real printed row each), in `reality_engine/tests/test_results_gates.py`.
5. Gate: `python -m reality_engine.scripts.regress observations --db <r3h copy> --baseline <main-code copy>`
   (relative gate, 5 Dec): 0 newly_broken. Report every line verbatim and the status/segment diff counts.

## Limits
Model-free; one working copy per store (`docs/SSD_WRITE_PROTOCOL.md`); no swap of the live DB; 3 hours; stop and
report if a fix needs a model call or touches a non-results reader.
