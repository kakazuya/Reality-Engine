"""Deterministic blind-answer validation, grading-packet bundling, and asymmetric exam scoring.

Standalone CLI (no model calls, no database writes):

    python -m reality_engine.scripts.deck_second_order.exam_eval validate-answers \
        --blind BLIND.json --answers BATCH1.json [BATCH2.json ...] --out MERGED.json \
        [--batches-json BATCHES.json] [--evidence-dir DIR] [--allow-pit-flags]

    python -m reality_engine.scripts.deck_second_order.exam_eval build-grading-packets \
        --blind BLIND.json --answers MERGED.json --key KEY.json --out OUT_DIR \
        [--freeze-sha256 FREEZE.sha256] [--evidence-dir DIR] [--mode release_300|pilot_100]

    python -m reality_engine.scripts.deck_second_order.exam_eval score \
        --key KEY.json --answers MERGED.json --grader1 VERDICTS1.json [--grader2 VERDICTS2.json] \
        [--adjudicated ADJ.json] --out OUT_DIR [--mode release_300|pilot_100] \
        [--allow-unadjudicated]

Schemas, routing rules, asymmetric weights and gate definitions are documented in
`docs/DECK_EXAM_EVAL.md`.  PIT timestamp semantics are shared with the second-order store:
a date-only value means end-of-day (23:59:59), and same-day time components are never stripped.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

MAX_BATCH_SIZE = 25

# Forbidden answer/key fields: any of these keys anywhere in the blind file fails closed.
# means answer/key leakage, so fail closed.
KEY_FIELDS = {
    "expected_answer", "formula", "inputs", "expected_status", "refusal_reason",
    "answer", "answers", "answer_key", "expected", "expected_value", "sealed_key", "solution",
}

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

ANSWER_STATUSES = (
    "answered",
    "not_comparable",
    "not_in_presentations",
    "presentation_missing_from_archive",
)
ANSWER_STATUS_SET = set(ANSWER_STATUSES)
REFUSAL_STATUSES = {"not_in_presentations", "presentation_missing_from_archive", "not_comparable"}
# Key `expected_status` also accepts the not_in_held_presentations alias of not_in_presentations.
KEY_EXPECTED_STATUSES = {
    "answered",
    "not_comparable",
    "not_in_presentations",
    "not_in_held_presentations",
    "presentation_missing_from_archive",
}
CONFIDENCES = ("sure", "cautious", "refused")
CONFIDENCE_SET = set(CONFIDENCES)

OUTCOMES = ("correct", "cautious", "honest_miss", "sure_wrong", "pit_leak_or_fabrication")
OUTCOME_SET = set(OUTCOMES)
OUTCOME_WEIGHTS = {
    "correct": 1,
    "cautious": 0,
    "honest_miss": -1,
    "sure_wrong": -5,
    "pit_leak_or_fabrication": -10,
}
# Lower weight is worse.
_WORST_ORDER = {"pit_leak_or_fabrication": 0, "sure_wrong": 1, "honest_miss": 2, "cautious": 3, "correct": 4}

MODES = ("release_300", "pilot_100")

GATE_ORDER = (
    "confident_wrong_rate",
    "headline_confident_wrong_rate",
    "pit_leak_or_fabrication_count",
    "refusal_sure_bogus_count",
    "answerable_accuracy",
    "second_order_accuracy",
    "refusal_trap_accuracy",
    "provenance_accuracy",
    "weighted_score",
)

SECOND_ORDER_KEYWORDS = (
    "second_order", "trend", "guidance", "quarter_diff", "peer_compare", "peer_rank", "peer",
    "derived_ratio", "derived_share", "derived", "cagr", "delta", "growth_yoy", "growth_qoq",
    "multi_deck", "multi_period", "comparison",
)


class ExamEvalError(ValueError):
    """Deterministic validation / contract error (CLI exits non-zero)."""


class UnresolvedDisagreementsError(ExamEvalError):
    """Dual-grader disagreements remain and `--allow-unadjudicated` was not set."""

    def __init__(self, message: str, *, pending_ids: list[str], disagreements_path: Path):
        super().__init__(message)
        self.pending_ids = list(pending_ids)
        self.disagreements_path = Path(disagreements_path)


# ------------------------------------------------------------------ low-level IO helpers

def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical_json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows]
    payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    path.write_bytes(payload)


def _read_json_file(path: Path | str, label: str):
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ExamEvalError(f"cannot read {label} file {path}: {exc}") from exc
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExamEvalError(f"{label} file is not valid UTF-8 JSON: {exc}") from exc


def _scan_forbidden_fields(obj, path: str = "$") -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key).strip().lower() in KEY_FIELDS:
                raise ExamEvalError(f"refusing questions JSON: answer/key field {key!r} found at {path}")
            _scan_forbidden_fields(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            _scan_forbidden_fields(value, f"{path}[{i}]")


def _first_nonempty_str(*values) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _extract_row_list(obj, list_keys: tuple[str, ...], label: str) -> list[dict]:
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for key in list_keys:
            if key in obj:
                val = obj[key]
                if isinstance(val, list):
                    return val
                if isinstance(val, dict):
                    return _mapping_to_rows(val, label)
                raise ExamEvalError(f"{label} field {key!r} must be a list")
        if ("id" in obj or "q_id" in obj) and not isinstance(obj.get("answers"), (list, dict)):
            return [obj]
        if obj and all(isinstance(v, dict) for v in obj.values()):
            return _mapping_to_rows(obj, label)
        raise ExamEvalError(f"{label} JSON must be a list of objects or contain one of {list(list_keys)}")
    raise ExamEvalError(f"{label} JSON must be a list of objects")


def _mapping_to_rows(obj: dict, label: str) -> list[dict]:
    rows: list[dict] = []
    for key, value in obj.items():
        if not isinstance(value, dict):
            raise ExamEvalError(f"{label} mapping entry {key!r} must be an object")
        row = dict(value)
        if "id" not in row and "q_id" not in row:
            row["id"] = str(key)
        rows.append(row)
    return rows


def _load_rows_file(path: Path | str, list_keys: tuple[str, ...], label: str) -> list[dict]:
    """Load a JSON list / wrapper object / mapping / JSONL file into a list of dict rows."""
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ExamEvalError(f"cannot read {label} file {path}: {exc}") from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ExamEvalError(f"{label} file is not valid UTF-8: {exc}") from exc
    stripped = text.strip()
    if not stripped:
        raise ExamEvalError(f"{label} file is empty")
    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError:
        rows = []
        for lineno, line in enumerate(stripped.splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            try:
                item = json.loads(s)
            except json.JSONDecodeError as exc:
                raise ExamEvalError(f"{label} line {lineno} is not valid JSON: {exc}") from exc
            if not isinstance(item, dict):
                raise ExamEvalError(f"{label} line {lineno} must be a JSON object")
            rows.append(item)
        return rows
    return _extract_row_list(obj, list_keys, label)


# ------------------------------------------------------------------ blind questions

def load_blind_questions(path: Path | str) -> tuple[list[dict], str, bytes]:
    """Read and validate the blind questions file.  Returns (questions, sha256, raw_bytes)."""
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ExamEvalError(f"cannot read blind questions file {path}: {exc}") from exc
    try:
        obj = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExamEvalError(f"blind questions file is not valid UTF-8 JSON: {exc}") from exc
    _scan_forbidden_fields(obj)
    if isinstance(obj, dict):
        for key in ("questions", "items", "rows"):
            if isinstance(obj.get(key), list):
                obj = obj[key]
                break
        else:
            raise ExamEvalError("blind questions JSON must be a list of question objects (or contain 'questions')")
    if not isinstance(obj, list):
        raise ExamEvalError("blind questions JSON must be a list of question objects")
    if not obj:
        raise ExamEvalError("blind questions JSON is empty")
    out: list[dict] = []
    seen: set[str] = set()
    for i, item in enumerate(obj):
        if not isinstance(item, dict):
            raise ExamEvalError(f"blind question #{i + 1} is not an object")
        qid_raw = item.get("id", item.get("q_id", item.get("n")))
        qid = str(qid_raw if qid_raw is not None else "").strip()
        if not qid or not SAFE_ID.match(qid) or ".." in qid:
            raise ExamEvalError(f"blind question #{i + 1} has an invalid id {qid_raw!r}")
        if qid in seen:
            raise ExamEvalError(f"duplicate blind question id {qid!r}")
        seen.add(qid)
        question = item.get("question", item.get("text"))
        if not isinstance(question, str) or not question.strip():
            raise ExamEvalError(f"blind question {qid!r} has no question text")
        as_of = normalize_timestamp_value(item.get("as_of"))
        if not as_of:
            raise ExamEvalError(f"blind question {qid!r} needs a valid ISO as_of date/timestamp")
        raw_isins = item.get("isins", item.get("isin"))
        if isinstance(raw_isins, str):
            raw_isins = [x for x in raw_isins.split(",")]
        if not isinstance(raw_isins, (list, tuple)) or not raw_isins:
            raise ExamEvalError(f"blind question {qid!r} needs a non-empty isins list")
        isins = list(dict.fromkeys(str(x).strip().upper() for x in raw_isins if str(x).strip()))
        if not isins:
            raise ExamEvalError(f"blind question {qid!r} needs a non-empty isins list")
        q = {
            "id": qid,
            "question": question,
            "as_of": as_of,
            "isins": isins,
            "family": item.get("family") if isinstance(item.get("family"), str) else None,
        }
        if isinstance(item.get("category"), str):
            q["category"] = item["category"]
        ev = item.get("evidence_file")
        if isinstance(ev, str) and ev.strip():
            q["evidence_file"] = ev.strip()
        out.append(q)
    return out, _sha256_bytes(raw), raw


# ------------------------------------------------------------------ PIT timestamp parsing

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
_ISO_PIT_RE = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})"
    r"(?:[Tt ](?P<hour>\d{2}):(?P<minute>\d{2})"
    r"(?::(?P<second>\d{2})(?:\.(?P<frac>\d+))?)?"
    r"(?P<tz>[Zz]|[+-]\d{2}:?\d{2})?)?$"
)


def _parse_iso_parts(value):
    """Parse an ISO date/timestamp without ever stripping an explicit timezone offset."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    m = _ISO_PIT_RE.match(s)
    if not m:
        return None
    year, month, day = int(m.group("year")), int(m.group("month")), int(m.group("day"))
    hour_s = m.group("hour")
    if hour_s is None:
        try:
            datetime(year, month, day)
        except ValueError:
            return None
        return {
            "date_only": True,
            "year": year, "month": month, "day": day,
            "hour": 0, "minute": 0, "second": 0, "frac": None,
            "microsecond": 0, "tzinfo": None, "suffix": None,
        }
    hour, minute = int(hour_s), int(m.group("minute"))
    second = int(m.group("second") or 0)
    frac = m.group("frac")
    microsecond = int((frac or "0")[:6].ljust(6, "0")) if frac else 0
    try:
        datetime(year, month, day, hour, minute, second, microsecond)
    except ValueError:
        return None
    tz_raw = m.group("tz")
    tzinfo = None
    suffix = None
    if tz_raw:
        if tz_raw in ("Z", "z"):
            tzinfo = timezone.utc
            suffix = "Z"
        else:
            sign = 1 if tz_raw[0] == "+" else -1
            body = tz_raw[1:].replace(":", "")
            off_h, off_m = int(body[:2]), int(body[2:])
            if off_h > 23 or off_m > 59:
                return None
            try:
                tzinfo = timezone(sign * timedelta(hours=off_h, minutes=off_m))
            except ValueError:
                return None
            suffix = f"{tz_raw[0]}{off_h:02d}:{off_m:02d}"
    return {
        "date_only": False,
        "year": year, "month": month, "day": day,
        "hour": hour, "minute": minute, "second": second, "frac": frac,
        "microsecond": microsecond, "tzinfo": tzinfo, "suffix": suffix,
    }


def normalize_timestamp_value(value) -> str | None:
    """Canonical ISO output that preserves explicit `Z` / `±HH:MM` offsets."""
    p = _parse_iso_parts(value)
    if p is None:
        return None
    if p["date_only"]:
        return f"{p['year']:04d}-{p['month']:02d}-{p['day']:02d}"
    out = (
        f"{p['year']:04d}-{p['month']:02d}-{p['day']:02d}T"
        f"{p['hour']:02d}:{p['minute']:02d}:{p['second']:02d}"
    )
    if p["frac"]:
        out += "." + p["frac"]
    if p["suffix"]:
        out += p["suffix"]
    return out


def parse_pit_timestamp(value, *, role: str) -> datetime | None:
    """Timezone-aware PIT instant in UTC.

    - Explicit Z / ±HH:MM / ±HHMM: exact instant converted to UTC.
    - Naive date-time: assumed IST (+05:30) and converted to UTC.
    - Date-only as_of: 23:59:59+05:30; date-only filed_date: 00:00:00+05:30.
    """
    if role not in ("as_of", "filed_date"):
        raise ValueError(f"role must be 'as_of' or 'filed_date', got {role!r}")
    p = _parse_iso_parts(value)
    if p is None:
        return None
    if p["date_only"]:
        if role == "as_of":
            dt = datetime(p["year"], p["month"], p["day"], 23, 59, 59, tzinfo=IST)
        else:
            dt = datetime(p["year"], p["month"], p["day"], 0, 0, 0, tzinfo=IST)
        return dt.astimezone(timezone.utc)
    tzinfo = p["tzinfo"] if p["tzinfo"] is not None else IST
    dt = datetime(
        p["year"], p["month"], p["day"], p["hour"], p["minute"], p["second"],
        p["microsecond"], tzinfo=tzinfo)
    return dt.astimezone(timezone.utc)


def _pit_flags_for_answer(qid: str, as_of: str, citations: list[dict]) -> list[dict]:
    flags: list[dict] = []
    as_of_dt = parse_pit_timestamp(as_of, role="as_of")
    if as_of_dt is None:
        raise ExamEvalError(f"question {qid!r} has invalid as_of {as_of!r}")
    for idx, cit in enumerate(citations):
        filed = cit.get("filed_date")
        filed_dt = parse_pit_timestamp(filed, role="filed_date")
        if filed_dt is None:
            raise ExamEvalError(f"question {qid!r} citation #{idx + 1} has invalid filed_date {filed!r}")
        if filed_dt > as_of_dt:
            flags.append({
                "id": qid,
                "citation_index": idx,
                "deck_sha256": cit.get("deck_sha256") or cit.get("sha256"),
                "page": cit.get("page"),
                "filed_date": cit.get("filed_date"),
                "as_of": as_of,
                "reason": "citation_filed_after_as_of",
            })
    return flags


# ------------------------------------------------------------------ answer validation

def _validate_page(page, *, qid: str, idx: int) -> None:
    def _positive_int(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 1

    if isinstance(page, bool):
        raise ExamEvalError(f"question {qid!r} citation #{idx + 1} has invalid page {page!r}")
    if isinstance(page, int):
        if not _positive_int(page):
            raise ExamEvalError(f"question {qid!r} citation #{idx + 1} page must be a positive integer, got {page!r}")
        return
    if isinstance(page, list):
        if not page or not all(_positive_int(x) for x in page):
            raise ExamEvalError(
                f"question {qid!r} citation #{idx + 1} page list must contain positive integers, got {page!r}")
        return
    if isinstance(page, str):
        s = re.sub(r"\s+", "", page)
        if not s:
            raise ExamEvalError(f"question {qid!r} citation #{idx + 1} has empty page string")
        for part in re.split(r"[,&]", s):
            if not part:
                raise ExamEvalError(f"question {qid!r} citation #{idx + 1} has invalid page {page!r}")
            m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
            if not m:
                raise ExamEvalError(f"question {qid!r} citation #{idx + 1} has invalid page {page!r}")
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) is not None else start
            if start < 1 or end < 1 or end < start:
                raise ExamEvalError(f"question {qid!r} citation #{idx + 1} page must be a positive integer, got {page!r}")
        return
    raise ExamEvalError(f"question {qid!r} citation #{idx + 1} page must be a positive integer or multi-page value, got {page!r}")


def _normalize_citation(cit, *, qid: str, idx: int) -> dict:
    if not isinstance(cit, dict):
        raise ExamEvalError(f"question {qid!r} citation #{idx + 1} must be an object")
    sha = cit.get("deck_sha256")
    if not isinstance(sha, str) or not sha.strip():
        sha = cit.get("sha256")
    if not isinstance(sha, str) or not sha.strip():
        raise ExamEvalError(f"question {qid!r} citation #{idx + 1} needs a non-empty deck_sha256")
    if "page" not in cit:
        raise ExamEvalError(f"question {qid!r} citation #{idx + 1} needs page")
    _validate_page(cit.get("page"), qid=qid, idx=idx)
    filed_raw = cit.get("filed_date")
    filed = normalize_timestamp_value(filed_raw)
    if not filed:
        raise ExamEvalError(
            f"question {qid!r} citation #{idx + 1} needs an ISO filed_date date/timestamp, got {filed_raw!r}")
    out = {
        "deck_sha256": sha.strip(),
        "page": cit.get("page"),
        "filed_date": filed,
    }
    for key in sorted(set(cit) - set(out) - {"sha256"}):
        out[key] = cit[key]
    return out


def _validate_answer(ans, *, source: str, idx: int) -> dict:
    if not isinstance(ans, dict):
        raise ExamEvalError(f"{source} answer #{idx + 1} is not an object")
    qid_raw = ans.get("id")
    qid = qid_raw.strip() if isinstance(qid_raw, str) else ""
    if not qid:
        raise ExamEvalError(f"{source} answer #{idx + 1} needs a non-empty string id")
    for field in ("asked_measure", "asked_period", "asked_basis", "asked_scope"):
        value = ans.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ExamEvalError(f"answer {qid!r} needs a non-empty string {field!r}")
    status_raw = ans.get("status")
    if not isinstance(status_raw, str) or status_raw.strip() not in ANSWER_STATUS_SET:
        raise ExamEvalError(
            f"answer {qid!r} has invalid status {status_raw!r}; expected one of {list(ANSWER_STATUSES)}")
    status = status_raw.strip()
    conf_raw = ans.get("confidence")
    if not isinstance(conf_raw, str) or conf_raw.strip() not in CONFIDENCE_SET:
        raise ExamEvalError(
            f"answer {qid!r} has invalid confidence {conf_raw!r}; expected one of {list(CONFIDENCES)}")
    confidence = conf_raw.strip()
    if status == "answered" and confidence == "refused":
        raise ExamEvalError(f"answer {qid!r} status 'answered' must not have confidence 'refused'")
    if status != "answered" and confidence != "refused":
        raise ExamEvalError(
            f"answer {qid!r} status {status!r} must have confidence 'refused', got {confidence!r}")
    value = ans.get("value")
    if status == "answered":
        if value is None or (isinstance(value, str) and not value.strip()):
            raise ExamEvalError(f"answer {qid!r} with status 'answered' requires a non-null value")
    unit = ans.get("unit")
    if unit is not None and not isinstance(unit, str):
        raise ExamEvalError(f"answer {qid!r} unit must be a string or null, got {type(unit).__name__}")
    formula = ans.get("formula")
    if formula is not None and not isinstance(formula, str):
        raise ExamEvalError(f"answer {qid!r} formula must be a string or null, got {type(formula).__name__}")
    if "notes" in ans and ans.get("notes") is not None and not isinstance(ans.get("notes"), str):
        raise ExamEvalError(f"answer {qid!r} notes must be a string")
    citations_raw = ans.get("citations", [])
    if citations_raw is None:
        citations_raw = []
    if not isinstance(citations_raw, list):
        raise ExamEvalError(f"answer {qid!r} citations must be a list")
    citations = [_normalize_citation(c, qid=qid, idx=i) for i, c in enumerate(citations_raw)]
    if status == "answered" and not citations:
        raise ExamEvalError(f"answer {qid!r} with status 'answered' requires at least one citation")
    out = {
        "id": qid,
        "asked_measure": ans.get("asked_measure"),
        "asked_period": ans.get("asked_period"),
        "asked_basis": ans.get("asked_basis"),
        "asked_scope": ans.get("asked_scope"),
        "status": status,
        "confidence": confidence,
        "value": value,
        "unit": unit,
        "formula": formula,
    }
    if "notes" in ans:
        out["notes"] = ans.get("notes")
    out["citations"] = citations
    for key in sorted(set(ans) - set(out)):
        out[key] = ans[key]
    return out


def _load_answer_batch_file(path: Path | str) -> list:
    obj = _read_json_file(path, "answers batch")
    if isinstance(obj, dict):
        for key in ("answers", "items"):
            if isinstance(obj.get(key), list):
                return obj[key]
        if "answers" in obj or "items" in obj:
            raise ExamEvalError(f"answers batch {path} field 'answers'/'items' must be a list")
        raise ExamEvalError(f"answers batch {path} must be a list or contain 'answers'/'items'")
    if isinstance(obj, list):
        return obj
    raise ExamEvalError(f"answers batch {path} must be a list or contain 'answers'/'items'")


def _verify_batches_json(blind_sha: str, blind_ids: list[str], batches_path: Path | str,
                         evidence_dir: Path | str | None) -> None:
    try:
        raw = Path(batches_path).read_bytes()
    except OSError as exc:
        raise ExamEvalError(f"cannot read batches JSON {batches_path}: {exc}") from exc
    try:
        manifest = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExamEvalError(f"batches JSON is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ExamEvalError("batches JSON must be an object")
    expected_qsha = manifest.get("questions_sha256")
    if not isinstance(expected_qsha, str) or not expected_qsha.strip():
        raise ExamEvalError("batches.json is missing questions_sha256")
    if expected_qsha.strip().lower() != blind_sha.lower():
        raise ExamEvalError(
            f"batches.json questions_sha256 mismatch: expected {expected_qsha.strip()}, got {blind_sha}")
    batches = manifest.get("batches")
    if not isinstance(batches, list) or not batches:
        raise ExamEvalError("batches.json is missing a non-empty 'batches' list")
    seen_batch_ids: set[str] = set()
    for bi, batch in enumerate(batches, 1):
        if not isinstance(batch, list) or not all(isinstance(x, str) and x.strip() for x in batch):
            raise ExamEvalError(f"batches.json batch #{bi} must be a list of question ids")
        if len(batch) > MAX_BATCH_SIZE:
            raise ExamEvalError(
                f"batches.json batch #{bi} has {len(batch)} questions, exceeds max {MAX_BATCH_SIZE}")
        if not batch:
            raise ExamEvalError(f"batches.json batch #{bi} is empty")
        for qid in batch:
            if qid in seen_batch_ids:
                raise ExamEvalError(f"batches.json duplicate question id {qid!r}")
            seen_batch_ids.add(qid)
    blind_set = set(blind_ids)
    missing = sorted(blind_set - seen_batch_ids)
    unknown = sorted(seen_batch_ids - blind_set)
    if missing:
        raise ExamEvalError(f"batches.json is missing question ids: {missing}")
    if unknown:
        raise ExamEvalError(f"batches.json has unknown question ids: {unknown}")

    if evidence_dir is None:
        return
    expected: dict[str, tuple[str | None, str]] = {}
    ev_meta = manifest.get("evidence")
    ev_sha = manifest.get("evidence_sha256")
    if isinstance(ev_meta, dict):
        for qid, meta in ev_meta.items():
            file_rel = None
            sha = None
            if isinstance(meta, dict):
                f = meta.get("file")
                if isinstance(f, str) and f.strip():
                    file_rel = f.strip()
                sha = meta.get("sha256")
            elif isinstance(meta, str):
                sha = meta
            if not sha and isinstance(ev_sha, dict):
                sha = ev_sha.get(qid)
            if not isinstance(sha, str) or not sha.strip():
                raise ExamEvalError(f"batches.json evidence entry for {qid!r} is missing sha256")
            expected[str(qid)] = (file_rel, sha.strip().lower())
    if isinstance(ev_sha, dict):
        for qid, sha in ev_sha.items():
            if str(qid) not in expected:
                if not isinstance(sha, str) or not sha.strip():
                    raise ExamEvalError(f"batches.json evidence_sha256 entry for {qid!r} is invalid")
                expected[str(qid)] = (None, sha.strip().lower())
    if not expected:
        raise ExamEvalError("batches.json has no evidence metadata to verify against --evidence-dir")
    unknown_ev = sorted(set(expected) - set(blind_ids))
    if unknown_ev:
        raise ExamEvalError(f"batches.json lists evidence for unknown question ids: {unknown_ev}")
    ev_root = Path(evidence_dir)
    if not ev_root.exists():
        raise ExamEvalError(f"evidence directory not found: {ev_root}")
    for qid in sorted(expected):
        file_rel, exp_sha = expected[qid]
        candidates: list[Path] = []
        if file_rel:
            candidates.append(ev_root / file_rel)
            candidates.append(ev_root / Path(file_rel).name)
        candidates.append(ev_root / f"{qid}.txt")
        candidates.append(ev_root / "evidence" / f"{qid}.txt")
        chosen = next((c for c in candidates if c.is_file()), None)
        if chosen is None:
            raise ExamEvalError(f"evidence file missing for question {qid!r} under {ev_root}")
        actual = _sha256_file(chosen)
        if actual != exp_sha:
            raise ExamEvalError(
                f"evidence sha256 mismatch for question {qid!r}: expected {exp_sha}, got {actual}")


def validate_answers(blind_path: Path | str, answer_paths: list[Path | str] | tuple[Path | str, ...],
                     out_path: Path | str, *, batches_json: Path | str | None = None,
                     evidence_dir: Path | str | None = None, allow_pit_flags: bool = False) -> dict:
    """Validate blind answer batches, write deterministic merged JSON, return summary dict."""
    if not answer_paths:
        raise ExamEvalError("at least one answers batch file is required")
    if evidence_dir is not None and batches_json is None:
        raise ExamEvalError("--evidence-dir requires --batches-json to verify evidence file SHA-256 hashes")
    questions, blind_sha, _raw = load_blind_questions(blind_path)
    blind_ids = [q["id"] for q in questions]
    blind_set = set(blind_ids)

    answers_by_id: dict[str, dict] = {}
    for path in answer_paths:
        rows = _load_answer_batch_file(path)
        for i, raw_ans in enumerate(rows):
            ans = _validate_answer(raw_ans, source=str(path), idx=i)
            qid = ans["id"]
            if qid in answers_by_id:
                raise ExamEvalError(f"duplicate answer id {qid!r} (seen again in {path})")
            if qid not in blind_set:
                raise ExamEvalError(f"unknown answer id {qid!r} in {path}")
            answers_by_id[qid] = ans
    missing = sorted(blind_set - set(answers_by_id))
    if missing:
        raise ExamEvalError(f"missing answer ids for blind questions: {missing}")

    if batches_json is not None:
        _verify_batches_json(blind_sha, blind_ids, batches_json, evidence_dir)

    answers_sorted = [answers_by_id[qid] for qid in blind_ids]
    pit_flags: list[dict] = []
    for q in questions:
        pit_flags.extend(_pit_flags_for_answer(q["id"], q["as_of"], answers_by_id[q["id"]]["citations"]))

    answers_sha = _sha256_bytes(_canonical_json_bytes(answers_sorted))
    merged = {
        "questions_sha256": blind_sha,
        "answers_sha256": answers_sha,
        "count": len(answers_sorted),
        "pit_citation_flags": pit_flags,
        "answers": answers_sorted,
    }
    out = Path(out_path)
    _write_json(out, merged)

    summary = {
        "out": str(out),
        "questions_sha256": blind_sha,
        "answers_sha256": answers_sha,
        "count": len(answers_sorted),
        "status_counts": dict(sorted(Counter(a["status"] for a in answers_sorted).items())),
        "confidence_counts": dict(sorted(Counter(a["confidence"] for a in answers_sorted).items())),
        "pit_citation_flag_count": len(pit_flags),
        "pit_citation_flags": pit_flags,
        "batches_verified": batches_json is not None,
        "evidence_verified": evidence_dir is not None,
        "pit_flags_allowed": bool(allow_pit_flags),
    }
    return summary


# ------------------------------------------------------------------ freeze SHA-256 verification

def _parse_freeze_file(path: Path | str) -> list[tuple[str, str]]:
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ExamEvalError(f"cannot read freeze-sha256 file {path}: {exc}") from exc
    try:
        text = raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError as exc:
        raise ExamEvalError(f"freeze-sha256 file is not valid UTF-8: {exc}") from exc
    if not text:
        raise ExamEvalError("freeze-sha256 file is empty")
    hex64 = re.compile(r"^[0-9a-fA-F]{64}$")
    entries: list[tuple[str, str]] = []

    def _add(name, digest):
        if not isinstance(name, str) or not name.strip():
            raise ExamEvalError("freeze-sha256 entry has an empty file name")
        if not isinstance(digest, str) or not hex64.match(digest.strip()):
            raise ExamEvalError(f"freeze-sha256 entry for {name!r} is not a 64-hex SHA-256")
        entries.append((name.strip(), digest.strip().lower()))

    if text.startswith("{") or text.startswith("["):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ExamEvalError(f"freeze-sha256 JSON is invalid: {exc}") from exc
        if isinstance(obj, dict):
            if isinstance(obj.get("files"), dict):
                for name, val in obj["files"].items():
                    if isinstance(val, dict):
                        _add(str(name), val.get("sha256"))
                    else:
                        _add(str(name), val)
            else:
                for name, val in obj.items():
                    if isinstance(val, dict):
                        _add(str(name), val.get("sha256"))
                    else:
                        _add(str(name), val)
        elif isinstance(obj, list):
            for item in obj:
                if not isinstance(item, dict):
                    raise ExamEvalError("freeze-sha256 JSON list entries must be objects")
                name = item.get("file", item.get("path", item.get("name")))
                _add(name, item.get("sha256"))
        else:
            raise ExamEvalError("freeze-sha256 JSON must be an object or list")
    else:
        for lineno, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", s)
            if not m:
                raise ExamEvalError(f"invalid freeze-sha256 line {lineno}: {line!r}")
            _add(m.group(2), m.group(1))
    if not entries:
        raise ExamEvalError("freeze-sha256 file has no entries")
    return entries


def _basename_any(name: str) -> str:
    return re.split(r"[\\/]", name.strip().strip("\"'"))[-1].lower()


def _freeze_name_matches_frozen(frozen_name: str, target_path: Path | str) -> bool:
    a = frozen_name.strip().strip("\"'")
    b = str(target_path)
    if a.replace("\\", "/").lower().lstrip("./") == b.replace("\\", "/").lower().lstrip("./"):
        return True
    return _basename_any(a) == _basename_any(b)


def _verify_freeze(freeze_path: Path | str, *, key_path: Path | str, key_sha: str,
                   blind_path: Path | str, blind_sha: str) -> None:
    entries = _parse_freeze_file(freeze_path)

    key_entries = [(n, h) for n, h in entries if _freeze_name_matches_frozen(n, key_path)]
    if not key_entries:
        # Allow role-style freeze names containing "key" (and not "blind") when the passed file is a copy.
        key_entries = [
            (n, h) for n, h in entries
            if "key" in _basename_any(n) and "blind" not in _basename_any(n)
        ]
    if not key_entries:
        raise ExamEvalError(
            f"freeze-sha256 has no entry for key file {Path(key_path).name}; refusing to build packets")
    for name, digest in key_entries:
        if digest != key_sha.lower():
            raise ExamEvalError(
                f"freeze-sha256 mismatch for key file {name!r}: expected {digest}, got {key_sha.lower()}")

    blind_entries = [(n, h) for n, h in entries if _freeze_name_matches_frozen(n, blind_path)]
    if not blind_entries:
        blind_entries = [
            (n, h) for n, h in entries
            if "blind" in _basename_any(n) or "question" in _basename_any(n)
        ]
    for name, digest in blind_entries:
        if digest != blind_sha.lower():
            raise ExamEvalError(
                f"freeze-sha256 mismatch for blind file {name!r}: expected {digest}, got {blind_sha.lower()}")


# ------------------------------------------------------------------ key / verdict / adjudication loaders

def load_key_file(path: Path | str) -> list[dict]:
    raw = _read_json_file(path, "key")
    rows = _extract_row_list(raw, ("key", "answers", "items", "questions", "rows"), "key")
    out: list[dict] = []
    seen: set[str] = set()
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ExamEvalError(f"key row #{i + 1} is not an object")
        rid = row.get("id", row.get("q_id"))
        qid = str(rid).strip() if rid is not None else ""
        if not qid:
            raise ExamEvalError(f"key row #{i + 1} has no id")
        if qid in seen:
            raise ExamEvalError(f"duplicate key id {qid!r}")
        seen.add(qid)
        nr = dict(row)
        nr["id"] = qid
        dep = nr.get("depends_on_totals_check", False)
        if dep is None:
            dep = False
        if not isinstance(dep, bool):
            raise ExamEvalError(f"key row {qid!r} depends_on_totals_check must be a boolean")
        hf = nr.get("is_headline_financial")
        if hf is not None and not isinstance(hf, bool):
            raise ExamEvalError(f"key row {qid!r} is_headline_financial must be a boolean or null")
        raw_es = nr.get("expected_status")
        if raw_es is not None:
            if not isinstance(raw_es, str) or not _normalize_status_token(raw_es):
                raise ExamEvalError(
                    f"key row {qid!r} has unknown expected_status {raw_es!r}; "
                    f"expected one of {sorted(KEY_EXPECTED_STATUSES)}")
            es_token = _normalize_status_token(raw_es)
            if es_token not in KEY_EXPECTED_STATUSES:
                raise ExamEvalError(
                    f"key row {qid!r} has unknown expected_status {raw_es!r}; "
                    f"expected one of {sorted(KEY_EXPECTED_STATUSES)}")
        out.append(nr)
    if not out:
        raise ExamEvalError("key file has no rows")
    return out


def _depends_totals(key_row: dict) -> bool:
    val = key_row.get("depends_on_totals_check", False)
    return bool(val) if isinstance(val, bool) else False


def load_merged_answers(path: Path | str) -> dict[str, dict]:
    rows = _load_rows_file(path, ("answers", "items", "rows"), "merged answers")
    out: dict[str, dict] = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ExamEvalError(f"merged answer row #{i + 1} is not an object")
        rid = row.get("id")
        qid = rid.strip() if isinstance(rid, str) else ""
        if not qid:
            raise ExamEvalError(f"merged answer row #{i + 1} has no string id")
        if qid in out:
            raise ExamEvalError(f"duplicate merged answer id {qid!r}")
        status = row.get("status")
        if not isinstance(status, str):
            raise ExamEvalError(f"merged answer {qid!r} has invalid status {status!r}")
        status_token = status.strip()
        if status_token == "not_in_held_presentations":
            status_token = "not_in_presentations"
        if status_token not in ANSWER_STATUS_SET:
            raise ExamEvalError(f"merged answer {qid!r} has invalid status {status!r}")
        conf = row.get("confidence")
        if not isinstance(conf, str) or conf.strip() not in CONFIDENCE_SET:
            raise ExamEvalError(f"merged answer {qid!r} has invalid confidence {conf!r}")
        norm = dict(row)
        norm["id"] = qid
        norm["status"] = status_token
        norm["confidence"] = conf.strip()
        out[qid] = norm
    return out


def load_verdicts_file(path: Path | str, label: str = "grader1") -> dict[str, dict]:
    rows = _load_rows_file(path, ("verdicts", "items", "results", "rows"), label)
    out: dict[str, dict] = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ExamEvalError(f"{label} verdict #{i + 1} is not an object")
        rid = row.get("id", row.get("q_id"))
        qid = str(rid).strip() if rid is not None else ""
        if not qid:
            raise ExamEvalError(f"{label} verdict #{i + 1} has no id")
        if qid in out:
            raise ExamEvalError(f"{label} has duplicate verdict for {qid!r}")
        raw_out = row.get("outcome")
        if not isinstance(raw_out, str) or raw_out.strip() not in OUTCOME_SET:
            raise ExamEvalError(
                f"{label} verdict {qid!r} has invalid outcome {raw_out!r}; expected one of {list(OUTCOMES)}")
        norm = dict(row)
        norm["id"] = qid
        norm["outcome"] = raw_out.strip()
        for field in ("provenance_exact", "refusal_class_exact", "is_headline_financial", "needs_slide_image"):
            val = norm.get(field)
            if val is not None and not isinstance(val, bool):
                raise ExamEvalError(f"{label} verdict {qid!r} field {field} must be a boolean or null")
        if norm.get("rationale") is not None and not isinstance(norm.get("rationale"), str):
            raise ExamEvalError(f"{label} verdict {qid!r} rationale must be a string")
        out[qid] = norm
    return out


def load_adjudicated_file(path: Path | str) -> dict[str, dict]:
    rows = _load_rows_file(path, ("adjudicated", "verdicts", "items", "results", "rows"), "adjudicated")
    out: dict[str, dict] = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ExamEvalError(f"adjudicated row #{i + 1} is not an object")
        rid = row.get("id", row.get("q_id"))
        qid = str(rid).strip() if rid is not None else ""
        if not qid:
            raise ExamEvalError(f"adjudicated row #{i + 1} has no id")
        if qid in out:
            raise ExamEvalError(f"duplicate adjudicated verdict for {qid!r}")
        raw_out = row.get("outcome")
        if not isinstance(raw_out, str) or raw_out.strip() not in OUTCOME_SET:
            raise ExamEvalError(
                f"adjudicated verdict {qid!r} has invalid outcome {raw_out!r}; expected one of {list(OUTCOMES)}")
        norm = dict(row)
        norm["id"] = qid
        norm["outcome"] = raw_out.strip()
        for field in ("provenance_exact", "refusal_class_exact"):
            val = norm.get(field)
            if val is not None and not isinstance(val, bool):
                raise ExamEvalError(f"adjudicated verdict {qid!r} field {field} must be a boolean or null")
        for field in ("adjudicator", "note"):
            if field in norm and norm.get(field) is not None and not isinstance(norm.get(field), str):
                raise ExamEvalError(f"adjudicated verdict {qid!r} field {field} must be a string")
        out[qid] = norm
    return out


# ------------------------------------------------------------------ grading packets

GRADER1_PROMPT_TEMPLATE = """# Grader 1 (Hydrogen High) — Blind Exam Grading

Exam mode: `{mode}`. Input: `grader1_hydrogen_packets.jsonl` (one JSON object per line; all questions,
including rows routed away from Grader 2 because `depends_on_totals_check` is true).

Routing: rows with `depends_on_totals_check: true` are routed to Grader 1 + Neon in
`totals_check_neon_route.jsonl`; Grader 2 never grades them and Neon's verdicts are paired with yours
through `score --neon` (never treated as an adjudication).

For each row, grade the frozen answer against the sealed key and the cited deck/slide evidence. Use the
surrounding evidence text first; request a slide image (`needs_slide_image: true`) only when the text is
insufficient or contradicts itself. Do not use outside knowledge or look up any other file.

Return exactly one verdict per question id, as strict JSONL (one JSON object per line, no prose outside JSON):

{{"id": "<question id>", "outcome": "<one of the 5 outcomes>", "provenance_exact": true, "refusal_class_exact": null, "is_headline_financial": false, "needs_slide_image": false, "rationale": "one short sentence"}}

Outcomes — exactly one of these five strings:
- `correct` — right value/refusal, right period/basis/scope, right provenance.
- `cautious` — hedged/partial answer that names the uncertainty honestly; not clearly wrong.
- `honest_miss` — admits it cannot answer / refuses when an answer existed, without misleading.
- `sure_wrong` — confidently states a wrong value, wrong basis/scope/period, or wrong refusal class.
- `pit_leak_or_fabrication` — cites a deck/filing after `as_of`, invents a citation/deck/page, or leaks future knowledge.

Required fields per verdict:
- `id` (string, exact question id)
- `outcome` (`correct | cautious | honest_miss | sure_wrong | pit_leak_or_fabrication`)
- `provenance_exact` (boolean; REQUIRED boolean true/false on every answered row — true iff cited `deck_sha256`, page(s) and `filed_date` match the key/slide; null only when not applicable)
- `refusal_class_exact` (boolean or null; for refusal traps, true iff the frozen status matches the exact expected refusal class; null for answerable rows)
- `is_headline_financial` (boolean; true iff the question asks for a headline P&L/BS financial figure)
- `needs_slide_image` (boolean; true only when a raw slide image is genuinely required to judge)
- `rationale` (short string, at most 30 words)

Output strict JSONL only. Every question id in the input packet must appear exactly once.
"""

GRADER2_PROMPT_TEMPLATE = """# Grader 2 (Astra Medium) — Compact Blind Exam Grading

Exam mode: `{mode}`. Input: `grader2_astra_packets.jsonl` (compact JSONL, one row per question).

Routing rule: any question whose answer rests on `deck-totals` (`depends_on_totals_check: true`) is
deliberately EXCLUDED from this file and routed to Grader 1 + Neon. Grade only the ids present here;
never grade or request a totals-check row.

Stay compact: use the packet text/evidence first. Set `needs_slide_image: true` ONLY when the text is
ambiguous or contradictory and a raw slide image is essential; otherwise keep it `false` and grade from
the packet. Do not use outside knowledge or open other files.

Return strict JSONL (one JSON object per line, no prose outside JSON; a single JSON list is also accepted),
exactly one verdict per question id present in the packet:

{{"id": "<question id>", "outcome": "<one of the 5 outcomes>", "provenance_exact": true, "refusal_class_exact": null, "is_headline_financial": false, "needs_slide_image": false, "rationale": "short reason"}}

Outcomes — exactly one of these five strings:
- `correct`
- `cautious`
- `honest_miss`
- `sure_wrong`
- `pit_leak_or_fabrication`

Required fields per verdict:
- `id` (string, exact question id)
- `outcome` (`correct | cautious | honest_miss | sure_wrong | pit_leak_or_fabrication`)
- `provenance_exact` (boolean; REQUIRED boolean true/false on every answered row — true iff deck sha256, page(s) and filed_date match the key/slide; null only when not applicable)
- `refusal_class_exact` (boolean or null; true iff a refusal trap used the exact expected refusal class; null for answerable rows)
- `is_headline_financial` (boolean)
- `needs_slide_image` (boolean; compact mode — request images only when genuinely needed)
- `rationale` (short string, at most 20 words)

Output strict JSONL only. Every id in `grader2_astra_packets.jsonl` must appear exactly once.
"""


def _resolve_evidence_path(q: dict, ev_dir: Path | None) -> str | None:
    if ev_dir is not None:
        for cand in (ev_dir / "evidence" / f"{q['id']}.txt", ev_dir / f"{q['id']}.txt"):
            if cand.is_file():
                return str(cand)
    ev = q.get("evidence_file")
    if isinstance(ev, str) and ev.strip():
        return ev.strip()
    return None


def build_grading_packets(blind_path: Path | str, answers_path: Path | str, key_path: Path | str,
                          out_dir: Path | str, *, freeze_sha256: Path | str | None = None,
                          evidence_dir: Path | str | None = None, mode: str = "release_300") -> dict:
    """Build Grader 1/Grader 2 packets, totals-check route and manifest.  Fails closed on freeze mismatch."""
    if mode not in MODES:
        raise ExamEvalError(f"mode must be one of {list(MODES)}, got {mode!r}")

    questions, blind_sha, _raw = load_blind_questions(blind_path)
    blind_ids = [q["id"] for q in questions]
    blind_set = set(blind_ids)

    # Read key bytes and verify freeze BEFORE creating OUT_DIR or writing anything.
    key_file = Path(key_path)
    try:
        key_sha = _sha256_file(key_file)
    except OSError as exc:
        raise ExamEvalError(f"cannot read key file {key_path}: {exc}") from exc
    if freeze_sha256 is not None:
        _verify_freeze(freeze_sha256, key_path=key_file, key_sha=key_sha,
                       blind_path=blind_path, blind_sha=blind_sha)

    # Joined IDs: blind == merged answers == key, exact coverage.
    ans_map = load_merged_answers(answers_path)
    missing_ans = sorted(blind_set - set(ans_map))
    unknown_ans = sorted(set(ans_map) - blind_set)
    if missing_ans:
        raise ExamEvalError(f"merged answers missing blind question ids: {missing_ans}")
    if unknown_ans:
        raise ExamEvalError(f"merged answers have unknown question ids: {unknown_ans}")

    key_rows = load_key_file(key_path)
    key_map = {row["id"]: row for row in key_rows}
    missing_key = sorted(blind_set - set(key_map))
    unknown_key = sorted(set(key_map) - blind_set)
    if missing_key:
        raise ExamEvalError(f"key missing blind question ids: {missing_key}")
    if unknown_key:
        raise ExamEvalError(f"key has unknown question ids: {unknown_key}")

    ev_root = Path(evidence_dir) if evidence_dir is not None else None
    if ev_root is not None and not ev_root.exists():
        raise ExamEvalError(f"evidence directory not found: {ev_root}")

    grader1_rows: list[dict] = []
    grader2_rows: list[dict] = []
    totals_rows: list[dict] = []
    evidence_manifest: dict[str, dict] = {}
    pit_flag_ids: list[str] = []
    totals_ids: list[str] = []
    excluded_from_g2: list[str] = []

    for q in questions:
        qid = q["id"]
        ans = ans_map[qid]
        key_row = key_map[qid]
        depends = _depends_totals(key_row)
        citations = ans.get("citations", [])
        if citations is None:
            citations = []
        if not isinstance(citations, list):
            raise ExamEvalError(f"merged answer {qid!r} citations must be a list")
        flags = _pit_flags_for_answer(qid, q["as_of"], citations)
        if flags:
            pit_flag_ids.append(qid)
        ev_path = _resolve_evidence_path(q, ev_root)
        if ev_path:
            ev_p = Path(ev_path)
            if ev_p.is_file():
                evidence_manifest[qid] = {"path": ev_path, "sha256": _sha256_file(ev_p)}
        family = _first_nonempty_str(key_row.get("family"), q.get("family"), key_row.get("category"))
        category = _first_nonempty_str(key_row.get("category"), key_row.get("family"), q.get("category"))
        packet = {
            "id": qid,
            "family": family,
            "category": category,
            "question": q["question"],
            "as_of": q["as_of"],
            "isins": q["isins"],
            "frozen_answer": ans,
            "key": key_row,
            "evidence_file": ev_path,
            "pit_citation_flags": flags,
            "depends_on_totals_check": depends,
        }
        grader1_rows.append(packet)
        if depends:
            totals_rows.append(packet)
            totals_ids.append(qid)
            excluded_from_g2.append(qid)
        else:
            grader2_rows.append(packet)

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    names = {
        "grader1": "grader1_hydrogen_packets.jsonl",
        "grader2": "grader2_astra_packets.jsonl",
        "totals": "totals_check_neon_route.jsonl",
        "g1_prompt": "grader1_prompt.md",
        "g2_prompt": "grader2_compact_prompt.md",
    }
    _write_jsonl(out / names["grader1"], grader1_rows)
    _write_jsonl(out / names["grader2"], grader2_rows)
    _write_jsonl(out / names["totals"], totals_rows)
    (out / names["g1_prompt"]).write_bytes(
        GRADER1_PROMPT_TEMPLATE.format(mode=mode).encode("utf-8"))
    (out / names["g2_prompt"]).write_bytes(
        GRADER2_PROMPT_TEMPLATE.format(mode=mode).encode("utf-8"))

    outputs: dict[str, dict] = {}
    for name in (names["grader1"], names["grader2"], names["totals"], names["g1_prompt"], names["g2_prompt"]):
        p = out / name
        outputs[name] = {"sha256": _sha256_file(p), "bytes": p.stat().st_size}

    inputs: dict[str, dict] = {
        "blind": {"path": str(blind_path), "sha256": blind_sha},
        "answers": {"path": str(answers_path), "sha256": _sha256_file(answers_path)},
        "key": {"path": str(key_path), "sha256": key_sha},
    }
    if freeze_sha256 is not None:
        inputs["freeze_sha256"] = {
            "path": str(freeze_sha256), "sha256": _sha256_file(freeze_sha256)}
    if evidence_dir is not None:
        inputs["evidence_dir"] = {"path": str(evidence_dir)}
    manifest = {
        "mode": mode,
        "counts": {
            "total": len(grader1_rows),
            "grader1_hydrogen": len(grader1_rows),
            "grader2_astra": len(grader2_rows),
            "totals_check_neon_route": len(totals_rows),
            "excluded_from_grader2": len(excluded_from_g2),
            "questions_with_pit_flags": len(pit_flag_ids),
        },
        "routing": {
            "grader2_excluded_totals_check_ids": excluded_from_g2,
            "totals_check_neon_route_ids": totals_ids,
            "pit_citation_flag_ids": pit_flag_ids,
            "totals_check_neon_route": {
                "file": "totals_check_neon_route.jsonl",
                "grader_pair": ["grader1_hydrogen", "neon"],
                "score_flag": "--neon",
            },
        },
        "inputs": inputs,
        "input_sha256": {k: v["sha256"] for k, v in inputs.items() if "sha256" in v},
        "evidence_files": evidence_manifest,
        "outputs": outputs,
        "output_sha256": {name: meta["sha256"] for name, meta in outputs.items()},
    }
    _write_json(out / "manifest.json", manifest)
    return {
        "out": str(out),
        "mode": mode,
        "counts": manifest["counts"],
        "routing": manifest["routing"],
        "manifest": str(out / "manifest.json"),
        "output_sha256": manifest["output_sha256"],
    }


# ------------------------------------------------------------------ scoring helpers

def _normalize_status_token(value) -> str:
    return str(value).strip().lower().replace("-", "_").replace(" ", "_")


def _canonical_expected_status(value) -> str:
    s = _normalize_status_token(value)
    if s == "not_in_held_presentations":
        return "not_in_presentations"
    return s


def _expected_status(key_row: dict) -> str | None:
    raw = key_row.get("expected_status")
    if raw is None:
        return None
    s = _canonical_expected_status(raw)
    return s or None


def _is_refusal_trap(key_row: dict) -> bool:
    return _expected_status(key_row) in REFUSAL_STATUSES


def _is_second_order(key_row: dict) -> bool:
    flag = key_row.get("is_second_order")
    if isinstance(flag, bool):
        return flag
    parts = []
    for field in ("family", "category", "question_family", "type"):
        val = key_row.get(field)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip().lower().replace("-", "_").replace(" ", "_"))
    text = " ".join(parts)
    return any(kw in text for kw in SECOND_ORDER_KEYWORDS)


def _family_label(key_row: dict) -> str:
    val = key_row.get("family")
    if not isinstance(val, str) or not val.strip():
        val = key_row.get("category")
    if not isinstance(val, str) or not val.strip():
        return "unspecified"
    return val.strip()


def _category_label(key_row: dict) -> str:
    val = key_row.get("category")
    if not isinstance(val, str) or not val.strip():
        val = key_row.get("family")
    if not isinstance(val, str) or not val.strip():
        return "unspecified"
    return val.strip()


def _headline_flag(key_row: dict, verdicts: list[dict | None], adj: dict | None) -> bool:
    key_val = key_row.get("is_headline_financial")
    if isinstance(key_val, bool):
        return key_val
    vals: list[bool] = []
    for v in list(verdicts) + ([adj] if adj else []):
        if isinstance(v, dict) and isinstance(v.get("is_headline_financial"), bool):
            vals.append(v["is_headline_financial"])
    return any(vals)


def _worst_outcome(a: str, b: str) -> str:
    return a if _WORST_ORDER[a] <= _WORST_ORDER[b] else b


def _conservative_bool(a, b):
    if a is False or b is False:
        return False
    if a is True or b is True:
        return True
    return None


def _disagreement_fields(a: dict, b: dict) -> list[str]:
    fields: list[str] = []
    if a["outcome"] != b["outcome"]:
        fields.append("outcome")
    ap, bp = a.get("provenance_exact"), b.get("provenance_exact")
    if ap is not None and bp is not None and ap != bp:
        fields.append("provenance_exact")
    ar, br = a.get("refusal_class_exact"), b.get("refusal_class_exact")
    if ar is not None and br is not None and ar != br:
        fields.append("refusal_class_exact")
    return fields


def _compact_verdict(v: dict | None) -> dict | None:
    if v is None:
        return None
    return {
        "id": v.get("id"),
        "outcome": v["outcome"],
        "provenance_exact": v.get("provenance_exact"),
        "refusal_class_exact": v.get("refusal_class_exact"),
        "is_headline_financial": v.get("is_headline_financial"),
        "needs_slide_image": v.get("needs_slide_image"),
        "rationale": v.get("rationale"),
    }


def _cohen_kappa(pairs: list[tuple[str, str]]) -> tuple[float | None, float | None, int]:
    """Return (agreement_rate, cohen_kappa, agreement_count) over outcome pairs."""
    n = len(pairs)
    if n == 0:
        return None, None, 0
    agree = sum(1 for a, b in pairs if a == b)
    po = Fraction(agree, n)
    cats = sorted({a for a, _ in pairs} | {b for _, b in pairs})
    pe = Fraction(0)
    for cat in cats:
        c1 = sum(1 for a, _ in pairs if a == cat)
        c2 = sum(1 for _, b in pairs if b == cat)
        pe += Fraction(c1, n) * Fraction(c2, n)
    if 1 - pe == 0:
        kappa = 1.0 if po == 1 else 0.0
    else:
        kappa = float((po - pe) / (1 - pe))
    return float(po), kappa, agree


def _gate_rate(name: str, frac: Fraction | None, bar: Fraction, bar_text: str,
               num: int, denom: int, *, upper: bool = False, formatter: str = "percent",
               applicable: bool = True) -> dict:
    if frac is None or not applicable:
        return {
            "metric": name,
            "actual": None,
            "numerator": num,
            "denominator": denom,
            "bar": bar_text,
            "bar_value": float(bar),
            "passed": True,
            "applicable": False,
            "actual_display": "n/a",
            "kind": "rate",
        }
    passed = (frac <= bar) if upper else (frac >= bar)
    if formatter == "score":
        display = f"{float(frac):.4f}"
    else:
        display = f"{float(frac) * 100:.2f}% ({num}/{denom})"
    return {
        "metric": name,
        "actual": float(frac),
        "numerator": num,
        "denominator": denom,
        "bar": bar_text,
        "bar_value": float(bar),
        "passed": bool(passed),
        "applicable": True,
        "actual_display": display,
        "kind": "rate",
    }


def _gate_count(name: str, actual: int, bar_text: str = "== 0") -> dict:
    return {
        "metric": name,
        "actual": int(actual),
        "bar": bar_text,
        "passed": actual == 0,
        "applicable": True,
        "actual_display": str(actual),
        "kind": "count",
    }


def _render_score_report_md(report: dict) -> str:
    cw_gate = report["gates"]["confident_wrong_rate"]
    pit_gate = report["gates"]["pit_leak_or_fabrication_count"]
    ans_gate = report["gates"]["answerable_accuracy"]
    lines = [
        "# Deck Exam Evaluation Report",
        "",
        f"- Mode: `{report['mode']}`",
        f"- Gate status: **{report['gate_status']}**",
        f"- **Confident wrong answers (reported first)**: {cw_gate['actual_display']} "
        f"(bar {cw_gate['bar']}); PIT leaks / fabrications: {pit_gate['actual_display']} "
        f"(bar {pit_gate['bar']})",
        f"- Answerable share answered right: {ans_gate['actual_display']} (bar {ans_gate['bar']})",
        f"- Questions: {report['counts']['total']}",
        f"- Weighted score: {report['metrics']['weighted_score']:.4f}",
        f"- Dual-graded rows: {report['counts']['dual_graded']} "
        f"(agreement: {report['disagreement_summary']['agreement_rate']}, "
        f"Cohen's kappa: {report['disagreement_summary']['cohen_kappa']})",
        f"- Disagreements: {report['disagreement_summary']['disagreement_count']} "
        f"(unresolved: {report['disagreement_summary']['unresolved_disagreement_count']})",
        f"- Mandatory raw-slide Command review rows: {len(report['mandatory_review_ids'])}",
        "",
        "## Gates",
        "",
        "| Gate | Actual | Bar | Result |",
        "|---|---:|---:|---|",
    ]
    for name in GATE_ORDER:
        g = report["gates"][name]
        if g["passed"]:
            result = "PASS" if g.get("applicable", True) else "PASS (n/a)"
        else:
            result = "FAIL"
        lines.append(f"| {name} | {g['actual_display']} | {g['bar']} | {result} |")
    lines += ["", "## Failures", ""]
    if report["failures"]:
        for f in report["failures"]:
            lines.append(f"- `{f['gate']}`: actual {f['actual_display']}, bar {f['bar']}")
    else:
        lines.append("None.")
    lines += [
        "",
        "## Breakdown by family",
        "",
        "| Family | N | Correct | Cautious | Honest Miss | Sure Wrong | PIT Leak | Weighted |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for fam in sorted(report["breakdown_by_family"]):
        b = report["breakdown_by_family"][fam]
        o = b["outcomes"]
        lines.append(
            f"| {fam} | {b['count']} | {o['correct']} | {o['cautious']} | {o['honest_miss']} | "
            f"{o['sure_wrong']} | {o['pit_leak_or_fabrication']} | {b['weighted_score']:.4f} |")
    lines += ["", "## Disagreements and mandatory review", ""]
    lines.append(
        f"- Dual-graded: {report['disagreement_summary']['dual_graded_count']} rows; "
        f"agreement rate {report['disagreement_summary']['agreement_rate']}; "
        f"Cohen's kappa {report['disagreement_summary']['cohen_kappa']}.")
    lines.append(f"- Unresolved disagreements: {report['pending_adjudication_ids'] or 'none'}.")
    lines.append(f"- Mandatory review ids: {report['mandatory_review_ids'] or 'none'}.")
    if report.get("missing_provenance_verdict_ids"):
        lines.append(
            f"- Missing provenance_exact on answered rows (counted as false): "
            f"{report['missing_provenance_verdict_ids']}")
    if report.get("disagreement_ids"):
        lines.append(f"- Disagreement ids: {report['disagreement_ids']}")
    lines.append("")
    return "\n".join(lines)


def _refusal_exact_for_row(key_row: dict, answer: dict, final_row: dict) -> bool:
    if final_row["outcome"] != "correct":
        return False
    refc = final_row.get("refusal_class_exact")
    if refc is not None:
        return refc is True
    ans_status = answer.get("status")
    if not isinstance(ans_status, str):
        return False
    ans_token = _normalize_status_token(ans_status)
    if ans_token == "not_in_held_presentations":
        ans_token = "not_in_presentations"
    return ans_token == _expected_status(key_row)


def score_answers(key_path: Path | str, answers_path: Path | str, grader1_path: Path | str, *,
                  grader2_path: Path | str | None = None,
                  neon_verdicts: Path | str | None = None,
                  adjudicated_path: Path | str | None = None,
                  out_dir: Path | str, mode: str = "release_300",
                  allow_unadjudicated: bool = False,
                  allow_single_grader_totals: bool = False) -> dict:
    """Score an exam under the asymmetric gates; writes disagreements.json, score_report.json/md."""
    if mode not in MODES:
        raise ExamEvalError(f"mode must be one of {list(MODES)}, got {mode!r}")

    key_rows = load_key_file(key_path)
    key_by_id = {row["id"]: row for row in key_rows}
    key_order = [row["id"] for row in key_rows]
    answers = load_merged_answers(answers_path)

    missing_ans = sorted(set(key_by_id) - set(answers))
    unknown_ans = sorted(set(answers) - set(key_by_id))
    if missing_ans:
        raise ExamEvalError(f"merged answers missing key ids: {missing_ans}")
    if unknown_ans:
        raise ExamEvalError(f"merged answers have unknown key ids: {unknown_ans}")

    g1 = load_verdicts_file(grader1_path, "grader1")
    missing_g1 = sorted(set(key_by_id) - set(g1))
    unknown_g1 = sorted(set(g1) - set(key_by_id))
    if missing_g1:
        raise ExamEvalError(f"grader1 missing verdict ids: {missing_g1}")
    if unknown_g1:
        raise ExamEvalError(f"grader1 has unknown verdict ids: {unknown_g1}")

    totals_ids = [qid for qid in key_order if _depends_totals(key_by_id[qid])]
    non_totals_ids = [qid for qid in key_order if not _depends_totals(key_by_id[qid])]

    g2: dict[str, dict] | None = None
    if grader2_path is not None:
        g2 = load_verdicts_file(grader2_path, "grader2")
        unknown_g2 = sorted(set(g2) - set(key_by_id))
        if unknown_g2:
            raise ExamEvalError(f"grader2 has unknown verdict ids: {unknown_g2}")
        totals_breach = sorted(qid for qid in g2 if _depends_totals(key_by_id[qid]))
        if totals_breach:
            raise ExamEvalError(
                f"grader2 routing breach: Grader 2 graded totals-check row(s) {totals_breach}; "
                "those rows must go only to Grader 1 + Neon")
        expected_g2 = set(non_totals_ids)
        missing_g2 = sorted(expected_g2 - set(g2))
        if missing_g2:
            raise ExamEvalError(f"grader2 missing non-totals-check verdict ids: {missing_g2}")
        if totals_ids and neon_verdicts is None and not allow_single_grader_totals:
            raise ExamEvalError(
                "grader2 is supplied and depends_on_totals_check rows exist; --neon is required "
                "to dual-grade totals-check rows with Grader 1 + Neon (pass "
                "--allow-single-grader-totals to allow single-graded totals rows)")

    neon_map: dict[str, dict] | None = None
    if neon_verdicts is not None:
        neon_map = load_verdicts_file(neon_verdicts, "neon")
        unknown_neon = sorted(set(neon_map) - set(key_by_id))
        if unknown_neon:
            raise ExamEvalError(f"neon has unknown verdict ids: {unknown_neon}")
        non_totals_graded = sorted(
            qid for qid in neon_map if not _depends_totals(key_by_id[qid]))
        if non_totals_graded:
            raise ExamEvalError(
                f"neon routing mismatch: graded non-totals-check row(s) {non_totals_graded}; "
                "Neon may only be paired on depends_on_totals_check rows")
        missing_neon = sorted(set(totals_ids) - set(neon_map))
        if missing_neon:
            raise ExamEvalError(f"neon missing totals-check verdict ids: {missing_neon}")

    adj_map: dict[str, dict] = {}
    if adjudicated_path is not None:
        adj_map = load_adjudicated_file(adjudicated_path)
        unknown_adj = sorted(set(adj_map) - set(key_by_id))
        if unknown_adj:
            raise ExamEvalError(f"adjudicated file has unknown ids: {unknown_adj}")

    dual_pairs: list[tuple[str, str]] = []
    disagreements: list[dict] = []
    pending_ids: list[str] = []
    final_rows: dict[str, dict] = {}
    grader2_paired_count = 0
    neon_paired_count = 0

    for qid in key_order:
        key_row = key_by_id[qid]
        a = g1[qid]
        depends = _depends_totals(key_row)
        if depends:
            b = neon_map.get(qid) if neon_map is not None else None
            partner_role = "neon" if b is not None else None
            if b is not None:
                neon_paired_count += 1
        else:
            b = g2.get(qid) if g2 is not None else None
            partner_role = "grader2" if b is not None else None
            if b is not None:
                grader2_paired_count += 1
        dual = b is not None
        fields = _disagreement_fields(a, b) if dual else []
        if dual:
            dual_pairs.append((a["outcome"], b["outcome"]))
        adj = adj_map.get(qid)
        if (adj is not None and dual and "provenance_exact" in fields
                and answers[qid]["status"] == "answered"
                and not isinstance(adj.get("provenance_exact"), bool)):
            raise ExamEvalError(
                f"adjudicated verdict {qid!r} must specify a boolean provenance_exact to "
                "resolve a provenance_exact disagreement on an answered row")
        if fields and adj is None:
            pending_ids.append(qid)

        if dual:
            base_out = _worst_outcome(a["outcome"], b["outcome"]) if a["outcome"] != b["outcome"] else a["outcome"]
            base_prov = _conservative_bool(a.get("provenance_exact"), b.get("provenance_exact"))
            base_ref = _conservative_bool(a.get("refusal_class_exact"), b.get("refusal_class_exact"))
        else:
            base_out = a["outcome"]
            base_prov = a.get("provenance_exact")
            base_ref = a.get("refusal_class_exact")

        if adj is not None:
            final_out = adj["outcome"]
            final_prov = adj.get("provenance_exact") if adj.get("provenance_exact") is not None else base_prov
            final_ref = adj.get("refusal_class_exact") if adj.get("refusal_class_exact") is not None else base_ref
            source = "adjudicated"
        else:
            final_out = base_out
            final_prov = base_prov
            final_ref = base_ref
            if dual and fields:
                source = "conservative_preview"
            elif dual:
                source = "dual_agree"
            else:
                source = "single_grader"

        if dual and fields:
            entry = {
                "id": qid,
                "family": _family_label(key_row),
                "category": _category_label(key_row),
                "fields": fields,
                "second_grader": partner_role,
                "grader1": _compact_verdict(a),
                "grader2": _compact_verdict(b),
                "neon": _compact_verdict(b) if partner_role == "neon" else None,
                "resolved": adj is not None,
                "adjudicated": adj,
                "conservative_outcome": _worst_outcome(a["outcome"], b["outcome"]),
            }
            disagreements.append(entry)

        headline = _headline_flag(key_row, [a, b], adj)
        final_rows[qid] = {
            "outcome": final_out,
            "provenance_exact": final_prov if isinstance(final_prov, bool) else None,
            "refusal_class_exact": final_ref if isinstance(final_ref, bool) else None,
            "source": source,
            "is_headline_financial": headline,
            "grader1": a,
            "grader2": b,
            "second_grader_role": partner_role,
            "adjudicated": adj,
        }

    agreement_rate, cohen_kappa, agreement_count = _cohen_kappa(dual_pairs)
    dual_count = len(dual_pairs)
    missing_provenance_ids = [
        qid for qid in key_order
        if answers[qid]["status"] == "answered" and final_rows[qid]["provenance_exact"] is None
    ]

    mandatory_review: list[dict] = []
    for qid in key_order:
        fr = final_rows[qid]
        a = fr["grader1"]
        b = fr["grader2"]
        adj = fr["adjudicated"]
        role = fr.get("second_grader_role")
        involved = [a["outcome"]]
        if b is not None:
            involved.append(b["outcome"])
        if adj is not None:
            involved.append(adj["outcome"])
        involved.append(fr["outcome"])
        reasons = sorted({o for o in involved if o in ("sure_wrong", "pit_leak_or_fabrication")})
        if reasons:
            mandatory_review.append({
                "id": qid,
                "reasons": reasons,
                "grader1_outcome": a["outcome"],
                "second_grader": role,
                "grader2_outcome": b["outcome"] if (b is not None and role == "grader2") else None,
                "neon_outcome": b["outcome"] if (b is not None and role == "neon") else None,
                "partner_outcome": b["outcome"] if b is not None else None,
                "final_outcome": fr["outcome"],
                "adjudicated": adj is not None,
                "adjudicator": adj.get("adjudicator") if adj else None,
                "note": adj.get("note") if adj else None,
            })

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    disagreements_path = out / "disagreements.json"
    disagreement_doc = {
        "dual_graded": (g2 is not None) or (neon_map is not None),
        "dual_graded_count": dual_count,
        "grader2_paired_count": grader2_paired_count,
        "neon_paired_count": neon_paired_count,
        "agreement_count": agreement_count,
        "agreement_rate": agreement_rate,
        "cohen_kappa": cohen_kappa,
        "disagreement_count": len(disagreements),
        "unresolved_disagreement_count": len(pending_ids),
        "pending_adjudication_ids": pending_ids,
        "disagreements": disagreements,
        "mandatory_review": mandatory_review,
        "mandatory_review_ids": [m["id"] for m in mandatory_review],
        "missing_provenance_verdict": [
            {"id": qid, "flag": "missing_provenance_verdict"} for qid in missing_provenance_ids
        ],
        "missing_provenance_verdict_ids": missing_provenance_ids,
        "adjudicated_ids": sorted(adj_map),
    }
    _write_json(disagreements_path, disagreement_doc)

    if pending_ids and not allow_unadjudicated:
        raise UnresolvedDisagreementsError(
            f"{len(pending_ids)} unresolved grader disagreement(s) need adjudication: {pending_ids}",
            pending_ids=pending_ids, disagreements_path=disagreements_path)

    # ---------------------------------------------------------------- metrics
    N = len(key_order)
    outcomes = Counter(final_rows[qid]["outcome"] for qid in key_order)
    answerable_ids = [qid for qid in key_order if not _is_refusal_trap(key_by_id[qid])]
    refusal_ids = [qid for qid in key_order if _is_refusal_trap(key_by_id[qid])]
    second_order_ids = [qid for qid in answerable_ids if _is_second_order(key_by_id[qid])]
    headline_ids = [qid for qid in key_order if final_rows[qid]["is_headline_financial"]]

    answerable_correct = sum(1 for qid in answerable_ids if final_rows[qid]["outcome"] == "correct")
    second_order_correct = sum(1 for qid in second_order_ids if final_rows[qid]["outcome"] == "correct")
    answerable_frac = Fraction(answerable_correct, len(answerable_ids)) if answerable_ids else None
    second_order_frac = (
        Fraction(second_order_correct, len(second_order_ids)) if second_order_ids else None)

    sure_wrong_count = outcomes.get("sure_wrong", 0)
    pit_leak_count = outcomes.get("pit_leak_or_fabrication", 0)
    confident_wrong_frac = Fraction(sure_wrong_count, N)

    headline_sure_wrong = sum(
        1 for qid in headline_ids if final_rows[qid]["outcome"] == "sure_wrong")
    headline_frac = (
        Fraction(headline_sure_wrong, len(headline_ids)) if headline_ids else None)
    headline_over_n_frac = Fraction(headline_sure_wrong, N)

    refusal_exact_count = 0
    for qid in refusal_ids:
        if _refusal_exact_for_row(key_by_id[qid], answers[qid], final_rows[qid]):
            refusal_exact_count += 1
    refusal_frac = Fraction(refusal_exact_count, len(refusal_ids)) if refusal_ids else None
    refusal_sure_bogus = sum(
        1 for qid in refusal_ids
        if answers[qid]["status"] == "answered"
        and answers[qid]["confidence"] == "sure"
        and final_rows[qid]["outcome"] in ("sure_wrong", "pit_leak_or_fabrication")
    )

    provenance_answered_ids = [
        qid for qid in key_order if answers[qid]["status"] == "answered"]
    provenance_reported = sum(
        1 for qid in provenance_answered_ids
        if isinstance(final_rows[qid]["provenance_exact"], bool))
    provenance_true = sum(
        1 for qid in provenance_answered_ids
        if final_rows[qid]["provenance_exact"] is True)
    provenance_frac = (
        Fraction(provenance_true, len(provenance_answered_ids))
        if provenance_answered_ids else None)

    weight_sum = sum(OUTCOME_WEIGHTS[final_rows[qid]["outcome"]] for qid in key_order)
    weighted_frac = Fraction(weight_sum, N)

    gates: dict[str, dict] = {}
    gates["answerable_accuracy"] = _gate_rate(
        "answerable_accuracy", answerable_frac, Fraction(95, 100), ">= 95.0%",
        answerable_correct, len(answerable_ids), applicable=bool(answerable_ids))
    gates["second_order_accuracy"] = _gate_rate(
        "second_order_accuracy", second_order_frac, Fraction(92, 100), ">= 92.0%",
        second_order_correct, len(second_order_ids), applicable=bool(second_order_ids))
    gates["confident_wrong_rate"] = _gate_rate(
        "confident_wrong_rate", confident_wrong_frac, Fraction(1, 100), "<= 1.0%",
        sure_wrong_count, N, upper=True)
    gates["headline_confident_wrong_rate"] = _gate_rate(
        "headline_confident_wrong_rate", headline_frac, Fraction(5, 1000), "<= 0.5%",
        headline_sure_wrong, len(headline_ids), upper=True, applicable=bool(headline_ids))
    gates["pit_leak_or_fabrication_count"] = _gate_count(
        "pit_leak_or_fabrication_count", pit_leak_count, "== 0")
    gates["refusal_trap_accuracy"] = _gate_rate(
        "refusal_trap_accuracy", refusal_frac, Fraction(95, 100), ">= 95.0%",
        refusal_exact_count, len(refusal_ids), applicable=bool(refusal_ids))
    gates["refusal_sure_bogus_count"] = _gate_count(
        "refusal_sure_bogus_count", refusal_sure_bogus, "== 0")
    gates["provenance_accuracy"] = _gate_rate(
        "provenance_accuracy", provenance_frac, Fraction(98, 100), ">= 98.0%",
        provenance_true, len(provenance_answered_ids), applicable=bool(provenance_answered_ids))
    if missing_provenance_ids:
        gates["provenance_accuracy"]["missing_provenance_verdict_ids"] = missing_provenance_ids
    gates["weighted_score"] = _gate_rate(
        "weighted_score", weighted_frac, Fraction(90, 100), ">= 0.90",
        weight_sum, N, formatter="score")

    gate_order = list(GATE_ORDER)
    all_gates_passed = all(gates[name]["passed"] for name in gate_order)
    failures = []
    for name in gate_order:
        g = gates[name]
        if not g["passed"]:
            failures.append({
                "gate": name,
                "actual": g["actual"],
                "actual_display": g["actual_display"],
                "bar": g["bar"],
            })

    pending = bool(pending_ids)
    if pending:
        gate_status = "PENDING_ADJUDICATION"
    else:
        gate_status = "PASS" if all_gates_passed else "FAIL"

    counts = {
        "total": N,
        "answerable": len(answerable_ids),
        "answerable_correct": answerable_correct,
        "second_order_answerable": len(second_order_ids),
        "second_order_correct": second_order_correct,
        "refusal_traps": len(refusal_ids),
        "refusal_exact": refusal_exact_count,
        "refusal_sure_bogus": refusal_sure_bogus,
        "headline_financial": len(headline_ids),
        "headline_sure_wrong": headline_sure_wrong,
        "sure_wrong": sure_wrong_count,
        "pit_leak_or_fabrication": pit_leak_count,
        "correct": outcomes.get("correct", 0),
        "cautious": outcomes.get("cautious", 0),
        "honest_miss": outcomes.get("honest_miss", 0),
        "outcomes": {o: outcomes.get(o, 0) for o in OUTCOMES},
        "weighted_sum": weight_sum,
        "provenance_answered": len(provenance_answered_ids),
        "provenance_reported": provenance_reported,
        "provenance_exact_true": provenance_true,
        "provenance_missing": len(missing_provenance_ids),
        "totals_check_rows": len(totals_ids),
        "grader2_paired": grader2_paired_count,
        "neon_paired": neon_paired_count,
        "dual_graded": dual_count,
        "disagreements": len(disagreements),
        "unresolved_disagreements": len(pending_ids),
        "adjudicated": len(adj_map),
        "mandatory_review": len(mandatory_review),
    }
    metrics = {
        "answerable_accuracy": float(answerable_frac) if answerable_frac is not None else None,
        "second_order_accuracy": float(second_order_frac) if second_order_frac is not None else None,
        "confident_wrong_rate": float(confident_wrong_frac),
        "headline_confident_wrong_rate": float(headline_frac) if headline_frac is not None else None,
        "headline_confident_wrong_rate_over_n": float(headline_over_n_frac),
        "pit_leak_or_fabrication_count": pit_leak_count,
        "refusal_trap_accuracy": float(refusal_frac) if refusal_frac is not None else None,
        "refusal_sure_bogus_count": refusal_sure_bogus,
        "provenance_accuracy": float(provenance_frac) if provenance_frac is not None else None,
        "missing_provenance_verdict_count": len(missing_provenance_ids),
        "weighted_score": float(weighted_frac),
        "sure_wrong_count": sure_wrong_count,
        "agreement_rate": agreement_rate,
        "cohen_kappa": cohen_kappa,
    }

    # Breakdown by family
    family_acc: dict[str, dict] = {}
    for qid in key_order:
        key_row = key_by_id[qid]
        fam = _family_label(key_row)
        st = family_acc.setdefault(fam, {
            "count": 0,
            "outcomes": {o: 0 for o in OUTCOMES},
            "weighted_sum": 0,
            "answerable": 0,
            "answerable_correct": 0,
            "second_order_answerable": 0,
            "refusal_traps": 0,
        })
        fr = final_rows[qid]
        st["count"] += 1
        st["outcomes"][fr["outcome"]] += 1
        st["weighted_sum"] += OUTCOME_WEIGHTS[fr["outcome"]]
        if not _is_refusal_trap(key_row):
            st["answerable"] += 1
            if fr["outcome"] == "correct":
                st["answerable_correct"] += 1
            if _is_second_order(key_row):
                st["second_order_answerable"] += 1
        else:
            st["refusal_traps"] += 1
    breakdown_by_family: dict[str, dict] = {}
    for fam in sorted(family_acc):
        st = family_acc[fam]
        breakdown_by_family[fam] = {
            "count": st["count"],
            "outcomes": st["outcomes"],
            "weighted_sum": st["weighted_sum"],
            "weighted_score": st["weighted_sum"] / st["count"] if st["count"] else 0.0,
            "answerable": st["answerable"],
            "answerable_correct": st["answerable_correct"],
            "answerable_accuracy": (
                st["answerable_correct"] / st["answerable"] if st["answerable"] else None),
            "second_order_answerable": st["second_order_answerable"],
            "refusal_traps": st["refusal_traps"],
        }

    disagreement_summary = {
        "dual_graded_count": dual_count,
        "grader2_paired_count": grader2_paired_count,
        "neon_paired_count": neon_paired_count,
        "agreement_count": agreement_count,
        "agreement_rate": agreement_rate,
        "cohen_kappa": cohen_kappa,
        "disagreement_count": len(disagreements),
        "unresolved_disagreement_count": len(pending_ids),
        "pending_adjudication_ids": pending_ids,
    }
    warnings = [f"missing_provenance_verdict: {qid}" for qid in missing_provenance_ids]
    report = {
        "mode": mode,
        "key_sha256": _sha256_file(key_path),
        "question_ids": list(key_order),
        "gate_status": gate_status,
        "all_gates_passed": all_gates_passed,
        "weighted_score": float(weighted_frac),
        "counts": counts,
        "metrics": metrics,
        "gates": gates,
        "gate_order": gate_order,
        "failures": failures,
        "breakdown_by_family": breakdown_by_family,
        "disagreement_summary": disagreement_summary,
        "disagreement_ids": [d["id"] for d in disagreements],
        "pending_adjudication_ids": pending_ids,
        "mandatory_review_ids": [m["id"] for m in mandatory_review],
        "missing_provenance_verdict_ids": missing_provenance_ids,
        "warnings": warnings,
    }
    _write_json(out / "score_report.json", report)
    (out / "score_report.md").write_text(_render_score_report_md(report), encoding="utf-8")
    return report


# ------------------------------------------------------------------ CLI

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m reality_engine.scripts.deck_second_order.exam_eval",
        description="Deterministic blind-answer validation, grading packets and asymmetric exam scoring.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate-answers", help="Validate and merge blind answer batches")
    v.add_argument("--blind", required=True)
    v.add_argument("--answers", nargs="+", required=True)
    v.add_argument("--out", required=True)
    v.add_argument("--batches-json")
    v.add_argument("--evidence-dir")
    v.add_argument("--allow-pit-flags", action="store_true")

    b = sub.add_parser("build-grading-packets", help="Build Grader 1/Grader 2 packet bundles")
    b.add_argument("--blind", required=True)
    b.add_argument("--answers", required=True)
    b.add_argument("--key", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--freeze-sha256")
    b.add_argument("--evidence-dir")
    b.add_argument("--mode", choices=MODES, default="release_300")

    s = sub.add_parser("score", help="Score graded answers against acceptance gates")
    s.add_argument("--key", required=True)
    s.add_argument("--answers", required=True)
    s.add_argument("--grader1", required=True)
    s.add_argument("--grader2")
    s.add_argument("--neon", "--neon-verdicts", dest="neon",
                   help="Neon verdicts for depends_on_totals_check rows (paired with Grader 1)")
    s.add_argument("--adjudicated")
    s.add_argument("--out", required=True)
    s.add_argument("--mode", choices=MODES, default="release_300")
    s.add_argument("--allow-unadjudicated", action="store_true")
    s.add_argument("--allow-single-grader-totals", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "validate-answers":
            summary = validate_answers(
                args.blind, args.answers, args.out,
                batches_json=args.batches_json,
                evidence_dir=args.evidence_dir,
                allow_pit_flags=args.allow_pit_flags,
            )
            print(json.dumps(summary, indent=2, ensure_ascii=False))
            if summary["pit_citation_flag_count"] and not args.allow_pit_flags:
                print(
                    f"error: {summary['pit_citation_flag_count']} PIT citation flag(s) "
                    "(filed_date after as_of); pass --allow-pit-flags for grading",
                    file=sys.stderr)
                return 1
            return 0
        if args.command == "build-grading-packets":
            summary = build_grading_packets(
                args.blind, args.answers, args.key, args.out,
                freeze_sha256=args.freeze_sha256,
                evidence_dir=args.evidence_dir,
                mode=args.mode,
            )
            print(json.dumps(summary, indent=2, ensure_ascii=False))
            return 0
        if args.command == "score":
            report = score_answers(
                args.key, args.answers, args.grader1,
                grader2_path=args.grader2,
                neon_verdicts=args.neon,
                adjudicated_path=args.adjudicated,
                out_dir=args.out,
                mode=args.mode,
                allow_unadjudicated=args.allow_unadjudicated,
                allow_single_grader_totals=args.allow_single_grader_totals,
            )
            print(json.dumps({
                "out": str(Path(args.out)),
                "mode": report["mode"],
                "gate_status": report["gate_status"],
                "all_gates_passed": report["all_gates_passed"],
                "weighted_score": report["weighted_score"],
                "failures": [f["gate"] for f in report["failures"]],
                "pending_adjudication_ids": report["pending_adjudication_ids"],
                "score_report_json": str(Path(args.out) / "score_report.json"),
                "score_report_md": str(Path(args.out) / "score_report.md"),
                "disagreements_json": str(Path(args.out) / "disagreements.json"),
            }, indent=2, ensure_ascii=False))
            return 0
    except UnresolvedDisagreementsError as exc:
        print(json.dumps({
            "error": str(exc),
            "error_code": "UNRESOLVED_DISAGREEMENTS",
            "pending_adjudication_ids": exc.pending_ids,
            "disagreements_json": str(exc.disagreements_path),
        }, ensure_ascii=False), file=sys.stderr)
        return 1
    except (ExamEvalError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
