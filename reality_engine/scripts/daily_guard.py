"""Windows supervisor. The job contains every writer, including rclone and patrol."""

import json
import mmap
import msvcrt
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psutil
import win32job as jobs

LIMIT = 1_500_000_000
HEADROOM = 64_000_000
NO_WINDOW = subprocess.CREATE_NO_WINDOW


def atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf8") as f:
        json.dump(value, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


@contextmanager
def lock(path: Path) -> Iterator[None]:
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError("writer already active") from exc
        yield


def step(name: str, seconds: float = 90) -> None:
    """Publish a monotonic deadline to the independent watchdog before entering a step."""
    key = os.environ.get("DAILY_WATCH")
    if key:
        with mmap.mmap(-1, 256, tagname=key) as shared:
            shared[8:] = name.encode("ascii")[:248].ljust(248, b" ")
            shared[:8] = int((time.monotonic() + seconds) * 1000).to_bytes(8, "little")


@contextmanager
def worker_output() -> Iterator[object]:
    """Where the worker prints. Under pythonw there is no standard output: the child then got a pipe with
    no reader and ended with 120 whatever it returned. It writes to the file named by DAILY_LOG instead."""
    if sys.__stdout__ is not None:
        yield None
        return
    name = os.environ.get("DAILY_LOG")
    if not name:
        yield subprocess.DEVNULL
        return
    path = Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab" if not path.exists() or path.stat().st_size < 1_000_000 else "wb") as out:
        yield out


def supervise(command: list[str], budget: int = LIMIT, seconds: float = 1200) -> tuple[int, int, str]:
    """Start Python behind a gate. No application code runs before job assignment."""
    start = time.monotonic()
    parent = psutil.Process()
    job = jobs.CreateJobObject(None, "")
    info = jobs.QueryInformationJobObject(job, jobs.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] = jobs.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    jobs.SetInformationJobObject(job, jobs.JobObjectExtendedLimitInformation, info)

    def written() -> int:
        tree = jobs.QueryInformationJobObject(job, jobs.JobObjectBasicAndIoAccountingInformation)
        return tree["IoInfo"]["WriteTransferCount"] + parent.io_counters().write_bytes - initial

    initial = parent.io_counters().write_bytes
    key = "daily-" + uuid.uuid4().hex
    gate = (
        "import sys,runpy\n"
        "if sys.stdin.buffer.read(1) != b'1': sys.exit(2)\n"
        "sys.argv.pop(0)\n"
        "runpy.run_module(sys.argv[0],run_name='__main__',alter_sys=True)"
    )
    reason = ""
    with mmap.mmap(-1, 256, tagname=key) as shared, worker_output() as output:
        shared[:8] = int((start + 30) * 1000).to_bytes(8, "little")
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", gate, *command],
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=output,
            creationflags=NO_WINDOW,
            env={**os.environ, "DAILY_WATCH": key},
        )
        try:
            jobs.AssignProcessToJobObject(job, int(child._handle))
            child.stdin.write(b"1")
            child.stdin.close()
            while True:
                done = child.poll() is not None
                now = time.monotonic()
                if written() >= budget - HEADROOM:
                    reason = "write limit"
                elif now - start >= seconds or now * 1000 >= int.from_bytes(shared[:8], "little"):
                    reason = "timeout " + shared[8:].decode().strip()
                if reason or done:
                    break
                time.sleep(0.02)
            # Charge any trailing descendants too, including a timed-out copy process.
            if (
                reason
                or jobs.QueryInformationJobObject(job, jobs.JobObjectBasicAccountingInformation)["ActiveProcesses"]
            ):
                jobs.TerminateJobObject(job, 2)
            child.wait(timeout=5)
            total = written()
            if total >= budget - HEADROOM:
                reason = "write limit"
            return (2 if reason else child.returncode), total, reason
        finally:
            job.Close()
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
