"""Check a claimed Git worktree and commit, or a file and its SHA-256."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess


def commit_exists(repo, commit):
    if not isinstance(commit, str) or not re.fullmatch("[0-9a-fA-F]{40}", commit):
        return False
    if not isinstance(repo, (str, os.PathLike)) or not str(repo).strip():
        return False
    path = Path(repo)
    if not path.is_absolute():
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(path), *args], env=env, stderr=subprocess.DEVNULL,
            timeout=15, encoding="utf8"
        ).rstrip("\r\n")

    return (path.samefile(git("rev-parse", "--show-toplevel"))
            and git("cat-file", "-t", commit) == "commit")


def file_matches(path, digest):
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", digest):
        return False
    if not isinstance(path, (str, os.PathLike)) or not str(path).strip():
        return False
    target = Path(path)
    if not target.is_file():
        return False
    with target.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest.lower()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", type=Path)
    source.add_argument("--path", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    try:
        if args.repo and args.commit and args.sha256 is None:
            return int(not commit_exists(args.repo, args.commit))
        if args.path and args.sha256 and args.commit is None:
            return int(not file_matches(args.path, args.sha256))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
