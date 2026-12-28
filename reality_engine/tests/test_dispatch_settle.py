"""Completion checks without a model: dispatch.py freeze CARD and settle CARD."""

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from reality_engine.scripts import dispatch as d

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "dispatch.py"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def commit(repo, message="fixture"):
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=test", "-c", "user.email=test@example.org",
        "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def make_repo(tmp_path, files=None, name="repo"):
    path = tmp_path / name
    path.mkdir(parents=True)
    git(path, "init", "-q")
    if files is None:
        files = {
            "test_sample.py": "def test_one():\n    assert True\n\n"
                              "def test_two():\n    assert True\n"
        }
    for rel, text in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return path, commit(path)


@pytest.fixture()
def repo(tmp_path):
    path, _ = make_repo(tmp_path)
    return path


def write_file(repo, name, text):
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def commit_receipt(repo, sha):
    return {"repo": str(repo), "commit": sha}


def card(repo, **extra):
    row = {
        "id": "c1",
        "status": "assigned",
        "tier": 2,
        "damage": "medium",
        "repository": str(repo),
        "accept_test_files": ["test_sample.py"],
        "runner": "pytest",
        "attempt": 1,
        "revision": 1,
    }
    row.update(extra)
    return row


def root_for(tmp_path, cards, goals=None, name="command"):
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "cards.json").write_text(
        json.dumps({"version": 1, "cards": cards}), encoding="utf-8"
    )
    if goals is not None:
        (root / "jobs.goals.json").write_text(json.dumps(goals), encoding="utf-8")
    return root


def update_card(root, cid, **changes):
    path = root / "cards.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    for row in payload["cards"]:
        if row.get("id") == cid:
            for key, value in changes.items():
                if value is None:
                    row.pop(key, None)
                else:
                    row[key] = value
    path.write_text(json.dumps(payload), encoding="utf-8")


def freeze(root, cid="c1"):
    return d.freeze_card(cid, root=root, live_state=True)


def settle(root, cid="c1", timeout=None):
    return d.settle_card(cid, root=root, timeout=timeout, live_state=True)


def cli(root, *args):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), *args, "--root", str(root),
         "--live-state"],
        capture_output=True, text=True, timeout=90,
    )


def test_freeze_and_pytest_is_advisory_with_evidence(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(repo)])
    out = cli(root, "freeze", "c1")
    assert out.returncode == 0, out.stderr
    frozen = json.loads(out.stdout)
    assert frozen["status"] == "frozen" and frozen["tier"] == 2
    assert frozen["damage"] == "medium" and len(frozen["hash"]) == 64
    assert frozen["accept_test_files"] == ["test_sample.py"]
    assert json.loads((root / "jobs.goals.json").read_text()) == {"c1": [2, "medium"]}
    assert (root / "jobs.freezes.json").is_file()
    # Receipt and status arrive after freeze; they are the claim, not frozen fields.
    update_card(root, "c1", receipt=commit_receipt(repo, sha))
    out = cli(root, "settle", "c1")
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    assert result["status"] == "needs_review"
    assert result["tests_passed"] == 2
    assert result["skipped"] == 0 and result["skipped_tests"] == []
    assert "advisory" in result["reason"] and "clean export" in result["reason"]
    assert result["commit"] == sha
    assert result["hashes"] == frozen["test_hashes"]


def test_freeze_refuses_bad_inputs_and_unknown_card(tmp_path, repo):
    root = root_for(tmp_path, [card(repo)])
    with pytest.raises(ValueError, match="card not found"):
        freeze(root, "missing")
    out = cli(root, "freeze", "missing")
    assert out.returncode == 1 and json.loads(out.stdout)["status"] == "error"

    bad_cards = [
        card(repo, repository=None),
        card(repo, repository="repo"),
        card(repo, repository=str(tmp_path / "not-a-repo")),
        card(repo, accept_test_files=["missing.py"]),
        card(repo, accept_test_files=["../escape.py"]),
        card(repo, accept_test_files=[str(repo / "test_sample.py")]),
        card(repo, tier=True),
        card(repo, tier="4"),
        card(repo, tier=4.0),
        card(repo, tier=6),
        card(repo, damage="critical"),
        card(repo, allowed_skips=-1),
        card(repo, allowed_skips=True),
        card(repo, runner="", accept_test_files=[]),
    ]
    (tmp_path / "not-a-repo").mkdir()
    for bad in bad_cards:
        root_for(tmp_path, [bad], name="command")
        with pytest.raises(ValueError):
            freeze(root)
        assert not (root / "jobs.freezes.json").exists()
    cancelled = root_for(tmp_path, [card(repo, status="cancelled")], name="command")
    with pytest.raises(ValueError, match="cancelled"):
        freeze(cancelled)
    unknown = root_for(tmp_path, [card(repo, start_unknown=True)], name="command")
    with pytest.raises(ValueError, match="start unknown"):
        freeze(unknown)
    missing = root_for(tmp_path, [card(repo, accept_test_files=None, runner=None)],
                       name="command")
    with pytest.raises(ValueError, match="runner missing"):
        freeze(missing)


@pytest.mark.parametrize("status", ["ready", "waiting", "cancelled", "CANCELLED", None])
def test_settle_refuses_unstarted_cancelled_or_unfrozen_card(tmp_path, repo, status):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(repo, receipt=commit_receipt(repo, sha))])
    never = settle(root)
    assert never["status"] == "needs_command" and "not frozen" in never["reason"]
    freeze(root)
    update_card(root, "c1", status=status)
    result = settle(root)
    assert result["status"] == "needs_command"
    assert "not started" in result["reason"] or "cancelled" in result["reason"]


def test_settle_refuses_start_unknown_and_cancelled_ledger_job(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(repo, receipt=commit_receipt(repo, sha))])
    freeze(root)
    update_card(root, "c1", start_unknown=True)
    assert settle(root)["status"] == "needs_command"
    update_card(root, "c1", start_unknown=None)
    (root / "jobs.json").write_text(
        json.dumps({"version": 1, "jobs": {"c1": "cancelled"}}), encoding="utf-8"
    )
    result = settle(root)
    assert result["status"] == "needs_command" and "cancelled" in result["reason"]


def test_card_mutations_after_freeze_are_needs_command(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    mutations = [
        {"tier": 1, "damage": "low"},
        {"damage": "high"},
        {"accept_test_files": ["test_other.py"]},
        {"runner": "echo 5 passed"},
        {"accept_command": "echo 5 passed"},
        {"parent": "q"},
        {"ledger_job": "other"},
        {"allowed_skips": 5},
        {"revision": 2},
        {"attempt": 2},
        {"repository": str(tmp_path / "gone")},
        {"repository": None},
        {"status": "ready"},
    ]
    for index, change in enumerate(mutations):
        root = root_for(
            tmp_path,
            [card(repo, receipt=commit_receipt(repo, sha))],
            name=f"command-{index}",
        )
        freeze(root)
        update_card(root, "c1", **change)
        result = settle(root)
        assert result["status"] == "needs_command", (change, result)
    root = root_for(tmp_path, [card(repo, receipt=commit_receipt(repo, sha))],
                    name="deleted-card")
    freeze(root)
    (root / "cards.json").write_text(
        json.dumps({"version": 1, "cards": []}), encoding="utf-8"
    )
    assert settle(root)["status"] == "needs_command"


def test_goal_book_grade_beats_lower_card_at_freeze(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(
        tmp_path,
        [card(repo, tier=1, damage="low", receipt=commit_receipt(repo, sha))],
        goals={"c1": [5, "high"]},
    )
    with pytest.raises(ValueError, match="goal changed"):
        freeze(root)
    assert not (root / "jobs.freezes.json").exists()
    update_card(root, "c1", tier=5, damage="high")
    freeze(root)
    result = settle(root)
    assert result["status"] == "needs_review" and "tier 5" in result["reason"]


def test_freeze_idempotent_and_damaged_record_needs_command(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(repo, receipt=commit_receipt(repo, sha))])
    first = freeze(root)
    assert freeze(root) == first
    update_card(root, "c1", tier=1, damage="low")
    with pytest.raises(ValueError, match="already frozen differently|goal changed"):
        freeze(root)
    book_path = root / "jobs.freezes.json"
    book = json.loads(book_path.read_text(encoding="utf-8"))
    book["freezes"]["c1"]["tier"] = 1
    book_path.write_text(json.dumps(book), encoding="utf-8")
    damaged = settle(root)
    assert damaged["status"] == "needs_command" and "damaged" in damaged["reason"]
    book_path.write_text("{bad json", encoding="utf-8")
    assert settle(root)["status"] == "needs_command"
    book_path.unlink()
    missing = settle(root)
    assert missing["status"] == "needs_command" and "not frozen" in missing["reason"]


@pytest.mark.parametrize(
    "tier,damage,status",
    [
        (4, "low", "needs_review"),
        (5, "medium", "needs_review"),
        (2, "high", "needs_review"),
        (4, "high", "needs_review"),
        (3, "high", "needs_review"),
        (3, "medium", "needs_review"),
    ],
)
def test_high_risk_never_accepted_low(tmp_path, repo, tier, damage, status):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(
        tmp_path,
        [card(repo, tier=tier, damage=damage, receipt=commit_receipt(repo, sha))],
    )
    freeze(root)
    result = settle(root)
    assert result["status"] == status
    assert result["tests_passed"] == 2 and result["commit"] == sha
    if tier >= 4 or damage == "high":
        assert "tier" in result["reason"] or "damage" in result["reason"], result
    else:
        assert "advisory" in result["reason"]


def test_receipt_commit_runs_clean_export_not_worktree_or_head(tmp_path):
    repo, sha_a = make_repo(
        tmp_path,
        {
            "mod.py": "VALUE = True\n",
            "test_mod.py": "import mod\n\ndef test_check():\n    assert mod.VALUE\n",
        },
        name="repo",
    )
    root = root_for(
        tmp_path,
        [card(repo, accept_test_files=["test_mod.py"],
              receipt=commit_receipt(repo, sha_a))],
    )
    freeze(root)
    # Dirty worktree would fail, but receipt commit A is exported and passes.
    write_file(repo, "mod.py", "VALUE = False\n")
    assert settle(root)["status"] == "needs_review"
    # Commit B fails; even a dirty worktree fixed to pass cannot rescue B.
    sha_b = commit(repo, "break")
    update_card(root, "c1", receipt=commit_receipt(repo, sha_b))
    assert settle(root)["status"] == "needs_command"
    write_file(repo, "mod.py", "VALUE = True\n")
    failed_b = settle(root)
    assert failed_b["status"] == "needs_command" and "failed" in failed_b["reason"]
    # HEAD moved to B and worktree dirty, but receipt A still exports A and passes.
    update_card(root, "c1", receipt=commit_receipt(repo, sha_a))
    assert settle(root)["status"] == "needs_review"


def test_receipt_repository_and_commit_errors_are_needs_command(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    other, other_sha = make_repo(tmp_path, name="other")
    root = root_for(tmp_path, [card(repo, receipt=commit_receipt(repo, sha))])
    freeze(root)
    for receipt in [
        {"repo": str(tmp_path / "missing"), "commit": sha},
        {"repo": str(tmp_path / "not-a-repo"), "commit": sha},
        {"repo": "repo", "commit": sha},
        {"repo": "", "commit": sha},
        {"repo": str(other), "commit": other_sha},
        {"repo": str(repo), "commit": sha[:7]},
        {"repo": str(repo), "commit": "0" * 40},
        {"repo": str(repo), "commit": "z" * 40},
        {"repo": str(repo)},
    ]:
        update_card(root, "c1", receipt=receipt)
        result = settle(root)
        assert result["status"] == "needs_command", (receipt, result)
    (tmp_path / "not-a-repo").mkdir(exist_ok=True)
    # Missing or non-git receipt repo never raises a traceback.
    update_card(root, "c1", receipt={"repo": str(tmp_path / "gone"), "commit": sha})
    assert settle(root)["status"] == "needs_command"
    # Top-level commit works against the frozen repository.
    update_card(root, "c1", receipt=None, commit=sha)
    assert settle(root)["status"] == "needs_review"
    # Frozen repository deleted after freeze is needs_command, not a crash.
    root2 = root_for(
        tmp_path,
        [card(repo, receipt=commit_receipt(repo, sha))],
        name="command-2",
    )
    freeze(root2)
    moved = tmp_path / "repo-moved"
    repo.rename(moved)
    try:
        assert settle(root2)["status"] == "needs_command"
    finally:
        moved.rename(repo)


def test_file_receipt_needs_review_at_best(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    evidence = tmp_path / "evidence.txt"
    evidence.write_text("proof", encoding="utf-8")
    digest = hashlib.sha256(b"proof").hexdigest()
    root = root_for(tmp_path, [card(repo)])
    freeze(root)
    update_card(root, "c1", receipt={"path": str(evidence), "sha256": digest})
    result = settle(root)
    assert result["status"] == "needs_review" and "file-only" in result["reason"]
    for receipt in [
        {"path": str(evidence), "sha256": "0" * 64},
        {"path": str(tmp_path / "missing"), "sha256": digest},
        {"path": str(evidence)},
        {"sha256": digest},
        {"path": str(evidence.parent), "sha256": digest},
    ]:
        update_card(root, "c1", receipt=receipt)
        assert settle(root)["status"] == "needs_command", receipt


def test_frozen_test_files_changed_or_removed_needs_review(tmp_path):
    repo, sha_a = make_repo(tmp_path)
    root = root_for(
        tmp_path,
        [card(repo, receipt=commit_receipt(repo, sha_a))],
        name="command",
    )
    freeze(root)
    # Dirty working-tree edit after freeze does not affect the receipt commit export.
    write_file(repo, "test_sample.py", "def test_changed():\n    assert True\n")
    assert settle(root)["status"] == "needs_review"
    sha_b = commit(repo, "change tests")
    update_card(root, "c1", receipt=commit_receipt(repo, sha_b))
    changed = settle(root)
    assert changed["status"] == "needs_review"
    assert "test_sample.py" in changed["reason"]
    assert "diff names" in changed["reason"]
    (repo / "test_sample.py").unlink()
    sha_c = commit(repo, "remove tests")
    update_card(root, "c1", receipt=commit_receipt(repo, sha_c))
    removed = settle(root)
    assert removed["status"] == "needs_review"
    assert "test_sample.py" in removed["reason"]


def setup_pytest_case(tmp_path, name, source, **card_extra):
    repo, sha = make_repo(tmp_path, {"test_case.py": source}, name=f"repo-{name}")
    root = root_for(
        tmp_path,
        [card(
            repo,
            accept_test_files=["test_case.py"],
            receipt=commit_receipt(repo, sha),
            **card_extra,
        )],
        name=f"command-{name}",
    )
    freeze(root)
    return settle(root)


def test_pytest_failure_error_skip_and_zero_tests(tmp_path):
    failed = setup_pytest_case(
        tmp_path, "fail", "def test_fail():\n    assert False\n"
    )
    assert failed["status"] == "needs_command" and "failed" in failed["reason"]
    assert failed["tests_failed"] == 1 and failed["tests_passed"] == 0

    errored = setup_pytest_case(
        tmp_path,
        "error",
        "import pytest\n\n@pytest.fixture\ndef bad():\n    raise RuntimeError('boom')\n\n"
        "def test_err(bad):\n    pass\n",
    )
    assert errored["status"] == "needs_command" and "errors" in errored["reason"]

    skipped_only = setup_pytest_case(
        tmp_path,
        "skipped",
        "import pytest\n\n@pytest.mark.skip(reason='later')\n"
        "def test_skip():\n    pass\n",
    )
    assert skipped_only["status"] == "needs_command"
    assert "no passing tests" in skipped_only["reason"]
    assert skipped_only["skipped"] == 1
    assert any("test_skip" in item for item in skipped_only["skipped_tests"])

    mixed = setup_pytest_case(
        tmp_path,
        "mixed",
        "import pytest\n\ndef test_a():\n    assert True\n\n"
        "def test_b():\n    assert True\n\n"
        "@pytest.mark.skip(reason='later')\ndef test_c():\n    pass\n",
    )
    assert mixed["status"] == "needs_review" and "skipped" in mixed["reason"]
    assert mixed["tests_passed"] == 2 and mixed["skipped"] == 1
    assert len(mixed["skipped_tests"]) == 1
    assert any("test_c" in item for item in mixed["skipped_tests"])

    allowed = setup_pytest_case(
        tmp_path,
        "allowed",
        "import pytest\n\ndef test_a():\n    assert True\n\n"
        "@pytest.mark.skip(reason='later')\ndef test_c():\n    pass\n",
        allowed_skips=1,
    )
    assert allowed["status"] == "needs_review"
    assert allowed["tests_passed"] == 1 and allowed["skipped"] == 1
    assert any("test_c" in item for item in allowed["skipped_tests"])

    zero = setup_pytest_case(tmp_path, "zero", "# no tests\n")
    assert zero["status"] == "needs_command"

    broken = setup_pytest_case(tmp_path, "broken", "import missing_module_xyz\n")
    assert broken["status"] == "needs_command"


def test_other_accept_commands_never_accepted_low(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    commands = [
        "echo 5 passed",
        "echo 3 failed, 5 passed in 1s",
        [sys.executable, "-c", "print('Ran 5 tests'); print('OK (skipped=5)')"],
        "echo 5 tests run, 5 failed",
        "echo tests: 5 FAILED",
        [sys.executable, "-c", "print('5 passed')"],
    ]
    for index, command in enumerate(commands):
        root = root_for(
            tmp_path,
            [{
                "id": "c1",
                "status": "assigned",
                "tier": 2,
                "damage": "medium",
                "repository": str(repo),
                "accept_command": command,
                "receipt": commit_receipt(repo, sha),
            }],
            name=f"command-{index}",
        )
        freeze(root)
        result = settle(root)
        assert result["status"] == "needs_review", (command, result)
        assert "not pytest" in result["reason"]
    failed = root_for(
        tmp_path,
        [{
            "id": "c1",
            "status": "assigned",
            "tier": 2,
            "damage": "medium",
            "repository": str(repo),
            "accept_command": [
                sys.executable, "-c", "print('3 passed'); import sys; sys.exit(1)"
            ],
            "receipt": commit_receipt(repo, sha),
        }],
        name="command-failed",
    )
    freeze(failed)
    assert settle(failed)["status"] == "needs_command"


def _alive(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x00100000, False, int(pid))
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _wait_dead(pids, seconds=6.0):
    deadline = time.monotonic() + seconds
    alive = list(pids)
    while alive and time.monotonic() < deadline:
        alive = [pid for pid in pids if _alive(pid)]
        if alive:
            time.sleep(0.1)
    return alive


def _pids_from(path):
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    return sorted({int(token) for token in text.split() if token.isdigit()})


def test_timeout_kills_pytest_with_child_and_grandchild(tmp_path):
    pids = tmp_path / "pids.txt"
    source = (
        "import os, subprocess, sys, time\n"
        f"PIDS = {str(pids)!r}\n\n"
        "def test_hang():\n"
        "    with open(PIDS, 'a', encoding='utf-8') as out:\n"
        "        out.write(f'{os.getpid()}\\n')\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "    nested = (\n"
        "        \"import os, subprocess, sys, time; \"\n"
        "        \"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); \"\n"
        "        \"open(sys.argv[1], 'a').write(str(os.getpid()) + ' ' + str(p.pid) + '\\\\n'); \"\n"
        "        \"time.sleep(120)\"\n"
        "    )\n"
        "    parent = subprocess.Popen([sys.executable, '-c', nested, PIDS])\n"
        "    with open(PIDS, 'a', encoding='utf-8') as out:\n"
        "        out.write(f'{child.pid} {parent.pid}\\n')\n"
        "    time.sleep(120)\n"
    )
    repo, sha = make_repo(tmp_path, {"test_hang.py": source}, name="repo-hang")
    root = root_for(
        tmp_path,
        [card(
            repo,
            accept_test_files=["test_hang.py"],
            receipt=commit_receipt(repo, sha),
        )],
        name="command-hang",
    )
    freeze(root)
    started = time.monotonic()
    result = settle(root, timeout=5.0)
    elapsed = time.monotonic() - started
    assert result["status"] == "needs_command" and "timed out" in result["reason"]
    assert elapsed < 15, elapsed
    pids_seen = _pids_from(pids)
    assert len(pids_seen) >= 3, pids_seen
    assert _wait_dead(pids_seen) == []


def test_timeout_kills_tree_for_string_and_list_accept_commands(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    script = tmp_path / "spawn_tree.py"
    script.write_text(
        "import os, subprocess, sys, time\n"
        "pids = sys.argv[1]\n"
        "with open(pids, 'a', encoding='utf-8') as out:\n"
        "    out.write(f'{os.getpid()}\\n')\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "nested = (\n"
        "    \"import os, subprocess, sys, time; \"\n"
        "    \"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); \"\n"
        "    \"open(sys.argv[1], 'a').write(str(os.getpid()) + ' ' + str(p.pid) + '\\\\n'); \"\n"
        "    \"time.sleep(120)\"\n"
        ")\n"
        "parent = subprocess.Popen([sys.executable, '-c', nested, pids])\n"
        "with open(pids, 'a', encoding='utf-8') as out:\n"
        "    out.write(f'{child.pid} {parent.pid}\\n')\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    for index, form in enumerate(("list", "string")):
        pids = tmp_path / f"pids-{form}.txt"
        argv = [sys.executable, str(script), str(pids)]
        command = argv if form == "list" else subprocess.list2cmdline(argv)
        root = root_for(
            tmp_path,
            [{
                "id": "c1",
                "status": "assigned",
                "tier": 2,
                "damage": "medium",
                "repository": str(repo),
                "accept_command": command,
                "receipt": commit_receipt(repo, sha),
            }],
            name=f"command-{form}",
        )
        freeze(root)
        started = time.monotonic()
        result = settle(root, timeout=2.0)
        elapsed = time.monotonic() - started
        assert result["status"] == "needs_command"
        assert "timed out" in result["reason"], (form, result)
        assert elapsed < 8, elapsed
        pids_seen = _pids_from(pids)
        assert len(pids_seen) >= 3, (form, pids_seen)
        assert _wait_dead(pids_seen) == [], (form, pids_seen)


def test_invalid_cards_and_unknown_ids_are_needs_command(tmp_path, repo):
    root = root_for(tmp_path, [card(repo)])
    assert settle(root, "unknown")["status"] == "needs_command"
    (root / "cards.json").write_text("{bad", encoding="utf-8")
    assert settle(root, "c1")["status"] == "needs_command"
    root2 = tmp_path / "empty-root"
    root2.mkdir()
    assert settle(root2, "c1")["status"] == "needs_command"
    dup = root_for(tmp_path, [card(repo), card(repo)], name="duplicate")
    assert settle(dup, "c1")["status"] == "needs_command"
    out = cli(root, "settle", "unknown")
    assert out.returncode == 1 and json.loads(out.stdout)["status"] == "needs_command"


def test_verify_receipt_never_raises_on_bad_repo(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    ok, reason, _ = d.verify_receipt(
        {"receipt": {"repo": str(tmp_path / "missing"), "commit": sha}}
    )
    assert ok is False and "not found" in reason
    ok, reason, _ = d.verify_receipt(
        {"receipt": {"repo": str(repo), "commit": sha}}
    )
    assert ok is True and reason == "commit receipt verified"


def test_correct_goal_updates_frozen_record(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(
        tmp_path,
        [card(repo, tier=1, damage="low", receipt=commit_receipt(repo, sha))],
    )
    freeze(root)
    before = settle(root)
    assert before["status"] == "needs_review" and "advisory" in before["reason"]
    record = d.correct_goal(
        "c1", 4, "high", "grade was wrong", root=root, live_state=True
    )
    assert record["freezes_changed"] == 1
    result = settle(root)
    assert result["status"] == "needs_review"
    assert "tier 4" in result["reason"] and "high damage" in result["reason"]


def test_live_shaped_card_without_accept_fields_is_unfrozen(tmp_path):
    root = root_for(tmp_path, [{
        "id": "tier-dispatch-review",
        "status": "ready",
        "tier": 4,
        "damage": "high",
        "role": "review",
        "done_when": "needs a real accept test",
    }])
    result = settle(root, "tier-dispatch-review")
    assert result["status"] == "needs_command" and "not frozen" in result["reason"]
    with pytest.raises(ValueError, match="repository missing|runner missing"):
        freeze(root, "tier-dispatch-review")


def cli_plain(root, *args):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), *args, "--root", str(root)],
        capture_output=True, text=True, timeout=90,
    )


@pytest.mark.parametrize("status", [
    "accepted_low", "accepted_high", "accepted", "ok", "passed", "done",
])
def test_result_gate_never_accepts(status):
    result = d._result("c1", status, "evidence")
    assert result["status"] == "needs_review"
    assert d._result("c1", "needs_command", "refuse")["status"] == "needs_command"


def test_no_path_or_setting_returns_positive_acceptance(tmp_path, repo):
    assert '"accepted_low"' not in Path(d.__file__).read_text(encoding="utf-8")
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(
        repo,
        receipt=commit_receipt(repo, sha),
        accepted=True,
        auto_accept=True,
        auto_approve=True,
        allow_accept=True,
        allowed_skips=99,
    )])
    freeze(root)
    for result in (settle(root), json.loads(cli(root, "settle", "c1").stdout)):
        assert result["status"] == "needs_review"
        assert result["status"] not in {
            "accepted_low", "accepted_high", "accepted", "approved",
        }
    assert d.SETTLE_MAX_STATUS == "needs_review"


@pytest.mark.parametrize("hidden", ["pytest_ini", "conftest", "plugin"])
def test_frozen_pytest_config_or_plugin_cannot_hide_failure(tmp_path, hidden):
    files = {
        "test_sample.py": (
            "def test_ok():\n    assert True\n\n"
            "def test_bad():\n    assert False\n"
        )
    }
    hook = (
        "def pytest_collection_modifyitems(items):\n"
        "    items[:] = [i for i in items if 'test_ok' in i.name]\n"
    )
    if hidden == "pytest_ini":
        files["pytest.ini"] = "[pytest]\naddopts = -k test_ok\n"
    elif hidden == "conftest":
        files["conftest.py"] = hook
    else:
        files["hide_plugin.py"] = hook
        files["pytest.ini"] = "[pytest]\naddopts = -p hide_plugin\n"
    repo, sha = make_repo(tmp_path, files, name=f"repo-hidden-{hidden}")
    root = root_for(
        tmp_path,
        [card(
            repo,
            accept_test_files=["test_sample.py"],
            receipt=commit_receipt(repo, sha),
        )],
        name=f"command-hidden-{hidden}",
    )
    freeze(root)
    result = settle(root)
    assert result["status"] == "needs_command"
    assert "failed" in result["reason"] or "exited" in result["reason"], result


@pytest.mark.parametrize("added", ["pytest.ini", "conftest.py", "test_extra.py"])
def test_added_test_config_or_extra_failing_file_downgraded(tmp_path, added):
    repo, sha_a = make_repo(tmp_path, name="repo-added-" + added.replace(".", "_"))
    root = root_for(
        tmp_path,
        [card(repo, receipt=commit_receipt(repo, sha_a))],
        name="command-added-" + added.replace(".", "_"),
    )
    freeze(root)
    if added == "pytest.ini":
        text = "[pytest]\naddopts = -k test_one\n"
    elif added == "conftest.py":
        text = (
            "def pytest_collection_modifyitems(items):\n"
            "    items[:] = [i for i in items if 'test_one' in i.name]\n"
        )
    else:
        text = "def test_extra_fails():\n    assert False\n"
    write_file(repo, added, text)
    sha_b = commit(repo, "add " + added)
    update_card(root, "c1", receipt=commit_receipt(repo, sha_b))
    result = settle(root)
    assert result["status"] in {"needs_review", "needs_command"}, result
    assert added in result["reason"]


def test_goal_book_edit_after_freeze_needs_command(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(repo, receipt=commit_receipt(repo, sha))])
    freeze(root)
    goals_path = root / "jobs.goals.json"
    goals = json.loads(goals_path.read_text(encoding="utf-8"))
    assert goals == {"c1": [2, "medium"]}
    goals["c1"] = [5, "high"]
    goals_path.write_text(json.dumps(goals), encoding="utf-8")
    result = settle(root)
    assert result["status"] == "needs_command"
    assert "goal" in result["reason"]


def test_recomputed_freeze_record_never_accepted(tmp_path):
    repo, sha_a = make_repo(
        tmp_path,
        {
            "test_sample.py": (
                "def test_ok():\n    assert True\n\n"
                "def test_bad():\n    assert False\n"
            )
        },
        name="repo-tamper",
    )
    root = root_for(
        tmp_path,
        [card(repo, receipt=commit_receipt(repo, sha_a))],
        name="command-tamper",
    )
    freeze(root)
    write_file(repo, "test_sample.py", "def test_ok():\n    assert True\n")
    sha_b = commit(repo, "drop failing test")
    update_card(root, "c1", receipt=commit_receipt(repo, sha_b))
    book_path = root / "jobs.freezes.json"
    book = json.loads(book_path.read_text(encoding="utf-8"))
    record = book["freezes"]["c1"]
    record["test_hashes"] = {}
    record.pop("hash", None)
    record["hash"] = d._digest(record)
    book_path.write_text(json.dumps(book), encoding="utf-8")
    result = settle(root)
    assert result["status"] in {"needs_review", "needs_command"}
    assert result["status"] == "needs_command"
    assert "damaged" in result["reason"]
    # Even a fully recomputed record matching the rewritten test is advisory only.
    digest = hashlib.sha256(
        (repo / "test_sample.py").read_bytes()
    ).hexdigest()
    record["test_hashes"] = {"test_sample.py": digest}
    record.pop("hash", None)
    record["hash"] = d._digest(record)
    book_path.write_text(json.dumps(book), encoding="utf-8")
    result2 = settle(root)
    assert result2["status"] in {"needs_review", "needs_command"}
    assert result2["status"] == "needs_review"


def test_correct_goal_does_not_rehash_damaged_freeze_record(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(repo, receipt=commit_receipt(repo, sha))])
    freeze(root)
    book_path = root / "jobs.freezes.json"
    book = json.loads(book_path.read_text(encoding="utf-8"))
    book["freezes"]["c1"]["tier"] = 5
    book_path.write_text(json.dumps(book), encoding="utf-8")
    record = d.correct_goal(
        "c1", 1, "low", "repair", root=root, live_state=True
    )
    assert record["freezes_changed"] == 0
    result = settle(root)
    assert result["status"] == "needs_command"
    assert "damaged" in result["reason"]


@pytest.mark.parametrize("status", [
    "never-ran", "never_ran", "never run", "not started",
])
def test_never_started_card_with_no_job_needs_command(tmp_path, repo, status):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(repo, receipt=commit_receipt(repo, sha))])
    freeze(root)
    update_card(root, "c1", status=status)
    result = settle(root)
    assert result["status"] == "needs_command"
    assert "not started" in result["reason"] or "cancelled" in result["reason"]


def test_old_receipt_older_than_frozen_base_needs_command(tmp_path):
    repo, sha_a = make_repo(
        tmp_path, {"test_sample.py": "def test_one():\n    assert True\n"},
        name="repo-old",
    )
    write_file(repo, "mod.py", "VALUE = 2\n")
    sha_b = commit(repo, "newer base")
    root = root_for(
        tmp_path,
        [card(repo, receipt=commit_receipt(repo, sha_b))],
        name="command-old",
    )
    freeze(root)
    update_card(root, "c1", receipt=commit_receipt(repo, sha_a))
    result = settle(root)
    assert result["status"] == "needs_command"
    assert "older" in result["reason"] or "descended" in result["reason"]
    write_file(repo, "mod.py", "VALUE = 3\n")
    sha_c = commit(repo, "after freeze")
    update_card(root, "c1", receipt=commit_receipt(repo, sha_c))
    assert settle(root)["status"] == "needs_review"


def test_card_ids_case_insensitive_and_freeze_pinned(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(
        repo, id="c1", parent="p", tier=5, damage="high",
        receipt=commit_receipt(repo, sha),
    )])
    first = freeze(root, "c1")
    assert first["card"] == "c1" and first["goal"] == "p"
    cards_path = root / "cards.json"
    payload = json.loads(cards_path.read_text(encoding="utf-8"))
    payload["cards"][0]["id"] = "C1"
    cards_path.write_text(json.dumps(payload), encoding="utf-8")
    assert freeze(root, "C1") == first
    payload = json.loads(cards_path.read_text(encoding="utf-8"))
    payload["cards"][0].update(parent="q", tier=1, damage="low")
    cards_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="already frozen differently|goal changed"):
        freeze(root, "C1")
    book = json.loads((root / "jobs.freezes.json").read_text(encoding="utf-8"))
    assert set(book["freezes"]) == {"c1"}
    goals = json.loads((root / "jobs.goals.json").read_text(encoding="utf-8"))
    assert "q" not in goals
    result = settle(root, "C1")
    assert result["status"] == "needs_command"
    assert "differs" in result["reason"]


def test_default_freeze_and_settle_write_only_shadow_folder(tmp_path, repo):
    sha = git(repo, "rev-parse", "HEAD")
    root = root_for(tmp_path, [card(repo, receipt=commit_receipt(repo, sha))])
    out = cli_plain(root, "freeze", "c1")
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["status"] == "frozen"
    shadow = root / "shadow"
    assert (shadow / "jobs.freezes.json").is_file()
    assert (shadow / "jobs.goals.json").is_file()
    assert (shadow / "jobs.json").is_file()
    assert json.loads((shadow / "jobs.goals.json").read_text()) == {
        "c1": [2, "medium"]
    }
    for name in (
        "jobs.json", "jobs.goals.json", "jobs.freezes.json",
        "jobs.lock", "jobs.goals.lock",
    ):
        assert not (root / name).exists(), name
    out = cli_plain(root, "settle", "c1")
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["status"] == "needs_review"
    for name in ("jobs.json", "jobs.goals.json", "jobs.freezes.json"):
        assert not (root / name).exists(), name
