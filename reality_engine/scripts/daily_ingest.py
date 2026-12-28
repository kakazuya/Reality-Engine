"""Append verified exchange sessions. Scheduled entry points remain disabled pending independent review."""

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack, closing
from itertools import pairwise
from pathlib import Path

from reality_engine.db.readonly import connect_ro

from . import daily_guard as guard
from . import daily_originals as originals
from . import load_latest_filings as filings
from .daily_checks import PARTLY, SOURCES, UNCOVERED, Day, database_for, require
from .daily_store import (
    REFRESH_FEEDS,
    Fetch,
    covering_tri_original,
    ingest,
    listing,
    mark_open,
    nse_tri_missing_window,
    open_conflicts,
    open_items,
    read_json,
    usable_for_cash,
    verification_issue,
)

ROOT = Path(__file__).resolve().parents[2]
HOME = Path(os.environ.get("REALITY_DAILY_INGEST_HOME", r"D:\RealityEngine\controller\daily_ingest")) / "receipts-v1"
DB = ROOT / "reality_engine/data/equity_intelligence.db"
REMOTE = os.environ.get("REALITY_DAILY_REMOTE", originals.DEFAULT_REMOTE)
CALENDAR_FILE = ROOT / "reality_engine/data/exchange_calendar.json"
PUBLISHED = dt.time(19, 30)
CALENDAR_WARN_DAYS = 15
PARTIAL_DAYS = 7  # how long an incomplete day is fetched again; after that it stays listed as open
RUN_SECONDS = 2400  # one deadline for a run and all its restarted workers
Report = Callable[[str, dict], bool]
RUNNING = "running.json"  # the feed the worker is inside, so the supervisor can name the one it killed
TIMED_OUT = "DAILY_TIMED_OUT"
TIMED_STEPS = "DAILY_TIMED_STEPS"  # feed key -> the step the guard killed it in
RESTARTS = 5
FILINGS_FEED = "latest_filings"
LATEST_FILINGS = True
FILINGS_RESERVE = 200  # seconds of that budget the fetch leaves for load and check
FILINGS_LIMIT = 150  # filings fetched per run; the rest wait for the next run
FILINGS_SECONDS = 600  # one budget per run for fetch, load and check
FILINGS_MAX_LAG = 2


def load_calendar(path: Path = CALENDAR_FILE) -> tuple[tuple[Day, ...], Day, str]:
    """Exchange holiday list as a dated data file: explicit sessions and their source."""
    data = json.loads(path.read_bytes())
    sessions = tuple(Day.fromisoformat(value) for value in data["sessions"])
    require(bool(sessions) and tuple(sorted(set(sessions))) == sessions, "invalid calendar")
    require(
        sessions[0] == Day(2026, 12, 22)
        and data.get("source")
        and data.get("retrieved")
        and data.get("covers_through") == str(sessions[-1]),
        "calendar source missing",
    )
    return sessions, sessions[-1], str(data["source"])


SESSIONS, THROUGH, CALENDAR_SOURCE = load_calendar()


def due(now: dt.datetime, calendar: tuple[Day, ...]) -> list[tuple[Day, Day]]:
    require(bool(calendar) and tuple(sorted(set(calendar))) == calendar, "invalid calendar")
    return [(prev, day) for prev, day in pairwise(calendar) if dt.datetime.combine(day, PUBLISHED) <= now]


def open_text(status: dict) -> list[str]:
    """Why the state is not good, in words, for the patrol row."""
    notes = []
    if status.get("error"):
        notes.append(str(status["error"]))
    for feed, days in (status.get("behind") or {}).items():
        reasons = {}
        for day in days:
            reason = status.get("verification_issues", {}).get(f"{feed}/{day}", "unverified")
            reasons.setdefault(reason, []).append(day)
        for reason, dates in reasons.items():
            unit = " per session" if len(dates) > 1 and reason.endswith(" held") else ""
            notes.append(f"{feed} {', '.join(dates)}: {reason}{unit}")
    for key, item in (status.get("incomplete") or {}).items():
        names = item.get("missing_names")
        why = f"{len(names)} names missing ({', '.join(names)})" if names else item.get("reason", "")
        if "seen" in item:
            why += f", {item['seen']} of {item['published']} read"
        if item.get("held", 0) > item.get("published", 0):
            why += f", {item['held']} held"
        notes.append(f"open {key}: {why}")
    if status.get("conflicts"):
        notes.append("conflicts: " + ", ".join(f"{k} {n}" for k, n in status["conflicts"].items()))
    if status.get("pending"):
        notes.append(f"Drive pending {status['pending']} files")
    if status.get("drive_error"):
        notes.append(f"Drive error {status['drive_error']}")
    notes.extend(status.get("unreadable") or [])
    if status.get("missed"):
        notes.append("last full run did not finish or report")
    latest = status.get("latest_filings")
    if isinstance(latest, dict) and not latest.get("ok", True):
        notes.append(f"latest filings {latest.get('day', '')}: {latest.get('reason', 'failed')}")
    return notes


def report(state: str, status: dict) -> bool:
    repaired = list(status.get("repaired") or [])
    row = {
        "job": "daily-ingest",
        "area": "daily-ingest",
        "owner": "daily-ingest",
        "state": state,
        "numbers": {
            "behind": len(status.get("behind") or {}),
            "not_covered": len(UNCOVERED),
            "partly_covered": len(PARTLY),
            "pending": int(status.get("pending") or 0),
            "pending_bytes": status.get("pending_bytes", 0),
            "incomplete": len(status.get("incomplete") or {}),
            "conflicts": sum((status.get("conflicts") or {}).values()),
            "repaired": len(repaired),
        },
        "not_checked": "not covered: " + ", ".join(UNCOVERED) + "; partly covered: " + ", ".join(PARTLY),
    }
    if state == "failed":
        why = "; ".join(open_text(status))
        row["blocker"] = "".join(c for c in str(why or "full run missing") if c.isprintable())[:180]
    notes = open_text(status)
    if status.get("warning"):
        notes.append("Drive backlog over 5 GB")
    if status.get("pending_bytes"):
        notes.append(f"Drive pending {int(status.get('pending') or 0)} files {status['pending_bytes']} bytes")
    if status.get("calendar_warning"):
        notes.append(str(status["calendar_warning"]))
    if repaired:
        notes.append("local original repaired: " + ",".join(repaired)[:120])
    if notes:
        row["next"] = "".join(c for c in "; ".join(notes) if c.isprintable())[:200]
    guard.step("patrol", 20)
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "reality_engine/scripts/patrol.py"), "put", "--machine", "PC"],
            input=json.dumps(row).encode(),
            capture_output=True,
            check=False,
            timeout=15,
            creationflags=guard.NO_WINDOW,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def filings_staging(home: Path) -> Path:
    return home / FILINGS_FEED / "staging.db"


def filings_receipt(home: Path, day: Day | str) -> Path:
    return home / "receipts" / FILINGS_FEED / f"{day}.json"


def filings_reason(receipt: dict) -> str:
    """One short reason for the status board and full.json."""
    if receipt.get("error"):
        return str(receipt["error"])
    check = receipt.get("check") if isinstance(receipt.get("check"), dict) else {}
    lines = check.get("lines") if isinstance(check.get("lines"), list) else []
    stale = [str(line) for line in lines if str(line).startswith("STALE")]
    return "check: " + ("; ".join(stale) if stale else "failed")


def filings_issue(home: Path, day: str) -> str | None:
    """None only when the latest filings receipt for the session passed fetch, load and check."""
    receipt = read_json(filings_receipt(home, day))
    if receipt is None:
        return f"no receipt for {day}"
    if not isinstance(receipt, dict) or (receipt.get("feed"), receipt.get("session")) != (FILINGS_FEED, str(day)):
        return "receipt mismatch"
    check = receipt.get("check") if isinstance(receipt.get("check"), dict) else {}
    if receipt.get("ok") is True and receipt.get("checks") == "passed" and check.get("ok") is True:
        return None
    return filings_reason(receipt)


def filings_failure(now: dt.datetime, home: Path, day: Day, reason: str) -> dict:
    result = {
        "feed": FILINGS_FEED,
        "session": str(day),
        "at": now.isoformat(timespec="seconds"),
        "checks": "failed",
        "ok": False,
        "fetch": {},
        "load": {},
        "check": {"ok": False, "lines": []},
        "error": reason[:400],
    }
    guard.atomic(filings_receipt(home, day), result)
    return result


def latest_filings_step(
    now: dt.datetime,
    db_path: Path,
    home: Path,
    download: Callable[[str], bytes | None],
    day: Day,
    *,
    limit: int = FILINGS_LIMIT,
    seconds: float = FILINGS_SECONDS,
    clock: Callable[[], float] | None = None,
) -> dict:
    """Fetch only new filings, load staged text, then check freshness; always writes its receipt."""
    clock = clock or time.monotonic
    deadline = clock() + seconds
    staging = filings_staging(home)
    ann = database_for(db_path, "bse_announcements")
    result: dict = {
        "feed": FILINGS_FEED,
        "session": str(day),
        "at": now.isoformat(timespec="seconds"),
        "checks": "failed",
        "ok": False,
        "fetch": {},
        "load": {},
        "check": {"ok": False, "lines": []},
        "error": "",
    }
    errors: list[str] = []
    expired = clock() >= deadline
    if expired:
        errors.append("deadline exceeded before fetch")
    else:
        try:
            filings.fetch_new(
                staging,
                db_path,
                ann,
                download,
                since=filings.SINCE,
                limit=limit,
                deadline=deadline - min(FILINGS_RESERVE, seconds / 3),
                clock=clock,
                checkpoint=lambda: guard.step("fetch latest filings", 120),
                stats=result["fetch"],
            )
        except Exception as exc:  # noqa: BLE001 - one failed stage is reported, not fatal to the run
            errors.append(f"fetch {type(exc).__name__}: {str(exc)[:120]}")
    if clock() >= deadline:
        if not expired:
            errors.append("deadline exceeded before load")
        expired = True
    else:
        try:
            guard.step("load latest filings", max(1.0, min(180.0, deadline - clock())))
            result["load"] = filings.load(
                staging, db_path, apply=True, deadline=deadline, clock=clock
            )
            if result["load"].get("deferred_documents"):
                errors.append(
                    f"deadline reached during load: {result['load']['deferred_documents']} documents deferred"
                )
                expired = True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"load {type(exc).__name__}: {str(exc)[:120]}")
    if clock() >= deadline:
        if not expired:
            errors.append("deadline exceeded before check")
    else:
        try:
            guard.step("check latest filings", max(1.0, min(120.0, deadline - clock())))
            ok, lines = filings.check(db_path, ann, FILINGS_MAX_LAG, now.date())
            result["check"] = {"ok": ok, "lines": lines}
        except Exception as exc:  # noqa: BLE001
            errors.append(f"check {type(exc).__name__}: {str(exc)[:120]}")
    result["error"] = "; ".join(errors)[:400]
    result["ok"] = not errors and result["check"].get("ok") is True
    result["checks"] = "passed" if result["ok"] else "failed"
    guard.atomic(filings_receipt(home, day), result)
    return result


def audit(db_path: Path, home: Path, days: list[tuple[Day, Day]], issues: dict | None = None) -> dict:
    """Feed-days not verified in the store: every due session, and an earlier refreshed day with a receipt."""
    behind = {}
    due_days = [day for _, day in days]
    with ExitStack() as stack:
        readers = {}
        for feed in SOURCES:
            target = database_for(db_path, feed)
            if target not in readers:
                try:
                    readers[target] = stack.enter_context(closing(connect_ro(str(target))))
                except Exception:  # noqa: BLE001 - a missing secondary store leaves its feeds behind
                    readers[target] = None
        for day in [prior for prior, _ in days[:1]] + due_days:
            for feed in SOURCES:
                if (
                    day not in due_days
                    and feed not in REFRESH_FEEDS
                    and not (home / "receipts" / feed / f"{day}.json").exists()
                ):
                    continue
                guard.step("audit " + feed, 120)  # a busy disk took over 20 s on 24 Dec for a 1 s check
                reader = readers[database_for(db_path, feed)]
                issue = "store unavailable" if reader is None else verification_issue(reader, home, feed, day)
                if issue:
                    behind.setdefault(feed, []).append(str(day))
                    if issues is not None:
                        issues[f"{feed}/{day}"] = issue
    return behind


def incomplete(home: Path, days: list[tuple[Day, Day]]) -> dict:
    """Every feed-day touched or marked that is not complete, however old."""
    keys = {(feed, str(day)) for pair in days for day in pair for feed in SOURCES}
    keys |= {(path.parent.name, path.stem) for path in listing(home / "open")}
    return {f"{feed}/{day}": item for feed, day in sorted(keys) if (item := open_items(home, feed, day))}


def verdict(
    now: dt.datetime, db_path: Path, home: Path, calendar: tuple[Day, ...], remote: str, finishing: bool = False
) -> dict:
    """The only place that decides success, from the state on disk as it is now.

    Evening run, morning check, look and patrol text all call this. Anything that cannot be read is a
    failure with its reason. `finishing` is the run asking about itself before it has written its record.
    """
    days = due(now, calendar)
    status: dict = {"unreadable": [], "calendar_expired": now.date() > THROUGH}

    def look_at(name: str, work: Callable[[], object], empty: object) -> object:
        try:
            return work()
        except Exception as exc:  # noqa: BLE001 - what cannot be read is not success
            status["unreadable"].append(f"cannot read {name}: {type(exc).__name__}")
            return empty

    status["verification_issues"] = {}
    if LATEST_FILINGS:
        target = str(days[-1][1] if days else calendar[0])
        issue = look_at("latest filings", lambda: filings_issue(home, target), "receipt unreadable")
        status["latest_filings"] = {"ok": issue is None, "day": target}
        if issue:
            status["latest_filings"]["reason"] = issue
    status["behind"] = look_at("the stores", lambda: audit(db_path, home, days, status["verification_issues"]), {})
    status["incomplete"] = look_at("receipts", lambda: incomplete(home, days), {})
    status["conflicts"] = look_at("conflicts", lambda: open_conflicts(home), {})
    status.update(look_at("the upload queue", lambda: originals.pending_summary(home, remote), {}))
    if not finishing:
        through = str(days[-1][1] if days else calendar[0])
        last = look_at("the run record", lambda: read_json(home / "full.json") or {}, {})
        status["missed"] = not (
            isinstance(last, dict) and last.get("through") == through and last.get("patrol") is True
        )
        if isinstance(last, dict):
            status.update({key: last[key] for key in ("drive_error", "repaired") if key in last})
    if status["calendar_expired"]:
        status["error"] = "exchange calendar expired"
    if not status["unreadable"] and not status.get("pending"):
        status.pop("drive_error", None)  # everything on disk is confirmed now
    status["success"] = not (
        status["behind"]
        or status["incomplete"]
        or status["conflicts"]
        or status.get("pending")
        or status["unreadable"]
        or status.get("missed")
        or status["calendar_expired"]
        or (LATEST_FILINGS and not status["latest_filings"]["ok"])
    )
    return status


def look(now: dt.datetime, db_path: Path, home: Path, calendar: tuple[Day, ...] = SESSIONS) -> dict:
    status = verdict(now, db_path, home, calendar, REMOTE)
    status |= {"not covered": UNCOVERED, "partly covered": PARTLY}
    days_left = (THROUGH - now.date()).days
    if 0 <= days_left <= CALENDAR_WARN_DAYS:
        status["calendar_warning"] = f"exchange calendar ends {THROUGH} ({days_left} days)"
        status["calendar_ends"] = str(THROUGH)
    return status


def step_key(feed: str, day: Day, home: Path) -> None:
    """Record the step about to run; refuse one the guard already had to stop in this run."""
    key = f"{feed}/{day}"
    if key in json.loads(os.environ.get(TIMED_OUT, "[]")):
        name = json.loads(os.environ.get(TIMED_STEPS, "{}")).get(key)
        raise ValueError("timed out; the guard stopped this feed" + (f" at {name}" if name else ""))
    guard.atomic(home / RUNNING, key)


def evening(
    now: dt.datetime,
    db_path: Path,
    home: Path,
    fetch: Fetch,
    send: Report,
    remote: str,
    only: set[str] | None = None,
    calendar: tuple[Day, ...] = SESSIONS,
    download: Callable[[str], bytes | None] | None = None,
) -> int:
    days = due(now, calendar)
    record = home / ("partial.json" if only else "full.json")
    status = {
        "at": now.isoformat(),
        "through": str(days[-1][1] if days else calendar[0]),
        "success": False,
        "not covered": UNCOVERED,
        "partly covered": PARTLY,
        "selected": sorted(only or SOURCES),
        "errors": {},
        "added": 0,
    }
    repaired_before = set(originals.repairs(home))
    guard.atomic(record, status)
    working = True if only else send("working", status)
    blocked_tri = False
    # Previous session of each calendar day, for the disclosure-feed refresh below.
    prev_of = {d: p for p, d in pairwise(calendar)}
    todo, planned = [], set()

    def again(feed: str, day: Day) -> bool:
        """Open and young enough to ask again, the same evening or a later one."""
        return (now.date() - day).days <= PARTIAL_DAYS and bool(open_items(home, feed, day))

    def has_receipt(feed: str, day: Day) -> bool:
        return (home / "receipts" / feed / f"{day}.json").exists()

    due_days = [day for _, day in days]
    today = due_days[-1] if due_days else None
    sessions = [days[0][0], *due_days] if days else []
    entries, sequence = [], iter(range(1_000_000))

    def fetch_with_window(key: str, day: Day) -> bytes:
        # A rolling response may already prove an older unreceipted session. Replay it
        # through the regular decoder, comparison, transaction and receipt writer.
        if (
            key == "nse_tri" and today and day < today
            and not has_receipt(key, day) and not open_items(home, key, day)
        ):
            body = covering_tri_original(db_path, home, day, today)
            if body is not None:
                return body
        return fetch(key, day)

    def add(group: int, kind: str, feed: str, day: Day, prior: Day) -> None:
        entries.append((group, -day.toordinal(), next(sequence), kind, feed, day, prior))

    # Today first, then the open days, then the closed ones.
    for prior, day in days:
        for feed in SOURCES:
            if only and feed not in only:
                continue
            add(0 if day == today else 1, "", feed, day, prior)
            if again(feed, day) and (feed, day) not in planned:
                planned.add((feed, day))
                add(0 if day == today else 1, " refetch", feed, day, prior)
    # If today's nse_tri receipt is complete but an earlier session in its 10-session window
    # is missing a value, re-read once today so the window fills itself without a manual run.
    if today is not None and "nse_tri" in SOURCES and (not only or "nse_tri" in only):
        if ("nse_tri", today) not in planned and has_receipt("nse_tri", today) and not open_items(home, "nse_tri", today):
            try:
                with closing(connect_ro(str(db_path))) as db:
                    missing_tri = nse_tri_missing_window(db, today)
            except Exception:  # noqa: BLE001 - handled by the feed run itself
                missing_tri = []
            if missing_tri:
                planned.add(("nse_tri", today))
                add(0, " refresh", "nse_tri", today, prev_of.get(today, today))
    # Disclosure feeds keep every session of the last seven days re-read each evening: new ids are
    # added, and a closed day stops after one page 1 when total and page 1 match the stored receipt.
    for feed in SOURCES:
        if feed not in REFRESH_FEEDS or (only and feed not in only):
            continue
        for day in sessions:
            age = (now.date() - day).days
            if age < 0 or age > PARTIAL_DAYS or (feed, day) in planned:
                continue
            prior = prev_of.get(day, day)
            if day == today:
                # The main read above is fresh; a complete receipt from an earlier run today is re-read.
                if has_receipt(feed, day) and not open_items(home, feed, day):
                    planned.add((feed, day))
                    add(0, " refresh", feed, day, prior)
                continue
            if open_items(home, feed, day):
                if again(feed, day):
                    planned.add((feed, day))
                    add(1, " refetch", feed, day, prior)
            elif not has_receipt(feed, day):
                if day not in due_days:  # a due day missing its receipt is fetched by its main read
                    planned.add((feed, day))
                    add(1, " refresh", feed, day, prior)
            else:
                planned.add((feed, day))
                add(2, " refresh", feed, day, prior)
    entries.sort(key=lambda item: item[:3])
    todo = [(kind, feed, day, prior) for _, _, _, kind, feed, day, prior in entries]
    # Marked before any work, so a read the deadline or a kill cuts off stays named as open.
    for kind, feed, day, _ in todo:
        if kind:
            mark_open(home, feed, day, "late read not finished")
    for kind, feed, day, prior in todo:
        try:
            step_key(feed + kind, day, home)
            if not kind and feed == "cash":
                with closing(connect_ro(str(db_path))) as db:
                    require(usable_for_cash(db, home, day), "NSE index pending")
            if not kind and feed == "bse_benchmarks":
                require(not blocked_tri, "previous benchmark session pending")
            status["added"] += ingest(
                database_for(db_path, feed),
                home,
                feed,
                day,
                prior,
                fetch_with_window,
                main_db=db_path,
                refresh=bool(kind),
                late=bool(kind) and day < now.date(),
                today=now.date(),
            )
        except Exception as exc:  # noqa: BLE001 - a broken feed must not stop unrelated sessions
            if feed == "bse_benchmarks" and not kind:
                blocked_tri = True
            status["errors"][f"{feed}/{day}"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    (home / RUNNING).unlink(missing_ok=True)
    repaired = [
        json.loads((home / "repairs" / name).read_bytes()).get("sha256", name)
        for name in originals.repairs(home)
        if name not in repaired_before
    ]
    if repaired:
        status["repaired"] = repaired
    if not only and LATEST_FILINGS:
        target = due_days[-1] if due_days else calendar[0]
        try:
            step_key(FILINGS_FEED, target, home)
            if download is None:
                download = originals.Exchange(home, now.date(), now).attachment
            result = latest_filings_step(now, db_path, home, download, target)
        except Exception as exc:  # noqa: BLE001 - a filings failure must not stop uploads or the report
            result = filings_failure(now, home, target, f"{type(exc).__name__}: {str(exc)[:120]}")
        (home / RUNNING).unlink(missing_ok=True)
        status["filings_step"] = result
        if not result.get("ok"):
            status["errors"][f"{FILINGS_FEED}/{target}"] = filings_reason(result)[:200]
    if not only:
        status.update(originals.sync(home, remote, now.date()))
        status["uploads"] = {key: status.get(key) for key in ("pending", "drive_error", "confirmed")}
    state = verdict(now, db_path, home, calendar, remote, finishing=True)
    status.update({k: v for k, v in state.items() if k != "success"})
    status["feeds"] = {
        feed: "behind"
        if feed in status["behind"]
        else "incomplete"
        if any(key.startswith(feed + "/") for key in status["incomplete"])
        else "complete"
        for feed in SOURCES
        if not only or feed in only
    }
    short = {k.split("/")[1]: v["missing_names"] for k, v in status["incomplete"].items() if "missing_names" in v}
    if short:
        status["missing_names"] = short
    good = state["success"] and not only and working
    if not only:
        status["patrol"] = send("done" if good else "failed", status)
        status["success"] = good and status["patrol"]
    guard.atomic(home / "attempts" / f"{now:%Y%m%d-%H%M%S-%f}.json", status)
    guard.atomic(record, status)
    print(json.dumps(status))
    return 0 if status["success"] else 1


def worker(args: list[str]) -> int:
    now = dt.datetime.now()
    try:
        if args[0] == "failure":
            state = look(dt.datetime.now(), DB, HOME) | {"error": args[1]}
            return 0 if report("failed", state) else 1
        if args[0] in ("check", "dry"):
            status = look(now, DB, HOME)
            print(json.dumps(status))
            good = status["success"]
            if args[0] == "check":
                good = report("done" if good else "failed", status) and good
            return 0 if good else 1
        with guard.lock(DB.parent / "ingestion_queue.lock"):
            exchange = originals.Exchange(
                HOME, now.date(), now, next((d for _, d in due(now, SESSIONS)[-1:]), None)
            )
            return evening(
                now,
                DB,
                HOME,
                exchange.fetch,
                report,
                REMOTE,
                set(args[1:]) or None,
                download=exchange.attachment,
            )
    except Exception as exc:  # noqa: BLE001 - report a failed worker before exit
        print(type(exc).__name__, str(exc)[:180])
        if args[0] != "dry" and len(args) == 1:
            report("failed", {"error": type(exc).__name__})
        return 1


def supervise_feeds(command: list[str], budget: int) -> tuple[int, int, str]:
    """A hung feed ends its worker. Start another that skips it, so the feeds behind it and the Drive
    upload still run; the skipped feed is filed under errors in that worker's receipt."""
    dead, steps, total = [], {}, 0
    (HOME / RUNNING).unlink(missing_ok=True)
    end = time.monotonic() + RUN_SECONDS
    try:
        while True:
            os.environ[TIMED_OUT] = json.dumps(dead)
            os.environ[TIMED_STEPS] = json.dumps(steps)
            rc, written, reason = guard.supervise(command, budget - total, max(1, end - time.monotonic()))
            total += written
            try:
                key = json.loads((HOME / RUNNING).read_bytes())
                (HOME / RUNNING).unlink()
            except (OSError, ValueError):
                return rc, total, reason
            stopped = reason.startswith("timeout") or (rc not in (0, 1) and reason != "write limit")
            spent = total >= budget - guard.HEADROOM or time.monotonic() >= end
            if not stopped or key in dead or len(dead) >= RESTARTS or spent:
                return rc, total, reason
            dead.append(key)
            if reason.startswith("timeout"):
                steps[key] = reason.removeprefix("timeout").strip()
    finally:
        os.environ.pop(TIMED_OUT, None)
        os.environ.pop(TIMED_STEPS, None)


def last_line(path: Path, start: int) -> str:
    """The last thing the worker printed after `start`, without paths or keys."""
    try:
        with path.open("rb") as log:
            log.seek(start if start <= path.stat().st_size else 0)
            lines = [line.strip() for line in log.read().decode("utf-8", "replace").splitlines() if line.strip()]
    except OSError:
        return ""
    text = lines[-1] if lines else ""
    text = re.sub(r"(?i)(key|token|secret|password|authorization|cookie)\b[\"']?\s*[=:].*", r"\1=...", text)
    text = re.sub(r"[A-Za-z]:[\\/][^'\"]*|\\\\[^'\"]*|https?://\S+", "<path>", text)
    text = re.sub(r"(?=[A-Za-z0-9_\-]*\d)[A-Za-z0-9_\-]{20,}", "...", text)
    return text[:120]


def run(args: list[str]) -> int:
    command = ["reality_engine.scripts.daily_ingest", "--worker", *args]
    os.environ["DAILY_LOG"] = str(HOME / "worker.log")
    if args[0] != "evening":
        return guard.supervise(command, seconds=180)[0]
    HOME.mkdir(parents=True, exist_ok=True)
    try:
        with guard.lock(HOME / "run.lock"):
            day = Day.today()
            meter = HOME / f"{day}-meter.json"
            used = json.loads(meter.read_bytes())["bytes"] if meter.exists() else 0
            require(type(used) is int and used >= 0, "invalid write meter")
            # A lost supervisor must not leave an unmetered retry. Reserve the balance before launching.
            if len(args) == 1:
                guard.atomic(HOME / "full.json", {"success": False})
            if used >= guard.LIMIT - guard.HEADROOM:
                return 2
            guard.atomic(meter, {"bytes": guard.LIMIT, "reserved": True})
            log = Path(os.environ["DAILY_LOG"])
            start = log.stat().st_size if log.exists() else 0
            rc, written, reason = supervise_feeds(command, guard.LIMIT - used)
            record = (read_json(HOME / "full.json") or {}) if len(args) == 1 else {}
            # A worker that finished left its patrol result; without one it crashed, whatever it returned.
            if len(args) == 1 and (rc not in (0, 1) or (rc and "patrol" not in record)):
                why = last_line(log, start)
                reason = reason or f"worker exited {rc}" + (f": {why}" if why else "")
                guard.atomic(HOME / "full.json", record | {"success": False, "error": reason})
                # This bounded failure record uses the reserved headroom.
                if used + written < guard.LIMIT - 1_000_000:
                    sent, extra, _ = guard.supervise([*command[:2], "failure", reason], seconds=25)
                    written += extra
                    if sent != 0:  # the child could not: a crash that also stops it must still be told
                        report("failed", {"error": reason})
            guard.atomic(meter, {"bytes": used + written + 8192, "measured": written, "reason": reason})
            return rc
    except BlockingIOError:
        return 3


def main(argv: list[str] | None = None) -> int:
    if sys.stdout is None:
        sys.stdout = sys.stderr = open(os.devnull, "w")  # noqa: SIM115 - pythonw process streams
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--worker"] and os.environ.get("DAILY_WATCH"):
        return worker(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only", help="comma-separated feed names, diagnostic only")
    opts = parser.parse_args(argv)
    selected = opts.only.split(",") if opts.only is not None else []
    if set(selected) - SOURCES.keys():
        parser.error("unknown feed")
    return run(["dry" if opts.dry_run else "evening", *selected])


if __name__ == "__main__":
    sys.exit(main())
