"""Independent replay of redacted, synthetic meter data only."""
import copy
from datetime import datetime, timedelta, timezone
import json

import pytest

from reality_engine.scripts import quota_observations as obs
from reality_engine.scripts import role_router as rr


BASE = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
ACTUAL = ["local", "model", "high"]


def at(seconds):
    return BASE + timedelta(seconds=seconds)


def policy():
    return {"version": 1, "max_age_seconds": 600, "buffer_pct": 3,
            "roles": {"test": ["route"], "review": ["route"]},
            "targets": {"route": {"target": {"providerInstanceId": "local", "model": "model",
                                             "options": {"effort": "high"}},
                                  "costs": {"local/short": 5, "local/week": 1}, "subscription_only": True}}}


def seed(path, stamp, used, who="private-fixture", reset=3600):
    data = {"enabled": True, "installed": True, "status": "ready", "instanceId": "local",
            "auth": {"status": "authenticated", "email": who},
            "models": [{"slug": "model", "isCustom": False, "capabilities": {
                "optionDescriptors": [{"id": "effort", "options": [{"id": "high"}]}]}}],
            "usageLimits": {"checkedAt": at(stamp).isoformat(), "windows": [
                {"id": win, "usedPercent": used, "resetsAt": at(time).isoformat()}
                for win, time in (("short", reset), ("week", 36000))]}}
    (path / "local.json").write_text(json.dumps(data))


def run(path, jobs, name="job", start=0, end=20, who="private-fixture", used=10, role="test"):
    seed(path, start-5, used, who)
    result = rr.route(policy(), path, jobs, at(start), role, reserve=name)
    assert result["status"] == "reserved"
    if end is not None:
        rr.settle(jobs, name, at(end), cancelled=False, actual=ACTUAL)
    return result


def test_record_once_and_audit_again(tmp_path):
    jobs = {}
    original = run(tmp_path, jobs)
    seed(tmp_path, 100, 13)
    args = policy(), tmp_path, jobs, "job", at(110)
    untouched = copy.deepcopy(jobs)
    assert obs.observe(*args)["reason"] == "isolation_not_confirmed"
    assert jobs == untouched
    result = obs.observe(*args, isolated=True)
    assert result["reason"] == "recorded"
    assert result["windows"]["local/week"]["max_delta_pct"] == 3
    assert obs.observe(*args, isolated=True)["reason"] == "already_recorded"
    assert "private-fixture" not in json.dumps([jobs, result, original])
    assert "binding" not in json.dumps([original, result])
    # A late overlapping ledger record invalidates even an existing sample.
    jobs["late"] = {"started": at(35).isoformat(), "finished": None, "costs": {"local/week": 1}}
    out = obs.observe(*args)
    assert out["excluded_records"] == 1 and out["windows"]["local/week"]["n"] == 0


@pytest.mark.parametrize("stamp,used,reset,now,reason", [
    (20, 15, 3600, 100, "clock_or_wait_for_refresh"),
    (80, 15, 3600, 100, "waiting_for_settlement"),
    (621, 15, 3600, 622, "late_reading"),
    (81, 15, 3600, 681, "stale"),
    (81, 15, 3600, 80, "clock_or_wait_for_refresh"),
    (81, 15, 3601, 100, "reset_changed_or_passed"),
    (81, 100, 3600, 100, "saturation_flat_or_rollback"),
    (81, 10, 3600, 100, "saturation_flat_or_rollback"),
    (81, 9, 3600, 100, "saturation_flat_or_rollback"),
])
def test_rejected_readings(tmp_path, stamp, used, reset, now, reason):
    jobs = {}
    run(tmp_path, jobs)
    seed(tmp_path, stamp, used, reset=reset)
    out = obs.observe(policy(), tmp_path, jobs, "job", at(now), isolated=True)
    assert out["reason"] == reason and "sample" not in jobs["job"]


@pytest.mark.parametrize("start,end", [(-610, -605), (-600, -80), (0, 10), (50, 80), (90, None)])
def test_meter_interval_not_just_runtime(tmp_path, start, end):
    jobs = {}
    run(tmp_path, jobs)
    jobs["other"] = {"started": at(start).isoformat(), "finished": at(end).isoformat() if end else None,
                     "verified": end is not None, "costs": {"local/week": 2}}
    seed(tmp_path, 100, 20)
    assert obs.observe(policy(), tmp_path, jobs, "job", at(110), isolated=True)["reason"] == "shared_activity"


@pytest.mark.parametrize("first,second", [(None, "other"), ("a", "b"), ("a", None)])
def test_identity_change_blocks_until_settled(tmp_path, first, second):
    jobs = {}
    run(tmp_path, jobs, who=first, end=None)
    seed(tmp_path, 90, 30, second)
    assert rr.route(policy(), tmp_path, jobs, at(100), "test")["target"] is None
    rr.settle(jobs, "job", at(100), cancelled=False, actual=ACTUAL)
    seed(tmp_path, 160, 30, second)
    assert rr.route(policy(), tmp_path, jobs, at(160), "test")["target"] is None
    seed(tmp_path, 161, 30, second)
    assert rr.route(policy(), tmp_path, jobs, at(161), "test")["target"]
    assert obs.observe(policy(), tmp_path, jobs, "job", at(161), isolated=True)["reason"] == "identity_unknown_or_changed"


def test_pre_reset_reading_and_rollback(tmp_path):
    jobs = {}
    run(tmp_path, jobs, start=3400, end=None)
    for stamp, used, now, reset in [(3394, 15, 3401, 3600), (3401, 9, 3402, 3600), (3599, 20, 3601, 7200)]:
        seed(tmp_path, stamp, used, reset=reset)
        assert rr.route(policy(), tmp_path, jobs, at(now), "test")["target"] is None
    seed(tmp_path, 3601, 0, reset=7200)
    assert rr.route(policy(), tmp_path, jobs, at(3602), "test")["held_before_pct"]["local/short"] == 5
    rr.settle(jobs, "job", at(3605), cancelled=False, actual=ACTUAL)
    seed(tmp_path, 3670, 1, reset=7200)
    assert obs.observe(policy(), tmp_path, jobs, "job", at(3670), isolated=True)["reason"] == "reset_changed_or_passed"


def test_estimate_uses_priors_and_p90_without_cutting_costs():
    assert obs.estimate(2, [20]*4)["suggested_pct"] == 2
    assert obs.estimate(2, [5]*5)["suggested_pct"] == 6
    assert obs.estimate(2, list(range(1, 11)))["suggested_pct"] == 10
    assert obs.estimate(2, list(range(1, 12)))["suggested_pct"] == 11
    assert obs.estimate(25, [2, 3, 4, 5, 6])["suggested_pct"] == 25
    assert obs.estimate(1, [99.5]*5)["suggested_pct"] == 100
    for bad in [0, -1, True, float("inf"), float("nan"), 101, None, "3"]:
        with pytest.raises(ValueError):
            obs.estimate(1, [bad])


def test_bucket_isolation_and_no_automatic_price_change(tmp_path):
    jobs = {}
    for i in range(6):
        # 700 seconds between starts avoids the full lookback.
        t = 700*i
        run(tmp_path, jobs, str(i), start=t, end=t+5, used=10+i*5, role="review" if not i else "test")
        seed(tmp_path, t+70, 15+i*5)
        result = obs.observe(policy(), tmp_path, jobs, str(i), at(t+70), isolated=True)
        assert result["reason"] == "recorded"
    assert result["windows"]["local/week"]["n"] == 5
    assert result["windows"]["local/week"]["suggested_pct"] == 6
    rr.route(policy(), tmp_path, jobs, at(3571), "test", reserve="new")
    assert jobs["new"]["costs"]["local/week"] == 1
    assert obs.observe(policy(), tmp_path, jobs, "5", at(3571)+timedelta(days=31))["windows"]["local/week"]["n"] == 0


def test_recovery_after_crash_and_replace_failure(tmp_path, monkeypatch):
    path = tmp_path/"jobs.json"
    with rr.ledger(path, write=True) as jobs:
        run(tmp_path, jobs, end=None)
    saved = path.read_bytes()
    with rr.ledger(path, write=False) as jobs:
        assert rr.job_status(jobs, "job", at(59))["status"] == "open_held"
        assert rr.job_status(jobs, "job", at(60))["status"] == "reconcile_held"
        assert rr.outstanding(jobs, {}, at(86400))["local/week"] == 1
        with pytest.raises(ValueError):
            rr.outstanding(jobs, {}, at(-1))
    with pytest.raises(RuntimeError):
        with rr.ledger(path, write=True) as jobs:
            jobs.clear()
            raise RuntimeError("interrupted")
    assert path.read_bytes() == saved

    def deny(*args):
        raise PermissionError("simulated sharing violation")

    with monkeypatch.context() as patch:
        patch.setattr(rr.os, "replace", deny)
        with pytest.raises(PermissionError):
            with rr.ledger(path, write=True) as jobs:
                jobs.clear()
    assert path.read_bytes() == saved
    path.rename(tmp_path/"missing-fixture")
    for write in (False, True):
        with pytest.raises(ValueError, match="missing after prior"):
            with rr.ledger(path, write=write):
                pytest.fail("lost ledger must not look empty")


def test_runway_limited_by_first_window(tmp_path):
    seed(tmp_path, 0, 5, reset=100)
    for seconds, expected in [(0, 60), (60, 40), (100, None), (120, None)]:
        jobs = {}
        out = rr.route(policy(), tmp_path, jobs, BASE, "test", reserve="job", runway_seconds=seconds)
        if expected is None:
            assert not jobs and out["target"] is None
        else:
            assert rr.instant(out["dispatch_before"]) == at(expected)
    assert not rr.route(policy(), tmp_path, {}, BASE, "test", model="absent", runway_seconds=1)["target"]

def test_mixed_ledger_and_preview_do_not_mutate(tmp_path, monkeypatch, capsys):
    ledger = tmp_path/"jobs.json"
    config = tmp_path/"policy.json"
    config.write_text(json.dumps(policy()))
    monkeypatch.setattr(rr, "LEDGER", ledger)
    monkeypatch.setattr(rr, "CACHE", tmp_path)
    monkeypatch.setattr(rr, "POLICY", config)
    clock = at(120)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    monkeypatch.setattr(obs, "datetime", Clock)
    with rr.ledger(ledger, write=True) as jobs:
        jobs["older"] = dict(started=at(-2000).isoformat(), finished=at(-1200).isoformat(), costs={"p/week": 2})
        jobs["never"] = "cancelled"
        run(tmp_path, jobs)
        seed(tmp_path, 100, 15)
    with rr.ledger(ledger, write=False) as jobs:
        assert rr.job_status(jobs, "older", clock)["status"] == "finished_without_match"
        assert "private-fixture" not in json.dumps(jobs)
    saved = ledger.read_bytes()
    assert obs.main(["job"]) == 0
    out = capsys.readouterr()
    assert "isolation_not_confirmed" in out.out
    assert not any(tag in out.out+out.err for tag in ("private-fixture", "binding", "salt", "older", str(tmp_path)))
    assert ledger.read_bytes() == saved
    assert obs.main(["job", "--record-isolated"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["aggregate_meter_movement"]["local/week"] == {"drop_pct_points": 5, "seconds": 105}
    assert result["windows"]["local/week"]["n"] == 1
    saved = ledger.read_bytes()
    assert obs.main(["job", "--record-isolated"]) == 0
    assert json.loads(capsys.readouterr().out)["reason"] == "already_recorded"
    assert ledger.read_bytes() == saved


@pytest.mark.parametrize("cmd", [rr.main, obs.main])
def test_invalid_flag_redacted(cmd, capsys):
    with pytest.raises(SystemExit):
        cmd(["--private-fixture"])
    out = capsys.readouterr()
    assert "private-fixture" not in out.out+out.err


@pytest.mark.parametrize("malformed", ["salt", "binding", "version", "percentage"])
def test_bad_baseline_blocks_even_when_meter_looks_full(tmp_path, malformed):
    jobs = {}
    run(tmp_path, jobs)
    before = jobs["job"]["before"]
    if malformed == "percentage":
        before["windows"]["local/week"]["remaining_pct"] = float("nan")
    else:
        before[malformed] = "not-valid"
    with pytest.raises(ValueError):
        rr.route(policy(), tmp_path, jobs, at(100), "test")


def test_missing_identity_model_mutation_and_unverified(tmp_path):
    jobs = {}
    run(tmp_path, jobs, who=None)
    seed(tmp_path, 100, 15, who=None)
    denied = obs.observe(policy(), tmp_path, jobs, "job", at(100), isolated=True)
    assert denied["reason"] == "identity_unknown_or_changed"
    assert not denied["aggregate_meter_movement"] and "sample" not in jobs["job"]
    cfg = policy()
    cfg["targets"]["route"]["target"]["model"] = "another"
    with pytest.raises(ValueError, match="target or prior"):
        obs.observe(cfg, tmp_path, jobs, "job", at(100))
    jobs = {}
    run(tmp_path, jobs, end=None)
    rr.settle(jobs, "job", at(20), cancelled=False, actual=["other", "model", "high"])
    seed(tmp_path, 100, 15)
    assert obs.observe(policy(), tmp_path, jobs, "job", at(100), isolated=True)["reason"] == "not_verified_terminal"


def test_wrong_cache_instance_and_cancelled_job(tmp_path):
    jobs = {}
    run(tmp_path, jobs, end=None)
    rr.settle(jobs, "job", at(20), cancelled=True)
    assert rr.job_status(jobs, "job", at(30))["status"] == "cancelled"
    with pytest.raises(ValueError):
        obs.observe(policy(), tmp_path, jobs, "job", at(100), isolated=True)
    path = tmp_path/"local.json"
    data = rr.read(path)
    data["instanceId"] = "other"
    path.write_text(json.dumps(data))
    assert rr.route(policy(), tmp_path, jobs, at(100), "test")["target"] is None


def test_independent_pool_requires_verified_evidence(tmp_path):
    jobs = {}
    run(tmp_path, jobs)
    seed(tmp_path, 100, 13)
    jobs["other"] = dict(started=at(-10).isoformat(), finished=at(10).isoformat(), costs={"other/week": 2})
    args = policy(), tmp_path, jobs, "job", at(100)
    out = obs.observe(*args, isolated=True)
    assert out["reason"] == "shared_activity"
    assert out["aggregate_meter_movement"]["local/week"]["drop_pct_points"] == 3
    assert out["windows"]["local/week"]["n"] == 0
    jobs["other"]["verified"] = True
    assert obs.observe(*args, isolated=True)["reason"] == "recorded"
