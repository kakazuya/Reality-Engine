# Perfect_Machine (the PC): main workstation from 3 Dec 2026; a helper from 5 Dec 2026

Shivam, 5 Dec 2026: Vaibhav's laptop `agavaibh` is the main workstation for a month and this PC is a helper.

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
- **Result (3 Dec 22:23):** 1,413/1,413 items pulled, 0 failed. `PRAGMA quick_check` = ok on all 7 stores in
  `reality_engine/data/` (equity_intelligence 57.0 GB, ar_facts, deck_figures, results_xbrl, results_notes,
  concall_facts, bse_announcements). 5,893 junctions recreated from the push status `links` (3 targets were already
  gone on the MSI). The PC's own run ledger (2 runs not on the MSI) was merged into `C:\RealityEngine\ledger\ledger.db`;
  `D:\RealityEngine\ledger` is now a junction to it, as on the MSI. `reality_engine/scripts/run_ledger.py` now records
  the machine's real name (`platform.node()`) as `host` for Claude sessions instead of a fixed `msi`.

## Workers
- Shivam, 5 Dec 2026: dsh, agy-worker and gemini-worker are retired. Every worker starts through T3 Code
  `delegate_task`: providers `claudeAgent`, `opencode` (free `opencode-go/...` models for errands, free per
  `free_model_check`; DeepSeek as `opencode-go/deepseek-v4-pro` or `deepseek-v4.1-flash`) and `antigravity`
  (`gemini-4-hydrogen`; `gemini-4-neon` / `gemini-4-carbon` where the sign-in has them). Skill `model-ladder`.
- `.mcp.json` holds only `reality-data` and `code-tools`, with machine-independent paths (`python` on PATH,
  `${CLAUDE_PROJECT_DIR:-.}/plugins/...`). Set the user env var `REALITY_DATA_ROOT` to this checkout's
  `reality_engine\data` so a worktree session reads the live stores (without it the server reads its own checkout's
  `reality_engine/data`); `REALITY_PILOT3_STORES` defaults to `D:/RealityEngine/stores.json`.
- Installed CLIs (3 Dec): `dsh` 0.2.1-rc.2 (no longer used), `opencode` 2.1.1, `gemini` CLI 0.71.1 (bun global).
- Python package `mcp` must be 2.3.0, as on the MSI: the servers in `plugins/` import `mcp.server.MCPServer`, which
  1.29 lacks (3 Dec: every MCP failed to connect until `pip install mcp==2.3.0`). Restart Claude/T3 sessions after.
- agy: start agy sessions through T3 (`delegate_task`, provider `antigravity`: Gemini 4 Hydrogen/Neon/Carbon,
  `thought_level` option). This uses T3's own sign-in (kept in `~\.t3\userdata\providers\antigravity\...`);
  tested 3 Dec (Hydrogen low: "AGY OK"). The command-line `agy -p` (used only by `reality_engine/answer/agy_call.py`) keeps a separate
  sign-in under `~\.gemini\antigravity-cli` and is not signed in here; `AGY_BIN` points at T3's `agy.exe`
  (`~\.t3\tools\antigravity-acp\win32-x64\versions\<hash>\agy.exe`) in case that sign-in is ever wanted.
- Scheduled tasks `RealityEngine-*` are disabled since 21 Oct; enable them only on Shivam's word.
- `D:\RealityEngine\hy4_out\OPS_PAUSED.txt` holds operations paused until the handoff is checked.
