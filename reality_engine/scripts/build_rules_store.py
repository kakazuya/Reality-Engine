"""Build the curated standing-rules store from Neon batches 1+2 (T-321 step 5c).

Usage:
    python -m reality_engine.scripts.build_rules_store [--draft PATH]
        [--batch1 PATH] [--batch2 PATH] [--notes1 PATH] [--notes2 PATH]
        [--out-dir docs/rulings]

Mechanical build only: starts from each docs/rulings/rules_draft.jsonl row,
overlays the Neon decision fields (rule, why_incident, core, tags, role,
boundary, test_spec, enforced_by, confidence), and adds decision/curated_by.
No decision is changed and nothing is retired here:
  keep            -> status unchanged (live or retired from the draft)
  merge_into:R-x  -> status "merged", merged_into "R-x"; the merged row's
                     source_ref entries (and its verbatim, when non-empty and
                     different from the target's) are appended to the
                     target row's also_from list
  propose_retire  -> status stays live, retire_proposed true (never retired)

Fails loudly (non-zero exit, nothing written) when a draft id is missing
from both batches, appears in both batches, a batch id is not in the draft,
a field is missing, a decision is unknown, or a merge target does not exist.

Outputs in --out-dir: rules.jsonl, proposed_retirements.md, NEEDS_SHIVAM.md,
curation_2026-12-11_notes.md, and RULINGS_GENERATED.md (the
render_rulings.py view of rules.jsonl; tasks/RULINGS.md is never touched).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CURATED_DIR = ROOT / "docs" / "rulings"
DEFAULT_DRAFT = CURATED_DIR / "rules_draft.jsonl"
CURATION_DIR = Path(r"D:\RealityEngine\blueprints\rules_curation")
DEFAULT_BATCH1 = CURATION_DIR / "batch1_out.jsonl"
DEFAULT_BATCH2 = CURATION_DIR / "batch2_out.jsonl"
CURATED_BY = "gemini-4-neon-xhigh 2026-12-11"
OVERLAY_FIELDS = (
    "rule", "why_incident", "core", "tags", "role",
    "boundary", "test_spec", "enforced_by", "confidence",
)


class BuildError(ValueError):
    pass


def load_jsonl(path: Path, label: str) -> list[dict]:
    if not path.is_file():
        raise BuildError(f"{label} not found: {path}")
    rows = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise BuildError(f"{label} {path}:{lineno}: invalid JSON: {exc}") from exc
    return rows


def combine_batches(batches: list[list[dict]]) -> dict[str, dict]:
    combined: dict[str, dict] = {}
    for batch in batches:
        for row in batch:
            row_id = row.get("id")
            if not row_id:
                raise BuildError("batch row without an id")
            if row_id in combined:
                raise BuildError(f"rule id {row_id} appears in both batches (duplicate decision)")
            combined[row_id] = row
    return combined


def build_rows(draft_rows: list[dict], batches: list[list[dict]]) -> list[dict]:
    decisions = combine_batches(batches)
    draft_ids = [r.get("id") for r in draft_rows]
    if len(set(draft_ids)) != len(draft_ids):
        raise BuildError("draft contains duplicate rule ids")
    draft_set = set(draft_ids)
    missing = sorted(draft_set - set(decisions))
    if missing:
        raise BuildError(f"draft id(s) missing from both Neon batches: {', '.join(missing)}")
    extra = sorted(set(decisions) - draft_set)
    if extra:
        raise BuildError(f"Neon batch id(s) not in the draft: {', '.join(extra)}")
    for row_id, dec in sorted(decisions.items()):
        for field in OVERLAY_FIELDS + ("decision",):
            if field not in dec:
                raise BuildError(f"{row_id}: Neon decision is missing field {field!r}")

    rows: list[dict] = []
    for draft in draft_rows:
        row_id = draft["id"]
        dec = decisions[row_id]
        row = dict(draft)
        for field in OVERLAY_FIELDS:
            row[field] = dec[field]
        # Legacy draft field names track Neon's curated names.
        row["boundary_proposal"] = dec["boundary"]
        row["test_proposal"] = dec["test_spec"]
        row["decision"] = dec["decision"]
        row["curated_by"] = CURATED_BY
        row["also_from"] = []

        decision = dec["decision"]
        if decision == "keep":
            pass  # status unchanged (live or retired from the draft)
        elif decision == "propose_retire":
            if draft.get("status") != "live":
                raise BuildError(
                    f"{row_id}: propose_retire on a draft row with status "
                    f"{draft.get('status')!r}; refusing to flip it"
                )
            row["retire_proposed"] = True  # status stays live; never retired here
        elif decision.startswith("merge_into:"):
            target = decision.split(":", 1)[1].strip()
            if not target:
                raise BuildError(f"{row_id}: merge_into with an empty target")
            if target == row_id:
                raise BuildError(f"{row_id}: rule merges into itself")
            if target not in draft_set:
                raise BuildError(f"{row_id}: merge target {target} does not exist in the draft")
            row["status"] = "merged"
            row["merged_into"] = target
        else:
            raise BuildError(f"{row_id}: unknown Neon decision {decision!r}")
        rows.append(row)

    by_id = {r["id"]: r for r in rows}
    for row in rows:  # draft order, so also_from is deterministic
        target_id = row.get("merged_into")
        if not target_id:
            continue
        target = by_id[target_id]
        for ref in row.get("source_ref") or []:
            if ref not in target["also_from"]:
                target["also_from"].append(ref)
        verbatim = (row.get("verbatim") or "").strip()
        if verbatim and verbatim != (target.get("verbatim") or "").strip():
            if verbatim not in target["also_from"]:
                target["also_from"].append(verbatim)
    return rows


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def _table_cell(text: str) -> str:
    return _one_line(text).replace("|", "\\|")


def proposed_retirements_md(rows: list[dict]) -> str:
    proposed = sorted((r for r in rows if r.get("retire_proposed")), key=lambda r: r["id"])
    lines = [
        "# Proposed retirements (T-321 step 5c)",
        "",
        "Neon proposed retiring these rules. Nothing here is retired: every row",
        "is still `status: live` in `rules.jsonl` (with `retire_proposed: true`)",
        "until Shivam marks it ok. Reason is Neon's `why_incident` text.",
        "",
        "| id | rule | Neon's reason | Shivam: ok / keep |",
        "|---|---|---|---|",
    ]
    for row in proposed:
        lines.append(
            f"| {row['id']} | {_table_cell(row.get('rule', ''))} | "
            f"{_table_cell(row.get('why_incident', ''))} |  |"
        )
    return "\n".join(lines) + "\n"


def needs_shivam_rows(rows: list[dict]) -> list[dict]:
    return sorted(
        (r for r in rows if "NEEDS_SHIVAM" in (r.get("why_incident") or "")),
        key=lambda r: r["id"],
    )


def needs_shivam_md(rows: list[dict]) -> str:
    flagged = needs_shivam_rows(rows)
    lines = [
        "# NEEDS_SHIVAM questions (T-321 step 5c)",
        "",
        f"{len(flagged)} numbered questions, one per row whose `why_incident`",
        "contains NEEDS_SHIVAM (the text is kept as Neon wrote it in",
        "`rules.jsonl`). Shivam: answer inline or in the ticket thread;",
        "nothing here blocks the curated store.",
        "",
    ]
    for number, row in enumerate(flagged, 1):
        why = row.get("why_incident") or ""
        question = why[why.find("NEEDS_SHIVAM"):].strip() if "NEEDS_SHIVAM" in why else why
        lines.append(
            f"{number}. **[{row['id']}]** {_one_line(row.get('rule', ''))} — {_one_line(question)}"
        )
    return "\n".join(lines) + "\n"


def curation_notes_md(notes1_text: str, notes2_text: str) -> str:
    parts = [
        "# Curation notes 2026-12-11 — Neon xhigh batches 1+2 (T-321 step 5c)",
        "",
        "Verbatim copies of the notes beside the Neon batch outputs, headed.",
        "",
        "## Batch 1 notes",
        "",
        notes1_text.rstrip(),
        "",
        "## Batch 2 notes",
        "",
        notes2_text.rstrip(),
        "",
    ]
    return "\n".join(parts)


def load_render_fn():
    path = ROOT / "reality_engine" / "scripts" / "render_rulings.py"
    spec = importlib.util.spec_from_file_location("_render_rulings_for_build", path)
    if spec is None or spec.loader is None:
        raise BuildError(f"cannot load render_rulings.py from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.render


def write_outputs(rows: list[dict], out_dir: Path, notes1_text: str, notes2_text: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "rules.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )
    (out_dir / "proposed_retirements.md").write_text(
        proposed_retirements_md(rows), encoding="utf-8"
    )
    (out_dir / "NEEDS_SHIVAM.md").write_text(needs_shivam_md(rows), encoding="utf-8")
    (out_dir / "curation_2026-12-11_notes.md").write_text(
        curation_notes_md(notes1_text, notes2_text), encoding="utf-8"
    )
    generated = load_render_fn()(rows)
    (out_dir / "RULINGS_GENERATED.md").write_text(generated + "\n", encoding="utf-8")


def read_notes(path: Path, label: str) -> str:
    if not path.is_file():
        raise BuildError(f"{label} not found: {path}")
    return path.read_text(encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build the curated rules store from Neon batches 1+2.")
    parser.add_argument("--draft", default=str(DEFAULT_DRAFT), help="Ember draft rules JSONL")
    parser.add_argument("--batch1", default=str(DEFAULT_BATCH1), help="Neon batch 1 decisions JSONL")
    parser.add_argument("--batch2", default=str(DEFAULT_BATCH2), help="Neon batch 2 decisions JSONL")
    parser.add_argument("--notes1", default=None, help="batch 1 notes (default: batch1_notes.md beside batch1)")
    parser.add_argument("--notes2", default=None, help="batch 2 notes (default: batch2_notes.md beside batch2)")
    parser.add_argument("--out-dir", default=str(CURATED_DIR), help="directory for the five built files")
    args = parser.parse_args(argv)

    try:
        draft = load_jsonl(Path(args.draft), "draft")
        batch1 = load_jsonl(Path(args.batch1), "batch1")
        batch2 = load_jsonl(Path(args.batch2), "batch2")
        notes1 = Path(args.notes1) if args.notes1 else Path(args.batch1).parent / "batch1_notes.md"
        notes2 = Path(args.notes2) if args.notes2 else Path(args.batch2).parent / "batch2_notes.md"
        notes1_text = read_notes(notes1, "batch1 notes")
        notes2_text = read_notes(notes2, "batch2 notes")
        rows = build_rows(draft, [batch1, batch2])
        write_outputs(rows, Path(args.out_dir), notes1_text, notes2_text)
    except BuildError as exc:
        print(f"build_rules_store: {exc}", file=sys.stderr)
        return 2

    counts = {
        "live": sum(1 for r in rows if r.get("status") == "live"),
        "merged": sum(1 for r in rows if r.get("status") == "merged"),
        "retired": sum(1 for r in rows if r.get("status") == "retired"),
        "retire_proposed": sum(1 for r in rows if r.get("retire_proposed")),
        "core": sum(1 for r in rows if r.get("core") is True),
        "NEEDS_SHIVAM": len(needs_shivam_rows(rows)),
    }
    print(f"built rules.jsonl: {len(rows)} rows " + " ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
