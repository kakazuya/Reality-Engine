"""T-321 standing-rules store tests.

Covers docs/rulings/rules_draft.jsonl (shape, source refs), the curated
docs/rulings/rules.jsonl built by reality_engine/scripts/build_rules_store.py
from the Neon batches (128 rows, core rows live, merged rows carry
also_from provenance, retire_proposed rows stay live), the
reality_engine/scripts/rules_for.py CLI (core rows always included, merged
and retired rows never emitted, retire_proposed rows still emitted, --max
respected, draft fallback warning) and reality_engine/scripts/
render_rulings.py (8,000-char cap, retired rows excluded). Model-free;
writes only under tmp_path (conftest points REALITY_DATA_ROOT at a scratch
dir, T-255).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DRAFT = ROOT / "docs/rulings/rules_draft.jsonl"
CURATED = ROOT / "docs/rulings/rules.jsonl"
GENERATED = ROOT / "docs/rulings/RULINGS_GENERATED.md"
PROPOSED_RETIREMENTS = ROOT / "docs/rulings/proposed_retirements.md"
NEEDS_SHIVAM = ROOT / "docs/rulings/NEEDS_SHIVAM.md"

REQUIRED_FIELDS = {
    "id", "rule", "verbatim", "why_incident", "date", "tags", "role", "scope",
    "boundary_proposal", "test_proposal", "enforced_by", "status", "source_ref",
}
ALLOWED_TAGS = {
    "merge", "store_build", "store_write", "worker_launch", "model_choice", "quota",
    "backtest", "blind_period", "docs", "tickets", "colab", "ocr", "fetch",
    "security", "machine", "git", "research_method",
}
ALLOWED_ROLES = {"ceo", "architect", "vp", "worker", "checker", "auditor", "all"}


def load_draft() -> list[dict]:
    return [json.loads(line) for line in DRAFT.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_curated() -> list[dict]:
    return [json.loads(line) for line in CURATED.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_cli(module: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


def make_row(row_id: str, rule: str, *, tags=("store_write",), role="all",
             status="live", core=False, enforced="none", **extra) -> dict:
    row = {
        "id": row_id, "core": core, "rule": rule, "verbatim": "",
        "why_incident": "test reason", "date": "2026-12-11", "tags": list(tags),
        "role": role, "scope": "test", "boundary_proposal": "", "test_proposal": "",
        "enforced_by": enforced, "status": status,
        "source_ref": ["tasks/RULINGS.md:1"],
    }
    row.update(extra)
    return row


def make_decision(row_id: str, decision: str = "keep", **overrides) -> dict:
    dec = {
        "id": row_id, "decision": decision, "rule": f"curated rule {row_id}",
        "why_incident": "test incident", "core": False, "tags": ["docs"],
        "role": "all", "boundary": "test boundary", "test_spec": "test spec",
        "enforced_by": "none", "confidence": "high",
    }
    dec.update(overrides)
    return dec


def write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def write_store(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "rules.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def section_ids(output: str, section: str) -> list[str]:
    lines = output.splitlines()
    start = lines.index(section)
    ids = []
    for line in lines[start + 1:]:
        if line.startswith("[R-"):
            ids.append(line[1:].split("]")[0])
        elif ids:
            break
    return ids


def test_draft_is_valid_jsonl_with_all_fields():
    rows = load_draft()
    assert rows, "rules_draft.jsonl is empty"
    ids = [r["id"] for r in rows]
    assert ids == [f"R-{i:04d}" for i in range(1, len(rows) + 1)]
    for row in rows:
        assert REQUIRED_FIELDS <= set(row), f"{row.get('id')} missing fields"
        assert isinstance(row["rule"], str) and row["rule"].strip()
        assert isinstance(row["tags"], list) and row["tags"]
        assert set(row["tags"]) <= ALLOWED_TAGS, f"{row['id']} bad tags {row['tags']}"
        assert row["role"] in ALLOWED_ROLES, f"{row['id']} bad role {row['role']}"
        assert row["status"] in ("live", "retired"), f"{row['id']} bad status"
        assert isinstance(row["source_ref"], list) and row["source_ref"]
    assert any(r["status"] == "live" for r in rows)
    assert any(r["status"] == "retired" for r in rows)
    gates = [r for r in rows if r["rule"].startswith("Gate for ruling")]
    assert len(gates) == 5
    for gate in gates:
        assert gate["enforced_by"] == "none"
        assert "tickets" in gate["tags"]


def test_every_source_ref_points_to_an_existing_file_line():
    for row in load_draft():
        for ref in row["source_ref"]:
            file_part, _, line_part = ref.rpartition(":")
            path = ROOT / file_part
            assert path.is_file(), f"{row['id']} source_ref file missing: {ref}"
            line_no = int(line_part)
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            assert 1 <= line_no <= line_count, f"{row['id']} source_ref out of range: {ref}"


def test_rules_for_always_includes_core_and_respects_max(tmp_path):
    rows = [
        make_row("R-0001", "core limit one", core=True),
        make_row("R-0002", "core limit two", core=True, tags=("docs",)),
        make_row("R-0003", "retired core must not appear", core=True, status="retired"),
        make_row("R-0004", "matched store write a"),
        make_row("R-0005", "matched store write b"),
        make_row("R-0006", "matched store write c", role="checker"),
        make_row("R-0007", "matched store write d"),
        make_row("R-0008", "unrelated docs row", tags=("docs",)),
    ]
    store = write_store(tmp_path, rows)
    proc = run_cli(
        "reality_engine.scripts.rules_for", "--task", "write rows to the store",
        "--tags", "store_write", "--store", str(store), "--max", "2",
    )
    assert proc.returncode == 0, proc.stderr
    assert "DRAFT rules" not in proc.stdout  # explicit store is never the draft fallback
    core_ids = section_ids(proc.stdout, "Core hard limits:")
    assert core_ids == ["R-0001", "R-0002"]  # retired core excluded, core always in
    matched_ids = section_ids(proc.stdout, "Matched rules:")
    assert len(matched_ids) == 2
    assert set(matched_ids) <= {"R-0004", "R-0005", "R-0006", "R-0007"}

    # Role filter applies to section 2 only; core rows still always appear.
    proc = run_cli(
        "reality_engine.scripts.rules_for", "--task", "write rows to the store",
        "--tags", "store_write", "--role", "worker",
        "--store", str(store), "--max", "10",
    )
    assert proc.returncode == 0, proc.stderr
    assert section_ids(proc.stdout, "Core hard limits:") == ["R-0001", "R-0002"]
    assert "R-0006" not in section_ids(proc.stdout, "Matched rules:")


def test_rules_for_draft_fallback_warning():
    if CURATED.exists():
        pytest.skip("curated rules.jsonl exists; draft fallback no longer applies")
    proc = run_cli("reality_engine.scripts.rules_for", "--task", "write a store", "--max", "1")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines()[0] == "DRAFT rules (not yet curated)"
    assert "Core hard limits:" in proc.stdout


def test_render_within_limit_and_excludes_retired(tmp_path):
    out = tmp_path / "view.md"
    proc = run_cli(
        "reality_engine.scripts.render_rulings", "--store", str(DRAFT), "--out", str(out),
    )
    assert proc.returncode == 0, proc.stderr
    text = out.read_text(encoding="utf-8")
    assert len(text) <= 8000
    assert "full rows: docs/rulings/rules.jsonl" in text
    retired = next(r for r in load_draft() if r["status"] == "retired")
    assert retired["rule"] not in text

    rows = [
        make_row("R-0001", "live rule alpha"),
        make_row("R-0002", "retired rule beta", status="retired"),
    ]
    proc = run_cli(
        "reality_engine.scripts.render_rulings", "--store", str(write_store(tmp_path, rows)),
    )
    assert proc.returncode == 0, proc.stderr
    assert "live rule alpha" in proc.stdout
    assert "retired rule beta" not in proc.stdout
    assert len(proc.stdout) <= 8000


def test_curated_store_has_128_rows_and_core_rows_are_live():
    rows = load_curated()
    assert len(rows) == 128
    assert [r["id"] for r in rows] == [f"R-{i:04d}" for i in range(1, 129)]
    assert {r["status"] for r in rows} <= {"live", "merged", "retired", "deferred"}
    core_rows = [r for r in rows if r.get("core") is True]
    assert core_rows and all(r["status"] == "live" for r in core_rows)
    for row in rows:
        assert row["curated_by"] == "gemini-4-neon-xhigh 2026-12-11", row["id"]
        assert row["decision"], row["id"]
        for field in ("boundary", "test_spec", "confidence", "also_from"):
            assert field in row, f"{row['id']} missing curated field {field}"
        assert row["boundary_proposal"] == row["boundary"], row["id"]
        assert row["test_proposal"] == row["test_spec"], row["id"]
        assert set(row["tags"]) <= ALLOWED_TAGS, f"{row['id']} bad tags {row['tags']}"
        assert row["role"] in ALLOWED_ROLES, f"{row['id']} bad role {row['role']}"


def test_curated_no_live_draft_row_became_retired():
    draft_by_id = {r["id"]: r for r in load_draft()}
    for row in load_curated():
        # Pass 3 (11 Dec): Shivam's own answers may retire a rule; nothing else may.
        if draft_by_id[row["id"]]["status"] == "live" and row.get("pass3", {}).get("decision") != "retire":
            assert row["status"] != "retired", f"{row['id']} was live in the draft, now retired"
        if row.get("retire_proposed"):
            assert row["status"] == "live", f"{row['id']} retire_proposed but not live"


def test_curated_merges_point_at_existing_targets_with_also_from():
    rows = load_curated()
    by_id = {r["id"]: r for r in rows}
    draft_by_id = {r["id"]: r for r in load_draft()}
    merged = [r for r in rows if r["status"] == "merged"]
    assert merged, "expected merged rows in the curated store"
    for row in merged:
        target_id = row["merged_into"]
        assert target_id in by_id, f"{row['id']} merges into missing {target_id}"
        assert row["decision"] == f"merge_into:{target_id}"
        for ref in draft_by_id[row["id"]]["source_ref"]:
            assert ref in by_id[target_id]["also_from"], f"{row['id']} ref {ref} missing in also_from"


def test_rules_for_excludes_merged_and_retired_but_emits_retire_proposed(tmp_path):
    rows = [
        make_row("R-0001", "live core limit", core=True),
        make_row("R-0002", "live matched row"),
        make_row("R-0003", "merged core must not appear", core=True, status="merged",
                 merged_into="R-0002"),
        make_row("R-0004", "merged row must not appear", status="merged", merged_into="R-0002"),
        make_row("R-0005", "retired row must not appear", status="retired"),
        make_row("R-0006", "retire proposed still emitted", retire_proposed=True),
    ]
    store = write_store(tmp_path, rows)
    proc = run_cli(
        "reality_engine.scripts.rules_for", "--task", "write rows to the store",
        "--tags", "store_write", "--store", str(store), "--max", "10",
    )
    assert proc.returncode == 0, proc.stderr
    assert section_ids(proc.stdout, "Core hard limits:") == ["R-0001"]
    matched_ids = section_ids(proc.stdout, "Matched rules:")
    assert "R-0006" in matched_ids  # retire_proposed rows stay live and emitted
    for hidden in ("R-0003", "R-0004", "R-0005"):
        assert f"[{hidden}]" not in proc.stdout


def test_rules_for_curated_default_excludes_merged_and_includes_retire_proposed():
    merged_ids = [r["id"] for r in load_curated() if r["status"] == "merged"]
    proc = run_cli(
        "reality_engine.scripts.rules_for", "--task", "start an Ember worker to rebuild a store",
        "--tags", "store_build,worker_launch", "--role", "worker", "--max", "50",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines()[0] == "Rules:"  # curated store, not the draft fallback
    for row_id in merged_ids:
        assert f"[{row_id}]" not in proc.stdout
    # R-0031 is retire_proposed, live, and tagged quota: still emitted.
    proc = run_cli(
        "reality_engine.scripts.rules_for", "--task", "quota handover",
        "--tags", "quota", "--max", "50",
    )
    assert proc.returncode == 0, proc.stderr
    assert "[R-0031]" in proc.stdout


def test_generated_view_within_8000_chars(tmp_path):
    text = GENERATED.read_text(encoding="utf-8")
    assert len(text) <= 8000
    assert "full rows: docs/rulings/rules.jsonl" in text
    out = tmp_path / "regenerated.md"
    proc = run_cli(
        "reality_engine.scripts.render_rulings", "--store", str(CURATED), "--out", str(out),
    )
    assert proc.returncode == 0, proc.stderr
    assert out.read_text(encoding="utf-8") == text


def test_proposed_retirements_and_needs_shivam_files_match_store():
    rows = load_curated()
    proposed_ids = sorted(r["id"] for r in rows if r.get("retire_proposed"))
    table_ids = re.findall(
        r"^\| (R-\d{4}) \|", PROPOSED_RETIREMENTS.read_text(encoding="utf-8"), flags=re.MULTILINE
    )
    assert table_ids == proposed_ids
    for line in PROPOSED_RETIREMENTS.read_text(encoding="utf-8").splitlines():
        if re.match(r"^\| R-\d{4} \|", line):
            assert line.endswith("|  |"), f"Shivam column must be empty: {line[:80]}"

    needs_ids = sorted(r["id"] for r in rows if "NEEDS_SHIVAM" in (r.get("why_incident") or ""))
    found = re.findall(
        r"^\d+\. \*\*\[(R-\d{4})\]\*\*", NEEDS_SHIVAM.read_text(encoding="utf-8"), flags=re.MULTILINE
    )
    assert found == needs_ids


def test_build_rules_store_synthetic_rebuild(tmp_path):
    draft_rows = [
        make_row("R-0001", "draft target", verbatim="target words",
                 source_ref=["tasks/RULINGS.md:1"]),
        make_row("R-0002", "draft merged", verbatim="merged words",
                 source_ref=["tasks/TASKS.md:2"]),
        make_row("R-0003", "draft proposed", source_ref=["tasks/RULINGS.md:3"]),
    ]
    batch1 = [
        make_decision("R-0001", "keep", core=True),
        make_decision("R-0002", "merge_into:R-0001"),
    ]
    batch2 = [
        make_decision("R-0003", "propose_retire",
                      why_incident="NEEDS_SHIVAM: confirm retiring R-0003?"),
    ]
    draft_path = write_jsonl(tmp_path / "draft.jsonl", draft_rows)
    batch1_path = write_jsonl(tmp_path / "batch1_out.jsonl", batch1)
    batch2_path = write_jsonl(tmp_path / "batch2_out.jsonl", batch2)
    notes1 = tmp_path / "batch1_notes.md"
    notes2 = tmp_path / "batch2_notes.md"
    notes1.write_text("# Batch 1 notes\n", encoding="utf-8")
    notes2.write_text("# Batch 2 notes\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    proc = run_cli(
        "reality_engine.scripts.build_rules_store",
        "--draft", str(draft_path), "--batch1", str(batch1_path), "--batch2", str(batch2_path),
        "--notes1", str(notes1), "--notes2", str(notes2), "--out-dir", str(out_dir),
    )
    assert proc.returncode == 0, proc.stderr
    built = [json.loads(line) for line in (out_dir / "rules.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(built) == 3
    by_id = {r["id"]: r for r in built}
    assert by_id["R-0001"]["status"] == "live" and by_id["R-0001"]["core"] is True
    assert "tasks/TASKS.md:2" in by_id["R-0001"]["also_from"]
    assert "merged words" in by_id["R-0001"]["also_from"]
    assert by_id["R-0002"]["status"] == "merged" and by_id["R-0002"]["merged_into"] == "R-0001"
    assert by_id["R-0003"]["status"] == "live" and by_id["R-0003"]["retire_proposed"] is True
    assert len((out_dir / "RULINGS_GENERATED.md").read_text(encoding="utf-8")) <= 8000
    assert "[R-0003]" in (out_dir / "NEEDS_SHIVAM.md").read_text(encoding="utf-8")
    assert "Batch 2 notes" in (out_dir / "curation_2026-12-11_notes.md").read_text(encoding="utf-8")

    # A draft id missing from both batches fails loudly and writes nothing.
    bad_out = tmp_path / "bad_out"
    empty_batch = write_jsonl(tmp_path / "empty.jsonl", [])
    proc = run_cli(
        "reality_engine.scripts.build_rules_store",
        "--draft", str(draft_path), "--batch1", str(batch1_path), "--batch2", str(empty_batch),
        "--notes1", str(notes1), "--notes2", str(notes2), "--out-dir", str(bad_out),
    )
    assert proc.returncode != 0
    assert "missing from both" in proc.stderr
    assert not (bad_out / "rules.jsonl").exists()


def test_build_rows_fails_on_duplicate_and_bad_merge_target():
    from reality_engine.scripts.build_rules_store import BuildError, build_rows

    draft_rows = [make_row("R-0001", "only row"), make_row("R-0002", "second row")]
    with pytest.raises(BuildError, match="both batches"):
        build_rows(draft_rows, [[make_decision("R-0001")],
                                [make_decision("R-0001"), make_decision("R-0002")]])
    with pytest.raises(BuildError, match="does not exist"):
        build_rows(draft_rows, [[make_decision("R-0001", "merge_into:R-9999"),
                                 make_decision("R-0002")], []])
