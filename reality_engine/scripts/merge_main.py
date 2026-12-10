"""OS-locked merge gate for ``main`` (T-317, Shivam 11 Dec 2026).

On 10 Dec 2026 two orchestrators committed to ``main`` at the same time and one
``git add`` swallowed the other's staged merge. From now on every commit/merge to
``main`` goes through this one script, which holds an OS file lock for the whole
operation so two merges can never interleave.

    python -m reality_engine.scripts.merge_main --repo <main checkout> \\
        --branch <branch> --message "<merge message>" \\
        [--allowed-files <glob,glob>] [--locked-tests <path,path>] \\
        [--carry <path>]... [--test-cmd "<cmd>"] [--push] [--dry-run] \\
        [--lock-path <path>] [--lock-timeout <seconds>] [--flag-path <path>]

Exit codes: 0 merged (or dry-run checks passed), 1 refused or failed (nothing
changed, or a failed merge was aborted), 2 usage error, 3 lock timeout.
Exactly one JSON summary line is printed to stdout in every outcome; human
detail goes to stderr. Docs: ``docs/ops/merge_main.md``.
"""
from __future__ import annotations

import argparse
import fnmatch
import shutil
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None  # type: ignore[assignment]
    import fcntl

DEFAULT_LOCK_PATH = "D:/RealityEngine/locks/main_merge.lock"
DEFAULT_FLAG_PATH = "D:/RealityEngine/flags/docs_dirty.flag"
LOCK_ENV = "MERGE_MAIN_LOCK"
FLAG_ENV = "MERGE_MAIN_FLAG"
DEFAULT_LOCK_TIMEOUT = 600.0


def resolve_lock_path(explicit: str | None) -> Path:
    """--lock-path wins, then $MERGE_MAIN_LOCK, then the D:/RealityEngine default."""
    chosen = explicit or os.environ.get(LOCK_ENV) or DEFAULT_LOCK_PATH
    return Path(chosen).expanduser()


def resolve_flag_path(explicit: str | None) -> Path:
    """--flag-path wins, then $MERGE_MAIN_FLAG, then the D:/RealityEngine default."""
    chosen = explicit or os.environ.get(FLAG_ENV) or DEFAULT_FLAG_PATH
    return Path(chosen).expanduser()


class MainLock:
    """Exclusive OS file lock with a wait timeout (msvcrt on Windows, flock elsewhere)."""

    def __init__(self, path: Path, timeout: float, branch: str):
        self.path = path
        self.timeout = timeout
        self.branch = branch
        self._fd = None  # type: ignore[assignment]
        self.holder = ""

    def _try_lock(self) -> bool:
        try:
            if msvcrt is not None:
                self._fd.seek(0)
                msvcrt.locking(self._fd.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(self._fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(self) -> None:
        try:
            if msvcrt is not None:
                self._fd.seek(0)
                msvcrt.locking(self._fd.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self._fd.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    @property
    def meta_path(self) -> Path:
        # Sidecar holder info: on Windows other processes cannot read bytes a
        # msvcrt lock covers, so the holder JSON lives outside the locked file.
        return self.path.with_name(self.path.name + ".holder.json")

    def _read_holder(self) -> str:
        try:
            meta = self.meta_path.read_text(encoding="utf-8").strip()
            if meta:
                return meta
        except OSError:
            pass
        try:
            self._fd.seek(0)
            return self._fd.read().strip()
        except OSError:
            return ""

    def acquire(self) -> bool:
        """Take the lock, waiting up to the timeout. True when held."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = open(self.path, "a+", encoding="utf-8")
        deadline = time.monotonic() + max(self.timeout, 0.0)
        while True:
            if self._try_lock():
                break
            self.holder = self._read_holder()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._fd.close()
                self._fd = None
                return False
            time.sleep(min(0.2, remaining))
        info = {"pid": os.getpid(), "branch": self.branch,
                "time": datetime.now(timezone.utc).isoformat(), "lock": str(self.path)}
        text = json.dumps(info)
        self._fd.seek(0)
        self._fd.truncate()
        self._fd.write(text)
        self._fd.flush()
        try:
            self.meta_path.write_text(text, encoding="utf-8")
        except OSError:
            pass
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        self._unlock()
        self._fd.close()
        self._fd = None

    def __enter__(self) -> "MainLock":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


def posix(path: str) -> str:
    return path.replace("\\", "/")


def parse_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def normalize_path(path: str) -> str:
    """A repo-relative path the way git reports it: forward slashes, no leading ./"""
    out = posix(path.strip())
    while out.startswith("./"):
        out = out[2:]
    return out.rstrip("/")


def normalize_carry(paths: list[str] | tuple[str, ...]) -> list[str]:
    """Carried paths, normalized and de-duplicated, order preserved."""
    out: list[str] = []
    for item in paths:
        norm = normalize_path(item or "")
        if norm and norm not in out:
            out.append(norm)
    return out


def dirty_path_of(line: str) -> str:
    """The path in one `git status --porcelain` line (renames report the new path)."""
    field = line[3:] if len(line) > 3 else line.strip()
    if " -> " in field:
        field = field.rsplit(" -> ", 1)[-1]
    field = field.strip()
    if len(field) >= 2 and field.startswith('"') and field.endswith('"'):
        field = field[1:-1]
    return normalize_path(field)


def branch_diff_files(repo: Path, branch: str) -> list[str]:
    """Files the branch changes relative to its merge base with main (three-dot diff)."""
    done = run_git(repo, "diff", "--name-only", f"main...{branch}")
    if done.returncode:
        raise MergeRefusal(f"cannot diff {branch} against main: {done.stderr.strip()[:300]}")
    return [posix(line.strip()) for line in done.stdout.splitlines() if line.strip()]


class MergeRefusal(Exception):
    """A check refused the merge; nothing has been changed."""


def check_refusals(repo: Path, branch: str, allowed: list[str], locked: list[str],
                   carried: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Run every refusal check. Returns the branch's changed files or raises MergeRefusal.

    ``carried`` names tracked files whose dirty working-tree edits may pass
    through the merge (they are staged in the merge commit); every other dirty
    tracked file still refuses, and a branch that changes a carried file
    refuses too.
    """
    carry = normalize_carry(carried)
    carry_set = set(carry)
    if not repo.is_dir():
        raise MergeRefusal(f"repo not found: {repo}")
    probe = run_git(repo, "rev-parse", "--git-dir")
    if probe.returncode:
        raise MergeRefusal(f"not a git repository: {repo} ({probe.stderr.strip()[:200]})")
    current = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if current != "main":
        raise MergeRefusal(f"repo is on branch {current!r}, not main; refusing to merge")
    git_dir_text = run_git(repo, "rev-parse", "--git-path", "MERGE_HEAD").stdout.strip()
    merge_head = Path(git_dir_text)
    if not merge_head.is_absolute():
        merge_head = repo / merge_head
    if merge_head.exists():
        raise MergeRefusal("a merge is already in progress (.git/MERGE_HEAD exists); refusing")
    for path in carry:
        probe = run_git(repo, "ls-files", "--error-unmatch", "--", path)
        if probe.returncode:
            raise MergeRefusal(f"carried file is not tracked: {path}; "
                               "--carry only accepts tracked files")
    # Never strip() the whole output: it eats the leading status column of the
    # first line (" M path" -> "M path") and corrupts that path.
    dirty_lines = [line for line in
                   run_git(repo, "status", "--porcelain", "--untracked-files=no")
                   .stdout.splitlines() if line.strip()]
    if dirty_lines:
        offending = [line for line in dirty_lines if dirty_path_of(line) not in carry_set]
        if offending:
            first = offending[0][:120]
            raise MergeRefusal(f"tracked files are dirty (first: {first}); "
                               "commit or stash them first")
    resolved = run_git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    if resolved.returncode:
        raise MergeRefusal(f"branch not found: {branch}")
    files = branch_diff_files(repo, branch)
    if not files:
        raise MergeRefusal(f"branch {branch} has no changes against main; nothing to merge")
    overlap = [f for f in files if f in carry_set]
    if overlap:
        raise MergeRefusal("branch changes carried file(s): "
                           + ", ".join(sorted(set(overlap)))
                           + "; refusing (the carried edits would be overwritten)")
    if allowed:
        offending = [f for f in files
                     if not any(fnmatch.fnmatch(f, posix(pat)) for pat in allowed)]
        if offending:
            raise MergeRefusal("branch touches files outside --allowed-files: "
                               + ", ".join(offending[:15]))
    locked_posix = [posix(p) for p in locked]
    hit = [f for f in files if f in locked_posix
           or any(f.startswith(p.rstrip("/") + "/") for p in locked_posix)]
    if hit:
        raise MergeRefusal("branch modifies locked test files: " + ", ".join(sorted(set(hit))[:15]))
    return files


def abort_merge(repo: Path) -> None:
    run_git(repo, "merge", "--abort")


def save_carried(repo: Path, carried: list[str]) -> tuple[Path | None, dict[str, Path | None]]:
    """Copy each carried file's working-tree content aside before the merge starts.

    Returns (scratch dir, carried path -> copy path, or None when the file was
    missing from the working tree). Copies live outside the repo so the merge
    and its abort can never reach them.
    """
    if not carried:
        return None, {}
    scratch = Path(tempfile.mkdtemp(prefix="merge_main_carry_"))
    saved: dict[str, Path | None] = {}
    for index, rel in enumerate(carried):
        source = repo / rel
        if source.is_file():
            backup = scratch / f"{index}.bak"
            shutil.copy2(source, backup)
            saved[rel] = backup
        else:
            saved[rel] = None
    return scratch, saved


def restore_carried(repo: Path, saved: dict[str, Path | None]) -> None:
    """Put carried files back to their pre-merge working-tree content after an abort."""
    for rel, backup in saved.items():
        target = repo / rel
        if backup is None:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, target)


def discard_saved(scratch: Path | None) -> None:
    if scratch is not None:
        shutil.rmtree(scratch, ignore_errors=True)


def touch_flag(flag_path: Path, branch: str, sha: str) -> None:
    flag_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"time": datetime.now(timezone.utc).isoformat(), "pid": os.getpid(),
               "branch": branch, "sha": sha}
    flag_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")


def try_push(repo: Path) -> tuple[bool, str]:
    """Fetch, scan with push_scan, and push only when clean and fast-forward safe.

    Returns (pushed, problem). Never force-pushes.
    """
    fetch = run_git(repo, "fetch", "origin")
    if fetch.returncode:
        return False, "git fetch origin failed: " + fetch.stderr.strip()[:300]
    if run_git(repo, "rev-parse", "--verify", "--quiet", "origin/main").returncode:
        return False, "origin/main does not exist; refusing to push"
    ancestor = run_git(repo, "merge-base", "--is-ancestor", "origin/main", "main")
    if ancestor.returncode:
        return False, "origin/main is not an ancestor of main; refusing to push (pull/rebase by hand)"
    scan_env = dict(os.environ)
    package_root = str(Path(__file__).resolve().parents[2])
    scan_env["PYTHONPATH"] = package_root + os.pathsep + scan_env.get("PYTHONPATH", "")
    scan = subprocess.run([sys.executable, "-m", "reality_engine.scripts.push_scan"],
                          cwd=str(repo), env=scan_env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    cleaned = "clean" in scan.stdout and "DO NOT PUSH" not in scan.stdout
    if scan.returncode or not cleaned:
        detail = (scan.stdout + scan.stderr).strip()[:300]
        return False, f"push_scan did not report clean; refusing to push: {detail}"
    pushed = run_git(repo, "push", "origin", "main")
    if pushed.returncode:
        return False, "git push failed: " + (pushed.stderr + pushed.stdout).strip()[:300]
    return True, ""


def summary(status: str, branch: str, sha: str, files: list[str], tests: str,
            pushed: bool, dry_run: bool = False, **extra: str) -> dict:
    out = {"status": status, "branch": branch, "sha": sha, "files": files,
           "tests": tests, "pushed": pushed, "dry_run": dry_run}
    out.update(extra)
    return out


def emit(payload: dict) -> None:
    print(json.dumps(payload))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="merge_main",
                                     description="OS-locked merge gate for main (T-317).")
    parser.add_argument("--repo", required=True, help="path to the main checkout")
    parser.add_argument("--branch", required=True, help="branch to merge into main")
    parser.add_argument("--message", required=True, help="merge commit message")
    parser.add_argument("--allowed-files", default=None,
                        help="comma-separated globs; refuse when the branch touches any other file")
    parser.add_argument("--locked-tests", default=None,
                        help="comma-separated paths the branch must not modify")
    parser.add_argument("--carry", action="append", default=None, metavar="PATH",
                        help="tracked file whose dirty edit is carried through the merge and "
                             "staged in the merge commit (repeatable), e.g. tasks/STATE.md; "
                             "refuses when the branch also changes it")
    parser.add_argument("--test-cmd", default=None,
                        help="command run on the merged tree before committing")
    parser.add_argument("--push", action="store_true", help="push main after a clean push_scan")
    parser.add_argument("--dry-run", action="store_true",
                        help="run the refusal checks only; change nothing")
    parser.add_argument("--lock-path", default=None,
                        help=f"lock file (env {LOCK_ENV}; default {DEFAULT_LOCK_PATH})")
    parser.add_argument("--lock-timeout", type=float, default=DEFAULT_LOCK_TIMEOUT,
                        help="seconds to wait for the lock before exiting 3 (default 600)")
    parser.add_argument("--flag-path", default=None,
                        help=f"docs-dirty flag touched after a commit (env {FLAG_ENV}; "
                             f"default {DEFAULT_FLAG_PATH})")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = Path(args.repo).expanduser()
    allowed = parse_list(args.allowed_files)
    locked = parse_list(args.locked_tests)
    carried = normalize_carry(args.carry or [])
    lock_path = resolve_lock_path(args.lock_path)
    flag_path = resolve_flag_path(args.flag_path)
    lock = MainLock(lock_path, args.lock_timeout, args.branch)
    if not lock.acquire():
        holder = lock.holder or "(holder info unreadable)"
        print(f"merge_main: timed out after {args.lock_timeout:g}s waiting for the main "
              f"merge lock {lock_path}; held by: {holder}", file=sys.stderr)
        emit(summary("lock_timeout", args.branch, "", [], "skipped", False,
                     dry_run=args.dry_run, holder=holder, lock=str(lock_path)))
        return 3
    try:
        return _locked_merge(args, repo, allowed, locked, flag_path, carried)
    finally:
        lock.release()


def _locked_merge(args, repo: Path, allowed: list[str], locked: list[str],
                  flag_path: Path, carried: list[str]) -> int:
    try:
        files = check_refusals(repo, args.branch, allowed, locked, carried)
    except MergeRefusal as refusal:
        print(f"merge_main: refusing: {refusal}", file=sys.stderr)
        emit(summary("refused", args.branch, "", [], "skipped", False,
                     dry_run=args.dry_run, reason=str(refusal)))
        return 1
    if args.dry_run:
        emit(summary("dry_run", args.branch, "", files, "skipped", False, dry_run=True))
        return 0
    carry_dir, saved = save_carried(repo, carried)
    tests = "skipped"
    try:
        merge = run_git(repo, "merge", "--no-ff", "--no-commit", args.branch)
        if merge.returncode:
            abort_merge(repo)
            restore_carried(repo, saved)
            detail = (merge.stderr + merge.stdout).strip()[:400]
            print(f"merge_main: merge failed, aborted: {detail}", file=sys.stderr)
            emit(summary("merge_failed", args.branch, "", files, "skipped", False,
                         reason=detail))
            return 1
        scratch: Path | None = None
        if args.test_cmd:
            scratch = Path(tempfile.mkdtemp(prefix="merge_main_tests_"))
            env = dict(os.environ)
            env["REALITY_DATA_ROOT"] = str(scratch)
            env["REALITY_ENGINE_DATA_DIR"] = str(scratch)
            print(f"merge_main: running test-cmd with REALITY_DATA_ROOT={scratch}",
                  file=sys.stderr)
            ran = subprocess.run(args.test_cmd, shell=True, cwd=str(repo), env=env)
            shutil.rmtree(scratch, ignore_errors=True)
            tests = "passed" if ran.returncode == 0 else "failed"
            if ran.returncode:
                abort_merge(repo)
                restore_carried(repo, saved)
                print("merge_main: test-cmd failed, merge aborted", file=sys.stderr)
                emit(summary("refused", args.branch, "", files, "failed", False,
                             reason=f"test-cmd exited {ran.returncode}; merge aborted"))
                return 1
        if carried:
            staged = run_git(repo, "add", "--", *carried)
            if staged.returncode:
                abort_merge(repo)
                restore_carried(repo, saved)
                detail = (staged.stderr + staged.stdout).strip()[:400]
                print(f"merge_main: staging carried files failed, merge aborted: {detail}",
                      file=sys.stderr)
                emit(summary("commit_failed", args.branch, "", files, tests, False,
                             reason=detail))
                return 1
        commit = run_git(repo, "commit", "-m", args.message)
        if commit.returncode:
            abort_merge(repo)
            restore_carried(repo, saved)
            detail = (commit.stderr + commit.stdout).strip()[:400]
            print(f"merge_main: commit failed (hooks run normally), merge aborted: {detail}",
                  file=sys.stderr)
            emit(summary("commit_failed", args.branch, "", files, tests, False, reason=detail))
            return 1
    finally:
        discard_saved(carry_dir)
    sha = run_git(repo, "rev-parse", "HEAD").stdout.strip()
    touch_flag(flag_path, args.branch, sha)
    pushed = False
    if args.push:
        pushed, problem = try_push(repo)
        if not pushed:
            print(f"merge_main: merged locally but not pushed: {problem}", file=sys.stderr)
            emit(summary("merged_not_pushed", args.branch, sha, files, tests, False,
                         reason=problem))
            return 1
    emit(summary("merged", args.branch, sha, files, tests, pushed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
