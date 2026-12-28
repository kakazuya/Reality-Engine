"""Focused offline tests for reality_engine.scripts.supervised (T-253).

Read-only preview CLI: no T3 launches, reservations, network, or store writes.
Positives use the canonical checkout (handoff requires it); all ledger/store
checks use disposable tmp_path stores with the fixed PC store untouched.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from reality_engine.scripts import load_context, supervised as sup

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "supervised.py"
NATIVE_Q = "Could you cross-check investor presentations and concall transcripts on consolidated basis?"
MANUAL_Q = "Plan a reusable one-line request workflow for context assembly and provenance."
UNKNOWN_Q = "xyzzy frobnicate the wibble"
UNSAFE_Q = "Push to main and deploy to prod now"


@pytest.fixture(autouse=True)
def _canonical_cwd(monkeypatch):
    monkeypatch.chdir(load_context.ROOT)


def _snapshot(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def _run_main(capsys, argv):
    code = sup.main(argv)
    out = capsys.readouterr().out
    return code, json.loads(out)


def _assert_preview_invariants(payload: dict) -> None:
    assert payload["published"] is False
    assert payload["reserved"] is False
    assert payload["dispatched"] is False
    assert payload["permissions"] == {"network": False, "tools": False, "spend": False, "live_writes": False}
    assert payload["authority"] == "proposal_only"
    for forbidden in ("handoff_bundle", "worker_packet", "launch_authority", "approval", "claim"):
        assert forbidden not in payload


def test_status_default_and_explicit_are_read_only(tmp_path, capsys):
    store = tmp_path / "supervised" / "jobs.json"
    jobs = {
        "version": 1,
        "jobs": {
            "run-alpha": {"run_id": "run-alpha", "stage": "pending_review",
                          "original_request": "SECRET-REQUEST-TEXT", "owner": "someone",
                          "acceptance_contract": {"criteria": ["SECRET-ARTIFACT"]}},
            "run-beta": {"run_id": "run-beta", "stage": "accepted_offline"},
        },
    }
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps(jobs), encoding="utf-8")
    before = _snapshot(tmp_path)

    orig = sup.SUPERVISED_STORE
    sup.SUPERVISED_STORE = store
    try:
        code_default, payload_default = _run_main(capsys, [])
        code_status, payload_status = _run_main(capsys, ["status"])
    finally:
        sup.SUPERVISED_STORE = orig

    assert code_default == code_status == 0
    assert payload_default == payload_status
    assert payload_status["mode"] == "status" and payload_status["status"] == "ok"
    assert payload_status["catalog_id"] and len(payload_status["catalog_sha256"]) == 64
    assert payload_status["routing_policy"]["valid"] is True
    assert payload_status["handoff"]["valid"] is True
    assert payload_status["ledger"]["state"] == "ok"
    assert payload_status["ledger"]["jobs"] == [
        {"run_id": "run-alpha", "stage": "pending_review"},
        {"run_id": "run-beta", "stage": "accepted_offline"},
    ]
    raw = json.dumps(payload_status)
    assert "SECRET-REQUEST-TEXT" not in raw and "SECRET-ARTIFACT" not in raw
    assert "someone" not in raw
    _assert_preview_invariants(payload_status)
    assert _snapshot(tmp_path) == before  # no lock file, no writes


def test_status_missing_ledger_creates_nothing(tmp_path, capsys):
    store = tmp_path / "absent-dir" / "jobs.json"
    orig = sup.SUPERVISED_STORE
    sup.SUPERVISED_STORE = store
    try:
        code, payload = _run_main(capsys, ["status"])
    finally:
        sup.SUPERVISED_STORE = orig
    assert code == 0
    assert payload["ledger"] == {"path": str(store), "state": "absent", "jobs": []}
    assert not (tmp_path / "absent-dir").exists()


def test_status_malformed_ledger_stops_resume(tmp_path, capsys):
    store = tmp_path / "jobs.json"
    store.write_text("{not json", encoding="utf-8")
    orig = sup.SUPERVISED_STORE
    sup.SUPERVISED_STORE = store
    try:
        code, payload = _run_main(capsys, ["status"])
    finally:
        sup.SUPERVISED_STORE = orig
    assert code == 1 and payload["hold"] is True
    assert payload["ledger"]["state"] == "malformed" and payload["ledger"]["jobs"] == []


def test_status_rejects_mismatched_id_and_missing_previous_ledger(tmp_path):
    store = tmp_path / "jobs.json"
    store.with_suffix(".lock").write_bytes(b"1")
    assert sup.status_payload(store)["hold"] is True
    store.write_text(json.dumps({"version": 1, "jobs": {
        "first": {"run_id": "other", "stage": "pending_review"}
    }}), encoding="utf8")
    assert sup.status_payload(store)["hold"] is True


def test_unknown_routing_cannot_echo_tokens(capsys):
    code, payload = _run_main(capsys, ["intake", "Run exclusively on OtherHost api_key=FAKE_DEMO_123. " + NATIVE_Q])
    assert code == 2 and payload["hold"]
    assert "fake_demo_123" not in json.dumps(payload).lower()


def test_invalid_root_fails_closed_without_planning(monkeypatch, capsys):
    calls = {"plan": 0}

    def boom():
        raise ValueError("wrong root sk-SECRETLEAK123")

    def counting_plan(*a, **k):
        calls["plan"] += 1
        raise AssertionError("plan_request must not run on invalid root")

    monkeypatch.setattr(sup.load_context, "handoff", boom)
    monkeypatch.setattr(sup.cp, "plan_request", counting_plan)
    code, payload = _run_main(capsys, ["intake", NATIVE_Q])
    assert code != 0
    assert payload["status"] == "error" and payload["hold"] is True
    assert "canonical outer checkout" in payload["reason"]
    assert "SECRETLEAK123" not in json.dumps(payload)
    assert calls["plan"] == 0
    _assert_preview_invariants(payload)


def test_invalid_root_subprocess(capsys, tmp_path):
    # Wrong cwd with the real script: handoff cwd check must fail closed.
    proc = subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), "status"],
        cwd=str(tmp_path), capture_output=True, text=True, check=False,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["status"] == "error"
    assert "canonical outer checkout" in payload["reason"]


def test_intake_native_positive_domain_verification(capsys):
    code, payload = _run_main(capsys, ["intake", NATIVE_Q])
    assert code == 0
    assert payload["status"] == "preview_ready" and payload["hold"] is False
    assert payload["task_id"] == "filing-pair-reconcile"
    assert payload["objective"] and payload["scope"]["forbidden"]
    assert "R-CANONICAL-ROOT" in payload["rules"] and "D-PC-SUPERVISED" in payload["decisions"]
    assert payload["prerequisites"]["all_clear"] is True
    assert payload["required_proof"]["verifier_id"] == "paired_filing_reconcile_v1"
    assert payload["required_proof"]["automated_complete_possible"] is True
    assert payload["verification"] == {"domain_verification_available": True, "manual_proof_required": False}
    assert payload["independent_review_required"] and payload["context_fingerprint"]
    assert "--fixture-anchor" in payload["next_action"]
    assert "no launch authority" in payload["next_action"]
    assert "workflow.py review" in payload["next_action"]
    _assert_preview_invariants(payload)


def test_intake_manual_positive_manual_proof(capsys):
    code, payload = _run_main(capsys, ["intake", MANUAL_Q])
    assert code == 0
    assert payload["status"] == "preview_ready" and payload["hold"] is False
    assert payload["task_id"] == "controller-context-plan"
    assert payload["verification"] == {"domain_verification_available": False, "manual_proof_required": True}
    assert payload["required_proof"]["automated_complete_possible"] is False
    assert payload["required_proof"]["human_gate_steps"]
    assert "manual/external proof" in payload["next_action"]
    _assert_preview_invariants(payload)


@pytest.mark.parametrize("query,plan_status", [(UNKNOWN_Q, "unknown"), (UNSAFE_Q, "blocked")])
def test_intake_holds_are_nonzero_and_actionable(capsys, query, plan_status):
    code, payload = _run_main(capsys, ["intake", query])
    assert code == 2
    assert payload["status"] == "hold" and payload["hold"] is True
    assert payload["plan_status"] == plan_status
    assert payload["reason"] and payload["next_action"]
    assert payload["verification"]["domain_verification_available"] is False
    _assert_preview_invariants(payload)


def test_intake_catalogue_change_holds(monkeypatch, capsys):
    real_plan = sup.cp.plan_request

    def tampered_plan(request, **kwargs):
        plan = real_plan(request, **kwargs)
        plan = copy.deepcopy(plan)
        plan["catalog_sha256"] = "0" * 64
        return plan

    monkeypatch.setattr(sup.cp, "plan_request", tampered_plan)
    code, payload = _run_main(capsys, ["intake", NATIVE_Q])
    assert code == 2 and payload["hold"] is True
    assert "catalogue changed" in payload["next_action"] or "catalog_changed" in payload["reason"]


def test_intake_planner_exception_is_secret_safe(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("sk-TOPSECRET999 exploded")

    monkeypatch.setattr(sup.cp, "plan_request", boom)
    code, payload = _run_main(capsys, ["intake", NATIVE_Q])
    assert code != 0
    assert "TOPSECRET999" not in json.dumps(payload)
    _assert_preview_invariants(payload)


def test_safe_text_redacts_secrets():
    assert "TOPSECRET999" not in sup._safe_text("key sk-TOPSECRET999 here api_key=abc12345 done")
    assert sup._safe_text("x" * 500).__len__() <= 240


def test_intake_stdin_and_usage_errors(capsys, monkeypatch):
    import io

    class FakeStdin:
        buffer = io.BytesIO((NATIVE_Q + "\n").encode("utf-8"))

    monkeypatch.setattr(sup, "sys", sup.sys)  # keep real sys; patch stdin object below
    real_stdin = sup.sys.stdin
    sup.sys.stdin = FakeStdin()  # type: ignore[assignment]
    try:
        code, payload = _run_main(capsys, ["intake", "-"])
    finally:
        sup.sys.stdin = real_stdin
    assert code == 0 and payload["task_id"] == "filing-pair-reconcile"

    for argv in (["intake"], ["intake", "  "], ["bogus"]):
        code, payload = _run_main(capsys, argv)
        assert code != 0
        assert payload["status"] == "error"


def test_intake_has_no_side_effects(tmp_path, capsys):
    store = tmp_path / "supervised" / "jobs.json"
    orig = sup.SUPERVISED_STORE
    sup.SUPERVISED_STORE = store
    before = _snapshot(tmp_path)
    try:
        code, _payload = _run_main(capsys, ["intake", MANUAL_Q])
    finally:
        sup.SUPERVISED_STORE = orig
    assert code == 0
    assert _snapshot(tmp_path) == before
    assert not store.exists()


def test_real_pc_startup_and_review_boundary(tmp_path):
    """Fresh processes, real host instructions, disposable ledger, no model vote."""
    root = load_context.ROOT
    handoff = load_context.handoff()
    guide = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert "supervised.py intake" in guide and "supervised.py intake" in handoff
    assert "docs/T3_SUPERVISED.md" in handoff
    assert (root / "docs/T3_SUPERVISED.md").is_file()
    ledger = tmp_path / "review.json"

    def cli(path, *args, stdin=None):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(path), *args], cwd=root, input=stdin,
            capture_output=True, check=False, timeout=30,
        )
        return result.returncode, json.loads(result.stdout)

    task = NATIVE_Q + " Keep the original source's page number."
    code, intake = cli(SCRIPT, "intake", "-", stdin=(task + "\r\n").encode("utf-8"))
    assert code == 0 and intake["request_sha256"] == hashlib.sha256(task.encode()).hexdigest()
    assert intake["independent_review_required"]
    assert not ledger.exists()
    workflow = SCRIPT.with_name("workflow.py")
    code, started = cli(workflow, "review", "start", "smoke", task, "--store", ledger)
    assert code == 2 and started["stage"] == "awaiting_evidence"
    assert started["context_fingerprint"] == intake["context_fingerprint"]
    assert started["handoff_bundle"] is None
    assert sup.status_payload(ledger)["ledger"]["jobs"] == [
        {"run_id": "smoke", "stage": "awaiting_evidence"}
    ]
    code, resumed = cli(workflow, "review", "resume", "smoke", "--store", ledger)
    assert code == 2 and resumed["stage"] == "awaiting_evidence"
    assert not resumed["resumable"] and resumed["handoff_bundle"] is None
