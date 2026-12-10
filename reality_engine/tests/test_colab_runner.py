"""W8 Drive job queue tests (offline, no Colab, no network).

Covers: the runner embedded in colab/colab_runner.ipynb matches
reality_engine/colab/colab_runner.py verbatim; the notebook resolver
skips an empty MyDrive decoy; the runner lifecycle against a temp
folder standing in for Drive (submit -> running -> done, failure exit
code, STOP file, heavy-job serialisation with light jobs alongside,
UNASSIGN only when idle with runtime.unassign mocked, RUNNER.STOP);
and the agent CLI's spec building with rclone mocked.

REALITY_DATA_ROOT must be empty (run from a worktree).
"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from reality_engine.colab.colab_runner import JOB_ID_RE, DriveJobRunner
from reality_engine.scripts import colab_jobs

REPO = Path(__file__).resolve().parents[2]
RUNNER_PY = REPO / "reality_engine/colab/colab_runner.py"
RUNNER_NB = REPO / "colab/colab_runner.ipynb"
RESOLVER_START = "# --- COLAB DRIVE RESOLVER (W8 runner): start ---"
RESOLVER_END = "# --- COLAB DRIVE RESOLVER (W8 runner): end ---"

HELLO = "import sys\nprint('hello from job')\nprint('args:', sys.argv[1:])\n"
FAIL = "import sys\nprint('about to fail')\nsys.exit(3)\n"
SLEEPER = (
    "import sys, time\n"
    "path = sys.argv[1]\n"
    "open(path + '.started', 'w').write('started')\n"
    "print('sleeping', flush=True)\n"
    "time.sleep(60)\n"
)
TIMED = (
    "import sys, time\n"
    "name, record = sys.argv[1], sys.argv[2]\n"
    "start = time.time()\n"
    "time.sleep(float(sys.argv[3]))\n"
    "with open(record, 'a') as fh:\n"
    "    fh.write(f'{name} {start:.3f} {time.time():.3f}\\n')\n"
)


def notebook_cells(path=RUNNER_NB):
    nb = json.loads(path.read_text(encoding="utf-8"))
    return nb["cells"]


def code_cell_source(path=RUNNER_NB):
    codes = ["".join(c.get("source", [])) for c in notebook_cells(path)
             if c["cell_type"] == "code"]
    assert len(codes) == 1, "runner notebook must have exactly one code cell"
    return codes[0]


def load_resolver():
    src = code_cell_source()
    block = src[src.index(RESOLVER_START):src.index(RESOLVER_END) + len(RESOLVER_END)]
    assert "google.colab" not in block
    namespace = {}
    exec(block, namespace)
    return namespace["resolve_colab_dir"]


# --- notebook: embed match + resolver ---------------------------------------

def test_notebook_is_markdown_plus_one_code_cell():
    cells = notebook_cells()
    assert [c["cell_type"] for c in cells] == ["markdown", "code"]
    src = code_cell_source()
    assert "resolve_colab_dir()" in src
    assert "nohup" in src
    assert "/content/colab_runner.py" in src


def test_embedded_runner_matches_repo_file():
    src = code_cell_source()
    match = re.search(r"RUNNER_SOURCE = r'''(.*?)'''", src, re.S)
    assert match, "RUNNER_SOURCE raw-string embed not found in notebook cell"
    embedded = match.group(1)
    repo_text = RUNNER_PY.read_text(encoding="utf-8")
    assert embedded.rstrip("\n") == repo_text.rstrip("\n")
    compile(src, "colab_runner.ipynb cell", "exec")  # cell is valid Python


def test_resolver_skips_empty_mydrive_decoy(tmp_path):
    resolve = load_resolver()
    shortcut = tmp_path / "shortcut_colab"
    (shortcut / "inputs").mkdir(parents=True)
    decoy = tmp_path / "mydrive_colab"
    decoy.mkdir()  # exists but empty: the decoy
    got = resolve(environ={}, candidates=[shortcut, decoy])
    assert got == shortcut


def test_resolver_prefers_populated_mydrive_when_shortcut_empty(tmp_path):
    resolve = load_resolver()
    shortcut = tmp_path / "shortcut_colab"
    shortcut.mkdir()  # empty
    mydrive = tmp_path / "mydrive_colab"
    (mydrive / "outputs").mkdir(parents=True)
    got = resolve(environ={}, candidates=[shortcut, mydrive])
    assert got == mydrive


def test_resolver_env_override_and_missing(tmp_path):
    resolve = load_resolver()
    direct = tmp_path / "elsewhere" / "colab"
    got = resolve(environ={"REALITY_COLAB_DIR": str(direct)},
                  candidates=[tmp_path / "missing"])
    assert got == direct
    with pytest.raises(FileNotFoundError) as excinfo:
        resolve(environ={}, candidates=[tmp_path / "a", tmp_path / "b"])
    assert str(tmp_path / "a") in str(excinfo.value)


# --- runner lifecycle against a temp Drive folder ----------------------------

def make_colab_dir(tmp_path):
    colab = tmp_path / "colab"
    for sub in ("jobs/inbox", "jobs/scripts", "jobs/logs", "jobs/status",
                "jobs/control", "jobs/running"):
        (colab / sub).mkdir(parents=True, exist_ok=True)
    return colab


def write_script(colab, name, text):
    (colab / "jobs/scripts" / name).write_text(text, encoding="utf-8")
    return name


def submit(colab, job_id, script, gpu="none", args=None, max_hours=1.0, **extra):
    spec = {
        "job_id": job_id, "submitted_by": "test", "script": script,
        "args": args or [], "env": {}, "pip": [], "gpu": gpu,
        "max_hours": max_hours,
    }
    spec.update(extra)
    path = colab / "jobs/inbox" / f"{job_id}.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def make_runner(colab, tmp_path, **kw):
    return DriveJobRunner(
        colab, poll_seconds=0.05, status_seconds=0.05, heartbeat_seconds=0.05,
        work_root=tmp_path / "work", python_exe=sys.executable, **kw)


def run_until(runner, predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        runner.run_once()
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def status_of(colab, job_id):
    path = colab / "jobs/status" / f"{job_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def test_job_lifecycle_queued_running_done(tmp_path):
    colab = make_colab_dir(tmp_path)
    write_script(colab, "hello.py", HELLO)
    submit(colab, "job1", "hello.py", args=["a", "b"])
    runner = make_runner(colab, tmp_path)
    assert run_until(runner, lambda: (status_of(colab, "job1") or {}).get("state") == "done")
    status = status_of(colab, "job1")
    assert status["exit_code"] == 0
    assert status["pid"]
    assert status["started_at_utc"] and status["started_at_ist"].endswith("+05:30")
    assert status["ended_at_utc"]
    assert (colab / "jobs/running/job1.json").exists()  # spec moved atomically
    assert not (colab / "jobs/inbox/job1.json").exists()
    log = (colab / "jobs/logs/job1.log").read_text(encoding="utf-8")
    assert "hello from job" in log and "args: ['a', 'b']" in log
    heartbeat = json.loads((colab / "jobs/runner.json").read_text(encoding="utf-8"))
    assert heartbeat["updated_at_ist"].endswith("+05:30")
    assert heartbeat["jobs_running"] == []


def test_job_failure_exit_code(tmp_path):
    colab = make_colab_dir(tmp_path)
    write_script(colab, "fail.py", FAIL)
    submit(colab, "jobfail", "fail.py")
    runner = make_runner(colab, tmp_path)
    assert run_until(runner, lambda: (status_of(colab, "jobfail") or {}).get("state") == "failed")
    status = status_of(colab, "jobfail")
    assert status["exit_code"] == 3
    assert "about to fail" in "\n".join(status["log_tail"])


def test_missing_script_fails_cleanly(tmp_path):
    colab = make_colab_dir(tmp_path)
    submit(colab, "jobgone", "nope.py")
    runner = make_runner(colab, tmp_path)
    assert run_until(runner, lambda: (status_of(colab, "jobgone") or {}).get("state") == "failed")
    assert "FileNotFoundError" in status_of(colab, "jobgone")["error"]


def test_stop_file_kills_running_job(tmp_path):
    colab = make_colab_dir(tmp_path)
    write_script(colab, "sleeper.py", SLEEPER)
    marker = tmp_path / "sleeper"
    submit(colab, "jobsleep", "sleeper.py", args=[str(marker)])
    runner = make_runner(colab, tmp_path)
    assert run_until(runner, lambda: Path(str(marker) + ".started").exists())
    assert status_of(colab, "jobsleep")["state"] == "running"
    (colab / "jobs/control/jobsleep.STOP").write_text("", encoding="utf-8")
    assert run_until(runner, lambda: (status_of(colab, "jobsleep") or {}).get("state") == "killed")
    assert "jobsleep" not in runner.running
    assert not (colab / "jobs/control/jobsleep.STOP").exists()  # consumed


def test_heavy_jobs_serialise_light_runs_alongside(tmp_path):
    colab = make_colab_dir(tmp_path)
    write_script(colab, "timed.py", TIMED)
    record = tmp_path / "record.txt"
    submit(colab, "heavy-a", "timed.py", gpu="heavy",
           args=["A", str(record), "1.2"])
    submit(colab, "heavy-b", "timed.py", gpu="heavy",
           args=["B", str(record), "0.1"])
    submit(colab, "light-c", "timed.py", gpu="light",
           args=["C", str(record), "0.2"])
    runner = make_runner(colab, tmp_path)
    done = lambda: all(
        (status_of(colab, j) or {}).get("state") == "done"
        for j in ("heavy-a", "heavy-b", "light-c"))
    assert run_until(runner, done, timeout=60.0)
    times = {}
    for line in record.read_text(encoding="utf-8").splitlines():
        name, start, end = line.split()
        times[name] = (float(start), float(end))
    assert times["B"][0] >= times["A"][1] - 0.05, "second heavy started before first ended"
    assert times["C"][0] < times["A"][1], "light job did not run alongside the heavy job"


def test_unassign_only_when_idle(tmp_path):
    colab = make_colab_dir(tmp_path)
    calls = []
    write_script(colab, "sleeper.py", SLEEPER)
    marker = tmp_path / "sleeper2"
    submit(colab, "jobidle", "sleeper.py", args=[str(marker)], max_hours=0.05)
    runner = make_runner(colab, tmp_path, unassign_fn=lambda: calls.append("unassigned"))
    assert run_until(runner, lambda: Path(str(marker) + ".started").exists())
    (colab / "jobs/control/UNASSIGN").write_text("", encoding="utf-8")
    for _ in range(5):  # several cycles while the job still runs
        runner.run_once()
        time.sleep(0.05)
    assert calls == [], "UNASSIGN fired while a job was running"
    # max_hours=0.05 (3 min) will not bite in-test; STOP the job instead.
    (colab / "jobs/control/jobidle.STOP").write_text("", encoding="utf-8")
    assert run_until(runner, lambda: (status_of(colab, "jobidle") or {}).get("state") == "killed")
    assert run_until(runner, lambda: calls == ["unassigned"])
    assert not (colab / "jobs/control/UNASSIGN").exists()


def test_runner_stop_after_current_jobs(tmp_path):
    colab = make_colab_dir(tmp_path)
    write_script(colab, "hello.py", HELLO)
    submit(colab, "jobstop", "hello.py")
    (colab / "jobs/control/RUNNER.STOP").write_text("", encoding="utf-8")
    runner = make_runner(colab, tmp_path)
    # run_forever exits once idle with RUNNER.STOP honoured; the queued job
    # still runs to completion first because the file is checked per cycle.
    rc = runner.run_forever(max_cycles=200)
    assert rc == 0
    assert status_of(colab, "jobstop")["state"] == "done"
    assert not (colab / "jobs/control/RUNNER.STOP").exists()


def test_repo_commit_script_resolution(tmp_path):
    colab = make_colab_dir(tmp_path)
    repo = tmp_path / "tinyrepo"
    repo.mkdir()
    (repo / "colab").mkdir()
    (repo / "colab" / "tiny.py").write_text(HELLO, encoding="utf-8")
    for cmd in (["git", "init", "-q"], ["git", "add", "-A"],
                ["git", "-c", "user.email=t@t", "-c", "user.name=t",
                 "commit", "-qm", "tiny"]):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True, text=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                         capture_output=True, text=True).stdout.strip()
    submit(colab, "jobrepo", {"repo_commit": sha, "path": "colab/tiny.py"})
    runner = make_runner(colab, tmp_path, repo_url=str(repo))
    assert run_until(runner, lambda: (status_of(colab, "jobrepo") or {}).get("state") == "done")
    assert "hello from job" in (colab / "jobs/logs/jobrepo.log").read_text(encoding="utf-8")


# --- CLI spec building (rclone mocked) ---------------------------------------

def test_cli_build_spec_and_parse_script(tmp_path):
    spec = colab_jobs.build_spec(
        job_id="myjob", submitted_by="agent", script="x.py",
        args=["--start", "2021-01-01"], env={"A": "1"}, pip=["xgboost"],
        gpu="HEAVY", max_hours=2)
    assert spec["gpu"] == "heavy" and spec["args"] == ["--start", "2021-01-01"]
    assert spec["env"] == {"A": "1"} and spec["submitted_at"].endswith("Z")
    with pytest.raises(ValueError):
        colab_jobs.build_spec(job_id="bad id!", submitted_by="a", script="x.py")
    with pytest.raises(ValueError):
        colab_jobs.build_spec(job_id="ok", submitted_by="a", script="x.py", gpu="turbo")
    local = tmp_path / "s.py"
    local.write_text("pass\n", encoding="utf-8")
    assert colab_jobs.parse_script_arg(str(local)) == ("local", local)
    assert colab_jobs.parse_script_arg("colab/x.py@abc123") == ("repo", "colab/x.py", "abc123")
    with pytest.raises(ValueError):
        colab_jobs.parse_script_arg("missing.py")
    assert JOB_ID_RE.match("job-1_2.3")


def test_cli_submit_uploads_script_and_spec(monkeypatch, tmp_path, capsys):
    local = tmp_path / "myscript.py"
    local.write_text("print('hi')\n", encoding="utf-8")
    calls = []

    def fake_run(args, capture=True):
        calls.append(list(args))
        if args and args[0] == "copyto" and str(args[1]).endswith(".json"):
            captured = Path(args[1]).read_text(encoding="utf-8")
            calls.append(("SPEC", captured))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(colab_jobs, "run_rclone", fake_run)
    rc = colab_jobs.main([
        "submit", "--script", str(local), "--job-id", "clijob",
        "--gpu", "heavy", "--arg", "2021-01-01", "--pip", "xgboost",
        "--env", "MODE=fast", "--max-hours", "3",
    ])
    assert rc == colab_jobs.EXIT_OK
    spec_text = [c[1] for c in calls if isinstance(c, tuple)][0]
    spec = json.loads(spec_text)
    assert spec["job_id"] == "clijob" and spec["gpu"] == "heavy"
    assert spec["script"] == "clijob_myscript.py"
    assert spec["args"] == ["2021-01-01"] and spec["pip"] == ["xgboost"]
    assert spec["env"] == {"MODE": "fast"} and spec["max_hours"] == 3.0
    joined = [" ".join(c) if isinstance(c, list) else "" for c in calls]
    assert any(c.startswith("copyto") and "jobs/scripts/clijob_myscript.py" in c for c in joined)
    assert any(c.startswith("copyto") and "jobs/inbox/clijob." in c and c.endswith(".tmp") for c in joined)
    assert any(c.startswith("moveto") and c.endswith("jobs/inbox/clijob.json") for c in joined)
    assert "clijob" in capsys.readouterr().out


def test_cli_submit_repo_script_skips_upload(monkeypatch):
    calls = []

    def fake_run(args, capture=True):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(colab_jobs, "run_rclone", fake_run)
    rc = colab_jobs.main([
        "submit", "--script", "colab/x.py@deadbeef", "--job-id", "repojob",
    ])
    assert rc == colab_jobs.EXIT_OK
    assert not any("scripts/" in " ".join(c) for c in calls)


def test_cli_status_and_logs(monkeypatch, capsys):
    heartbeat = json.dumps({
        "runner_pid": 7, "updated_at_utc": "2026-12-10T10:00:00Z",
        "updated_at_ist": "2026-12-10T15:30:00+05:30", "runtime_type": "L4",
        "jobs_running": ["j1"], "jobs_queued": [], "gpu": None,
        "cpu_pct": 1.0, "ram_used_mb": 10, "ram_total_mb": 100})
    job = json.dumps({"job_id": "j1", "state": "done", "pid": 9, "exit_code": 0,
                      "started_at_ist": "2026-12-10T15:31:00+05:30",
                      "ended_at_ist": "2026-12-10T15:32:00+05:30",
                      "error": None, "log_tail": ["last line"]})
    log_text = "\n".join(f"line {i}" for i in range(10))

    def fake_run(args, capture=True):
        target = args[1] if len(args) > 1 else ""
        if target.endswith("runner.json"):
            return subprocess.CompletedProcess(args, 0, stdout=heartbeat, stderr="")
        if target.endswith("j1.json"):
            return subprocess.CompletedProcess(args, 0, stdout=job, stderr="")
        if target.endswith("j1.log"):
            return subprocess.CompletedProcess(args, 0, stdout=log_text, stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(colab_jobs, "run_rclone", fake_run)
    assert colab_jobs.main(["status", "j1"]) == colab_jobs.EXIT_OK
    out = capsys.readouterr().out
    assert "state=done" in out and "L4" in out
    assert colab_jobs.main(["logs", "j1", "--tail", "3"]) == colab_jobs.EXIT_OK
    assert capsys.readouterr().out.splitlines() == ["line 7", "line 8", "line 9"]
    # a failed job exits 1 so scripts can branch on it
    bad = json.dumps({"job_id": "j1", "state": "failed", "exit_code": 3})
    monkeypatch.setattr(colab_jobs, "run_rclone", lambda a, capture=True: subprocess.CompletedProcess(
        a, 0, stdout=heartbeat if a[1].endswith("runner.json") else bad, stderr=""))
    assert colab_jobs.main(["status", "j1"]) == colab_jobs.EXIT_JOB_FAILED
