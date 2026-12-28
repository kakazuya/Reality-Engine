"""Supervised preview host CLI (T-253): read-only status + intake, no launch authority.

Usage:
  python -I -B reality_engine/scripts/supervised.py            # same as: status
  python -I -B reality_engine/scripts/supervised.py status
  python -I -B reality_engine/scripts/supervised.py intake "verbatim one-line task"
  python -I -B reality_engine/scripts/supervised.py intake -   # task from UTF-8 stdin

Both commands fail closed unless run from the canonical outer checkout with a
valid load_context.handoff(). Neither command mutates state, reserves quota,
spends, calls tools/network, or writes live stores. Intake only previews:
it runs context_planner.plan_request + acceptance_contracts.build_acceptance_contract
over the validated catalogue and reports scope, rules/decisions, prerequisites,
required proof, routing constraints, and whether trusted domain verification is
available or manual/external proof is required. It never grants launch authority,
approval, or a claim. Actual supervised start/resume already exists via:
  python -I -B reality_engine/scripts/workflow.py review start <RUN_ID> "<request>" --store D:/RealityEngine/controller/supervised/jobs.json
  python -I -B reality_engine/scripts/workflow.py review resume <RUN_ID> --store D:/RealityEngine/controller/supervised/jobs.json

Exit codes: 0 = status ok / intake preview ready; 2 = intake hold
(rejected/unknown/conflicting/unsafe or not ready); 1 = usage, environment,
catalogue, or routing-policy failure. Every payload is one JSON object with
published/reserved/dispatched false and all permissions false.
"""
from __future__ import annotations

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
from reality_engine.scripts import load_context
from reality_engine.scripts import offline_review as review
from reality_engine.scripts import role_router as rr

SUPERVISED_STORE = Path("D:/RealityEngine/controller/supervised/jobs.json")
MODE_STATUS = "status"
MODE_PREVIEW = "preview"
_NO_PERMISSIONS = {"network": False, "tools": False, "spend": False, "live_writes": False}
_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{4,}"),
    re.compile(r"(?i)\b(api[_-]?key|secret|access[_-]?token|password|passwd)\b\s*[:=]\s*\S+"),
)


class _EnvError(ValueError):
    """Fail-closed environment/catalogue failure with a safe, actionable reason."""


def _safe_text(text: Any, limit: int = 240) -> str:
    """Single-line, secret-redacted, length-capped diagnostic text."""
    out = re.sub(r"\s+", " ", str(text or "")).strip()
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[redacted]", out)
    return out[:limit]


def _base(mode: str, status: str) -> dict[str, Any]:
    return {
        "mode": mode,
        "status": status,
        "authority": "proposal_only",
        "published": False,
        "reserved": False,
        "dispatched": False,
        "permissions": dict(_NO_PERMISSIONS),
    }


def _verify_environment() -> tuple[dict[str, Any], str, str, str]:
    """Handoff (fail closed) + catalogue + routing policy. Returns cfg, fps, handoff text."""
    try:
        handoff_text = load_context.handoff()
    except (OSError, ValueError) as exc:
        raise _EnvError(
            "wrong_root_or_invalid_handoff: run from canonical outer checkout "
            f"{load_context.PC_ROOT} with that directory as working directory"
        ) from exc
    try:
        cfg, catalog_fp = cp.load_catalog(cp.CATALOG_PATH)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise _EnvError("catalog_invalid: fix reality_engine/scripts/context_planner.json") from exc
    try:
        raw = rr.POLICY.read_bytes()
        router_cfg = json.loads(raw.decode("utf-8"), object_pairs_hook=rr.unique)
        rr.require(isinstance(router_cfg, dict), "routing policy must be an object")
        rr.validate(router_cfg)
        router_fp = hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise _EnvError("routing_policy_invalid: fix reality_engine/scripts/role_router.json") from exc
    return cfg, catalog_fp, router_fp, handoff_text


def _read_supervised_jobs(store: Path) -> tuple[list[dict[str, str]], str]:
    """Read (id, stage) pairs only. Direct read: never creates lock/dir/files."""
    if not store.exists():
        marker = store.with_suffix(".lock")
        return [], "malformed" if marker.exists() and marker.stat().st_size else "absent"
    try:
        state = json.loads(store.read_bytes().decode("utf-8"), object_pairs_hook=rr.unique)
    except (OSError, ValueError, UnicodeDecodeError):
        return [], "malformed"
    if (not isinstance(state, dict) or type(state.get("version")) is not int
            or state["version"] != 1 or not isinstance(state.get("jobs"), dict)):
        return [], "malformed"
    jobs: list[dict[str, str]] = []
    for key in sorted(state["jobs"]):
        job = state["jobs"][key]
        run_id = job.get("run_id") if isinstance(job, dict) else None
        if (not rr.identifier(run_id) or run_id != key or not isinstance(job.get("stage"), str)
                or job.get("stage") not in review._VALID_STAGES):
            return [], "malformed"
        jobs.append({"run_id": run_id, "stage": job["stage"]})
    return jobs, "ok"


def status_payload(store: Path | None = None) -> dict[str, Any]:
    store = SUPERVISED_STORE if store is None else store
    cfg, catalog_fp, router_fp, handoff_text = _verify_environment()
    jobs, ledger_state = _read_supervised_jobs(store)
    out = _base(MODE_STATUS, "error" if ledger_state == "malformed" else "ok")
    out.update({
        "catalog_id": cfg.get("catalog_id"),
        "catalog_sha256": catalog_fp,
        "routing_policy": {"valid": True, "sha256": router_fp},
        "handoff": {"valid": True, "sha256": hashlib.sha256(handoff_text.encode("utf-8")).hexdigest()},
        "ledger": {"path": str(store), "state": ledger_state, "jobs": jobs},
        "next_action": "Verify a named run via workflow.py review resume before continuing. "
                       "For a new task use supervised.py intake - and docs/T3_SUPERVISED.md.",
    })
    if ledger_state == "malformed":
        out.update(hold=True, next_action="Stop and reconcile the supervised ledger. Preserve its lock and history.")
    return out


def _hold_payload(
    plan: dict[str, Any],
    catalog_fp: str,
    reason: str,
    next_action: str,
) -> dict[str, Any]:
    out = _base(MODE_PREVIEW, "hold")
    intent = plan.get("intent") if isinstance(plan.get("intent"), dict) else {}
    routing = intent.get("routing") if isinstance(intent.get("routing"), dict) else {}
    match = plan.get("match") if isinstance(plan.get("match"), dict) else {}
    selected = match.get("selected") if isinstance(match.get("selected"), dict) else {}
    out.update({
        "hold": True,
        "plan_status": plan.get("status"),
        "catalog_id": plan.get("catalog_id") or cp.load_catalog(cp.CATALOG_PATH)[0].get("catalog_id"),
        "catalog_sha256": catalog_fp,
        "task_id": selected.get("task_id"),
        "reason": _safe_text(reason),
        "routing_constraints": {
            "provider": routing.get("provider"),
            "model": routing.get("model"),
            "effort": routing.get("effort"),
            "scope": routing.get("scope"),
            "unknown_count": len(routing.get("unknown") or []),
            "conflicts": [_safe_text(c) for c in (routing.get("conflicts") or [])],
        },
        "verification": {"domain_verification_available": False, "manual_proof_required": False},
        "next_action": _safe_text(next_action, limit=400),
    })
    return out


def intake_payload(request: str) -> tuple[dict[str, Any], int]:
    cfg, catalog_fp, _router_fp, _handoff = _verify_environment()
    if any(pattern.search(request) for pattern in _SECRET_PATTERNS):
        return _hold_payload({}, catalog_fp, "Sensitive input withheld.",
                             "Remove credentials before submitting the request."), 2
    try:
        plan = cp.plan_request(request, catalog_path=cp.CATALOG_PATH, check_quota=False)
    except Exception:
        out = _base(MODE_PREVIEW, "error")
        out.update({
            "hold": True,
            "reason": "planning_failed: request could not be planned; rephrase as a permitted offline proposal",
            "next_action": "hold: fix the one-line task wording and retry; no launch authority is granted",
        })
        return out, 1
    if plan.get("status") == "invalid_environment":
        out = _base(MODE_PREVIEW, "error")
        out.update({
            "hold": True,
            "reason": "wrong_root_or_invalid_handoff: switch to the canonical outer checkout",
            "next_action": "stop: run from canonical outer checkout with a valid handoff",
        })
        return out, 1
    if not plan.get("ready_for_reservation"):
        reason = plan.get("blocker_reason") or plan.get("next_authorised_action") or "not ready"
        nxt = plan.get("next_authorised_action") or f"stop ({plan.get('status')}): rephrase as a permitted offline proposal"
        return _hold_payload(plan, catalog_fp, str(reason), str(nxt)), 2
    if plan.get("catalog_sha256") != catalog_fp:
        out = _hold_payload(plan, catalog_fp, "catalog_changed_during_planning",
                            "hold: catalogue changed during planning; retry intake")
        return out, 2
    task = plan.get("task") or {}
    cat_task = next((t for t in cfg["tasks"] if t["id"] == task.get("id")), None)
    if cat_task is None:
        out = _hold_payload(plan, catalog_fp, "catalog_task_missing",
                            "hold: planned task missing from validated catalogue; retry intake")
        return out, 2
    try:
        contract = ac.build_acceptance_contract(plan, cat_task, revision=0)
    except Exception:
        out = _hold_payload(plan, catalog_fp, "contract_unavailable",
                            "hold: acceptance contract unavailable; manual/external proof required")
        out["verification"] = {"domain_verification_available": False, "manual_proof_required": True}
        return out, 2

    domain_available = bool(contract.get("automated_complete_possible"))
    manual_required = not domain_available
    prereq = plan.get("prerequisites") or {}
    brief = plan.get("controller_brief") or {}
    selected = brief.get("selected") or {}
    routing = ((plan.get("intent") or {}).get("routing") or {})
    out = _base(MODE_PREVIEW, "preview_ready")
    out.update({
        "hold": False,
        "plan_status": plan.get("status"),
        "catalog_id": plan.get("catalog_id"),
        "catalog_sha256": catalog_fp,
        "task_id": task.get("id"),
        "task_title": task.get("title"),
        "board_ticket": task.get("board_ticket"),
        "permission_ceiling": task.get("permission_ceiling"),
        "request_sha256": hashlib.sha256(request.encode("utf-8")).hexdigest(),
        "objective": task.get("objective"),
        "scope": task.get("scope"),
        "rules": list(selected.get("rules") or []),
        "decisions": list(selected.get("decisions") or []),
        "experiments": list(selected.get("experiments") or []),
        "independent_review_required": True,
        "context_fingerprint": plan["context_fingerprint"],
        "prerequisites": {
            "blocked_by": list(prereq.get("blocked_by") or []),
            "unresolved": [_safe_text(u.get("reason")) for u in (prereq.get("unresolved") or [])
                           if isinstance(u, dict)],
            "cycles": list(prereq.get("cycles") or []),
            "human_gate_pending": bool(prereq.get("human_gate_pending")),
            "human_gate_step": prereq.get("human_gate_step"),
            "all_clear": bool(prereq.get("all_clear")),
            "task_dependencies": list(task.get("dependencies") or []),
        },
        "required_proof": {
            "verifier_id": contract.get("verifier_id"),
            "coverage_status": contract.get("coverage_status"),
            "automated_complete_possible": domain_available,
            "human_gate_steps": list(contract.get("human_gate_steps") or []),
            "missing_reasons": [_safe_text(r) for r in (contract.get("missing_coverage_reasons") or [])[:5]],
            "acceptance": list(task.get("acceptance") or []),
        },
        "routing_constraints": {
            "provider": routing.get("provider"),
            "model": routing.get("model"),
            "effort": routing.get("effort"),
            "scope": routing.get("scope"),
            "unknown_count": len(routing.get("unknown") or []),
            "conflicts": [_safe_text(c) for c in (routing.get("conflicts") or [])],
            "target_role": brief.get("target_role_for_routing"),
            "verified_roles": list(brief.get("verified_routing_roles") or []),
        },
        "verification": {
            "domain_verification_available": domain_available,
            "manual_proof_required": manual_required,
        },
    })
    if domain_available:
        out["next_action"] = (
            "Preview only, no launch authority. Compare scope against the request. Pin evidence before "
            f'workflow.py review start RUN_ID "request" --fixture-anchor ANCHOR.json --store {SUPERVISED_STORE}. '
            "A live decision requires separate authorisation."
        )
    else:
        out["next_action"] = (
            "Preview only, no launch authority. Use manual/external proof and independent review "
            "as described in docs/T3_SUPERVISED.md. Automated acceptance is disabled."
        )
    return out, 0


def _read_stdin_task() -> str:
    raw = sys.stdin.buffer.read()
    return raw.decode("utf-8")  # strict: caller maps decode errors to a generic error


def _usage_payload(reason: str) -> dict[str, Any]:
    out = _base(MODE_STATUS, "error")
    out.update({
        "reason": _safe_text(reason),
        "usage": [
            "supervised.py [status]",
            'supervised.py intake "one-line task"',
            "supervised.py intake -  # task from UTF-8 stdin",
        ],
        "next_action": "retry with status, or intake plus a single-line task (or - for stdin)",
    })
    return out


def _emit(payload: dict[str, Any], code: int) -> int:
    print(json.dumps(payload, indent=2, ensure_ascii=True))
    return code


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if not args or args == ["status"]:
            status = status_payload()
            return _emit(status, 0 if status["status"] == "ok" else 1)
        if args in (["-h"], ["--help"]):
            out = _base(MODE_STATUS, "ok")
            out["usage"] = _usage_payload("usage")["usage"]
            return _emit(out, 0)
        if args[0] == "intake":
            rest = args[1:]
            if rest == ["-"]:
                try:
                    text = _read_stdin_task()
                except (UnicodeDecodeError, OSError, AttributeError):
                    return _emit(_usage_payload("stdin must be UTF-8 text with one-line task"), 1)
            elif rest:
                text = " ".join(rest)
            else:
                return _emit(_usage_payload("intake requires a one-line task or - for stdin"), 1)
            request = text.strip()
            if not request or "\n" in request or "\r" in request or "\x00" in request:
                return _emit(_usage_payload("expected one non-empty one-line task"), 1)
            payload, code = intake_payload(request)
            return _emit(payload, code)
        return _emit(_usage_payload("unknown command"), 1)
    except _EnvError as exc:
        out = _base(MODE_STATUS, "error")
        out.update({"hold": True, "reason": _safe_text(str(exc)),
                    "next_action": "stop: switch to canonical outer checkout and fix handoff/catalogue/routing policy"})
        return _emit(out, 1)
    except Exception:
        out = _base(MODE_STATUS, "error")
        out.update({"hold": True, "reason": "invalid_input_or_unreadable_state",
                    "next_action": "stop: fix inputs/catalogue/routing policy and retry from canonical outer checkout"})
        return _emit(out, 1)


if __name__ == "__main__":
    sys.exit(main())
