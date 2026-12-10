# merge_main.py — OS-locked merge gate for main (T-317)

Script: `reality_engine/scripts/merge_main.py` (stdlib only, Windows-first).
Tests: `reality_engine/tests/test_merge_main.py`. Approved by Shivam 11 Dec 2026.

## Why

On 10 Dec 2026 two orchestrators committed to `main` at the same time and one
`git add` swallowed the other's staged merge. From now on every commit/merge to
`main` goes through this one script, which holds an exclusive OS file lock for
the whole operation so two merges can never interleave.

## CLI

```
python -m reality_engine.scripts.merge_main --repo <path to main checkout> \
    --branch <branch> --message "<merge message>" \
    [--allowed-files <glob,glob>] [--locked-tests <path,path>] \
    [--carry <path>]... [--test-cmd "<cmd>"] [--push] [--dry-run] \
    [--lock-path <path>] [--lock-timeout <seconds>] [--flag-path <path>]
```

| Option | Meaning |
|---|---|
| `--repo` | Path to the checkout that is on `main`. Required. |
| `--branch` | Branch to merge into `main`. Required. |
| `--message` | Merge commit message. Required; name the ticket (`T-<digits>`) so the commit-msg hook accepts it. |
| `--allowed-files` | Comma-separated globs. Refuses when the branch diff touches any other file. |
| `--locked-tests` | Comma-separated paths the branch must not modify (exact file, or a directory prefix ending in `/`). |
| `--carry` | Tracked file (repeatable) whose dirty working-tree edit rides through the merge and is staged in the merge commit — the way the merger's own `tasks/STATE.md` line arrives, since the doc_gate hook requires STATE staged in the merge commit and workers cannot know it. The branch must not change a carried file. |
| `--test-cmd` | Shell command run on the merged tree before committing (see below). |
| `--push` | After committing, fetch and push `main` only through the push gate (see below). |
| `--dry-run` | Run the lock and refusal checks only; merge, commit, push and flag all skipped. |
| `--lock-path` | Lock file. Overrides `$MERGE_MAIN_LOCK`. Default `D:/RealityEngine/locks/main_merge.lock`. |
| `--lock-timeout` | Seconds to wait for the lock (default 600), then exit 3 naming the holder. |
| `--flag-path` | Docs-dirty flag touched after a successful commit. Overrides `$MERGE_MAIN_FLAG`. Default `D:/RealityEngine/flags/docs_dirty.flag`. |

## Lock

`merge_main.py` opens the lock file (creating parent directories) and takes an
exclusive OS lock: `msvcrt.locking` on Windows, `fcntl.flock` elsewhere. The
holder records one JSON line (`pid`, `branch`, `time`, `lock`) in the lock file
and in a `<lock>.holder.json` sidecar — Windows denies other processes reads of
bytes a byte-range lock covers, so a timed-out waiter names the holder from the
sidecar. The lock is held from the refusal
checks until after the commit (and push, when requested), then released.

## Refusals (exit 1, nothing changed)

Checked in this order, all before any merge starts:

1. `--repo` is missing or not a git repository.
2. The repo is not on branch `main`.
3. `.git/MERGE_HEAD` exists (a merge is already in progress).
4. A `--carry` path is not a tracked file.
5. Tracked files are dirty (`git status --porcelain --untracked-files=no`),
   except paths named by `--carry`: exactly those dirty files may pass, every
   other dirty tracked file still refuses.
6. `--branch` does not exist, or has no changes against `main` (three-dot diff).
7. The branch changes a carried file (the carried edit would be overwritten).
8. `--allowed-files` was given and the branch touches a file outside it.
9. `--locked-tests` names a file the branch modifies.

## Merge, tests, commit, push

0. Before the merge, each carried file's working-tree content is copied to a
   scratch directory outside the repo. The merge never touches carried files
   (item 7 above refuses a branch that changes one), so their edits survive it.
1. `git merge --no-ff --no-commit <branch>`. On failure: `git merge --abort`,
   the carried copies are restored, exit 1.
2. `--test-cmd`, when given, runs via the shell in the repo root on the merged
   tree, with `REALITY_DATA_ROOT` (and `REALITY_ENGINE_DATA_DIR`) set to a fresh
   empty temporary directory (T-255: tests never touch live stores). On failure:
   `git merge --abort`, carried edits restored, exit 1. The scratch directory
   is deleted afterwards.
3. Carried files are `git add`-ed, then `git commit -m <message>`. The repo's
   pre-commit `doc_gate` hook runs normally; this script never passes
   `--no-verify`. On failure: abort, carried edits restored, exit 1.
4. Touch the docs-dirty flag (default `D:/RealityEngine/flags/docs_dirty.flag`)
   with a JSON line (`time`, `pid`, `branch`, `sha`) so the docs keeper knows
   `main` changed.
5. `--push`: `git fetch origin`, require `origin/main` to be an ancestor of
   `main`, run `python -m reality_engine.scripts.push_scan` and push only when
   it reports clean. Never force-pushes. When the push gate refuses, the merge
   still stands locally; the summary says `merged_not_pushed`, exit 1.

Note on `doc_gate`: a merge commit on `main` must stage `tasks/STATE.md` and
name every changed code file in a doc changed by the same commit. The branch
carries the doc; the merger's STATE line arrives via `--carry tasks/STATE.md`
(the one live state, written by the merger at merge time). A hook refusal
aborts the merge cleanly and restores any carried edits.

## Exit codes and summary line

| Exit | Meaning |
|---|---|
| 0 | Merged (or `--dry-run` checks passed). |
| 1 | Refused, merge/test/commit failed (aborted), or merged but push gate refused. |
| 2 | Usage error (argparse). |
| 3 | Lock timeout; the holder is named on stderr and in the summary. |

Exactly one JSON summary line is printed to stdout in every outcome; human
detail goes to stderr, and `--test-cmd` output passes through before it.

Fields: `status` (`merged`, `dry_run`, `refused`, `merge_failed`,
`commit_failed`, `merged_not_pushed`, `lock_timeout`), `branch`, `sha`
(merged commit, empty when nothing was committed), `files` (changed files),
`tests` (`passed`, `failed`, `skipped`), `pushed` (true/false), `dry_run`,
plus `reason`, `holder` or `lock` when relevant.

## Tests

```
REALITY_DATA_ROOT=<empty temp dir> python -m pytest reality_engine/tests/test_merge_main.py -q
```

The suite builds throwaway git repos under `tmp_path` (never the real repo):
lock contention exits 3 fast, dirty tree / `MERGE_HEAD` / allowed-files /
locked-test refusals change nothing, a failing `--test-cmd` aborts the merge
cleanly, and a clean merge commits, touches the flag, and reports its sha.
`--carry` is covered too: a dirty carried `tasks/STATE.md` is committed in the
merge commit, another dirty file still refuses, a branch touching the carried
file refuses, and a failing `--test-cmd` aborts with the carried edit intact
and unstaged.
