"""Reviewed offline workflow: plan -> frozen contract -> Decision 2 review -> bounded replan
-> scoped domain candidate -> separate independent acceptance (accepted_offline ONLY).

Connects context_planner.plan_request, acceptance_contracts, and decision_adapter into a
persistent, atomic, sandboxed offline state machine (WORKFLOW_VERSION = 3).

Security and contract invariants:
  - Frozen acceptance contract derived at start_run from trusted task metadata + current
    request + active plan, mapping EVERY mandatory acceptance criterion, prohibition, and
    human boundary before work is issued. No generic numeric fallback for domain tasks.
  - Closed registry of trusted pure-Python domain verifiers (zero dynamic imports, zero eval,
    zero subprocesses, zero arbitrary worker code execution).
  - Strict separation of worker-visible public assignment (export-assignment) from
    controller-pinned restricted expected evidence (never leaked via export/resume/handoff).
  - Separate host-supplied worker_run_ref and review_run_ref (distinct session_id and run_id,
    matching explicit routing pins, simulation explicitly labelled) plus author/reviewer alias
    separation and independent blind reread where required by contract.
  - Monotonic bounded replanning (max 1 per run) preserving immutable request, task meaning,
    step titles, verified evidence_ref, and monotonic acceptance contract coverage.
  - Full integrity recomputation on EVERY transition and fresh-process reload, suppressing
    handoff_bundle whenever integrity or approval expiry fails.
  - Explicit authorised owner handoff on resume; concise rework record preserved across restarts.
  - Never publishes, dispatches, reserves quota, calls live models, or modifies live stores.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from reality_engine.scripts import acceptance_contracts as ac
from reality_engine.scripts import context_planner as cp
from reality_engine.scripts import decision_adapter as da
from reality_engine.scripts import load_context
from reality_engine.scripts import role_router as rr
from reality_engine.scripts.workflow_context import digest

WORKFLOW_VERSION = 3
EVALUATOR_ID = "declarative_json_v1"  # Preserved symbol alias for component-only checks.
MAX_REPLANS = 1
DEFAULT_APPROVAL_TTL_SECONDS = 3600

TRUST_LIMIT_TEXT = (
    "Host-supplied run references, reviewer names, correlation envelopes, and SHA-256 digests "
    "provide host-mediated integrity correlation only, NOT cryptographic identity authentication, "
    "T3 enforcement, or OS-level process isolation. Synthetic/simulated receipts are explicitly "
    "labelled and confer zero live dispatch, quota, or publication authority."
)

_FORBIDDEN_STORE_PARTS = (
    "role_router/jobs.json",
    "disposable_workflow/claims.json",
    "tasks/tickets.jsonl",
    "reality_engine/data",
    "plans/decision_log.md",
)

_REPLAN_FORBIDDEN_KEYS = frozenset({
    "rewritten_request", "new_request", "request", "authority", "permission",
    "override_routing", "clear_veto", "bypass", "publish", "ready", "budget_bytes",
})

_VALID_STAGES = frozenset({
    "deterministic_refusal",
    "awaiting_evidence",
    "pending_review",
    "conflict_replan_eligible",
    "hold",
    "terminal_hold",
    "review_aligned",
    "candidate_failed",
    "pending_manual_proof",
    "incomplete_proof",
    "pending_acceptance",
    "rejected_offline",
    "integrity_failure",
    "accepted_offline",
})

_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending_review": frozenset({"review_aligned", "conflict_replan_eligible", "hold", "terminal_hold", "integrity_failure"}),
    "conflict_replan_eligible": frozenset({"pending_review", "hold", "terminal_hold", "integrity_failure"}),
    "review_aligned": frozenset({"pending_acceptance", "candidate_failed", "pending_manual_proof", "incomplete_proof", "hold", "integrity_failure"}),
    "pending_acceptance": frozenset({"accepted_offline", "rejected_offline", "pending_manual_proof", "incomplete_proof", "hold", "integrity_failure"}),
    "deterministic_refusal": frozenset(),
    "awaiting_evidence": frozenset(),
    "hold": frozenset(),
    "terminal_hold": frozenset(),
    "candidate_failed": frozenset(),
    "pending_manual_proof": frozenset(),
    "incomplete_proof": frozenset(),
    "rejected_offline": frozenset(),
    "integrity_failure": frozenset(),
    "accepted_offline": frozenset(),
}


class ReviewWorkflowError(rr.RouterError):
    """Raised on invalid transition, sandbox violation, contract breach, or integrity mismatch."""


def _utc_now(now: datetime | None = None) -> datetime:
    dt = now or datetime.now(timezone.utc)
    rr.require(dt.tzinfo is not None, "aware timestamp required")
    return dt.astimezone(timezone.utc)


def _sha256_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except OSError:
        return None


def _norm_identity(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.casefold())


def _check_sandbox_store(store_path: Path) -> Path:
    resolved = store_path.resolve()
    norm = resolved.as_posix().casefold()
    for bad in _FORBIDDEN_STORE_PARTS:
        rr.require(bad not in norm, f"refusing live/production store path: {bad}")
    return resolved


def _safe_fixture_child(fixture_dir: Path, rel: str) -> Path:
    return ac._safe_child(fixture_dir, rel)


def _load_catalog_task(catalog_path: Path, overlay_path: Path | None, task_id: str) -> dict[str, Any]:
    cfg, _ = cp.load_catalog(catalog_path, overlay_path)
    for t in cfg["tasks"]:
        if t["id"] == task_id:
            return t
    raise ReviewWorkflowError(f"task {task_id!r} not found in catalog")


def _validate_run_ref(ref: Any, *, label: str, routing_pin: dict[str, Any]) -> dict[str, Any]:
    """Validate host-supplied worker_run_ref or review_run_ref against schema and explicit pins."""
    rr.require(isinstance(ref, dict), f"{label} must be a host-supplied dict (display name alone is insufficient)")
    req_keys = {"session_id", "run_id", "provider", "model", "effort", "simulation"}
    rr.require(set(ref) == req_keys, f"{label} must contain exact keys {sorted(req_keys)}")
    sid = ref["session_id"]
    rid = ref["run_id"]
    prov = ref["provider"]
    mod = ref["model"]
    eff = ref["effort"]
    sim = ref["simulation"]
    rr.require(isinstance(sid, str) and rr.identifier(sid), f"{label}.session_id invalid")
    rr.require(isinstance(rid, str) and rr.identifier(rid), f"{label}.run_id invalid")
    rr.require(isinstance(prov, str) and bool(prov.strip()), f"{label}.provider required")
    rr.require(isinstance(mod, str) and bool(mod.strip()), f"{label}.model required")
    rr.require(isinstance(eff, str) and bool(eff.strip()), f"{label}.effort required")
    rr.require(type(sim) is bool, f"{label}.simulation must be bool")

    if isinstance(routing_pin, dict) and routing_pin.get("scope") not in (None, "none"):
        if routing_pin.get("provider"):
            rr.require(prov == routing_pin["provider"],
                       f"{label}.provider {prov!r} violates explicit pin {routing_pin['provider']!r}")
        if routing_pin.get("model"):
            rr.require(mod == routing_pin["model"],
                       f"{label}.model {mod!r} violates explicit pin {routing_pin['model']!r}")
        if routing_pin.get("effort"):
            rr.require(eff == routing_pin["effort"],
                       f"{label}.effort {eff!r} violates explicit pin {routing_pin['effort']!r}")

    return {
        "session_id": sid,
        "run_id": rid,
        "provider": prov,
        "model": mod,
        "effort": eff,
        "simulation": sim,
        "execution_mode": "simulated_offline" if sim else "host_attested_offline",
    }


def _verify_evidence_ref(evidence_ref: Any, *, root: Path, plan: dict[str, Any]) -> dict[str, str]:
    """Verify evidence_ref resolves to a real hashed repo file or verified controller_brief source."""
    rr.require(isinstance(evidence_ref, str) and bool(evidence_ref.strip()), "replan requires evidence_ref")
    ref = evidence_ref.strip()
    sources = plan.get("controller_brief", {}).get("sources")
    if isinstance(sources, dict) and ref in sources:
        src = sources[ref]
        rr.require(
            isinstance(src, dict) and src.get("exists") is True
            and isinstance(src.get("sha256"), str) and len(src["sha256"]) == 64,
            f"evidence_ref source {ref!r} missing or unverified",
        )
        return {"evidence_ref": ref, "kind": "controller_source", "evidence_sha256": src["sha256"]}
    ref_p = Path(ref)
    rr.require(
        not ref_p.is_absolute() and ".." not in ref_p.parts,
        f"evidence_ref must be a verified controller source id or repo-relative path: {ref!r}",
    )
    base = root.resolve()
    target = (base / ref).resolve()
    rr.require(
        base in target.parents and target.is_file(),
        f"evidence_ref not found as a verified file under repo root: {ref!r}",
    )
    sha = _sha256_file(target)
    rr.require(sha is not None, f"evidence_ref unreadable: {ref!r}")
    return {"evidence_ref": ref, "kind": "repo_file", "evidence_sha256": sha}


def _monotonic_outputs_ok(prev_outputs: list[str], new_outputs: list[str]) -> bool:
    """Allowed outputs must be unchanged or an exact non-empty subset (no free-text suffixes or edits)."""
    if not isinstance(new_outputs, list) or not new_outputs or not all(isinstance(x, str) for x in new_outputs):
        return False
    return set(new_outputs) <= set(prev_outputs) and len(new_outputs) <= len(prev_outputs)


def _record_event(job: dict[str, Any], stage: str, now: datetime, note: str = "", *, kind: str = "transition") -> None:
    job["stage"] = stage
    job["history"].append({"stage": stage, "at": now.isoformat(), "note": note, "kind": kind})


def _add_rework_note(job: dict[str, Any], now: datetime, *, kind: str, reason: str, source: str, next_action: str) -> None:
    job.setdefault("rework_record", []).append({
        "at": now.isoformat(),
        "revision": job["revision"],
        "kind": kind,
        "reason": reason[:240],
        "source": source,
        "next_action": next_action,
    })


def _progress_and_scope(job: dict[str, Any], *, verified: bool = True) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Compute safe public frozen_obligations, verified_progress, and remaining_scope (zero secret leaks).

    When ``verified`` is False (integrity/expiry check failed for this view), no stage
    or criterion is reported as verified: stored stage/evaluation claims are exactly
    what failed verification, so a fresh reader must see the full remaining scope.
    """
    stage = job["stage"]
    contract = job.get("acceptance_contract")
    eval_rec = job.get("last_evaluation")

    completed_stages: list[str] = []
    passed_ids: list[str] = []
    if verified:
        if stage != "deterministic_refusal":
            completed_stages.append("plan_and_contract_frozen")
        if stage in ("review_aligned", "pending_acceptance", "accepted_offline", "candidate_failed", "pending_manual_proof", "incomplete_proof", "rejected_offline"):
            completed_stages.append("decision_review_aligned")
        if stage in ("pending_acceptance", "accepted_offline", "rejected_offline"):
            completed_stages.append("candidate_submitted_and_checked")
        if stage == "accepted_offline":
            completed_stages.append("independent_acceptance_passed")

        if isinstance(eval_rec, dict) and isinstance(eval_rec.get("criterion_verdicts"), list):
            passed_ids = [v["criterion_id"] for v in eval_rec["criterion_verdicts"] if v.get("status") == "passed"]

    all_req_ids = (
        [c["id"] for c in contract["criteria"] if c.get("required")]
        if isinstance(contract, dict) else []
    )
    pending_criteria = [cid for cid in all_req_ids if cid not in passed_ids]
    manual_or_uncovered = (
        [
            {"id": c["id"], "kind": c["kind"], "source_text": c["source_text"], "reason": c.get("reason", "")}
            for c in contract["criteria"] if c.get("kind") in ("uncovered", "manual_human")
        ]
        if isinstance(contract, dict) else []
    )

    stage_order = ["decision_review_aligned", "candidate_submitted_and_checked", "independent_acceptance_passed"]
    if stage == "deterministic_refusal":
        pending_stages = ["resolve_planner_refusal"]
    elif stage == "awaiting_evidence":
        pending_stages = ["bind_controller_pinned_evidence_anchor", *stage_order]
    else:
        pending_stages = [s for s in stage_order if s not in completed_stages]

    verified_progress = {
        "revision": job["revision"],
        "completed_stages": completed_stages,
        "passed_criteria": passed_ids,
        "passed_criteria_count": len(passed_ids),
        "required_criteria_count": len(all_req_ids),
    }
    remaining_scope = {
        "pending_stages": pending_stages,
        "pending_criteria": pending_criteria,
        "manual_or_uncovered": manual_or_uncovered,
    }
    frozen_obligations = (
        {
            "contract_sha256": contract["contract_sha256"],
            "verifier_id": contract["verifier_id"],
            "coverage_status": contract["coverage_status"],
            "automated_complete_possible": contract["automated_complete_possible"],
            "permission_ceiling": contract["permission_ceiling"],
            "allowed_outputs": list(contract["intended_scope"]["allowed_outputs"]),
            "forbidden": list(contract["intended_scope"]["forbidden"]),
            "routing": dict(contract["intended_scope"]["routing"]),
            "dependencies": list(contract["dependencies"]),
            "human_gate_steps": list(contract["human_gate_steps"]),
        }
        if isinstance(contract, dict) else {}
    )
    return frozen_obligations, verified_progress, remaining_scope


def _public_view(
    job: dict[str, Any],
    *,
    integrity_ok: bool = True,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Safe public status view. NEVER leaks restricted fixture paths or expected output files/keys."""
    stage = job["stage"]
    allow_bundle = (integrity_ok is True) and stage in ("review_aligned", "pending_acceptance", "accepted_offline")
    contract = job.get("acceptance_contract")
    frozen_ob, ver_prog, rem_scope = _progress_and_scope(job, verified=integrity_ok is True)
    out: dict[str, Any] = {
        "version": WORKFLOW_VERSION,
        "run_id": job["run_id"],
        "owner": job["owner"],
        "owner_handoffs": deepcopy(job.get("owner_handoffs", [])),
        "stage": stage,
        "revision": job["revision"],
        "replan_count": job["replan_count"],
        "max_replans": job["max_replans"],
        "original_request": job["original_request"],
        "request_sha256": job["request_sha256"],
        "approval_expires_at": job["approval_expires_at"],
        "plan_status": job["plan"]["status"],
        "task_id": (job["plan"].get("task") or {}).get("id"),
        "context_fingerprint": job["plan"].get("context_fingerprint"),
        "contract_sha256": contract["contract_sha256"] if isinstance(contract, dict) else None,
        "acceptance_contract": ac.public_contract_view(contract) if isinstance(contract, dict) else None,
        "public_input_manifest": deepcopy(job.get("public_input_manifest")),
        "frozen_obligations": frozen_ob,
        "verified_progress": ver_prog,
        "remaining_scope": rem_scope,
        "rework_record": deepcopy(job.get("rework_record", [])),
        "authority": "proposal_only",
        "published": False,
        "dispatched": False,
        "reserved": False,
        "handoff_bundle": job["plan"].get("handoff_bundle") if allow_bundle else None,
        "next_action": (
            _next_action(job)
            if integrity_ok
            else "stop (integrity_or_expiry_failed): stored handoff suppressed; inspect issues and re-plan"
        ),
        "trust_limit": TRUST_LIMIT_TEXT,
    }
    if extra:
        out.update(extra)
    return out


def _next_action(job: dict[str, Any]) -> str:
    s = job["stage"]
    contract = job.get("acceptance_contract")
    vid = contract.get("verifier_id") if isinstance(contract, dict) else None
    return {
        "deterministic_refusal": "stop: resolve deterministic planner refusal before review",
        "awaiting_evidence": (
            f"hold (awaiting_evidence): attach controller-pinned public/restricted evidence anchor "
            f"for verifier {vid!r} before Decision 2 review or worker assignment"
        ),
        "pending_review": "export-review and ingest correlated Gemini Decision 2 response",
        "conflict_replan_eligible": "submit one evidenced monotonic replan proposal or hold for operator clarification",
        "hold": "stop (hold): inspect review diagnostics, expiry, or source drift before restarting",
        "terminal_hold": "stop (terminal_hold): bounded replan budget exhausted",
        "review_aligned": (
            "export-assignment for worker and submit scoped domain candidate with host worker_run_ref"
            if (isinstance(contract, dict) and contract.get("automated_complete_possible"))
            else "export-assignment for offline investigation only (manual/external proof required; automated acceptance disabled)"
        ),
        "candidate_failed": "stop (candidate_failed): inspect criterion verdicts in rework_record",
        "pending_manual_proof": "hold (pending_manual_proof): uncovered or human-only criteria require external proof before acceptance",
        "incomplete_proof": "stop (incomplete_proof): independent acceptance criteria or blind reread incomplete/disagreed",
        "pending_acceptance": "submit separate independent reviewer acceptance with distinct review_run_ref and required reread proof",
        "rejected_offline": "stop (rejected_offline): independent reviewer rejected candidate",
        "integrity_failure": "stop (integrity_failure): stored contract, bundle, fixture, or candidate mutated",
        "accepted_offline": "stop (accepted_offline): all frozen criteria verified offline; no publish/dispatch authority",
    }.get(s, f"stop ({s})")


def _parse_iso_safe(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        return rr.instant(raw)
    except (rr.RouterError, ValueError, TypeError):
        return None


def _verify_stored_integrity(
    job: dict[str, Any],
    *,
    root: Path | None,
    catalog_path: Path,
    decision_log_path: Path | None,
    enforce_pc_root: bool,
    now: datetime,
) -> tuple[bool, list[str], dict[str, Any] | None]:
    """Re-verify version, stage/history transitions, owner handoffs, plan drift, recomputed
    acceptance contract, recomputed review_bundle, prior & current review receipts, pinned
    evidence hashes, live domain candidate recomputation, run-ref separation, acceptance receipt,
    and approval expiry."""
    issues: list[str] = []
    if not isinstance(job, dict):
        return False, ["malformed_job_record"], None

    if job.get("version") != WORKFLOW_VERSION:
        issues.append("workflow_version_mismatch")
    stage = job.get("stage")
    if stage not in _VALID_STAGES:
        issues.append(f"invalid_stage:{stage!r}")
    rev = job.get("revision")
    rep_count = job.get("replan_count")
    max_rep = job.get("max_replans")
    if type(rev) is not int or not (0 <= rev <= MAX_REPLANS):
        issues.append("invalid_revision")
    if type(rep_count) is not int or rep_count != rev:
        issues.append("replan_count_mismatch")
    if type(max_rep) is not int or max_rep != MAX_REPLANS:
        issues.append("max_replans_tampered")

    orig_req = job.get("original_request")
    if not isinstance(orig_req, str) or job.get("request_sha256") != hashlib.sha256(orig_req.encode("utf-8")).hexdigest():
        issues.append("request_sha256_mismatch")

    created_dt = _parse_iso_safe(job.get("created_at"))
    expires_dt = _parse_iso_safe(job.get("approval_expires_at"))
    if created_dt is None or expires_dt is None or created_dt >= expires_dt:
        issues.append("invalid_approval_window")

    # 1. History & state-machine transition consistency (including explicit owner_handoff events).
    history = job.get("history")
    replan_transitions = 0
    handoff_events = 0
    handoff_history: list[tuple[datetime, Any]] = []
    if not isinstance(history, list) or not history:
        issues.append("history_missing_or_empty")
    else:
        prev_st: str | None = None
        prev_dt: datetime | None = None
        for idx, ev in enumerate(history):
            if not isinstance(ev, dict):
                issues.append(f"history_entry_malformed:{idx}")
                break
            st = ev.get("stage")
            dt = _parse_iso_safe(ev.get("at"))
            ev_kind = ev.get("kind", "transition")
            if st not in _VALID_STAGES or dt is None:
                issues.append(f"history_entry_invalid:{idx}")
                break
            if idx == 0:
                if st not in ("pending_review", "deterministic_refusal", "awaiting_evidence"):
                    issues.append(f"history_invalid_initial_stage:{st}")
                if created_dt is not None and dt < created_dt:
                    issues.append("history_precedes_creation")
            else:
                if prev_dt is not None and dt < prev_dt:
                    issues.append(f"history_non_monotonic_time:{idx}")
                if ev_kind == "owner_handoff":
                    if st != prev_st or st not in ("pending_review", "conflict_replan_eligible", "review_aligned", "pending_acceptance"):
                        issues.append(f"history_illegal_owner_handoff:{prev_st}->{st}")
                    handoff_events += 1
                    handoff_history.append((dt, ev.get("note")))
                else:
                    if prev_st is not None and st not in _ALLOWED_TRANSITIONS.get(prev_st, frozenset()):
                        issues.append(f"history_illegal_transition:{prev_st}->{st}")
                    if prev_st == "conflict_replan_eligible" and st == "pending_review":
                        replan_transitions += 1
            prev_st = st
            prev_dt = dt
        if prev_st != stage:
            issues.append(f"stage_history_mismatch:stage={stage!r},last_history={prev_st!r}")
        if type(rep_count) is int and replan_transitions != rep_count:
            issues.append(f"history_replan_count_mismatch:{replan_transitions}!={rep_count}")

    handoffs = job.get("owner_handoffs", [])
    if not isinstance(handoffs, list) or len(handoffs) != handoff_events:
        issues.append("owner_handoffs_history_mismatch")
    elif handoffs:
        last_ho = handoffs[-1]
        if not isinstance(last_ho, dict) or last_ho.get("to_owner") != job.get("owner"):
            issues.append("owner_handoff_final_owner_mismatch")
        # Bind every handoff record to its history event: exact fields, a continuous
        # from->to chain, the history event's timestamp and note, a revision that
        # existed at handoff time, and a time inside the approval window. Editing
        # only the record (owner/at/reason/revision) must not survive resume.
        if len(handoff_history) == len(handoffs):
            prev_to: str | None = None
            prev_at: datetime | None = None
            for idx, (rec, (hist_dt, hist_note)) in enumerate(zip(handoffs, handoff_history)):
                rec_at = _parse_iso_safe(rec.get("at")) if isinstance(rec, dict) else None
                rec_rev = rec.get("revision") if isinstance(rec, dict) else None
                rec_ok = (
                    isinstance(rec, dict)
                    and set(rec) == {"from_owner", "to_owner", "at", "revision", "reason"}
                    and isinstance(rec.get("from_owner"), str) and rr.identifier(rec["from_owner"])
                    and isinstance(rec.get("to_owner"), str) and rr.identifier(rec["to_owner"])
                    and rec["from_owner"] != rec["to_owner"]
                    and (prev_to is None or rec["from_owner"] == prev_to)
                    and isinstance(rec.get("reason"), str) and len(rec["reason"].strip()) >= 5
                    and rec_at is not None and rec_at == hist_dt
                    and (prev_at is None or rec_at >= prev_at)
                    and (created_dt is None or rec_at >= created_dt)
                    and (expires_dt is None or rec_at < expires_dt)
                    and isinstance(hist_note, str)
                    and hist_note.startswith(f"owner handoff {rec.get('from_owner')}->{rec.get('to_owner')}: ")
                    and type(rec_rev) is int and 0 <= rec_rev <= MAX_REPLANS
                    and (type(rev) is not int or rec_rev <= rev)
                )
                if not rec_ok:
                    issues.append(f"owner_handoff_record_invalid:{idx}")
                if isinstance(rec, dict):
                    if isinstance(rec.get("to_owner"), str):
                        prev_to = rec["to_owner"]
                    if rec_at is not None:
                        prev_at = rec_at

    # 2. Plan verification, recomputed acceptance contract, and recomputed current review_bundle.
    plan_res: dict[str, Any] | None = None
    recomputed_bundle: dict[str, Any] | None = None
    plan = job.get("plan")
    stored_contract = job.get("acceptance_contract")
    if stage != "deterministic_refusal":
        if not isinstance(plan, dict):
            issues.append("plan_missing")
        else:
            eff_root = (root or load_context.ROOT).resolve()
            if plan.get("root") != str(eff_root):
                issues.append("saved_root_mismatch")
            ov = Path(job["active_overlay_path"]) if job.get("active_overlay_path") else None
            # At rev 0, NEVER let a tampered saved active_catalog_path override the trusted host catalog_path!
            saved_cat = Path(job["active_catalog_path"]).resolve() if job.get("active_catalog_path") else None
            if rev == 0:
                if saved_cat is not None and saved_cat != catalog_path.resolve():
                    issues.append("saved_catalog_path_override_rejected")
                cat = catalog_path.resolve()
            else:
                cat = saved_cat or catalog_path.resolve()
            plan_res = cp.verify_resume(
                plan,
                root=root,
                catalog_path=cat,
                overlay_tasks_path=ov,
                decision_log_path=decision_log_path,
                enforce_pc_root=enforce_pc_root,
            )
            if not plan_res["resumable"]:
                issues.append(f"plan_drifted:{plan_res['changed_fields']}")
            if not isinstance(stored_contract, dict) or type(rev) is not int:
                issues.append("acceptance_contract_missing")
            else:
                try:
                    cat_task = _load_catalog_task(cat, ov, plan["task"]["id"])
                    live_contract = ac.build_acceptance_contract(plan, cat_task, revision=rev)
                    if (
                        live_contract["contract_sha256"] != stored_contract.get("contract_sha256")
                        or digest(live_contract) != digest(stored_contract)
                    ):
                        issues.append("acceptance_contract_drifted_or_tampered")
                except (rr.RouterError, ValueError, KeyError, TypeError, OSError) as exc:
                    issues.append(f"acceptance_contract_invalid:{exc}")

            if stage != "awaiting_evidence":
                if job.get("review_bundle") is None:
                    issues.append("review_bundle_missing")
                elif type(rev) is int:
                    try:
                        recomputed_bundle = da.build_review_packet(
                            plan,
                            run_id=job["run_id"],
                            revision=rev,
                            max_bytes=job["max_review_bytes"],
                        ).to_dict()
                        if digest(recomputed_bundle) != digest(job["review_bundle"]):
                            issues.append("review_bundle_tampered_or_stale")
                    except (rr.RouterError, ValueError, KeyError, TypeError) as exc:
                        issues.append(f"review_bundle_invalid:{exc}")

    # 3. Prior revisions consistency.
    prior_revs = job.get("prior_revisions")
    prior_corr_by_rev: dict[int, dict[str, Any]] = {}
    if not isinstance(prior_revs, list) or (type(rev) is int and len(prior_revs) != rev):
        issues.append("prior_revisions_count_mismatch")
    else:
        for idx, pr in enumerate(prior_revs):
            if not isinstance(pr, dict) or pr.get("revision") != idx:
                issues.append(f"prior_revision_malformed:{idx}")
                continue
            pr_bundle = pr.get("review_bundle")
            pr_corr = pr_bundle.get("correlation") if isinstance(pr_bundle, dict) else None
            if (
                not isinstance(pr_corr, dict)
                or pr_corr.get("run_id") != job.get("run_id")
                or pr_corr.get("revision") != idx
                or pr_corr.get("request_sha256") != job.get("request_sha256")
            ):
                issues.append(f"prior_revision_correlation_invalid:{idx}")
                continue
            ev_sha = pr.get("evidence_sha256")
            if not isinstance(pr.get("evidence_ref"), str) or not (isinstance(ev_sha, str) and len(ev_sha) == 64):
                issues.append(f"prior_revision_missing_evidence_digest:{idx}")
            prior_corr_by_rev[idx] = pr_corr

    # 4. Re-verify EVERY stored review receipt (both prior revisions and current revision).
    reviews = job.get("reviews")
    seen_receipts = job.get("seen_receipts")
    verified_reviews: dict[int, tuple[dict[str, Any], datetime]] = {}
    if not isinstance(reviews, list) or not isinstance(seen_receipts, list):
        issues.append("reviews_or_seen_receipts_malformed")
    else:
        for idx, r_entry in enumerate(reviews):
            if not isinstance(r_entry, dict):
                issues.append(f"review_entry_malformed:{idx}")
                continue
            r_rev = r_entry.get("revision")
            r_raw = r_entry.get("raw_response")
            r_sha = r_entry.get("receipt_sha256")
            r_exp_dt = _parse_iso_safe(r_entry.get("exported_at"))
            r_at_dt = _parse_iso_safe(r_entry.get("at"))
            r_max_age = r_entry.get("max_age_seconds", da.DEFAULT_MAX_RESPONSE_AGE_SECONDS)
            if (
                type(r_rev) is not int
                or type(rev) is not int
                or not (0 <= r_rev <= rev)
                or not isinstance(r_raw, str)
                or not isinstance(r_sha, str)
                or r_exp_dt is None
                or r_at_dt is None
                or type(r_max_age) is not int
            ):
                issues.append(f"review_entry_fields_invalid:{idx}")
                continue
            if r_rev in verified_reviews:
                issues.append(f"duplicate_review_for_revision:{r_rev}")
                continue
            if hashlib.sha256(r_raw.encode("utf-8")).hexdigest() != r_sha or r_sha not in seen_receipts:
                issues.append(f"review_receipt_hash_mismatch:{r_rev}")
                continue
            exp_corr = recomputed_bundle["correlation"] if (r_rev == rev and recomputed_bundle) else prior_corr_by_rev.get(r_rev)
            if not isinstance(exp_corr, dict):
                issues.append(f"review_expected_correlation_unavailable:{r_rev}")
                continue
            re_verdict = da.parse_decision_response(
                r_raw,
                expected_correlation=exp_corr,
                exported_at=r_exp_dt,
                now=r_at_dt,
                max_age_seconds=r_max_age,
            )
            if re_verdict.to_dict() != r_entry.get("verdict") or re_verdict.grants_authority is not False:
                issues.append(f"review_verdict_tampered:{r_rev}")
                continue
            verified_reviews[r_rev] = (r_entry, r_at_dt)

    if type(rev) is int:
        for pr_idx in range(rev):
            pr_rec = verified_reviews.get(pr_idx)
            if pr_rec is None or pr_rec[0]["verdict"].get("outcome") != "conflict":
                issues.append(f"missing_prior_conflict_review:{pr_idx}")

    # 5. Controller-pinned evidence anchor hashes on disk (if present).
    anchor = job.get("fixture_anchor")
    task_id = plan.get("task", {}).get("id") if isinstance(plan, dict) and isinstance(plan.get("task"), dict) else None
    if anchor is not None:
        if (
            not isinstance(anchor, dict)
            or not isinstance(stored_contract, dict)
            or anchor.get("verifier_id") != stored_contract.get("verifier_id")
            or anchor.get("task_id") != task_id
        ):
            issues.append("fixture_anchor_invalid")
        else:
            try:
                fdir = Path(anchor["fixture_dir"])
                if _sha256_file(_safe_fixture_child(fdir, anchor["public_input_file"])) != anchor["public_input_sha256"]:
                    issues.append("fixture_input_mutated")
                if _sha256_file(_safe_fixture_child(fdir, anchor["restricted_expected_file"])) != anchor["restricted_expected_sha256"]:
                    issues.append("fixture_expected_mutated")
            except (rr.RouterError, KeyError, TypeError):
                issues.append("fixture_anchor_path_invalid")
            if "fixture_anchor_invalid" not in issues:
                man = job.get("public_input_manifest")
                if (
                    not isinstance(man, dict)
                    or man.get("task_id") != anchor.get("task_id")
                    or man.get("verifier_id") != anchor.get("verifier_id")
                    or man.get("public_input_file") != anchor.get("public_input_file")
                    or man.get("public_input_sha256") != anchor.get("public_input_sha256")
                ):
                    issues.append("public_input_manifest_mismatch")
    elif (
        stage not in ("deterministic_refusal", "awaiting_evidence")
        and isinstance(stored_contract, dict)
        and stored_contract.get("automated_complete_possible")
    ):
        # Evidence loss: an automated run that pinned its anchor at start must not
        # stay resumable (or exportable) after the anchor record is dropped.
        issues.append("fixture_anchor_missing")

    # 6. Stage-specific receipt, candidate, run-ref, and acceptance completeness.
    cur_rev_rec = verified_reviews.get(rev) if type(rev) is int else None
    cand = job.get("candidate")
    acc = job.get("acceptance")
    routing_pin = plan.get("intent", {}).get("routing", {}) if isinstance(plan, dict) else {}
    acceptance_verified_before_expiry = False

    # last_evaluation drives verified_progress; bind it to the stage/candidate/acceptance
    # so a forged evaluation cannot report passed criteria before any candidate exists.
    last_ev = job.get("last_evaluation")
    if isinstance(last_ev, dict) and "evaluation_sha256" in last_ev:
        contents = {k: v for k, v in last_ev.items() if k != "evaluation_sha256"}
        if digest(contents) != last_ev["evaluation_sha256"]:
            issues.append("last_evaluation_content_changed")
    if stage in ("deterministic_refusal", "awaiting_evidence", "pending_review", "conflict_replan_eligible", "review_aligned"):
        if last_ev is not None:
            issues.append("last_evaluation_unexpected_for_stage")
    elif stage in ("pending_acceptance", "rejected_offline"):
        if not isinstance(last_ev, dict) or not isinstance(cand, dict) or last_ev.get("evaluation_sha256") != cand.get("evaluation_sha256"):
            issues.append("last_evaluation_binding_invalid")
    elif stage == "accepted_offline":
        if not isinstance(last_ev, dict) or not isinstance(acc, dict) or last_ev.get("evaluation_sha256") != acc.get("evaluation_sha256"):
            issues.append("last_evaluation_binding_invalid")
    elif last_ev is not None:
        if (
            not isinstance(last_ev, dict)
            or not (isinstance(last_ev.get("evaluation_sha256"), str) and len(last_ev["evaluation_sha256"]) == 64)
            or not isinstance(last_ev.get("criterion_verdicts"), list)
        ):
            issues.append("last_evaluation_binding_invalid")

    if stage == "deterministic_refusal":
        if reviews or cand is not None or acc is not None or (isinstance(plan, dict) and plan.get("ready_for_reservation") is not False):
            issues.append("deterministic_refusal_artifacts_inconsistent")
    elif stage == "awaiting_evidence":
        if reviews or cand is not None or acc is not None or job.get("review_bundle") is not None:
            issues.append("awaiting_evidence_artifacts_inconsistent")
    elif stage == "pending_review":
        if cur_rev_rec is not None or cand is not None or acc is not None:
            issues.append("pending_review_artifacts_inconsistent")
    elif stage == "conflict_replan_eligible":
        if type(rev) is not int or rev >= MAX_REPLANS:
            issues.append("conflict_replan_invalid_revision")
        if cur_rev_rec is None or cur_rev_rec[0]["verdict"].get("outcome") != "conflict":
            issues.append("conflict_replan_missing_conflict_review")
        if cand is not None or acc is not None:
            issues.append("conflict_replan_artifacts_inconsistent")
    elif stage == "review_aligned":
        if cur_rev_rec is None or cur_rev_rec[0]["verdict"].get("outcome") != "aligned" or cur_rev_rec[0]["verdict"].get("raw_choice") != "aligned":
            issues.append("review_aligned_missing_verified_aligned_review")
        if cand is not None or acc is not None:
            issues.append("review_aligned_artifacts_inconsistent")
    elif stage in ("pending_acceptance", "accepted_offline"):
        if cur_rev_rec is None or cur_rev_rec[0]["verdict"].get("outcome") != "aligned" or cur_rev_rec[0]["verdict"].get("raw_choice") != "aligned":
            issues.append(f"{stage}_missing_verified_aligned_review")
        if not isinstance(anchor, dict):
            issues.append(f"{stage}_missing_fixture_anchor")
        sub_dt: datetime | None = None
        if not isinstance(cand, dict) or not isinstance(stored_contract, dict):
            issues.append(f"{stage}_missing_candidate")
        else:
            sub_dt = _parse_iso_safe(cand.get("submitted_at"))
            wref = cand.get("worker_run_ref")
            wref_ok = isinstance(wref, dict) and bool(wref.get("session_id")) and bool(wref.get("run_id"))
            if (
                cand.get("revision") != rev
                or cand.get("task_id") != task_id
                or cand.get("verifier_id") != stored_contract.get("verifier_id")
                or cand.get("contract_sha256") != stored_contract.get("contract_sha256")
                or not isinstance(cand.get("author"), str)
                or not rr.identifier(cand["author"])
                or not wref_ok
                or not isinstance(plan, dict)
                or cand.get("plan_fingerprint") != plan.get("context_fingerprint")
                or (cur_rev_rec is not None and cand.get("review_receipt_sha256") != cur_rev_rec[0]["receipt_sha256"])
                or sub_dt is None
                or (cur_rev_rec is not None and sub_dt < cur_rev_rec[1])
                or (expires_dt is not None and sub_dt >= expires_dt)
            ):
                issues.append(f"{stage}_candidate_binding_invalid")
            elif isinstance(anchor, dict) and "fixture_anchor_invalid" not in issues:
                try:
                    cand_path = _safe_fixture_child(Path(anchor["fixture_dir"]), cand["candidate_file"])
                    if _sha256_file(cand_path) != cand.get("candidate_sha256"):
                        issues.append("post_submit_candidate_mutated")
                    else:
                        br_path: Path | None = None
                        if stage == "accepted_offline" and isinstance(acc, dict) and acc.get("blind_reread_file"):
                            br_path = _safe_fixture_child(Path(anchor["fixture_dir"]), acc["blind_reread_file"])
                            if _sha256_file(br_path) != acc.get("blind_reread_sha256"):
                                issues.append("post_accept_blind_reread_mutated")
                        ev_ok, ev_info = ac.evaluate_candidate(
                            stored_contract, anchor, cand_path,
                            blind_reread_path=br_path,
                            is_acceptance=(stage == "accepted_offline"),
                        )
                        if not ev_ok:
                            issues.append(f"candidate_recomputation_failed:{ev_info.get('status')}")
                        elif stage == "pending_acceptance" and ev_info.get("evaluation_sha256") != cand.get("evaluation_sha256"):
                            issues.append("candidate_evaluation_digest_mismatch")
                        elif stage == "accepted_offline" and isinstance(acc, dict) and ev_info.get("evaluation_sha256") != acc.get("evaluation_sha256"):
                            issues.append("acceptance_evaluation_digest_mismatch")
                except (rr.RouterError, KeyError, TypeError):
                    issues.append("candidate_path_invalid")
        if stage == "pending_acceptance":
            if acc is not None:
                issues.append("pending_acceptance_unexpected_acceptance_record")
        else:
            if not isinstance(acc, dict) or not isinstance(cand, dict) or not isinstance(stored_contract, dict):
                issues.append("accepted_offline_missing_acceptance_receipt")
            else:
                acc_dt = _parse_iso_safe(acc.get("at"))
                acc_body = {k: v for k, v in acc.items() if k != "acceptance_sha256"}
                author_ids = {_norm_identity(cand["author"]), *(_norm_identity(a) for a in cand.get("author_aliases", []))}
                rev_name = acc.get("reviewer")
                rev_aliases = acc.get("reviewer_aliases", [])
                reviewer_ids = (
                    {_norm_identity(rev_name), *(_norm_identity(a) for a in rev_aliases if isinstance(a, str))}
                    if isinstance(rev_name, str) else set()
                )
                wref = cand.get("worker_run_ref") or {}
                rref = acc.get("review_run_ref") or {}
                distinct_run_refs = (
                    isinstance(rref, dict)
                    and bool(rref.get("session_id"))
                    and bool(rref.get("run_id"))
                    and rref.get("session_id") != wref.get("session_id")
                    and rref.get("run_id") != wref.get("run_id")
                    and type(rref.get("simulation")) is bool
                    and rref.get("simulation") == wref.get("simulation")
                )
                distinct_reread = (
                    acc.get("blind_reread_file") is None
                    or acc.get("blind_reread_file") != cand.get("candidate_file")
                )
                acc_ok = (
                    acc.get("verdict") == "accept"
                    and acc.get("run_id") == job.get("run_id")
                    and acc.get("revision") == rev
                    and acc.get("task_id") == task_id
                    and acc.get("verifier_id") == stored_contract.get("verifier_id")
                    and acc.get("contract_sha256") == stored_contract.get("contract_sha256")
                    and acc.get("author") == cand.get("author")
                    and isinstance(rev_name, str) and rr.identifier(rev_name)
                    and isinstance(rev_aliases, list)
                    and not (author_ids & reviewer_ids)
                    and distinct_run_refs
                    and distinct_reread
                    and acc.get("plan_fingerprint") == cand.get("plan_fingerprint")
                    and acc.get("review_receipt_sha256") == cand.get("review_receipt_sha256")
                    and acc.get("candidate_sha256") == cand.get("candidate_sha256")
                    and acc.get("published") is False
                    and acc.get("dispatched") is False
                    and acc.get("reserved") is False
                    and acc.get("authority") == "proposal_only"
                    and acc_dt is not None
                    and sub_dt is not None and acc_dt >= sub_dt
                    and expires_dt is not None and acc_dt < expires_dt
                    and acc.get("acceptance_sha256") == digest(acc_body)
                )
                if not acc_ok:
                    issues.append("accepted_offline_receipt_invalid")
                elif not issues:
                    acceptance_verified_before_expiry = True
    elif stage == "rejected_offline":
        if not isinstance(acc, dict) or acc.get("verdict") != "reject":
            issues.append("rejected_offline_missing_rejection_receipt")
        else:
            # A terminal rejection receipt is evidence too: bind reviewer separation,
            # distinct run refs, timing inside the approval window, and reason.
            rej_at = _parse_iso_safe(acc.get("at"))
            rej_sub_dt = _parse_iso_safe(cand.get("submitted_at")) if isinstance(cand, dict) else None
            rej_reviewer = acc.get("reviewer")
            rej_aliases = acc.get("reviewer_aliases", [])
            rej_author_ids = (
                {_norm_identity(cand["author"]), *(_norm_identity(a) for a in cand.get("author_aliases", []) if isinstance(a, str))}
                if isinstance(cand, dict) and isinstance(cand.get("author"), str) else set()
            )
            rej_reviewer_ids = (
                {_norm_identity(rej_reviewer), *(_norm_identity(a) for a in rej_aliases if isinstance(a, str))}
                if isinstance(rej_reviewer, str) else set()
            )
            rej_wref = cand.get("worker_run_ref") if isinstance(cand, dict) else None
            rej_rref_raw = acc.get("review_run_ref") if isinstance(acc.get("review_run_ref"), dict) else {}
            rej_rref_ok = False
            try:
                rej_rref = _validate_run_ref(
                    {k: rej_rref_raw.get(k) for k in ("session_id", "run_id", "provider", "model", "effort", "simulation")},
                    label="review_run_ref", routing_pin=routing_pin if isinstance(routing_pin, dict) else {},
                )
                rej_rref_ok = (
                    isinstance(rej_wref, dict)
                    and rej_rref["session_id"] != rej_wref.get("session_id")
                    and rej_rref["run_id"] != rej_wref.get("run_id")
                    and rej_rref["simulation"] == rej_wref.get("simulation")
                )
            except (rr.RouterError, ValueError, TypeError):
                rej_rref_ok = False
            rej_ok = (
                isinstance(cand, dict)
                and isinstance(rej_reviewer, str) and rr.identifier(rej_reviewer)
                and isinstance(rej_aliases, list) and all(isinstance(a, str) for a in rej_aliases)
                and not (rej_author_ids & rej_reviewer_ids)
                and rej_rref_ok
                and isinstance(acc.get("reason"), str) and bool(acc["reason"].strip())
                and rej_at is not None
                and (rej_sub_dt is None or rej_at >= rej_sub_dt)
                and (expires_dt is None or rej_at < expires_dt)
                and acc.get("published") is False
                and acc.get("dispatched") is False
                and acc.get("reserved") is False
            )
            if not rej_ok:
                issues.append("rejected_offline_receipt_invalid")
    else:
        if acc is not None:
            issues.append(f"{stage}_unexpected_acceptance_record")

    # 7. Approval expiry: ONLY genuinely verified accepted_offline (already proved accepted_at < expires_at) is exempt.
    if not acceptance_verified_before_expiry and expires_dt is not None and now >= expires_dt:
        issues.append("approval_expired")

    return (not issues), issues, plan_res


def start_run(
    store_path: Path,
    run_id: str,
    request: str,
    *,
    owner: str,
    fixture_anchor: dict[str, Any] | None = None,
    approval_ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
    budget_bytes: int | None = None,
    max_review_bytes: int = da.DEFAULT_MAX_WIRE_BYTES,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    overlay_tasks_path: Path | None = None,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Start a reviewed offline run: plan -> freeze acceptance contract -> pin evidence anchor."""
    rr.require(rr.identifier(run_id) and len(run_id) <= 70 and rr.identifier(owner), "invalid run_id or owner")
    rr.require(type(approval_ttl_seconds) is int and 60 <= approval_ttl_seconds <= 86400, "invalid approval_ttl_seconds")
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)

    plan = cp.plan_request(
        request,
        root=root,
        catalog_path=catalog_path,
        overlay_tasks_path=overlay_tasks_path,
        decision_log_path=decision_log_path,
        budget_bytes=budget_bytes,
        enforce_pc_root=enforce_pc_root,
        check_quota=False,
    )
    req_sha = hashlib.sha256(request.encode("utf-8")).hexdigest()

    contract: dict[str, Any] | None = None
    pinned_anchor: dict[str, Any] | None = None
    public_manifest: dict[str, Any] | None = None
    if plan.get("ready_for_reservation"):
        cat_task = _load_catalog_task(catalog_path, overlay_tasks_path, plan["task"]["id"])
        contract = ac.build_acceptance_contract(plan, cat_task, revision=0)
        if fixture_anchor is not None:
            pinned_anchor, public_manifest = ac.validate_evidence_anchor(fixture_anchor, contract)

    with rr.ledger(store, write=True) as jobs:
        rr.require(run_id not in jobs, f"duplicate run_id: {run_id}")
        for other in jobs.values():
            if isinstance(other, dict) and other.get("request_sha256") == req_sha and other.get("stage") == "terminal_hold":
                raise ReviewWorkflowError(
                    f"request already reached terminal_hold under run '{other['run_id']}'; "
                    "cannot bypass bounded replan limit by renaming the run"
                )

        job: dict[str, Any] = {
            "version": WORKFLOW_VERSION,
            "run_id": run_id,
            "owner": owner,
            "owner_handoffs": [],
            "original_request": request,
            "request_sha256": req_sha,
            "created_at": ts.isoformat(),
            "approval_expires_at": (ts + timedelta(seconds=approval_ttl_seconds)).isoformat(),
            "revision": 0,
            "replan_count": 0,
            "max_replans": MAX_REPLANS,
            "max_review_bytes": max_review_bytes,
            "active_catalog_path": str(catalog_path.resolve()),
            "active_overlay_path": str(overlay_tasks_path.resolve()) if overlay_tasks_path else None,
            "plan": plan,
            "acceptance_contract": contract,
            "fixture_anchor": pinned_anchor,
            "public_input_manifest": public_manifest,
            "review_bundle": None,
            "exported_at": None,
            "reviews": [],
            "seen_receipts": [],
            "prior_revisions": [],
            "rework_record": [],
            "last_evaluation": None,
            "candidate": None,
            "acceptance": None,
            "history": [],
        }
        if not plan.get("ready_for_reservation"):
            _record_event(job, "deterministic_refusal", ts, plan.get("next_authorised_action", "refused"))
            jobs[run_id] = job
            return _public_view(job, extra={"deterministic_refusal": plan.get("next_authorised_action")})

        # Domain-verified tasks MUST have a controller-pinned evidence anchor BEFORE Decision 2 review or worker assignment!
        if contract is not None and contract["automated_complete_possible"] and pinned_anchor is None:
            _record_event(
                job, "awaiting_evidence", ts,
                f"missing controller-pinned evidence anchor for verifier={contract['verifier_id']}",
            )
            _add_rework_note(
                job, ts, kind="missing_evidence_anchor",
                reason=f"Domain verifier {contract['verifier_id']!r} requires pinned public/restricted evidence before review or worker assignment.",
                source="intake_contract",
                next_action="supply --fixture-anchor JSON and start a fresh run",
            )
            jobs[run_id] = job
            return _public_view(job, extra={"fixture_anchored": False})

        bundle = da.build_review_packet(plan, run_id=run_id, revision=0, max_bytes=max_review_bytes)
        job["review_bundle"] = bundle.to_dict()
        job["exported_at"] = ts.isoformat()
        _record_event(job, "pending_review", ts, f"exported review rev=0 bytes={bundle.wire_bytes}")
        jobs[run_id] = job
        return _public_view(job, extra={
            "review_correlation": bundle.to_dict()["correlation"],
            "wire_bytes": bundle.wire_bytes,
            "fixture_anchored": pinned_anchor is not None,
        })


def export_review(
    store_path: Path,
    run_id: str,
    *,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only export of Decision 2 wire packet after verifying integrity and contract."""
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)
    with rr.ledger(store, write=False) as jobs:
        rr.require(run_id in jobs, f"unknown run_id: {run_id}")
        job = jobs[run_id]
        rr.require(job["stage"] == "pending_review", f"run {run_id} is in stage {job['stage']!r}, not pending_review")
        ok, issues, _ = _verify_stored_integrity(
            job, root=root, catalog_path=catalog_path, decision_log_path=decision_log_path,
            enforce_pc_root=enforce_pc_root, now=ts,
        )
        rr.require(ok, f"integrity_check_failed_before_export: {issues}")
        return {
            "version": WORKFLOW_VERSION,
            "run_id": run_id,
            "revision": job["revision"],
            "exported_at": job["exported_at"],
            "contract_sha256": job["acceptance_contract"]["contract_sha256"],
            **deepcopy(job["review_bundle"]),
        }


def export_assignment(
    store_path: Path,
    run_id: str,
    *,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Export strictly worker-visible public assignment (ZERO answer keys, hidden paths, or parent history)."""
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)
    with rr.ledger(store, write=False) as jobs:
        rr.require(run_id in jobs, f"unknown run_id: {run_id}")
        job = jobs[run_id]
        rr.require(
            job["stage"] in ("review_aligned", "pending_acceptance", "accepted_offline"),
            f"cannot export worker assignment in stage {job['stage']!r} (mandatory review alignment required)",
        )
        ok, issues, _ = _verify_stored_integrity(
            job, root=root, catalog_path=catalog_path, decision_log_path=decision_log_path,
            enforce_pc_root=enforce_pc_root, now=ts,
        )
        rr.require(ok, f"integrity_check_failed_before_assignment_export: {issues}")
        plan = job["plan"]
        task = plan["task"]
        contract = job["acceptance_contract"]
        frozen_ob, ver_prog, rem_scope = _progress_and_scope(job)

        # Map host-configured absolute input paths to logical names as in decision_adapter.
        host_sources = (plan.get("controller_brief") or {}).get("sources") or {}
        host_abs_map: dict[str, str] = {}
        if isinstance(host_sources, dict):
            for sid, spec in host_sources.items():
                if isinstance(spec, dict) and isinstance(spec.get("path"), str):
                    raw_sp = spec["path"]
                    if Path(raw_sp).is_absolute() or re.match(r"^[A-Za-z]:[/\\]", raw_sp):
                        host_abs_map[raw_sp] = f"<host_source:{sid}>"
        safe_inputs = [host_abs_map.get(item, item) for item in task["scope"]["allowed_inputs"]]

        assignment = {
            "version": WORKFLOW_VERSION,
            "audience": "worker_visible",
            "run_id": run_id,
            "revision": job["revision"],
            "owner": job["owner"],
            "stage": job["stage"],
            "task_id": task["id"],
            "objective": task["objective"],
            "permission": task["permission_ceiling"],
            "worker_packet": plan["worker_packet"],
            "worker_packet_sha256": plan["worker_packet_sha256"],
            "public_definition_of_done": ac.public_contract_view(contract),
            "completion_mode": (
                "automated_domain_verifier_plus_independent_review"
                if contract["automated_complete_possible"]
                else "manual_or_investigation_only"
            ),
            "public_input_manifest": deepcopy(job.get("public_input_manifest")),
            "constraints": {
                "allowed_inputs": safe_inputs,
                "allowed_outputs": list(task["scope"]["allowed_outputs"]),
                "forbidden": list(task["scope"]["forbidden"]),
                "routing": dict(plan["intent"]["routing"]),
                "limits": dict(task["limits"]),
                "stop_conditions": list(task["stop_conditions"]),
                "scope_expansion_path": "Halt and return a typed clarification or bounded replan proposal; never expand scope unilaterally.",
            },
            "verified_progress": ver_prog,
            "remaining_scope": rem_scope,
            "rework_record": deepcopy(job.get("rework_record", [])),
            "next_action": _next_action(job),
            "authority": "proposal_only",
            "published": False,
            "dispatched": False,
            "reserved": False,
        }
        leaks = ac._scan_recursive_restricted(assignment)
        rr.require(not leaks, f"refusing worker assignment export due to private/restricted content: {leaks}")
        return assignment


def controller_audit(
    store_path: Path,
    run_id: str,
    *,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Controller-only audit summary with criterion verdicts, digests, and integrity status."""
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)
    with rr.ledger(store, write=False) as jobs:
        rr.require(run_id in jobs, f"unknown run_id: {run_id}")
        job = jobs[run_id]
        ok, issues, _ = _verify_stored_integrity(
            job, root=root, catalog_path=catalog_path, decision_log_path=decision_log_path,
            enforce_pc_root=enforce_pc_root, now=ts,
        )
        contract = job.get("acceptance_contract")
        cand = job.get("candidate")
        acc = job.get("acceptance")
        ev = job.get("last_evaluation")
        return {
            "version": WORKFLOW_VERSION,
            "audience": "controller_only",
            "run_id": run_id,
            "owner": job["owner"],
            "owner_handoffs": deepcopy(job.get("owner_handoffs", [])),
            "stage": job["stage"],
            "revision": job["revision"],
            "integrity_ok": ok,
            "issues": issues,
            "contract_sha256": contract["contract_sha256"] if isinstance(contract, dict) else None,
            "verifier_id": contract["verifier_id"] if isinstance(contract, dict) else None,
            "coverage_status": contract["coverage_status"] if isinstance(contract, dict) else None,
            "missing_coverage_reasons": list(contract.get("missing_coverage_reasons", [])) if isinstance(contract, dict) else [],
            "review_count": len(job.get("reviews", [])),
            "worker_run_ref": deepcopy(cand.get("worker_run_ref")) if isinstance(cand, dict) else None,
            "review_run_ref": deepcopy(acc.get("review_run_ref")) if isinstance(acc, dict) else None,
            "criterion_verdicts": deepcopy(ev.get("criterion_verdicts", [])) if isinstance(ev, dict) else [],
            "evaluation_summary": deepcopy(ev.get("summary", {})) if isinstance(ev, dict) else {},
            "acceptance_sha256": acc.get("acceptance_sha256") if isinstance(acc, dict) else None,
            "rework_record": deepcopy(job.get("rework_record", [])),
            "trust_limit": TRUST_LIMIT_TEXT,
        }


def handoff_owner(
    store_path: Path,
    run_id: str,
    *,
    current_owner: str,
    new_owner: str,
    reason: str,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Explicit authorised owner handoff preserving frozen contract, progress, and rework record."""
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)
    rr.require(rr.identifier(current_owner) and rr.identifier(new_owner), "invalid owner identifier")
    rr.require(current_owner != new_owner, "new_owner must differ from current_owner")
    rr.require(isinstance(reason, str) and len(reason.strip()) >= 5, "owner handoff requires reason")

    with rr.ledger(store, write=True) as jobs:
        rr.require(run_id in jobs, f"unknown run_id: {run_id}")
        job = jobs[run_id]
        rr.require(job["owner"] == current_owner, "current_owner does not match recorded job owner")
        rr.require(
            job["stage"] in ("pending_review", "conflict_replan_eligible", "review_aligned", "pending_acceptance"),
            f"cannot hand off completed or held run in stage {job['stage']!r}",
        )
        ok, issues, _ = _verify_stored_integrity(
            job, root=root, catalog_path=catalog_path, decision_log_path=decision_log_path,
            enforce_pc_root=enforce_pc_root, now=ts,
        )
        rr.require(ok, f"integrity_check_failed_before_handoff: {issues}")

        job.setdefault("owner_handoffs", []).append({
            "from_owner": current_owner,
            "to_owner": new_owner,
            "at": ts.isoformat(),
            "revision": job["revision"],
            "reason": reason.strip(),
        })
        job["owner"] = new_owner
        _record_event(job, job["stage"], ts, f"owner handoff {current_owner}->{new_owner}: {reason[:80]}", kind="owner_handoff")
        return _public_view(job, extra={"handoff_recorded": True})


def ingest_review(
    store_path: Path,
    run_id: str,
    raw_response: str | bytes | dict[str, Any],
    *,
    owner: str,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    max_response_age_seconds: int = da.DEFAULT_MAX_RESPONSE_AGE_SECONDS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Ingest a correlated Decision 2 response after recomputing review correlation & checking drift."""
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)
    raw_bytes = raw_response.encode("utf-8") if isinstance(raw_response, str) else (
        raw_response if isinstance(raw_response, bytes) else da._packed_ascii(raw_response)
    )
    receipt_sha = hashlib.sha256(raw_bytes).hexdigest()

    with rr.ledger(store, write=True) as jobs:
        rr.require(run_id in jobs, f"unknown run_id: {run_id}")
        job = jobs[run_id]
        rr.require(job["owner"] == owner, "owner mismatch")
        rr.require(job["stage"] == "pending_review", f"cannot ingest review in stage {job['stage']!r}")

        ok, issues, _ = _verify_stored_integrity(
            job, root=root, catalog_path=catalog_path, decision_log_path=decision_log_path,
            enforce_pc_root=enforce_pc_root, now=ts,
        )
        if not ok:
            target_stage = "integrity_failure" if any("tampered" in x or "mutated" in x for x in issues) else "hold"
            _record_event(job, target_stage, ts, f"pre_ingest_check_failed:{issues}")
            _add_rework_note(job, ts, kind="integrity_or_drift", reason=str(issues), source="stored_state", next_action="re-plan from fresh sources")
            return _public_view(job, integrity_ok=False, extra={"verdict": {"outcome": "hold", "reason": f"pre_ingest_failed:{issues}"}})

        if receipt_sha in job["seen_receipts"]:
            _record_event(job, "hold", ts, "replayed_review_receipt")
            _add_rework_note(job, ts, kind="review_replay", reason="replayed_review_receipt", source="decision_review", next_action="obtain fresh correlated Decision 2 review")
            return _public_view(job, integrity_ok=False, extra={"verdict": {"outcome": "hold", "reason": "replayed_review_receipt"}})

        recomputed_corr = da.build_review_packet(
            job["plan"], run_id=run_id, revision=job["revision"], max_bytes=job["max_review_bytes"],
        ).to_dict()["correlation"]
        verdict = da.parse_decision_response(
            raw_bytes,
            expected_correlation=recomputed_corr,
            exported_at=rr.instant(job["exported_at"]),
            now=ts,
            max_age_seconds=max_response_age_seconds,
        )
        job["seen_receipts"].append(receipt_sha)
        try:
            raw_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raw_text = raw_bytes.decode("utf-8", errors="replace")
        job["reviews"].append({
            "revision": job["revision"],
            "exported_at": job["exported_at"],
            "at": ts.isoformat(),
            "max_age_seconds": max_response_age_seconds,
            "receipt_sha256": receipt_sha,
            "raw_response": raw_text,
            "verdict": verdict.to_dict(),
        })

        if verdict.outcome == "aligned":
            _record_event(job, "review_aligned", ts, f"aligned gap={verdict.top_two_gap}")
        elif verdict.outcome == "conflict":
            if job["replan_count"] < job["max_replans"]:
                _record_event(job, "conflict_replan_eligible", ts, f"conflict rev={job['revision']} gap={verdict.top_two_gap}")
                _add_rework_note(job, ts, kind="review_conflict", reason=verdict.reason, source="decision_review", next_action="submit one monotonic catalog_refinement or hold")
            else:
                _record_event(job, "terminal_hold", ts, "conflict_after_replan_budget_exhausted")
                _add_rework_note(job, ts, kind="terminal_conflict", reason=verdict.reason, source="decision_review", next_action="stop: operator clarification required")
        else:
            _record_event(job, "hold", ts, verdict.reason)
            _add_rework_note(job, ts, kind="review_hold", reason=verdict.reason, source="decision_review", next_action="inspect review diagnostics before restarting")

        return _public_view(job, extra={"verdict": verdict.to_dict(), "receipt_sha256": receipt_sha})


def replan_run(
    store_path: Path,
    run_id: str,
    proposal: dict[str, Any],
    *,
    owner: str,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Monotonic bounded replan (MAX 1 per run), preserving task meaning and monotonic acceptance contract."""
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)

    rr.require(isinstance(proposal, dict), "replan proposal must be a dict")
    bad_keys = sorted(set(proposal) & _REPLAN_FORBIDDEN_KEYS)
    rr.require(not bad_keys, f"replan proposal contains forbidden keys: {bad_keys}")
    kind = proposal.get("kind")
    rr.require(kind == "catalog_refinement",
               f"unsupported replan kind {kind!r}: only evidenced catalog_refinement allowed (budget-only cannot resolve semantic conflict)")
    reason = proposal.get("reason")
    rr.require(isinstance(reason, str) and len(reason.strip()) >= 10, "replan requires substantive reason")
    evidence_ref = proposal.get("evidence_ref")

    with rr.ledger(store, write=True) as jobs:
        rr.require(run_id in jobs, f"unknown run_id: {run_id}")
        job = jobs[run_id]
        rr.require(job["owner"] == owner, "owner mismatch")
        if job["replan_count"] >= job["max_replans"]:
            if job["stage"] != "terminal_hold":
                _record_event(job, "terminal_hold", ts, "replan_budget_exhausted")
            raise ReviewWorkflowError("replan budget exhausted (max 1 replan per run)")
        rr.require(job["stage"] == "conflict_replan_eligible",
                   f"replan allowed only from conflict_replan_eligible, got {job['stage']!r}")

        ok, issues, _ = _verify_stored_integrity(
            job, root=root, catalog_path=catalog_path, decision_log_path=decision_log_path,
            enforce_pc_root=enforce_pc_root, now=ts,
        )
        if not ok:
            target_stage = "integrity_failure" if any("tampered" in x or "mutated" in x for x in issues) else "hold"
            _record_event(job, target_stage, ts, f"pre_replan_check_failed:{issues}")
            raise ReviewWorkflowError(f"cannot replan: {issues}")

        prev_plan = job["plan"]
        prev_contract = job["acceptance_contract"]
        eff_root = (root or load_context.ROOT).resolve()
        ev_info = _verify_evidence_ref(evidence_ref, root=eff_root, plan=prev_plan)

        prev_corr = job["review_bundle"]["correlation"]
        new_cat = Path(job["active_catalog_path"])
        new_ov = Path(job["active_overlay_path"]) if job.get("active_overlay_path") else None
        refined_cat = proposal.get("catalog_path")
        refined_ov = proposal.get("overlay_tasks_path")
        rr.require(bool(refined_cat) or bool(refined_ov),
                   "catalog_refinement requires catalog_path or overlay_tasks_path")
        if refined_cat:
            new_cat = Path(refined_cat).resolve()
            rr.require(new_cat.is_file(), "refined catalog_path not found")
        if refined_ov:
            new_ov = Path(refined_ov).resolve()
            rr.require(new_ov.is_file(), "refined overlay_tasks_path not found")

        new_plan = cp.plan_request(
            job["original_request"],
            root=root,
            catalog_path=new_cat,
            overlay_tasks_path=new_ov,
            decision_log_path=decision_log_path,
            budget_bytes=prev_plan["packet_sizing"]["budget_bytes"],
            enforce_pc_root=enforce_pc_root,
            check_quota=False,
        )
        rr.require(new_plan.get("ready_for_reservation") is True,
                   f"replan failed deterministic validation: {new_plan.get('next_authorised_action')}")

        # Strict monotonic & meaning-preserving checks on task:
        pt, nt = prev_plan["task"], new_plan["task"]
        rr.require(nt["id"] == pt["id"], "replan cannot switch to an unrelated task")
        rr.require(nt["title"] == pt["title"], "replan cannot alter task title")
        rr.require(nt["objective"] == pt["objective"], "replan cannot alter task objective/meaning")
        rr.require(nt["board_ticket"] == pt["board_ticket"], "replan cannot alter board_ticket binding")
        rr.require(
            cp._authority_rank(nt["permission_ceiling"]) <= cp._authority_rank(pt["permission_ceiling"]),
            "replan cannot widen permission ceiling",
        )
        rr.require(new_plan["intent"]["routing"] == prev_plan["intent"]["routing"],
                   "replan cannot alter or drop explicit routing constraints")
        pl, nl = pt["limits"], nt["limits"]
        rr.require(
            nl["max_packet_bytes"] <= pl["max_packet_bytes"]
            and nl["max_worker_seconds"] <= pl["max_worker_seconds"]
            and nl["max_repairs"] <= pl["max_repairs"]
            and cp._authority_rank(nl["permission"]) <= cp._authority_rank(pl["permission"]),
            "replan cannot loosen task execution limits",
        )
        rr.require(bool(nt["scope"]["allowed_inputs"]) and set(nt["scope"]["allowed_inputs"]) <= set(pt["scope"]["allowed_inputs"]),
                   "replan cannot broaden allowed_inputs")
        rr.require(_monotonic_outputs_ok(pt["scope"]["allowed_outputs"], nt["scope"]["allowed_outputs"]),
                   "replan cannot broaden or free-text-edit allowed_outputs (must be unchanged or exact non-empty subset)")
        rr.require(set(pt["scope"]["forbidden"]) <= set(nt["scope"]["forbidden"]),
                   "replan cannot loosen or remove forbidden items")
        rr.require(set(pt["acceptance"]) <= set(nt["acceptance"]),
                   "replan cannot weaken or drop acceptance criteria")
        rr.require(set(pt["stop_conditions"]) <= set(nt["stop_conditions"]),
                   "replan cannot weaken or drop stop conditions")
        rr.require(set(pt["dependencies"]) <= set(nt["dependencies"]),
                   "replan cannot drop task dependencies")

        # Preserve every step exactly in meaning (title/role/order/ids), allowing only monotonic tightening!
        new_steps_by_id = {s["id"]: s for s in new_plan["steps"]}
        prev_step_ids = {ps["id"] for ps in prev_plan["steps"]}
        rr.require(set(new_steps_by_id) == prev_step_ids,
                   "replan cannot drop required steps or inject unreviewed new steps")
        for ps in prev_plan["steps"]:
            ns = new_steps_by_id[ps["id"]]
            rr.require(ns["order"] == ps["order"], f"replan changed order on step {ps['id']}")
            rr.require(ns["title"] == ps["title"], f"replan cannot edit step title/meaning on step {ps['id']}")
            rr.require(ns["role"] == ps["role"], f"replan changed role on step {ps['id']}")
            rr.require(
                cp._authority_rank(ns["authority"]) <= cp._authority_rank(ps["authority"]),
                f"replan widened authority on step {ps['id']}",
            )
            rr.require(bool(ns["allowed_inputs"]) and set(ns["allowed_inputs"]) <= set(ps["allowed_inputs"]),
                       f"replan broadened allowed_inputs on step {ps['id']}")
            rr.require(_monotonic_outputs_ok(ps["allowed_outputs"], ns["allowed_outputs"]),
                       f"replan broadened or edited allowed_outputs on step {ps['id']}")
            rr.require(set(ps["acceptance"]) <= set(ns["acceptance"]),
                       f"replan weakened acceptance on step {ps['id']}")
            rr.require(set(ps["stop_conditions"]) <= set(ns["stop_conditions"]),
                       f"replan weakened stop_conditions on step {ps['id']}")
            rr.require(set(ps["depends_on"]) <= set(ns["depends_on"]),
                       f"replan weakened dependencies on step {ps['id']}")
            if ps["requires_human"]:
                rr.require(ns["requires_human"] is True,
                           f"replan weakened human gate on step {ps['id']}")

        next_rev = job["revision"] + 1
        new_cat_task = _load_catalog_task(new_cat, new_ov, nt["id"])
        new_contract = ac.build_acceptance_contract(new_plan, new_cat_task, revision=next_rev)
        ac.verify_monotonic_contract(prev_contract, new_contract)
        if job.get("fixture_anchor") is not None:
            ac.validate_evidence_anchor(job["fixture_anchor"], new_contract)

        new_bundle = da.build_review_packet(
            new_plan, run_id=run_id, revision=next_rev, max_bytes=job["max_review_bytes"],
        )
        substantive_change = (
            set(nt["scope"]["allowed_outputs"]) != set(pt["scope"]["allowed_outputs"])
            or set(nt["scope"]["allowed_inputs"]) != set(pt["scope"]["allowed_inputs"])
            or set(nt["scope"]["forbidden"]) != set(pt["scope"]["forbidden"])
            or set(nt["acceptance"]) != set(pt["acceptance"])
            or set(nt["stop_conditions"]) != set(pt["stop_conditions"])
            or set(nt["dependencies"]) != set(pt["dependencies"])
            or new_plan["steps"] != prev_plan["steps"]
        )
        rr.require(
            substantive_change and new_bundle.correlation.review_packet_sha256 != prev_corr["review_packet_sha256"],
            "replan rejected: identical or cosmetic-only change",
        )

        job["prior_revisions"].append({
            "revision": job["revision"],
            "exported_at": job["exported_at"],
            "context_fingerprint": prev_plan["context_fingerprint"],
            "contract_sha256": prev_contract["contract_sha256"],
            "review_packet_sha256": prev_corr["review_packet_sha256"],
            "review_bundle": deepcopy(job["review_bundle"]),
            "evidence_ref": ev_info["evidence_ref"],
            "evidence_kind": ev_info["kind"],
            "evidence_sha256": ev_info["evidence_sha256"],
            "proposal": deepcopy(proposal),
        })
        job["revision"] = next_rev
        job["replan_count"] += 1
        job["active_catalog_path"] = str(new_cat)
        job["active_overlay_path"] = str(new_ov) if new_ov else None
        job["plan"] = new_plan
        job["acceptance_contract"] = new_contract
        job["review_bundle"] = new_bundle.to_dict()
        job["exported_at"] = ts.isoformat()
        _record_event(job, "pending_review", ts, f"monotonic replan rev={next_rev}: {reason[:80]}")
        _add_rework_note(
            job, ts, kind="monotonic_replan", reason=reason, source=ev_info["evidence_ref"],
            next_action="export-review and ingest fresh rev-1 Decision 2 response",
        )
        return _public_view(job, extra={
            "review_correlation": new_bundle.to_dict()["correlation"],
            "wire_bytes": new_bundle.wire_bytes,
            "replan_reason": reason,
            "evidence_sha256": ev_info["evidence_sha256"],
        })


def submit_candidate(
    store_path: Path,
    run_id: str,
    submission: dict[str, Any],
    *,
    owner: str,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate domain candidate JSON against frozen acceptance contract & pinned evidence anchor."""
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)

    rr.require(isinstance(submission, dict), "submission must be a dict")
    rr.require(
        not (set(submission) & {
            "fixture_dir", "input_file", "input_sha256", "expected_output_file", "expected_output_sha256",
            "public_input_file", "restricted_expected_file", "acceptance_contract",
        }),
        "candidate submission cannot specify or override controller-pinned evidence or contract",
    )
    author = submission.get("author")
    rr.require(isinstance(author, str) and rr.identifier(author), "invalid author")
    author_aliases = submission.get("author_aliases") or []
    rr.require(isinstance(author_aliases, list) and all(isinstance(a, str) and a.strip() for a in author_aliases),
               "invalid author_aliases")
    cand_rel = submission.get("candidate_file")
    rr.require(isinstance(cand_rel, str) and bool(cand_rel.strip()), "candidate_file required")

    with rr.ledger(store, write=True) as jobs:
        rr.require(run_id in jobs, f"unknown run_id: {run_id}")
        job = jobs[run_id]
        rr.require(job["owner"] == owner, "owner mismatch")
        rr.require(job["stage"] == "review_aligned",
                   f"candidate submission requires review_aligned, got {job['stage']!r}")

        routing_pin = job["plan"]["intent"]["routing"]
        wref = _validate_run_ref(submission.get("worker_run_ref"), label="worker_run_ref", routing_pin=routing_pin)
        for other_id, other in jobs.items():
            if other_id == run_id or not isinstance(other, dict):
                continue
            oc = other.get("candidate")
            if isinstance(oc, dict) and isinstance(oc.get("worker_run_ref"), dict):
                rr.require(
                    oc["worker_run_ref"].get("run_id") != wref["run_id"],
                    f"worker_run_ref.run_id {wref['run_id']!r} already consumed by run {other_id!r}",
                )

        ok, issues, _ = _verify_stored_integrity(
            job, root=root, catalog_path=catalog_path, decision_log_path=decision_log_path,
            enforce_pc_root=enforce_pc_root, now=ts,
        )
        if not ok:
            target_stage = "integrity_failure" if any("tampered" in x or "mutated" in x for x in issues) else "hold"
            _record_event(job, target_stage, ts, f"pre_candidate_check_failed:{issues}")
            return _public_view(job, integrity_ok=False, extra={"error": f"pre_candidate_failed:{issues}"})

        contract = job["acceptance_contract"]
        if contract["coverage_status"] != "complete" or not contract["automated_complete_possible"]:
            _record_event(job, "pending_manual_proof", ts, f"contract_coverage={contract['coverage_status']}")
            _add_rework_note(
                job, ts, kind="uncovered_or_manual_contract",
                reason=f"coverage={contract['coverage_status']}: {contract['missing_coverage_reasons']}",
                source="acceptance_contract", next_action="supply trusted verifier or external human proof",
            )
            return _public_view(job, extra={
                "check": {"status": "incomplete_coverage", "missing_coverage_reasons": contract["missing_coverage_reasons"]},
            })

        anchor = job.get("fixture_anchor")
        rr.require(isinstance(anchor, dict),
                   "cannot submit candidate: no controller-pinned task evidence anchored at start_run")

        cand_path = _safe_fixture_child(Path(anchor["fixture_dir"]), cand_rel)
        ev_ok, ev_info = ac.evaluate_candidate(contract, anchor, cand_path, is_acceptance=False)
        job["last_evaluation"] = ev_info

        if not ev_ok:
            if ev_info.get("status") == "pending_manual":
                _record_event(job, "pending_manual_proof", ts, ev_info.get("reason", "pending_manual")[:100])
                _add_rework_note(job, ts, kind="pending_manual", reason=ev_info.get("reason", "manual proof needed"), source=cand_rel, next_action="complete external visual/manual verification")
            else:
                _record_event(job, "candidate_failed", ts, ev_info.get("reason", "failed")[:100])
                _add_rework_note(job, ts, kind="candidate_failed", reason=ev_info.get("reason", "failed"), source=cand_rel, next_action="fix failed criteria and restart")
            return _public_view(job, extra={"check": ev_info})

        latest_review = job["reviews"][-1]
        job["candidate"] = {
            "author": author,
            "author_aliases": list(author_aliases),
            "worker_run_ref": wref,
            "verifier_id": contract["verifier_id"],
            "verifier_version": contract["verifier_version"],
            "contract_sha256": contract["contract_sha256"],
            "task_id": anchor["task_id"],
            "candidate_file": cand_rel,
            "candidate_sha256": ev_info["candidate_sha256"],
            "evaluation_sha256": ev_info["evaluation_sha256"],
            "revision": job["revision"],
            "plan_fingerprint": job["plan"]["context_fingerprint"],
            "review_receipt_sha256": latest_review["receipt_sha256"],
            "submitted_at": ts.isoformat(),
        }
        _record_event(job, "pending_acceptance", ts, f"domain candidate verified verifier={contract['verifier_id']} sha={ev_info['candidate_sha256'][:12]}")
        return _public_view(job, extra={"candidate": deepcopy(job["candidate"]), "check": ev_info})


def accept_candidate(
    store_path: Path,
    run_id: str,
    review_record: dict[str, Any],
    *,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Separate independent acceptance: requires distinct review_run_ref + reviewer + blind reread (if required)."""
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)

    rr.require(isinstance(review_record, dict), "review_record must be a dict")
    reviewer = review_record.get("reviewer")
    rr.require(isinstance(reviewer, str) and rr.identifier(reviewer), "invalid reviewer")
    reviewer_aliases = review_record.get("reviewer_aliases") or []
    rr.require(isinstance(reviewer_aliases, list) and all(isinstance(a, str) and a.strip() for a in reviewer_aliases),
               "invalid reviewer_aliases")
    verdict = review_record.get("verdict")
    reason = review_record.get("reason")
    rr.require(verdict in ("accept", "reject"), "verdict must be 'accept' or 'reject'")
    rr.require(isinstance(reason, str) and bool(reason.strip()), "acceptance requires non-empty reason")

    with rr.ledger(store, write=True) as jobs:
        rr.require(run_id in jobs, f"unknown run_id: {run_id}")
        job = jobs[run_id]
        rr.require(job["stage"] == "pending_acceptance",
                   f"acceptance requires pending_acceptance, got {job['stage']!r}")

        cand = job["candidate"]
        anchor = job["fixture_anchor"]
        contract = job["acceptance_contract"]
        rr.require(isinstance(cand, dict) and isinstance(anchor, dict) and isinstance(contract, dict),
                   "missing candidate, fixture_anchor, or acceptance_contract")

        # 1. Require host-supplied review_run_ref distinct from worker_run_ref and matching simulation mode!
        routing_pin = job["plan"]["intent"]["routing"]
        rref = _validate_run_ref(review_record.get("review_run_ref"), label="review_run_ref", routing_pin=routing_pin)
        wref = cand["worker_run_ref"]
        rr.require(
            rref["session_id"] != wref["session_id"] and rref["run_id"] != wref["run_id"],
            f"independent review rejected: review_run_ref session/run ({rref['session_id']}/{rref['run_id']}) "
            f"reuses worker_run_ref ({wref['session_id']}/{wref['run_id']})",
        )
        rr.require(
            rref["simulation"] == wref["simulation"],
            f"mixed simulation mode rejected: worker_run_ref.simulation={wref['simulation']} != review_run_ref.simulation={rref['simulation']}",
        )
        for other_id, other in jobs.items():
            if other_id == run_id or not isinstance(other, dict):
                continue
            oa = other.get("acceptance")
            if isinstance(oa, dict) and isinstance(oa.get("review_run_ref"), dict):
                rr.require(
                    oa["review_run_ref"].get("run_id") != rref["run_id"],
                    f"review_run_ref.run_id {rref['run_id']!r} already consumed by run {other_id!r}",
                )

        # 2. Reject same-author self-review AND overlapping reviewer/author aliases!
        author_ids = {_norm_identity(cand["author"]), *(_norm_identity(a) for a in cand.get("author_aliases", []))}
        reviewer_ids = {_norm_identity(reviewer), *(_norm_identity(a) for a in reviewer_aliases)}
        rr.require(not (author_ids & reviewer_ids),
                   f"self-review rejected: reviewer '{reviewer}' overlaps author '{cand['author']}' or aliases")

        # 3. Enforce exact cross-run, revision, plan, contract, review-receipt, and candidate hash bindings!
        rr.require(review_record.get("bound_run_id") == run_id, "cross-run acceptance receipt rejected")
        rr.require(review_record.get("bound_revision") == job["revision"], "stale revision acceptance receipt rejected")
        rr.require(review_record.get("bound_plan_fingerprint") == job["plan"]["context_fingerprint"],
                   "plan fingerprint mismatch in acceptance receipt")
        rr.require(review_record.get("bound_contract_sha256") == contract["contract_sha256"],
                   "acceptance contract digest mismatch in acceptance receipt")
        rr.require(review_record.get("bound_review_receipt_sha256") == cand["review_receipt_sha256"],
                   "decision review receipt mismatch in acceptance receipt")
        rr.require(review_record.get("bound_candidate_sha256") == cand["candidate_sha256"],
                   "candidate sha256 mismatch in acceptance receipt")

        # 4. Re-verify approval expiry, plan drift, contract drift, review bundle, history, receipts, and anchor!
        ok, issues, _ = _verify_stored_integrity(
            job, root=root, catalog_path=catalog_path, decision_log_path=decision_log_path,
            enforce_pc_root=enforce_pc_root, now=ts,
        )
        if not ok:
            target_stage = "integrity_failure" if any("tampered" in x or "mutated" in x for x in issues) else "hold"
            _record_event(job, target_stage, ts, f"pre_accept_check_failed:{issues}")
            return _public_view(job, integrity_ok=False, extra={"error": f"pre_accept_failed:{issues}"})

        # 5. Independently recompute FULL domain evaluation (including blind reread when required!).
        cand_path = _safe_fixture_child(Path(anchor["fixture_dir"]), cand["candidate_file"])
        br_rel = review_record.get("blind_reread_file")
        if isinstance(br_rel, str) and br_rel.strip():
            rr.require(br_rel != cand["candidate_file"], "blind_reread_file cannot reuse candidate_file")
            br_path = _safe_fixture_child(Path(anchor["fixture_dir"]), br_rel)
        else:
            br_path = None

        actual_cand_sha = _sha256_file(cand_path)
        if actual_cand_sha != cand["candidate_sha256"]:
            _record_event(job, "integrity_failure", ts, "candidate_mutated_before_acceptance")
            return _public_view(job, integrity_ok=False, extra={"integrity_failure": {"reason": "candidate_mutated"}})

        if verdict == "reject":
            job["acceptance"] = {
                "reviewer": reviewer, "reviewer_aliases": list(reviewer_aliases),
                "review_run_ref": rref,
                "verdict": "reject", "reason": reason, "at": ts.isoformat(),
                "published": False, "dispatched": False, "reserved": False,
            }
            _record_event(job, "rejected_offline", ts, reason[:80])
            _add_rework_note(job, ts, kind="independent_rejection", reason=reason, source=reviewer, next_action="address reviewer findings and restart")
            return _public_view(job, extra={"acceptance": deepcopy(job["acceptance"])})

        ev_ok, recomputed = ac.evaluate_candidate(
            contract, anchor, cand_path, blind_reread_path=br_path, is_acceptance=True,
        )
        job["last_evaluation"] = recomputed
        if not ev_ok:
            if recomputed.get("status") == "pending_manual":
                _record_event(job, "pending_manual_proof", ts, recomputed.get("reason", "pending_manual")[:100])
                _add_rework_note(job, ts, kind="pending_manual", reason=recomputed.get("reason", "manual proof needed"), source=reviewer, next_action="complete external human/visual review")
            else:
                _record_event(job, "incomplete_proof", ts, recomputed.get("reason", "incomplete_proof")[:100])
                _add_rework_note(job, ts, kind="incomplete_proof", reason=recomputed.get("reason", "incomplete proof"), source=reviewer, next_action="supply missing acceptance proof or independent blind reread")
            return _public_view(job, extra={"check": recomputed})

        acc_payload = {
            "run_id": run_id,
            "revision": job["revision"],
            "task_id": anchor["task_id"],
            "verifier_id": contract["verifier_id"],
            "verifier_version": contract["verifier_version"],
            "contract_sha256": contract["contract_sha256"],
            "author": cand["author"],
            "reviewer": reviewer,
            "reviewer_aliases": list(reviewer_aliases),
            "worker_run_ref": deepcopy(wref),
            "review_run_ref": deepcopy(rref),
            "simulated": bool(wref["simulation"] or rref["simulation"]),
            "verdict": "accept",
            "reason": reason,
            "plan_fingerprint": cand["plan_fingerprint"],
            "review_receipt_sha256": cand["review_receipt_sha256"],
            "candidate_sha256": recomputed["candidate_sha256"],
            "blind_reread_file": br_rel if br_path else None,
            "blind_reread_sha256": recomputed.get("blind_reread_sha256"),
            "evaluation_sha256": recomputed["evaluation_sha256"],
            "at": ts.isoformat(),
            "published": False,
            "dispatched": False,
            "reserved": False,
            "authority": "proposal_only",
        }
        acc_payload["acceptance_sha256"] = digest(acc_payload)
        job["acceptance"] = acc_payload
        _record_event(job, "accepted_offline", ts, f"accepted by {reviewer} sha={acc_payload['acceptance_sha256'][:12]}")
        return _public_view(job, extra={"acceptance": deepcopy(acc_payload), "check": recomputed})


def resume_run(
    store_path: Path,
    run_id: str,
    *,
    root: Path | None = None,
    catalog_path: Path = cp.CATALOG_PATH,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only fresh-process resume verification restoring obligations, progress, owner, and rework record."""
    ts = _utc_now(now)
    store = _check_sandbox_store(store_path)
    with rr.ledger(store, write=False) as jobs:
        rr.require(run_id in jobs, f"unknown run_id: {run_id}")
        job = jobs[run_id]

        integrity_ok, issues, plan_res = _verify_stored_integrity(
            job, root=root, catalog_path=catalog_path, decision_log_path=decision_log_path,
            enforce_pc_root=enforce_pc_root, now=ts,
        )
        resumable = integrity_ok and job["stage"] in (
            "pending_review", "conflict_replan_eligible", "review_aligned", "pending_acceptance", "accepted_offline",
        )
        return _public_view(
            job,
            integrity_ok=integrity_ok,
            extra={
                "resumable": resumable,
                "integrity_ok": integrity_ok,
                "issues": issues,
                "plan_resume": plan_res,
                "history_len": len(job["history"]) if isinstance(job.get("history"), list) else 0,
            },
        )


def cli(argv: list[str] | None = None) -> int:
    parser = rr.RouterParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "action",
        choices=(
            "start", "export-review", "export-assignment", "ingest-review",
            "replan", "submit-candidate", "accept", "resume", "handoff-owner", "audit",
        ),
    )
    parser.add_argument("run_id")
    parser.add_argument("payload", nargs="?", help="request string for start, or JSON file path for ingest/replan/submit/accept")
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--owner", default="controller")
    parser.add_argument("--new-owner", help="target owner for handoff-owner")
    parser.add_argument("--reason", help="explicit handoff reason for handoff-owner")
    parser.add_argument("--fixture-anchor", type=Path, help="controller-pinned task evidence anchor JSON for start")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--catalog", type=Path, default=cp.CATALOG_PATH)
    parser.add_argument("--overlay-tasks", type=Path)
    parser.add_argument("--decision-log", type=Path)
    parser.add_argument("--budget", type=int)
    parser.add_argument("--ttl-seconds", type=int, default=DEFAULT_APPROVAL_TTL_SECONDS)
    parser.add_argument("--allow-alt-root", action="store_true")
    args = parser.parse_args(argv)
    try:
        common = dict(
            root=args.root, catalog_path=args.catalog, decision_log_path=args.decision_log,
            enforce_pc_root=not args.allow_alt_root,
        )
        if args.action == "start":
            rr.require(bool(args.payload), "start requires one-line request string")
            anchor = cp._strict_json_loads(args.fixture_anchor.read_bytes()) if args.fixture_anchor else None
            out = start_run(
                args.store, args.run_id, args.payload, owner=args.owner,
                fixture_anchor=anchor, approval_ttl_seconds=args.ttl_seconds,
                budget_bytes=args.budget, overlay_tasks_path=args.overlay_tasks, **common,
            )
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0 if out["stage"] == "pending_review" else 2
        if args.action == "export-review":
            out = export_review(args.store, args.run_id, **common)
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0
        if args.action == "export-assignment":
            out = export_assignment(args.store, args.run_id, **common)
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0
        if args.action == "audit":
            out = controller_audit(args.store, args.run_id, **common)
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0 if out["integrity_ok"] else 2
        if args.action == "handoff-owner":
            rr.require(bool(args.new_owner) and bool(args.reason), "handoff-owner requires --new-owner and --reason")
            out = handoff_owner(
                args.store, args.run_id, current_owner=args.owner,
                new_owner=args.new_owner, reason=args.reason, **common,
            )
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0
        if args.action == "ingest-review":
            rr.require(bool(args.payload), "ingest-review requires response JSON file path")
            raw = Path(args.payload).read_bytes()
            out = ingest_review(args.store, args.run_id, raw, owner=args.owner, **common)
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0 if out["stage"] == "review_aligned" else 2
        if args.action == "replan":
            rr.require(bool(args.payload), "replan requires proposal JSON file path")
            prop = cp._strict_json_loads(Path(args.payload).read_bytes())
            out = replan_run(args.store, args.run_id, prop, owner=args.owner, **common)
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0 if out["stage"] == "pending_review" else 2
        if args.action == "submit-candidate":
            rr.require(bool(args.payload), "submit-candidate requires submission JSON file path")
            sub = cp._strict_json_loads(Path(args.payload).read_bytes())
            out = submit_candidate(args.store, args.run_id, sub, owner=args.owner, **common)
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0 if out["stage"] == "pending_acceptance" else 2
        if args.action == "accept":
            rr.require(bool(args.payload), "accept requires acceptance JSON file path")
            rec = cp._strict_json_loads(Path(args.payload).read_bytes())
            out = accept_candidate(args.store, args.run_id, rec, **common)
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0 if out["stage"] == "accepted_offline" else 2
        out = resume_run(args.store, args.run_id, **common)
        print(json.dumps(out, indent=2, ensure_ascii=True))
        return 0 if out["resumable"] else 2
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        print(json.dumps({
            "version": WORKFLOW_VERSION, "status": "error",
            "reason": str(exc) if isinstance(exc, rr.RouterError) else "invalid input or unreadable state",
        }))
        return 1


if __name__ == "__main__":
    sys.exit(cli())
