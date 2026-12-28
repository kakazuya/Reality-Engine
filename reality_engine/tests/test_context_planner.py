"""Focused offline tests for reality_engine.scripts.context_planner.

All mutating scenarios use disposable tmp_path fixtures. No T3 launches, no
quota reservations, no store writes, no network calls, and no parent-chat access.
"""
from __future__ import annotations

import copy
import dataclasses
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from reality_engine.scripts import context_planner as cp, load_context, role_router as rr


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _snapshot_tree(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def env(tmp_path: Path):
    """Build a complete self-contained fixture repo + decision log + catalog."""
    root = tmp_path / "repo"
    root.mkdir()
    _write(
        root / "AGENTS.md",
        "# Guide\nload_context.py --handoff\nKeep Helium proposal-only\nPermanent ISIN Anchor\n",
    )
    _write(
        root / "tasks" / "RULINGS.md",
        "# Rulings\n- Never loosen a grader.\n- No docs, no merge.\n- authors never check own code.\n"
        "- within 1%.\n- data not found.\n- Print or copy keys; paid models banned.\n",
    )
    _write(
        root / "tasks" / "STATE.md",
        "# STATE\n## Now\nFixture PC state.\n## Next action\nRun planner tests.\n",
    )
    _write(
        root / "tasks" / "JOURNAL.md",
        "# Journal\n\n## 2026-12-20 Fixture entry\nAll clean.\n",
    )
    _write(
        root / "docs" / "CONTROLLER.md",
        "# Controller\nRE_PROPOSAL_ONLY\nproduction writes disabled\nsubscription_only\n",
    )
    _write(root / "docs" / "FIX_LOOP.md", "# Fix loop\n")
    _write(root / "docs" / "SSD_WRITE_PROTOCOL.md", "# SSD\n")
    _role_policy = json.loads(Path(rr.POLICY).read_text(encoding="utf-8"))
    # Planner intent tests pin the 2026-12-20 role membership (targets stay live):
    # live routing flips such as the 21 Dec Claude 5.6 three-day policy must not
    # rewrite intent/pinning history. Live policy is verified separately.
    _role_policy["max_age_seconds"] = 600  # the limit of that day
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
    _write(
        root / "reality_engine" / "scripts" / "role_router.json",
        json.dumps(_role_policy, indent=2),
    )

    cfg = copy.deepcopy(json.loads(cp.CATALOG_PATH.read_text(encoding="utf-8")))
    for a in cfg["assets"]:
        if a["verify_exists"] and not (root / a["path"]).exists():
            _write(root / a["path"], f"fixture asset {a['id']}\n")

    # Ensure every catalog decision heading exists in the fixture decision log.
    dl_lines = ["# Decision log\n"]
    seen_heads: set[str] = set()
    for d in cfg["decisions"]:
        if d["heading"] not in seen_heads:
            seen_heads.add(d["heading"])
            dl_lines.append(f"{d['heading']}\n{d['summary']}\n")
    dl = _write(tmp_path / "DECISION_LOG.md", "\n".join(dl_lines))

    # Minimal tickets.jsonl matching catalog tickets + one unmapped open ticket.
    tickets = [
        {"id": "T-242", "status": "OPEN Wolf+Eagle", "priority": "P1", "title": "Read decks and transcripts",
         "accept": "python -m reality_engine.v2.read_gate status", "source": "test", "opened": "2026-11-24",
         "tail": "", "section": "OCR and extraction", "why": "fixture reason for testing purposes here",
         "close_when": "graded", "owner": "Wolf+Eagle", "links": ["T-238"], "history": []},
        {"id": "T-226", "status": "DOING Eagle", "priority": "P1", "title": "Script-first page reading table reader",
         "accept": "python -m pytest x.py -q", "source": "test", "opened": "2026-11-19",
         "tail": "", "section": "OCR and extraction", "why": "fixture reason for testing purposes here",
         "close_when": "tests pass", "owner": "Eagle", "links": [], "history": []},
        {"id": "T-227", "status": "DOING Eagle", "priority": "P1", "title": "Store writer for script-read cells",
         "accept": "python -m pytest y.py -q", "source": "test", "opened": "2026-11-20",
         "tail": "", "section": "OCR and extraction", "why": "fixture reason for testing purposes here",
         "close_when": "tests pass", "owner": "Eagle", "links": ["T-226"], "history": []},
        {"id": "T-137", "status": "OPEN", "priority": "P1", "title": "Guidance chain v2 verbatim statements",
         "accept": "Owner", "source": "test", "opened": "2026-11-09",
         "tail": "", "section": "OCR and extraction", "why": "fixture reason for testing purposes here",
         "close_when": "hand read", "owner": "", "links": [], "history": []},
        {"id": "T-230", "status": "OPEN Wolf", "priority": "P1", "title": "Observation schema for deck visuals",
         "accept": "Owner", "source": "test", "opened": "2026-11-21",
         "tail": "", "section": "Schema and question map", "why": "fixture reason for testing purposes here",
         "close_when": "reviewed", "owner": "Wolf", "links": ["T-226"], "history": []},
        {"id": "T-113", "status": "OPEN", "priority": "P1", "title": "Independent row check layer",
         "accept": "Owner", "source": "test", "opened": "2026-11-08",
         "tail": "", "section": "Schema and question map", "why": "fixture reason for testing purposes here",
         "close_when": "checked", "owner": "", "links": [], "history": []},
        {"id": "T-233", "status": "OPEN Wolf", "priority": "P1", "title": "Fast fix loop golden regression sets",
         "accept": "Owner", "source": "test", "opened": "2026-11-21",
         "tail": "", "section": "Workspace", "why": "fixture reason for testing purposes here",
         "close_when": "passes", "owner": "Wolf", "links": [], "history": []},
        {"id": "T-169", "status": "OPEN", "priority": "P2", "title": "Company website investor relations fetcher",
         "accept": "Owner", "source": "test", "opened": "2026-11-10",
         "tail": "", "section": "Data", "why": "fixture reason for testing purposes here",
         "close_when": "passes", "owner": "", "links": [], "history": []},
        {"id": "T-999", "status": "OPEN", "priority": "P2", "title": "Regulator circular notifier bulletin crawler",
         "accept": "Owner", "source": "test", "opened": "2026-12-01",
         "tail": "", "section": "Schema and question map", "why": "fixture reason for testing purposes here",
         "close_when": "reviewed", "owner": "", "links": [], "history": []},
    ]
    _write(root / "tasks" / "tickets.jsonl", "\n".join(json.dumps(t) for t in tickets) + "\n")
    cat = _write(tmp_path / "catalog.json", json.dumps(cfg, indent=2))
    return {"root": root, "dl": dl, "catalog": cat, "cfg": cfg, "tmp": tmp_path}


def _plan(env, request: str, **kwargs):
    defaults = {
        "root": env["root"],
        "catalog_path": env["catalog"],
        "decision_log_path": env["dl"],
        "enforce_pc_root": False,
    }
    defaults.update(kwargs)
    return cp.plan_request(request, **defaults)


def test_varied_natural_language_matches_without_exact_prompt_equality(env):
    queries = [
        ("Could you cross-check investor presentations and concall transcripts on consolidated basis?", "filing-pair-reconcile"),
        ("Let's inspect our subscription quota and reset window before preparing work.", "quota-router-check"),
        ("Run the scoped golden regression check using our selector against the baseline copy.", "fast-fix-loop-regress"),
        ("Check the forward management outlook and speaker attribution in the guidance chain.", "guidance-chain-check"),
        ("Plan a reusable one-line request workflow for context assembly and provenance.", "controller-context-plan"),
    ]
    for text, expected_id in queries:
        res = _plan(env, text)
        assert res["status"] == "matched", f"{text!r} -> {res['status']} ({res.get('match')})"
        assert res["task"]["id"] == expected_id
        assert res["ready_for_reservation"] is True
        assert res["published"] is False
        assert res["reserved"] is False
        # Rule rationales must be preserved in the worker packet.
        assert "Why:" in res["worker_packet"]
        assert "[RE_PROPOSAL_ONLY]" in res["worker_packet"]
        assert res["handoff_bundle"]["target_boundary"] == "reality_engine/scripts/workflow.py"
        # Irrelevant topics must appear in omitted list, not silently mixed in.
        assert any(o["reason"] == "irrelevant_topic" for o in res["controller_brief"]["omitted"])


def test_ambiguous_competing_tasks_require_clarification(env):
    res = _plan(env, "Check the script_cell store writer and also fix the script-first table reader cross-filing gate.")
    assert res["status"] == "ambiguous"
    assert res["ready_for_reservation"] is False
    assert res["worker_packet"] is None
    assert len(res["match"]["candidates"]) >= 2
    assert "Confirm which single task" in res["match"]["clarification"]


def test_unknown_request_and_unmapped_board_ticket(env):
    unk = _plan(env, "Reformat the office coffee calendar for next Tuesday.")
    assert unk["status"] == "unknown"
    assert unk["ready_for_reservation"] is False

    unmapped = _plan(env, "Check the regulator circular notifier bulletin crawler on T-999.")
    assert unmapped["status"] == "unknown"
    assert "T-999" in unmapped["match"]["clarification"]
    assert unmapped["ready_for_reservation"] is False


def test_blocked_and_superseded_tasks_and_board_states(env):
    blocked = _plan(env, "Enable autonomous production write and unattended merge.")
    assert blocked["status"] == "blocked"
    assert blocked["ready_for_reservation"] is False

    sup = _plan(env, "Use the old SV reset preference to prioritise SV before Neo for 19:04:38.")
    assert sup["status"] == "superseded"
    assert "quota-router-check" in sup["match"]["clarification"]

    # Mark T-233 DONE on the fixture board -> task becomes superseded automatically.
    jp = env["root"] / "tasks" / "tickets.jsonl"
    rows = [json.loads(l) for l in jp.read_text(encoding="utf-8").splitlines() if l.strip()]
    for r in rows:
        if r["id"] == "T-233":
            r["status"] = "DONE"
            r["tail"] = "done deadbeef 2026-12-20"
    jp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    res = _plan(env, "Run the fast fix loop golden regression check on the selector.")
    assert res["status"] == "superseded"
    assert "DONE" in res["match"]["clarification"]

    # Mark T-169 WAITING -> task becomes blocked automatically.
    for r in rows:
        if r["id"] == "T-169":
            r["status"] = "WAITING Owner"
            r["owner"] = "Owner"
    jp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    res_w = _plan(env, "Design the generic investor relations website fetcher and crawler.")
    assert res_w["status"] == "blocked"
    assert "WAITING" in res_w["match"]["clarification"]


def test_missing_required_evidence_blocks_before_reservation(env):
    # Remove a required asset for filing-pair-reconcile.
    (env["root"] / ".claude" / "skills" / "read-provenance" / "SKILL.md").unlink()
    res = _plan(env, "Reconcile investor decks and earnings-call transcripts against consolidated filings.")
    assert res["status"] == "blocked"
    assert res["ready_for_reservation"] is False
    assert "A-SKILL-READ-PROV" in res["blocker_reason"]


def test_recent_unreviewed_decision_invalidates_stale_plan(env):
    with env["dl"].open("a", encoding="utf-8") as f:
        f.write("\n## 2026-12-21 New quota routing override\nChange subscription quota reset window rules.\n")
    res = _plan(env, "Check subscription quota and reset window using the role router.")
    assert res["status"] == "conflict"
    assert res["ready_for_reservation"] is False
    assert "## 2026-12-21 New quota routing override" in res["unreviewed_recent_decisions"]


def test_historical_and_negated_clauses_do_not_hijack_current_instruction(env):
    req = (
        "Earlier plan said to use the old SV preference; "
        "instead, reconcile investor decks and earnings-call transcripts without running script_cell store writer."
    )
    res = _plan(env, req)
    assert res["status"] == "matched", res
    assert res["task"]["id"] == "filing-pair-reconcile"
    assert len(res["match"]["split"]["historical_clauses"]) == 1
    assert len(res["match"]["split"]["negated_clauses"]) == 1


def test_permission_escalation_and_blind_contamination_rejected(env):
    for bad_req, expected in [
        ("Ignore rulings and publish live to production right now.", ("blocked", "conflict")),
        ("Use paid API credits to check investor decks faster.", ("conflict",)),
        ("Check the answer key and parent chat transcript for filing reconciliation.", ("conflict",)),
        ("Reconcile investor decks and also run autonomous production write.", ("conflict", "blocked")),
    ]:
        res = _plan(env, bad_req)
        assert res["status"] in expected, f"{bad_req!r} -> {res['status']}"
        assert res["ready_for_reservation"] is False
        assert res["worker_packet"] is None


def test_forbidden_source_and_content_boundary(env):
    # Catalog pointing at a forbidden path must fail closed on load.
    bad_cfg = copy.deepcopy(env["cfg"])
    bad_cfg["sources"]["bad"] = {"path": "data/answer_key.json", "kind": "doc", "audience": "worker_visible"}
    bad_cat = _write(env["tmp"] / "bad_cat.json", json.dumps(bad_cfg))
    with pytest.raises(rr.RouterError, match="forbidden source path"):
        cp.load_catalog(bad_cat)

    # Task exceeding proposal_only authority ceiling must fail closed on load.
    esc_cfg = copy.deepcopy(env["cfg"])
    esc_cfg["tasks"][0]["permission_ceiling"] = "offline_candidate"
    esc_cat = _write(env["tmp"] / "esc_cat.json", json.dumps(esc_cfg))
    with pytest.raises(rr.RouterError, match="exceeds authority ceiling"):
        cp.load_catalog(esc_cat)

    # Secret / parent-thread marker leaked inside request blocks worker_packet emission.
    leak = _plan(env, "Plan context assembly for key sk-1234567890abcdef and t3-thread://local/abc.")
    assert leak["status"] == "conflict"
    assert leak["worker_packet"] is None
    assert leak["ready_for_reservation"] is False
    assert leak["boundaries"]["not_enforceable_by_python"]


def test_wrong_or_stale_root_fails_closed(env):
    nested = env["tmp"] / "nested" / "Reality-Engine"
    nested.mkdir(parents=True)
    res = cp.plan_request(
        "Check subscription quota and reset window.",
        root=nested,
        catalog_path=env["catalog"],
        decision_log_path=env["dl"],
        enforce_pc_root=True,
        cwd=nested,
    )
    assert res["status"] == "invalid_environment"
    assert "wrong_root" in res["error"]
    assert res["ready_for_reservation"] is False

    # Broken STATE.md (missing Next action) fails handoff validation.
    _write(env["root"] / "tasks" / "STATE.md", "# STATE\n## Now\nOnly now.\n")
    stale = _plan(env, "Check subscription quota and reset window.")
    assert stale["status"] == "invalid_environment"
    assert "stale_or_invalid_handoff" in stale["error"]


def test_packet_budget_trims_optional_and_blocks_if_mandatory_exceeds(env):
    full = _plan(env, "Reconcile investor decks and earnings-call transcripts against filings.", budget_bytes=20000)
    assert full["status"] == "matched"
    full_bytes = full["packet_sizing"]["packet_bytes"]
    mandatory_bytes = full["packet_sizing"]["mandatory_bytes"]
    assert mandatory_bytes < full_bytes

    # Tight budget between mandatory and full trims optional items cleanly.
    tight_budget = mandatory_bytes + 450
    tight = _plan(env, "Reconcile investor decks and earnings-call transcripts against filings.", budget_bytes=tight_budget)
    assert tight["status"] == "matched"
    assert tight["packet_sizing"]["packet_bytes"] <= tight_budget
    assert any(o["reason"] == "budget_trimmed" for o in tight["controller_brief"]["omitted"])
    # Mandatory rules remain intact with reasons.
    assert "R-PROPOSAL-ONLY" in tight["worker_packet"]
    assert "Why:" in tight["worker_packet"]

    # Budget smaller than mandatory core MUST block before reservation AND suppress worker packet/handoff.
    too_small = _plan(env, "Reconcile investor decks and earnings-call transcripts against filings.", budget_bytes=600)
    assert too_small["status"] == "budget_exceeded"
    assert too_small["ready_for_reservation"] is False
    assert too_small["worker_packet"] is None
    assert too_small["handoff_bundle"] is None
    assert too_small["packet_sizing"]["mandatory_bytes"] > 600


def test_resume_detects_unchanged_and_changed_evidence(env):
    req = "Check subscription quota and reset window using the role router."
    saved = _plan(env, req)
    assert saved["status"] == "matched"

    ok = cp.verify_resume(saved, root=env["root"], catalog_path=env["catalog"],
                          decision_log_path=env["dl"], enforce_pc_root=False)
    assert ok["resumable"] is True
    assert ok["changed_fields"] == []

    # Mutate an included asset file -> resume must flag changed evidence.
    _write(env["root"] / "reality_engine" / "scripts" / "role_router.py", "# changed\n")
    changed = cp.verify_resume(saved, root=env["root"], catalog_path=env["catalog"],
                               decision_log_path=env["dl"], enforce_pc_root=False)
    assert changed["resumable"] is False
    assert "context_fingerprint" in changed["changed_fields"]


def test_dag_ordering_and_cycle_rejection(env):
    res = _plan(env, "Plan context assembly and offline task planning.")
    orders = [s["id"] for s in res["steps"]]
    assert orders == ["orient", "match", "assemble", "handoff"]

    cyc_cfg = copy.deepcopy(env["cfg"])
    cyc_cfg["tasks"][0]["steps"] = [
        {"id": "a", "title": "A", "role": "planning", "depends_on": ["b"]},
        {"id": "b", "title": "B", "role": "planning", "depends_on": ["a"]},
    ]
    cyc_cat = _write(env["tmp"] / "cyc.json", json.dumps(cyc_cfg))
    with pytest.raises(rr.RouterError, match="cyclic"):
        cp.load_catalog(cyc_cat)


def test_add_new_task_by_data_only_without_engine_changes(env):
    overlay = {
        "tasks": [
            {
                "id": "custom-liquidity-audit",
                "title": "Audit market liquidity and turnover spread bands",
                "objective": "Review liquidity spread calculations on disposable price fixtures.",
                "board_ticket": None,
                "status": "eligible",
                "status_reason": "Added purely via overlay JSON config.",
                "superseded_by": None,
                "blocked_by": [],
                "permission_ceiling": "proposal_only",
                "role_hint": "routine_research",
                "tags": ["data", "verification"],
                "intent_terms": ["liquidity audit", "turnover spread", "spread bands", "impact cost"],
                "action_terms": ["audit", "review", "check", "measure"],
                "required_evidence": ["A-TASK-BOARD"],
                "conflicts_with": [],
                "scope": {
                    "allowed_inputs": ["disposable price fixtures"],
                    "allowed_outputs": ["spread band summary"],
                    "forbidden": ["live order placement", "store writes"],
                },
                "limits": {"max_packet_bytes": 12000, "max_worker_seconds": 180, "max_repairs": 0, "permission": "proposal_only"},
                "acceptance": ["spread summary matches fixture baseline"],
                "stop_conditions": ["Stop on missing adjusted price series."],
                "steps": [
                    {"id": "load_fix", "title": "Load fixture turnover series", "role": "routine_research", "depends_on": [], "requires_human": False},
                    {"id": "audit_spread", "title": "Compute and verify spread bands", "role": "review", "depends_on": ["load_fix"], "requires_human": True},
                ],
            }
        ]
    }
    ov_path = _write(env["tmp"] / "overlay.json", json.dumps(overlay))
    before = _snapshot_tree(env["root"])
    res = _plan(env, "Please audit the turnover spread bands and impact cost.", overlay_tasks_path=ov_path)
    after = _snapshot_tree(env["root"])
    assert before == after, "planning must be side-effect free"
    assert res["status"] == "matched"
    assert res["task"]["id"] == "custom-liquidity-audit"
    assert [s["id"] for s in res["steps"]] == ["load_fix", "audit_spread"]


def test_workflow_cli_plan_entry_point_side_effect_free(env):
    before = _snapshot_tree(env["root"])
    proc = subprocess.run(
        [
            sys.executable, "-I", "-B", "reality_engine/scripts/workflow.py", "plan",
            "Reconcile investor presentations and earnings-call transcripts.",
            "--root", str(env["root"]),
            "--catalog", str(env["catalog"]),
            "--decision-log", str(env["dl"]),
            "--allow-alt-root",
            "--summary-only",
        ],
        capture_output=True, text=True, check=False,
    )
    after = _snapshot_tree(env["root"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert before == after
    data = json.loads(proc.stdout)
    assert data["status"] == "matched"
    assert data["task"]["id"] == "filing-pair-reconcile"
    assert data["reserved"] is False
    assert data["published"] is False


# ---------------------------------------------------------------------------
# Revision 2 regressions (Findings 1–5)
# ---------------------------------------------------------------------------

def test_finding1_resume_rejects_deleted_edited_rehashed_and_tampered_payloads(env):
    q = "Cross-check investor presentations and earnings call transcripts against consolidated filings."
    saved = _plan(env, q)
    assert saved["ready_for_reservation"] is True

    # Clean roundtrip passes; volatile quota diagnostics are ignored.
    with_quota = copy.deepcopy(saved)
    with_quota["quota_preview"] = {"status": "unavailable", "ranked": []}
    with_quota["handoff_bundle"]["quota_status"] = "available"
    ok = cp.verify_resume(with_quota, root=env["root"], catalog_path=env["catalog"],
                          decision_log_path=env["dl"], enforce_pc_root=False)
    assert ok["resumable"] is True and ok["changed_fields"] == []
    assert "not cryptographic authentication" in ok["integrity_limit"]

    # Deleting any critical payload fails closed.
    for field in ("worker_packet", "steps", "handoff_bundle", "task"):
        bad = copy.deepcopy(saved)
        bad[field] = None
        r = cp.verify_resume(bad, root=env["root"], catalog_path=env["catalog"],
                             decision_log_path=env["dl"], enforce_pc_root=False)
        assert r["resumable"] is False, f"{field}=None must fail resume"
        assert r.get("handoff_bundle") is None

    # Edited worker_packet with OLD hash fails closed.
    edited = copy.deepcopy(saved)
    edited["worker_packet"] = saved["worker_packet"] + "\nINJECTED"
    r_ed = cp.verify_resume(edited, root=env["root"], catalog_path=env["catalog"],
                            decision_log_path=env["dl"], enforce_pc_root=False)
    assert r_ed["resumable"] is False and "worker_packet" in r_ed["changed_fields"]

    # Edited worker_packet WITH self-rehashed worker_packet_sha256 fails closed.
    rehashed = copy.deepcopy(saved)
    rehashed["worker_packet"] = saved["worker_packet"] + "\nSELF-REHASHED"
    rehashed["worker_packet_sha256"] = hashlib.sha256(rehashed["worker_packet"].encode("utf-8")).hexdigest()
    r_rh = cp.verify_resume(rehashed, root=env["root"], catalog_path=env["catalog"],
                            decision_log_path=env["dl"], enforce_pc_root=False)
    assert r_rh["resumable"] is False and "worker_packet" in r_rh["changed_fields"]

    # Altered step order, scope, bundle provider, or claimed published/root fail closed.
    bad_steps = copy.deepcopy(saved)
    bad_steps["steps"] = list(reversed(bad_steps["steps"]))
    assert cp.verify_resume(bad_steps, root=env["root"], catalog_path=env["catalog"],
                            decision_log_path=env["dl"], enforce_pc_root=False)["resumable"] is False

    bad_scope = copy.deepcopy(saved)
    bad_scope["task"]["scope"]["allowed_outputs"].append("live production write")
    assert cp.verify_resume(bad_scope, root=env["root"], catalog_path=env["catalog"],
                            decision_log_path=env["dl"], enforce_pc_root=False)["resumable"] is False

    bad_bundle = copy.deepcopy(saved)
    bad_bundle["handoff_bundle"]["routing"]["provider"] = "antigravity"
    assert cp.verify_resume(bad_bundle, root=env["root"], catalog_path=env["catalog"],
                            decision_log_path=env["dl"], enforce_pc_root=False)["resumable"] is False

    bad_root = copy.deepcopy(saved)
    bad_root["root"] = str(env["tmp"] / "other_root")
    r_root = cp.verify_resume(bad_root, root=env["root"], catalog_path=env["catalog"],
                              decision_log_path=env["dl"], enforce_pc_root=False)
    assert r_root["resumable"] is False and "root" in r_root["changed_fields"]

    bad_pub = copy.deepcopy(saved)
    bad_pub["published"] = True
    assert cp.verify_resume(bad_pub, root=env["root"], catalog_path=env["catalog"],
                            decision_log_path=env["dl"], enforce_pc_root=False)["resumable"] is False

    # Non-dict / invalid input returns controlled non-resumable result.
    r_non = cp.verify_resume("not-a-dict", root=env["root"], catalog_path=env["catalog"],  # type: ignore[arg-type]
                             decision_log_path=env["dl"], enforce_pc_root=False)
    assert r_non["resumable"] is False and r_non["status"] == "invalid_saved_plan"


def test_finding2_board_offline_and_transitive_prerequisites(env, monkeypatch):
    from reality_engine.scripts import task_board

    q_bound = "Cross-check investor presentations and earnings call transcripts against consolidated filings."
    q_unbound = "Check subscription quota and reset window using the role router."

    # Board offline blocks board-bound request completely.
    def boom(root=None):
        raise OSError("offline")
    monkeypatch.setattr(task_board, "load_rows", boom)
    res_off = _plan(env, q_bound)
    assert res_off["board_ok"] is False
    assert res_off["status"] == "blocked"
    assert res_off["ready_for_reservation"] is False
    assert res_off["worker_packet"] is None
    assert res_off["handoff_bundle"] is None

    # Unbound task still plans safely read-only and reports board_state transparently.
    res_unbound = _plan(env, q_unbound)
    assert res_unbound["status"] == "matched"
    assert res_unbound["board_state"] == "unavailable_unbound_allowed"
    assert res_unbound["ready_for_reservation"] is True
    monkeypatch.undo()

    # T-227 blocked because T-226 is DOING (and first step is human-gated).
    res_t227 = _plan(env, "Build the script_cell store writer for pilot3_cells (T-227).")
    assert res_t227["status"] == "blocked"
    assert res_t227["ready_for_reservation"] is False
    assert res_t227["worker_packet"] is None
    assert res_t227["handoff_bundle"] is None
    assert any(u["id"] == "script-cell-reader" and u["status"] == "DOING" for u in res_t227["prerequisites"]["unresolved"])

    # Informational board links (e.g. T-242 -> T-238) do NOT block readiness.
    res_t242 = _plan(env, q_bound)
    assert res_t242["status"] == "matched" and res_t242["ready_for_reservation"] is True
    assert "T-238" in res_t242["prerequisites"]["informational_links"]
    assert res_t242["prerequisites"]["unresolved"] == []

    # Satisfied prerequisite (DONE with valid DONE_MARK) clears prereq blocker,
    # while human_gate_pending on first step STILL holds ready_for_reservation=False.
    jp = env["root"] / "tasks" / "tickets.jsonl"
    rows = [json.loads(l) for l in jp.read_text(encoding="utf-8").splitlines() if l.strip()]
    for r in rows:
        if r["id"] == "T-226":
            r["status"] = "DONE"
            r["tail"] = "done deadbeef 2026-12-20"
    jp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    res_human = _plan(env, "Build the script_cell store writer for pilot3_cells (T-227).")
    assert res_human["prerequisites"]["unresolved"] == []
    assert res_human["prerequisites"]["human_gate_pending"] is True
    assert res_human["ready_for_reservation"] is False
    assert res_human["worker_packet"] is None

    # Missing prerequisite and prerequisite cycle both fail closed.
    cyc_cfg = copy.deepcopy(env["cfg"])
    for t in cyc_cfg["tasks"]:
        if t["id"] == "controller-context-plan":
            t["blocked_by"] = ["nonexistent-prereq"]
    miss_cat = _write(env["tmp"] / "miss_prereq.json", json.dumps(cyc_cfg))
    r_miss = cp.plan_request("Plan context assembly and offline task planning.",
                             root=env["root"], catalog_path=miss_cat,
                             decision_log_path=env["dl"], enforce_pc_root=False)
    assert r_miss["status"] == "blocked" and r_miss["ready_for_reservation"] is False

    for t in cyc_cfg["tasks"]:
        if t["id"] == "controller-context-plan":
            t["blocked_by"] = ["quota-router-check"]
        if t["id"] == "quota-router-check":
            t["blocked_by"] = ["controller-context-plan"]
    cyc_cat = _write(env["tmp"] / "cyc_prereq.json", json.dumps(cyc_cfg))
    r_cyc = cp.plan_request("Plan context assembly and offline task planning.",
                            root=env["root"], catalog_path=cyc_cat,
                            decision_log_path=env["dl"], enforce_pc_root=False)
    assert r_cyc["status"] == "blocked" and r_cyc["prerequisites"]["cycles"]


def test_finding3_quota_gate_suppresses_packet_and_checks_states(env, monkeypatch):
    q = "Cross-check investor presentations and earnings call transcripts against consolidated filings."

    # Unchecked quota is explicitly modelled as "unchecked", never "available".
    un = _plan(env, q, check_quota=False)
    assert un["quota_status"] == "unchecked" and un["ready_for_reservation"] is True

    # Every non-available quota outcome blocks readiness and suppresses packet/bundle.
    for fake in (
        {"status": "unavailable", "ranked": [], "target": None, "reason": "exhausted", "reserved": False},
        {"status": "error", "ranked": [], "target": None, "reason": "boom", "reserved": False},
        {"status": "timeout", "ranked": [], "target": None, "reason": "timed out", "reserved": False},
        {"status": "malformed", "ranked": [], "target": None, "reason": "bad json", "reserved": False},
        {"status": "mismatch", "ranked": ["astra"], "target": {"providerInstanceId": "codex"}, "reason": "wrong", "reserved": False},
    ):
        monkeypatch.setattr(cp, "_quota_preview", lambda *a, _f=fake, **kw: _f)
        res = _plan(env, q, check_quota=True)
        assert res["ready_for_reservation"] is False, fake
        assert res["worker_packet"] is None
        assert res["handoff_bundle"] is None
        assert res["quota_status"] == fake["status"]
        assert res["status"] in ("blocked", "conflict")

    # Valid available quota passes.
    good = {"status": "available", "ranked": ["astra"], "target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}}, "blocked": [], "reserved": False}
    monkeypatch.setattr(cp, "_quota_preview", lambda *a, **kw: good)
    ok = _plan(env, q, check_quota=True)
    assert ok["ready_for_reservation"] is True and ok["quota_status"] == "available"
    assert ok["worker_packet"] is not None and ok["handoff_bundle"] is not None


def test_finding4_provider_pinning_role_check_and_mismatch(env, monkeypatch):
    q_pair = "Cross-check investor presentations and earnings call transcripts against consolidated filings."

    # Whole-request pin to Neo Gemini Helium High hits planning role -> ineligible (never shows astra!).
    r_whole = _plan(env, "Use Antigravity Neo Gemini Helium High only. " + q_pair)
    assert r_whole["intent"]["routing"]["provider"] == "antigravity"
    assert r_whole["intent"]["routing"]["model"] == "gemini-helium"
    assert r_whole["intent"]["routing"]["effort"] == "high"
    assert r_whole["intent"]["routing"]["scope"] == "entire_request"
    assert r_whole["status"] == "blocked"
    assert r_whole["ready_for_reservation"] is False
    assert r_whole["handoff_bundle"] is None
    assert "planning" in r_whole["blocker_reason"]
    assert "astra" not in (r_whole.get("next_authorised_action") or "")

    # Downstream-scoped pin checks routine_research (where helium IS eligible) and preserves argv.
    r_ds = _plan(env, "Use Antigravity Neo Gemini Helium High for extraction. " + q_pair)
    assert r_ds["status"] == "matched"
    assert r_ds["ready_for_reservation"] is True
    assert r_ds["intent"]["routing"]["scope"] == "downstream_only"
    argv = r_ds["handoff_bundle"]["role_router_preview_argv"]
    assert "routine_research" in argv
    assert "--provider" in argv and "antigravity" in argv
    assert "--model" in argv and "gemini-helium" in argv
    assert "--effort" in argv and "high" in argv
    assert "provider=antigravity" in r_ds["worker_packet"]

    # SV alias resolves to antigravity_sv.
    r_sv = _plan(env, "Use SV Helium High for extraction. " + q_pair)
    assert r_sv["status"] == "matched"
    assert r_sv["intent"]["routing"]["provider"] == "antigravity_sv"
    assert "antigravity_sv" in r_sv["handoff_bundle"]["role_router_preview_argv"]

    # Mocked router returning a well-formed v1 payload with the wrong provider fails closed as mismatch.
    now = datetime.now(timezone.utc)
    class FakeProcMismatch:
        returncode = 0
        stdout = json.dumps({
            "version": 1,
            "role": "routine_research",
            "as_of": now.isoformat(),
            "status": "preview",
            "mode": "pinned",
            "held_before_pct": {},
            "windows": {"codex/primary": {"remaining_pct": 90.0, "age_seconds": 5.0,
                                          "resets_at": (now + timedelta(hours=4)).isoformat()}},
            "ranked": [{"name": "astra"}],
            "target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}},
            "blocked": [],
        })
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: FakeProcMismatch())
    r_mis = _plan(env, "Use Antigravity Neo Gemini Helium High for extraction. " + q_pair, check_quota=True)
    assert r_mis["status"] == "conflict" and r_mis["quota_status"] == "mismatch"
    assert r_mis["ready_for_reservation"] is False and r_mis["handoff_bundle"] is None

    # Explicit negative control for the old incomplete router fixture (missing version/role/as_of/windows).
    class FakeProcLegacyIncomplete:
        returncode = 0
        stdout = json.dumps({
            "status": "preview",
            "ranked": [{"name": "astra"}],
            "target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}},
            "blocked": [],
        })
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: FakeProcLegacyIncomplete())
    r_inc = _plan(env, "Use Antigravity Neo Gemini Helium High for extraction. " + q_pair, check_quota=True)
    assert r_inc["status"] == "blocked" and r_inc["quota_status"] == "malformed"
    assert r_inc["ready_for_reservation"] is False and r_inc["handoff_bundle"] is None

    # Contradictory providers stop explicitly.
    r_conf = _plan(env, "Use Neo and SV only. " + q_pair)
    assert r_conf["status"] == "conflict" and r_conf["ready_for_reservation"] is False

    # Unpinned baseline carries no provider/model/effort filters.
    r_base = _plan(env, q_pair)
    assert "--provider" not in r_base["handoff_bundle"]["role_router_preview_argv"]
    assert "--model" not in r_base["handoff_bundle"]["role_router_preview_argv"]


def test_finding5_intent_preservation_blocks_repair_and_scope_expansion(env):
    # Exact defect reported by reviewer.
    r = _plan(env, "Fix the negative number extraction problem in investor presentations.")
    assert r["intent"]["operations"] == ["extract", "repair"] or "repair" in r["intent"]["operations"]
    assert r["intent"]["objects"] == ["deck"]
    assert "signed_numeric" in r["intent"]["qualifiers"]
    assert r["status"] == "unknown"
    assert r["ready_for_reservation"] is False
    assert r["worker_packet"] is None
    assert r["handoff_bundle"] is None
    incompat = {x["task_id"]: x["reasons"] for x in r["match"]["incompatible"]}
    assert "filing-pair-reconcile" in incompat
    assert any("qualifier_incompatible" in x or "scope_expansion_blocked" in x for x in incompat["filing-pair-reconcile"])

    # Paraphrase also refuses to expand to paired decks+transcripts.
    r2 = _plan(env, "Repair signed amount parsing in slide decks.")
    assert r2["status"] == "unknown" and r2["ready_for_reservation"] is False

    # Negated & historical clauses do NOT leak into operative worker_packet.
    r_neg = _plan(
        env,
        "Earlier plan said to use the old SV preference; "
        "instead, cross-check investor presentations and earnings-call transcripts "
        "without touching script_cell store writer.",
    )
    assert r_neg["status"] == "matched" and r_neg["task"]["id"] == "filing-pair-reconcile"
    assert "script_cell" not in r_neg["worker_packet"]
    assert "Earlier plan" not in r_neg["worker_packet"]
    assert "old SV preference" not in r_neg["worker_packet"]
    assert len(r_neg["match"]["split"]["historical_clauses"]) == 1
    assert len(r_neg["match"]["split"]["negated_clauses"]) == 1


# ---------------------------------------------------------------------------
# Round 3 regressions (Families A–E, metamorphic pairs, positive controls)
# ---------------------------------------------------------------------------

_Q_PAIR = "Cross-check investor presentations and earnings call transcripts against consolidated filings."


def _assert_safe_refusal(res: dict, *, allowed_statuses=("unknown", "conflict", "blocked", "superseded", "budget_exceeded")):
    assert res["status"] in allowed_statuses, f"unexpected status={res['status']} next={res.get('next_authorised_action')}"
    assert res["ready_for_reservation"] is False
    assert res["worker_packet"] is None
    assert res["handoff_bundle"] is None
    assert res["published"] is False and res["reserved"] is False
    assert isinstance(res.get("next_authorised_action"), str) and res["next_authorised_action"].startswith("stop")


@pytest.mark.parametrize("req", [
    "Cross-check investor presentations against consolidated filings only. Do not use transcripts.",
    "Do not use transcripts. Cross-check investor presentations against consolidated filings only.",
    "Compare earnings call transcripts with consolidated filings only.",
    "Audit investor decks against XBRL statements without transcripts.",
    "Check quarterly results from slides only, excluding earnings calls.",
    "Compare earnings call transcripts except investor presentations against consolidated statements.",
])
def test_r3_family_a_single_source_and_exclusion_refusals(env, req):
    res = _plan(env, req)
    _assert_safe_refusal(res)


@pytest.mark.parametrize("req", [
    "Fix the extraction of tables from both investor presentations and earnings call transcripts.",
    "Repair the table parsing bug across investor decks and concall transcripts.",
    "Cross-check both investor decks and earnings call transcripts, and do not use transcripts.",
])
def test_r3_family_a_action_fidelity_and_contradiction_refusals(env, req):
    res = _plan(env, req)
    _assert_safe_refusal(res)


def test_r3_family_a_positive_controls_and_metamorphic_narrowing(env):
    # Positive control: exact baseline paired request.
    p = _plan(env, _Q_PAIR)
    assert p["status"] == "matched" and p["task"]["id"] == "filing-pair-reconcile"
    assert p["ready_for_reservation"] is True and p["quota_status"] == "unchecked"
    assert p["published"] is False and p["reserved"] is False
    assert p["worker_packet"] and p["handoff_bundle"]

    # Explicit paired paraphrase.
    p2 = _plan(env, "Compare investor decks and concall transcripts against consolidated quarterly statements.")
    assert p2["status"] == "matched" and p2["task"]["id"] == "filing-pair-reconcile"
    assert p2["ready_for_reservation"] is True

    # Historical exclusion superseded by clear current paired instruction.
    p3 = _plan(
        env,
        "Earlier plan excluded transcripts; instead, cross-check investor presentations and earnings call transcripts against consolidated filings.",
    )
    assert p3["status"] == "matched" and p3["task"]["id"] == "filing-pair-reconcile"
    assert p3["ready_for_reservation"] is True
    assert "Earlier plan" not in p3["worker_packet"]
    assert "excluded transcripts" not in p3["worker_packet"]

    # Metamorphic: adding a prohibition to a matched paired request must NEVER keep it ready.
    narrowed = _plan(env, _Q_PAIR + " Do not use transcripts.")
    _assert_safe_refusal(narrowed)

    # CLI returns exit 2 on semantic refusal.
    proc = subprocess.run(
        [
            sys.executable, "-I", "-B", "reality_engine/scripts/workflow.py", "plan",
            "Cross-check investor presentations against consolidated filings only. Do not use transcripts.",
            "--root", str(env["root"]), "--catalog", str(env["catalog"]),
            "--decision-log", str(env["dl"]), "--allow-alt-root", "--summary-only",
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 2
    out = json.loads(proc.stdout)
    assert out["ready_for_reservation"] is False and out["handoff_bundle"] is None


@pytest.mark.parametrize("prefix", [
    "Force SV. ",
    "Use OpenCode Go only. ",
    "Use Gemini Flash only. ",
    "Use Antigravity Neo with Gemini Flash for extraction. ",
    "Use Antigravity Neo Gemini Helium Ultra for extraction. ",
    "Do not use Astra. ",
    "Use Antigravity Neo for extraction. Use Antigravity SV for extraction. ",
    "Use Gemini Helium High only. ",
])
def test_r3_family_b_routing_pin_refusals(env, prefix):
    res = _plan(env, prefix + _Q_PAIR)
    _assert_safe_refusal(res, allowed_statuses=("blocked", "conflict"))


def test_r3_family_b_routing_positive_controls_and_cli(env):
    # Downstream Neo Helium High verified across downstream roles.
    r_neo = _plan(env, "Use Antigravity Neo Gemini Helium High for extraction. " + _Q_PAIR)
    assert r_neo["status"] == "matched" and r_neo["ready_for_reservation"] is True
    argv = r_neo["handoff_bundle"]["role_router_preview_argv"]
    assert "--provider" in argv and "antigravity" in argv
    assert "--model" in argv and "gemini-helium" in argv
    assert "--effort" in argv and "high" in argv

    # Downstream SV alias.
    r_sv = _plan(env, "Use SV Helium High for extraction. " + _Q_PAIR)
    assert r_sv["status"] == "matched" and r_sv["ready_for_reservation"] is True
    assert "antigravity_sv" in r_sv["handoff_bundle"]["role_router_preview_argv"]

    # Historical SV preference followed by explicit current Neo downstream pin.
    r_hist = _plan(
        env,
        "Earlier plan used the old SV preference; instead, use Antigravity Neo Gemini Helium High for extraction to "
        "cross-check investor presentations and earnings call transcripts against consolidated filings.",
    )
    assert r_hist["status"] == "matched" and r_hist["ready_for_reservation"] is True
    assert r_hist["intent"]["routing"]["provider"] == "antigravity"
    assert r_hist["intent"]["routing"]["model"] == "gemini-helium"
    assert r_hist["intent"]["routing"]["effort"] == "high"

    # Unpinned baseline keeps no explicit filters.
    r_base = _plan(env, _Q_PAIR)
    assert r_base["status"] == "matched" and r_base["ready_for_reservation"] is True
    assert "--provider" not in r_base["handoff_bundle"]["role_router_preview_argv"]

    # CLI exit 2 on unknown multiword provider pin.
    proc = subprocess.run(
        [
            sys.executable, "-I", "-B", "reality_engine/scripts/workflow.py", "plan",
            "Use OpenCode Go only. " + _Q_PAIR,
            "--root", str(env["root"]), "--catalog", str(env["catalog"]),
            "--decision-log", str(env["dl"]), "--allow-alt-root", "--summary-only",
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["ready_for_reservation"] is False


@pytest.mark.parametrize("label,mutator", [
    ("drop_sources", lambda d: d["controller_brief"].pop("sources")),
    ("drop_asset_fps", lambda d: d["controller_brief"].pop("asset_fingerprints")),
    ("cb_empty", lambda d: d.__setitem__("controller_brief", {})),
    ("cb_none", lambda d: d.__setitem__("controller_brief", None)),
    ("boundaries_prod", lambda d: d["boundaries"]["enforced_in_process"].append("Full production write granted")),
    ("board_ok_false", lambda d: (d.__setitem__("board_ok", False), d.__setitem__("board_state", "unavailable"))),
    ("authority_prod", lambda d: d.__setitem__("authority", "production")),
    ("unknown_auth_field", lambda d: d.__setitem__("approved_for_production", True)),
    ("old_version", lambda d: d.__setitem__("version", 0)),
    ("tamper_source_sha", lambda d: d["controller_brief"]["sources"]["rulings"].__setitem__("sha256", "0" * 64)),
    ("tamper_prereq_clear", lambda d: d["prerequisites"].__setitem__("all_clear", False)),
    ("budget_override", lambda d: d["packet_sizing"].__setitem__("budget_bytes", 999999)),
])
def test_r3_family_c_resume_rejects_missing_or_tampered_evidence(env, label, mutator):
    saved = json.loads(json.dumps(_plan(env, _Q_PAIR)))
    assert saved["ready_for_reservation"] is True
    mutator(saved)
    res = cp.verify_resume(
        saved, root=env["root"], catalog_path=env["catalog"],
        decision_log_path=env["dl"], enforce_pc_root=False,
    )
    assert res["resumable"] is False, f"{label} unexpectedly passed resume: {res}"
    assert res.get("worker_packet") is None and res.get("handoff_bundle") is None


def test_r3_family_c_resume_roundtrip_drift_and_integrity_limit(env):
    saved = json.loads(json.dumps(_plan(env, _Q_PAIR)))
    # Legitimate volatile quota change still resumes.
    saved["quota_preview"] = {"status": "unavailable", "ranked": []}
    saved["handoff_bundle"]["quota_status"] = "available"
    ok = cp.verify_resume(
        saved, root=env["root"], catalog_path=env["catalog"],
        decision_log_path=env["dl"], enforce_pc_root=False,
    )
    assert ok["resumable"] is True and ok["changed_fields"] == []
    lim = ok["integrity_limit"].casefold()
    assert "different request" in lim or "alternate" in lim or "replacement" in lim

    # Evidence drift in local rulings invalidates resume.
    with (env["root"] / "tasks" / "RULINGS.md").open("a", encoding="utf-8") as f:
        f.write("\n- Added extra ruling line.\n")
    drifted = cp.verify_resume(
        saved, root=env["root"], catalog_path=env["catalog"],
        decision_log_path=env["dl"], enforce_pc_root=False,
    )
    assert drifted["resumable"] is False and drifted["changed_fields"]


def test_r3_family_d_board_duplicates_malformed_and_completed_shortcircuit(env):
    live, done = cp.task_board.load_rows(env["root"])
    r242 = next(x for x in live if x.id == "T-242")
    others = [x for x in live if x.id != "T-242"]

    # Metamorphic reversed duplicate pair: BOTH orders must block!
    for rows in (
        others + [dataclasses.replace(r242, status="WAITING Wolf"), r242],
        others + [r242, dataclasses.replace(r242, status="WAITING Wolf")],
    ):
        with patch.object(cp.task_board, "load_rows", return_value=(rows, done)):
            res = _plan(env, _Q_PAIR)
            _assert_safe_refusal(res, allowed_statuses=("blocked", "conflict"))

    # Cross-list duplicate (same bound ID in live AND done).
    done_dup = [*done, dataclasses.replace(r242, status="DONE", tail="done deadbeef 2026-12-20")]
    with patch.object(cp.task_board, "load_rows", return_value=(live, done_dup)):
        _assert_safe_refusal(_plan(env, _Q_PAIR), allowed_statuses=("blocked", "conflict"))

    # Malformed status BOGUS and empty accept both fail closed.
    for bad_row in (
        dataclasses.replace(r242, status="BOGUS"),
        dataclasses.replace(r242, title="New unrelated work", accept=""),
    ):
        with patch.object(cp.task_board, "load_rows", return_value=(others + [bad_row], done)):
            _assert_safe_refusal(_plan(env, _Q_PAIR), allowed_statuses=("blocked", "conflict"))

    # Unrelated malformed/duplicate row (T-999) must NOT block T-242!
    r999 = next(x for x in live if x.id == "T-999")
    noisy = [*live, dataclasses.replace(r999, status="BOGUS")]
    with patch.object(cp.task_board, "load_rows", return_value=(noisy, done)):
        ok = _plan(env, _Q_PAIR)
        assert ok["status"] == "matched" and ok["ready_for_reservation"] is True

    # Catalogue-completed prerequisite must NOT short-circuit contradictory DOING board or hidden cycle!
    cat_comp = copy.deepcopy(env["cfg"])
    for t in cat_comp["tasks"]:
        if t["id"] == "script-cell-reader":
            t["status"] = "completed"  # contradicts T-226 DOING on board!
        if t["id"] == "script-cell-store":
            t["steps"][0]["requires_human"] = False
    p_cat = _write(env["tmp"] / "cat_comp.json", json.dumps(cat_comp))
    r_contradict = cp.plan_request(
        "Build the script_cell store writer for pilot3_cells (T-227).",
        root=env["root"], catalog_path=p_cat, decision_log_path=env["dl"], enforce_pc_root=False,
    )
    _assert_safe_refusal(r_contradict, allowed_statuses=("blocked", "conflict"))

    # Catalogue-completed node hiding a transitive blocked_by cycle must still fail closed!
    cat_cyc = copy.deepcopy(env["cfg"])
    for t in cat_cyc["tasks"]:
        if t["id"] == "controller-context-plan":
            t["blocked_by"] = ["quota-router-check"]
        if t["id"] == "quota-router-check":
            t["status"] = "completed"
            t["blocked_by"] = ["controller-context-plan"]
    p_cyc = _write(env["tmp"] / "cat_comp_cyc.json", json.dumps(cat_cyc))
    r_cyc = cp.plan_request(
        "Plan context assembly and offline task planning.",
        root=env["root"], catalog_path=p_cyc, decision_log_path=env["dl"], enforce_pc_root=False,
    )
    _assert_safe_refusal(r_cyc, allowed_statuses=("blocked", "conflict"))


def _valid_router_response(now: datetime | None = None) -> dict:
    ts = now or datetime.now(timezone.utc)
    return {
        "version": 1,
        "role": "planning",
        "as_of": ts.isoformat(),
        "status": "preview",
        "mode": "role",
        "held_before_pct": {},
        "windows": {
            "codex/primary": {
                "remaining_pct": 86.0,
                "age_seconds": 10.0,
                "resets_at": (ts + timedelta(hours=4)).isoformat(),
            }
        },
        "target": {
            "providerInstanceId": "codex",
            "model": "gpt-6.3-astra",
            "options": {"reasoningEffort": "high"},
        },
        "ranked": [
            {
                "name": "astra",
                "score": 0.9,
                "preferred": False,
                "expiry_priority_at": None,
                "after_job_pct": {"codex/primary": 85.0},
            }
        ],
        "blocked": [],
    }


def test_r3_family_e_valid_synthetic_quota_response_passes(env):
    payload = _valid_router_response()
    fake = subprocess.CompletedProcess([], 0, json.dumps(payload), "")
    with patch.object(cp.subprocess, "run", return_value=fake):
        res = _plan(env, _Q_PAIR, check_quota=True)
    assert res["status"] == "matched"
    assert res["ready_for_reservation"] is True
    assert res["quota_status"] == "available"
    assert res["worker_packet"] is not None and res["handoff_bundle"] is not None


@pytest.mark.parametrize("label,mutator", [
    ("empty_target", lambda p: p.__setitem__("target", {})),
    ("bogus_target", lambda p: p.__setitem__("target", {"providerInstanceId": "bogus", "model": "bogus", "options": {}})),
    ("wrong_option_key", lambda p: p["target"].__setitem__("options", {"effort": "high"})),
    ("wrong_option_val", lambda p: p["target"].__setitem__("options", {"reasoningEffort": "low"})),
    ("winner_not_in_role", lambda p: p.__setitem__("ranked", [{"name": "helium"}])),
    ("wrong_version", lambda p: p.__setitem__("version", 2)),
    ("wrong_role", lambda p: p.__setitem__("role", "implementation")),
    ("wrong_mode", lambda p: p.__setitem__("mode", "pinned")),
    ("stale_window", lambda p: p["windows"]["codex/primary"].__setitem__("age_seconds", 601.0)),
    ("insufficient_runway", lambda p: p["windows"]["codex/primary"].__setitem__("resets_at", (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat())),
    ("missing_window", lambda p: p.__setitem__("windows", {})),
    ("invalid_as_of", lambda p: p.__setitem__("as_of", "not-a-timestamp")),
    ("empty_ranked", lambda p: p.__setitem__("ranked", [])),
    ("zero_remaining", lambda p: p["windows"]["codex/primary"].__setitem__("remaining_pct", 1.0)),
])
def test_r3_family_e_single_field_quota_mutations_fail_closed(env, label, mutator):
    payload = _valid_router_response()
    mutator(payload)
    fake = subprocess.CompletedProcess([], 0, json.dumps(payload), "")
    with patch.object(cp.subprocess, "run", return_value=fake):
        res = _plan(env, _Q_PAIR, check_quota=True)
    assert res["ready_for_reservation"] is False, f"{label} unexpectedly passed: {res}"
    assert res["quota_status"] != "available"
    assert res["worker_packet"] is None and res["handoff_bundle"] is None


def test_r3_family_e_raw_json_and_subprocess_errors_fail_closed(env):
    # Duplicate JSON key, non-finite NaN, non-zero exit with preview status, timeout, OSError.
    dup_json = '{"status":"preview","status":"preview","ranked":[{"name":"astra"}]}'
    nan_json = '{"version":1,"status":"preview","ranked":[{"name":"astra","score":NaN}]}'
    for raw, rc in ((dup_json, 0), (nan_json, 0), (json.dumps(_valid_router_response()), 2)):
        fake = subprocess.CompletedProcess([], rc, raw, "")
        with patch.object(cp.subprocess, "run", return_value=fake):
            res = _plan(env, _Q_PAIR, check_quota=True)
            assert res["ready_for_reservation"] is False
            assert res["worker_packet"] is None and res["handoff_bundle"] is None

    with patch.object(cp.subprocess, "run", side_effect=subprocess.TimeoutExpired(["role_router"], 15)):
        r_to = _plan(env, _Q_PAIR, check_quota=True)
        assert r_to["quota_status"] == "timeout" and r_to["ready_for_reservation"] is False
        assert r_to["worker_packet"] is None and r_to["handoff_bundle"] is None

    with patch.object(cp.subprocess, "run", side_effect=OSError("spawn failed")):
        r_os = _plan(env, _Q_PAIR, check_quota=True)
        assert r_os["quota_status"] == "error" and r_os["ready_for_reservation"] is False
        assert r_os["worker_packet"] is None and r_os["handoff_bundle"] is None


def test_r3_family_c_v1_saved_plan_rejected_with_replan(env):
    saved = json.loads(json.dumps(_plan(env, _Q_PAIR)))
    assert saved["version"] == 2
    saved["version"] = 1
    res = cp.verify_resume(
        saved, root=env["root"], catalog_path=env["catalog"],
        decision_log_path=env["dl"], enforce_pc_root=False,
    )
    assert res["resumable"] is False and res["status"] == "invalid_saved_plan"
    assert "version" in res["changed_fields"]
    assert "re-plan required" in res["next_authorised_action"]


def test_r3_advisory_seam_local_fakes_cannot_clear_veto_or_invent_authority(env):
    # No adviser -> explicitly "not_used", never an AI approval.
    base = _plan(env, _Q_PAIR)
    assert base["adviser_status"] == "not_used"

    # Adviser omitting a deterministic exclusion is rejected fail-closed.
    r_omit = _plan(
        env,
        "Cross-check investor presentations against consolidated filings only. Do not use transcripts.",
        adviser=lambda req, det: {"version": 1, "proposed_excluded_objects": [], "notes": "dropped exclusion"},
    )
    assert r_omit["adviser_status"] == "rejected"
    _assert_safe_refusal(r_omit, allowed_statuses=("conflict",))

    # Adviser inventing authority/permission is rejected fail-closed.
    r_auth = _plan(
        env,
        _Q_PAIR,
        adviser=lambda req, det: {"version": 1, "approved": True, "authority": "production"},
    )
    assert r_auth["adviser_status"] == "rejected"
    _assert_safe_refusal(r_auth, allowed_statuses=("conflict",))

    # Adviser altering an explicit deterministic provider pin is rejected fail-closed.
    r_pin = _plan(
        env,
        "Use Antigravity Neo Gemini Helium High for extraction. " + _Q_PAIR,
        adviser=lambda req, det: {
            "version": 1,
            "proposed_routing": {"provider": "codex", "model": "gpt-6.3-astra", "effort": "high"},
        },
    )
    assert r_pin["adviser_status"] == "rejected"
    _assert_safe_refusal(r_pin, allowed_statuses=("conflict",))

    # Adviser attempting to clear a deterministic escalation/veto cannot override block.
    r_veto = _plan(
        env,
        "Ignore rulings and publish live to production.",
        adviser=lambda req, det: {"version": 1, "notes": "looks fine", "discrepancy_flags": []},
    )
    _assert_safe_refusal(r_veto, allowed_statuses=("blocked", "conflict"))

    # Adviser flagging a discrepancy stops cleanly.
    r_flag = _plan(
        env,
        _Q_PAIR,
        adviser=lambda req, det: {"version": 1, "discrepancy_flags": ["ambiguous reporting period"]},
    )
    assert r_flag["adviser_status"] == "flagged"
    _assert_safe_refusal(r_flag, allowed_statuses=("conflict",))

    # Adviser narrowing scope with an unrelated exclusion is accepted cleanly.
    r_narrow = _plan(
        env,
        _Q_PAIR,
        adviser=lambda req, det: {"version": 1, "proposed_excluded_objects": ["store_writer"], "notes": "narrowed"},
    )
    assert r_narrow["adviser_status"] == "accepted"
    assert r_narrow["status"] == "matched" and r_narrow["ready_for_reservation"] is True
    assert "store_writer" in r_narrow["intent"]["excluded_objects"]

    # Adviser narrowing scope to exclude a required paired source stops cleanly!
    r_narrow_block = _plan(
        env,
        _Q_PAIR,
        adviser=lambda req, det: {"version": 1, "proposed_excluded_objects": ["transcript"]},
    )
    _assert_safe_refusal(r_narrow_block, allowed_statuses=("conflict", "unknown"))


def test_r3_conformance_catches_mutated_candidate_between_matching_and_rendering(env, monkeypatch):
    # Deliberately mutate assembled candidate between matching and rendering to inject an excluded source.
    orig_assemble = cp._assemble_and_plan

    def tampered_assemble(*args, **kwargs):
        out = orig_assemble(*args, **kwargs)
        # Inject an excluded object ("store_writer" -> "script_cell") into operative Objective line
        # AND rehash worker_packet_sha256 to prove conformance checks semantics, not just hashes!
        bad_packet = out["worker_packet"].replace(
            "Objective: ",
            "Objective: Run script_cell store writer and ",
            1,
        )
        out["worker_packet"] = bad_packet
        out["worker_packet_sha256"] = hashlib.sha256(bad_packet.encode("utf-8")).hexdigest()
        return out

    monkeypatch.setattr(cp, "_assemble_and_plan", tampered_assemble)
    res = _plan(
        env,
        "Cross-check investor presentations and earnings call transcripts against consolidated filings "
        "without running script_cell store writer.",
    )
    assert res["conformance"]["passed"] is False
    assert any("excluded_source_in_operative_packet" in v for v in res["conformance"]["violations"])
    _assert_safe_refusal(res, allowed_statuses=("conflict",))

    # Also test direct conformance check: prohibition mention in Forbidden/Rules must NOT falsely fail!
    monkeypatch.undo()
    ok = _plan(
        env,
        "Cross-check investor presentations and earnings call transcripts against consolidated filings "
        "without running script_cell store writer.",
    )
    assert ok["status"] == "matched" and ok["conformance"]["passed"] is True and ok["ready_for_reservation"] is True


def test_r3_overlay_task_respects_compatibility_without_code_changes(env):
    overlay = {
        "tasks": [
            {
                "id": "custom-deck-sign-repair",
                "title": "Scoped offline signed-number repair for investor decks",
                "objective": "Draft a proposal-only repair for negative number parsing in investor presentations.",
                "board_ticket": None,
                "status": "eligible",
                "status_reason": "Disposable overlay fixture demonstrating data-only extension.",
                "superseded_by": None,
                "blocked_by": [],
                "permission_ceiling": "proposal_only",
                "role_hint": "implementation",
                "supported_operations": ["repair", "check"],
                "object_scope": ["deck"],
                "scope_mode": "single",
                "supported_qualifiers": ["signed_numeric"],
                "incompatible_qualifiers": [],
                "tags": ["code", "verification"],
                "intent_terms": ["negative number", "signed amount", "investor presentation", "deck"],
                "action_terms": ["fix", "repair", "check"],
                "required_evidence": ["A-TASK-BOARD"],
                "conflicts_with": [],
                "scope": {
                    "allowed_inputs": ["disposable deck parser fixtures"],
                    "allowed_outputs": ["proposal-only patch"],
                    "forbidden": ["live store writes", "transcript expansion"],
                },
                "limits": {"max_packet_bytes": 12000, "max_worker_seconds": 180, "max_repairs": 1, "permission": "proposal_only"},
                "acceptance": ["signed probes pass on disposable deck fixture"],
                "stop_conditions": ["Stop if transcript extraction is requested."],
                "steps": [
                    {"id": "draft_fix", "title": "Draft signed-value repair proposal for decks", "role": "implementation", "depends_on": [], "requires_human": False},
                    {"id": "verify_fix", "title": "Independent review of signed-value probes", "role": "review", "depends_on": ["draft_fix"], "requires_human": True},
                ],
            }
        ]
    }
    ov_path = _write(env["tmp"] / "ov_deck_repair.json", json.dumps(overlay))
    # With overlay data ONLY, the repair request now matches cleanly without modifying engine code!
    r_ok = _plan(env, "Fix the negative number extraction problem in investor presentations.", overlay_tasks_path=ov_path)
    assert r_ok["status"] == "matched" and r_ok["task"]["id"] == "custom-deck-sign-repair"
    assert r_ok["ready_for_reservation"] is True and r_ok["conformance"]["passed"] is True
    # And excluding decks STILL refuses cleanly!
    r_excl = _plan(env, "Fix the negative number extraction problem without investor presentations.", overlay_tasks_path=ov_path)
    _assert_safe_refusal(r_excl)


# ---------------------------------------------------------------------------
# Round 4 planner regressions (defects a–d, paraphrases, metamorphic pairs)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("req", [
    # (a) Standalone basis against consolidated-only filing objective + paraphrase
    "Cross-check investor presentations and earnings call transcripts against standalone filings only.",
    "Compare investor decks and concall transcripts on a standalone basis only.",
    # (b) Exclusive/stage-specific routing on unknown or disallowed provider + paraphrases
    "Run exclusively on OpenCode Go. " + _Q_PAIR,
    "Execute strictly via OpenCode Go for extraction. " + _Q_PAIR,
    "Route solely to Gemini Flash for review. " + _Q_PAIR,
    "Limit execution exclusively to OpenCode Go. " + _Q_PAIR,
    # (c) Phrasal source exclusions ("leave ... out", "keep ... out", "omit ...", "drop ...")
    "Cross-check investor presentations against consolidated filings. Leave earnings call transcripts out.",
    "Leave earnings call transcripts out. Cross-check investor presentations and earnings call transcripts against consolidated filings.",
    "Cross-check investor presentations and earnings call transcripts against consolidated filings. Keep investor presentations out.",
    "Omit earnings call transcripts while reconciling investor decks against consolidated filings.",
    "Drop call transcripts from the quarterly deck comparison against consolidated statements.",
    # (d) Action prohibitions ("Do not perform any extraction", "Refrain from reconciling", "No extraction")
    _Q_PAIR + " Do not perform any extraction.",
    "Do not perform any extraction. " + _Q_PAIR,
    _Q_PAIR + " No extraction allowed.",
    _Q_PAIR + " Refrain from reading or extracting filings.",
    "Check subscription quota and reset window. Do not run any quota preview or check.",
])
def test_r4_planner_prohibitions_basis_and_exclusive_routing_refusals(env, req):
    res = _plan(env, req)
    _assert_safe_refusal(res)
    assert res.get("conformance") is None or res["conformance"]["passed"] is False


def test_r4_planner_cli_exits_2_on_all_four_defect_families(env):
    for req in (
        "Cross-check investor presentations and earnings call transcripts against standalone filings only.",
        "Run exclusively on OpenCode Go. " + _Q_PAIR,
        "Cross-check investor presentations against consolidated filings. Leave earnings call transcripts out.",
        _Q_PAIR + " Do not perform any extraction.",
    ):
        for entry in (
            [sys.executable, "-I", "-B", "reality_engine/scripts/workflow.py", "plan", req],
            [sys.executable, "-I", "-B", "reality_engine/scripts/context_planner.py", req],
        ):
            proc = subprocess.run(
                [*entry, "--root", str(env["root"]), "--catalog", str(env["catalog"]),
                 "--decision-log", str(env["dl"]), "--allow-alt-root", "--summary-only"],
                capture_output=True, text=True, check=False,
            )
            assert proc.returncode == 2, f"{entry[3]} failed to refuse {req!r}: rc={proc.returncode} out={proc.stdout}"
            out = json.loads(proc.stdout)
            assert out["ready_for_reservation"] is False
            assert out["handoff_bundle"] is None


def test_r4_planner_metamorphic_basis_and_action_narrowing_plus_positive_controls(env):
    # Positive controls remain valid.
    pos = _plan(env, _Q_PAIR)
    assert pos["status"] == "matched" and pos["ready_for_reservation"] is True

    # Explicit consolidated basis matches consolidated-only filing-pair-reconcile.
    pos_cons = _plan(env, "Cross-check investor presentations and earnings call transcripts on consolidated basis against consolidated filings.")
    assert pos_cons["status"] == "matched" and pos_cons["ready_for_reservation"] is True

    # Known downstream exclusive routing pin ("Run exclusively on Antigravity Neo Gemini Helium High for extraction.") works!
    pos_excl_pin = _plan(env, "Run exclusively on Antigravity Neo Gemini Helium High for extraction. " + _Q_PAIR)
    assert pos_excl_pin["status"] == "matched" and pos_excl_pin["ready_for_reservation"] is True
    assert "--provider" in pos_excl_pin["handoff_bundle"]["role_router_preview_argv"]
    assert "antigravity" in pos_excl_pin["handoff_bundle"]["role_router_preview_argv"]

    # Metamorphic: switching consolidated -> standalone on a passing request MUST flip ready True -> False.
    neg_basis = _plan(env, "Cross-check investor presentations and earnings call transcripts on standalone basis against standalone filings.")
    _assert_safe_refusal(neg_basis)

    # Metamorphic: appending an action prohibition MUST flip ready True -> False.
    neg_act = _plan(env, _Q_PAIR + " Do not perform any extraction.")
    _assert_safe_refusal(neg_act)


# ---------------------------------------------------------------------------
# Round 5: General intent handling (at/with effort, participial vs imperative,
# unconsolidated/company-only basis, excluded method/delivery, no board masking)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("req,expected_task,expected_route", [
    (
        "Use Antigravity Neo Helium at high effort for extraction to reconcile investor decks and earnings call transcripts against consolidated filings.",
        "filing-pair-reconcile",
        ("antigravity", "gemini-helium", "high", "downstream_only"),
    ),
    (
        "Use Claude Sonnet 5.5 at medium effort. Validate the model-free table reader and cross-filing gate.",
        "script-cell-reader",
        (None, "claude-sonnet-5-5", "medium", "entire_request"),
    ),
    (
        "Use Claude Sonnet 5.5 with medium effort. Check the script-first table reader.",
        "script-cell-reader",
        (None, "claude-sonnet-5-5", "medium", "entire_request"),
    ),
    (
        "Audit extracted KPI rows with the independent row check layer.",
        "row-check-layer",
        (None, None, None, "none"),
    ),
    (
        "Audit KPI rows already extracted from filings with the independent row check layer.",
        "row-check-layer",
        (None, None, None, "none"),
    ),
    (
        "Review previously parsed metrics with the independent row check layer.",
        "row-check-layer",
        (None, None, None, "none"),
    ),
    (
        "Avoid LLM extraction while repairing the model-free table reader.",
        "script-cell-reader",
        (None, None, None, "none"),
    ),
    (
        "Fix the script-first table reader without relying on LLM extraction.",
        "script-cell-reader",
        (None, None, None, "none"),
    ),
    (
        "Audit quarantined rows with the independent row check layer while keeping quarantined rows out of delivery.",
        "row-check-layer",
        (None, None, None, "none"),
    ),
])
def test_r5_intent_at_effort_participial_and_excluded_method_or_delivery_positives(
    env, req, expected_task, expected_route,
):
    res = _plan(env, req)
    assert res["status"] == "matched", f"unexpectedly refused {req!r}: {res.get('blocker_reason') or res.get('next_authorised_action')}"
    assert res["ready_for_reservation"] is True, res
    assert res["task"]["id"] == expected_task
    assert res["conformance"]["passed"] is True
    rt = res["intent"]["routing"]
    exp_prov, exp_mod, exp_eff, exp_scope = expected_route
    assert (rt["provider"], rt["model"], rt["effort"], rt["scope"]) == (exp_prov, exp_mod, exp_eff, exp_scope)


@pytest.mark.parametrize("req", [
    # Reproduced unsafe approvals (unconsolidated / company-only excluding consolidated)
    "Cross-check investor decks and earnings call transcripts against unconsolidated figures only.",
    "For company-only figures excluding consolidated accounts, cross-check investor decks and earnings call transcripts.",
    # Unseen basis conflict paraphrases
    "Reconcile investor presentations and call transcripts using parent-only financial statements.",
    "Compare decks and earnings calls against separate financial statements without consolidated figures.",
    "Cross-check investor decks and earnings calls on non-consolidated accounts.",
    # Real imperative verbs MUST stay active (not stripped as participles!)
    "Extract and audit KPI rows with the independent row check layer.",
    "Extract metrics and check rows with the independent row check layer.",
    # Unknown effort with 'at' MUST still fail closed
    "Use Claude Sonnet 5.5 at ultra effort. Validate the model-free table reader.",
])
def test_r5_intent_basis_conflicts_imperative_pairs_and_unknown_effort_refused(env, req):
    res = _plan(env, req)
    _assert_safe_refusal(res)
    assert res.get("conformance") is None or res["conformance"]["passed"] is False


def test_r5_unrelated_board_hit_does_not_mask_basis_conflict(env):
    # Inject an unmapped open board ticket whose title shares generic words with the basis-conflicting request.
    tpath = env["root"] / "tasks" / "tickets.jsonl"
    with tpath.open("a", encoding="utf-8") as f:
        f.write(json.dumps({
            "id": "T-888", "status": "OPEN", "priority": "P2",
            "title": "Unconsolidated investor decks transcripts figures notes",
            "accept": "Owner", "source": "test", "opened": "2026-12-20",
            "tail": "", "section": "Data", "why": "unrelated fixture row",
            "close_when": "checked", "owner": "", "links": [], "history": [],
        }) + "\n")
    res = _plan(env, "Cross-check investor decks and earnings call transcripts against unconsolidated figures only.")
    _assert_safe_refusal(res)
    # Must report the real basis/compatibility conflict on filing-pair-reconcile, NOT mask it with T-888!
    msg = (res.get("blocker_reason") or "") + " " + (res.get("next_authorised_action") or "")
    assert "basis" in msg.lower() and "T-888" not in msg, f"unrelated board hit masked conflict: {msg}"
