"""The one evening command of the January live test, after the 20:00 daily ingest (T-266).

    python -B -m reality_engine.scripts.january_daily

Steps, each with its receipt: results filings (daily_results), BSE corporate actions of the last days, the price side
file (price_tail), the release table (build_first_release), the results calendar. A step that fails is named, its
output keeps its old data-through date (readers refuse it once it is too old), the steps that need it do not run, the
patrol row says so and the exit code is 1. The live databases are only read, except results_xbrl.db by daily_results.
"""

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

from reality_engine import config as cfg
from reality_engine.research import freshness
from reality_engine.scripts import daily_originals as originals
from reality_engine.scripts.daily_guard import NO_WINDOW, atomic, lock

ROOT = Path(__file__).resolve().parents[2]
HOME = Path(os.environ.get("REALITY_JANUARY_HOME", r"D:\RealityEngine\controller\january_daily"))
CALENDAR_OUT = Path(os.environ.get("REALITY_CALENDAR_OUT", r"D:\RealityEngine\results_calendar"))
BSE_ACTIONS = ("https://api.bseindia.com/BseIndiaAPI/api/DefaultData/w?scripcode=&Fdate={a:%Y%m%d}&Purposecode="
               "&TDate={b:%Y%m%d}&ddlcategorys=E&ddlindustrys=&segment=0&strSearch=S")
ACTIONS_FROM = dt.date(2026, 12, 23)  # the last hand fetch covered 22 December
ACTIONS_OVERLAP = 7
STEP_SECONDS = 3600


def module(name: str, *args: str) -> list[str]:
    return [sys.executable, "-B", "-m", f"reality_engine.scripts.{name}", *args]


#: (name, command, steps that must have succeeded first)
STEPS = (
    ("results_filings", module("daily_results"), ()),
    ("bse_actions", module("january_daily", "--bse-actions"), ()),
    ("price_side_file", module("price_tail", "build"), ("bse_actions",)),
    ("release_table", module("build_first_release"), ("results_filings", "price_side_file")),
    ("results_calendar", module("results_calendar", "refresh", "--out", str(CALENDAR_OUT)), ("release_table",)),
)


def actions_window(folder: Path, today: dt.date) -> tuple[dt.date, dt.date]:
    held = [dt.date.fromisoformat(p.stem.split("_")[-1]) for p in folder.glob("daily_*.json")]
    start = max(held) - dt.timedelta(days=ACTIONS_OVERLAP) if held else ACTIONS_FROM
    return max(start, ACTIONS_FROM), today


def bse_actions(exchange, folder: Path, today: dt.date, *, reconcile=False) -> int:
    """BSE's corporate actions with an ex-date in the last days, beside the files the full rebuild reads."""
    start, end = (ACTIONS_FROM, today) if reconcile else actions_window(folder, today)
    body = exchange.request(BSE_ACTIONS.format(a=start, b=end), "https://www.bseindia.com/")
    rows = json.loads(body)
    if not isinstance(rows, list) or not all("scrip_code" in r and "Purpose" in r for r in rows):
        raise ValueError("BSE corporate actions: unexpected reply")
    originals.preserve(exchange.home, body)
    folder.mkdir(parents=True, exist_ok=True)
    # One replaceable view of the entire January trial. Raw replies remain content-addressed.
    target = "january_reconciled.json" if reconcile else f"daily_{start}_{end}.json"
    atomic(folder / target, rows)
    return len(rows)


def run_step(command: list[str], log: Path) -> tuple[int, str]:
    """Exit code and the last line printed."""
    with log.open("wb") as out:
        try:
            code = subprocess.run(command, cwd=ROOT, stdout=out, stderr=out, timeout=STEP_SECONDS,
                                  creationflags=NO_WINDOW, check=False,
                                  env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}).returncode
        except subprocess.TimeoutExpired:
            return -1, f"timeout after {STEP_SECONDS} s"
    lines = [x.strip() for x in log.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    return code, lines[-1][:200] if lines else ""


def tell_patrol(state: str, failed: list[str], note: str) -> None:
    row = {"job": "january-daily", "area": "daily-ingest", "owner": "january-daily", "state": state,
           "numbers": {"failed_steps": len(failed)}, "next": note[:200]}
    if state == "failed":
        row["blocker"] = ("failed: " + ", ".join(failed))[:180]
    subprocess.run([sys.executable, "-I", "-B", str(ROOT / "reality_engine/scripts/patrol.py"), "put", "--machine",
                    "PC"], input=json.dumps(row).encode(), capture_output=True, check=False, timeout=30,
                   creationflags=NO_WINDOW)


def run(home: Path, steps=STEPS, execute=run_step, report=tell_patrol, now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now()
    folder = home / "runs" / f"{now:%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    atomic(home / "last.json", {"at": now.isoformat(timespec="seconds"), "ok": False, "state": "running"})
    done: dict[str, dict] = {}
    for name, command, needs in steps:
        blocked = [n for n in needs if not done[n]["ok"]]
        if blocked:
            done[name] = {"step": name, "ok": False, "ran": False, "why": "not run: " + ", ".join(blocked) + " failed"}
        else:
            began = dt.datetime.now()
            try:
                code, last = execute(command, folder / f"{name}.log")
            except OSError as exc:
                code, last = -1, f"{type(exc).__name__}: {exc}"
            done[name] = {"step": name, "ok": code == 0, "ran": True, "exit": code, "why": last,
                          "seconds": round((dt.datetime.now() - began).total_seconds())}
        atomic(folder / f"{name}.json", done[name])
        print(json.dumps(done[name]), flush=True)
    failed = [n for n, r in done.items() if not r["ok"]]
    first = next((f"{n}: {done[n]['why']}" for n in failed), "all steps done")
    atomic(home / "last.json", {"at": now.isoformat(timespec="seconds"), "ok": not failed, "failed": failed,
                                "steps": done})
    report("failed" if failed else "done", failed, first)
    return 1 if failed else 0


def main(argv=None) -> int:
    if sys.stdout is None:
        sys.stdout = sys.stderr = open(os.devnull, "w")  # noqa: SIM115 - pythonw process streams
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bse-actions", action="store_true", help="only that step (used by the run itself)")
    args = parser.parse_args(argv)
    HOME.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now()
    if args.bse_actions:
        exchange = originals.Exchange(HOME, now.date(), now)
        print(bse_actions(exchange, cfg.raw_dir("raw_market") / "bse_corpact", now.date(), reconcile=True), "actions")
        sync = originals.sync(HOME, originals.DEFAULT_REMOTE, now.date())
        if sync["pending"]:
            print("BSE originals pending confirmation:", sync["pending"])
            return 1
        return 0
    with lock(HOME / "run.lock"):
        try:
            freshness.due_sessions(now)
        except freshness.Stale as exc:
            atomic(HOME / "last.json", {"at": now.isoformat(), "ok": False,
                                        "failed": ["exchange_calendar"], "why": str(exc)})
            tell_patrol("failed", ["exchange_calendar"], str(exc))
            return 1
        return run(HOME)


if __name__ == "__main__":
    sys.exit(main())
