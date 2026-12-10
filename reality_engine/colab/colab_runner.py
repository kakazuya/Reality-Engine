#!/usr/bin/env python3
"""Drive job-queue runner for Colab (W8, 10 Dec 2026).

Runs INSIDE Colab as a nohup background process (started once by
colab/colab_runner.ipynb). It polls ``<colab>/jobs/inbox/*.json`` on the
shared Drive folder, runs each submitted script as a background process,
and writes logs/status back to Drive so any agent can monitor it with
rclone only (reality_engine/scripts/colab_jobs.py). No browser driving,
no MCP. Standard library only: this file is copied verbatim into the
notebook (a test asserts the two texts match).

Job spec (JSON in jobs/inbox/<job_id>.json):
    {"job_id": str, "submitted_by": str,
     "script": "name.py"  (a file under jobs/scripts/)
               | {"repo_commit": "<sha>", "path": "colab/x.py"},
     "args": [str], "env": {str: str}, "pip": [str],
     "gpu": "heavy" | "light" | "none", "max_hours": float,
     "priority": "P0" | "P1" | "P2" (optional; default "P1";
     T-322: queued jobs start highest-priority first, ties by file
     mtime; a running P2 heavy job yields its GPU slot to a queued
     P0/P1 heavy job -- SIGTERM, spec re-queued under the same job_id,
     resumable jobs resume from their last checkpoint),
     "submitted_at": "<UTC ISO>" (optional; queue order uses file mtime)}

Control files in jobs/control/:
    <job_id>.STOP   SIGTERM the job, SIGKILL after 60 s.
    RUNNER.STOP     stop the runner after the current jobs finish.
    UNASSIGN        when no job is running, call runtime.unassign().

Layout under <colab>/jobs/: inbox/ running/ scripts/ logs/ status/
control/, plus runner.json (heartbeat, every 20 s). Job status is
written to status/<job_id>.json every 30 s and on every transition.
Secrets are never printed or stored: env values are never logged
(only keys), and status files carry no env values.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
IST = timezone(timedelta(hours=5, minutes=30), name="IST")
DEFAULT_REPO_URL = "https://github.com/kakazuya/Reality-Engine.git"
JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
VALID_GPU = ("heavy", "light", "none")
VALID_PRIORITY = ("P0", "P1", "P2")
DEFAULT_PRIORITY = "P1"
PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2}
JOB_DIRS = ("inbox", "running", "scripts", "logs", "status", "control")


def normalize_priority(value):
    """Canonical priority label; missing/invalid values fall back to P1.

    Fallback (not an error) keeps specs queued before T-322 runnable.
    The submit CLI validates strictly instead (see colab_jobs.build_spec).
    """
    label = str(value or "").strip().upper()
    return label if label in PRIORITY_RANK else DEFAULT_PRIORITY


def priority_rank(value):
    """Sort rank for a priority label: P0 first, then P1, then P2."""
    return PRIORITY_RANK[normalize_priority(value)]


def utc_now():
    return datetime.now(UTC)


def iso_utc(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_ist(dt):
    return dt.astimezone(IST).strftime("%Y-%m-%dT%H:%M:%S+05:30")


def atomic_write_json(path, data):
    """Write JSON via a temp sibling + rename (readers never see a partial file)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_last_lines(path, count=40):
    """Last `count` lines of a (possibly large) log file, read from the tail."""
    path = Path(path)
    if not path.exists():
        return []
    size = path.stat().st_size
    chunk = 65536
    data = b""
    pos = size
    while pos > 0 and data.count(b"\n") <= count:
        pos = max(0, pos - chunk)
        with open(path, "rb") as fh:
            fh.seek(pos)
            data = fh.read(size - pos) + data
        if pos == 0:
            break
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[-count:]


def gpu_info():
    """nvidia-smi summary {name, util_pct, mem_used_mb, mem_total_mb} or None."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    parts = [p.strip() for p in out.stdout.strip().splitlines()[0].split(",")]
    if len(parts) < 4:
        return None

    def _num(text):
        try:
            return float(text)
        except ValueError:
            return None

    return {"name": parts[0], "util_pct": _num(parts[1]),
            "mem_used_mb": _num(parts[2]), "mem_total_mb": _num(parts[3])}


def cpu_ram_info():
    """{cpu_pct, ram_used_mb, ram_total_mb}; cpu_pct is loadavg-based, else None."""
    info = {"cpu_pct": None, "ram_used_mb": None, "ram_total_mb": None}
    try:
        load = os.getloadavg()[0]
        info["cpu_pct"] = round(100.0 * load / max(1, os.cpu_count() or 1), 1)
    except (AttributeError, OSError):
        pass
    meminfo = Path("/proc/meminfo")
    try:
        values = {}
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            key, _, rest = line.partition(":")
            values[key.strip()] = int(rest.split()[0])  # KiB
        total = values.get("MemTotal")
        avail = values.get("MemAvailable")
        if total:
            info["ram_total_mb"] = round(total / 1024)
            info["ram_used_mb"] = round((total - (avail or 0)) / 1024)
    except (OSError, ValueError, IndexError):
        pass
    return info


def resources():
    out = cpu_ram_info()
    out["gpu"] = gpu_info()
    return out


def default_work_root():
    if Path("/content").exists():
        return Path("/content/colab_job_work")
    return Path(__file__).resolve().parent / "job_work"


def default_unassign():
    """Call google.colab.runtime.unassign() when running in Colab."""
    from google.colab import runtime  # local import: only exists in Colab
    runtime.unassign()


def terminate_group(proc, sig=signal.SIGTERM):
    """Signal a job's process group; fall back to the single process."""
    try:
        os.killpg(os.getpgid(proc.pid), sig)
        return
    except (AttributeError, ProcessLookupError, PermissionError, OSError):
        pass
    try:
        if sig == signal.SIGTERM:
            proc.terminate()
        else:
            proc.kill()
    except ProcessLookupError:
        pass


class Job:
    """One running job: its spec plus the live subprocess bookkeeping."""

    def __init__(self, spec, spec_path):
        self.spec = spec
        self.job_id = spec["job_id"]
        self.spec_path = Path(spec_path)
        self.proc = None
        self.log_path = None
        self.started_at = None
        self.ended_at = None
        self.exit_code = None
        self.state = "queued"
        self.error = None
        self.stop_requested = False
        self.yield_requested = False
        self.term_sent_at = None

    @property
    def gpu_class(self):
        return str(self.spec.get("gpu") or "none").lower()

    @property
    def priority(self):
        return normalize_priority(self.spec.get("priority"))

    def status_dict(self, res=None):
        now = utc_now()
        data = {
            "job_id": self.job_id,
            "submitted_by": self.spec.get("submitted_by"),
            "state": self.state,
            "pid": self.proc.pid if self.proc else None,
            "gpu": self.spec.get("gpu"),
            "priority": self.priority,
            "script": self.spec.get("script"),
            "args": self.spec.get("args") or [],
            "env_keys": sorted((self.spec.get("env") or {}).keys()),
            "pip": self.spec.get("pip") or [],
            "submitted_at": self.spec.get("submitted_at"),
            "started_at_utc": iso_utc(self.started_at) if self.started_at else None,
            "started_at_ist": iso_ist(self.started_at) if self.started_at else None,
            "ended_at_utc": iso_utc(self.ended_at) if self.ended_at else None,
            "ended_at_ist": iso_ist(self.ended_at) if self.ended_at else None,
            "updated_at_utc": iso_utc(now),
            "updated_at_ist": iso_ist(now),
            "exit_code": self.exit_code,
            "error": self.error,
            "log_tail": read_last_lines(self.log_path, 40) if self.log_path else [],
        }
        if res is not None:
            data["resources"] = res
        return data


class DriveJobRunner:
    """Polls a Drive jobs/ folder and runs queued scripts."""

    def __init__(self, colab_dir, poll_seconds=20.0, status_seconds=30.0,
                 heartbeat_seconds=20.0, work_root=None, repo_url=None,
                 unassign_fn=None, python_exe=None, kill_grace_seconds=60.0):
        self.colab_dir = Path(colab_dir)
        self.jobs_dir = self.colab_dir / "jobs"
        self.poll_seconds = poll_seconds
        self.status_seconds = status_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.work_root = Path(work_root) if work_root else default_work_root()
        self.repo_url = repo_url or os.environ.get("COLAB_RUNNER_REPO_URL", DEFAULT_REPO_URL)
        self._unassign_fn = unassign_fn
        self.python_exe = python_exe or sys.executable
        self.kill_grace_seconds = kill_grace_seconds
        self.running = {}        # job_id -> Job (launched)
        self.queued = {}         # job_id -> Job (seen, waiting for the GPU rule)
        self.finished = {}       # job_id -> Job (kept for late status writes)
        self.stop_after_current = False
        self.unassign_pending = False
        self._last_status_at = 0.0
        self._last_heartbeat_at = 0.0

    # -- layout ---------------------------------------------------------

    def ensure_dirs(self):
        for name in JOB_DIRS:
            (self.jobs_dir / name).mkdir(parents=True, exist_ok=True)
        self.work_root.mkdir(parents=True, exist_ok=True)

    @property
    def control_dir(self):
        return self.jobs_dir / "control"

    # -- heartbeat / status ---------------------------------------------

    def write_heartbeat(self):
        gpu = gpu_info()
        res = cpu_ram_info()
        atomic_write_json(self.jobs_dir / "runner.json", {
            "runner_pid": os.getpid(),
            "updated_at_utc": iso_utc(utc_now()),
            "updated_at_ist": iso_ist(utc_now()),
            "jobs_running": sorted(self.running),
            "jobs_queued": sorted(
                self.queued,
                key=lambda jid: (priority_rank(self.queued[jid].spec.get("priority")), jid)),
            "runtime_type": gpu["name"] if gpu else "CPU",
            "gpu": gpu,
            "cpu_pct": res["cpu_pct"],
            "ram_used_mb": res["ram_used_mb"],
            "ram_total_mb": res["ram_total_mb"],
        })
        self._last_heartbeat_at = time.monotonic()

    def write_status(self, job, res=None):
        atomic_write_json(self.jobs_dir / "status" / f"{job.job_id}.json",
                          job.status_dict(res=res))

    def write_all_status(self, force=False):
        now = time.monotonic()
        if not force and now - self._last_status_at < self.status_seconds:
            return
        self._last_status_at = now
        res = resources()
        for job in list(self.running.values()) + list(self.queued.values()):
            self.write_status(job, res=res)

    # -- script resolution / pip -----------------------------------------

    def resolve_script(self, spec):
        """Return (script_path, cwd) for a spec's script entry."""
        script = spec.get("script")
        if isinstance(script, dict):  # pinned repo commit
            commit = str(script.get("repo_commit") or "")
            rel = str(script.get("path") or "")
            if not commit or not rel or ".." in Path(rel).parts:
                raise ValueError(f"bad repo script spec: {script!r}")
            checkout = self._repo_checkout(commit)
            target = checkout / rel
            if not target.is_file():
                raise FileNotFoundError(f"repo script not found at commit: {rel}")
            return target, checkout
        name = str(script or "")
        if not name or Path(name).name != name:
            raise ValueError(f"bad script name (must sit under jobs/scripts/): {script!r}")
        src = self.jobs_dir / "scripts" / name
        if not src.is_file():
            raise FileNotFoundError(f"script not found under jobs/scripts/: {name}")
        dest_dir = self.work_root / spec["job_id"]
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / name
        shutil.copyfile(src, dest)
        return dest, dest_dir

    def _repo_checkout(self, commit):
        cache = self.work_root / "repo_cache"
        cache.mkdir(parents=True, exist_ok=True)
        dest = cache / commit[:12]
        if not (dest / ".git").exists():
            if dest.exists():
                shutil.rmtree(dest)
            subprocess.run(["git", "clone", "--quiet", self.repo_url, str(dest)],
                           check=True, capture_output=True, text=True, timeout=1200)
        subprocess.run(["git", "-C", str(dest), "checkout", "--quiet", commit],
                       check=True, capture_output=True, text=True, timeout=300)
        return dest

    def ensure_pip(self, spec, job_id, log_path):
        """pip-install the spec packages once per unique package set."""
        packages = [str(p) for p in (spec.get("pip") or [])]
        if not packages:
            return True
        key = hashlib.sha256("\n".join(packages).encode("utf-8")).hexdigest()[:16]
        marker = self.work_root / "pip_cache" / f"{key}.ok"
        marker.parent.mkdir(parents=True, exist_ok=True)
        if marker.exists():
            return True
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(f"[runner] pip install: {' '.join(packages)}\n")
            log.flush()
            proc = subprocess.run(
                [self.python_exe, "-m", "pip", "install", "--quiet", *packages],
                stdout=log, stderr=subprocess.STDOUT, timeout=1800)
        if proc.returncode != 0:
            return False
        marker.write_text("ok\n", encoding="utf-8")
        return True

    # -- lifecycle --------------------------------------------------------

    def heavy_busy(self):
        return any(job.gpu_class == "heavy" for job in self.running.values())

    def can_start(self, spec):
        """GPU rule: at most one heavy job; light/none run alongside."""
        if str(spec.get("gpu") or "none").lower() == "heavy":
            return not self.heavy_busy()
        return True

    def start_job(self, job):
        """Move the spec to running/, pip-install, launch the script."""
        spec = job.spec
        running_path = self.jobs_dir / "running" / f"{job.job_id}.json"
        os.replace(job.spec_path, running_path)  # same Drive tree: atomic rename
        job.spec_path = running_path
        job.log_path = self.jobs_dir / "logs" / f"{job.job_id}.log"
        job.log_path.touch(exist_ok=True)
        try:
            if not self.ensure_pip(spec, job.job_id, job.log_path):
                raise RuntimeError("pip install failed (see job log)")
            script_path, cwd = self.resolve_script(spec)
        except Exception as exc:  # setup failure: job never launches
            job.state = "failed"
            job.error = f"{type(exc).__name__}: {exc}"[:500]
            job.ended_at = utc_now()
            with open(job.log_path, "a", encoding="utf-8") as log:
                log.write(f"[runner] setup failed: {job.error}\n")
            self.write_status(job)
            self.finished[job.job_id] = job
            return False
        env = dict(os.environ)
        for key, value in (spec.get("env") or {}).items():
            env[str(key)] = str(value)
        args = [str(a) for a in (spec.get("args") or [])]
        with open(job.log_path, "a", encoding="utf-8") as log:
            log.write(f"[runner] job {job.job_id} starting: {script_path} {' '.join(args)}\n")
            if spec.get("env"):
                log.write(f"[runner] env keys: {', '.join(sorted(spec['env']))}\n")
            log.flush()
            proc = subprocess.Popen(
                [self.python_exe, str(script_path), *args],
                stdout=log, stderr=subprocess.STDOUT,
                cwd=str(cwd), env=env, start_new_session=True)
        job.proc = proc
        job.started_at = utc_now()
        job.state = "running"
        self.running[job.job_id] = job
        self.queued.pop(job.job_id, None)
        self.write_status(job, res=resources())
        return True

    def finish_job(self, job, state):
        job.state = state
        job.ended_at = utc_now()
        if job.proc is not None:
            job.exit_code = job.proc.returncode
        self.running.pop(job.job_id, None)
        self.finished[job.job_id] = job
        self.write_status(job, res=resources())

    def scan_inbox(self):
        """Start every inbox spec the GPU rule allows.

        Order (T-322): highest priority first (P0, then P1, then P2),
        submission time (file mtime) breaking ties within a priority.
        """
        inbox = self.jobs_dir / "inbox"
        entries = []
        for path in inbox.glob("*.json"):
            try:
                spec = read_json(path)
                mtime = path.stat().st_mtime
            except (OSError, ValueError):
                continue  # still uploading, or corrupt: retry next poll
            entries.append((priority_rank(spec.get("priority")), mtime, path.name, path, spec))
        entries.sort(key=lambda e: (e[0], e[1], e[2]))
        for _rank, _mtime, _name, path, spec in entries:
            job_id = str(spec.get("job_id") or path.stem)
            if not JOB_ID_RE.match(job_id) or job_id in self.running or job_id in self.finished:
                continue
            spec["job_id"] = job_id
            if not self.can_start(spec):
                if job_id not in self.queued:
                    job = Job(spec, path)
                    self.queued[job_id] = job
                    self.write_status(job)
                continue
            job = self.queued.pop(job_id, None) or Job(spec, path)
            job.spec = spec
            self.start_job(job)

    def poll_running(self):
        """Collect finished jobs; enforce STOP/yield grace and max_hours."""
        for job in list(self.running.values()):
            proc = job.proc
            if proc is None:
                continue
            rc = proc.poll()
            if rc is None:
                if (job.stop_requested or job.yield_requested) \
                        and job.term_sent_at is not None:
                    if time.monotonic() - job.term_sent_at >= self.kill_grace_seconds:
                        terminate_group(proc, signal.SIGKILL)
                self._enforce_timeout(job)
                continue
            if job.yield_requested:
                self.requeue_yielded(job)
            elif job.stop_requested:
                self.finish_job(job, "killed")
            elif rc == 0:
                self.finish_job(job, "done")
            else:
                self.finish_job(job, "failed")

    def request_yield(self, job, reason="yielding to higher-priority job"):
        """SIGTERM a running P2 job so it stops at its next checkpoint.

        Checkpointed/resumable jobs (e.g. the OCR worker, which flushes
        shards periodically) lose only work since their last flush; the
        spec is re-queued on exit (requeue_yielded), never marked failed.
        """
        if job.yield_requested or job.stop_requested or job.proc is None:
            return
        job.yield_requested = True
        job.term_sent_at = time.monotonic()
        job.error = reason
        terminate_group(job.proc, signal.SIGTERM)
        if job.log_path is not None:
            with open(job.log_path, "a", encoding="utf-8") as log:
                log.write(f"[runner] SIGTERM sent (yield: {reason}); SIGKILL after "
                          f"{self.kill_grace_seconds:.0f} s; job will be re-queued\n")

    def maybe_yield(self):
        """Yield running P2 heavy jobs to queued P0/P1 heavy jobs (T-322).

        Only the contended case preempts: a queued higher-priority heavy
        job cannot start while a P2 heavy job holds the single GPU slot
        (light/none jobs can always run alongside, so they never force
        a yield). P0/P1 jobs never yield.
        """
        higher = [job for job in self.queued.values()
                  if priority_rank(job.spec.get("priority")) < PRIORITY_RANK["P2"]]
        if not higher:
            return []
        yielded = []
        for job in list(self.running.values()):
            if job.priority != "P2" or job.gpu_class != "heavy":
                continue
            if job.yield_requested or job.stop_requested:
                continue
            for queued in higher:
                if queued.gpu_class == "heavy" and queued.job_id not in self.running:
                    self.request_yield(
                        job,
                        reason=f"yielding GPU slot to queued {queued.priority} job {queued.job_id}")
                    yielded.append(job)
                    break
        return yielded

    def requeue_yielded(self, job):
        """Move a yielded job's spec back to inbox/ under the same job_id."""
        if job.proc is not None:
            job.exit_code = job.proc.returncode
        job.state = "queued"
        job.ended_at = utc_now()
        job.started_at = None
        job.proc = None
        job.yield_requested = False
        job.stop_requested = False
        job.term_sent_at = None
        self.running.pop(job.job_id, None)
        dest = self.jobs_dir / "inbox" / f"{job.job_id}.json"
        try:
            os.replace(job.spec_path, dest)
            job.spec_path = dest
        except OSError:
            try:
                shutil.copyfile(job.spec_path, dest)
                job.spec_path = dest
            except OSError as exc:
                job.state = "failed"
                job.error = f"yielded but spec could not be re-queued: {exc}"[:500]
                self.finished[job.job_id] = job
                self.write_status(job)
                return
        self.queued[job.job_id] = job
        self.write_status(job)

    def _enforce_timeout(self, job):
        if job.yield_requested:
            return
        max_hours = job.spec.get("max_hours")
        if not max_hours or not job.started_at:
            return
        if (utc_now() - job.started_at).total_seconds() <= float(max_hours) * 3600:
            return
        job.error = f"exceeded max_hours={max_hours}"
        self.request_stop(job, reason="timeout")

    def request_stop(self, job, reason="stop requested"):
        if job.stop_requested or job.yield_requested or job.proc is None:
            return
        job.stop_requested = True
        job.term_sent_at = time.monotonic()
        job.error = reason
        terminate_group(job.proc, signal.SIGTERM)
        with open(job.log_path, "a", encoding="utf-8") as log:
            log.write(f"[runner] SIGTERM sent ({reason}); SIGKILL after "
                      f"{self.kill_grace_seconds:.0f} s\n")

    # -- control files ------------------------------------------------------

    def check_control(self):
        control = self.control_dir
        for stop_file in sorted(control.glob("*.STOP")):
            name = stop_file.stem
            if name == "RUNNER":
                self.stop_after_current = True
                stop_file.unlink(missing_ok=True)
                continue
            job = self.running.get(name)
            if job is not None:
                self.request_stop(job, reason="STOP file")
                stop_file.unlink(missing_ok=True)
            elif name in self.queued:
                job = self.queued.pop(name)
                job.state = "killed"
                job.ended_at = utc_now()
                job.error = "STOP file while queued"
                self.finished[name] = job
                self.write_status(job)
                stop_file.unlink(missing_ok=True)
            # unknown/finished job: leave the file; a later job may reuse the id
        if (control / "UNASSIGN").exists():
            self.unassign_pending = True

    def maybe_unassign(self):
        if not self.unassign_pending or self.running:
            return False
        self.unassign_pending = False
        (self.control_dir / "UNASSIGN").unlink(missing_ok=True)
        try:
            if self._unassign_fn is not None:
                self._unassign_fn()
            else:
                default_unassign()
        except ImportError:
            print("[runner] UNASSIGN requested but google.colab is unavailable; "
                  "runtime left assigned", flush=True)
        except Exception as exc:  # never crash the runner over unassign
            print(f"[runner] unassign failed: {type(exc).__name__}: {exc}", flush=True)
        return True

    # -- main loop ------------------------------------------------------------

    def run_once(self):
        """One poll cycle: control, reap, start queued, heartbeat/status."""
        self.ensure_dirs()
        self.check_control()
        self.poll_running()
        self.scan_inbox()
        self.maybe_yield()
        self.write_all_status()
        if time.monotonic() - self._last_heartbeat_at >= self.heartbeat_seconds:
            self.write_heartbeat()
        self.maybe_unassign()

    def idle(self):
        return not self.running and not self.queued

    def run_forever(self, max_cycles=None):
        self.ensure_dirs()
        self.write_heartbeat()
        cycles = 0
        while True:
            self.run_once()
            cycles += 1
            if self.stop_after_current and not self.running:
                break
            if max_cycles is not None and cycles >= max_cycles:
                break
            time.sleep(self.poll_seconds)
        return 0


def resolve_default_colab_dir(environ=None):
    env = os.environ if environ is None else environ
    direct = env.get("REALITY_COLAB_DIR")
    if direct:
        return Path(direct)
    root = env.get("REALITY_COLAB_DRIVE_ROOT")
    if root:
        return Path(root) / "InfoDiffusion_archive/colab"
    return Path("/content/drive/MyDrive/InfoDiffusion_archive/colab")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Colab Drive job-queue runner (W8).")
    parser.add_argument("--colab-dir", default=None,
                        help="shared colab folder on the Drive mount "
                             "(default: REALITY_COLAB_DIR or the MyDrive path)")
    parser.add_argument("--poll-seconds", type=float, default=20.0)
    parser.add_argument("--status-seconds", type=float, default=30.0)
    parser.add_argument("--heartbeat-seconds", type=float, default=20.0)
    parser.add_argument("--work-root", default=None,
                        help="local scratch dir (default /content/colab_job_work)")
    parser.add_argument("--once", action="store_true", help="one poll cycle, then exit")
    args = parser.parse_args(argv)
    colab_dir = Path(args.colab_dir) if args.colab_dir else resolve_default_colab_dir()
    runner = DriveJobRunner(colab_dir, poll_seconds=args.poll_seconds,
                            status_seconds=args.status_seconds,
                            heartbeat_seconds=args.heartbeat_seconds,
                            work_root=args.work_root)
    print(f"[runner] colab dir: {colab_dir} (pid {os.getpid()})", flush=True)
    if args.once:
        runner.run_once()
        return 0
    return runner.run_forever()


if __name__ == "__main__":
    sys.exit(main())
