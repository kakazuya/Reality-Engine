"""Starts the presentation reader again when its process died. No model, no window. See docs/DECK_READER.md ("Keeper").

A scheduled task on each laptop runs it every 10 minutes: ``pythonw -B deck_keep.py`` in the reader's folder.
It never starts a job that was stopped on purpose (STOP), held for a price (STOPPED.json), finished or never started,
and at most 3 times an hour, so a reader that dies at once is left for the patrol to report.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOUR, LIMIT, QUIET = 3600, 3, 300


def alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/fi", f"PID eq {int(pid)}", "/fo", "csv", "/nh"], capture_output=True, text=True,
                         timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return f'"{int(pid)}"' in out and out.strip().lower().startswith('"python')


def decide(root: Path, now: float, is_alive=alive) -> str:
    cap = root / "capture"
    if (root / "STOP").exists() or (cap / "STOP").exists() or (cap / "STOPPED.json").exists():
        return "stopped on purpose"
    try:
        s = json.loads((cap / "status.json").read_text(encoding="utf-8"))
        age = now - datetime.fromisoformat(s["at"]).timestamp()
        pid = int(s["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return "no readable status"
    if s.get("state") != "running":
        return "not running by its own word"
    if age < QUIET or is_alive(pid):
        return "alive"
    log = root / "keep.log"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    recent = [x for x in lines if x.split(" ", 1)[0].isdigit() and now - int(x.split(" ", 1)[0]) < HOUR]
    return "dies again and again" if len(recent) >= LIMIT else "start"


def main() -> None:
    now = time.time()
    if decide(HERE, now) != "start":
        return
    with (HERE / "keep.log").open("a", encoding="utf-8") as f:
        f.write(f"{int(now)} {datetime.now().astimezone().isoformat(timespec='seconds')} reader was dead, started again\n")
    python = str(Path(sys.executable).with_name("python.exe"))
    subprocess.run([python, "-X", "utf8", "-B", str(HERE / "deck_full_run.py"), "start"], cwd=HERE, timeout=120, check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


if __name__ == "__main__":
    main()
