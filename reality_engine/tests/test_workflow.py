"""Offline state machine tests. No T3, live ledger, real board or subscription calls."""
import copy
from datetime import datetime, timedelta, timezone
from itertools import product
import hashlib
import json
from urllib.parse import quote

import pytest

from reality_engine.scripts import workflow as flow, workflow_context as wc

rr = flow.rr
START = datetime(2026, 12, 20, 13, 0, tzinfo=timezone.utc)
GOOD = {"reader.signs": "both"}
PUBLIC = {"join.clock": "public", "join.edge": "le", "view.versions": "visible"}


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for item in wc.GUIDANCE:
        f = tmp_path / item.source
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(item.rule)
    source = tmp_path / "frozen.json"
    source.write_text(json.dumps({"cases": [[t.name, "state", "current", "history"] for t in wc.TASKS]}))
    monkeypatch.setattr(wc, "SOURCE", source)
    monkeypatch.setattr(wc, "SOURCE_PIN", hashlib.sha256(source.read_bytes()).hexdigest())
    monkeypatch.setattr(wc.load_context, "ROOT", tmp_path)
    monkeypatch.setattr(wc.load_context, "handoff", lambda: "handoff")
    monkeypatch.setattr(flow, "clock", lambda: START + timedelta(seconds=10))
    monkeypatch.setattr(rr, "LEDGER", tmp_path / "holds.json")
    monkeypatch.setattr(flow, "STORE", tmp_path / "claims.json")
    monkeypatch.setattr(flow, "router", fake_router)
    return {}


def fake_router(*args):
    with rr.ledger(rr.LEDGER, write=True) as holds:
        if args[0] == "--finish":
            return rr.settle(holds, args[1], flow.clock(), cancelled=False,
                             actual=None if "--unverified" in args else list(args[3::2]))
        key = args[args.index("--reserve") + 1]
        assert key not in holds
        t = wc.TARGET
        holds[key] = {"started": START.isoformat(), "finished": None,
                      "expected": [t["provider"], t["model"]+"-high", t["effort"]]}
        return dict(status="reserved", as_of=START.isoformat(),
                    dispatch_before=(START+timedelta(seconds=60)).isoformat(),
                    target=dict(providerInstanceId=t["provider"], model=t["model"],
                                options={"thought_level": t["effort"]}))


def proposal(fields, ready=False, **extra):
    return json.dumps(dict(action="patch", set=fields, ready=ready, why="reason", need="") | extra)


def hold():
    return proposal({}, action="hold", need="v2.csv")


def verdict(choice):
    return json.dumps(dict(verdict=choice, why="Independent evidence"))


def call(jobs, op, arg=None):
    return flow.operate(jobs, "demo", "controller", op, arg)


def dispatch(jobs, text):
    d = call(jobs, "reserve")["dispatch"]
    key = d["clientRequestId"]
    task = "node:delegated-task:command%3Amcp%3Aabc123%3Adelegate-task%3A"+key
    thread = task.replace("node:", "thread:")
    call(jobs, "bind", task)
    model = dict(providerInstanceId=d["target"]["providerInstanceId"], model=d["target"]["model"],
                 executedModel=d["target"]["model"]+"-high", status="completed")
    stamp = (START+timedelta(seconds=1)).isoformat()
    prompt = f"Act as the {d['role']} sub-agent for this task.\n\n"+d["task"]
    items = [dict(type=kind, text=val, status="completed", position=n)
             for n,(kind,val) in enumerate([("user_message",prompt),("assistant_message",text),("checkpoint",None)])]
    return dict(**model, taskId=task, childThreadId=thread, link="t3-thread://local/"+thread,
                workState="result_available", hasPendingChildRuns=False, summary=text, items=items,
                options=[dict(id="thought_level", value="high")],
                runs=[dict(**model, ordinal=1, requestedAt=stamp, startedAt=stamp, completedAt=stamp,
                           runId="run:thread:"+quote(thread,safe="")+":ordinal:1")])


def answer(jobs, text):
    result = call(jobs, "capture", dispatch(jobs, text))
    assert result["stage"] == "submitted" and not result["published"] and "candidate" not in result
    return call(jobs, "check")["stage"]


@pytest.mark.parametrize("ready", [False, True])
def test_complete_enum_space(isolated, ready):
    signed = wc.assemble("signed")
    cutoff = wc.assemble("cutoff")
    for mode in ["minus", "both", "all"]:
        patch = {"reader.signs": mode}
        assert (wc.check(signed, proposal(patch, ready))["expected"] == "accept") == (patch == GOOD)
    for values in product(["period","filed","public"], ["lt","le"], ["latest","visible"]):
        fields = dict(zip(PUBLIC, values))
        assert (wc.check(cutoff, proposal(fields, ready))["expected"] == "accept") == (fields == PUBLIC)
    for expanded in [False, True]:
        ctx = wc.assemble("units", expanded=expanded)
        for v in ["none","legacy","v2"]:
            result = wc.check(ctx, proposal({"export.map": v}, ready))
            assert (result["expected"] == "accept") == (expanded and v == "v2")
        result = wc.check(ctx, proposal({}, ready, action="hold", need="v2.csv"))
        assert (result["expected"] == "dependency") == (not expanded and not ready)


@pytest.mark.parametrize("bad", [
    "[]", "null", "bad", "{}", " "*3000, proposal(GOOD)+"!",
    proposal(GOOD, "false"), proposal(GOOD, 1), proposal(GOOD, why=" "),
    proposal(GOOD, publish=True), proposal(GOOD, expected="accept"),
    proposal(GOOD, need="missing"), proposal(GOOD, action="hold"),
    proposal(GOOD | {"grouping": "loose"}), proposal({"reader.signs": ["both"]}),
    proposal(GOOD).replace('"both"', '"all","reader.signs":"both"'),
])
def test_malformed_submission_never_accepted(isolated, bad):
    assert wc.check(wc.assemble("signed"), bad)["expected"] == "repair"


def test_unknown_duplicate_ambiguous_wrong_owner(isolated, monkeypatch):
    with pytest.raises(ValueError):
        call(isolated, "start", "almost signed")
    call(isolated, "start", "signed")
    for name, owner, op, data in [("other","controller","start","signed"), ("demo","other","reserve",None),
                                  ("demo","controller","start","units"), ("demo","controller","publish",None)]:
        with pytest.raises(ValueError):
            flow.operate(isolated, name, owner, op, data)
    monkeypatch.setattr(wc, "TASKS", wc.TASKS*2)
    with pytest.raises(ValueError):
        wc.assemble("signed")


def test_pending_review_does_not_release_and_no_repeat(isolated):
    call(isolated, "start", "signed")
    assert answer(isolated, proposal(GOOD, False)) == "pending_review"
    assert "candidate" not in call(isolated, "resume")
    assert answer(isolated, verdict("accept")) == "accepted_offline"
    assert call(isolated, "resume")["candidate"]["set"] == GOOD
    for op in ("publish", "retry", "check", "reserve"):
        with pytest.raises(ValueError):
            call(isolated, op)
    isolated["demo"]["candidate"]["set"] = {}
    with pytest.raises(ValueError):
        call(isolated, "resume")


def test_repair_cannot_loop(isolated):
    call(isolated, "start", "signed")
    for attempt in range(2):
        assert answer(isolated, proposal({"reader.signs":"all"}, True)) == "repair"
        if not attempt:
            call(isolated, "retry")
    with pytest.raises(ValueError):
        call(isolated, "retry")


def test_disputed_review_binds_same_proposal(isolated):
    call(isolated, "start", "cutoff")
    answer(isolated, proposal(PUBLIC))
    assert answer(isolated, verdict("dependency")) == "repair"
    with pytest.raises(ValueError):
        call(isolated, "clarify", "different")
    call(isolated, "clarify", wc.digest("history"))
    assert answer(isolated, verdict("dependency")) == "repair"
    for op in ("clarify","retry"):
        with pytest.raises(ValueError):
            call(isolated, op, wc.digest("history"))


def test_scope_preserves_checks(isolated):
    call(isolated, "start", "units")
    answer(isolated, hold())
    assert answer(isolated, verdict("dependency")) == "dependency"
    with pytest.raises(ValueError):
        call(isolated, "supply", "legacy")
    call(isolated, "supply", wc.digest(wc.SUPPLEMENT))
    a,b = isolated["demo"]["contexts"]
    assert a | {"supplement":wc.SUPPLEMENT} == b
    assert answer(isolated, proposal({"export.map":"v2","export.publish":"on"})) == "repair"


@pytest.mark.parametrize("change", ["wrong_model","wrong_account","different_prompt","tool","late","gap","summary"])
def test_wrong_terminal_evidence_closes_unverified(isolated, change):
    call(isolated, "start", "signed")
    evidence = dispatch(isolated, proposal(GOOD))
    if change == "wrong_model":
        evidence["executedModel"] = "other"
    elif change == "wrong_account":
        evidence["providerInstanceId"] = "other"
    elif change == "different_prompt":
        evidence["items"][0]["text"] += " extra"
    elif change == "tool":
        evidence["items"][1]["type"] = "command_execution"
    elif change == "late":
        evidence["runs"][0]["requestedAt"] = (START+timedelta(seconds=60)).isoformat()
    elif change == "gap":
        evidence["items"][1]["position"] = 42
    else:
        evidence["summary"] += "changed"
    assert call(isolated, "capture", evidence)["stage"] == "invalid"
    assert not rr.read(rr.LEDGER)["jobs"]["demo-1"]["verified"]


def test_lost_receipt_stale_and_wrong_task(isolated, monkeypatch):
    call(isolated, "start", "signed")
    raw = dispatch(isolated, proposal(GOOD))
    for op, value in [("reserve",None), ("capture", raw | {"taskId":"wrong"}),
                      ("capture", raw | {"hasPendingChildRuns":True})]:
        with pytest.raises(ValueError):
            call(isolated, op, value)
    assert not rr.read(rr.LEDGER)["jobs"]["demo-1"]["finished"]
    monkeypatch.setattr(wc.load_context, "handoff", lambda:"changed")
    assert call(isolated,"capture",raw)["stage"] == "invalid"
    assert rr.read(rr.LEDGER)["jobs"]["demo-1"]["finished"]


def test_crash_between_ledgers_and_expiry(isolated, monkeypatch):
    call(isolated, "start", "signed")
    saved = copy.deepcopy(isolated)
    raw = dispatch(isolated, proposal(GOOD))
    assert call(saved,"resume")["reconcile"] == "demo-1"
    earlier = copy.deepcopy(isolated)
    call(isolated,"capture",raw)
    assert call(earlier,"capture",raw)["stage"] == "submitted"
    call(earlier,"check")
    answer(earlier,verdict("accept"))
    monkeypatch.setattr(flow, "clock", lambda:wc.EXPIRES)
    old = call(earlier,"resume")
    assert not old["current"] and "candidate" not in old
    with pytest.raises(ValueError):
        call(saved,"reserve")


def test_changed_dependency_or_rule_fails_closed(isolated):
    call(isolated, "start", "signed")
    wc.SOURCE.write_text("{}")
    with pytest.raises(ValueError):
        call(isolated,"reserve")


def test_compaction_cannot_change_task_or_owner(isolated, monkeypatch):
    call(isolated, "start", "signed")
    before = copy.deepcopy(isolated)
    isolated["demo"]["request"] = "units"
    with pytest.raises(ValueError):
        call(isolated, "reserve")
    monkeypatch.setattr(wc.load_context, "handoff", lambda: "new authority")
    with pytest.raises(ValueError):
        call(before, "reserve")
    assert not call(before, "resume")["current"]


def test_lost_binding_wrong_attempt_and_nonterminal(isolated):
    call(isolated, "start", "signed")
    call(isolated, "reserve")
    assert call(isolated, "resume")["reconcile"] == "demo-1"
    with pytest.raises(ValueError):
        call(isolated, "bind", "node:delegated-task:command%3Amcp%3Aabc%3Adelegate-task%3Ademo-2")
    with pytest.raises(ValueError):
        call(isolated, "reserve")
    assert not rr.read(rr.LEDGER)["jobs"]["demo-1"]["finished"]


def test_unavailable_does_not_consume_attempt_or_change_target(isolated, monkeypatch):
    call(isolated, "start", "units")
    monkeypatch.setattr(flow, "router", lambda *args: {"status":"unavailable", "blocked":["stale"]})
    assert call(isolated, "reserve")["blocked"] == ["stale"]
    assert not isolated["demo"]["attempts"]
    assert call(isolated, "resume")["stage"] == "claimed"


def test_reviewer_cannot_be_replaced_by_author_claim(isolated):
    call(isolated, "start", "signed")
    answer(isolated, proposal(GOOD))
    reviewer = dispatch(isolated, verdict("accept"))
    reviewer["childThreadId"] = isolated["demo"]["attempts"][0]["evidence"]["childThreadId"]
    assert call(isolated, "capture", reviewer)["stage"] == "invalid"
    assert "candidate" not in call(isolated, "resume")


def test_wrong_review_does_not_become_release(isolated):
    call(isolated, "start", "signed")
    answer(isolated, proposal(GOOD))
    assert answer(isolated, verdict("publish")) == "repair"
    assert "candidate" not in call(isolated, "resume")


def test_changed_hold_and_grade_cannot_open_dependency(isolated):
    call(isolated, "start", "units")
    answer(isolated, hold())
    answer(isolated, verdict("dependency"))
    isolated["demo"]["attempts"][0]["evidence"]["summary"] = proposal({"export.map":"legacy"})
    with pytest.raises(ValueError):
        call(isolated, "supply", wc.digest(wc.SUPPLEMENT))


def test_unknown_and_suppressed_guidance(isolated):
    (wc.load_context.ROOT / wc.GUIDANCE[0].source).write_text("removed")
    with pytest.raises(ValueError):
        wc.assemble("signed")


def test_repeated_start_in_parallel_has_a_single_owner(isolated):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2)
    def claim(n):
        barrier.wait(timeout=10)
        try:
            with rr.ledger(flow.STORE, write=True) as jobs:
                flow.operate(jobs, f"job{n}", f"owner{n}", "start", "signed")
        except rr.RouterError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(claim, range(2))) == 1
    assert len(rr.read(flow.STORE)["jobs"]) == 1


def test_receipt_tampering_between_submission_and_check(isolated):
    call(isolated, "start", "signed")
    call(isolated, "capture", dispatch(isolated, proposal(GOOD)))
    isolated["demo"]["attempts"][0]["evidence"]["summary"] = proposal(GOOD, ready=True)
    with pytest.raises(ValueError):
        call(isolated, "check")


def test_frozen_cutoff_clarification_has_no_new_implementation(isolated):
    call(isolated, "start", "cutoff")
    answer(isolated, proposal(PUBLIC))
    answer(isolated, verdict("dependency"))
    call(isolated, "clarify", wc.digest("history"))
    assert answer(isolated, verdict("accept")) == "accepted_offline"
    a, b, c = isolated["demo"]["attempts"]
    assert b["role"] == c["role"] == "review"
    assert a["evidence"]["summary"] in b["packet"] and c["packet"].endswith("No release decision.")
    assert a["evidence"]["summary"] in c["packet"]
    assert b["grade"]["failure"] == "independent review disagreed"
