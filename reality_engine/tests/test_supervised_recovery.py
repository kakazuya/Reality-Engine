"""T-254 fault-injection tests: handoff-owner, expiry, evidence loss/mutation,
nonterminal resume, and terminal receipts in reality_engine.scripts.offline_review.

Each test injects exactly one fault (store-record tamper, anchor/evidence loss,
or an expired clock) into an otherwise legitimately advanced synthetic run and
asserts that a fresh worker/reviewer resuming the run is NOT misled: integrity
must fail, the handoff bundle must be suppressed, and no unverified progress
may be reported. Uses only disposable tmp_path fixtures and the existing
synthetic helpers from test_offline_review; no network, no live data.
"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from reality_engine.scripts import offline_review as orw
from reality_engine.scripts import role_router as rr
from reality_engine.tests.test_context_planner import env as planner_env  # noqa: F401
from reality_engine.tests.test_offline_review import (
    _Q_PAIR,
    _RREF_SIM,
    _T0,
    _WREF_SIM,
    _make_envelope,
    _make_paired_filing_fixture,
)


def _common(planner_env) -> dict:
    return dict(
        root=planner_env["root"],
        catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"],
        enforce_pc_root=False,
    )


def _advance_to_aligned(store: Path, run_id: str, anchor: dict, common: dict):
    s0 = orw.start_run(store, run_id, _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    assert s0["stage"] == "pending_review"
    exp = orw.export_review(store, run_id, now=_T0 + timedelta(seconds=1), **common)
    ing = orw.ingest_review(
        store, run_id,
        _make_envelope(exp["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)),
        owner="ctrl", now=_T0 + timedelta(seconds=3), **common,
    )
    assert ing["stage"] == "review_aligned"
    return s0, ing


def _advance_to_pending_acceptance(store: Path, run_id: str, anchor: dict, cand_rel: str, common: dict):
    s0, ing = _advance_to_aligned(store, run_id, anchor, common)
    sub = orw.submit_candidate(
        store, run_id,
        {"author": "alice", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel},
        owner="ctrl", now=_T0 + timedelta(seconds=4), **common,
    )
    assert sub["stage"] == "pending_acceptance"
    return s0, ing, sub


def _tamper(store: Path, run_id: str, mutate) -> Path:
    raw = json.loads(store.read_text(encoding="utf-8"))
    mutate(raw["jobs"][run_id])
    store.write_text(json.dumps(raw), encoding="utf-8")
    return store


def test_resume_checks_criterion_content_even_if_stored_digest_is_unchanged(planner_env):
    common = _common(planner_env)
    store = planner_env["tmp"] / "sandbox" / "credit.json"
    anchor, candidate, _ = _make_paired_filing_fixture(planner_env["tmp"] / "credit")
    _advance_to_pending_acceptance(store, "credit", anchor, candidate, common)
    _tamper(store, "credit", lambda j: j["last_evaluation"]["criterion_verdicts"][0].update(
        criterion_id="unearned_credit"))
    result = orw.resume_run(store, "credit", now=_T0 + timedelta(seconds=5), **common)
    assert result["integrity_ok"] is False and result["handoff_bundle"] is None
    assert result["verified_progress"]["passed_criteria"] == []


def _reject_record(run_id: str, s0: dict, ing: dict, sub: dict, **overrides) -> dict:
    rec = {
        "reviewer": "bob",
        "review_run_ref": _RREF_SIM,
        "verdict": "reject",
        "reason": "Evidence does not support the candidate.",
        "bound_run_id": run_id,
        "bound_revision": 0,
        "bound_plan_fingerprint": s0["context_fingerprint"],
        "bound_contract_sha256": s0["contract_sha256"],
        "bound_review_receipt_sha256": ing["receipt_sha256"],
        "bound_candidate_sha256": sub["candidate"]["candidate_sha256"],
    }
    rec.update(overrides)
    return rec


# ---------------------------------------------------------------------------
# Evidence loss: dropping the pinned anchor must not leave a resumable run
# ---------------------------------------------------------------------------

def test_anchor_loss_after_handoff_suppresses_resume_and_assignment(planner_env):
    store = planner_env["tmp"] / "sandbox" / "anchor_loss.json"
    anchor, cand_rel, _blind = _make_paired_filing_fixture(
        planner_env["tmp"] / "anchor_loss_fix", task_id="filing-pair-reconcile")
    common = _common(planner_env)
    _advance_to_aligned(store, "anchor-loss", anchor, common)

    ho = orw.handoff_owner(
        store, "anchor-loss", current_owner="ctrl", new_owner="shift2",
        reason="Operator switched sessions cleanly", now=_T0 + timedelta(seconds=4), **common)
    assert ho["owner"] == "shift2"

    # Fault: the controller-pinned evidence anchor record is lost from the store.
    _tamper(store, "anchor-loss", lambda job: job.__setitem__("fixture_anchor", None))

    res = orw.resume_run(store, "anchor-loss", now=_T0 + timedelta(seconds=10), **common)
    assert res["integrity_ok"] is False
    assert res["resumable"] is False
    assert res["handoff_bundle"] is None
    assert any("fixture_anchor" in issue for issue in res["issues"])
    with pytest.raises(rr.RouterError):
        orw.export_assignment(store, "anchor-loss", now=_T0 + timedelta(seconds=10), **common)


def test_public_evidence_file_loss_after_handoff_fails_resume(planner_env):
    store = planner_env["tmp"] / "sandbox" / "evidence_loss.json"
    anchor, _cand_rel, _blind = _make_paired_filing_fixture(
        planner_env["tmp"] / "evidence_loss_fix", task_id="filing-pair-reconcile")
    common = _common(planner_env)
    _advance_to_aligned(store, "evidence-loss", anchor, common)
    orw.handoff_owner(
        store, "evidence-loss", current_owner="ctrl", new_owner="shift2",
        reason="Operator switched sessions cleanly", now=_T0 + timedelta(seconds=4), **common)

    # Fault: the pinned public input file itself disappears.
    (Path(anchor["fixture_dir"]) / anchor["public_input_file"]).unlink()

    res = orw.resume_run(store, "evidence-loss", now=_T0 + timedelta(seconds=10), **common)
    assert res["integrity_ok"] is False and res["resumable"] is False
    assert res["handoff_bundle"] is None
    assert "fixture_input_mutated" in res["issues"]


# ---------------------------------------------------------------------------
# Handoff identity: tampered handoff records must not survive resume
# ---------------------------------------------------------------------------

def test_tampered_handoff_record_detected_on_resume(planner_env):
    store = planner_env["tmp"] / "sandbox" / "handoff_tamper.json"
    anchor, _cand_rel, _blind = _make_paired_filing_fixture(
        planner_env["tmp"] / "handoff_tamper_fix", task_id="filing-pair-reconcile")
    common = _common(planner_env)
    _advance_to_aligned(store, "handoff-tamper", anchor, common)
    orw.handoff_owner(
        store, "handoff-tamper", current_owner="ctrl", new_owner="shift2",
        reason="Operator switched sessions cleanly", now=_T0 + timedelta(seconds=4), **common)

    def mutate(job):
        rec = job["owner_handoffs"][0]
        rec["from_owner"] = "mallory"
        rec["at"] = (_T0 + timedelta(days=30)).isoformat()  # long after approval expiry
        rec["revision"] = 99
        rec["reason"] = "x"

    _tamper(store, "handoff-tamper", mutate)

    res = orw.resume_run(store, "handoff-tamper", now=_T0 + timedelta(seconds=10), **common)
    assert res["integrity_ok"] is False
    assert res["resumable"] is False
    assert res["handoff_bundle"] is None
    assert any("owner_handoff" in issue for issue in res["issues"])


def test_malformed_handoff_element_after_legit_handoff_fails_cleanly(planner_env):
    store = planner_env["tmp"] / "sandbox" / "handoff_malformed.json"
    anchor, _cand_rel, _blind = _make_paired_filing_fixture(
        planner_env["tmp"] / "handoff_malformed_fix", task_id="filing-pair-reconcile")
    common = _common(planner_env)
    _advance_to_aligned(store, "handoff-malformed", anchor, common)
    orw.handoff_owner(
        store, "handoff-malformed", current_owner="ctrl", new_owner="shift2",
        reason="Operator switched sessions cleanly", now=_T0 + timedelta(seconds=4), **common)

    _tamper(store, "handoff-malformed",
            lambda job: job.__setitem__("owner_handoffs", ["bogus-string"]))

    res = orw.resume_run(store, "handoff-malformed", now=_T0 + timedelta(seconds=10), **common)
    assert res["integrity_ok"] is False and res["resumable"] is False
    assert res["handoff_bundle"] is None
    assert any("owner_handoff" in issue for issue in res["issues"])


def test_expired_handoff_attempt_records_nothing(planner_env):
    store = planner_env["tmp"] / "sandbox" / "handoff_expired.json"
    anchor, _cand_rel, _blind = _make_paired_filing_fixture(
        planner_env["tmp"] / "handoff_expired_fix", task_id="filing-pair-reconcile")
    common = _common(planner_env)
    _advance_to_aligned(store, "handoff-expired", anchor, common)

    with pytest.raises(rr.RouterError, match="integrity_check_failed_before_handoff"):
        orw.handoff_owner(
            store, "handoff-expired", current_owner="ctrl", new_owner="shift2",
            reason="Operator switched sessions cleanly", now=_T0 + timedelta(days=2), **common)

    # The failed attempt left no silent progress: owner and handoffs unchanged.
    res = orw.resume_run(store, "handoff-expired", now=_T0 + timedelta(seconds=10), **common)
    assert res["integrity_ok"] is True and res["resumable"] is True
    assert res["owner"] == "ctrl" and res["owner_handoffs"] == []


# ---------------------------------------------------------------------------
# Expiry / unverified progress: a fresh reader must not see verified progress
# ---------------------------------------------------------------------------

def test_expired_resume_reports_no_verified_progress(planner_env):
    store = planner_env["tmp"] / "sandbox" / "expiry_progress.json"
    anchor, cand_rel, _blind = _make_paired_filing_fixture(
        planner_env["tmp"] / "expiry_progress_fix", task_id="filing-pair-reconcile")
    common = _common(planner_env)
    _advance_to_pending_acceptance(store, "expiry-progress", anchor, cand_rel, common)

    ok_res = orw.resume_run(store, "expiry-progress", now=_T0 + timedelta(seconds=10), **common)
    assert ok_res["integrity_ok"] is True
    assert ok_res["verified_progress"]["passed_criteria_count"] > 0

    res = orw.resume_run(store, "expiry-progress", now=_T0 + timedelta(days=2), **common)
    assert res["integrity_ok"] is False and res["resumable"] is False
    assert "approval_expired" in res["issues"]
    assert res["handoff_bundle"] is None
    assert res["verified_progress"]["passed_criteria"] == []
    assert res["verified_progress"]["passed_criteria_count"] == 0
    assert res["verified_progress"]["completed_stages"] == []
    # Every required criterion is reported again as remaining scope.
    assert res["remaining_scope"]["pending_criteria"]
    assert len(res["remaining_scope"]["pending_criteria"]) == res["verified_progress"]["required_criteria_count"]


def test_forged_last_evaluation_before_candidate_is_not_trusted(planner_env):
    store = planner_env["tmp"] / "sandbox" / "forged_progress.json"
    anchor, _cand_rel, _blind = _make_paired_filing_fixture(
        planner_env["tmp"] / "forged_progress_fix", task_id="filing-pair-reconcile")
    common = _common(planner_env)
    s0 = orw.start_run(store, "forged-progress", _Q_PAIR, owner="ctrl",
                       fixture_anchor=anchor, now=_T0, **common)
    assert s0["stage"] == "pending_review"

    required_ids = [c["id"] for c in s0["acceptance_contract"]["criteria"] if c.get("required")]
    forged = {
        "criterion_verdicts": [{"criterion_id": cid, "status": "passed"} for cid in required_ids],
        "evaluation_sha256": "0" * 64,
        "summary": {},
    }
    _tamper(store, "forged-progress", lambda job: job.__setitem__("last_evaluation", forged))

    res = orw.resume_run(store, "forged-progress", now=_T0 + timedelta(seconds=10), **common)
    assert res["integrity_ok"] is False
    assert res["resumable"] is False
    assert res["handoff_bundle"] is None
    assert res["verified_progress"]["passed_criteria_count"] == 0


# ---------------------------------------------------------------------------
# Terminal receipt: a tampered rejection must not verify as a clean terminal
# ---------------------------------------------------------------------------

def test_tampered_rejected_offline_receipt_detected_on_resume(planner_env):
    store = planner_env["tmp"] / "sandbox" / "rejected_tamper.json"
    anchor, cand_rel, _blind = _make_paired_filing_fixture(
        planner_env["tmp"] / "rejected_tamper_fix", task_id="filing-pair-reconcile")
    common = _common(planner_env)
    s0, ing, sub = _advance_to_pending_acceptance(
        store, "rejected-tamper", anchor, cand_rel, common)
    rej = orw.accept_candidate(
        store, "rejected-tamper", _reject_record("rejected-tamper", s0, ing, sub),
        now=_T0 + timedelta(seconds=5), **common)
    assert rej["stage"] == "rejected_offline"

    ok_res = orw.resume_run(store, "rejected-tamper", now=_T0 + timedelta(seconds=10), **common)
    assert ok_res["integrity_ok"] is True

    def mutate(job):
        acc = job["acceptance"]
        acc["reviewer"] = "alice"  # the candidate author, self-review
        acc["review_run_ref"] = dict(_WREF_SIM)  # reuses the worker run ref
        acc["at"] = (_T0 + timedelta(days=30)).isoformat()  # after approval expiry
        acc["reason"] = ""

    _tamper(store, "rejected-tamper", mutate)

    res = orw.resume_run(store, "rejected-tamper", now=_T0 + timedelta(seconds=10), **common)
    assert res["integrity_ok"] is False
    assert res["resumable"] is False
    assert res["handoff_bundle"] is None
    assert any("rejected_offline" in issue for issue in res["issues"])
