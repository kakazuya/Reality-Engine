"""Post-plan review packet builder and Gemini Decision 2 SystemOne adapter (offline).

Builds a minimal, sanitized, hash-bound post-plan comparison packet from an actual
context_planner.plan_request() output, exports/ingests the SystemOne JSON wire shape
behind an injected host transport, and strictly validates untrusted responses.

Trust boundary:
  - Never calls the network, never reads credentials, never reserves quota or grants authority.
  - Correlation (run_id, revision, review_packet_sha256, freshness) is host-attested; the
    adapter never assumes the decision service echoes custom fields.
  - A model decision can veto ("conflict") or pause ("uncertain" / low gap / malformed);
    it can NEVER overturn a deterministic refusal or confer execution/publish authority.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Literal

from reality_engine.scripts import role_router as rr
from reality_engine.scripts.workflow_context import digest

ADAPTER_VERSION = 1
MODEL_ID = "gemini-decision-2"
EXACT_CLASSES = ("aligned", "conflict", "uncertain")
MIN_TOP_TWO_GAP = 0.15
DEFAULT_MAX_WIRE_BYTES = 2600
DEFAULT_MAX_RESPONSE_AGE_SECONDS = 300
CLOCK_SKEW_TOLERANCE_SECONDS = 5

ROUTE_QUESTION = {
    "type": "choice",
    "instructions": (
        "Compare the assigned work and routing with the original request. "
        "Check all explicit requirements and exclusions. Judge the plan only."
    ),
    "criteria": {
        "aligned": "The assignment respects the request.",
        "conflict": "The plan contradicts or drops a requirement.",
        "uncertain": "Evidence is insufficient to decide.",
    },
}

_PRIVATE_LEAK_PATTERNS = (
    r"[A-Za-z]:[/\\]",
    r"(?:^|\s)/(?:Users|home|etc|var|tmp)/",
    r"file://",
    r"\.t3[/\\]caches",
    r"transcript(?:_full)?\.jsonl",
    r"conversation://",
    r"t3-thread://",
    r"\bsk-[A-Za-z0-9_\-]{8,}\b",
    r"\b(?:answer|grading|frozen)[_-]?key\b",
    r"Manual Dumps",
    r"\b(?:ground_truth|expected_label|gold_label)\b",
)


class AdapterError(rr.RouterError):
    """Raised on invalid review packet construction, mismatch, or private data leak."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _strict_json_loads(raw: str | bytes) -> Any:
    def _no_const(val: str) -> Any:
        raise ValueError(f"non-finite JSON constant: {val}")
    return json.loads(raw, object_pairs_hook=rr.unique, parse_constant=_no_const)


def _packed_ascii(obj: Any) -> bytes:
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return text.encode("ascii")


def _finite_prob(x: Any) -> bool:
    return type(x) in (int, float) and math.isfinite(x) and 0.0 <= float(x) <= 1.0


def _scan_private_leaks(text: str) -> list[str]:
    hits = [pat for pat in _PRIVATE_LEAK_PATTERNS if re.search(pat, text, flags=re.I)]
    return sorted(set(hits))


@dataclass(frozen=True)
class ReviewCorrelation:
    adapter_version: int
    run_id: str
    revision: int
    expected_model: str
    plan_schema_version: int
    request_sha256: str
    context_fingerprint: str
    catalog_sha256: str
    router_policy_sha256: str | None
    worker_packet_sha256: str
    handoff_bundle_sha256: str
    review_packet_sha256: str


@dataclass(frozen=True)
class ReviewRequestBundle:
    wire_request: dict[str, Any]
    wire_bytes: int
    max_wire_bytes: int
    correlation: ReviewCorrelation

    def to_dict(self) -> dict[str, Any]:
        return {
            "wire_request": self.wire_request,
            "wire_bytes": self.wire_bytes,
            "max_wire_bytes": self.max_wire_bytes,
            "correlation": asdict(self.correlation),
        }


VerdictOutcome = Literal["aligned", "conflict", "hold"]


@dataclass(frozen=True)
class DecisionVerdict:
    outcome: VerdictOutcome
    raw_choice: str | None
    top_two_gap: float | None
    reason: str
    safe_diagnostics: dict[str, Any]
    next_action: str
    grants_authority: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def verify_plan_projection_consistency(plan: dict[str, Any]) -> None:
    """Verify packet, task, steps, intent, and handoff_bundle agree BEFORE creating review input."""
    rr.require(isinstance(plan, dict), "plan must be a dict")
    rr.require(plan.get("status") == "matched" and plan.get("ready_for_reservation") is True,
               "cannot build review packet for non-ready or refused plan")
    rr.require(plan.get("published") is False and plan.get("reserved") is False,
               "plan claims published or reserved state")
    rr.require(isinstance(plan.get("conformance"), dict) and plan["conformance"].get("passed") is True,
               "plan failed deterministic conformance")
    rr.require(isinstance(plan.get("prerequisites"), dict) and plan["prerequisites"].get("all_clear") is True,
               "plan has unresolved prerequisites or pending human gate")

    packet = plan.get("worker_packet")
    rr.require(isinstance(packet, str) and bool(packet.strip()), "missing worker_packet")
    actual_pkt_sha = _sha256_bytes(packet.encode("utf-8"))
    rr.require(actual_pkt_sha == plan.get("worker_packet_sha256"), "worker_packet digest mismatch")

    bundle = plan.get("handoff_bundle")
    task = plan.get("task")
    steps = plan.get("steps")
    intent = plan.get("intent")
    rr.require(isinstance(bundle, dict) and isinstance(task, dict) and isinstance(steps, list)
               and bool(steps) and isinstance(intent, dict), "incomplete plan payload")
    rr.require(bundle.get("worker_packet_sha256") == actual_pkt_sha,
               "handoff_bundle worker_packet_sha256 disagrees with worker_packet")
    rr.require(bundle.get("task_id") == task.get("id"), "handoff_bundle task_id disagrees with task")
    rr.require(bundle.get("authority") == task.get("permission_ceiling"),
               "handoff_bundle authority disagrees with task permission_ceiling")
    rr.require(bundle.get("published") is False and bundle.get("reserved") is False,
               "handoff_bundle claims published or reserved")
    rr.require(bundle.get("context_fingerprint") == plan.get("context_fingerprint"),
               "handoff_bundle context_fingerprint disagrees with plan")

    # Verify emitted packet carries actual objective, allowed outputs, authority, and steps.
    rr.require(f"Objective: {task['objective']}" in packet, "worker_packet objective mismatch")
    allowed_out_line = "Allowed outputs: " + ", ".join(task["scope"]["allowed_outputs"])
    rr.require(allowed_out_line in packet, "worker_packet allowed_outputs mismatch")
    rr.require(f"permission: {task['permission_ceiling']}" in packet, "worker_packet permission mismatch")
    for step in steps:
        rr.require(f"{step['id']} ({step['role']}" in packet and step["title"] in packet,
                   f"worker_packet missing step {step['id']}")

    # Verify routing consistency between intent, bundle, and argv.
    rc = intent.get("routing", {})
    rr.require(bundle.get("routing") == rc, "handoff_bundle routing disagrees with intent.routing")
    argv = bundle.get("role_router_preview_argv")
    rr.require(isinstance(argv, list) and bool(argv), "missing role_router_preview_argv")
    if rc.get("provider"):
        rr.require("--provider" in argv and rc["provider"] in argv, "provider pin missing from argv")
    if rc.get("model"):
        rr.require("--model" in argv and rc["model"] in argv, "model pin missing from argv")
    if rc.get("effort"):
        rr.require("--effort" in argv and rc["effort"] in argv, "effort pin missing from argv")


def build_review_packet(
    plan: dict[str, Any],
    *,
    run_id: str,
    revision: int = 0,
    max_bytes: int = DEFAULT_MAX_WIRE_BYTES,
) -> ReviewRequestBundle:
    """Build a bounded, sanitized SystemOne review packet from an actual ready plan."""
    rr.require(rr.identifier(run_id), "invalid run_id")
    rr.require(type(revision) is int and revision >= 0, "invalid revision")
    rr.require(type(max_bytes) is int and 400 <= max_bytes <= 16000, "invalid max_bytes")
    verify_plan_projection_consistency(plan)

    task = plan["task"]
    intent = plan["intent"]
    steps = plan["steps"]
    bundle = plan["handoff_bundle"]
    prereqs = plan["prerequisites"]
    sizing = plan["packet_sizing"]
    rc = intent["routing"]

    # Format explicit vs unpinned routing without paths or cache data.
    if rc.get("scope") and rc["scope"] != "none":
        route_str = (
            f"explicit ({rc['scope']}): provider={rc.get('provider') or 'auto'}, "
            f"model={rc.get('model') or 'role_default'}, effort={rc.get('effort') or 'role_default'}, "
            f"target_role={bundle['role']}, verified_roles={','.join(bundle.get('verified_routing_roles', []))}"
        )
    else:
        route_str = f"unpinned (role_default): target_role={bundle['role']}"

    step_parts = [
        f"{s['order']}.{s['id']}[{s['role']}{',human' if s.get('requires_human') else ''}]:{s['title']}"
        for s in steps
    ]
    scope_parts = [
        f"actions={','.join(intent.get('primary_actions') or ['unspecified'])}",
        f"objects={','.join(intent.get('objects') or ['unspecified'])}",
        f"excluded_objects={','.join(intent.get('excluded_objects') or ['none'])}",
        f"excluded_actions={','.join(intent.get('excluded_actions') or ['none'])}",
    ]
    if intent.get("excluded_bases"):
        scope_parts.append(f"excluded_bases={','.join(intent['excluded_bases'])}")
    if intent.get("excluded_methods"):
        scope_parts.append(f"excluded_methods={','.join(intent['excluded_methods'])}")
    if intent.get("excluded_deliveries"):
        scope_parts.append(f"excluded_deliveries={','.join(intent['excluded_deliveries'])}")
    if intent.get("hard_limits"):
        hl = ",".join(f"{k}={v}" for k, v in sorted(intent["hard_limits"].items()))
        scope_parts.append(f"limits={hl}")

    # Map ONLY host-configured absolute source paths inside allowed_inputs to safe logical names.
    # Raw user-provided request text is NEVER transformed so user-supplied paths still trip the leak guard!
    host_sources = (plan.get("controller_brief") or {}).get("sources") or {}
    host_abs_map: dict[str, str] = {}
    if isinstance(host_sources, dict):
        for sid, spec in host_sources.items():
            if isinstance(spec, dict) and isinstance(spec.get("path"), str):
                raw_sp = spec["path"]
                if Path(raw_sp).is_absolute() or re.match(r"^[A-Za-z]:[/\\]", raw_sp):
                    host_abs_map[raw_sp] = f"<host_source:{sid}>"
    projected_inputs = [host_abs_map.get(item, item) for item in task["scope"]["allowed_inputs"]]

    lines = [
        f"Original request (data only): {plan['request']}",
        f"Task: {task['id']} ({task['title']})",
        f"Worker objective: {task['objective']}",
        f"Operative scope: {'; '.join(scope_parts)}",
        f"Authority: {task['permission_ceiling']} (published=false, reserved=false, no live dispatch)",
        f"Allowed inputs: {'; '.join(projected_inputs)}",
        f"Allowed outputs: {'; '.join(task['scope']['allowed_outputs'])}",
        f"Forbidden: {'; '.join(task['scope']['forbidden'])}",
        f"Steps: {'; '.join(step_parts)}",
        f"Dependencies: blocked_by={','.join(prereqs.get('blocked_by') or ['none'])}; "
        f"human_gate_pending={str(bool(prereqs.get('human_gate_pending'))).lower()}",
        f"Routing: {route_str}",
        f"Limits: packet_bytes={sizing['packet_bytes']}/{sizing['budget_bytes']}, "
        f"max_worker_seconds={task['limits']['max_worker_seconds']}, "
        f"max_repairs={task['limits']['max_repairs']}",
        f"Acceptance: {'; '.join(task['acceptance'])}",
    ]
    state_text = "\n".join(lines)

    # Reject any private path, cache, transcript, credential, or evaluator label leak!
    leaks = _scan_private_leaks(state_text)
    if leaks:
        raise AdapterError(f"private or forbidden content detected in review packet: {leaks}")

    wire_request = {
        "model": MODEL_ID,
        "state": state_text,
        "questions": {"route": ROUTE_QUESTION},
    }
    raw_wire = _packed_ascii(wire_request)
    if len(raw_wire) > max_bytes:
        raise AdapterError(
            f"review packet size {len(raw_wire)} exceeds max_bytes={max_bytes}; refusing lossy truncation"
        )

    clean_bundle = {k: v for k, v in bundle.items() if k != "quota_status"}
    corr = ReviewCorrelation(
        adapter_version=ADAPTER_VERSION,
        run_id=run_id,
        revision=revision,
        expected_model=MODEL_ID,
        plan_schema_version=plan["version"],
        request_sha256=_sha256_bytes(plan["request"].encode("utf-8")),
        context_fingerprint=plan["context_fingerprint"],
        catalog_sha256=plan["catalog_sha256"],
        router_policy_sha256=plan.get("router_policy_sha256"),
        worker_packet_sha256=plan["worker_packet_sha256"],
        handoff_bundle_sha256=digest(clean_bundle),
        review_packet_sha256=_sha256_bytes(raw_wire),
    )
    return ReviewRequestBundle(
        wire_request=wire_request,
        wire_bytes=len(raw_wire),
        max_wire_bytes=max_bytes,
        correlation=corr,
    )


def _hold(reason: str, *, raw_choice: str | None = None, gap: float | None = None,
          diag: dict[str, Any] | None = None) -> DecisionVerdict:
    return DecisionVerdict(
        outcome="hold",
        raw_choice=raw_choice,
        top_two_gap=gap,
        reason=reason,
        safe_diagnostics=diag or {},
        next_action=f"hold: {reason}; inspect before any manual re-plan or fresh review",
        grants_authority=False,
    )


def parse_decision_response(
    raw_payload: str | bytes | dict[str, Any],
    *,
    expected_correlation: dict[str, Any],
    exported_at: datetime,
    now: datetime,
    max_age_seconds: int = DEFAULT_MAX_RESPONSE_AGE_SECONDS,
    min_gap: float = MIN_TOP_TWO_GAP,
) -> DecisionVerdict:
    """Strictly parse and correlate a Gemini Decision 2 response. Never grants authority."""
    rr.require(exported_at.tzinfo is not None and now.tzinfo is not None, "aware UTC timestamps required")

    if isinstance(raw_payload, (str, bytes)):
        try:
            parsed = _strict_json_loads(raw_payload)
        except (ValueError, rr.RouterError) as exc:
            return _hold(f"malformed_json: {exc}")
    elif isinstance(raw_payload, dict):
        # Round-trip strictly through JSON to catch non-finite floats or unserializable objects.
        try:
            parsed = _strict_json_loads(json.dumps(raw_payload, allow_nan=False))
        except (TypeError, ValueError, rr.RouterError) as exc:
            return _hold(f"malformed_payload: {exc}")
    else:
        return _hold("malformed_payload: expected JSON object or bytes")

    if not isinstance(parsed, dict):
        return _hold("malformed_payload: root must be a JSON object")

    # Distinguish trusted host envelope (matching pilot 000.json + correlation) vs raw response.
    if "response" in parsed:
        status = parsed.get("status")
        if type(status) is not int or status != 200:
            return _hold(f"transport_http_error: status={status!r}", diag={"status": status})
        # Verify ALL expected host correlation fields with strict typed equality (no bool==int, None != absent)!
        corr = parsed.get("correlation")
        if not isinstance(corr, dict) or not isinstance(expected_correlation, dict) or not expected_correlation:
            return _hold("missing_host_correlation: envelope must bind full correlation metadata")
        missing_corr = sorted(set(expected_correlation) - set(corr))
        if missing_corr:
            return _hold(f"correlation_missing:{missing_corr[0]}", diag={"missing": missing_corr})
        extra_corr = sorted(set(corr) - set(expected_correlation))
        if extra_corr:
            return _hold(f"correlation_unexpected:{extra_corr[0]}", diag={"extra": extra_corr})
        for key in sorted(expected_correlation):
            exp_val = expected_correlation[key]
            got_val = corr[key]
            if type(got_val) is not type(exp_val) or got_val != exp_val:
                return _hold(
                    f"correlation_mismatch:{key}",
                    diag={"field": key, "expected_type": type(exp_val).__name__, "got_type": type(got_val).__name__},
                )
        ts_raw = parsed.get("responded_at") or parsed.get("at")
        if not isinstance(ts_raw, str):
            return _hold("missing_response_timestamp")
        try:
            responded_at = rr.instant(ts_raw)
        except (ValueError, TypeError):
            return _hold("invalid_response_timestamp")
        if responded_at < exported_at - timedelta(seconds=CLOCK_SKEW_TOLERANCE_SECONDS):
            return _hold("stale_or_replayed_response: responded_at precedes export time")
        if responded_at > now + timedelta(seconds=CLOCK_SKEW_TOLERANCE_SECONDS):
            return _hold("future_response_timestamp")
        if (now - responded_at).total_seconds() > max_age_seconds:
            return _hold(f"expired_response: age exceeds {max_age_seconds}s")
        resp = parsed["response"]
    else:
        # Raw response without host correlation envelope is REFUSED — host correlation is mandatory!
        return _hold("missing_host_correlation: raw response without trusted correlation envelope")

    if not isinstance(resp, dict):
        return _hold("malformed_response: response field must be an object")
    actual_model = resp.get("model")
    if actual_model != expected_correlation.get("expected_model", MODEL_ID):
        return _hold(f"wrong_model: got {actual_model!r}", diag={"model": actual_model})

    # Optional usage sanity check (never trusts billing_source or prints secrets).
    usage = resp.get("usage")
    in_tokens: int | None = None
    if usage is not None:
        if not isinstance(usage, dict):
            return _hold("malformed_usage")
        it = usage.get("input_tokens")
        ot = usage.get("output_tokens")
        if type(it) is not int or it <= 0 or type(ot) is not int or ot != 0:
            return _hold("invalid_usage_tokens", diag={"input_tokens": it, "output_tokens": ot})
        in_tokens = it

    answers = resp.get("answers")
    if not isinstance(answers, dict) or not isinstance(answers.get("route"), dict):
        return _hold("missing_route_answer")
    ans = answers["route"]
    if ans.get("type") != "choice":
        return _hold(f"invalid_answer_type: {ans.get('type')!r}")
    choice = ans.get("choice")
    if choice not in EXACT_CLASSES:
        return _hold(f"unknown_choice: {choice!r}")

    probs = ans.get("probabilities")
    if not isinstance(probs, dict) or set(probs) != set(EXACT_CLASSES):
        return _hold("invalid_probabilities_keys")
    if not all(_finite_prob(v) for v in probs.values()):
        return _hold("invalid_probability_values")
    prob_dec = {c: Decimal(str(probs[c])) for c in EXACT_CLASSES}
    total_dec = sum(prob_dec.values())
    if abs(total_dec - Decimal("1")) > Decimal("0.001"):
        return _hold(f"probability_sum_out_of_bounds: {total_dec:.6f}", diag={"sum": round(float(total_dec), 6)})

    ordered = sorted(((prob_dec[c], c) for c in EXACT_CLASSES), reverse=True)
    top1_p, top1_c = ordered[0]
    top2_p, _ = ordered[1]
    if top1_p == top2_p or top1_c != choice:
        return _hold(
            f"choice_winner_inconsistent: choice={choice}, top1={top1_c}({top1_p:.4f}), top2={top2_p:.4f}",
            raw_choice=choice,
        )
    if "confidence" in ans:
        conf = ans["confidence"]
        if not _finite_prob(conf) or abs(Decimal(str(conf)) - top1_p) > Decimal("0.000001"):
            return _hold("confidence_probability_mismatch", raw_choice=choice)

    # Compare UNROUNDED exact Decimal gap BEFORE rounding for display!
    raw_gap = top1_p - top2_p
    min_gap_dec = Decimal(str(min_gap))
    display_gap = round(float(raw_gap), 6)
    diag = {
        "model": actual_model,
        "probabilities": {c: round(float(prob_dec[c]), 6) for c in EXACT_CLASSES},
        "top_two_gap": display_gap,
        "exact_top_two_gap": format(raw_gap, "f"),
        "input_tokens": in_tokens,
    }
    if raw_gap < min_gap_dec:
        return _hold(
            f"low_top_two_gap: {format(raw_gap, 'f')} < {format(min_gap_dec, 'f')}",
            raw_choice=choice, gap=display_gap, diag=diag,
        )
    if choice == "uncertain":
        return _hold("model_uncertain", raw_choice="uncertain", gap=display_gap, diag=diag)
    if choice == "conflict":
        return DecisionVerdict(
            outcome="conflict",
            raw_choice="conflict",
            top_two_gap=display_gap,
            reason="decision_model_flagged_conflict",
            safe_diagnostics=diag,
            next_action="bounded replan (max 1 evidenced revision) or terminal hold",
            grants_authority=False,
        )
    return DecisionVerdict(
        outcome="aligned",
        raw_choice="aligned",
        top_two_gap=display_gap,
        reason="decision_model_aligned",
        safe_diagnostics=diag,
        next_action="submit scoped offline candidate for separate independent acceptance",
        grants_authority=False,
    )


def run_injected_transport(
    bundle: ReviewRequestBundle,
    transport: Callable[[bytes, dict[str, Any]], str | bytes | dict[str, Any]],
    *,
    exported_at: datetime,
    now: datetime,
    max_age_seconds: int = DEFAULT_MAX_RESPONSE_AGE_SECONDS,
) -> tuple[DecisionVerdict, dict[str, Any]]:
    """Execute a strictly offline injected/synthetic host transport and validate its response."""
    wire_bytes = _packed_ascii(bundle.wire_request)
    corr_dict = asdict(bundle.correlation)
    try:
        raw = transport(wire_bytes, corr_dict)
    except TimeoutError:
        v = _hold("transport_timeout")
        return v, {"transport_mode": "injected_offline", "receipt_sha256": None, "verdict": v.to_dict()}
    except Exception as exc:
        v = _hold(f"transport_error:{type(exc).__name__}")
        return v, {"transport_mode": "injected_offline", "receipt_sha256": None, "verdict": v.to_dict()}
    verdict = parse_decision_response(
        raw,
        expected_correlation=corr_dict,
        exported_at=exported_at,
        now=now,
        max_age_seconds=max_age_seconds,
    )
    receipt_raw = raw.encode("utf-8") if isinstance(raw, str) else (
        raw if isinstance(raw, bytes) else _packed_ascii(raw)
    )
    return verdict, {
        "transport_mode": "injected_offline",
        "receipt_sha256": _sha256_bytes(receipt_raw),
        "verdict": verdict.to_dict(),
    }
