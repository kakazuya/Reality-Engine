"""T-233: turn a graded checkpoint pack into golden regression lines.

The T-242 grades (AR / results / transcript checkpoints from ``grade_pack``, and the filing-event packs) were each
read once by a non-author and then only lived in ``C:/RealityEngine/t242/<pack>/``: a later fix could break a row
a grade called right and no gate would see it.  This converts one pack + its grade CSV into lines of
``reality_engine/tests/golden/<pipeline>.<set>.jsonl`` with the same fields ``regress`` already reads, keyed by
what the page prints (never the observation / event id, which a rebuild renumbers).

    python -m reality_engine.scripts.golden_from_grades observations \\
        --pack C:/RealityEngine/t242/ar_grade_ckpt6/pack.jsonl \\
        --grades C:/RealityEngine/t242/ar_grade_ckpt6/grades.csv \\
        --source t242/ar_grade_ckpt6 --set t242 [--write]

Grades: R -> RIGHT (``expect`` = the graded fields as stored), P -> MINOR, W -> WRONG, J -> WRONG with a
``junk`` defect (``wrong`` = the graded fields, no stated fix: ``regress`` reports them still wrong / changed /
gone).  A pack where more than 10% of rows carry no usable grade (``ERR``, missing) is refused.  The grade CSV needs ``id`` and ``grade`` columns (``reason`` is kept as the defect / note); ``id`` is the
pack row's ``id`` field, else its 1-based line number.  Without ``--write`` it prints counts only.  ``--write``
appends to the set file and skips a line whose (key, source) is already there, so a re-run is idempotent.  A
row graded twice with different grades (a re-grade) keeps both lines: the later read is the newer evidence and
``regress`` shows both.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Mapping

from reality_engine.scripts.regress import DEFAULT_GOLDEN

GRADES = {"R": "RIGHT", "P": "MINOR", "W": "WRONG", "J": "WRONG",
          "RIGHT": "RIGHT", "MINOR": "MINOR", "WRONG": "WRONG", "JUNK": "WRONG"}

# key = the printed identity of a row; identity = the same without the fields a fix may change;
# graded = what a strict read checks (kept as ``expect`` on RIGHT, ``wrong`` on MINOR/WRONG).
OBS_NUMBER_KEY = ("symbol", "doc_key", "page", "measure", "printed_label", "value_text")
OBS_NUMBER_ID = ("symbol", "doc_key", "page", "printed_label", "value_text")
OBS_NUMBER_GRADED = ("measure", "unit", "scale", "period", "basis", "entity_scope", "segment")
OBS_TEXT_KEY = ("symbol", "doc_key", "page", "record_type", "speaker", "statement_head")
OBS_TEXT_ID = ("symbol", "doc_key", "page", "statement_head")
OBS_TEXT_GRADED = ("record_type", "speaker", "measure", "period", "entity_scope", "direction")
EVENT_KEY = ("store", "doc_key", "kind", "seq")
EVENT_ID = ("symbol", "doc_key", "kind")
EVENT_GRADED = ("kind", "amount_inr_cr", "amount_usd_mn", "order_kind", "customer", "status")

STATEMENT_HEAD = 160


def _row_value(row: Mapping[str, Any], field: str) -> Any:
    if field == "statement_head":
        return str(row.get("statement") or "")[:STATEMENT_HEAD]
    return row.get(field)


def _pick(row: Mapping[str, Any], fields: tuple[str, ...], *, keep_empty: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field in fields:
        value = _row_value(row, field)
        if field not in row and field != "statement_head":
            continue
        if value in (None, "") and not keep_empty:
            continue
        out[field] = value
    return out


def line_for(pipeline: str, row: Mapping[str, Any], grade: str, reason: str, source: str) -> dict[str, Any]:
    """One golden line for a graded pack row."""
    label = GRADES.get(grade.strip().upper())
    if label is None:
        raise ValueError(f"unknown grade {grade!r}")
    if pipeline == "events":
        key_f, id_f, graded_f = EVENT_KEY, EVENT_ID, EVENT_GRADED
        status_free = tuple(f for f in graded_f if f != "status")
        graded = _pick(row, status_free, keep_empty=True)
    elif str(row.get("record_type") or "number") == "number":
        key_f, id_f, graded_f = OBS_NUMBER_KEY, OBS_NUMBER_ID, OBS_NUMBER_GRADED
        graded = _pick(row, graded_f, keep_empty=True)
    else:
        key_f, id_f, graded_f = OBS_TEXT_KEY, OBS_TEXT_ID, OBS_TEXT_GRADED
        graded = _pick(row, graded_f, keep_empty=True)
    key = _pick(row, key_f, keep_empty=True)
    identity = _pick(row, id_f, keep_empty=False)
    if not key.get("doc_key") or key.get("page" if pipeline == "observations" else "kind") in (None, ""):
        raise ValueError("pack row lacks doc_key/page (or kind): cannot key it by content")
    out: dict[str, Any] = {
        "pipeline": pipeline, "kind": "row", "grade": label, "source": source,
        "key": key, "identity": identity, "status": row.get("status") or "",
        "defect": "" if label == "RIGHT" else (("junk: " if grade.strip().upper() in ("J", "JUNK") else "") + reason),
        "note": reason if label == "RIGHT" else "",
    }
    out["expect" if label == "RIGHT" else "wrong"] = graded
    return out


def read_pack(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def read_grades(path: str | Path) -> dict[str, tuple[str, str]]:
    """``{id: (grade, reason)}`` from a CSV with ``id,grade[,reason]`` (header required) or a JSONL of
    ``{"id", "grade", "reason"}`` objects (the grader's ``grade_*.jsonl``, first written by the retired gemini-worker)."""
    out: dict[str, tuple[str, str]] = {}
    if str(path).lower().endswith(".jsonl"):
        for text in Path(path).read_text(encoding="utf-8-sig").splitlines():
            if text.strip():
                rec = json.loads(text)
                if rec.get("id") not in (None, "") and rec.get("grade"):
                    out[str(rec["id"]).strip()] = (str(rec["grade"]).strip(), str(rec.get("reason") or "").strip())
        return out
    with open(path, encoding="utf-8-sig", newline="") as handle:
        for rec in csv.DictReader(handle):
            norm = {str(k or "").strip().lower(): (v or "") for k, v in rec.items()}
            if not norm.get("id") or not norm.get("grade"):
                continue
            out[norm["id"].strip()] = (norm["grade"].strip(), norm.get("reason", "").strip())
    return out


def convert(pipeline: str, pack: str | Path, grades: str | Path, source: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Golden lines for every graded pack row, plus the problems (ungraded rows, unknown ids)."""
    rows = read_pack(pack)
    graded = read_grades(grades)
    lines: list[dict[str, Any]] = []
    problems: list[str] = []
    seen: set[str] = set()
    for number, row in enumerate(rows, 1):
        rid = str(row.get("id") if row.get("id") not in (None, "") else number)
        seen.add(rid)
        if rid not in graded:
            problems.append(f"pack row {rid}: no grade")
            continue
        grade, reason = graded[rid]
        if grade.strip().upper() not in GRADES:     # ERR / "no valid reply": the grader gave no grade
            problems.append(f"pack row {rid}: grade {grade!r} is not a grade ({reason[:60]})")
            continue
        try:
            lines.append(line_for(pipeline, row, grade, reason, f"{source}#{rid}"))
        except ValueError as exc:
            problems.append(f"pack row {rid}: {exc}")
    problems += [f"grade id {rid}: not in the pack" for rid in graded if rid not in seen]
    return lines, problems


def append(lines: list[dict[str, Any]], target: Path) -> int:
    """Append lines whose (key, source) the file does not hold yet; returns how many were written."""
    have: set[str] = set()
    if target.is_file():
        for text in target.read_text(encoding="utf-8").splitlines():
            if text.strip():
                old = json.loads(text)
                have.add(json.dumps([old.get("key"), old.get("source")], sort_keys=True, ensure_ascii=False))
    new = [line for line in lines
           if json.dumps([line["key"], line["source"]], sort_keys=True, ensure_ascii=False) not in have]
    if new:
        with target.open("a", encoding="utf-8") as handle:
            for line in new:
                handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    return len(new)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T-233: graded pack -> golden regression lines")
    parser.add_argument("pipeline", choices=("observations", "events"))
    parser.add_argument("--pack", required=True)
    parser.add_argument("--grades", required=True, help="CSV with id,grade[,reason]")
    parser.add_argument("--source", required=True, help="label kept on each line, e.g. t242/ar_grade_ckpt6")
    parser.add_argument("--set", default="t242", help="writes golden/<pipeline>.<set>.jsonl")
    parser.add_argument("--golden", default=str(DEFAULT_GOLDEN))
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    lines, problems = convert(args.pipeline, args.pack, args.grades, args.source)
    counts: dict[str, int] = {}
    for line in lines:
        counts[line["grade"]] = counts.get(line["grade"], 0) + 1
    print(f"{args.source}: {len(lines)} lines " + " ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for problem in problems:
        print("  " + problem)
    if lines and len(problems) > 0.1 * (len(lines) + len(problems)):
        print(f"REFUSED: {len(problems)} of {len(lines) + len(problems)} rows lack a usable grade (>10%);"
              " this pack is not a graded read")
        return 1
    if args.write:
        target = Path(args.golden) / f"{args.pipeline}.{args.set}.jsonl"
        written = append(lines, target)
        print(f"wrote {written} new line(s) to {target}")
    return 1 if problems and not lines else 0


if __name__ == "__main__":
    sys.exit(main())
