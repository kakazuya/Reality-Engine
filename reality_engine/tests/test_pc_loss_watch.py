"""Fixtures for the HP PC-loss watch and the PC patrol gap handoff (review of 23 Dec 2026)."""
import contextlib
import io
import json
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reality_engine.scripts import pc_loss_watch as watch  # noqa: E402
from reality_engine.scripts import patrol  # noqa: E402

T0 = 1_700_000_000


def iso(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fixture(tmp_path, updated=None):
    status, state = tmp_path / "status", tmp_path / "state"
    status.mkdir(parents=True, exist_ok=True)
    for name, value in (("material", "running"), ("reading_watch", "working"), ("old_done", "done")):
        body = {"job": name, "machine": "HP", "state": value}
        if updated != "omit":
            body["updated"] = updated or iso(T0)
        (status / f"{name}.json").write_text(json.dumps(body))
    return status, state


class Probe:
    def __init__(self, normal=False, confirm=None):
        self.normal = normal
        self.confirm = normal if confirm is None else confirm
        self.calls = []

    def __call__(self, timeout):
        self.calls.append(timeout)
        return self.confirm if timeout >= watch.CONFIRM_TIMEOUT else self.normal


def tick(status, state, up, now, probe=None):
    return watch.tick(status, state, now=now, probe_fn=probe or Probe(up))


def back_record(lost, back, slices=("material", "reading_watch", "old_done")):
    return {"state": "back", "lost_at": iso(lost), "first_miss": iso(lost),
            "back_at": iso(back), "gap_seconds": back - lost, "slices": list(slices)}


def pc_setup(tmp_path, monkeypatch, hp_rows):
    pc_root = tmp_path / "pc"
    (pc_root / "status" / "seen").mkdir(parents=True, exist_ok=True)
    monkeypatch.setitem(patrol.ROOT, "PC", pc_root)
    monkeypatch.setattr(patrol, "remote", lambda m: ((list(hp_rows) if m == "HP" else []), {}))
    monkeypatch.setattr(patrol, "collect", lambda m: ([], {}))
    monkeypatch.setattr(patrol, "controller", lambda: ([], {}))
    return pc_root


def run_patrol(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = patrol.main()
    return buf.getvalue().strip(), code


def test_healthy_writes_nothing(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    writes = []
    monkeypatch.setattr(watch, "atomic_write", lambda p, d: writes.append(p.name))
    out = tick(status, state, True, T0)
    assert out["action"] == "ok" and writes == []
    assert not state.exists() and not (status / "pc-lost.json").exists()


def test_pc_loss_three_misses_records_time_and_labelled_slices(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    writes, real = [], watch.atomic_write
    monkeypatch.setattr(watch, "atomic_write", lambda p, d: (writes.append(p.name), real(p, d)))
    probe = Probe(False)
    assert tick(status, state, False, T0, probe)["action"] == "miss"
    assert not (status / "pc-lost.json").exists()
    assert tick(status, state, False, T0 + 60, probe)["action"] == "miss"
    assert not (status / "pc-lost.json").exists()
    assert tick(status, state, False, T0 + 120, probe)["action"] == "lost"
    assert probe.calls == [1.0, 1.0, 1.0, 10.0]
    record = json.loads((status / "pc-lost.json").read_text())
    assert record["state"] == "lost" and record["event_id"] == f"pc-gap-{T0 + 120}"
    assert (record["lost_at"], record["first_miss"]) == (iso(T0 + 120), iso(T0))
    assert [s["job"] for s in record["slices"]] == ["material", "reading_watch"]
    assert all(s["last_reported"] == iso(T0) and s["age_seconds"] == 120 and s["proved_running"]
               for s in record["slices"])
    assert "not reachable from the HP" in record["rule"] and "no new claims" in record["rule"]
    before = len(writes)
    assert tick(status, state, False, T0 + 180, Probe(False))["action"] == "still_lost"
    assert len(writes) == before
    assert json.loads((status / "pc-lost.json").read_text()) == record


def test_stale_misses_do_not_count_across_sleep(tmp_path):
    status, state = fixture(tmp_path)
    assert tick(status, state, False, T0)["action"] == "miss"
    assert tick(status, state, False, T0 + 60)["action"] == "miss"
    out = tick(status, state, False, T0 + 86400)
    assert out["action"] == "miss" and not (status / "pc-lost.json").exists()
    saved = json.loads((state / "state.json").read_text())
    assert saved["miss_times"] == [T0 + 86400] and not saved["lost"]
    assert tick(status, state, False, T0 + 86460)["action"] == "miss"
    assert tick(status, state, False, T0 + 86520)["action"] == "lost"


def test_confirmation_probe_accepts_slow_endpoint(tmp_path):
    status, state = fixture(tmp_path)
    probe = Probe(normal=False, confirm=True)
    tick(status, state, False, T0, probe)
    tick(status, state, False, T0 + 60, probe)
    out = tick(status, state, False, T0 + 120, probe)
    assert out["action"] == "reset" and out.get("confirmed") is True
    assert probe.calls[-1] == 10.0 and not (status / "pc-lost.json").exists()


def test_three_slow_rounds_declare_loss_only_after_failed_confirmation(tmp_path):
    status, state = fixture(tmp_path)
    probe = Probe(normal=False, confirm=False)
    for i in range(3):
        out = tick(status, state, False, T0 + i * 60, probe)
    assert out["action"] == "lost" and probe.calls[-1] == 10.0
    assert json.loads((status / "pc-lost.json").read_text())["state"] == "lost"


def test_two_misses_then_return_is_not_a_gap(tmp_path):
    status, state = fixture(tmp_path)
    tick(status, state, False, T0)
    tick(status, state, False, T0 + 60)
    out = tick(status, state, True, T0 + 120)
    assert out["action"] == "reset" and not (status / "pc-lost.json").exists()
    assert json.loads((state / "state.json").read_text())["miss_times"] == []


def test_network_cut_then_return_records_gap_and_back_survives_restart(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    for i in range(3):
        tick(status, state, False, T0 + i * 60)
    lost = json.loads((status / "pc-lost.json").read_text())
    assert tick(status, state, True, T0 + 600)["action"] == "back"
    back = json.loads((status / "pc-lost.json").read_text())
    assert (back["state"], back["lost_at"], back["back_at"]) == ("back", lost["lost_at"], iso(T0 + 600))
    assert back["gap_seconds"] == 480 and back["slices"] == lost["slices"]
    assert [g["event_id"] for g in back["gaps"]] == [lost["event_id"]]
    saved = json.loads((state / "state.json").read_text())
    assert saved["miss_times"] == [] and not saved["lost"]
    writes, real = [], watch.atomic_write
    monkeypatch.setattr(watch, "atomic_write", lambda p, d: (writes.append(p.name), real(p, d)))
    assert tick(status, state, True, T0 + 660)["action"] == "ok"
    assert writes == [] and json.loads((status / "pc-lost.json").read_text()) == back


def test_two_outages_between_patrols_and_state_only_never_consumes(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    for i in range(3):
        tick(status, state, False, T0 + i * 60)
    assert tick(status, state, True, T0 + 180)["action"] == "back"
    for i in range(3):
        tick(status, state, False, T0 + 240 + i * 60)
    assert tick(status, state, True, T0 + 420)["action"] == "back"
    public = json.loads((status / "pc-lost.json").read_text())
    assert [g["event_id"] for g in public["gaps"]] == [f"pc-gap-{T0 + 120}", f"pc-gap-{T0 + 360}"]
    assert public["gaps"][0]["back_at"] == iso(T0 + 180)
    assert public["gaps"][1]["back_at"] == iso(T0 + 420)
    hp_rows = patrol.pc_events(status / "pc-lost.json")
    pc_root = pc_setup(tmp_path, monkeypatch, hp_rows)
    monkeypatch.setattr(patrol, "thread_status", lambda t: "")
    ack = pc_root / "status" / "seen" / "pc_gap.json"
    monkeypatch.setattr(sys, "argv", ["patrol.py", "--reader", "wake", "--state-only"])
    out, code = run_patrol(sys.argv)
    assert code == 0 and not ack.exists()
    json.loads(out)
    monkeypatch.setattr(sys, "argv", ["patrol.py", "--reader", "opus"])
    first, code1 = run_patrol(sys.argv)
    lines = first.splitlines()
    assert code1 == 10 and len(lines) == 2
    assert all(line.startswith("review HP/pc-lost gap=60s") for line in lines)
    assert f"lost={iso(T0 + 120)}" in lines[0] and f"lost={iso(T0 + 360)}" in lines[1]
    assert set(json.loads(ack.read_text())["acked"]) == {f"pc-gap-{T0 + 120}", f"pc-gap-{T0 + 360}"}
    second, code2 = run_patrol(sys.argv)
    assert (second, code2) == ("No changes", 0)


def test_restart_mid_outage_keeps_misses(tmp_path):
    status, state = fixture(tmp_path)
    tick(status, state, False, T0)
    tick(status, state, False, T0 + 60)
    assert tick(status, state, False, T0 + 120)["action"] == "lost"
    assert json.loads((status / "pc-lost.json").read_text())["first_miss"] == iso(T0)


def test_restart_while_lost_does_not_rewrite(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    for i in range(3):
        tick(status, state, False, T0 + i * 60)
    writes, real = [], watch.atomic_write
    monkeypatch.setattr(watch, "atomic_write", lambda p, d: (writes.append(p.name), real(p, d)))
    for i in range(4, 7):
        assert tick(status, state, False, T0 + i * 60)["action"] == "still_lost"
    assert writes == []


def test_crash_between_loss_state_and_file_is_repaired(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    tick(status, state, False, T0)
    tick(status, state, False, T0 + 60)
    real = watch.atomic_write

    def crash_on_loss_file(p, d):
        if str(p).endswith("pc-lost.json"):
            raise OSError("simulated restart before loss file")
        real(p, d)
    monkeypatch.setattr(watch, "atomic_write", crash_on_loss_file)
    with pytest.raises(OSError):
        tick(status, state, False, T0 + 120)
    assert json.loads((state / "state.json").read_text())["lost"] is True
    assert not (status / "pc-lost.json").exists()
    monkeypatch.setattr(watch, "atomic_write", real)
    out = tick(status, state, False, T0 + 180)
    assert out["action"] == "lost" and out.get("repaired") is True
    record = json.loads((status / "pc-lost.json").read_text())
    assert (record["lost_at"], record["first_miss"]) == (iso(T0 + 120), iso(T0))
    assert [s["job"] for s in record["slices"]] == ["material", "reading_watch"]


def test_crash_between_back_record_and_state_reset_does_not_repeat_gap(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    for i in range(3):
        tick(status, state, False, T0 + i * 60)
    real = watch.atomic_write

    def crash_on_state(p, d):
        if str(p).endswith("state.json"):
            raise OSError("simulated restart after back record")
        real(p, d)
    monkeypatch.setattr(watch, "atomic_write", crash_on_state)
    with pytest.raises(OSError):
        tick(status, state, True, T0 + 600)
    back = json.loads((status / "pc-lost.json").read_text())
    assert back["back_at"] == iso(T0 + 600) and len(back["gaps"]) == 1
    assert json.loads((state / "state.json").read_text())["lost"] is True
    monkeypatch.setattr(watch, "atomic_write", real)
    out = tick(status, state, True, T0 + 660)
    assert out["action"] == "reset"
    assert json.loads((status / "pc-lost.json").read_text()) == back
    assert json.loads((state / "state.json").read_text())["lost"] is False


def test_partial_state_is_whole_checked_and_restores_running_loss(tmp_path):
    status, state = fixture(tmp_path)
    (state).mkdir(parents=True, exist_ok=True)
    (state / "state.json").write_text(json.dumps({"misses": 2}))
    out = tick(status, state, False, T0)
    assert out["action"] == "miss" and not (status / "pc-lost.json").exists()
    saved = json.loads((state / "state.json").read_text())
    assert saved["version"] == watch.STATE_VERSION and saved["miss_times"] == [T0] and not saved["lost"]

    status2, state2 = fixture(tmp_path / "second")
    for i in range(3):
        tick(status2, state2, False, T0 + i * 60)
    lost = json.loads((status2 / "pc-lost.json").read_text())
    (state2 / "state.json").write_text("{truncated")
    assert tick(status2, state2, False, T0 + 300)["action"] == "still_lost"
    saved2 = json.loads((state2 / "state.json").read_text())
    assert saved2["lost"] and saved2["lost_at"] == T0 + 120 and saved2["event_id"] == lost["event_id"]
    assert json.loads((status2 / "pc-lost.json").read_text())["lost_at"] == iso(T0 + 120)
    assert tick(status2, state2, False, T0 + 360)["action"] == "still_lost"
    assert json.loads((status2 / "pc-lost.json").read_text())["lost_at"] == iso(T0 + 120)


def test_slice_labels_last_reported_age_and_not_proved_running(tmp_path):
    status = tmp_path / "status"
    state = tmp_path / "state"
    status.mkdir()
    now = T0 + 120
    bodies = {
        "fresh": {"state": "working", "updated": iso(now - 120)},
        "stale": {"state": "working", "updated": iso(now - 571 * 60)},
        "no_time": {"state": "running"},
        "finished": {"state": "done", "updated": iso(now - 10)},
    }
    for name, body in bodies.items():
        (status / f"{name}.json").write_text(json.dumps(body))
    for t in (now - 120, now - 60, now):
        tick(status, state, False, t)
    public = json.loads((status / "pc-lost.json").read_text())
    by_job = {s["job"]: s for s in public["slices"]}
    assert set(by_job) == {"fresh", "stale", "no_time"}
    assert by_job["fresh"]["age_seconds"] == 120 and by_job["fresh"]["proved_running"] is True
    assert by_job["stale"]["age_seconds"] == 34260 and by_job["stale"]["proved_running"] is False
    assert by_job["no_time"]["age_seconds"] is None and by_job["no_time"]["proved_running"] is False
    tick(status, state, True, now + 60)
    events = patrol.gap_events(patrol.pc_events(status / "pc-lost.json"))
    assert len(events) == 1
    line = events[0][1]
    assert "fresh last reported 120s" in line
    assert "stale last reported 34260s not proved running" in line
    assert "no_time last reported unknown not proved running" in line
    assert "finished" not in line


def test_overlapping_ticks_are_serialized(tmp_path):
    status, state = fixture(tmp_path)
    tick(status, state, False, T0)
    barrier = threading.Barrier(2)
    results = []

    def probe(timeout):
        if timeout < watch.CONFIRM_TIMEOUT:
            barrier.wait(timeout=5)
            return False
        return False

    def call():
        results.append(watch.tick(status, state, now=T0 + 60, probe_fn=probe))

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert all(not thread.is_alive() for thread in threads)
    assert sorted(r["action"] for r in results) == ["lost", "miss"]
    public = json.loads((status / "pc-lost.json").read_text())
    assert public["state"] == "lost" and public["lost_at"] == iso(T0 + 60)
    saved = json.loads((state / "state.json").read_text())
    assert saved["lost"] and saved["lost_at"] == T0 + 60


def test_probe_real_sockets_wrong_address_and_targets():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    try:
        assert watch.probe((("127.0.0.1", port),), timeout=0.5) is True
    finally:
        server.close()
    assert watch.probe((("127.0.0.1", port),), timeout=0.3) is False
    assert watch.probe((("127.0.0.1", port),), timeout=0.3, total=0.2) is False
    assert watch.parse_targets("127.0.0.1:9, localhost:80") == (("127.0.0.1", 9), ("localhost", 80))
    with pytest.raises(ValueError):
        watch.parse_targets("bad-target")


def test_patrol_gap_line_and_broken_record_validation(tmp_path):
    status, state = fixture(tmp_path)
    (status / "pc-lost.json").write_text(json.dumps(back_record(T0, T0 + 60)))
    rows = patrol.pc_events(status / "pc-lost.json")
    assert len(rows) == 1 and rows[0]["state"] == "done"
    assert rows[0]["numbers"]["gap_seconds"] == 60
    assert rows[0]["commit"] == f"pc-gap-{T0}"
    events = patrol.gap_events(rows)
    assert events[0][1].startswith("review HP/pc-lost gap=60s")
    assert "last reported unknown not proved running" in events[0][1]
    (status / "pc-lost.json").write_text(json.dumps({"state": "back", "lost_at": T0, "back_at": iso(T0 + 60), "slices": []}))
    broken = patrol.gap_events(patrol.pc_events(status / "pc-lost.json"))
    assert broken[0][1] == "failed HP/pc-lost gap record broken"
    assert broken[0][0].startswith("broken-")
    (status / "pc-lost.json").write_text("{broken")
    assert patrol.pc_events(status / "pc-lost.json")[0]["blocker"] == "gap record broken"


def test_deferred_patrol_lines_appear_next_time_and_gap_gets_first_place(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    (status / "pc-lost.json").write_text(json.dumps(back_record(T0, T0 + 60, ("material", "reading_watch", "old_done"))))
    hp_rows = patrol.pc_events(status / "pc-lost.json")
    rows = [patrol.record("PC", str(i), "failed", blocker="x" * 84) for i in range(25)]
    pc_root = pc_setup(tmp_path, monkeypatch, hp_rows)
    monkeypatch.setattr(patrol, "collect", lambda m: (list(rows) if m == "PC" else [], {}))
    monkeypatch.setattr(patrol, "thread_status", lambda t: "")
    monkeypatch.setattr(sys, "argv", ["patrol.py", "--reader", "opus"])
    outputs, codes = [], []
    for _ in range(4):
        out, code = run_patrol(sys.argv)
        outputs.append(out)
        codes.append(code)
        if out == "No changes":
            break
    first_lines = outputs[0].splitlines()
    assert first_lines[0].startswith("review HP/pc-lost gap=60s")
    assert len(first_lines) <= 25
    printed_jobs = set()
    for line in outputs[0].splitlines()[1:]:
        assert line.startswith("failed PC/")
        printed_jobs.add(line.split()[1].split("/")[1])
    assert "24" not in printed_jobs or len(printed_jobs) <= 24
    rest = " ".join(outputs[1:]).split()
    for line in outputs[1:]:
        if line == "No changes":
            continue
        for part in line.splitlines():
            assert part.startswith("failed PC/")
            printed_jobs.add(part.split()[1].split("/")[1])
    assert printed_jobs == {str(i) for i in range(25)}
    assert outputs[-1] == "No changes"
    assert len(printed_jobs) == 25 and codes[0] == 10
    assert (pc_root / "status" / "seen" / "pc_gap.json").exists()


def test_broken_gap_record_never_hides_hp_jobs_and_reports_once(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    (status / "pc-lost.json").write_text(json.dumps(
        {"state": "back", "lost_at": 123, "back_at": iso(T0), "gap_seconds": 60, "slices": []}))
    monkeypatch.setitem(patrol.ROOT, "HP", tmp_path)
    monkeypatch.setattr(patrol, "resources", lambda m: patrol.record(m, "capacity"))
    monkeypatch.setattr(patrol, "fetch", lambda p: (_ for _ in ()).throw(OSError()))
    rows, _ = patrol.collect("HP")
    jobs = [(r["job"], r["state"]) for r in rows]
    assert ("material", "working") in jobs and ("reading_watch", "working") in jobs
    assert any(r["job"] == "pc-lost" and r["blocker"] == "gap record broken" for r in rows)
    hp_rows = patrol.pc_events(status / "pc-lost.json")
    pc_root = pc_setup(tmp_path, monkeypatch, hp_rows)
    monkeypatch.setattr(patrol, "thread_status", lambda t: "")
    monkeypatch.setattr(sys, "argv", ["patrol.py", "--reader", "opus"])
    first, code1 = run_patrol(sys.argv)
    assert "failed HP/pc-lost gap record broken" in first and code1 == 10
    assert first.count("gap record broken") == 1
    second, code2 = run_patrol(sys.argv)
    assert second == "No changes" and code2 == 0
    acked = json.loads((pc_root / "status" / "seen" / "pc_gap.json").read_text())["acked"]
    assert len(acked) == 1 and acked[0].startswith("broken-")


def test_two_patrols_serialize_and_only_one_reports_gap(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    (status / "pc-lost.json").write_text(json.dumps(back_record(T0, T0 + 60)))
    hp_rows = patrol.pc_events(status / "pc-lost.json")
    pc_setup(tmp_path, monkeypatch, hp_rows)
    monkeypatch.setattr(patrol, "thread_status", lambda t: "")
    original = patrol._changes

    def slow_changes(*args, **kwargs):
        time.sleep(0.1)
        return original(*args, **kwargs)
    monkeypatch.setattr(patrol, "_changes", slow_changes)
    import builtins
    original_print = builtins.print
    thread_out = threading.local()

    def routed_print(*args, **kwargs):
        if getattr(thread_out, "buf", None) is not None:
            kwargs["file"] = thread_out.buf
        original_print(*args, **kwargs)
    monkeypatch.setattr(builtins, "print", routed_print)
    monkeypatch.setattr(sys, "argv", ["patrol.py", "--reader", "opus"])
    barrier = threading.Barrier(2)
    outputs, codes = [], []

    def call():
        thread_out.buf = io.StringIO()
        barrier.wait()
        code = patrol.main()
        outputs.append(thread_out.buf.getvalue().strip())
        codes.append(code)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert all(not thread.is_alive() for thread in threads)
    assert sum("review HP/pc-lost" in out for out in outputs) == 1
    assert outputs.count("No changes") == 1
    assert sorted(codes) == [0, 10]


def test_acknowledgement_happens_only_after_printing(tmp_path, monkeypatch):
    status, state = fixture(tmp_path)
    (status / "pc-lost.json").write_text(json.dumps(back_record(T0, T0 + 60)))
    hp_rows = patrol.pc_events(status / "pc-lost.json")
    pc_setup(tmp_path, monkeypatch, hp_rows)
    monkeypatch.setattr(patrol, "thread_status", lambda t: "")
    monkeypatch.setattr(sys, "argv", ["patrol.py", "--reader", "opus"])
    ack = patrol.ROOT["PC"] / "status" / "seen" / "pc_gap.json"
    real_save = patrol.save_gap_acks
    monkeypatch.setattr(patrol, "save_gap_acks", lambda *a: (_ for _ in ()).throw(OSError("ack failed")))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        with pytest.raises(OSError):
            patrol.main()
    assert "review HP/pc-lost gap=60s" in buf.getvalue()
    assert not ack.exists()
    monkeypatch.setattr(patrol, "save_gap_acks", real_save)
    out, code = run_patrol(sys.argv)
    assert "review HP/pc-lost gap=60s" in out and code == 10
    assert ack.exists()
    assert run_patrol(sys.argv) == ("No changes", 0)


def test_patrol_without_gaps_keeps_exact_output(tmp_path, monkeypatch):
    rows = [patrol.record("HP", "x", "failed", blocker="bad"),
            patrol.record("PC", "donejob", "done", commit="abcdef012345")]
    out, code, _ = patrol.changes(rows, {}, {}, {}, 100)
    assert out == "failed HP/x bad\nreview PC/donejob abcdef012345"
    assert code == 10
    out2, code2, _, printed = patrol._changes(rows, {}, {}, {}, 100, events=())
    assert (out2, code2, printed) == (out, code, [])
