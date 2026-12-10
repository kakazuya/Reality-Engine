"""Render a short Markdown view of the standing-rules store (T-321).

Usage:
    python -m reality_engine.scripts.render_rulings [--store docs/rulings/rules.jsonl] [--out FILE]

Renders live rows only, grouped by each row's first tag, capped at 8,000
characters (rows that do not fit are omitted and counted in the footer; the
full rows always live in docs/rulings/rules.jsonl). Without --out the view
is printed to stdout. The default store falls back to
docs/rulings/rules_draft.jsonl while the curated store does not exist; that
fallback is announced on stderr so stdout stays a clean Markdown view.
This script never overwrites tasks/RULINGS.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STORE = Path("docs/rulings/rules.jsonl")
DRAFT_STORE = Path("docs/rulings/rules_draft.jsonl")
CHAR_LIMIT = 8000
FOOTER = "full rows: docs/rulings/rules.jsonl"


def resolve_store(store_arg: str | None) -> tuple[Path, bool]:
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


def rule_line(row: dict) -> str:
    line = f"- [{row['id']}] {row.get('rule', '')}"
    enforced = (row.get("enforced_by") or "none").strip()
    if enforced and enforced != "none":
        line += f" [check: {enforced}]"
    return line


def render(rows: list[dict]) -> str:
    live = [r for r in rows if r.get("status") == "live"]
    live.sort(key=lambda r: r["id"])
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in live:
        tags = row.get("tags") or []
        groups[tags[0] if tags else "untagged"].append(row)

    header = [
        "# Shivam's rulings (rendered from the rules store; max 8,000 chars)",
        f"Live rules shown under their first tag ({len(live)} live rows in store).",
        "",
    ]
    footer_lines = [FOOTER]
    # Reserve 90 chars for a possible "(N more live rows omitted...)" footer
    # line and 1 char for the trailing newline written by main().
    budget = CHAR_LIMIT - len("\n".join(header + [""] + footer_lines)) - 2 - 90 - 1
    # Admit rows round-robin across tag groups (first row of each group, then
    # second, ...) so the 8,000-char cap thins every group instead of dropping
    # whole later groups.
    admitted: dict[str, list[dict]] = defaultdict(list)
    omitted = 0
    used = 0
    rounds = max((len(v) for v in groups.values()), default=0)
    for k in range(rounds):
        for tag in sorted(groups):
            if k >= len(groups[tag]):
                continue
            row = groups[tag][k]
            cost = len(rule_line(row)) + 1
            if not admitted[tag]:
                cost += len(tag) + 4  # "## tag" header line plus blank separator
            if used + cost > budget:
                omitted += 1
                continue
            admitted[tag].append(row)
            used += cost
    body: list[str] = []
    for tag in sorted(admitted):
        body.append(f"## {tag}")
        body.extend(rule_line(r) for r in admitted[tag])
        body.append("")
    if omitted:
        footer_lines = [f"({omitted} more live rows omitted to fit 8,000 chars)", FOOTER]
    text = "\n".join(header + body + footer_lines)
    if len(text) > CHAR_LIMIT:  # header/footer alone cannot exceed the cap; stay safe
        text = text[: CHAR_LIMIT - len(FOOTER) - 1].rstrip() + "\n" + FOOTER
    return text


def main(argv=None) -> int:
    try:  # rule text can contain non-cp1252 characters on Windows consoles
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description="Render a Markdown view of the rules store.")
    parser.add_argument("--store", default=None, help="rules JSONL path (default: docs/rulings/rules.jsonl, falling back to the draft)")
    parser.add_argument("--out", default=None, help="write the view to this file instead of stdout")
    args = parser.parse_args(argv)

    path, is_draft = resolve_store(args.store)
    if not path.exists():
        print(f"rules store not found: {path}", file=sys.stderr)
        return 2
    if is_draft:
        print("DRAFT rules (not yet curated)", file=sys.stderr)
    text = render(load_rows(path))
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
