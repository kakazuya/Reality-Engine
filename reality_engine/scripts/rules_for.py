"""Print the standing rules relevant to a task brief (T-321).

Usage:
    python -m reality_engine.scripts.rules_for --task "<brief text>" \
        [--tags a,b] [--role worker] [--store docs/rulings/rules.jsonl] [--max 12]

Output is a "Rules:" block with two sections:
  1. Core hard limits - every live row with core:true, always included.
  2. Matched rules - top --max live rows matched by tags (explicit, else
     inferred from --task keywords) and role (row role == --role or "all").

Rows with status "merged" or "retired" are never emitted. Rows Neon proposed
for retirement keep status "live" (retire_proposed: true) and are still
emitted until Shivam approves a retirement.

The default store is docs/rulings/rules.jsonl; only while that curated store
does not exist is docs/rulings/rules_draft.jsonl used, with the first output
line warning "DRAFT rules (not yet curated)".
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STORE = Path("docs/rulings/rules.jsonl")
DRAFT_STORE = Path("docs/rulings/rules_draft.jsonl")

# Keyword -> tag inference for --task text (word-boundary matches, case-insensitive).
KEYWORDS = {
    "merge": ["merge", "branch", "push", "pull request", "pr"],
    "store_build": ["store build", "build store", "build a store", "build the store",
                    "rebuild", "chunk", "embed", "embedding", "sqlite build", "store-build"],
    "store_write": ["store write", "write to the store", "write into", "insert", "update rows",
                    "db write", "write the database", "write the db"],
    "worker_launch": ["worker", "launch", "delegate", "subagent", "sub-agent", "brief", "thread"],
    "model_choice": ["model", "opus", "deepseek", "ember", "hydrogen", "neon", "sonnet", "llm", "reasoning"],
    "quota": ["quota", "usage", "limit", "5-hour", "5 hourly", "weekly quota", "rate limit"],
    "backtest": ["backtest", "back-test", "strategy", "prove", "drawdown", "trial"],
    "blind_period": ["blind", "holdout", "hold-out", "hold out"],
    "docs": ["doc", "documentation", "readme", "state.md", "rulings", "document the"],
    "tickets": ["ticket", "task_board", "t-"],
    "colab": ["colab", "notebook", "a100", "gpu job"],
    "ocr": ["ocr", "scanned", "page image", "text layer"],
    "fetch": ["fetch", "download", "raw file", "drive upload", "raw_to_drive"],
    "security": ["key", "secret", "password", "token", "private", "credential"],
    "machine": ["laptop", "pc", "ssd", "ram", "machine", "agavaibh", "wear"],
    "git": ["git", "commit", "stash", "worktree", "branch"],
    "research_method": ["factor", "research", "hypothesis", "experiment", "event study", "event-study"],
}


def infer_tags(task: str) -> set[str]:
    text = " " + task.lower() + " "
    found: set[str] = set()
    for tag, words in KEYWORDS.items():
        for word in words:
            if re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text):
                found.add(tag)
                break
    return found


def resolve_store(store_arg: str | None) -> tuple[Path, bool]:
    """Return (path, is_draft). Explicit --store is never treated as the draft."""
    if store_arg:
        return Path(store_arg), False
    curated = ROOT / DEFAULT_STORE
    if curated.exists():
        return curated, False
    return ROOT / DRAFT_STORE, True


def load_rows(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def role_ok(row: dict, role: str | None) -> bool:
    if not role:
        return True
    return row.get("role") in (role, "all")


def emittable(row: dict) -> bool:
    """Only live rows are emitted: merged/retired are skipped, while
    retire_proposed rows stay live and are therefore still emitted."""
    return row.get("status") not in ("merged", "retired") and row.get("status") == "live"


def select_rows(rows: list[dict], tags: set[str], role: str | None, max_rows: int):
    """(core_rows, matched_rows). Core rows are live core:true, always in,
    regardless of tags and role; merged/retired rows are never emitted."""
    live = [r for r in rows if emittable(r)]
    core = [r for r in live if r.get("core") is True]
    core_ids = {r["id"] for r in core}
    candidates = [r for r in live if r["id"] not in core_ids and role_ok(r, role)]

    def score(row: dict) -> int:
        return len(set(row.get("tags") or []) & tags)

    candidates.sort(key=lambda r: (-score(r), r["id"]))
    return core, candidates[: max(0, max_rows)]


def format_row(row: dict) -> str:
    why = (row.get("why_incident") or "").strip() or "no reason recorded in sources"
    enforced = (row.get("enforced_by") or "none").strip() or "none"
    return f"[{row['id']}] {row.get('rule', '')} — WHY: {why} ({enforced})"


def main(argv=None) -> int:
    try:  # rule text contains em dashes; Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description="Print standing rules relevant to a task brief.")
    parser.add_argument("--task", default="", help="brief text used to infer tags")
    parser.add_argument("--tags", default="", help="comma-separated tags (overrides inference)")
    parser.add_argument("--role", default=None, help="ceo|architect|vp|worker|checker|auditor")
    parser.add_argument("--store", default=None, help="rules JSONL path (default: docs/rulings/rules.jsonl, falling back to the draft)")
    parser.add_argument("--max", type=int, default=12, help="max matched rows in section 2 (default 12)")
    args = parser.parse_args(argv)

    path, is_draft = resolve_store(args.store)
    if not path.exists():
        print(f"rules store not found: {path}", file=sys.stderr)
        return 2
    rows = load_rows(path)

    if args.tags:
        tags = {t.strip() for t in args.tags.split(",") if t.strip()}
    else:
        tags = infer_tags(args.task)
    core, matched = select_rows(rows, tags, args.role, args.max)

    out = []
    if is_draft:
        out.append("DRAFT rules (not yet curated)")
    out.append("Rules:")
    out.append("Core hard limits:")
    out.extend(format_row(r) for r in core)
    out.append("Matched rules:")
    out.extend(format_row(r) for r in matched)
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
