# Perfect_Machine (the PC): main workstation from 3 Dec 2026

Shivam, 3 Dec 2026: this PC is the main workstation. The MSI laptop (`Sumit`) and Vaibhav's laptop
(Tailscale `agavaibh`) are optional helpers: use them whenever they are online, never depend on them.

## Hardware and disks
- Hostname `Perfect_Machine`, Tailscale `perfect-machine` (100.127.167.79).
- One 1 TB NVMe SSD (Crucial P3) split into C: and D:. Both are SSD, so stores may live on either.

## Layout (same paths as the MSI, so scripts and `.mcp.json` work unchanged)
- Repo: `C:\Users\warri\Downloads\Info_Diffusion_Model` (canonical checkout, `main`). A second clone at
  `...\Info_Diffusion_Model\Reality-Engine` is excluded locally (`.git/info/exclude`) and is not used for work.
- Live data: `reality_engine/data/`, `C:\RealityEngine\` (stores, t242, ledger), `D:\RealityEngine\` (hy4_out,
  drive_index, models, tools). On the MSI, `D:\RealityEngine\<x>` folders such as `tg_build`, `p20`, `ledger`
  are junctions to `C:\RealityEngine\<x>`; the handoff recreates them here.
- PC data from before 21 Oct that the handoff replaced is kept, never deleted, in `C:\pc_attic_2026-12-03\` and
  `D:\RealityEngine\pc_attic_2026-12-03\` until the new copy is checked.

## Handoff from the MSI (T-247, 3 Dec)
- Tailscale reaches the MSI only through the relay (~1.6 MB/s), so data goes through Drive instead.
- The MSI runs `D:\RealityEngine\handoff_push.py` (task `RE-HandoffPush`, S4U). It packs each item to
  zstd (`.zst` or `.tar.zst`), uploads it to `gdrive:InfoDiffusion_archive/handoff_2026-12-03/`, writes a
  marker in `_done/`, and records junctions without following them. Status: `D:\RealityEngine\handoff_push_status.json` on the MSI.
- This PC runs `D:\RealityEngine\handoff_pull.py` (task `RE-HandoffPull`). It downloads each marked pack, moves any older
  local copy to the attic, and unpacks it. Status: `D:\RealityEngine\handoff_pull_status.json`.
- No credentials go across: `.credentials.json`, `.claude.json` and worker logins stay behind. Both
  machines already hold the same key variable names.
- Unmerged MSI worker branches (`dsh/20261127T002143Z-c59dbb00`, `Wolf-agy-20261127T012253Z-120563ac`,
  `Wolf-agy-20261127T014801Z-13e37148`) come over as `D:\RealityEngine\worker_branches.bundle` on the MSI.

## Workers
- `dsh` 0.2.1-rc.2, `opencode` 2.1.1, `gemini` CLI 0.71.1 (bun global), matching the MSI.
- agy ships with T3 Code: `~\.t3\tools\antigravity-acp\win32-x64\versions\<hash>\agy.exe`. The user variable
  `AGY_BIN` points `plugins/agy-worker` at it. After a T3 update changes the hash, reset `AGY_BIN`.
  agy needs a one-time sign-in on this PC (`& $env:AGY_BIN`, then finish in the browser).
- Scheduled tasks `RealityEngine-*` are disabled since 21 Oct; enable them only on Shivam's word.
- `D:\RealityEngine\hy4_out\OPS_PAUSED.txt` holds operations paused until the handoff is checked.
