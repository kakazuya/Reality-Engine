"""Exercise the public command from outside both repositories."""

import hashlib
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "receipt_check.py"


def check(cwd, *args):
    return subprocess.run([sys.executable, "-I", "-B", SCRIPT, *args],
                          cwd=cwd, capture_output=True).returncode


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def test_commit(tmp_path):
    repo, other = tmp_path / "repo", tmp_path / "other"
    for root in (repo, other):
        root.mkdir()
        git(root, "init", "-q")
    git(repo, "-c", "user.name=test", "-c", "user.email=test@example.org",
        "commit", "-q", "--allow-empty", "-m", "fixture")
    sha = git(repo, "rev-parse", "HEAD")
    child = repo / "child"
    child.mkdir()
    assert check(other, "--repo", repo, "--commit", sha) == 0
    for root, ref in [(other, sha), (child, sha), (repo, sha[:7]), (repo, "0"*40),
                      (repo, git(repo, "rev-parse", "HEAD^{tree}"))]:
        assert check(tmp_path, "--repo", root, "--commit", ref) != 0
    assert check(tmp_path, "--repo", repo) != 0
    # Empty or relative --repo must never silently mean the current folder.
    assert check(repo, "--repo", "", "--commit", sha) != 0
    assert check(repo, "--repo", ".", "--commit", sha) != 0
    assert check(tmp_path, "--repo", "repo", "--commit", sha) != 0


def test_file(tmp_path):
    file = tmp_path / "evidence record"
    file.write_bytes(b"proof")
    digest = hashlib.sha256(b"proof").hexdigest()
    assert check(tmp_path.parent, "--path", file, "--sha256", digest) == 0
    assert check(tmp_path.parent, "--path", file, "--sha256", "0"*64) != 0
    assert check(tmp_path.parent, "--path", file.with_suffix(".missing"), "--sha256", digest) != 0
    assert check(tmp_path.parent, "--path", file) != 0
