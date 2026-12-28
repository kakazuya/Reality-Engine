"""Synthetic subscriptions only. Never touch production SSH, caches or ledger."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import subprocess
from threading import Barrier
from types import SimpleNamespace

import pytest

from reality_engine.scripts import hp_go as hp, role_router as r

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
ROLE = "implementation"
CFG = r.read(r.POLICY)
TARGET = CFG["targets"]["deepseek"]["target"]
ACTUAL = ["opencode", hp.meter.MODEL, "max"]


def sample(left=80, now=NOW):
    return dict(machine="HP", clock=now.isoformat(), checked=now.isoformat(),
                windows={k: [left, (NOW + timedelta(hours=4)).isoformat()] for k in hp.meter.NAMES})


def cache(left=40):
    return dict(instanceId="opencode", enabled=True, installed=True, status="ready",
                driver="opencode", auth=dict(status="authenticated"),
                models=[dict(slug=hp.meter.MODEL, isCustom=False, capabilities=dict(
                    optionDescriptors=[dict(id="variant", options=[dict(id="max")])]))],
                usageLimits=dict(checkedAt=NOW.isoformat(), windows=[
                    dict(id=k, usedPercent=100-left, resetsAt=(NOW + timedelta(days=9)).isoformat() if k == "go_monthly" else v[1]) for k, v in sample()["windows"].items()]))


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("T3_HP_ENVIRONMENT_ID", "test-hp")
    monkeypatch.setattr(hp, "ENVIRONMENT_SHA256", hashlib.sha256(b"test-hp").hexdigest())
    monkeypatch.setattr(r, "LEDGER", tmp_path / "jobs.json")
    monkeypatch.setattr(r, "CACHE", tmp_path)
    monkeypatch.setattr(hp.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected SSH"))
    (tmp_path / "opencode.json").write_text(json.dumps(cache()))


def reserve(job, machine="HP"):
    return r.reserve_and_verify(CFG, r.CACHE, r.LEDGER, ROLE, job=job, now=NOW,
                                machine=machine, model=hp.meter.MODEL, effort="max")


def test_isolation_and_dispatch(monkeypatch):
    monkeypatch.setattr(hp, "fetch", sample)
    a = reserve("pc", "PC")
    b = reserve("hp")
    c = reserve("msi", "MSI")
    assert a["target"] == b["target"] == c["target"] == TARGET
    assert b["ranked"][0]["windows"].keys() == hp.KEYS
    assert b["windows"]["opencode_hp/go_weekly"]["remaining_pct"] == 80
    assert c["windows"]["opencode/go_weekly"]["remaining_pct"] == 40
    assert c["ranked"][0]["windows"]["opencode/go_weekly"]["held_pct"] == 1
    assert b["ranked"][0]["windows"]["opencode_hp/go_weekly"]["held_pct"] == 0
    with r.ledger(r.LEDGER, write=False) as jobs:
        assert r.job_status(jobs, "hp", NOW, machine="HP")["pool"] == hp.POOL
        with pytest.raises(r.RouterError):
            r.settle(jobs, "hp", NOW, cancelled=False, actual=ACTUAL)
        with pytest.raises(r.RouterError):
            r.job_status(jobs, "msi", NOW, machine="HP")
    for override in (dict(machine="MSI"), dict(environment="MSI"), dict(pool="opencode"),
                     dict(target={**TARGET, "environmentId": "other"})):
        with pytest.raises(r.RouterError):
            r.verify_persisted_reservation(r.LEDGER, "hp", {**b, **override}, now=NOW, machine="HP")
    with pytest.raises(r.RouterError):
        r.verify_persisted_reservation(r.LEDGER, "hp", b, now=NOW)
    assert r.hp_dispatch_target(r.LEDGER, "hp", b, now=NOW)["environmentId"] == "test-hp"
    monkeypatch.setenv("T3_HP_ENVIRONMENT_ID", "test-msi")
    with pytest.raises(r.RouterError):
        r.hp_dispatch_target(r.LEDGER, "hp", b, now=NOW)
    with pytest.raises(r.RouterError):
        r.verify_persisted_reservation(r.LEDGER, "hp", b, now=NOW, machine="HP")


@pytest.mark.parametrize("fault", ["stale", "future", "clock", "reset", "extra", "missing", "swap",
                                   "negative", "bool", "floor", "ssh", "timeout", "pin", "leak"])
def test_refusals(fault, monkeypatch, capsys):
    s = sample()
    pair = s["windows"]["go_weekly"]
    if fault == "stale":
        s["checked"] = (NOW - timedelta(hours=1)).isoformat()
    if fault == "future":
        s["checked"] = (NOW + timedelta(seconds=1)).isoformat()
    if fault == "clock":
        s["clock"] = (NOW + timedelta(seconds=31)).isoformat()
    if fault == "reset":
        pair[1] = NOW.isoformat()
    if fault == "extra":
        s["secret"] = "sensitive"
    if fault == "missing":
        del s["windows"]["go_weekly"]
    if fault == "swap":
        s["machine"] = "MSI"
    if fault in ("negative", "bool", "floor"):
        pair[0] = dict(negative=-1, bool=True, floor=10)[fault]

    def transport(argv, **kw):
        assert argv == hp.SSH and kw["stderr"] == subprocess.DEVNULL
        if fault == "ssh":
            raise OSError("sensitive")
        if fault == "timeout":
            raise subprocess.TimeoutExpired("sensitive", 1)
        return SimpleNamespace(returncode=4 if fault == "pin" else 0,
                               stdout=json.dumps(s).encode() + (b"sensitive" if fault == "leak" else b""))
    monkeypatch.setattr(hp.subprocess, "run", transport)
    result = reserve("bad")
    assert result["target"] is None and not r.read(r.LEDGER)["jobs"]
    assert "sensitive" not in str(result) + str(capsys.readouterr())


def test_remote_status_only():
    data = cache()
    projected, code = hp.meter.project(data, NOW)
    assert code == 0 and projected["machine"] == "HP"
    data["instanceId"] = "other"
    assert hp.meter.project(data, NOW)[1] == 2
    data["instanceId"] = "opencode"
    data["auth"] = {}
    assert hp.meter.project(data, NOW)[1] == 3


def test_competing_writers(monkeypatch):
    ready = Barrier(2)

    def fetch():
        ready.wait(timeout=5)
        return sample(11)
    monkeypatch.setattr(hp, "fetch", fetch)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(reserve, ["first", "second"]))
    assert sorted(x["status"] for x in results) == ["reserved", "unavailable"]
    assert len(r.read(r.LEDGER)["jobs"]) == 1


def test_finish_and_learning(monkeypatch):
    monkeypatch.setattr(hp, "fetch", sample)
    assert reserve("hp")["status"] == "reserved"
    end = NOW + timedelta(seconds=20)
    with r.ledger(r.LEDGER, write=True) as jobs:
        assert r.settle(jobs, "hp", end, cancelled=False, machine="HP", actual=ACTUAL)["status"] == "awaiting_fresh_usage"
    jobs = r.read(r.LEDGER)["jobs"]
    assert r.outstanding(jobs, {}, end).keys() == hp.KEYS
    later = NOW + timedelta(minutes=2)
    cfg = r.machine_policy(CFG, "HP")
    state = r.inputs(cfg, r.CACHE, jobs, later, r.LEDGER.with_name("readings.jsonl"),
                     machine="HP", hp_sample=sample(78, later))
    assert not state[1]
    assert state[4]["deepseek", ROLE, "standard"]["opencode_hp/go_weekly"] == [2]
    assert "opencode_hp" in r.board(cfg, later, state, jobs)
    assert not r.inputs(CFG, r.CACHE, jobs, later)[4]


def test_rollback_after_cancel(monkeypatch):
    monkeypatch.setattr(hp, "fetch", sample)
    reserve("first")
    with r.ledger(r.LEDGER, write=True) as jobs:
        r.settle(jobs, "first", NOW, cancelled=True, machine="HP")
    monkeypatch.setattr(hp, "fetch", lambda: sample(81))
    assert reserve("changed")["target"] is None


def test_board_plan_cli_and_hold(monkeypatch, capsys, tmp_path):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return NOW
    monkeypatch.setattr(r, "datetime", Clock)
    monkeypatch.setattr(hp, "fetch", lambda: sample(11))
    assert r.main(["--board", "--machine", "HP"]) == 0
    board = capsys.readouterr().out
    assert board.count("opencode_hp") == 3 and "claudeAgent" not in board
    path = tmp_path / "plan.json"
    path.write_text(json.dumps([dict(role=ROLE)] * 2))
    assert r.main(["--plan", str(path), "--machine", "HP"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["pool"] == hp.POOL and plan["assignments"].count("deepseek") == 1
    assert r.main([ROLE, "--machine", "HP", "--reserve", "fixture"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "reserved"
    assert r.main(["--machine", "HP", "--status", "fixture"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "open_held"
    assert r.main(["--status", "fixture"]) == 1
    assert json.loads(capsys.readouterr().out)["target"] is None


def test_lost_ack_and_blackout(monkeypatch):
    monkeypatch.setattr(hp, "fetch", sample)
    reserve("lost")
    jobs = r.read(r.LEDGER)["jobs"]
    later = NOW + timedelta(minutes=2)
    result = r.route(CFG, r.CACHE, jobs, later, ROLE, machine="HP", hp_sample=sample(now=later))
    assert result["target"] is None and result["held_before_pct"].keys() == hp.KEYS
    peak = datetime(2026, 12, 21, 2, tzinfo=timezone.utc)
    reading = sample(now=peak)
    for pair in reading["windows"].values():
        pair[1] = (peak + timedelta(hours=3)).isoformat()
    result = r.route(CFG, r.CACHE, {}, peak, ROLE, machine="HP", hp_sample=reading)
    assert result["target"] is None
    assert any("peak_hours" in row["reasons"] for row in result["blocked"])


def test_two_shared_writers(monkeypatch):
    (r.CACHE / "opencode.json").write_text(json.dumps(cache(9)))
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda m: reserve(m, m), ["PC", "MSI"]))
    assert sorted(x["status"] for x in results) == ["reserved", "unavailable"]
    monkeypatch.setattr(hp, "fetch", sample)
    assert reserve("independent")["status"] == "reserved"


def test_costless_legacy_status_and_finish():
    jobs = {"hp-old": dict(started=NOW.isoformat(), finished=None, expected=ACTUAL)}
    assert r.job_status(jobs, "hp-old", NOW)["status"] == "reconcile_held"
    assert r.settle(jobs, "hp-old", NOW, cancelled=False, actual=ACTUAL)["status"] == "awaiting_fresh_usage"


@pytest.mark.parametrize("machine", ["PC", "MSI"])
def test_reserved_prefix(machine):
    with pytest.raises(r.RouterError, match="require --machine HP"):
        reserve("Hp-misplaced", machine)


@pytest.mark.parametrize("seconds", [-61, -60, 0, 60, 61])
def test_reset_separation(seconds, monkeypatch):
    reading = sample()
    reading["windows"]["go_monthly"][1] = (NOW + timedelta(days=9, seconds=seconds)).isoformat()
    monkeypatch.setattr(hp, "fetch", lambda: reading)
    result = reserve("hp-test")
    assert bool(result["target"]) == (abs(seconds) > 60)
    if not result["target"]:
        assert result["reason"] == "HP_shared_monthly_reset"


@pytest.mark.parametrize("actual", [None, ["opencode", "wrong", "max"]])
def test_terminal_without_match_keeps_charge(monkeypatch, actual):
    monkeypatch.setattr(hp, "fetch", sample)
    reserve("hp-ended")
    with r.ledger(r.LEDGER, write=True) as jobs:
        r.settle(jobs, "hp-ended", NOW, cancelled=False, actual=actual, machine="HP")
        assert r.job_status(jobs, "hp-ended", NOW, machine="HP")["status"] == "finished_without_match"
        for delay in (60, 61):
            now = NOW + timedelta(seconds=delay)
            decision = r.route(CFG, r.CACHE, jobs, now, ROLE, machine="HP", hp_sample=sample(77, now))
            assert decision["target"] and bool(decision["held_before_pct"]) == (delay == 60)
            assert all(row["samples"] == 0 for row in decision["ranked"][0]["windows"].values())


def test_diagnostic_reasons(monkeypatch):
    stale = sample()
    stale["checked"] = (NOW - timedelta(hours=1)).isoformat()
    for value, reason in [(stale, "HP_meter_stale_refresh_T3"), (3, "HP_meter_exit_3"),
                          (sample(), "PC_monthly_reset_unavailable")]:
        (r.CACHE / "opencode.json").write_text("{}")
        monkeypatch.setattr(hp, "fetch", lambda: value)
        assert reserve("hp-denied")["reason"] == reason
