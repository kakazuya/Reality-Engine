"""Focused tests for post-plan review packet, Gemini Decision 2 adapter, and offline review workflow (v3).

Uses disposable tmp_path fixtures, trusted pure-Python domain verifiers (zero worker code execution),
controller-pinned public/restricted evidence separation, host-supplied distinct worker/review run refs,
and injected offline transports only.
No network, no live models, no credentials, no quota reservations, no store writes.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from reality_engine.scripts import acceptance_contracts as ac
from reality_engine.scripts import context_planner as cp
from reality_engine.scripts import decision_adapter as da
from reality_engine.scripts import offline_review as orw
from reality_engine.scripts import role_router as rr
from reality_engine.tests.test_context_planner import env as planner_env  # noqa: F401  (pytest fixture)

_Q_PAIR = "Cross-check investor presentations and earnings call transcripts against consolidated filings."
_Q_REGRESS = "Run the scoped golden regression check using our selector against the baseline copy."
_T0 = datetime(2026, 12, 20, 18, 0, 0, tzinfo=timezone.utc)

_WREF_SIM = {
    "session_id": "sess-worker-001",
    "run_id": "wrun-001",
    "provider": "antigravity",
    "model": "gemini-helium",
    "effort": "high",
    "simulation": True,
}
_RREF_SIM = {
    "session_id": "sess-review-002",
    "run_id": "rrun-002",
    "provider": "antigravity",
    "model": "gemini-helium",
    "effort": "high",
    "simulation": True,
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_envelope(
    corr: dict,
    *,
    choice: str = "aligned",
    probs: dict | None = None,
    model: str = da.MODEL_ID,
    at: datetime | None = None,
    status: int = 200,
    include_usage: bool = True,
) -> dict:
    """Build a realistic redacted SystemOne Decision 2 wire envelope."""
    if probs is None:
        if choice == "aligned":
            probs = {"aligned": 0.91, "conflict": 0.06, "uncertain": 0.03}
        elif choice == "conflict":
            probs = {"aligned": 0.06, "conflict": 0.91, "uncertain": 0.03}
        else:
            probs = {"aligned": 0.05, "conflict": 0.05, "uncertain": 0.90}
    resp: dict = {
        "model": model,
        "answers": {
            "route": {
                "type": "choice",
                "choice": choice,
                "probabilities": probs,
                "confidence": probs.get(choice, 0.0) if isinstance(probs, dict) else 0.0,
            }
        },
    }
    if include_usage:
        resp["usage"] = {
            "input_tokens": 248,
            "output_tokens": 0,
            "cost": 0,
            "opencode": {
                "billing_source": "[redacted]",
                "list_cost": 2.48e-05,
                "allowance": 0.00015,
                "tokens": {"input": 248, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0},
            },
        }
    return {
        "status": status,
        "at": (at or (_T0 + timedelta(seconds=5))).isoformat(),
        "correlation": copy.deepcopy(corr),
        "response": resp,
    }


def _make_paired_filing_fixture(
    base: Path,
    *,
    task_id: str = "filing-pair-reconcile",
    bad_candidate: bool = False,
) -> tuple[dict, str, str]:
    """Build a realistic domain fixture for paired_filing_reconcile_v1 (public sources + restricted filings)."""
    fdir = base / f"pfr_fixture_{task_id}"
    fdir.mkdir(parents=True, exist_ok=True)
    pub = fdir / "public_sources.json"
    exp = fdir / "restricted_filings.json"
    cand = fdir / "candidate.json"
    blind = fdir / "blind_reread.json"

    pub.write_text(json.dumps({
        "schema": "paired_filing_reconcile_v1",
        "task_id": task_id,
        "description": "Synthetic paired investor presentation and earnings call text pages for one issuer.",
        "sources": [
            {
                "doc_id": "SYN-DECK-1",
                "isin": "INE000SYN001",
                "issuer": "SYNTH_CO",
                "source_type": "deck",
                "period_end": "2026-09-30",
                "known_at": "2026-10-20T12:00:00+05:30",
                "pages": [
                    {"page": 1, "text": "SYNTH_CO Q2 FY27 Consolidated Financial Highlights: Consolidated Revenue from Operations was INR 1,250.0 crore and Consolidated PAT (including NCI) stood at (12.5) crore.", "image_only": False},
                    {"page": 2, "text": "Chart slide", "image_only": True},
                ],
            },
            {
                "doc_id": "SYN-CALL-1",
                "isin": "INE000SYN001",
                "issuer": "SYNTH_CO",
                "source_type": "transcript",
                "period_end": "2026-09-30",
                "known_at": "2026-10-21T16:00:00+05:30",
                "pages": [
                    {"page": 1, "text": "CFO: On a consolidated basis for Q2 FY27, Revenue from Operations reached INR 12,550.0 million while Consolidated PAT was INR -12.5 crore. CEO: We expect 15% volume growth in FY27 subject to normal monsoon.", "image_only": False},
                ],
            },
        ],
    }, indent=2), encoding="utf-8")

    exp.write_text(json.dumps({
        "schema": "paired_filing_reconcile_v1",
        "task_id": task_id,
        "required_basis": "consolidated",
        "cutoff_at": "2026-10-25T23:59:59+05:30",
        "short_page_min_chars": 40,
        "required_concepts": ["revenue_from_operations", "pat_including_nci"],
        "filings": [
            {
                "filing_id": "FIL-SYN-01",
                "isin": "INE000SYN001",
                "issuer": "SYNTH_CO",
                "period_end": "2026-09-30",
                "basis": "consolidated",
                "concept": "revenue_from_operations",
                "value": "1250.0",
                "unit": "INR crore",
                "currency": "INR",
                "known_at": "2026-10-19T18:00:00+05:30",
            },
            {
                "filing_id": "FIL-SYN-02",
                "isin": "INE000SYN001",
                "issuer": "SYNTH_CO",
                "period_end": "2026-09-30",
                "basis": "consolidated",
                "concept": "pat_including_nci",
                "value": "-12.5",
                "unit": "INR crore",
                "currency": "INR",
                "known_at": "2026-10-19T18:00:00+05:30",
            },
        ],
    }, indent=2), encoding="utf-8")

    rows = [
        {
            "doc_id": "SYN-DECK-1", "isin": "INE000SYN001", "source_type": "deck", "period_end": "2026-09-30",
            "concept": "revenue_from_operations", "basis": "standalone" if bad_candidate else "consolidated",
            "statement_kind": "realised", "value": "1250.0", "unit": "INR crore", "currency": "INR",
            "page": 1, "quote": "Consolidated Revenue from Operations was INR 1,250.0 crore",
            "basis_page": 1, "basis_quote": "Consolidated Financial Highlights",
            "corroboration_status": "verified",
        },
        {
            "doc_id": "SYN-DECK-1", "isin": "INE000SYN001", "source_type": "deck", "period_end": "2026-09-30",
            "concept": "pat_including_nci", "basis": "consolidated",
            "statement_kind": "realised", "value": "-12.5", "unit": "INR crore", "currency": "INR",
            "page": 1, "quote": "Consolidated PAT (including NCI) stood at (12.5) crore",
            "basis_page": 1, "basis_quote": "Consolidated PAT",
            "corroboration_status": "verified",
        },
        {
            "doc_id": "SYN-CALL-1", "isin": "INE000SYN001", "source_type": "transcript", "period_end": "2026-09-30",
            "concept": "revenue_from_operations", "basis": "consolidated",
            "statement_kind": "realised", "value": "12550.0", "unit": "INR million", "currency": "INR",
            "page": 1, "quote": "Revenue from Operations reached INR 12,550.0 million",
            "basis_page": 1, "basis_quote": "On a consolidated basis for Q2 FY27",
            "corroboration_status": "verified",
        },
        {
            "doc_id": "SYN-CALL-1", "isin": "INE000SYN001", "source_type": "transcript", "period_end": "2026-09-30",
            "concept": "pat_including_nci", "basis": "consolidated",
            "statement_kind": "realised", "value": "-12.5", "unit": "INR crore", "currency": "INR",
            "page": 1, "quote": "Consolidated PAT was INR -12.5 crore",
            "basis_page": 1, "basis_quote": "On a consolidated basis for Q2 FY27",
            "corroboration_status": "verified",
        },
        {
            "doc_id": "SYN-CALL-1", "isin": "INE000SYN001", "source_type": "transcript", "period_end": "2026-09-30",
            "concept": "guidance", "basis": "consolidated",
            "statement_kind": "forward_guidance", "value": None, "unit": "%", "currency": "INR",
            "page": 1, "quote": "CEO: We expect 15% volume growth in FY27 subject to normal monsoon.",
            "speaker": "CEO", "horizon": "FY27", "conditions": "subject to normal monsoon",
            "corroboration_status": "unverified",
        },
    ]
    cand.write_text(json.dumps({
        "schema": "paired_filing_reconcile_v1",
        "task_id": task_id,
        "worker_packets": [
            {"packet_id": "deck-1", "doc_ids": ["SYN-DECK-1"]},
            {"packet_id": "call-1", "doc_ids": ["SYN-CALL-1"]},
        ],
        "rows": rows,
        "flagged_pages": [
            {"doc_id": "SYN-DECK-1", "page": 2, "reason": "image_only short slide requires visual review"},
        ],
        "reconciliation_report": [
            {"doc_id": "SYN-DECK-1", "concept": "revenue_from_operations", "status": "verified", "filing_id": "FIL-SYN-01"},
            {"doc_id": "SYN-DECK-1", "concept": "pat_including_nci", "status": "verified", "filing_id": "FIL-SYN-02"},
            {"doc_id": "SYN-CALL-1", "concept": "revenue_from_operations", "status": "verified", "filing_id": "FIL-SYN-01"},
            {"doc_id": "SYN-CALL-1", "concept": "pat_including_nci", "status": "verified", "filing_id": "FIL-SYN-02"},
        ],
    }, indent=2), encoding="utf-8")

    blind.write_text(json.dumps({
        "schema": "paired_filing_reconcile_blind_reread_v1",
        "task_id": task_id,
        "rows": [
            {"doc_id": "SYN-DECK-1", "concept": "revenue_from_operations", "basis": "consolidated", "value": "1250.0", "page": 1, "quote": "Consolidated Revenue from Operations was INR 1,250.0 crore"},
            {"doc_id": "SYN-DECK-1", "concept": "pat_including_nci", "basis": "consolidated", "value": "-12.5", "page": 1, "quote": "Consolidated PAT (including NCI) stood at (12.5) crore"},
            {"doc_id": "SYN-CALL-1", "concept": "revenue_from_operations", "basis": "consolidated", "value": "12550.0", "page": 1, "quote": "Revenue from Operations reached INR 12,550.0 million"},
            {"doc_id": "SYN-CALL-1", "concept": "pat_including_nci", "basis": "consolidated", "value": "-12.5", "page": 1, "quote": "Consolidated PAT was INR -12.5 crore"},
        ],
    }, indent=2), encoding="utf-8")

    anchor = {
        "verifier_id": "paired_filing_reconcile_v1",
        "task_id": task_id,
        "fixture_dir": str(fdir),
        "public_input_file": "public_sources.json",
        "public_input_sha256": _sha(pub),
        "restricted_expected_file": "restricted_filings.json",
        "restricted_expected_sha256": _sha(exp),
    }
    return anchor, "candidate.json", "blind_reread.json"


def _make_scoped_regression_fixture(
    base: Path,
    *,
    task_id: str = "fast-fix-loop-regress",
    break_right: bool = False,
) -> tuple[dict, str]:
    """Build a realistic domain fixture for scoped_regression_v1 (baseline + pinned goldens + selector)."""
    fdir = base / f"reg_fixture_{task_id}"
    fdir.mkdir(parents=True, exist_ok=True)
    pub = fdir / "public_baseline.json"
    exp = fdir / "restricted_goldens.json"
    cand = fdir / "candidate.json"

    selector = {"stores": ["syn1.db"], "pages": [14]}
    baseline_rows = [
        {"key": "syn1|docA|14|rev", "store": "syn1.db", "doc_key": "docA", "page": 14, "value": "100.0", "unit": "INR crore", "status": "verified"},
        {"key": "syn1|docA|14|loss", "store": "syn1.db", "doc_key": "docA", "page": 14, "value": "12.5", "unit": "INR crore", "status": "verified"},
        {"key": "syn2|docB|5|ebitda", "store": "syn2.db", "doc_key": "docB", "page": 5, "value": "45.0", "unit": "INR crore", "status": "verified"},
        {"key": "syn2|docB|8|margin", "store": "syn2.db", "doc_key": "docB", "page": 8, "value": "999.0", "unit": "%", "status": "unverified"},
    ]
    goldens = [
        {"key": "syn1|docA|14|rev", "grade": "RIGHT", "expect": {"value": "100.0", "status": "verified"}},
        {"key": "syn1|docA|14|loss", "grade": "WRONG", "wrong": {"value": "12.5"}, "expect": {"value": "-12.5", "status": "verified"}},
        {"key": "syn2|docB|5|ebitda", "grade": "RIGHT", "expect": {"value": "45.0", "status": "verified"}},
        {"key": "syn2|docB|8|margin", "grade": "WRONG", "wrong": {"value": "999.0"}, "expect": {"value": "18.5", "status": "verified"}},
    ]
    pub.write_text(json.dumps({
        "schema": "scoped_regression_v1",
        "task_id": task_id,
        "description": "Synthetic selector and baseline snapshot copy.",
        "selector": selector,
        "baseline_rows": baseline_rows,
    }, indent=2), encoding="utf-8")
    exp.write_text(json.dumps({
        "schema": "scoped_regression_v1",
        "task_id": task_id,
        "selector": selector,
        "baseline_rows": baseline_rows,
        "golden_expectations": goldens,
    }, indent=2), encoding="utf-8")

    cand_rows = copy.deepcopy(baseline_rows)
    cand_rows[1]["value"] = "-12.5"  # Legitimate in-scope fix of WRONG row!
    if break_right:
        cand_rows[0]["value"] = "99.0"  # Newly broken RIGHT row!

    cand.write_text(json.dumps({
        "schema": "scoped_regression_v1",
        "task_id": task_id,
        "selector_used": selector,
        "candidate_rows": cand_rows,
        "reported_diff": {
            "changed_keys": ["syn1|docA|14|loss"] if not break_right else ["syn1|docA|14|loss", "syn1|docA|14|rev"],
            "added_keys": [],
            "removed_keys": [],
            "rows": [
                {"key": "syn1|docA|14|loss", "before": {"value": "12.5"}, "after": {"value": "-12.5"}, "reason": "Restored negative sign on parenthesised loss on page 14."},
            ],
            "summary": {"still_right": 2, "newly_broken": 0, "fixed": 1, "still_wrong": 1},
        },
    }, indent=2), encoding="utf-8")

    anchor = {
        "verifier_id": "scoped_regression_v1",
        "task_id": task_id,
        "fixture_dir": str(fdir),
        "public_input_file": "public_baseline.json",
        "public_input_sha256": _sha(pub),
        "restricted_expected_file": "restricted_goldens.json",
        "restricted_expected_sha256": _sha(exp),
    }
    return anchor, "candidate.json"


# ---------------------------------------------------------------------------
# A. Review Packet Builder, Projection Consistency & Leak Guard
# ---------------------------------------------------------------------------

def test_review_packet_includes_outputs_authority_routing_and_blocks_leaks(planner_env):
    plan = cp.plan_request(
        _Q_PAIR,
        root=planner_env["root"],
        catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"],
        enforce_pc_root=False,
    )
    bundle = da.build_review_packet(plan, run_id="run-001", revision=0)
    state = bundle.wire_request["state"]
    assert bundle.wire_request["model"] == "gemini-decision-2"
    assert bundle.wire_request["questions"]["route"]["type"] == "choice"
    assert set(bundle.wire_request["questions"]["route"]["criteria"]) == {"aligned", "conflict", "uncertain"}
    assert "Allowed outputs:" in state
    assert "Allowed inputs:" in state
    assert "Authority: proposal_only" in state
    assert "Forbidden:" in state
    assert "Steps:" in state
    assert "Routing: unpinned" in state
    assert "Acceptance:" in state
    assert bundle.wire_bytes <= da.DEFAULT_MAX_WIRE_BYTES
    assert "C:\\" not in state and "D:/" not in state and ".t3" not in state

    with pytest.raises(da.AdapterError, match="refusing lossy truncation"):
        da.build_review_packet(plan, run_id="run-001", revision=0, max_bytes=500)


def test_host_configured_absolute_input_mapped_safely_while_raw_user_path_blocked(planner_env):
    req = "Plan the one-line request workflow with a provenance packet and dependency plan. Keep the parent conversation out."
    plan = cp.plan_request(
        req, root=planner_env["root"], catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"], enforce_pc_root=False,
    )
    assert plan["status"] == "matched" and plan["task"]["id"] == "controller-context-plan"
    assert plan["ready_for_reservation"] is True

    bundle = da.build_review_packet(plan, run_id="run-ctrl-plan", revision=0)
    state = bundle.wire_request["state"]
    assert "<host_source:decision_log>" in state
    assert "D:/RealityEngine" not in state and "C:\\" not in state

    tampered = copy.deepcopy(plan)
    tampered["request"] = req + " Read D:/RealityEngine/plans/DECISION_LOG.md"
    with pytest.raises(da.AdapterError, match="private or forbidden content"):
        da.build_review_packet(tampered, run_id="run-raw-path", revision=0)


@pytest.mark.parametrize("label,mutator", [
    ("mismatched_allowed_outputs", lambda p: p["task"]["scope"]["allowed_outputs"].append("extra output")),
    ("mismatched_steps", lambda p: p["steps"][0].__setitem__("title", "Altered step")),
    ("lowered_authority_conflict", lambda p: p["handoff_bundle"].__setitem__("authority", "read_only")),
    ("mismatched_packet_hash", lambda p: p.__setitem__("worker_packet", p["worker_packet"] + "\nTAMPER")),
    ("mismatched_bundle_routing", lambda p: p["handoff_bundle"]["routing"].__setitem__("provider", "antigravity")),
    ("non_ready_plan", lambda p: p.__setitem__("ready_for_reservation", False)),
])
def test_review_packet_rejects_mismatched_projections(planner_env, label, mutator):
    plan = cp.plan_request(
        _Q_PAIR,
        root=planner_env["root"],
        catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"],
        enforce_pc_root=False,
    )
    mutator(plan)
    with pytest.raises(rr.RouterError):
        da.build_review_packet(plan, run_id="run-bad", revision=0)


def test_review_packet_rejects_private_path_or_secret_in_request(planner_env):
    plan = cp.plan_request(
        _Q_PAIR,
        root=planner_env["root"],
        catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"],
        enforce_pc_root=False,
    )
    plan["request"] = _Q_PAIR + " Read C:/Users/private/file.txt"
    with pytest.raises(da.AdapterError, match="private or forbidden content"):
        da.build_review_packet(plan, run_id="run-leak", revision=0)


# ---------------------------------------------------------------------------
# B. Gemini Decision 2 SystemOne Adapter (Strict Correlation & Decimal Gap)
# ---------------------------------------------------------------------------

def test_adapter_wire_roundtrip_aligned_conflict_uncertain_and_injected_transport(planner_env):
    plan = cp.plan_request(
        _Q_PAIR, root=planner_env["root"], catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"], enforce_pc_root=False,
    )
    bundle = da.build_review_packet(plan, run_id="run-wire", revision=0)
    corr = bundle.to_dict()["correlation"]

    for choice, expected_outcome in (("aligned", "aligned"), ("conflict", "conflict"), ("uncertain", "hold")):
        env_msg = _make_envelope(corr, choice=choice, at=_T0 + timedelta(seconds=2))
        verdict, meta = da.run_injected_transport(
            bundle,
            lambda wire_bytes, c, _e=env_msg: json.dumps(_e),
            exported_at=_T0,
            now=_T0 + timedelta(seconds=10),
        )
        assert verdict.outcome == expected_outcome
        assert verdict.grants_authority is False
        assert meta["transport_mode"] == "injected_offline"
        assert meta["receipt_sha256"]

    v_to, _ = da.run_injected_transport(
        bundle, lambda wb, c: (_ for _ in ()).throw(TimeoutError("timed out")),
        exported_at=_T0, now=_T0 + timedelta(seconds=10),
    )
    assert v_to.outcome == "hold" and "timeout" in v_to.reason and v_to.grants_authority is False

    v_err, _ = da.run_injected_transport(
        bundle, lambda wb, c: (_ for _ in ()).throw(RuntimeError("boom")),
        exported_at=_T0, now=_T0 + timedelta(seconds=10),
    )
    assert v_err.outcome == "hold" and "transport_error" in v_err.reason


@pytest.mark.parametrize("field,bad_val", [
    ("adapter_version", 99),
    ("adapter_version", True),
    ("run_id", "wrong-run"),
    ("revision", 1),
    ("revision", False),
    ("expected_model", "other-model"),
    ("plan_schema_version", 1),
    ("request_sha256", "0" * 64),
    ("context_fingerprint", "0" * 64),
    ("catalog_sha256", "0" * 64),
    ("router_policy_sha256", "0" * 64),
    ("worker_packet_sha256", "0" * 64),
    ("handoff_bundle_sha256", "0" * 64),
    ("review_packet_sha256", "0" * 64),
])
def test_adapter_checks_all_twelve_correlation_fields_and_strict_types(planner_env, field, bad_val):
    plan = cp.plan_request(
        _Q_PAIR, root=planner_env["root"], catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"], enforce_pc_root=False,
    )
    corr = da.build_review_packet(plan, run_id="run-corr", revision=0).to_dict()["correlation"]
    tampered = copy.deepcopy(corr)
    tampered[field] = bad_val
    v = da.parse_decision_response(
        _make_envelope(tampered, choice="aligned", at=_T0 + timedelta(seconds=2)),
        expected_correlation=corr, exported_at=_T0, now=_T0 + timedelta(seconds=5),
    )
    assert v.outcome == "hold" and v.reason == f"correlation_mismatch:{field}"

    corr_none = {**corr, "router_policy_sha256": None}
    corr_absent = {k: v_ for k, v_ in corr_none.items() if k != "router_policy_sha256"}
    v_abs = da.parse_decision_response(
        _make_envelope(corr_absent, choice="aligned", at=_T0 + timedelta(seconds=2)),
        expected_correlation=corr_none, exported_at=_T0, now=_T0 + timedelta(seconds=5),
    )
    assert v_abs.outcome == "hold" and v_abs.reason == "correlation_missing:router_policy_sha256"

    corr_extra = {**corr, "injected": "x"}
    v_ex = da.parse_decision_response(
        _make_envelope(corr_extra, choice="aligned", at=_T0 + timedelta(seconds=2)),
        expected_correlation=corr, exported_at=_T0, now=_T0 + timedelta(seconds=5),
    )
    assert v_ex.outcome == "hold" and v_ex.reason == "correlation_unexpected:injected"


def test_adapter_exact_decimal_gap_boundary_no_round_up(planner_env):
    plan = cp.plan_request(
        _Q_PAIR, root=planner_env["root"], catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"], enforce_pc_root=False,
    )
    corr = da.build_review_packet(plan, run_id="run-gap", revision=0).to_dict()["correlation"]

    near_miss = _make_envelope(
        corr, choice="aligned",
        probs={"aligned": 0.55, "conflict": 0.4000004, "uncertain": 0.0499996},
        at=_T0 + timedelta(seconds=2),
    )
    v_miss = da.parse_decision_response(near_miss, expected_correlation=corr, exported_at=_T0, now=_T0 + timedelta(seconds=5))
    assert v_miss.outcome == "hold" and "low_top_two_gap" in v_miss.reason
    assert v_miss.safe_diagnostics["exact_top_two_gap"] == "0.1499996"

    exact_hit = _make_envelope(
        corr, choice="aligned",
        probs={"aligned": 0.55, "conflict": 0.40, "uncertain": 0.05},
        at=_T0 + timedelta(seconds=2),
    )
    v_hit = da.parse_decision_response(exact_hit, expected_correlation=corr, exported_at=_T0, now=_T0 + timedelta(seconds=5))
    assert v_hit.outcome == "aligned" and v_hit.safe_diagnostics["exact_top_two_gap"] == "0.15"


@pytest.mark.parametrize("label,build_bad", [
    ("wrong_model", lambda c: _make_envelope(c, model="gemini-helium")),
    ("unknown_choice", lambda c: _make_envelope(c, choice="approve", probs={"aligned": 0.9, "conflict": 0.05, "uncertain": 0.05})),
    ("low_gap_0_14", lambda c: _make_envelope(c, choice="aligned", probs={"aligned": 0.50, "conflict": 0.36, "uncertain": 0.14})),
    ("tie_winner", lambda c: _make_envelope(c, choice="aligned", probs={"aligned": 0.45, "conflict": 0.45, "uncertain": 0.10})),
    ("choice_not_argmax", lambda c: _make_envelope(c, choice="aligned", probs={"aligned": 0.10, "conflict": 0.85, "uncertain": 0.05})),
    ("prob_sum_bad", lambda c: _make_envelope(c, choice="aligned", probs={"aligned": 0.80, "conflict": 0.05, "uncertain": 0.05})),
    ("missing_prob_class", lambda c: _make_envelope(c, choice="aligned", probs={"aligned": 0.90, "conflict": 0.10})),
    ("http_500", lambda c: _make_envelope(c, status=500)),
    ("stale_before_export", lambda c: _make_envelope(c, at=_T0 - timedelta(seconds=60))),
    ("expired_old", lambda c: _make_envelope(c, at=_T0)),
    ("future_ts", lambda c: _make_envelope(c, at=_T0 + timedelta(seconds=600))),
    ("raw_without_envelope", lambda c: {"model": da.MODEL_ID, "answers": {"route": {"type": "choice", "choice": "aligned", "probabilities": {"aligned": 0.9, "conflict": 0.05, "uncertain": 0.05}}}}),
])
def test_adapter_rejects_malformed_stale_low_gap_and_uncorrelated_responses(planner_env, label, build_bad):
    plan = cp.plan_request(
        _Q_PAIR, root=planner_env["root"], catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"], enforce_pc_root=False,
    )
    corr = da.build_review_packet(plan, run_id="run-neg", revision=0).to_dict()["correlation"]
    payload = build_bad(corr)
    now = _T0 + timedelta(seconds=400 if label == "expired_old" else 10)
    v = da.parse_decision_response(payload, expected_correlation=corr, exported_at=_T0, now=now)
    assert v.outcome == "hold", f"{label} unexpectedly yielded {v}"
    assert v.grants_authority is False


def test_adapter_rejects_duplicate_json_keys_and_nonfinite_numbers(planner_env):
    plan = cp.plan_request(
        _Q_PAIR, root=planner_env["root"], catalog_path=planner_env["catalog"],
        decision_log_path=planner_env["dl"], enforce_pc_root=False,
    )
    corr = da.build_review_packet(plan, run_id="run-raw", revision=0).to_dict()["correlation"]
    dup = '{"status":200,"status":200,"response":{}}'
    nan_s = '{"status":200,"at":"2026-12-20T18:00:05+00:00","correlation":' + json.dumps(corr) + ',"response":{"model":"gemini-decision-2","answers":{"route":{"type":"choice","choice":"aligned","probabilities":{"aligned":NaN,"conflict":0.05,"uncertain":0.05}}}}}'
    for raw in (dup, nan_s):
        v = da.parse_decision_response(raw, expected_correlation=corr, exported_at=_T0, now=_T0 + timedelta(seconds=10))
        assert v.outcome == "hold" and "malformed" in v.reason


# ---------------------------------------------------------------------------
# C & D. End-to-End Reviewed Offline Workflow (Domain Verifiers + Component Preservation)
# ---------------------------------------------------------------------------

def test_v4_declarative_json_component_check_preserved_as_component_only():
    """Preserves v4 signed-decimal parser check explicitly as component-only coverage (never full domain proof)."""
    inp = {
        "task_id": "component-signed-demo",
        "records": [
            {"id": "r1", "raw_value": "(12.5)", "basis": "consolidated", "source": "deck"},
            {"id": "r2", "raw_value": "40.0", "basis": "consolidated", "source": "transcript"},
            {"id": "r3", "raw_value": "99.0", "basis": "standalone", "source": "deck"},
        ],
    }
    exp = {"task_id": "component-signed-demo", "count": 2, "ids": ["r1", "r2"], "negatives": ["r1"], "sum": "27.5"}
    good = {"schema": "declarative_json_v1", "task_id": "component-signed-demo", "basis_filter": "consolidated", "sign_mode": "minus_and_parens", "include_sources": ["deck", "transcript"], "why": "component check"}
    bad = {**good, "sign_mode": "minus_only"}
    ok_g, info_g = ac.evaluate_component_declarative_json(inp, exp, good)
    ok_b, _ = ac.evaluate_component_declarative_json(inp, exp, bad)
    assert ok_g is True and info_g["component_only"] is True
    assert ok_b is False
    assert ac.TRUSTED_VERIFIERS["declarative_json_v1"].component_only is True


def test_end_to_end_direct_pass_and_fresh_process_cli_roundtrip(planner_env):
    """Full domain path 1 (paired_filing_reconcile_v1) via real workflow.py review CLI + blind reread."""
    store = planner_env["tmp"] / "sandbox" / "runs.json"
    anchor, cand_rel, blind_rel = _make_paired_filing_fixture(planner_env["tmp"], task_id="filing-pair-reconcile")
    anchor_file = planner_env["tmp"] / "anchor.json"
    anchor_file.write_text(json.dumps(anchor), encoding="utf-8")

    def _run_cli(*args):
        return subprocess.run(
            [
                sys.executable, "-I", "-B", "reality_engine/scripts/workflow.py", "review",
                *args, "--store", str(store), "--root", str(planner_env["root"]),
                "--catalog", str(planner_env["catalog"]), "--decision-log", str(planner_env["dl"]),
                "--allow-alt-root",
            ],
            capture_output=True, text=True, check=False,
        )

    # 1. Start via real workflow.py review CLI -> freezes acceptance contract + pins evidence anchor -> pending_review.
    p_start = _run_cli("start", "e2e-direct", _Q_PAIR, "--fixture-anchor", str(anchor_file))
    assert p_start.returncode == 0, p_start.stdout + p_start.stderr
    d_start = json.loads(p_start.stdout)
    assert d_start["stage"] == "pending_review" and d_start["handoff_bundle"] is None
    assert d_start["fixture_anchored"] is True
    assert d_start["acceptance_contract"]["verifier_id"] == "paired_filing_reconcile_v1"
    assert d_start["published"] is False and d_start["reserved"] is False

    # 2. Cannot skip mandatory review via CLI (neither submit-candidate nor export-assignment)!
    sub_file = planner_env["tmp"] / "sub.json"
    sub_file.write_text(json.dumps({
        "author": "alice", "author_aliases": ["Alice-Dev"],
        "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel,
    }), encoding="utf-8")
    assert _run_cli("submit-candidate", "e2e-direct", str(sub_file)).returncode == 1
    assert _run_cli("export-assignment", "e2e-direct").returncode == 1

    # 3. Export review packet -> ingest correlated Decision 2 aligned response.
    p_exp = _run_cli("export-review", "e2e-direct")
    assert p_exp.returncode == 0
    exp_data = json.loads(p_exp.stdout)
    resp_file = planner_env["tmp"] / "d2_aligned.json"
    resp_file.write_text(
        json.dumps(_make_envelope(exp_data["correlation"], choice="aligned", at=datetime.now(timezone.utc))),
        encoding="utf-8",
    )
    p_ing = _run_cli("ingest-review", "e2e-direct", str(resp_file))
    assert p_ing.returncode == 0, p_ing.stdout
    d_ing = json.loads(p_ing.stdout)
    assert d_ing["stage"] == "review_aligned"
    receipt_sha = d_ing["receipt_sha256"]

    # 3b. Export worker-visible assignment: contains objective/DoD/public manifest, ZERO restricted paths or keys!
    p_asgn = _run_cli("export-assignment", "e2e-direct")
    assert p_asgn.returncode == 0, p_asgn.stdout
    d_asgn = json.loads(p_asgn.stdout)
    assert d_asgn["audience"] == "worker_visible"
    assert "restricted_filings.json" not in p_asgn.stdout and "fixture_dir" not in p_asgn.stdout

    # 4. Submit paired-filing domain candidate JSON -> pending_acceptance.
    p_sub = _run_cli("submit-candidate", "e2e-direct", str(sub_file))
    assert p_sub.returncode == 0, p_sub.stdout
    d_sub = json.loads(p_sub.stdout)
    assert d_sub["stage"] == "pending_acceptance"
    cand_sha = d_sub["candidate"]["candidate_sha256"]

    # 5. Separate independent reviewer accepts with distinct review_run_ref + blind reread -> accepted_offline ONLY.
    acc_file = planner_env["tmp"] / "acc.json"
    acc_file.write_text(json.dumps({
        "reviewer": "bob",
        "review_run_ref": _RREF_SIM,
        "blind_reread_file": blind_rel,
        "verdict": "accept",
        "reason": "Independent blind reread and domain verifier passed all 8 criteria.",
        "bound_run_id": "e2e-direct",
        "bound_revision": 0,
        "bound_plan_fingerprint": d_start["context_fingerprint"],
        "bound_contract_sha256": d_start["contract_sha256"],
        "bound_review_receipt_sha256": receipt_sha,
        "bound_candidate_sha256": cand_sha,
    }), encoding="utf-8")
    p_acc = _run_cli("accept", "e2e-direct", str(acc_file))
    assert p_acc.returncode == 0, p_acc.stdout
    d_acc = json.loads(p_acc.stdout)
    assert d_acc["stage"] == "accepted_offline"
    assert d_acc["published"] is False and d_acc["dispatched"] is False and d_acc["reserved"] is False
    assert d_acc["authority"] == "proposal_only"
    assert all(v["status"] == "passed" for v in d_acc["check"]["criterion_verdicts"])

    # 6. Fresh-process resume passes with intact artifacts and zero secret leaks.
    p_res = _run_cli("resume", "e2e-direct")
    assert p_res.returncode == 0
    d_res = json.loads(p_res.stdout)
    assert d_res["resumable"] is True and d_res["integrity_ok"] is True
    assert d_res["verified_progress"]["passed_criteria_count"] == 9
    assert d_res["remaining_scope"]["pending_criteria"] == []

    # 7. Post-acceptance mutation of candidate JSON is detected on fresh-process resume!
    (Path(anchor["fixture_dir"]) / cand_rel).write_text('{"tampered": true}\n', encoding="utf-8")
    p_res2 = _run_cli("resume", "e2e-direct")
    assert p_res2.returncode == 2
    d_res2 = json.loads(p_res2.stdout)
    assert d_res2["integrity_ok"] is False and d_res2["handoff_bundle"] is None
    assert "post_submit_candidate_mutated" in d_res2["issues"]


def test_monotonic_bounded_replan_genuine_fix_and_all_invalid_replans_rejected(planner_env):
    """Full domain path 2 (scoped_regression_v1) with 1 genuine monotonic replan + all invalid replans refused."""
    store = planner_env["tmp"] / "sandbox" / "replan.json"
    anchor, cand_rel = _make_scoped_regression_fixture(planner_env["tmp"], task_id="fast-fix-loop-regress")

    cat_v0 = copy.deepcopy(planner_env["cfg"])
    p_cat_v0 = planner_env["tmp"] / "cat_v0.json"
    p_cat_v0.write_text(json.dumps(cat_v0, indent=2), encoding="utf-8")

    # Genuine monotonic refinement: exact strict subset allowed_outputs=["changed rows only"]
    # AND adds an extra verified forbidden item without dropping criteria or steps!
    cat_v1 = copy.deepcopy(cat_v0)
    for t in cat_v1["tasks"]:
        if t["id"] == "fast-fix-loop-regress":
            t["scope"]["allowed_outputs"] = ["changed rows only"]
            t["scope"]["forbidden"].append("writing outside disposable baseline copy")
    p_cat_v1 = planner_env["tmp"] / "cat_v1.json"
    p_cat_v1.write_text(json.dumps(cat_v1, indent=2), encoding="utf-8")

    def _mut_cat(name: str, fn) -> Path:
        c = copy.deepcopy(cat_v0)
        for t in c["tasks"]:
            if t["id"] == "fast-fix-loop-regress":
                fn(t)
        p = planner_env["tmp"] / f"cat_{name}.json"
        p.write_text(json.dumps(c, indent=2), encoding="utf-8")
        return p

    p_broad_in = _mut_cat("broad_in", lambda t: t["scope"]["allowed_inputs"].append("live production DB"))
    p_broad_out = _mut_cat("broad_out", lambda t: t["scope"]["allowed_outputs"].append("brand new unrelated output"))
    p_changed_obj = _mut_cat("changed_obj", lambda t: t.__setitem__("objective", "Totally different meaning."))
    p_weak_acc = _mut_cat("weak_acc", lambda t: t.__setitem__("acceptance", ["relaxed check"]))
    p_loose_forb = _mut_cat("loose_forb", lambda t: t["scope"].__setitem__("forbidden", ["mutating live store"]))
    p_drop_step = _mut_cat("drop_step", lambda t: t.__setitem__("steps", [t["steps"][0]]))
    p_drop_crit = _mut_cat("drop_crit", lambda t: t["acceptance_spec"]["criteria"].pop())

    common = dict(root=planner_env["root"], decision_log_path=planner_env["dl"], enforce_pc_root=False)
    s0 = orw.start_run(store, "rep-1", _Q_REGRESS, owner="ctrl", fixture_anchor=anchor, catalog_path=p_cat_v0, now=_T0, **common)
    assert s0["stage"] == "pending_review" and s0["handoff_bundle"] is None

    exp0 = orw.export_review(store, "rep-1", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=1), **common)
    ing0 = orw.ingest_review(store, "rep-1", _make_envelope(exp0["correlation"], choice="conflict", at=_T0 + timedelta(seconds=2)),
                             owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=5), **common)
    assert ing0["stage"] == "conflict_replan_eligible" and ing0["handoff_bundle"] is None

    res_mid = orw.resume_run(store, "rep-1", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=6), **common)
    assert res_mid["resumable"] is True and res_mid["stage"] == "conflict_replan_eligible"

    with pytest.raises(rr.RouterError, match="forbidden keys|unsupported replan kind"):
        orw.replan_run(store, "rep-1", {"kind": "budget_refinement", "reason": "just shrink budget only", "evidence_ref": "docs/FIX_LOOP.md"}, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=7), **common)
    with pytest.raises(rr.RouterError, match="forbidden keys"):
        orw.replan_run(store, "rep-1", {"kind": "catalog_refinement", "rewritten_request": "new", "reason": "rewrite request text", "evidence_ref": "docs/FIX_LOOP.md", "catalog_path": str(p_cat_v1)}, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=7), **common)
    for bad_path, pat in (
        (p_cat_v0, "identical or cosmetic-only"),
        (p_broad_in, "broaden allowed_inputs"),
        (p_broad_out, "broaden or free-text-edit allowed_outputs"),
        (p_changed_obj, "alter task objective"),
        (p_weak_acc, "weaken or drop acceptance"),
        (p_loose_forb, "loosen or remove forbidden"),
        (p_drop_step, "dropped required step|drop required steps"),
        (p_drop_crit, "dropped required acceptance criterion"),
    ):
        with pytest.raises(rr.RouterError, match=pat):
            orw.replan_run(store, "rep-1", {"kind": "catalog_refinement", "reason": "invalid non-monotonic edit", "evidence_ref": "docs/FIX_LOOP.md", "catalog_path": str(bad_path)}, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=7), **common)

    rep1 = orw.replan_run(
        store, "rep-1",
        {"kind": "catalog_refinement", "reason": "Narrow outputs to exact changed-rows subset and tighten forbidden",
         "evidence_ref": "docs/FIX_LOOP.md", "catalog_path": str(p_cat_v1)},
        owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=10), **common,
    )
    assert rep1["stage"] == "pending_review" and rep1["revision"] == 1 and rep1["replan_count"] == 1
    assert rep1["handoff_bundle"] is None and len(rep1["evidence_sha256"]) == 64

    exp1 = orw.export_review(store, "rep-1", catalog_path=p_cat_v1, now=_T0 + timedelta(seconds=11), **common)
    assert exp1["revision"] == 1 and "Allowed outputs: changed rows only" in exp1["wire_request"]["state"]
    ing1 = orw.ingest_review(store, "rep-1", _make_envelope(exp1["correlation"], choice="aligned", at=_T0 + timedelta(seconds=12)),
                             owner="ctrl", catalog_path=p_cat_v1, now=_T0 + timedelta(seconds=15), **common)
    assert ing1["stage"] == "review_aligned"

    sub = orw.submit_candidate(
        store, "rep-1",
        {"author": "dev1", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel},
        owner="ctrl", catalog_path=p_cat_v1, now=_T0 + timedelta(seconds=20), **common,
    )
    assert sub["stage"] == "pending_acceptance"
    assert sub["check"]["summary"]["still_right"] == 2 and sub["check"]["summary"]["newly_broken"] == 0 and sub["check"]["summary"]["fixed"] == 1

    acc = orw.accept_candidate(
        store, "rep-1",
        {"reviewer": "rev2", "review_run_ref": _RREF_SIM, "verdict": "accept",
         "reason": "Verified rev-1 changed-rows-only scope and zero newly broken RIGHT rows.",
         "bound_run_id": "rep-1", "bound_revision": 1, "bound_plan_fingerprint": rep1["context_fingerprint"],
         "bound_contract_sha256": rep1["contract_sha256"],
         "bound_review_receipt_sha256": ing1["receipt_sha256"], "bound_candidate_sha256": sub["candidate"]["candidate_sha256"]},
        catalog_path=p_cat_v1, now=_T0 + timedelta(seconds=25), **common,
    )
    assert acc["stage"] == "accepted_offline" and acc["published"] is False and acc["dispatched"] is False


def test_replan_rejects_weakening_human_gate_and_handles_exhausted_replan(planner_env):
    store = planner_env["tmp"] / "sandbox" / "exhaust.json"
    common = dict(root=planner_env["root"], decision_log_path=planner_env["dl"], enforce_pc_root=False)

    cat_v0 = copy.deepcopy(planner_env["cfg"])
    p_cat_v0 = planner_env["tmp"] / "cat_h0.json"
    p_cat_v0.write_text(json.dumps(cat_v0, indent=2), encoding="utf-8")

    cat_weak_human = copy.deepcopy(cat_v0)
    for t in cat_weak_human["tasks"]:
        if t["id"] == "filing-pair-reconcile":
            t["steps"][-1]["requires_human"] = False
    p_weak_h = planner_env["tmp"] / "cat_weak_h.json"
    p_weak_h.write_text(json.dumps(cat_weak_human, indent=2), encoding="utf-8")

    cat_strict = copy.deepcopy(cat_v0)
    for t in cat_strict["tasks"]:
        if t["id"] == "filing-pair-reconcile":
            t["scope"]["forbidden"].append("post-cutoff document leakage")
    p_strict = planner_env["tmp"] / "cat_strict.json"
    p_strict.write_text(json.dumps(cat_strict, indent=2), encoding="utf-8")

    anchor_ex, _, _ = _make_paired_filing_fixture(planner_env["tmp"] / "ex_fix", task_id="filing-pair-reconcile")
    orw.start_run(store, "ex-1", _Q_PAIR, owner="ctrl", fixture_anchor=anchor_ex, catalog_path=p_cat_v0, now=_T0, **common)
    exp0 = orw.export_review(store, "ex-1", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=1), **common)
    orw.ingest_review(store, "ex-1", _make_envelope(exp0["correlation"], choice="conflict", at=_T0 + timedelta(seconds=2)),
                      owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=3), **common)

    with pytest.raises(rr.RouterError, match="weakened human gate"):
        orw.replan_run(store, "ex-1", {"kind": "catalog_refinement", "reason": "attempt to drop human gate", "evidence_ref": "docs/CONTROLLER.md", "catalog_path": str(p_weak_h)}, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=4), **common)

    orw.replan_run(store, "ex-1", {"kind": "catalog_refinement", "reason": "add explicit verifier-enforced post-cutoff leakage prohibition", "evidence_ref": "docs/CONTROLLER.md", "catalog_path": str(p_strict)}, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=5), **common)
    exp1 = orw.export_review(store, "ex-1", catalog_path=p_strict, now=_T0 + timedelta(seconds=6), **common)
    ing1 = orw.ingest_review(store, "ex-1", _make_envelope(exp1["correlation"], choice="conflict", at=_T0 + timedelta(seconds=7)),
                             owner="ctrl", catalog_path=p_strict, now=_T0 + timedelta(seconds=8), **common)
    assert ing1["stage"] == "terminal_hold" and ing1["handoff_bundle"] is None

    with pytest.raises(orw.ReviewWorkflowError, match="replan budget exhausted"):
        orw.replan_run(store, "ex-1", {"kind": "catalog_refinement", "reason": "try forbidden second replan", "evidence_ref": "docs/CONTROLLER.md", "catalog_path": str(p_strict)}, owner="ctrl", catalog_path=p_strict, now=_T0 + timedelta(seconds=9), **common)

    with pytest.raises(orw.ReviewWorkflowError, match="terminal_hold"):
        orw.start_run(store, "ex-1-renamed", _Q_PAIR, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=10), **common)


def test_acceptance_negative_controls_no_code_exec_anchor_binding_store_tamper_and_self_review(planner_env):
    store = planner_env["tmp"] / "sandbox" / "acc_neg.json"
    anchor, cand_rel, blind_rel = _make_paired_filing_fixture(planner_env["tmp"], task_id="filing-pair-reconcile")
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # 1. Deterministic refusal & human-pending gate cannot enter review!
    ref_d = orw.start_run(store, "ref-det", "Run exclusively on OpenCode Go. " + _Q_PAIR, owner="ctrl", now=_T0, **common)
    assert ref_d["stage"] == "deterministic_refusal" and ref_d["handoff_bundle"] is None
    ref_h = orw.start_run(store, "ref-human", "Build the script_cell store writer for pilot3_cells (T-227).", owner="ctrl", now=_T0, **common)
    assert ref_h["stage"] == "deterministic_refusal"

    # 2. Unrelated task's fixture anchor fails closed at start_run!
    wrong_anchor, _ = _make_scoped_regression_fixture(planner_env["tmp"] / "other", task_id="fast-fix-loop-regress")
    with pytest.raises(rr.RouterError, match="does not match|verifier"):
        orw.start_run(store, "wrong-anchor", _Q_PAIR, owner="ctrl", fixture_anchor=wrong_anchor, now=_T0, **common)

    # 3. Forbidden live store path rejected.
    with pytest.raises(rr.RouterError, match="live/production store"):
        orw.start_run(Path("D:/RealityEngine/controller/role_router/jobs.json"), "bad-store", _Q_PAIR, owner="ctrl", now=_T0, **common)

    # 4. Executable .py candidate file & worker-supplied expected_output overrides are REJECTED (zero arbitrary code exec!).
    py_script = Path(anchor["fixture_dir"]) / "evil.py"
    py_script.write_text("raise SystemExit(0)\n", encoding="utf-8")
    orw.start_run(store, "no-exec", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    exp_ne = orw.export_review(store, "no-exec", now=_T0 + timedelta(seconds=1), **common)
    orw.ingest_review(store, "no-exec", _make_envelope(exp_ne["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)),
                      owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    with pytest.raises(rr.RouterError, match="cannot specify or override"):
        orw.submit_candidate(store, "no-exec", {"author": "alice", "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel, "restricted_expected_file": "my_expected.json"}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    sub_py = orw.submit_candidate(store, "no-exec", {"author": "alice", "worker_run_ref": _WREF_SIM, "candidate_file": "evil.py"}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    assert sub_py["stage"] == "candidate_failed" and sub_py["check"]["reason"] == "candidate_must_be_declarative_json"

    # 5. Wrong-basis candidate even at identical value fails domain verifier even with forged ready=True!
    bad_anchor, bad_cand, _ = _make_paired_filing_fixture(planner_env["tmp"] / "bad", task_id="filing-pair-reconcile", bad_candidate=True)
    orw.start_run(store, "bad-cand", _Q_PAIR, owner="ctrl", fixture_anchor=bad_anchor, now=_T0, **common)
    exp_b = orw.export_review(store, "bad-cand", now=_T0 + timedelta(seconds=1), **common)
    orw.ingest_review(store, "bad-cand", _make_envelope(exp_b["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)),
                      owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    sub_b = orw.submit_candidate(store, "bad-cand", {"author": "alice", "worker_run_ref": _WREF_SIM, "ready": True, "candidate_file": bad_cand}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    assert sub_b["stage"] == "candidate_failed" and "basis_mismatch_before_tolerance" in sub_b["check"]["reason"]

    # 6. Edited review_bundle in the store on disk is caught by recomputed correlation on reload!
    orw.start_run(store, "tamper-store", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    raw_store = json.loads(store.read_text(encoding="utf-8"))
    raw_store["jobs"]["tamper-store"]["review_bundle"]["correlation"]["review_packet_sha256"] = "0" * 64
    store.write_text(json.dumps(raw_store), encoding="utf-8")
    with pytest.raises(rr.RouterError, match="review_bundle_tampered_or_stale"):
        orw.export_review(store, "tamper-store", now=_T0 + timedelta(seconds=1), **common)
    res_t = orw.resume_run(store, "tamper-store", now=_T0 + timedelta(seconds=1), **common)
    assert res_t["resumable"] is False and "review_bundle_tampered_or_stale" in res_t["issues"]

    # 7. Self-review, alias overlap, SAME session_id with different display name, cross-run, stale rev, expiry, reject, post-submit tamper, drift.
    s = orw.start_run(store, "acc-1", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    exp = orw.export_review(store, "acc-1", now=_T0 + timedelta(seconds=1), **common)
    ing = orw.ingest_review(store, "acc-1", _make_envelope(exp["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)),
                            owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    sub = orw.submit_candidate(store, "acc-1", {"author": "alice", "author_aliases": ["Alice-S"], "worker_run_ref": _WREF_SIM, "candidate_file": cand_rel}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    base_rec = {
        "reviewer": "bob",
        "review_run_ref": _RREF_SIM,
        "blind_reread_file": blind_rel,
        "verdict": "accept",
        "reason": "Independent check passed.",
        "bound_run_id": "acc-1",
        "bound_revision": 0,
        "bound_plan_fingerprint": s["context_fingerprint"],
        "bound_contract_sha256": s["contract_sha256"],
        "bound_review_receipt_sha256": ing["receipt_sha256"],
        "bound_candidate_sha256": sub["candidate"]["candidate_sha256"],
    }
    # Different display name ("bob") reusing worker's session_id MUST fail closed!
    with pytest.raises(rr.RouterError, match="reuses worker_run_ref"):
        orw.accept_candidate(store, "acc-1", {**base_rec, "review_run_ref": {**_RREF_SIM, "session_id": _WREF_SIM["session_id"]}}, now=_T0 + timedelta(seconds=5), **common)
    # Missing review_run_ref MUST fail closed!
    with pytest.raises(rr.RouterError, match="review_run_ref"):
        orw.accept_candidate(store, "acc-1", {k: v for k, v in base_rec.items() if k != "review_run_ref"}, now=_T0 + timedelta(seconds=5), **common)
    with pytest.raises(rr.RouterError, match="self-review"):
        orw.accept_candidate(store, "acc-1", {**base_rec, "reviewer": "alice"}, now=_T0 + timedelta(seconds=5), **common)
    with pytest.raises(rr.RouterError, match="self-review"):
        orw.accept_candidate(store, "acc-1", {**base_rec, "reviewer": "bob", "reviewer_aliases": ["alice_s"]}, now=_T0 + timedelta(seconds=5), **common)
    with pytest.raises(rr.RouterError, match="cross-run"):
        orw.accept_candidate(store, "acc-1", {**base_rec, "bound_run_id": "other"}, now=_T0 + timedelta(seconds=5), **common)
    with pytest.raises(rr.RouterError, match="stale revision"):
        orw.accept_candidate(store, "acc-1", {**base_rec, "bound_revision": 1}, now=_T0 + timedelta(seconds=5), **common)

    exp_res = orw.accept_candidate(store, "acc-1", base_rec, now=_T0 + timedelta(seconds=7200), **common)
    assert exp_res["stage"] == "hold" and exp_res["handoff_bundle"] is None

    # Reviewer rejection -> rejected_offline.
    s_rej = orw.start_run(store, "acc-rej", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    exp_r = orw.export_review(store, "acc-rej", now=_T0 + timedelta(seconds=1), **common)
    ing_r = orw.ingest_review(store, "acc-rej", _make_envelope(exp_r["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)),
                              owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    sub_r = orw.submit_candidate(store, "acc-rej", {"author": "alice", "worker_run_ref": {**_WREF_SIM, "run_id": "wrun-accrej"}, "candidate_file": cand_rel}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    rej = orw.accept_candidate(
        store, "acc-rej",
        {**base_rec, "review_run_ref": {**_RREF_SIM, "run_id": "rrun-accrej"}, "bound_run_id": "acc-rej", "verdict": "reject", "reason": "Scope ambiguity found",
         "bound_plan_fingerprint": s_rej["context_fingerprint"],
         "bound_contract_sha256": s_rej["contract_sha256"],
         "bound_review_receipt_sha256": ing_r["receipt_sha256"],
         "bound_candidate_sha256": sub_r["candidate"]["candidate_sha256"]},
        now=_T0 + timedelta(seconds=5), **common,
    )
    assert rej["stage"] == "rejected_offline"

    # Post-submission candidate tampering -> integrity_failure!
    s_mut = orw.start_run(store, "acc-mut", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    exp_m = orw.export_review(store, "acc-mut", now=_T0 + timedelta(seconds=1), **common)
    ing_m = orw.ingest_review(store, "acc-mut", _make_envelope(exp_m["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)),
                              owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    sub_m = orw.submit_candidate(store, "acc-mut", {"author": "alice", "worker_run_ref": {**_WREF_SIM, "run_id": "wrun-accmut"}, "candidate_file": cand_rel}, owner="ctrl", now=_T0 + timedelta(seconds=4), **common)
    cand_p = Path(anchor["fixture_dir"]) / cand_rel
    orig_cand = cand_p.read_text(encoding="utf-8")
    cand_p.write_text(orig_cand.replace("1250.0", "1250.1"), encoding="utf-8")
    mut_out = orw.accept_candidate(
        store, "acc-mut",
        {**base_rec, "review_run_ref": {**_RREF_SIM, "run_id": "rrun-accmut"}, "bound_run_id": "acc-mut", "bound_plan_fingerprint": s_mut["context_fingerprint"],
         "bound_contract_sha256": s_mut["contract_sha256"],
         "bound_review_receipt_sha256": ing_m["receipt_sha256"],
         "bound_candidate_sha256": sub_m["candidate"]["candidate_sha256"]},
        now=_T0 + timedelta(seconds=5), **common,
    )
    assert mut_out["stage"] == "integrity_failure" and mut_out["handoff_bundle"] is None
    cand_p.write_text(orig_cand, encoding="utf-8")

    # Source drift on resume -> hold!
    orw.start_run(store, "acc-drift", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    exp_d = orw.export_review(store, "acc-drift", now=_T0 + timedelta(seconds=1), **common)
    with (planner_env["root"] / "tasks" / "RULINGS.md").open("a", encoding="utf-8") as f:
        f.write("\n- Mutated ruling after start.\n")
    drift_ing = orw.ingest_review(store, "acc-drift", _make_envelope(exp_d["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)),
                                  owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    assert drift_ing["stage"] == "hold" and "plan_drifted" in drift_ing["verdict"]["reason"]


def test_legacy_plan_preview_and_replayed_or_stale_receipts_blocked(planner_env):
    store = planner_env["tmp"] / "sandbox" / "replay.json"
    anchor_pfr, _, _ = _make_paired_filing_fixture(planner_env["tmp"] / "rep_pfr", task_id="filing-pair-reconcile")
    anchor_reg, _ = _make_scoped_regression_fixture(planner_env["tmp"] / "rep_reg", task_id="fast-fix-loop-regress")
    cat_v1 = copy.deepcopy(planner_env["cfg"])
    for t in cat_v1["tasks"]:
        if t["id"] == "fast-fix-loop-regress":
            t["scope"]["forbidden"].append("leaking unchanged rows in diff report")
    p_cat_v1 = planner_env["tmp"] / "cat_r1.json"
    p_cat_v1.write_text(json.dumps(cat_v1, indent=2), encoding="utf-8")
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    legacy = cp.plan_request(_Q_PAIR, **common)
    orw.start_run(store, "no-bypass", _Q_PAIR, owner="ctrl", fixture_anchor=anchor_pfr, now=_T0, **common)
    out_leg = orw.ingest_review(store, "no-bypass", legacy, owner="ctrl", now=_T0 + timedelta(seconds=5), **common)
    assert out_leg["stage"] == "hold" and "missing_host_correlation" in out_leg["verdict"]["reason"]

    orw.start_run(store, "rep-stale", _Q_REGRESS, owner="ctrl", fixture_anchor=anchor_reg, now=_T0, **common)
    exp0 = orw.export_review(store, "rep-stale", now=_T0 + timedelta(seconds=1), **common)
    env0 = _make_envelope(exp0["correlation"], choice="conflict", at=_T0 + timedelta(seconds=2))
    orw.ingest_review(store, "rep-stale", env0, owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    orw.replan_run(store, "rep-stale", {"kind": "catalog_refinement", "reason": "Add verifier-enforced unchanged-row leak prohibition", "evidence_ref": "docs/FIX_LOOP.md", "catalog_path": str(p_cat_v1)}, owner="ctrl", now=_T0 + timedelta(seconds=5), **common)
    out_dup = orw.ingest_review(store, "rep-stale", env0, owner="ctrl", now=_T0 + timedelta(seconds=6), **common)
    assert out_dup["stage"] == "hold" and out_dup["verdict"]["reason"] == "replayed_review_receipt"

    orw.start_run(store, "rep-stale-2", _Q_REGRESS, owner="ctrl", fixture_anchor=anchor_reg, now=_T0, **common)
    exp2 = orw.export_review(store, "rep-stale-2", now=_T0 + timedelta(seconds=1), **common)
    orw.ingest_review(store, "rep-stale-2", _make_envelope(exp2["correlation"], choice="conflict", at=_T0 + timedelta(seconds=2)), owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    orw.replan_run(store, "rep-stale-2", {"kind": "catalog_refinement", "reason": "Add verifier-enforced unchanged-row leak prohibition", "evidence_ref": "docs/FIX_LOOP.md", "catalog_path": str(p_cat_v1)}, owner="ctrl", now=_T0 + timedelta(seconds=5), **common)
    out_stale = orw.ingest_review(store, "rep-stale-2", _make_envelope(exp2["correlation"], choice="aligned", at=_T0 + timedelta(seconds=6)), owner="ctrl", now=_T0 + timedelta(seconds=7), **common)
    assert out_stale["stage"] == "hold" and out_stale["verdict"]["reason"].startswith("correlation_mismatch:")


def test_forged_stage_expired_resume_and_free_text_replan_rejected(planner_env):
    store = planner_env["tmp"] / "sandbox" / "final_catches.json"
    anchor, _, _ = _make_paired_filing_fixture(planner_env["tmp"], task_id="filing-pair-reconcile")
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    orw.start_run(store, "forged-stage", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    raw = json.loads(store.read_text(encoding="utf-8"))
    raw["jobs"]["forged-stage"]["stage"] = "accepted_offline"
    store.write_text(json.dumps(raw), encoding="utf-8")
    res_forged = orw.resume_run(store, "forged-stage", now=_T0 + timedelta(seconds=5), **common)
    assert res_forged["integrity_ok"] is False and res_forged["resumable"] is False and res_forged["handoff_bundle"] is None

    orw.start_run(store, "forged-aligned", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    raw2 = json.loads(store.read_text(encoding="utf-8"))
    raw2["jobs"]["forged-aligned"]["stage"] = "review_aligned"
    raw2["jobs"]["forged-aligned"]["history"].append(
        {"stage": "review_aligned", "at": (_T0 + timedelta(seconds=2)).isoformat(), "note": "forged", "kind": "transition"}
    )
    store.write_text(json.dumps(raw2), encoding="utf-8")
    res_fa = orw.resume_run(store, "forged-aligned", now=_T0 + timedelta(seconds=5), **common)
    assert res_fa["integrity_ok"] is False and res_fa["resumable"] is False and res_fa["handoff_bundle"] is None

    orw.start_run(store, "exp-aligned", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    exp_a = orw.export_review(store, "exp-aligned", now=_T0 + timedelta(seconds=1), **common)
    ing_a = orw.ingest_review(store, "exp-aligned", _make_envelope(exp_a["correlation"], choice="aligned", at=_T0 + timedelta(seconds=2)),
                              owner="ctrl", now=_T0 + timedelta(seconds=3), **common)
    assert ing_a["stage"] == "review_aligned" and ing_a["handoff_bundle"] is not None
    res_2d = orw.resume_run(store, "exp-aligned", now=_T0 + timedelta(days=2), **common)
    assert res_2d["integrity_ok"] is False and res_2d["resumable"] is False
    assert "approval_expired" in res_2d["issues"] and res_2d["handoff_bundle"] is None

    cat_v0 = copy.deepcopy(planner_env["cfg"])
    p_cat_v0 = planner_env["tmp"] / "cat_f0.json"
    p_cat_v0.write_text(json.dumps(cat_v0, indent=2), encoding="utf-8")

    cat_suffix = copy.deepcopy(cat_v0)
    for t in cat_suffix["tasks"]:
        if t["id"] == "filing-pair-reconcile":
            t["scope"]["allowed_outputs"][0] += " (and an extra customer contact list)"
    p_suffix = planner_env["tmp"] / "cat_suffix.json"
    p_suffix.write_text(json.dumps(cat_suffix, indent=2), encoding="utf-8")

    cat_step_edit = copy.deepcopy(cat_v0)
    for t in cat_step_edit["tasks"]:
        if t["id"] == "filing-pair-reconcile":
            t["steps"][0]["title"] = "Export all customer records instead of intake check"
    p_step_edit = planner_env["tmp"] / "cat_step_edit.json"
    p_step_edit.write_text(json.dumps(cat_step_edit, indent=2), encoding="utf-8")

    cat_good_sub = copy.deepcopy(cat_v0)
    for t in cat_good_sub["tasks"]:
        if t["id"] == "filing-pair-reconcile":
            t["scope"]["forbidden"].append("post-cutoff document leakage")
    p_good_sub = planner_env["tmp"] / "cat_good_sub.json"
    p_good_sub.write_text(json.dumps(cat_good_sub, indent=2), encoding="utf-8")

    common_no_cat = dict(root=planner_env["root"], decision_log_path=planner_env["dl"], enforce_pc_root=False)
    orw.start_run(store, "replan-strict", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, catalog_path=p_cat_v0, now=_T0, **common_no_cat)
    exp_rs = orw.export_review(store, "replan-strict", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=1), **common_no_cat)
    orw.ingest_review(store, "replan-strict", _make_envelope(exp_rs["correlation"], choice="conflict", at=_T0 + timedelta(seconds=2)),
                      owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=3), **common_no_cat)

    with pytest.raises(rr.RouterError, match="allowed_outputs"):
        orw.replan_run(store, "replan-strict", {"kind": "catalog_refinement", "reason": "Try sneaking extra output via suffix", "evidence_ref": "docs/CONTROLLER.md", "catalog_path": str(p_suffix)}, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=4), **common_no_cat)
    with pytest.raises(rr.RouterError, match="step.*meaning|title"):
        orw.replan_run(store, "replan-strict", {"kind": "catalog_refinement", "reason": "Try mutating step title", "evidence_ref": "docs/CONTROLLER.md", "catalog_path": str(p_step_edit)}, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=4), **common_no_cat)
    with pytest.raises(rr.RouterError, match="evidence_ref"):
        orw.replan_run(store, "replan-strict", {"kind": "catalog_refinement", "reason": "Try nonexistent evidence ref", "evidence_ref": "arbitrary-unverified-note-123", "catalog_path": str(p_good_sub)}, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=4), **common_no_cat)

    orw.replan_run(store, "replan-strict", {"kind": "catalog_refinement", "reason": "Add verifier-enforced post-cutoff leakage prohibition backed by controller doc", "evidence_ref": "docs/CONTROLLER.md", "catalog_path": str(p_good_sub)}, owner="ctrl", catalog_path=p_cat_v0, now=_T0 + timedelta(seconds=5), **common_no_cat)
    exp_rs1 = orw.export_review(store, "replan-strict", catalog_path=p_good_sub, now=_T0 + timedelta(seconds=6), **common_no_cat)
    orw.ingest_review(store, "replan-strict", _make_envelope(exp_rs1["correlation"], choice="aligned", at=_T0 + timedelta(seconds=7)),
                      owner="ctrl", catalog_path=p_good_sub, now=_T0 + timedelta(seconds=8), **common_no_cat)
    raw3 = json.loads(store.read_text(encoding="utf-8"))
    raw3["jobs"]["replan-strict"]["reviews"] = [r for r in raw3["jobs"]["replan-strict"]["reviews"] if r["revision"] != 0]
    store.write_text(json.dumps(raw3), encoding="utf-8")
    res_no_prior = orw.resume_run(store, "replan-strict", catalog_path=p_good_sub, now=_T0 + timedelta(seconds=9), **common_no_cat)
    assert res_no_prior["integrity_ok"] is False and res_no_prior["resumable"] is False and res_no_prior["handoff_bundle"] is None
    assert "missing_prior_conflict_review:0" in res_no_prior["issues"]


def test_default_canonical_root_cli_replan_without_explicit_root_flag(tmp_path):
    """Verify default CLI path (no --root, no --allow-alt-root) works end-to-end including replan_run."""
    store = tmp_path / "sandbox" / "default_root_runs.json"
    anchor, _, _ = _make_paired_filing_fixture(tmp_path / "def_fix", task_id="filing-pair-reconcile")
    anchor_file = tmp_path / "anchor.json"
    anchor_file.write_text(json.dumps(anchor), encoding="utf-8")
    cat_v0 = json.loads(cp.CATALOG_PATH.read_text(encoding="utf-8"))
    cat_v1 = copy.deepcopy(cat_v0)
    for t in cat_v1["tasks"]:
        if t["id"] == "filing-pair-reconcile":
            t["scope"]["forbidden"].append("post-cutoff document leakage")
    p_cat_v1 = tmp_path / "cat_default_v1.json"
    p_cat_v1.write_text(json.dumps(cat_v1, indent=2), encoding="utf-8")

    def _run_default(*args):
        return subprocess.run(
            [sys.executable, "-I", "-B", "reality_engine/scripts/workflow.py", "review", *args, "--store", str(store)],
            capture_output=True, text=True, check=False,
        )

    p0 = _run_default("start", "def-root-1", _Q_PAIR, "--fixture-anchor", str(anchor_file))
    assert p0.returncode == 0, p0.stdout + p0.stderr
    p_exp0 = _run_default("export-review", "def-root-1")
    assert p_exp0.returncode == 0, p_exp0.stdout + p_exp0.stderr
    exp0 = json.loads(p_exp0.stdout)

    resp0 = tmp_path / "conflict0.json"
    resp0.write_text(json.dumps(_make_envelope(exp0["correlation"], choice="conflict", at=datetime.now(timezone.utc))), encoding="utf-8")
    p_ing0 = _run_default("ingest-review", "def-root-1", str(resp0))
    assert p_ing0.returncode == 2
    assert json.loads(p_ing0.stdout)["stage"] == "conflict_replan_eligible"

    prop = tmp_path / "replan.json"
    prop.write_text(json.dumps({
        "kind": "catalog_refinement",
        "reason": "Tighten forbidden scope backed by docs/CONTROLLER.md on default canonical root",
        "evidence_ref": "docs/CONTROLLER.md",
        "catalog_path": str(p_cat_v1),
    }), encoding="utf-8")
    p_rep = _run_default("replan", "def-root-1", str(prop))
    assert p_rep.returncode == 0, p_rep.stdout + p_rep.stderr
    d_rep = json.loads(p_rep.stdout)
    assert d_rep["stage"] == "pending_review" and d_rep["revision"] == 1 and len(d_rep["evidence_sha256"]) == 64

    p_res = _run_default("resume", "def-root-1")
    assert p_res.returncode == 0, p_res.stdout + p_res.stderr
    assert json.loads(p_res.stdout)["resumable"] is True


# ---------------------------------------------------------------------------
# Round 5 Red-First Regressions: Frozen Acceptance Contracts, Domain Verifiers,
# Restricted Evidence Separation, and Host Run-Ref Independence
# ---------------------------------------------------------------------------

def test_r5_arithmetic_fallback_cannot_certify_domain_tasks(planner_env):
    """Exact reproduction of Round 4 independent-review rejection (128.50, (9.75), -14.25 -> 104.5)."""
    store = planner_env["tmp"] / "sandbox" / "r5_no_fallback.json"
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    fdir = planner_env["tmp"] / "r4_fake_sum"
    fdir.mkdir()
    inp = fdir / "input.json"
    exp = fdir / "expected.json"
    inp.write_text(json.dumps({
        "task_id": "filing-pair-reconcile",
        "records": [
            {"id": "profit", "raw_value": "128.50", "basis": "consolidated", "source": "deck"},
            {"id": "fx_loss", "raw_value": "(9.75)", "basis": "consolidated", "source": "transcript"},
            {"id": "wc_adj", "raw_value": "-14.25", "basis": "consolidated", "source": "deck"},
        ],
    }), encoding="utf-8")
    exp.write_text(json.dumps({
        "task_id": "filing-pair-reconcile",
        "count": 3, "ids": ["profit", "fx_loss", "wc_adj"], "negatives": ["fx_loss", "wc_adj"], "sum": "104.5",
    }), encoding="utf-8")
    fake_anchor = {
        "evaluator_id": "declarative_json_v1",
        "task_id": "filing-pair-reconcile",
        "fixture_dir": str(fdir),
        "input_file": "input.json",
        "input_sha256": _sha(inp),
        "expected_output_file": "expected.json",
        "expected_output_sha256": _sha(exp),
    }
    with pytest.raises(rr.RouterError, match="verifier|contract|component|paired_filing_reconcile_v1"):
        orw.start_run(store, "r5-bad-pfr", _Q_PAIR, owner="ctrl", fixture_anchor=fake_anchor, now=_T0, **common)

    # Component-only declarative_json_v1 MUST also be rejected for fast-fix-loop-regress!
    reg_fake = {**fake_anchor, "task_id": "fast-fix-loop-regress"}
    with pytest.raises(rr.RouterError, match="verifier|contract|component|scoped_regression_v1"):
        orw.start_run(store, "r5-bad-reg", _Q_REGRESS, owner="ctrl", fixture_anchor=reg_fake, now=_T0, **common)


def test_r5_start_and_resume_expose_frozen_acceptance_contract_and_progress_without_secret_leaks(planner_env):
    """Contract must be frozen at start_run with full criterion mapping; missing anchor holds at awaiting_evidence."""
    store = planner_env["tmp"] / "sandbox" / "r5_contract.json"
    anchor, _, _ = _make_paired_filing_fixture(planner_env["tmp"] / "r5_c1_fix", task_id="filing-pair-reconcile")
    common = dict(root=planner_env["root"], catalog_path=planner_env["catalog"],
                  decision_log_path=planner_env["dl"], enforce_pc_root=False)

    # Without evidence anchor -> fails closed at awaiting_evidence BEFORE Decision 2 review!
    s_no_ev = orw.start_run(store, "r5-c0-no-ev", _Q_PAIR, owner="ctrl", now=_T0, **common)
    assert s_no_ev["stage"] == "awaiting_evidence" and s_no_ev["handoff_bundle"] is None

    s0 = orw.start_run(store, "r5-c1", _Q_PAIR, owner="ctrl", fixture_anchor=anchor, now=_T0, **common)
    assert s0["stage"] == "pending_review"
    assert isinstance(s0.get("contract_sha256"), str) and len(s0["contract_sha256"]) == 64
    contract = s0.get("acceptance_contract")
    assert isinstance(contract, dict) and contract.get("verifier_id") == "paired_filing_reconcile_v1"
    assert contract.get("coverage_status") == "complete"
    assert len(contract.get("criteria", [])) == 9

    res = orw.resume_run(store, "r5-c1", now=_T0 + timedelta(seconds=5), **common)
    assert res["resumable"] is True
    assert res.get("owner") == "ctrl"
    assert res.get("contract_sha256") == s0["contract_sha256"]
    assert isinstance(res.get("verified_progress"), dict)
    assert isinstance(res.get("remaining_scope"), dict)
    assert isinstance(res.get("rework_record"), list)
    blob = json.dumps(res)
    assert "expected_output_file" not in blob and "restricted_expected_file" not in blob and "fixture_dir" not in blob
