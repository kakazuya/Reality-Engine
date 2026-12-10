"""Detached job runner (T-317): launch long commands that survive the launching session.

Why this exists: the Muse harness cuts foreground commands at 300 s, so workers
backgrounded long runs -- and those runs died when the worker session ended (three
deaths on 10 Dec 2026: a placebo batch, a feature build, an event-study run). Every
command longer than ~3 minutes must instead be launched through this script: the
real command is wrapped by a tiny supervisor (this same script under the hidden
`_supervise` subcommand) that is itself fully detached from the launching session,
so the job keeps running after the launcher exits, and reports progress through
files the watchdog can read without touching the worker.

Layout: one job id owns one directory, `<jobs-root>/<job-id>/`, holding `log.txt`
(the command's stdout+stderr) and `status.json` (see docs/ops/run_detached.md for
the field contract; the watchdog reads the same file, so field names are fixed).
`status.json` is written atomically (temp file + os.replace) by the supervisor:
state "running" first, then "done" (exit 0 only) or "failed". The `status` and
`list` commands print state "lost" instead of "running" when the recorded pid no
longer exists; that marking is print-only, the file on disk is never rewritten by
a reader.

Usage:
    python -m reality_engine.scripts.run_detached start --job-id <id> \
        [--cwd <dir>] [--env K=V ...] [--jobs-root <dir>] -- <command...>
    python -m reality_engine.scripts.run_detached status --job-id <id> [--jobs-root <dir>]
    python -m reality_engine.scripts.run_detached list [--jobs-root <dir>]

The jobs root resolves as: --jobs-root, then $RUN_DETACHED_ROOT, then
D:/RealityEngine/jobs. `start` refuses a job id that is already running.
Stdlib only.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_JOBS_ROOT = "D:/RealityEngine/jobs"
STATUS_FILENAME = "status.json"
LOG_FILENAME = "log.txt"

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")

USAGE = """usage: python -m reality_engine.scripts.run_detached <start|status|list> ...

  start    --job-id <id> [--cwd <dir>] [--env K=V ...] [--jobs-root <dir>] -- <command...>
           Launch <command...> detached under <jobs-root>/<id>/ and return at once.
  status   --job-id <id> [--jobs-root <dir>]
           Print the job's status.json ("lost" when its pid is gone).
  list     [--jobs-root <dir>]
           Print every job under the jobs root with its state.

Jobs root: --jobs-root, else $RUN_DETACHED_ROOT, else D:/RealityEngine/jobs.
Docs: docs/ops/run_detached.md. The `_supervise` subcommand is internal.
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return ""


def _valid_job_id(job_id: str) -> bool:
    return bool(job_id) and len(job_id) <= 100 and bool(_JOB_ID_RE.match(job_id))


def _jobs_root(explicit: str | None) -> Path:
    raw = explicit or os.environ.get("RUN_DETACHED_ROOT") or DEFAULT_JOBS_ROOT
    root = Path(raw).expanduser()
    if not root.is_absolute():
        root = root.absolute()
    return root


def _status_dict(job_id, cmd, cwd, pid, state, started_utc, ended_utc, exit_code, log) -> dict:
    """The status.json contract (docs/ops/run_detached.md). Exactly these fields."""
    return {
        "job_id": job_id,
        "cmd": [str(part) for part in cmd],
        "cwd": str(cwd),
        "pid": pid,
        "state": state,
        "started_utc": started_utc,
        "ended_utc": ended_utc,
        "exit_code": exit_code,
        "log": str(log),
        "host": _hostname(),
    }


def _write_status_atomic(status_path: Path, data: dict) -> None:
    """Write status.json atomically: temp file in the same dir, then os.replace."""
    tmp_path = status_path.with_name(status_path.name + f".tmp{os.getpid()}")
    text = json.dumps(data, indent=2) + "\n"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, status_path)


def _load_status(status_path: Path) -> dict:
    with open(status_path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"status file {status_path} does not hold a JSON object")
    return data


def _pid_exists(pid) -> bool:
    """True when a process with this pid currently exists (best effort, stdlib)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
            kernel32.GetExitCodeProcess.restype = ctypes.c_bool
            kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                # ERROR_INVALID_PARAMETER (87): no such pid. ERROR_ACCESS_DENIED (5): exists.
                return ctypes.get_last_error() == 5
            try:
                code = ctypes.c_uint32(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            pass  # fall through to the portable probe below
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _with_lost_marking(data: dict) -> dict:
    """Print-time copy: running + dead pid reads "lost". Never written back to disk."""
    out = dict(data)
    if out.get("state") == "running":
        pid = out.get("pid")
        if isinstance(pid, int) and pid > 0 and not _pid_exists(pid):
            out["state"] = "lost"
    return out


def _is_running(data: dict) -> bool:
    """Duplicate-start test: running on disk and (pid unknown yet, or pid alive)."""
    if data.get("state") != "running":
        return False
    pid = data.get("pid")
    if pid is None:
        return True  # supervisor launching; its pid lands in the next status write
    return _pid_exists(pid)


def _detached_popen(cmd: list[str], cwd: str, env: dict) -> subprocess.Popen:
    """Start the supervisor fully detached from this (launching) process."""
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "cwd": cwd,
        "env": env,
        "close_fds": True,
    }
    if sys.platform == "win32":
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        # CREATE_BREAKAWAY_FROM_JOB: agent harnesses (Muse, T3) may run commands inside a
        # Windows job object that kills every member when the session ends -- the cause of
        # the 3 dead runs on 10 Dec. Break away when the job allows it; else fall back.
        breakaway = 0x01000000
        try:
            kwargs["creationflags"] = flags | breakaway
            return subprocess.Popen(cmd, **kwargs)
        except OSError:
            kwargs["creationflags"] = flags
            return subprocess.Popen(cmd, **kwargs)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def _split_command(args: list[str]) -> tuple[list[str], list[str]]:
    """Split at the first bare `--`: head options for us, tail is the real command."""
    if "--" in args:
        idx = args.index("--")
        return args[:idx], args[idx + 1:]
    return args, []


def _cmd_start(argv: list[str], leading_root: str | None) -> int:
    head, command = _split_command(argv)
    parser = argparse.ArgumentParser(prog="run_detached start")
    parser.add_argument("--job-id", required=True, help="job id; owns <jobs-root>/<job-id>/")
    parser.add_argument("--cwd", default=None, help="working directory for the command (default: here)")
    parser.add_argument("--env", action="append", default=[], metavar="K=V",
                        help="extra environment variable for the command; repeatable")
    parser.add_argument("--jobs-root", default=None, help="jobs root (default: $RUN_DETACHED_ROOT or D:/RealityEngine/jobs)")
    args = parser.parse_args(head)

    if not _valid_job_id(args.job_id):
        print(f"error: invalid --job-id {args.job_id!r} (use letters, digits, '_', '.', '-')", file=sys.stderr)
        return 2
    if not command:
        print("error: missing command after '--'", file=sys.stderr)
        return 2

    child_env = dict(os.environ)
    for pair in args.env:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            print(f"error: --env expects K=V, got {pair!r}", file=sys.stderr)
            return 2
        child_env[key] = value

    cwd_path = Path(args.cwd).expanduser() if args.cwd else Path.cwd()
    if not cwd_path.is_absolute():
        cwd_path = cwd_path.absolute()
    if not cwd_path.is_dir():
        print(f"error: --cwd {cwd_path} is not an existing directory", file=sys.stderr)
        return 2

    jobs_root = _jobs_root(args.jobs_root or leading_root)
    job_dir = jobs_root / args.job_id
    status_path = job_dir / STATUS_FILENAME
    log_path = job_dir / LOG_FILENAME

    if status_path.is_file():
        try:
            existing = _load_status(status_path)
        except (OSError, ValueError):
            existing = None  # unreadable status: not a running job; restart overwrites it
        if existing is not None and _is_running(existing):
            print(f"error: job {args.job_id!r} is already running (pid {existing.get('pid')})", file=sys.stderr)
            return 1

    try:
        job_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"error: cannot create job directory {job_dir}: {exc}", file=sys.stderr)
        return 2

    # Placeholder first (pid still None): closes the duplicate-start window while the
    # supervisor interpreter boots. The supervisor is the only writer after this and
    # overwrites state/pid as its first act, so a fast command can never be clobbered
    # back to "running" by us.
    try:
        _write_status_atomic(status_path, _status_dict(
            job_id=args.job_id, cmd=command, cwd=str(cwd_path), pid=None,
            state="running", started_utc=_utcnow(), ended_utc=None,
            exit_code=None, log=str(log_path)))
    except OSError as exc:
        print(f"error: cannot write status file in {job_dir}: {exc}", file=sys.stderr)
        return 2

    script_path = str(Path(__file__).resolve())
    supervisor_cmd = [
        sys.executable or "python", script_path, "_supervise",
        "--job-id", args.job_id,
        "--job-dir", str(job_dir),
        "--cwd", str(cwd_path),
        "--log", str(log_path),
        "--",
        *command,
    ]
    try:
        proc = _detached_popen(supervisor_cmd, cwd=str(cwd_path), env=child_env)
    except OSError as exc:
        print(f"error: cannot launch detached supervisor for job {args.job_id!r}: {exc}", file=sys.stderr)
        try:
            status_path.unlink(missing_ok=True)
            job_dir.rmdir()
        except OSError:
            pass
        return 2

    print(json.dumps({
        "job_id": args.job_id,
        "pid": proc.pid,
        "dir": str(job_dir),
        "log": str(log_path),
        "status": str(status_path),
        "state": "running",
    }))
    return 0


def _cmd_supervise(argv: list[str]) -> int:
    """Hidden subcommand: run the real command, own status.json writes. Detached by start."""
    head, command = _split_command(argv)
    parser = argparse.ArgumentParser(prog="run_detached _supervise")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--job-dir", required=True)
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--log", required=True)
    args = parser.parse_args(head)
    if not command:
        return 2

    job_dir = Path(args.job_dir)
    status_path = job_dir / STATUS_FILENAME
    log_path = Path(args.log)
    base = _status_dict(
        job_id=args.job_id, cmd=command, cwd=args.cwd, pid=os.getpid(),
        state="running", started_utc=_utcnow(), ended_utc=None,
        exit_code=None, log=str(log_path))

    def write_status(state: str, exit_code, ended_utc) -> None:
        data = dict(base)
        data["state"] = state
        data["exit_code"] = exit_code
        data["ended_utc"] = ended_utc
        try:
            _write_status_atomic(status_path, data)
        except OSError:
            pass  # job dir gone or unwritable: nothing useful left to do

    write_status("running", None, None)

    exit_code: int | None = None
    try:
        with open(log_path, "wb") as log_fh:
            try:
                proc = subprocess.Popen(
                    command,
                    cwd=args.cwd,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    close_fds=True,
                )
            except OSError:
                traceback.print_exc(file=log_fh)
                exit_code = 127
            else:
                exit_code = proc.wait()
    except Exception:
        try:
            with open(log_path, "a", encoding="utf-8") as log_fh:
                traceback.print_exc(file=log_fh)
        except OSError:
            pass
        if exit_code is None:
            exit_code = 1

    write_status("done" if exit_code == 0 else "failed", exit_code, _utcnow())
    if exit_code == 0:
        return 0
    return exit_code if isinstance(exit_code, int) and 0 < exit_code < 256 else 1


def _cmd_status(argv: list[str], leading_root: str | None) -> int:
    parser = argparse.ArgumentParser(prog="run_detached status")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--jobs-root", default=None, help="jobs root (default: $RUN_DETACHED_ROOT or D:/RealityEngine/jobs)")
    args = parser.parse_args(argv)

    if not _valid_job_id(args.job_id):
        print(f"error: invalid --job-id {args.job_id!r}", file=sys.stderr)
        return 2

    status_path = _jobs_root(args.jobs_root or leading_root) / args.job_id / STATUS_FILENAME
    if not status_path.is_file():
        print(f"error: no such job {args.job_id!r} (looked for {status_path})", file=sys.stderr)
        return 1
    try:
        data = _load_status(status_path)
    except (OSError, ValueError) as exc:
        print(f"error: cannot read status for job {args.job_id!r}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(_with_lost_marking(data)))
    return 0


def _cmd_list(argv: list[str], leading_root: str | None) -> int:
    parser = argparse.ArgumentParser(prog="run_detached list")
    parser.add_argument("--jobs-root", default=None, help="jobs root (default: $RUN_DETACHED_ROOT or D:/RealityEngine/jobs)")
    args = parser.parse_args(argv)

    jobs_root = _jobs_root(args.jobs_root or leading_root)
    entries: list[dict] = []
    if jobs_root.is_dir():
        for job_dir in sorted(jobs_root.iterdir(), key=lambda p: p.name):
            if not job_dir.is_dir():
                continue
            status_path = job_dir / STATUS_FILENAME
            if status_path.is_file():
                try:
                    entries.append(_with_lost_marking(_load_status(status_path)))
                    continue
                except (OSError, ValueError):
                    pass
            entries.append({"job_id": job_dir.name, "state": "unknown"})
    print(json.dumps(entries))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    # Accept `--jobs-root <dir>` before the subcommand as well as after it.
    leading_root: str | None = None
    while args:
        if args[0] == "--jobs-root" and len(args) >= 2:
            leading_root = args[1]
            args = args[2:]
        elif args[0].startswith("--jobs-root="):
            leading_root = args[0].split("=", 1)[1]
            args = args[1:]
        else:
            break

    if not args:
        print(USAGE, file=sys.stderr)
        return 2
    if args[0] in ("-h", "--help"):
        print(USAGE)
        return 0

    subcommand, rest = args[0], args[1:]
    if subcommand == "start":
        return _cmd_start(rest, leading_root)
    if subcommand == "status":
        return _cmd_status(rest, leading_root)
    if subcommand == "list":
        return _cmd_list(rest, leading_root)
    if subcommand == "_supervise":
        return _cmd_supervise(rest)
    print(f"error: unknown subcommand {subcommand!r}\n\n{USAGE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
