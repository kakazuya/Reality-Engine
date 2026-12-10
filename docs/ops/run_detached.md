# run_detached.py — detached job runner (T-317)

`reality_engine/scripts/run_detached.py` launches long commands fully detached
from the launching session and reports their state through files.

## Why

The Muse harness cuts foreground commands at 300 s. Workers backgrounded long
runs, and those runs died when the worker session ended — three deaths on
10 Dec 2026 (a placebo batch, a feature build, an event-study run). Every
command longer than ~3 minutes must instead go through this runner: `start`
returns immediately, the job keeps running after the launcher exits, and
progress is read back from `status.json` and `log.txt` — never by holding a
foreground process open.

## Usage

```powershell
# Launch (returns at once, prints one JSON line with job_id, pid, dir, log, status)
python -m reality_engine.scripts.run_detached start --job-id <id> [--cwd <dir>] [--env K=V ...] [--launcher schtasks|popen] [--jobs-root <dir>] -- <command...>

# State of one job (prints its status.json)
python -m reality_engine.scripts.run_detached status --job-id <id> [--jobs-root <dir>]

# Every job under the jobs root with its state (one JSON array)
python -m reality_engine.scripts.run_detached list [--jobs-root <dir>]
```

- `--cwd` sets the command's working directory (default: the caller's).
- `--env K=V` adds environment variables for the command; repeatable.
- `--launcher schtasks|popen` chooses how the supervisor is started (default:
  schtasks on Windows, popen elsewhere). See "Task Scheduler launcher" below.
- Jobs root, first match wins: `--jobs-root` (before or after the subcommand),
  then `$RUN_DETACHED_ROOT`, then `D:/RealityEngine/jobs`.
- `start` refuses a job id that is already running (exit 1, message on stderr).
  A finished (`done`/`failed`) or lost id may be started again; the new run
  overwrites `status.json` and truncates `log.txt`.
- Job ids must match `[A-Za-z0-9][A-Za-z0-9_.-]*` (they are directory names).

Example:

```powershell
python -m reality_engine.scripts.run_detached start --job-id placebos-2026-12-11 -- python -m reality_engine.scripts.some_long_build --full
python -m reality_engine.scripts.run_detached status --job-id placebos-2026-12-11
python -m reality_engine.scripts.run_detached list
```

## Layout and detachment

One job id owns one directory, `<jobs-root>/<job-id>/`, holding:

- `log.txt` — the command's stdout and stderr, appended by the OS file handle.
- `status.json` — the state contract below.

The real command is wrapped by a supervisor: the same script under the hidden
`_supervise` subcommand. On Windows the default launcher is schtasks (see
"Task Scheduler launcher" below): `start` writes `launch.cmd` in the job
directory, registers a one-shot interactive task `RE_job_<job-id>`, and runs
it, so Task Scheduler — not the launching session — starts the supervisor
outside the session's process tree. With `--launcher popen` (the default off
Windows) `start` launches the supervisor directly detached — Windows:
`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` (plus
best-effort `CREATE_BREAKAWAY_FROM_JOB`), stdin from `DEVNULL`,
stdout/stderr to `DEVNULL`, `close_fds`; POSIX: `start_new_session=True`.
The supervisor runs the command with stdout+stderr redirected to `log.txt`,
waits for it, and exits with the command's exit code. Because the supervisor —
not the launcher — is the detached root, the job survives the launching
session ending. Stdlib only.

## status.json contract

Written atomically by the supervisor (temp file in the same directory, fsync,
`os.replace`), so readers only ever see complete JSON. Exactly these fields —
the watchdog reads the same file, so do not rename fields:

| Field | Type | Meaning |
|---|---|---|
| `job_id` | string | The job id (directory name). |
| `cmd` | array of strings | The real command argv, exactly as passed after `--`. |
| `cwd` | string | Working directory the command runs in. |
| `pid` | int or null | Supervisor process id. `null` only in the brief placeholder `start` writes before the supervisor boots; the supervisor's first write replaces it with its real pid. Under the schtasks launcher `start` polls `status.json` for that pid and prints it in its own JSON line. |
| `state` | `running` \| `done` \| `failed` | `done` only when the exit code is 0. |
| `started_utc` | string (ISO 8601 UTC) | When the supervisor started (placeholder uses launch time). |
| `ended_utc` | string or null | When the command exited; `null` while running. |
| `exit_code` | int or null | The command's exit code; `null` while running. `127` when the command could not be launched at all. |
| `log` | string (path) | Path of the job's `log.txt`. |
| `host` | string | Hostname of the machine running the job. |

States beyond the file: the `status` and `list` commands print `"lost"`
instead of `"running"` when the recorded pid no longer exists. That marking
is print-only — readers never rewrite `status.json`. While the supervisor is
still booting (placeholder pid `null`), printed state stays `"running"`.

Notes for readers (watchdog):

- Poll `status.json` with retries on missing/unparsable content only during
  the first moments after `start`; the atomic replace means a present file is
  always complete JSON.
- A job stuck at `running` with a dead pid is `lost`: the supervisor died
  without writing a final state (kill, crash, reboot). Its `log.txt` shows
  how far the command got.
- To clear a stuck id and start again, delete the job directory (only needed
  in that lost case; finished and lost ids with a dead pid can restart as-is).

## Tests

`reality_engine/tests/test_run_detached.py` (real detached processes under a
tmp_path jobs root):

```powershell
$env:REALITY_DATA_ROOT = "<empty temp dir>"
python -m pytest reality_engine/tests/test_run_detached.py -q
```

The existing tests run with `--launcher popen`. The Windows-only
`test_schtasks_launcher_completes_and_deletes_task` runs a 5 s job through
real Task Scheduler and asserts `done`, exit code 0, and that the
`RE_job_<job-id>` task is gone afterwards.

## Task Scheduler launcher (Windows default, 11 Dec)

Measured 11 Dec 2026 (~04:40 IST): starting the supervisor with
`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW |
CREATE_BREAKAWAY_FROM_JOB` did NOT survive a Muse session end. A 420 s
sleep job (`muse-survive-test-1`) started from a Muse Ember worker was gone
within minutes of the turn ending — supervisor and child both dead,
`status.json` still `running`, `log.txt` empty. The harness kills every
process its session started, detached or not; breaking away from the job
object does not escape it. That is the same failure that killed 3 long runs
on 10 Dec, so breakaway is no longer relied on (the popen fallback still
passes it as best-effort hardening).

The Windows default is therefore `--launcher schtasks`:

- `start` writes `launch.cmd` in the job directory. It `cd`s to the job's
  working directory and runs `"<sys.executable>" -m
  reality_engine.scripts.run_detached _supervise <args>`, preceded by `set`
  lines carrying only the caller's `--env` values plus `PYTHONPATH` (this
  repo first) and any `REALITY_*` variables — never any other variable, so
  no secret can leak into the file.
- It registers a one-shot interactive task (`schtasks /Create
  /TN RE_job_<job-id> /TR "<launch.cmd>" /SC ONCE /ST 23:59 /F /IT`; `/IT`
  runs as the current user with no password stored) and starts it at once
  with `schtasks /Run`. Task Scheduler starts the supervisor outside the
  launching session's process tree, so a session end cannot kill it.
- The supervisor deletes its own task (`schtasks /Delete /TN ... /F`) once
  running, and again at job end in case the first delete failed. Deleting
  the definition does not stop the already-running instance — the schtasks
  test's 5 s job completes after the delete.
- `start` polls `status.json` briefly for the supervisor pid and prints it
  in its JSON line as before. The `status.json` contract is unchanged.

Fallback: if schtasks fails (access denied, policy, antivirus), `start`
prints the error to stderr, falls back to the popen launcher, and the
supervisor writes `launcher=popen (schtasks failed: <err>)` as the first
line of `log.txt`. If security software blocks the launch (Bitdefender,
Windows Defender), `start` prints the blocker's exact message and stops
with exit 2 — never work around a security block.
