"""Control room: one self-contained HTML page with where the whole project stands (Shivam 9 Dec 2026).

The page is a renderer only. Every number in it is read at build time from the records the project already keeps:

  tasks/control_room_stages.json         hand-kept stage map, reading gates, decisions waiting for Shivam
  tasks/tickets.jsonl                    ticket board (task_board)
  .scratch/promotable-trading-strategy/  strategy map tickets 01-10 (main checkout only)
  D:/RealityEngine/ledger/ledger.db      run ledger (every model run)
  D:/RealityEngine/control_room/events.jsonl  append-only log of database edits, swaps, merges (``log`` below)
  D:/RealityEngine/t3_wf08/db_audit/findings.csv  data audit findings
  tasks/efficiency/worker_reviews.jsonl  worker verdicts
  tasks/DATA_INVENTORY.md                store row counts (generated daily)
  git log                                commits of the last 7 days

    python -m reality_engine.scripts.control_room build            # writes reports/control_room/control_room.html
    python -m reality_engine.scripts.control_room build --sync     # ... and copies it to Drive (rclone gdrive:)
    python -m reality_engine.scripts.control_room log --kind db_edit --what "swapped obs_ar_fy27.db <- r8" \
        --store obs_ar_fy27.db --ticket T-242 --by Claude              # every store edit, swap, rebuild or merge

The heartbeat rebuilds and syncs it every run. Drive's own viewer shows HTML as text, so the phone copy is the
claude.ai artifact the heartbeat republishes from the same file.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sqlite3
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
STAGES = REPO / "tasks" / "control_room_stages.json"
TICKETS = REPO / "tasks" / "tickets.jsonl"
MAP_DIR = REPO / ".scratch" / "promotable-trading-strategy" / "issues"
REVIEWS = REPO / "tasks" / "efficiency" / "worker_reviews.jsonl"
INVENTORY = REPO / "tasks" / "DATA_INVENTORY.md"
LEDGER = Path("D:/RealityEngine/ledger/ledger.db")
EVENTS = Path("D:/RealityEngine/control_room/events.jsonl")
FINDINGS = Path("D:/RealityEngine/t3_wf08/db_audit/findings.csv")
OUT = REPO / "reports" / "control_room" / "control_room.html"
DRIVE_DEST = "gdrive:InfoDiffusion_archive/control_room/control_room.html"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def tickets() -> dict[str, Any]:
    rows = _read_jsonl(TICKETS)
    board, counts = [], Counter()
    for r in rows:
        head, _, rest = str(r.get("status", "")).partition(" ")
        counts[head] += 1
        if head in {"OPEN", "DOING", "LOOKING"}:
            board.append({"id": r.get("id"), "state": head, "owner": rest if len(rest) < 30 else "",
                          "priority": r.get("priority", ""), "title": r.get("title", ""),
                          "opened": r.get("opened", ""), "accept": r.get("accept", "")})
    order = {"DOING": 0, "LOOKING": 1, "OPEN": 2}
    board.sort(key=lambda t: (order.get(t["state"], 9), t["priority"] or "P9", t["id"] or ""))
    return {"counts": dict(counts), "board": board}


def map_tickets() -> list[dict[str, str]]:
    out = []
    for f in sorted(MAP_DIR.glob("*.md")) if MAP_DIR.exists() else []:
        text = f.read_text(encoding="utf-8")
        field = lambda k: (re.search(rf"\*\*{k}:\*\*\s*(.*)", text) or [None, ""])[1].strip()  # noqa: E731
        title = (re.search(r"^# (.*)", text, re.M) or [None, f.stem])[1]
        gist = (re.search(r"^Gist:\s*(.*)", text, re.M) or [None, ""])[1]
        out.append({"title": title, "status": field("Status"), "mode": field("Mode"),
                    "assignee": field("Assignee"), "blocked": field("Blocked by"), "gist": gist})
    return out


def ledger_runs(limit: int = 40) -> dict[str, Any]:
    if not LEDGER.exists():
        return {"recent": [], "by_model_7d": {}}
    con = sqlite3.connect(f"file:{LEDGER.as_posix()}?mode=ro", uri=True)
    try:
        recent = [dict(zip(("kind", "ticket", "title", "model", "started", "seconds", "outcome"), r)) for r in
                  con.execute("SELECT kind, ticket, title, model, started_at, seconds, outcome FROM run "
                              "ORDER BY started_at DESC LIMIT ?", (limit,))]
        since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).isoformat()
        by_model = dict(con.execute("SELECT COALESCE(model,'?'), COUNT(*) FROM run WHERE started_at >= ? "
                                    "GROUP BY 1 ORDER BY 2 DESC", (since,)).fetchall())
    finally:
        con.close()
    return {"recent": recent, "by_model_7d": by_model}


def findings() -> list[dict[str, str]]:
    if not FINDINGS.exists():
        return []
    with FINDINGS.open(encoding="utf-8", newline="") as fh:
        return [{k: r.get(k, "") for k in ("id", "severity", "category", "store", "rows_affected", "share_pct",
                                           "changes_backtest", "rebuild_type", "what_wrong", "fix_one_line")}
                for r in csv.DictReader(fh)]


def inventory() -> dict[str, Any]:
    if not INVENTORY.exists():
        return {"generated": "", "tables": []}
    text = INVENTORY.read_text(encoding="utf-8")
    gen = (re.search(r"Generated (.*?) by", text) or [None, ""])[1]
    tables = []
    for m in re.finditer(r"^\| ([\w.]+\.db) \| `([^`]+)` \| ([\d,]+) \| (\w+) \|", text, re.M):
        tables.append({"db": m[1], "table": m[2], "rows": int(m[3].replace(",", "")), "documented": m[4]})
    return {"generated": gen, "tables": tables}


def commits(days: int = 7) -> list[dict[str, str]]:
    try:
        out = subprocess.run(["git", "-C", str(REPO), "log", f"--since={days} days ago", "--date=iso-strict",
                              "--format=%h\x1f%ad\x1f%s"], capture_output=True, text=True, encoding="utf-8",
                             timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        h, at, subject = (line.split("\x1f") + ["", ""])[:3]
        tm = re.match(r"(T-\d+|No-ticket)", subject)
        rows.append({"hash": h, "at": at, "ticket": tm[1] if tm else "", "subject": subject})
    return rows


def models() -> dict[str, Any]:
    try:
        from reality_engine.scripts import harness_quota
        out = harness_quota.choose(Path.home() / ".t3" / "caches", dt.datetime.now(dt.timezone.utc))
        return {"verifier": out.get("pick"), "maker": out.get("maker"), "mode": out.get("mode"),
                "note": out.get("note")}
    except Exception as exc:  # the page must still build
        return {"error": str(exc)}


def collect() -> dict[str, Any]:
    stages = json.loads(STAGES.read_text(encoding="utf-8"))
    recent = commits()
    return {
        "built": dt.datetime.now(IST).strftime("%Y-%m-%d %H:%M IST"),
        "stages": stages, "tickets": tickets(), "map": map_tickets(), "runs": ledger_runs(),
        "events": _read_jsonl(EVENTS)[-60:][::-1], "findings": findings(), "inventory": inventory(),
        "commits": recent[:50], "commit_count": len(recent), "reviews": _read_jsonl(REVIEWS)[-12:][::-1], "models": models(),
    }


def render(data: dict[str, Any]) -> str:
    blob = json.dumps(data, ensure_ascii=False, default=str).replace("</", "<\\/")
    return "<!doctype html>\n" + TEMPLATE.replace("__DATA__", blob)


def build(sync: bool) -> Path:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(render(collect()), encoding="utf-8")
    print(f"control_room: wrote {OUT} ({OUT.stat().st_size // 1024} KB)")
    if sync:
        res = subprocess.run(["rclone", "copyto", str(OUT), DRIVE_DEST], capture_output=True, text=True)
        print("control_room: drive " + ("synced " + DRIVE_DEST if res.returncode == 0 else "FAILED " + res.stderr[-300:]))
    return OUT


def log_event(kind: str, what: str, store: str, ticket: str, by: str) -> None:
    EVENTS.parent.mkdir(parents=True, exist_ok=True)
    row = {"at": dt.datetime.now(IST).strftime("%Y-%m-%d %H:%M"), "kind": kind, "what": what, "store": store,
           "ticket": ticket, "by": by}
    with EVENTS.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print("control_room: logged", row)


TEMPLATE = (Path(__file__).with_name("control_room_template.html")).read_text(encoding="utf-8") \
    if Path(__file__).with_name("control_room_template.html").exists() else "__DATA__"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--sync", action="store_true", help="copy to Drive with rclone")
    lg = sub.add_parser("log")
    lg.add_argument("--kind", required=True, choices=["db_edit", "swap", "rebuild", "merge", "push", "backup",
                                                     "load", "run", "decision"])
    lg.add_argument("--what", required=True)
    lg.add_argument("--store", default="")
    lg.add_argument("--ticket", default="")
    lg.add_argument("--by", default="")
    a = ap.parse_args()
    if a.cmd == "build":
        build(a.sync)
    else:
        log_event(a.kind, a.what, a.store, a.ticket, a.by)


if __name__ == "__main__":
    main()
