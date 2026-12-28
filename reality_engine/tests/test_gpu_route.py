"""Colab before the local card: the route check, the batch starter and resumed parts. Fake Colab, no units."""
from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from reality_engine.scripts import audio_colab as runner
from reality_engine.scripts import audio_colab_sweeper as sweeper
from reality_engine.scripts import audio_local as al
from reality_engine.scripts import gpu_route
from reality_engine.scripts.audio_colab_check import MODELS
from reality_engine.tests.fake_colab import SHA, engine_items
from reality_engine.tests.test_audio_colab_runner import (  # noqa: F401  (isolated is autouse)
    CLOCK, beat, grant, isolated, job, leased, queue_file, settle_all, use)

ENGINES = ("whisper", "cohere", "nemotron", "ultra")


def ask(unsuitable=""):
    return gpu_route.may_run_local("test", unsuitable)


def routes(tmp_path):
    return [json.loads(x) for x in (tmp_path / "state" / "route.jsonl").read_text().splitlines()]


def test_refused_while_colab_is_free_and_nothing_is_touched(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    grant(tmp_path)
    assert ask() == (False, "Colab is free: start it first")
    assert ask("too short")[0] is False
    assert set(fake.calls) <= {"usage", "sessions"} and runner.allowance()["booked"] == 0 and not runner.open_leases()
    assert routes(tmp_path)[0].keys() == {"at", "workload", "answer", "why"} and routes(tmp_path)[0]["answer"] == "refused"
    assert fake.count["usage"] == 1  # one account reading serves five minutes
    CLOCK[0] += 301
    beat(tmp_path)
    ask()
    assert fake.count["usage"] == 2


@pytest.mark.parametrize("case, says", [
    ("lease", "open or closing"), ("damaged", "unreadable lease"), ("beat", "heartbeat"), ("no grant", "no usable"),
    ("used up", "allowance:"), ("floor", "units: balance"), ("unreadable", "cannot be read"),
    ("stranger", "another Colab machine"), ("unsuitable", "unsuitable for Colab")])
def test_each_case_that_allows_local_work(tmp_path, monkeypatch, case, says):
    fake = use(monkeypatch, **({"usage_fails": True} if case == "unreadable" else {}))
    if case == "lease":
        leased(tmp_path)
    elif case != "no grant":
        grant(tmp_path, units=1.0 if case == "used up" else 100.0)
    if case == "damaged":
        (tmp_path / "state" / "leases").mkdir()
        (tmp_path / "state" / "leases" / "bad.json").write_text("{")
    if case == "beat":
        beat(tmp_path, age=3600)
    if case == "floor":
        fake.balance = 21.0
    if case == "stranger":
        fake.machines = {"other": "ep"}
    allowed, why = ask("this model needs 30 GB" if case == "unsuitable" else "")
    assert allowed and says in why
    assert "new" not in fake.calls and "stop" not in fake.calls


def test_an_error_in_the_check_allows_local_work_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "cannot_start", lambda **_: 1 / 0)
    allowed, why = ask()
    assert allowed and "check itself failed (ZeroDivisionError)" in why


def test_refused_waits_ten_minutes_then_goes_on(tmp_path, monkeypatch):
    use(monkeypatch)
    grant(tmp_path)
    slept = []
    monkeypatch.setattr(time, "monotonic", lambda: CLOCK[0])

    def sleep(seconds):
        slept.append(seconds)
        CLOCK[0] += seconds
        beat(tmp_path)

    assert gpu_route.wait_local("test", sleep=sleep) == "Colab did not start"
    assert slept == [60] * 10 and routes(tmp_path)[-1]["why"] == "Colab did not start"
    leased(tmp_path)
    slept.clear()
    assert "lease" in gpu_route.wait_local("test", sleep=sleep) and not slept


def start(tmp_path, *jobs, **options):
    if not (tmp_path / "state" / "allowance.json").exists():
        grant(tmp_path)
    return runner.next_batch([queue_file(tmp_path, *jobs)], tmp_path / "root", log=lambda m: None, **options)


def sealed_result(folder: Path, the_job: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    doc = {**the_job, "sha256": "b" * 64}
    doc["seal"] = runner.seal(doc)
    (folder / f"{the_job['id']}.json").write_text(json.dumps(doc))


def test_next_takes_the_front_of_the_shared_view(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    jobs = [job(n) for n in range(1, 7)]
    # c1 has a result in another folder, c2 is waiting after a failure
    sealed_result(tmp_path / "other", job(1))
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "failed.json").write_text(json.dumps(
        {"c2": {"fails": 2, "not_before": time.time() + 36000, "source": runner.source_of(job(2))}}))
    summary = start(tmp_path, *jobs, done_in=[tmp_path / "other"], batch=2)
    assert summary["stopped"] == "done" and sorted({c for c, _ in fake.heard}) == ["c3", "c4"]
    assert runner.allowance()["units"] == 100.0  # nothing was granted
    # lease 1 stays open with valid stopped proof; without proof next_batch still refuses
    first = runner.open_leases()[0]
    assert runner.stopped_proof(first) is not None
    proof_path = runner.lease_file(first["name"], "stopped")
    saved_proof = proof_path.read_text(encoding="utf-8")
    proof_path.unlink()
    assert start(tmp_path, *jobs) == {"stopped": "a lease is open", "leases": 0}
    proof_path.write_text(saved_proof, encoding="utf-8")
    settle_all(tmp_path)
    CLOCK[0] += 36000
    beat(tmp_path)
    start(tmp_path, *jobs, batch=2)
    assert (tmp_path / "root" / "c2" / "c2.json").exists() and (tmp_path / "root" / "c2" / "c5.json").exists()


def test_next_starts_nothing_when_a_guard_refuses_and_one_copy_runs(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    grant(tmp_path, units=1.0)
    assert "allowance" in start(tmp_path)["stopped"]
    with runner.controller_lock():
        assert start(tmp_path)["stopped"] == "another controller is running"
    assert "new" not in fake.calls and not (tmp_path / "root").exists()


@pytest.mark.parametrize("done", range(1, len(ENGINES)))
def test_a_lost_machine_is_resumed_at_each_engine(tmp_path, monkeypatch, done):
    first = use(monkeypatch, engines=ENGINES[:done])
    grant(tmp_path)
    runner.run(queue_file(tmp_path), tmp_path / "one", engines=ENGINES, log=lambda m: None)
    before = sorted(p.name for p in (tmp_path / "one" / "_parts" / "parts").iterdir())
    assert len(before) == done and not (tmp_path / "one" / "c1.json").exists()
    settle_all(tmp_path)
    second = use(monkeypatch)
    summary = runner.run(queue_file(tmp_path), tmp_path / "two", engines=ENGINES, log=lambda m: None,
                         parts_from=[tmp_path / "one" / "_parts"])
    assert summary["left"] == 0 and [e for _, e in second.heard] == list(ENGINES[done:]) and first is not second
    assert sorted(p.name for p in (tmp_path / "one" / "_parts" / "parts").iterdir()) == before  # copied, not moved


def saved(folder: Path, commit: str, sha="b" * 64, **part):
    bound = {"id": "c1", "isin": job()["isin"], "call_date": job()["call_date"], "sha256": sha, "code_commit": commit}
    for sub in ("meta", "parts"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    (folder / "meta" / "c1.json").write_text(json.dumps({**bound, "duration_s": 600.0, "chunks": [[0, 600.0]]}))
    model, revision = MODELS["whisper"]
    (folder / "parts" / "c1.whisper.json").write_text(json.dumps(
        {**bound, "model": model, "revision": revision, "items": engine_items("whisper", 600.0)} | part))


@pytest.mark.parametrize("part, taken", [
    ({}, ["c1.whisper.json"]), ({"sha256": "e" * 64}, []), ({"revision": "other"}, []), ({"model": "x/y"}, []),
    ({"items": []}, []), ({"items": [["a", 0, 1]]}, []), ({"items": "rubbish"}, [])])
def test_parts_of_another_recording_or_model_are_not_taken(tmp_path, part, taken):
    saved(tmp_path / "old", "abc123", **part)
    (tmp_path / "old_queue.jsonl").write_text(json.dumps(job()) + "\n")
    store = runner.Store(tmp_path / "out", "abc123", ENGINES)
    store.adopt(job(), [tmp_path / "old"])
    assert [p.name for p in (tmp_path / "out" / "_parts" / "parts").iterdir()] == taken


def test_old_commits_count_only_when_the_deciding_files_are_byte_identical(tmp_path, monkeypatch):
    here = Path(runner.__file__).parent
    git = lambda *a: subprocess.run(["git", "-C", str(here), *a], capture_output=True, text=True).stdout.strip()
    head = git("log", "-1", "--format=%H", "--", *runner.MADE_BY)
    monkeypatch.undo()  # the real code_commit
    current = runner.code_commit()
    assert current.startswith("files-") and runner.same_code(current, current) and runner.same_code(head, current)
    for other in (head + "-dirty", "0" * 40, "files-" + "0" * 64, None):
        assert not runner.same_code(other, current)
    first = git("log", "--format=%H", "--reverse", "--", *runner.MADE_BY).split()[0]
    assert not runner.same_code(first, current)


# ---------------------------------------------------------------- the review's scenarios (24 Dec)
def first_run(tmp_path, monkeypatch, **faults) -> Path:
    use(monkeypatch, **faults)
    grant(tmp_path)
    runner.run(queue_file(tmp_path), tmp_path / "old", engines=ENGINES, log=lambda _: None)
    settle_all(tmp_path)
    return tmp_path / "old"


def result(tmp_path, n=1, folder="c1"):
    return json.loads((tmp_path / "root" / folder / f"c{n}.json").read_text())


def failed(tmp_path):
    return json.loads((tmp_path / "state" / "failed.json").read_text())


def test_a_broken_saved_part_is_heard_again_alone_and_not_held_against_the_call(tmp_path, monkeypatch):
    old = first_run(tmp_path, monkeypatch, engines=["whisper"])
    path = old / "_parts" / "parts" / "c1.whisper.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"items": []}))
    fake = use(monkeypatch)
    assert start(tmp_path, job(), parts_from=[old])["left"] == 0
    assert [e for _, e in fake.heard] == list(ENGINES)
    assert not (tmp_path / "state" / "failed.json").exists() or "c1" not in failed(tmp_path)


def test_parts_of_another_address_are_heard_again(tmp_path, monkeypatch):
    old = first_run(tmp_path, monkeypatch)
    fake = use(monkeypatch, sha={"c1": "b" * 64})
    assert start(tmp_path, job(url="https://x/new.mp3"), parts_from=[old])["left"] == 0
    assert len(fake.heard) == len(ENGINES) and result(tmp_path)["sha256"] == "b" * 64
    assert result(tmp_path)["source"] == al.source_of(job(url="https://x/new.mp3"))


def test_a_result_of_another_pinned_recording_does_not_count(tmp_path, monkeypatch):
    old = first_run(tmp_path, monkeypatch)
    fake = use(monkeypatch, sha={"c1": "b" * 64})
    start(tmp_path, job(sha256="b" * 64), done_in=[old])
    assert len(fake.heard) == len(ENGINES)


def test_a_result_with_no_source_record_still_counts(tmp_path):
    doc = job(sha256=SHA)
    doc["seal"] = runner.seal(doc)
    (tmp_path / "c1.json").write_text(json.dumps(doc))
    assert al.sound(tmp_path / "c1.json", job()) and al.sound(tmp_path / "c1.json", job(url="https://x/other"))
    assert not al.sound(tmp_path / "c1.json", job(sha256="b" * 64))


def local_run(tmp_path, monkeypatch, jobs, heard, **options):
    """The local card with a stand-in for the engines."""
    monkeypatch.setattr(al, "code_commit", lambda: "c" * 40)

    def transcribe(the_job, engines, out, *rest):
        heard.append(the_job["id"])
        doc = {**the_job, "sha256": "b" * 64, "duration_s": 60.0, "seconds": {}, "source": al.source_of(the_job)}
        return doc | {"seal": runner.seal(doc)}

    monkeypatch.setattr(al, "transcribe", transcribe)
    return al.run([queue_file(tmp_path, *jobs)], tmp_path / "out", lambda: "engines", room=lambda _: None,
                  log=lambda _: None, **options)


def many(n):
    return [job(i, isin=f"INE{i:09d}") for i in range(1, n + 1)]


def test_the_local_card_takes_the_far_end_freely(tmp_path, monkeypatch):
    heard = []
    with runner.controller_lock():  # a batch is being picked or heard
        local_run(tmp_path, monkeypatch, many(runner.FRONT + 3), heard, limit=3)
    assert heard == ["c39", "c38", "c37"]


def test_the_local_card_hears_a_front_row_only_under_the_lock_with_no_lease(tmp_path, monkeypatch):
    heard, waits = [], []

    def may():
        with pytest.raises(runner.Busy), runner.controller_lock():
            pass  # the starter cannot pick meanwhile
        return True

    def sleep(seconds):
        waits.append(seconds)
        runner.lease_file("audio-0000aaaa", "closed").write_text(json.dumps(
            {"why": sweeper.SETTLED, "seconds": record["worst_s"], "at": record["hard_end"] + sweeper.GRACE_S + 1}))

    (tmp_path / "state").mkdir(exist_ok=True)
    record = runner.open_lease("audio-0000aaaa")
    local_run(tmp_path, monkeypatch, [job(1)], heard, may=may, sleep=sleep)
    assert heard == ["c1"] and waits == [60]


def test_a_refused_front_row_waits_until_colab_did_not_start(tmp_path, monkeypatch):
    heard, said, waits = [], ["refused", "Colab did not start"], []
    local_run(tmp_path, monkeypatch, [job(1)], heard, route=lambda: said.pop(0) if said else "", may=lambda: False,
              sleep=waits.append)
    assert heard == ["c1"] and waits == [60]


def test_a_broken_lease_file_blocks_spending_but_keeps_nothing_from_the_local_card(tmp_path, monkeypatch):
    use(monkeypatch)
    grant(tmp_path)
    runner.lease_file("audio-0000aaaa").write_text("{")
    heard = []
    local_run(tmp_path, monkeypatch, [job(1)], heard, may=lambda: gpu_route.may_run_local("test")[0])
    assert heard == ["c1"] and "unreadable lease" in start(tmp_path, job(2))["stopped"]


CHILD = """
import json, sys, time
from pathlib import Path
from reality_engine.scripts import audio_colab as runner, audio_local as al
base, role = Path(sys.argv[1]), sys.argv[2]
runner.STATE = base / "state"
def hold(name):
    (base / "holding").write_text(name)
    time.sleep(60)
if role == "starter":
    with runner.controller_lock():
        hold("lock")
al.code_commit = lambda: "c" * 40
al.transcribe = lambda job, *rest: hold(job["id"])
al.run([base / "queue.jsonl"], base / "child", lambda: "engines", room=lambda _: None, log=lambda _: None)
"""


def child(tmp_path, role):
    root = Path(__file__).resolve().parents[2]
    process = subprocess.Popen([sys.executable, "-c", CHILD, str(tmp_path), role], cwd=root,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    marker = tmp_path / "holding"
    end = time.monotonic() + 30
    while not (marker.exists() and marker.read_text()):
        assert process.poll() is None and time.monotonic() < end, "the child never got there"
        threading.Event().wait(0.05)
    return process, marker.read_text()


def kill(process):
    process.kill()
    process.wait(timeout=30)


def test_two_processes_a_starter_holds_the_front_until_it_is_killed(tmp_path, monkeypatch):
    heard, waits = [], []
    queue_file(tmp_path, job(1))
    process, _ = child(tmp_path, "starter")

    def sleep(seconds):
        assert not heard
        waits.append(seconds)
        kill(process)  # the system drops the lock of a killed process

    try:
        local_run(tmp_path, monkeypatch, [job(1)], heard, sleep=sleep)
    finally:
        kill(process)
    assert heard == ["c1"] and waits == [60]


def test_two_processes_the_local_card_on_a_front_row_keeps_the_starter_out(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    queue_file(tmp_path, job(1))
    process, held = child(tmp_path, "local")
    try:
        assert held == "c1" and start(tmp_path, job(1))["stopped"] == "another controller is running"
        assert not fake.heard
    finally:
        kill(process)
    assert start(tmp_path, job(1))["left"] == 0 and [c for c, _ in fake.heard] == ["c1"] * 4


def test_two_processes_a_free_row_and_a_batch_are_never_the_same(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    jobs = many(runner.FRONT + 4)
    queue_file(tmp_path, *jobs)
    process, held = child(tmp_path, "local")  # hearing without the lock
    try:
        assert held == jobs[-1]["id"]
        assert start(tmp_path, *jobs, batch=99)["left"] == 0  # not kept out, and capped
    finally:
        kill(process)
    taken = {c for c, _ in fake.heard}
    assert taken == {j["id"] for j in jobs[:runner.BATCH]} and held not in taken


def test_a_call_finished_between_the_two_views_is_not_heard_again(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    heard = []
    local_run(tmp_path, monkeypatch, [job(1), job(2)], heard, limit=1)
    start(tmp_path, job(1), job(2))
    assert heard == ["c2"] and {c for c, _ in fake.heard} == {"c1"}


def test_twelve_bad_recordings_in_a_batch_do_not_stop_the_others(tmp_path, monkeypatch):
    jobs = many(14)
    bad = [j["id"] for j in jobs[:12]]
    use(monkeypatch, fails=bad, reason="fetch: curl exit 22")
    monkeypatch.setattr(runner, "relay", lambda *a: (_ for _ in ()).throw(runner.ColabError("relay: HTTPError")))
    start(tmp_path, *jobs)
    assert len(failed(tmp_path)) == 12
    settle_all(tmp_path)
    CLOCK[0] += 0
    fake = use(monkeypatch)
    failed_table = failed(tmp_path)
    for entry in failed_table.values():
        entry["not_before"] = time.time() + 600
    (tmp_path / "state" / "failed.json").write_text(json.dumps(failed_table))
    start(tmp_path, *jobs)
    assert {c for c, _ in fake.heard} == {"c13", "c14"}


@pytest.mark.parametrize("fault", [{"fails": ["c1", "c2"]}, {"hang": True}])
def test_a_machine_fault_sets_no_wait_on_calls_unless_it_repeats(tmp_path, monkeypatch, fault):
    said = []
    grant(tmp_path)

    def attempt():
        use(monkeypatch, **fault)
        return runner.next_batch([queue_file(tmp_path, job(), job(2))], tmp_path / "root", log=said.append, stall_s=60)

    attempt()
    assert not (tmp_path / "state" / "failed.json").exists() or failed(tmp_path) == {}
    assert any("machine fault" in line and "next start in 1 h" in line for line in said)
    settle_all(tmp_path)
    CLOCK[0] += 3600
    beat(tmp_path)
    attempt()  # the same calls again: now they wait, so that they cannot stop the others
    assert {c: e["fails"] for c, e in failed(tmp_path).items()} == {"c1": 1, "c2": 1}
    assert "waiting after a machine fault" in runner.cannot_start()


def test_a_failed_recording_waits_and_the_next_one_goes_on(tmp_path, monkeypatch):
    use(monkeypatch, fetch_refused="c1")

    def gone(*a):
        raise runner.ColabError("relay: HTTPError")

    monkeypatch.setattr(runner, "relay", gone)
    start(tmp_path, job(), job(2), batch=2)
    assert failed(tmp_path)["c1"]["fails"] == 1 and (tmp_path / "root" / "c1" / "c2.json").exists()


@pytest.mark.parametrize("kept", ["old/_run/remaining.jsonl", "old_queue.jsonl", None])
def test_saved_parts_without_a_source_need_the_queue_they_were_started_with(tmp_path, kept):
    saved(tmp_path / "old", "abc123")
    if kept:
        (tmp_path / kept).parent.mkdir(exist_ok=True)
        (tmp_path / kept).write_text(json.dumps(job()) + "\n")
    cases = [(job(), 1 if kept else 0), (job(url="https://x/new.mp3"), 0),
             (job(sha256="b" * 64, url="https://x/new.mp3"), 1)]
    for n, (the_job, taken) in enumerate(cases):
        store = runner.Store(tmp_path / f"out{n}", "abc123", ENGINES)
        store.adopt(the_job, [tmp_path / "old"])
        assert len(list((store.parts / "parts").iterdir())) == taken


def test_the_ten_minutes_include_the_time_the_checks_take(tmp_path, monkeypatch):
    use(monkeypatch)
    grant(tmp_path)
    monkeypatch.setattr(time, "monotonic", lambda: CLOCK[0])

    def slow():
        CLOCK[0] += 20
        return {"balance": 100.0, "count": 0, "strangers": []}

    def sleep(seconds):
        CLOCK[0] += seconds
        beat(tmp_path)

    monkeypatch.setattr(runner, "read_account", slow)
    checks, real, began = [], gpu_route.may_run_local, CLOCK[0]
    monkeypatch.setattr(gpu_route, "may_run_local", lambda *a: checks.append(CLOCK[0] - began) or real(*a))
    assert gpu_route.wait_local("test", sleep=sleep) == "Colab did not start"
    assert max(checks) < 600 and CLOCK[0] - began <= 620


def test_results_of_other_code_in_another_folder_are_not_heard_again(tmp_path, monkeypatch):
    old = first_run(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "code_commit", lambda: "files-" + "a" * 64)
    fake = use(monkeypatch)
    assert start(tmp_path, job(), done_in=[old])["stopped"] == "nothing to do" and not fake.heard


def test_a_damaged_allowance_starts_nothing(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    grant(tmp_path)
    for payload in ("{", "{}", None):
        path = tmp_path / "state" / "allowance.json"
        path.write_text(payload) if payload else path.unlink()
        assert "no usable allowance" in runner.next_batch([queue_file(tmp_path)], tmp_path / "root")["stopped"]
    assert "new" not in fake.calls


def test_waits_expiring_during_a_batch_never_give_a_call_to_both_cards(tmp_path, monkeypatch):
    use(monkeypatch)
    jobs = many(1300)
    for the_job in jobs[47:]:
        sealed_result(tmp_path / "other", the_job)
    runner.STATE.mkdir(exist_ok=True)
    runner.note_dir(tmp_path / "other")
    until = time.time() + 300
    (tmp_path / "state" / "failed.json").write_text(json.dumps(
        {j["id"]: {"fails": 1, "not_before": until + n, "source": runner.source_of(j)}
         for n, j in enumerate(jobs[:36])}))
    heard, batch = [], []
    real = runner.lease

    def lease(group, *args, **options):  # the local card runs while the batch is leased
        batch.extend(j["id"] for j in group)
        CLOCK[0] += 360
        local_run(tmp_path, monkeypatch, jobs, heard, may=lambda: True, sleep=lambda s: stop())
        return real(group, *args, **options)

    def stop():
        raise StopIteration

    def guarded(*args, **options):
        with contextlib.suppress(StopIteration):
            return lease(*args, **options)
        return real(*args, **options)

    monkeypatch.setattr(runner, "lease", guarded)
    start(tmp_path, *jobs)
    assert batch == [f"c{n}" for n in range(37, 48)] and not set(heard) & set(batch)


def test_three_empty_machines_are_not_three_starts_in_a_few_hours(tmp_path, monkeypatch):
    use(monkeypatch)
    grant(tmp_path)
    starts, began = [], CLOCK[0]
    queue = queue_file(tmp_path, job(), job(2))
    monkeypatch.setattr(runner, "lease", lambda *a, **k: starts.append(CLOCK[0] - began) or "done")
    while CLOCK[0] - began < 30 * 3600:
        beat(tmp_path)
        runner.next_batch([queue], tmp_path / "root", log=lambda m: None)
        CLOCK[0] += 600
    # the second time the calls wait on Colab too, so later starts follow both waits
    assert starts[:2] == [0, 3600] and all(t >= 5 * 3600 for t in starts[2:]) and len(starts) <= 4


@pytest.mark.parametrize("kind", ["engine killed", "worker exits early", "output fails the checks"])
def test_a_machine_that_saves_no_sound_engine_output_paces_the_next_start(tmp_path, monkeypatch, kind):
    use(monkeypatch)
    grant(tmp_path)
    starts, faults, began = [], [], CLOCK[0]
    queue = queue_file(tmp_path, *many(11))

    def lease(group, store, *args, **options):
        starts.append(CLOCK[0] - began)
        for the_job in group:  # preparation worked: the recording's details are there
            meta_path, whisper, *_ = store.files(the_job["id"])
            bound = {**{k: the_job[k] for k in ("id", "isin", "call_date")}, "sha256": f"{the_job['id']:0>64}",
                     "code_commit": store.commit, "source": runner.source_of(the_job)}
            meta_path.write_text(json.dumps({**bound, "duration_s": 600.0, "chunks": [[0, 600.0]]}))
            assert store.usable(the_job) == [meta_path]
            if kind == "output fails the checks":
                model, revision = MODELS["whisper"]
                whisper.write_text(json.dumps({**bound, "model": model, "revision": revision, "items": []}))
            if kind == "engine killed":
                store.failures[the_job["id"]] = "ultra: process ended with 137"
        return "done"

    monkeypatch.setattr(runner, "lease", lease)
    while CLOCK[0] - began < 30 * 3600:
        beat(tmp_path)
        if runner.next_batch([queue], tmp_path / "root", log=lambda m: None)["leases"]:
            faults.append(json.loads((tmp_path / "state" / "pause.json").read_text())["faults"])
        CLOCK[0] += 600
    assert starts[:2] == [0, 3600] and all(t >= 5 * 3600 for t in starts[2:]) and len(starts) <= 4
    assert faults == list(range(1, len(starts) + 1))


def test_an_engine_outage_on_colab_leaves_the_calls_to_the_local_card(tmp_path, monkeypatch):
    grant(tmp_path)
    queue = queue_file(tmp_path, job(), job(2))
    for n in range(4):
        use(monkeypatch, fails=["c1", "c2"], reason="only 12 s of audio")
        runner.next_batch([queue], tmp_path / "root", log=lambda m: None)
        settle_all(tmp_path)
        CLOCK[0] += 4 * 86400
        beat(tmp_path)
        grant(tmp_path, id=f"g{n}")
    assert failed(tmp_path)["c1"]["fails"] == 4
    assert runner.unfinished([job(), job(2)]) == []  # waiting, for Colab
    heard = []
    local_run(tmp_path, monkeypatch, [job(), job(2)], heard, may=lambda: True)
    assert sorted(heard) == ["c1", "c2"]
