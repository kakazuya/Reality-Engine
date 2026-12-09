# Control room page (Shivam 9 Dec 2026, T-267)

One HTML page that shows where the whole project stands. Shivam reads it on the laptop, the PC and the phone.

| Copy | Where | Who reads it |
|---|---|---|
| Built file | `reports/control_room/control_room.html` (untracked) | laptop |
| Drive | `gdrive:InfoDiffusion_archive/control_room/control_room.html` | PC (Drive for desktop), download |
| Phone | the same Drive file, opened in Chrome (Shivam 9 Dec: the Drive copy is the one he reads, so any model can update it) | phone |

The old claude.ai artifact https://claude.ai/artifact/6gxS7knhM81duqYQZ13zPs is no longer refreshed. A daily summary is also posted at 21:00 IST in a new thread named "Summary for the project of <date>" (scheduled task `daily-summary-21h`).

## What it reads (it holds no data of its own)

`reality_engine/scripts/control_room.py` reads these at build time and embeds them as JSON in
`reality_engine/scripts/control_room_template.html`:

- `tasks/control_room_stages.json`: the stage map (two lines: data build in golden order, strategy research),
  reading gates per document type, and decisions waiting for Shivam. Hand-kept: change a station in the same commit
  as the work that moves it. `checked: false` marks a status taken from docs and not re-measured.
- `tasks/tickets.jsonl` (ticket board), `.scratch/promotable-trading-strategy/issues/` (map tickets 01-10),
  `tasks/efficiency/worker_reviews.jsonl`, git log (last 7 days, 50 shown).
- `D:/RealityEngine/ledger/ledger.db` (model runs), `D:/RealityEngine/t3_wf08/db_audit/findings.csv` (audit rows;
  F35-F40 from the reading audit are in the report only), `tasks/DATA_INVENTORY.md` (store row counts).
- `D:/RealityEngine/control_room/events.jsonl`: the log of store edits, swaps, rebuilds, loads, merges and pushes.

## Rules for every agent

- Every store edit, swap, rebuild, load, backup, merge or push is logged in the same step:
  `python -m reality_engine.scripts.control_room log --kind <db_edit|swap|rebuild|merge|push|backup|load|run|decision> --what "<one line>" --store <file> --ticket T-NNN --by <model>`
- After a stage changes, edit `tasks/control_room_stages.json`.
- The heartbeat runs `python -m reality_engine.scripts.control_room build --sync` every run (about hourly).
