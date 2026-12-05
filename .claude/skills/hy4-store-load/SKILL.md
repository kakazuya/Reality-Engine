---
name: hy4-store-load
description: Move gated hy4 reads (or a re-checked copy) into the company stores the reality-data tools serve, safely: recheck on a copy, verify counts, swap with a backup, reload only touched symbols, keep frozen copies for frozen-bank scoring. Use after a gate fix, a passing grade, or when stores lack new reads.
---

# hy4 reads -> stores

Rules: databases and builds on C: SSD only (D: holds raw docs and hy4 output DBs). One writer per DB (ops_gate flags two). Everything loads (Shivam 26 Nov); an output whose latest graded sample is >10% W+J loads unverified (skill store-accuracy-review).

## 1. Recheck on a copy (after gate code changes)
```
cp D:/RealityEngine/hy4_out/<db>.db C:/RealityEngine/t242/<job>/<db>_r1.db
REALITY_RAW_FETCH=0 python -m reality_engine.v2.observations --recheck --doc-types deck|transcript|annual_report \
  --stores-root C:/RealityEngine/tg_build/universe_fy27 --out <copy>      # logs only at the end; watch <copy>-journal
```
## 2. Verify before swap
Counts by status and status_reason, before vs after; the changes must match what the fix measured (e.g. deck gates: ~81 bound + 11 combined-label unverified, 242 heading basis). 0 rows of the latest passing grade's R set may change status.
## 3. Swap
Back up the live DB (`<db>_before_<fix>_<date>.db`), confirm nothing writes it (no hy4 loop on that output), move the copy in. To pause one loop job without stopping the loop: create `D:/RealityEngine/hy4_out/<db>.hold` (the loop skips that job; delete it to resume; machines/README.md). Before swapping, carry over any rows the live DB gained after the copy was taken (compare max observation_id and page_read counts).
## 4. Load only touched symbols
```
python .tmp/load_symbols.py --from-db D:/RealityEngine/hy4_out/<db>.db     # or SYM1 SYM2 ... ; log C:/RealityEngine/t242/load_symbols.log
```
On the laptop (main from 5 Dec 2026) `.tmp/load_symbols.py` does not exist. Use the script from the 6 Dec swap:
`python C:/RealityEngine/t242/load_2026-12-06/load_swapped.py`. It reads the symbols of the swapped DBs listed in it,
finds their stores in `D:/RealityEngine/stores.json` (tg_build only) and calls
`reality_engine.scripts.load_observations._load_store`. It writes `load.log` beside itself.
Swap a live DB that has a `-wal` through the SQLite backup API (backup live -> `_before_`, then new -> live,
`wal_checkpoint(TRUNCATE)`, `journal_mode=DELETE`). Never rename it: renaming leaves the WAL behind.
Pilot stores also hold these symbols (24 overlap): load them too (`load_observations --store <pilot>`), but first keep `<store>_before_obs_<date>.db` beside it. Frozen-bank runs pin `REALITY_PILOT3_DB` to the frozen copy; the registry skips `_before_` copies.
## 5. Check serving
In-process spot check of 3 symbols (skill `retrieval-audit`, step 2) and `python -m reality_engine.scripts.ops_gate` clean. STATE line + commit naming the ticket.
