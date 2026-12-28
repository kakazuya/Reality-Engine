"""Versioned acceptance contracts and closed registry of trusted pure-Python domain verifiers.

Responsibilities:
  - Derive a typed, versioned acceptance contract from trusted task metadata + current request
    + active plan at intake, mapping EVERY mandatory acceptance criterion, prohibition, and
    human gate before work is issued.
  - Provide a closed registry of trusted pure-Python verifiers (zero dynamic imports, zero eval,
    zero subprocesses, zero user-supplied code execution):
      * paired_filing_reconcile_v1: domain verifier for paired deck/transcript vs filing checks
        (paired cohort completeness, non-empty corroborated filings, recursive public schema &
        confidentiality validation, semantic concept->value->unit->basis->period->filing_id
        binding, exact Decimal 1% rule + zero handling, independent page-evidence check against
        unjustified omissions, grounded guidance, bounded page flags, strict blind reread).
      * scoped_regression_v1: domain verifier for selector-scoped golden regression checks
        (strict selector validation, before+after scope-field immutability, sparse-golden
        semantic/unit preservation on RIGHT rows, exact 1-to-1 derived diff rows matching actual
        before/after values, strict int reconciliation of every summary count).
      * declarative_json_v1: component-only numeric check (NEVER certifies domain tasks).
  - Separate public worker-visible input manifests from controller-pinned restricted evidence.
  - Enforce complete criterion coverage; surface uncovered or manual-only obligations explicitly
    as pending/unsupported rather than granting completion.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Literal

from reality_engine.scripts import decision_adapter as da
from reality_engine.scripts import role_router as rr
from reality_engine.scripts.workflow_context import digest

CONTRACT_VERSION = 1

CoverageStatus = Literal[
    "complete",
    "partial_manual",
    "uncovered",
    "unsupported_verifier",
    "component_only",
]

_INR_SCALE: dict[str, Decimal] = {
    "inr": Decimal("1"),
    "inr lakh": Decimal("100000"),
    "inr lakhs": Decimal("100000"),
    "inr million": Decimal("1000000"),
    "inr millions": Decimal("1000000"),
    "inr crore": Decimal("10000000"),
    "inr crores": Decimal("10000000"),
}

_FORWARD_CUE_RE = re.compile(
    r"\b(expect(?:s|ed|ing)?|guidance|outlook|target(?:s|ed|ing)?|forecast|projected|"
    r"aim(?:s|ing)?\s+to|plan(?:s|ning)?\s+to|next\s+(?:year|quarter|fy)|fy\s*\d{2,4}\s+guidance|"
    r"will\s+(?:grow|reach|deliver|achieve|expand)|on\s+track\s+to)\b",
    flags=re.I,
)

_CONDITION_CUE_RE = re.compile(
    r"\b(subject\s+to|assuming|provided(?:\s+that)?|depending\s+on|contingent\s+on|"
    r"barring|excluding|if\s+[a-z]|unless\s+[a-z]|in\s+the\s+event\s+of)\b",
    flags=re.I,
)

_HORIZON_CUE_RE = re.compile(
    r"\b(FY\s*\d{2,4}|Q[1-4]\s*FY\s*\d{2,4}|H[12]\s*FY\s*\d{2,4}|"
    r"next\s+(?:year|quarter|two\s+years|three\s+years)|20\d{2})\b",
    flags=re.I,
)

_CONSOLIDATED_BASIS_CUE_RE = re.compile(
    r"\b(consolidated|group\s+(?:basis|accounts|results|financial(?:s)?|highlights|statements))\b",
    flags=re.I,
)
_STANDALONE_BASIS_CUE_RE = re.compile(
    r"\b(standalone|stand-alone|unconsolidated|separate\s+financial\s+statements)\b",
    flags=re.I,
)

_CONFLICTING_PERIOD_RE = re.compile(
    r"\b(prior\s+year|previous\s+year|last\s+year|comparative|yoy|h1\s*fy|9m\s*fy|"
    r"nine\s+months|half\s+year|full\s+year\s+fy\d{2})\b",
    flags=re.I,
)

_UNIT_HEADER_RE = re.compile(
    r"(?:\(\s*(?:all\s+)?(?:amounts?\s+|figures?\s+)?in\s+([^)]{2,45})\)|"
    r"\b(?:amounts?|figures?)\s+in\s+((?:inr|rs\.?|usd|eur|gbp|\$|€|£)?\s*(?:crores?|cr\.?|millions?|mn|lakhs?|lacs?|billions?|bn|thousands?))\b|"
    r"\bin\s+((?:inr|rs\.?|usd|eur|gbp)\s+(?:crores?|cr\.?|millions?|mn|lakhs?|lacs?|billions?|bn|thousands?))\b)",
    flags=re.I,
)

_UNSUPPORTED_OBLIGATION_RE = re.compile(
    r"\b("
    r"(?:second|secondary|alternate|additional|another|third|dual|two)\s+(?:reference\s+)?baselines?|"
    r"compare\s+(?:\w+\s+){0,3}against\s+(?:a\s+)?(?:second|secondary|another|external|third)|"
    r"external\s+(?:database|api|service|oracle|benchmark|network|fx|vendor)|"
    r"cross[- ]?store|"
    r"(?:operator|human|manual|executive|legal|compliance)\s+(?:sign[- ]?off|signoff|approval|attestation|confirmation)|"
    r"pdf\s+(?:report|memo|certificate|export)|excel|xlsx|email|slack|webhook|sql\s+dump|parquet|"
    r"network\s+(?:calls?|access)|third[- ]?party"
    r")\b",
    flags=re.I,
)

_CANONICAL_OBLIGATIONS: dict[str, dict[str, dict[str, str]]] = {
    "paired_filing_reconcile_v1": {
        "prohibition": {
            "store writes": "prohibition_compliance",
            "live db loads": "prohibition_compliance",
            "board closure": "prohibition_compliance",
            "mixing paired sources of the same issuer in one worker packet": "source_boundary_isolation",
            "treating image-only pages as absent": "empty_short_pages_flagged",
            "post-cutoff document leakage": "full_coverage_no_cherry_picking",
            "emitting forward guidance as realised metrics": "entity_period_basis_unit_and_1pct_corroboration",
            "mismatched reporting basis before tolerance": "entity_period_basis_unit_and_1pct_corroboration",
        },
        "output": {
            "offline json extraction proposal": "full_coverage_no_cherry_picking",
            "independent blind reread verdict": "independent_blind_reread_verified",
            "basis-checked reconciliation report": "promised_reconciliation_report_complete",
            "intake warnings and worker_args": "controller_intake_routing",
            "sized non-overlapping packets": "source_boundary_isolation",
            "untrusted json rows": "full_coverage_no_cherry_picking",
            "independent verdict and basis check": "independent_blind_reread_verified",
        },
        "acceptance": {
            "financial line, entity, period, and consolidated basis verified before applying 1% tolerance": "entity_period_basis_unit_and_1pct_corroboration",
            "literal single-page quote and pdf page index checked for every non-null row": "literal_page_and_quote_evidence",
            "empty and short deck pages flagged for visual review rather than marked absent": "empty_short_pages_flagged",
            "no unacknowledged missed reset window for pinned route": "controller_intake_routing",
            "each packet <= budget; paired sources isolated": "source_boundary_isolation",
            "schema valid, literal quotes, basis fields present": "literal_page_and_quote_evidence",
            "distinct thread, verified router receipt, basis checked before 1%": "independent_blind_reread_verified",
        },
        "step_title": {
            "run read-only intake feasibility check before preparing packets": "controller_intake_routing",
            "verify isin, period, filing timestamp, and packet sizes": "source_boundary_isolation",
            "produce proposal-only extraction json per sized packet": "full_coverage_no_cherry_picking",
            "run fresh independent review without author answers": "independent_blind_reread_verified",
        },
    },
    "scoped_regression_v1": {
        "prohibition": {
            "full rebuild for scoped fix": "non_empty_authorized_selector",
            "loosening golden expectations": "golden_immutability_no_loosening",
            "mutating live store": "row_key_integrity_no_subset_cheating",
            "writing outside disposable baseline copy": "row_key_integrity_no_subset_cheating",
            "leaking unchanged rows in diff report": "independent_diff_and_output_scope",
        },
        "output": {
            "regression diff report": "independent_diff_and_output_scope",
            "regression report": "independent_diff_and_output_scope",
            "changed rows only": "independent_diff_and_output_scope",
            "diff": "independent_diff_and_output_scope",
            "selector.json": "non_empty_authorized_selector",
            "baseline copy path": "non_empty_authorized_selector",
        },
        "acceptance": {
            "zero newly broken right rows vs baseline": "zero_newly_broken_right_rows",
            "zero newly broken": "zero_newly_broken_right_rows",
            "exit 0 with zero newly broken right rows": "zero_newly_broken_right_rows",
            "scoped, not full rebuild": "non_empty_authorized_selector",
        },
        "step_title": {
            "define selector json and copy baseline": "non_empty_authorized_selector",
            "run regress.py comparing copy against baseline": "zero_newly_broken_right_rows",
        },
    },
}

# Tight full-string-only templates allowing authorized single-word domain topic overlays (never partial regex!).
_CANONICAL_OVERLAY_FULLMATCH: dict[str, dict[str, tuple[tuple[str, str], ...]]] = {
    "scoped_regression_v1": {
        "acceptance": (
            (r"zero newly broken right(?: [a-z][a-z0-9_-]*)? rows vs baseline", "zero_newly_broken_right_rows"),
        ),
        "step_title": (
            (r"run (?:[a-z][a-z0-9_-]* )?regression check", "zero_newly_broken_right_rows"),
        ),
    },
}

_RESTRICTED_PUBLIC_KEYS = frozenset({
    "golden_expectations", "expected_grades", "answer_key", "grading_key",
    "expected_verdicts", "hidden_checks", "restricted_expected_file",
    "restricted_expected_sha256", "filings", "fixture_dir",
})

# Common canonical concept cues; unseen concepts also expand dynamically from tokenized concept IDs
# and optional `allowed_labels` declared in controller-pinned filings/specs (open universe!).
_CONCEPT_CUES: dict[str, tuple[str, ...]] = {
    "revenue_from_operations": ("revenue from operations", "operating revenue", "revenue"),
    "pat_including_nci": ("profit after tax", "pat", "net profit", "profit for the period", "net loss", "loss for the period"),
    "ebitda": ("ebitda", "operating profit before depreciation"),
    "exceptional_gain": ("exceptional gain", "exceptional item", "exceptional"),
    "order_book": ("order book", "order backlog", "orderbook"),
}

# Distinct financial line labels used to catch mislabelled lines (e.g. Finance Costs / Depreciation quoted as Revenue).
_DISTINCT_LINE_LABELS: tuple[tuple[str, str], ...] = (
    ("revenue_from_operations", "revenue from operations"),
    ("revenue_from_operations", "operating revenue"),
    ("revenue_from_operations", "revenue"),
    ("pat_including_nci", "profit after tax"),
    ("pat_including_nci", "pat"),
    ("pat_including_nci", "net profit"),
    ("pat_including_nci", "profit for the period"),
    ("finance_costs", "finance costs"),
    ("finance_costs", "finance cost"),
    ("finance_costs", "interest expense"),
    ("finance_costs", "borrowing cost"),
    ("depreciation", "depreciation and amortisation"),
    ("depreciation", "depreciation and amortization"),
    ("depreciation", "depreciation"),
    ("depreciation", "amortisation"),
    ("depreciation", "amortization"),
    ("employee_cost", "employee benefit"),
    ("employee_cost", "employee cost"),
    ("raw_material", "cost of materials"),
    ("raw_material", "raw material"),
    ("tax_expense", "tax expense"),
    ("tax_expense", "deferred tax"),
    ("other_income", "other income"),
    ("total_income", "total income"),
    ("net_sales", "net sales"),
    ("owners_pat", "owners' pat"),
    ("owners_pat", "attributable to owners"),
    ("working_capital", "working capital"),
    ("fx_loss", "fx loss"),
    ("fx_loss", "foreign exchange loss"),
    ("ebitda", "ebitda"),
    ("exceptional_gain", "exceptional gain"),
    ("exceptional_gain", "exceptional item"),
    ("order_book", "order book"),
)

_CONCEPT_STOPWORDS = frozenset({"from", "of", "for", "the", "and", "including", "in", "on", "to", "by", "with", "net", "total"})
_RIGHT_SEMANTIC_FIELDS = ("value", "unit", "currency", "scale", "basis", "period", "store", "doc_key", "page", "status")


@dataclass(frozen=True)
class VerifierSpec:
    verifier_id: str
    version: int
    component_only: bool
    supported_checks: frozenset[str]
    required_checks: frozenset[str]
    acceptance_phase_checks: frozenset[str]
    description: str


_PFR_CHECKS = frozenset({
    "source_boundary_isolation",
    "full_coverage_no_cherry_picking",
    "literal_page_and_quote_evidence",
    "entity_period_basis_unit_and_1pct_corroboration",
    "empty_short_pages_flagged",
    "promised_reconciliation_report_complete",
    "guidance_grounded_and_complete",
    "independent_blind_reread_verified",
    "prohibition_compliance",
})

_REG_CHECKS = frozenset({
    "non_empty_authorized_selector",
    "row_key_integrity_no_subset_cheating",
    "zero_newly_broken_right_rows",
    "golden_immutability_no_loosening",
    "independent_diff_and_output_scope",
    "auditability_and_domain_summary",
})

TRUSTED_VERIFIERS: dict[str, VerifierSpec] = {
    "paired_filing_reconcile_v1": VerifierSpec(
        verifier_id="paired_filing_reconcile_v1",
        version=1,
        component_only=False,
        supported_checks=_PFR_CHECKS,
        required_checks=_PFR_CHECKS,
        acceptance_phase_checks=frozenset({"independent_blind_reread_verified"}),
        description=(
            "Domain verifier for paired deck/transcript reconciliation against controller-pinned "
            "source pages and reference filings (paired cohort, semantic concept/unit/basis/period/"
            "filing_id binding, exact Decimal 1% rule + zero handling, omission check, grounded "
            "guidance, bounded page flags, strict blind reread)."
        ),
    ),
    "scoped_regression_v1": VerifierSpec(
        verifier_id="scoped_regression_v1",
        version=1,
        component_only=False,
        supported_checks=_REG_CHECKS,
        required_checks=_REG_CHECKS,
        acceptance_phase_checks=frozenset(),
        description=(
            "Domain verifier for selector-scoped regression checks against frozen baseline and "
            "hand-graded golden expectations (before+after scope, sparse-golden unit/semantic "
            "preservation on RIGHT rows, exact 1-to-1 derived diff rows, full strict int summary)."
        ),
    ),
    "declarative_json_v1": VerifierSpec(
        verifier_id="declarative_json_v1",
        version=1,
        component_only=True,
        supported_checks=frozenset({"component_signed_decimal_sum"}),
        required_checks=frozenset({"component_signed_decimal_sum"}),
        acceptance_phase_checks=frozenset(),
        description=(
            "Component-only numeric signed-decimal parser check (retained for unit/component "
            "coverage only; NEVER certifies domain task acceptance)."
        ),
    ),
}


def _strict_json_loads(raw: bytes | str) -> Any:
    def _no_const(val: str) -> Any:
        raise ValueError(f"non-finite JSON constant: {val}")
    return json.loads(raw, object_pairs_hook=rr.unique, parse_constant=_no_const)


def _sha256_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except OSError:
        return None


def _safe_child(base_dir: Path, rel: str) -> Path:
    rr.require(
        isinstance(rel, str) and bool(rel.strip()) and not Path(rel).is_absolute(),
        f"evidence file must be a relative path: {rel!r}",
    )
    base = base_dir.resolve()
    child = (base / rel).resolve()
    rr.require(base == child or base in child.parents, f"evidence path escapes directory: {rel!r}")
    return child


def _scan_recursive_restricted(obj: Any, path: str = "$") -> list[str]:
    """Recursively detect restricted keys or private/leak patterns at ANY dict/list depth."""
    hits: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                if k.casefold() in _RESTRICTED_PUBLIC_KEYS:
                    hits.append(f"restricted_key:{path}.{k}")
                for pat in da._scan_private_leaks(k):
                    hits.append(f"private_key_pattern:{path}.{k}:{pat}")
            hits.extend(_scan_recursive_restricted(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_scan_recursive_restricted(item, f"{path}[{idx}]"))
    elif isinstance(obj, str):
        for pat in da._scan_private_leaks(obj):
            hits.append(f"private_value_pattern:{path}:{pat}")
    return hits


def within_one_percent(value: Decimal, reference: Decimal) -> bool:
    """Exact Decimal 1% relative tolerance with explicit zero handling.

    Caller MUST independently verify issuer/ISIN, period, concept, basis, currency, and
    unit scale BEFORE calling this function.
    Zero handling: when reference == 0, returns True iff value == 0 (no zero division).
    Boundary: abs(value - reference) / abs(reference) == 0.01 returns True (inclusive).
    """
    if not (value.is_finite() and reference.is_finite()):
        return False
    return abs(value - reference) * Decimal("100") <= abs(reference)


def _parse_decimal(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    s = str(raw).strip().replace(",", "").replace("\u2212", "-")
    if not s:
        return None
    if s.startswith("(") and s.endswith(")"):
        inner = s[1:-1].strip()
        try:
            return -abs(Decimal(inner))
        except InvalidOperation:
            return None
    try:
        d = Decimal(s)
        return d if d.is_finite() else None
    except InvalidOperation:
        return None


def _extract_signed_decimals_from_quote(quote: str) -> set[Decimal]:
    """Extract all printed signed numbers (including parenthesised negatives) from a literal quote."""
    cleaned = quote.replace(",", "").replace("\u2212", "-")
    found: set[Decimal] = set()
    for m in re.finditer(r"\(\s*(\d+(?:\.\d+)?)\s*\)|(-?\d+(?:\.\d+)?)", cleaned):
        if m.group(1) is not None:
            d = _parse_decimal(m.group(1))
            if d is not None:
                found.add(-abs(d))
        elif m.group(2) is not None:
            d = _parse_decimal(m.group(2))
            if d is not None:
                found.add(d)
    return found


def _to_inr(value: Decimal, unit: str, currency: str) -> Decimal | None:
    if not isinstance(unit, str) or not isinstance(currency, str):
        return None
    if currency.strip().upper() != "INR":
        return None
    scale = _INR_SCALE.get(unit.strip().lower())
    if scale is None:
        return None
    return value * scale


# ---------------------------------------------------------------------------
# Semantic Concept, Unit, Basis, Period, Omission & Guidance Helpers
# ---------------------------------------------------------------------------

def _positive_cues_for_concept(concept: str, filing: dict[str, Any] | None = None,
                               concept_specs: dict[str, Any] | None = None) -> tuple[str, ...]:
    cues: list[str] = []
    if isinstance(filing, dict) and isinstance(filing.get("allowed_labels"), list):
        cues.extend(str(x).strip().lower() for x in filing["allowed_labels"] if isinstance(x, str) and x.strip())
    if isinstance(concept_specs, dict) and isinstance(concept_specs.get(concept), dict):
        al = concept_specs[concept].get("allowed_labels")
        if isinstance(al, list):
            cues.extend(str(x).strip().lower() for x in al if isinstance(x, str) and x.strip())
    if concept in _CONCEPT_CUES:
        cues.extend(_CONCEPT_CUES[concept])
    if not cues:
        phrase = concept.replace("_", " ").strip().lower()
        cues.append(phrase)
        for tok in concept.lower().split("_"):
            if len(tok) >= 3 and tok not in _CONCEPT_STOPWORDS:
                cues.append(tok)
    return tuple(dict.fromkeys(cues))


def _label_in_text(label: str, low_text: str) -> list[tuple[int, int]]:
    pat = r"(?<![a-z0-9])" + re.escape(label.lower()).replace(r"\ ", r"\s+") + r"(?![a-z0-9])"
    return [(m.start(), m.end()) for m in re.finditer(pat, low_text)]


def _split_metric_clauses(text: str) -> list[str]:
    parts = re.split(r";|\n|\||(?<=\.)\s+(?=[A-Z])|\bwhile\b|\bwhereas\b|\s{3,}", text)
    out: list[str] = []
    for raw_p in parts:
        p = raw_p.strip()
        if not p:
            continue
        # Further split comma/and-separated multi-line clauses ONLY when BOTH sides have distinct line labels & numbers.
        sub_parts = re.split(r",\s+(?=[A-Za-z])|\s+\band\s+(?=[A-Za-z])", p)
        if len(sub_parts) > 1 and all(
            _extract_metric_value_tokens(sp, is_currency_metric=False)
            and any(_label_in_text(lbl, sp.lower()) for _, lbl in _DISTINCT_LINE_LABELS)
            for sp in sub_parts
        ):
            out.extend(sp.strip() for sp in sub_parts if sp.strip())
        else:
            out.append(p)
    return out


def _extract_metric_value_tokens(clause: str, *, is_currency_metric: bool = True) -> list[dict[str, Any]]:
    """Extract numeric metric value tokens with exact spans, excluding dates, FY/Q markers, notes, and (for currency) percentages."""
    tokens: list[dict[str, Any]] = []
    # Keep character positions aligned with clause by matching formatted numbers with commas in-place!
    for m in re.finditer(r"\(\s*(\d[\d,]*(?:\.\d+)?)\s*\)|(-?\d[\d,]*(?:\.\d+)?)", clause):
        s, e = m.start(), m.end()
        raw_num = m.group(1) if m.group(1) is not None else m.group(2)
        d = _parse_decimal(raw_num)
        if d is None:
            continue
        if m.group(1) is not None:
            d = -abs(d)
        before = clause[max(0, s - 12):s]
        after = clause[e:min(len(clause), e + 16)]
        # Skip FY/quarter/half/9M/note tokens (e.g. Q2, FY27, FY2027, H1, 9M, Note 4).
        if re.search(r"(?:FY|Q|H|Note|Slide|Page)\s*$", before, flags=re.I):
            continue
        if re.match(r"^(?:M\b|months?\b)", after, flags=re.I):
            continue
        # Skip standalone 4-digit calendar years (1900..2099) unless adjacent to currency/scale.
        if (
            m.group(1) is None and "." not in raw_num and "," not in raw_num
            and len(raw_num) == 4 and raw_num.startswith(("19", "20"))
            and not re.search(r"(?:inr|rs\.?|usd|eur|gbp|\$|€|£|\u20b9)\s*$", before, flags=re.I)
            and not re.match(r"^\s*(?:crores?|cr\.?|millions?|mn|lakhs?|lacs?|billions?|bn|thousands?)\b", after, flags=re.I)
        ):
            continue
        is_pct = bool(re.match(r"^\s*(?:%|percent\b|bps\b)", after, flags=re.I))
        if is_currency_metric and is_pct:
            continue
        tokens.append({"start": s, "end": e, "val": d, "raw": raw_num, "is_percent": is_pct})
    return tokens


def _check_quote_local_basis(ptxt: str, quote: str, row_basis: str) -> tuple[bool, str]:
    """Ensure local quote and nearest preceding section heading on the page agree with row_basis."""
    rb = row_basis.strip().lower()
    q_has_cons = bool(_CONSOLIDATED_BASIS_CUE_RE.search(quote))
    q_has_stand = bool(_STANDALONE_BASIS_CUE_RE.search(quote))
    if rb == "consolidated" and q_has_stand:
        return False, "quote_local_basis_contradiction:quote states standalone/unconsolidated basis"
    if rb == "standalone" and q_has_cons:
        return False, "quote_local_basis_contradiction:quote states consolidated/group basis"

    # If the quote itself does NOT explicitly state the required basis, check the NEAREST preceding basis heading on the page!
    q_has_required = (q_has_cons if rb == "consolidated" else q_has_stand)
    if not q_has_required:
        idx = ptxt.find(quote)
        if idx > 0:
            prefix = ptxt[:idx]
            last_cons = max((m.end() for m in _CONSOLIDATED_BASIS_CUE_RE.finditer(prefix)), default=-1)
            last_stand = max((m.end() for m in _STANDALONE_BASIS_CUE_RE.finditer(prefix)), default=-1)
            if rb == "consolidated" and last_stand > last_cons:
                return False, "local_section_basis_contradiction:nearest preceding page heading states standalone basis"
            if rb == "standalone" and last_cons > last_stand:
                return False, "local_section_basis_contradiction:nearest preceding page heading states consolidated basis"
    return True, "ok"


def _check_quote_period_years(quote: str, period_end: str) -> tuple[bool, str]:
    """Reject contradictory years, FY tags, multi-period comparisons, or non-quarterly labels in quote."""
    if _CONFLICTING_PERIOD_RE.search(quote):
        return False, "quote_period_mismatch_non_quarterly_or_prior_period"
    m_pe = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", period_end.strip())
    if not m_pe:
        return True, "ok"
    py, pm = int(m_pe.group(1)), int(m_pe.group(2))
    allowed_fys = {py, py + 1} if pm >= 4 else {py}

    found_fys: set[int] = set()
    fy_spans: list[tuple[int, int]] = []
    for fm in re.finditer(r"\bFY\s*(?:(20\d{2})|(\d{2}))(?:\s*[-/]\s*(\d{2}))?\b", quote, flags=re.I):
        fy_spans.append((fm.start(), fm.end()))
        if fm.group(3):
            fy_val = 2000 + int(fm.group(3))
        elif fm.group(1):
            fy_val = int(fm.group(1))
        else:
            fy_val = 2000 + int(fm.group(2))
        found_fys.add(fy_val)
    if len(found_fys) > 1:
        return False, f"quote_multiple_conflicting_fys:{sorted(found_fys)}"
    bad_fys = sorted(found_fys - allowed_fys)
    if bad_fys:
        return False, f"quote_fy_mismatch:found={bad_fys},allowed={sorted(allowed_fys)}"

    found_yrs: set[int] = set()
    for ym in re.finditer(r"\b(19\d{2}|20\d{2})\b", quote):
        if any(fs <= ym.start() and ym.end() <= fe for fs, fe in fy_spans):
            continue
        # Ignore 4-digit numbers immediately preceded by currency or followed by scale!
        before = quote[max(0, ym.start() - 10):ym.start()]
        after = quote[ym.end():min(len(quote), ym.end() + 14)]
        if re.search(r"(?:inr|rs\.?|usd|eur|gbp|\$|€|£|\u20b9)\s*$", before, flags=re.I):
            continue
        if re.match(r"^\s*(?:crores?|cr\.?|millions?|mn|lakhs?|lacs?|billions?|bn|thousands?)\b", after, flags=re.I):
            continue
        found_yrs.add(int(ym.group(1)))
    if len(found_yrs) > 1:
        return False, f"quote_multiple_conflicting_years:{sorted(found_yrs)}"
    bad_yrs = sorted(found_yrs - {py})
    if bad_yrs:
        return False, f"quote_calendar_year_mismatch:found={bad_yrs},period_end={period_end}"
    return True, "ok"


def _quote_semantically_binds_concept(
    quote: str,
    dec_val: Decimal,
    concept: str,
    *,
    is_currency_metric: bool = True,
    filing: dict[str, Any] | None = None,
    concept_specs: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Verify the local clause unambiguously binds dec_val to concept via directional label ownership, not proximity alone."""
    pos_cues = _positive_cues_for_concept(concept, filing, concept_specs)
    clauses = _split_metric_clauses(quote) or [quote]

    matched_clauses: list[tuple[str, list[dict[str, Any]]]] = []
    for cl in clauses:
        toks = _extract_metric_value_tokens(cl, is_currency_metric=is_currency_metric)
        if any(t["val"] == dec_val for t in toks):
            matched_clauses.append((cl, toks))
    if not matched_clauses:
        return False, f"value {dec_val} not printed literally as a metric value in quote"

    last_err = f"quote lacks positive label for concept {concept!r}"
    for cl, toks in matched_clauses:
        # Reject ambiguous multi-value lines (e.g. "Revenue 840.0 vs 710.0" or "840.0 million (84.0 crore)").
        if len(toks) > 1:
            last_err = f"ambiguous_multiple_values_in_same_clause:{[str(t['val']) for t in toks]}"
            continue
        tok = toks[0]
        num_start = tok["start"]
        low_cl = cl.lower()

        pos_spans: list[tuple[int, int, str]] = []
        for cue in pos_cues:
            for s, e in _label_in_text(cue, low_cl):
                pos_spans.append((s, e, cue))

        conflict_spans: list[tuple[int, int, str]] = []
        for l_concept, l_text in _DISTINCT_LINE_LABELS:
            if l_concept == concept or l_text in pos_cues:
                continue
            for s, e in _label_in_text(l_text, low_cl):
                if any(ps <= s and e <= pe for ps, pe, _ in pos_spans):
                    continue
                conflict_spans.append((s, e, l_text))
        if isinstance(filing, dict) and isinstance(filing.get("forbidden_labels"), list):
            for fl in filing["forbidden_labels"]:
                if isinstance(fl, str) and fl.strip():
                    for s, e in _label_in_text(fl, low_cl):
                        conflict_spans.append((s, e, fl.lower()))

        if not pos_spans:
            if conflict_spans:
                last_err = f"quote_metric_label_mismatch:clause names {[c[2] for c in conflict_spans]}, not {concept!r}"
            else:
                last_err = f"quote_metric_label_missing:no label for {concept!r} in local clause"
            continue

        # Directional owning-label check: a label BEFORE num_start owns the value; intervening conflicting labels fail!
        before_pos = [sp for sp in pos_spans if sp[1] <= num_start]
        before_conf = [sp for sp in conflict_spans if sp[1] <= num_start]
        if before_pos or before_conf:
            best_pos_end = max((sp[1] for sp in before_pos), default=-1)
            best_conf_end = max((sp[1] for sp in before_conf), default=-1)
            if best_conf_end > best_pos_end:
                owner = max(before_conf, key=lambda x: x[1])
                last_err = f"quote_metric_label_mismatch:preceding owning label is {owner[2]!r}, not {concept!r}"
                continue
            if not before_pos:
                last_err = f"quote_metric_label_mismatch:no preceding label for {concept!r}"
                continue
        elif conflict_spans:
            last_err = f"quote_metric_label_mismatch:conflicting label {[c[2] for c in conflict_spans]} in clause"
            continue
        return True, "ok"
    return False, last_err


def _extract_currencies_and_scales(text: str) -> tuple[set[str], set[str]]:
    low = text.lower()
    currencies: set[str] = set()
    if re.search(r"\binr\b|\brs\.?\b|\u20b9", low):
        currencies.add("INR")
    if re.search(r"\busd\b|\bus\$|\$", low):
        currencies.add("USD")
    if re.search(r"\beur\b|\u20ac", low):
        currencies.add("EUR")
    if re.search(r"\bgbp\b|\u00a3", low):
        currencies.add("GBP")
    scales: set[str] = set()
    if re.search(r"\bcrores?\b|\bcr\.?\b", low):
        scales.add("crore")
    if re.search(r"\bmillions?\b|\bmn\b", low):
        scales.add("million")
    if re.search(r"\blakhs?\b|\blacs?\b", low):
        scales.add("lakh")
    if re.search(r"\bbillions?\b|\bbn\b", low):
        scales.add("billion")
    if re.search(r"\bthousands?\b", low):
        scales.add("thousand")
    return currencies, scales


def _quote_unit_consistent(quote: str, unit: str, currency: str, *, ptxt: str | None = None) -> tuple[bool, str]:
    """Verify quote unit/currency AND (when quote omits scale) nearest preceding page unit header."""
    u_low = (unit or "").strip().lower()
    c_up = (currency or "").strip().upper()
    if c_up:
        u_currs, _ = _extract_currencies_and_scales(u_low)
        if u_currs and c_up not in u_currs:
            return False, f"row unit {unit!r} contradicts row currency {currency!r}"

    currencies, scales = _extract_currencies_and_scales(quote)
    if len(currencies) > 1:
        return False, f"quote prints multiple conflicting currencies: {sorted(currencies)}"
    if len(currencies) == 1:
        q_curr = next(iter(currencies))
        if c_up and q_curr != c_up:
            return False, f"quote prints currency {q_curr!r} while row claims {currency!r}"

    if len(scales) > 1:
        return False, f"quote prints multiple conflicting scales: {sorted(scales)}"
    if len(scales) == 1:
        ps = next(iter(scales))
        if ps not in u_low:
            return False, f"quote prints scale {ps!r} but row claims unit={unit!r}"
    elif ptxt:
        # Quote printed no scale word: check nearest explicit unit header before quote on the page!
        idx = ptxt.find(quote)
        if idx > 0:
            prefix = ptxt[:idx]
            hdr_matches = list(_UNIT_HEADER_RE.finditer(prefix))
            if hdr_matches:
                hdr_text = next(g for g in hdr_matches[-1].groups() if g)
                h_currs, h_scales = _extract_currencies_and_scales(hdr_text)
                if len(h_currs) == 1 and c_up and next(iter(h_currs)) != c_up:
                    return False, f"page_header_currency_mismatch:header={hdr_text!r},row_currency={currency!r}"
                if len(h_scales) == 1 and next(iter(h_scales)) not in u_low:
                    return False, f"page_header_unit_mismatch:header={hdr_text!r},row_unit={unit!r}"
    return True, "ok"


def _basis_quote_proves_basis(bquote: str, basis: str) -> tuple[bool, str]:
    b = basis.strip().lower()
    if b == "consolidated":
        if not _CONSOLIDATED_BASIS_CUE_RE.search(bquote):
            return False, f"basis_quote_lacks_basis_evidence:{bquote!r} does not state consolidated basis"
        if _STANDALONE_BASIS_CUE_RE.search(bquote) and not _CONSOLIDATED_BASIS_CUE_RE.search(bquote):
            return False, "basis_quote indicates standalone basis"
        return True, "ok"
    if b == "standalone":
        if not _STANDALONE_BASIS_CUE_RE.search(bquote):
            return False, f"basis_quote_lacks_basis_evidence:{bquote!r} does not state standalone basis"
        return True, "ok"
    return False, f"unsupported basis {basis!r}"


def _doc_has_extractable_concept(
    doc: dict[str, Any],
    concept: str,
    *,
    filing: dict[str, Any] | None = None,
    concept_specs: dict[str, Any] | None = None,
) -> list[int]:
    """Controller-side scan of readable pages to detect plainly extractable concept + number evidence."""
    pos_cues = _positive_cues_for_concept(concept, filing, concept_specs)
    hit_pages: list[int] = []
    for pg in doc.get("pages", []):
        if pg.get("image_only") is True:
            continue
        txt = pg.get("text", "")
        for cl in _split_metric_clauses(txt):
            if _FORWARD_CUE_RE.search(cl):
                continue
            nums = _extract_signed_decimals_from_quote(cl)
            if not nums:
                continue
            low_cl = cl.lower()
            if any(_label_in_text(cue, low_cl) for cue in pos_cues):
                hit_pages.append(pg["page"])
                break
    return hit_pages


def _doc_has_forward_guidance(doc: dict[str, Any]) -> bool:
    for pg in doc.get("pages", []):
        if pg.get("image_only") is True:
            continue
        txt = pg.get("text", "")
        for sent in re.split(r"(?<=[.!?])\s+|\n", txt):
            if _FORWARD_CUE_RE.search(sent) and (_HORIZON_CUE_RE.search(sent) or _extract_signed_decimals_from_quote(sent)):
                return True
    return False


# ---------------------------------------------------------------------------
# A. Acceptance Contract Derivation, Binding & Monotonicity
# ---------------------------------------------------------------------------

def _match_obligation_proof(
    verifier_id: str,
    obligation_kind: str,
    text: str,
) -> tuple[str | None, str]:
    """Require an exact full canonical obligation string (never partial substring/noun overlap)."""
    if not isinstance(text, str) or not text.strip():
        return None, "empty_obligation_text"
    bad_m = _UNSUPPORTED_OBLIGATION_RE.search(text)
    if bad_m:
        return None, f"unsupported_obligation:{bad_m.group(0)!r}"
    norm = " ".join(text.strip().casefold().split())
    exact_map = _CANONICAL_OBLIGATIONS.get(verifier_id, {}).get(obligation_kind, {})
    if norm in exact_map:
        return exact_map[norm], "covered_exact_canonical"
    for pat, check_name in _CANONICAL_OVERLAY_FULLMATCH.get(verifier_id, {}).get(obligation_kind, ()):
        if re.fullmatch(pat, norm):
            return check_name, "covered_canonical_topic_overlay"
    return None, f"unfamiliar_{obligation_kind}_obligation:{text!r}"


def _step_human_covered_by_verifier(
    verifier_id: str | None,
    step: dict[str, Any],
    covered_checks: set[str],
    already_used_review_gate: bool,
) -> tuple[str | None, str]:
    """Only an explicitly supported independent review step on paired_filing_reconcile_v1 has automated offline proof."""
    if verifier_id != "paired_filing_reconcile_v1":
        return None, f"verifier {verifier_id!r} provides no automated proof for human gate on step {step['id']!r}"
    if already_used_review_gate:
        return None, f"multiple requires_human steps cannot share one blind_review proof (step {step['id']!r})"
    if "independent_blind_reread_verified" not in covered_checks:
        return None, "independent_blind_reread_verified check missing or demoted"
    title_low = f"{step.get('id', '')} {step.get('title', '')}".lower()
    if step.get("role") != "review" or _UNSUPPORTED_OBLIGATION_RE.search(title_low):
        return None, f"step {step['id']!r} (role={step.get('role')!r}) requires external human/operator proof"
    if not re.search(r"\b(blind|independent\s+review|reread)\b", title_low):
        return None, f"review step {step['id']!r} is not a bounded independent blind-reread gate"
    return "independent_blind_reread_verified", "covered_offline_by_separate_session_blind_reread"


def build_acceptance_contract(
    plan: dict[str, Any],
    catalog_task: dict[str, Any],
    *,
    revision: int = 0,
) -> dict[str, Any]:
    """Derive and freeze a typed versioned acceptance contract from trusted plan + task metadata.

    Contract completeness is verifier-authoritative, independent of the catalog author:
      - ALL safety-critical checks in vspec.required_checks must be active (required=True, automated).
      - Every task.acceptance, scope.forbidden, scope.allowed_outputs, step title/output/acceptance,
        and step requires_human gate must resolve to a real implemented trusted proof; any unmapped,
        unsupported, demoted, or manual obligation forces automated_complete_possible=False.
    """
    rr.require(isinstance(plan, dict) and isinstance(plan.get("task"), dict), "valid matched plan required")
    rr.require(isinstance(catalog_task, dict) and catalog_task.get("id") == plan["task"]["id"],
               "catalog_task must match plan task id")
    task = plan["task"]
    req_text = plan["request"]
    req_sha = hashlib.sha256(req_text.encode("utf-8")).hexdigest()
    spec = catalog_task.get("acceptance_spec")

    criteria: list[dict[str, Any]] = []
    missing_reasons: list[str] = []
    obligation_proof_map: list[dict[str, Any]] = []
    verifier_id: str | None = None
    verifier_version: int | None = None
    verifier_component_only = False
    vspec: VerifierSpec | None = None
    unsupported_verifier = False

    if isinstance(spec, dict):
        verifier_id = spec.get("verifier_id")
        verifier_version = spec.get("verifier_version")
        if verifier_id is not None:
            vspec = TRUSTED_VERIFIERS.get(verifier_id)
            if vspec is None or (verifier_version is not None and verifier_version != vspec.version):
                unsupported_verifier = True
                missing_reasons.append(
                    f"unsupported_verifier: verifier_id={verifier_id!r}, version={verifier_version!r} not in trusted registry"
                )
            else:
                verifier_version = vspec.version
                verifier_component_only = vspec.component_only

    mapped_acc_indices: set[int] = set()
    mapped_acc_texts: set[str] = set()
    seen_crit_ids: set[str] = set()
    active_automated_checks: set[str] = set()

    if isinstance(spec, dict) and isinstance(spec.get("criteria"), list):
        for raw_c in spec["criteria"]:
            rr.require(isinstance(raw_c, dict), "acceptance_spec criterion must be an object")
            cid = raw_c.get("id")
            rr.require(isinstance(cid, str) and rr.identifier(cid) and cid not in seen_crit_ids,
                       f"invalid or duplicate criterion id: {cid!r}")
            seen_crit_ids.add(cid)
            src_kind = raw_c.get("source_kind", "acceptance")
            rr.require(src_kind in ("acceptance", "forbidden", "output", "step_human", "policy"),
                       f"invalid criterion source_kind: {src_kind!r}")
            req_flag = raw_c.get("required", True)
            rr.require(type(req_flag) is bool, f"criterion {cid} required must be bool")
            acc_idx = raw_c.get("source_acceptance_index")
            demoted_mandatory = False
            if acc_idx is not None:
                rr.require(type(acc_idx) is int and 0 <= acc_idx < len(task["acceptance"]),
                           f"criterion {cid} source_acceptance_index out of range: {acc_idx!r}")
                src_text = task["acceptance"][acc_idx]
                mapped_acc_indices.add(acc_idx)
                mapped_acc_texts.add(src_text)
                if not req_flag:
                    demoted_mandatory = True
            else:
                src_text = raw_c.get("source_text")
                rr.require(isinstance(src_text, str) and bool(src_text.strip()),
                           f"criterion {cid} requires source_text when source_acceptance_index is null")
                if src_kind == "acceptance" and src_text in task["acceptance"]:
                    mapped_acc_texts.add(src_text)
                    if not req_flag:
                        demoted_mandatory = True
            kind = raw_c.get("kind", "automated")
            rr.require(kind in ("automated", "manual_human", "uncovered"),
                       f"invalid criterion kind on {cid}: {kind!r}")
            check_id = raw_c.get("check_id")
            proof_source = raw_c.get("proof_source")
            reason = raw_c.get("reason", "")

            if vspec is not None and check_id in vspec.required_checks and not req_flag:
                demoted_mandatory = True

            if demoted_mandatory:
                kind = "uncovered"
                req_flag = True
                reason = f"mandatory criterion {cid!r} (check_id={check_id!r}) cannot be demoted to required=False"
                missing_reasons.append(f"{cid}: {reason}")
            elif kind == "automated":
                if unsupported_verifier or vspec is None or check_id not in vspec.supported_checks:
                    kind = "uncovered"
                    reason = f"check_id={check_id!r} not supported by trusted verifier {verifier_id!r}"
                    missing_reasons.append(f"{cid}: {reason}")
                elif _UNSUPPORTED_OBLIGATION_RE.search(src_text):
                    kind = "uncovered"
                    reason = f"criterion {cid!r} text requires unsupported proof beyond verifier {verifier_id!r}"
                    missing_reasons.append(f"{cid}: {reason}")
                elif req_flag:
                    active_automated_checks.add(check_id)
            elif kind == "manual_human":
                missing_reasons.append(f"{cid}: requires external human-only proof ({reason or src_text})")

            criteria.append({
                "id": cid,
                "source_kind": src_kind,
                "source_acceptance_index": acc_idx,
                "source_text": src_text,
                "check_id": check_id,
                "proof_source": proof_source,
                "kind": kind,
                "required": req_flag,
                "phase": "acceptance" if (vspec and check_id in vspec.acceptance_phase_checks) else "submission",
                "reason": reason,
            })

    # 1. Verify EVERY item in plan['task']['acceptance'] is explicitly mapped AND covered by a trusted capability.
    for idx, acc_text in enumerate(task["acceptance"]):
        if idx not in mapped_acc_indices and acc_text not in mapped_acc_texts:
            cid = f"unmapped_acceptance_{idx}"
            reason = "No trusted automated verifier criterion maps to this mandatory task acceptance requirement."
            missing_reasons.append(f"{cid}: {acc_text}")
            criteria.append({
                "id": cid, "source_kind": "acceptance", "source_acceptance_index": idx,
                "source_text": acc_text, "check_id": None, "proof_source": None,
                "kind": "uncovered", "required": True, "phase": "acceptance", "reason": reason,
            })
            obligation_proof_map.append({"obligation_kind": "acceptance", "target_id": f"acceptance[{idx}]", "text": acc_text, "covered_by": None, "status": "uncovered"})
        elif vspec is not None and not vspec.component_only and not unsupported_verifier:
            proof, note = _match_obligation_proof(vspec.verifier_id, "acceptance", acc_text)
            if proof is None:
                cid = f"unsupported_acceptance_{idx}"
                missing_reasons.append(f"{cid}: {note} ({acc_text})")
                criteria.append({
                    "id": cid, "source_kind": "acceptance", "source_acceptance_index": idx,
                    "source_text": acc_text, "check_id": None, "proof_source": None,
                    "kind": "uncovered", "required": True, "phase": "acceptance", "reason": note,
                })
                obligation_proof_map.append({"obligation_kind": "acceptance", "target_id": f"acceptance[{idx}]", "text": acc_text, "covered_by": None, "status": "uncovered"})
            else:
                obligation_proof_map.append({"obligation_kind": "acceptance", "target_id": f"acceptance[{idx}]", "text": acc_text, "covered_by": proof, "status": "covered"})

    # 2. Verifier-authoritative mandatory safety checks: catalog author CANNOT omit or demote ANY required_checks!
    if vspec is not None and not vspec.component_only and not unsupported_verifier:
        for req_ck in sorted(vspec.required_checks):
            if req_ck not in active_automated_checks:
                cid = f"missing_verifier_check_{req_ck}"
                reason = f"Safety-critical check {req_ck!r} of verifier {vspec.verifier_id!r} was omitted or demoted from acceptance_spec.criteria."
                missing_reasons.append(f"{cid}: {reason}")
                criteria.append({
                    "id": cid, "source_kind": "policy", "source_acceptance_index": None,
                    "source_text": f"Mandatory verifier safety check: {req_ck}",
                    "check_id": req_ck, "proof_source": vspec.verifier_id,
                    "kind": "uncovered", "required": True, "phase": "acceptance", "reason": reason,
                })
                obligation_proof_map.append({"obligation_kind": "verifier_required_check", "target_id": req_ck, "text": req_ck, "covered_by": None, "status": "uncovered"})

        # 3. Every prohibition in task.scope.forbidden MUST map to an actually implemented check!
        for idx, forb_text in enumerate(task["scope"].get("forbidden", [])):
            proof, note = _match_obligation_proof(vspec.verifier_id, "prohibition", forb_text)
            proof_active = proof is not None and (proof.startswith("controller_") or proof in active_automated_checks)
            if not proof_active:
                cid = f"unmapped_prohibition_{idx}"
                reason = f"Prohibition {forb_text!r} has no trusted automated proof ({note})."
                missing_reasons.append(f"{cid}: {reason}")
                criteria.append({
                    "id": cid, "source_kind": "forbidden", "source_acceptance_index": None,
                    "source_text": forb_text, "check_id": None, "proof_source": None,
                    "kind": "uncovered", "required": True, "phase": "acceptance", "reason": reason,
                })
                obligation_proof_map.append({"obligation_kind": "prohibition", "target_id": f"forbidden[{idx}]", "text": forb_text, "covered_by": None, "status": "uncovered"})
            else:
                obligation_proof_map.append({"obligation_kind": "prohibition", "target_id": f"forbidden[{idx}]", "text": forb_text, "covered_by": proof, "status": "covered"})

        # 4. Every deliverable in task.scope.allowed_outputs MUST map to an actually implemented check!
        for idx, out_text in enumerate(task["scope"].get("allowed_outputs", [])):
            proof, note = _match_obligation_proof(vspec.verifier_id, "output", out_text)
            proof_active = proof is not None and (proof.startswith("controller_") or proof in active_automated_checks)
            if not proof_active:
                cid = f"unmapped_output_{idx}"
                reason = f"Allowed output {out_text!r} has no trusted automated proof ({note})."
                missing_reasons.append(f"{cid}: {reason}")
                criteria.append({
                    "id": cid, "source_kind": "output", "source_acceptance_index": None,
                    "source_text": out_text, "check_id": None, "proof_source": None,
                    "kind": "uncovered", "required": True, "phase": "acceptance", "reason": reason,
                })
                obligation_proof_map.append({"obligation_kind": "output", "target_id": f"allowed_outputs[{idx}]", "text": out_text, "covered_by": None, "status": "uncovered"})
            else:
                obligation_proof_map.append({"obligation_kind": "output", "target_id": f"allowed_outputs[{idx}]", "text": out_text, "covered_by": proof, "status": "covered"})

        # 5. Every step's title, outputs, acceptance, AND requires_human gate MUST be accounted for!
        used_review_gate = False
        for step in plan.get("steps", []):
            sid = step["id"]
            t_proof, t_note = _match_obligation_proof(vspec.verifier_id, "step_title", step.get("title", ""))
            t_active = t_proof is not None and (t_proof.startswith("controller_") or t_proof in active_automated_checks)
            if not t_active:
                cid = f"unmapped_step_title_{sid}"
                reason = f"Step {sid!r} title {step.get('title')!r} has no trusted automated proof ({t_note})."
                missing_reasons.append(f"{cid}: {reason}")
                criteria.append({
                    "id": cid, "source_kind": "policy", "source_acceptance_index": None,
                    "source_text": f"step[{sid}].title: {step.get('title', '')}",
                    "check_id": None, "proof_source": None,
                    "kind": "uncovered", "required": True, "phase": "acceptance", "reason": reason,
                })
                obligation_proof_map.append({"obligation_kind": "step_title", "target_id": f"step[{sid}]", "text": step.get("title", ""), "covered_by": None, "status": "uncovered"})
            else:
                obligation_proof_map.append({"obligation_kind": "step_title", "target_id": f"step[{sid}]", "text": step.get("title", ""), "covered_by": t_proof, "status": "covered"})

            for o_idx, s_out in enumerate(step.get("allowed_outputs", [])):
                o_proof, o_note = _match_obligation_proof(vspec.verifier_id, "output", s_out)
                o_active = o_proof is not None and (o_proof.startswith("controller_") or o_proof in active_automated_checks)
                if not o_active:
                    cid = f"unmapped_step_output_{sid}_{o_idx}"
                    reason = f"Step {sid!r} output {s_out!r} has no trusted automated proof ({o_note})."
                    missing_reasons.append(f"{cid}: {reason}")
                    criteria.append({
                        "id": cid, "source_kind": "output", "source_acceptance_index": None,
                        "source_text": f"step[{sid}].output: {s_out}",
                        "check_id": None, "proof_source": None,
                        "kind": "uncovered", "required": True, "phase": "acceptance", "reason": reason,
                    })
                    obligation_proof_map.append({"obligation_kind": "step_output", "target_id": f"step[{sid}].out[{o_idx}]", "text": s_out, "covered_by": None, "status": "uncovered"})
                else:
                    obligation_proof_map.append({"obligation_kind": "step_output", "target_id": f"step[{sid}].out[{o_idx}]", "text": s_out, "covered_by": o_proof, "status": "covered"})

            for a_idx, s_acc in enumerate(step.get("acceptance", [])):
                a_proof, a_note = _match_obligation_proof(vspec.verifier_id, "acceptance", s_acc)
                a_active = a_proof is not None and (a_proof.startswith("controller_") or a_proof in active_automated_checks)
                if not a_active:
                    cid = f"unmapped_step_acceptance_{sid}_{a_idx}"
                    reason = f"Step {sid!r} acceptance {s_acc!r} has no trusted automated proof ({a_note})."
                    missing_reasons.append(f"{cid}: {reason}")
                    criteria.append({
                        "id": cid, "source_kind": "acceptance", "source_acceptance_index": None,
                        "source_text": f"step[{sid}].acceptance: {s_acc}",
                        "check_id": None, "proof_source": None,
                        "kind": "uncovered", "required": True, "phase": "acceptance", "reason": reason,
                    })
                    obligation_proof_map.append({"obligation_kind": "step_acceptance", "target_id": f"step[{sid}].acc[{a_idx}]", "text": s_acc, "covered_by": None, "status": "uncovered"})
                else:
                    obligation_proof_map.append({"obligation_kind": "step_acceptance", "target_id": f"step[{sid}].acc[{a_idx}]", "text": s_acc, "covered_by": a_proof, "status": "covered"})

            if step.get("requires_human") is True:
                h_proof, h_note = _step_human_covered_by_verifier(
                    vspec.verifier_id, step, active_automated_checks, used_review_gate,
                )
                if h_proof is not None:
                    used_review_gate = True
                    obligation_proof_map.append({
                        "obligation_kind": "step_human", "target_id": f"step[{sid}].requires_human",
                        "text": step.get("title", sid), "covered_by": h_proof, "status": h_note,
                    })
                else:
                    cid = f"unmet_human_gate_{sid}"
                    reason = f"Step {sid!r} ({step.get('title', '')}) has requires_human=True with no trusted automated proof ({h_note})."
                    missing_reasons.append(f"{cid}: {reason}")
                    criteria.append({
                        "id": cid, "source_kind": "step_human", "source_acceptance_index": None,
                        "source_text": f"Step {sid!r} requires human sign-off: {step.get('title', '')}",
                        "check_id": None, "proof_source": None,
                        "kind": "manual_human", "required": True, "phase": "acceptance", "reason": reason,
                    })
                    obligation_proof_map.append({
                        "obligation_kind": "step_human", "target_id": f"step[{sid}].requires_human",
                        "text": step.get("title", sid), "covered_by": None, "status": "manual_human",
                    })

    human_steps = [s["id"] for s in plan.get("steps", []) if s.get("requires_human")]

    has_uncovered = any(c["required"] and c["kind"] == "uncovered" for c in criteria)
    has_manual = any(c["required"] and c["kind"] == "manual_human" for c in criteria)
    if unsupported_verifier:
        coverage_status: CoverageStatus = "unsupported_verifier"
    elif verifier_component_only:
        coverage_status = "component_only"
        missing_reasons.append(f"verifier {verifier_id!r} is component_only and cannot certify full domain task acceptance")
    elif has_uncovered:
        coverage_status = "uncovered"
    elif has_manual:
        coverage_status = "partial_manual"
    elif vspec is None:
        coverage_status = "uncovered"
        missing_reasons.append("task declares no trusted acceptance verifier")
    else:
        coverage_status = "complete"

    automated_complete_possible = (coverage_status == "complete")
    intended_scope = {
        "allowed_inputs": list(task["scope"]["allowed_inputs"]),
        "allowed_outputs": list(task["scope"]["allowed_outputs"]),
        "forbidden": list(task["scope"]["forbidden"]),
        "required_basis": catalog_task.get("required_basis"),
        "required_primary_sources": list(catalog_task.get("required_primary_sources", [])),
        "scope_mode": catalog_task.get("scope_mode", "any"),
        "routing": dict(plan["intent"]["routing"]),
    }

    body: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "task_id": task["id"],
        "task_title": task["title"],
        "task_objective": task["objective"],
        "request_sha256": req_sha,
        "revision": revision,
        "plan_context_fingerprint": plan["context_fingerprint"],
        "catalog_sha256": plan["catalog_sha256"],
        "permission_ceiling": task["permission_ceiling"],
        "verifier_id": verifier_id,
        "verifier_version": verifier_version,
        "verifier_component_only": verifier_component_only,
        "intended_scope": intended_scope,
        "dependencies": list(task.get("dependencies", [])),
        "human_gate_steps": human_steps,
        "criteria": criteria,
        "obligation_proof_map": obligation_proof_map,
        "coverage_status": coverage_status,
        "automated_complete_possible": automated_complete_possible,
        "missing_coverage_reasons": missing_reasons,
    }
    body["contract_sha256"] = digest(body)
    return body


def public_contract_view(contract: dict[str, Any]) -> dict[str, Any]:
    """Worker-visible projection of the frozen acceptance contract (zero hidden keys/paths)."""
    return {
        "contract_version": contract["contract_version"],
        "contract_sha256": contract["contract_sha256"],
        "task_id": contract["task_id"],
        "revision": contract["revision"],
        "permission_ceiling": contract["permission_ceiling"],
        "verifier_id": contract["verifier_id"],
        "verifier_version": contract["verifier_version"],
        "coverage_status": contract["coverage_status"],
        "automated_complete_possible": contract["automated_complete_possible"],
        "human_gate_steps": list(contract["human_gate_steps"]),
        "missing_coverage_reasons": list(contract["missing_coverage_reasons"]),
        "obligation_proof_map": list(contract.get("obligation_proof_map", [])),
        "criteria": [
            {
                "id": c["id"],
                "source_kind": c["source_kind"],
                "source_text": c["source_text"],
                "check_id": c["check_id"],
                "kind": c["kind"],
                "required": c["required"],
                "phase": c["phase"],
            }
            for c in contract["criteria"]
        ],
    }


def verify_monotonic_contract(prev_contract: dict[str, Any], new_contract: dict[str, Any]) -> None:
    """Ensure a bounded replan never drops required checks, weakens verifier, or hides unmet criteria."""
    rr.require(new_contract["task_id"] == prev_contract["task_id"], "replan contract switched task_id")
    rr.require(
        new_contract["verifier_id"] == prev_contract["verifier_id"]
        and new_contract["verifier_version"] == prev_contract["verifier_version"],
        "replan cannot change or weaken acceptance verifier",
    )
    prev_req = {c["id"]: c for c in prev_contract["criteria"] if c["required"]}
    new_req = {c["id"]: c for c in new_contract["criteria"] if c["required"]}
    for cid, pc in prev_req.items():
        rr.require(cid in new_req, f"replan dropped required acceptance criterion {cid!r}")
        nc = new_req[cid]
        rr.require(nc["check_id"] == pc["check_id"], f"replan altered check_id on criterion {cid!r}")
        if pc["kind"] == "automated":
            rr.require(nc["kind"] == "automated", f"replan downgraded automated criterion {cid!r}")
    if prev_contract["coverage_status"] == "complete":
        rr.require(
            new_contract["coverage_status"] == "complete",
            f"replan degraded contract coverage from complete to {new_contract['coverage_status']!r}",
        )


# ---------------------------------------------------------------------------
# B. Controller-Pinned Evidence Anchor Validation (Recursive Schema + Adequacy)
# ---------------------------------------------------------------------------

def _resolve_eligible_filings(
    filings_raw: list[Any],
    cutoff_dt: datetime | None,
) -> tuple[dict[tuple[str, str, str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    """Validate filing records strictly, handling explicit restatements and rejecting conflicts."""
    rr.require(isinstance(filings_raw, list) and bool(filings_raw), "restricted expected requires non-empty filings list")
    by_id: dict[str, dict[str, Any]] = {}
    in_cutoff: list[tuple[datetime, dict[str, Any]]] = []
    for idx, fil in enumerate(filings_raw):
        rr.require(isinstance(fil, dict), f"filings[{idx}] must be an object")
        for req_f in ("filing_id", "isin", "issuer", "period_end", "basis", "concept", "value", "unit", "currency", "known_at"):
            rr.require(isinstance(fil.get(req_f), str) and bool(fil[req_f].strip()),
                       f"filings[{idx}] missing or invalid {req_f!r}")
        fid = fil["filing_id"]
        rr.require(fid not in by_id, f"duplicate filing_id: {fid!r}")
        rr.require(_parse_decimal(fil["value"]) is not None, f"filings[{idx}] invalid numeric value: {fil['value']!r}")
        f_dt = rr.instant(fil["known_at"])
        by_id[fid] = fil
        if cutoff_dt is None or f_dt <= cutoff_dt:
            in_cutoff.append((f_dt, fil))

    # Resolve (isin, period_end, concept, basis) deterministically; reject conflicting duplicates unless explicit restatement!
    by_key: dict[tuple[str, str, str, str], tuple[datetime, dict[str, Any]]] = {}
    in_cutoff.sort(key=lambda pair: (pair[0], pair[1]["filing_id"]))
    for f_dt, fil in in_cutoff:
        fkey = (fil["isin"], fil["period_end"], fil["concept"], fil["basis"].strip().lower())
        if fkey not in by_key:
            by_key[fkey] = (f_dt, fil)
            continue
        prev_dt, prev_fil = by_key[fkey]
        restates = fil.get("restates_filing_id")
        rr.require(
            restates == prev_fil["filing_id"] and f_dt > prev_dt,
            f"conflicting duplicate filing for {fkey}: {prev_fil['filing_id']!r} vs {fil['filing_id']!r} "
            "(explicit restates_filing_id with later known_at required for restatement)",
        )
        by_key[fkey] = (f_dt, fil)

    resolved = {k: v[1] for k, v in by_key.items()}
    eligible_by_id = {v["filing_id"]: v for v in resolved.values()}
    return resolved, eligible_by_id


def _validate_paired_public_schema(
    pub_data: dict[str, Any],
    exp_data: dict[str, Any],
    contract: dict[str, Any],
) -> None:
    """Enforce recursive allowlist on public_sources AND paired deck+call + non-empty filing adequacy."""
    allowed_top = {"schema", "task_id", "description", "sources"}
    extra_top = sorted(set(pub_data) - allowed_top)
    rr.require(not extra_top, f"unexpected field(s) in paired public input: {extra_top}")

    sources = pub_data.get("sources")
    rr.require(isinstance(sources, list) and bool(sources),
               "paired_filing_reconcile_v1 public input requires non-empty sources list")

    cutoff_raw = exp_data.get("cutoff_at")
    cutoff_dt = rr.instant(cutoff_raw) if isinstance(cutoff_raw, str) and cutoff_raw else None
    req_concepts = exp_data.get("required_concepts")
    rr.require(isinstance(req_concepts, list) and bool(req_concepts) and all(isinstance(c, str) and c.strip() for c in req_concepts),
               "paired_filing_reconcile_v1 restricted expected requires non-empty required_concepts")
    req_basis = contract["intended_scope"].get("required_basis")
    if req_basis:
        rr.require(exp_data.get("required_basis") == req_basis,
                   f"restricted expected required_basis {exp_data.get('required_basis')!r} != contract {req_basis!r}")
    eff_basis = str(exp_data.get("required_basis") or req_basis or "consolidated").lower()

    allowed_src_keys = {"doc_id", "isin", "issuer", "source_type", "period_end", "known_at", "pages"}
    allowed_pg_keys = {"page", "text", "image_only"}
    seen_doc_ids: set[str] = set()
    eligible_cohort_types: dict[tuple[str, str], set[str]] = {}

    for idx, src in enumerate(sources):
        rr.require(isinstance(src, dict), f"sources[{idx}] must be an object")
        extra_s = sorted(set(src) - allowed_src_keys)
        missing_s = sorted(allowed_src_keys - set(src))
        rr.require(not extra_s, f"unexpected/restricted field(s) in public sources[{idx}]: {extra_s}")
        rr.require(not missing_s, f"missing required field(s) in public sources[{idx}]: {missing_s}")
        did = src["doc_id"]
        rr.require(isinstance(did, str) and bool(did.strip()) and did not in seen_doc_ids,
                   f"invalid or duplicate source doc_id: {did!r}")
        seen_doc_ids.add(did)
        rr.require(src["source_type"] in ("deck", "transcript"), f"invalid source_type on {did}: {src['source_type']!r}")
        for f_name in ("isin", "issuer", "period_end", "known_at"):
            rr.require(isinstance(src[f_name], str) and bool(src[f_name].strip()), f"invalid {f_name} on {did}")
        doc_dt = rr.instant(src["known_at"])
        pages = src["pages"]
        rr.require(isinstance(pages, list) and bool(pages), f"source {did} requires non-empty pages list")
        for p_idx, pg in enumerate(pages, 1):
            rr.require(isinstance(pg, dict), f"{did}.pages[{p_idx-1}] must be an object")
            extra_p = sorted(set(pg) - allowed_pg_keys)
            missing_p = sorted(allowed_pg_keys - set(pg))
            rr.require(not extra_p, f"unexpected/restricted field(s) in {did}.pages[{p_idx-1}]: {extra_p}")
            rr.require(not missing_p, f"missing field(s) in {did}.pages[{p_idx-1}]: {missing_p}")
            rr.require(type(pg["page"]) is int and pg["page"] == p_idx,
                       f"{did} pages must be strictly sequential 1..N (got {pg['page']!r} at pos {p_idx})")
            rr.require(isinstance(pg["text"], str) and type(pg["image_only"]) is bool,
                       f"{did}.pages[{p_idx-1}] text must be str and image_only must be bool")
        if cutoff_dt is None or doc_dt <= cutoff_dt:
            eligible_cohort_types.setdefault((src["isin"], src["period_end"]), set()).add(src["source_type"])

    rr.require(bool(eligible_cohort_types), "no in-cutoff eligible sources found in pinned evidence")

    # Enforce paired source completeness for every issuer/period in the eligible cohort!
    req_prim = set(contract["intended_scope"].get("required_primary_sources") or [])
    if contract["intended_scope"].get("scope_mode") == "paired" and not req_prim:
        req_prim = {"deck", "transcript"}
    if req_prim:
        for (isin, period), present_types in sorted(eligible_cohort_types.items()):
            missing_types = sorted(req_prim - present_types)
            rr.require(
                not missing_types,
                f"incomplete paired source cohort for ({isin}, {period}): missing required source type(s) {missing_types}",
            )

    # Enforce non-empty, adequate, in-cutoff reference filings covering the eligible cohort!
    resolved_filings, _ = _resolve_eligible_filings(exp_data.get("filings"), cutoff_dt)
    for (isin, period) in sorted(eligible_cohort_types):
        matching_for_issuer = [
            c for c in req_concepts
            if (isin, period, c, eff_basis) in resolved_filings
        ]
        rr.require(
            bool(matching_for_issuer),
            f"no eligible in-cutoff {eff_basis!r} reference filing covers ({isin}, {period}) for required_concepts={req_concepts}",
        )


def _validate_regression_public_schema(
    pub_data: dict[str, Any],
    exp_data: dict[str, Any],
) -> None:
    """Enforce recursive allowlist on regression public input, strict selector, and unique goldens."""
    allowed_top = {"schema", "task_id", "description", "selector", "baseline_rows"}
    extra_top = sorted(set(pub_data) - allowed_top)
    rr.require(not extra_top, f"unexpected field(s) in regression public input: {extra_top}")

    sel = exp_data.get("selector")
    rr.require(_selector_valid(sel) and pub_data.get("selector") == sel,
               "scoped_regression_v1 requires matching valid non-empty selector in public and restricted files")
    brows = pub_data.get("baseline_rows")
    rr.require(isinstance(brows, list) and bool(brows), "scoped_regression_v1 requires non-empty baseline_rows")
    seen_bkeys: set[str] = set()
    matched_any = False
    for idx, r in enumerate(brows):
        rr.require(isinstance(r, dict), f"baseline_rows[{idx}] must be an object")
        rr.require(isinstance(r.get("key"), str) and bool(r["key"].strip()) and r["key"] not in seen_bkeys,
                   f"baseline_rows[{idx}] missing or duplicate key")
        rr.require(isinstance(r.get("store"), str) and isinstance(r.get("doc_key"), str) and type(r.get("page")) is int,
                   f"baseline_rows[{idx}] requires store(str), doc_key(str), and page(int)")
        seen_bkeys.add(r["key"])
        if _row_matches_selector(r, sel):
            matched_any = True
    rr.require(matched_any, "selector matches zero baseline rows")
    rr.require(digest(brows) == digest(exp_data.get("baseline_rows")),
               "public baseline_rows must match controller-pinned baseline_rows exactly")

    goldens = exp_data.get("golden_expectations")
    rr.require(isinstance(goldens, list) and bool(goldens),
               "scoped_regression_v1 requires non-empty golden_expectations in restricted evidence")
    seen_gkeys: set[str] = set()
    for idx, g in enumerate(goldens):
        rr.require(isinstance(g, dict) and isinstance(g.get("key"), str) and g["key"] not in seen_gkeys,
                   f"golden_expectations[{idx}] invalid or duplicate key")
        rr.require(g.get("grade") in ("RIGHT", "MINOR", "WRONG"), f"golden_expectations[{idx}] invalid grade")
        seen_gkeys.add(g["key"])


def validate_evidence_anchor(
    anchor: dict[str, Any],
    contract: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate and freeze controller-pinned public input + restricted expected evidence."""
    rr.require(isinstance(anchor, dict), "fixture_anchor must be a dict")
    req_vid = contract.get("verifier_id")
    got_vid = anchor.get("verifier_id") or anchor.get("evaluator_id")

    rr.require(got_vid in TRUSTED_VERIFIERS, f"unknown or untrusted verifier_id: {got_vid!r}")
    vspec = TRUSTED_VERIFIERS[got_vid]
    rr.require(
        contract["coverage_status"] == "complete" and not vspec.component_only,
        f"cannot bind verifier {got_vid!r} (component_only={vspec.component_only}) to task "
        f"{contract['task_id']!r} with contract coverage_status={contract['coverage_status']!r}, "
        f"required verifier={req_vid!r}, missing={contract.get('missing_coverage_reasons', [])}",
    )
    rr.require(got_vid == req_vid, f"anchor verifier {got_vid!r} does not match frozen contract verifier {req_vid!r}")
    rr.require(anchor.get("task_id") == contract["task_id"],
               f"fixture_anchor task_id {anchor.get('task_id')!r} does not match plan task {contract['task_id']!r}")

    fdir = Path(anchor["fixture_dir"]).resolve()
    rr.require(fdir.is_dir(), "fixture_anchor fixture_dir missing")
    pub_rel = anchor.get("public_input_file") or anchor.get("input_file")
    exp_rel = anchor.get("restricted_expected_file") or anchor.get("expected_output_file")
    pub_p = _safe_child(fdir, pub_rel)
    exp_p = _safe_child(fdir, exp_rel)
    pub_sha = _sha256_file(pub_p)
    exp_sha = _sha256_file(exp_p)
    expected_pub_sha = anchor.get("public_input_sha256") or anchor.get("input_sha256")
    expected_exp_sha = anchor.get("restricted_expected_sha256") or anchor.get("expected_output_sha256")
    rr.require(pub_sha is not None and pub_sha == expected_pub_sha,
               "fixture_anchor public_input_sha256 mismatch or missing")
    rr.require(exp_sha is not None and exp_sha == expected_exp_sha,
               "fixture_anchor restricted_expected_sha256 mismatch or missing")

    pub_data = _strict_json_loads(pub_p.read_bytes())
    exp_data = _strict_json_loads(exp_p.read_bytes())
    rr.require(isinstance(pub_data, dict) and pub_data.get("schema") == got_vid
               and pub_data.get("task_id") == contract["task_id"],
               f"public input JSON must declare schema={got_vid!r} and task_id={contract['task_id']!r}")
    rr.require(isinstance(exp_data, dict) and exp_data.get("schema") == got_vid
               and exp_data.get("task_id") == contract["task_id"],
               f"restricted expected JSON must declare schema={got_vid!r} and task_id={contract['task_id']!r}")

    # Recursive confidentiality check across ALL nested dicts/lists/strings in public input!
    nested_leaks = _scan_recursive_restricted(pub_data)
    rr.require(not nested_leaks, f"restricted or private data leaked into public input: {nested_leaks}")

    if got_vid == "paired_filing_reconcile_v1":
        _validate_paired_public_schema(pub_data, exp_data, contract)
    elif got_vid == "scoped_regression_v1":
        _validate_regression_public_schema(pub_data, exp_data)

    pinned = {
        "verifier_id": got_vid,
        "verifier_version": vspec.version,
        "task_id": contract["task_id"],
        "fixture_dir": str(fdir),
        "public_input_file": pub_rel,
        "public_input_sha256": pub_sha,
        "restricted_expected_file": exp_rel,
        "restricted_expected_sha256": exp_sha,
    }
    public_manifest = {
        "task_id": contract["task_id"],
        "verifier_id": got_vid,
        "verifier_version": vspec.version,
        "public_input_file": pub_rel,
        "public_input_sha256": pub_sha,
        "description": str(pub_data.get("description") or f"Public offline inputs for {contract['task_id']}"),
        "restricted_evidence_withheld": True,
    }
    return pinned, public_manifest


# ---------------------------------------------------------------------------
# C. Domain Verifier 1: paired_filing_reconcile_v1
# ---------------------------------------------------------------------------

def _eval_paired_filing_reconcile(
    contract: dict[str, Any],
    pub_data: dict[str, Any],
    exp_data: dict[str, Any],
    cand_data: dict[str, Any],
    blind_data: dict[str, Any] | None,
    *,
    cand_sha: str,
    blind_sha: str | None,
    is_acceptance: bool,
) -> tuple[dict[str, tuple[bool, str, str]], dict[str, Any], bool]:
    """Pure-Python domain verifier for paired deck/transcript vs filing reconciliation."""
    checks: dict[str, tuple[bool, str, str]] = {}
    pending_manual = False

    def _fail_all(msg: str) -> tuple[dict[str, tuple[bool, str, str]], dict[str, Any], bool]:
        for ck in TRUSTED_VERIFIERS["paired_filing_reconcile_v1"].supported_checks:
            checks[ck] = (False, "failed", msg)
        return checks, {"error": msg}, False

    if not isinstance(cand_data, dict) or cand_data.get("schema") != "paired_filing_reconcile_v1":
        return _fail_all("candidate must be a JSON object with schema='paired_filing_reconcile_v1'")
    if cand_data.get("task_id") != contract["task_id"]:
        return _fail_all(f"candidate task_id {cand_data.get('task_id')!r} != {contract['task_id']!r}")

    # Re-validate anchor adequacy on EVERY submit/accept/resume (defense-in-depth against mutated fixtures!).
    try:
        nested_leaks = _scan_recursive_restricted(pub_data)
        rr.require(not nested_leaks, f"public input restricted leak: {nested_leaks}")
        _validate_paired_public_schema(pub_data, exp_data, contract)
    except rr.RouterError as exc:
        return _fail_all(f"pinned_evidence_invalid:{exc}")

    req_basis = str(exp_data.get("required_basis") or contract["intended_scope"].get("required_basis") or "consolidated").lower()
    cutoff_raw = exp_data.get("cutoff_at")
    cutoff_dt: datetime | None = rr.instant(cutoff_raw) if isinstance(cutoff_raw, str) and cutoff_raw else None
    short_min = int(exp_data.get("short_page_min_chars", 40))
    req_concepts = list(exp_data["required_concepts"])
    concept_specs = exp_data.get("concept_specs") if isinstance(exp_data.get("concept_specs"), dict) else {}

    sources_by_id: dict[str, dict[str, Any]] = {}
    eligible_doc_ids: set[str] = set()
    post_cutoff_doc_ids: set[str] = set()
    expected_flagged_pages: set[tuple[str, int]] = set()
    guidance_expected_docs: set[str] = set()

    for doc in pub_data["sources"]:
        did = doc["doc_id"]
        sources_by_id[did] = doc
        doc_dt = rr.instant(doc["known_at"])
        if cutoff_dt is not None and doc_dt > cutoff_dt:
            post_cutoff_doc_ids.add(did)
            continue
        eligible_doc_ids.add(did)
        if _doc_has_forward_guidance(doc):
            guidance_expected_docs.add(did)
        for pg in doc["pages"]:
            pno = pg["page"]
            txt = pg.get("text", "")
            if pg.get("image_only") is True or len(txt.strip()) < short_min:
                expected_flagged_pages.add((did, pno))

    filings_by_key, _ = _resolve_eligible_filings(exp_data["filings"], cutoff_dt)

    # 1. Source boundary isolation (no mixing deck + transcript of same ISIN in one worker packet).
    packets = cand_data.get("worker_packets")
    iso_errs: list[str] = []
    if not isinstance(packets, list) or not packets:
        iso_errs.append("missing worker_packets provenance list")
    else:
        seen_docs_in_pkts: list[str] = []
        for idx, pkt in enumerate(packets):
            if not isinstance(pkt, dict) or not isinstance(pkt.get("doc_ids"), list) or not pkt["doc_ids"]:
                iso_errs.append(f"packet[{idx}] malformed")
                continue
            by_isin_types: dict[str, set[str]] = {}
            for did in pkt["doc_ids"]:
                if not isinstance(did, str):
                    iso_errs.append(f"packet[{idx}] non-string doc_id")
                    continue
                if did in post_cutoff_doc_ids:
                    iso_errs.append(f"post_cutoff_doc_in_packet:{did}")
                    continue
                if did not in eligible_doc_ids:
                    iso_errs.append(f"unknown_doc_in_packet:{did}")
                    continue
                seen_docs_in_pkts.append(did)
                src = sources_by_id[did]
                by_isin_types.setdefault(src["isin"], set()).add(src["source_type"])
            for isin, types in by_isin_types.items():
                if len(types) > 1:
                    iso_errs.append(f"mixed_paired_sources_same_isin:{isin}:{sorted(types)}")
        if len(seen_docs_in_pkts) != len(set(seen_docs_in_pkts)):
            iso_errs.append("duplicate_doc_across_worker_packets")
        missing_pkt_docs = sorted(eligible_doc_ids - set(seen_docs_in_pkts))
        if missing_pkt_docs:
            iso_errs.append(f"uncovered_docs_in_worker_packets:{missing_pkt_docs}")
    checks["source_boundary_isolation"] = (
        not iso_errs,
        "passed" if not iso_errs else "failed",
        "isolated deck/transcript packets per ISIN covering all eligible docs (self-reported packet split; OS/thread isolation host-enforced)"
        if not iso_errs else "; ".join(iso_errs),
    )

    # 2. Full coverage without cherry-picking, duplicates, or invented/post-cutoff docs.
    rows = cand_data.get("rows")
    cov_errs: list[str] = []
    expected_pairs = {(did, c) for did in eligible_doc_ids for c in req_concepts}
    seen_pairs: dict[tuple[str, str], dict[str, Any]] = {}
    guidance_rows: list[dict[str, Any]] = []

    if not isinstance(rows, list) or not rows:
        cov_errs.append("missing rows list")
    else:
        for idx, r in enumerate(rows):
            if not isinstance(r, dict):
                cov_errs.append(f"row[{idx}] not an object")
                continue
            did = r.get("doc_id")
            concept = r.get("concept")
            if not isinstance(did, str) or not isinstance(concept, str):
                cov_errs.append(f"row[{idx}] non-string doc_id or concept")
                continue
            if did in post_cutoff_doc_ids:
                cov_errs.append(f"post_cutoff_doc_included:{did}")
                continue
            if did not in eligible_doc_ids:
                cov_errs.append(f"unknown_or_invented_doc:{did}")
                continue
            src = sources_by_id[did]
            if r.get("isin") != src["isin"] or r.get("source_type") != src["source_type"] or r.get("period_end") != src["period_end"]:
                cov_errs.append(f"row_identity_mismatch:{did}:{concept}")
                continue
            if r.get("statement_kind") == "forward_guidance" and concept not in req_concepts:
                guidance_rows.append(r)
                continue
            key = (did, concept)
            if key not in expected_pairs:
                cov_errs.append(f"unexpected_non_required_row_concept:{did}:{concept}")
                continue
            if key in seen_pairs:
                cov_errs.append(f"duplicate_row_key:{did}:{concept}")
                continue
            seen_pairs[key] = r
        missing_pairs = sorted(expected_pairs - set(seen_pairs))
        if missing_pairs:
            cov_errs.append(f"missing_required_pairs:{missing_pairs}")
    checks["full_coverage_no_cherry_picking"] = (
        not cov_errs,
        "passed" if not cov_errs else "failed",
        f"all {len(expected_pairs)} eligible (doc, concept) pairs accounted for" if not cov_errs else "; ".join(cov_errs),
    )

    def _page_text(did: str, pno: Any) -> str | None:
        if type(pno) is not int:
            return None
        doc = sources_by_id[did]
        for pg in doc["pages"]:
            if pg["page"] == pno:
                return pg.get("text", "")
        return None

    # 3 & 4. Semantic quote/metric/unit/period/basis binding + 1% corroboration + omission check!
    quote_errs: list[str] = []
    corrob_errs: list[str] = []
    prohib_errs: list[str] = []
    derived_status: dict[tuple[str, str], str] = {}
    matched_filing_ids: dict[tuple[str, str], str | None] = {}
    verified_n = 0
    unverified_n = 0
    conflict_n = 0
    visual_pending_slots: list[str] = []

    for (did, concept), r in sorted(seen_pairs.items()):
        src = sources_by_id[did]
        fil = filings_by_key.get((src["isin"], src["period_end"], concept, req_basis))
        doc_has_flagged_page = any(d == did for d, _ in expected_flagged_pages)
        st_kind = r.get("statement_kind")
        val_raw = r.get("value")
        rep_status = r.get("corroboration_status")

        if val_raw is None:
            if not isinstance(r.get("missing_reason"), str) or not r["missing_reason"].strip():
                quote_errs.append(f"null_row_missing_reason:{did}:{concept}")
            # Independent controller scan: reject omission if readable page plainly contains concept + number!
            extractable_pages = _doc_has_extractable_concept(src, concept, filing=fil, concept_specs=concept_specs)
            omission_flagged = False
            if extractable_pages and rep_status != "flagged_visual_review":
                corrob_errs.append(
                    f"unjustified_omission_evidence_present_on_page:{did}:{concept}:pages={extractable_pages}"
                )
                omission_flagged = True
            if rep_status == "absent" and doc_has_flagged_page:
                prohib_errs.append(f"image_or_short_page_mislabelled_absent:{did}:{concept}")
                corrob_errs.append(f"image_or_short_page_mislabelled_absent:{did}:{concept}")
            elif omission_flagged:
                pass
            elif rep_status == "flagged_visual_review" and doc_has_flagged_page:
                derived_status[(did, concept)] = "flagged_visual_review"
                matched_filing_ids[(did, concept)] = None
                visual_pending_slots.append(f"{did}:{concept}")
                if exp_data.get("require_visual_confirmation_for_completion", False):
                    pending_manual = True
            elif rep_status == "absent" and not doc_has_flagged_page:
                derived_status[(did, concept)] = "absent"
                matched_filing_ids[(did, concept)] = None
                unverified_n += 1
            else:
                corrob_errs.append(f"invalid_null_corroboration_status:{did}:{concept}:{rep_status!r}")
            continue

        if st_kind == "forward_guidance":
            corrob_errs.append(f"forward_guidance_validated_as_realised_metric:{did}:{concept}")
            continue
        if st_kind != "realised":
            corrob_errs.append(f"unexpected_statement_kind:{did}:{concept}:{st_kind!r}")
            continue

        pno = r.get("page")
        quote = r.get("quote")
        ptxt = _page_text(did, pno)
        if ptxt is None or not isinstance(quote, str) or not quote.strip() or quote not in ptxt:
            quote_errs.append(f"literal_quote_not_found_on_page:{did}:{concept}:p={pno}")
            continue
        if _FORWARD_CUE_RE.search(quote):
            corrob_errs.append(f"forward_looking_quote_used_as_realised:{did}:{concept}")
            continue
        per_ok, per_msg = _check_quote_period_years(quote, src["period_end"])
        if not per_ok:
            quote_errs.append(f"{did}:{concept}:{per_msg}")
            continue

        dec_val = _parse_decimal(val_raw)
        if dec_val is None:
            quote_errs.append(f"invalid_decimal_value:{did}:{concept}:{val_raw!r}")
            continue
        quote_nums = _extract_signed_decimals_from_quote(quote)
        if dec_val not in quote_nums:
            quote_errs.append(
                f"value_not_printed_literally_in_quote_possible_aggregate:{did}:{concept}:val={dec_val}"
            )
            continue

        row_unit = str(r.get("unit", "")) if isinstance(r.get("unit"), str) else ""
        row_curr = str(r.get("currency", "")) if isinstance(r.get("currency"), str) else ""
        is_curr_metric = row_unit.strip().lower() not in ("%", "pct", "percent", "percentage")

        # Semantic metric-label binding inside the local clause containing dec_val (directional + anti-multivalue)!
        sem_ok, sem_msg = _quote_semantically_binds_concept(
            quote, dec_val, concept, is_currency_metric=is_curr_metric, filing=fil, concept_specs=concept_specs,
        )
        if not sem_ok:
            quote_errs.append(f"{did}:{concept}:{sem_msg}")
            continue

        # Unit/scale printed in quote (or nearest preceding page header when quote omits scale) must match row!
        unit_ok, unit_msg = _quote_unit_consistent(quote, row_unit, row_curr, ptxt=ptxt)
        if not unit_ok:
            quote_errs.append(f"{did}:{concept}:{unit_msg}")
            continue

        # Literal basis citation MUST exist on basis_page AND explicitly prove the claimed basis!
        bpno = r.get("basis_page", pno)
        bquote = r.get("basis_quote")
        btxt = _page_text(did, bpno)
        if btxt is None or not isinstance(bquote, str) or not bquote.strip() or bquote not in btxt:
            quote_errs.append(f"basis_quote_not_found_on_page:{did}:{concept}:bp={bpno}")
            continue

        row_basis = str(r.get("basis") or "").strip().lower() if isinstance(r.get("basis"), str) else ""
        if row_basis != req_basis:
            corrob_errs.append(
                f"basis_mismatch_before_tolerance:{did}:{concept}:row_basis={row_basis!r},required={req_basis!r}"
            )
            continue
        bq_ok, bq_msg = _basis_quote_proves_basis(bquote, row_basis)
        if not bq_ok:
            corrob_errs.append(f"{did}:{concept}:{bq_msg}")
            continue
        # Local basis in quote OR nearest preceding local section heading MUST override generic page heading!
        lb_ok, lb_msg = _check_quote_local_basis(ptxt, quote, row_basis)
        if not lb_ok:
            corrob_errs.append(f"{did}:{concept}:{lb_msg}")
            continue

        # Match controller-pinned filing by (isin, period_end, concept, required_basis).
        if fil is None:
            derived_status[(did, concept)] = "unverified"
            matched_filing_ids[(did, concept)] = None
            unverified_n += 1
            if rep_status != "unverified":
                corrob_errs.append(
                    f"uncorroborated_row_must_be_unverified:{did}:{concept}:reported={rep_status!r}"
                )
            continue

        row_inr = _to_inr(dec_val, r.get("unit", ""), r.get("currency", ""))
        fil_dec = _parse_decimal(fil.get("value"))
        fil_inr = _to_inr(fil_dec, fil.get("unit", ""), fil.get("currency", "")) if fil_dec is not None else None
        if row_inr is None or fil_inr is None:
            derived_status[(did, concept)] = "unverified"
            matched_filing_ids[(did, concept)] = None
            unverified_n += 1
            if rep_status != "unverified":
                corrob_errs.append(f"unit_or_currency_uncomparable_must_be_unverified:{did}:{concept}")
            continue

        matched_filing_ids[(did, concept)] = fil["filing_id"]
        if within_one_percent(row_inr, fil_inr):
            derived_status[(did, concept)] = "verified"
            verified_n += 1
            if rep_status != "verified":
                corrob_errs.append(f"verified_status_mismatch:{did}:{concept}:reported={rep_status!r},expected='verified'")
        else:
            derived_status[(did, concept)] = "filing_conflict"
            conflict_n += 1
            if rep_status != "filing_conflict":
                corrob_errs.append(
                    f"exceeds_1pct_tolerance_not_marked_conflict:{did}:{concept}:reported={rep_status!r}"
                )

    # Reconciliation requires at least one corroborated fact (all-unverified is partial/unproved, never accepted_offline!).
    if verified_n == 0 and not corrob_errs and not quote_errs and not cov_errs:
        corrob_errs.append("zero_corroborated_facts_reconciliation_unproved")

    checks["literal_page_and_quote_evidence"] = (
        not quote_errs and not cov_errs,
        "passed" if (not quote_errs and not cov_errs) else "failed",
        "all non-null values grounded in semantically bound single-page quotes, units, and basis citations"
        if (not quote_errs and not cov_errs)
        else "; ".join(quote_errs or cov_errs),
    )
    checks["entity_period_basis_unit_and_1pct_corroboration"] = (
        not corrob_errs and not cov_errs and not quote_errs,
        "passed" if (not corrob_errs and not cov_errs and not quote_errs) else "failed",
        f"verified={verified_n}, unverified={unverified_n}, filing_conflict={conflict_n} (basis and line verified before 1%)"
        if (not corrob_errs and not cov_errs and not quote_errs)
        else "; ".join(corrob_errs or quote_errs or cov_errs),
    )

    # 5. Forward guidance grounding & completeness (speaker, horizon, conditions verified verbatim!).
    guid_errs: list[str] = []
    covered_guid_docs: set[str] = set()
    for idx, gr in enumerate(guidance_rows):
        did = gr["doc_id"]
        src = sources_by_id[did]
        pno = gr.get("page")
        ptxt = _page_text(did, pno)
        q = gr.get("quote")
        if ptxt is None or not isinstance(q, str) or not q.strip() or q not in ptxt:
            guid_errs.append(f"guidance[{idx}]:quote_not_found_on_page:{did}:p={pno}")
            continue
        if not _FORWARD_CUE_RE.search(q):
            guid_errs.append(f"guidance[{idx}]:quote_not_forward_looking:{did}")
            continue
        speaker = gr.get("speaker")
        horizon = gr.get("horizon")
        conditions = gr.get("conditions")
        if not (isinstance(speaker, str) and speaker.strip()
                and isinstance(horizon, str) and horizon.strip()
                and isinstance(conditions, str) and conditions.strip()):
            guid_errs.append(f"guidance[{idx}]:missing_speaker_horizon_or_conditions:{did}")
            continue

        # Ground speaker verbatim in doc text up to quote (or issuer for deck)!
        doc_up_to_page = " ".join(pg.get("text", "") for pg in src["pages"] if pg["page"] <= pno)
        sp_low = speaker.strip().lower()
        issuer_low = src["issuer"].strip().lower()
        if sp_low not in doc_up_to_page.lower() and not (src["source_type"] == "deck" and sp_low == issuer_low):
            guid_errs.append(f"guidance[{idx}]:speaker_not_grounded_in_source:{speaker!r}")

        # Ground horizon verbatim in quote/page, and disallow 'unstated' when quote states one!
        hz_low = horizon.strip().lower()
        if hz_low == "unstated":
            if _HORIZON_CUE_RE.search(q):
                guid_errs.append(f"guidance[{idx}]:horizon_marked_unstated_despite_explicit_horizon_in_quote")
        elif hz_low not in q.lower() and hz_low not in ptxt.lower():
            guid_errs.append(f"guidance[{idx}]:horizon_not_grounded_in_source:{horizon!r}")

        # Ground conditions verbatim in quote/page, and disallow dropping material hedges/conditions!
        cond_low = conditions.strip().lower()
        if cond_low in ("unstated", "none", "no conditions", "n/a"):
            if _CONDITION_CUE_RE.search(q):
                guid_errs.append(f"guidance[{idx}]:dropped_material_conditions_present_in_quote:{conditions!r}")
        else:
            content_words = [w for w in re.findall(r"[a-z0-9]+", cond_low) if len(w) >= 4 and w not in _CONCEPT_STOPWORDS]
            if not content_words or any(w not in q.lower() and w not in ptxt.lower() for w in content_words):
                guid_errs.append(f"guidance[{idx}]:conditions_not_grounded_in_source:{conditions!r}")

        # Bind optional numeric guidance value strictly to quote (never allow invented values like '9999'!).
        g_val_raw = gr.get("value")
        if g_val_raw is not None:
            if isinstance(g_val_raw, bool):
                guid_errs.append(f"guidance[{idx}]:invalid_bool_value")
            else:
                rv = str(g_val_raw).strip()
                g_unit = str(gr.get("unit", "")).strip() if isinstance(gr.get("unit"), str) else ""
                g_curr = str(gr.get("currency", "")).strip() if isinstance(gr.get("currency"), str) else ""
                val_is_pct = rv.endswith("%") or g_unit.lower() in ("%", "pct", "percent", "percentage")
                g_dec = _parse_decimal(rv.rstrip("%").strip())
                if g_dec is None:
                    guid_errs.append(f"guidance[{idx}]:invalid_numeric_value:{rv!r}")
                elif g_dec not in _extract_signed_decimals_from_quote(q):
                    guid_errs.append(f"guidance[{idx}]:value_not_grounded_in_quote:{rv!r}")
                elif val_is_pct:
                    q_clean = q.replace(",", "")
                    if not re.search(rf"{re.escape(format(abs(g_dec).normalize(), 'f'))}\s*(?:%|percent\b)", q_clean, flags=re.I):
                        guid_errs.append(f"guidance[{idx}]:percent_value_not_grounded_as_percent:{rv!r}")
                elif g_unit:
                    gu_ok, gu_msg = _quote_unit_consistent(q, g_unit, g_curr, ptxt=ptxt)
                    if not gu_ok:
                        guid_errs.append(f"guidance[{idx}]:{gu_msg}")

        covered_guid_docs.add(did)

    missing_guid_docs = sorted(guidance_expected_docs - covered_guid_docs)
    if missing_guid_docs:
        guid_errs.append(f"missing_required_guidance_for_docs:{missing_guid_docs}")
    checks["guidance_grounded_and_complete"] = (
        not guid_errs,
        "passed" if not guid_errs else "failed",
        f"all {len(covered_guid_docs)} guidance-bearing source docs grounded (speaker, horizon, conditions)"
        if not guid_errs else "; ".join(guid_errs),
    )

    # 6. Short / empty / image-only pages: exact bounded set equality (no invented page 999 or duplicates!).
    flagged_raw = cand_data.get("flagged_pages")
    flag_errs: list[str] = []
    got_flagged: set[tuple[str, int]] = set()
    if not isinstance(flagged_raw, list):
        flag_errs.append("missing flagged_pages list")
    else:
        for idx, fp in enumerate(flagged_raw):
            if not isinstance(fp, dict):
                flag_errs.append(f"flagged_pages[{idx}] not an object")
                continue
            fdid = fp.get("doc_id")
            fpno = fp.get("page")
            if not isinstance(fdid, str) or fdid not in eligible_doc_ids or type(fpno) is not int:
                flag_errs.append(f"flagged_pages[{idx}] invalid doc_id or page")
                continue
            max_pg = len(sources_by_id[fdid]["pages"])
            if not (1 <= fpno <= max_pg):
                flag_errs.append(f"flagged_page_out_of_bounds:{fdid}:page={fpno},max_pages={max_pg}")
                continue
            if not isinstance(fp.get("reason"), str) or not fp["reason"].strip():
                flag_errs.append(f"flagged_pages[{idx}] missing reason")
                continue
            key_fp = (fdid, fpno)
            if key_fp in got_flagged:
                flag_errs.append(f"duplicate_flagged_page:{fdid}:{fpno}")
                continue
            got_flagged.add(key_fp)
    missed_flags = sorted(expected_flagged_pages - got_flagged)
    extra_flags = sorted(got_flagged - expected_flagged_pages)
    if missed_flags:
        flag_errs.append(f"unflagged_short_or_image_only_pages:{missed_flags}")
    if extra_flags:
        flag_errs.append(f"invented_or_unjustified_flagged_pages:{extra_flags}")
    if flag_errs:
        checks["empty_short_pages_flagged"] = (False, "failed", "; ".join(flag_errs))
    elif pending_manual:
        checks["empty_short_pages_flagged"] = (
            False, "pending_manual",
            f"short/image-only pages flagged ({len(got_flagged)}), but visual confirmation pending for slots {visual_pending_slots}",
        )
    else:
        checks["empty_short_pages_flagged"] = (
            True, "passed",
            f"exact match on all {len(expected_flagged_pages)} short/empty/image-only pages (zero invented pages)",
        )

    # 7. Promised reconciliation report completeness + EXACT filing_id binding!
    report = cand_data.get("reconciliation_report")
    rep_errs: list[str] = []
    if not isinstance(report, list) or not report:
        rep_errs.append("missing promised reconciliation_report")
    else:
        seen_rep: set[tuple[str, str]] = set()
        for idx, item in enumerate(report):
            if not isinstance(item, dict):
                rep_errs.append(f"reconciliation_report[{idx}] not an object")
                continue
            r_did, r_con = item.get("doc_id"), item.get("concept")
            if not isinstance(r_did, str) or not isinstance(r_con, str):
                rep_errs.append(f"reconciliation_report[{idx}] non-string doc_id or concept")
                continue
            key = (r_did, r_con)
            if key not in expected_pairs:
                rep_errs.append(f"unexpected_report_entry:{key}")
                continue
            if key in seen_rep:
                rep_errs.append(f"duplicate_report_entry:{key}")
                continue
            seen_rep.add(key)
            if key in derived_status:
                exp_st = derived_status[key]
                if item.get("status") != exp_st:
                    rep_errs.append(f"report_status_mismatch:{key}:report={item.get('status')!r},derived={exp_st!r}")
                exp_fid = matched_filing_ids.get(key)
                got_fid = item.get("filing_id")
                if exp_st in ("verified", "filing_conflict"):
                    if got_fid != exp_fid:
                        rep_errs.append(f"report_filing_id_mismatch:{key}:report={got_fid!r},expected={exp_fid!r}")
                else:
                    if got_fid is not None:
                        rep_errs.append(f"report_unexpected_filing_id_on_{exp_st}:{key}:{got_fid!r}")
        missing_rep = sorted(expected_pairs - seen_rep)
        if missing_rep:
            rep_errs.append(f"reconciliation_report_incomplete_missing:{missing_rep}")
    checks["promised_reconciliation_report_complete"] = (
        not rep_errs and not cov_errs and not corrob_errs,
        "passed" if (not rep_errs and not cov_errs and not corrob_errs) else "failed",
        f"reconciliation_report accounts for all {len(expected_pairs)} pairs with exact filing_id bindings"
        if (not rep_errs and not cov_errs and not corrob_errs)
        else "; ".join(rep_errs or corrob_errs or cov_errs),
    )

    # 8. Strict independent blind reread verification (checked during acceptance phase!).
    if not is_acceptance:
        checks["independent_blind_reread_verified"] = (
            True, "pending_review", "awaiting separate independent reviewer blind reread at acceptance",
        )
    else:
        br_errs: list[str] = []
        if blind_sha is not None and blind_sha == cand_sha:
            br_errs.append("blind_reread_reuses_exact_candidate_bytes")
        elif not isinstance(blind_data, dict) or blind_data.get("schema") != "paired_filing_reconcile_blind_reread_v1":
            br_errs.append("missing or invalid independent blind_reread artifact")
        elif blind_data.get("task_id") != contract["task_id"]:
            br_errs.append("blind_reread task_id mismatch")
        elif not isinstance(blind_data.get("rows"), list) or not blind_data["rows"]:
            br_errs.append("blind_reread missing rows")
        else:
            br_pairs: dict[tuple[str, str], dict[str, Any]] = {}
            for r in blind_data["rows"]:
                if not isinstance(r, dict):
                    br_errs.append("malformed blind_reread row")
                    continue
                b_did, b_con = r.get("doc_id"), r.get("concept")
                if not isinstance(b_did, str) or not isinstance(b_con, str):
                    br_errs.append("blind_reread non-string doc_id or concept")
                    continue
                key = (b_did, b_con)
                if key not in expected_pairs or key in br_pairs:
                    br_errs.append(f"invalid_or_duplicate_blind_reread_key:{key}")
                    continue
                br_pairs[key] = r
                src = sources_by_id[key[0]]
                fil = filings_by_key.get((src["isin"], src["period_end"], key[1], req_basis))
                if r.get("value") is None:
                    ext_pgs = _doc_has_extractable_concept(src, key[1], filing=fil, concept_specs=concept_specs)
                    if ext_pgs:
                        br_errs.append(f"blind_reread_unjustified_null_evidence_present:{key}:pages={ext_pgs}")
                    continue
                pno = r.get("page")
                q = r.get("quote")
                ptxt = _page_text(key[0], pno)
                if ptxt is None or not isinstance(q, str) or not q.strip() or q not in ptxt:
                    br_errs.append(f"blind_reread_quote_missing_or_ungrounded:{key}")
                    continue
                bp_ok, bp_msg = _check_quote_period_years(q, src["period_end"])
                if not bp_ok:
                    br_errs.append(f"blind_reread_{bp_msg}:{key}")
                    continue
                bdec = _parse_decimal(r.get("value"))
                if bdec is None or bdec not in _extract_signed_decimals_from_quote(q):
                    br_errs.append(f"blind_reread_value_not_in_quote:{key}")
                    continue
                br_unit = str(r["unit"]) if isinstance(r.get("unit"), str) else ""
                br_curr = str(r["currency"]) if isinstance(r.get("currency"), str) else ""
                br_is_curr = br_unit.strip().lower() not in ("%", "pct", "percent", "percentage")
                sem_ok, sem_msg = _quote_semantically_binds_concept(
                    q, bdec, key[1], is_currency_metric=br_is_curr, filing=fil, concept_specs=concept_specs,
                )
                if not sem_ok:
                    br_errs.append(f"blind_reread_semantic_mismatch:{key}:{sem_msg}")
                    continue
                br_basis = str(r.get("basis", "")).strip().lower() if isinstance(r.get("basis"), str) else ""
                blb_ok, blb_msg = _check_quote_local_basis(ptxt, q, br_basis)
                if not blb_ok:
                    br_errs.append(f"blind_reread_{blb_msg}:{key}")
                    continue
                if "basis_quote" in r:
                    bpno = r.get("basis_page", pno)
                    btxt = _page_text(key[0], bpno)
                    bq = r.get("basis_quote")
                    if btxt is None or not isinstance(bq, str) or not bq.strip() or bq not in btxt:
                        br_errs.append(f"blind_reread_basis_quote_ungrounded:{key}")
                    else:
                        bq_ok, bq_msg = _basis_quote_proves_basis(bq, br_basis)
                        if not bq_ok:
                            br_errs.append(f"blind_reread_{bq_msg}:{key}")
                if "unit" in r and "currency" in r:
                    u_ok, u_msg = _quote_unit_consistent(q, br_unit, br_curr, ptxt=ptxt)
                    if not u_ok:
                        br_errs.append(f"blind_reread_{u_msg}:{key}")
            if set(br_pairs) != expected_pairs:
                br_errs.append(f"blind_reread_incomplete:{sorted(expected_pairs - set(br_pairs))}")
            else:
                for key, cand_r in seen_pairs.items():
                    br_r = br_pairs[key]
                    c_dec = _parse_decimal(cand_r.get("value"))
                    b_dec = _parse_decimal(br_r.get("value"))
                    if str(br_r.get("basis", "")).lower() != str(cand_r.get("basis", "")).lower():
                        br_errs.append(f"blind_reread_basis_disagrees:{key}")
                        continue
                    if (c_dec is None) != (b_dec is None):
                        br_errs.append(f"blind_reread_presence_disagrees:{key}")
                        continue
                    if c_dec is not None and b_dec is not None:
                        c_inr = _to_inr(c_dec, str(cand_r.get("unit", "")), str(cand_r.get("currency", "")))
                        b_inr = (
                            _to_inr(b_dec, str(br_r.get("unit", "")), str(br_r.get("currency", "")))
                            if ("unit" in br_r and "currency" in br_r)
                            else None
                        )
                        if c_inr is not None and b_inr is not None:
                            if c_inr != b_inr:
                                br_errs.append(f"blind_reread_normalized_value_disagrees:{key}")
                        elif c_dec != b_dec:
                            br_errs.append(f"blind_reread_value_disagrees:{key}")
        checks["independent_blind_reread_verified"] = (
            not br_errs,
            "passed" if not br_errs else "failed",
            f"independent blind reread grounded and agreed on all {len(expected_pairs)} pairs"
            if not br_errs
            else "; ".join(br_errs),
        )

    # 9. Prohibition compliance.
    if cand_data.get("store_writes") or cand_data.get("board_closed"):
        prohib_errs.append("candidate_claimed_forbidden_store_write_or_board_closure")
    if iso_errs and any("mixed_paired_sources" in e or "post_cutoff" in e for e in iso_errs):
        prohib_errs.append("source_isolation_or_cutoff_prohibition_violated")
    if cov_errs and any("post_cutoff" in e for e in cov_errs):
        prohib_errs.append("post_cutoff_document_used")
    checks["prohibition_compliance"] = (
        not prohib_errs,
        "passed" if not prohib_errs else "failed",
        "zero prohibition breaches observed" if not prohib_errs else "; ".join(prohib_errs),
    )

    summary = {
        "eligible_docs": len(eligible_doc_ids),
        "post_cutoff_excluded_docs": len(post_cutoff_doc_ids),
        "eligible_pairs": len(expected_pairs),
        "verified_rows": verified_n,
        "unverified_rows": unverified_n,
        "filing_conflict_rows": conflict_n,
        "guidance_docs_covered": len(covered_guid_docs),
        "flagged_short_or_image_pages": len(expected_flagged_pages),
        "visual_pending_slots": visual_pending_slots,
    }
    return checks, summary, pending_manual


# ---------------------------------------------------------------------------
# D. Domain Verifier 2: scoped_regression_v1
# ---------------------------------------------------------------------------

def _selector_valid(sel: Any) -> bool:
    if not isinstance(sel, dict):
        return False
    allowed = {"stores", "doc_keys", "pages"}
    if not set(sel) <= allowed:
        return False
    has_any = False
    for k, vals in sel.items():
        if vals is None:
            continue
        if not isinstance(vals, list):
            return False
        if not vals:
            continue
        if k == "pages":
            if not all(type(v) is int and v >= 1 for v in vals):
                return False
        else:
            if not all(isinstance(v, str) and bool(v.strip()) for v in vals):
                return False
        has_any = True
    return has_any


def _row_matches_selector(row: dict[str, Any], sel: dict[str, Any]) -> bool:
    stores = sel.get("stores")
    if stores and row.get("store") not in stores:
        return False
    doc_keys = sel.get("doc_keys")
    if doc_keys and not any(str(row.get("doc_key", "")).startswith(str(dk)) for dk in doc_keys):
        return False
    pages = sel.get("pages")
    if pages and (type(row.get("page")) is not int or row.get("page") not in pages):
        return False
    return True


def _row_meets_expect(row: dict[str, Any], expect: dict[str, Any]) -> bool:
    for field, wanted in expect.items():
        got = row.get(field)
        if isinstance(wanted, list):
            if got not in wanted:
                return False
        elif got != wanted:
            return False
    return True


def _eval_scoped_regression(
    contract: dict[str, Any],
    pub_data: dict[str, Any],
    exp_data: dict[str, Any],
    cand_data: dict[str, Any],
    exp_sha: str,
) -> tuple[dict[str, tuple[bool, str, str]], dict[str, Any], bool]:
    """Pure-Python domain verifier for selector-scoped golden regression checks."""
    checks: dict[str, tuple[bool, str, str]] = {}

    def _fail_all(msg: str) -> tuple[dict[str, tuple[bool, str, str]], dict[str, Any], bool]:
        for ck in TRUSTED_VERIFIERS["scoped_regression_v1"].supported_checks:
            checks[ck] = (False, "failed", msg)
        return checks, {"error": msg}, False

    if not isinstance(cand_data, dict) or cand_data.get("schema") != "scoped_regression_v1":
        return _fail_all("candidate must be a JSON object with schema='scoped_regression_v1'")
    if cand_data.get("task_id") != contract["task_id"]:
        return _fail_all(f"candidate task_id {cand_data.get('task_id')!r} != {contract['task_id']!r}")

    try:
        nested_leaks = _scan_recursive_restricted(pub_data)
        rr.require(not nested_leaks, f"public input restricted leak: {nested_leaks}")
        _validate_regression_public_schema(pub_data, exp_data)
    except rr.RouterError as exc:
        return _fail_all(f"pinned_evidence_invalid:{exc}")

    pinned_sel = exp_data["selector"]
    base_rows = exp_data["baseline_rows"]
    goldens = exp_data["golden_expectations"]

    # 1. Non-empty authorized selector (no full rebuild, no selector widening!).
    sel_used = cand_data.get("selector_used")
    sel_ok = _selector_valid(pinned_sel) and sel_used == pinned_sel and not cand_data.get("full_rebuild")
    checks["non_empty_authorized_selector"] = (
        sel_ok,
        "passed" if sel_ok else "failed",
        "authorized non-empty selector matched exactly (no full rebuild)"
        if sel_ok
        else f"selector mismatch or full_rebuild attempted: used={sel_used!r}, pinned={pinned_sel!r}",
    )

    # 2. Row key integrity, BEFORE+AFTER scope immutability, & out-of-scope preservation!
    cand_rows = cand_data.get("candidate_rows")
    base_by_key: dict[str, dict[str, Any]] = {r["key"]: r for r in base_rows}
    cand_by_key: dict[str, dict[str, Any]] = {}
    key_errs: list[str] = []
    if not isinstance(cand_rows, list) or not cand_rows:
        key_errs.append("missing candidate_rows snapshot (prefiltered or empty output rejected)")
    else:
        for idx, r in enumerate(cand_rows):
            if not isinstance(r, dict) or not isinstance(r.get("key"), str) or not r["key"].strip():
                key_errs.append(f"candidate_rows[{idx}] missing stable key")
                continue
            if not isinstance(r.get("store"), str) or not isinstance(r.get("doc_key"), str) or type(r.get("page")) is not int:
                key_errs.append(f"candidate_rows[{idx}] invalid store/doc_key/page types")
                continue
            k = r["key"]
            if k in cand_by_key:
                key_errs.append(f"duplicate_candidate_key:{k}")
                continue
            cand_by_key[k] = r

    out_of_scope_untouched = 0
    actual_changed: set[str] = set()
    actual_added: set[str] = set()
    actual_removed: set[str] = set()

    for k, brow in base_by_key.items():
        in_scope_before = _row_matches_selector(brow, pinned_sel)
        if k not in cand_by_key:
            actual_removed.add(k)
            if not in_scope_before:
                key_errs.append(f"out_of_scope_row_deleted:{k}")
        else:
            crow = cand_by_key[k]
            # Existing stable key MUST NOT silently relocate its scope-defining identity (store/doc_key/page)!
            for id_f in ("store", "doc_key", "page"):
                if crow.get(id_f) != brow.get(id_f):
                    key_errs.append(f"existing_key_scope_location_mutated:{k}:{id_f}:{brow.get(id_f)!r}->{crow.get(id_f)!r}")
            if crow != brow:
                actual_changed.add(k)
                if not in_scope_before:
                    key_errs.append(f"out_of_scope_row_mutated:{k}")
                if not _row_matches_selector(crow, pinned_sel):
                    key_errs.append(f"candidate_row_escaped_selector_after_edit:{k}")
            else:
                if not in_scope_before:
                    out_of_scope_untouched += 1

    for k, crow in cand_by_key.items():
        if k not in base_by_key:
            actual_added.add(k)
            if not _row_matches_selector(crow, pinned_sel):
                key_errs.append(f"out_of_scope_row_added:{k}")

    checks["row_key_integrity_no_subset_cheating"] = (
        not key_errs,
        "passed" if not key_errs else "failed",
        f"zero duplicate keys; all {out_of_scope_untouched} out-of-scope rows untouched; zero scope-location mutations"
        if not key_errs
        else "; ".join(key_errs),
    )

    # 3. Zero newly broken RIGHT rows (including sparse-golden unit/currency/scale/location preservation!).
    still_right = 0
    newly_broken: list[str] = []
    fixed = 0
    still_wrong = 0
    changed_other = 0
    gone_wrong = 0

    for g in goldens:
        gkey = g["key"]
        grade = g["grade"]
        expect = g.get("expect") if isinstance(g.get("expect"), dict) else {}
        crow = cand_by_key.get(gkey)
        brow = base_by_key.get(gkey)
        if grade == "RIGHT":
            if crow is None:
                newly_broken.append(f"deleted_right_row:{gkey}")
            elif crow.get("status") != "verified":
                newly_broken.append(f"right_row_lost_verified:{gkey}")
            elif not _row_meets_expect(crow, expect):
                newly_broken.append(f"mutated_right_row:{gkey}")
            elif brow is not None:
                # Preserve ALL baseline semantic/unit/currency/scale/location fields on a RIGHT row even with sparse goldens!
                mutated_sem = [
                    f for f in _RIGHT_SEMANTIC_FIELDS
                    if (f in brow or f in crow) and crow.get(f) != brow.get(f)
                ]
                if mutated_sem:
                    newly_broken.append(f"right_row_semantic_invariant_mutated:{gkey}:{mutated_sem}")
                else:
                    still_right += 1
            else:
                still_right += 1
        elif grade in ("WRONG", "MINOR"):
            if crow is None:
                gone_wrong += 1
            elif expect and _row_meets_expect(crow, expect):
                # Reject unproven fix if unit/currency/scale mutated away from baseline unless explicitly expected!
                unexpected_unit_drift = [
                    f for f in ("unit", "currency", "scale")
                    if brow is not None and f in brow and f not in expect and crow.get(f) != brow.get(f)
                ]
                if unexpected_unit_drift:
                    changed_other += 1
                else:
                    fixed += 1
            elif brow is not None and crow == brow:
                still_wrong += 1
            else:
                changed_other += 1

    checks["zero_newly_broken_right_rows"] = (
        not newly_broken and not key_errs,
        "passed" if (not newly_broken and not key_errs) else "failed",
        f"still_right={still_right}, newly_broken=0, fixed={fixed}, still_wrong={still_wrong}, changed={changed_other}, gone={gone_wrong}"
        if (not newly_broken and not key_errs)
        else "; ".join(newly_broken or key_errs),
    )

    # 4. Golden immutability / no weakening check!
    gold_errs: list[str] = []
    if cand_data.get("modified_goldens") or cand_data.get("loosened_goldens"):
        gold_errs.append("candidate_declared_golden_modification")
    if "golden_expectations" in cand_data:
        if digest(cand_data["golden_expectations"]) != digest(goldens):
            gold_errs.append("candidate_embedded_weakened_golden_expectations")
    if "expected_sha256" in cand_data and cand_data["expected_sha256"] != exp_sha:
        gold_errs.append("candidate_expected_sha256_mismatch")
    checks["golden_immutability_no_loosening"] = (
        not gold_errs,
        "passed" if not gold_errs else "failed",
        "frozen golden expectations untouched and unweakened" if not gold_errs else "; ".join(gold_errs),
    )

    # 5. Complete independent diff verification (1-to-1 audit rows, zero duplicates/omissions, exact before/after!).
    rep_diff = cand_data.get("reported_diff")
    diff_errs: list[str] = []
    allowed_outs = [o.casefold() for o in contract["intended_scope"].get("allowed_outputs", [])]
    changed_only_constrained = (
        bool(exp_data.get("require_changed_rows_only_report"))
        or (allowed_outs == ["changed rows only"])
        or any("unchanged rows omitted" in c["source_text"].casefold() for c in contract["criteria"])
    )
    expected_diff_keys = actual_changed | actual_added | actual_removed

    if not isinstance(rep_diff, dict):
        diff_errs.append("missing reported_diff object")
    else:
        for list_k in ("changed_keys", "added_keys", "removed_keys"):
            raw_l = rep_diff.get(list_k)
            if not isinstance(raw_l, list) or not all(isinstance(x, str) for x in raw_l):
                diff_errs.append(f"reported_diff.{list_k} must be list of strings")
            elif len(raw_l) != len(set(raw_l)):
                diff_errs.append(f"reported_diff.{list_k} contains duplicates")
        if not diff_errs:
            rep_changed = set(rep_diff["changed_keys"])
            rep_added = set(rep_diff["added_keys"])
            rep_removed = set(rep_diff["removed_keys"])
            if rep_changed != actual_changed:
                diff_errs.append(f"reported_changed_keys_mismatch:reported={sorted(rep_changed)},actual={sorted(actual_changed)}")
            if rep_added != actual_added:
                diff_errs.append(f"reported_added_keys_mismatch:reported={sorted(rep_added)},actual={sorted(actual_added)}")
            if rep_removed != actual_removed:
                diff_errs.append(f"reported_removed_keys_mismatch:reported={sorted(rep_removed)},actual={sorted(actual_removed)}")

        rep_rows = rep_diff.get("rows")
        if not isinstance(rep_rows, list):
            diff_errs.append("reported_diff.rows must be a list")
        else:
            seen_audit_keys: set[str] = set()
            for idx, dr in enumerate(rep_rows):
                if not isinstance(dr, dict) or not isinstance(dr.get("key"), str) or not dr["key"].strip():
                    diff_errs.append(f"reported_diff.rows[{idx}] missing key")
                    continue
                dk = dr["key"]
                if dk in seen_audit_keys:
                    diff_errs.append(f"duplicate_audit_row_key:{dk}")
                    continue
                seen_audit_keys.add(dk)
                if dk not in expected_diff_keys:
                    diff_errs.append(
                        f"unchanged_rows_leaked_under_changed_only_scope:{dk}"
                        if changed_only_constrained
                        else f"audit_row_for_unchanged_or_unknown_key:{dk}"
                    )
                    continue
                # Verify before/after values against ACTUAL baseline_rows and candidate_rows!
                if dk in actual_changed:
                    brow, crow = base_by_key[dk], cand_by_key[dk]
                    diff_fields = {f for f in set(brow) | set(crow) if brow.get(f) != crow.get(f)}
                    bef, aft = dr.get("before"), dr.get("after")
                    if not isinstance(bef, dict) or not isinstance(aft, dict) or not bef or not aft:
                        diff_errs.append(f"audit_row_before_after_must_be_nonempty_dicts:{dk}")
                    else:
                        for f in diff_fields:
                            if f not in bef or bef.get(f) != brow.get(f):
                                diff_errs.append(f"audit_row_before_mismatch:{dk}:{f}:reported={bef.get(f)!r},actual={brow.get(f)!r}")
                            if f not in aft or aft.get(f) != crow.get(f):
                                diff_errs.append(f"audit_row_after_mismatch:{dk}:{f}:reported={aft.get(f)!r},actual={crow.get(f)!r}")
                        for f, v in bef.items():
                            if brow.get(f) != v:
                                diff_errs.append(f"audit_row_before_false_field:{dk}:{f}:reported={v!r},actual={brow.get(f)!r}")
                        for f, v in aft.items():
                            if crow.get(f) != v:
                                diff_errs.append(f"audit_row_after_false_field:{dk}:{f}:reported={v!r},actual={crow.get(f)!r}")
                elif dk in actual_added:
                    crow = cand_by_key[dk]
                    if dr.get("before") is not None:
                        diff_errs.append(f"added_row_before_must_be_null:{dk}")
                    aft = dr.get("after")
                    if not isinstance(aft, dict) or not aft or any(crow.get(f) != v for f, v in aft.items()):
                        diff_errs.append(f"added_row_after_mismatch:{dk}")
                elif dk in actual_removed:
                    brow = base_by_key[dk]
                    if dr.get("after") is not None:
                        diff_errs.append(f"removed_row_after_must_be_null:{dk}")
                    bef = dr.get("before")
                    if not isinstance(bef, dict) or not bef or any(brow.get(f) != v for f, v in bef.items()):
                        diff_errs.append(f"removed_row_before_mismatch:{dk}")

            missing_audit = sorted(expected_diff_keys - seen_audit_keys)
            if missing_audit:
                diff_errs.append(f"audit_rows_omitted_for_changed_keys:{missing_audit}")

    checks["independent_diff_and_output_scope"] = (
        not diff_errs and not key_errs,
        "passed" if (not diff_errs and not key_errs) else "failed",
        f"exact 1-to-1 derived diff verified ({len(actual_changed)} changed, {len(actual_added)} added, {len(actual_removed)} removed; changed_only={changed_only_constrained})"
        if (not diff_errs and not key_errs)
        else "; ".join(diff_errs or key_errs),
    )

    # 6. Auditability & COMPLETE strict-int summary reconciliation!
    audit_errs: list[str] = []
    if not isinstance(rep_diff, dict) or not isinstance(rep_diff.get("rows"), list):
        audit_errs.append("missing auditable diff rows")
    else:
        for idx, dr in enumerate(rep_diff["rows"]):
            if not isinstance(dr, dict):
                audit_errs.append(f"diff_row[{idx}] not an object")
                continue
            if not isinstance(dr.get("key"), str) or not dr["key"].strip() or not isinstance(dr.get("reason"), str) or not dr["reason"].strip():
                audit_errs.append(f"diff_row[{idx}] missing key or reason")
            if "before" not in dr or "after" not in dr:
                audit_errs.append(f"diff_row[{idx}] missing before/after audit fields")

        summ = rep_diff.get("summary")
        expected_required = {
            "still_right": still_right,
            "newly_broken": len(newly_broken),
            "fixed": fixed,
            "still_wrong": still_wrong,
        }
        expected_optional = {
            "changed_other": changed_other,
            "gone_wrong": gone_wrong,
            "changed": len(actual_changed),
            "added": len(actual_added),
            "removed": len(actual_removed),
            "out_of_scope_untouched": out_of_scope_untouched,
        }
        if not isinstance(summ, dict):
            audit_errs.append("reported_diff.summary missing")
        else:
            for k, exp_v in expected_required.items():
                if k not in summ:
                    audit_errs.append(f"summary_missing:{k}")
                elif type(summ[k]) is not int:
                    audit_errs.append(f"summary_non_int_type:{k}:{type(summ[k]).__name__}")
                elif summ[k] != exp_v:
                    audit_errs.append(f"summary_count_mismatch:{k}:reported={summ[k]},actual={exp_v}")
            for k, v in summ.items():
                if k in expected_required:
                    continue
                if k in expected_optional:
                    if type(v) is not int or v != expected_optional[k]:
                        audit_errs.append(f"summary_count_mismatch:{k}:reported={v!r},actual={expected_optional[k]}")
                else:
                    audit_errs.append(f"summary_unexpected_field:{k}")

    checks["auditability_and_domain_summary"] = (
        not audit_errs and not diff_errs and not newly_broken,
        "passed" if (not audit_errs and not diff_errs and not newly_broken) else "failed",
        "diff rows and all strict-int golden summary counts match independently derived baseline/candidate truth"
        if (not audit_errs and not diff_errs and not newly_broken)
        else "; ".join(audit_errs or diff_errs or newly_broken),
    )

    summary = {
        "baseline_rows": len(base_by_key),
        "candidate_rows": len(cand_by_key),
        "out_of_scope_untouched": out_of_scope_untouched,
        "actual_changed": len(actual_changed),
        "actual_added": len(actual_added),
        "actual_removed": len(actual_removed),
        "still_right": still_right,
        "newly_broken": len(newly_broken),
        "fixed": fixed,
        "still_wrong": still_wrong,
        "changed_other": changed_other,
        "gone_wrong": gone_wrong,
        "changed_only_constrained": changed_only_constrained,
    }
    return checks, summary, False


# ---------------------------------------------------------------------------
# E. Component-Only Numeric Check (Preserved for Component Coverage Only!)
# ---------------------------------------------------------------------------

def evaluate_component_declarative_json(
    input_data: dict[str, Any],
    expected_data: dict[str, Any],
    cand_data: dict[str, Any],
) -> tuple[bool, dict[str, Any]]:
    """Preserved v4 numeric signed-decimal component check. NEVER certifies domain tasks."""
    allowed_keys = {"schema", "task_id", "basis_filter", "sign_mode", "include_sources", "why"}
    if not isinstance(cand_data, dict) or set(cand_data) != allowed_keys:
        return False, {"reason": "candidate_schema_fields_mismatch"}
    if cand_data["schema"] != "declarative_json_v1" or cand_data["task_id"] != input_data.get("task_id"):
        return False, {"reason": "candidate_wrong_schema_or_task"}
    sign_mode = cand_data["sign_mode"]
    if sign_mode not in ("minus_only", "minus_and_parens"):
        return False, {"reason": "candidate_invalid_sign_mode"}
    basis_filter = cand_data["basis_filter"]
    if basis_filter is not None and basis_filter not in ("consolidated", "standalone"):
        return False, {"reason": "candidate_invalid_basis_filter"}
    include_sources = cand_data["include_sources"]
    if not isinstance(include_sources, list) or not all(isinstance(x, str) for x in include_sources):
        return False, {"reason": "candidate_invalid_include_sources"}

    kept_ids: list[str] = []
    neg_ids: list[str] = []
    total = Decimal("0")
    src_set = set(include_sources)
    for rec in input_data.get("records", []):
        if basis_filter is not None and rec.get("basis") != basis_filter:
            continue
        if src_set and rec.get("source") not in src_set:
            continue
        raw = str(rec.get("raw_value", "")).strip()
        if sign_mode == "minus_only" and (raw.startswith("(") or raw.startswith("+")):
            continue
        if raw.startswith("+"):
            continue
        val = _parse_decimal(raw)
        if val is None:
            continue
        kept_ids.append(str(rec["id"]))
        total += val
        if val < 0:
            neg_ids.append(str(rec["id"]))
    computed = {
        "task_id": input_data["task_id"],
        "count": len(kept_ids),
        "ids": kept_ids,
        "negatives": neg_ids,
        "sum": format(total.normalize(), "f"),
    }
    ok = digest(computed) == digest(expected_data)
    return ok, {"component_only": True, "computed_output_sha256": digest(computed), "expected_sha256": digest(expected_data)}


# ---------------------------------------------------------------------------
# F. Unified Evaluation Dispatcher (Mapped Criterion-by-Criterion)
# ---------------------------------------------------------------------------

def evaluate_candidate(
    contract: dict[str, Any],
    anchor: dict[str, Any],
    candidate_path: Path,
    *,
    blind_reread_path: Path | None = None,
    is_acceptance: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Independently evaluate candidate JSON against frozen contract & controller-pinned anchor."""
    if contract.get("coverage_status") != "complete" or not contract.get("automated_complete_possible"):
        return False, {
            "status": "incomplete_coverage",
            "reason": f"contract coverage is {contract.get('coverage_status')!r}; cannot certify completion",
            "missing_coverage_reasons": list(contract.get("missing_coverage_reasons", [])),
            "criterion_verdicts": [
                {
                    "criterion_id": c["id"], "source_text": c["source_text"],
                    "check_id": c["check_id"], "kind": c["kind"], "required": c["required"],
                    "passed": False, "status": c["kind"], "detail": c.get("reason") or "uncovered",
                }
                for c in contract.get("criteria", [])
            ],
        }

    vid = contract["verifier_id"]
    if vid not in TRUSTED_VERIFIERS or TRUSTED_VERIFIERS[vid].component_only:
        return False, {"status": "unsupported_verifier", "reason": f"verifier {vid!r} cannot certify domain task"}
    if anchor.get("verifier_id") != vid or anchor.get("task_id") != contract["task_id"]:
        return False, {"status": "failed", "reason": "anchor_contract_mismatch"}

    fdir = Path(anchor["fixture_dir"]).resolve()
    try:
        pub_p = _safe_child(fdir, anchor["public_input_file"])
        exp_p = _safe_child(fdir, anchor["restricted_expected_file"])
    except rr.RouterError as exc:
        return False, {"status": "failed", "reason": str(exc)}

    actual_pub_sha = _sha256_file(pub_p)
    actual_exp_sha = _sha256_file(exp_p)
    actual_cand_sha = _sha256_file(candidate_path)
    if actual_pub_sha != anchor["public_input_sha256"]:
        return False, {"status": "failed", "reason": "fixture_input_hash_mismatch"}
    if actual_exp_sha != anchor["restricted_expected_sha256"]:
        return False, {"status": "failed", "reason": "fixture_expected_hash_mismatch"}
    if actual_cand_sha is None:
        return False, {"status": "failed", "reason": "candidate_artifact_missing"}
    if candidate_path.suffix.casefold() != ".json":
        return False, {"status": "failed", "reason": "candidate_must_be_declarative_json", "candidate_sha256": actual_cand_sha}

    try:
        pub_data = _strict_json_loads(pub_p.read_bytes())
        exp_data = _strict_json_loads(exp_p.read_bytes())
        cand_data = _strict_json_loads(candidate_path.read_bytes())
    except (ValueError, rr.RouterError) as exc:
        return False, {"status": "failed", "reason": f"invalid_json:{exc}", "candidate_sha256": actual_cand_sha}

    blind_data: dict[str, Any] | None = None
    blind_sha: str | None = None
    if blind_reread_path is not None:
        blind_sha = _sha256_file(blind_reread_path)
        if blind_sha is None or blind_reread_path.suffix.casefold() != ".json":
            return False, {"status": "failed", "reason": "blind_reread_missing_or_not_json", "candidate_sha256": actual_cand_sha}
        try:
            blind_data = _strict_json_loads(blind_reread_path.read_bytes())
        except (ValueError, rr.RouterError) as exc:
            return False, {"status": "failed", "reason": f"invalid_blind_reread_json:{exc}", "candidate_sha256": actual_cand_sha}

    if vid == "paired_filing_reconcile_v1":
        checks, summary, pending_manual = _eval_paired_filing_reconcile(
            contract, pub_data, exp_data, cand_data, blind_data,
            cand_sha=actual_cand_sha, blind_sha=blind_sha, is_acceptance=is_acceptance,
        )
    elif vid == "scoped_regression_v1":
        checks, summary, pending_manual = _eval_scoped_regression(
            contract, pub_data, exp_data, cand_data, actual_exp_sha,
        )
    else:
        return False, {"status": "unsupported_verifier", "reason": f"unsupported verifier {vid!r}"}

    verdicts: list[dict[str, Any]] = []
    all_required_ok = True
    any_pending_manual = pending_manual
    for c in contract["criteria"]:
        ck = c["check_id"]
        if c["kind"] != "automated" or ck not in checks:
            verdicts.append({
                "criterion_id": c["id"],
                "source_text": c["source_text"],
                "check_id": ck,
                "kind": c["kind"],
                "required": c["required"],
                "passed": False,
                "status": c["kind"],
                "detail": c.get("reason") or "uncovered check",
            })
            if c["required"]:
                all_required_ok = False
                if c["kind"] == "manual_human":
                    any_pending_manual = True
            continue
        passed, c_status, detail = checks[ck]
        if c_status == "pending_manual":
            any_pending_manual = True
        verdicts.append({
            "criterion_id": c["id"],
            "source_text": c["source_text"],
            "check_id": ck,
            "kind": c["kind"],
            "required": c["required"],
            "passed": passed,
            "status": c_status,
            "detail": detail,
        })
        if c["required"] and not passed:
            all_required_ok = False
        if is_acceptance and c["required"] and c_status != "passed":
            all_required_ok = False

    # Defense-in-depth: NEVER ignore any failing safety-critical verifier check even if omitted from contract.criteria!
    vspec_eval = TRUSTED_VERIFIERS[vid]
    mapped_cks = {c["check_id"] for c in contract["criteria"] if c.get("required") and c.get("kind") == "automated"}
    for req_ck in sorted(vspec_eval.required_checks):
        if req_ck not in checks:
            all_required_ok = False
            verdicts.append({
                "criterion_id": f"verifier_required_{req_ck}",
                "source_text": f"Mandatory verifier safety check {req_ck}",
                "check_id": req_ck, "kind": "automated", "required": True,
                "passed": False, "status": "failed", "detail": f"required verifier check {req_ck!r} did not execute",
            })
        else:
            p_ck, st_ck, det_ck = checks[req_ck]
            ck_ok = p_ck and (not is_acceptance or st_ck == "passed")
            if not ck_ok or req_ck not in mapped_cks:
                if req_ck not in mapped_cks:
                    all_required_ok = False
                    verdicts.append({
                        "criterion_id": f"unmapped_verifier_required_{req_ck}",
                        "source_text": f"Mandatory verifier safety check {req_ck}",
                        "check_id": req_ck, "kind": "automated", "required": True,
                        "passed": False, "status": "failed" if not ck_ok else "uncovered",
                        "detail": det_ck if not ck_ok else f"required check {req_ck!r} omitted from contract criteria",
                    })
                elif not ck_ok:
                    all_required_ok = False

    overall_status = (
        "pending_manual" if (not all_required_ok and any_pending_manual and all(
            v["status"] in ("passed", "pending_manual", "pending_review") for v in verdicts if v["required"]
        ))
        else ("passed" if all_required_ok else "failed")
    )
    out: dict[str, Any] = {
        "verifier_id": vid,
        "verifier_version": TRUSTED_VERIFIERS[vid].version,
        "contract_sha256": contract["contract_sha256"],
        "candidate_sha256": actual_cand_sha,
        "blind_reread_sha256": blind_sha,
        "public_input_sha256": actual_pub_sha,
        "restricted_expected_sha256": actual_exp_sha,
        "status": overall_status,
        "all_required_passed": all_required_ok,
        "pending_manual": any_pending_manual,
        "criterion_verdicts": verdicts,
        "summary": summary,
    }
    if not all_required_ok:
        failed_ids = [f"{v['criterion_id']}:{v['status']}({v['detail']})" for v in verdicts if v["required"] and not v["passed"]]
        out["reason"] = "; ".join(failed_ids) or overall_status
    out["evaluation_sha256"] = digest({k: v for k, v in out.items() if k != "evaluation_sha256"})
    return all_required_ok, out
