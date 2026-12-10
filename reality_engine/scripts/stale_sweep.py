"""Weekly stale sweep (T-316, Shivam 10 Dec 2026): PROPOSES only, changes nothing.

Writes ``D:/RealityEngine/objective/checks/stale_sweep_<date>.md`` with three proposal lists:

(a) open tickets with no commit naming them in 14 days, or whose close-when already holds
    (cheap check only: the close-when text names a ticket that is DONE/DROPPED);
(b) plans/briefs/design docs under ``tasks/`` and ``docs/`` not referenced by ``tasks/STATE.md``,
    ``tasks/OBJECTIVE.md``, an open ticket or a commit in 21 days — proposed for ``tasks/archive/``;
(c) live docs still stating retired wording as current (the ``doc_gate`` retired-phrase sweep).

Nothing is closed, moved or edited. Shivam approves the list ("ok") before anything acts on it.

    python -m reality_engine.scripts.stale_sweep            # write today's proposal file
    python -m reality_engine.scripts.stale_sweep --out X.md # elsewhere (tests, dry runs)

Weekly run: schedule one Ember worker weekly (T3 scheduled task or cron) with
``python -m reality_engine.scripts.stale_sweep``, then send Shivam the counts and the file path.
Do not create the schedule from this script; scheduling is an orchestrator action.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

from reality_engine.scripts.doc_gate import RETIRED_MD, is_live_doc, load_retired, retired_hits
from reality_engine.scripts import task_board

TICKET_DAYS = 14
DOC_DAYS = 21
DEFAULT_OUT_DIR = Path("D:/RealityEngine/objective/checks")
# live home files and generated/data trees a design-doc proposal must never suggest archiving
DOC_EXCLUDE_PREFIXES = (
    "tasks/archive/", "tasks/efficiency/", "tasks/flags/", "tasks/backtests/",
    "tasks/answer_bench/", "tasks/ar_study/", "tasks/codex_tasks/", "tasks/dsh_tasks/",
    "tasks/ripple_bank/", "docs/ledgers/", "docs/state_history/", ".tmp/",
)
DOC_EXCLUDE_EXACT = {
    "tasks/STATE.md", "tasks/RULINGS.md", "tasks/OBJECTIVE.md", "tasks/TASKS.md",
    "tasks/TASKS_DONE.md", "tasks/DATA_INVENTORY.md", "tasks/JOURNAL.md", "AGENTS.md",
}
TICKET_REF = re.compile(r"\bT-\d+\b")


def _git(root: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              check=False, encoding="utf-8", errors="replace").stdout
    except OSError:
        return ""


def git_ticket_last(root: Path) -> dict[str, dt.date]:
    """Latest commit date naming each ticket in its message (empty when git says nothing)."""
    out = _git(root, "log", "--pretty=format:%ad%x1f%B%x1e", "--date=short")
    last: dict[str, dt.date] = {}
    for record in out.split("\x1e"):
        lines = [ln for ln in record.splitlines() if ln.strip()]
        if not lines:
            continue
        try:
            when = dt.date.fromisoformat(lines[0].strip())
        except ValueError:
            continue
        for ticket in set(TICKET_REF.findall(record)):
            if ticket not in last or when > last[ticket]:
                last[ticket] = when
    return last


def git_last_touch(root: Path) -> dict[str, dt.date]:
    """Latest commit date touching each path (empty when git says nothing)."""
    out = _git(root, "log", "--pretty=format:%ad", "--date=short", "--name-only")
    last: dict[str, dt.date] = {}
    when: dt.date | None = None
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            when = dt.date.fromisoformat(line)
            continue
        except ValueError:
            pass
        if when is not None and (line not in last or when > last[line]):
            last[line] = when
    return last


def ticket_proposals(root: Path, today: dt.date, ticket_last: dict[str, dt.date] | None = None,
                     days: int = TICKET_DAYS) -> list[dict[str, str]]:
    """Open tickets proposed for close/moot, with the reason (T-316 step 6a)."""
    live, done = task_board.load_rows(root)
    done_ids = {row.id for row in done}
    committed = ticket_last if ticket_last is not None else git_ticket_last(root)
    proposals: list[dict[str, str]] = []
    for row in live:
        last = committed.get(row.id)
        if last is None:
            try:
                last = dt.date.fromisoformat(row.last_change)
            except ValueError:
                last = None
        referenced_done = sorted({t for t in TICKET_REF.findall(row.close_when) if t in done_ids})
        if referenced_done:
            proposals.append({"ticket": row.id, "title": row.title,
                              "reason": f"close-when already holds: names done ticket(s) "
                                        f"{', '.join(referenced_done)}"})
        elif last is not None and (today - last).days >= days:
            proposals.append({"ticket": row.id, "title": row.title,
                              "reason": f"no commit naming {row.id} in {(today - last).days} days "
                                        f"(last activity {last.isoformat()})"})
    return sorted(proposals, key=lambda p: int(p["ticket"][2:]))


def _referenced_text(root: Path) -> str:
    parts: list[str] = []
    for rel in ("tasks/STATE.md", "tasks/OBJECTIVE.md"):
        path = root / rel
        if path.exists():
            parts.append(path.read_text(encoding="utf-8", errors="ignore"))
    try:
        live, _ = task_board.load_rows(root)
    except Exception:
        live = []
    for row in live:
        parts.append(" ".join([row.title, row.why, row.close_when, " ".join(row.links)]))
    return "\n".join(parts)


def doc_proposals(root: Path, today: dt.date, last_touch: dict[str, dt.date] | None = None,
                  referenced: str | None = None, days: int = DOC_DAYS) -> list[dict[str, str]]:
    """Stale, unreferenced plan/brief/design docs proposed for ``tasks/archive/`` (T-316 step 6b)."""
    touched = last_touch if last_touch is not None else git_last_touch(root)
    refs = referenced if referenced is not None else _referenced_text(root)
    proposals: list[dict[str, str]] = []
    for base in ("tasks", "docs"):
        for path in sorted((root / base).rglob("*.md")):
            rel = path.relative_to(root).as_posix()
            if rel in DOC_EXCLUDE_EXACT or rel.startswith(DOC_EXCLUDE_PREFIXES):
                continue
            if path.name in refs or rel in refs:
                continue
            when = touched.get(rel)
            if when is None or (today - when).days < days:
                continue
            proposals.append({"path": rel,
                              "reason": f"not referenced by STATE/OBJECTIVE/open tickets; "
                                        f"no commit touching it in {(today - when).days} days "
                                        f"(last {when.isoformat()})"})
    return proposals


def retired_proposals(root: Path, rows=None) -> list[str]:
    """Live docs stating retired wording as current (T-316 step 6c, via doc_gate)."""
    if rows is None:
        path = root / RETIRED_MD
        rows = load_retired(path.read_text(encoding="utf-8", errors="ignore")) if path.exists() else []
    hits: list[str] = []
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        if ".git" in path.parts or not is_live_doc(rel):
            continue
        hits += retired_hits(rel, path.read_text(encoding="utf-8", errors="ignore"), rows)
    return hits


def render(today: dt.date, tickets: list[dict[str, str]], docs: list[dict[str, str]],
           retired: list[str]) -> str:
    """The proposal file: counts first, then the three lists. Proposals only — nothing acted on."""
    lines = [f"# Stale sweep proposals {today.isoformat()} (T-316)",
             "",
             "PROPOSALS ONLY: nothing was closed, moved or edited. Shivam approves before any action.",
             "",
             f"- Tickets proposed close/moot: {len(tickets)}",
             f"- Docs proposed for `tasks/archive/`: {len(docs)}",
             f"- Live docs stating retired wording as current: {len(retired)}",
             "",
             "## Tickets",
             ""]
    lines += [f"- {p['ticket']} {p['title']} — {p['reason']}" for p in tickets] or ["- none"]
    lines += ["", "## Docs for tasks/archive/", ""]
    lines += [f"- `{p['path']}` — {p['reason']}" for p in docs] or ["- none"]
    lines += ["", "## Retired wording in live docs", ""]
    lines += [f"- {hit}" for hit in retired] or ["- none"]
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stale_sweep", description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=None, help="repo root (default: this checkout)")
    parser.add_argument("--date", default=None, help="today as YYYY-MM-DD (default: system date)")
    parser.add_argument("--out", default=None, help="output file (default: D:/RealityEngine/objective/checks/)")
    parser.add_argument("--ticket-days", type=int, default=TICKET_DAYS)
    parser.add_argument("--doc-days", default=DOC_DAYS, type=int)
    args = parser.parse_args(argv)
    root = Path(args.root) if args.root else Path(__file__).resolve().parents[2]
    today = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    tickets = ticket_proposals(root, today, days=args.ticket_days)
    docs = doc_proposals(root, today, days=args.doc_days)
    retired = retired_proposals(root)
    out = Path(args.out) if args.out else DEFAULT_OUT_DIR / f"stale_sweep_{today.isoformat()}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(today, tickets, docs, retired), encoding="utf-8")
    print(f"stale_sweep {today.isoformat()}: {len(tickets)} ticket proposals, "
          f"{len(docs)} doc proposals, {len(retired)} retired-wording hits -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
