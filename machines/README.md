# Machines: how to operate the computers

This folder is about running the machines, not about the Reality Engine itself. Put new setup, access and operating notes here. Live work status stays in `tasks/STATE.md`.

**hy4 reading loops (26 Nov 2026): RETIRED since 3 Dec, when HY4 Flash became paid. Do not start them.** The text below
is kept only for reading old logs and stopping a stray loop. Laptop `agavaibh` is the main machine since 5 Dec (T-253).
`pwsh -File reality_engine/scripts/hy4_ctl.ps1 status|start|stop|adopt [transcripts|ar|results]`.
- Three loops:
  - `transcripts`: `.tmp/hy4_always.sh`, log `D:/RealityEngine/hy4_out/hy4_lowssd.log`;
  - `ar`: `.tmp/hy4_ar.sh`, log `hy4_ar.log`;
  - `results`: `.tmp/hy4_results.sh`, log `hy4_results.log` (Wolf's, 26 Nov; readers matched as its python children).
- The loop scripts live in the gitignored `.tmp/`: keep `.tmp/hy4_*.sh` local through any Drive move.
- Planned stop (27 Nov 07:45, Shivam's 08:00 ops stop): all three loops were stopped with `hy4_ctl.ps1 stop all` and
  `D:/RealityEngine/hy4_out/OPS_PAUSED.txt` silences the hy4-loop / ungraded-checkpoint / idle rules (Wolf, 66ee2264).
  To resume reading: delete `OPS_PAUSED.txt`, then `pwsh -File reality_engine/scripts/hy4_ctl.ps1 start` (each loop
  resumes with `--resume`), then `hy4_ctl.ps1 status` and re-add the job_watch log watches (`hy4_tx`, `hy4_ar`,
  `hy4_results` on the three loop logs, `--stall-seconds 18000`).
- Git bash re-launches itself (`exec bash "$0"`, `$(...)` subshells) as new Windows processes, so one recorded PID
  never covers a loop. Every action therefore finds the loop's processes by their exact command line: bash running
  the loop script, and python readers whose `--out` is one of the loop's DBs. It then acts on those PIDs only, never
  on processes picked by image name. (On 25 Nov a kill-by-name ended every worker and MCP server.)
- The `bash -lc '... exec bash <script>'` start wrapper stays behind as an idle stub after the loop re-launches
  itself. It is not counted as a loop instance, but `stop` ends it too. A reader is matched only by its `--out`
  file name, so a recheck that names the DB in `--baseline` is never touched (26 Nov).
- `status` lists each loop instance and reader PID, and prints `DUPLICATE` when two instances run. On 26 Nov three
  transcript loops were found, two writing `obs_transcripts_394_v3.db` at once.
- `start` refuses while any instance runs, launches the loop hidden, and records its PID in
  `D:/RealityEngine/hy4_out/<loop>.pid`.
- `stop` ends every matched instance and reader by PID, re-checks, and lists any survivors.
- `adopt` records the PID of a loop that was started without the script.
- To hold one job for a store swap without stopping reading, create `D:/RealityEngine/hy4_out/<db>.hold`. The
  transcript loop then skips that job; delete the file to resume. This only works in `.tmp/hy4_always.sh`, since 26 Nov.
- A loop at an ungraded checkpoint keeps running and rechecks every 10 minutes; it never exits.

| File | What it covers |
|---|---|
| `PERFECT_MACHINE.md` | The PC: main workstation 3-5 Dec 2026, a helper since (`agavaibh` is main for a month), layout, MSI handoff (T-247), workers (T3 `delegate_task`) |
| `HP_LAPTOP.md` | HP OmniBook: access, starting jobs, the headless rule, the TextRecognizer package |
| `MSI_LAPTOP.md` | MSI laptop: optional helper from 3 Dec 2026 (main until then); workers, hardware limits |
| `REMOTE_ACCESS_SETUP.md` | Setting up SSH and RDP on a new machine, and known traps |
| `HP_ACCEL_BENCH_2026-10-31.md` | HP accelerator speed tests |

Rule: passwords, keys and certificates never go in these files.
