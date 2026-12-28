"""Round-3 present-condition tests: down for good, down-up-down, reader dead,
fault again after recovery, limit moved/stale, send fails, broken state,
two runs, 40/day, gate.log replay. Fakes inject present lists."""
import json, re, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reality_engine.scripts import command_wake as wake  # noqa: E402
T0 = 1_700_000_000
GATE = Path("D:/RealityEngine/controller/command/jobs/patrol_gate/gate.log")
def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()
def C(machine, job, kind, detail=""):
    return {"machine": machine, "job": job, "kind": kind, "detail": detail}
def quota(pct=96.0, resets=None, age=60):
    return lambda: {"pct": pct, "resets_at": resets or iso(T0 + 36000), "age_s": age}
def run(root, now, conds, sent=None, ok=True, q=None, thread=None, machines=("PC", "HP", "MSI")):
    sent = sent if sent is not None else []
    status, last = thread or ("idle", now - 60)
    return wake.run_once(root=root, now=now, present_fn=lambda: {"present": list(conds), "machines": list(machines), "active": True}, sender_fn=lambda t, m: (sent.append((t, m)), ok)[1], quota_fn=q or quota(), thread_fn=lambda th: (status, last)), sent
def conds_of(root):
    return json.loads((Path(root) / "state.json").read_text())["conditions"]
def test_down_for_good_three_misses_one_wake(tmp_path):
    root, sent = tmp_path / "w", []
    for i in range(6):
        run(root, T0 + i * 300, [C("HP", "unreachable", "unreachable")], sent)
    assert len(sent) == 1 and sent[0][0] == wake.WAR_ROOM and "unreachable HP/unreachable" in sent[0][1]
    assert conds_of(root)
def test_down_up_down_needs_three_again(tmp_path):
    root, sent = tmp_path / "w", []
    for i in range(3):
        run(root, T0 + i * 300, [C("HP", "unreachable", "unreachable")], sent)
    assert len(sent) == 1
    run(root, T0 + 900, [], sent)
    assert conds_of(root) == {}
    for i in range(2):
        run(root, T0 + 1200 + i * 300, [C("HP", "unreachable", "unreachable")], sent)
    assert len(sent) == 1
    run(root, T0 + 1800, [C("HP", "unreachable", "unreachable")], sent)
    assert len(sent) == 2
def test_same_fault_again_after_recovery_is_new(tmp_path):
    root, sent = tmp_path / "w", []
    line = [C("HP", "ratings", "failed")]
    run(root, T0, line, sent); run(root, T0 + 300, [], sent)
    assert conds_of(root) == {}
    run(root, T0 + 600, line, sent); run(root, T0 + 900, line, sent)
    assert len(sent) == 2
def test_dead_reader_stalled_at_first_look(tmp_path):
    # Stall timing itself is test_patrol.py; the wake sends on first presence.
    root, sent = tmp_path / "w", []
    run(root, T0 + 3600, [C("MSI", "deck_full", "stalled")], sent)
    assert len(sent) == 1 and "stalled MSI/deck_full" in sent[0][1]
def test_resend_schedule_hourly_then_six_hourly(tmp_path):
    root, sent = tmp_path / "w", []
    cond = [C("HP", "x", "failed")]
    run(root, T0, cond, sent)
    for i in range(1, 5):
        run(root, T0 + i * 3600, cond, sent)
    assert len(sent) == 4
    run(root, T0 + 4 * 3600 + 1800, cond, sent)
    assert len(sent) == 4
    run(root, T0 + 10 * 3600, cond, sent)
    assert len(sent) == 5
def test_war_running_holds_nonsevere_sends_severe(tmp_path):
    root, sent = tmp_path / "w", []
    run(root, T0, [C("PC", "board-x", "decision")], sent, thread=("running", T0))
    assert sent == []
    run(root, T0 + 300, [C("HP", "y", "failed")], sent, thread=("running", T0))
    assert len(sent) == 1 and "failed HP/y" in sent[0][1] and "board-x" not in sent[0][1]
    run(root, T0 + 600, [C("PC", "board-x", "decision"), C("HP", "y", "failed")], sent)
    assert len(sent) == 2 and "board-x" in sent[1][1]
def test_limit_reset_moved_forward(tmp_path):
    root, sent = tmp_path / "w", []
    run(root, T0, [], sent, q=quota(pct=0.0, resets=iso(T0 + 1800)))
    run(root, T0 + 600, [], sent, q=quota(pct=0.0, resets=iso(T0 + 1800 + 18000)))
    run(root, T0 + 2400, [], sent, q=quota(pct=90.0))
    assert sent == []
    run(root, T0 + 1800 + 18000 + 300, [], sent, q=quota(pct=90.0))
    assert [m for _, m in sent] == ["limit back"]
    run(root, T0 + 1800 + 18000 + 600, [], sent, q=quota(pct=90.0))
    assert len(sent) == 1
def test_stale_reading_counts_only_low_and_before_its_reset(tmp_path):
    root, sent = tmp_path / "w", []
    run(root, T0, [], sent, q=quota(pct=0.0, resets=iso(T0 - 600), age=99999)); run(root, T0 + 300, [], sent, q=quota(pct=0.0, resets=iso(T0 - 600), age=99999))
    assert sent == []
    run(root, T0 + 600, [], sent, q=quota(pct=0.0, resets=iso(T0 + 1200), age=99999)); run(root, T0 + 1500, [], sent, q=quota(pct=0.0, resets=iso(T0 + 1200), age=99999))
    assert [m for _, m in sent] == ["limit back"]
def test_send_fails_then_succeeds_marks(tmp_path):
    root = tmp_path / "w"
    out, _ = run(root, T0, [C("HP", "x", "failed")], ok=False)
    assert out["sent"] == [] and list(conds_of(root).values())[0]["last_sent"] is None
    _, sent = run(root, T0 + 300, [C("HP", "x", "failed")])
    assert len(sent) == 1 and list(conds_of(root).values())[0]["last_sent"] == T0 + 300
def test_two_failed_sends_go_to_neon_once(tmp_path):
    root, sent = tmp_path / "w", []
    run(root, T0, [C("HP", "x", "failed")], sent, ok=False); sent.clear()
    run(root, T0 + 300, [C("HP", "x", "failed")], sent, ok=False)
    neon = [m for t, m in sent if t == wake.NEON]
    assert neon and "act on these only" in neon[0] and "failed HP/x" in neon[0]
    assert list(conds_of(root).values())[0]["last_sent"] is None
def test_limit_under_5_routes_to_neon(tmp_path):
    root, sent = tmp_path / "w", []
    run(root, T0, [C("HP", "x", "failed")], sent, q=quota(pct=3.0, resets=iso(T0 + 7200)))
    assert [t for t, _ in sent] == [wake.NEON] and "Opus is out until" in sent[0][1]
def test_war_room_is_tried_again_after_two_failures(tmp_path):
    root, sent = tmp_path / "w", []
    for i in range(3): run(root, T0 + i * 300, [C("HP", "x", "failed")], sent, ok=False)
    assert [t for t, _ in sent if t != wake.WAR_ROOM] and sent[-2][0] == wake.WAR_ROOM
    sent.clear(); run(root, T0 + 900, [C("HP", "x", "failed"), C("HP", "z", "failed")], sent)
    assert [t for t, _ in sent] == [wake.WAR_ROOM] and "failed HP/z" in sent[0][1]
    assert json.loads((root / "state.json").read_text())["war_fails"] == 0
def test_fallback_says_why_and_never_an_old_reset(tmp_path):
    root, sent = tmp_path / "w", []
    run(root, T0, [], sent, q=quota(pct=0.0, resets=iso(T0 + 600)))
    for i in range(1, 4): run(root, T0 + 600 + i * 300, [C("HP", "x", "failed")], sent, ok=False, q=quota(pct=27.0))
    other = [m for t, m in sent if t != wake.WAR_ROOM]
    assert other and all("did not take the message" in m and "Opus is out" not in m for m in other)
def test_rnd_stands_in_only_while_neon_is_paused(tmp_path):
    a, b = wake.NEON_PAUSED
    assert iso(b) == "2026-12-27T18:14:00+00:00"
    assert [wake.deputy(x) for x in (a - 1, a, b - 1, b)] == [wake.NEON, wake.RND, wake.RND, wake.NEON]
    _, sent = run(tmp_path / "w", a + 60, [C("HP", "x", "failed")], q=quota(pct=3.0, resets=iso(a + 7200)))
    assert [t for t, _ in sent] == [wake.RND]
def test_low_limit_ends_at_its_reset_without_a_new_reading(tmp_path):
    root, sent = tmp_path / "w", []
    run(root, T0, [], sent, q=quota(pct=3.0, resets=iso(T0 + 600)))
    run(root, T0 + 660, [C("HP", "x", "failed")], sent, q=lambda: {})
    assert [t for t, _ in sent] == [wake.WAR_ROOM]
def test_stand_in_messages_count_against_the_caps(tmp_path):
    root, sent = tmp_path / "w", []
    for i in range(24): run(root, T0 + i * 300, [C("HP", f"x{i}", "failed")], sent, q=quota(pct=3.0, resets=iso(T0 + 36000)))
    assert len(sent) == 2 * wake.CAP_HOUR and {t for t, _ in sent} == {wake.NEON}
def test_no_send_starts_too_late_and_the_state_is_saved(tmp_path, monkeypatch):
    root, clock = tmp_path / "w", [0.0]
    monkeypatch.setattr(wake.time, "monotonic", lambda: clock[0])
    def go(patrol_s, q, now):
        tried = []; clock[0] = 0.0
        def present(): clock[0] += patrol_s; return {"present": [C("HP", "x", "failed")], "machines": ["PC", "HP", "MSI"], "active": True}
        def sender(thread, message): tried.append(thread); clock[0] += 25; return False
        wake.run_once(root=root, now=now, present_fn=present, sender_fn=sender, quota_fn=q, thread_fn=lambda th: ("idle", now - 60)); return tried
    assert go(80, quota(), T0) == [wake.WAR_ROOM] and go(80, quota(), T0 + 300) == [wake.WAR_ROOM] and clock[0] < 120
    assert go(100, quota(), T0 + 600) == [] and json.loads((root / "state.json").read_text())["war_fails"] == 2
    assert go(2, quota(), T0 + 900) == [wake.WAR_ROOM, wake.NEON] and clock[0] < 120
def test_broken_state_file_set_aside_and_told(tmp_path):
    root, sent = tmp_path / "w", []
    root.mkdir(parents=True); (root / "state.json").write_text("{not json")
    run(root, T0, [C("HP", "x", "failed")], sent)
    assert list(root.glob("state.json.broken-*"))
    assert any("state file was broken; started empty" in m for _, m in sent)
    assert any("failed HP/x" in m for _, m in sent)
def test_two_runs_at_once_second_is_busy(tmp_path):
    root, sent = tmp_path / "w", []
    with wake.acquire(root):
        out, _ = run(root, T0, [], sent)
        assert out["busy"] is True and sent == []
def test_forty_a_day_cap(tmp_path):
    root, sent = tmp_path / "w", []
    for i in range(80):
        run(root, T0 + i * 600, [C("HP", f"job{i}", "failed")], sent)
    assert len(sent) == 40
def test_still_running_once_in_two_hours(tmp_path):
    root, sent = tmp_path / "w", []
    run(root, T0, [], sent, thread=("idle", T0 - 3600)); run(root, T0 + 300, [], sent, thread=("idle", T0 - 3600))
    assert [m for _, m in sent] == ["still running, look at it"]
def test_replay_gate_log():
    if not GATE.exists():
        pytest.skip("gate.log not on this PC")
    ticks, cur = [], None
    for raw in GATE.read_text(encoding="utf-8", errors="replace").splitlines():
        if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", raw):
            if cur:
                ticks.append(cur)
            cur = {"ts": int(datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() - 5.5 * 3600), "lines": []}
        elif cur:
            cur["lines"].append(raw)
    if cur:
        ticks.append(cur)
    sent, severe_ok = [], True
    with tempfile.TemporaryDirectory() as td:
        for tick in ticks:
            conds = []
            for line in tick["lines"]:
                m = re.match(r"^(decision|failed|stalled|review) (\w+)/(\S+)", line)
                if m and not (m.group(1) == "review" and m.group(2) == "PC"):
                    tok = line.split()[2] if m.group(1) == "review" and len(line.split()) > 2 else ""
                    conds.append(C(m.group(2), m.group(3), m.group(1), tok if tok and re.fullmatch(r"[A-Za-z0-9_.-]+", tok) else ""))
            before = len(sent)
            run(Path(td) / "w", tick["ts"], conds, sent)
            for c in conds:
                if c["kind"] in ("failed", "stalled") and not any(f"{c['kind']} {c['machine']}/{c['job']}" in msg for _, msg in sent[before:]):
                    severe_ok = False
    span_h = (ticks[-1]["ts"] - ticks[0]["ts"]) / 3600
    assert severe_ok
    assert len(sent) <= 30, len(sent)  # wakes in the night's log window
    assert len(sent) * 24 / span_h <= 60, (len(sent), span_h)
def test_review_is_told_once(tmp_path):
    root, sent = tmp_path / "w", []
    for i in range(6):
        run(root, T0 + i * 7200, [C("HP", "ratings", "review", "abc123")], sent, thread=("running", T0) if i == 0 else None)
    assert sum("review HP/ratings" in m for _, m in sent) == 1
def test_old_low_reading_ends_with_the_reset(tmp_path):
    root, sent = tmp_path / "w", []
    run(root, T0, [], sent, q=quota(pct=1.0, resets=iso(T0 + 600)))
    run(root, T0 + 900, [C("HP", "x", "failed")], sent, q=lambda: {})
    assert [t for t, _ in sent] == [wake.WAR_ROOM] * 2
def test_job_that_answers_but_does_nothing_is_stalled():
    from reality_engine.scripts import patrol
    def look(at, done, seen):
        row = patrol.record("MSI", "deck_full", numbers={"done": done, "expected_s": 1200}, updated=datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds"))
        return patrol.present([row], set(), {}, seen, at)
    seen = {}
    for i in range(4):
        out, seen = look(T0 + i * 300, 7, seen); assert out == []
    assert look(T0 + 1200, 7, seen)[0][0]["kind"] == "stalled"
    assert look(T0 + 1200, 8, seen)[0] == []


def test_no_answer_from_a_machine_keeps_what_was_told(tmp_path):
    root, sent = tmp_path / "w", []
    open_items = [C("HP", "deck_x", "review", "done"), C("HP", "calls", "failed")]
    run(root, T0, open_items, sent)
    run(root, T0 + 300, [C("HP", "unreachable", "unreachable")], sent)      # one missed look
    run(root, T0 + 600, [], sent, machines=("PC", "MSI"))                   # HP left out altogether
    run(root, T0 + 900, open_items, sent)
    assert len(sent) == 1
    run(root, T0 + 1200, [], sent)                                          # HP answers: repaired
    assert conds_of(root) == {}


def test_deputy_dry_run_exact_message_once(tmp_path):
    """War Room treated as out of limit: dry run shows Neon's exact message; repeated ticks send it once."""
    reset = T0 + 7200
    q = quota(pct=3.0, resets=iso(reset))
    cond = [C("HP", "x", "failed")]
    until = datetime.fromtimestamp(reset, timezone.utc).astimezone().strftime("until %H:%M ")
    expected = (f"Opus is out {until}; act on these only".replace("  ", " ") +
                "\ncommand wake: 1 present\nfailed HP/x 0m")
    dry = wake.run_once(root=tmp_path / "dry", now=T0,
                        present_fn=lambda: {"present": list(cond), "machines": ["PC", "HP", "MSI"], "active": True},
                        sender_fn=lambda t, m: False, quota_fn=q, thread_fn=lambda th: ("idle", T0 - 60),
                        dry=True)
    assert (dry["would_send"], dry["sent"]) == ([(wake.NEON, expected)], [])
    root, sent = tmp_path / "w", []
    for i in range(3):
        out, _ = run(root, T0 + i * 300, cond, sent, q=q)
        assert [t for t, _ in out["sent"]] == ([wake.NEON] if i == 0 else [])
    assert sent == [(wake.NEON, expected)]


def test_msi_silent_two_misses_once_per_outage(tmp_path):
    root, sent = tmp_path / "w", []
    # 1 missed MSI heartbeat -> silent.
    run(root, T0, [C("MSI", "unreachable", "unreachable")], sent, thread=("running", T0))
    assert sent == []
    # 2 consecutive misses -> raises "MSI silent" once even while War Room is running (SEVERE).
    run(root, T0 + 300, [C("MSI", "unreachable", "unreachable")], sent, thread=("running", T0))
    assert len(sent) == 1 and sent[0][0] == wake.WAR_ROOM and "MSI silent" in sent[0][1]
    assert "MSI/heartbeat/silent/" in conds_of(root)
    # 3rd miss escalates unreachable as before, and does NOT re-send "MSI silent".
    run(root, T0 + 600, [C("MSI", "unreachable", "unreachable")], sent)
    assert len(sent) == 2 and "unreachable MSI/unreachable" in sent[1][1] and "MSI silent" not in sent[1][1]
    # Subsequent 5m, 1h, and 6h ticks do NOT re-send "MSI silent".
    for dt in (900, 3900, 7500, 25500):
        run(root, T0 + dt, [C("MSI", "unreachable", "unreachable")], sent)
    assert sum("MSI silent" in m for _, m in sent) == 1


def test_msi_silent_clears_on_recovery_and_fires_again(tmp_path):
    root, sent = tmp_path / "w", []
    for i in range(2):
        run(root, T0 + i * 300, [C("MSI", "unreachable", "unreachable")], sent)
    assert sum("MSI silent" in m for _, m in sent) == 1
    # MSI answers -> clears condition and miss counter.
    run(root, T0 + 600, [], sent, machines=("PC", "HP", "MSI"))
    assert conds_of(root) == {}
    # Next outage: 1 miss is quiet, 2nd miss raises "MSI silent" once again.
    run(root, T0 + 900, [C("MSI", "unreachable", "unreachable")], sent)
    assert sum("MSI silent" in m for _, m in sent) == 1
    run(root, T0 + 1200, [C("MSI", "unreachable", "unreachable")], sent)
    assert sum("MSI silent" in m for _, m in sent) == 2


def test_hp_and_pc_two_misses_do_not_trigger_msi_silent(tmp_path):
    root, sent = tmp_path / "w", []
    for i in range(2):
        run(root, T0 + i * 300, [C("HP", "unreachable", "unreachable"), C("PC", "unreachable", "unreachable")], sent)
    assert sent == []
    assert "MSI/heartbeat/silent/" not in conds_of(root)
    # 3rd miss preserves existing unreachable behavior.
    run(root, T0 + 600, [C("HP", "unreachable", "unreachable"), C("PC", "unreachable", "unreachable")], sent)
    assert len(sent) == 1 and "unreachable HP/unreachable" in sent[0][1] and "unreachable PC/unreachable" in sent[0][1]
    assert "MSI silent" not in sent[0][1]
