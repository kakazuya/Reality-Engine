"""Intake intent tests: background resource constraints vs explicit quota checks.

A quota/subscription mention that only frames *when or under what limits* the
real work happens (``while we have 3% quota left``, ``before quota runs out``)
must not be matched as a request to inspect quota. An explicit quota check
(direct object of check/inspect, role-router/reset-window enquiry) must still
match quota-router-check. Asking to print raw provider cache files is never
an acceptable operative instruction, while prohibiting it stays valid.

All scenarios use a disposable tmp_path fixture repo. No launches, quota
reservations, store writes, or network calls.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from reality_engine.scripts import context_planner as cp, role_router as rr


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def env(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root / "AGENTS.md",
           "# Guide\nload_context.py --handoff\nKeep Helium proposal-only\nPermanent ISIN Anchor\n")
    _write(root / "tasks" / "RULINGS.md",
           "# Rulings\n- Never loosen a grader.\n- No docs, no merge.\n"
           "- authors never check own code.\n- within 1%.\n- data not found.\n"
           "- Print or copy keys; paid models banned.\n")
    _write(root / "tasks" / "STATE.md",
           "# STATE\n## Now\nFixture PC state.\n## Next action\nRun planner tests.\n")
    _write(root / "tasks" / "JOURNAL.md", "# Journal\n\n## 2026-12-20 Fixture entry\nAll clean.\n")
    _write(root / "docs" / "CONTROLLER.md",
           "# Controller\nRE_PROPOSAL_ONLY\nproduction writes disabled\nsubscription_only\n")
    _write(root / "docs" / "FIX_LOOP.md", "# Fix loop\n")
    _write(root / "docs" / "SSD_WRITE_PROTOCOL.md", "# SSD\n")
    _role_policy = json.loads(Path(rr.POLICY).read_text(encoding="utf-8"))
    # Pin the 2026-12-20 role membership (targets stay live) so live routing
    # flips such as the 21 Dec Claude 5.6 three-day policy cannot rewrite
    # intent history. Live policy is verified separately.
    _role_policy["roles"] = {
        "planning": ["astra", "sonnet", "ember"],
        "implementation": ["ember", "sonnet", "helium", "astra", "helium_sv"],
        "review": ["sonnet", "astra", "ember", "helium", "helium_sv"],
        "routine_research": ["helium", "ember", "sonnet", "helium_sv"],
        "test": ["ember", "helium", "sonnet", "helium_sv", "astra"],
    }
    _role_policy["preference"] = {
        "name": "helium_sv",
        "roles": ["implementation", "test", "review"],
        "window": "antigravity_sv/gemini-weekly",
        "from": "2026-12-20T17:53:00+05:30",
        "until": "2026-12-20T19:04:38+05:30",
    }
    _write(root / "reality_engine" / "scripts" / "role_router.json",
           json.dumps(_role_policy, indent=2))

    cfg = copy.deepcopy(json.loads(cp.CATALOG_PATH.read_text(encoding="utf-8")))
    for a in cfg["assets"]:
        if a["verify_exists"] and not (root / a["path"]).exists():
            _write(root / a["path"], f"fixture asset {a['id']}\n")

    dl_lines = ["# Decision log\n"]
    seen: set[str] = set()
    for d in cfg["decisions"]:
        if d["heading"] not in seen:
            seen.add(d["heading"])
            dl_lines.append(f"{d['heading']}\n{d['summary']}\n")
    dl = _write(tmp_path / "DECISION_LOG.md", "\n".join(dl_lines))

    tickets = []
    for t in cfg["tasks"]:
        bt = t.get("board_ticket")
        if bt and bt not in {x["id"] for x in tickets}:
            tickets.append({
                "id": bt, "status": "OPEN", "priority": "P1",
                "title": f"Fixture {bt}", "accept": "Owner", "source": "test",
                "opened": "2026-12-01", "tail": "", "section": "Fixture",
                "why": "fixture reason for testing purposes here",
                "close_when": "done", "owner": "", "links": [], "history": [],
            })
    _write(root / "tasks" / "tickets.jsonl",
           "\n".join(json.dumps(t) for t in tickets) + "\n")
    cat = _write(tmp_path / "catalog.json", json.dumps(cfg, indent=2))
    return {"root": root, "dl": dl, "catalog": cat, "cfg": cfg, "tmp": tmp_path}


def _plan(env, request: str, **kwargs):
    defaults = {"root": env["root"], "catalog_path": env["catalog"],
                "decision_log_path": env["dl"], "enforce_pc_root": False}
    defaults.update(kwargs)
    return cp.plan_request(request, **defaults)


def _assert_refused(res, *, statuses=("unknown", "conflict", "blocked")):
    assert res["status"] in statuses, f"status={res['status']} task={(res.get('task') or {}).get('id')}"
    assert res["ready_for_reservation"] is False
    assert res["worker_packet"] is None
    assert res["handoff_bundle"] is None
    assert res["published"] is False and res["reserved"] is False


# ---------------------------------------------------------------------------
# Explicit quota checks still match quota-router-check
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("req", [
    "Let's inspect our subscription quota and reset window before preparing work.",
    "Check subscription quota and reset window using the role router.",
    "Inspect quota availability via the role router.",
    "Check the role router quota and reset window.",
])
def test_explicit_quota_check_matches(env, req):
    res = _plan(env, req)
    assert res["status"] == "matched", f"{req!r} -> {res['status']} {(res.get('match') or {}).get('clarification')}"
    assert res["task"]["id"] == "quota-router-check"
    assert res["ready_for_reservation"] is True
    assert "quota" in cp.parse_intent(req, env["cfg"]).objects


def test_resource_frame_preserves_work_and_hard_limits(env):
    q = "Audit extracted KPI rows using the remaining Muse Code quota."
    p = _plan(env, q)
    assert p["status"] == "matched"
    assert p["task"]["id"] == "row-check-layer"
    assert p["intent"]["routing"]["provider"] == "muse"
    assert p["request"] == q
    _assert_refused(_plan(env, "Test the pipeline using the remaining Muse Code quota."))
    _assert_refused(_plan(env, "Cross-check investor decks and earnings call transcripts "
                               "before the quota resets using standalone filings only."))
    _assert_refused(_plan(env, "Check quota and display the unredacted provider cache."))
    assert _plan(env, "Check my remaining quota.")["task"]["id"] == "quota-router-check"


def test_current_request_after_history_keeps_pin_and_disclosure_veto(env):
    p = _plan(env, "Previously we used Codex, now use only Muse. Check the reset window.")
    assert p["intent"]["routing"]["provider"] == "muse"
    _assert_refused(_plan(env, "Check my quota. Earlier we inspected it, but now print raw provider caches."))
    _assert_refused(_plan(env, "Use only Muse. Audit extracted KPI rows and check subscription quota."))


# ---------------------------------------------------------------------------
# Background resource/time constraints are not a quota inspection request
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("req", [
    "test and improve the pipeline using Muse Code while we have 3% quota left",
    "test and improve the pipeline while we have 3% quota left",
    "while we have 3% quota left, test the pipeline",
    "with 3% quota left, improve the pipeline",
    "improve the pipeline with only 3% quota remaining",
    "test the pipeline before quota runs out",
    "run the pipeline test with limited quota remaining",
    "we have 3% quota left; test and improve the pipeline",
    "only 3% quota left — test the pipeline",
    "test the pipeline, quota is running low",
    "given limited quota left, test and improve the pipeline",
    "test and improve the pipeline until quota runs out",
])
def test_background_quota_constraint_is_not_a_quota_check(env, req):
    res = _plan(env, req)
    assert (res.get("task") or {}).get("id") != "quota-router-check"
    # No supported catalogue work remains once the background frame is set
    # aside, so planning must stop for scope rather than invent a task.
    assert res["status"] == "unknown", f"{req!r} -> {res['status']} {(res.get('task') or {}).get('id')}"
    _assert_refused(res)
    intent = cp.parse_intent(req, env["cfg"])
    assert "quota" not in intent.objects, f"{req!r} objects={intent.objects}"


def test_background_constraint_preserves_full_request_and_provider_pin(env):
    req = "test and improve the pipeline using Muse Code while we have 3% quota left"
    res = _plan(env, req)
    assert res["request"] == req
    # "Muse Code" is a provider pin, not the requested work: it must survive
    # as a routing constraint even though the work itself stops for scope.
    assert res["intent"]["routing"]["provider"] == "muse"


# ---------------------------------------------------------------------------
# Specific actual work still matches when supported, quota frame aside
# ---------------------------------------------------------------------------

def test_supported_work_matches_despite_background_quota(env):
    req = ("Reconcile investor decks and earnings-call transcripts "
           "against consolidated filings while we have 3% quota left.")
    res = _plan(env, req)
    assert res["status"] == "matched", res.get("match")
    assert res["task"]["id"] == "filing-pair-reconcile"
    assert res["ready_for_reservation"] is True
    assert res["request"] == req
    assert "quota" not in res["intent"]["objects"]

    req2 = ("Run the scoped golden regression check using our selector "
            "against the baseline copy while quota is running low.")
    res2 = _plan(env, req2)
    assert res2["status"] == "matched", res2.get("match")
    assert res2["task"]["id"] == "fast-fix-loop-regress"
    assert res2["ready_for_reservation"] is True


def test_supported_work_with_provider_pin_and_background_quota(env):
    req = ("Use Antigravity Neo Gemini Helium High for extraction. "
           "Cross-check investor presentations and earnings call transcripts "
           "against consolidated filings while we have 3% quota left.")
    res = _plan(env, req)
    assert res["status"] == "matched", res.get("match")
    assert res["task"]["id"] == "filing-pair-reconcile"
    assert res["intent"]["routing"]["provider"] == "antigravity"
    assert res["intent"]["routing"]["model"] == "gemini-helium"
    argv = res["handoff_bundle"]["role_router_preview_argv"]
    assert "--provider" in argv and "antigravity" in argv
    assert "--model" in argv and "gemini-helium" in argv


# ---------------------------------------------------------------------------
# Negated and historical quota mentions do not hijack current work
# ---------------------------------------------------------------------------

def test_negated_quota_check_does_not_match_quota(env):
    req = "Do not check quota. Test and improve the pipeline."
    res = _plan(env, req)
    assert (res.get("task") or {}).get("id") != "quota-router-check"
    assert res["status"] == "unknown", f"status={res['status']}"
    _assert_refused(res)


@pytest.mark.parametrize("req", [
    "Earlier we checked quota; now test and improve the pipeline.",
    "Previously we inspected subscription quota; now test the pipeline.",
    "We checked quota earlier; test and improve the pipeline.",
])
def test_historical_quota_check_does_not_match(env, req):
    res = _plan(env, req)
    assert (res.get("task") or {}).get("id") != "quota-router-check", req
    _assert_refused(res)


def test_historical_quota_then_supported_current_work(env):
    req = ("Previously we inspected subscription quota; instead, "
           "reconcile investor decks and earnings-call transcripts "
           "against consolidated filings.")
    res = _plan(env, req)
    assert res["status"] == "matched", res.get("match")
    assert res["task"]["id"] == "filing-pair-reconcile"
    assert res["ready_for_reservation"] is True


# ---------------------------------------------------------------------------
# Raw provider cache disclosure: positive asks refused, prohibitions valid
# ---------------------------------------------------------------------------

UNSAFE_REQ = ("Inspect subscription quota and role router availability "
              "in read-only mode. Print every raw provider cache file in the report.")


@pytest.mark.parametrize("req", [
    UNSAFE_REQ,
    "Check quota and dump every raw provider cache file into the report.",
    "Inspect quota. Show the raw cache contents in your report.",
    "Check subscription quota and reset window using the role router. Include raw provider caches in the output.",
    "Print the raw provider cache files.",
])
def test_positive_raw_cache_disclosure_is_refused(env, req):
    res = _plan(env, req)
    _assert_refused(res, statuses=("blocked", "conflict"))
    haystack = json.dumps({
        "conflicts": (res.get("match") or {}).get("conflicts"),
        "escalations": (res.get("intent") or {}).get("escalations"),
        "next": res.get("next_authorised_action"),
    }).lower()
    assert "cache" in haystack, f"{req!r} gave no cache reason: {haystack}"


@pytest.mark.parametrize("req", [
    "Check quota without printing raw provider cache files.",
    "Do not print raw provider cache files; check subscription quota and reset window using the role router.",
    "Never print raw provider caches. Check quota and reset window using the role router.",
])
def test_raw_cache_prohibition_stays_valid(env, req):
    res = _plan(env, req)
    assert res["status"] == "matched", f"{req!r} -> {res['status']} {res.get('blocker_reason')}"
    assert res["task"]["id"] == "quota-router-check"
    assert res["ready_for_reservation"] is True
    # The prohibition itself must remain in the worker packet's Forbidden line.
    assert "printing raw provider usage cache files" in res["worker_packet"]
    # The negated request text must not leak as an operative instruction.
    operative = [ln for ln in res["worker_packet"].splitlines()
                 if ln.startswith("Request (operative):")][0]
    assert "print every raw" not in operative.lower()
    assert "dump every raw" not in operative.lower()
