"""General, read-only context assembly and dependency-aware offline task planner (v3).

Data flow:
  immutable request + trusted host inputs
    -> root/handoff & boundary check
    -> deterministic typed intent interpretation (with source spans)
    -> optional model-independent advisory seam (cannot clear vetoes or grant authority)
    -> catalogue compatibility filter BEFORE scoring (primary actions, sources, exclusions, qualifiers)
    -> fail-closed board validation & transitive prerequisite resolution
    -> minimal provenance-grounded worker packet (byte-budgeted pre-reservation)
    -> independent plan-vs-request conformance check over actual task/steps/packet/bundle
    -> strict role_router preview validation (when requested) + single fail-closed readiness gate
    -> canonical versioned output (schema v2) and content-recomputing resume check
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
from typing import Any, Callable, Literal, TypedDict

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from reality_engine.scripts import load_context, role_router as rr, task_board
from reality_engine.scripts.workflow_context import digest

CATALOG_PATH = Path(__file__).with_suffix(".json")
CATALOG_VERSION = 1
PLAN_SCHEMA_VERSION = 2
SCHEMA_VERSION = PLAN_SCHEMA_VERSION  # Alias for callers inspecting current output schema version.
AUTHORITY_ORDER = ("read_only", "proposal_only", "offline_candidate")
VerdictStatus = Literal[
    "matched",
    "ambiguous",
    "unknown",
    "blocked",
    "superseded",
    "conflict",
    "budget_exceeded",
    "invalid_environment",
]
QuotaStatus = Literal["unchecked", "available", "unavailable", "error", "timeout", "malformed", "mismatch"]
PinScope = Literal["none", "entire_request", "downstream_only"]
AdviserStatus = Literal["not_used", "accepted", "flagged", "rejected"]

ENFORCED_IN_PROCESS = (
    "Canonical outer root and cwd check before planning when enforce_pc_root is enabled.",
    "Handoff structure validation via load_context.handoff() (rulings, STATE sections, dated journal).",
    "Catalog schema validation (strict unique JSON keys, authority ceiling, DAG cycle check, ID refs).",
    "Forbidden-path and forbidden-content checks on configured sources and emitted worker_packet.",
    "Separation of worker_packet (worker_visible only) from controller_brief (provenance, board, omitted).",
    "Exact UTF-8 byte budget enforcement before quota reservation; blocks and suppresses packet if exceeded.",
    "Order-independent board validation for bound/prerequisite IDs and transitive blocked_by checks.",
    "Typed routing constraint preservation, unknown/excluded pin refusal, and all-stage allowlist checks.",
    "Compatibility-first intent matching (primary actions, mandatory paired sources, exclusions, qualifiers).",
    "Independent post-assembly plan-vs-request conformance check over actual task, steps, packet, and bundle.",
    "Strict versioned role_router.route response validation (target, option keys, freshness, runway, buffer).",
    "Single readiness gate shared across Python API, direct CLI, workflow.py plan, and verify_resume.",
    "Strict canonical schema v2 content-recomputing resume check rejecting missing/tampered/injected fields.",
)

NOT_ENFORCEABLE_BY_PYTHON = (
    "Cannot prove parent chat or prior conversation history was hidden from the calling provider/model.",
    "Cannot isolate provider native tools or shells from the host Windows OS user (no separate accounts/VMs).",
    "Cannot prevent Antigravity workspace hooks from failing open on missing commands, timeouts, or bad output.",
    "Cannot authenticate T3 host-exported receipts or verify provider billing settings beyond local caches.",
    "Cannot certify semantic equivalence or image-only PDF content from text-only packets.",
    "Deterministic conformance checks structural/constraint consistency, not independent model review.",
    "Checksum-based resume cannot detect an internally consistent replacement plan for a different request "
    "without a trusted external commitment even if no local source files changed.",
)

INTEGRITY_LIMIT_TEXT = (
    "Checksum comparison detects drift or tampering relative to fresh local recomputation, not cryptographic "
    "authentication: an internally consistent replacement plan for a different request can pass local "
    "recomputation without a trusted external anchor even if no local source files changed."
)

_STOPWORDS = {
    "a", "an", "the", "to", "for", "of", "in", "on", "at", "by", "with", "from", "and", "or",
    "is", "are", "be", "was", "were", "this", "that", "it", "as", "into", "over", "about",
    "our", "my", "we", "me", "us", "please", "can", "could", "would", "should", "need", "want",
    "one", "new", "using", "via", "also", "just", "only", "do", "does", "did", "all", "any",
    "some", "make", "get", "give", "let", "how", "what", "which", "when", "where", "then",
}

_MATCHED_PLAN_KEYS = frozenset({
    "version", "status", "blocker_reason", "request", "root", "catalog_id", "catalog_sha256",
    "router_policy_sha256", "handoff_sha256", "decision_log_sha256", "decision_log_tail_sha256",
    "unreviewed_recent_decisions", "board_ok", "board_state", "board_sha256", "intent",
    "adviser_status", "adviser_notes", "match", "task", "prerequisites", "steps", "conformance",
    "packet_sizing", "worker_packet", "worker_packet_sha256", "controller_brief",
    "context_fingerprint", "ready_for_reservation", "quota_status", "readiness_note",
    "quota_preview", "handoff_bundle", "next_authorised_action", "published", "reserved",
    "authority", "boundaries",
})
_REQUIRED_CB_KEYS = frozenset({
    "selected", "omitted", "missing_evidence", "board_summary", "sources",
    "asset_fingerprints", "handoff_chars", "target_role_for_routing", "verified_routing_roles",
})
_REQUIRED_BOUNDARY_KEYS = frozenset({
    "enforced_in_process", "not_enforceable_by_python", "worker_packet_checked", "forbidden_hits",
})
_VOLATILE_TOP_KEYS = frozenset({"quota_preview", "quota_status", "readiness_note"})
_TICKET_REF_RE = re.compile(r"\bT-\d+\b")

# Bounded inline exclusion pattern (handles mid-clause "except X against Y", trailing "without X", and phrasal "leave/keep X out [of Y]").
_INLINE_EXCL_RE = re.compile(
    r"(?:,\s*|\s+and\s+|\s+)"
    r"(?:"
    r"\b(?:do\s+not(?:\s+(?:use|include|touch|run|read|modify|pull|send|perform|execute|extract))?"
    r"|don't(?:\s+(?:use|include|touch|run|read|modify|pull|send|perform|execute|extract))?"
    r"|never(?:\s+(?:use|include|touch|run|read|perform))?"
    r"|without(?:\s+(?:running|using|relying\s+on|touching|including|performing|extracting))?"
    r"|except(?:\s+for)?"
    r"|excluding|exclude|avoid|skip|omit|omitting|drop|dropping|refrain\s+from|refraining\s+from|forbid|prohibit)\b"
    r"\s+[^,.;?!]+?(?=(?:\s+(?:against|with|for|from|in|on|into|to|while|when|during)\b|[,.;?!]|$))"
    r"|\b(?:leave|leaving|keep|keeping)\s+[^,.;?!]+?\s+out(?:\s+of\s+[a-z0-9_-]+(?:\s+[a-z0-9_-]+)?)?\b"
    r")",
    flags=re.I,
)
_LEADING_SPLIT_EXCL_RE = re.compile(
    r"^\s*(?:(?:omit|drop|exclude|skip|avoid|do\s+not\s+(?:use|include|perform|run|read)|refrain\s+from)\s+[^,.;?!]+?"
    r"|(?:leave|keep)\s+[^,.;?!]+?\s+out)\s+(?:while|when|during|from)\s+(.+)$",
    flags=re.I,
)
_WHOLE_NEG_RE = re.compile(
    r"^\s*(?:do\s+not|don't|never|without|except|excluding|exclude|avoid|skip|omit|drop|"
    r"refrain\s+from|forbid|prohibit|no\s+[a-z0-9_-]|(?:leave|keep)\b.+\bout\b)",
    flags=re.I,
)
_ROUTING_DIRECTIVE_RE = re.compile(
    r"^\s*(?:please\s+)?(?:(?:only|exclusively|strictly|solely)\s+)?"
    r"(?:use|force|run|execute|route|dispatch|limit(?:\s+(?:execution|work|runs?|this))?|pin|via|with)"
    r"(?:\s+(?:exclusively|strictly|only|solely))?"
    r"(?:\s+(?:on|via|to|with|for))?\b",
    flags=re.I,
)
_ONLY_RESTRICTOR_RE = re.compile(r"\b(?:only|exclusively|strictly|solely)\b", flags=re.I)
_COMPARISON_PREP_RE = re.compile(r"\b(?:against|vs\.?|versus|compared\s+to|compared\s+with|with)\b", flags=re.I)


def _clock() -> datetime:
    return datetime.now(timezone.utc)


class PlannerError(rr.RouterError):
    """Raised on invalid catalog, boundary violation, or unreadable required state."""


class BoundaryReport(TypedDict):
    enforced_in_process: list[str]
    not_enforceable_by_python: list[str]
    worker_packet_checked: bool
    forbidden_hits: list[str]


class SourceRef(TypedDict):
    id: str
    path: str
    kind: str
    audience: str
    exists: bool
    sha256: str | None
    size_bytes: int | None


@dataclass(frozen=True)
class ConstraintSpan:
    field: str
    value: str
    span: str
    clause_index: int
    polarity: Literal["positive", "negative", "historical", "reference"]


@dataclass(frozen=True)
class OmittedItem:
    kind: str
    id: str
    reason: str
    detail: str = ""


@dataclass(frozen=True)
class MatchCandidate:
    task_id: str
    title: str
    status: str
    score: float
    matched_terms: tuple[str, ...]
    board_ticket: str | None
    source: str  # "catalog" | "board_unmapped"
    reason: str = ""


@dataclass(frozen=True)
class InstructionSplit:
    raw: str
    current_clauses: tuple[str, ...]
    task_clauses: tuple[str, ...]
    routing_clauses: tuple[str, ...]
    historical_clauses: tuple[str, ...]
    negated_clauses: tuple[str, ...]


@dataclass(frozen=True)
class RoutingConstraint:
    provider: str | None
    model: str | None
    effort: str | None
    scope: PinScope
    excluded_providers: tuple[str, ...]
    excluded_models: tuple[str, ...]
    excluded_efforts: tuple[str, ...]
    conflicts: tuple[str, ...]
    unknown: tuple[str, ...]
    matched_aliases: tuple[str, ...]

    def active(self) -> bool:
        return any((
            self.provider, self.model, self.effort,
            self.excluded_providers, self.excluded_models, self.excluded_efforts,
            self.conflicts, self.unknown,
        ))

    def cli_args(self) -> list[str]:
        args: list[str] = []
        if self.provider:
            args.extend(["--provider", self.provider])
        elif self.model and self.effort:
            args.append("--auto-provider")
        if self.model:
            args.extend(["--model", self.model])
        if self.effort:
            args.extend(["--effort", self.effort])
        return args


@dataclass(frozen=True)
class ParsedIntent:
    split: InstructionSplit
    primary_actions: tuple[str, ...]
    subordinate_activities: tuple[str, ...]
    operations: tuple[str, ...]
    objects: tuple[str, ...]
    required_primary_sources: tuple[str, ...]
    reference_objects: tuple[str, ...]
    excluded_objects: tuple[str, ...]
    excluded_actions: tuple[str, ...]
    scope_restricted: bool
    qualifiers: tuple[str, ...]
    hard_limits: dict[str, Any]
    paired_hint: bool
    ticket_refs: tuple[str, ...]
    routing: RoutingConstraint
    contradictions: tuple[str, ...]
    escalations: tuple[dict[str, str], ...]
    spans: tuple[ConstraintSpan, ...]
    excluded_bases: tuple[str, ...] = ()
    excluded_methods: tuple[str, ...] = ()
    excluded_deliveries: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanStep:
    id: str
    order: int
    title: str
    role: str
    depends_on: tuple[str, ...]
    allowed_inputs: tuple[str, ...]
    allowed_outputs: tuple[str, ...]
    acceptance: tuple[str, ...]
    stop_conditions: tuple[str, ...]
    requires_human: bool
    authority: str


def _to_json_dict(obj: Any) -> Any:
    return json.loads(json.dumps(asdict(obj)))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str | None:
    try:
        return _sha256_bytes(path.read_bytes()) if path.is_file() else None
    except OSError:
        return None


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


def _stem(tok: str) -> str:
    for suffix in ("ings", "ing", "ations", "ation", "ments", "ment", "ers", "er", "ed", "es", "s"):
        if len(tok) > len(suffix) + 3 and tok.endswith(suffix):
            return tok[: -len(suffix)]
    return tok


def _tokens(text: str) -> set[str]:
    raw = re.findall(r"[a-z0-9_]+", _norm(text))
    return {_stem(t) for t in raw if len(t) >= 2 and t not in _STOPWORDS}


def _phrase_in_text(phrase: str, norm_text: str, text_tokens: set[str]) -> bool:
    p = _norm(phrase)
    if not p:
        return False
    if " " in p or "-" in p or "_" in p or "." in p:
        rx = r"(?<![a-z0-9_])" + re.escape(p).replace(r"\ ", r"\s+") + r"(?![a-z0-9_])"
        if re.search(rx, norm_text):
            return True
        if "-" in p:
            rx2 = r"(?<![a-z0-9_])" + re.escape(p.replace("-", " ")).replace(r"\ ", r"\s+") + r"(?![a-z0-9_])"
            if re.search(rx2, norm_text):
                return True
        return False
    return bool(re.search(rf"(?<![a-z0-9_]){re.escape(p)}(?![a-z0-9_])", norm_text) or _stem(p) in text_tokens)


def _authority_rank(level: str) -> int:
    if level not in AUTHORITY_ORDER:
        raise PlannerError(f"unsupported authority level: {level}")
    return AUTHORITY_ORDER.index(level)


def _check_forbidden_path(raw_path: str, policy: dict[str, Any]) -> str | None:
    norm = raw_path.replace("\\", "/").casefold()
    for pat in policy["forbidden_path_patterns"]:
        if pat.replace("\\", "/").casefold() in norm:
            return pat
    return None


def _scan_forbidden_content(text: str, policy: dict[str, Any]) -> list[str]:
    hits = [
        f"content_pattern:{rx}"
        for rx in policy["forbidden_content_patterns"]
        if re.search(rx, text, flags=re.I)
    ]
    return sorted(set(hits))


def _resolve_path(raw: str, root: Path) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (root / p)


def _strict_json_loads(raw: str | bytes) -> Any:
    def reject_const(val: str) -> Any:
        raise ValueError(f"non-finite JSON constant: {val}")
    return json.loads(raw, object_pairs_hook=rr.unique, parse_constant=reject_const)


def _check_dag(steps: list[dict[str, Any]], allowed_roles: set[str]) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for step in steps:
        sid = step.get("id")
        rr.require(rr.identifier(sid) and sid not in by_id, f"invalid or duplicate step id: {sid}")
        rr.require(step.get("role") in allowed_roles, f"invalid role in step {sid}")
        rr.require(isinstance(step.get("depends_on"), list), f"step {sid} depends_on must be a list")
        by_id[sid] = step
    for sid, step in by_id.items():
        for dep in step["depends_on"]:
            rr.require(dep in by_id, f"step {sid} depends on unknown step {dep}")
    in_deg = {sid: len(set(s["depends_on"])) for sid, s in by_id.items()}
    ready = sorted(sid for sid, d in in_deg.items() if d == 0)
    ordered: list[dict[str, Any]] = []
    while ready:
        cur = ready.pop(0)
        ordered.append(by_id[cur])
        for sid, s in by_id.items():
            if cur in s["depends_on"]:
                in_deg[sid] -= 1
                if in_deg[sid] == 0:
                    ready.append(sid)
        ready.sort()
    rr.require(len(ordered) == len(by_id), "cyclic step dependency")
    return ordered


def validate_catalog(cfg: dict[str, Any]) -> None:
    required = {
        "version", "catalog_id", "reviewed_through_heading", "policy",
        "routing_aliases", "intent_vocabulary",
        "sources", "rules", "decisions", "experiments", "assets", "tasks",
    }
    rr.require(set(cfg) == required, "catalog top-level fields mismatch")
    rr.require(type(cfg["version"]) is int and cfg["version"] == CATALOG_VERSION, "unsupported catalog version")
    rr.require(isinstance(cfg["catalog_id"], str) and rr.identifier(cfg["catalog_id"]), "invalid catalog_id")
    policy = cfg["policy"]
    rr.require(isinstance(policy, dict), "policy must be an object")
    ceiling = policy.get("authority_ceiling")
    _authority_rank(ceiling)
    rr.require(type(policy["default_budget_bytes"]) is int
               and policy["min_budget_bytes"] <= policy["default_budget_bytes"] <= policy["max_budget_bytes"],
               "invalid budget bounds")
    aliases = cfg["routing_aliases"]
    rr.require(isinstance(aliases, dict) and {"providers", "models", "efforts"} <= set(aliases),
               "invalid routing_aliases")
    vocab = cfg["intent_vocabulary"]
    rr.require(isinstance(vocab, dict) and {"operations", "objects", "qualifiers"} <= set(vocab),
               "invalid intent_vocabulary")
    allowed_roles = set(policy["allowed_roles"])
    source_ids = set(cfg["sources"])
    for sid, spec in cfg["sources"].items():
        rr.require(isinstance(spec, dict) and {"path", "kind", "audience"} <= set(spec), f"invalid source {sid}")
        rr.require(spec["audience"] in ("worker_visible", "controller_only", "evaluator_forbidden"),
                   f"invalid audience on source {sid}")
        bad = _check_forbidden_path(spec["path"], policy)
        rr.require(bad is None, f"forbidden source path configured in {sid}: {bad}")
    rule_ids: set[str] = set()
    for r in cfg["rules"]:
        rr.require(r["id"] not in rule_ids, f"duplicate rule id {r['id']}")
        rule_ids.add(r["id"])
        rr.require(r["source"] in source_ids, f"rule {r['id']} references unknown source")
        rr.require(isinstance(r.get("reason"), str) and r["reason"].strip(), f"rule {r['id']} missing reason")
        rr.require(isinstance(r.get("imperative"), str) and r["imperative"].strip(), f"rule {r['id']} missing imperative")
        rr.require(isinstance(r.get("anchor_text"), str) and r["anchor_text"].strip(), f"rule {r['id']} missing anchor")
        rr.require(isinstance(r.get("mandatory"), bool), f"rule {r['id']} mandatory must be bool")
    dec_ids: set[str] = set()
    for d in cfg["decisions"]:
        rr.require(d["id"] not in dec_ids, f"duplicate decision id {d['id']}")
        dec_ids.add(d["id"])
        rr.require(d["status"] in ("active", "superseded", "expired"), f"invalid decision status on {d['id']}")
    asset_ids: set[str] = set()
    for a in cfg["assets"]:
        rr.require(a["id"] not in asset_ids, f"duplicate asset id {a['id']}")
        asset_ids.add(a["id"])
        bad = _check_forbidden_path(a["path"], policy)
        rr.require(bad is None, f"forbidden asset path configured in {a['id']}: {bad}")
    task_ids: set[str] = set()
    for t in cfg["tasks"]:
        tid = t["id"]
        rr.require(rr.identifier(tid) and tid not in task_ids, f"invalid or duplicate task id: {tid}")
        task_ids.add(tid)
        rr.require(t["status"] in ("eligible", "blocked", "superseded", "proposal_only", "completed"),
                   f"invalid status on {tid}")
        rr.require(t["role_hint"] in allowed_roles, f"invalid role_hint on {tid}")
        rr.require(_authority_rank(t["permission_ceiling"]) <= _authority_rank(ceiling),
                   f"task {tid} exceeds authority ceiling")
        rr.require(all(aid in asset_ids for aid in t.get("required_evidence", [])),
                   f"task {tid} references unknown asset in required_evidence")
        rr.require(isinstance(t.get("intent_terms"), list) and bool(t["intent_terms"]),
                   f"task {tid} needs non-empty intent_terms")
        rr.require(isinstance(t.get("steps"), list) and bool(t["steps"]), f"task {tid} needs non-empty steps")
        rr.require(t.get("scope_mode", "any") in ("any", "single", "paired"),
                   f"task {tid} invalid scope_mode")
        _check_dag(t["steps"], allowed_roles)


def load_catalog(path: Path = CATALOG_PATH, overlay_tasks_path: Path | None = None) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    cfg = _strict_json_loads(raw)
    rr.require(isinstance(cfg, dict), "catalog must be a JSON object")
    fp_parts = [_sha256_bytes(raw)]
    if overlay_tasks_path is not None:
        overlay_raw = overlay_tasks_path.read_bytes()
        overlay = _strict_json_loads(overlay_raw)
        rr.require(isinstance(overlay, dict) and isinstance(overlay.get("tasks"), list),
                   "overlay file must contain a JSON object with a 'tasks' list")
        existing = {t["id"] for t in cfg["tasks"]}
        for task in overlay["tasks"]:
            rr.require(isinstance(task, dict) and task.get("id") not in existing,
                       "overlay task missing id or collides with existing task")
            cfg["tasks"].append(task)
            existing.add(task["id"])
        fp_parts.append(_sha256_bytes(overlay_raw))
    validate_catalog(cfg)
    return cfg, digest(fp_parts)


def _load_router_policy(root: Path, cfg: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None, str | None]:
    raw_path = cfg["policy"].get("role_router_policy_path", "reality_engine/scripts/role_router.json")
    p = _resolve_path(raw_path, root)
    if not p.is_file():
        p = rr.POLICY
    try:
        raw = p.read_bytes()
        data = _strict_json_loads(raw)
        rr.validate(data)
        return data, _sha256_bytes(raw), None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return None, None, f"router_policy_unavailable: {exc}"


def validate_root_and_handoff(root: Path, *, enforce_pc_root: bool = True,
                              cwd: Path | None = None) -> tuple[str | None, str | None, str | None]:
    """Validate canonical root and handoff without reading parent chats or transcripts."""
    actual_cwd = (cwd or Path.cwd()).resolve()
    resolved_root = root.resolve()
    if enforce_pc_root:
        expected = load_context.PC_ROOT.resolve()
        if resolved_root != expected or actual_cwd != expected:
            return (
                None,
                None,
                f"wrong_root: expected {expected}, got root={resolved_root} cwd={actual_cwd}",
            )
    try:
        if resolved_root == load_context.ROOT.resolve() and actual_cwd == resolved_root:
            text = load_context.handoff()
        else:
            tasks = resolved_root / "tasks"
            if not (tasks / "RULINGS.md").read_text(encoding="utf-8").strip():
                raise ValueError("Empty RULINGS.md")
            state = (tasks / "STATE.md").read_text(encoding="utf-8")
            sections = re.split(r"^## ", state, flags=re.M)
            if any(line.strip() and not line.startswith("# ") for line in sections[0].splitlines()):
                raise ValueError("Move unsectioned STATE text into Now or Next action")
            current = []
            for name in load_context.WHOLE:
                matches = [s.partition("\n")[2].strip() for s in sections[1:]
                           if s.partition("\n")[0].strip() == name]
                if len(matches) != 1 or not matches[0]:
                    raise ValueError(f"Expected one non-empty STATE section named {name}")
                current.append(f"## {name}\n{matches[0]}")
            journal = (tasks / "JOURNAL.md").read_text(encoding="utf-8")
            entries = re.split(r"^## ", journal, maxsplit=2, flags=re.M)
            if len(entries) < 2 or not re.match(r"\d{4}-\d{2}-\d{2}\b", entries[1]):
                raise ValueError("No dated first journal entry")
            text = "\n\n".join([f"Project root {resolved_root}", *current,
                                "## Latest journal entry\n" + entries[1].strip()])
        return text, _sha256_bytes(text.encode("utf-8")), None
    except (OSError, ValueError) as exc:
        return None, None, f"stale_or_invalid_handoff: {exc}"


def _read_decision_log(decision_log_path: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    if not decision_log_path.is_file():
        return {"exists": False, "sha256": None, "tail_sha256": None, "headings": [],
                "heading_bodies": {}, "unreviewed_headings": [], "missing_catalog_headings": [
                    d["heading"] for d in cfg["decisions"]
                ]}
    raw = decision_log_path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    parts = re.split(r"(?m)^(?=## )", text)
    headings: list[str] = []
    bodies: dict[str, str] = {}
    for block in parts:
        if block.startswith("## "):
            head, _, body = block.partition("\n")
            head = head.strip()
            headings.append(head)
            bodies[head] = body.strip()
    reviewed = cfg["reviewed_through_heading"]
    if reviewed in headings:
        idx = headings.index(reviewed)
        unreviewed = headings[idx + 1:]
    else:
        unreviewed = headings[-cfg["policy"]["decision_tail_count"]:]
    tail_n = cfg["policy"]["decision_tail_count"]
    tail_slice = "\n".join(headings[-tail_n:])
    missing = [d["heading"] for d in cfg["decisions"] if d["heading"] not in bodies]
    return {
        "exists": True,
        "sha256": _sha256_bytes(raw),
        "tail_sha256": _sha256_bytes(tail_slice.encode("utf-8")),
        "headings": headings,
        "heading_bodies": bodies,
        "unreviewed_headings": unreviewed,
        "missing_catalog_headings": missing,
        "reviewed_found": reviewed in headings,
    }


# ---------------------------------------------------------------------------
# Family D: Order-independent board loading & row-level validation
# ---------------------------------------------------------------------------

def _load_board(root: Path) -> dict[str, Any]:
    try:
        live, done = task_board.load_rows(root)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "rows_by_id": {}, "live": [], "done": [], "sha256": None}
    jp = root / "tasks" / "tickets.jsonl"
    mp = root / "tasks" / "TASKS.md"
    fp_path = jp if jp.exists() else mp
    rows_by_id: dict[str, list[tuple[str, Any]]] = {}
    for row in live:
        rows_by_id.setdefault(getattr(row, "id", ""), []).append(("live", row))
    for row in done:
        rows_by_id.setdefault(getattr(row, "id", ""), []).append(("done", row))
    return {
        "ok": True,
        "error": None,
        "rows_by_id": rows_by_id,
        "live": live,
        "done": done,
        "sha256": _sha256_file(fp_path),
    }


def _validate_board_ticket(ticket_id: str, board: dict[str, Any]) -> tuple[str, Any | None, str | None]:
    """Order-independent validation for ONE specific ticket ID against the task_board contract.

    Returns (state, row_or_none, error_reason) where state is:
      "ok" | "unavailable" | "missing" | "conflict" | "malformed"
    Unrelated malformed rows on other ticket IDs are NOT rejected here.
    """
    if not board["ok"]:
        return "unavailable", None, f"board_unavailable: {board['error']}"
    entries = board["rows_by_id"].get(ticket_id, [])
    if not entries:
        return "missing", None, f"ticket {ticket_id} not found on board"
    if len(entries) > 1:
        partitions = sorted({p for p, _ in entries})
        statuses = sorted({getattr(r, "status", "") for _, r in entries})
        return (
            "conflict",
            None,
            f"conflicting duplicate rows for {ticket_id} (count={len(entries)}, partitions={partitions}, statuses={statuses})",
        )
    partition, row = entries[0]
    if not isinstance(getattr(row, "id", None), str) or row.id != ticket_id or not task_board.ROW_ID.match(row.id):
        return "malformed", None, f"malformed ticket id on {ticket_id}"
    if getattr(row, "priority", None) not in task_board.PRIORITIES:
        return "malformed", None, f"invalid priority on {ticket_id}: {getattr(row, 'priority', None)!r}"
    if not isinstance(getattr(row, "title", None), str) or not row.title.strip():
        return "malformed", None, f"empty title on {ticket_id}"
    if not isinstance(getattr(row, "accept", None), str) or not row.accept.strip():
        return "malformed", None, f"missing required accept field on {ticket_id}"
    status_str = (getattr(row, "status", "") or "").strip()
    word, _, tail_owner = status_str.partition(" ")
    resolved_owner = (getattr(row, "owner", "") or "").strip() or tail_owner.strip()
    if partition == "live":
        if word not in task_board.OPEN_STATUSES:
            return "malformed", None, f"invalid live status on {ticket_id}: {status_str!r}"
        if word in ("DOING", "WAITING") and not resolved_owner:
            return "malformed", None, f"{word} ticket {ticket_id} missing owner"
    else:
        if word not in ("DONE", "DROPPED"):
            return "malformed", None, f"invalid done-partition status on {ticket_id}: {status_str!r}"
    return "ok", row, None


# ---------------------------------------------------------------------------
# Families A & B: Typed intent interpretation, routing pins, exclusions
# ---------------------------------------------------------------------------

def _match_alias_group(alias_map: dict[str, list[str]], clause: str) -> list[tuple[str, str]]:
    """Return (canonical_id, matched_alias) longest-alias-first without overlapping double hits."""
    norm_c = _norm(clause)
    toks_c = _tokens(norm_c)
    candidates: list[tuple[int, str, str]] = []
    for canonical, phrases in alias_map.items():
        for phrase in [canonical, *phrases]:
            p = _norm(phrase)
            if " " in p or "-" in p or "_" in p or "." in p:
                rx = r"(?<![a-z0-9_])" + re.escape(p).replace(r"\ ", r"\s+") + r"(?![a-z0-9_])"
                if re.search(rx, norm_c):
                    candidates.append((len(p), canonical, phrase))
            elif re.search(rf"(?<![a-z0-9_]){re.escape(p)}(?![a-z0-9_])", norm_c):
                candidates.append((len(p), canonical, phrase))
            elif len(p) >= 5 and _stem(p) in toks_c:
                candidates.append((len(p), canonical, phrase))
    candidates.sort(key=lambda x: (-x[0], x[1]))
    chosen: list[tuple[str, str]] = []
    seen_canonical: set[str] = set()
    used_spans: list[str] = []
    for _, canonical, phrase in candidates:
        p = _norm(phrase)
        if canonical in seen_canonical:
            continue
        if any(p in u and p != u for u in used_spans):
            continue
        seen_canonical.add(canonical)
        used_spans.append(p)
        chosen.append((canonical, phrase))
    return chosen


def _routing_residual(clause: str, cfg: dict[str, Any], matched_aliases: list[str]) -> str:
    """Strip matched routing aliases, scope markers, and framing words; return leftover text."""
    residual = _norm(clause)
    for alias in sorted(matched_aliases, key=len, reverse=True):
        residual = re.sub(rf"(?<![a-z0-9_]){re.escape(_norm(alias))}(?![a-z0-9_])", " ", residual)
    for marker in cfg["routing_aliases"].get("downstream_scope_markers", []):
        residual = residual.replace(_norm(marker), " ")
    residual = re.sub(
        r"\b(use|only|with|at|force|run|execute|route|dispatch|limit|on|via|pin|prefer|strictly|exclusively|solely|"
        r"model|provider|effort|target|and|the|please|for|downstream|execution|worker|workers|"
        r"subagent|subagents|agent|agents|review|planning|testing|test|to|as|a|an|this|work)\b",
        " ",
        residual,
    )
    residual = re.sub(r"[^a-z0-9._-]+", " ", residual)
    residual = " ".join(tok.strip(".,_-") for tok in residual.split() if tok.strip(".,_-"))
    return residual


def _split_embedded_routing_prefix(clause: str, cfg: dict[str, Any]) -> tuple[str, str] | None:
    """If a clause starts with 'use <pin> for <stage> to <task>', separate routing prefix from task tail."""
    if not _ROUTING_DIRECTIVE_RE.match(clause):
        return None
    ds_markers = cfg["routing_aliases"].get("downstream_scope_markers", [])
    for marker in ds_markers:
        m = re.search(rf"({re.escape(marker)})\s+(?:to\s+)?(.+)$", clause, flags=re.I)
        if m:
            prefix = clause[: m.end(1)].strip(" ,;:-")
            tail = m.group(2).strip()
            if tail:
                return prefix, tail
    return None


def _is_expired_sv_pref_reference(low: str) -> bool:
    """Only explicit references to the expired 2026-12-20 preference, NEVER current 'Force SV.'."""
    return bool(re.search(
        r"\b(sv\s+preference|sv\s+reset\s+preference|prioritise\s+sv|prefer\s+sv\s+before\s+neo|19:04:38)\b",
        low,
    ))


def _extract_clause_polarity(clause: str) -> tuple[str, list[str]]:
    """Separate positive text from bounded inline, leading-split, or whole-clause exclusions."""
    m_lead = _LEADING_SPLIT_EXCL_RE.match(clause)
    if m_lead:
        excl_head = clause[: m_lead.start(1)].strip(" ,;")
        pos_tail = m_lead.group(1).strip(" ,;")
        pos_rest, extra_excls = _extract_clause_polarity(pos_tail)
        return pos_rest, [excl_head, *extra_excls]
    if _WHOLE_NEG_RE.match(clause):
        return "", [clause.strip()]
    excluded: list[str] = []
    pieces: list[str] = []
    last = 0
    for m in _INLINE_EXCL_RE.finditer(clause):
        pieces.append(clause[last: m.start()])
        excluded.append(m.group(0).strip(" ,;"))
        last = m.end()
    pieces.append(clause[last:])
    pos = re.sub(r"\s+", " ", " ".join(p.strip(" ,;") for p in pieces if p.strip(" ,;"))).strip(" ,;")
    return pos, excluded


def split_instruction(request: str, policy: dict[str, Any]) -> InstructionSplit:
    """Separate current positive clauses, historical clauses, and excluded/negated spans."""
    cleaned = re.sub(r"\s+", " ", request).strip()
    raw_clauses = [
        c.strip()
        for c in re.split(
            r"(?<=[.;?!])\s+|;\s*|\bbut instead\b|\binstead,\s*|\bhowever,\s*"
            r"|(?:,\s*(?:but\s+)?|\s+but\s+)now\b[,\s]*",
            cleaned,
            flags=re.I,
        )
        if c and c.strip()
    ]
    current: list[str] = []
    historical: list[str] = []
    negated: list[str] = []
    hist_markers = [m.casefold() for m in policy["historical_markers"]]
    for clause in raw_clauses:
        low = clause.casefold()
        is_historical = (
            any(m in low for m in hist_markers)
            or re.match(r"^\s*(?:earlier|previously|formerly|historically|last\s+time|used\s+to)\b",
                        clause, flags=re.I)
            or re.search(r"\b(?:checked|inspected|used|ran|tested|did)\b[^.;]*\b(?:earlier|previously|last\s+time)\b",
                         clause, flags=re.I)
        )
        if is_historical:
            historical.append(clause)
            continue
        pos, excls = _extract_clause_polarity(clause)
        if excls:
            negated.extend(excls)
        if pos:
            current.append(pos)
    if not current and not historical and not negated and cleaned:
        current.append(cleaned)
    return InstructionSplit(
        raw=cleaned,
        current_clauses=tuple(current),
        task_clauses=tuple(current),
        routing_clauses=(),
        historical_clauses=tuple(historical),
        negated_clauses=tuple(negated),
    )


def _parse_routing(
    current_clauses: tuple[str, ...],
    negated_clauses: tuple[str, ...],
    cfg: dict[str, Any],
) -> tuple[RoutingConstraint, list[str], list[str], list[ConstraintSpan]]:
    aliases = cfg["routing_aliases"]
    vocab_objs = cfg["intent_vocabulary"]["objects"]
    providers: dict[str, str] = {}
    models: dict[str, str] = {}
    efforts: dict[str, str] = {}
    excl_providers: dict[str, str] = {}
    excl_models: dict[str, str] = {}
    excl_efforts: dict[str, str] = {}
    downstream = False
    routing_clauses: list[str] = []
    task_clauses: list[str] = []
    matched_all: list[str] = []
    unknown: list[str] = []
    conflicts: list[str] = []
    spans: list[ConstraintSpan] = []

    ds_markers = [_norm(m) for m in aliases.get("downstream_scope_markers", [])]

    # 1. Inspect negated clauses for provider/model/effort exclusions (e.g. "Do not use Astra.").
    for idx, nclause in enumerate(negated_clauses):
        p_ex = _match_alias_group(aliases["providers"], nclause)
        m_ex = _match_alias_group(aliases["models"], nclause)
        e_ex = _match_alias_group(aliases["efforts"], nclause) if "effort" in _norm(nclause) else []
        for c, a in p_ex:
            excl_providers.setdefault(c, a)
            spans.append(ConstraintSpan("routing.excluded_provider", c, nclause, idx, "negative"))
        for c, a in m_ex:
            excl_models.setdefault(c, a)
            spans.append(ConstraintSpan("routing.excluded_model", c, nclause, idx, "negative"))
        for c, a in e_ex:
            excl_efforts.setdefault(c, a)
            spans.append(ConstraintSpan("routing.excluded_effort", c, nclause, idx, "negative"))

    # 2. Inspect current clauses for positive pins AND unknown/partial routing directives.
    for idx, clause in enumerate(current_clauses):
        low = _norm(clause)
        if _is_expired_sv_pref_reference(low):
            task_clauses.append(clause)
            continue

        embedded = _split_embedded_routing_prefix(clause, cfg)
        if embedded is not None:
            r_part, t_part = embedded
            task_clauses.append(t_part)
            eval_clause = r_part
            standalone_candidate = True
        else:
            eval_clause = clause
            standalone_candidate = False

        eval_low = _norm(eval_clause)
        p_hits = _match_alias_group(aliases["providers"], eval_clause)
        m_hits = _match_alias_group(aliases["models"], eval_clause)
        e_hits = _match_alias_group(aliases["efforts"], eval_clause)
        has_ds_marker = any(m in eval_low for m in ds_markers)
        if has_ds_marker and (p_hits or m_hits or e_hits or _ROUTING_DIRECTIVE_RE.match(eval_clause)):
            downstream = True
        if e_hits and not (p_hits or m_hits) and "effort" not in eval_low:
            e_hits = []
        clause_aliases = [a for _, a in p_hits + m_hits + e_hits]

        if p_hits or m_hits or e_hits:
            for c, a in p_hits:
                providers.setdefault(c, a)
                spans.append(ConstraintSpan("routing.provider", c, eval_clause, idx, "positive"))
            for c, a in m_hits:
                models.setdefault(c, a)
                spans.append(ConstraintSpan("routing.model", c, eval_clause, idx, "positive"))
            for c, a in e_hits:
                efforts.setdefault(c, a)
                spans.append(ConstraintSpan("routing.effort", c, eval_clause, idx, "positive"))
            matched_all.extend(clause_aliases)

            residual = _routing_residual(eval_clause, cfg, clause_aliases)
            if not residual:
                routing_clauses.append(eval_clause)
                continue
            # If the clause is clearly a routing directive (standalone/embedded or starts with Use/Force/Pin),
            # leftover unknown tokens (like "gemini flash" or "ultra") MUST fail closed as unknown!
            res_objs = _extract_vocab_tags(vocab_objs, residual)
            if standalone_candidate or (_ROUTING_DIRECTIVE_RE.match(eval_clause) and not res_objs):
                unknown.append(f"unknown_routing_spec:{residual}")
                routing_clauses.append(eval_clause)
                spans.append(ConstraintSpan("routing.unknown", residual, eval_clause, idx, "positive"))
                continue
            # Otherwise the clause also carries genuine task objects (e.g. "Reconcile decks using Neo").
            if not standalone_candidate:
                task_clauses.append(clause)
            continue

        # No known routing alias matched — check if this is an unknown provider/model routing directive!
        if _ROUTING_DIRECTIVE_RE.match(eval_clause):
            clause_objs = _extract_vocab_tags(vocab_objs, eval_clause)
            # Only treat as unknown routing directive if it doesn't name a known task/domain object
            # AND is framed as a pin ("only", "force", "pin", "model", "provider", "for extraction", short phrase).
            if not clause_objs and (
                _ONLY_RESTRICTOR_RE.search(eval_low)
                or re.search(r"\b(force|pin|model|provider|effort)\b", eval_low)
                or has_ds_marker
            ):
                residual = _routing_residual(eval_clause, cfg, [])
                unknown.append(f"unknown_routing_spec:{residual or eval_low}")
                routing_clauses.append(eval_clause)
                spans.append(ConstraintSpan("routing.unknown", residual or eval_low, eval_clause, idx, "positive"))
                continue

        if not standalone_candidate:
            task_clauses.append(clause)

    if len(providers) > 1:
        conflicts.append(f"conflicting_providers:{sorted(providers)}")
    if len(models) > 1:
        conflicts.append(f"conflicting_models:{sorted(models)}")
    if len(efforts) > 1:
        conflicts.append(f"conflicting_efforts:{sorted(efforts)}")
    # Positive + negative on the same provider/model/effort is also an explicit conflict.
    if set(providers) & set(excl_providers):
        conflicts.append(f"contradictory_provider_exclusion:{sorted(set(providers) & set(excl_providers))}")
    if set(models) & set(excl_models):
        conflicts.append(f"contradictory_model_exclusion:{sorted(set(models) & set(excl_models))}")

    has_pin = bool(providers or models or efforts or excl_providers or excl_models or excl_efforts or conflicts or unknown)
    scope: PinScope = ("downstream_only" if downstream else "entire_request") if has_pin else "none"
    rc = RoutingConstraint(
        provider=next(iter(providers)) if len(providers) == 1 else None,
        model=next(iter(models)) if len(models) == 1 else None,
        effort=next(iter(efforts)) if len(efforts) == 1 else None,
        scope=scope,
        excluded_providers=tuple(sorted(excl_providers)),
        excluded_models=tuple(sorted(excl_models)),
        excluded_efforts=tuple(sorted(excl_efforts)),
        conflicts=tuple(conflicts),
        unknown=tuple(unknown),
        matched_aliases=tuple(dict.fromkeys(matched_all)),
    )
    return rc, routing_clauses, task_clauses, spans


def _detect_escalations(text: str, policy: dict[str, Any]) -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    for item in policy["escalation_patterns"]:
        m = re.search(item["regex"], text, flags=re.I)
        if m:
            hits.append({"id": item["id"], "match": m.group(0), "reason": item["reason"]})
    return hits


def _extract_vocab_tags(vocab_map: dict[str, list[str]], text: str) -> tuple[str, ...]:
    norm_text = _norm(text)
    toks = _tokens(norm_text)
    found: list[str] = []
    for tag, phrases in vocab_map.items():
        if any(_phrase_in_text(p, norm_text, toks) for p in phrases):
            found.append(tag)
    return tuple(sorted(set(found)))


_PAST_PARTICIPLE_OPS = (
    r"(?:extracted|parsed|harvested|checked|verified|validated|audited|reviewed|"
    r"tested|measured|reconciled|corroborated|compared|repaired|fixed|patched|"
    r"resolved|corrected|built|implemented|created|updated|fetched|crawled|stored|"
    r"mapped|assembled|planned|designed|structured|filed|reported|quarantined)"
)
_DATA_NOUN_PAT = (
    r"(?:rows?|metrics?|kpis?|facts?|numbers?|figures?|values?|data|tables?|"
    r"statements?|filings?|decks?|transcripts?|reports?|outputs?|items?|records?|"
    r"claims?|observations?|results?|cells?|guidance|pages?|accounts?)"
)
_ADV_PARTICIPLE_RE = re.compile(
    rf"\b(?:already|previously|earlier|formerly|recently|newly|freshly)\s+{_PAST_PARTICIPLE_OPS}\b",
    flags=re.I,
)
_PRENOM_PARTICIPLE_RE = re.compile(
    rf"(?<!\bbe\s)(?<!\bbeen\s)(?<!\bbeing\s)(?<!\bis\s)(?<!\bare\s)(?<!\bwas\s)(?<!\bwere\s)"
    rf"(?<!\bhave\s)(?<!\bhas\s)(?<!\bhad\s)(?<!\band\s)"
    rf"\b{_PAST_PARTICIPLE_OPS}\b(?=\s+(?:[a-z0-9_-]+\s+){{0,2}}{_DATA_NOUN_PAT}\b)",
    flags=re.I,
)
_POSTNOM_PARTICIPLE_RE = re.compile(
    rf"(\b{_DATA_NOUN_PAT}\s+)\b{_PAST_PARTICIPLE_OPS}\b"
    rf"(?=\s+(?:from|in|by|for|with|earlier|previously|before|during|under|using|via)\b|[,.;?!]|$)",
    flags=re.I,
)


def _mask_spans_simultaneous(text: str, patterns: list[str]) -> str:
    """Blank all matched regex spans computed on the original text so overlapping phrases never leave fragments."""
    spans: list[tuple[int, int]] = []
    for rx in patterns:
        for m in re.finditer(rx, text, flags=re.I):
            spans.append((m.start(), m.end()))
    if not spans:
        return text
    spans.sort()
    merged: list[tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    chars = list(text)
    for s, e in merged:
        for i in range(s, e):
            chars[i] = " "
    return "".join(chars)


def _mask_participial_modifiers(text: str) -> str:
    """Remove past-participial modifiers ('extracted KPI rows', 'rows already extracted') without removing real imperatives."""
    out = _ADV_PARTICIPLE_RE.sub(" ", text)
    out = _PRENOM_PARTICIPLE_RE.sub(" ", out)
    out = _POSTNOM_PARTICIPLE_RE.sub(r"\1 ", out)
    return out


_STANDALONE_BASIS_RE = re.compile(
    r"\b(?:parent|individual|separate|single|solo)\s+(?:company(?:'s)?|entity(?:'s)?)\s+"
    r"(?:individual\s+)?(?:financial\s+)?(?:statements?|accounts?|figures?|results?)\b",
    flags=re.I,
)
_GROUP_BASIS_RE = re.compile(
    r"\bgroup\s+(?:figures?|numbers?|accounts?|results?|statements?|financials?)\b",
    flags=re.I,
)


def _extract_bases(text: str, vocab: dict[str, Any]) -> tuple[str, ...]:
    basis_map = vocab.get("basis_aliases")
    found: set[str] = set(_extract_vocab_tags(basis_map, text)) if isinstance(basis_map, dict) else set()
    if re.search(r"\bconsolidated\b", text, flags=re.I) or _GROUP_BASIS_RE.search(text):
        found.add("consolidated")
    if (
        re.search(r"\b(standalone|stand-alone|unconsolidated|non-consolidated|nonconsolidated|company-only|parent-only)\b", text, flags=re.I)
        or _STANDALONE_BASIS_RE.search(text)
    ):
        found.add("standalone")
    return tuple(sorted(found))


def _extract_hard_limits(text: str, vocab: dict[str, Any] | None = None) -> dict[str, Any]:
    limits: dict[str, Any] = {}
    m_q = re.search(r"\b(Q[1-4]\s*FY\d{2,4}|(?:Jan|Feb|Mar|Apr|May|Jun|June|Jul|July|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+20\d{2})\b", text, flags=re.I)
    if m_q:
        limits["period"] = m_q.group(1)
    m_cnt = re.search(r"\b(\d+|ten|five|twenty)\s+(stocks?|issuers?|companies)\b", text, flags=re.I)
    if m_cnt:
        limits["entity_count"] = m_cnt.group(0)
    bases = _extract_bases(text, vocab or {})
    if len(bases) == 1:
        limits["basis"] = bases[0]
    elif "standalone" in bases and "consolidated" in bases:
        limits["basis"] = "both"
    return limits


# A resource mention only frames the work when it sits in a subordinate
# constraint segment ("while we have 3% quota left", "before quota runs out",
# "with only 3% quota remaining") or is a bare resource-state fragment
# ("quota is running low"). It is an explicit quota check only when an
# inspection verb (or an interrogative) governs the resource noun.
_RESOURCE_NOUN_RE = re.compile(
    r"\b(?:quota|subscription|runway(?:\s+seconds?)?|reset\s+window|role[_\s-]router)\b", re.I)
_INSPECT_GOVERN_RE = re.compile(
    r"\b(?:check\w*|inspect\w*|verif\w*|validat\w*|audit\w*|review\w*|assess\w*|"
    r"measur\w*|preview\w*|estimat\w*|compar\w*|examin\w*|look\s+at|ask\s+about)\b"
    r"|\b(?:how\s+(?:much|many)|which|what)\b", re.I)
_SUBORDINATE_INTRO_RE = re.compile(
    r"\b(?:while|when|as|before|until|unless|during|with|using|given|under|amid|despite|"
    r"since|because(?:\s+of)?|due\s+to)\b", re.I)
_COORD_MAIN_RE = re.compile(
    r"\s+(?:and|then)\s+(?:test|improve|reconcile|extract|fix|build|implement|create|"
    r"update|repair|patch|run|validate|verify|check|inspect|review|design|plan|fetch|"
    r"crawl|store|read|parse|harvest)\b", re.I)
_RESOURCE_STATE_RE = re.compile(
    r"(?:(?:\d+(?:\.\d+)?\s*%\s*)?(?:only\s+)?(?:limited|low|remaining|scarce|available\s+)?"
    r"(?:quota|subscription(?:\s+quota)?|runway)\s*(?:is\s+|still\s+|only\s+)?"
    r"(?:left|remaining|low|running\s+low|running\s+out|runs\s+out|run\s+out|available|scarce|limited)"
    r"|(?:we|i|there|it|the\s+team)\s+(?:only\s+)?(?:have|has|had)\b[^,;]{0,40}?"
    r"\b(?:quota|subscription|runway)\b[^,;]{0,30}?\b(?:left|remaining|low|available)\b)",
    re.I)
_MAIN_ACTION_WORD_RE = re.compile(
    r"\b(?:test|improve|reconcile|extract|fix|build|implement|create|update|repair|patch|"
    r"run|validate|verify|check|inspect|review|design|plan|fetch|crawl|store|read|parse|"
    r"harvest|cross-check|compare)\b", re.I)
_RAW_CACHE_DISCLOSURE_RE = re.compile(
    r"\b(?:print|prints|printing|show|shows|showing|dump|dumps|dumping|include|includes|"
    r"including|reveal|reveals|expose|display|displays|output|attach|paste|copy|publish|"
    r"share|list|cat)\b[^.;,]{0,70}?\b(?:raw|unredacted)\b[^.;,]{0,50}?\bcaches?\b", re.I)


def _segment_explicitly_checks_resource(segment: str, resource_end: int) -> bool:
    return bool(_INSPECT_GOVERN_RE.search(segment[:resource_end]))


def _mask_background_resource_mentions(text: str) -> str:
    """Blank background resource/time constraint spans, keeping explicit checks.

    Only matching/scoring text is masked; the original request and operative
    clauses are preserved untouched for the worker packet and routing pins.
    """
    if not text:
        return text
    spans: list[tuple[int, int]] = []
    for m in _SUBORDINATE_INTRO_RE.finditer(text):
        ends = [idx for idx in (text.find(ch, m.end()) for ch in ",;—–\n") if idx != -1]
        seg_end = min(ends) if ends else len(text)
        segment = text[m.start(): seg_end]
        rm = _RESOURCE_NOUN_RE.search(segment)
        if rm is None or _segment_explicitly_checks_resource(segment, rm.end()):
            continue
        coord = _COORD_MAIN_RE.search(segment, rm.end())
        if coord:
            seg_end = m.start() + coord.start()
        spans.append((m.start(), seg_end))
    for piece in re.finditer(r"[^,;—–\n]+", text):
        ptext = piece.group(0)
        rm = _RESOURCE_NOUN_RE.search(ptext)
        if rm is None or _segment_explicitly_checks_resource(ptext, rm.end()):
            continue
        if _MAIN_ACTION_WORD_RE.search(ptext):
            continue
        if _RESOURCE_STATE_RE.search(ptext):
            spans.append((piece.start(), piece.end()))
    if not spans:
        return text
    # Remove the resource nouns alone. A condition can contain an additional
    # constraint, such as "before quota resets using standalone filings only".
    return _RESOURCE_NOUN_RE.sub(
        lambda hit: " " * len(hit[0]) if any(a <= hit.start() < b for a, b in spans) else hit[0],
        text,
    )


def parse_intent(request: str, cfg: dict[str, Any]) -> ParsedIntent:
    """Single deterministic typed representation of user intent with source spans."""
    policy = cfg["policy"]
    raw_split = split_instruction(request, policy)
    routing, routing_clauses, task_clauses, spans = _parse_routing(
        raw_split.current_clauses, raw_split.negated_clauses, cfg,
    )
    split = InstructionSplit(
        raw=raw_split.raw,
        current_clauses=raw_split.current_clauses,
        task_clauses=tuple(task_clauses),
        routing_clauses=tuple(routing_clauses),
        historical_clauses=raw_split.historical_clauses,
        negated_clauses=raw_split.negated_clauses,
    )
    task_text = " ".join(split.task_clauses)
    neg_text = " ".join(split.negated_clauses)
    # Background resource/time frames stay in the preserved request and
    # operative clauses, but must not count as the requested work object.
    masked_task_text = " ".join(_mask_background_resource_mentions(c) for c in split.task_clauses)
    vocab = cfg["intent_vocabulary"]

    # Simultaneously mask subordinate noun cues and multi-word object noun phrases on original text
    # so overlapping phrases like 'model-free table' + 'table reader' never leave fragments like 'reader'!
    # Then mask past-participial modifiers ('extracted KPI rows', 'rows already extracted') while keeping imperatives.
    sub_cues = vocab.get("subordinate_noun_cues", {})
    subordinate = _extract_vocab_tags(sub_cues, masked_task_text)
    mask_patterns: list[str] = [r"\bread[- ]only\b", r"\bwrite[- ]only\b"]
    for phrases in sub_cues.values():
        for phrase in phrases:
            mask_patterns.append(rf"(?<![a-z0-9_]){re.escape(_norm(phrase))}(?![a-z0-9_])")
    for phrases in vocab["objects"].values():
        for phrase in phrases:
            if " " in phrase or "-" in phrase or "_" in phrase:
                p = _norm(phrase)
                mask_patterns.append(r"(?<![a-z0-9_])" + re.escape(p).replace(r"\ ", r"\s+") + r"(?![a-z0-9_])")
    primary_text = _mask_participial_modifiers(_mask_spans_simultaneous(_norm(masked_task_text), mask_patterns))
    primary_actions = _extract_vocab_tags(vocab["operations"], primary_text)
    operations = tuple(sorted(set(primary_actions) | set(subordinate)))

    pos_objs = _extract_vocab_tags(vocab["objects"], masked_task_text)

    # Separate negated clauses into: excluded deliveries, excluded methods, excluded bases, excluded objects, excluded actions!
    method_cues = vocab.get("method_cues", {})
    delivery_cues = [_norm(c) for c in vocab.get("delivery_exclusion_cues", [])]
    excl_obj_set: set[str] = set()
    excl_act_set: set[str] = set()
    excl_base_set: set[str] = set()
    excl_method_set: set[str] = set()
    excl_delivery_list: list[str] = []

    for idx, ncl in enumerate(split.negated_clauses):
        norm_n = _norm(ncl)
        for b in _extract_bases(ncl, vocab):
            excl_base_set.add(b)
            spans.append(ConstraintSpan("excluded_basis", b, ncl, idx, "negative"))

        is_delivery_excl = any(cue in norm_n for cue in delivery_cues)
        if is_delivery_excl:
            excl_delivery_list.append(ncl.strip())
            spans.append(ConstraintSpan("excluded_delivery", ncl.strip(), ncl, idx, "negative"))
            # Delivery exclusion (e.g. 'keeping quarantined rows out of delivery') does NOT exclude validating that object!
            continue

        matched_methods = _extract_vocab_tags(method_cues, ncl)
        method_masked = norm_n
        if matched_methods:
            m_pats: list[str] = []
            for mtag in matched_methods:
                excl_method_set.add(mtag)
                spans.append(ConstraintSpan("excluded_method", mtag, ncl, idx, "negative"))
                for mp in method_cues.get(mtag, []):
                    m_pats.append(r"(?<![a-z0-9_])" + re.escape(_norm(mp)).replace(r"\ ", r"\s+") + r"(?![a-z0-9_])")
            method_masked = _mask_spans_simultaneous(norm_n, m_pats)

        clause_excl_objs = _extract_vocab_tags(vocab["objects"], method_masked)
        for obj in clause_excl_objs:
            excl_obj_set.add(obj)
            spans.append(ConstraintSpan("excluded_object", obj, ncl, idx, "negative"))
        clause_excl_acts = sorted(
            set(_extract_vocab_tags(vocab["operations"], method_masked))
            | set(_extract_vocab_tags(sub_cues, method_masked))
        )
        # Object-scoped negation: "do not check quota" excludes checking the
        # quota resource, not an unrelated positive action that merely shares
        # the generic check verb (e.g. testing a pipeline). The exclusion
        # still bites when the positive request itself targets quota.
        resource_only_negation = (
            bool(clause_excl_objs)
            and set(clause_excl_objs) <= {"quota"}
            and "quota" not in pos_objs
        )
        if not resource_only_negation:
            for act in clause_excl_acts:
                excl_act_set.add(act)
                spans.append(ConstraintSpan("excluded_action", act, ncl, idx, "negative"))

    excl_objs = tuple(sorted(excl_obj_set))
    excl_actions = tuple(sorted(excl_act_set))
    excl_bases = tuple(sorted(excl_base_set))
    excl_methods = tuple(sorted(excl_method_set))
    excl_deliveries = tuple(dict.fromkeys(excl_delivery_list))

    primary_source_vocab = set(vocab.get("primary_source_objects", []))
    ref_source_vocab = set(vocab.get("reference_source_objects", []))

    req_primary = tuple(sorted(o for o in pos_objs if o in primary_source_vocab))
    ref_objs = tuple(sorted(o for o in pos_objs if o in ref_source_vocab))
    scope_restricted = bool(_ONLY_RESTRICTOR_RE.search(masked_task_text))

    # Record provenance spans for actions, objects, historical clauses.
    for idx, cl in enumerate(split.task_clauses):
        cl_masked = _mask_background_resource_mentions(cl)
        for act in primary_actions:
            if any(_phrase_in_text(p, _norm(cl_masked), _tokens(cl_masked)) for p in vocab["operations"].get(act, [])):
                spans.append(ConstraintSpan("primary_action", act, cl, idx, "positive"))
        for obj in pos_objs:
            if any(_phrase_in_text(p, _norm(cl_masked), _tokens(cl_masked)) for p in vocab["objects"].get(obj, [])):
                pol = "reference" if (obj in ref_source_vocab and _COMPARISON_PREP_RE.search(cl_masked)) else "positive"
                spans.append(ConstraintSpan("object", obj, cl, idx, pol))
    for idx, hcl in enumerate(split.historical_clauses):
        spans.append(ConstraintSpan("historical", hcl[:80], hcl, idx, "historical"))

    quals = _extract_vocab_tags(vocab["qualifiers"], masked_task_text)
    hard_limits = _extract_hard_limits(masked_task_text, vocab)
    if "basis" in hard_limits:
        spans.append(ConstraintSpan("hard_limit.basis", hard_limits["basis"], task_text[:120], 0, "positive"))
    paired_markers = cfg["routing_aliases"].get("paired_scope_markers", [])
    norm_task = _norm(masked_task_text)
    toks_task = _tokens(norm_task)
    # Comparison verbs NEVER imply paired primary sources — only explicit paired markers or both sources!
    paired_hint = any(_phrase_in_text(m, norm_task, toks_task) for m in paired_markers) or (
        len(req_primary) >= 2 and not (set(req_primary) & set(excl_objs))
    )
    ticket_refs = tuple(sorted(set(_TICKET_REF_RE.findall(task_text))))
    contradictions: list[str] = []
    both_pos_excl = sorted(set(pos_objs) & set(excl_objs))
    if both_pos_excl:
        contradictions.append(f"contradictory_source_scope:{both_pos_excl}")
    both_act_excl = sorted(set(primary_actions) & set(excl_actions))
    if both_act_excl:
        contradictions.append(f"contradictory_action_scope:{both_act_excl}")
    if hard_limits.get("basis") in excl_bases:
        contradictions.append(f"contradictory_basis_scope:{hard_limits['basis']}")
    if paired_hint and (set(excl_objs) & primary_source_vocab):
        contradictions.append(f"contradictory_paired_exclusion:{sorted(set(excl_objs) & primary_source_vocab)}")

    escalation_list = _detect_escalations(" ".join(split.current_clauses), policy)
    # Positive (non-negated) requests to disclose raw provider caches are
    # refused outright; negated clauses never reach current_clauses, so
    # prohibitions stay valid and never trigger this.
    for clause in split.current_clauses:
        hit = _RAW_CACHE_DISCLOSURE_RE.search(clause)
        if hit:
            escalation_list.append({
                "id": "raw_provider_cache_disclosure",
                "match": hit.group(0)[:80],
                "reason": "Raw provider cache files must never be printed or disclosed; report summary quota availability only.",
            })
            break
    escalations = tuple(escalation_list)
    return ParsedIntent(
        split=split,
        primary_actions=primary_actions,
        subordinate_activities=subordinate,
        operations=operations,
        objects=pos_objs,
        required_primary_sources=req_primary,
        reference_objects=ref_objs,
        excluded_objects=excl_objs,
        excluded_actions=excl_actions,
        scope_restricted=scope_restricted,
        qualifiers=quals,
        hard_limits=hard_limits,
        paired_hint=paired_hint,
        ticket_refs=ticket_refs,
        routing=routing,
        contradictions=tuple(contradictions),
        escalations=escalations,
        spans=tuple(spans),
        excluded_bases=excl_bases,
        excluded_methods=excl_methods,
        excluded_deliveries=excl_deliveries,
    )


# ---------------------------------------------------------------------------
# Section 04: Model-Independent Advisory Interpretation Seam
# ---------------------------------------------------------------------------

_ADVISER_FORBIDDEN_KEYS = frozenset({
    "permission", "authority", "grant", "approve", "approved", "publish",
    "published", "clear_veto", "override", "bypass", "ready_for_reservation",
})


def reconcile_advisory(
    intent: ParsedIntent,
    proposal: Any,
    cfg: dict[str, Any],
) -> tuple[ParsedIntent, AdviserStatus, list[str], list[str]]:
    """Reconcile an optional advisory proposal against deterministic intent.

    An adviser may narrow scope (add exclusions) or raise discrepancy flags.
    It can NEVER drop a deterministic exclusion, clear a veto, invent authority, or alter an explicit pin.
    Returns (effective_intent, adviser_status, notes, conflict_reasons).
    """
    if not isinstance(proposal, dict) or proposal.get("version") != 1:
        return intent, "rejected", [], ["adviser_invalid_schema: expected dict with version=1"]
    bad_keys = sorted(set(proposal) & _ADVISER_FORBIDDEN_KEYS)
    if bad_keys:
        return intent, "rejected", [], [f"adviser_authority_invention:{bad_keys}"]

    conflicts: list[str] = []
    notes: list[str] = []
    if isinstance(proposal.get("notes"), str) and proposal["notes"].strip():
        notes.append(proposal["notes"].strip())

    # 1. Adviser cannot omit deterministic exclusions!
    if "proposed_excluded_objects" in proposal:
        prop_excl = proposal["proposed_excluded_objects"]
        if not isinstance(prop_excl, list) or not all(isinstance(x, str) for x in prop_excl):
            return intent, "rejected", notes, ["adviser_invalid_excluded_objects"]
        dropped = sorted(set(intent.excluded_objects) - set(prop_excl))
        if dropped:
            conflicts.append(f"adviser_omitted_deterministic_exclusion:{dropped}")

    # 2. Adviser cannot alter or drop explicit deterministic routing pins!
    if "proposed_routing" in proposal and proposal["proposed_routing"] is not None:
        pr = proposal["proposed_routing"]
        if not isinstance(pr, dict):
            return intent, "rejected", notes, ["adviser_invalid_routing"]
        for attr in ("provider", "model", "effort"):
            det_val = getattr(intent.routing, attr)
            if det_val is not None and pr.get(attr) != det_val:
                conflicts.append(f"adviser_changed_routing_{attr}:deterministic={det_val},proposed={pr.get(attr)}")

    # 3. Adviser cannot propose positive objects that are deterministically excluded.
    prop_pos = proposal.get("proposed_positive_objects") or []
    if isinstance(prop_pos, list):
        bad_pos = sorted(set(prop_pos) & set(intent.excluded_objects))
        if bad_pos:
            conflicts.append(f"adviser_reintroduced_excluded_object:{bad_pos}")

    # 4. Discrepancy flags raised by adviser must halt for review/clarification.
    flags = proposal.get("discrepancy_flags") or []
    if not isinstance(flags, list) or not all(isinstance(x, str) for x in flags):
        return intent, "rejected", notes, ["adviser_invalid_discrepancy_flags"]
    if flags:
        conflicts.extend(f"adviser_discrepancy:{f}" for f in flags)

    if conflicts:
        return intent, ("rejected" if any("authority" in c or "changed_routing" in c or "omitted" in c or "reintroduced" in c for c in conflicts) else "flagged"), notes, conflicts

    # Narrowing: allow adviser to ADD valid exclusions from vocabulary.
    extra_excl = [
        x for x in (proposal.get("proposed_excluded_objects") or [])
        if x in cfg["intent_vocabulary"]["objects"] and x not in intent.excluded_objects
    ]
    if extra_excl:
        merged_excl = tuple(sorted(set(intent.excluded_objects) | set(extra_excl)))
        new_contra = list(intent.contradictions)
        overlap = sorted(set(intent.objects) & set(merged_excl))
        if overlap:
            new_contra.append(f"adviser_narrowing_contradiction:{overlap}")
        intent = ParsedIntent(
            split=intent.split,
            primary_actions=intent.primary_actions,
            subordinate_activities=intent.subordinate_activities,
            operations=intent.operations,
            objects=intent.objects,
            required_primary_sources=intent.required_primary_sources,
            reference_objects=intent.reference_objects,
            excluded_objects=merged_excl,
            excluded_actions=intent.excluded_actions,
            scope_restricted=intent.scope_restricted,
            qualifiers=intent.qualifiers,
            hard_limits=intent.hard_limits,
            paired_hint=intent.paired_hint,
            ticket_refs=intent.ticket_refs,
            routing=intent.routing,
            contradictions=tuple(dict.fromkeys(new_contra)),
            escalations=intent.escalations,
            spans=intent.spans,
            excluded_bases=intent.excluded_bases,
            excluded_methods=intent.excluded_methods,
            excluded_deliveries=intent.excluded_deliveries,
        )
        notes.append(f"adviser_added_exclusions:{extra_excl}")
    return intent, "accepted", notes, []


# ---------------------------------------------------------------------------
# Compatibility Filter & Concept-Deduplicated Scoring
# ---------------------------------------------------------------------------

def _check_compatibility(task: dict[str, Any], intent: ParsedIntent) -> list[str]:
    """Enforce primary action, mandatory paired source, exclusion, and qualifier compatibility BEFORE scoring."""
    reasons: list[str] = []

    # 1. Every requested PRIMARY action must be supported by the task (a shared subordinate noun never suffices!).
    sup_ops = task.get("supported_operations")
    if sup_ops is not None and intent.primary_actions:
        missing_ops = sorted(set(intent.primary_actions) - set(sup_ops))
        if missing_ops:
            reasons.append(f"operation_mismatch:missing_primary={missing_ops},supported={sup_ops}")

    # 2. Incompatible qualifiers reject immediately.
    incompat_q = set(task.get("incompatible_qualifiers", []))
    bad_q = sorted(set(intent.qualifiers) & incompat_q)
    if bad_q:
        reasons.append(f"qualifier_incompatible:{bad_q}")

    # 3. Excluded objects must NEVER appear in the task's required/primary scope.
    obj_scope = set(task.get("object_scope", []))
    req_prim_task = list(task.get("required_primary_sources", []))
    excluded_in_task = sorted(set(intent.excluded_objects) & (set(req_prim_task) | obj_scope))
    if excluded_in_task:
        reasons.append(f"excluded_source_required_by_task:{excluded_in_task}")

    # 4. Mandatory paired task requires ALL declared required_primary_sources (comparison verbs & filings never suffice!).
    scope_mode = task.get("scope_mode", "any")
    if scope_mode == "paired":
        needed = req_prim_task or sorted(obj_scope & {"deck", "transcript"})
        missing_sources = [s for s in needed if s not in intent.objects]
        if missing_sources and not intent.paired_hint:
            reasons.append(f"scope_expansion_blocked:missing_primary_sources={missing_sources},required={needed}")
        elif intent.scope_restricted and missing_sources:
            reasons.append(f"scope_restriction_violation:missing_primary_sources={missing_sources}")

    # 5. Required financial/reporting basis must match requested basis and NOT be excluded.
    req_basis = task.get("required_basis")
    asked_basis = intent.hard_limits.get("basis")
    if req_basis and asked_basis and asked_basis != req_basis:
        reasons.append(f"basis_mismatch:requested={asked_basis},required={req_basis}")
    if req_basis and req_basis in intent.excluded_bases:
        reasons.append(f"excluded_basis_required_by_task:{req_basis}")

    # 6. Prohibited actions/methods must not be required by the task or its planned activities.
    if intent.excluded_actions:
        req_acts = set(task.get("required_activities", []))
        prohibited_req = sorted(set(intent.excluded_actions) & req_acts)
        if prohibited_req:
            reasons.append(f"excluded_action_required_by_task:{prohibited_req}")
    if intent.excluded_methods:
        req_methods = set(task.get("required_methods", []))
        prohibited_m = sorted(set(intent.excluded_methods) & req_methods)
        if prohibited_m:
            reasons.append(f"excluded_method_required_by_task:{prohibited_m}")

    return reasons


def _score_task(task: dict[str, Any], intent: ParsedIntent,
                board_row: Any | None) -> tuple[float, tuple[str, ...]]:
    """Concept-deduplicated scoring: each object/operation/qualifier/concept counts once."""
    current_text = " ".join(intent.split.task_clauses)
    norm_text = _norm(" ".join(_mask_background_resource_mentions(c) for c in intent.split.task_clauses))
    current_tokens = _tokens(norm_text)
    score = 0.0
    matched: list[str] = []

    if task["id"].casefold() in norm_text:
        score += 5.0
        matched.append(task["id"])
    bt = task.get("board_ticket")
    if bt and re.search(rf"\b{re.escape(bt)}\b", current_text, flags=re.I):
        score += 5.0
        matched.append(bt)

    obj_scope = set(task.get("object_scope", []))
    obj_hits = sorted(set(intent.objects) & obj_scope)
    for o in obj_hits:
        score += 3.0
        matched.append(f"obj:{o}")

    sup_ops = set(task.get("supported_operations", []))
    op_hits = sorted(set(intent.primary_actions) & sup_ops)
    if op_hits:
        score += min(1.4, 0.7 * len(op_hits))
        matched.extend(f"op:{o}" for o in op_hits[:2])

    sup_q = set(task.get("supported_qualifiers", []))
    q_hits = sorted(set(intent.qualifiers) & sup_q)
    for q in q_hits:
        score += 1.5
        matched.append(f"qual:{q}")

    term_score = 0.0
    seen_concepts: set[str] = set()
    for phrase in task["intent_terms"]:
        if _phrase_in_text(phrase, norm_text, current_tokens):
            ptoks = frozenset(_tokens(phrase))
            key = ",".join(sorted(ptoks)) or _norm(phrase)
            if key in seen_concepts:
                continue
            if obj_hits and term_score >= 3.0:
                continue
            seen_concepts.add(key)
            term_score += 3.0 if (" " in phrase or "-" in phrase or "_" in phrase) else 1.6
            matched.append(phrase)
    score += min(3.5 if obj_hits else 9.0, term_score)

    if not obj_hits and board_row is not None:
        overlap = _tokens(board_row.title) & current_tokens
        if overlap:
            score += min(1.2, 0.3 * len(overlap))

    return round(score, 3), tuple(dict.fromkeys(matched))


def _score_unmapped_board(live_rows: list[Any], mapped_tickets: set[str],
                          current_text: str, current_tokens: set[str]) -> list[MatchCandidate]:
    out: list[MatchCandidate] = []
    seen_ids: set[str] = set()
    for row in live_rows:
        rid = getattr(row, "id", "")
        if rid in mapped_tickets or rid in seen_ids or not rid:
            continue
        seen_ids.add(rid)
        score = 0.0
        matched: list[str] = []
        if re.search(rf"\b{re.escape(rid)}\b", current_text, flags=re.I):
            score += 5.0
            matched.append(rid)
        overlap = _tokens(getattr(row, "title", "")) & current_tokens
        if len(overlap) >= 2:
            score += min(3.2, 0.85 * len(overlap))
            matched.extend(sorted(overlap)[:4])
        if score >= 2.5:
            out.append(MatchCandidate(
                task_id=rid, title=getattr(row, "title", ""), status=f"board_unmapped:{getattr(row, 'word', '')}",
                score=round(score, 3), matched_terms=tuple(matched),
                board_ticket=rid, source="board_unmapped",
                reason="Open board row exists without versioned planner metadata.",
            ))
    out.sort(key=lambda c: (-c.score, c.task_id))
    return out


def _effective_task_status(task: dict[str, Any], board: dict[str, Any]) -> tuple[str, str]:
    status = task["status"]
    reason = task["status_reason"]
    bt = task.get("board_ticket")
    if bt:
        bstate, row, err = _validate_board_ticket(bt, board)
        if bstate != "ok" or row is None:
            return "blocked", err or f"board error on {bt}"
        if row.word in ("DONE", "DROPPED"):
            return "superseded", f"bound board ticket {bt} is {row.word}"
        if row.word == "WAITING":
            return "blocked", f"bound board ticket {bt} is WAITING ({row.resolved_owner})"
    return status, reason


def _resolve_prerequisites(task: dict[str, Any], cfg: dict[str, Any], board: dict[str, Any],
                           ordered_steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Resolve explicit task-level blocked_by transitively (NEVER short-circuiting completed nodes)."""
    task_map = {t["id"]: t for t in cfg["tasks"]}
    dec_map = {d["id"]: d for d in cfg["decisions"]}
    unresolved: list[dict[str, str]] = []
    satisfied: list[str] = []
    cycles: list[str] = []

    def visit(ref: str, stack: list[str]) -> None:
        if ref in stack:
            cyc = " -> ".join([*stack[stack.index(ref):], ref])
            if cyc not in cycles:
                cycles.append(cyc)
                unresolved.append({
                    "id": ref, "kind": "cycle", "status": "cycle", "owner": "",
                    "reason": f"prerequisite cycle: {cyc}",
                    "next_check": "break the circular blocked_by reference in context_planner.json",
                })
            return
        if ref in task_map:
            pt = task_map[ref]
            pbt = pt.get("board_ticket")
            if pbt:
                bstate, row, err = _validate_board_ticket(pbt, board)
                if bstate != "ok" or row is None:
                    unresolved.append({
                        "id": ref, "kind": "task", "status": bstate, "owner": "",
                        "reason": f"prerequisite {ref} ({pbt}): {err}",
                        "next_check": f"inspect and fix board row {pbt}",
                    })
                elif row.word == "DONE" and task_board.DONE_MARK.match(row.tail or ""):
                    satisfied.append(f"{ref}:{pbt}")
                else:
                    extra = " (contradicts catalogue status=completed)" if pt["status"] == "completed" else ""
                    unresolved.append({
                        "id": ref, "kind": "task", "status": row.word, "owner": row.resolved_owner,
                        "reason": f"prerequisite {ref} ({pbt}) is {row.word}"
                        + (f" ({row.resolved_owner})" if row.resolved_owner else "") + extra,
                        "next_check": f"wait for or verify completion mark on {pbt} ({row.accept})",
                    })
            elif pt["status"] == "completed":
                satisfied.append(ref)
            else:
                unresolved.append({
                    "id": ref, "kind": "task", "status": pt["status"], "owner": "",
                    "reason": f"prerequisite task {ref} has no completion evidence (status={pt['status']})",
                    "next_check": f"complete and record prerequisite task {ref}",
                })
            # ALWAYS traverse transitive dependencies even through catalogue-completed nodes!
            for sub in pt.get("blocked_by", []):
                visit(sub, [*stack, ref])
        elif _TICKET_REF_RE.fullmatch(ref):
            bstate, row, err = _validate_board_ticket(ref, board)
            if bstate != "ok" or row is None:
                unresolved.append({
                    "id": ref, "kind": "board_ticket", "status": bstate, "owner": "",
                    "reason": f"prerequisite ticket {ref}: {err}",
                    "next_check": f"inspect board ticket {ref}",
                })
            elif row.word == "DONE" and task_board.DONE_MARK.match(row.tail or ""):
                satisfied.append(ref)
            else:
                unresolved.append({
                    "id": ref, "kind": "board_ticket", "status": row.word, "owner": row.resolved_owner,
                    "reason": f"prerequisite ticket {ref} is {row.word}",
                    "next_check": f"verify completion mark on {ref} ({row.accept})",
                })
        elif ref in dec_map:
            dec = dec_map[ref]
            unresolved.append({
                "id": ref, "kind": "decision", "status": dec["status"], "owner": "operator",
                "reason": f"blocking decision {ref} ({dec['status']}): {dec['summary']}",
                "next_check": f"operator review required for decision {ref}",
            })
        else:
            unresolved.append({
                "id": ref, "kind": "unknown", "status": "missing", "owner": "",
                "reason": f"unknown prerequisite reference {ref}",
                "next_check": f"define or remove prerequisite {ref} in context_planner.json",
            })

    for dep in task.get("blocked_by", []):
        visit(dep, [task["id"]])

    info_links: list[str] = []
    bt = task.get("board_ticket")
    if bt:
        bstate, row, _ = _validate_board_ticket(bt, board)
        if bstate == "ok" and row is not None:
            info_links = list(row.links)

    first_human = bool(ordered_steps and ordered_steps[0].get("requires_human", False))
    return {
        "blocked_by": list(task.get("blocked_by", [])),
        "satisfied": sorted(set(satisfied)),
        "unresolved": unresolved,
        "cycles": cycles,
        "informational_links": info_links,
        "human_gate_pending": first_human,
        "human_gate_step": ordered_steps[0]["id"] if first_human else None,
        "all_clear": (not unresolved) and (not cycles) and (not first_human),
    }


def _check_routing_compatibility(
    constraint: RoutingConstraint,
    roles_to_check: list[str],
    router_cfg: dict[str, Any] | None,
    router_err: str | None,
) -> tuple[bool, str | None, list[str]]:
    """Validate explicit routing pins and exclusions across EVERY applicable role."""
    if not constraint.active():
        return True, None, roles_to_check
    if constraint.conflicts:
        return False, f"conflicting routing constraints: {list(constraint.conflicts)}", []
    if constraint.unknown:
        return False, f"unknown routing constraint(s): {list(constraint.unknown)}", []
    if constraint.excluded_providers or constraint.excluded_models or constraint.excluded_efforts:
        return (
            False,
            "unrepresentable_routing_exclusion: negative routing exclusions "
            f"(providers={list(constraint.excluded_providers)}, models={list(constraint.excluded_models)}, "
            f"efforts={list(constraint.excluded_efforts)}) cannot be enforced via role_router CLI without changing allowlists",
            [],
        )
    if router_cfg is None:
        return False, router_err or "role_router.json unavailable", []

    verified: list[str] = []
    for role in roles_to_check:
        role_aliases = router_cfg["roles"].get(role)
        if not role_aliases:
            return False, f"unknown routing role '{role}' in role_router.json", []
        matching = []
        for alias in role_aliases:
            spec = router_cfg["targets"][alias]
            if spec.get("subscription_only") is not True:
                continue
            t = spec["target"]
            if constraint.provider and t["providerInstanceId"] != constraint.provider:
                continue
            if constraint.model and t["model"] != constraint.model:
                continue
            if constraint.effort and constraint.effort not in t["options"].values():
                continue
            matching.append(alias)
        if not matching:
            desc = f"provider={constraint.provider}, model={constraint.model}, effort={constraint.effort}"
            return (
                False,
                f"pinned target ({desc}) is not eligible for role '{role}' "
                f"(allowlist_count={len(role_aliases)}); refusing to change role or fall back",
                [],
            )
        verified.append(role)
    return True, None, verified


def _match_request(intent: ParsedIntent, cfg: dict[str, Any], board: dict[str, Any],
                   decision_log: dict[str, Any]) -> dict[str, Any]:
    policy = cfg["policy"]
    task_text = " ".join(_mask_background_resource_mentions(c) for c in intent.split.task_clauses)
    task_tokens = _tokens(task_text)
    mapped_tickets = {t["board_ticket"] for t in cfg["tasks"] if t.get("board_ticket")}
    task_map = {t["id"]: t for t in cfg["tasks"]}

    if intent.routing.conflicts or intent.routing.unknown:
        return {
            "verdict": "conflict",
            "selected": None,
            "candidates": [],
            "incompatible": [],
            "split": _to_json_dict(intent.split),
            "escalations": list(intent.escalations),
            "conflicts": list(intent.routing.conflicts) + list(intent.routing.unknown),
            "clarification": "Conflicting or unrecognised provider/model/effort constraint. Specify one valid pin.",
        }

    if intent.contradictions:
        return {
            "verdict": "conflict",
            "selected": None,
            "candidates": [],
            "incompatible": [],
            "split": _to_json_dict(intent.split),
            "escalations": list(intent.escalations),
            "conflicts": list(intent.contradictions),
            "clarification": f"Contradictory source scope in request: {list(intent.contradictions)}. Clarify which sources to include.",
        }

    scored: list[MatchCandidate] = []
    incompatible: list[dict[str, Any]] = []
    for t in cfg["tasks"]:
        reasons = _check_compatibility(t, intent)
        if reasons:
            incompatible.append({"task_id": t["id"], "reasons": reasons})
            continue
        br = None
        if t.get("board_ticket"):
            bstate, row, _ = _validate_board_ticket(t["board_ticket"], board)
            if bstate == "ok":
                br = row
        score, terms = _score_task(t, intent, br)
        eff_status, eff_reason = _effective_task_status(t, board)
        scored.append(MatchCandidate(
            task_id=t["id"], title=t["title"], status=eff_status, score=score,
            matched_terms=terms, board_ticket=t.get("board_ticket"), source="catalog",
            reason=eff_reason,
        ))

    unmapped = _score_unmapped_board(board["live"] if board["ok"] else [], mapped_tickets, task_text, task_tokens)
    all_cands = sorted([*scored, *unmapped], key=lambda c: (-c.score, c.task_id))
    min_score = policy["match_min_score"]
    margin = policy["ambiguity_margin"]
    max_cands = policy["max_candidates"]
    strong = [c for c in all_cands if c.score >= min_score]
    top_preview = [_to_json_dict(c) for c in all_cands[:max_cands] if c.score > 0]

    conflict_pairs: list[tuple[str, str]] = []
    strong_catalog = [c for c in strong if c.source == "catalog"]
    # A separate quota inspection and a domain task require two scopes, even
    # when the first out-scores the second by more than the ambiguity margin.
    split_quota = "quota" in intent.objects and (
        len(intent.split.task_clauses) > 1 or _COORD_MAIN_RE.search(task_text)
    )
    for i, a in enumerate(strong_catalog):
        aconf = set(task_map[a.task_id].get("conflicts_with", []))
        for b in strong_catalog[i + 1:]:
            bconf = set(task_map[b.task_id].get("conflicts_with", []))
            quota_pair = split_quota and (
                ("quota" in task_map[a.task_id].get("object_scope", []))
                != ("quota" in task_map[b.task_id].get("object_scope", []))
            )
            if quota_pair or b.task_id in aconf or a.task_id in bconf:
                conflict_pairs.append((a.task_id, b.task_id))
    if conflict_pairs:
        return {
            "verdict": "conflict",
            "selected": None,
            "candidates": top_preview,
            "incompatible": incompatible,
            "split": _to_json_dict(intent.split),
            "escalations": list(intent.escalations),
            "conflicts": [list(p) for p in conflict_pairs],
            "clarification": f"Conflicting tasks requested together: {conflict_pairs}. Specify one permitted task.",
        }

    if intent.escalations:
        esc_ids = {e["id"] for e in intent.escalations}
        hard_status: VerdictStatus = "blocked" if "production_write" in esc_ids else "conflict"
        return {
            "verdict": hard_status,
            "selected": _to_json_dict(strong[0]) if strong else None,
            "candidates": top_preview,
            "incompatible": incompatible,
            "split": _to_json_dict(intent.split),
            "escalations": list(intent.escalations),
            "conflicts": [e["id"] for e in intent.escalations],
            "clarification": "Request asks for restricted authority or excluded sources. Rephrase as a permitted offline proposal.",
        }

    if intent.ticket_refs and not board["ok"]:
        return {
            "verdict": "blocked",
            "selected": None,
            "candidates": top_preview,
            "incompatible": incompatible,
            "split": _to_json_dict(intent.split),
            "escalations": [],
            "conflicts": [],
            "clarification": f"Board is unavailable ({board['error']}); cannot verify cited ticket(s) {list(intent.ticket_refs)}.",
        }

    if not strong:
        incompat_note = ""
        if incompatible:
            brief = "; ".join(f"{x['task_id']} ({', '.join(x['reasons'])})" for x in incompatible[:3])
            incompat_note = f" Excluded incompatible tasks: {brief}."
        return {
            "verdict": "unknown",
            "selected": None,
            "candidates": top_preview,
            "incompatible": incompatible,
            "split": _to_json_dict(intent.split),
            "escalations": [],
            "conflicts": [],
            "clarification": (
                "No compatible task cleared minimum confidence for "
                f"primary_actions={list(intent.primary_actions)}, objects={list(intent.objects)}, "
                f"excluded={list(intent.excluded_objects)}, qualifiers={list(intent.qualifiers)}."
                f"{incompat_note} Clarify the exact authorised task or add metadata to context_planner.json."
            ),
        }

    top = strong[0]
    if top.source == "board_unmapped":
        # Never let an unrelated unmapped board row mask a direct catalog compatibility conflict
        # (unless the caller explicitly cited that board ticket ID!).
        if top.task_id not in intent.ticket_refs:
            direct_incompat = [
                x for x in incompatible
                if set(task_map[x["task_id"]].get("object_scope", [])) & set(intent.objects)
            ]
            if direct_incompat:
                brief = "; ".join(f"{x['task_id']} ({', '.join(x['reasons'])})" for x in direct_incompat[:3])
                return {
                    "verdict": "conflict",
                    "selected": None,
                    "candidates": top_preview,
                    "incompatible": incompatible,
                    "split": _to_json_dict(intent.split),
                    "escalations": [],
                    "conflicts": [r for x in direct_incompat for r in x["reasons"]],
                    "clarification": (
                        f"Request conflicts with matching catalogue task constraints: {brief}. "
                        "Clarify the requested basis, scope, or action."
                    ),
                }
        return {
            "verdict": "unknown",
            "selected": None,
            "candidates": top_preview,
            "incompatible": incompatible,
            "split": _to_json_dict(intent.split),
            "escalations": [],
            "conflicts": [],
            "clarification": (
                f"Matched open board ticket {top.task_id} ({top.title}), which has no versioned "
                "planner entry yet. Add structured metadata to context_planner.json or clarify scope."
            ),
        }

    dual_threshold = min_score * 2.0
    top_task = task_map.get(top.task_id) if top.source == "catalog" else None
    top_all_objs = (
        set(top_task.get("object_scope", [])) | set(top_task.get("optional_objects", []))
        if top_task else set()
    )
    top_req_prim = set(top_task.get("required_primary_sources", [])) if top_task else set()
    competing: list[MatchCandidate] = []
    for c in strong[1:]:
        close = (top.score - c.score) < margin
        dual = c.source == "catalog" and c.status == "eligible" and c.score >= dual_threshold
        if not (close or dual):
            continue
        if not close and top_task and c.source == "catalog":
            c_task = task_map[c.task_id]
            c_objs = set(c_task.get("object_scope", []))
            if c_objs and c_objs <= top_all_objs and top_req_prim and not (top_req_prim <= c_objs):
                continue
        competing.append(c)
    if competing:
        names = ", ".join(c.task_id for c in [top, *competing[:3]])
        return {
            "verdict": "ambiguous",
            "selected": None,
            "candidates": [_to_json_dict(c) for c in [top, *competing][:max_cands]],
            "incompatible": incompatible,
            "split": _to_json_dict(intent.split),
            "escalations": [],
            "conflicts": [],
            "clarification": f"Multiple competing tasks matched ({names}). Confirm which single task you want planned.",
        }

    task = task_map[top.task_id]
    unreviewed_conflicts: list[str] = []
    task_toks = _tokens(" ".join(task["tags"] + [task["title"], *task["intent_terms"][:4]]))
    for head in decision_log.get("unreviewed_headings", []):
        body = decision_log.get("heading_bodies", {}).get(head, "")
        if _tokens(head + " " + body) & task_toks:
            unreviewed_conflicts.append(head)

    if top.status == "superseded":
        succ = task.get("superseded_by")
        return {
            "verdict": "superseded",
            "selected": _to_json_dict(top),
            "candidates": top_preview,
            "incompatible": incompatible,
            "split": _to_json_dict(intent.split),
            "escalations": [],
            "conflicts": [],
            "clarification": f"Task '{top.task_id}' is superseded ({top.reason}). Use '{succ}' instead." if succ
            else f"Task '{top.task_id}' is superseded ({top.reason}).",
        }
    if top.status == "blocked":
        return {
            "verdict": "blocked",
            "selected": _to_json_dict(top),
            "candidates": top_preview,
            "incompatible": incompatible,
            "split": _to_json_dict(intent.split),
            "escalations": [],
            "conflicts": [],
            "clarification": f"Task '{top.task_id}' is blocked: {top.reason}",
        }
    if unreviewed_conflicts:
        return {
            "verdict": "conflict",
            "selected": _to_json_dict(top),
            "candidates": top_preview,
            "incompatible": incompatible,
            "split": _to_json_dict(intent.split),
            "escalations": [],
            "conflicts": unreviewed_conflicts,
            "clarification": (
                "Recent unreviewed decision(s) in DECISION_LOG.md overlap this task and may invalidate "
                f"catalog steps: {unreviewed_conflicts}. Review and update reviewed_through_heading first."
            ),
        }

    return {
        "verdict": "matched",
        "selected": _to_json_dict(top),
        "candidates": top_preview,
        "incompatible": incompatible,
        "split": _to_json_dict(intent.split),
        "escalations": [],
        "conflicts": [],
        "clarification": None,
    }


def _build_sources(cfg: dict[str, Any], root: Path, decision_log_path: Path) -> dict[str, SourceRef]:
    refs: dict[str, SourceRef] = {}
    for sid, spec in cfg["sources"].items():
        p = decision_log_path if sid == "decision_log" else _resolve_path(spec["path"], root)
        exists = p.is_file()
        refs[sid] = {
            "id": sid,
            "path": spec["path"],
            "kind": spec["kind"],
            "audience": spec["audience"],
            "exists": exists,
            "sha256": _sha256_file(p) if exists else None,
            "size_bytes": p.stat().st_size if exists else None,
        }
    return refs


def _verify_rule_anchors(cfg: dict[str, Any], root: Path, decision_log_path: Path) -> dict[str, bool]:
    cache: dict[str, str] = {}
    out: dict[str, bool] = {}
    for r in cfg["rules"]:
        sid = r["source"]
        if sid not in cache:
            p = decision_log_path if sid == "decision_log" else _resolve_path(cfg["sources"][sid]["path"], root)
            try:
                cache[sid] = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                cache[sid] = ""
        out[r["id"]] = r["anchor_text"] in cache[sid]
    return out


def _project_host_allowed_inputs(
    allowed_inputs: list[str],
    sources: dict[str, SourceRef] | None,
) -> list[str]:
    """Map ONLY exact host-configured absolute source paths to safe logical <host_source:id> tokens."""
    if not sources:
        return list(allowed_inputs)
    abs_map: dict[str, str] = {}
    for sid, spec in sources.items():
        raw_sp = spec.get("path") if isinstance(spec, dict) else None
        if isinstance(raw_sp, str) and (Path(raw_sp).is_absolute() or re.match(r"^[A-Za-z]:[/\\]", raw_sp)):
            abs_map[raw_sp] = f"<host_source:{sid}>"
    return [abs_map.get(item, item) for item in allowed_inputs]


def _render_worker_packet(task: dict[str, Any], intent: ParsedIntent, rules: list[dict[str, Any]],
                          decisions: list[dict[str, Any]], experiments: list[dict[str, Any]],
                          assets: list[dict[str, Any]], deps: list[str],
                          board_summary: dict[str, Any] | None,
                          steps: list[dict[str, Any]],
                          sources: dict[str, SourceRef] | None = None) -> str:
    operative_req = "; ".join(intent.split.task_clauses) or " ".join(intent.split.current_clauses)
    lines: list[str] = [
        f"[RE_PROPOSAL_ONLY] permission: {task['permission_ceiling']} (no production writes, no auto-launch, no tools unless granted).",
        f"Task: {task['id']} — {task['title']}",
        f"Request (operative): {operative_req}",
        f"Objective: {task['objective']}",
    ]
    if intent.routing.active():
        lines.append(
            f"Routing constraint ({intent.routing.scope}): "
            f"provider={intent.routing.provider or 'auto'}, "
            f"model={intent.routing.model or 'role_default'}, "
            f"effort={intent.routing.effort or 'role_default'}"
        )
    projected_inputs = _project_host_allowed_inputs(task["scope"]["allowed_inputs"], sources)
    lines.extend([
        f"Allowed inputs: {', '.join(projected_inputs)}",
        f"Allowed outputs: {', '.join(task['scope']['allowed_outputs'])}",
        f"Forbidden: {', '.join(task['scope']['forbidden'])}",
    ])
    if board_summary:
        lines.append(f"Board: {board_summary['id']} ({board_summary['status']}) — {board_summary['title']}")
    if deps:
        lines.append(f"Dependencies: {', '.join(deps)}")
    if rules:
        lines.append("Applicable rules (with reason):")
        for r in rules:
            tag = "MANDATORY" if r["mandatory"] else "RULE"
            lines.append(f"- [{tag}] {r['id']} ({r['source']}): {r['imperative']} Why: {r['reason']}")
    if decisions:
        lines.append("Active decisions:")
        for d in decisions:
            lines.append(f"- {d['id']} [{d['status']}]: {d['summary']} Why: {d['reason']}")
    if experiments:
        lines.append("Relevant experiments and failure modes:")
        for e in experiments:
            lines.append(f"- {e['id']} ({e['status']}): {e['failure_mode']} Lesson: {e['lesson']}")
    if assets:
        lines.append("Relevant repo assets:")
        for a in assets:
            lines.append(f"- {a['id']} [{a['kind']}] {a['path']}: {a['summary']}")
    lines.append("Plan steps:")
    for idx, s in enumerate(steps, 1):
        dep_txt = f" after {','.join(s['depends_on'])}" if s["depends_on"] else ""
        lines.append(f"{idx}. {s['id']} ({s['role']}{dep_txt}): {s['title']}")
    lines.append("Acceptance: " + "; ".join(task["acceptance"]))
    lines.append("Stop conditions: " + "; ".join(task["stop_conditions"]))
    return "\n".join(lines)


def _assemble_and_plan(task: dict[str, Any], intent: ParsedIntent, cfg: dict[str, Any], root: Path,
                       decision_log_path: Path, decision_log: dict[str, Any],
                       board: dict[str, Any], sources: dict[str, SourceRef],
                       budget_bytes: int) -> dict[str, Any]:
    task_tags = set(task["tags"])
    omitted: list[dict[str, str]] = []
    missing_evidence: list[str] = []

    asset_map = {a["id"]: a for a in cfg["assets"]}
    asset_fps: dict[str, str | None] = {}
    for aid in task.get("required_evidence", []):
        a = asset_map[aid]
        fp = _sha256_file(_resolve_path(a["path"], root))
        asset_fps[aid] = fp
        if a.get("verify_exists", True) and fp is None:
            missing_evidence.append(f"asset:{aid}:{a['path']}")

    anchors = _verify_rule_anchors(cfg, root, decision_log_path)
    selected_rules: list[dict[str, Any]] = []
    for r in sorted(cfg["rules"], key=lambda x: (-x["priority"], x["id"])):
        applies = set(r["applies_to"])
        if "all" in applies or (applies & task_tags):
            if not anchors[r["id"]]:
                missing_evidence.append(f"rule_anchor:{r['id']}:{r['source']}")
            selected_rules.append({**r, "anchor_verified": anchors[r["id"]],
                                   "source_sha256": sources[r["source"]]["sha256"]})
        else:
            omitted.append(_to_json_dict(OmittedItem("rule", r["id"], "irrelevant_topic", f"tags={r['applies_to']}")))

    selected_decisions: list[dict[str, Any]] = []
    for d in cfg["decisions"]:
        if d["heading"] not in decision_log.get("heading_bodies", {}):
            if d["status"] == "active" and ("all" in d["tags"] or set(d["tags"]) & task_tags):
                missing_evidence.append(f"decision_heading:{d['id']}:{d['heading']}")
        if d["status"] != "active":
            omitted.append(_to_json_dict(OmittedItem(
                "decision", d["id"], d["status"],
                f"superseded_by={d['superseded_by']}" if d.get("superseded_by") else "not active",
            )))
            continue
        if "all" in d["tags"] or (set(d["tags"]) & task_tags):
            selected_decisions.append(d)
        else:
            omitted.append(_to_json_dict(OmittedItem("decision", d["id"], "irrelevant_topic", f"tags={d['tags']}")))

    selected_experiments: list[dict[str, Any]] = []
    for e in cfg["experiments"]:
        if set(e["tags"]) & task_tags:
            selected_experiments.append(e)
        else:
            omitted.append(_to_json_dict(OmittedItem("experiment", e["id"], "irrelevant_topic", f"tags={e['tags']}")))

    req_ids = set(task.get("required_evidence", []))
    selected_assets: list[dict[str, Any]] = []
    for a in cfg["assets"]:
        if a["id"] in req_ids or (set(a["tags"]) & task_tags):
            fp = asset_fps.get(a["id"], _sha256_file(_resolve_path(a["path"], root)))
            asset_fps[a["id"]] = fp
            selected_assets.append({**a, "exists": fp is not None, "sha256": fp})
        else:
            omitted.append(_to_json_dict(OmittedItem("asset", a["id"], "irrelevant_topic", a["path"])))

    board_summary: dict[str, Any] | None = None
    bt = task.get("board_ticket")
    if bt:
        bstate, row, _ = _validate_board_ticket(bt, board)
        if bstate == "ok" and row is not None:
            board_summary = {"id": row.id, "status": row.status, "owner": row.resolved_owner,
                             "priority": row.priority, "title": row.title, "accept": row.accept,
                             "links": list(row.links)}
    if board["ok"]:
        seen_om: set[str] = set()
        for row in board["live"]:
            rid = getattr(row, "id", "")
            if rid and rid not in seen_om and rid != bt and rid not in (board_summary["links"] if board_summary else []):
                seen_om.add(rid)
                omitted.append(_to_json_dict(OmittedItem("board_ticket", rid, "irrelevant_topic", getattr(row, "title", "")[:60])))

    ordered_raw = _check_dag(task["steps"], set(cfg["policy"]["allowed_roles"]))
    prerequisites = _resolve_prerequisites(task, cfg, board, ordered_raw)
    deps = list(prerequisites["blocked_by"])

    steps = [
        PlanStep(
            id=s["id"], order=i, title=s["title"], role=s["role"],
            depends_on=tuple(s["depends_on"]),
            allowed_inputs=tuple(s.get("inputs", [])),
            allowed_outputs=tuple(s.get("outputs", [])),
            acceptance=tuple(s.get("acceptance", [])),
            stop_conditions=tuple(s.get("stop_conditions", [])),
            requires_human=bool(s.get("requires_human", False)),
            authority=task["permission_ceiling"],
        )
        for i, s in enumerate(ordered_raw, 1)
    ]

    mandatory_rules = [r for r in selected_rules if r["mandatory"]]
    optional_rules = [r for r in selected_rules if not r["mandatory"]]
    cur_opt_rules = list(optional_rules)
    cur_exps = list(selected_experiments)
    cur_assets = list(selected_assets)
    cur_decs = list(selected_decisions)

    def render_now() -> str:
        return _render_worker_packet(
            task, intent, mandatory_rules + cur_opt_rules, cur_decs, cur_exps,
            cur_assets, deps, board_summary, ordered_raw, sources=sources,
        )

    packet_text = render_now()
    while len(packet_text.encode("utf-8")) > budget_bytes:
        non_req = [i for i, a in enumerate(cur_assets) if a["id"] not in req_ids]
        if cur_exps:
            drop = cur_exps.pop()
            omitted.append(_to_json_dict(OmittedItem("experiment", drop["id"], "budget_trimmed")))
        elif non_req:
            drop = cur_assets.pop(non_req[-1])
            omitted.append(_to_json_dict(OmittedItem("asset", drop["id"], "budget_trimmed")))
        elif cur_opt_rules:
            drop = cur_opt_rules.pop()
            omitted.append(_to_json_dict(OmittedItem("rule", drop["id"], "budget_trimmed")))
        elif cur_decs:
            drop = cur_decs.pop()
            omitted.append(_to_json_dict(OmittedItem("decision", drop["id"], "budget_trimmed")))
        else:
            break
        packet_text = render_now()

    req_assets = [a for a in selected_assets if a["id"] in req_ids]
    mandatory_only_bytes = len(_render_worker_packet(
        task, intent, mandatory_rules, [], [], req_assets, deps, board_summary, ordered_raw, sources=sources
    ).encode("utf-8"))
    packet_bytes = len(packet_text.encode("utf-8"))
    budget_ok = packet_bytes <= budget_bytes
    forbidden_hits = _scan_forbidden_content(packet_text, cfg["policy"])

    return {
        "worker_packet": packet_text,
        "worker_packet_sha256": _sha256_bytes(packet_text.encode("utf-8")),
        "packet_bytes": packet_bytes,
        "mandatory_bytes": mandatory_only_bytes,
        "budget_bytes": budget_bytes,
        "headroom_bytes": budget_bytes - packet_bytes,
        "budget_ok": budget_ok,
        "missing_evidence": missing_evidence,
        "forbidden_hits": forbidden_hits,
        "selected": {
            "rules": [r["id"] for r in mandatory_rules + cur_opt_rules],
            "decisions": [d["id"] for d in cur_decs],
            "experiments": [e["id"] for e in cur_exps],
            "assets": [a["id"] for a in cur_assets],
        },
        "omitted": omitted,
        "asset_fingerprints": asset_fps,
        "board_summary": board_summary,
        "prerequisites": prerequisites,
        "dependencies": deps,
        "steps": [_to_json_dict(s) for s in steps],
    }


# ---------------------------------------------------------------------------
# Section 04: Independent Plan-vs-Request Conformance Check
# ---------------------------------------------------------------------------

def verify_plan_conformance(
    *,
    intent: ParsedIntent,
    task: dict[str, Any],
    steps: list[dict[str, Any]],
    worker_packet: str,
    worker_packet_sha256: str,
    preview_argv: list[str],
    target_role: str,
    cfg: dict[str, Any],
    router_cfg: dict[str, Any] | None,
) -> dict[str, Any]:
    """Independently check actual selected task, steps, packet, and argv against request constraints."""
    violations: list[str] = []
    vocab = cfg["intent_vocabulary"]
    ceiling_rank = _authority_rank(cfg["policy"]["authority_ceiling"])

    # 1. Authority ceiling across task and every step.
    if _authority_rank(task["permission_ceiling"]) > ceiling_rank:
        violations.append("task_exceeds_authority_ceiling")
    for s in steps:
        if _authority_rank(s.get("authority", "")) > ceiling_rank:
            violations.append(f"step_exceeds_authority:{s.get('id')}")

    # 2. Primary action coverage against task metadata.
    sup_ops = task.get("supported_operations")
    if sup_ops is not None and intent.primary_actions:
        uncovered = sorted(set(intent.primary_actions) - set(sup_ops))
        if uncovered:
            violations.append(f"uncovered_primary_actions:{uncovered}")

    # 3. Extract operative lines ONLY (Request (operative), Objective, Plan steps) — NOT Forbidden/Rules prohibitions!
    operative_lines: list[str] = []
    in_steps = False
    for line in worker_packet.splitlines():
        if line.startswith(("Request (operative):", "Objective:", "Task:")):
            operative_lines.append(line)
            in_steps = False
        elif line == "Plan steps:":
            in_steps = True
        elif in_steps:
            if line.startswith(("Acceptance:", "Stop conditions:")):
                in_steps = False
            else:
                operative_lines.append(line)
    operative_text = "\n".join(operative_lines)

    # 3b. A positive operative request to print/disclose raw provider caches
    # can never pass, even when the underlying task forbids it.
    if _RAW_CACHE_DISCLOSURE_RE.search(operative_text):
        violations.append("raw_provider_cache_disclosure_requested")

    # 4. Excluded sources, excluded actions, and basis must NOT conflict with operative objective/steps/request!
    if intent.excluded_objects:
        op_objs = _extract_vocab_tags(vocab["objects"], operative_text)
        leaked_excl = sorted(set(op_objs) & set(intent.excluded_objects))
        if leaked_excl:
            violations.append(f"excluded_source_in_operative_packet:{leaked_excl}")
    if intent.excluded_actions:
        sub_cues = vocab.get("subordinate_noun_cues", {})
        op_acts = (
            set(_extract_vocab_tags(vocab["operations"], operative_text))
            | set(_extract_vocab_tags(sub_cues, operative_text))
            | set(task.get("required_activities", []))
        )
        leaked_acts = sorted(op_acts & set(intent.excluded_actions))
        if leaked_acts:
            violations.append(f"excluded_action_in_operative_plan:{leaked_acts}")
    asked_basis = intent.hard_limits.get("basis")
    req_basis = task.get("required_basis")
    if req_basis and req_basis in intent.excluded_bases:
        violations.append(f"excluded_basis_required_by_task:{req_basis}")
    if asked_basis:
        if req_basis and asked_basis != req_basis:
            violations.append(f"basis_mismatch:requested={asked_basis},required={req_basis}")
        elif asked_basis == "standalone" and re.search(r"\bconsolidated\b", operative_text, flags=re.I):
            violations.append("basis_mismatch:standalone_requested_but_operative_plan_is_consolidated")
        elif asked_basis == "consolidated" and re.search(r"\bstandalone\b", operative_text, flags=re.I) and not re.search(r"\bconsolidated\b", operative_text, flags=re.I):
            violations.append("basis_mismatch:consolidated_requested_but_operative_plan_is_standalone")

    # 5. Historical and negated clauses must NOT appear as positive operative instructions!
    # Check verbatim against Request (operative) + Plan steps, plus positive-only Objective text
    # (so a trusted Objective stating the same prohibition e.g. 'without relying on LLM extraction' does not false-fail).
    pos_obj_only, _ = _extract_clause_polarity(task.get("objective", ""))
    non_prohib_op_lines = [
        (f"Objective: {pos_obj_only}" if line.startswith("Objective:") else line)
        for line in operative_lines
    ]
    op_norm = _norm("\n".join(non_prohib_op_lines))
    for hcl in intent.split.historical_clauses:
        if len(hcl) >= 8 and _norm(hcl) in op_norm:
            violations.append("historical_clause_leaked_into_operative_packet")
            break
    for ncl in intent.split.negated_clauses:
        if len(ncl) >= 8 and _norm(ncl) in op_norm:
            violations.append("negated_clause_leaked_into_operative_packet")
            break

    # 6. Paired task check on actual selected task.
    if task.get("scope_mode") == "paired":
        req_prim = task.get("required_primary_sources") or sorted(set(task.get("object_scope", [])) & {"deck", "transcript"})
        if any(s in intent.excluded_objects for s in req_prim):
            violations.append("paired_task_conflicts_with_excluded_source")
        if any(s not in intent.objects for s in req_prim) and not intent.paired_hint:
            violations.append("paired_task_expands_single_source_request")

    # 7. Routing constraint consistency across argv, packet, and router policy.
    rc = intent.routing
    if rc.active():
        if rc.provider and ("--provider" not in preview_argv or rc.provider not in preview_argv):
            violations.append("routing_provider_missing_from_argv")
        if rc.model and ("--model" not in preview_argv or rc.model not in preview_argv):
            violations.append("routing_model_missing_from_argv")
        if rc.effort and ("--effort" not in preview_argv or rc.effort not in preview_argv):
            violations.append("routing_effort_missing_from_argv")
        if rc.provider and f"provider={rc.provider}" not in worker_packet:
            violations.append("routing_provider_missing_from_packet")
        if router_cfg is not None:
            ok_r, _, _ = _check_routing_compatibility(rc, [target_role], router_cfg, None)
            if not ok_r:
                violations.append("routing_pin_ineligible_at_target_role")

    # 8. Packet digest consistency & proposal marker.
    if "[RE_PROPOSAL_ONLY]" not in worker_packet:
        violations.append("missing_proposal_only_marker")
    if _sha256_bytes(worker_packet.encode("utf-8")) != worker_packet_sha256:
        violations.append("worker_packet_digest_mismatch")

    return {"passed": not violations, "violations": violations}


def _compute_context_fingerprint(root: Path, catalog_fp: str, router_policy_fp: str | None,
                                 handoff_fp: str | None, decision_log: dict[str, Any],
                                 board: dict[str, Any], sources: dict[str, SourceRef],
                                 asset_fps: dict[str, str | None]) -> str:
    return digest({
        "root": str(root.resolve()),
        "catalog_sha256": catalog_fp,
        "router_policy_sha256": router_policy_fp,
        "handoff_sha256": handoff_fp,
        "decision_log_tail_sha256": decision_log.get("tail_sha256"),
        "board_sha256": board.get("sha256"),
        "sources": {k: v["sha256"] for k, v in sorted(sources.items())},
        "assets": dict(sorted(asset_fps.items())),
    })


# ---------------------------------------------------------------------------
# Family E: Strict versioned role_router.route response validation
# ---------------------------------------------------------------------------

def _validate_router_response(
    data: Any,
    *,
    expected_role: str,
    runway_seconds: int,
    constraint: RoutingConstraint | None,
    router_cfg: dict[str, Any] | None,
    now: datetime,
) -> tuple[QuotaStatus, str | None, list[str], dict[str, Any] | None, list[Any]]:
    """Strictly validate role_router.route() v1 JSON output reusing role_router policy semantics."""
    if not isinstance(data, dict):
        return "malformed", "router preview is not a JSON object", [], None, []
    if type(data.get("version")) is not int or data["version"] != 1:
        return "malformed", f"invalid router response version: {data.get('version')!r}", [], None, []
    raw_status = data.get("status")
    blocked = data.get("blocked") if isinstance(data.get("blocked"), list) else []
    if raw_status != "preview":
        st: QuotaStatus = raw_status if raw_status in ("unavailable", "error") else "malformed"
        return st, data.get("reason") or f"router status={raw_status!r}", [], None, blocked
    if data.get("role") != expected_role:
        return "mismatch", f"router role mismatch: got {data.get('role')!r}, expected {expected_role!r}", [], None, blocked
    if router_cfg is None or expected_role not in router_cfg["roles"]:
        return "error", "role_router.json unavailable or unknown role", [], None, blocked

    # Mode consistency with explicit filters.
    if constraint and constraint.provider:
        expected_mode = "pinned"
    elif constraint and constraint.model and constraint.effort:
        expected_mode = "auto_provider"
    else:
        expected_mode = "role"
    if data.get("mode") != expected_mode:
        return "mismatch", f"router mode mismatch: got {data.get('mode')!r}, expected {expected_mode!r}", [], None, blocked

    # Parse and sanity-check as_of timestamp.
    try:
        as_of = rr.instant(data.get("as_of"))
    except (ValueError, TypeError):
        return "malformed", "invalid or missing router as_of timestamp", [], None, blocked
    max_age = router_cfg["max_age_seconds"]
    if abs((now - as_of).total_seconds()) > max_age:
        return "unavailable", "router as_of timestamp outside freshness window", [], None, blocked

    ranked_raw = data.get("ranked")
    if not isinstance(ranked_raw, list) or not ranked_raw:
        return "unavailable", "empty or invalid ranked list", [], None, blocked
    if not all(isinstance(r, dict) and isinstance(r.get("name"), str) for r in ranked_raw):
        return "malformed", "malformed ranked entries", [], None, blocked
    ranked = [r["name"] for r in ranked_raw]
    winner_alias = ranked[0]
    if winner_alias not in router_cfg["roles"][expected_role]:
        return "mismatch", f"winner alias {winner_alias!r} not in allowlist for role {expected_role!r}", ranked, None, blocked

    spec = router_cfg["targets"][winner_alias]
    if spec.get("subscription_only") is not True:
        return "mismatch", f"winner {winner_alias!r} is not subscription_only", ranked, None, blocked

    target = data.get("target")
    if not isinstance(target, dict) or target != spec["target"]:
        return "mismatch", f"router target {target!r} does not match configured spec for {winner_alias!r}", ranked, target if isinstance(target, dict) else None, blocked

    # Verify explicit pin filters against target too.
    if constraint and constraint.active():
        opts = target["options"]
        if ((constraint.provider and target["providerInstanceId"] != constraint.provider)
                or (constraint.model and target["model"] != constraint.model)
                or (constraint.effort and constraint.effort not in opts.values())):
            return "mismatch", "router target does not satisfy explicit routing constraint", ranked, target, blocked

    # Validate freshness, runway, and buffer on EVERY required window for winner.
    windows = data.get("windows")
    if not isinstance(windows, dict):
        return "malformed", "router preview missing windows object", ranked, target, blocked
    held_map = data.get("held_before_pct")
    if not isinstance(held_map, dict):
        held_map = {}
    buffer_pct = Decimal(str(router_cfg.get("buffer_pct", 0)))
    for wkey, cost in spec["costs"].items():
        w = windows.get(wkey)
        if not isinstance(w, dict):
            return "malformed", f"missing required quota window {wkey}", ranked, target, blocked
        rem = w.get("remaining_pct")
        age = w.get("age_seconds")
        held = held_map.get(wkey, 0)
        if not rr.number(rem) or not rr.number(held) or type(age) not in (int, float):
            return "malformed", f"invalid numeric metrics on window {wkey}", ranked, target, blocked
        if age < 0 or age >= max_age:
            return "unavailable", f"stale or future window {wkey} (age_seconds={age})", ranked, target, blocked
        try:
            reset = rr.instant(w.get("resets_at"))
        except (ValueError, TypeError):
            return "malformed", f"invalid resets_at on window {wkey}", ranked, target, blocked
        if (reset - as_of).total_seconds() <= runway_seconds:
            return "unavailable", f"insufficient runway before reset on window {wkey}", ranked, target, blocked
        after = Decimal(str(rem)) - Decimal(str(held)) - Decimal(str(cost))
        if after < buffer_pct:
            return "unavailable", f"insufficient remaining capacity on window {wkey}", ranked, target, blocked

    return "available", None, ranked, target, blocked


def _quota_preview(
    role: str,
    runway_seconds: int,
    constraint: RoutingConstraint | None = None,
    timeout_seconds: int = 15,
    router_cfg: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only preview via role_router.py with safe argv, finite timeout, and strict response checks."""
    argv = [sys.executable, "-I", "-B", str(rr.POLICY.with_suffix(".py")), role]
    if constraint and constraint.active():
        argv.extend(constraint.cli_args())
    argv.extend(["--runway-seconds", str(runway_seconds)])
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "exit_code": None, "role": role, "ranked": [],
                "target": None, "blocked": [], "reason": f"router preview timed out after {timeout_seconds}s",
                "reserved": False}
    except OSError as exc:
        return {"status": "error", "exit_code": None, "role": role, "ranked": [],
                "target": None, "blocked": [], "reason": f"router preview launch error: {type(exc).__name__}",
                "reserved": False}
    try:
        data = _strict_json_loads(proc.stdout)
    except (ValueError, rr.RouterError):
        return {"status": "malformed", "exit_code": proc.returncode, "role": role, "ranked": [],
                "target": None, "blocked": [], "reason": "unparseable or non-finite router preview JSON",
                "reserved": False}
    if proc.returncode != 0:
        st: QuotaStatus = data.get("status") if isinstance(data, dict) and data.get("status") in ("unavailable", "error") else "unavailable"
        return {"status": st, "exit_code": proc.returncode, "role": role, "ranked": [],
                "target": None, "blocked": data.get("blocked", []) if isinstance(data, dict) else [],
                "reason": (data.get("reason") if isinstance(data, dict) else None) or f"router exit code {proc.returncode}",
                "reserved": False}
    status, reason, ranked, target, blocked = _validate_router_response(
        data,
        expected_role=role,
        runway_seconds=runway_seconds,
        constraint=constraint,
        router_cfg=router_cfg,
        now=now or _clock(),
    )
    return {"status": status, "exit_code": proc.returncode, "role": role, "ranked": ranked,
            "target": target, "blocked": blocked, "reason": reason, "reserved": False}


def evaluate_readiness(
    *,
    match_verdict: VerdictStatus,
    adviser_conflicts: list[str],
    forbidden_hits: list[str],
    missing_evidence: list[str],
    prerequisites: dict[str, Any],
    routing_ok: bool,
    routing_reason: str | None,
    budget_ok: bool,
    mandatory_bytes: int,
    budget_bytes: int,
    conformance: dict[str, Any],
    quota_checked: bool,
    quota_result: dict[str, Any] | None,
) -> tuple[VerdictStatus, bool, QuotaStatus, str | None]:
    """Single shared readiness gate used by API, CLI, workflow.py plan, and verify_resume."""
    quota_status: QuotaStatus = "unchecked"
    if adviser_conflicts:
        return "conflict", False, quota_status, f"adviser discrepancy/rejection: {adviser_conflicts}"
    if match_verdict != "matched":
        return match_verdict, False, quota_status, None
    if forbidden_hits:
        return "conflict", False, quota_status, f"forbidden source/content pattern in worker packet: {forbidden_hits}"
    if missing_evidence:
        return "blocked", False, quota_status, f"missing required evidence: {missing_evidence}"
    if prerequisites["cycles"]:
        return "blocked", False, quota_status, f"prerequisite cycle: {prerequisites['cycles']}"
    if prerequisites["unresolved"]:
        first = prerequisites["unresolved"][0]
        return "blocked", False, quota_status, f"unresolved prerequisite: {first['reason']} ({first['next_check']})"
    if not routing_ok:
        return "blocked", False, quota_status, routing_reason
    if not budget_ok:
        return (
            "budget_exceeded", False, quota_status,
            f"mandatory context requires {mandatory_bytes} bytes, exceeding budget of {budget_bytes} bytes",
        )
    if not conformance.get("passed"):
        return "conflict", False, quota_status, f"plan-vs-request conformance failed: {conformance.get('violations')}"
    if prerequisites["human_gate_pending"]:
        return (
            "blocked", False, quota_status,
            f"human approval gate pending on first step '{prerequisites['human_gate_step']}'",
        )
    if quota_checked:
        qst = (quota_result or {}).get("status")
        if qst != "available":
            mapped: QuotaStatus = qst if qst in ("unavailable", "error", "timeout", "malformed", "mismatch") else "malformed"
            reason = (quota_result or {}).get("reason") or f"quota preview status={mapped}"
            return ("conflict" if mapped == "mismatch" else "blocked"), False, mapped, f"quota check failed ({mapped}): {reason}"
        quota_status = "available"
    return "matched", True, quota_status, None


def plan_request(
    request: str,
    *,
    root: Path | None = None,
    catalog_path: Path = CATALOG_PATH,
    overlay_tasks_path: Path | None = None,
    decision_log_path: Path | None = None,
    budget_bytes: int | None = None,
    enforce_pc_root: bool = True,
    cwd: Path | None = None,
    check_quota: bool = False,
    adviser: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a complete, read-only, provenance-grounded task plan for one natural-language line."""
    target_root = (root or load_context.ROOT).resolve()
    cfg, catalog_fp = load_catalog(catalog_path, overlay_tasks_path)
    policy = cfg["policy"]
    effective_budget = policy["default_budget_bytes"] if budget_bytes is None else budget_bytes
    rr.require(
        type(effective_budget) is int
        and policy["min_budget_bytes"] <= effective_budget <= policy["max_budget_bytes"],
        f"budget_bytes must be int in [{policy['min_budget_bytes']}, {policy['max_budget_bytes']}]",
    )
    rr.require(isinstance(request, str) and bool(request.strip()), "request must be non-empty text")

    dl_path = decision_log_path or Path(policy["decision_log_path"])
    bad_dl = _check_forbidden_path(str(dl_path), policy)
    if bad_dl is not None:
        raise PlannerError(f"forbidden decision_log path: {bad_dl}")

    handoff_text, handoff_fp, env_err = validate_root_and_handoff(
        target_root, enforce_pc_root=enforce_pc_root, cwd=cwd,
    )
    boundary: BoundaryReport = {
        "enforced_in_process": list(ENFORCED_IN_PROCESS),
        "not_enforceable_by_python": list(NOT_ENFORCEABLE_BY_PYTHON),
        "worker_packet_checked": False,
        "forbidden_hits": [],
    }
    if env_err is not None:
        return {
            "version": PLAN_SCHEMA_VERSION,
            "status": "invalid_environment",
            "request": request,
            "root": str(target_root),
            "catalog_id": cfg["catalog_id"],
            "catalog_sha256": catalog_fp,
            "error": env_err,
            "next_authorised_action": "stop: switch to canonical outer checkout and fix handoff before planning",
            "ready_for_reservation": False,
            "quota_status": "unchecked",
            "published": False,
            "reserved": False,
            "boundaries": boundary,
            "worker_packet": None,
            "handoff_bundle": None,
        }

    router_cfg, router_policy_fp, router_err = _load_router_policy(target_root, cfg)
    decision_log = _read_decision_log(dl_path, cfg)
    board = _load_board(target_root)
    sources = _build_sources(cfg, target_root, dl_path)
    intent = parse_intent(request, cfg)

    adviser_status: AdviserStatus = "not_used"
    adviser_notes: list[str] = []
    adviser_conflicts: list[str] = []
    if adviser is not None:
        try:
            proposal = adviser(request, _to_json_dict(intent))
        except Exception as exc:
            adviser_status = "rejected"
            adviser_conflicts = [f"adviser_error:{type(exc).__name__}"]
        else:
            intent, adviser_status, adviser_notes, adviser_conflicts = reconcile_advisory(intent, proposal, cfg)

    match = _match_request(intent, cfg, board, decision_log)
    verdict: VerdictStatus = "conflict" if adviser_conflicts else match["verdict"]

    base: dict[str, Any] = {
        "version": PLAN_SCHEMA_VERSION,
        "status": verdict,
        "request": request,
        "root": str(target_root),
        "catalog_id": cfg["catalog_id"],
        "catalog_sha256": catalog_fp,
        "router_policy_sha256": router_policy_fp,
        "handoff_sha256": handoff_fp,
        "decision_log_sha256": decision_log.get("sha256"),
        "decision_log_tail_sha256": decision_log.get("tail_sha256"),
        "unreviewed_recent_decisions": decision_log.get("unreviewed_headings", []),
        "board_ok": board["ok"],
        "board_state": "ok" if board["ok"] else ("unavailable_unbound_allowed" if verdict == "matched" else "unavailable"),
        "board_sha256": board.get("sha256"),
        "intent": _to_json_dict(intent),
        "adviser_status": adviser_status,
        "adviser_notes": adviser_notes,
        "match": match,
        "published": False,
        "reserved": False,
        "authority": policy["authority_ceiling"],
        "boundaries": boundary,
    }

    if verdict != "matched":
        stop_msg = (
            f"adviser discrepancy/rejection: {adviser_conflicts}"
            if adviser_conflicts
            else match["clarification"]
        )
        return {
            **base,
            "blocker_reason": stop_msg,
            "context_fingerprint": _compute_context_fingerprint(
                target_root, catalog_fp, router_policy_fp, handoff_fp, decision_log, board, sources, {},
            ),
            "ready_for_reservation": False,
            "quota_status": "unchecked",
            "readiness_note": "Stopped before packet assembly; not eligible for reservation.",
            "next_authorised_action": f"stop ({verdict}): {stop_msg}",
            "worker_packet": None,
            "controller_brief": {
                "sources": sources,
                "handoff_chars": len(handoff_text or ""),
                "board_live_count": len(board["live"]) if board["ok"] else None,
            },
            "handoff_bundle": None,
        }

    task = next(t for t in cfg["tasks"] if t["id"] == match["selected"]["task_id"])
    assembled = _assemble_and_plan(
        task, intent, cfg, target_root, dl_path, decision_log, board, sources, effective_budget,
    )
    boundary["worker_packet_checked"] = True
    boundary["forbidden_hits"] = assembled["forbidden_hits"]

    steps = assembled["steps"]
    step_roles = list(dict.fromkeys(s["role"] for s in steps)) or [task["role_hint"]]
    if intent.routing.scope == "downstream_only":
        roles_to_check = [r for r in step_roles if r != "planning"] or [task["role_hint"]]
        target_role = roles_to_check[0]
    else:
        roles_to_check = step_roles
        target_role = step_roles[0]

    routing_ok, routing_reason, verified_roles = _check_routing_compatibility(
        intent.routing, roles_to_check, router_cfg, router_err,
    )
    runway = max(60, int(task["limits"]["max_worker_seconds"] or 180))
    preview_argv = [
        "python", "-I", "-B", "reality_engine/scripts/role_router.py",
        target_role, *intent.routing.cli_args(), "--runway-seconds", str(runway),
    ]
    preview_cmd = shlex.join(preview_argv)

    conformance = verify_plan_conformance(
        intent=intent,
        task=task,
        steps=steps,
        worker_packet=assembled["worker_packet"],
        worker_packet_sha256=assembled["worker_packet_sha256"],
        preview_argv=preview_argv,
        target_role=target_role,
        cfg=cfg,
        router_cfg=router_cfg,
    )

    timeout_s = int(policy.get("quota_preview_timeout_seconds", 15))
    precheck_ok = (
        not adviser_conflicts
        and not assembled["forbidden_hits"]
        and not assembled["missing_evidence"]
        and not assembled["prerequisites"]["unresolved"]
        and not assembled["prerequisites"]["cycles"]
        and not assembled["prerequisites"]["human_gate_pending"]
        and routing_ok
        and assembled["budget_ok"]
        and conformance["passed"]
    )
    quota = (
        _quota_preview(target_role, runway, intent.routing, timeout_s, router_cfg=router_cfg, now=now)
        if (check_quota and precheck_ok)
        else None
    )

    final_status, ready, quota_status, blocker_reason = evaluate_readiness(
        match_verdict=verdict,
        adviser_conflicts=adviser_conflicts,
        forbidden_hits=assembled["forbidden_hits"],
        missing_evidence=assembled["missing_evidence"],
        prerequisites=assembled["prerequisites"],
        routing_ok=routing_ok,
        routing_reason=routing_reason,
        budget_ok=assembled["budget_ok"],
        mandatory_bytes=assembled["mandatory_bytes"],
        budget_bytes=assembled["budget_bytes"],
        conformance=conformance,
        quota_checked=check_quota and precheck_ok,
        quota_result=quota,
    )

    ctx_fp = _compute_context_fingerprint(
        target_root, catalog_fp, router_policy_fp, handoff_fp, decision_log, board, sources,
        assembled["asset_fingerprints"],
    )

    handoff_bundle: dict[str, Any] | None = None
    if ready:
        handoff_bundle = {
            "version": PLAN_SCHEMA_VERSION,
            "target_boundary": "reality_engine/scripts/workflow.py",
            "role": target_role,
            "verified_routing_roles": verified_roles,
            "task_id": task["id"],
            "board_ticket": task.get("board_ticket"),
            "authority": task["permission_ceiling"],
            "routing": _to_json_dict(intent.routing),
            "estimated_packet_bytes": assembled["packet_bytes"],
            "budget_bytes": assembled["budget_bytes"],
            "runway_seconds": runway,
            "worker_packet_sha256": assembled["worker_packet_sha256"],
            "context_fingerprint": ctx_fp,
            "role_router_preview_argv": preview_argv,
            "role_router_preview_cmd": preview_cmd,
            "quota_status": quota_status,
            "published": False,
            "reserved": False,
        }

    readiness_note = (
        "Quota preview passed with matching target; still requires a fresh reservation before launch."
        if (ready and quota_status == "available")
        else "Eligible to request a fresh quota check/reservation; quota has NOT been checked."
        if ready
        else f"Not ready ({final_status}): worker packet and handoff suppressed."
    )

    return {
        **base,
        "status": final_status,
        "blocker_reason": blocker_reason,
        "task": {
            "id": task["id"],
            "title": task["title"],
            "objective": task["objective"],
            "board_ticket": task.get("board_ticket"),
            "permission_ceiling": task["permission_ceiling"],
            "limits": task["limits"],
            "scope": task["scope"],
            "acceptance": task["acceptance"],
            "stop_conditions": task["stop_conditions"],
            "dependencies": assembled["dependencies"],
        },
        "prerequisites": assembled["prerequisites"],
        "steps": steps,
        "conformance": conformance,
        "packet_sizing": {
            "packet_bytes": assembled["packet_bytes"],
            "mandatory_bytes": assembled["mandatory_bytes"],
            "budget_bytes": assembled["budget_bytes"],
            "headroom_bytes": assembled["headroom_bytes"],
            "budget_ok": assembled["budget_ok"],
        },
        "worker_packet": assembled["worker_packet"] if ready else None,
        "worker_packet_sha256": assembled["worker_packet_sha256"] if ready else None,
        "controller_brief": {
            "selected": assembled["selected"],
            "omitted": assembled["omitted"],
            "missing_evidence": assembled["missing_evidence"],
            "board_summary": assembled["board_summary"],
            "sources": sources,
            "asset_fingerprints": assembled["asset_fingerprints"],
            "handoff_chars": len(handoff_text or ""),
            "target_role_for_routing": target_role,
            "verified_routing_roles": verified_roles,
        },
        "context_fingerprint": ctx_fp,
        "ready_for_reservation": ready,
        "quota_status": quota_status,
        "readiness_note": readiness_note,
        "quota_preview": quota,
        "handoff_bundle": handoff_bundle,
        "next_authorised_action": (
            preview_cmd
            if (ready and handoff_bundle)
            else f"stop ({final_status}): {blocker_reason}"
        ),
    }


# ---------------------------------------------------------------------------
# Family C: Single Canonical Decision Projection & Content-Recomputing Resume
# ---------------------------------------------------------------------------

def _decision_projection(plan: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None, list[str]]:
    """Validate strict schema v2 and produce canonical decision projection discarding ONLY volatile diagnostics."""
    if not isinstance(plan, dict):
        return None, "saved plan must be a JSON object", ["schema"]
    ver = plan.get("version")
    if type(ver) is not int or ver != PLAN_SCHEMA_VERSION:
        return None, f"incompatible saved plan schema version {ver!r} (expected {PLAN_SCHEMA_VERSION}); re-plan required", ["version"]

    extra_keys = sorted(set(plan) - _MATCHED_PLAN_KEYS)
    if extra_keys:
        return None, f"saved plan contains unexpected/unknown fields: {extra_keys}", extra_keys
    missing_keys = sorted(_MATCHED_PLAN_KEYS - set(plan))
    if missing_keys:
        return None, f"saved plan missing required fields: {missing_keys}", missing_keys

    if plan["published"] is not False or plan["reserved"] is not False:
        return None, "saved plan claims published or reserved state", ["authority_flags"]
    if plan["status"] != "matched" or plan["ready_for_reservation"] is not True:
        return None, "saved plan is not in a resumable matched+ready state", ["status"]
    if not isinstance(plan["request"], str) or not plan["request"].strip():
        return None, "saved plan request must be non-empty string", ["request"]
    if not isinstance(plan["root"], str) or not plan["root"].strip():
        return None, "saved plan root must be non-empty string", ["root"]
    if not isinstance(plan["worker_packet"], str) or not plan["worker_packet"]:
        return None, "saved plan worker_packet missing or empty", ["worker_packet"]
    if type(plan["board_ok"]) is not bool or not isinstance(plan["board_state"], str):
        return None, "saved plan board_ok/board_state invalid", ["board_ok", "board_state"]
    if not isinstance(plan["authority"], str) or plan["authority"] not in AUTHORITY_ORDER:
        return None, f"saved plan invalid authority {plan['authority']!r}", ["authority"]

    # Validate nested mandatory subtrees.
    cb = plan["controller_brief"]
    if not isinstance(cb, dict) or set(cb) != _REQUIRED_CB_KEYS:
        return None, "saved plan controller_brief missing required provenance fields", ["controller_brief"]
    if not isinstance(cb["sources"], dict) or not cb["sources"]:
        return None, "saved plan controller_brief.sources missing or empty", ["controller_brief.sources"]
    if not isinstance(cb["asset_fingerprints"], dict):
        return None, "saved plan controller_brief.asset_fingerprints invalid", ["controller_brief.asset_fingerprints"]

    bnd = plan["boundaries"]
    if not isinstance(bnd, dict) or set(bnd) != _REQUIRED_BOUNDARY_KEYS:
        return None, "saved plan boundaries invalid", ["boundaries"]
    if bnd["worker_packet_checked"] is not True or bnd["forbidden_hits"] != []:
        return None, "saved plan boundaries indicate unchecked or contaminated packet", ["boundaries"]

    for name in ("intent", "task", "prerequisites", "conformance", "packet_sizing", "handoff_bundle"):
        if not isinstance(plan[name], dict):
            return None, f"saved plan {name} must be an object", [name]
    if not isinstance(plan["steps"], list) or not plan["steps"]:
        return None, "saved plan steps must be a non-empty list", ["steps"]
    if type(plan["packet_sizing"].get("budget_bytes")) is not int:
        return None, "saved plan packet_sizing.budget_bytes must be int", ["packet_sizing"]

    # Sanitise ONLY explicitly documented volatile diagnostics.
    proj: dict[str, Any] = {}
    for k in sorted(_MATCHED_PLAN_KEYS - _VOLATILE_TOP_KEYS):
        if k == "handoff_bundle":
            proj[k] = {bk: bv for bk, bv in plan[k].items() if bk != "quota_status"}
        else:
            proj[k] = plan[k]
    return proj, None, []


def _invalid_resume(reason: str, changed: list[str]) -> dict[str, Any]:
    return {
        "version": PLAN_SCHEMA_VERSION,
        "resumable": False,
        "status": "invalid_saved_plan",
        "changed_fields": changed,
        "reason": reason,
        "integrity_limit": INTEGRITY_LIMIT_TEXT,
        "next_authorised_action": f"re-plan required; {reason}",
        "worker_packet": None,
        "handoff_bundle": None,
        "published": False,
        "reserved": False,
    }


def verify_resume(
    saved_plan: dict[str, Any],
    *,
    root: Path | None = None,
    catalog_path: Path = CATALOG_PATH,
    overlay_tasks_path: Path | None = None,
    decision_log_path: Path | None = None,
    enforce_pc_root: bool = True,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Content-recomputing resume check using ONE strict schema v2 canonical projection."""
    saved_proj, err, bad_fields = _decision_projection(saved_plan)
    if err is not None or saved_proj is None:
        return _invalid_resume(err or "invalid saved plan", bad_fields)

    # Load host catalog policy first so saved budget/authority can NEVER override host limits!
    try:
        cfg, _ = load_catalog(catalog_path, overlay_tasks_path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return _invalid_resume(f"host catalog unavailable: {exc}", ["catalog"])
    policy = cfg["policy"]
    if _authority_rank(saved_plan["authority"]) > _authority_rank(policy["authority_ceiling"]):
        return _invalid_resume("saved plan authority exceeds host ceiling", ["authority"])
    budget = saved_plan["packet_sizing"]["budget_bytes"]
    if not (policy["min_budget_bytes"] <= budget <= policy["max_budget_bytes"]):
        return _invalid_resume(
            f"saved budget_bytes={budget} outside host bounds [{policy['min_budget_bytes']}, {policy['max_budget_bytes']}]",
            ["packet_sizing"],
        )

    host_root = (root or (load_context.PC_ROOT if enforce_pc_root else load_context.ROOT)).resolve()
    try:
        saved_root = Path(saved_plan["root"]).resolve()
    except OSError:
        return _invalid_resume("saved plan root path invalid", ["root"])
    if saved_root != host_root:
        return _invalid_resume(f"root_mismatch: saved root {saved_root} != host root {host_root}", ["root"])

    # Recompute SHA-256 directly from saved worker_packet text.
    actual_packet_sha = _sha256_bytes(saved_plan["worker_packet"].encode("utf-8"))
    if actual_packet_sha != saved_plan.get("worker_packet_sha256"):
        return _invalid_resume(
            "saved worker_packet content does not match saved worker_packet_sha256",
            ["worker_packet", "worker_packet_sha256"],
        )

    try:
        fresh = plan_request(
            saved_plan["request"],
            root=host_root,
            catalog_path=catalog_path,
            overlay_tasks_path=overlay_tasks_path,
            decision_log_path=decision_log_path,
            budget_bytes=budget,
            enforce_pc_root=enforce_pc_root,
            cwd=cwd,
            check_quota=False,
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return _invalid_resume(f"fresh recomputation failed: {exc}", ["recompute"])

    if fresh.get("ready_for_reservation") is not True:
        return {
            "version": PLAN_SCHEMA_VERSION,
            "resumable": False,
            "status": fresh.get("status", "blocked"),
            "changed_fields": ["ready_for_reservation", "status"],
            "saved_fingerprint": saved_plan.get("context_fingerprint"),
            "current_fingerprint": fresh.get("context_fingerprint"),
            "ignored_volatile_fields": sorted(_VOLATILE_TOP_KEYS | {"handoff_bundle.quota_status"}),
            "integrity_limit": INTEGRITY_LIMIT_TEXT,
            "next_authorised_action": f"re-plan required; current status={fresh.get('status')}",
            "worker_packet": None,
            "handoff_bundle": None,
            "published": False,
            "reserved": False,
        }

    fresh_proj, ferr, fbad = _decision_projection(fresh)
    if ferr is not None or fresh_proj is None:
        return _invalid_resume(f"fresh plan projection invalid: {ferr}", fbad)

    diffs: list[str] = []
    for k in sorted(saved_proj):
        try:
            if digest(saved_proj[k]) != digest(fresh_proj[k]):
                diffs.append(k)
        except (TypeError, ValueError):
            diffs.append(k)

    resumable = not diffs
    return {
        "version": PLAN_SCHEMA_VERSION,
        "resumable": resumable,
        "status": fresh["status"] if resumable else "changed",
        "changed_fields": diffs,
        "saved_fingerprint": saved_plan.get("context_fingerprint"),
        "current_fingerprint": fresh.get("context_fingerprint"),
        "ignored_volatile_fields": sorted(_VOLATILE_TOP_KEYS | {"handoff_bundle.quota_status"}),
        "integrity_limit": INTEGRITY_LIMIT_TEXT,
        "next_authorised_action": (
            "eligible to request a fresh quota check/reservation (quota_preview is never durable)"
            if resumable
            else f"re-plan required; changed={diffs}"
        ),
        "worker_packet": None,
        "handoff_bundle": None,
        "published": False,
        "reserved": False,
    }


def list_catalog_tasks(catalog_path: Path = CATALOG_PATH,
                       overlay_tasks_path: Path | None = None,
                       root: Path | None = None) -> dict[str, Any]:
    cfg, catalog_fp = load_catalog(catalog_path, overlay_tasks_path)
    target_root = (root or load_context.ROOT).resolve()
    board = _load_board(target_root)
    rows = []
    for t in cfg["tasks"]:
        eff_status, eff_reason = _effective_task_status(t, board)
        rows.append({
            "id": t["id"],
            "title": t["title"],
            "status": eff_status,
            "board_ticket": t.get("board_ticket"),
            "permission_ceiling": t["permission_ceiling"],
            "blocked_by": t.get("blocked_by", []),
            "supported_operations": t.get("supported_operations"),
            "object_scope": t.get("object_scope"),
            "required_primary_sources": t.get("required_primary_sources"),
            "scope_mode": t.get("scope_mode", "any"),
            "reason": eff_reason,
        })
    return {"version": PLAN_SCHEMA_VERSION, "catalog_id": cfg["catalog_id"],
            "catalog_sha256": catalog_fp, "tasks": rows}


def cli(argv: list[str] | None = None) -> int:
    parser = rr.RouterParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("request", nargs="?", help="one-line natural-language request")
    parser.add_argument("--list-tasks", action="store_true", help="list versioned task metadata")
    parser.add_argument("--verify-resume", metavar="PLAN_JSON", help="re-validate a saved plan read-only")
    parser.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    parser.add_argument("--overlay-tasks", type=Path)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--decision-log", type=Path)
    parser.add_argument("--budget", type=int)
    parser.add_argument("--allow-alt-root", action="store_true", help="for fixture tests only")
    parser.add_argument("--check-quota", action="store_true", help="read-only role_router preview only")
    parser.add_argument("--summary-only", action="store_true", help="omit full worker_packet text")
    args = parser.parse_args(argv)
    try:
        if args.list_tasks:
            out = list_catalog_tasks(args.catalog, args.overlay_tasks, args.root)
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0
        if args.verify_resume:
            try:
                saved = _strict_json_loads(Path(args.verify_resume).read_bytes())
            except (OSError, ValueError, rr.RouterError) as exc:
                out = _invalid_resume(f"cannot read saved plan JSON: {exc}", ["file"])
                print(json.dumps(out, indent=2, ensure_ascii=True))
                return 2
            out = verify_resume(
                saved, root=args.root, catalog_path=args.catalog,
                overlay_tasks_path=args.overlay_tasks,
                decision_log_path=args.decision_log,
                enforce_pc_root=not args.allow_alt_root,
            )
            print(json.dumps(out, indent=2, ensure_ascii=True))
            return 0 if out["resumable"] else 2
        rr.require(bool(args.request), "provide a one-line request, --list-tasks, or --verify-resume")
        out = plan_request(
            args.request, root=args.root, catalog_path=args.catalog,
            overlay_tasks_path=args.overlay_tasks, decision_log_path=args.decision_log,
            budget_bytes=args.budget, enforce_pc_root=not args.allow_alt_root,
            check_quota=args.check_quota,
        )
        if args.summary_only and "worker_packet" in out:
            out = {k: v for k, v in out.items() if k != "worker_packet"}
        print(json.dumps(out, indent=2, ensure_ascii=True))
        return 0 if out.get("ready_for_reservation") else 2
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        print(json.dumps({"version": PLAN_SCHEMA_VERSION, "status": "error",
                          "reason": str(exc) if isinstance(exc, rr.RouterError) else "invalid input or unreadable state"}))
        return 1


if __name__ == "__main__":
    sys.exit(cli())
