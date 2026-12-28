"""Safety gates for the shadow planner. No production state."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from reality_engine.scripts import dispatch as d

NOW = datetime.fromisoformat("2026-12-23T09:00:00+00:00")


def card(**extra):
    return {
        "id": "job1",
        "attempt": 1,
        "revision": 1,
        "area": "tools",
        "role": "review",
        "author": "claude",
        "owner": "captain",
        "allowed_models": ["astra"],
        "status": "ready",
        "tier": 4,
        "damage": "medium",
        "machine": "PC",
        "priority": 2,
        "deadline": (NOW + timedelta(hours=1)).isoformat(),
        "privacy": "project",
        "depends_on": [],
    } | extra


def snapshot(age=0, ttl=600):
    w = {
        "codex/primary": {
            "remaining_pct": 88,
            "observed_at": (NOW - timedelta(seconds=age)).isoformat(),
            "resets_at": (NOW + timedelta(seconds=ttl)).isoformat(),
        }
    }
    return w, {}, {}, {}, {}, {}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    for f, jobs in [("board.json", {"tools": {"status": "open"}}), ("jobs.json", {})]:
        (tmp_path / f).write_text(json.dumps({"version": 1, "jobs": jobs}))
    (tmp_path / "cards.json").write_text(json.dumps({"version": 1, "cards": [card()]}))
    monkeypatch.setattr(d.rr, "inputs", lambda *a, **kw: snapshot())
    return tmp_path


def run(folder, online=True):
    return d.run(folder, folder / "jobs.json", NOW, pc_online=online, live_state=True)


def log(folder):
    return list(
        json.loads((folder / "dispatch_shadow.json").read_text())["entries"].values()
    )


def test_two_dispatchers_one_decision_no_mutation(folder):
    before = {p: p.read_bytes() for p in folder.glob("*.json")}
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, [folder, folder]))
    (row,) = log(folder)
    assert row["choice"] == "astra" and row["actual"] is None
    assert all(p.read_bytes() == content for p, content in before.items())


def test_lost_start_holds_and_late_actual_does_not_rescore(folder):
    run(folder)
    job = {"started": NOW.isoformat(), "finished": None, "before": {"alias": "astra"}}
    (folder / "jobs.json").write_text(json.dumps({"version": 1, "jobs": {"job1": job}}))
    run(folder)
    (row,) = log(folder)
    assert row["actual"] == "astra" and row["observed"] == "reconcile_held"
    assert row["choice"] == "astra"
    (folder / "cards.json").write_text(
        json.dumps({"version": 1, "cards": [card(revision=2)]})
    )
    run(folder)
    assert log(folder)[-1]["choice"] is None


@pytest.mark.parametrize(
    "age,ttl,reason", [(0, -1, "reset_needs_refresh"), (5000, 600, "stale")]
)
def test_bad_meter(folder, monkeypatch, age, ttl, reason):
    monkeypatch.setattr(d.rr, "inputs", lambda *a, **k: snapshot(age, ttl))
    run(folder)
    (row,) = log(folder)
    assert row["choice"] is None and reason in row["reason"]


def test_family_conflict(folder):
    (folder / "cards.json").write_text(
        json.dumps({"version": 1, "cards": [card(author="gpt")]})
    )
    run(folder)
    (row,) = log(folder)
    assert row["choice"] is None and "author_family" in row["reason"]


def test_pc_cut_off(folder):
    run(folder, False)
    (row,) = log(folder)
    assert row["choice"] is None and row["reason"] == "pc_offline"


def test_tick_and_finish_share_planner(folder, monkeypatch):
    from reality_engine.scripts import command_wake as wake

    seen = []
    monkeypatch.setattr(
        d, "notify", lambda **kw: seen.append(kw.get("pc_online", True))
    )
    monkeypatch.setattr(
        wake, "real_present", lambda: {"present": [], "machines": ["MSI", "HP"]}
    )
    monkeypatch.setattr(wake, "DEFAULT_ROOT", folder / "wake")
    wake.run_once(
        root=folder / "wake",
        quota_fn=lambda: None,
        sender_fn=lambda *_: False,
        thread_fn=lambda *_: ("running", 0),
    )
    assert seen == [False]
    ledger = folder / "jobs.json"
    job = {"started": "2020-01-01T00:00:00+00:00", "finished": None}
    ledger.write_text(json.dumps({"version": 1, "jobs": {"sample": job}}))
    monkeypatch.setattr(d.rr, "LEDGER", ledger)

    def after_close(**kw):
        assert kw == {"ledger": ledger}
        assert json.loads(ledger.read_text())["jobs"]["sample"]["finished"]
        seen.append(True)

    monkeypatch.setattr(d, "notify", after_close)
    assert d.rr.main(["--finish", "sample", "--unverified"]) == 3
    assert seen == [False, True]


def test_attempt_cannot_escape_an_unknown_start(folder):
    (folder / "jobs.json").write_text(
        json.dumps(
            {
                "version": 1,
                "jobs": {
                    "first": {
                        "started": NOW.isoformat(),
                        "finished": None,
                        "before": {"alias": "astra"},
                    }
                },
            }
        )
    )
    (folder / "cards.json").write_text(
        json.dumps({"version": 1, "cards": [card(ledger_job="first")]})
    )
    run(folder)
    (folder / "cards.json").write_text(
        json.dumps(
            {
                "version": 1,
                "cards": [card(attempt=2, ledger_job="second", previous="astra")],
            }
        )
    )
    run(folder)
    assert log(folder)[-1]["reason"] == "reconcile_start"
    assert log(folder)[-1]["choice"] is None


def test_bad_card_isolated_and_notes_private(folder):
    rows = [card(id="bad", size="impossible"), card(goal="not for the audit file")]
    (folder / "cards.json").write_text(json.dumps({"version": 1, "cards": rows}))
    run(folder)
    assert {x["ledger_job"]: x["choice"] for x in log(folder)} == {
        "bad": None,
        "job1": "astra",
    }
    assert "not for the audit file" not in (folder / "dispatch_shadow.json").read_text()


def test_dependencies_and_blocked_work(folder):
    rows = [
        card(id="a", status="accepted"),
        card(id="b", depends_on=["a"]),
        card(id="c", depends_on=["b"]),
        card(id="d", privacy="personal"),
    ]
    (folder / "cards.json").write_text(json.dumps({"version": 1, "cards": rows}))
    run(folder)
    assert {x["ledger_job"]: x["choice"] for x in log(folder)} == {
        "b": "astra",
        "c": None,
        "d": None,
    }


def test_no_new_attempt_on_revised_frozen_tier(folder):
    run(folder)
    (folder / "cards.json").write_text(
        json.dumps({"version": 1, "cards": [card(revision=2, tier=3)]})
    )
    run(folder)
    assert log(folder)[-1]["reason"] == "goal_changed"


def publish(folder, *cards):
    (folder / "cards.json").write_text(json.dumps({"version": 1, "cards": cards}))


def test_call_time_paths_and_reconsideration(folder, monkeypatch):
    monkeypatch.setattr(d, "ROOT", folder)
    monkeypatch.setattr(d.rr, "LEDGER", folder / "jobs.json")
    d.run(now=NOW, pc_online=False, live_state=True)
    assert log(folder)[0]["reason"] == "pc_offline"
    publish(folder, card(depends_on=["a"]))
    d.run(now=NOW, live_state=True)
    assert log(folder)[0]["reason"] == "dependency"
    publish(folder, card(depends_on=["a"]), card(id="a", status="accepted"))
    d.run(now=NOW, live_state=True)
    assert log(folder)[0]["choice"] == "astra"


@pytest.mark.parametrize("fields,reason", [
    ({"owner": " "}, "missing_owner"), ({"deadline": None}, "missing_deadline"),
    ({"machine": "HP"}, "HP meter unknown"),
    ({"machine": "User2-HP"}, "invalid_machine"),
    ({"machine": "HP laptop"}, "invalid_machine"),
    ({"machine": "PC or HP"}, "invalid_machine"),
    ({"machine": ["HP"]}, "invalid_machine"),
    ({"machine": None}, "invalid_machine"),
    ({"machine": "MSI"}, "ok"),
    ({"not_before": (NOW + timedelta(hours=9)).isoformat()}, "not_before"),
])
def test_refusal(folder, fields, reason):
    publish(folder, card(**fields))
    run(folder)
    if reason == "ok":
        assert log(folder)[0]["choice"] == "astra"
    else:
        assert log(folder)[0]["reason"] == reason
        assert log(folder)[0]["choice"] is None


def test_missing_machine_refused_never_go_meter(folder):
    bad = card()
    bad.pop("machine")
    publish(folder, bad)
    run(folder)
    assert log(folder)[0]["reason"] == "invalid_machine"
    assert log(folder)[0]["choice"] is None


def test_overdue_even_after_choice(folder):
    run(folder)
    d.run(folder, folder / "jobs.json", NOW + timedelta(days=2), live_state=True)
    doc = json.loads((folder / "dispatch_shadow.json").read_text())
    assert doc["overdue_reviews"] == [{"id":"job1", "tier":4, "owner":"captain",
                                      "deadline":card()["deadline"]}]
    assert log(folder)[0]["choice"] == "astra"


def test_refused_parent_across_layers(folder):
    publish(folder, card(parent="p"))
    run(folder, False)
    publish(folder, card(parent="p", revision=2, damage="low"))
    run(folder)
    assert log(folder)[-1]["reason"] == "goal_changed"
    rr = d.rr
    cfg = rr.read(rr.POLICY)
    with rr.ledger(folder / "jobs.json", write=False) as jobs:
        with pytest.raises(ValueError, match="goal changed"):
            rr.route(cfg, folder, jobs, NOW, "review", reserve="child",
                     tier=1, damage="low", goal="p")
        with pytest.raises(ValueError, match="goal changed"):
            rr.plan(cfg, [dict(role="review", tier=4, damage="low", goal="p")],
                    NOW, snapshot(), jobs=jobs)


def test_cancel_and_untiered(folder):
    rr = d.rr
    cfg = rr.read(rr.POLICY)
    with rr.ledger(folder / "jobs.json", write=True) as jobs:
        rr.route(cfg, folder, jobs, NOW, "review", reserve="one",
                 tier=4, damage="high", goal="p")
        rr.settle(jobs, "one", NOW, cancelled=True)
        rr.route(cfg, folder, jobs, NOW, "review", reserve="two", goal="p")
    publish(folder, card(parent="p", tier=1, damage="low"))
    run(folder)
    assert log(folder)[0]["reason"] == "goal_changed"
    assert json.loads((folder / "dispatch_shadow.json").read_text())["no_tier"] == 1


def test_plan_first_even_when_deadline_passed(folder):
    rr = d.rr
    cfg = rr.read(rr.POLICY)
    request = dict(role="review", tier=4, damage="medium", goal="p", deadline=NOW.isoformat())
    with rr.ledger(folder / "jobs.json", write=False) as jobs:
        result = rr.plan(cfg, [request], NOW, snapshot(), jobs=jobs)
        assert result["assigned"] == 0
    publish(folder, card(parent="p", tier=1))
    run(folder)
    assert log(folder)[0]["reason"] == "goal_changed"


def test_ledger_first_across_plan_and_planner(folder):
    rr = d.rr
    cfg = rr.read(rr.POLICY)
    with rr.ledger(folder / "jobs.json", write=True) as jobs:
        rr.route(cfg, folder, jobs, NOW, "review", reserve="one",
                 tier=4, damage="high", goal="p")
    with rr.ledger(folder / "jobs.json", write=False) as jobs:
        with pytest.raises(ValueError, match="goal changed"):
            rr.plan(cfg, [dict(role="review", tier=1, damage="low", goal="p")],
                    NOW, snapshot(), jobs=jobs)
    publish(folder, card(parent="p", tier=1, damage="low"))
    run(folder)
    assert log(folder)[0]["reason"] == "goal_changed"


def test_not_before_boundary(folder):
    publish(folder, card(not_before=NOW.isoformat()))
    run(folder)
    assert log(folder)[0]["choice"] == "astra"


def test_renaming_or_adding_parent_never_changes_grade(folder):
    publish(folder, card(id="c", parent="p", tier=4, damage="high"))
    run(folder)
    assert log(folder)[0]["choice"] == "astra"
    publish(folder, card(id="c", parent="q", tier=1, damage="low", revision=2))
    run(folder)
    assert log(folder)[-1]["reason"] == "goal_changed"
    assert log(folder)[-1]["choice"] is None
    publish(folder, card(id="d", tier=4, damage="high"))
    run(folder)
    first = [e for e in log(folder) if e["ledger_job"] == "d"][0]
    assert first["choice"] == "astra" and first["parent"] == "d"
    publish(folder, card(id="d", parent="p2", tier=1, damage="low", revision=2))
    run(folder)
    last = [e for e in log(folder) if e["ledger_job"] == "d"][-1]
    assert last["reason"] == "goal_changed" and last["choice"] is None


def test_goal_names_case_insensitive_and_retry_needs_goal(folder):
    rr = d.rr
    cfg = rr.read(rr.POLICY)
    with rr.ledger(folder / "jobs.json", write=True) as jobs:
        rr.route(cfg, folder, jobs, NOW, "review", reserve="one",
                 tier=4, damage="high", goal="p")
        with pytest.raises(ValueError, match="goal changed"):
            rr.route(cfg, folder, jobs, NOW, "review", reserve="two",
                     tier=1, damage="low", goal="P")
        with pytest.raises(ValueError, match="goal required for retry"):
            rr.route(cfg, folder, jobs, NOW, "review", reserve="retry",
                     tier=2, damage="medium", attempt=2, previous="astra")
        with pytest.raises(ValueError, match="goal required for graded reservation"):
            rr.route(cfg, folder, jobs, NOW, "review", reserve="nogoal",
                     tier=1, damage="low")
        rr.route(cfg, folder, jobs, NOW, "review", reserve="retry2",
                 tier=2, damage="medium", attempt=2, previous="astra", goal="r")


def test_card_ledger_job_from_another_goal_refused(folder):
    rr = d.rr
    cfg = rr.read(rr.POLICY)
    with rr.ledger(folder / "jobs.json", write=True) as jobs:
        rr.route(cfg, folder, jobs, NOW, "review", reserve="other",
                 tier=4, damage="high", goal="g1")
    publish(folder, card(id="c", parent="g2", tier=4, damage="high",
                         ledger_job="other"))
    run(folder)
    row = log(folder)[0]
    assert row["reason"] == "goal_changed" and row["choice"] is None


def test_correct_goal_audited_updates_all_copies(folder, monkeypatch):
    monkeypatch.setattr(d, "ROOT", folder)
    (folder / "jobs.goals.json").write_text(json.dumps({"g": [1, "low"]}))
    entry = {
        "ledger_job": "c", "at": NOW.isoformat(), "actual": None, "observed": None,
        "choice": None, "reason": "goal_changed", "parent": "g",
        "tier": 1, "damage": "low",
    }
    (folder / "dispatch_shadow.json").write_text(json.dumps({
        "version": 1, "entries": {"c:1:1": entry},
    }))
    publish(folder, card(id="c", parent="g", tier=1, damage="low", status="waiting"))
    record = d.correct_goal("G", 4, "high", "tier typo", root=folder,
                            ledger=folder / "jobs.json", now=NOW, live_state=True)
    assert record["previous"] == [1, "low"] and record["goal"] == "g"
    assert json.loads((folder / "jobs.goals.json").read_text()) == {"g": [4, "high"]}
    doc = json.loads((folder / "dispatch_shadow.json").read_text())
    row = doc["entries"]["c:1:1"]
    assert row["tier"] == 4 and row["damage"] == "high"
    assert row["choice"] is None and row["reason"] == "grade_corrected"
    assert doc["corrections"][0]["reason"] == "tier typo"
    card_row = json.loads((folder / "cards.json").read_text())["cards"][0]
    assert card_row["tier"] == 4 and card_row["damage"] == "high"
    publish(folder, card(id="c", parent="g", tier=4, damage="high"))
    run(folder)
    assert log(folder)[-1]["choice"] == "astra"


def test_cancel_works_with_damaged_goals_file(folder):
    rr = d.rr
    cfg = rr.read(rr.POLICY)
    with rr.ledger(folder / "jobs.json", write=True) as jobs:
        rr.route(cfg, folder, jobs, NOW, "review", reserve="one",
                 tier=4, damage="high", goal="p")
    (folder / "jobs.goals.json").write_text("{damaged")
    with rr.ledger(folder / "jobs.json", write=True) as jobs:
        assert rr.settle(jobs, "one", NOW, cancelled=True)["status"] == "cancelled"
        assert jobs["one"] == "cancelled"
    with rr.ledger(folder / "jobs.json", write=False) as jobs:
        assert jobs["one"] == "cancelled"


def test_no_tier_counts_only_open_rows(folder):
    jobs = {
        "open": {"started": NOW.isoformat(), "finished": None},
        "done": {"started": NOW.isoformat(), "finished": NOW.isoformat()},
    }
    (folder / "jobs.json").write_text(json.dumps({"version": 1, "jobs": jobs}))
    publish(folder)
    run(folder)
    doc = json.loads((folder / "dispatch_shadow.json").read_text())
    assert doc["no_tier"] == 1


def test_card_id_case_pins_goal(folder):
    publish(folder, card(id="c", parent="p", tier=4, damage="high"))
    run(folder)
    publish(folder, card(id="C", parent="q", tier=1, damage="low"))
    run(folder)
    row = [entry for entry in log(folder) if entry["ledger_job"] == "C"][0]
    assert row["reason"] == "goal_changed" and row["choice"] is None
    goals = json.loads((folder / "jobs.goals.json").read_text())
    assert "q" not in goals


def test_correct_goal_refuses_unknown_goal(folder, monkeypatch):
    monkeypatch.setattr(d, "ROOT", folder)
    with pytest.raises(ValueError, match="unknown goal"):
        d.correct_goal("typo", 1, "low", "typo", root=folder,
                       ledger=folder / "jobs.json", now=NOW, live_state=True)
    assert not (folder / "jobs.goals.json").exists()
    assert not (folder / "dispatch_shadow.json").exists()


def test_correct_goal_repairs_damaged_goal_book(folder, monkeypatch):
    monkeypatch.setattr(d, "ROOT", folder)
    (folder / "jobs.goals.json").write_text("{damaged")
    entry = {
        "ledger_job": "c", "at": NOW.isoformat(), "actual": None, "observed": None,
        "choice": None, "reason": "goal_changed", "parent": "g",
        "tier": 1, "damage": "low",
    }
    (folder / "dispatch_shadow.json").write_text(json.dumps({
        "version": 1, "entries": {"c:1:1": entry},
    }))
    publish(folder, card(id="c", parent="g", tier=1, damage="low", status="waiting"))
    record = d.correct_goal("g", 4, "high", "repair damaged book", root=folder,
                            ledger=folder / "jobs.json", now=NOW, live_state=True)
    assert record["repaired"] is True and record["previous"] == [1, "low"]
    assert json.loads((folder / "jobs.goals.json").read_text()) == {"g": [4, "high"]}
    assert record["goal"] == "g"


def test_correct_goal_saves_audit_before_goal_book(folder, monkeypatch):
    monkeypatch.setattr(d, "ROOT", folder)
    (folder / "jobs.goals.json").write_text(json.dumps({"g": [1, "low"]}))
    entry = {
        "ledger_job": "c", "at": NOW.isoformat(), "actual": None, "observed": None,
        "choice": None, "reason": "goal_changed", "parent": "g",
        "tier": 1, "damage": "low",
    }
    (folder / "dispatch_shadow.json").write_text(json.dumps({
        "version": 1, "entries": {"c:1:1": entry},
    }))
    publish(folder, card(id="c", parent="g", tier=1, damage="low", status="waiting"))
    real_save = d.rr.save
    calls = []
    failed = {"done": False}

    def flaky(path, document):
        calls.append(Path(path).name)
        if Path(path).name == "jobs.goals.json" and not failed["done"]:
            failed["done"] = True
            raise OSError("disk full")
        return real_save(path, document)

    monkeypatch.setattr(d.rr, "save", flaky)
    with pytest.raises(OSError):
        d.correct_goal("g", 4, "high", "fix", root=folder,
                       ledger=folder / "jobs.json", now=NOW, live_state=True)
    assert calls[0] == "dispatch_shadow.json"
    doc = json.loads((folder / "dispatch_shadow.json").read_text())
    assert doc["corrections"][0]["previous"] == [1, "low"]
    assert json.loads((folder / "jobs.goals.json").read_text()) == {"g": [1, "low"]}
    monkeypatch.setattr(d.rr, "save", real_save)
    record = d.correct_goal("g", 4, "high", "fix", root=folder,
                            ledger=folder / "jobs.json", now=NOW, live_state=True)
    assert record["previous"] == [1, "low"]
    doc = json.loads((folder / "dispatch_shadow.json").read_text())
    assert doc["corrections"][-1]["previous"] == [1, "low"]
    assert json.loads((folder / "jobs.goals.json").read_text()) == {"g": [4, "high"]}


def test_correct_goal_stopped_after_goal_book_keeps_old_audit(folder, monkeypatch):
    monkeypatch.setattr(d, "ROOT", folder)
    (folder / "jobs.goals.json").write_text(json.dumps({"g": [1, "low"]}))
    entry = {
        "ledger_job": "c", "at": NOW.isoformat(), "actual": None, "observed": None,
        "choice": None, "reason": "goal_changed", "parent": "g",
        "tier": 1, "damage": "low",
    }
    (folder / "dispatch_shadow.json").write_text(json.dumps({
        "version": 1, "entries": {"c:1:1": entry},
    }))
    publish(folder, card(id="c", parent="g", tier=1, damage="low", status="waiting"))
    real_save = d.rr.save

    def fail_cards(path, document):
        if Path(path).name == "cards.json":
            raise OSError("disk full")
        return real_save(path, document)

    monkeypatch.setattr(d.rr, "save", fail_cards)
    with pytest.raises(OSError):
        d.correct_goal("g", 4, "high", "fix", root=folder,
                       ledger=folder / "jobs.json", now=NOW, live_state=True)
    doc = json.loads((folder / "dispatch_shadow.json").read_text())
    assert doc["corrections"][0]["previous"] == [1, "low"]
    assert json.loads((folder / "jobs.goals.json").read_text()) == {"g": [4, "high"]}
    monkeypatch.setattr(d.rr, "save", real_save)
    record = d.correct_goal("g", 4, "high", "fix", root=folder,
                            ledger=folder / "jobs.json", now=NOW, live_state=True)
    assert record["previous"] == [4, "high"]
    doc = json.loads((folder / "dispatch_shadow.json").read_text())
    assert doc["corrections"][0]["previous"] == [1, "low"]
    assert doc["corrections"][-1]["previous"] == [4, "high"]


def test_default_planner_and_cli_write_only_shadow_folder(folder, monkeypatch):
    before = {p.name: p.read_bytes() for p in folder.glob("*.json")}
    assert d.run(folder, folder / "jobs.json", NOW, pc_online=False) >= 0
    shadow = folder / "shadow"
    assert (shadow / "dispatch_shadow.json").is_file()
    assert json.loads((shadow / "dispatch_shadow.json").read_text())["entries"]
    assert not (folder / "dispatch_shadow.json").exists()
    assert {p.name: p.read_bytes() for p in folder.glob("*.json")} == before

    # No-argument CLI planner targets the shadow folder, not base state.
    monkeypatch.setattr(d, "ROOT", folder)
    monkeypatch.setattr(d.rr, "LEDGER", folder / "jobs.json")
    assert d.main([]) == 0
    assert not (folder / "dispatch_shadow.json").exists()
    assert (shadow / "dispatch_shadow.json").is_file()
    assert {p.name: p.read_bytes() for p in folder.glob("*.json")} == before

    # Explicit --live-state opts into base paths.
    assert d.main(["--live-state"]) == 0
    assert (folder / "dispatch_shadow.json").is_file()


def test_default_shadow_refreshes_live_ledger_and_goal_book(folder):
    shadow = folder / "shadow"
    key = "job1:1:1"
    assert d.run(folder, folder / "jobs.json", NOW, pc_online=True) >= 1
    first = json.loads((shadow / "dispatch_shadow.json").read_text())["entries"][key]
    assert first["actual"] is None and first["choice"] == "astra"
    # Seed the live-state control's own first tick before changing live files.
    d.run(folder, folder / "jobs.json", NOW, pc_online=True, live_state=True)

    # Live ledger changes between runs: the next default tick must see it.
    job = {"started": NOW.isoformat(), "finished": None, "before": {"alias": "astra"}}
    live_ledger = folder / "jobs.json"
    live_ledger.write_text(json.dumps({"version": 1, "jobs": {"job1": job}}))
    before = live_ledger.read_bytes()
    assert d.run(folder, folder / "jobs.json", NOW, pc_online=True) >= 1
    assert live_ledger.read_bytes() == before
    shadow_row = json.loads(
        (shadow / "dispatch_shadow.json").read_text()
    )["entries"][key]
    assert shadow_row["actual"] == "astra"
    d.run(folder, folder / "jobs.json", NOW, pc_online=True, live_state=True)
    live_row = json.loads((folder / "dispatch_shadow.json").read_text())["entries"][key]
    for field in ("choice", "reason", "actual", "observed"):
        assert shadow_row[field] == live_row[field], field

    # Live goal book wins over shadow copy; shadow-only goals stay beside it.
    goals_path = shadow / "jobs.goals.json"
    goals_path.write_text(json.dumps({
        "shadow-only": [1, "low"], "job1": [4, "medium"],
    }))
    live_goals = folder / "jobs.goals.json"
    live_goals.write_text(json.dumps({"job1": [5, "high"]}))
    goals_before = live_goals.read_bytes()
    assert d.run(folder, folder / "jobs.json", NOW, pc_online=True) >= 1
    assert live_goals.read_bytes() == goals_before
    assert json.loads(goals_path.read_text()) == {
        "job1": [5, "high"], "shadow-only": [1, "low"],
    }
    shadow_goals_row = json.loads(
        (shadow / "dispatch_shadow.json").read_text()
    )["entries"][key]
    assert shadow_goals_row["reason"] == "goal_changed"
    assert shadow_goals_row["choice"] is None
    d.run(folder, folder / "jobs.json", NOW, pc_online=True, live_state=True)
    live_goals_row = json.loads(
        (folder / "dispatch_shadow.json").read_text()
    )["entries"][key]
    for field in ("choice", "reason", "actual", "observed"):
        assert shadow_goals_row[field] == live_goals_row[field], field
