"""Round 5 corrective hardening tests across Families A-F (written tests-first before production edits).

Uses fresh independent synthetic fixtures (distinct company names, metrics, pages, and keys)
plus proactive lifecycle drift controls to test every systemic invariant.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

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
)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _fresh_paired_fixture(base: Path) -> tuple[dict, str, str]:
    """Independent synthetic paired fixture (different issuer, metrics, multi-metric page, guidance)."""
    fdir = base / "fresh_pfr"
    fdir.mkdir(parents=True, exist_ok=True)
    pub = fdir / "pub_docs.json"
    exp = fdir / "rest_filings.json"
    cand = fdir / "cand.json"
    blind = fdir / "reread.json"

    pub.write_text(json.dumps({
        "schema": "paired_filing_reconcile_v1",
        "task_id": "filing-pair-reconcile",
        "description": "Independent synthetic Q3 FY27 deck + concall fixture for MERIDIAN_SYN.",
        "sources": [
            {
                "doc_id": "MER-D1", "isin": "INE999MER001", "issuer": "MERIDIAN_SYN",
                "source_type": "deck", "period_end": "2026-12-31", "known_at": "2027-01-20T11:00:00+05:30",
                "pages": [
                    {
                        "page": 1,
                        "text": (
                            "MERIDIAN_SYN Q3 FY27 Consolidated Results: "
                            "Consolidated Revenue from Operations was INR 840.0 crore; "
                            "Depreciation and Amortisation was INR 840.0 crore; "
                            "Consolidated Profit After Tax including NCI stood at INR 62.5 crore "
                            "(Prior year Q3 FY26 Revenue INR 710.0 crore)."
                        ),
                        "image_only": False,
                    },
                    {"page": 2, "text": "Logo", "image_only": True},
                ],
            },
            {
                "doc_id": "MER-C1", "isin": "INE999MER001", "issuer": "MERIDIAN_SYN",
                "source_type": "transcript", "period_end": "2026-12-31", "known_at": "2027-01-21T15:00:00+05:30",
                "pages": [
                    {
                        "page": 1,
                        "text": (
                            "MD Ravi: On a consolidated basis for Q3 FY27, Revenue from Operations reached INR 8,420.0 million "
                            "and Consolidated PAT was INR 62.5 crore. "
                            "CFO Meera: We expect 12% margin expansion in FY28 assuming stable power tariffs."
                        ),
                        "image_only": False,
                    },
                ],
            },
        ],
    }, indent=2), encoding="utf-8")

    exp.write_text(json.dumps({
        "schema": "paired_filing_reconcile_v1",
        "task_id": "filing-pair-reconcile",
        "required_basis": "consolidated",
        "cutoff_at": "2027-01-25T23:59:59+05:30",
        "short_page_min_chars": 30,
        "required_concepts": ["revenue_from_operations", "pat_including_nci"],
        "filings": [
            {"filing_id": "MER-FIL-REV", "isin": "INE999MER001", "issuer": "MERIDIAN_SYN", "period_end": "2026-12-31", "basis": "consolidated", "concept": "revenue_from_operations", "value": "840.0", "unit": "INR crore", "currency": "INR", "known_at": "2027-01-19T18:00:00+05:30"},
            {"filing_id": "MER-FIL-PAT", "isin": "INE999MER001", "issuer": "MERIDIAN_SYN", "period_end": "2026-12-31", "basis": "consolidated", "concept": "pat_including_nci", "value": "62.5", "unit": "INR crore", "currency": "INR", "known_at": "2027-01-19T18:00:00+05:30"},
        ],
    }, indent=2), encoding="utf-8")

    cand.write_text(json.dumps({
        "schema": "paired_filing_reconcile_v1",
        "task_id": "filing-pair-reconcile",
        "worker_packets": [{"packet_id": "p-deck", "doc_ids": ["MER-D1"]}, {"packet_id": "p-call", "doc_ids": ["MER-C1"]}],
        "rows": [
            {"doc_id": "MER-D1", "isin": "INE999MER001", "source_type": "deck", "period_end": "2026-12-31", "concept": "revenue_from_operations", "basis": "consolidated", "statement_kind": "realised", "value": "840.0", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Consolidated Revenue from Operations was INR 840.0 crore", "basis_page": 1, "basis_quote": "Consolidated Results", "corroboration_status": "verified"},
            {"doc_id": "MER-D1", "isin": "INE999MER001", "source_type": "deck", "period_end": "2026-12-31", "concept": "pat_including_nci", "basis": "consolidated", "statement_kind": "realised", "value": "62.5", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Consolidated Profit After Tax including NCI stood at INR 62.5 crore", "basis_page": 1, "basis_quote": "Consolidated Results", "corroboration_status": "verified"},
            {"doc_id": "MER-C1", "isin": "INE999MER001", "source_type": "transcript", "period_end": "2026-12-31", "concept": "revenue_from_operations", "basis": "consolidated", "statement_kind": "realised", "value": "8420.0", "unit": "INR million", "currency": "INR", "page": 1, "quote": "Revenue from Operations reached INR 8,420.0 million", "basis_page": 1, "basis_quote": "On a consolidated basis for Q3 FY27", "corroboration_status": "verified"},
            {"doc_id": "MER-C1", "isin": "INE999MER001", "source_type": "transcript", "period_end": "2026-12-31", "concept": "pat_including_nci", "basis": "consolidated", "statement_kind": "realised", "value": "62.5", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Consolidated PAT was INR 62.5 crore", "basis_page": 1, "basis_quote": "On a consolidated basis for Q3 FY27", "corroboration_status": "verified"},
            {"doc_id": "MER-C1", "isin": "INE999MER001", "source_type": "transcript", "period_end": "2026-12-31", "concept": "guidance", "basis": "consolidated", "statement_kind": "forward_guidance", "value": None, "unit": "%", "currency": "INR", "page": 1, "quote": "CFO Meera: We expect 12% margin expansion in FY28 assuming stable power tariffs.", "speaker": "CFO Meera", "horizon": "FY28", "conditions": "assuming stable power tariffs", "corroboration_status": "unverified"},
        ],
        "flagged_pages": [{"doc_id": "MER-D1", "page": 2, "reason": "image_only short slide requires visual review"}],
        "reconciliation_report": [
            {"doc_id": "MER-D1", "concept": "revenue_from_operations", "status": "verified", "filing_id": "MER-FIL-REV"},
            {"doc_id": "MER-D1", "concept": "pat_including_nci", "status": "verified", "filing_id": "MER-FIL-PAT"},
            {"doc_id": "MER-C1", "concept": "revenue_from_operations", "status": "verified", "filing_id": "MER-FIL-REV"},
            {"doc_id": "MER-C1", "concept": "pat_including_nci", "status": "verified", "filing_id": "MER-FIL-PAT"},
        ],
    }, indent=2), encoding="utf-8")

    blind.write_text(json.dumps({
        "schema": "paired_filing_reconcile_blind_reread_v1",
        "task_id": "filing-pair-reconcile",
        "rows": [
            {"doc_id": "MER-D1", "concept": "revenue_from_operations", "basis": "consolidated", "value": "840.0", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Consolidated Revenue from Operations was INR 840.0 crore", "basis_page": 1, "basis_quote": "Consolidated Results"},
            {"doc_id": "MER-D1", "concept": "pat_including_nci", "basis": "consolidated", "value": "62.5", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Consolidated Profit After Tax including NCI stood at INR 62.5 crore", "basis_page": 1, "basis_quote": "Consolidated Results"},
            {"doc_id": "MER-C1", "concept": "revenue_from_operations", "basis": "consolidated", "value": "8420.0", "unit": "INR million", "currency": "INR", "page": 1, "quote": "Revenue from Operations reached INR 8,420.0 million", "basis_page": 1, "basis_quote": "On a consolidated basis for Q3 FY27"},
            {"doc_id": "MER-C1", "concept": "pat_including_nci", "basis": "consolidated", "value": "62.5", "unit": "INR crore", "currency": "INR", "page": 1, "quote": "Consolidated PAT was INR 62.5 crore", "basis_page": 1, "basis_quote": "On a consolidated basis for Q3 FY27"},
        ],
    }, indent=2), encoding="utf-8")

    anchor = {
        "verifier_id": "paired_filing_reconcile_v1",
        "task_id": "filing-pair-reconcile",
        "fixture_dir": str(fdir),
        "public_input_file": "pub_docs.json", "public_input_sha256": _sha(pub),
        "restricted_expected_file": "rest_filings.json", "restricted_expected_sha256": _sha(exp),
    }
    return anchor, "cand.json", "reread.json"


def _fresh_regression_fixture(base: Path) -> tuple[dict, str]:
    """Independent synthetic regression fixture (distinct stores, keys, currencies, mixed changes)."""
    fdir = base / "fresh_reg"
    fdir.mkdir(parents=True, exist_ok=True)
    pub = fdir / "pub_base.json"
    exp = fdir / "rest_gold.json"
    cand = fdir / "cand.json"

    sel = {"stores": ["alpha.db"], "pages": [7]}
    brows = [
        {"key": "alpha|doc1|7|ebitda", "store": "alpha.db", "doc_key": "doc1", "page": 7, "value": "310.0", "unit": "INR crore", "currency": "INR", "status": "verified"},
        {"key": "alpha|doc1|7|tax", "store": "alpha.db", "doc_key": "doc1", "page": 7, "value": "28.0", "unit": "INR crore", "currency": "INR", "status": "verified"},
        {"key": "beta|doc9|3|rev", "store": "beta.db", "doc_key": "doc9", "page": 3, "value": "950.0", "unit": "INR crore", "currency": "INR", "status": "verified"},
    ]
    goldens = [
        {"key": "alpha|doc1|7|ebitda", "grade": "RIGHT", "expect": {"value": "310.0", "status": "verified"}},
        {"key": "alpha|doc1|7|tax", "grade": "WRONG", "expect": {"value": "-28.0", "status": "verified"}},
        {"key": "beta|doc9|3|rev", "grade": "RIGHT", "expect": {"value": "950.0", "status": "verified"}},
    ]
    pub.write_text(json.dumps({"schema": "scoped_regression_v1", "task_id": "fast-fix-loop-regress", "selector": sel, "baseline_rows": brows}), encoding="utf-8")
    exp.write_text(json.dumps({"schema": "scoped_regression_v1", "task_id": "fast-fix-loop-regress", "selector": sel, "baseline_rows": brows, "golden_expectations": goldens}), encoding="utf-8")
    crows = copy.deepcopy(brows)
    crows[1]["value"] = "-28.0"
    cand.write_text(json.dumps({
        "schema": "scoped_regression_v1", "task_id": "fast-fix-loop-regress",
        "selector_used": sel, "candidate_rows": crows,
        "reported_diff": {
            "changed_keys": ["alpha|doc1|7|tax"], "added_keys": [], "removed_keys": [],
            "rows": [{"key": "alpha|doc1|7|tax", "before": {"value": "28.0"}, "after": {"value": "-28.0"}, "reason": "Restored tax outflow sign on page 7"}],
            "summary": {"still_right": 2, "newly_broken": 0, "fixed": 1, "still_wrong": 0},
        },
    }), encoding="utf-8")
    anchor = {
        "verifier_id": "scoped_regression_v1", "task_id": "fast-fix-loop-regress",
        "fixture_dir": str(fdir),
        "public_input_file": "pub_base.json", "public_input_sha256": _sha(pub),
        "restricted_expected_file": "rest_gold.json", "restricted_expected_sha256": _sha(exp),
    }
    return anchor, "cand.json"


def _run_to_end(store: Path, run_id: str, req: str, anchor: dict, cfile: str, blind: str | None, common: dict):
    s0 = orw.start_run(store, run_id, req, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    assert s0["stage"] == "pending_review", s0
    exp = orw.export_review(store, run_id, now=_T0 + timedelta(seconds=1), **common)
    ing = orw.ingest_review(store, run_id, _make_envelope(exp["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)), owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    sub = orw.submit_candidate(store, run_id, {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cfile}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    if sub["stage"] != "pending_acceptance":
        return sub["stage"], sub
    rec = {
        "reviewer": "r2", "review_run_ref": _RREF_SIM, "verdict": "accept",
        "reason": "Simulated affirmative reviewer vote for negative deterministic gate test.",
        "bound_run_id": run_id, "bound_revision": 0,
        "bound_plan_fingerprint": s0["context_fingerprint"],
        "bound_contract_sha256": s0["contract_sha256"],
        "bound_review_receipt_sha256": ing["receipt_sha256"],
        "bound_candidate_sha256": sub["candidate"]["candidate_sha256"],
    }
    if blind:
        rec["blind_reread_file"] = blind
    acc = orw.accept_candidate(store, run_id, rec, now=_T0 + timedelta(seconds=5), **common)
    return acc["stage"], acc


# ---------------------------------------------------------------------------
# Family A: Missing Evidence Hold Before Review/Assignment & controller-context-plan Export
# ---------------------------------------------------------------------------

def test_family_a_domain_task_without_anchor_holds_before_review_and_context_plan_exports_cleanly(planner_env):
    store = planner_env["tmp"] / "fam_a.json"
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # 1. Domain task without evidence anchor MUST hold BEFORE review/assignment (not pending_review!).
    s_no_ev = orw.start_run(store, "a-no-ev", _Q_PAIR, owner="ctrl", fixture_anchor=None, now=_T0, **common)
    assert s_no_ev["stage"] == "awaiting_evidence"
    assert s_no_ev["handoff_bundle"] is None
    with pytest.raises(rr.RouterError):
        orw.export_review(store, "a-no-ev", now=_T0 + timedelta(seconds=1), **common)
    with pytest.raises(rr.RouterError):
        orw.export_assignment(store, "a-no-ev", now=_T0 + timedelta(seconds=1), **common)

    # 2. controller-context-plan MUST export worker assignment cleanly with <host_source:decision_log>, NOT trip drive-path guard!
    req_ctrl = "Plan the one-line request workflow with a provenance packet and dependency plan. Keep the parent conversation out."
    s_ctrl = orw.start_run(store, "a-ctrl", req_ctrl, owner="ctrl", now=_T0, **common)
    assert s_ctrl["stage"] == "pending_review"
    e_ctrl = orw.export_review(store, "a-ctrl", now=_T0 + timedelta(seconds=1), **common)
    orw.ingest_review(store, "a-ctrl", _make_envelope(e_ctrl["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)), owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    asgn = orw.export_assignment(store, "a-ctrl", now=_T0 + timedelta(seconds=4), **common)
    assert asgn["audience"] == "worker_visible"
    assert "<host_source:decision_log>" in asgn["worker_packet"]
    assert "D:/RealityEngine" not in asgn["worker_packet"]


# ---------------------------------------------------------------------------
# Family B: Source Completeness (Paired Deck+Call, Non-empty Filings) & Recursive Leak Guard
# ---------------------------------------------------------------------------

def test_family_b_deck_only_no_filings_and_nested_restricted_keys_rejected_at_intake(planner_env):
    store = planner_env["tmp"] / "fam_b.json"
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # 1. deck_only anchor rejected at start_run!
    anc1, _, _ = _fresh_paired_fixture(planner_env["tmp"] / "b1")
    p1 = Path(anc1["fixture_dir"]) / anc1["public_input_file"]
    d1 = json.loads(p1.read_text(encoding="utf-8"))
    d1["sources"] = d1["sources"][:1]
    p1.write_text(json.dumps(d1), encoding="utf-8")
    anc1["public_input_sha256"] = _sha(p1)
    with pytest.raises(rr.RouterError, match="paired|transcript|source"):
        orw.start_run(store, "b-deck-only", _Q_PAIR, owner="ctrl", fixture_anchor=anc1, now=_T0, **common)

    # 2. no_filings anchor rejected at start_run!
    anc2, _, _ = _fresh_paired_fixture(planner_env["tmp"] / "b2")
    e2 = Path(anc2["fixture_dir"]) / anc2["restricted_expected_file"]
    ed2 = json.loads(e2.read_text(encoding="utf-8"))
    ed2["filings"] = []
    e2.write_text(json.dumps(ed2), encoding="utf-8")
    anc2["restricted_expected_sha256"] = _sha(e2)
    with pytest.raises(rr.RouterError, match="filing|empty|reference"):
        orw.start_run(store, "b-no-filings", _Q_PAIR, owner="ctrl", fixture_anchor=anc2, now=_T0, **common)

    # 3. nested restricted key inside sources[0] rejected recursively at start_run!
    anc3, _, _ = _fresh_paired_fixture(planner_env["tmp"] / "b3")
    p3 = Path(anc3["fixture_dir"]) / anc3["public_input_file"]
    d3 = json.loads(p3.read_text(encoding="utf-8"))
    d3["sources"][0]["golden_expectations"] = ["CANARY_SECRET"]
    p3.write_text(json.dumps(d3), encoding="utf-8")
    anc3["public_input_sha256"] = _sha(p3)
    with pytest.raises(rr.RouterError, match="restricted|unexpected|golden_expectations"):
        orw.start_run(store, "b-nested-key", _Q_PAIR, owner="ctrl", fixture_anchor=anc3, now=_T0, **common)


# ---------------------------------------------------------------------------
# Families C & D: Semantic Line Binding, Basis Quote, Filing ID, Reread, Guidance, Extra Page
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", [
    "mislabelled_depreciation_as_revenue",
    "currency_only_basis_quote",
    "nonexistent_filing_id",
    "empty_reread_quote",
    "invented_guidance_metadata",
    "missing_guidance_row",
    "unverified_all_with_extractable_page",
    "extra_nonexistent_flagged_page",
    "unit_mismatch_vs_quote",
])
def test_families_c_and_d_semantic_and_independent_evidence_probes_rejected(planner_env, mode):
    base = planner_env["tmp"] / mode
    anchor, cfile, bfile = _fresh_paired_fixture(base)
    fdir = Path(anchor["fixture_dir"])
    cand = json.loads((fdir / cfile).read_text(encoding="utf-8"))
    blind = json.loads((fdir / bfile).read_text(encoding="utf-8"))

    if mode == "mislabelled_depreciation_as_revenue":
        cand["rows"][0]["quote"] = "Depreciation and Amortisation was INR 840.0 crore"
        blind["rows"][0]["quote"] = "Depreciation and Amortisation was INR 840.0 crore"
    elif mode == "currency_only_basis_quote":
        cand["rows"][0]["basis_quote"] = "INR"
    elif mode == "nonexistent_filing_id":
        cand["reconciliation_report"][0]["filing_id"] = "NO-SUCH-FILING-999"
    elif mode == "empty_reread_quote":
        for r in blind["rows"]:
            r["quote"] = ""
    elif mode == "invented_guidance_metadata":
        cand["rows"][-1].update(speaker="Made Up Exec", horizon="2045", conditions="zero conditions")
    elif mode == "missing_guidance_row":
        cand["rows"].pop()
    elif mode == "unverified_all_with_extractable_page":
        for r in cand["rows"][:-1]:
            r.update(value=None, corroboration_status="unverified", missing_reason="could not find", quote=None, page=None)
        for rep in cand["reconciliation_report"]:
            rep.update(status="unverified", filing_id=None)
        for br in blind["rows"]:
            br.update(value=None, quote=None, page=None)
    elif mode == "extra_nonexistent_flagged_page":
        cand["flagged_pages"].append({"doc_id": "MER-D1", "page": 777, "reason": "invented blank page"})
    elif mode == "unit_mismatch_vs_quote":
        cand["rows"][0]["unit"] = "INR million"

    (fdir / cfile).write_text(json.dumps(cand), encoding="utf-8")
    (fdir / bfile).write_text(json.dumps(blind), encoding="utf-8")
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)
    stage, payload = _run_to_end(base / "ledger.json", f"cd-{mode[:18]}", _Q_PAIR, anchor, cfile, bfile, common)
    assert stage != "accepted_offline", f"{mode} falsely reached accepted_offline: {payload}"


# ---------------------------------------------------------------------------
# Family E: Complete Derived Diff, Scope-After, Sparse-Golden Unit, Summary Counts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", [
    "false_after_value",
    "inflated_fixed_count",
    "bool_as_int_summary",
    "move_key_out_of_selector_page",
    "change_right_row_unit_sparse_golden",
    "duplicate_audit_row",
    "omit_all_audit_rows",
])
def test_family_e_scoped_regression_complete_derived_diff_probes_rejected(planner_env, mode):
    base = planner_env["tmp"] / mode
    anchor, cfile = _fresh_regression_fixture(base)
    fdir = Path(anchor["fixture_dir"])
    cand = json.loads((fdir / cfile).read_text(encoding="utf-8"))
    diff = cand["reported_diff"]

    if mode == "false_after_value":
        diff["rows"][0]["after"]["value"] = "99999"
    elif mode == "inflated_fixed_count":
        diff["summary"]["fixed"] = 500
    elif mode == "bool_as_int_summary":
        diff["summary"]["newly_broken"] = False
    elif mode == "move_key_out_of_selector_page":
        cand["candidate_rows"][1]["page"] = 333
    elif mode == "change_right_row_unit_sparse_golden":
        row = cand["candidate_rows"][0]
        row["unit"] = "USD million"
        diff["changed_keys"].append(row["key"])
        diff["rows"].append({"key": row["key"], "before": {"unit": "INR crore"}, "after": {"unit": "USD million"}, "reason": "wrong unit"})
    elif mode == "duplicate_audit_row":
        diff["rows"] = diff["rows"] * 2
    elif mode == "omit_all_audit_rows":
        diff["rows"] = []

    (fdir / cfile).write_text(json.dumps(cand), encoding="utf-8")
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)
    stage, payload = _run_to_end(base / "ledger.json", f"e-{mode[:18]}", _Q_REGRESS, anchor, cfile, None, common)
    assert stage != "accepted_offline", f"{mode} falsely reached accepted_offline: {payload}"


# ---------------------------------------------------------------------------
# Family F: Proactive Intent Paraphrases, Read-Only Modifier, Cross-Run Replay, Catalog Tamper
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("req", [
    "Cross-check investor decks and earnings call transcripts against the parent company's individual financial statements only.",
    "Cross-check investor decks and earnings call transcripts solely against separate company accounts.",
    "Reconcile investor decks and earnings call transcripts. For the actual comparison exclude group figures.",
    "Cross-check investor decks and earnings calls against solo entity accounts.",
])
def test_family_f_standalone_and_excluded_group_paraphrases_refused(planner_env, req):
    res = cp.plan_request(
        req, root=planner_env["root"], catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"], enforce_pc_root=False,
    )
    assert res["ready_for_reservation"] is False and res["handoff_bundle"] is None


def test_family_f_readonly_modifier_and_paired_with_guidance_positive_controls(planner_env):
    r1 = cp.plan_request(
        "Keep the raw cache private. Inspect subscription quota and role router availability in read-only mode.",
        root=planner_env["root"], catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"], enforce_pc_root=False,
    )
    assert r1["status"] == "matched" and r1["task"]["id"] == "quota-router-check" and r1["ready_for_reservation"] is True

    r2 = cp.plan_request(
        "Reconcile the metrics and guidance in investor presentations and concall transcripts. Keep forward guidance in scope.",
        root=planner_env["root"], catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"], enforce_pc_root=False,
    )
    assert r2["status"] == "matched" and r2["task"]["id"] == "filing-pair-reconcile" and r2["ready_for_reservation"] is True


def test_family_f_saved_catalog_override_and_mixed_simulation_rejected(planner_env):
    base = planner_env["tmp"] / "proactive"
    anchor, cfile = _fresh_regression_fixture(base)
    store = base / "ledger.json"
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)
    s0 = orw.start_run(store, "f-cat", _Q_REGRESS, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    exp = orw.export_review(store, "f-cat", now=_T0 + timedelta(seconds=1), **common)
    ing = orw.ingest_review(store, "f-cat", _make_envelope(exp["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)), owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    sub = orw.submit_candidate(store, "f-cat", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cfile}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)

    # 1. Mixed simulation=True worker + simulation=False reviewer MUST be rejected!
    mixed_rref = {**_RREF_SIM, "simulation": False}
    with pytest.raises(rr.RouterError, match="simulation"):
        orw.accept_candidate(
            store, "f-cat",
            {"reviewer": "r2", "review_run_ref": mixed_rref, "verdict": "accept", "reason": "Mixed sim flag test",
             "bound_run_id": "f-cat", "bound_revision": 0, "bound_plan_fingerprint": s0["context_fingerprint"],
             "bound_contract_sha256": s0["contract_sha256"], "bound_review_receipt_sha256": ing["receipt_sha256"],
             "bound_candidate_sha256": sub["candidate"]["candidate_sha256"]},
            now=_T0 + timedelta(seconds=5), **common,
        )

    # 2. Tampering active_catalog_path in ledger on rev 0 to a copied weaker catalog MUST fail resume!
    alt_cat = base / "alt_cat.json"
    alt_cat.write_text(planner_env["catalog"].read_text(encoding="utf-8"), encoding="utf-8")
    raw = json.loads(store.read_text(encoding="utf-8"))
    raw["jobs"]["f-cat"]["active_catalog_path"] = str(alt_cat)
    store.write_text(json.dumps(raw), encoding="utf-8")
    res = orw.resume_run(store, "f-cat", now=_T0 + timedelta(seconds=6), **common)
    assert res["integrity_ok"] is False and res["handoff_bundle"] is None
    assert any("catalog_path" in i for i in res["issues"])


# ---------------------------------------------------------------------------
# Mid-Run Disclosed Findings (Local Basis, Multi-Value/Year/Unit, Guidance Value,
# Malformed Nested Data Crash, and Verifier-Authoritative Contract Completeness)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", [
    "local_standalone_under_consolidated_heading",
    "local_section_heading_overrides_top_heading",
    "contradictory_year_in_quote",
    "multiple_values_same_line_ambiguous",
    "conflicting_label_owns_number_not_proximity",
    "unit_scale_mismatch_even_when_normalized_matches",
    "page_header_unit_contradicts_unscaled_quote",
    "guidance_fabricated_value_9999",
    "blind_reread_identical_bytes_or_file",
])
def test_midrun_semantic_local_basis_multivalue_and_guidance_value_rejected(planner_env, mode):
    base = planner_env["tmp"] / f"mr_{mode}"
    anchor, cfile, bfile = _fresh_paired_fixture(base)
    fdir = Path(anchor["fixture_dir"])
    pub_p = fdir / anchor["public_input_file"]
    exp_p = fdir / anchor["restricted_expected_file"]
    pub = json.loads(pub_p.read_text(encoding="utf-8"))
    exp = json.loads(exp_p.read_text(encoding="utf-8"))
    cand = json.loads((fdir / cfile).read_text(encoding="utf-8"))
    blind = json.loads((fdir / bfile).read_text(encoding="utf-8"))

    if mode == "local_standalone_under_consolidated_heading":
        # Top heading still says Consolidated Financial Highlights, while metric quote says Standalone!
        pub["sources"][0]["pages"][0]["text"] = pub["sources"][0]["pages"][0]["text"].replace(
            "Consolidated Revenue from Operations", "Standalone Revenue from Operations"
        )
        cand["rows"][0]["quote"] = cand["rows"][0]["quote"].replace(
            "Consolidated Revenue from Operations", "Standalone Revenue from Operations"
        )
        blind["rows"][0]["quote"] = blind["rows"][0]["quote"].replace(
            "Consolidated Revenue from Operations", "Standalone Revenue from Operations"
        )
    elif mode == "local_section_heading_overrides_top_heading":
        # Top heading says Consolidated Results, then local section heading says Standalone Results!
        pub["sources"][0]["pages"][0]["text"] = (
            "MERIDIAN_SYN Q3 FY27 Consolidated Results. "
            "Standalone Results: Revenue from Operations was INR 840.0 crore; "
            "Consolidated Profit After Tax including NCI stood at INR 62.5 crore."
        )
        cand["rows"][0]["quote"] = "Revenue from Operations was INR 840.0 crore"
        cand["rows"][0]["basis_quote"] = "Consolidated Results"
        blind["rows"][0]["quote"] = "Revenue from Operations was INR 840.0 crore"
    elif mode == "contradictory_year_in_quote":
        pub["sources"][0]["pages"][0]["text"] = pub["sources"][0]["pages"][0]["text"].replace(
            "Consolidated Revenue from Operations was INR 840.0 crore",
            "Q3 FY24 Consolidated Revenue from Operations was INR 840.0 crore",
        )
        cand["rows"][0]["quote"] = "Q3 FY24 Consolidated Revenue from Operations was INR 840.0 crore"
        blind["rows"][0]["quote"] = "Q3 FY24 Consolidated Revenue from Operations was INR 840.0 crore"
    elif mode == "multiple_values_same_line_ambiguous":
        pub["sources"][0]["pages"][0]["text"] = pub["sources"][0]["pages"][0]["text"].replace(
            "Consolidated Revenue from Operations was INR 840.0 crore",
            "Consolidated Revenue from Operations was INR 840.0 crore vs 710.0 crore",
        )
        cand["rows"][0]["quote"] = "Consolidated Revenue from Operations was INR 840.0 crore vs 710.0 crore"
        blind["rows"][0]["quote"] = "Consolidated Revenue from Operations was INR 840.0 crore vs 710.0 crore"
    elif mode == "conflicting_label_owns_number_not_proximity":
        # Finance Costs owns 840.0, Revenue from Operations sits close on the right owning 999.0!
        pub["sources"][0]["pages"][0]["text"] = (
            "MERIDIAN_SYN Q3 FY27 Consolidated Results: "
            "Finance Costs 840.0 crore, Revenue from Operations 999.0 crore; "
            "Consolidated Profit After Tax including NCI stood at INR 62.5 crore."
        )
        cand["rows"][0]["quote"] = "Finance Costs 840.0 crore, Revenue from Operations 999.0 crore"
        blind["rows"][0]["quote"] = "Finance Costs 840.0 crore, Revenue from Operations 999.0 crore"
    elif mode == "unit_scale_mismatch_even_when_normalized_matches":
        # Quote prints 'million' with 840.0, plus another scale 'crore' in parentheses!
        pub["sources"][0]["pages"][0]["text"] = pub["sources"][0]["pages"][0]["text"].replace(
            "INR 840.0 crore", "INR 840.0 million (84.0 crore)"
        )
        cand["rows"][0]["quote"] = "Consolidated Revenue from Operations was INR 840.0 million (84.0 crore)"
        blind["rows"][0]["quote"] = "Consolidated Revenue from Operations was INR 840.0 million (84.0 crore)"
    elif mode == "page_header_unit_contradicts_unscaled_quote":
        pub["sources"][0]["pages"][0]["text"] = (
            "MERIDIAN_SYN Q3 FY27 Consolidated Results (in INR million): "
            "Consolidated Revenue from Operations was 840.0; "
            "Consolidated Profit After Tax including NCI stood at INR 62.5 crore."
        )
        cand["rows"][0]["quote"] = "Consolidated Revenue from Operations was 840.0"
        blind["rows"][0]["quote"] = "Consolidated Revenue from Operations was 840.0"
    elif mode == "guidance_fabricated_value_9999":
        # Untouched 11% guidance quote + true metadata, but fabricated value='9999'!
        cand["rows"][-1]["value"] = "9999"
    elif mode == "blind_reread_identical_bytes_or_file":
        bfile = cfile  # Attempt reusing exact candidate_file as blind_reread_file!

    pub_p.write_text(json.dumps(pub), encoding="utf-8")
    exp_p.write_text(json.dumps(exp), encoding="utf-8")
    anchor["public_input_sha256"] = _sha(pub_p)
    anchor["restricted_expected_sha256"] = _sha(exp_p)
    (fdir / cfile).write_text(json.dumps(cand), encoding="utf-8")
    if bfile != cfile:
        (fdir / bfile).write_text(json.dumps(blind), encoding="utf-8")

    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)
    if mode == "blind_reread_identical_bytes_or_file":
        with pytest.raises(rr.RouterError, match="blind_reread_file cannot reuse candidate_file"):
            _run_to_end(base / "ledger.json", "mr-same-br", _Q_PAIR, anchor, cfile, bfile, common)
    else:
        stage, payload = _run_to_end(base / "ledger.json", f"mr-{mode[:16]}", _Q_PAIR, anchor, cfile, bfile, common)
        assert stage != "accepted_offline", f"{mode} falsely reached accepted_offline: {payload}"


def test_midrun_malformed_nested_candidate_returns_controlled_refusal_not_typeerror(planner_env):
    """reported_diff.rows=[None] and unhashable/malformed nested fields must return controlled refusal (API + CLI)."""
    base = planner_env["tmp"] / "mr_malformed"
    anchor, cfile = _fresh_regression_fixture(base)
    fdir = Path(anchor["fixture_dir"])
    cand = json.loads((fdir / cfile).read_text(encoding="utf-8"))
    cand["reported_diff"]["rows"] = [None]
    (fdir / cfile).write_text(json.dumps(cand), encoding="utf-8")

    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)
    stage, payload = _run_to_end(base / "ledger.json", "mr-null-row", _Q_REGRESS, anchor, cfile, None, common)
    assert stage == "candidate_failed", f"expected controlled candidate_failed, got {stage}: {payload}"

    # Also test unhashable list/dict inside paired filing candidate rows (must not raise TypeError: unhashable type)!
    base2 = planner_env["tmp"] / "mr_unhashable"
    anchor2, cfile2, bfile2 = _fresh_paired_fixture(base2)
    fdir2 = Path(anchor2["fixture_dir"])
    cand2 = json.loads((fdir2 / cfile2).read_text(encoding="utf-8"))
    cand2["rows"][0]["doc_id"] = ["unhashable"]
    cand2["flagged_pages"] = [None, {"doc_id": {"bad": 1}, "page": 2, "reason": "x"}]
    cand2["reconciliation_report"] = [None]
    (fdir2 / cfile2).write_text(json.dumps(cand2), encoding="utf-8")
    stage2, payload2 = _run_to_end(base2 / "ledger.json", "mr-unhash", _Q_PAIR, anchor2, cfile2, bfile2, common)
    assert stage2 == "candidate_failed", f"expected controlled candidate_failed, got {stage2}: {payload2}"


@pytest.mark.parametrize("mutation", [
    "add_requires_human_to_regress_step",
    "add_operator_signoff_step",
    "add_step_only_second_baseline_comparison",
    "add_unmapped_prohibition",
    "retain_only_single_criterion_in_spec_with_1000_fix_false_summary",
    "demote_verifier_check_required_false",
    "add_unmapped_allowed_output",
    "add_extra_qualifier_reporting_unchanged_row_counts",
    "add_extra_conjunct_to_existing_acceptance",
])
def test_midrun_architecture_contract_completeness_independent_of_catalog_author(planner_env, mutation):
    """Contract completeness MUST NOT trust a catalog author omitting verifier checks, human gates, step rules, outputs, or prohibitions."""
    base = planner_env["tmp"] / f"arch_{mutation}"
    anchor, cfile = _fresh_regression_fixture(base)
    fdir = Path(anchor["fixture_dir"])

    cat = copy.deepcopy(planner_env["cfg"])
    for t in cat["tasks"]:
        if t["id"] == "fast-fix-loop-regress":
            if mutation == "add_requires_human_to_regress_step":
                t["steps"][-1]["requires_human"] = True
            elif mutation == "add_operator_signoff_step":
                t["steps"].append({
                    "id": "operator_signoff",
                    "title": "Operator manual signoff on regression result",
                    "role": "review",
                    "depends_on": ["regress"],
                    "inputs": ["regression report"],
                    "outputs": ["signed operator attestation"],
                    "acceptance": ["operator manually signs off"],
                    "stop_conditions": ["operator rejects"],
                    "requires_human": True,
                })
            elif mutation == "add_step_only_second_baseline_comparison":
                t["steps"][-1]["acceptance"].append("compare candidate against a second baseline with zero delta")
            elif mutation == "add_unmapped_prohibition":
                t["scope"]["forbidden"].append("external network calls or third-party FX table lookups")
            elif mutation == "retain_only_single_criterion_in_spec_with_1000_fix_false_summary":
                t["acceptance_spec"]["criteria"] = [t["acceptance_spec"]["criteria"][0]]
                # Also inject the 1000-fix false summary into candidate!
                cand = json.loads((fdir / cfile).read_text(encoding="utf-8"))
                cand["reported_diff"]["summary"]["fixed"] = 1000
                (fdir / cfile).write_text(json.dumps(cand), encoding="utf-8")
            elif mutation == "demote_verifier_check_required_false":
                t["acceptance_spec"]["criteria"][-1]["required"] = False
            elif mutation == "add_unmapped_allowed_output":
                t["scope"]["allowed_outputs"].append("executive PDF audit certificate")
            elif mutation == "add_extra_qualifier_reporting_unchanged_row_counts":
                # Noun-overlap trap: distinct constraint on counts must NOT match row-filter obligation!
                t["scope"]["forbidden"].append("Reporting unchanged row counts")
            elif mutation == "add_extra_conjunct_to_existing_acceptance":
                t["acceptance"][0] = t["acceptance"][0] + " and unchanged footnote metadata checksum"

    mut_cat = base / "mut_catalog.json"
    mut_cat.write_text(json.dumps(cat, indent=2), encoding="utf-8")
    common = dict(root=planner_env["root"], catalog_path=mut_cat,
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # 1. Inspect contract directly via build_acceptance_contract -> MUST NOT report complete!
    plan = cp.plan_request(_Q_REGRESS, **common)
    assert plan["ready_for_reservation"] is True
    cat_task = next(t for t in cat["tasks"] if t["id"] == "fast-fix-loop-regress")
    contract = ac.build_acceptance_contract(plan, cat_task, revision=0)
    assert contract["automated_complete_possible"] is False, (
        f"{mutation} falsely reported automated_complete_possible=True: {contract}"
    )
    assert contract["coverage_status"] in ("partial_manual", "uncovered"), contract["coverage_status"]
    assert contract["missing_coverage_reasons"]

    # 2. Binding the verifier anchor at start_run MUST refuse (cannot certify incomplete/manual contract)!
    with pytest.raises(rr.RouterError, match="cannot bind verifier|coverage_status"):
        orw.start_run(base / "ledger.json", f"arch-{mutation[:15]}", _Q_REGRESS, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)

    # 3. Starting without anchor allows investigation/preview only and holds at pending_manual_proof on submit (NEVER accepted_offline)!
    s0 = orw.start_run(base / "ledger2.json", f"arch2-{mutation[:14]}", _Q_REGRESS, owner="ctrl", now=_T0, **common)
    assert s0["stage"] == "pending_review"
    exp = orw.export_review(base / "ledger2.json", f"arch2-{mutation[:14]}", now=_T0 + timedelta(seconds=1), **common)
    orw.ingest_review(base / "ledger2.json", f"arch2-{mutation[:14]}", _make_envelope(exp["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)), owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    sub = orw.submit_candidate(base / "ledger2.json", f"arch2-{mutation[:14]}", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cfile}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    assert sub["stage"] == "pending_manual_proof"


def test_proactive_cross_run_replay_filing_restatement_and_mixed_regression(planner_env):
    """Verify cross-run run_id replay rejection, explicit restatement vs duplicate conflict, and mixed regression add/delete/no-op."""
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # 1. Cross-run worker_run_ref.run_id reuse across two runs in one ledger MUST fail!
    base = planner_env["tmp"] / "xrun"
    anchor, cfile = _fresh_regression_fixture(base)
    store = base / "ledger.json"
    _run_to_end(store, "xr-1", _Q_REGRESS, anchor, cfile, None, common)
    s2 = orw.start_run(store, "xr-2", _Q_REGRESS, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    e2 = orw.export_review(store, "xr-2", now=_T0 + timedelta(seconds=1), **common)
    orw.ingest_review(store, "xr-2", _make_envelope(e2["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)), owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    with pytest.raises(rr.RouterError, match="already consumed"):
        orw.submit_candidate(store, "xr-2", {"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cfile}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)

    # 2. Conflicting duplicate filings rejected; explicit restatement (restates_filing_id + later known_at <= cutoff) accepted!
    base_f = planner_env["tmp"] / "fil_conflict"
    a_f, cf_f, bf_f = _fresh_paired_fixture(base_f)
    exp_p = Path(a_f["fixture_dir"]) / a_f["restricted_expected_file"]
    edata = json.loads(exp_p.read_text(encoding="utf-8"))
    dup_fil = copy.deepcopy(edata["filings"][0])
    dup_fil["filing_id"] = "FIL-MER-01-CONFLICT"
    dup_fil["value"] = "900.0"
    edata["filings"].append(dup_fil)
    exp_p.write_text(json.dumps(edata), encoding="utf-8")
    a_f["restricted_expected_sha256"] = _sha(exp_p)
    with pytest.raises(rr.RouterError, match="conflicting duplicate filing"):
        orw.start_run(base_f / "l1.json", "dup-f", _Q_PAIR, owner="ctrl", fixture_anchor=a_f, now=_T0, **common)

    # Turn duplicate into valid restatement of original filing (original=900.0 -> restated=840.0 at later known_at <= cutoff)!
    edata["filings"][0]["value"] = "900.0"
    edata["filings"][-1]["value"] = "840.0"
    edata["filings"][-1]["filing_id"] = "MER-FIL-REV-RESTATED"
    edata["filings"][-1]["known_at"] = "2027-01-20T09:00:00+05:30"
    edata["filings"][-1]["restates_filing_id"] = "MER-FIL-REV"
    exp_p.write_text(json.dumps(edata), encoding="utf-8")
    a_f["restricted_expected_sha256"] = _sha(exp_p)
    cand_p = Path(a_f["fixture_dir"]) / cf_f
    cdata = json.loads(cand_p.read_text(encoding="utf-8"))
    for rep in cdata["reconciliation_report"]:
        if rep["filing_id"] == "MER-FIL-REV":
            rep["filing_id"] = "MER-FIL-REV-RESTATED"
    cand_p.write_text(json.dumps(cdata), encoding="utf-8")
    st_rest, _ = _run_to_end(base_f / "l2.json", "rest-f", _Q_PAIR, a_f, cf_f, bf_f, common)
    assert st_rest == "accepted_offline"

    # 3. Legitimate mixed regression diff (in-scope addition + in-scope fix + in-scope deletion of WRONG row) & no-op diff!
    base_m = planner_env["tmp"] / "reg_mixed"
    a_m, cf_m = _fresh_regression_fixture(base_m)
    cand_mp = Path(a_m["fixture_dir"]) / cf_m
    cm = json.loads(cand_mp.read_text(encoding="utf-8"))
    # Add an in-scope row on page 7 (alpha.db) alongside fixing the WRONG row!
    new_row = {"key": "alpha|doc1|7|extra", "store": "alpha.db", "doc_key": "doc1", "page": 7, "value": "5.0", "unit": "INR crore", "currency": "INR", "status": "verified"}
    cm["candidate_rows"].append(new_row)
    cm["reported_diff"]["added_keys"] = ["alpha|doc1|7|extra"]
    cm["reported_diff"]["rows"].append({"key": "alpha|doc1|7|extra", "before": None, "after": {"value": "5.0"}, "reason": "added in-scope footnote row"})
    cm["reported_diff"]["summary"]["added"] = 1
    cand_mp.write_text(json.dumps(cm), encoding="utf-8")
    st_mix, _ = _run_to_end(base_m / "lm.json", "mix-ok", _Q_REGRESS, a_m, cf_m, None, common)
    assert st_mix == "accepted_offline"

    # 4. No-op regression diff (zero changes, WRONG row stays still_wrong, RIGHT rows stay still_right) passes cleanly!
    base_n = planner_env["tmp"] / "reg_noop"
    a_n, cf_n = _fresh_regression_fixture(base_n)
    pub_np = Path(a_n["fixture_dir"]) / a_n["public_input_file"]
    cand_np = Path(a_n["fixture_dir"]) / cf_n
    brows = json.loads(pub_np.read_text(encoding="utf-8"))["baseline_rows"]
    cn = json.loads(cand_np.read_text(encoding="utf-8"))
    cn["candidate_rows"] = brows
    cn["reported_diff"] = {
        "changed_keys": [], "added_keys": [], "removed_keys": [], "rows": [],
        "summary": {"still_right": 2, "newly_broken": 0, "fixed": 0, "still_wrong": 1},
    }
    cand_np.write_text(json.dumps(cn), encoding="utf-8")
    st_noop, _ = _run_to_end(base_n / "ln.json", "noop-ok", _Q_REGRESS, a_n, cf_n, None, common)
    assert st_noop == "accepted_offline"


def test_midrun_positive_controls_and_defense_in_depth_and_cli_null_row(planner_env):
    """Positive grounded guidance value ('12%'), direct evaluate_candidate defense-in-depth, and CLI exit-2 on rows=[None]."""
    import subprocess
    import sys

    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # 1. Grounded numeric guidance value ('12%' matching 'We expect 12% margin expansion in FY28') passes!
    base_g = planner_env["tmp"] / "guid_val_ok"
    a_g, cf_g, bf_g = _fresh_paired_fixture(base_g)
    cand_gp = Path(a_g["fixture_dir"]) / cf_g
    cg = json.loads(cand_gp.read_text(encoding="utf-8"))
    cg["rows"][-1]["value"] = "12%"
    cand_gp.write_text(json.dumps(cg), encoding="utf-8")
    st_g, _ = _run_to_end(base_g / "lg.json", "guid-val-ok", _Q_PAIR, a_g, cf_g, bf_g, common)
    assert st_g == "accepted_offline"

    # 2. Direct evaluate_candidate defense-in-depth: even if contract.criteria was bypassed to 1 criterion,
    #    1000-fix false summary STILL fails inside evaluate_candidate!
    base_d = planner_env["tmp"] / "did_reg"
    a_d, cf_d = _fresh_regression_fixture(base_d)
    cand_dp = Path(a_d["fixture_dir"]) / cf_d
    cd = json.loads(cand_dp.read_text(encoding="utf-8"))
    cd["reported_diff"]["summary"]["fixed"] = 1000
    cand_dp.write_text(json.dumps(cd), encoding="utf-8")
    plan_r = cp.plan_request(_Q_REGRESS, **common)
    cat_r = next(t for t in planner_env["cfg"]["tasks"] if t["id"] == "fast-fix-loop-regress")
    full_contract = ac.build_acceptance_contract(plan_r, cat_r, revision=0)
    bypassed = copy.deepcopy(full_contract)
    bypassed["criteria"] = [bypassed["criteria"][0]]
    ev_ok, ev_out = ac.evaluate_candidate(bypassed, a_d, cand_dp, is_acceptance=False)
    assert ev_ok is False and ev_out["status"] == "failed"
    assert "auditability_and_domain_summary" in ev_out["reason"]

    # 3. Fresh-process CLI on reported_diff.rows=[None] returns controlled exit 2 + JSON (zero Python traceback!).
    base_cli = planner_env["tmp"] / "cli_null_row"
    a_c, cf_c = _fresh_regression_fixture(base_cli)
    cand_cp = Path(a_c["fixture_dir"]) / cf_c
    cc = json.loads(cand_cp.read_text(encoding="utf-8"))
    cc["reported_diff"]["rows"] = [None]
    cand_cp.write_text(json.dumps(cc), encoding="utf-8")

    store = base_cli / "sandbox" / "cli_null.json"
    anchor_f = base_cli / "anchor.json"
    anchor_f.write_text(json.dumps(a_c), encoding="utf-8")
    sub_f = base_cli / "sub.json"
    sub_f.write_text(json.dumps({"author": "w1", "worker_run_ref": _WREF_SIM, "candidate_file": cf_c}), encoding="utf-8")

    def _cli(*args):
        return subprocess.run(
            [
                sys.executable, "-I", "-B", "reality_engine/scripts/workflow.py", "review", *args,
                "--store", str(store), "--root", str(planner_env["root"]),
                "--catalog", str(planner_env["catalog"]), "--decision-log", str(planner_env["dl"]),
                "--allow-alt-root",
            ],
            capture_output=True, text=True, check=False,
        )

    assert _cli("start", "cli-null-1", _Q_REGRESS, "--fixture-anchor", str(anchor_f)).returncode == 0
    p_ex = _cli("export-review", "cli-null-1")
    assert p_ex.returncode == 0
    rec_f = base_cli / "rec.json"
    rec_f.write_text(json.dumps(_make_envelope(json.loads(p_ex.stdout)["correlation"], at=datetime.now(timezone.utc))), encoding="utf-8")
    assert _cli("ingest-review", "cli-null-1", str(rec_f)).returncode == 0
    p_sub = _cli("submit-candidate", "cli-null-1", str(sub_f))
    assert p_sub.returncode == 2, f"expected exit 2, got {p_sub.returncode}: stdout={p_sub.stdout} stderr={p_sub.stderr}"
    assert p_sub.stderr == ""
    d_sub = json.loads(p_sub.stdout)
    assert d_sub["stage"] == "candidate_failed" and "not an object" in d_sub["check"]["reason"]
