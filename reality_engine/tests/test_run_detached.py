"""Tests for reality_engine/scripts/run_detached.py (T-317).

Every job runs under a tmp_path jobs root and every CLI subprocess gets
REALITY_DATA_ROOT pointed at an empty temp dir, so nothing here touches the
live stores (T-255). The jobs are real detached processes on purpose: the
start command must return while the job is still running, and the job must
finish after the launching process has exited.

Run: python -m pytest reality_engine/tests/test_run_detached.py -q
(with REALITY_DATA_ROOT set to an empty temp directory).
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_FIELDS = {
    "job_id", "cmd", "cwd", "pid", "state",
    "started_utc", "ended_utc", "exit_code", "log", "host",
}


def _cli(tmp_path, *args, env_extra=None):
    """Run the run_detached CLI in a subprocess, isolated from the live stores."""
    env = dict(os.environ)
    env.pop("RUN_DETACHED_ROOT", None)
    data_root = tmp_path / "reality_data_root"
    data_root.mkdir(parents=True, exist_ok=True)
    env["REALITY_DATA_ROOT"] = str(data_root)
    env["REALITY_ENGINE_DATA_DIR"] = str(data_root)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + existing if existing else "")
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "reality_engine.scripts.run_detached", *args],
        capture_output=True, text=True, timeout=30, env=env, cwd=str(REPO_ROOT),
    )


def _start(tmp_path, root, job_id, code, extra_args=(), env_extra=None, use_root_flag=True,
           launcher="popen"):
    args = ["start", "--job-id", job_id]
    if use_root_flag:
        args += ["--jobs-root", str(root)]
    if launcher is not None:
        args += ["--launcher", launcher]
    args += list(extra_args)
    args += ["--", sys.executable, "-c", code]
    return _cli(tmp_path, *args, env_extra=env_extra)


def _read_status(root, job_id):
    return json.loads((root / job_id / "status.json").read_text(encoding="utf-8"))


def _poll_until(root, job_id, want_states, timeout=20.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        path = root / job_id / "status.json"
        if path.is_file():
            try:
                last = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                last = None
            if last is not None and last.get("state") in want_states:
                return last
        time.sleep(0.1)
    raise AssertionError(f"job {job_id!r} never reached {want_states}; last status: {last!r}")


def test_start_returns_immediately_and_completes_done(tmp_path):
    root = tmp_path / "jobs"
    t0 = time.monotonic()
    res = _start(tmp_path, root, "ok-job", "import time;time.sleep(3);print('ok')")
    elapsed = time.monotonic() - t0
    assert res.returncode == 0, res.stderr
    assert elapsed < 2.5, f"start blocked for {elapsed:.2f}s instead of returning at once"

    lines = [line for line in res.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, f"start must print exactly one JSON line, got: {res.stdout!r}"
    started = json.loads(lines[0])
    assert started["job_id"] == "ok-job"
    assert started["state"] == "running"
    assert isinstance(started["pid"], int) and started["pid"] > 0

    data = _poll_until(root, "ok-job", {"done"}, timeout=20)
    assert data["exit_code"] == 0
    assert set(data) == EXPECTED_FIELDS
    assert data["pid"] == started["pid"]
    assert data["ended_utc"] is not None
    assert "ok" in (root / "ok-job" / "log.txt").read_text(encoding="utf-8")

    res_status = _cli(tmp_path, "status", "--job-id", "ok-job", "--jobs-root", str(root))
    assert res_status.returncode == 0, res_status.stderr
    assert json.loads(res_status.stdout)["state"] == "done"


def test_failing_command_records_failed_state_and_exit_code(tmp_path):
    root = tmp_path / "jobs"
    res = _start(
        tmp_path, root, "bad-job",
        "import sys;print('boom', file=sys.stderr);sys.exit(3)",
    )
    assert res.returncode == 0, res.stderr

    data = _poll_until(root, "bad-job", {"failed"}, timeout=20)
    assert data["exit_code"] == 3
    assert set(data) == EXPECTED_FIELDS
    assert "boom" in (root / "bad-job" / "log.txt").read_text(encoding="utf-8")


def test_duplicate_running_job_id_is_refused(tmp_path):
    root = tmp_path / "jobs"
    res = _start(tmp_path, root, "dup-job", "import time;time.sleep(4);print('done')")
    assert res.returncode == 0, res.stderr
    # Wait until the supervisor has published its real pid.
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        data = _read_status(root, "dup-job")
        if data.get("state") == "running" and isinstance(data.get("pid"), int):
            break
        time.sleep(0.1)
    else:
        raise AssertionError("supervisor never published a running status with a pid")

    again = _start(tmp_path, root, "dup-job", "print('second')")
    assert again.returncode != 0
    assert "already running" in again.stderr

    data = _poll_until(root, "dup-job", {"done"}, timeout=20)
    assert data["exit_code"] == 0


def test_status_file_is_always_valid_json_while_running(tmp_path):
    """Atomicity: readers only ever see complete status.json documents."""
    root = tmp_path / "jobs"
    res = _start(tmp_path, root, "atomic-job", "import time;time.sleep(2);print('ok')")
    assert res.returncode == 0, res.stderr

    path = root / "atomic-job" / "status.json"
    deadline = time.monotonic() + 20
    reads = 0
    data = None
    while time.monotonic() < deadline:
        try:
            raw = path.read_bytes()
        except OSError:
            time.sleep(0.01)
            continue  # transient while the supervisor boots; JSON errors below still fail
        data = json.loads(raw.decode("utf-8"))  # must never raise: no torn writes
        assert set(data) == EXPECTED_FIELDS
        reads += 1
        if data["state"] == "done":
            break
        time.sleep(0.01)
    assert data is not None and data["state"] == "done", f"last status: {data!r}"
    assert reads >= 10, f"too few status reads to prove atomicity: {reads}"
    assert not list((root / "atomic-job").glob("*.tmp*")), "temp status files left behind"


def test_jobs_root_from_env_and_list_command(tmp_path):
    root = tmp_path / "env-jobs"
    res = _start(
        tmp_path, root, "env-job", "import time;time.sleep(1);print('ok')",
        env_extra={"RUN_DETACHED_ROOT": str(root)}, use_root_flag=False,
    )
    assert res.returncode == 0, res.stderr
    _poll_until(root, "env-job", {"done"}, timeout=20)

    res_list = _cli(tmp_path, "list", env_extra={"RUN_DETACHED_ROOT": str(root)})
    assert res_list.returncode == 0, res_list.stderr
    entries = json.loads(res_list.stdout)
    by_id = {entry["job_id"]: entry for entry in entries}
    assert by_id["env-job"]["state"] == "done"

    empty_root = tmp_path / "no-jobs-here"
    res_empty = _cli(tmp_path, "list", "--jobs-root", str(empty_root))
    assert res_empty.returncode == 0, res_empty.stderr
    assert json.loads(res_empty.stdout) == []


def test_status_unknown_job_fails(tmp_path):
    root = tmp_path / "jobs"
    res = _cli(tmp_path, "status", "--job-id", "never-started", "--jobs-root", str(root))
    assert res.returncode != 0


def test_status_marks_lost_when_recorded_pid_is_dead(tmp_path):
    root = tmp_path / "jobs"
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    dead_pid = proc.pid

    job_dir = root / "ghost-job"
    job_dir.mkdir(parents=True)
    fake = {
        "job_id": "ghost-job",
        "cmd": [sys.executable, "-c", "pass"],
        "cwd": str(tmp_path),
        "pid": dead_pid,
        "state": "running",
        "started_utc": "2026-12-11T00:00:00+00:00",
        "ended_utc": None,
        "exit_code": None,
        "log": str(job_dir / "log.txt"),
        "host": "test-host",
    }
    (job_dir / "status.json").write_text(json.dumps(fake), encoding="utf-8")

    res = _cli(tmp_path, "status", "--job-id", "ghost-job", "--jobs-root", str(root))
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["state"] == "lost"
    # The marking is print-only: the file on disk still says running.
    assert _read_status(root, "ghost-job")["state"] == "running"


def test_invalid_job_id_and_missing_command_are_refused(tmp_path):
    root = tmp_path / "jobs"
    res = _start(tmp_path, root, "../evil", "print('x')")
    assert res.returncode != 0
    assert not (tmp_path / "evil").exists()

    res_no_cmd = _cli(
        tmp_path, "start", "--job-id", "empty-job", "--jobs-root", str(root), "--",
    )
    assert res_no_cmd.returncode != 0


def test_env_and_cwd_are_passed_to_the_command(tmp_path):
    root = tmp_path / "jobs"
    work = tmp_path / "workdir"
    work.mkdir()
    res = _start(
        tmp_path, root, "envcwd-job",
        "import os;print(os.environ.get('RD_MARKER', ''));print(os.getcwd())",
        extra_args=["--cwd", str(work), "--env", "RD_MARKER=hello317"],
    )
    assert res.returncode == 0, res.stderr

    data = _poll_until(root, "envcwd-job", {"done"}, timeout=20)
    assert data["cwd"] == str(work)
    log_text = (root / "envcwd-job" / "log.txt").read_text(encoding="utf-8")
    assert "hello317" in log_text
    assert str(work) in log_text


@pytest.mark.skipif(sys.platform != "win32", reason="schtasks launcher is Windows-only")
def test_schtasks_launcher_completes_and_deletes_task(tmp_path):
    """schtasks starts the supervisor outside the launching session's process tree.

    The supervisor deletes its own scheduled task once running; this test also
    proves deleting the task does not stop the already-running instance: the
    5 s job runs to completion after the delete.
    """
    root = tmp_path / "jobs"
    res = _start(
        tmp_path, root, "schtasks-job",
        "import time;time.sleep(5);print('schtasks-ok')",
        launcher="schtasks",
    )
    assert res.returncode == 0, res.stderr
    lines = [line for line in res.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, f"start must print exactly one JSON line, got: {res.stdout!r}"
    started = json.loads(lines[0])
    assert started["job_id"] == "schtasks-job"
    assert started["state"] == "running"
    assert isinstance(started["pid"], int) and started["pid"] > 0
    assert (root / "schtasks-job" / "launch.cmd").is_file()

    data = _poll_until(root, "schtasks-job", {"done"}, timeout=60)
    assert data["exit_code"] == 0
    assert set(data) == EXPECTED_FIELDS
    assert data["pid"] == started["pid"]
    assert "schtasks-ok" in (root / "schtasks-job" / "log.txt").read_text(encoding="utf-8")

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        query = subprocess.run(
            ["schtasks", "/Query", "/TN", "RE_job_schtasks-job"],
            capture_output=True, text=True, timeout=30,
        )
        if query.returncode != 0:
            break
        time.sleep(0.5)
    else:
        raise AssertionError("scheduled task RE_job_schtasks-job still exists after job done")
