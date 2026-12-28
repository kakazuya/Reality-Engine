"""Domain verifier, acceptance contract, separation, extensibility, and owner-handoff tests (Round 5).

Exercises:
  - paired_filing_reconcile_v1: exact Decimal 1% boundary + zero handling, basis-before-tolerance,
    literal single-page quote, forward-looking rejection, cutoff enforcement, isolated worker packets,
    short/image-only page flagging + visual-pending hold, report completeness, and blind reread.
  - scoped_regression_v1: non-empty selector, out-of-scope preservation, zero newly broken RIGHT
    rows (including deletion), golden immutability, independent diff, changed-rows-only constraint.
  - Data-only third unseen synthetic task via --overlay-tasks reusing a trusted verifier with zero
    code changes, plus uncovered / unknown / manual-only tasks refusing auto-acceptance.
  - Public assignment vs restricted evidence separation, explicit owner handoff, and contract tamper detection.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from reality_engine.scripts import acceptance_contracts as ac
from reality_engine.scripts import context_planner as cp
from reality_engine.scripts import offline_review as orw
from reality_engine.scripts import role_router as rr
from reality_engine.tests.test_context_planner import env as planner_env  # noqa: F401
from reality_engine.tests.test_offline_review import (
    _Q_PAIR,
    _Q_REGRESS,
    _RREF_SIM,
    _T0,
    _WREF_SIM,
    _make_envelope,
    _make_paired_filing_fixture,
    _make_scoped_regression_fixture,
)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _advance_to_review_aligned(store: Path, run_id: str, req: str, anchor: dict | None, common: dict, **extra):
    s0 = orw.start_run(store, run_id, req, owner="ctrl", fixture_anchor=anchor, now=_T0, **common, **extra)
    assert s0["stage"] == "pending_review"
    exp = orw.export_review(store, run_id, now=_T0 + timedelta(seconds=1), **common)
    ing = orw.ingest_review(
        store, run_id,
        _make_envelope(exp["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)),
        owner="ctrl", now=_T0 + timedelta(seconds=3), **common,
    )
    assert ing["stage"] == "review_aligned"
    return s0, ing


# ---------------------------------------------------------------------------
# 1. Exact Decimal 1% Tolerance & Zero Handling Unit Checks
# ---------------------------------------------------------------------------

def test_within_one_percent_boundary_and_zero_handling():
    # Exact 1.00% boundary passes inclusive; 1.0001% fails!
    assert ac.within_one_percent(Decimal("101"), Decimal("100")) is True
    assert ac.within_one_percent(Decimal("99"), Decimal("100")) is True
    assert ac.within_one_percent(Decimal("101.0001"), Decimal("100")) is False
    assert ac.within_one_percent(Decimal("-101"), Decimal("-100")) is True
    assert ac.within_one_percent(Decimal("-101.01"), Decimal("-100")) is False
    # Zero handling: 0 matches 0 ONLY; non-zero vs 0 fails cleanly with zero division avoided!
    assert ac.within_one_percent(Decimal("0"), Decimal("0")) is True
    assert ac.within_one_percent(Decimal("0.01"), Decimal("0")) is False
    assert ac.within_one_percent(Decimal("-0.01"), Decimal("0")) is False
    # Sign swap fails even at equal magnitude!
    assert ac.within_one_percent(Decimal("12.5"), Decimal("-12.5")) is False


# ---------------------------------------------------------------------------
# 2. Domain Path 1: paired_filing_reconcile_v1 Positive Edge Cases & Counterexamples
# ---------------------------------------------------------------------------

def test_paired_filing_positive_with_zero_value_uncorroborated_call_and_post_cutoff_exclusion(planner_env):
    """Covers zero-vs-zero match, exact 1% boundary, uncorroborated call staying unverified, and post-cutoff doc excluded."""
    store = planner_env["tmp"] / "sandbox" / "pfr_pos.json"
    fdir = planner_env["tmp"] / "pfr_edge"
    fdir.mkdir()
    pub = fdir / "pub.json"
    exp = fdir / "exp.json"
    cand = fdir / "cand.json"
    blind = fdir / "blind.json"

    pub.write_text(json.dumps({
        "schema": "paired_filing_reconcile_v1",
        "task_id": "filing-pair-reconcile",
        "sources": [
            {
                "doc_id": "D-IN", "isin": "INE000EDGE01", "issuer": "EDGE_CO",
                "source_type": "deck", "period_end": "2026-09-30", "known_at": "2026-10-20T10:00:00+05:30",
                "pages": [{"page": 1, "text": "Consolidated Q2 FY27: Revenue from Operations INR 101.0 crore; Exceptional Gain INR 0.0 crore.", "image_only": False}],
            },
            {
                "doc_id": "C-IN", "isin": "INE000EDGE01", "issuer": "EDGE_CO",
                "source_type": "transcript", "period_end": "2026-09-30", "known_at": "2026-10-21T10:00:00+05:30",
                "pages": [{"page": 1, "text": "CFO: Consolidated Q2 FY27 Revenue was INR 100.0 crore; Exceptional Gain was INR 0.0 crore; Order Book stood at INR 450 crore.", "image_only": False}],
            },
            {
                # Post-cutoff document MUST be excluded by controller & candidate!
                "doc_id": "D-LATE", "isin": "INE000EDGE01", "issuer": "EDGE_CO",
                "source_type": "deck", "period_end": "2026-09-30", "known_at": "2026-11-05T10:00:00+05:30",
                "pages": [{"page": 1, "text": "Consolidated revised deck after cutoff.", "image_only": False}],
            },
        ],
    }), encoding="utf-8")
    exp.write_text(json.dumps({
        "schema": "paired_filing_reconcile_v1",
        "task_id": "filing-pair-reconcile",
        "required_basis": "consolidated",
        "cutoff_at": "2026-10-25T23:59:59+05:30",
        "required_concepts": ["revenue_from_operations", "exceptional_gain", "order_book"],
        "filings": [
            {"filing_id": "F1", "isin": "INE000EDGE01", "issuer": "EDGE_CO", "period_end": "2026-09-30", "basis": "consolidated", "concept": "revenue_from_operations", "value": "100.0", "unit": "INR crore", "currency": "INR", "known_at": "2026-10-19T18:00:00+05:30"},
            {"filing_id": "F2", "isin": "INE000EDGE01", "issuer": "EDGE_CO", "period_end": "2026-09-30", "basis": "consolidated", "concept": "exceptional_gain", "value": "0.0", "unit": "INR crore", "currency": "INR", "known_at": "2026-10-19T18:00:00+05:30"},
            # Notice: NO held filing for order_book -> call figure MUST stay 'unverified'!
        ],
    }), encoding="utf-8")
    cand.write_text(json.dumps({
        "schema": "paired_filing_reconcile_v1",
        "task_id": "filing-pair-reconcile",
        "worker_packets": [{"packet_id": "p1", "doc_ids": ["D-IN"]}, {"packet_id": "p2", "doc_ids": ["C-IN"]}],
        "rows": [
            {"doc_id": "D-IN", "isin": "INE000EDGE01", "source_type": "deck", "period_end": "2026-09-30", "concept": "revenue_from_operations", "basis": "consolidated", "statement_kind": "realised", "value": "101.0", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Revenue from Operations INR 101.0 crore", "basis_page": 1, "basis_quote": "Consolidated Q2 FY27", "corroboration_status": "verified"},
            {"doc_id": "D-IN", "isin": "INE000EDGE01", "source_type": "deck", "period_end": "2026-09-30", "concept": "exceptional_gain", "basis": "consolidated", "statement_kind": "realised", "value": "0.0", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Exceptional Gain INR 0.0 crore", "basis_page": 1, "basis_quote": "Consolidated Q2 FY27", "corroboration_status": "verified"},
            {"doc_id": "D-IN", "isin": "INE000EDGE01", "source_type": "deck", "period_end": "2026-09-30", "concept": "order_book", "basis": "consolidated", "statement_kind": "realised", "value": None, "missing_reason": "Order book not stated in deck text.", "corroboration_status": "absent"},
            {"doc_id": "C-IN", "isin": "INE000EDGE01", "source_type": "transcript", "period_end": "2026-09-30", "concept": "revenue_from_operations", "basis": "consolidated", "statement_kind": "realised", "value": "100.0", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Revenue was INR 100.0 crore", "basis_page": 1, "basis_quote": "Consolidated Q2 FY27", "corroboration_status": "verified"},
            {"doc_id": "C-IN", "isin": "INE000EDGE01", "source_type": "transcript", "period_end": "2026-09-30", "concept": "exceptional_gain", "basis": "consolidated", "statement_kind": "realised", "value": "0.0", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Exceptional Gain was INR 0.0 crore", "basis_page": 1, "basis_quote": "Consolidated Q2 FY27", "corroboration_status": "verified"},
            {"doc_id": "C-IN", "isin": "INE000EDGE01", "source_type": "transcript", "period_end": "2026-09-30", "concept": "order_book", "basis": "consolidated", "statement_kind": "realised", "value": "450", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Order Book stood at INR 450 crore", "basis_page": 1, "basis_quote": "Consolidated Q2 FY27", "corroboration_status": "unverified"},
        ],
        "flagged_pages": [],
        "reconciliation_report": [
            {"doc_id": "D-IN", "concept": "revenue_from_operations", "status": "verified", "filing_id": "F1"},
            {"doc_id": "D-IN", "concept": "exceptional_gain", "status": "verified", "filing_id": "F2"},
            {"doc_id": "D-IN", "concept": "order_book", "status": "absent", "filing_id": None},
            {"doc_id": "C-IN", "concept": "revenue_from_operations", "status": "verified", "filing_id": "F1"},
            {"doc_id": "C-IN", "concept": "exceptional_gain", "status": "verified", "filing_id": "F2"},
            {"doc_id": "C-IN", "concept": "order_book", "status": "unverified", "filing_id": None},
        ],
    }), encoding="utf-8")
    blind.write_text(json.dumps({
        "schema": "paired_filing_reconcile_blind_reread_v1",
        "task_id": "filing-pair-reconcile",
        "rows": [
            {"doc_id": "D-IN", "concept": "revenue_from_operations", "basis": "consolidated", "value": "101.0", "page": 1, "quote": "Revenue from Operations INR 101.0 crore"},
            {"doc_id": "D-IN", "concept": "exceptional_gain", "basis": "consolidated", "value": "0.0", "page": 1, "quote": "Exceptional Gain INR 0.0 crore"},
            {"doc_id": "D-IN", "concept": "order_book", "basis": "consolidated", "value": None},
            {"doc_id": "C-IN", "concept": "revenue_from_operations", "basis": "consolidated", "value": "100.0", "page": 1, "quote": "Revenue was INR 100.0 crore"},
            {"doc_id": "C-IN", "concept": "exceptional_gain", "basis": "consolidated", "value": "0.0", "page": 1, "quote": "Exceptional Gain was INR 0.0 crore"},
            {"doc_id": "C-IN", "concept": "order_book", "basis": "consolidated", "value": "450", "page": 1, "quote": "Order Book stood at INR 450 crore"},
        ],
    }), encoding="utf-8")

    anchor = {
        "verifier_id": "paired_filing_reconcile_v1",
        "task_id": "filing-pair-reconcile",
        "fixture_dir": str(fdir),
        "public_input_file": "pub.json", "public_input_sha256": _sha(pub),
        "restricted_expected_file": "exp.json", "restricted_expected_sha256": _sha(exp),
    }
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)
    s0, ing = _advance_to_review_aligned(store, "pfr-edge-ok", _Q_PAIR, anchor, common)
    sub = orw.submit_candidate(store, "pfr-edge-ok", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": "cand.json"}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    assert sub["stage"] == "pending_acceptance"
    assert sub["check"]["summary"]["post_cutoff_excluded_docs"] == 1
    assert sub["check"]["summary"]["verified_rows"] == 4 and sub["check"]["summary"]["unverified_rows"] == 2

    acc = orw.accept_candidate(
        store, "pfr-edge-ok",
        {"reviewer": "r2", "review_run_ref": _RREF_SIM, "blind_reread_file": "blind.json", "verdict": "accept",
         "reason": "Zero handling, 1% boundary, uncorroborated call status, and cutoff exclusion all verified.",
         "bound_run_id": "pfr-edge-ok", "bound_revision": 0, "bound_plan_fingerprint": s0["context_fingerprint"],
         "bound_contract_sha256": s0["contract_sha256"], "bound_review_receipt_sha256": ing["receipt_sha256"],
         "bound_candidate_sha256": sub["candidate"]["candidate_sha256"]},
        now=_T0 + timedelta(seconds=5), **common,
    )
    assert acc["stage"] == "accepted_offline"


@pytest.mark.parametrize("defect_name,mutate_cand,expected_fragment", [
    ("wrong_basis_even_identical_value", lambda c: c["rows"][0].__setitem__("basis", "standalone"), "basis_mismatch_before_tolerance"),
    ("mixed_paired_sources_same_isin", lambda c: c.__setitem__("worker_packets", [{"packet_id": "mix", "doc_ids": ["SYN-DECK-1", "SYN-CALL-1"]}]), "mixed_paired_sources_same_isin"),
    ("cherry_picked_missing_row", lambda c: c["rows"].pop(3), "missing_required_pairs"),
    ("fabricated_quote_or_aggregate", lambda c: c["rows"][0].__setitem__("value", "1237.5"), "value_not_printed_literally_in_quote"),
    ("forward_guidance_validated_as_realised", lambda c: c["rows"][0].__setitem__("statement_kind", "forward_guidance"), "forward_guidance_validated_as_realised"),
    ("unflagged_short_image_page", lambda c: c.__setitem__("flagged_pages", []), "unflagged_short_or_image_only_pages"),
    ("image_page_mislabelled_absent", lambda c: c["rows"][0].update({"value": None, "missing_reason": "not in slide", "corroboration_status": "absent"}), "image_or_short_page_mislabelled_absent"),
    ("missing_reconciliation_report", lambda c: c.__setitem__("reconciliation_report", []), "missing promised reconciliation_report"),
    ("forbidden_store_write_claim", lambda c: c.__setitem__("store_writes", True), "forbidden_store_write"),
])
def test_paired_filing_domain_counterexamples_fail_closed(planner_env, defect_name, mutate_cand, expected_fragment):
    store = planner_env["tmp"] / "sandbox" / f"pfr_neg_{defect_name}.json"
    anchor, cand_rel, _ = _make_paired_filing_fixture(planner_env["tmp"] / defect_name, task_id="filing-pair-reconcile")
    cand_p = Path(anchor["fixture_dir"]) / cand_rel
    cdata = json.loads(cand_p.read_text(encoding="utf-8"))
    mutate_cand(cdata)
    cand_p.write_text(json.dumps(cdata), encoding="utf-8")

    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)
    _advance_to_review_aligned(store, f"neg-{defect_name[:20]}", _Q_PAIR, anchor, common)
    sub = orw.submit_candidate(
        store, f"neg-{defect_name[:20]}",
        {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel},
        owner="ctrl", now=_T0 + timedelta(seconds=4), **common,
    )
    assert sub["stage"] == "candidate_failed", f"{defect_name} did not fail: {sub}"
    assert expected_fragment in sub["check"]["reason"], f"{defect_name} reason={sub['check']['reason']}"


def test_paired_filing_missing_or_disagreeing_blind_reread_and_visual_pending_hold(planner_env):
    store = planner_env["tmp"] / "sandbox" / "pfr_reread.json"
    anchor, cand_rel, blind_rel = _make_paired_filing_fixture(planner_env["tmp"] / "br_check", task_id="filing-pair-reconcile")
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # 1. Missing blind_reread at acceptance -> incomplete_proof (NEVER accepted_offline!).
    s0, ing = _advance_to_review_aligned(store, "no-br", _Q_PAIR, anchor, common)
    sub = orw.submit_candidate(store, "no-br", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    acc = orw.accept_candidate(
        store, "no-br",
        {"reviewer": "r2", "review_run_ref": _RREF_SIM, "verdict": "accept", "reason": "Try accepting without blind reread.",
         "bound_run_id": "no-br", "bound_revision": 0, "bound_plan_fingerprint": s0["context_fingerprint"],
         "bound_contract_sha256": s0["contract_sha256"], "bound_review_receipt_sha256": ing["receipt_sha256"],
         "bound_candidate_sha256": sub["candidate"]["candidate_sha256"]},
        now=_T0 + timedelta(seconds=5), **common,
    )
    assert acc["stage"] == "incomplete_proof" and "missing or invalid independent blind_reread" in acc["check"]["reason"]

    # 2. Image-only page with require_visual_confirmation_for_completion=True -> pending_manual_proof!
    fdir = Path(anchor["fixture_dir"])
    exp_p = fdir / anchor["restricted_expected_file"]
    edata = json.loads(exp_p.read_text(encoding="utf-8"))
    edata["require_visual_confirmation_for_completion"] = True
    exp_p.write_text(json.dumps(edata), encoding="utf-8")
    anchor2 = {**anchor, "restricted_expected_sha256": _sha(exp_p)}
    cand2_p = fdir / "cand_vis.json"
    cdata = json.loads((fdir / cand_rel).read_text(encoding="utf-8"))
    cdata["rows"][0].update({"value": None, "missing_reason": "metric on image-only chart slide 2", "corroboration_status": "flagged_visual_review"})
    cdata["reconciliation_report"][0]["status"] = "flagged_visual_review"
    cdata["reconciliation_report"][0]["filing_id"] = None
    cand2_p.write_text(json.dumps(cdata), encoding="utf-8")

    _advance_to_review_aligned(store, "vis-hold", _Q_PAIR, anchor2, common)
    sub_v = orw.submit_candidate(store, "vis-hold", {"author": "w1", "worker_run_ref": {**_WREF_SIM, "run_id": "wrun-vis-002"}, "candidate_file": "cand_vis.json"}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    assert sub_v["stage"] == "pending_manual_proof" and sub_v["check"]["status"] == "pending_manual"


# ---------------------------------------------------------------------------
# 3. Domain Path 2: scoped_regression_v1 Counterexamples
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("defect_name,mutate_cand,expected_fragment", [
    ("deleted_right_row", lambda c: c["candidate_rows"].pop(0), "deleted_right_row"),
    ("mutated_right_row", lambda c: c["candidate_rows"][0].__setitem__("value", "99.9"), "mutated_right_row"),
    ("right_row_lost_verified", lambda c: c["candidate_rows"][0].__setitem__("status", "unverified"), "right_row_lost_verified"),
    ("prefiltered_subset_drops_unchanged", lambda c: c.__setitem__("candidate_rows", c["candidate_rows"][:2]), "out_of_scope_row_deleted"),
    ("out_of_scope_row_mutated", lambda c: c["candidate_rows"][2].__setitem__("value", "46.0"), "out_of_scope_row_mutated"),
    ("duplicate_candidate_key", lambda c: c["candidate_rows"].append(copy.deepcopy(c["candidate_rows"][0])), "duplicate_candidate_key"),
    ("ad_hoc_lying_diff", lambda c: c["reported_diff"].__setitem__("changed_keys", []), "reported_changed_keys_mismatch"),
    ("full_rebuild_forbidden", lambda c: c.__setitem__("full_rebuild", True), "selector mismatch or full_rebuild"),
    ("weakened_golden_embedded", lambda c: c.__setitem__("golden_expectations", []), "candidate_embedded_weakened_golden"),
])
def test_scoped_regression_domain_counterexamples_fail_closed(planner_env, defect_name, mutate_cand, expected_fragment):
    store = planner_env["tmp"] / "sandbox" / f"reg_neg_{defect_name}.json"
    anchor, cand_rel = _make_scoped_regression_fixture(planner_env["tmp"] / defect_name, task_id="fast-fix-loop-regress")
    cand_p = Path(anchor["fixture_dir"]) / cand_rel
    cdata = json.loads(cand_p.read_text(encoding="utf-8"))
    mutate_cand(cdata)
    cand_p.write_text(json.dumps(cdata), encoding="utf-8")

    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)
    _advance_to_review_aligned(store, f"rneg-{defect_name[:18]}", _Q_REGRESS, anchor, common)
    sub = orw.submit_candidate(
        store, f"rneg-{defect_name[:18]}",
        {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel},
        owner="ctrl", now=_T0 + timedelta(seconds=4), **common,
    )
    assert sub["stage"] == "candidate_failed", f"{defect_name} did not fail: {sub}"
    assert expected_fragment in sub["check"]["reason"], f"{defect_name} reason={sub['check']['reason']}"


def test_scoped_regression_changed_rows_only_scope_rejects_leaked_unchanged_rows(planner_env):
    """When allowed_outputs is narrowed to ['changed rows only'], emitting unchanged rows in reported_diff.rows MUST fail."""
    store = planner_env["tmp"] / "sandbox" / "reg_changed_only.json"
    anchor, cand_rel = _make_scoped_regression_fixture(planner_env["tmp"] / "ch_only", task_id="fast-fix-loop-regress")
    cat = copy.deepcopy(planner_env["cfg"])
    for t in cat["tasks"]:
        if t["id"] == "fast-fix-loop-regress":
            t["scope"]["allowed_outputs"] = ["changed rows only"]
    p_cat = planner_env["tmp"] / "cat_ch_only.json"
    p_cat.write_text(json.dumps(cat, indent=2), encoding="utf-8")

    cand_p = Path(anchor["fixture_dir"]) / cand_rel
    cdata = json.loads(cand_p.read_text(encoding="utf-8"))
    cdata["reported_diff"]["rows"].append({"key": "syn1|docA|14|rev", "before": {"value": "100.0"}, "after": {"value": "100.0"}, "reason": "unchanged row leaked"})
    cand_p.write_text(json.dumps(cdata), encoding="utf-8")

    common = dict(root=planner_env["root"], catalog_path=p_cat, decision_log_path=planner_env["dl"], enforce_pc_root=False)
    _advance_to_review_aligned(store, "ch-leak", _Q_REGRESS, anchor, common)
    sub = orw.submit_candidate(store, "ch-leak", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    assert sub["stage"] == "candidate_failed" and "unchanged_rows_leaked_under_changed_only_scope" in sub["check"]["reason"]


# ---------------------------------------------------------------------------
# 4. Data-Only 3rd Unseen Synthetic Task (Overlay) + Uncovered/Unsupported Task
# ---------------------------------------------------------------------------

def test_third_unseen_overlay_task_reuses_verifier_without_code_changes(planner_env):
    """Add a brand-new synthetic task purely via overlay JSON reusing scoped_regression_v1 -> accepted_offline."""
    store = planner_env["tmp"] / "sandbox" / "overlay_reuse.json"
    overlay_path = planner_env["tmp"] / "overlay_tasks.json"
    overlay_path.write_text(json.dumps({
        "tasks": [{
            "id": "synthetic-footnote-regress",
            "title": "Synthetic footnote regression audit",
            "objective": "Run a selector-scoped footnote regression check against a frozen synthetic baseline.",
            "board_ticket": None,
            "status": "eligible",
            "status_reason": "Disposable synthetic overlay task.",
            "superseded_by": None,
            "blocked_by": [],
            "permission_ceiling": "proposal_only",
            "role_hint": "test",
            "supported_operations": ["check"],
            "object_scope": [],
            "scope_mode": "any",
            "tags": ["fix_loop", "verification"],
            "intent_terms": ["synthetic footnote regression", "footnote regression audit"],
            "action_terms": ["run", "check", "audit"],
            "required_evidence": ["A-REGRESS"],
            "conflicts_with": ["autonomous-prod-write"],
            "scope": {
                "allowed_inputs": ["synthetic footnote selector", "baseline copy"],
                "allowed_outputs": ["changed rows only"],
                "forbidden": ["full rebuild for scoped fix", "loosening golden expectations"],
            },
            "limits": {"max_packet_bytes": 12000, "max_worker_seconds": 180, "max_repairs": 1, "permission": "proposal_only"},
            "acceptance": ["zero newly broken RIGHT footnote rows vs baseline"],
            "acceptance_spec": {
                "verifier_id": "scoped_regression_v1",
                "verifier_version": 1,
                "criteria": [
                    {"id": "fn_zero_broken", "source_kind": "acceptance", "source_acceptance_index": 0, "check_id": "zero_newly_broken_right_rows", "proof_source": "pinned_goldens", "kind": "automated", "required": True},
                    {"id": "fn_sel", "source_kind": "forbidden", "source_text": "full rebuild for scoped fix", "check_id": "non_empty_authorized_selector", "proof_source": "pinned_selector", "kind": "automated", "required": True},
                    {"id": "fn_pres", "source_kind": "output", "source_text": "preserve out-of-scope baseline rows", "check_id": "row_key_integrity_no_subset_cheating", "proof_source": "pinned_baseline", "kind": "automated", "required": True},
                    {"id": "fn_gold", "source_kind": "forbidden", "source_text": "loosening golden expectations", "check_id": "golden_immutability_no_loosening", "proof_source": "pinned_goldens", "kind": "automated", "required": True},
                    {"id": "fn_diff", "source_kind": "output", "source_text": "changed rows only diff matches baseline", "check_id": "independent_diff_and_output_scope", "proof_source": "candidate_diff", "kind": "automated", "required": True},
                    {"id": "fn_audit", "source_kind": "output", "source_text": "auditable summary", "check_id": "auditability_and_domain_summary", "proof_source": "candidate_diff", "kind": "automated", "required": True},
                ],
            },
            "stop_conditions": ["Stop on any newly broken RIGHT footnote row."],
            "steps": [{"id": "run_fn", "title": "Run footnote regression check", "role": "test", "depends_on": [], "inputs": ["selector"], "outputs": ["diff"], "acceptance": ["zero newly broken"], "stop_conditions": ["regression"], "requires_human": False}],
        }],
    }, indent=2), encoding="utf-8")

    anchor, cand_rel = _make_scoped_regression_fixture(planner_env["tmp"] / "ov_fix", task_id="synthetic-footnote-regress")
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)
    req = "Run the synthetic footnote regression audit."
    s0 = orw.start_run(store, "ov-1", req, owner="ctrl", fixture_anchor=anchor, overlay_tasks_path=overlay_path, now=_T0, **common)
    assert s0["stage"] == "pending_review" and s0["task_id"] == "synthetic-footnote-regress"
    assert s0["acceptance_contract"]["verifier_id"] == "scoped_regression_v1" and s0["acceptance_contract"]["coverage_status"] == "complete"

    exp = orw.export_review(store, "ov-1", now=_T0 + timedelta(seconds=1), **common)
    ing = orw.ingest_review(store, "ov-1", _make_envelope(exp["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)), owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    sub = orw.submit_candidate(store, "ov-1", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    assert sub["stage"] == "pending_acceptance"
    acc = orw.accept_candidate(
        store, "ov-1",
        {"reviewer": "r2", "review_run_ref": _RREF_SIM, "verdict": "accept", "reason": "Unseen overlay task verified by existing scoped_regression_v1.",
         "bound_run_id": "ov-1", "bound_revision": 0, "bound_plan_fingerprint": s0["context_fingerprint"],
         "bound_contract_sha256": s0["contract_sha256"], "bound_review_receipt_sha256": ing["receipt_sha256"],
         "bound_candidate_sha256": sub["candidate"]["candidate_sha256"]},
        now=_T0 + timedelta(seconds=5), **common,
    )
    assert acc["stage"] == "accepted_offline"


def test_uncovered_and_unknown_verifier_tasks_allow_preview_but_refuse_completion(planner_env):
    """Tasks with no adequate automated verifier preserve preview/investigation while blocking accepted_offline."""
    store = planner_env["tmp"] / "sandbox" / "uncovered.json"
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # 1. Existing catalog task 'visual-observation-schema' has NO automated verifier -> coverage_status='uncovered'!
    req_vis = "Review the observation schema for deck visuals and chart schema."
    s0 = orw.start_run(store, "uncov-1", req_vis, owner="ctrl", now=_T0, **common)
    assert s0["stage"] == "pending_review" and s0["task_id"] == "visual-observation-schema"
    assert s0["acceptance_contract"]["coverage_status"] == "uncovered"
    assert s0["acceptance_contract"]["automated_complete_possible"] is False
    assert s0["remaining_scope"]["manual_or_uncovered"]

    exp = orw.export_review(store, "uncov-1", now=_T0 + timedelta(seconds=1), **common)
    orw.ingest_review(store, "uncov-1", _make_envelope(exp["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)), owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    sub = orw.submit_candidate(store, "uncov-1", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": "any.json"}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    assert sub["stage"] == "pending_manual_proof" and sub["check"]["status"] == "incomplete_coverage"

    # 2. Overlay task declaring an unknown/untrusted verifier fails closed (unsupported_verifier)!
    ov_bad = planner_env["tmp"] / "ov_unk.json"
    ov_bad.write_text(json.dumps({
        "tasks": [{
            "id": "synthetic-unknown-ver",
            "title": "Unknown verifier synthetic task",
            "objective": "Check untrusted verifier handling.",
            "board_ticket": None, "status": "eligible", "status_reason": "test",
            "superseded_by": None, "blocked_by": [], "permission_ceiling": "proposal_only",
            "role_hint": "test", "supported_operations": ["check"], "object_scope": [],
            "scope_mode": "any", "tags": ["verification"], "intent_terms": ["untrusted verifier handling"],
            "action_terms": ["check"], "required_evidence": ["A-REGRESS"], "conflicts_with": [],
            "scope": {"allowed_inputs": ["in"], "allowed_outputs": ["out"], "forbidden": ["writes"]},
            "limits": {"max_packet_bytes": 12000, "max_worker_seconds": 120, "max_repairs": 0, "permission": "proposal_only"},
            "acceptance": ["must run untrusted magic check"],
            "acceptance_spec": {"verifier_id": "untrusted_magic_v9", "verifier_version": 9, "criteria": [
                {"id": "bad_c", "source_kind": "acceptance", "source_acceptance_index": 0, "check_id": "magic", "kind": "automated", "required": True},
            ]},
            "stop_conditions": ["stop"],
            "steps": [{"id": "s1", "title": "Check", "role": "test", "depends_on": [], "inputs": ["in"], "outputs": ["out"], "acceptance": ["ok"], "stop_conditions": ["stop"], "requires_human": False}],
        }],
    }), encoding="utf-8")
    s_bad = orw.start_run(store, "unk-v", "Check untrusted verifier handling.", owner="ctrl", overlay_tasks_path=ov_bad, now=_T0, **common)
    assert s_bad["acceptance_contract"]["coverage_status"] == "unsupported_verifier"
    assert s_bad["acceptance_contract"]["automated_complete_possible"] is False


# ---------------------------------------------------------------------------
# 5. Owner Handoff, Contract Tamper Detection, & Routing Pin on Run Refs
# ---------------------------------------------------------------------------

def test_explicit_owner_handoff_contract_tamper_and_run_ref_routing_pin(planner_env):
    store = planner_env["tmp"] / "sandbox" / "handoff_and_pin.json"
    anchor, cand_rel, blind_rel = _make_paired_filing_fixture(planner_env["tmp"] / "ho", task_id="filing-pair-reconcile")
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # Pinned request: Use Antigravity Neo Helium at high effort for extraction!
    pinned_q = "Use Antigravity Neo Helium at high effort for extraction to reconcile investor decks and earnings call transcripts against consolidated filings."
    s0, ing = _advance_to_review_aligned(store, "pin-ho", pinned_q, anchor, common)

    # Unauthorized owner cannot submit without explicit handoff!
    with pytest.raises(rr.RouterError, match="owner mismatch"):
        orw.submit_candidate(store, "pin-ho", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel}, owner="shift2", now=_T0 + timedelta(seconds=4), **common)

    # Explicit authorised handoff transfers ownership cleanly and survives resume!
    ho = orw.handoff_owner(store, "pin-ho", current_owner="ctrl", new_owner="shift2", reason="Operator switched sessions cleanly", now=_T0 + timedelta(seconds=4), **common)
    assert ho["owner"] == "shift2" and len(ho["owner_handoffs"]) == 1
    res_ho = orw.resume_run(store, "pin-ho", now=_T0 + timedelta(seconds=5), **common)
    assert res_ho["resumable"] is True and res_ho["owner"] == "shift2" and len(res_ho["owner_handoffs"]) == 1

    # Submitting with a worker_run_ref that violates explicit routing pin (e.g., wrong provider 'codex') MUST fail!
    bad_wref = {**_WREF_SIM, "provider": "codex"}
    with pytest.raises(rr.RouterError, match="violates explicit pin"):
        orw.submit_candidate(store, "pin-ho", {"author": "w1", "worker_run_ref": bad_wref, "candidate_file": cand_rel}, owner="shift2", now=_T0 + timedelta(seconds=6), **common)

    # Submitting with valid pinned worker_run_ref under new owner 'shift2' succeeds!
    sub = orw.submit_candidate(store, "pin-ho", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel}, owner="shift2", now=_T0 + timedelta(seconds=6), **common)
    assert sub["stage"] == "pending_acceptance"

    # Tampering acceptance_contract on disk MUST fail integrity on resume AND suppress handoff_bundle!
    raw = json.loads(store.read_text(encoding="utf-8"))
    raw["jobs"]["pin-ho"]["acceptance_contract"]["criteria"].pop()
    store.write_text(json.dumps(raw), encoding="utf-8")
    res_tamper = orw.resume_run(store, "pin-ho", now=_T0 + timedelta(seconds=7), **common)
    assert res_tamper["integrity_ok"] is False and res_tamper["resumable"] is False
    assert res_tamper["handoff_bundle"] is None
    assert "acceptance_contract_drifted_or_tampered" in res_tamper["issues"]
