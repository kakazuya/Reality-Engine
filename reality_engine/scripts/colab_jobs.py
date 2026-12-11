"""Submit and monitor Colab jobs through the Drive job queue (W8).

Any agent (Claude, OpenCode, Antigravity, laptop or PC) drives Colab with
rclone only: after Shivam runs the one cell in colab/colab_runner.ipynb,
``submit`` drops a spec into jobs/inbox/, the runner in Colab picks it up,
and ``status`` / ``logs`` read the runner heartbeat and per-job status
back. No colab-mcp, no browser driving. See docs/COLAB.md
("Drive job queue").

Remotes (rclone): the shared InfoDiffusion_archive folder is visible to
both laptop remotes; ``gdrive_ro:`` (scope drive.readonly) serves reads
(status/logs) while ``gdrive:`` (scope drive.file) is the write remote
for submit/stop/unassign. Both are flags: ``--remote`` (writes, default
``gdrive:``) and ``--read-remote`` (reads, default ``gdrive_ro:``).

Usage:
    python -m reality_engine.scripts.colab_jobs submit \
        --script path/to/script.py --job-id myjob --gpu heavy \
        --priority P0 --arg 2021-01-01 --pip xgboost
    python -m reality_engine.scripts.colab_jobs submit \
        --script colab/x.py@<commit-sha> --job-id myjob2
    python -m reality_engine.scripts.colab_jobs status [job_id] [--json]
    python -m reality_engine.scripts.colab_jobs logs <job_id> --tail 100
    python -m reality_engine.scripts.colab_jobs stop <job_id>
    python -m reality_engine.scripts.colab_jobs unassign

Exit codes: 0 ok; 1 the named job is failed/killed (status only);
2 usage or rclone transfer error; 3 runner heartbeat missing (status only).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:  # keep the job-id / gpu / priority vocabulary identical to the runner's
    from reality_engine.colab.colab_runner import (
        DEFAULT_PRIORITY, JOB_ID_RE, VALID_GPU, VALID_PRIORITY)
except ImportError:  # running as a loose file, outside the package
    JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    VALID_GPU = ("heavy", "light", "none")
    VALID_PRIORITY = ("P0", "P1", "P2")
    DEFAULT_PRIORITY = "P1"

DEFAULT_BASE = "InfoDiffusion_archive/colab/q"  # queue the restart notebook's runner reads (docs/COLAB.md)
WRITE_REMOTE_DEFAULT = "gdrive:"
READ_REMOTE_DEFAULT = "gdrive_ro:"
EXIT_OK, EXIT_JOB_FAILED, EXIT_ERROR, EXIT_NO_RUNNER = 0, 1, 2, 3


def build_spec(*, job_id, submitted_by, script, args=None, env=None, pip=None,
               gpu="none", max_hours=12.0, submitted_at=None, priority=DEFAULT_PRIORITY):
    """Build (and validate) one job spec dict. Pure: unit-tested offline."""
    if not JOB_ID_RE.match(job_id or ""):
        raise ValueError(f"bad job_id {job_id!r}: use letters/digits/._- only")
    gpu = str(gpu).lower()
    if gpu not in VALID_GPU:
        raise ValueError(f"bad gpu class {gpu!r}: choose heavy, light or none")
    priority = str(priority or DEFAULT_PRIORITY).strip().upper()
    if priority not in VALID_PRIORITY:
        raise ValueError(
            f"bad priority {priority!r}: choose " + ", ".join(VALID_PRIORITY)
            + " (P0 primary, P1 default, P2 filler)")
    if not submitted_at:
        submitted_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "job_id": job_id,
        "submitted_by": submitted_by,
        "script": script,
        "args": [str(a) for a in (args or [])],
        "env": {str(k): str(v) for k, v in (env or {}).items()},
        "pip": [str(p) for p in (pip or [])],
        "gpu": gpu,
        "priority": priority,
        "max_hours": float(max_hours),
        "submitted_at": submitted_at,
    }


def parse_script_arg(value):
    """Classify ``--script``: an existing local file, else ``path@commit``.

    Returns ("local", Path) or ("repo", path, commit).
    """
    path = Path(value)
    if path.is_file():
        return ("local", path)
    if "@" in value:
        rel, commit = value.rsplit("@", 1)
        if rel and commit:
            return ("repo", rel, commit)
    raise ValueError(
        f"script {value!r} is neither an existing local file nor "
        "repo-path@commit (e.g. colab/x.py@<sha>)")


def remote_join(remote, *parts):
    """Join an rclone remote (``name:``) with path parts using slashes."""
    base = remote if remote.endswith(":") else remote + ":"
    cleaned = [str(p).strip("/") for p in parts if str(p).strip("/")]
    return base + "/".join(cleaned) if cleaned else base


def jobs_path(remote, base, *sub):
    return remote_join(remote, base, "jobs", *sub)


def run_rclone(args, capture=True):
    """Run one rclone invocation (list form, no shell). Returns CompletedProcess."""
    return subprocess.run(["rclone", *args], capture_output=capture,
                          text=True, timeout=600)


def _fail(message):
    print(f"error: {message}", file=sys.stderr)
    return EXIT_ERROR


def _copyto(local, remote_path):
    proc = run_rclone(["copyto", str(local), remote_path])
    if proc.returncode != 0:
        raise RuntimeError(f"rclone copyto to {remote_path} failed: "
                           f"{(proc.stderr or '').strip()[:300]}")
    return remote_path


def _cat(remote_path):
    proc = run_rclone(["cat", remote_path])
    if proc.returncode != 0:
        raise RuntimeError(f"rclone cat {remote_path} failed: "
                           f"{(proc.stderr or '').strip()[:300]}")
    return proc.stdout


def _touch_control(control_name, remote, base):
    """Upload one empty control file (STOP / UNASSIGN) via a temp local file."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
        fh.write("")
        tmp = fh.name
    try:
        return _copyto(tmp, jobs_path(remote, base, "control", control_name))
    finally:
        os.unlink(tmp)


def default_job_id(script_name):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", Path(script_name).stem).strip("-") or "job"
    return f"{slug}-{stamp}-{uuid.uuid4().hex[:6]}"


def cmd_submit(args):
    try:
        kind = parse_script_arg(args.script)
    except ValueError as exc:
        return _fail(str(exc))
    job_id = args.job_id or default_job_id(args.script)
    env = {}
    for item in args.env or []:
        key, sep, value = item.partition("=")
        if not sep:
            return _fail(f"--env expects KEY=VALUE, got {item!r}")
        env[key] = value
    if kind[0] == "local":
        _, local_path = kind
        script_field = f"{job_id}_{local_path.name}"
    else:
        _, rel, commit = kind
        script_field = {"repo_commit": commit, "path": rel}
    try:
        spec = build_spec(job_id=job_id, submitted_by=args.submitted_by,
                          script=script_field, args=args.arg, env=env,
                          pip=args.pip, gpu=args.gpu, max_hours=args.max_hours,
                          priority=args.priority)
    except ValueError as exc:
        return _fail(str(exc))
    try:
        if kind[0] == "local":
            _, local_path = kind
            _copyto(local_path, jobs_path(args.remote, args.base, "scripts", script_field))
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(spec, fh, indent=1)
            tmp_spec = fh.name
        try:
            staged = jobs_path(args.remote, args.base, "inbox", f"{job_id}.{uuid.uuid4().hex[:8]}.tmp")
            _copyto(tmp_spec, staged)
            final = jobs_path(args.remote, args.base, "inbox", f"{job_id}.json")
            proc = run_rclone(["moveto", staged, final])
            if proc.returncode != 0:
                raise RuntimeError(f"rclone moveto to {final} failed: "
                                   f"{(proc.stderr or '').strip()[:300]}")
        finally:
            os.unlink(tmp_spec)
    except (OSError, RuntimeError) as exc:
        return _fail(str(exc))
    print(f"submitted job {job_id} (gpu={spec['gpu']}, priority={spec['priority']}, script={script_field})")
    print(f"monitor: python -m reality_engine.scripts.colab_jobs status {job_id}")
    return EXIT_OK


def cmd_status(args):
    try:
        heartbeat_text = _cat(jobs_path(args.read_remote, args.base, "runner.json"))
    except RuntimeError as exc:
        print(f"runner heartbeat not found ({exc}); is the runner notebook cell running?",
              file=sys.stderr)
        return EXIT_NO_RUNNER
    try:
        heartbeat = json.loads(heartbeat_text)
    except ValueError:
        print("runner heartbeat is not valid JSON (partial upload?); retry soon",
              file=sys.stderr)
        return EXIT_NO_RUNNER
    job = None
    if args.job_id:
        try:
            job = json.loads(_cat(jobs_path(args.read_remote, args.base,
                                             "status", f"{args.job_id}.json")))
        except RuntimeError:
            print(f"no status file yet for job {args.job_id} "
                  "(queued in inbox, or wrong job id)", file=sys.stderr)
            return EXIT_JOB_FAILED
        except ValueError:
            print(f"status for job {args.job_id} is not valid JSON yet; retry soon",
                  file=sys.stderr)
            return EXIT_JOB_FAILED
    if args.as_json:
        print(json.dumps({"runner": heartbeat, "job": job}, indent=1))
    else:
        print(f"runner pid {heartbeat.get('runner_pid')}  heartbeat "
              f"{heartbeat.get('updated_at_ist')} IST ({heartbeat.get('updated_at_utc')} UTC)")
        print(f"runtime: {heartbeat.get('runtime_type')}  running: "
              f"{heartbeat.get('jobs_running') or []}  queued: {heartbeat.get('jobs_queued') or []}")
        gpu = heartbeat.get("gpu") or {}
        if gpu:
            print(f"gpu: {gpu.get('name')} util {gpu.get('util_pct')}% "
                  f"mem {gpu.get('mem_used_mb')}/{gpu.get('mem_total_mb')} MB; "
                  f"cpu {heartbeat.get('cpu_pct')}%; ram "
                  f"{heartbeat.get('ram_used_mb')}/{heartbeat.get('ram_total_mb')} MB")
        if job:
            print(f"job {job.get('job_id')}: state={job.get('state')} "
                  f"pid={job.get('pid')} exit={job.get('exit_code')}")
            if job.get("started_at_ist"):
                print(f"  started {job.get('started_at_ist')} IST")
            if job.get("ended_at_ist"):
                print(f"  ended   {job.get('ended_at_ist')} IST")
            if job.get("error"):
                print(f"  error: {job.get('error')}")
            tail = job.get("log_tail") or []
            if tail:
                print("  last log lines:")
                for line in tail[-5:]:
                    print(f"    {line}")
    if job and job.get("state") in ("failed", "killed"):
        return EXIT_JOB_FAILED
    return EXIT_OK


def cmd_logs(args):
    try:
        text = _cat(jobs_path(args.read_remote, args.base, "logs", f"{args.job_id}.log"))
    except RuntimeError as exc:
        return _fail(str(exc))
    lines = text.splitlines()
    tail = lines[-args.tail:] if args.tail and args.tail > 0 else lines
    for line in tail:
        print(line)
    return EXIT_OK


def cmd_stop(args):
    try:
        _touch_control(f"{args.job_id}.STOP", args.remote, args.base)
    except (OSError, RuntimeError) as exc:
        return _fail(str(exc))
    print(f"stop requested for job {args.job_id} (SIGTERM, then SIGKILL after 60 s)")
    return EXIT_OK


def cmd_unassign(args):
    try:
        _touch_control("UNASSIGN", args.remote, args.base)
    except (OSError, RuntimeError) as exc:
        return _fail(str(exc))
    print("unassign requested: the runner unassigns the runtime once no job is running")
    return EXIT_OK


def build_parser():
    parser = argparse.ArgumentParser(
        prog="colab_jobs",
        description="Drive job queue CLI (W8): submit/monitor Colab jobs with rclone only.")
    parser.add_argument("--remote", default=WRITE_REMOTE_DEFAULT,
                        help="write remote (default gdrive:)")
    parser.add_argument("--read-remote", default=READ_REMOTE_DEFAULT,
                        help="read remote (default gdrive_ro:)")
    parser.add_argument("--base", default=DEFAULT_BASE,
                        help="colab folder on Drive (default InfoDiffusion_archive/colab)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("submit", help="upload a script + spec into jobs/inbox/")
    p.add_argument("--script", required=True,
                   help="local file, or repo path@commit (e.g. colab/x.py@<sha>)")
    p.add_argument("--job-id", default=None)
    p.add_argument("--submitted-by", default="agent")
    p.add_argument("--gpu", default="none", choices=list(VALID_GPU))
    p.add_argument("--priority", default=DEFAULT_PRIORITY, type=lambda s: str(s).upper(),
                   choices=list(VALID_PRIORITY),
                   help="queue priority: P0 primary, P1 default, P2 filler (T-322)")
    p.add_argument("--arg", action="append", default=[],
                   help="one script argument (repeatable)")
    p.add_argument("--env", action="append", default=[], help="KEY=VALUE (repeatable)")
    p.add_argument("--pip", action="append", default=[], help="one pip package (repeatable)")
    p.add_argument("--max-hours", type=float, default=12.0)
    p.set_defaults(func=cmd_submit)

    p = sub.add_parser("status", help="runner heartbeat + optional job status")
    p.add_argument("job_id", nargs="?", default=None)
    p.add_argument("--json", action="store_true", dest="as_json")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("logs", help="tail a job log")
    p.add_argument("job_id")
    p.add_argument("--tail", type=int, default=100)
    p.set_defaults(func=cmd_logs)

    p = sub.add_parser("stop", help="SIGTERM one job (SIGKILL after 60 s)")
    p.add_argument("job_id")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("unassign", help="unassign the runtime once idle")
    p.set_defaults(func=cmd_unassign)
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # Colab logs carry UTF-8 (progress bars); Windows consoles default to cp1252
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
