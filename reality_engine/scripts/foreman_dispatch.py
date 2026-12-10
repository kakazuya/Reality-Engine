"""Foreman dispatch queue for the dumb Ember relay (T-318, step 4).

A Python script cannot call T3's ``delegate_task`` tool, so this script makes
every decision (brief text, model, retry count, depth) and writes it into a
dispatch file. A stateless relay thread then only copies the exact fields
from ``next`` into ``delegate_task`` and exits: it has zero design authority,
so it cannot invent briefs, pick models or loop retries. Every brief carries
the standing-rules block from ``rules_for.py`` (core hard limits always, then
tag/role matches, each with its why-incident).

Queue layout under the dispatch root (``$FOREMAN_ROOT``, default
``D:/RealityEngine/dispatch/``): ``queue/<id>.json`` waits for the relay,
``sent/`` holds dispatched work, ``done/`` holds finished work and
``failed/`` holds work that exhausted its attempts. The terminal-failure
escalation row goes to ``<root>/watch/alerts.jsonl`` (sibling of the dispatch
root, same file ``tree_watch.py`` writes), with ``$FOREMAN_ALERTS_FILE`` as an
override. See ``docs/ops/foreman_dispatch.md`` for the contract.

Usage:
    python -m reality_engine.scripts.foreman_dispatch enqueue \
        --id <id> --title "<title>" --brief-file <path> [--tags a,b] \
        [--role worker] [--model muse-ember-1.1] [--provider muse] \
        [--effort max] [--isolation worktree|shared] [--parent <id>] \
        [--attempt 1] [--max-attempts 2] [--rules-store <path>]
    python -m reality_engine.scripts.foreman_dispatch next
    python -m reality_engine.scripts.foreman_dispatch mark-sent \
        --id <id> --task-id <t3 task id>
    python -m reality_engine.scripts.foreman_dispatch mark-done \
        --id <id> --verdict MATCH|DRIFT|BREAK|PASS|FAIL [--note "<note>"]
    python -m reality_engine.scripts.foreman_dispatch mark-failed \
        --id <id> --reason "<reason>"
    python -m reality_engine.scripts.foreman_dispatch relay-prompt

Stdlib only. Refusals (depth > 2, attempt over the cap, banned model, empty
brief, duplicate id) exit 2 with the reason on stderr and write nothing.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

ENV_ROOT = "FOREMAN_ROOT"
ENV_RULES_STORE = "FOREMAN_RULES_STORE"
ENV_ALERTS_FILE = "FOREMAN_ALERTS_FILE"

MAX_DEPTH = 2
HARD_MAX_ATTEMPTS = 2
# OpenCode Zen is banned (its quota died twice on 10 Dec 2026; tree_watch
# alerts on the same prefix). "opencode-go/..." is a different, allowed lane.
DENY_MODEL_PREFIXES = ("opencode/",)

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
RULE_ID_RE = re.compile(r"\[(R-\d+)\]")

STATE_DIRS = ("queue", "sent", "done", "failed")

RELAY_PROMPT = (
    "Run `python -m reality_engine.scripts.foreman_dispatch next`. "
    "If empty, reply EMPTY and stop. "
    "Otherwise call delegate_task with exactly title, task, target, "
    "isolation, role from that JSON (change nothing), then run "
    "`python -m reality_engine.scripts.foreman_dispatch mark-sent "
    "--id <id> --task-id <returned taskId>`, reply the id, and stop. "
    "Never write briefs, never retry, never choose models."
)


class Refusal(Exception):
    """A dispatch rule refused the operation; main() prints it and exits 2."""


def utc_now() -> str:
    """ISO 8601 UTC with milliseconds and Z, same shape as tree_watch.iso_z."""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def dispatch_root() -> Path:
    raw = os.environ.get(ENV_ROOT)
    if raw:
        return Path(raw)
    if Path("D:/").exists():
        return Path("D:/RealityEngine/dispatch")
    return Path("C:/RealityEngine_D/dispatch")


def alerts_path(root: Path) -> Path:
    raw = os.environ.get(ENV_ALERTS_FILE)
    if raw:
        return Path(raw)
    return root.parent / "watch" / "alerts.jsonl"


def ensure_layout(root: Path) -> dict[str, Path]:
    dirs = {}
    for name in STATE_DIRS:
        path = root / name
        path.mkdir(parents=True, exist_ok=True)
        dirs[name] = path
    return dirs


def atomic_write_json(path: Path, data: dict) -> None:
    """Write JSON via a temp file in the same dir, fsync, then os.replace."""
    tmp_path = path.with_name(path.name + f".tmp{os.getpid()}")
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)


def read_dispatch(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"dispatch file {path} does not hold a JSON object")
    return data


def find_dispatch(root: Path, dispatch_id: str):
    """(state_dir_name, path, data) for <id>.json, or None. Queue wins first."""
    for name in STATE_DIRS:
        path = root / name / f"{dispatch_id}.json"
        if path.exists():
            return name, path, read_dispatch(path)
    return None


def denied_reason(model: str, provider: str) -> str | None:
    for value, label in ((model, "model"), (provider, "provider")):
        lowered = (value or "").strip().lower()
        for prefix in DENY_MODEL_PREFIXES:
            if lowered.startswith(prefix):
                return (
                    f"{label} {value!r} is banned: ids starting with "
                    f"{prefix!r} are OpenCode Zen, which is never used "
                    f"(opencode-go/ is a different lane and stays allowed)"
                )
    return None


def rules_block(brief: str, tags: str, role: str, store: Path | None):
    """(rules_for output text, [R-ids]) via the rules_for CLI, cwd=repo root."""
    cmd = [sys.executable, "-m", "reality_engine.scripts.rules_for",
           "--task", brief, "--role", role]
    if tags:
        cmd += ["--tags", tags]
    if store is not None:
        cmd += ["--store", str(store)]
    try:
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True,
                              text=True, encoding="utf-8", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Refusal(f"could not run rules_for: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise Refusal(f"rules_for failed (exit {proc.returncode}): {detail}")
    ids: list[str] = []
    for found in RULE_ID_RE.findall(proc.stdout):
        if found not in ids:
            ids.append(found)
    return proc.stdout.strip(), ids


def move_dispatch(data: dict, src_path: Path, dst_dir: Path) -> Path:
    """Atomically write data to <dst_dir>/<id>.json, then remove the source."""
    dst_path = dst_dir / src_path.name
    atomic_write_json(dst_path, data)
    if src_path.resolve() != dst_path.resolve():
        src_path.unlink(missing_ok=True)
    return dst_path


def cmd_enqueue(args) -> int:
    dispatch_id = args.id.strip()
    if not ID_RE.match(dispatch_id):
        raise Refusal(
            f"bad dispatch id {args.id!r}: use [A-Za-z0-9][A-Za-z0-9_.-]* "
            f"(it becomes the file name queue/<id>.json)"
        )
    if not args.title.strip():
        raise Refusal("empty title: --title is required")
    brief_path = Path(args.brief_file)
    if not brief_path.is_file():
        raise Refusal(f"brief file not found: {brief_path}")
    brief = brief_path.read_text(encoding="utf-8")
    if not brief.strip():
        raise Refusal(f"empty brief: {brief_path} holds no task text")
    reason = denied_reason(args.model, args.provider)
    if reason:
        raise Refusal(reason)
    max_attempts = args.max_attempts
    if max_attempts < 1 or max_attempts > HARD_MAX_ATTEMPTS:
        raise Refusal(
            f"--max-attempts {max_attempts} refused: hard cap is "
            f"{HARD_MAX_ATTEMPTS} (two failures wake the Neon architect)"
        )
    attempt = args.attempt
    if attempt < 1 or attempt > max_attempts:
        raise Refusal(
            f"--attempt {attempt} refused: must be between 1 and "
            f"--max-attempts {max_attempts}"
        )

    root = dispatch_root()
    dirs = ensure_layout(root)
    existing = find_dispatch(root, dispatch_id)
    failed_retry_path = None
    depth = 1
    if existing is not None:
        state, path, data = existing
        if state in ("queue", "sent"):
            raise Refusal(
                f"dispatch {dispatch_id!r} already exists in {state}/; "
                f"refusing to overwrite queued work"
            )
        if state == "done":
            raise Refusal(
                f"dispatch {dispatch_id!r} already finished in done/; "
                f"enqueue it under a new id"
            )
        # state == "failed": a manual re-enqueue is a retry of the same work,
        # allowed only as the next attempt (mark-failed normally does this).
        old_attempt = int(data.get("attempt") or 1)
        if attempt != old_attempt + 1:
            raise Refusal(
                f"dispatch {dispatch_id!r} already failed at attempt "
                f"{old_attempt} in failed/; re-enqueue with "
                f"--attempt {old_attempt + 1} (and within --max-attempts), "
                f"or use a new id"
            )
        failed_retry_path = path
        depth = int(data.get("depth") or 1)
    elif args.parent:
        parent_id = args.parent.strip()
        if not ID_RE.match(parent_id):
            raise Refusal(f"bad parent dispatch id {args.parent!r}")
        if parent_id == dispatch_id:
            raise Refusal("a dispatch cannot be its own parent")
        found = find_dispatch(root, parent_id)
        if found is None:
            raise Refusal(f"parent dispatch not found in any state dir: {parent_id!r}")
        depth = int(found[2].get("depth") or 1) + 1
    if depth > MAX_DEPTH:
        raise Refusal(
            f"depth {depth} refused: delegation depth caps at {MAX_DEPTH} "
            f"(dispatcher to worker); depth 3 was how runaway chains grew"
        )

    store = None
    if args.rules_store:
        store = Path(args.rules_store)
    elif os.environ.get(ENV_RULES_STORE):
        store = Path(os.environ[ENV_RULES_STORE])
    rules_text, rules_ids = rules_block(brief, args.tags.strip(), args.role, store)
    task = (
        brief.rstrip()
        + "\n\nRules:\n"
        + rules_text
        + f"\n\nDispatch id: {dispatch_id}\n"
    )
    options = {"effort": args.effort} if args.effort else {}
    payload = {
        "id": dispatch_id,
        "title": args.title.strip(),
        "task": task,
        "target": {
            "providerInstanceId": args.provider,
            "model": args.model,
            "options": options,
        },
        "isolation": args.isolation,
        "role": args.role,
        "depth": depth,
        "attempt": attempt,
        "max_attempts": max_attempts,
        "parent": (args.parent.strip() or None) if args.parent else None,
        "created_utc": utc_now(),
        "rules_ids": rules_ids,
    }
    queue_path = dirs["queue"] / f"{dispatch_id}.json"
    atomic_write_json(queue_path, payload)
    if failed_retry_path is not None:
        failed_retry_path.unlink(missing_ok=True)
    print(json.dumps({
        "id": dispatch_id, "depth": depth, "attempt": attempt,
        "max_attempts": max_attempts, "path": str(queue_path),
    }, ensure_ascii=False))
    return 0


def _queued_oldest_first(queue_dir: Path):
    """[(created_utc, mtime_ns, id, path, data)] oldest first; bad files skipped."""
    rows = []
    for path in sorted(queue_dir.glob("*.json")):
        if ".tmp" in path.name:
            continue
        try:
            data = read_dispatch(path)
        except (OSError, ValueError) as exc:
            print(f"warning: skipping unreadable dispatch {path}: {exc}",
                  file=sys.stderr)
            continue
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        rows.append((str(data.get("created_utc") or ""), mtime_ns,
                     str(data.get("id") or path.stem), path, data))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    return rows


def cmd_next(args) -> int:
    root = dispatch_root()
    dirs = ensure_layout(root)
    rows = _queued_oldest_first(dirs["queue"])
    if not rows:
        print(json.dumps({"empty": True}))
        return 0
    data = rows[0][4]
    # Exactly what the relay sends (plus id, so it can run mark-sent).
    relay_view = {
        "id": data.get("id"),
        "title": data.get("title"),
        "task": data.get("task"),
        "target": data.get("target"),
        "isolation": data.get("isolation"),
        "role": data.get("role"),
    }
    print(json.dumps(relay_view, ensure_ascii=False))
    return 0


def _locate_active(root: Path, dispatch_id: str, verb: str):
    """(state, path, data) for a dispatch that may still move; refuse terminals."""
    if not ID_RE.match(dispatch_id):
        raise Refusal(f"bad dispatch id {dispatch_id!r}")
    found = find_dispatch(root, dispatch_id)
    if found is None:
        raise Refusal(f"dispatch not found in any state dir: {dispatch_id!r}")
    state, path, data = found
    if state in ("done", "failed"):
        raise Refusal(
            f"dispatch {dispatch_id!r} is already in {state}/ (terminal); "
            f"cannot {verb} it again"
        )
    return state, path, data


def cmd_mark_sent(args) -> int:
    root = dispatch_root()
    dirs = ensure_layout(root)
    state, path, data = _locate_active(root, args.id.strip(), "mark sent")
    if state != "queue":
        raise Refusal(
            f"dispatch {args.id!r} is in sent/ already; refusing a second send"
        )
    data["task_id"] = args.task_id
    data["sent_utc"] = utc_now()
    dst = move_dispatch(data, path, dirs["sent"])
    print(json.dumps({"id": data["id"], "state": "sent",
                      "task_id": args.task_id, "path": str(dst)},
                     ensure_ascii=False))
    return 0


def cmd_mark_done(args) -> int:
    root = dispatch_root()
    dirs = ensure_layout(root)
    state, path, data = _locate_active(root, args.id.strip(), "mark done")
    data["verdict"] = args.verdict
    if args.note:
        data["note"] = args.note
    data["done_utc"] = utc_now()
    dst = move_dispatch(data, path, dirs["done"])
    print(json.dumps({"id": data["id"], "state": "done",
                      "verdict": args.verdict, "path": str(dst)},
                     ensure_ascii=False))
    return 0


def _append_tripwire_alert(root: Path, data: dict, reason: str) -> Path:
    """One escalation row (kind tripwire) in watch/alerts.jsonl; wakes Neon."""
    alert_file = alerts_path(root)
    alert_file.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "utc": utc_now(),
        "kind": "tripwire",
        "severity": "high",
        "id": data.get("id"),
        "title": data.get("title"),
        "attempt": data.get("attempt"),
        "max_attempts": data.get("max_attempts"),
        "reason": reason,
        "detail": (
            f"dispatch {data.get('id')} failed {data.get('attempt')} "
            f"time(s) (max {data.get('max_attempts')}); "
            f"wake the Neon architect to fix the blueprint"
        ),
    }
    with open(alert_file, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return alert_file


def cmd_mark_failed(args) -> int:
    root = dispatch_root()
    dirs = ensure_layout(root)
    state, path, data = _locate_active(root, args.id.strip(), "mark failed")
    attempt = int(data.get("attempt") or 1)
    max_attempts = int(data.get("max_attempts") or HARD_MAX_ATTEMPTS)
    failures = data.get("failures")
    if not isinstance(failures, list):
        failures = []
    failures.append({"attempt": attempt, "reason": args.reason, "utc": utc_now()})
    data["failures"] = failures
    if attempt < max_attempts:
        # Attempts remain: re-enqueue the same dispatch at attempt + 1.
        # The relay never retries on its own; only this script does.
        data["attempt"] = attempt + 1
        data.pop("task_id", None)
        data.pop("sent_utc", None)
        data.pop("failure_reason", None)
        data.pop("failed_utc", None)
        dst = move_dispatch(data, path, dirs["queue"])
        print(json.dumps({"id": data["id"], "action": "requeued",
                          "attempt": attempt + 1, "path": str(dst)},
                         ensure_ascii=False))
        return 0
    data["failure_reason"] = args.reason
    data["failed_utc"] = utc_now()
    dst = move_dispatch(data, path, dirs["failed"])
    alert_file = _append_tripwire_alert(root, data, args.reason)
    print(json.dumps({"id": data["id"], "action": "failed",
                      "attempt": attempt, "max_attempts": max_attempts,
                      "path": str(dst), "alert": str(alert_file)},
                     ensure_ascii=False))
    return 0


def cmd_relay_prompt(args) -> int:
    print(RELAY_PROMPT)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Foreman dispatch queue for the dumb Ember relay (T-318)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("enqueue", help="build a brief (+ Rules block) and queue it")
    p.add_argument("--id", required=True, help="dispatch id (file name stem)")
    p.add_argument("--title", required=True, help="delegate_task title")
    p.add_argument("--brief-file", required=True, help="file holding the brief text")
    p.add_argument("--tags", default="", help="comma-separated rule tags (a,b)")
    p.add_argument("--role", default="worker", help="delegate role (default worker)")
    p.add_argument("--model", default="muse-ember-1.1", help="model id")
    p.add_argument("--provider", default="muse", help="providerInstanceId")
    p.add_argument("--effort", default="max", help="effort option (default max)")
    p.add_argument("--isolation", choices=("worktree", "shared"),
                   default="worktree", help="delegate isolation (default worktree)")
    p.add_argument("--parent", default=None, help="parent dispatch id (depth + 1)")
    p.add_argument("--attempt", type=int, default=1, help="attempt number (default 1)")
    p.add_argument("--max-attempts", type=int, default=2,
                   help="max attempts, hard cap 2 (default 2)")
    p.add_argument("--rules-store", default=None,
                   help=f"rules JSONL path (default ${ENV_RULES_STORE} or rules_for default)")
    p.set_defaults(func=cmd_enqueue)

    p = sub.add_parser("next", help="print the oldest queued dispatch for the relay")
    p.set_defaults(func=cmd_next)

    p = sub.add_parser("mark-sent", help="queue/ -> sent/ with the T3 task id")
    p.add_argument("--id", required=True)
    p.add_argument("--task-id", required=True)
    p.set_defaults(func=cmd_mark_sent)

    p = sub.add_parser("mark-done", help="queue|sent/ -> done/ with a verdict")
    p.add_argument("--id", required=True)
    p.add_argument("--verdict", required=True,
                   choices=("MATCH", "DRIFT", "BREAK", "PASS", "FAIL"))
    p.add_argument("--note", default=None)
    p.set_defaults(func=cmd_mark_done)

    p = sub.add_parser("mark-failed", help="retry if attempts remain, else failed/ + tripwire")
    p.add_argument("--id", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_mark_failed)

    p = sub.add_parser("relay-prompt", help="print the fixed relay thread prompt")
    p.set_defaults(func=cmd_relay_prompt)
    return parser


def main(argv=None) -> int:
    try:  # rule text contains em dashes; Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Refusal as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
