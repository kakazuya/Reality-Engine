"""Call audio runner (T-263): spending, shutdown, recovery, identity, queue and secrets, on a fake Colab."""
from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from reality_engine.scripts import audio_colab as runner
from reality_engine.scripts import audio_colab_check as check
from reality_engine.query.v4 import load_fact
from reality_engine.scripts import audio_colab_guard as guard
from reality_engine.scripts import audio_colab_queue as queue
from reality_engine.scripts import audio_colab_relay as relay
from reality_engine.scripts import audio_colab_store as store
from reality_engine.scripts import audio_colab_sweeper as sweeper
from reality_engine.scripts import audio_colab_worker as worker
from reality_engine.scripts import call_ask, call_turns
from reality_engine.scripts import audio_colab_text as text
from reality_engine.scripts.audio_colab_text import merge, merge_folder
from reality_engine.tests.fake_colab import SHA, Fake, engine_items

ROOT = Path(__file__).resolve().parents[2]


CLOCK = [0.0]  # seconds the tests have slept or skipped; time.time runs ahead by this much


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    monkeypatch.setattr(sweeper, "STATE", tmp_path / "state")
    monkeypatch.setattr(sweeper, "installed", lambda: True)
    monkeypatch.setattr(sweeper, "wake", lambda: False)
    monkeypatch.setattr(runner, "code_commit", lambda: "abc123")
    monkeypatch.setattr(runner, "cli", lambda *a, **k: pytest.fail("a test reached the real Colab account"))
    real = time.time
    CLOCK[0] = 0.0
    monkeypatch.setattr(time, "time", lambda: real() + CLOCK[0])

    def sleep(seconds):  # no waiting; a live sweeper goes on beating meanwhile
        path = tmp_path / "state" / "sweeper.beat"
        alive = path.exists() and time.time() - json.loads(path.read_text())["at"] <= runner.BEAT_S
        CLOCK[0] += seconds
        if alive:
            beat(tmp_path)

    monkeypatch.setattr(time, "sleep", sleep)
    beat(tmp_path)


def beat(tmp_path, age: float = 0) -> None:
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "sweeper.beat").write_text(json.dumps({"version": sweeper.VERSION, "at": time.time() - age}))


def grant(tmp_path, units: float = 100.0, **change) -> None:
    (tmp_path / "state").mkdir(exist_ok=True)
    data = {"id": "g", "units": units, "booked": 0.0, "first": None, "reason": "test", "at": time.time()} | change
    (tmp_path / "state" / "allowance.json").write_text(json.dumps(data))


def leased(tmp_path, name: str = "audio-0000aaaa") -> dict:
    """A request already made and booked under the test grant."""
    grant(tmp_path, booked=runner.BOOKING, first=100.0)
    return runner.open_lease(name, "g", 100.0)


def booked() -> float:
    return runner.allowance()["booked"]


FULL = runner.BOOKING


def settle_all(tmp_path) -> None:
    """The grace passes and the sweeper sees two lists without any machine."""
    CLOCK[0] += 3 * 3600
    for _ in range(2):
        for record in runner.open_leases():
            sweeper.settle(tmp_path / "state", record, [], time.time())
        CLOCK[0] += runner.SWEEP_S
    beat(tmp_path)
    assert not open_names()


def open_names() -> list[str]:
    return [x["name"] for x in runner.open_leases()]


def use(monkeypatch, **faults) -> Fake:
    fake = Fake(**faults)
    monkeypatch.setattr(runner, "cli", fake)
    return fake


def job(n: int = 1, **extra) -> dict:
    return {"id": f"c{n}", "isin": f"INE00000000{n}", "call_date": "2025-05-01", "url": f"https://x/{n}.mp3", **extra}


def queue_file(tmp_path, *jobs) -> Path:
    path = tmp_path / "queue.jsonl"
    path.write_text("".join(json.dumps(j) + "\n" for j in jobs or (job(),)))
    return path


def go(tmp_path, *jobs, out="out", **options):
    if not (tmp_path / "state" / "allowance.json").exists():
        grant(tmp_path)
    return runner.run(queue_file(tmp_path, *jobs), tmp_path / out, log=lambda m: None, **options)


def notes(tmp_path, name: str, out="out"):
    return json.loads((tmp_path / out / "_run" / f"{name}.json").read_text())


def sealed(doc: dict) -> dict:
    return doc | {"seal": check.seal(doc)}


def catalogue(tmp_path, monkeypatch) -> None:
    """The company sidecar the reader needs before it lists or follows one company's calls."""
    import sqlite3
    path = tmp_path / "identity.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE call_company(doc_hash TEXT, company_id TEXT, name_today TEXT, method TEXT, sure INTEGER)")
    conn.execute("CREATE TABLE alias(company_id TEXT, kind TEXT, value TEXT, valid_from TEXT, valid_to TEXT, name_today TEXT)")
    conn.execute("INSERT INTO call_company VALUES (?, 'x1', 'Acme Limited', 'isin', 1)", (SHA,))
    for kind, value in (("isin", "INE000000001"), ("name", "Acme Limited")):
        conn.execute("INSERT INTO alias VALUES ('x1', ?, ?, NULL, NULL, 'Acme Limited')", (kind, value))
    conn.commit()
    conn.close()
    monkeypatch.setenv(call_ask.IDENTITY_ENV, str(path))


def result(tmp_path, n: int = 1) -> dict:
    return json.loads((tmp_path / "out" / f"c{n}.json").read_text())


def test_a_call_is_checked_identified_and_marked_search_only(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    summary = go(tmp_path, job(1), job(2))
    doc = result(tmp_path)
    assert summary["left"] == 0 and not fake.machines
    assert len(open_names()) == 1 and booked() == FULL and fake.count["new"] == 1  # a stop is not proof
    assert doc["seal"] == check.seal(doc)
    assert (doc["search_only"], doc["sure"], doc["sha256"], doc["isin"], doc["call_date"], doc["code_commit"]) == (
        True, False, SHA, "INE000000001", "2025-05-01", "abc123")
    assert doc["models"]["cohere"]["revision"] == check.MODELS["cohere"][1] and "not a source" in doc["audio_note"]
    with pytest.raises(runner.Abort, match="fresh folder"):
        go(tmp_path, job(1), job(2))
    assert fake.count["new"] == 1


# the ten injected cases of the 23 Dec review
def test_stop_outage_keeps_the_lease_open_and_raises_an_alert(tmp_path, monkeypatch):
    use(monkeypatch, stop_fails=True)
    with pytest.raises(runner.Abort, match="could not confirm"):
        go(tmp_path)
    assert open_names() and (tmp_path / "state" / "ALERT.txt").exists()
    fake = use(monkeypatch)  # the next start finds it, stops it, and starts nothing
    fake.machines = {open_names()[0]: "ep"}
    with pytest.raises(runner.Abort, match="blocks every start"):
        go(tmp_path, job(2), out="again")
    assert not fake.machines and "new" not in fake.calls and not (tmp_path / "state" / "ALERT.txt").exists()
    settle_all(tmp_path)
    assert go(tmp_path, job(2), out="later")["left"] == 0


def test_unreadable_usage_starts_nothing(tmp_path, monkeypatch):
    fake = use(monkeypatch, usage_fails=True)
    with pytest.raises(runner.Abort, match="cannot be read"):
        go(tmp_path)
    assert "new" not in fake.calls and not open_names() and booked() == 0


def test_dead_session_is_stopped_and_bounded(tmp_path, monkeypatch):
    fake = use(monkeypatch, dead="poll")
    summary = go(tmp_path)
    assert summary["left"] == 1 and summary["leases"] == 1 and fake.count["new"] == 1 and not fake.machines
    assert notes(tmp_path, "unfinished")["c1"] == "not reached: lost"
    settle_all(tmp_path)
    CLOCK[0] += 3600
    beat(tmp_path)
    assert go(tmp_path, out="again")["failed"] == []  # a lost machine never retires a call


def test_corrupt_download_is_never_accepted(tmp_path, monkeypatch):
    fake = use(monkeypatch, corrupt=True)
    summary = go(tmp_path)
    assert summary["left"] == 1 and not fake.machines and not list((tmp_path / "out" / "_parts").rglob("*.json"))


def test_disk_full_on_write_leaves_the_call_to_be_redone(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    real = check.os.replace

    def full(src, dst):
        if Path(dst).name == "c1.json" and Path(dst).parent.name == "out":
            raise OSError(28, "disk full")
        real(src, dst)

    monkeypatch.setattr(check.os, "replace", full)
    with pytest.raises(OSError):
        go(tmp_path)
    assert not fake.machines and not (tmp_path / "out" / "c1.json").exists()
    monkeypatch.setattr(check.os, "replace", real)
    settle_all(tmp_path)
    assert go(tmp_path, out="again")["left"] == 0 and fake.count["new"] == 2


def test_broken_result_on_disk_is_redone_not_skipped(tmp_path, monkeypatch):
    use(monkeypatch)
    go(tmp_path)
    good = result(tmp_path)
    (tmp_path / "out" / "c1.json").write_text("{")
    saved = runner.Store(tmp_path / "out", "abc123", check.ENGINES)
    assert not saved.done(job()) and list((tmp_path / "out" / "_quarantine").glob("c1.json.*"))
    assert saved.assemble(job()) and result(tmp_path) == good  # recomputed from the saved engine outputs


def test_units_reaching_the_floor_stop_the_machine_mid_lease(tmp_path, monkeypatch):
    fake = use(monkeypatch, hang=True, floor_after=3)
    summary = go(tmp_path)
    assert summary["stopped"] == "units" and fake.count["new"] == 1 and not fake.machines


def test_unreadable_session_list_is_not_read_as_empty(tmp_path, monkeypatch):
    fake = use(monkeypatch, list_fails=True)
    with pytest.raises(runner.Abort, match="cannot be read"):
        go(tmp_path)
    assert "new" not in fake.calls


def test_a_503_after_a_real_allocation_is_one_request_one_lease_fully_booked(tmp_path, monkeypatch):
    fake = use(monkeypatch, new_503=True)
    with pytest.raises(runner.Abort, match="no T4"):
        go(tmp_path)
    assert fake.count["new"] == 1 and not fake.machines and len(open_names()) == 1 and booked() == FULL
    assert runner.stopped_proof(runner.open_leases()[0]) is not None
    # without valid proof (e.g. crash before proof), the lease still blocks every start
    runner.lease_file(open_names()[0], "stopped").unlink()
    assert len(runner.blocking_leases()) == 1
    with pytest.raises(runner.Abort, match="a lease is still open"):
        runner.allocate(runner.UNIT_FLOOR, lambda m: None)
    with pytest.raises(runner.Abort):
        go(tmp_path, out="again")
    assert fake.count["new"] == 1


def test_a_refused_request_stays_charged_and_blocks(tmp_path, monkeypatch):
    fake = use(monkeypatch, refused=True)
    with pytest.raises(runner.Abort, match="could not confirm"):
        go(tmp_path)
    assert fake.count["new"] == 1 and len(open_names()) == 1 and booked() == FULL


def test_no_progress_ends_the_lease(tmp_path, monkeypatch):
    fake = use(monkeypatch, hang=True)
    summary = go(tmp_path, stall_s=-1)
    assert summary["stopped"] == "stalled" and summary["leases"] == 1 and not fake.machines


def test_only_a_t4_at_a_t4_price_with_an_armed_timer_is_used(tmp_path, monkeypatch):
    for n, faults in enumerate(({"gpu": "NVIDIA L4"}, {"rate": 2.7}, {"rate": 0}, {"unarmed": True})):
        fake = use(monkeypatch, **faults)
        with pytest.raises(runner.Abort):
            go(tmp_path, out=f"o{n}")
        assert not fake.machines and not getattr(fake, "started", False), faults
        settle_all(tmp_path)
        (tmp_path / "state" / "failed.json").unlink(missing_ok=True)  # an empty machine leaves calls waiting


def test_start_needs_floor_plus_one_whole_lease_and_no_other_machine(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    fake.balance = 22.4
    with pytest.raises(runner.Abort, match="does not stay above"):
        go(tmp_path)
    assert "new" not in fake.calls
    fake.balance, fake.machines = 100.0, {"?": "someone-else"}
    with pytest.raises(runner.Abort, match="another"):
        go(tmp_path, out="b")
    assert fake.machines == {"?": "someone-else"} and "stop" not in fake.calls and booked() == 0
    with pytest.raises(runner.Abort, match="at most"):
        go(tmp_path, out="c", lease_s=runner.LEASE_S + 1)


def test_a_lost_machine_is_not_replaced_and_the_rest_waits_for_the_next_command(tmp_path, monkeypatch):
    fake = use(monkeypatch, engines=("whisper", "parakeet"))  # the machine gives two engines only
    summary = go(tmp_path)
    assert summary["left"] == 1 and fake.count["new"] == 1
    left = (tmp_path / "out" / "_run" / "remaining.jsonl").read_text().splitlines()
    assert [json.loads(x)["id"] for x in left] == ["c1"]


def test_a_recording_refused_to_colab_is_relayed_once(tmp_path, monkeypatch):
    fake = use(monkeypatch, fetch_refused="c1")

    def through_pc(j, session, remote_path):
        fake.files[remote_path] = b"audio"
        return {"drive": "gdrive_neo:x", "sha256": SHA}

    monkeypatch.setattr(runner, "relay", through_pc)
    assert go(tmp_path)["left"] == 0 and result(tmp_path)["drive_copy"] == "gdrive_neo:x"


def test_relay_keeps_bytes_off_disk_and_verifies_the_drive_copy():
    import hashlib

    class Reply(io.BytesIO):
        headers = {"Content-Length": "5"}

    data = relay.read_capped("https://x", lambda *a, **k: Reply(b"audio"))

    def rclone(argv, **kwargs):
        size = 5 if argv[1] == "lsjson" else 0
        return subprocess.CompletedProcess(argv, 0, json.dumps(
            [{"Size": size, "Hashes": {"md5": hashlib.md5(data).hexdigest()}}]).encode())

    assert relay.to_drive(data, "gdrive_neo:a/b", rclone)["bytes"] == 5
    with pytest.raises(ValueError, match="verify"):
        relay.to_drive(b"other", "gdrive_neo:a/b", rclone)
    with pytest.raises(ValueError, match="short"):
        relay.read_capped("https://x", lambda *a, **k: Reply(b"aud"))


CHILD = """
import json, sys, time
from pathlib import Path
from reality_engine.scripts import audio_colab as runner
from reality_engine.tests.fake_colab import Fake

class Hanging(Fake):
    def op_poll(self, a):
        Path(sys.argv[3]).write_text("polling")
        time.sleep(120)

runner.code_commit = lambda: "abc123"
runner.sweeper.installed = lambda: True
runner.STATE = Path(sys.argv[4])
runner.cli = Hanging(Path(sys.argv[1]))
runner.run(Path(sys.argv[2]), Path(sys.argv[2]).parent / "child", poll_s=0, log=lambda m: None)
"""


@pytest.fixture
def child(tmp_path):
    """A real second controller process, held in the middle of a lease."""
    remote, ready = tmp_path / "remote.json", tmp_path / "ready"
    grant(tmp_path)
    proc = subprocess.Popen([sys.executable, "-B", "-c", CHILD, str(remote), str(queue_file(tmp_path)), str(ready),
                             str(tmp_path / "state")],
                            cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    end = time.monotonic() + 30
    while not ready.exists():
        assert proc.poll() is None and time.monotonic() < end, "child did not reach the lease"
        threading.Event().wait(0.05)
    yield proc, remote
    proc.kill()


def test_two_starts_at_once_give_one_machine(tmp_path, monkeypatch, child):
    fake = use(monkeypatch)
    with pytest.raises(runner.Busy):
        go(tmp_path)
    assert fake.calls == [] and len(json.loads(child[1].read_text())["machines"]) == 1


def test_after_power_loss_the_next_start_stops_the_orphan_first(tmp_path, monkeypatch, child):
    proc, remote = child
    proc.kill()  # no finally block runs
    proc.wait()
    fake = Fake(remote)
    assert booked() == FULL and len(fake.machines) == 1 and open_names() == list(fake.machines)
    monkeypatch.setattr(runner, "cli", fake)
    before = len(fake.calls)
    with pytest.raises(runner.Abort, match="blocks every start"):
        go(tmp_path)
    seen = fake.calls[before:]
    assert "stop" in seen and "new" not in seen and not fake.machines
    settle_all(tmp_path)
    assert go(tmp_path, out="later")["left"] == 0


def test_the_machine_ends_itself_and_retries_a_refused_release(tmp_path):
    hits = []

    class Server(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            hits.append(self.path)
            self.send_response(200 if len(hits) > 1 else 500)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    began = time.monotonic()
    proc = subprocess.run([sys.executable, "-I", "-B", guard.__file__, "0.5"], timeout=30, capture_output=True,
                          env={**os.environ, "TBE_RUNTIME_ADDR": f"127.0.0.1:{server.server_port}",
                               "GUARD_RETRY_S": "0.1"})
    server.shutdown()
    assert proc.returncode == 0 and hits == ["/unassign", "/unassign"] and time.monotonic() - began >= 0.5


def test_no_address_or_token_leaves_the_worker_or_the_runner(tmp_path, monkeypatch, capsys):
    secret = "https://cdn.x/a.mp3?Signature=SEKRET123"
    for name in ("in", "meta", "failed"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(worker.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 22))
    assert worker.prepare(tmp_path, [{"id": "c1", "url": secret}]) == []
    worker.fail(tmp_path, "c2", f"boom at {secret}")
    text = capsys.readouterr().out + "".join(p.read_text() for p in (tmp_path / "failed").iterdir())
    assert "SEKRET" not in text and "curl exit 22" in text
    use(monkeypatch, dead="start")
    grant(tmp_path)
    logged = []
    runner.run(queue_file(tmp_path), tmp_path / "out", log=logged.append)
    assert "eyJab" not in " ".join(logged)


def whole_result(**change) -> dict:
    doc = {"id": "c1", "isin": "INE000000001", "call_date": "2025-05-01", "search_only": True, "sha256": SHA,
           "code_commit": "abc123", "duration_s": 1200, "chunks": [[0, 1200]],
           "models": {e: {"model": check.MODELS[e][0], "revision": check.MODELS[e][1]} for e in check.ENGINES},
           "engines": {e: engine_items(e, 1200) * (1 if e == "nemotron" else 2) for e in check.ENGINES}}
    for e in ("whisper", "parakeet", "cohere"):
        doc["engines"][e] = [["word", i * 1.0, i + 1.0] for i in range(1199)]
    return doc | change


def with_engine(name, items):
    return whole_result(engines=whole_result()["engines"] | {name: items})


@pytest.mark.parametrize("doc", [
    whole_result(search_only=False),
    whole_result(chunks=[[0, 600]]),
    whole_result(code_commit="older"),
    whole_result(sha256=""),
    whole_result(models={e: None for e in check.ENGINES}),
    whole_result(engines=[]),
    with_engine("cohere", [["word", i * 0.5, i * 0.5 + 0.5] for i in range(1200)]),  # first half only
    with_engine("whisper", [["", i * 1.0, i + 1.0] for i in range(1199)]),
    with_engine("parakeet", [["word", 1199.0, 1200.0]] * 900),
    with_engine("nemotron", [[0.0, 1.0, "speaker_0"]]),
    with_engine("nemotron", []),
], ids=["flag", "pieces", "code", "hash", "models", "shape", "half", "empty-words", "bunched", "one-second", "none"])
def test_a_result_that_misses_binding_models_or_coverage_is_refused(doc):
    assert check.problems(whole_result(), job(), commit="abc123") == []
    assert check.problems(doc, job(), commit="abc123")


def test_the_search_only_mark_cannot_be_dropped_by_the_next_step():
    raw = {"id": "x", "duration_s": 10.0, "sent_s": 10.0, "search_only": False, "isin": "INE000000001", "sha256": SHA,
           "engines": {"a": [["hello", 0, 1]], "d": [[0, 10, "s"]]}}
    for bad in (raw, sealed(raw | {"sha256": "x"}), sealed({k: v for k, v in raw.items() if k != "sha256"})):
        with pytest.raises(ValueError, match="SHA-256"):
            merge(bad, "a", [], "d", 1, 2)
    doc = merge(sealed(raw), "a", [], "d", 1, 2)
    assert doc["seal"] == check.seal(doc)
    assert doc["search_only"] is True and all(t["search_only"] is True for t in doc["turns"])
    assert doc["isin"] == "INE000000001"


def test_one_malformed_file_never_stops_the_text_merge(tmp_path):
    raw, out = tmp_path / "raw", tmp_path / "turns"
    raw.mkdir()
    out.mkdir()
    good = sealed({"id": "b", "duration_s": 10.0, "sent_s": 10.0, "sha256": SHA,
                   "engines": {"a": [["hello", 0, 1]], "d": [[0, 10, "s"]]}})
    (raw / "a.json").write_text("{")
    (raw / "b.json").write_text(json.dumps(good))
    (raw / "c.json").write_text("[]")
    (raw / "failed.json").write_text("{}")
    done, bad = merge_folder(raw, out, "a", [], "d", 1, 2)
    assert done == 1 and len(bad) == 2 and (raw / "failed.json").exists()
    assert sorted(p.name for p in (raw / "_quarantine").iterdir()) == ["a.json.merge", "c.json.merge"]


def test_audio_text_is_search_only_to_the_real_reader_even_with_no_flag(tmp_path):
    folder = tmp_path / "turns"
    folder.mkdir()
    doc = {"id": "c1", "sha256": SHA, "isin": "INE000000001", "company": "Acme Limited", "call_date": "",
           "turns": [{"text": "capex will be 300 crore next year", "speaker": "Ravi Shah", "kind": "management"}]}
    (folder / "c1.json").write_text(json.dumps(sealed(doc)))  # no search_only anywhere
    db = tmp_path / store.AUDIO_FOLDER / "calls_audio.search_only.db"
    assert store.build(folder, db) == (1, [])
    renamed = tmp_path / "plain.db"
    renamed.write_bytes(db.read_bytes())
    for path in (db, renamed):
        found = call_ask.dispatch("search_calls", {"words": ["capex"]}, db=str(path))
        assert found["search_only"] is True and "not a source" in found["audio_note"]
        assert found["hits"][0]["speaker"] == "unsure" and "Ravi" not in json.dumps(found)
        assert found["hits"][0]["role"] == "unknown"
        with pytest.raises(ValueError, match="search only"):
            load_fact.load(path, tmp_path / "facts.db")


def row(n, isin, link, date="2025-05-01", filed="2025-05-02T10:00:00"):
    return {"event_id": f"CE{n}", "isin": isin, "company_name": "x", "call_date": date, "filing_time_ist": filed,
            "link": link, "recording_newsid": f"news{n}", "recording_attachment": ""}


def test_queue_keeps_every_row_in_one_class_direct_and_newest_first():
    a, b = "INE000000001", "INE000000002"
    rows = [row(1, a, "https://x/old.mp3", "2024-05-01"), row(2, b, "http://x/new.mp3", "", "2025-09-01T09:00:00"),
            row(3, a, "https://x/page"), row(4, a, "https://x/gone"), row(5, b, "http://x/new.mp3", ""),
            row(6, b, "https://x/no")]
    kinds = {"page": "page", "gone": "dead", "no": "refused"}
    probes = {r["link"]: {"url": r["link"], "class": kinds.get(r["link"].rsplit("/", 1)[1], "direct"),
                          "detail": "", "final": queue.https(r["link"])} for r in rows}
    jobs, rest = queue.build(rows, probes, {})
    assert [j["event_id"] for j in jobs] == ["CE2", "CE1"] and len(jobs) + len(rest) == len(rows)
    assert jobs[0]["call_date"] == "unknown" and "gives none" in jobs[0]["call_date_note"] and jobs[0]["filed_at"]
    assert jobs[0]["url"].startswith("https://")
    assert sorted(r[2] for r in rest) == ["dead", "duplicate", "page", "refused"]


def test_probe_reads_the_first_bytes_and_one_site_that_keeps_refusing_is_left_alone(tmp_path):
    assert queue.classify(206, "application/octet-stream", b"ID3\x04") == "direct"
    assert queue.classify(200, "audio/mpeg", b"<!DOCTYPE html>") == "page"
    assert queue.classify(200, "application/pdf", b"%PDF-1.7") == "page"
    assert queue.classify(404, "", b"") == "dead" and queue.classify(403, "", b"") == "refused"
    asked = []

    def no(url):
        asked.append(url)
        return {"url": url, "class": "refused", "detail": "HTTP 403", "final": url}

    done = queue.probe_all([f"https://x/{n}" for n in range(40)], tmp_path / "p.jsonl", one=no, pause=0)
    assert queue.GIVE_UP_AFTER <= len(asked) <= queue.GIVE_UP_AFTER + 4 and done["https://x/39"]["class"] == "not_probed"

    def slow(*args, **kwargs):
        raise TimeoutError

    assert queue.probe("https://x/slow", slow)["class"] == "not_probed"


# the second review's injected faults
def test_one_empty_list_after_a_request_does_not_lose_the_machine(tmp_path, monkeypatch):
    fake = use(monkeypatch, new_times_out=True, list_empty_at=(2,))
    with pytest.raises(runner.Abort):
        go(tmp_path)
    assert not fake.machines and fake.count["stop"] >= 1 and len(open_names()) == 1 and booked() == FULL


def test_an_allocation_that_times_out_unseen_stays_charged_and_blocks_the_next(tmp_path, monkeypatch):
    fake = use(monkeypatch, new_times_out=True, invisible=True)
    with pytest.raises(runner.Abort, match="could not confirm"):
        go(tmp_path)
    assert open_names() and len(fake.machines) == 1 and booked() == FULL
    with pytest.raises(runner.Abort, match="could not confirm"):
        go(tmp_path, out="again")
    assert fake.count["new"] == 1


def test_two_empty_lists_with_a_live_unarmed_machine_do_not_lose_it(tmp_path, monkeypatch):
    fake = use(monkeypatch, unarmed=True, list_empty_at=(3, 4))
    with pytest.raises(runner.Abort, match="arm"):
        go(tmp_path)
    assert not fake.machines and fake.count["stop"] >= 1 and len(open_names()) == 1 and booked() == FULL


@pytest.mark.parametrize("age", [None, 11 * 60], ids=["never-ran", "stale"])
def test_no_machine_is_asked_for_without_a_fresh_sweeper_heartbeat(tmp_path, monkeypatch, age):
    fake = use(monkeypatch)
    (tmp_path / "state" / "sweeper.beat").unlink()
    if age:
        beat(tmp_path, age)
    with pytest.raises(runner.Abort, match="heartbeat"):
        go(tmp_path)
    assert "new" not in fake.calls and not open_names()


def test_a_controller_killed_before_the_timer_is_covered_by_the_sweeper_alone(tmp_path, monkeypatch):
    fake = use(monkeypatch)

    class Killed(BaseException):
        pass

    def die(args, session):  # the upload of the timer script: after allocation, before any timer
        raise Killed

    fake.do_upload = die
    monkeypatch.setattr(runner, "stop_owned", lambda log=print: None)  # a dead process runs no cleanup
    with pytest.raises(Killed):
        go(tmp_path)
    name = open_names()[0]
    account = Account((name, "ep-" + name))
    start = runner.open_leases()[0]["start"]
    sweeper.sweep(account, now=start + 99 * 60)
    assert account.rows  # still within its hard end
    sweeper.sweep(account, now=start + 101 * 60)
    assert not account.rows and open_names() == [name]
    for minutes in (131, 141):
        sweeper.sweep(account, now=start + minutes * 60)
    assert not open_names() and booked() == FULL


def test_the_sweeper_stops_an_abandoned_lease_at_once_and_closes_unseen_ones_only_late(tmp_path):
    record = runner.open_lease("audio-0000aaaa")
    start = record["start"]
    empty = Account()
    for minutes in (1, 129, 131):
        sweeper.sweep(empty, now=start + minutes * 60)
        assert open_names(), minutes  # an empty list proves nothing before hard end + 30 min, nor once
    sweeper.sweep(lambda *a: (1, "boom"), now=start + 136 * 60)
    assert open_names()
    sweeper.sweep(empty, now=start + 141 * 60)
    assert not open_names() and runner.all_leases()[0]["closed"]["seconds"] == 6300
    CLOCK[0] += 3 * 3600
    second = runner.open_lease("audio-1111bbbb")
    runner.lease_file(second["name"], "abandoned").touch()
    account = Account((second["name"], "e1"))
    sweeper.sweep(account, now=second["start"] + 60)
    assert not account.rows and open_names() == [second["name"]]  # accepted and gone once: still charged


def test_an_unchanging_balance_cannot_be_spent_again_and_again(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    fake.balance = 27.0  # never moves: only the bookings can stop the third lease
    for n in (1, 2):
        assert go(tmp_path, job(n), out=f"o{n}")["left"] == 0 and booked() == n * FULL
        settle_all(tmp_path)
    with pytest.raises(runner.Abort, match="does not stay above"):
        go(tmp_path, job(3), out="third")
    assert fake.count["new"] == 2 and booked() == 2 * FULL


def test_a_crash_leaves_the_whole_dearest_lease_booked(tmp_path, monkeypatch):
    use(monkeypatch, stop_fails=True)
    with pytest.raises(runner.Abort):
        go(tmp_path)
    assert booked() == FULL and len(open_names()) == 1  # nothing of it is given back


@pytest.mark.parametrize("change", [{"isin": "INE000000009"}, {"call_date": "2025-06-06"}, {"sha256": "b" * 64},
                                    {"code": "newer"}, {"model": "whisper"}])
def test_saved_output_is_redone_and_never_relabelled(tmp_path, monkeypatch, change):
    fake = use(monkeypatch)
    go(tmp_path)
    commit = change.get("code", "abc123")
    if "model" in change:
        monkeypatch.setitem(check.MODELS, "whisper", (check.MODELS["whisper"][0], "0" * 40))
    wanted = job(1, **{k: v for k, v in change.items() if k in ("isin", "call_date", "sha256")})
    saved = runner.Store(tmp_path / "out", commit, check.ENGINES)
    (tmp_path / "out" / "c1.json").unlink()
    assert not saved.assemble(wanted) and not (tmp_path / "out" / "c1.json").exists()
    assert list((tmp_path / "out" / "_quarantine").iterdir())
    monkeypatch.setattr(runner, "code_commit", lambda: commit)
    settle_all(tmp_path)
    if "sha256" in change:
        fake.faults["sha"] = {"c1": change["sha256"]}
    assert go(tmp_path, wanted, out="redone")["left"] == 0  # computed again, bound to what is now asked
    doc = json.loads((tmp_path / "redone" / "c1.json").read_text())
    assert all(doc[k] == v for k, v in wanted.items() if k in ("isin", "call_date", "sha256"))
    assert doc["code_commit"] == commit and doc["models"]["whisper"]["revision"] == check.MODELS["whisper"][1]


def test_a_call_that_keeps_failing_waits_longer_and_is_listed_but_never_dropped(tmp_path, monkeypatch):
    fake = use(monkeypatch, fails=("c2",), reason="only 12 s of audio")
    for n, hours in enumerate((1, 4, 24, 168, 168), 1):
        summary = go(tmp_path, job(1), job(2), out=f"run{n}")
        entry = json.loads((tmp_path / "state" / "failed.json").read_text())["c2"]
        assert entry["fails"] == n and entry["not_before"] - time.time() == pytest.approx(hours * 3600, abs=60)
        assert summary["failed"] == (["c2"] if n >= 4 else [])
        assert "c2" in (tmp_path / f"run{n}" / "_run" / "remaining.jsonl").read_text()
        settle_all(tmp_path)
        CLOCK[0] += hours * 3600
        beat(tmp_path)
    assert list(json.loads((tmp_path / "state" / "needs_a_look.json").read_text())) == ["c2"]
    fake.faults["fails"] = ()
    moved = go(tmp_path, job(2, url="https://x/moved.mp3"), out="moved")  # another address: checked anew
    assert moved["leases"] == 1 and moved["left"] == 0


def test_the_same_recording_of_one_company_is_kept_once(tmp_path, monkeypatch):
    use(monkeypatch, sha={"c1": SHA, "c2": SHA})
    summary = go(tmp_path, job(1), job(2, isin="INE000000001"))
    assert summary["duplicates"] == 1 and summary["left"] == 0 and not (tmp_path / "out" / "c2.json").exists()


def test_malformed_saved_files_are_set_aside_and_the_rest_goes_on(tmp_path, monkeypatch):
    use(monkeypatch)
    (tmp_path / "state" / "failed.json").write_text("[1]")
    go(tmp_path)
    (tmp_path / "out" / "c1.json").unlink()
    saved = runner.Store(tmp_path / "out", "abc123", check.ENGINES)
    meta = tmp_path / "out" / "_parts" / "meta" / "c1.json"
    good = meta.read_text()
    meta.write_text("[1]")
    assert not saved.assemble(job(1)) and list((tmp_path / "out" / "_quarantine").iterdir())
    meta.write_text(good)
    for engine in check.ENGINES:  # what was set aside is made again; the same store goes on
        aside = next((tmp_path / "out" / "_quarantine").glob(f"c1.{engine}.json.*"), None)
        if aside:
            aside.replace(tmp_path / "out" / "_parts" / "parts" / f"c1.{engine}.json")
    assert saved.assemble(job(1)) and saved.done(job(1)) and result(tmp_path)["id"] == "c1"


def test_witnesses_are_switched_on_by_name(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    go(tmp_path, engines=(*check.ENGINES, "turbo", "ultra"))
    assert set(result(tmp_path)["engines"]) == set(check.ENGINES) | {"turbo", "ultra"}
    with pytest.raises(runner.Abort, match="cohere"):
        go(tmp_path, out="b", engines=("whisper", "nemotron"))


def test_timed_words_are_rebuilt_from_pieces_of_words():
    tokens = [{"token": t, "start": i, "end": i + 1} for i, t in enumerate(["m", "ister", " Qu", "il", "ter", ","])]
    assert worker.words_from_tokens("mister Quilter,", tokens) == [["mister", 0, 2], ["Quilter,", 2, 6]]


def test_every_reader_of_audio_text_says_it_is_not_sure(tmp_path, monkeypatch):
    folder = tmp_path / "turns"
    folder.mkdir()
    doc = {"id": "c1", "sha256": SHA, "isin": "INE000000001", "company": "Acme Limited", "call_date": "unknown",
           "call_date_note": "date not known: the calls list gives none",
           "turns": [{"text": "capex will be 300 crore next year", "speaker": "Ravi Shah"}]}
    (folder / "c1.json").write_text(json.dumps(sealed(doc)))
    db = str(tmp_path / store.AUDIO_FOLDER / "calls_audio.search_only.db")
    assert store.build(folder, Path(db)) == (1, [])
    catalogue(tmp_path, monkeypatch)

    def records(value):
        if isinstance(value, dict):
            yield value
            value = list(value.values())
        for item in value if isinstance(value, list) else []:
            yield from records(item)

    company, doc_hash = "INE000000001", SHA
    replies = [call_ask.search_calls(["capex"], db=db), call_ask.list_calls(company, db=db),
               call_ask.read_turns(doc_hash, turns=[1], db=db), call_ask.follow_topic(company, ["capex"], db=db),
               call_ask.find_company("Acme", db=db), call_ask.search_calls(["nothing-here"], db=db),
               call_turns.lookup(db, words="capex"), call_turns.store_stats(db)]
    monkeypatch.setenv("CALL_STORE", db)
    replies.append(call_ask.search_calls(["capex"]))
    for reply in replies:
        assert reply["search_only"] is True and "not a source" in reply["audio_note"]
        assert all(r["sure"] is False and "not a source" in r["audio_note"] for r in records(reply))
    assert all(r["sure"] is False for r in call_turns.get_statements(db, doc_hash))
    listed = replies[1]["calls"][0]
    assert listed["call_date"] is None and listed["call_date_printed"].startswith("unknown: date not known")


def test_merged_figures_are_never_sure_even_when_the_engines_agree(tmp_path):
    words = [[w, i, i + 1] for i, w in enumerate("revenue was 118 crore this year".split())]
    raw = {"id": "x", "duration_s": 10.0, "sent_s": 10.0, "isin": "INE000000001",
           "engines": {"a": words, "b": words, "d": [[0, 10, "s"]]}}
    out = merge(sealed(raw | {"sha256": SHA}), "a", ["b"], "d", 1, 2)
    figure = out["turns"][0]["figures"][0]
    assert (out["sure"], out["turns"][0]["sure"], figure["sure"], figure["unsure"], figure["agreed"]) == (
        False, False, False, True, True)
    assert "118[?]" in out["turns"][0]["text_marked"] and "not a source" in out["audio_note"]
    assert "not a source" in out["turns"][0]["audio_note"] and "not a source" in figure["audio_note"]


def test_merge_never_overwrites(tmp_path):
    raw, out = tmp_path / "raw", tmp_path / "turns"
    raw.mkdir()
    out.mkdir()
    (out / "old.json").write_text("{}")
    with pytest.raises(ValueError, match="fresh"):
        merge_folder(raw, out, "a", [], "d", 1, 2)


def test_a_file_job_is_pinned_by_its_bytes_and_a_wrong_hash_is_refused(tmp_path):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"one")
    jobs, bad = runner.load_queue(queue_file(tmp_path, job(1, file=str(audio)), job(2, file=str(audio), sha256=SHA)))
    assert jobs[0]["sha256"] == hashlib.sha256(b"one").hexdigest() and len(bad) == 1


def test_every_rejection_is_recorded_and_the_command_fails(tmp_path, monkeypatch, capsys):
    use(monkeypatch)  # the machine hashes another recording than the one the queue pins
    queue_path = queue_file(tmp_path, job(1, sha256="b" * 64), {"id": "bad"})
    grant(tmp_path)
    monkeypatch.setattr(sys, "argv", ["audio_colab", "run", "--queue", str(queue_path), "--out", str(tmp_path / "out")])
    with pytest.raises(SystemExit) as stop:
        runner.main()
    assert stop.value.code == 2
    assert "sha256" in notes(tmp_path, "unfinished")["c1"] and notes(tmp_path, "rejected")


# the separate sweeper
class Account:
    def __init__(self, *rows):
        self.rows, self.stopped, self.refuses = list(rows), [], False

    def __call__(self, *args):
        if args[0] == "stop":
            if self.refuses or not any(args[2] in r for r in self.rows):
                return 1, "[colab] Session not found."
            self.stopped.append(args[2])
            self.rows = [r for r in self.rows if args[2] not in r]
            return 0, "[colab] Session terminated."
        if not self.rows:
            return 0, "[colab] No active sessions found on server."
        return 0, "\n".join(f"[{n}] {e} | Hardware: T4 | Shape: Standard" for n, e in self.rows)


def test_the_sweeper_ends_every_session_that_no_live_lease_names(tmp_path):
    record = runner.open_lease("audio-0000aaaa")
    account = Account((record["name"], "e1"), ("?", "e2"), ("work", "e3"), ("audio-1111bbbb", "e4"))
    sweeper.sweep(account, now=record["start"] + 60)
    assert [r[0] for r in account.rows] == ["audio-0000aaaa"] and sorted(account.stopped) == ["audio-1111bbbb", "e2", "work"]
    sweeper.sweep(account, now=record["start"] + 101 * 60)
    assert not account.rows and open_names() == [record["name"]]
    beaten = json.loads((tmp_path / "state" / "sweeper.beat").read_text())
    assert beaten["at"] == record["start"] + 101 * 60


def test_a_corrupt_lease_protects_nothing_and_a_closed_one_is_not_rewritten(tmp_path):
    record = runner.open_lease("audio-0000aaaa")
    first = record["hard_end"] + runner.GRACE_S + 1
    sweeper.close(tmp_path / "state", record, first)
    CLOCK[0] += 3 * 3600
    sweeper.close(tmp_path / "state", record, time.time())
    assert runner.all_leases()[0]["closed"]["at"] == first
    runner.lease_file("audio-1111bbbb").write_text("{")
    with pytest.raises(runner.Abort, match="unreadable lease"):
        runner.open_leases()
    account = Account(("audio-1111bbbb", "e1"))
    sweeper.sweep(account, now=time.time())
    assert not account.rows


def test_the_sweeper_gives_no_heartbeat_when_it_cannot_stop(tmp_path):
    (tmp_path / "state" / "sweeper.beat").unlink()
    account = Account(("work", "e1"))
    account.refuses = True
    sweeper.sweep(account, now=1.0)
    assert not (tmp_path / "state" / "sweeper.beat").exists()


def test_sweeper_logs_what_it_cannot_do_and_shares_no_code_with_the_controller(tmp_path):
    sweeper.sweep(lambda *a: (1, "boom"), now=1.0)
    assert "cannot read the session list" in (tmp_path / "state" / "sweeper.log").read_text()
    source = Path(sweeper.__file__).read_text(encoding="utf-8")
    assert "reality_engine" not in source


# the fourth review's faults
def test_an_accepted_stop_and_one_hidden_list_close_nothing(tmp_path, monkeypatch):
    record = leased(tmp_path)
    runner.lease_file(record["name"], "abandoned").touch()
    name = record["name"]

    def account(*args):  # says it stopped, keeps the machine, and the list that follows does not show it
        if args[0] == "stop":
            account.hide = True
            return 0, "[colab] Session terminated."
        if account.__dict__.pop("hide", False):
            return 0, "[colab] No active sessions found on server."
        return 0, f"[{name}] e1 | Hardware: T4 | Shape: Standard"

    account.hide = False
    sweeper.sweep(account, now=record["start"] + 62)
    assert open_names() == [name] and booked() == FULL
    fake = use(monkeypatch, list_empty_at=(2,))
    fake.machines = {name: "e1"}
    fake.do_stop = lambda args, session: (0, "[colab] Session terminated.")
    with pytest.raises(runner.Abort, match="could not confirm"):  # one hidden empty list is not proof
        runner.stop_owned(log=lambda m: None)
    assert open_names() == [name] and booked() == FULL and name in fake.machines
    assert runner.stopped_proof(runner.open_leases()[0]) is None
    with pytest.raises(runner.Abort, match="could not confirm"):  # seen again: not believed gone
        runner.stop_owned(log=lambda m: None)


def test_a_heartbeat_ahead_of_the_clock_starts_nothing(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    for ahead in (3600, 30, runner.sweeper.SKEW_S + 1):
        beat(tmp_path, -ahead)
        with pytest.raises(runner.Abort, match="clock|heartbeat"):
            go(tmp_path, out=f"o{ahead}")
    assert "new" not in fake.calls


def test_a_clock_that_went_back_blocks_stops_everything_and_books_nothing_negative(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    record = leased(tmp_path)
    account = Account((record["name"], "e1"))
    sweeper.sweep(account, now=record["start"] + 60)
    assert account.rows
    (tmp_path / "state" / "sweeper.beat").unlink()
    sweeper.sweep(account, now=record["start"] - 3600)
    assert not account.rows and open_names() and booked() == FULL
    assert not (tmp_path / "state" / "sweeper.beat").exists()
    CLOCK[0] -= 3600
    beat(tmp_path)
    with pytest.raises(runner.Abort, match="clock"):
        runner.sweeper_alive()
    assert "new" not in fake.calls


def test_the_heartbeat_is_checked_immediately_before_the_request(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    real = fake.do_usage

    def the_sweeper_dies_meanwhile(args, session):
        (tmp_path / "state" / "sweeper.beat").unlink(missing_ok=True)
        return real(args, session)

    fake.do_usage = the_sweeper_dies_meanwhile
    with pytest.raises(runner.Abort, match="heartbeat"):
        go(tmp_path)
    assert "new" not in fake.calls and booked() == 0 and not open_names()


GOOD = {"name": "audio-bad", "state": "requested", "start": 1.0, "hard_end": 1.0 + runner.HARD_S,
        "worst_s": runner.HARD_S + runner.SWEEP_S}


@pytest.mark.parametrize("content", [
    "null", '"text"', "[]", '{"name": "audio-bad"', json.dumps(GOOD | {"hard_end": None}),
    json.dumps(GOOD | {"worst_s": 1}), json.dumps(GOOD | {"hard_end": 2.0}),
    json.dumps({k: v for k, v in GOOD.items() if k != "state"}),
    json.dumps(GOOD | {"start": "1"}), json.dumps(GOOD | {"hard_end": float("nan")}),
    json.dumps(GOOD | {"worst_s": -5}), json.dumps(GOOD | {"hard_end": 10**400}),
    '{"name": "audio-bad", "start": 1, "hard_end": 1e999, "worst_s": 2}', json.dumps(GOOD | {"name": "audio-other"}),
    json.dumps(GOOD | {"pad": "x" * 10000}),
], ids=["null", "text", "list", "truncated", "none", "one-second", "short-lease", "old-record", "string", "nan", "negative", "huge-int", "infinity",
        "name", "huge-file"])
def test_one_damaged_lease_never_stops_the_others_and_blocks_new_starts(tmp_path, monkeypatch, content):
    fake = use(monkeypatch)
    good = runner.open_lease("audio-0000aaaa")
    runner.lease_file("audio-bad").write_text(content)
    account = Account((good["name"], "e1"), ("audio-bad", "e2"), ("work", "e3"))
    sweeper.sweep(account, now=time.time())
    assert [r[0] for r in account.rows] == [good["name"]]
    with pytest.raises(runner.Abort, match="unreadable lease"):
        go(tmp_path)
    assert "new" not in fake.calls


@pytest.mark.parametrize("change", [{"seconds": 0}, {"seconds": -3540}, {"at": "start"}, {"why": None}, {"why": "refused"}],
                         ids=["zero", "negative", "before-start", "no-reason", "other-reason"])
def test_a_closed_record_that_does_not_fit_blocks_every_start(tmp_path, monkeypatch, change):
    fake = use(monkeypatch)
    record = runner.open_lease("audio-0000aaaa")
    closed = {"seconds": record["worst_s"], "why": sweeper.SETTLED, "at": record["hard_end"] + runner.GRACE_S + 1}
    closed |= {k: record["start"] - 10 if v == "start" else v for k, v in change.items()}
    runner.lease_file(record["name"], "closed").write_text(json.dumps(closed))
    with pytest.raises(runner.Abort, match="unreadable lease"):
        go(tmp_path)
    assert "new" not in fake.calls


def test_with_no_allowance_or_a_doubtful_one_nothing_starts(tmp_path, monkeypatch, capsys):
    fake = use(monkeypatch)
    queue_path = queue_file(tmp_path)
    for n, content in enumerate((None, "{", "null", "[]", {"units": -1}, {"units": float("nan")}, {"units": "9"},
                                 {"at": time.time() + 3600}, {"reason": ""}, {"booked": None}, {"units": 0})):
        if isinstance(content, str):
            (tmp_path / "state" / "allowance.json").write_text(content)
        elif content:
            grant(tmp_path, **content)
        with pytest.raises(runner.Abort, match="allowance"):
            runner.run(queue_path, tmp_path / f"o{n}", log=lambda m: None)
    assert "new" not in fake.calls and not open_names()
    monkeypatch.setattr(sys, "argv", ["audio_colab", "allow", "3", "--reason", "seven calls"])
    runner.main()
    assert (runner.allowance()["units"], runner.allowance()["reason"]) == (3, "seven calls")
    monkeypatch.setattr(sys, "argv", ["audio_colab", "allow", "3"])
    with pytest.raises(SystemExit):
        runner.main()
    runner.open_lease("audio-0000aaaa")
    with pytest.raises(runner.Abort, match="still open"):
        runner.allow(9, "more")


def test_ten_restarts_never_book_more_than_the_allowance(tmp_path, monkeypatch):
    fake = use(monkeypatch, fails=("c1",))
    grant(tmp_path, 6.0)
    for n in range(10):
        try:
            go(tmp_path, job(1, url=f"https://x/{n}.mp3"), out=f"o{n}")
        except runner.Abort as err:
            assert "allowance" in str(err)
        settle_all(tmp_path)
    assert fake.count["new"] == 2 and booked() == 2 * FULL <= 6.0


def test_a_crash_between_booking_and_the_request_keeps_the_booking_and_blocks(tmp_path, monkeypatch):
    fake = use(monkeypatch)

    class Crash(BaseException):
        pass

    def die(args, session):
        raise Crash

    fake.do_new = die
    monkeypatch.setattr(runner, "stop_owned", lambda log=print: None)  # a dead process runs no cleanup
    with pytest.raises(Crash):
        go(tmp_path)
    assert booked() == FULL and len(open_names()) == 1 and not fake.machines
    with pytest.raises(runner.Abort, match="blocks every start"):
        go(tmp_path, out="again")
    assert fake.count["new"] == 1


def test_the_sweeper_installs_only_on_an_account_seen_empty_twice(tmp_path):
    waits = []
    assert sweeper.quiet(Account(), waits.append) and waits == [150]
    assert not sweeper.quiet(Account(("work", "e1")), waits.append)
    assert not sweeper.quiet(lambda *a: (1, "boom"), waits.append)
    late = Account()
    assert not sweeper.quiet(late, lambda s: late.rows.append(("work", "e1")))


def test_the_store_is_known_by_its_schema_and_an_unreadable_file_counts_as_audio(tmp_path):
    import sqlite3
    plain, other = tmp_path / "plain.db", tmp_path / "other.db"
    for path in (plain, other):
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE turns(text TEXT)")
        conn.commit()
        conn.close()
    conn = sqlite3.connect(plain)
    for statement in (f"CREATE TABLE {check.AUDIO_TABLE}(note TEXT)",
                      f"ALTER TABLE {check.AUDIO_TABLE} RENAME TO marker",
                      f"ALTER TABLE marker RENAME TO {check.AUDIO_TABLE}"):
        conn.execute(statement)
    conn.commit()
    conn.close()
    assert check.is_audio_store(plain) and not check.is_audio_store(other)
    (tmp_path / "broken.db").write_bytes(b"not a database at all" * 100)
    assert check.is_audio_store(tmp_path / "broken.db") and check.is_audio_store(tmp_path / "absent.db")


def test_merge_and_store_take_only_a_recomputed_recording_hash(tmp_path):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"one")
    sha = hashlib.sha256(b"one").hexdigest()
    raw = {"id": "c1", "duration_s": 10.0, "sent_s": 10.0, "sha256": sha, "recording_file": str(audio),
           "isin": "INE000000001", "call_date": "unknown",
           "engines": {"a": [["hello", 0, 1]], "d": [[0, 10, "s"]]}}
    bad = {"missing": {k: v for k, v in raw.items() if k != "sha256"}, "short": raw | {"sha256": "x"},
           "other-file": raw | {"sha256": "b" * 64}}
    folder, out = tmp_path / "raw", tmp_path / "turns"
    folder.mkdir()
    out.mkdir()
    for name, doc in bad.items():
        (folder / f"{name}.json").write_text(json.dumps(sealed(doc)))
    (folder / "unsealed.json").write_text(json.dumps(raw))
    (folder / "edited.json").write_text(json.dumps(sealed(raw) | {"duration_s": 11.0}))
    (folder / "good.json").write_text(json.dumps(sealed(raw)))
    done, refused = merge_folder(folder, out, "a", [], "d", 1, 2)
    assert done == 1 and len(refused) == 5
    merged = json.loads((out / "good.json").read_text())
    for name, doc in {"no-seal": {k: v for k, v in merged.items() if k != "seal"},
                      "x": sealed(merged | {"sha256": "x"}), "edited": merged | {"company": "Other"}}.items():
        (out / f"{name}.json").write_text(json.dumps(doc))
    done, refused = store.build(out, tmp_path / "calls_audio.search_only.db")
    assert done == 1 and len(refused) == 3
    audio.write_bytes(b"two")  # the recording changed after it was heard
    assert store.build(out, tmp_path / "calls_audio.search_only.db")[0] == 0


def test_a_clean_run_and_the_documented_next_steps_end_without_error(tmp_path, monkeypatch, capsys):
    use(monkeypatch)
    grant(tmp_path)
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["audio_colab", "run", "--queue", str(queue_file(tmp_path)), "--out", str(out)])
    runner.main()  # no SystemExit: exit 0
    for argv in (["x", "merge", "--raw", str(out), "--out", str(out / "turns")],):
        monkeypatch.setattr(sys, "argv", argv)
        text.main()
    monkeypatch.setattr(sys, "argv", ["x", str(out / "turns"), "--db", str(tmp_path / "a.search_only.db")])
    store.main()
    assert "merged 1, quarantined 0" in capsys.readouterr().out
    assert notes(tmp_path, "unfinished") == {} and notes(tmp_path, "rejected") == {}


@pytest.mark.parametrize("name", ["unfinished", "Rejected", "FAILED", "duplicates"])
def test_reserved_names_are_refused_in_any_case(tmp_path, name):
    jobs, bad = runner.load_queue(queue_file(tmp_path, job(1, id=name), job(2), job(3, id="C2")))
    assert [j["id"] for j in jobs] == ["c2"] and len(bad) == 2


# the sixth review's bypasses
@pytest.mark.parametrize("change", [{"booked": 0.0}, {"booked": 0.0, "first": None}, {"booked": 1.0},
                                    {"booked": 2 * runner.BOOKING}, {"first": None}, {"first": 500.0}, {"reason": " "},
                                    {"reason": 7}, {"id": None}],
                         ids=["zero", "rolled-back", "no-multiple", "higher", "no-first", "other-first", "blank",
                              "reason-type", "no-id"])
def test_an_allowance_that_differs_from_its_requests_starts_nothing(tmp_path, monkeypatch, change):
    fake = use(monkeypatch)
    grant(tmp_path, runner.BOOKING)
    assert go(tmp_path)["left"] == 0
    settle_all(tmp_path)
    path = tmp_path / "state" / "allowance.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | change))
    with pytest.raises(runner.Abort, match="allowance"):
        go(tmp_path, job(2), out="again")
    assert fake.count["new"] == 1


def test_a_new_grant_counts_only_its_own_requests(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    runner.allow(3, "one")
    go(tmp_path)
    with pytest.raises(runner.Abort, match="still open"):
        runner.allow(3, "two")
    settle_all(tmp_path)
    runner.allow(3, "two")
    assert booked() == 0 and go(tmp_path, job(2), out="again")["left"] == 0 and booked() == FULL
    assert fake.count["new"] == 2


@pytest.mark.parametrize("words", [["uninstal"], ["--help"], [], ["sweep", "extra"], ["SWEEP"]])
def test_an_unknown_sweeper_word_is_an_error_and_touches_nothing(monkeypatch, words):
    touched = []
    for name in ("sweep", "install", "remove", "status"):
        monkeypatch.setattr(sweeper, name, lambda *a, n=name: touched.append(n))
    monkeypatch.setattr(sys, "argv", ["audio_colab_sweeper.py", *words])
    with pytest.raises(SystemExit) as stop:
        sweeper.main()
    assert stop.value.code == 2 and not touched


def test_uninstall_means_remove_and_remove_ends_the_heartbeat_at_once(tmp_path, monkeypatch):
    fake, ran = use(monkeypatch), []
    monkeypatch.setattr(sweeper.subprocess, "run",
                        lambda argv, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    monkeypatch.setattr(sweeper, "sweep", lambda: ran.append("sweep"))
    monkeypatch.setattr(sys, "argv", ["audio_colab_sweeper.py", "uninstall"])
    sweeper.main()
    assert [a[:2] for a in ran] == [["schtasks", "/Delete"]]
    with pytest.raises(runner.Abort, match="heartbeat"):
        go(tmp_path)
    assert "new" not in fake.calls


def test_a_start_needs_the_task_and_a_heartbeat_read_from_inside_the_file(tmp_path, monkeypatch, capsys):
    fake = use(monkeypatch)
    monkeypatch.setattr(sweeper, "installed", lambda: False)
    with pytest.raises(runner.Abort, match="not installed"):
        go(tmp_path)
    monkeypatch.setattr(sweeper, "installed", lambda: True)
    beat(tmp_path, 3600)  # an old beat in a file just written
    with pytest.raises(runner.Abort, match="heartbeat"):
        go(tmp_path, out="b")
    sweeper.status(Account())
    shown = json.loads(capsys.readouterr().out)
    assert shown["heartbeat_age_s"] >= 3599 and not shown["sweeper_allows_a_start"] and "new" not in fake.calls


@pytest.mark.parametrize("options", [{"floor": float("nan")}, {"floor": float("inf")}, {"floor": 19.9},
                                     {"lease_s": float("nan")}, {"lease_s": 0}, {"lease_s": -60}, {"batch": 0}],
                         ids=["nan", "inf", "low-floor", "lease-nan", "lease-zero", "lease-negative", "batch"])
def test_a_number_out_of_range_is_refused_before_any_booking(tmp_path, monkeypatch, options):
    fake = use(monkeypatch)
    fake.balance = 30.0
    with pytest.raises(runner.Abort, match="at least"):
        go(tmp_path, **options)
    assert not fake.calls and booked() == 0


@pytest.mark.parametrize("reading", ["9" * 400, "1.2.3"], ids=["infinite", "garbled"])
def test_a_balance_that_is_no_finite_number_books_nothing(tmp_path, monkeypatch, reading):
    fake = use(monkeypatch)
    fake.balance = reading
    with pytest.raises(runner.Abort, match="cannot be read"):
        go(tmp_path)
    assert "new" not in fake.calls and booked() == 0
    jobs, bad = runner.load_queue(queue_file(tmp_path, job(1, duration_s=float("nan")), job(2, duration_s="9")))
    assert not jobs and len(bad) == 2


def test_every_tool_and_reply_path_of_the_reader_is_marked(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "turns"
    folder.mkdir()
    doc = {"id": "c1", "sha256": SHA, "isin": "INE000000001", "company": "Acme Limited", "call_date": "2025-05-01",
           "turns": [{"text": "capex will be 300 crore next year"}]}
    (folder / "c1.json").write_text(json.dumps(sealed(doc)))
    built = tmp_path / "calls_audio.search_only.db"
    assert store.build(folder, built) == (1, [])
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "calls.db").write_bytes(built.read_bytes())  # the default store, known only by its table
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CALL_STORE", raising=False)
    catalogue(tmp_path, monkeypatch)
    rows = {"find_company": "candidates", "list_calls": "calls", "search_calls": "hits", "read_turns": "turns",
            "follow_topic": "calls"}
    asks = {"find_company": {"text": "Acme"}, "list_calls": {"company": "Acme Limited"}, "search_calls": {"words": ["capex"]},
            "read_turns": {"call": SHA, "turns": [1]}, "follow_topic": {"company": "Acme Limited", "words": ["capex"]}}
    assert set(asks) == set(call_ask.TOOLS)
    for tool, args in asks.items():
        for db in (str(built), None):
            reply = call_ask.dispatch(tool, dict(args), db=db)
            assert reply["sure"] is False and "not a source" in reply["audio_note"], (tool, db)
            assert reply[rows[tool]] and all(r["sure"] is False and r["audio_note"] for r in reply[rows[tool]]), tool
        assert call_ask.main([tool, json.dumps(args)]) == 0
        assert json.loads(capsys.readouterr().out)["sure"] is False, tool
    # a short name is only confirmed, never used; that reply is marked too
    for tool in ("list_calls", "follow_topic"):
        reply = call_ask.dispatch(tool, {**asks[tool], "company": "Acme"}, db=str(built))
        assert reply["confirmation_required"] and reply["sure"] is False, tool
    monkeypatch.delenv(call_ask.IDENTITY_ENV)  # without the company catalogue the refusals are marked too
    for tool, args in asks.items():
        assert call_ask.dispatch(tool, dict(args), db=str(built))["sure"] is False, tool


# stopped-proof early release
def write_proof(record: dict, *, abandon: bool = True, stop_at=None, first=None, second=None, raw: str | None = None):
    if abandon:
        runner.lease_file(record["name"], "abandoned").touch()
    else:
        runner.lease_file(record["name"], "abandoned").unlink(missing_ok=True)
    path = runner.lease_file(record["name"], "stopped")
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    else:
        path.write_text(json.dumps({"stop_at": stop_at, "first_empty": first, "second_empty": second}), encoding="utf-8")


def test_second_lease_starts_after_proven_stop_while_first_stays_open_and_booked(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    first_summary = go(tmp_path, job(1), out="o1")
    assert first_summary["left"] == 0 and len(open_names()) == 1 and booked() == FULL
    first_rec = runner.open_leases()[0]
    proof = runner.stopped_proof(first_rec)
    assert proof and proof["second_empty"] - proof["first_empty"] >= runner.PROOF_GAP_S
    assert first_rec["abandoned"] and first_rec["closed"] is None
    assert not runner.blocking_leases()
    # second lease starts immediately while first stays open; allowance counts both
    second_summary = go(tmp_path, job(2), out="o2")
    assert second_summary["left"] == 0 and len(open_names()) == 2 and booked() == 2 * FULL
    assert fake.count["new"] == 2 and not fake.machines
    # both leases are closed only by the sweeper at their full worst case
    recs = sorted(runner.open_leases(), key=lambda x: x["start"])
    assert len(recs) == 2 and runner.stopped_proof(recs[0]) and runner.stopped_proof(recs[1])
    # while a new second lease is live (not abandoned), the sweeper keeps it and stops the abandoned first lease
    live_rec = runner.open_lease("audio-live2222", "g", 100.0)
    account = Account((recs[0]["name"], "e1"), (live_rec["name"], "e2"))
    sweeper.sweep(account, now=live_rec["start"] + 60)
    assert [r[0] for r in account.rows] == [live_rec["name"]]  # abandoned first lease is stopped on sight
    CLOCK[0] += 61
    beat(tmp_path)
    runner.lease_file(live_rec["name"]).unlink()  # remove synthetic third lease before testing next_batch allowance
    runner.lease_file(live_rec["name"], "abandoned").unlink(missing_ok=True)
    runner.lease_file(live_rec["name"], "stopped").unlink(missing_ok=True)
    assert len(open_names()) == 2 and booked() == 2 * FULL
    # a second caller (next_batch) uses the same blocking_leases() rule
    assert not runner.blocking_leases()
    q = queue_file(tmp_path, job(3))
    res = runner.next_batch([q], tmp_path / "next_root", log=lambda m: None)
    assert res["leases"] == 1 and len(open_names()) == 3 and booked() == 3 * FULL


@pytest.mark.parametrize("case", [
    "no_abandoned", "no_stop_file", "legacy_empty", "stop_none", "only_one_empty",
    "gap_too_short", "empty_before_stop", "stop_before_start", "corrupt_json", "bool_time", "str_time",
])
def test_each_missing_proof_condition_still_refuses(tmp_path, monkeypatch, case):
    fake = use(monkeypatch)
    rec = leased(tmp_path)
    t0 = rec["start"]
    CLOCK[0] += 120
    if case == "no_abandoned":
        write_proof(rec, abandon=False, stop_at=t0 + 1, first=t0 + 2, second=t0 + 63)
    elif case == "no_stop_file":
        runner.lease_file(rec["name"], "abandoned").touch()
    elif case == "legacy_empty":
        write_proof(rec, raw="")
    elif case == "stop_none":
        write_proof(rec, stop_at=None, first=t0 + 2, second=t0 + 63)
    elif case == "only_one_empty":
        write_proof(rec, stop_at=t0 + 1, first=t0 + 2, second=None)
    elif case == "gap_too_short":
        write_proof(rec, stop_at=t0 + 1, first=t0 + 2, second=t0 + 61.9)
    elif case == "empty_before_stop":
        write_proof(rec, stop_at=t0 + 10, first=t0 + 5, second=t0 + 70)
    elif case == "stop_before_start":
        write_proof(rec, stop_at=t0 - 1, first=t0 + 2, second=t0 + 63)
    elif case == "corrupt_json":
        write_proof(rec, raw="{")
    elif case == "bool_time":
        write_proof(rec, stop_at=t0 + 1, first=t0 + 2, second=True)
    elif case == "str_time":
        write_proof(rec, stop_at=str(t0 + 1), first=t0 + 2, second=t0 + 63)
    assert runner.stopped_proof(runner.open_leases()[0]) is None
    assert len(runner.blocking_leases()) == 1
    assert runner.next_batch([queue_file(tmp_path, job(2))], tmp_path / "nr", log=lambda m: None)["stopped"] == "a lease is open"
    with pytest.raises(runner.Abort, match="a lease is still open"):
        runner.allocate(runner.UNIT_FLOOR, lambda m: None)
    with pytest.raises(runner.Abort):
        go(tmp_path, job(2), out="again")
    assert "new" not in fake.calls and booked() == FULL


def test_unreadable_list_and_rejected_stop_prove_nothing(tmp_path, monkeypatch):
    rec = leased(tmp_path)
    fake = use(monkeypatch, list_fails=True)
    fake.machines = {rec["name"]: "e1"}
    with pytest.raises(runner.Abort, match="could not confirm"):
        runner.stop_owned(log=lambda m: None)
    assert runner.stopped_proof(runner.open_leases()[0]) is None
    assert len(runner.blocking_leases()) == 1
    # empty list alone without an accepted stop proves nothing
    runner.lease_file(rec["name"], "stopped").unlink(missing_ok=True)
    fake = use(monkeypatch, stop_fails=True)
    with pytest.raises(runner.Abort, match="could not confirm"):
        runner.stop_owned(log=lambda m: None)
    assert runner.stopped_proof(runner.open_leases()[0]) is None


def test_crash_between_proof_and_start_and_reappearing_machine(tmp_path, monkeypatch):
    woke = []
    monkeypatch.setattr(sweeper, "wake", lambda: woke.append(1) or True)
    fake = use(monkeypatch)
    rec = leased(tmp_path)
    fake.machines = {rec["name"]: "e1"}
    runner.stop_owned(log=lambda m: None)
    assert runner.stopped_proof(runner.open_leases()[0]) is not None
    # crash after proof, before start: if machine reappears, proof is dropped, sweeper wakes, start refused
    fake.machines = {rec["name"]: "e1"}
    assert "another Colab machine" in (runner.cannot_start() or "")
    assert woke and not runner.lease_file(rec["name"], "stopped").exists()
    assert len(runner.blocking_leases()) == 1
    # re-prove, then crash before start while account stays empty: next start proceeds
    woke.clear()
    runner.stop_owned(log=lambda m: None)
    assert runner.stopped_proof(runner.open_leases()[0]) is not None and not fake.machines
    # allocate also revokes proof and wakes sweeper if a machine appears right before booking
    fake.machines = {rec["name"]: "e1"}
    with pytest.raises(runner.Abort, match="another Colab machine"):
        runner.allocate(runner.UNIT_FLOOR, lambda m: None)
    assert woke and not runner.lease_file(rec["name"], "stopped").exists()
    # re-prove cleanly, then second lease allocates
    runner.stop_owned(log=lambda m: None)
    assert go(tmp_path, job(2), out="next")["left"] == 0 and len(open_names()) == 2 and booked() == 2 * FULL


def test_list_with_a_stranger_invalidates_proof_wakes_sweeper_and_refuses(tmp_path, monkeypatch):
    woke = []
    monkeypatch.setattr(sweeper, "wake", lambda: woke.append(1) or True)
    rec = leased(tmp_path)
    fake = use(monkeypatch)
    fake.machines = {rec["name"]: "e1"}
    real_sessions = fake.do_sessions

    def stranger_on_second_check(args, session):
        if fake.count["sessions"] >= 3:
            return 0, "[other] ep-stranger | Hardware: T4 | Shape: Standard | Variant: GPU"
        return real_sessions(args, session)

    fake.do_sessions = stranger_on_second_check
    with pytest.raises(runner.Abort, match="could not confirm"):
        runner.stop_owned(log=lambda m: None)
    assert woke and not runner.lease_file(rec["name"], "stopped").exists()
    assert runner.stopped_proof(runner.open_leases()[0]) is None
    assert len(runner.blocking_leases()) == 1


def test_clock_behind_proof_time_refuses_start(tmp_path, monkeypatch):
    fake = use(monkeypatch)
    rec = leased(tmp_path)
    t0 = rec["start"]
    # proof times ahead of current clock (even if clock mark wasn't bumped)
    write_proof(rec, stop_at=t0 + 1, first=t0 + 2, second=t0 + 120)
    assert runner.stopped_proof(runner.open_leases()[0]) is None
    assert len(runner.blocking_leases()) == 1
    with pytest.raises(runner.Abort, match="a lease is still open"):
        runner.allocate(runner.UNIT_FLOOR, lambda m: None)
    with pytest.raises(runner.Abort):
        go(tmp_path, job(2), out="behind")
    assert "new" not in fake.calls
    # also when clock actually rolls back after proof was recorded
    write_proof(rec, stop_at=t0 + 1, first=t0 + 2, second=t0 + 120)
    CLOCK[0] = (t0 + 130) - (time.time() - CLOCK[0])
    beat(tmp_path)
    proof = runner.stopped_proof(runner.open_leases()[0])
    assert proof is not None
    CLOCK[0] -= (time.time() - proof["second_empty"]) + 20
    assert runner.stopped_proof(runner.open_leases()[0]) is None
    assert len(runner.blocking_leases()) == 1


def test_two_controllers_with_proven_stopped_lease_still_give_one_machine(tmp_path, monkeypatch, child):
    fake = use(monkeypatch)
    rec = runner.open_leases()[0]
    write_proof(rec, stop_at=rec["start"], first=rec["start"], second=rec["start"] + runner.PROOF_GAP_S)
    CLOCK[0] += runner.PROOF_GAP_S + 5
    beat(tmp_path)
    with pytest.raises(runner.Busy):
        go(tmp_path, job(2), out="second")
    assert fake.calls == [] and len(json.loads(child[1].read_text())["machines"]) == 1
