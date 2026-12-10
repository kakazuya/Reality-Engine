"""T-318 foreman dispatch queue tests (reality_engine/scripts/foreman_dispatch.py).

Model-free CLI tests: every command runs as a subprocess against a tmp_path
dispatch root ($FOREMAN_ROOT) with a fake rules store ($FOREMAN_RULES_STORE),
so no test touches D:/RealityEngine or the real rules draft. Writes only
under tmp_path (conftest points REALITY_DATA_ROOT at a scratch dir, T-255).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE = "reality_engine.scripts.foreman_dispatch"


def run_cli(dispatch_root: Path, store: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["FOREMAN_ROOT"] = str(dispatch_root)
    env["FOREMAN_RULES_STORE"] = str(store)
    return subprocess.run(
        [sys.executable, "-m", MODULE, *args],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


def make_row(row_id: str, rule: str, *, tags=("store_write",), role="all",
             status="live", core=False) -> dict:
    return {
        "id": row_id, "core": core, "rule": rule, "verbatim": "",
        "why_incident": "test reason", "date": "2026-12-11", "tags": list(tags),
        "role": role, "scope": "test", "boundary_proposal": "", "test_proposal": "",
        "enforced_by": "none", "status": status,
        "source_ref": ["tasks/RULINGS.md:1"],
    }


def write_store(tmp_path: Path) -> Path:
    rows = [
        make_row("R-0001", "core hard limit", core=True),
        make_row("R-0002", "matched store write rule"),
        make_row("R-0003", "checker-only docs rule", tags=("docs",), role="checker"),
    ]
    path = tmp_path / "rules.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def write_brief(tmp_path: Path, text: str = "write rows to the store") -> Path:
    path = tmp_path / "brief.txt"
    path.write_text(text, encoding="utf-8")
    return path


def enqueue(dispatch_root: Path, store: Path, brief: Path, dispatch_id: str, *extra: str):
    return run_cli(
        dispatch_root, store, "enqueue", "--id", dispatch_id,
        "--title", f"title {dispatch_id}", "--brief-file", str(brief),
        "--tags", "store_write", "--role", "worker", *extra,
    )


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_enqueue_includes_rules_block_and_fields(tmp_path):
    root = tmp_path / "dispatch"
    store = write_store(tmp_path)
    brief = write_brief(tmp_path)
    proc = enqueue(root, store, brief, "d1")
    assert proc.returncode == 0, proc.stderr
    summary = json.loads(proc.stdout)
    assert summary["id"] == "d1" and summary["depth"] == 1 and summary["attempt"] == 1

    data = read_json(root / "queue" / "d1.json")
    assert data["title"] == "title d1"
    assert data["target"] == {
        "providerInstanceId": "muse", "model": "muse-ember-1.1",
        "options": {"effort": "max"},
    }
    assert data["isolation"] == "worktree"
    assert data["role"] == "worker"
    assert data["depth"] == 1 and data["attempt"] == 1 and data["max_attempts"] == 2
    assert data["parent"] is None
    assert data["created_utc"].endswith("Z")
    assert data["rules_ids"] == ["R-0001", "R-0002"]
    assert "write rows to the store" in data["task"]
    assert "\n\nRules:\n" in data["task"]
    assert "[R-0001] core hard limit" in data["task"]
    assert "[R-0002] matched store write rule" in data["task"]
    assert "R-0003" not in data["rules_ids"]
    assert "Dispatch id: d1" in data["task"]


def test_depth_three_refused(tmp_path):
    root = tmp_path / "dispatch"
    store = write_store(tmp_path)
    brief = write_brief(tmp_path)
    assert enqueue(root, store, brief, "p1").returncode == 0
    assert enqueue(root, store, brief, "c1", "--parent", "p1").returncode == 0
    assert read_json(root / "queue" / "c1.json")["depth"] == 2

    proc = enqueue(root, store, brief, "g1", "--parent", "c1")
    assert proc.returncode == 2, proc.stdout
    assert "depth 3" in proc.stderr
    assert not (root / "queue" / "g1.json").exists()

    proc = enqueue(root, store, brief, "x1", "--parent", "no-such-parent")
    assert proc.returncode == 2
    assert "parent" in proc.stderr


def test_attempt_cap_refused(tmp_path):
    root = tmp_path / "dispatch"
    store = write_store(tmp_path)
    brief = write_brief(tmp_path)
    proc = enqueue(root, store, brief, "a1", "--max-attempts", "3")
    assert proc.returncode == 2 and "hard cap" in proc.stderr
    proc = enqueue(root, store, brief, "a2", "--attempt", "3", "--max-attempts", "2")
    assert proc.returncode == 2 and "attempt" in proc.stderr.lower()
    proc = enqueue(root, store, brief, "a3", "--attempt", "2", "--max-attempts", "1")
    assert proc.returncode == 2
    proc = enqueue(root, store, brief, "a4", "--attempt", "2", "--max-attempts", "2")
    assert proc.returncode == 0, proc.stderr
    assert read_json(root / "queue" / "a4.json")["attempt"] == 2


def test_zen_refused(tmp_path):
    root = tmp_path / "dispatch"
    store = write_store(tmp_path)
    brief = write_brief(tmp_path)
    proc = enqueue(root, store, brief, "z1", "--model", "opencode/some-zen-model")
    assert proc.returncode == 2, proc.stdout
    assert "OpenCode Zen" in proc.stderr
    assert not (root / "queue" / "z1.json").exists()

    proc = enqueue(root, store, brief, "z2", "--provider", "opencode/zen")
    assert proc.returncode == 2 and "OpenCode Zen" in proc.stderr

    # opencode-go/ is a different lane and stays allowed.
    proc = enqueue(root, store, brief, "g1", "--model", "opencode-go/deepseek-v4")
    assert proc.returncode == 0, proc.stderr


def test_empty_brief_and_duplicate_refused(tmp_path):
    root = tmp_path / "dispatch"
    store = write_store(tmp_path)
    empty = write_brief(tmp_path, "   \n\t  ")
    proc = enqueue(root, store, empty, "e1")
    assert proc.returncode == 2 and "empty brief" in proc.stderr

    brief = write_brief(tmp_path)
    proc = enqueue(root, store, brief, "e2", "--brief-file", str(tmp_path / "missing.txt"))
    assert proc.returncode == 2

    assert enqueue(root, store, brief, "dup").returncode == 0
    proc = enqueue(root, store, brief, "dup")
    assert proc.returncode == 2 and "already exists" in proc.stderr


def test_next_is_fifo_and_empty(tmp_path):
    root = tmp_path / "dispatch"
    store = write_store(tmp_path)
    brief = write_brief(tmp_path)
    proc = run_cli(root, store, "next")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"empty": True}

    assert enqueue(root, store, brief, "first").returncode == 0
    assert enqueue(root, store, brief, "second").returncode == 0
    proc = run_cli(root, store, "next")
    view = json.loads(proc.stdout)
    assert set(view) == {"id", "title", "task", "target", "isolation", "role"}
    assert view["id"] == "first"
    assert view["title"] == "title first"

    proc = run_cli(root, store, "mark-sent", "--id", "first", "--task-id", "task-1")
    assert proc.returncode == 0, proc.stderr
    proc = run_cli(root, store, "next")
    assert json.loads(proc.stdout)["id"] == "second"


def test_mark_moves_files(tmp_path):
    root = tmp_path / "dispatch"
    store = write_store(tmp_path)
    brief = write_brief(tmp_path)
    assert enqueue(root, store, brief, "m1").returncode == 0

    proc = run_cli(root, store, "mark-sent", "--id", "m1", "--task-id", "task-9")
    assert proc.returncode == 0, proc.stderr
    assert not (root / "queue" / "m1.json").exists()
    sent = read_json(root / "sent" / "m1.json")
    assert sent["task_id"] == "task-9" and sent["sent_utc"].endswith("Z")

    proc = run_cli(root, store, "mark-sent", "--id", "m1", "--task-id", "task-10")
    assert proc.returncode == 2 and "already" in proc.stderr

    proc = run_cli(root, store, "mark-done", "--id", "m1",
                   "--verdict", "MATCH", "--note", "looks right")
    assert proc.returncode == 0, proc.stderr
    assert not (root / "sent" / "m1.json").exists()
    done = read_json(root / "done" / "m1.json")
    assert done["verdict"] == "MATCH" and done["note"] == "looks right"
    assert done["done_utc"].endswith("Z")

    proc = run_cli(root, store, "mark-done", "--id", "m1", "--verdict", "PASS")
    assert proc.returncode == 2 and "terminal" in proc.stderr
    proc = run_cli(root, store, "mark-done", "--id", "ghost", "--verdict", "PASS")
    assert proc.returncode == 2 and "not found" in proc.stderr


def test_second_failure_writes_tripwire_alert(tmp_path):
    root = tmp_path / "dispatch"
    store = write_store(tmp_path)
    brief = write_brief(tmp_path)
    alerts = tmp_path / "watch" / "alerts.jsonl"
    assert enqueue(root, store, brief, "f1").returncode == 0
    assert run_cli(root, store, "mark-sent", "--id", "f1",
                   "--task-id", "t1").returncode == 0

    proc = run_cli(root, store, "mark-failed", "--id", "f1", "--reason", "boom one")
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["action"] == "requeued" and out["attempt"] == 2
    assert (root / "queue" / "f1.json").exists()
    assert not (root / "sent" / "f1.json").exists()
    retry = read_json(root / "queue" / "f1.json")
    assert retry["attempt"] == 2 and "task_id" not in retry
    assert retry["failures"][0]["reason"] == "boom one"
    assert not alerts.exists()  # first failure retries; no tripwire yet

    assert run_cli(root, store, "mark-sent", "--id", "f1",
                   "--task-id", "t2").returncode == 0
    proc = run_cli(root, store, "mark-failed", "--id", "f1", "--reason", "boom two")
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["action"] == "failed"
    assert (root / "failed" / "f1.json").exists()
    assert not (root / "queue" / "f1.json").exists()

    rows = [json.loads(line) for line in alerts.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["kind"] == "tripwire"
    assert rows[0]["id"] == "f1"
    assert rows[0]["attempt"] == 2 and rows[0]["max_attempts"] == 2
    assert rows[0]["reason"] == "boom two"

    proc = run_cli(root, store, "mark-failed", "--id", "f1", "--reason", "boom three")
    assert proc.returncode == 2 and "terminal" in proc.stderr
    rows = [line for line in alerts.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1  # terminal failure never alerts twice


def test_relay_prompt_is_fixed_text(tmp_path):
    root = tmp_path / "dispatch"
    store = write_store(tmp_path)
    proc = run_cli(root, store, "relay-prompt")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "Run `python -m reality_engine.scripts.foreman_dispatch next`. "
        "If empty, reply EMPTY and stop. "
        "Otherwise call delegate_task with exactly title, task, target, "
        "isolation, role from that JSON (change nothing), then run "
        "`python -m reality_engine.scripts.foreman_dispatch mark-sent "
        "--id <id> --task-id <returned taskId>`, reply the id, and stop. "
        "Never write briefs, never retry, never choose models."
    )
