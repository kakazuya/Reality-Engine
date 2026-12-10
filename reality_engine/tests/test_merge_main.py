"""Tests for reality_engine/scripts/merge_main.py (T-317).

Every test builds a throwaway git repo under tmp_path; the real repo and the
live stores are never touched. Lock and flag paths always point under
tmp_path, and the suite runs with REALITY_DATA_ROOT set to an empty scratch
dir by conftest (T-255).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from reality_engine.scripts.merge_main import (MainLock, normalize_carry, parse_list,
                                               resolve_lock_path)

REPO_ROOT = Path(__file__).resolve().parents[2]


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    assert done.returncode == 0, f"git {' '.join(args)} failed: {done.stderr}"
    return done


def head_sha(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture(scope="module")
def template_repo(tmp_path_factory) -> Path:
    """Built once: a repo on main, with a feature branch that adds and edits files.

    Each test copies it (git spawns dominate this suite's wall time) and
    mutates only its own copy.
    """
    repo = tmp_path_factory.mktemp("merge_main_template") / "repo"
    repo.mkdir()
    init = subprocess.run(["git", "-C", str(repo), "init", "-b", "main"],
                          capture_output=True, text=True)
    if init.returncode:
        git(repo, "init")
        git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    git(repo, "config", "user.email", "t317@example.invalid")
    git(repo, "config", "user.name", "T-317 Test")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    (repo / "keep.txt").write_text("keep\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")
    git(repo, "checkout", "-b", "feature")
    (repo / "feature.txt").write_text("feature\n", encoding="utf-8")
    (repo / "base.txt").write_text("base plus feature\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "feature work")
    git(repo, "checkout", "main")
    return repo


@pytest.fixture
def main_repo(template_repo: Path, tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    shutil.copytree(template_repo, repo)
    return repo


def run_merge(repo: Path, tmp_path: Path, extra: tuple = (), branch: str = "feature",
              env_extra: dict | None = None) -> subprocess.CompletedProcess:
    lock = tmp_path / "locks" / "main_merge.lock"
    flag = tmp_path / "flags" / "docs_dirty.flag"
    cmd = [sys.executable, "-m", "reality_engine.scripts.merge_main",
           "--repo", str(repo), "--branch", branch, "--message", "T-317: test merge",
           "--lock-path", str(lock), "--flag-path", str(flag), *extra]
    env = dict(os.environ)
    env.pop("MERGE_MAIN_LOCK", None)
    env.pop("MERGE_MAIN_FLAG", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=120)


def summary_of(done: subprocess.CompletedProcess) -> dict:
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    assert lines, f"no stdout from merge_main: stderr={done.stderr!r}"
    return json.loads(lines[-1])


def write_script(tmp_path: Path, name: str, body: str) -> str:
    script = tmp_path / name
    script.write_text(body, encoding="utf-8")
    return f'"{sys.executable}" "{script}"'


def test_clean_merge_succeeds_and_touches_flag(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    pass_cmd = write_script(tmp_path, "check_env.py",
                            "import os, sys\n"
                            "d = os.environ.get('REALITY_DATA_ROOT', '')\n"
                            "sys.exit(0 if d and os.path.isdir(d) and not os.listdir(d) else 1)\n")
    done = run_merge(main_repo, tmp_path, extra=("--test-cmd", pass_cmd))
    assert done.returncode == 0, done.stderr
    payload = summary_of(done)
    assert payload["status"] == "merged"
    assert payload["tests"] == "passed"
    assert payload["pushed"] is False
    assert sorted(payload["files"]) == ["base.txt", "feature.txt"]
    assert payload["sha"] == head_sha(main_repo)
    assert payload["sha"] != before
    assert (main_repo / "feature.txt").read_text(encoding="utf-8") == "feature\n"
    flag = tmp_path / "flags" / "docs_dirty.flag"
    assert flag.is_file()
    assert json.loads(flag.read_text(encoding="utf-8"))["sha"] == payload["sha"]


def test_lock_contention_times_out_fast(main_repo: Path, tmp_path: Path):
    lock_path = tmp_path / "locks" / "main_merge.lock"
    holder = MainLock(lock_path, timeout=0, branch="holder-branch")
    assert holder.acquire()
    try:
        started = time.monotonic()
        done = run_merge(main_repo, tmp_path, extra=("--lock-timeout", "1"))
        elapsed = time.monotonic() - started
    finally:
        holder.release()
    assert done.returncode == 3, done.stderr
    assert elapsed < 20
    payload = summary_of(done)
    assert payload["status"] == "lock_timeout"
    assert "holder-branch" in payload["holder"]
    assert head_sha(main_repo) != ""  # repo untouched and still readable


def test_dirty_tree_refused(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    (main_repo / "base.txt").write_text("uncommitted\n", encoding="utf-8")
    done = run_merge(main_repo, tmp_path)
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["status"] == "refused"
    assert "dirty" in payload["reason"]
    assert head_sha(main_repo) == before
    assert not (main_repo / "feature.txt").exists()


def test_merge_head_refused(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    (main_repo / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
    done = run_merge(main_repo, tmp_path)
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["status"] == "refused"
    assert "MERGE_HEAD" in payload["reason"]
    assert head_sha(main_repo) == before


def test_allowed_files_refusal(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    done = run_merge(main_repo, tmp_path, extra=("--allowed-files", "feature.txt"))
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["status"] == "refused"
    assert "base.txt" in payload["reason"]
    assert head_sha(main_repo) == before
    assert not (tmp_path / "flags" / "docs_dirty.flag").exists()


def test_locked_test_edit_refusal(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    done = run_merge(main_repo, tmp_path, extra=("--locked-tests", "base.txt"))
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["status"] == "refused"
    assert "locked" in payload["reason"]
    assert head_sha(main_repo) == before


def test_failing_test_cmd_aborts_merge_cleanly(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    fail_cmd = write_script(tmp_path, "fail.py", "import sys\nsys.exit(7)\n")
    done = run_merge(main_repo, tmp_path, extra=("--test-cmd", fail_cmd))
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["tests"] == "failed"
    assert payload["sha"] == ""
    assert head_sha(main_repo) == before
    status = git(main_repo, "status", "--porcelain").stdout.strip()
    assert status == ""
    assert not (main_repo / ".git" / "MERGE_HEAD").exists()
    assert not (main_repo / "feature.txt").exists()
    assert not (tmp_path / "flags" / "docs_dirty.flag").exists()


def test_not_on_main_refused(main_repo: Path, tmp_path: Path):
    git(main_repo, "checkout", "feature")
    before = head_sha(main_repo)
    done = run_merge(main_repo, tmp_path)
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["status"] == "refused"
    assert "not main" in payload["reason"]
    assert head_sha(main_repo) == before


def test_dry_run_changes_nothing(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    done = run_merge(main_repo, tmp_path, extra=("--dry-run",))
    assert done.returncode == 0, done.stderr
    payload = summary_of(done)
    assert payload["status"] == "dry_run"
    assert payload["dry_run"] is True
    assert sorted(payload["files"]) == ["base.txt", "feature.txt"]
    assert head_sha(main_repo) == before
    assert not (main_repo / "feature.txt").exists()
    assert not (tmp_path / "flags" / "docs_dirty.flag").exists()


def test_carried_dirty_state_is_committed_in_merge(main_repo: Path, tmp_path: Path):
    state = main_repo / "tasks" / "STATE.md"
    state.parent.mkdir()
    state.write_text("state v1\n", encoding="utf-8")
    git(main_repo, "add", "-A")
    git(main_repo, "commit", "-m", "state v1")
    before = head_sha(main_repo)
    state.write_text("state v2 by the merger\n", encoding="utf-8")
    done = run_merge(main_repo, tmp_path, extra=("--carry", "tasks/STATE.md"))
    assert done.returncode == 0, done.stderr
    payload = summary_of(done)
    assert payload["status"] == "merged"
    assert payload["sha"] == head_sha(main_repo) != before
    assert git(main_repo, "show", "HEAD:tasks/STATE.md").stdout == "state v2 by the merger\n"
    assert state.read_text(encoding="utf-8") == "state v2 by the merger\n"
    assert (main_repo / "feature.txt").read_text(encoding="utf-8") == "feature\n"
    assert git(main_repo, "status", "--porcelain").stdout.strip() == ""
    flag = tmp_path / "flags" / "docs_dirty.flag"
    assert json.loads(flag.read_text(encoding="utf-8"))["sha"] == payload["sha"]


def test_clean_carried_file_merges(main_repo: Path, tmp_path: Path):
    done = run_merge(main_repo, tmp_path, extra=("--carry", "keep.txt"))
    assert done.returncode == 0, done.stderr
    assert summary_of(done)["status"] == "merged"
    assert (main_repo / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert git(main_repo, "status", "--porcelain").stdout.strip() == ""


def test_other_dirty_file_still_refuses_with_carry(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    (main_repo / "keep.txt").write_text("carried edit\n", encoding="utf-8")
    (main_repo / "base.txt").write_text("not carried\n", encoding="utf-8")
    done = run_merge(main_repo, tmp_path, extra=("--carry", "keep.txt"))
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["status"] == "refused"
    assert "dirty" in payload["reason"]
    assert "base.txt" in payload["reason"]
    assert head_sha(main_repo) == before
    assert (main_repo / "keep.txt").read_text(encoding="utf-8") == "carried edit\n"
    assert (main_repo / "base.txt").read_text(encoding="utf-8") == "not carried\n"
    assert not (main_repo / "feature.txt").exists()


def test_branch_touching_carried_file_refused(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    (main_repo / "base.txt").write_text("merger edit\n", encoding="utf-8")
    done = run_merge(main_repo, tmp_path, extra=("--carry", "base.txt"))
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["status"] == "refused"
    assert "carried" in payload["reason"]
    assert "base.txt" in payload["reason"]
    assert head_sha(main_repo) == before
    assert (main_repo / "base.txt").read_text(encoding="utf-8") == "merger edit\n"
    assert not (main_repo / "feature.txt").exists()
    assert not (tmp_path / "flags" / "docs_dirty.flag").exists()


def test_failing_test_cmd_aborts_and_carried_edit_survives(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    (main_repo / "keep.txt").write_text("carried edit\n", encoding="utf-8")
    fail_cmd = write_script(tmp_path, "fail.py", "import sys\nsys.exit(7)\n")
    done = run_merge(main_repo, tmp_path, extra=("--carry", "keep.txt", "--test-cmd", fail_cmd))
    assert done.returncode == 1, done.stderr
    payload = summary_of(done)
    assert payload["tests"] == "failed"
    assert payload["sha"] == ""
    assert head_sha(main_repo) == before
    assert (main_repo / "keep.txt").read_text(encoding="utf-8") == "carried edit\n"
    assert git(main_repo, "status", "--porcelain").stdout.strip() == "M keep.txt"
    assert git(main_repo, "diff", "--cached", "--name-only").stdout.strip() == ""
    assert not (main_repo / ".git" / "MERGE_HEAD").exists()
    assert not (main_repo / "feature.txt").exists()
    assert not (tmp_path / "flags" / "docs_dirty.flag").exists()


def test_dry_run_with_carried_dirty_file_changes_nothing(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    (main_repo / "keep.txt").write_text("carried edit\n", encoding="utf-8")
    done = run_merge(main_repo, tmp_path, extra=("--carry", "keep.txt", "--dry-run"))
    assert done.returncode == 0, done.stderr
    assert summary_of(done)["status"] == "dry_run"
    assert head_sha(main_repo) == before
    assert (main_repo / "keep.txt").read_text(encoding="utf-8") == "carried edit\n"
    assert not (main_repo / "feature.txt").exists()
    assert not (tmp_path / "flags" / "docs_dirty.flag").exists()


def test_untracked_carried_file_refused(main_repo: Path, tmp_path: Path):
    before = head_sha(main_repo)
    (main_repo / "newfile.txt").write_text("untracked\n", encoding="utf-8")
    done = run_merge(main_repo, tmp_path, extra=("--carry", "newfile.txt"))
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["status"] == "refused"
    assert "not tracked" in payload["reason"]
    assert head_sha(main_repo) == before


def add_bare_origin(main_repo: Path, tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    done = subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    git(main_repo, "remote", "add", "origin", str(origin))
    git(main_repo, "push", "-q", "origin", "main:main")
    git(main_repo, "fetch", "-q", "origin")
    return origin


def test_push_succeeds_against_local_remote(main_repo: Path, tmp_path: Path):
    origin = add_bare_origin(main_repo, tmp_path)
    done = run_merge(main_repo, tmp_path, extra=("--push",))
    assert done.returncode == 0, done.stderr
    payload = summary_of(done)
    assert payload["status"] == "merged"
    assert payload["pushed"] is True
    remote_sha = subprocess.run(["git", "-C", str(origin), "rev-parse", "main"],
                                capture_output=True, text=True, check=True).stdout.strip()
    assert remote_sha == payload["sha"]


def test_push_refused_when_origin_main_diverged(main_repo: Path, tmp_path: Path):
    origin = add_bare_origin(main_repo, tmp_path)
    # Advance origin/main with a commit local main does not have.
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True,
                   capture_output=True)
    git(other, "config", "user.email", "t317@example.invalid")
    git(other, "config", "user.name", "T-317 Test")
    git(other, "config", "commit.gpgsign", "false")
    (other / "elsewhere.txt").write_text("elsewhere\n", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "commit", "-m", "elsewhere")
    git(other, "push", "-q", "origin", "main:main")
    done = run_merge(main_repo, tmp_path, extra=("--push",))
    assert done.returncode == 1
    payload = summary_of(done)
    assert payload["status"] == "merged_not_pushed"
    assert payload["pushed"] is False
    assert payload["sha"] == head_sha(main_repo)  # merged locally, not pushed


def test_lock_path_from_env(monkeypatch):
    monkeypatch.setenv("MERGE_MAIN_LOCK", "D:/tmp/env_lock.lock")
    assert str(resolve_lock_path(None)).replace("\\", "/") == "D:/tmp/env_lock.lock"
    assert str(resolve_lock_path("C:/explicit.lock")).replace("\\", "/") == "C:/explicit.lock"
    monkeypatch.delenv("MERGE_MAIN_LOCK")
    assert str(resolve_lock_path(None)).replace("\\", "/") == "D:/RealityEngine/locks/main_merge.lock"


def test_parse_list():
    assert parse_list(None) == []
    assert parse_list("") == []
    assert parse_list("a.py, b.py,,c.py") == ["a.py", "b.py", "c.py"]


def test_normalize_carry():
    assert normalize_carry([]) == []
    assert normalize_carry(["tasks\\STATE.md", "./tasks/STATE.md", "keep.txt", ""]) == \
        ["tasks/STATE.md", "keep.txt"]
