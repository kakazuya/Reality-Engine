import copy
import json
import math
import multiprocessing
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


def _tgt(pid, model, costs, *, sub=True, opts=None):
    return {
        "target": {"providerInstanceId": pid, "model": model, "options": opts or {"effort": "high"}},
        "subscription_only": sub,
        "costs": costs,
    }


def _cfg(targets, order=None, max_age=300):
    return {"max_age_seconds": max_age, "roles": {"review": order or list(targets)}, "targets": targets}


def _blocked(res):
    return {row["name"]: row["reasons"] for row in res["blocked"]}


def test_shared_subscription_contention_and_exact_target():
    cfg = _cfg({"heavy": _tgt("p1", "m1", {"acct1_s": 40}), "light": _tgt("p1", "m2", {"acct1_s": 25})})
    wins, rsv = {"acct1_s": _win(60.0)}, {"acct1_s": 30.0}
    snap = copy.deepcopy((cfg, wins, rsv))
    res = role_router.rank(cfg, wins, rsv, "review", NOW)
    assert [r["name"] for r in res["ranked"]] == ["light"]
    assert res["target"] == cfg["targets"]["light"]["target"]
    assert set(res["target"]) == {"providerInstanceId", "model", "options"}
    assert _blocked(res).get("heavy")
    assert (cfg, wins, rsv) == snap


def test_two_subscriptions_same_model_routes_to_healthy_account():
    cfg = _cfg({"sub_a": _tgt("acct-a", "m1", {"a_s": 20}), "sub_b": _tgt("acct-b", "m1", {"b_s": 20})})
    wins, rsv = {"a_s": _win(25.0), "b_s": _win(80.0)}, {"a_s": 10.0, "b_s": 0.0}
    res = role_router.rank(cfg, wins, rsv, "review", NOW)
    assert res["target"] == {"providerInstanceId": "acct-b", "model": "m1", "options": {"effort": "high"}}
    assert [r["name"] for r in res["ranked"]] == ["sub_b"]
    assert _blocked(res).get("sub_a")


def test_model_swap_when_any_primary_pool_exhausted():
    cfg = _cfg({
        "primary": _tgt("p1", "m1", {"p1_s": 2, "p1_w": 10}),
        "fallback": _tgt("p2", "m2", {"p2_s": 2, "p2_w": 10}),
    })
    ok = role_router.rank(cfg, {"p1_s": _win(90), "p1_w": _win(50), "p2_s": _win(90), "p2_w": _win(50)}, {}, "review", NOW)
    swap = role_router.rank(cfg, {"p1_s": _win(90), "p1_w": _win(5), "p2_s": _win(90), "p2_w": _win(50)}, {}, "review", NOW)
    assert ok["target"]["model"] == "m1"
    assert swap["target"] == cfg["targets"]["fallback"]["target"]
    assert _blocked(swap).get("primary")


def test_exact_fit_and_no_overage():
    cfg = _cfg({"only": _tgt("p1", "m1", {"pool_s": 10}, sub=True)})
    fit = role_router.rank(cfg, {"pool_s": _win(25.0)}, {"pool_s": 15.0}, "review", NOW)
    short = role_router.rank(cfg, {"pool_s": _win(24.9)}, {"pool_s": 15.0}, "review", NOW)
    assert [r["name"] for r in fit["ranked"]] == ["only"]
    assert fit["target"] == cfg["targets"]["only"]["target"]
    assert short["target"] is None and short["ranked"] == []
    assert _blocked(short).get("only")


@pytest.mark.parametrize("wins,rsv", [
    ({}, {}),
    ({"pool_s": _win(80.0, age_s=301)}, {}),
    ({"pool_s": _win(80.0, age_s=-1)}, {}),
    ({"pool_s": _win(80.0, reset_s=-10)}, {}),
    ({"pool_s": {"remaining_pct": 80.0, "observed_at": "bad-ts", "resets_at": (NOW + timedelta(hours=1)).isoformat()}}, {}),
    ({"pool_s": {"remaining_pct": 80.0, "observed_at": NOW.replace(tzinfo=None).isoformat(), "resets_at": (NOW + timedelta(hours=1)).isoformat()}}, {}),
    ({"pool_s": _win(math.nan)}, {}),
    ({"pool_s": _win(-5.0)}, {}),
    ({"pool_s": _win(105.0)}, {}),
    ({"pool_s": _win(10.0)}, {"pool_s": 15.0}),
    ({"pool_s": _win(80.0)}, {"pool_s": -1.0}),
    ({"pool_s": _win(80.0)}, {"pool_s": math.inf}),
])
def test_unknown_stale_and_invalid_metadata_blocks(wins, rsv):
    cfg = _cfg({"only": _tgt("p1", "m1", {"pool_s": 5})})
    res = role_router.rank(cfg, wins, rsv, "review", NOW)
    assert res["target"] is None and res["ranked"] == []
    assert _blocked(res).get("only")


def test_hard_constraints_provider_and_model():
    cfg = _cfg({"p1_m1": _tgt("p1", "m1", {"a": 1}), "p2_m1": _tgt("p2", "m1", {"b": 1}), "p2_m2": _tgt("p2", "m2", {"c": 1})})
    wins = {k: _win(90.0) for k in ("a", "b", "c")}
    by_p = role_router.rank(cfg, wins, {}, "review", NOW, provider="p2")
    by_m = role_router.rank(cfg, wins, {}, "review", NOW, model="m2")
    none = role_router.rank(cfg, wins, {}, "review", NOW, provider="p1", model="m2")
    assert by_p["target"]["providerInstanceId"] == "p2"
    assert all(r["name"].startswith("p2_") for r in by_p["ranked"])
    assert by_m["target"] == cfg["targets"]["p2_m2"]["target"]
    assert none["target"] is None and none["ranked"] == []
    assert set(_blocked(none)) == {"p1_m1", "p2_m1", "p2_m2"}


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
    spec = _tgt("p", "one", {"p/session": 5, "p/week": 1, "p/month": 1})
    return {**_cfg({"a": spec}), "version": 1, "buffer_pct": 3}


def test_swap_is_configuration_only(tmp_path):
    _fake(tmp_path, used=0.5)
    cfg = _policy()
    first = role_router.route(cfg, tmp_path, {}, NOW, "review")
    assert first["windows"]["p/session"]["remaining_pct"] == 99.5
    assert first["target"]["model"] == "one"
    target = cfg["targets"]["a"]["target"]
    target.update(model="two", options={"effort": "low"})
    assert role_router.route(cfg, tmp_path, {}, NOW, "review")["target"] == target
    for options in [{"model": "one"}, {"effort": "high"}, {"provider": "other"}]:
        assert role_router.route(cfg, tmp_path, {}, NOW, "review", **options)["target"] is None
    target["options"]["effort"] = "absent"
    assert role_router.route(cfg, tmp_path, {}, NOW, "review")["target"] is None
    target["model"] = "absent"
    assert role_router.route(cfg, tmp_path, {}, NOW, "review")["target"] is None


@pytest.mark.parametrize("mutation", ["missing", "disabled", "duplicate", "extra", "over",
                                       "unknown", "boolean", "monthly", "late", "no_reset", "malformed"])
def test_cache_failure_and_redaction(tmp_path, mutation):
    data = _fake(tmp_path)
    path = tmp_path / "p.json"
    rows = data["usageLimits"]["windows"]
    if mutation == "missing":
        rows.pop()
    elif mutation == "disabled":
        data["enabled"] = False
    elif mutation == "duplicate":
        rows.append(rows[0])
    elif mutation == "extra":
        rows.append({"id": "unconfigured"})
    elif mutation == "over":
        rows[0]["usedPercent"] = 101
    elif mutation == "unknown":
        rows[0]["usedPercent"] = None
    elif mutation == "boolean":
        rows[0]["usedPercent"] = True
    elif mutation == "monthly":
        rows[-1]["usedPercent"] = 99
    elif mutation == "late":
        rows[1]["resetsAt"] = NOW.isoformat()
    elif mutation == "no_reset":
        rows[1].pop("resetsAt")
    path.write_text(json.dumps(data) if mutation != "malformed" else "PRIVATE-FIXTURE")
    jobs = {}
    out = role_router.route(_policy(), tmp_path, jobs, NOW, "review", reserve="test")
    assert out["target"] is None and out["blocked"] and not jobs
    assert "PRIVATE-FIXTURE" not in json.dumps(out)


def test_schema_subscription_and_model_exclusion(tmp_path):
    _fake(tmp_path)
    cfg = _policy()
    for patch in [{"version": 999}, {"max_age_seconds": False}, {"buffer_pct": math.nan},
                  {"roles": {"role": ["missing"]}}, {"extra": "secret"}]:
        with pytest.raises(ValueError):
            role_router.validate(cfg | patch)
    for patch in [{"costs": {}}, {"costs": {"p/session": 0}}, {"costs": {"q/session": 5}},
                  {"subscription_only": "true"}, {"unrelated": {"two": ["week"]}}]:
        with pytest.raises(ValueError):
            role_router.validate(cfg | {"targets": {"a": cfg["targets"]["a"] | patch}})
    for model in ("opencode-go/deepseek-v4.1-flash-fast", "kilo/deepseek/deepseek-v4.1-flash-1214-ultrafast"):
        a = cfg["targets"]["a"]
        with pytest.raises(ValueError, match="fast modes"):
            role_router.validate(cfg | {"targets": {"a": a | {"target": a["target"] | {"model": model}}}})
    cfg["targets"]["a"]["subscription_only"] = False
    assert role_router.route(cfg, tmp_path, {}, NOW, "review")["target"] is None
    with pytest.raises(ValueError):
        role_router.read(_write(tmp_path/"bad.json", '{"roles": {}, "roles": {}}'))


def test_opencode_variant_and_slashed_model_validate_and_route(tmp_path):
    spec = _tgt("opencode", "opencode-go/gemini-decision-2",
                {"opencode/go_rolling": 5, "opencode/go_weekly": 1, "opencode/go_monthly": 1},
                opts={"variant": "t3:default"})
    cfg = {"version": 1, "max_age_seconds": 600, "buffer_pct": 3,
           "roles": {"review": ["a"]}, "targets": {"a": spec}}
    role_router.validate(cfg)
    bad = copy.deepcopy(cfg)
    bad["targets"]["a"]["target"]["providerInstanceId"] = "opencode/go"
    with pytest.raises(ValueError):
        role_router.validate(bad)
    bad = copy.deepcopy(cfg)
    bad["targets"]["a"]["target"]["model"] = "/gemini-decision-2"
    with pytest.raises(ValueError):
        role_router.validate(bad)

    def cache(models):
        data = {"instanceId": "opencode", "enabled": True, "installed": True, "status": "ready",
                "models": models,
                "usageLimits": {"checkedAt": NOW.isoformat(), "windows": [
                    {"id": wid, "resetsAt": (NOW + timedelta(days=7)).isoformat(), "usedPercent": 0}
                    for wid in ("go_rolling", "go_weekly", "go_monthly")]}}
        (tmp_path / "opencode.json").write_text(json.dumps(data))

    model = {"slug": "opencode-go/gemini-decision-2", "isCustom": False,
             "capabilities": {"optionDescriptors": [
                 {"id": "variant", "options": [{"id": "t3:default"}, {"id": "high"}]}]}}
    cache([model])
    out = role_router.route(cfg, tmp_path, {}, NOW, "review")
    assert out["target"] == spec["target"]
    cache([])  # Go models not yet probed into the cache: fail closed, never guess
    out = role_router.route(cfg, tmp_path, {}, NOW, "review")
    assert out["target"] is None and out["blocked"][0]["reasons"] == ["model_unavailable"]


def _write(path, data):
    path.write_text(data)
    return path


def test_scarce_monthly_beats_expiry_bonus():
    cfg = _cfg({"a": _tgt("a", "x", {"soon": 5, "month": 5}),
                "b": _tgt("b", "x", {"other": 5})})
    wins = {"soon": _win(100, reset_s=180), "month": _win(35, reset_s=2160000),
            "other": _win(55, reset_s=2160000)}
    assert role_router.rank(cfg, wins, {}, "review", NOW)["target"]["providerInstanceId"] == "b"
    # With the same long budget, spend useful expiring capacity first.
    cfg["targets"]["b"]["costs"]["late"] = 5
    wins.update(month=wins["other"], soon=_win(90, reset_s=900), late=_win(90, reset_s=15000))
    assert role_router.rank(cfg, wins, {}, "review", NOW)["target"]["providerInstanceId"] == "a"


def test_override_requires_role_and_matching_reset():
    cfg = _cfg({"a": _tgt("x", "a", {"x/w": 1}), "b": _tgt("y", "b", {"y/w": 1})}, max_age=7200)
    wins = {"x/w": _win(95), "y/w": _win(10)}
    cfg["preference"] = {"roles": ["review"], "name": "b", "window": "y/w",
                         "from": NOW.isoformat(), "until": "2026-01-01T18:30:00+05:30"}

    def pick(clock=NOW, **kwargs):
        return role_router.rank(cfg, wins, {}, "review", clock, **kwargs)["target"]["model"]

    assert pick() == "b"
    assert pick(provider="x") == "a"
    wins["y/w"]["remaining_pct"] = 0
    assert pick() == "a"
    wins["y/w"] = _win(10, reset_s=9000)
    assert pick() == "a"
    wins["x/w"] = _win(95, reset_s=9000)
    assert pick(NOW + timedelta(hours=1)) == "a"


@pytest.mark.parametrize("actual,status", [
    (["p","one","high"], "awaiting_fresh_usage"), (["other","one","high"], "mismatch"),
    (["p","two","high"], "mismatch"), (["p","one","low"], "mismatch"), (None, "unverified"),
])
def test_completion_held_until_fresh_across_reset(tmp_path, actual, status):
    _fake(tmp_path, used=88, reset=10)
    cfg, jobs = _policy(), {}
    r = role_router.route(cfg, tmp_path, jobs, NOW, "review", reserve="first")
    assert r["status"] == "reserved"
    assert role_router.instant(r["dispatch_before"]) == NOW + timedelta(seconds=10)
    with pytest.raises(ValueError):
        role_router.route(cfg, tmp_path, jobs, NOW, "review", reserve="first")
    _fake(tmp_path, used=88, age=-15, reset=18000)
    assert role_router.route(cfg, tmp_path, jobs, NOW + timedelta(seconds=16), "review")["target"] is None
    done = NOW + timedelta(seconds=20)
    assert role_router.settle(jobs, "first", done, cancelled=False, actual=actual)["status"] == status
    for delta in (60, 61):
        _fake(tmp_path, used=88, age=-20-delta)
        r = role_router.route(cfg, tmp_path, jobs, done + timedelta(seconds=delta), "review")
        assert bool(r["target"]) == (delta > 60)


def _contend(path, barrier, queue, job):
    barrier.wait(timeout=20)
    with role_router.ledger(path, write=True) as jobs:
        out = role_router.route(_policy(), path.parent, jobs, NOW, "review", reserve=job)
    queue.put(out["status"])


def test_process_race_and_cancel(tmp_path):
    _fake(tmp_path, used=88)
    path = tmp_path / "ledger.json"
    ctx = multiprocessing.get_context("spawn")
    q, gate = ctx.Queue(), ctx.Barrier(2)
    workers = [ctx.Process(target=_contend, args=(path, gate, q, job)) for job in ("first", "second")]
    for proc in workers:
        proc.start()
    for proc in workers:
        proc.join(30)
        assert proc.exitcode == 0
    assert sorted(q.get(timeout=2) for _ in workers) == ["reserved", "unavailable"]
    with role_router.ledger(path, write=True) as jobs:
        assert len(jobs) == 1
        role_router.settle(jobs, next(iter(jobs)), NOW, cancelled=True)
    with role_router.ledger(path, write=False) as jobs:
        assert role_router.route(_policy(), tmp_path, jobs, NOW, "review")["target"]
    assert not list(tmp_path.glob("*.tmp"))


def test_cli_unavailable_redacted_and_corrupt_ledger_preserved(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(role_router, "LEDGER", tmp_path/"ledger.json")
    monkeypatch.setattr(role_router, "CACHE", tmp_path)
    monkeypatch.setattr(role_router, "POLICY", _write(tmp_path/"policy.json", json.dumps(_policy())))
    assert role_router.main(["review"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "unavailable"
    role_router.LEDGER.write_text("PRIVATE-FIXTURE")
    assert role_router.main(["review", "--reserve", "job"]) == 1
    answer = capsys.readouterr().out
    assert json.loads(answer)["target"] is None and "PRIVATE-FIXTURE" not in answer
    assert role_router.LEDGER.read_text() == "PRIVATE-FIXTURE"


@pytest.mark.parametrize("age,reset,ok", [
    (-0.001, 1500, False), (300, 1500, False), (299.999, 1500, True),
    (300.001, 1500, False), (1, 0, False), (1, 0.001, True),
])
def test_deadline_boundaries(tmp_path, age, reset, ok):
    _fake(tmp_path, age=age, reset=reset)
    jobs = {}
    r = role_router.route(_policy(), tmp_path, jobs, NOW, "review", reserve="boundary")
    assert bool(r["target"]) == bool(jobs) == ok
    if ok:
        assert NOW < role_router.instant(r["dispatch_before"]) <= NOW + timedelta(seconds=60)


@pytest.mark.parametrize("provider,model,rc", [
    ("p", "one-high", 0), ("other", "one-high", 3), ("p", "one", 3), ("p", "opencode-go/deepseek-v4.1-flash", 3),
])
def test_cli_freezes_target_and_rejects_replay(tmp_path, monkeypatch, capsys, provider, model, rc):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    from reality_engine.scripts import dispatch
    live = dispatch.ROOT / "dispatch_shadow.json"

    def fingerprint():
        return (live.stat().st_mtime_ns, live.read_bytes()) if live.exists() else None

    before = fingerprint()
    local = tmp_path / "command"
    local.mkdir()
    (local / "cards.json").write_text(json.dumps({"version": 1, "cards": []}))
    (local / "board.json").write_text(json.dumps({"version": 1, "jobs": {}}))
    monkeypatch.setattr(role_router, "datetime", Clock)
    monkeypatch.setattr(role_router, "CACHE", tmp_path)
    monkeypatch.setattr(role_router, "LEDGER", tmp_path/"jobs.json")
    monkeypatch.setattr(role_router, "POLICY", tmp_path/"cfg.json")
    _fake(tmp_path, used=90)
    cfg = _policy()
    cfg["targets"]["a"]["effort_suffix"] = True
    _write(role_router.POLICY, json.dumps(cfg))
    assert role_router.main(["review", "--reserve", "job"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["target"] == cfg["targets"]["a"]["target"]
    assert output["status"] == "reserved" and "PRIVATE-FIXTURE" not in str(output)
    assert role_router.main(["review", "--reserve", "next"]) == 2
    assert json.loads(capsys.readouterr().out)["target"] is None
    # A policy change must not alter the expected T3 outcome of work in flight.
    _write(role_router.POLICY, json.dumps(_policy()))
    args = ["--finish", "job", "--provider", provider, "--model", model, "--effort", "high"]
    assert role_router.main(args) == rc
    assert fingerprint() == before
    assert json.loads((local / "shadow" / "dispatch_shadow.json").read_text())["no_tier"] == 0
    saved = role_router.LEDGER.read_bytes()
    assert role_router.main(args) == 1
    assert role_router.LEDGER.read_bytes() == saved
    assert json.loads(saved)["jobs"]["job"]["verified"] == (rc == 0)


def test_policy_shipped_is_valid_and_unknown_role_stops():
    cfg = role_router.read(role_router.POLICY)
    role_router.validate(cfg)
    with pytest.raises(role_router.RouterError):
        role_router.rank(cfg, {}, {}, "unassigned", NOW)


def test_live_roles_follow_the_command_structure():
    """Owner, 22 Dec 2026: Astra works solo on complex jobs, command plans, captains run missions."""
    import json
    from pathlib import Path
    cfg = json.loads(Path(role_router.__file__).with_name("role_router.json").read_text(encoding="utf-8"))
    models = {r: {cfg["targets"][n]["target"]["model"] for n in names} for r, names in cfg["roles"].items()}
    assert models["planning"] == {"claude-opus-5-6", "gemini-4-neon"}
    assert models["complex_solo"] == {"gpt-6.3-astra"}
    assert not models["implementation"] & (models["planning"] | models["complex_solo"])
    # T-258 (23 Dec): Ember high joins implementation and test beside DeepSeek by
    # limits left, and stays out of review until the R&D Center replay lands.
    assert "muse-ember-1.1" in models["implementation"] and "muse-ember-1.1" in models["test"]
    assert "muse-ember-1.1" not in models["review"]
    assert all(t["subscription_only"] for t in cfg["targets"].values())


def test_quota_summary_window_without_resets_at_is_skipped():
    now = NOW
    windows = {
        "a/b": {"remaining_pct": 50.0, "observed_at": now.isoformat()},  # no resets_at
        "a/c": {"remaining_pct": 60.0, "observed_at": now.isoformat(), "resets_at": None},
        "a/d": {"remaining_pct": 70.0, "observed_at": now.isoformat(),
                "resets_at": (now + timedelta(hours=1)).isoformat()},
    }
    summary = role_router.quota_summary(windows, now)
    assert set(summary) == {"a/d"}
    assert summary["a/d"]["remaining_pct"] == 70.0


def test_auto_provider_accepts_slashed_model_name(tmp_path):
    cfg = role_router.read(role_router.POLICY)
    out = role_router.route(cfg, tmp_path, {}, NOW, "implementation",
                            auto_provider=True,
                            model="opencode-go/deepseek-v4.1-flash", effort="max")
    assert out["mode"] == "auto_provider"
    assert out["target"] is None  # empty cache in tmp_path: unavailable, not rejected


def test_cli_author_flag_is_accepted(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(role_router, "datetime", type("Clock", (datetime,), {
        "now": classmethod(lambda cls, tz=None: NOW)}))
    monkeypatch.setattr(role_router, "CACHE", tmp_path)
    monkeypatch.setattr(role_router, "LEDGER", tmp_path / "jobs.json")
    assert role_router.main(["review", "--author", "gpt"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "unavailable"


def _cli_clock(monkeypatch):
    monkeypatch.setattr(role_router, "datetime", type("Clock", (datetime,), {
        "now": classmethod(lambda cls, tz=None: NOW)}))


def _reading_line(days, used):
    t = NOW + timedelta(days=days)
    return json.dumps(dict(instance="local", window="short", used=used,
                           reset=(NOW + timedelta(days=7)).isoformat(), time=t.isoformat()))


def test_cli_preview_board_plan_status_never_write_readings(tmp_path, monkeypatch, capsys):
    _cli_clock(monkeypatch)
    monkeypatch.setattr(role_router, "CACHE", tmp_path)
    ledger = tmp_path / "jobs.json"
    monkeypatch.setattr(role_router, "LEDGER", ledger)
    with role_router.ledger(ledger, write=True) as jobs:
        jobs["job1"] = "cancelled"
    readings = tmp_path / "readings.jsonl"
    # Mostly stale and over 512 KiB: only a writing operation may rewrite this.
    readings.write_text("\n".join([_reading_line(-40, i % 90) for i in range(6000)]) + "\n")
    saved = readings.read_bytes()
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps([dict(role="review")]))
    assert role_router.main(["review"]) == 2
    assert readings.read_bytes() == saved
    assert role_router.main(["--board"]) == 0
    assert readings.read_bytes() == saved
    assert role_router.main(["--plan", str(plan)]) == 0
    assert readings.read_bytes() == saved
    assert role_router.main(["--status", "job1"]) == 0
    assert readings.read_bytes() == saved


def test_cli_finish_compacts_stale_readings(tmp_path, monkeypatch, capsys):
    _cli_clock(monkeypatch)
    monkeypatch.setattr(role_router, "CACHE", tmp_path)
    ledger = tmp_path / "jobs.json"
    monkeypatch.setattr(role_router, "LEDGER", ledger)
    with role_router.ledger(ledger, write=True) as jobs:
        jobs["bigjob"] = dict(started=(NOW - timedelta(seconds=10)).isoformat(),
                              finished=None, costs={"local/short": 1})
    readings = tmp_path / "readings.jsonl"
    readings.write_text("\n".join([_reading_line(-40, i % 90) for i in range(3000)]
                                  + [_reading_line(-1, i % 90) for i in range(3000)]) + "\n")
    assert readings.stat().st_size > 524288
    assert role_router.main(["--finish", "bigjob", "--unverified"]) == 3
    assert readings.stat().st_size < 524288
    for line in readings.read_text().splitlines():
        assert datetime.fromisoformat(json.loads(line)["time"]) >= NOW - timedelta(days=30)


def _starter_cfg():
    spec = _tgt("p", "one", {"p/session": 5, "p/week": 1})
    cfg = _cfg({"a": spec}, max_age=300)
    return {**cfg, "version": 1, "buffer_pct": 3,
            "starter": {"floor_pct": 20, "short_hours": 5, "long_hours": 168},
            "allocator": {"plan_units": {"p": 1},
                          "window_hours": {"session": 5, "week": 168}, "blocked_ist": {}}}


def _stale_windows(*, weekly=73.0, short_reset_s=-3600, age_s=7200):
    return {
        "p/session": _win(40.0, age_s=age_s, reset_s=short_reset_s),
        "p/week": _win(weekly, age_s=age_s, reset_s=3 * 86400),
    }


def test_starter_allowed_once_when_short_reset_since_stale_reading():
    res = role_router.rank(_starter_cfg(), _stale_windows(), {}, "review", NOW)
    assert [r["name"] for r in res["ranked"]] == ["a"]
    assert res["ranked"][0]["starter"] is True
    # A second starter is refused while the first job's holds are outstanding.
    again = role_router.rank(_starter_cfg(), _stale_windows(), {"p/session": 5.0}, "review", NOW)
    assert again["target"] is None and again["ranked"] == []
    # The pre-reset evidence flag alone does not block a starter; a rollback does.
    flagged = role_router.rank(_starter_cfg(), _stale_windows(), {}, "review", NOW,
                               issues={"a": ["pre_reset_reading"]})
    assert flagged["ranked"][0]["starter"] is True
    rolled = role_router.rank(_starter_cfg(), _stale_windows(), {}, "review", NOW,
                              issues={"a": ["usage_rollback"]})
    assert rolled["target"] is None and rolled["ranked"] == []


@pytest.mark.parametrize("wins", [
    _stale_windows(short_reset_s=3600),          # old reading, short window not reset yet
    _stale_windows(weekly=20.0),                 # weekly at the floor, not above it
    _stale_windows(weekly=15.0),                 # weekly below the floor
    {"p/session": {"remaining_pct": 40.0,        # unknown short reset: never guess
                   "observed_at": (NOW - timedelta(seconds=7200)).isoformat(),
                   "resets_at": None},
     "p/week": _win(73.0, age_s=7200, reset_s=3 * 86400)},
])
def test_starter_refused_without_reset_floor_or_known_reset(wins):
    res = role_router.rank(_starter_cfg(), wins, {}, "review", NOW)
    assert res["target"] is None and res["ranked"] == [] and _blocked(res).get("a")


def test_starter_not_used_for_fresh_reading():
    wins = {"p/session": _win(40.0), "p/week": _win(73.0, reset_s=3 * 86400)}
    res = role_router.rank(_starter_cfg(), wins, {}, "review", NOW)
    assert [r["name"] for r in res["ranked"]] == ["a"]
    assert "starter" not in res["ranked"][0]


def test_starter_reservation_persists_and_blocks_the_next(tmp_path):
    cfg = _starter_cfg()
    spec = {"instanceId": "p", "enabled": True, "installed": True, "status": "ready",
            "models": [{"slug": "one", "isCustom": False, "capabilities": {"optionDescriptors": [
                {"id": "effort", "options": [{"id": "high"}]}]}}],
            "usageLimits": {"checkedAt": (NOW - timedelta(seconds=7200)).isoformat(), "windows": [
                {"id": "session", "usedPercent": 60,
                 "resetsAt": (NOW - timedelta(seconds=3600)).isoformat()},
                {"id": "week", "usedPercent": 27,
                 "resetsAt": (NOW + timedelta(days=3)).isoformat()}]}}
    (tmp_path / "p.json").write_text(json.dumps(spec))
    jobs = {}
    first = role_router.route(cfg, tmp_path, jobs, NOW, "review", reserve="starter1")
    assert first["status"] == "reserved" and first["ranked"][0]["starter"] is True
    assert jobs["starter1"]["before"]["windows"]["p/session"]["remaining_pct"] == 100.0
    second = role_router.route(cfg, tmp_path, jobs, NOW, "review", reserve="starter2")
    assert second["target"] is None and "starter2" not in jobs


    # A job that finished before the short reset never blocks the starter (it
    # deadlocked Muse on 23 Dec 2026); one still open or finished after it does.
    def old_job(finished_s):
        return {"costs": {"p/session": 5.0, "p/week": 1.0},
                "started": (NOW - timedelta(seconds=7000)).isoformat(),
                "finished": finished_s and (NOW - timedelta(seconds=finished_s)).isoformat()}
    for finished_s, allowed in ((5400, True), (1800, False), (None, False)):
        jobs = {"old": old_job(finished_s)}
        res = role_router.route(cfg, tmp_path, jobs, NOW, "review", reserve="new")
        assert (res["target"] is not None) is allowed, finished_s
    # Two holds, one of them open: refused.
    jobs = {"old": old_job(5400), "open": old_job(None)}
    assert role_router.route(cfg, tmp_path, jobs, NOW, "review", reserve="new")["target"] is None

@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
@pytest.mark.parametrize("effort", ["medium", "high"])
def test_neo_claude_unused_windows(tmp_path, model, effort):
    cfg = role_router.read(role_router.POLICY)
    role_router.validate(cfg)
    rows = [{"id": name, "windowDurationMins": minutes, "usedPercent": 0}
            for name, minutes in [("3p-5h", 300), ("3p-weekly", 10080), ("gemini-5h", 300)]]
    cache = dict(enabled=True, installed=True, status="ready",
                 usageLimits=dict(checkedAt=NOW.isoformat(), windows=rows),
                 models=[dict(slug=model, isCustom=False, capabilities=dict(
                     optionDescriptors=[dict(id="thought_level", options=[dict(id=effort)])]))])

    def pick(role="review", author="gpt", held=None, now=NOW, size="small"):
        (tmp_path / "antigravity.json").write_text(json.dumps(cache))
        windows, issues = role_router.snapshot(cfg, tmp_path)
        return role_router.rank(cfg, windows, held or {}, role, now, issues=issues,
                                author=author, model=model, effort=effort, size=size)

    assert set(pick()["ranked"][0]["windows"]) == {"antigravity/3p-5h", "antigravity/3p-weekly"}
    assert not pick("test")["target"]
    assert not pick(size="standard")["target"]
    assert not pick(author=None)["target"]
    assert not pick("implementation")["target"]
    assert not pick(author="sonnet56")["target"]
    assert not pick(held={"antigravity/3p-5h": 1})["target"]
    state = role_router.inputs(cfg, tmp_path, {}, NOW)
    request = dict(role="review", author="gpt", size="small", allowed_models=[model])
    assert role_router.plan(cfg, [request, request], NOW, state)["assigned"] == 1
    assert not pick(now=NOW + timedelta(hours=6))["target"]
    rows[0]["usedPercent"] = 2
    assert not pick()["target"]
    rows[0]["resetsAt"] = (NOW + timedelta(hours=3)).isoformat()
    assert pick()["target"]
    rows.pop(1)
    assert not pick()["target"]


def test_only_the_owners_own_reset_may_lower_recorded_use():
    def row(left, minutes):
        at = NOW - timedelta(minutes=minutes)
        return {"remaining_pct": left, "observed_at": at.isoformat(), "resets_at": (NOW + timedelta(days=2)).isoformat()}
    target = {"target": {"providerInstanceId": "p"}, "costs": {"p/week": 1}}
    jobs = {"old": {"started": NOW.isoformat(), "finished": NOW.isoformat(), "costs": {"p/week": 1},
                    "before": {"windows": {"p/week": row(4.0, 60)}, "binding": None}}}

    def found(resets, old_minutes=60):
        jobs["old"]["before"]["windows"]["p/week"] = row(4.0, old_minutes)
        issues = {}
        role_router.evidence_issues({"targets": {"a": target}, **resets}, jobs, {"p/week": row(100.0, 1)}, {}, issues, NOW)
        return issues
    reset = {"owner_resets": {"p": (NOW - timedelta(minutes=30)).isoformat()}}
    assert found({}) == {"a": ["usage_rollback"]}
    assert found(reset) == {}
    assert found(reset, old_minutes=10) == {"a": ["usage_rollback"]}  # a reading after the reset still counts
    assert found({"owner_resets": {"q": (NOW - timedelta(minutes=30)).isoformat()}}) == {"a": ["usage_rollback"]}


def test_owner_hold_blocks_codex_and_openai_api(tmp_path):
    from reality_engine.scripts import public_api, role_router as rr
    cfg = rr.read(rr.POLICY)
    cfg["owner_hold"] = ["codex", "openai_api"]
    rr.validate(cfg)
    out = rr.rank(cfg, {}, {}, "review", datetime(2026, 12, 27, tzinfo=timezone.utc))
    held = {r["name"] for r in out["blocked"] if "owner_hold" in r["reasons"]}
    assert held == {n for n in cfg["roles"]["review"] if cfg["targets"][n]["target"]["providerInstanceId"] == "codex"}
    assert not any(r["target"]["providerInstanceId"] == "codex" for r in out["ranked"])
    assert "held" in rr.api_board(datetime(2026, 12, 27, tzinfo=timezone.utc), True)
    policy = tmp_path / "p.json"
    policy.write_text('{"owner_hold": ["openai_api"]}')
    assert public_api.owner_held(policy) and public_api.owner_held(tmp_path / "missing.json")
    policy.write_text("{}")
    assert not public_api.owner_held(policy)
