"""T-321 standing-rules store tests.

Covers docs/rulings/rules_draft.jsonl (shape, source refs), the
reality_engine/scripts/rules_for.py CLI (core rows always included, --max
respected, draft fallback warning) and reality_engine/scripts/render_rulings.py
(8,000-char cap, retired rows excluded). Model-free; writes only under
tmp_path (conftest points REALITY_DATA_ROOT at a scratch dir, T-255).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DRAFT = ROOT / "docs/rulings/rules_draft.jsonl"
CURATED = ROOT / "docs/rulings/rules.jsonl"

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


def run_cli(module: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


def make_row(row_id: str, rule: str, *, tags=("store_write",), role="all",
             status="live", core=False, enforced="none") -> dict:
    return {
        "id": row_id, "core": core, "rule": rule, "verbatim": "",
        "why_incident": "test reason", "date": "2026-12-11", "tags": list(tags),
        "role": role, "scope": "test", "boundary_proposal": "", "test_proposal": "",
        "enforced_by": enforced, "status": status,
        "source_ref": ["tasks/RULINGS.md:1"],
    }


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
