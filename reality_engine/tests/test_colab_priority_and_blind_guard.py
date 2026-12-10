"""T-322 tests: Colab queue priorities + blind-period guard (offline).

Priority: P0/P1/P2 spec field (default P1), highest-priority-first
start order, and a running P2 heavy job yielding (SIGTERM + same-id
re-queue) to a queued P0/P1 heavy job. Blind guard: train window
2016-2025 only -- raises on 2015-12-31, any 2026 date and any 2027
date. No network; temp folders stand in for Drive. Run with
REALITY_DATA_ROOT pointing at an empty temp dir (never the real data).
"""
import json
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

import pytest

from reality_engine.colab.colab_runner import (
    DriveJobRunner,
    normalize_priority,
    priority_rank,
)
from reality_engine.research import blind_periods
from reality_engine.research.blind_guard import (
    BlindGuardError,
    assert_no_blind_dates,
    assert_no_outcome_join,
    assert_train_window,
)
from reality_engine.scripts import colab_jobs

HELLO = "import sys\nprint('hello from job')\n"
TIMED = (
    "import sys, time\n"
    "name, record = sys.argv[1], sys.argv[2]\n"
    "start = time.time()\n"
    "time.sleep(float(sys.argv[3]))\n"
    "with open(record, 'a') as fh:\n"
    "    fh.write(f'{name} {start:.3f} {time.time():.3f}\\n')\n"
)
MARKER_SLEEPER = (
    "import sys, time\n"
    "marker, dur = sys.argv[1], float(sys.argv[2])\n"
    "with open(marker, 'a') as fh:\n"
    "    fh.write(f'started {time.time():.3f}\\n')\n"
    "time.sleep(dur)\n"
    "with open(marker, 'a') as fh:\n"
    "    fh.write(f'ended {time.time():.3f}\\n')\n"
)


def make_colab_dir(tmp_path):
    colab = tmp_path / "colab"
    for sub in ("jobs/inbox", "jobs/scripts", "jobs/logs", "jobs/status",
                "jobs/control", "jobs/running"):
        (colab / sub).mkdir(parents=True, exist_ok=True)
    return colab


def write_script(colab, name, text):
    (colab / "jobs/scripts" / name).write_text(text, encoding="utf-8")
    return name


def submit(colab, job_id, script, gpu="none", args=None, priority=None):
    spec = {
        "job_id": job_id, "submitted_by": "test", "script": script,
        "args": args or [], "env": {}, "pip": [], "gpu": gpu,
        "max_hours": 1.0,
    }
    if priority is not None:
        spec["priority"] = priority
    path = colab / "jobs/inbox" / f"{job_id}.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def make_runner(colab, tmp_path):
    return DriveJobRunner(
        colab, poll_seconds=0.05, status_seconds=0.05, heartbeat_seconds=0.05,
        work_root=tmp_path / "work", python_exe=sys.executable)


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


def marker_events(path):
    if not Path(path).exists():
        return []
    events = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, stamp = line.split()
        events.append((kind, float(stamp)))
    return events


# --- priority vocabulary (CLI spec + runner ranks) ---------------------------

def test_priority_defaults_and_validation():
    spec = colab_jobs.build_spec(job_id="j1", submitted_by="t", script="x.py")
    assert spec["priority"] == "P1"  # default
    spec = colab_jobs.build_spec(job_id="j1", submitted_by="t", script="x.py",
                                 priority="p0")
    assert spec["priority"] == "P0"  # case-normalised
    with pytest.raises(ValueError):
        colab_jobs.build_spec(job_id="j1", submitted_by="t", script="x.py",
                              priority="P9")
    assert normalize_priority(None) == "P1"  # pre-T-322 specs still run
    assert normalize_priority("bogus") == "P1"
    assert priority_rank("P0") < priority_rank("P1") < priority_rank("P2")


def test_cli_submit_carries_priority(monkeypatch, tmp_path):
    local = tmp_path / "s.py"
    local.write_text("print('hi')\n", encoding="utf-8")
    captured = {}

    def fake_run(args, capture=True):
        if args and args[0] == "copyto" and str(args[1]).endswith(".json"):
            captured["spec"] = json.loads(Path(args[1]).read_text(encoding="utf-8"))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(colab_jobs, "run_rclone", fake_run)
    rc = colab_jobs.main([
        "submit", "--script", str(local), "--job-id", "prijob",
        "--priority", "p2", "--submitted-by", "ember-t322",
    ])
    assert rc == colab_jobs.EXIT_OK
    assert captured["spec"]["priority"] == "P2"
    assert captured["spec"]["submitted_by"] == "ember-t322"


# --- runner: priority ordering ------------------------------------------------

def test_highest_priority_starts_first(tmp_path):
    colab = make_colab_dir(tmp_path)
    write_script(colab, "timed.py", TIMED)
    record = tmp_path / "record.txt"
    # P2 filler submitted first (older), P0 primary second: P0 still goes first.
    submit(colab, "filler-p2", "timed.py", gpu="heavy",
           args=["P2", str(record), "0.3"], priority="P2")
    submit(colab, "primary-p0", "timed.py", gpu="heavy",
           args=["P0", str(record), "0.2"], priority="P0")
    runner = make_runner(colab, tmp_path)
    done = lambda: all(  # noqa: E731
        (status_of(colab, jid) or {}).get("state") == "done"
        for jid in ("filler-p2", "primary-p0"))
    assert run_until(runner, done, timeout=30.0)
    times = {}
    for line in record.read_text(encoding="utf-8").splitlines():
        name, start, end = line.split()
        times[name] = (float(start), float(end))
    assert times["P0"][0] < times["P2"][0], "P2 started before queued P0"
    assert times["P2"][0] >= times["P0"][1] - 0.05  # heavy jobs serialise
    assert status_of(colab, "primary-p0")["priority"] == "P0"
    assert status_of(colab, "filler-p2")["priority"] == "P2"


def test_p2_yields_to_queued_p0_and_requeues(tmp_path):
    colab = make_colab_dir(tmp_path)
    write_script(colab, "sleeper.py", MARKER_SLEEPER)
    write_script(colab, "hello.py", HELLO)
    p2_marker = tmp_path / "p2.marker"
    p0_marker = tmp_path / "p0.marker"
    submit(colab, "filler-p2", "sleeper.py", gpu="heavy",
           args=[str(p2_marker), "30"], priority="P2")
    runner = make_runner(colab, tmp_path)
    assert run_until(runner, lambda: len(marker_events(p2_marker)) >= 1)
    assert status_of(colab, "filler-p2")["state"] == "running"

    submit(colab, "primary-p0", "sleeper.py", gpu="heavy",
           args=[str(p0_marker), "0.2"], priority="P0")
    # P0 completes, then P2 resumes under the same job_id (second "started").
    assert run_until(runner, lambda: any(
        kind == "ended" for kind, _ts in marker_events(p0_marker)))
    assert run_until(runner, lambda: len(
        [e for e in marker_events(p2_marker) if e[0] == "started"]) >= 2)
    assert "filler-p2" not in runner.finished, "yielded job must re-queue, not finish"
    p0_end = [ts for kind, ts in marker_events(p0_marker) if kind == "ended"][0]
    p2_second_start = [ts for kind, ts in marker_events(p2_marker)
                       if kind == "started"][1]
    assert p2_second_start >= p0_end - 0.05, "P2 resumed before P0 finished"
    log = (colab / "jobs/logs/filler-p2.log").read_text(encoding="utf-8")
    assert "yield" in log and "primary-p0" in log
    assert (colab / "jobs/running/filler-p2.json").exists()  # resumed spec

    # cleanup: STOP the resumed sleeper
    (colab / "jobs/control/filler-p2.STOP").write_text("", encoding="utf-8")
    assert run_until(runner, lambda: (status_of(colab, "filler-p2") or {}).get("state") == "killed")


def test_p1_does_not_yield_to_p0(tmp_path):
    colab = make_colab_dir(tmp_path)
    write_script(colab, "sleeper.py", MARKER_SLEEPER)
    p1_marker = tmp_path / "p1.marker"
    p0_marker = tmp_path / "p0.marker"
    submit(colab, "regular-p1", "sleeper.py", gpu="heavy",
           args=[str(p1_marker), "30"], priority="P1")
    runner = make_runner(colab, tmp_path)
    assert run_until(runner, lambda: len(marker_events(p1_marker)) >= 1)
    submit(colab, "primary-p0", "sleeper.py", gpu="heavy",
           args=[str(p0_marker), "0.2"], priority="P0")
    # several poll cycles: P0 must stay queued behind running P1 (no yield)
    for _ in range(10):
        runner.run_once()
        time.sleep(0.05)
    assert marker_events(p0_marker) == []
    assert len([e for e in marker_events(p1_marker) if e[0] == "started"]) == 1
    assert "regular-p1" in runner.running and "primary-p0" not in runner.running
    # cleanup, then P0 runs
    (colab / "jobs/control/regular-p1.STOP").write_text("", encoding="utf-8")
    assert run_until(runner, lambda: (status_of(colab, "regular-p1") or {}).get("state") == "killed")
    assert run_until(runner, lambda: (status_of(colab, "primary-p0") or {}).get("state") == "done")


# --- OCR worker colab-dir resolution (queue-uploaded copy) ----------------------

def test_ocr_worker_resolve_colab_dir(tmp_path):
    pytest.importorskip("numpy")
    pytest.importorskip("pyarrow")
    import importlib.util
    worker_path = Path(__file__).resolve().parents[2] / "colab/ar_ocr_worker.py"
    spec = importlib.util.spec_from_file_location("ar_ocr_worker_t322", worker_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.resolve_colab_dir("/explicit/path") == Path("/explicit/path")
    assert mod.resolve_colab_dir(environ={"REALITY_COLAB_DIR": "/env/path"}) \
        == Path("/env/path")
    shortcut = tmp_path / "shortcut"
    shortcut.mkdir()
    (shortcut / "inputs").mkdir()
    decoy = tmp_path / "decoy"
    decoy.mkdir()  # exists but empty
    assert mod.resolve_colab_dir(environ={}, candidates=[shortcut, decoy]) == shortcut
    assert mod.resolve_colab_dir(environ={}, candidates=[decoy, shortcut]) == shortcut
    with pytest.raises(FileNotFoundError):
        mod.resolve_colab_dir(environ={}, candidates=[tmp_path / "missing"])


# --- blind guard ---------------------------------------------------------------

FORBIDDEN = ["2010-01-01", "2015-12-31", "2026-01-01", "2026-06-15",
             "2026-12-31", "2027-01-01", "2027-03-31", "2027-06-30",
             "2027-12-31"]
ALLOWED = ["2016-01-01", "2016-07-29", "2021-01-01", "2025-12-31"]


@pytest.mark.parametrize("day", FORBIDDEN)
def test_train_window_raises_on_blind_and_live_dates(day):
    with pytest.raises(BlindGuardError):
        assert_train_window([day])
    with pytest.raises(ValueError):  # BlindGuardError is a ValueError
        assert_no_outcome_join(day)


@pytest.mark.parametrize("day", ALLOWED)
def test_train_window_passes_2016_2025(day):
    assert_train_window([day]) is None
    assert_no_outcome_join([day])
    assert_no_blind_dates([day])


def test_blind_guard_input_shapes():
    assert_train_window("2020-05-01")  # scalar string
    assert_train_window(date(2020, 5, 1))  # scalar date
    assert_train_window([datetime(2020, 5, 1, 12, 30), "2024-02-29"])
    assert_train_window([None, "NaT", ""])  # missing carries no outcome
    assert_train_window([]) is None
    with pytest.raises(BlindGuardError):
        assert_train_window(["2020-05-01", "2026-01-01"])  # one bad date fails all
    with pytest.raises(BlindGuardError):
        assert_train_window("not-a-date")
    with pytest.raises(BlindGuardError):
        # widening the window cannot smuggle a blind period through
        assert_no_outcome_join(["2015-12-31"], lo="2010-01-01", hi="2027-12-31")
    with pytest.raises(BlindGuardError):
        assert_no_blind_dates(["2027-11-15"])  # any 2027 date, not only H1


def test_blind_guard_is_the_blind_periods_home():
    # one home per fact: blind_guard re-exports blind_periods, never copies
    assert blind_periods.assert_train_window is assert_train_window
    assert blind_periods.assert_no_outcome_join is assert_no_outcome_join
    assert blind_periods.BLIND_PERIODS == (
        ("2010-01-01", "2015-12-31"), ("2027-01-01", "2027-06-30"))
    assert blind_periods.LIVE_YEAR == ("2026-01-01", "2026-12-31")
