"""SessionStart hook: put the active policy, rulings, live state and ticket card into
every session, also after compaction.

The SessionStart preview shows only the first 2 KB, so the active policy block with
the never-cut Never list leads. Claude Code caps hook output at 10,000 characters;
rulings are never cut either.  STATE's ``## Now`` and ``## Next action`` follow whole
when they fit; over the cap only their headings and a pointer to tasks/STATE.md or
the project_state() tool print, because full state already lives there.  The ticket
card and decision headings are added only while the total is under ``LIMIT``.  When
RULINGS.md is over its own 8,000-character budget the warning line says so, and every
ruling still prints: a silent cut of a ruling is what this hook must never do.  The
tracker file itself is not loaded.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))  # run as a file or with -I, the package is not importable otherwise
PC_ROOT = Path("C:/Users/user1/Downloads/Info_Diffusion_Model")
LOG = Path(r"D:\RealityEngine\plans\DECISION_LOG.md")
LIMIT = 9800
RULINGS_BUDGET = 8000
WHOLE = ("Now", "Next action")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as exc:
        return f"UNREADABLE {path}: {exc}"


def _live_state() -> dict[str, Any]:
    """project_context.state(), and never a hook that dies on its own import."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        from reality_engine.scripts import project_context

        return project_context.state(ROOT)
    except Exception as exc:
        return {"sections": {}, "dropped": [], "chars": 0,
                "card": f"project state unavailable: {exc}"[:600]}


#: Legacy clone guard on Velo. The PC is the current master (docs/COMMAND_STRUCTURE.md).
#: Sessions opened in a stale clone loaded old rules and retired MCP servers, so the hook says so first.
CANONICAL = {"USER5": r"C:\Windows_T3"}


def wrong_checkout(root: Path = ROOT, host: str | None = None) -> str:
    """A warning when this session runs outside the machine's canonical checkout; empty otherwise."""
    import os
    import platform

    name = (host or os.environ.get("COMPUTERNAME") or platform.node()).upper()
    want = CANONICAL.get(name)
    if not want or root.resolve().is_relative_to(Path(want).resolve()):
        return ""
    return (f"# WRONG CHECKOUT: this session runs in {root}. On {name} work only under {want}. "
            "This copy is outside the approved workspace. Use the PC handoff for live state.")


def recent_decisions(text: str, count: int = 5) -> list[str]:
    """The last few decision headings; the entries stay in the log."""
    return re.findall(r"^## .*$", text, flags=re.M)[-count:]


def due_ideas(text: str, today: str | None = None) -> list[str]:
    """Ideas in tasks/IDEA_BOX.md that are still open and whose review date has passed (Owner, 12 Nov: ideas must be
    re-read at their trigger and proposed for promotion, never left to sit)."""
    import datetime
    import re

    day = today or datetime.date.today().isoformat()
    out: list[str] = []
    for block in re.split(r"\n(?=## I-\d+)", text):
        head = re.match(r"## (I-\d+): (.+)", block)
        due = re.search(r"Review trigger:.*?review by (\d{4}-\d{2}-\d{2})", block)
        status = re.search(r"Status: (\S+)", block)
        if not head or not due or not status or status.group(1) not in ("parked", "next"):
            continue
        if due.group(1) <= day:
            stage = re.search(r"stage `([^`]+)`", block)
            out.append(f"- {head.group(1)} {head.group(2)} (stage {stage.group(1) if stage else '?'}, "
                       f"due {due.group(1)})")
    return out


JOURNAL_LINES = 0
JOURNAL_LINE_CHARS = 110


def latest_journal(text: str, lines: int = JOURNAL_LINES) -> str:
    """Pointer to the newest tasks/JOURNAL.md entry plus its first carry-forward lines (Owner, 13 Nov: every session
    reads the latest journal entry).  Entries are ``## <date> ...`` blocks, newest first; the carry-forward lines are
    the bullets under ``Carry forward:``.  Kept short: the hook output is capped at 10,000 characters."""
    head = re.search(r"^## .+$", text, flags=re.M)
    if not head:
        return ""
    block = text[head.start():]
    nxt = re.search(r"^## ", block[3:], flags=re.M)
    block = block[: nxt.start() + 3] if nxt else block
    carry = re.search(r"Carry forward:\s*\n((?:\s*- .*\n?)+)", block)
    bullets = [b.strip()[:JOURNAL_LINE_CHARS] for b in (carry.group(1).splitlines() if carry else []) if b.strip()][:lines]
    return "\n".join([f"# Journal: read the latest entry of tasks/JOURNAL.md first ({head.group(0)[3:].strip()[:60]})"]
                     + bullets)


def policy_block(root: Path | None = None, role: str = "planning", machine: str | None = None,
                 provider: str | None = None, limit: int = 1500) -> str:
    """Active policy show for this reader, from the checked-out policy register."""
    root = Path(root or ROOT)
    path = root / "reality_engine" / "scripts" / "policy.json"
    if not path.is_file():
        return ""
    try:
        from reality_engine.scripts import policy
        machine = machine or policy.host_machine()
        text = policy.show_text(policy.load(path), role=role, machine=machine, provider=provider, limit=limit)
    except Exception as exc:
        try: return policy.broken(exc)
        except Exception: return f"POLICY REGISTER BROKEN: {' '.join(str(exc).split())}"[:400]
    command = f"policy.py show --role {role}" + (f" --machine {machine}" if machine else "") + (
        f" --provider {provider}" if provider else "")
    return f"# Policy in force (python -I -B reality_engine/scripts/{command})\n{text}"


def handoff() -> str:
    """Small, read-only orientation for a fresh T3 thread on the master PC."""
    if ROOT != PC_ROOT.resolve() or Path.cwd() != ROOT:
        raise ValueError(f"Expected {PC_ROOT}, got script root {ROOT} and working directory {Path.cwd()}")
    tasks = ROOT / "tasks"
    if not (tasks / "RULINGS.md").read_text(encoding="utf-8").strip():
        raise ValueError("Empty RULINGS.md")
    state = (tasks / "STATE.md").read_text(encoding="utf-8")
    sections = re.split(r"^## ", state, flags=re.M)
    if any(line.strip() and not line.startswith("# ") for line in sections[0].splitlines()):
        raise ValueError("Move unsectioned STATE text into Now or Next action")
    current = []
    for name in WHOLE:
        matches = [s.partition("\n")[2].strip() for s in sections[1:]
                   if s.partition("\n")[0].strip() == name]
        if len(matches) != 1 or not matches[0]:
            raise ValueError(f"Expected one non-empty STATE section named {name}")
        current.append(f"## {name}\n{matches[0]}")
    journal = (tasks / "JOURNAL.md").read_text(encoding="utf-8")
    entries = re.split(r"^## ", journal, maxsplit=2, flags=re.M)
    if len(entries) < 2 or not re.match(r"\d{4}-\d{2}-\d{2}\b", entries[1]):
        raise ValueError("No dated first journal entry")
    parts = [f"Project root {ROOT}", *current, "## Latest journal entry\n" + entries[1].strip()]
    block = policy_block(ROOT)
    if block:
        parts.append(block)
    return "\n\n".join(parts)


def build() -> str:
    # The SessionStart preview shows only the first 2 KB, so the active policy (Never list first) leads.
    # Rulings are never cut.  When full STATE sections would push the hook over its cap,
    # their bodies stay in tasks/STATE.md / project_state() and only a pointer is printed.
    parts: list[str] = []
    warning = wrong_checkout()
    if warning:
        parts.append(warning)
    block = policy_block(ROOT)
    if block:
        parts.append(block)
    rulings = _read(ROOT / "tasks" / "RULINGS.md")
    ideas = due_ideas(_read(ROOT / "tasks" / "IDEA_BOX.md"))
    if len(rulings) > RULINGS_BUDGET:
        over = len(rulings) - RULINGS_BUDGET
        parts.append(f"RULINGS.md is {over} chars over its 8,000 budget: Opus must shorten it")
    parts.append(rulings)
    journal = latest_journal(_read(ROOT / "tasks" / "JOURNAL.md"))
    live = _live_state()
    dropped = list(live["dropped"])
    card = live.get("card") or ""
    pointer = next(
        (line for line in card.splitlines() if line.startswith("More:")),
        card.splitlines()[0][:120] if card.splitlines() else "",
    )
    state_pointer = "READ tasks/STATE.md before acting (hook cap)."

    def size(items: list[str]) -> int:
        return len("\n\n".join(items))

    def add_if_fits(text: str) -> bool:
        if size(parts + [text]) <= LIMIT:
            parts.append(text)
            return True
        return False

    # Reserve room for the STATE headings and the ticket-card pointer before optional prose.
    reserved = len("\n\n") * 3 + sum(
        len(f"## {name}\n{state_pointer}") for name in WHOLE if live["sections"].get(name)
    ) + len(pointer)
    if journal and size(parts + [journal]) + reserved <= LIMIT:
        parts.append(journal)
    else:
        if journal:
            dropped.append("Journal pointer")
    for name in WHOLE:
        body = live["sections"].get(name)
        if not body:
            continue
        full = f"## {name}\n{body}"
        if size(parts + [full]) + reserved - len(f"## {name}\n{state_pointer}") - 2 <= LIMIT:
            parts.append(full)
        else:
            parts.append(f"## {name}\n{state_pointer}")
            dropped.append(name)
    for name, body in live["sections"].items():
        if name in WHOLE:
            continue
        add_if_fits(f"## {name}\n{body}") or dropped.append(name)
    if ideas:
        block = "# Ideas due for review in tasks/IDEA_BOX.md\n" + "\n".join(ideas)
        if size(parts + [block]) + len(pointer) + 2 <= LIMIT:
            parts.append(block)
        else:
            dropped.append("ideas")
    if card:
        if size(parts + [card]) + len("\n\n") <= LIMIT:
            parts.append(card)
        elif pointer:
            parts.append(pointer)
            dropped.append("ticket card details")
    heads = recent_decisions(_read(LOG))
    if heads:
        block = "# Latest decisions, full entries in the decision log\n" + "\n".join(heads)
        if not add_if_fits(block):
            dropped.append("decision headings")
    footer = "More state: project_state() tool or tasks/STATE.md"
    if dropped and size(parts + [footer]) <= LIMIT:
        parts.append(footer)
    return "\n\n".join(parts)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    if sys.argv[1:] == ["--handoff"]:
        try:
            print(handoff())
        except (OSError, ValueError) as exc:
            print(f"READ ONLY. Handoff unavailable. {exc}", file=sys.stderr)
            sys.exit(2)
    elif len(sys.argv) == 1:
        print(build())
    else:
        sys.exit("Expected no arguments or --handoff")
