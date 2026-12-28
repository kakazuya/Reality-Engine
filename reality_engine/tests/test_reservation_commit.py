"""T-254: reserve-and-verify must return only after the lock is released and
a re-read confirms the persisted open_held job (identity + deadline)."""
import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from reality_engine.scripts import role_router

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _win(rem, age_s=0, reset_s=3600):
    return {
        "remaining_pct": rem,
        "observed_at": (NOW - timedelta(seconds=age_s)).isoformat(),
        "resets_at": (NOW + timedelta(seconds=reset_s)).isoformat(),
    }


def _fake(directory, *, used=10, age=0, reset=3600):
    directory.mkdir(exist_ok=True)
    row = {
        "enabled": True, "installed": True, "status": "ready",
        "credentialFingerprint": "PRIVATE-FIXTURE",
        "models": [{"slug": m, "isCustom": False, "capabilities": {"optionDescriptors": [
            {"id": "effort", "options": [{"id": "high"}, {"id": "low"}]}
        ]}} for m in ["one", "two"]],
        "usageLimits": {"checkedAt": _win(0, age)["observed_at"], "windows": [
            {"id": "session", "usedPercent": used, "resetsAt": _win(0, 0, reset)["resets_at"]},
            {"id": "week", "usedPercent": 10, "resetsAt": _win(0, 0, 604800)["resets_at"]},
            {"id": "month", "usedPercent": 10, "resetsAt": _win(0, 0, 2592000)["resets_at"]},
        ]},
    }
    (directory / "p.json").write_text(json.dumps(row))
    return row


def _policy():
    return {
        "version": 1, "max_age_seconds": 300, "buffer_pct": 3,
        "roles": {"review": ["a"]},
        "targets": {"a": {
            "target": {"providerInstanceId": "p", "model": "one", "options": {"effort": "high"}},
            "subscription_only": True,
            "costs": {"p/session": 5, "p/week": 1, "p/month": 1},
        }},
    }


def _reserve(tmp_path, job="job1", **kwargs):
    return role_router.reserve_and_verify(
        _policy(), tmp_path, tmp_path / "jobs.json", "review", job=job, now=NOW, **kwargs)


def _persisted(tmp_path):
    return json.loads((tmp_path / "jobs.json").read_text())["jobs"]


def test_no_reservation_when_intake_and_reserve_are_mixed(tmp_path, monkeypatch, capsys):
    _fake(tmp_path)
    monkeypatch.setattr(role_router, "LEDGER", tmp_path / "jobs.json")
    monkeypatch.setattr(role_router, "CACHE", tmp_path)
    monkeypatch.setattr(role_router, "POLICY", tmp_path / "policy.json")
    role_router.POLICY.write_text(json.dumps(_policy()))
    assert role_router.main(["review", "--setup-seconds", "1", "--runway-seconds", "20",
                             "--reserve", "job1"]) == 1
    assert json.loads(capsys.readouterr().out)["target"] is None
    assert not role_router.LEDGER.exists()


def test_deadline_crossed_during_commit_is_not_a_success(tmp_path, monkeypatch):
    _fake(tmp_path)
    path = tmp_path / "jobs.json"

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW + timedelta(seconds=61 if path.exists() else 0)

    monkeypatch.setattr(role_router, "datetime", Clock)
    with pytest.raises(role_router.RouterError):
        role_router.reserve_and_verify(_policy(), tmp_path, path, "review", job="job1")
    assert _persisted(tmp_path)["job1"]["finished"] is None


def test_changed_costs_during_readback_block_target(tmp_path, monkeypatch):
    _fake(tmp_path)
    path = tmp_path / "jobs.json"
    read = role_router.read

    def changed(source):
        data = read(source)
        if source == path:
            data["jobs"]["job1"]["costs"]["p/session"] = 1
        return data

    monkeypatch.setattr(role_router, "read", changed)
    with pytest.raises(role_router.RouterError):
        _reserve(tmp_path)
    assert _persisted(tmp_path)["job1"]["costs"]["p/session"] == 5


def test_reserve_and_verify_persists_open_held(tmp_path):
    _fake(tmp_path, used=90)
    result = _reserve(tmp_path)
    assert result["status"] == "reserved"
    assert result["target"] == _policy()["targets"]["a"]["target"]
    assert role_router.instant(result["dispatch_before"]) == NOW + timedelta(seconds=60)
    jobs = _persisted(tmp_path)
    assert set(jobs) == {"job1"}
    job = jobs["job1"]
    assert job["finished"] is None
    assert job["started"] == result["as_of"] == NOW.isoformat()
    assert job["expected"] == ["p", "one", "high"]
    assert job["before"]["deadline"] == result["dispatch_before"]
    assert job["before"]["role"] == "review" and job["before"]["alias"] == "a"
    with role_router.ledger(tmp_path / "jobs.json", write=False) as held:
        assert role_router.job_status(held, "job1", NOW)["status"] == "open_held"
    verified = role_router.verify_persisted_reservation(
        tmp_path / "jobs.json", "job1", result, now=NOW)
    assert verified["expected"] == ["p", "one", "high"]
    assert verified["before"]["deadline"] == result["dispatch_before"]


def test_route_preview_stays_pure_and_in_memory_only(tmp_path):
    _fake(tmp_path, used=90)
    jobs = {}
    preview = role_router.route(_policy(), tmp_path, jobs, NOW, "review")
    assert preview["status"] == "preview" and preview["target"] and jobs == {}
    reserved = role_router.route(_policy(), tmp_path, jobs, NOW, "review", reserve="mem")
    assert reserved["status"] == "reserved" and set(jobs) == {"mem"}
    assert not (tmp_path / "jobs.json").exists()


def test_duplicate_rejected_and_original_unchanged(tmp_path):
    _fake(tmp_path, used=90)
    _reserve(tmp_path)
    before = (tmp_path / "jobs.json").read_bytes()
    with pytest.raises(role_router.RouterError):
        _reserve(tmp_path)
    assert (tmp_path / "jobs.json").read_bytes() == before
    assert set(_persisted(tmp_path)) == {"job1"}


def test_unavailable_returns_without_persisting_a_job(tmp_path):
    _fake(tmp_path, used=99)  # session has 1% left: cost 5 + buffer 3 cannot fit
    result = _reserve(tmp_path)
    assert result["status"] == "unavailable" and result["target"] is None
    assert _persisted(tmp_path) == {}


def test_failed_write_propagates_and_persists_nothing(tmp_path, monkeypatch):
    _fake(tmp_path, used=90)
    _reserve(tmp_path, job="job1")
    before = (tmp_path / "jobs.json").read_bytes()

    def _boom(*args, **kwargs):
        raise OSError("simulated write failure")

    monkeypatch.setattr(role_router.os, "replace", _boom)
    with pytest.raises(OSError):
        _reserve(tmp_path, job="job2")
    assert (tmp_path / "jobs.json").read_bytes() == before
    assert set(_persisted(tmp_path)) == {"job1"}


def test_failed_write_on_first_reserve_leaves_no_ledger(tmp_path, monkeypatch):
    _fake(tmp_path, used=90)

    def _boom(*args, **kwargs):
        raise OSError("simulated write failure")

    monkeypatch.setattr(role_router.os, "replace", _boom)
    with pytest.raises(OSError):
        _reserve(tmp_path)
    assert not (tmp_path / "jobs.json").exists()
    assert not list(tmp_path.glob("*.tmp"))


def _tamper(path, mutate):
    state = json.loads(path.read_text())
    mutate(state["jobs"])
    path.write_text(json.dumps(state))


@pytest.mark.parametrize("mutate", [
    lambda jobs: jobs["job1"]["before"].update(
        deadline=(NOW + timedelta(seconds=61)).isoformat()),
    lambda jobs: jobs["job1"].update(started=(NOW + timedelta(seconds=1)).isoformat()),
    lambda jobs: jobs["job1"].update(expected=["other", "one", "high"]),
    lambda jobs: jobs["job1"].update(expected=["p", "one", "low"]),
    lambda jobs: jobs["job1"]["before"].update(role="other"),
    lambda jobs: jobs["job1"]["before"].update(alias="other"),
    lambda jobs: jobs["job1"].pop("before"),
    lambda jobs: jobs.update(job1="cancelled"),
    lambda jobs: jobs["job1"].update(finished=NOW.isoformat()),
    lambda jobs: jobs.pop("job1"),
])
def test_wrong_readback_rejected_and_hold_preserved(tmp_path, mutate):
    _fake(tmp_path, used=90)
    result = _reserve(tmp_path)
    _tamper(tmp_path / "jobs.json", mutate)
    before = (tmp_path / "jobs.json").read_bytes()
    with pytest.raises(role_router.RouterError):
        role_router.verify_persisted_reservation(
            tmp_path / "jobs.json", "job1", result, now=NOW)
    # Verification is read-only: the ledger is untouched, so any entry that
    # is still on disk stays recoverable and is never released by verification.
    assert (tmp_path / "jobs.json").read_bytes() == before
    assert _persisted(tmp_path) == json.loads(before)["jobs"]


def test_missing_ledger_readback_rejected(tmp_path):
    _fake(tmp_path, used=90)
    result = _reserve(tmp_path)
    (tmp_path / "jobs.json").unlink()
    (tmp_path / "jobs.lock").unlink(missing_ok=True)
    with pytest.raises(role_router.RouterError):
        role_router.verify_persisted_reservation(
            tmp_path / "jobs.json", "job1", result, now=NOW)


def test_expired_reservation_rejected_at_deadline(tmp_path):
    _fake(tmp_path, used=90)
    result = _reserve(tmp_path)
    deadline = role_router.instant(result["dispatch_before"])
    role_router.verify_persisted_reservation(
        tmp_path / "jobs.json", "job1", result, now=deadline - timedelta(seconds=1))
    before = (tmp_path / "jobs.json").read_bytes()
    with pytest.raises(role_router.RouterError):
        role_router.verify_persisted_reservation(
            tmp_path / "jobs.json", "job1", result, now=deadline)
    assert (tmp_path / "jobs.json").read_bytes() == before


def test_wrong_readback_during_reserve_and_verify(tmp_path, monkeypatch):
    _fake(tmp_path, used=90)
    ledger_path = tmp_path / "jobs.json"
    real_read = role_router.read

    def tampering_read(path):
        data = real_read(path)
        if path == ledger_path and "job1" in data.get("jobs", {}):
            data = copy.deepcopy(data)
            data["jobs"]["job1"]["before"]["deadline"] = \
                (NOW + timedelta(seconds=61)).isoformat()
        return data

    monkeypatch.setattr(role_router, "read", tampering_read)
    with pytest.raises(role_router.RouterError):
        _reserve(tmp_path)
    monkeypatch.undo()
    # The committed hold on disk is intact and still verifiable (recoverable).
    jobs = _persisted(tmp_path)
    assert jobs["job1"]["before"]["deadline"] == (NOW + timedelta(seconds=60)).isoformat()
    state = role_router.job_status(jobs, "job1", NOW)
    assert state["status"] == "open_held"


def test_cli_reserve_status_and_duplicate_unchanged(tmp_path, monkeypatch, capsys):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(role_router, "datetime", Clock)
    monkeypatch.setattr(role_router, "CACHE", tmp_path)
    monkeypatch.setattr(role_router, "LEDGER", tmp_path / "jobs.json")
    monkeypatch.setattr(role_router, "POLICY", tmp_path / "cfg.json")
    _fake(tmp_path, used=90)
    (tmp_path / "cfg.json").write_text(json.dumps(_policy()))

    assert role_router.main(["review", "--reserve", "job"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "reserved" and out["target"]["model"] == "one"
    assert "elapsed_ms" in out and "PRIVATE-FIXTURE" not in str(out)

    assert role_router.main(["--status", "job"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "open_held"

    assert role_router.main(["review", "--reserve", "job"]) == 1
    dup = json.loads(capsys.readouterr().out)
    assert dup["status"] == "error" and dup["target"] is None

    assert role_router.main(["review"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "unavailable"


def test_cli_failed_write_is_error_not_reserved(tmp_path, monkeypatch, capsys):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(role_router, "datetime", Clock)
    monkeypatch.setattr(role_router, "CACHE", tmp_path)
    monkeypatch.setattr(role_router, "LEDGER", tmp_path / "jobs.json")
    monkeypatch.setattr(role_router, "POLICY", tmp_path / "cfg.json")
    _fake(tmp_path, used=90)
    (tmp_path / "cfg.json").write_text(json.dumps(_policy()))

    def _boom(*args, **kwargs):
        raise OSError("simulated write failure")

    monkeypatch.setattr(role_router.os, "replace", _boom)
    assert role_router.main(["review", "--reserve", "job"]) == 1
    out = capsys.readouterr().out
    answer = json.loads(out)
    assert answer["status"] == "error" and answer["target"] is None
    assert "reserved" not in out
    assert not (tmp_path / "jobs.json").exists()
