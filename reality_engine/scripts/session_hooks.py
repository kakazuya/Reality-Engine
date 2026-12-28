"""Stop and PreCompact hooks for this project.

``stop`` blocks one stop while a job is stalled or waiting for a reply, while a finished job or a
failure still needs review or an ack, or while a job runs with no live ``job_watch wait`` recorded
(a job whose stall or wait has been acked needs no waiter).  When nothing else blocks, it blocks once if
the closing message names no next work (Owner's first rule, 22 Dec 2026: no agent sits idle).  It reads the
uncapped line list, so a review that ranks below the 12-line prompt cap still blocks.  It never
blocks twice (``stop_hook_active``), never in the Haiku doc loop, and it never waits itself.
``precompact`` prints what a summary must keep.  Every error exits 0: a hook must not break a
session.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import job_watch  # noqa: E402  (the hook runs as a script: its folder is the path)

KEEP = (
    "Keep in the summary: the exact next action, every running job and its id, uncommitted files, "
    "and each ruling Owner gave in this session. Write the next action into tasks/STATE.md if it is not there."
)
ARM_WAIT = "arm a wait: run `python reality_engine/scripts/job_watch.py wait` with run_in_background"

NEXT_LINE = re.compile(r"^[\W_]*(?:next(?: work| step| action)?|blocked)\b[\W_]*:?[\W_]*(?!none\b|nothing\b|no\b|n/a)\w.{14,}", re.I | re.M)


def last_message(payload: dict) -> str:
    """Closing text of the turn: from the payload, else from the end of the transcript."""
    if payload.get("last_assistant_message"):
        return str(payload["last_assistant_message"])
    path = payload.get("transcript_path")
    if not path or not Path(path).is_file():
        return ""
    with open(path, "rb") as fh:
        fh.seek(max(0, os.path.getsize(path) - 400_000))
        tail = fh.read().decode("utf-8", "replace").splitlines()
    for line in reversed(tail):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("type") == "assistant" and not row.get("isSidechain"):
            content = (row.get("message") or {}).get("content") or []
            text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
            if text.strip():
                return text
    return ""


def open_work(root: Path | None = None, limit: int = 5) -> list[str]:
    """Top open tickets, most urgent and newest first, from the committed ticket file."""
    path = (root or Path(__file__).resolve().parents[2]) / "tasks" / "TASKS.md"
    if not path.is_file():
        return []
    found = re.findall(r"^- (T-(\d+)) \| (OPEN|DOING)[^|]*\| (P\d) \| ([^|]+)", path.read_text(encoding="utf-8"), re.M)
    found.sort(key=lambda row: (row[3], -int(row[1])))
    return [f"{row[0]} ({row[3]}, {row[2]}): {row[4].strip()[:110]}" for row in found[:limit]]


def idle_output(message: str, tickets: list[str]) -> str:
    """Block a stop whose closing message does not name the next work. An empty message is unknown, so it passes."""
    if not message.strip() or NEXT_LINE.search(message):
        return ""
    return _block(
        "Owner's first rule (22 Dec 2026): no agent sits idle. Your closing message names no next work. Pick the next "
        "useful work toward the project's goal from tasks/STATE.md, the gaps you just found, or the tickets below, and "
        "do it now. If work is already running, do other work beside it. Your permissions and the Never list in "
        "tasks/RULINGS.md still hold. If you were briefed by another agent, stay inside that brief and report to it. "
        "Stop only to spend over $2, to delete something not backed up, or for access only Owner has. End with a "
        "line 'Next: <work and how it starts>' or 'Blocked: <what only Owner can give>' (also listed in tasks/DAILY_MEETING.md; do not ask him now).\nOpen tickets:\n"
        + "\n".join(tickets)
    )


def stop_output(payload: dict, lines: list[str], live_work: bool = False, waiter: bool = False,
                ops: list[str] | None = None) -> str:
    if payload.get("stop_hook_active") or os.environ.get("DOC_REVIEW_LOOP"):
        return ""
    stalled = [line for line in lines if line.startswith("STALLED")]
    if stalled:
        return _block("A job has stalled; check it before stopping:\n" + "\n".join(stalled))
    waiting = [line for line in lines if line.startswith("WAITING")]
    if waiting:
        return _block("A worker is waiting for a reply; answer or ack it before stopping:\n" + "\n".join(waiting))
    review = [line for line in lines if line.startswith(("FINISHED, NEEDS REVIEW", "ENDED BADLY"))]
    if review:
        return _block("review or ack these before stopping:\n" + "\n".join(review))
    if live_work and not waiter:
        return _block(ARM_WAIT)
    if ops:   # T-241 ops gate: Owner's 24 Nov operating rules (heartbeat, hy4 always on, no idle reportee, quota pace)
        return _block("Owner's operating rules are breached; act on these before stopping:\n" + "\n".join(ops))
    return ""


def _block(reason: str) -> str:
    return json.dumps({"decision": "block", "reason": reason})


def _ledger(transcript: str | None) -> None:
    """Run ledger (Owner 11 Nov): at every stop, record this session's tool calls and every worker job.

    One hidden child, no shell: CREATE_NO_WINDOW only.  DETACHED_PROCESS (or a shell) made each python child open its
    own console window, a pop-up on the MSI screen at every stop (Owner 11 Nov).  Failures go to the ledger log."""
    import subprocess

    root = Path(__file__).resolve().parents[2]
    log = Path("D:/RealityEngine/ledger/ingest.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "reality_engine.scripts.run_ledger", "ingest-hook"] + ([transcript] if transcript else [])
    with log.open("a", encoding="utf-8") as fh:
        subprocess.Popen(cmd, cwd=root, stdout=fh, stderr=fh, stdin=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        if args[:1] == ["precompact"]:
            print(KEEP)
        elif args[:1] == ["stop"]:
            payload = json.loads(sys.stdin.read() or "{}")
            _ledger(payload.get("transcript_path"))
            if not (payload.get("stop_hook_active") or os.environ.get("DOC_REVIEW_LOOP")):
                lines = job_watch.status(limit=None)
                live_work = job_watch.live_jobs(skip_acked=True) or job_watch.live_registered()
                import ops_gate  # noqa: PLC0415
                output = stop_output(payload, lines, live_work, job_watch.waiter_alive(), ops_gate.cached_check())
                output = output or idle_output(last_message(payload), open_work())
                if output:
                    print(output)
    except Exception as exc:
        print(f"session_hooks: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
