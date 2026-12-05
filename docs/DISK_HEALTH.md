# Disk health: keeping the SSDs alive under the store workload (T-248, Shivam 3 Dec 2026)

## The drives (3 Dec 2026)
| Machine | Drive | Rated writes | Written | Wear | Unsafe shutdowns |
|---|---|---|---|---|---|
| Perfect_Machine (main) | Crucial P3 1 TB NVMe (QLC, no DRAM), C: + D: on the same drive | 220 TB | 27.5 TB | 9% | 103 |
| MSI (helper) | WD PC SN520 512 GB NVMe (C:) + Toshiba 1 TB hard disk (D:) | 300 TB | 50.2 TB | 8% | 59 |
| agavaibh laptop (main from 5 Dec, T-253) | Samsung PM9C1b 512 GB NVMe (OEM, TLC), one disk: C:, and D: is a mapping to `C:\RealityEngine_D` | 150 TB **assumed** (see below) | not read yet | | |
| Vaibhav's laptop | not read yet (SSH not reachable) | | | | |

**Write budget.** Rated writes spread over 5 years: about **120 GB/day** on the PC, 164 GB/day on the MSI and
**82 GB/day** on the laptop `agavaibh`. The laptop figure is an ASSUMPTION (T-253, 5 Dec): Samsung publishes no datasheet
for the OEM PM9C1b; retailer listings give 300 TBW for 512 GB, unconfirmed, so the budget uses half of it (150 TB)
until a maker figure is found. Every write on that laptop (Windows included) lands on the one disk, since D: maps to C:.
smartctl is not installed there yet, so `disk_health.py` has no reading for it.
The PC averaged ~8 GB per powered hour so far, which is inside budget. `disk_health.py` flags any day above budget.

## Daily log, monthly review
- `reality_engine/scripts/disk_health.py` reads each drive's own health log with smartmontools (`smartctl`,
  installed by `winget install smartmontools.smartmontools`; reading needs an elevated process). It appends
  to `C:/RealityEngine/ledger/disk_health.jsonl` and flags: volume free < 20%, wear >= 80%, any media/integrity
  error, spare < 50%, temperature > 70 C, a day over the write budget, and new unsafe shutdowns.
- Scheduled task `RE-DiskHealth` (daily 09:00, elevated). `--show 30` prints the last 30 days. Exit code 1 means
  flags were raised. Review monthly; act on any flag at once.
  - MSI: registered 3 Dec over SSH (SSH sessions there are elevated); runs the copy `D:\RealityEngine\disk_health.py`.
  - PC: needs one elevated PowerShell to register (non-elevated shells cannot read the drive):
    `Register-ScheduledTask RE-DiskHealth -Action (New-ScheduledTaskAction -Execute python -Argument '-m reality_engine.scripts.disk_health' -WorkingDirectory 'C:\Users\warri\Downloads\Info_Diffusion_Model') -Trigger (New-ScheduledTaskTrigger -Daily -At 9am) -RunLevel Highest -Force`

## How the work keeps the disk healthy
The binding rules for builds, repairs and computations, with measurements, are in `docs/SSD_WRITE_PROTOCOL.md`; the list below is the short form.
Reads cost no wear; only writes do. Queries through `connect_ro` / the reality-data tools are free. The rules
below are about what we write.
1. **Fix in place, scoped.** Repairs use the fix loop (`--only selector.json` into a copy, `docs/FIX_LOOP.md`), never a
   full rebuild. A full store copy is made once per fix round and deleted when the round merges or fails (same
   24 h rule as branches).
2. **One copy of each store.** No parallel duplicates on the same drive; old copies go to Drive (raw files only on
   Drive rule), not to a second folder.
3. **Bulk writes in big transactions.** Loads commit in batches, not row by row; indexes are built once after a
   bulk load. No routine `VACUUM`: only when free pages exceed ~25% of a DB.
4. **Computations write results, not intermediates.** Scratch work stays in RAM (`PRAGMA temp_store=MEMORY` for
   big sorts) or is deleted when the job ends. Job folders go to Drive once graded.
5. **Snapshots and indexes.** Keep the latest two `truth_<date>.duckdb` snapshots locally, older ones on Drive.
   Vector indexes are appended, not rebuilt.
6. **Threads and workers.** Worktrees share git objects; delete each worktree when its branch merges. One model/cache
   folder per machine (no duplicate HF caches). Keep concurrent workers within RAM (16 GB on the PC): memory pressure
   pushes the page file onto the SSD.
7. **Free space >= 20% per volume** (the drive also needs free space to spread wear). After the MSI handoff, the PC
   C: drops below that until the attic (`C:\pc_attic_2026-12-03`) is cleared once the new copy is checked.
8. **Clean shutdowns.** Let a write finish before sleep or shutdown; never hold the power button. Store copies use
   `PRAGMA journal_mode=DELETE` so an abandoned copy is safe. A small UPS is worth it if the PC is a desktop.
9. **Leave Windows' weekly SSD optimisation (TRIM) on; never defragment an SSD.** Avoid hibernate (it writes all RAM).
10. **Replace at ~80% wear** or on the first integrity error; the Drive archive is the safety net.
