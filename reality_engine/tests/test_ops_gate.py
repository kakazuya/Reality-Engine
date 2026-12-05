"""T-241 ops gate: Shivam's operating rules as checks (T-253: only rules a script can really check)."""
from __future__ import annotations

import datetime as dt
import json

import pytest

from reality_engine.scripts import ops_gate as og
from reality_engine.scripts import session_hooks


@pytest.fixture()
def env(monkeypatch, tmp_path):
    rules = og.load_rules()
    rules["readers"]["out_globs"] = [str(tmp_path / "*.db")]
    rules["ssd_only"]["root"] = str(tmp_path / "D")
    rules["ssd_only"].pop("hosts", None)   # host gating (MSI only) is tested apart; here the check runs anywhere
    rules.pop("ssd_budget", None)          # the live disk counter never leaks into tests (test_ssd_write_lint.Budget)
    monkeypatch.setattr(og.job_watch, "waiter_alive", lambda **kw: True)
    monkeypatch.setattr(og.job_watch, "live_jobs", lambda *a, **kw: [])
    monkeypatch.setattr(og.job_watch, "live_registered", lambda *a, **kw: False)
    monkeypatch.setattr(og, "PAUSE_FILE", tmp_path / "OPS_PAUSED.txt")   # the live pause file never leaks into tests
    return rules, tmp_path


WED_NIGHT = dt.datetime(2026, 11, 25, 22, 0)     # off-peak
TUE_NOON = dt.datetime(2026, 11, 24, 12, 0)      # DeepSeek peak
LOOP: list[str] = []     # T-253: no always-on loop is required any more


def test_all_quiet_is_ok(env):
    rules, _ = env
    assert og.check(WED_NIGHT, rules, LOOP) == []


def test_heartbeat_only_when_job_watch_sees_live_work(env, monkeypatch):
    """T-253: no waiter and nothing live is not a breach (T3 runs are invisible); live work with no waiter is."""
    rules, _ = env
    monkeypatch.setattr(og.job_watch, "waiter_alive", lambda **kw: False)
    assert og.check(WED_NIGHT, rules, []) == []
    monkeypatch.setattr(og.job_watch, "live_registered", lambda *a, **kw: True)
    assert any(line.startswith("RULE heartbeat") for line in og.check(WED_NIGHT, rules, []))
    monkeypatch.setattr(og.job_watch, "waiter_alive", lambda **kw: True)
    assert og.check(WED_NIGHT, rules, []) == []


def test_no_loop_idle_or_worker_rules_and_no_quota_accounts(env):
    """T-253: the hy4-loop, DeepSeek/Hydrogen-idle and worker-count rules are gone; the dead quota windows too."""
    rules, _ = env
    for now in (WED_NIGHT, TUE_NOON):
        assert og.check(now, rules, []) == []
    live = og.load_rules()
    assert "hy4" not in live and "reportees" not in live and "max_code_workers" not in live
    assert live["quota"]["accounts"] == []
    assert not hasattr(og, "running_dsh") and not hasattr(og, "running_agy")


def test_ungraded_or_failed_checkpoint_is_a_breach(env):
    from reality_engine.v2 import read_gate
    rules, tmp = env
    (tmp / "obs.db").write_bytes(b"")
    d = read_gate.audit_dir(tmp / "obs.db")
    d.mkdir()
    (d / "ckpt_0001.jsonl").write_text("{}\n", encoding="utf-8")
    assert any("not graded" in line for line in og.check(WED_NIGHT, rules, LOOP))
    (d / "ckpt_0001.grade.json").write_text('{"verdict": "fail"}', encoding="utf-8")
    assert any("fail" in line for line in og.check(WED_NIGHT, rules, LOOP))
    (d / "ckpt_0001.fix.md").write_text("Eagle: guards on Eagle-v2-guards", encoding="utf-8")
    import os
    fresh = WED_NIGHT.timestamp() - 3600
    os.utime(d / "ckpt_0001.fix.md", (fresh, fresh))
    assert og.check(WED_NIGHT, rules, LOOP) == []          # a fail with a fresh named fix is not a breach
    stale = WED_NIGHT.timestamp() - 90000
    os.utime(d / "ckpt_0001.fix.md", (stale, stale))
    assert any("fail" in line for line in og.check(WED_NIGHT, rules, LOOP))   # stale after 24 h
    (d / "ckpt_0001.grade.json").write_text('{"verdict": "pass"}', encoding="utf-8")
    assert og.check(WED_NIGHT, rules, LOOP) == []


def test_grading_note_covers_only_an_ungraded_checkpoint_for_three_hours(env):
    import os
    from reality_engine.v2 import read_gate
    rules, tmp = env
    (tmp / "obs.db").write_bytes(b"")
    d = read_gate.audit_dir(tmp / "obs.db")
    d.mkdir()
    (d / "ckpt_0001.jsonl").write_text("{}\n", encoding="utf-8")
    note = d / "ckpt_0001.grading.md"
    note.write_text("grader job 20261124T131246Z-5edabb75, owner Wolf", encoding="utf-8")
    fresh = WED_NIGHT.timestamp() - 3600
    os.utime(note, (fresh, fresh))
    assert og.check(WED_NIGHT, rules, LOOP) == []                                   # a named grader is on it
    stale = WED_NIGHT.timestamp() - 4 * 3600
    os.utime(note, (stale, stale))
    assert any("not graded" in line for line in og.check(WED_NIGHT, rules, LOOP))   # stale after 3 h
    os.utime(note, (fresh, fresh))
    (d / "ckpt_0001.grade.json").write_text('{"verdict": "fail"}', encoding="utf-8")
    assert any("fail" in line for line in og.check(WED_NIGHT, rules, LOOP))         # a fail needs a .fix.md


def test_running_reader_out_is_watched_even_outside_the_globs(env, tmp_path):
    rules, _ = env
    other = tmp_path / "elsewhere" / "obs_394.db"
    cmds = LOOP + [f"python -m reality_engine.v2.observations --resume --out {other.as_posix()} --workers 30"]
    assert other.as_posix() in og.reader_outputs(rules, cmds)


def test_quota_pace_and_five_hour(env, monkeypatch):
    from reality_engine.scripts import quota_pace
    rules, tmp = env
    rules["quota"]["accounts"] = [{"name": "Wolf", "config": str(tmp / "Wolf"), "from": "2026-11-24T11:50",
                                   "from_pct": 0, "target_pct": 95, "by": "2026-11-25T23:59", "source": "test"}]
    monkeypatch.setattr(quota_pace, "SAMPLES", tmp / "samples.jsonl")
    (tmp / "Wolf").mkdir()
    reset = int((WED_NIGHT + dt.timedelta(hours=1)).timestamp())      # 4 of 5 hours of the window gone
    usage = {"rate_limits": {"seven_day": {"used_percentage": 20},
                             "five_hour": {"used_percentage": 10, "resets_at": reset}}}
    (tmp / "Wolf" / "usage_status.json").write_text(json.dumps(usage), encoding="utf-8")
    assert any("RULE quota: Wolf: weekly 20%" in line for line in og.check(WED_NIGHT, rules, LOOP))
    usage["rate_limits"]["five_hour"]["used_percentage"] = 95                      # window used: no pace breach
    (tmp / "Wolf" / "usage_status.json").write_text(json.dumps(usage), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp / "Eagle"))      # another account's session: not its job
    assert not any("5-hour window" in line for line in og.check(WED_NIGHT, rules, LOOP))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp / "Wolf"))       # its own session must hand off
    lines = og.check(WED_NIGHT, rules, LOOP)
    assert not any("RULE quota: Wolf: weekly" in line for line in lines)
    assert any("Wolf 5-hour window at 95%" in line for line in lines)


def test_quota_plan_spend_share():
    from reality_engine.scripts import quota_pace
    now = dt.datetime(2026, 11, 24, 14, 0)
    u = {"five": 0.0, "weekly": 50.0, "five_reset": int((now + dt.timedelta(hours=5)).timestamp())}
    p = quota_pace.plan(u, 85.0, now + dt.timedelta(hours=50), now, 8.5)   # 10 windows, 35 points -> 41%
    assert p["windows_left"] == 10.0 and p["spend_pct"] == 41 and not p["short"]
    p = quota_pace.plan(u, 95.0, now + dt.timedelta(hours=20), now, 8.5)   # 4 windows reach 84 < 95
    assert p["short"] and p["spend_pct"] == 100 and p["max_reach"] == 84.0


def test_db_on_hdd_outside_allowed_dirs(env):
    rules, tmp = env
    (tmp / "D" / "hy4_out").mkdir(parents=True)
    (tmp / "D" / "hy4_out" / "ok.db").write_bytes(b"x")
    (tmp / "D" / "newbuild").mkdir()
    (tmp / "D" / "newbuild" / "run" / "c01").mkdir(parents=True)
    (tmp / "D" / "newbuild" / "run" / "c01" / "bad.db-wal").write_bytes(b"x")
    lines = og.check(dt.datetime.now(), rules, LOOP)
    assert [line for line in lines if "ssd_only" in line and "bad.db-wal" in line]
    assert not [line for line in lines if "ok.db" in line]


def test_stop_hook_blocks_on_ops_lines():
    out = session_hooks.stop_output({}, [], ops=["RULE readers: x"])
    assert json.loads(out)["decision"] == "block"
    assert session_hooks.stop_output({"stop_hook_active": True}, [], ops=["RULE readers: x"]) == ""


def test_cached_check_reuses_recent_result(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(og, "safe_check", lambda: calls.append(1) or ["RULE x"])
    cache = tmp_path / "c.json"
    assert og.cached_check(cache) == ["RULE x"]
    assert og.cached_check(cache) == ["RULE x"]
    assert len(calls) == 1
    assert og.cached_check(cache, max_age=0) == ["RULE x"] and len(calls) == 2


def test_waiter_owner_separates_accounts(tmp_path):
    import os
    wait = tmp_path / "w"
    wait.mkdir()
    (wait / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "owner": "c:/users/x/.claude-neo"}),
                                              encoding="utf-8")
    assert og.job_watch.waiter_alive(wait, owner="c:/users/x/.claude-neo")
    assert not og.job_watch.waiter_alive(wait, owner="c:/users/x/.claude")
    assert og.job_watch.waiter_alive(wait)


def test_junction_to_the_ssd_is_not_an_hdd_write(env, tmp_path):
    import subprocess
    rules, _ = env
    ssd = tmp_path / "ssd" / "run" / "c01"
    ssd.mkdir(parents=True)
    (ssd / "c01.db").write_bytes(b"x")
    (tmp_path / "D").mkdir()
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "D" / "tg_build"), str(tmp_path / "ssd")],
                       capture_output=True)
    if r.returncode != 0:
        pytest.skip("cannot make a junction here")
    assert not [line for line in og.check(dt.datetime.now(), rules, LOOP) if "ssd_only" in line]


def test_two_readers_on_one_output_is_a_breach(env):
    rules, _ = env
    reader = "python -m reality_engine.v2.observations --resume --out D:/x/obs_a.db"
    assert any("2 readers write d:/x/obs_a.db" in line for line in og.check(WED_NIGHT, rules, LOOP + [reader, reader]))
    backslash = r"python.exe -m reality_engine.v2.observations --out D:\x\obs_a.db"
    assert any("2 readers" in line for line in og.check(WED_NIGHT, rules, LOOP + [reader, backslash]))
    wrapper = 'bash -c "' + reader + '"'
    assert not any("readers write" in line for line in og.check(WED_NIGHT, rules, LOOP + [reader, wrapper]))
    assert not any("readers write" in line for line in og.check(WED_NIGHT, rules, LOOP + [reader]))


def test_pause_file_quiets_the_grade_rule_only(env, monkeypatch):
    """T-245: a stop Shivam ordered is not a breach; heartbeat and two-readers still run."""
    from reality_engine.v2 import read_gate
    rules, tmp = env
    (tmp / "obs.db").write_bytes(b"")
    d = read_gate.audit_dir(tmp / "obs.db")
    d.mkdir()
    (d / "ckpt_0001.jsonl").write_text("{}\n", encoding="utf-8")
    assert og.check(WED_NIGHT, rules, [])                  # grade breach
    (tmp / "OPS_PAUSED.txt").write_text("T-245 stop 27 Nov 08:00 (Shivam)\n", encoding="utf-8")
    assert og.paused_reason() == "T-245 stop 27 Nov 08:00 (Shivam)"
    assert og.check(WED_NIGHT, rules, []) == []
    reader = "python -m reality_engine.v2.observations --out D:/x/obs_a.db"
    assert any("2 readers" in line for line in og.check(WED_NIGHT, rules, [reader, reader]))
    monkeypatch.setattr(og.job_watch, "waiter_alive", lambda **kw: False)
    monkeypatch.setattr(og.job_watch, "live_jobs", lambda *a, **kw: ["job"])
    assert any(line.startswith("RULE heartbeat") for line in og.check(WED_NIGHT, rules, []))


def test_db_on_hdd_check_only_on_listed_hosts(env, monkeypatch):
    rules, tmp = env
    (tmp / "D" / "newbuild" / "run" / "c01").mkdir(parents=True)
    (tmp / "D" / "newbuild" / "run" / "c01" / "bad.db").write_bytes(b"x")
    rules["ssd_only"]["hosts"] = ["Sumit"]
    monkeypatch.setattr(og.socket, "gethostname", lambda: "Perfect_Machine")
    assert og.ssd_lines(rules, dt.datetime.now()) == []
    monkeypatch.setattr(og.socket, "gethostname", lambda: "Sumit")
    assert og.ssd_lines(rules, dt.datetime.now())
