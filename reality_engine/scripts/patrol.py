"""Read compact job changes. See docs/COMMAND_STRUCTURE.md for the wire format."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import zlib

ROOT = {"PC": Path("D:/RealityEngine/controller"), "MSI": Path("D:/Eastern"),
        "HP": Path("C:/RE/Western")}
SSH = {"MSI": ("user2@192.0.2.1", "python"),
       "HP": ("user3@192.0.2.1", "C:/RE/subq-night-20261221/.venv/Scripts/python.exe")}
FIELDS = "job area owner machine thread state updated commit branch numbers next blocker not_checked report".split()
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}")
SECRET = re.compile(r"(?i)@|bearer |\bsk-|api[_-]?key|password|token=|account[_ -]?id|providerInstanceId|://[^/ ]+:")
FINAL = set("uploaded same_as skipped_title invalid_pdf http_404 http_410 drive_conflict verify_failed".split())


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode()


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.close()
            tmp.replace(path)
        finally:
            f.close()
            tmp.unlink(missing_ok=True)


def record(machine, job, state="working", **values):
    return dict.fromkeys(FIELDS, "") | dict(machine=machine, job=job, area=job, owner=machine,
        state=state, updated=datetime.now(timezone.utc).isoformat(timespec="seconds"), numbers={}) | values


def check(row):
    if set(row) != set(FIELDS) or row["machine"] not in ROOT or row["state"] not in (
            "working", "done", "failed", "blocked"):
        raise ValueError
    if any(not isinstance(row[k], str) or not row[k].isprintable() for k in FIELDS if k != "numbers"):
        raise ValueError
    if not all(NAME.fullmatch(row[k]) for k in ("job", "area", "owner")):
        raise ValueError
    if re.fullmatch(r"(?i)CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", row["job"].split(".")[0]):
        raise ValueError
    if datetime.fromisoformat(row["updated"]).tzinfo != timezone.utc:
        raise ValueError
    nums = row["numbers"]
    if not isinstance(nums, dict) or any(not NAME.fullmatch(k) or type(v) not in (int, float)
                                        or not math.isfinite(v) for k, v in nums.items()):
        raise ValueError
    if nums.get("expected_s", 1) <= 0 or len(encode(row)) > 1500 or SECRET.search(encode(row).decode()):
        raise ValueError
    return row


def tidy(row):
    """Trim a worker's record that is right but long, nested or in local time. Never accepts a secret."""
    if SECRET.search(encode(row).decode()):
        raise ValueError
    # A field left out or added is no failed job: fill it or drop it. State, machine and time must be there.
    row = dict.fromkeys(FIELDS, "") | {"numbers": {}} | {k: v for k, v in row.items() if k in FIELDS}
    row["area"], row["owner"] = row["area"] or row["job"], row["owner"] or row["machine"]
    row["state"] = "working" if row["state"] == "running" else row["state"]
    when = datetime.fromisoformat(row["updated"])
    if when.tzinfo is None:
        raise ValueError
    row["updated"] = when.astimezone(timezone.utc).isoformat(timespec="seconds")
    if isinstance(row["numbers"], dict):
        good = [(k, v) for k, v in row["numbers"].items()
                if NAME.fullmatch(k) and type(v) in (int, float) and math.isfinite(v)]
        row["numbers"] = dict(good[:12])
        if "expected_s" in dict(good):
            row["numbers"]["expected_s"] = dict(good)["expected_s"]
    for k in ("next", "blocker", "not_checked", "report"):
        if isinstance(row[k], str):
            row[k] = " ".join(row[k].split())[:160]
    return row


def reading(machine, job, raw):
    s, end = json.JSONDecoder().raw_decode(raw.strip())
    stopped = bool(raw.strip()[end:].strip()) or s["state"] == "stopped"
    f, b = s.get("filings", {}), s.get("batches", {})
    done = f.get("done", 0) + f.get("partial", 0)
    left = f.get("reading", 0) + f.get("new", 0)
    nums = dict(done=done, left=left, pages10=s.get("last_10_min", {}).get("pages", 0),
                quarantine=b.get("quarantined", {}).get("pages", 0), workers=s.get("workers_now", 0),
                valid=b.get("valid", {}).get("pages", 0), partial=f.get("partial", 0))
    state = "working"
    if stopped or s["state"] == "failed":
        state = "failed"
    elif s["state"] == "finished" and not left:
        state = "done"
    elif s["state"] != "not started":
        nums["expected_s"] = 1200
    return record(machine, job, state, numbers=nums, next=s["state"],
                  updated=datetime.fromisoformat(s["at"]).astimezone(timezone.utc).isoformat()
                  if s.get("at") else datetime.now(timezone.utc).isoformat(timespec="seconds"))


def readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.3))


def fetch(path):
    with readonly(path) as db:
        db.execute("pragma temp_store=memory")
        rows = db.execute("select result,count(*),max(time) from ledger group by result").fetchall()
        stage = db.execute("select coalesce(sum(stage),0) from exchange_state").fetchone()[0]
    counts = {k: n for k, n, _ in rows}
    pending = sum(n for k, n, _ in rows if k not in FINAL)
    refused = max(stage, counts.get("paused", 0))
    last = next((t for k, _, t in rows if k == "uploaded"), None)
    return record("HP", "fetch", "blocked" if refused else "working" if pending else "done",
                  numbers=dict(uploaded=counts.get("uploaded", 0), pending=pending,
                               refusals=refused, expected_s=1800),
                  next="last upload " + (last or "none"), blocker="exchange refusal" if refused else "")


def resources(machine):
    kernel = ctypes.windll.kernel32
    def sample():
        idle, system, user = (ctypes.c_ulonglong() for _ in range(3))
        if not kernel.GetSystemTimes(*(ctypes.byref(x) for x in (idle, system, user))):
            raise OSError
        return idle.value, system.value + user.value
    idle, total = sample()
    time.sleep(.5)
    i, t = sample()
    # MEMORYSTATUSEX starts with two DWORDs and seven 64-bit counters.
    mem = (ctypes.c_uint32 * 16)(64)
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(mem)):
        raise OSError
    return record(machine, "capacity", numbers=dict(cpu=round(100*(1-(i-idle)/max(t-total, 1))),
                  ram=mem[1], freeGB=shutil.disk_usage(ROOT[machine].anchor).free // 10**9))


def thread_status(thread):
    if not thread:
        return ""
    try:
        with readonly(Path.home()/".t3/userdata/statev2.sqlite") as db:
            row = db.execute("select status from orchestration_v2_projection_runs "
                             "where thread_id=? order by ordinal desc limit 1", (thread,)).fetchone()
            if not row:
                return ""
            if db.execute("select 1 from orchestration_v2_projection_runtime_requests "
                          "where thread_id=? and resolved_at is null limit 1", (thread,)).fetchone():
                return "waiting"
            if row[0] in ("completed", "cancelled", "failed", "interrupted"):
                # A lead whose worker is at work is waiting for it, not idle.
                return "running" if db.execute(
                    "select 1 from orchestration_v2_projection_subagents s where s.thread_id=? "
                    "and s.completed_at is null and (select r.status from orchestration_v2_projection_runs r "
                    "where r.thread_id=s.child_thread_id order by r.ordinal desc limit 1)='running' limit 1",
                    (thread,)).fetchone() else "idle"
            return "running" if row[0] == "running" else ""
    except sqlite3.Error:
        return ""


def watchdog_alert(report, now):
    try:
        if now - report.stat().st_mtime <= 600:
            return None
        reason = "report older than 10 minutes"
    except OSError:
        reason = "report unavailable"
    return record("PC", "resource-watchdog", "failed", blocker=reason)


def _parse_iso(value):
    if not isinstance(value, str):
        raise ValueError("time")
    when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError("naive time")
    return int(when.timestamp())


def _gap_slices(raw):
    if not isinstance(raw, list) or len(raw) > 100:
        raise ValueError("slices")
    out = []
    for item in raw:
        if isinstance(item, str):
            if not NAME.fullmatch(item):
                raise ValueError("slice")
            out.append((item, None, False))
        elif isinstance(item, dict):
            job, age = item.get("job"), item.get("age_seconds")
            if not isinstance(job, str) or not NAME.fullmatch(job):
                raise ValueError("slice job")
            if age is not None and (type(age) is not int or age < 0):
                raise ValueError("slice age")
            if "last_reported" in item and item["last_reported"] is not None:
                _parse_iso(item["last_reported"])
            proved = age is not None and age <= 1800
            if "proved_running" in item and (type(item["proved_running"]) is not bool or item["proved_running"] != proved):
                raise ValueError("slice proved")
            out.append((job, age, proved))
        else:
            raise ValueError("slice type")
    return out


def _slice_text(slices):
    parts = []
    for job, age, proved in slices:
        part = f"{job} last reported " + (f"{age}s" if age is not None else "unknown")
        if not proved:
            part += " not proved running"
        parts.append(part)
    return ", ".join(parts) if parts else "none"


def _gap_event(data):
    if not isinstance(data, dict) or data.get("state") != "back":
        raise ValueError("not back")
    lost_at, back_at = data.get("lost_at"), data.get("back_at")
    lost, back = _parse_iso(lost_at), _parse_iso(back_at)
    if back < lost:
        raise ValueError("back before lost")
    first = _parse_iso(data.get("first_miss", lost_at))
    if first > lost:
        raise ValueError("first after lost")
    if "gap_seconds" in data and (type(data["gap_seconds"]) is not int or data["gap_seconds"] < 0):
        raise ValueError("gap seconds")
    event_id = data.get("event_id", f"pc-gap-{lost}")
    if not isinstance(event_id, str) or not re.fullmatch(r"pc-gap-[0-9]+", event_id):
        raise ValueError("event id")
    slices = _gap_slices(data.get("slices", []))
    if "rule" in data and not isinstance(data["rule"], str):
        raise ValueError("rule")
    text = f"gap={int(back - lost)}s lost={lost_at} back={back_at} slices=" + _slice_text(slices)
    return {"id": event_id, "lost": lost, "back": back, "text": text[:240]}


def _gap_row(event):
    return check(record("HP", "pc-lost", "done", commit=event["id"],
                        updated=datetime.fromtimestamp(event["back"], timezone.utc).isoformat(timespec="seconds"),
                        numbers={"gap_seconds": int(event["back"] - event["lost"])}, next=event["text"]))


def _broken_row(marker):
    return check(record("HP", "pc-lost", "failed", commit="broken-" + str(marker)[:40],
                        blocker="gap record broken"))


def _safe_digest(value):
    try:
        return digest(value)
    except (TypeError, ValueError, OverflowError):
        return "unserializable"


def pc_events(path):
    """Valid HP gap events and broken-record markers from pc-lost.json; never raises."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    except OSError:
        return [_broken_row(_safe_digest(["unreadable", str(path)]))]
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return [_broken_row(_safe_digest(raw.hex()))]
    if not isinstance(data, dict):
        return [_broken_row(_safe_digest(raw.hex()))]
    rows, markers, seen_ids = [], [], set()
    state, entries, gaps = data.get("state"), [], data.get("gaps")
    if gaps is not None:
        if isinstance(gaps, list):
            entries.extend(gaps)
        else:
            markers.append(_safe_digest(["gaps", "type"]))
    if state == "back":
        entries.append(data)
    elif state == "lost":
        try:
            lost = _parse_iso(data.get("lost_at"))
            first = _parse_iso(data.get("first_miss", data.get("lost_at")))
            if first > lost:
                raise ValueError("order")
            eid = data.get("event_id", f"pc-gap-{lost}")
            if not isinstance(eid, str) or not re.fullmatch(r"pc-gap-[0-9]+", eid):
                raise ValueError("id")
            _gap_slices(data.get("slices", []))
            if "rule" in data and not isinstance(data["rule"], str):
                raise ValueError("rule")
        except (ValueError, TypeError, KeyError, OverflowError):
            markers.append(_safe_digest(data))
    else:
        markers.append(_safe_digest(data))
    for item in entries:
        try:
            event = _gap_event(item)
        except (ValueError, TypeError, KeyError, OverflowError):
            markers.append(_safe_digest(item))
            continue
        if event["id"] not in seen_ids:
            seen_ids.add(event["id"])
            rows.append(_gap_row(event))
    for marker in dict.fromkeys(markers):
        rows.append(_broken_row(marker))
    return rows


def pc_gap(path):
    rows = [r for r in pc_events(path) if r["state"] == "done"]
    return rows[0] if rows else None


def gap_events(rows):
    events = []
    for row in rows:
        if row.get("machine") != "HP" or row.get("job") != "pc-lost":
            continue
        if row.get("state") == "done":
            events.append((row["commit"], f"review HP/pc-lost {row['next']}"[:270]))
        elif row.get("state") == "failed" and row.get("blocker") == "gap record broken":
            events.append((row["commit"], "failed HP/pc-lost gap record broken"))
    return events


def load_gap_acks(path):
    try:
        data = json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        return set()
    if isinstance(data, dict):
        if isinstance(data.get("acked"), list):
            return {x for x in data["acked"] if isinstance(x, str)}
        if isinstance(data.get("commit"), str):
            return {data["commit"]}
    return set()


def save_gap_acks(path, acked):
    atomic(Path(path), encode({"version": 1, "acked": sorted(acked)}))


_PATROL_LOCKS, _PATROL_LOCKS_GUARD = {}, threading.Lock()


@contextmanager
def patrol_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())
    with _PATROL_LOCKS_GUARD:
        tlock = _PATROL_LOCKS.setdefault(key, threading.Lock())
    with tlock:
        fh = open(path, "a+b")
        try:
            try:
                import msvcrt
            except ImportError:
                msvcrt = None
            deadline = time.monotonic() + 90
            if msvcrt:
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.02)
            try:
                yield
            finally:
                if msvcrt:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
        finally:
            fh.close()


def collect(machine):
    root = ROOT[machine]
    jobs, threads = {}, {}
    for path in (root/"status").glob("*.json"):
        if machine == "HP" and path.stem == "pc-lost":
            continue
        try:
            if path.stat().st_size > 16000 or path.stem in ("capacity", "unreachable"):
                raise ValueError
            row = check(tidy(json.loads(path.read_bytes())))
            if row["machine"] != machine:
                raise ValueError
            row["job"] = path.stem  # the file names the job; a worker's inner name may differ
            jobs[path.stem] = row
            if row["thread"]:
                threads[row["thread"]] = thread_status(row["thread"])
        except (OSError, ValueError, TypeError, OverflowError, RecursionError, KeyError):
            name = path.stem if NAME.fullmatch(path.stem) and not SECRET.search(path.stem) else "record"
            jobs[name] = record(machine, name, "failed", blocker="invalid record")
    extras = []
    if machine == "HP":
        try:
            extras = pc_events(root/"status"/"pc-lost.json")
        except Exception:
            extras = [_broken_row(_safe_digest(["pc-events", "failed"]))]
    sources = {"capacity": lambda: resources(machine)}
    def deck(job, script):
        raw = subprocess.check_output([sys.executable, "-B", "-X", "utf8", str(script), "status"],
                                      stderr=subprocess.DEVNULL, timeout=4,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        row = reading(machine, job, raw.decode())
        if row["next"] == "not started":
            listing = script.with_name(f"list_{machine.lower()}.json")
            if listing.exists():
                row["numbers"]["left"] = len(json.loads(listing.read_bytes())["decks"])
            else:
                del row["numbers"]["left"]
        return row
    if machine != "PC":
        sources["deck_full"] = lambda: deck("deck_full", root.parent/"deck_full"/"deck_full_run.py")
    if machine == "HP":
        sources["fetch"] = lambda: fetch(root/"out/fetch_missing/ledger.db")
    for name, source in sources.items():
        if name not in jobs:
            try:
                jobs[name] = check(source())
            except Exception:
                jobs[name] = record(machine, name, "failed", blocker="status unavailable")
    if machine == "PC":
        report = Path(__file__).resolve().parents[1] / "data/logs/resource_watchdog_report.md"
        alert = watchdog_alert(report, time.time())
        if alert:
            jobs["resource-watchdog"] = alert
    return list(jobs.values()) + extras, threads


def remote(machine):
    host, python = SSH[machine]
    # The probe travels on stdin. No deployment or staging files on either laptop.
    payload = base64.b64encode(zlib.compress(Path(__file__).read_bytes()))
    script = b"import zlib,base64;exec(zlib.decompress(base64.b64decode(" + repr(payload).encode() + b")))\n"
    try:
        raw = subprocess.check_output(["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=8",
            "-oStrictHostKeyChecking=yes", "-oUpdateHostKeys=no", host,
            f"{python} -I -B -X utf8 - probe {machine}"], input=script, timeout=20, stderr=subprocess.DEVNULL)
        return json.loads(raw)
    except (OSError, ValueError, subprocess.SubprocessError):
        return [record(machine, "unreachable", "failed")], {}


def controller():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from reality_engine.scripts import command_board as board, role_router as router
    jobs, areas = [], {}
    try:
        # Atomic replacements permit a consistent read without opening the lock for write.
        data = router.read(board.BOARD)["jobs"]
        for name, row in data.items():
            if row["status"] != "done":
                areas[name] = row["by"]
            question = name.startswith("?")
            job = "question-" + name[1:] if question else name
            state = "blocked" if question or row["status"] == "stuck" else "working"
            if row["status"] == "done":
                state = "done"
            jobs.append(check(record("PC", "board-" + job, state, area=job, owner=row["by"],
                next=row["to"], commit=digest(board.show({name: row})))))
    except Exception:
        jobs.append(record("PC", "board", "failed", blocker="board unavailable"))
    try:
        cfg = router.read(router.POLICY)
        windows, _ = router.snapshot(cfg, router.CACHE)
        now = datetime.now(timezone.utc)
        summary = router.quota_summary(windows, now)
        for n, key in enumerate(sorted({k for spec in cfg["targets"].values() for k in spec["costs"]}), 1):
            models = sorted({spec["target"]["model"].split("/")[-1] for spec in cfg["targets"].values()
                             if key in spec["costs"]})
            label = ",".join(models)
            limit = summary.get(key)
            if not limit:
                jobs.append(record("PC", f"quota-{n}", "failed", blocker=label + " unavailable"))
                continue
            hours = (router.instant(limit["resets_at"]) - now).total_seconds()/3600
            stale = limit["age_seconds"] > cfg["max_age_seconds"] or hours <= 0
            jobs.append(record("PC", f"quota-{n}", "blocked" if stale else "working",
                numbers=dict(pct=round(limit["remaining_pct"], 1), hours=round(hours, 1), reset_utc=int(router.instant(limit["resets_at"]).timestamp())),
                next=label, blocker=label + " stale" if stale else ""))
    except Exception:
        jobs.append(record("PC", "quota", "failed", blocker="quota unavailable"))
    return jobs, areas


def digest(value):
    return hashlib.blake2s(encode(value), digest_size=8).hexdigest()


def classify(row, old, now, thread, opened):
    state, job, nums = row["state"], row["job"], row["numbers"]
    progress = {k: v for k, v in nums.items() if k not in ("workers", "pages10", "expected_s")}
    marker = digest([state, row["commit"], progress or (row["updated"] if "expected_s" in nums else "")])
    since = old[1] if old and old[0] == marker else now
    updated_ts = int(datetime.fromisoformat(row["updated"]).timestamp())
    if "expected_s" in nums:
        # A dead reader's own `at` is the stall clock: seeding `since` from it
        # (not from first sight) stalls a long-dead job at the first look
        # after a patrol gap, instead of granting it a fresh expected_s.
        since = min(since, updated_ts) if job.startswith("deck_") or not old else since
    if job == "unreachable":
        priority, label = 1, "unreachable"
    elif state == "blocked" or thread == "waiting":
        priority, label = 0, "decision"
    elif state == "failed":
        priority, label = 1, "failed"
    elif state == "done":
        priority, label = 3, "review"
    elif thread == "idle" and opened:
        priority, label = 2, "thread idle, area open"
    elif "expected_s" in nums and (now - since >= nums["expected_s"]
                                    or (job.startswith("deck_") and state == "working"
                                        and now - updated_ts > 600)):
        priority, label = 2, "stalled"
    elif job == "capacity" and nums["cpu"] < 20 and nums["ram"] < 80 and nums["freeGB"] >= 10:
        priority, label = 4, "idle"
    else:
        priority, label = 5, "progress"
    visible = {k: v for k, v in row.items() if k != "updated"}
    if job.startswith("quota-") and "hours" in nums:
        # A countdown alone is not new information. Report a moved reset or changed balance.
        visible["numbers"] = {k: v for k, v in nums.items() if k != "hours"}
    if job == "capacity" and state == "working":
        marker, since = "", 0
        visible["numbers"] = {k: v // 10 for k, v in nums.items()}
    signature = digest([visible, label, thread])
    message = f"{label} {row['machine']}/{job}"
    if job == "unreachable":
        message = f"{row['machine']} unreachable"
    if row["commit"] and not job.startswith("board-"):
        message += " " + row["commit"][:12]
    if row["owner"] != row["machine"]:
        message += " " + row["owner"]
    if job.startswith("deck_"):
        message += " " + row["next"]
    message += "".join(f" {k}={v}" for k, v in nums.items() if k not in ("expected_s", "reset_utc"))
    if job.startswith("board-") and priority == 0:
        message += " needs " + row["next"]
    if row["blocker"]:
        message += " " + row["blocker"]
    elif not job.startswith(("deck_", "board-")):
        message += " " + row["next"]
    return priority, message.rstrip()[:270], [marker, since, signature]


def _changes(rows, areas, threads, seen, now, events=()):
    pending, current = [], {}
    offline = {r["machine"] for r in rows if r["job"] == "unreachable"}
    for row in rows:
        machine, job = row["machine"], row["job"]
        key = machine + "/" + digest(job)
        old = seen.get(key)
        if job.startswith("board-") and row["state"] == "done" and not old:
            continue  # Avoid replaying the closed board on a new reader's first patrol.
        status = threads.get(row["thread"], "")
        rank, line, entry = classify(row, old, now, status, row["area"] in areas)
        if not old or old[2] != entry[2]:
            pending.append((rank, line, key, entry))
        elif old:
            current[key] = entry
    for key in seen:
        machine = key.split("/")[0]
        if machine in offline:
            current[key] = seen[key]
        elif key == machine + "/" + digest("unreachable"):
            pending.append((5, machine + " reachable again", key, None))
    lines, printed = [], []
    for event_id, line in events:
        if len(lines) < 25 and sum(len(s)+2 for s in lines) + len(line)+2 <= 2500:
            lines.append(line)
            printed.append(event_id)
    for rank, line, key, entry in sorted(pending):
        if len(lines) < 25 and sum(len(s)+2 for s in lines) + len(line)+2 <= 2500:
            lines.append(line)
            if entry:
                current[key] = entry
        elif key in seen:
            current[key] = seen[key]
    code = 20 if offline else 10 if any(r < 5 for r, *_ in pending) else 0
    return "\n".join(lines) or "No changes", code, current, printed


def changes(rows, areas, threads, seen, now):
    output, code, current, _ = _changes(rows, areas, threads, seen, now)
    return output, code, current


def present(rows, areas, threads, seen, now):
    """All severe lines true NOW (decision/failed/stalled/unreachable/review),
    not only changed ones. War Room's own PC reviews never count. Also returns the
    new `seen`: since when each job shows the same progress, so that a job which
    answers but does nothing is found."""
    offline = {r["machine"] for r in rows if r["job"] == "unreachable"}
    out, current = [], {k: v for k, v in seen.items() if k.split("/")[0] in offline}
    for row in rows:
        key = row["machine"] + "/" + digest(row["job"])
        _, line, current[key] = classify(row, seen.get(key), now,
                                         threads.get(row["thread"], ""), row["area"] in areas)
        if row["job"] == "unreachable":
            kind = "unreachable"
        elif line.startswith(("decision ", "failed ", "stalled ", "review ")):
            kind = line.split(" ", 1)[0]
        else:
            continue
        if kind == "review" and row["machine"] == "PC":
            continue
        if row["job"].startswith("quota"):  # a limit reading that failed once is no fault of any work
            continue
        detail = ""
        if kind == "review":
            detail = row["commit"][:12] if row["commit"] else row["state"]
        out.append(dict(machine=row["machine"], job=row["job"], kind=kind, detail=detail))
    return out, current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reader", default="command")
    parser.add_argument("--full", metavar="[MACHINE/]JOB")
    parser.add_argument("--state-only", action="store_true",
                        help="print present severe conditions as JSON; remember only since when each job stands still")
    sub = parser.add_subparsers(dest="action")
    put = sub.add_parser("put", help="read one UTF-8 JSON object on stdin")
    put.add_argument("--machine", choices=ROOT, required=True)
    probe = sub.add_parser("probe")
    probe.add_argument("machine", choices=SSH)
    args = parser.parse_args()
    if args.action == "probe":
        print(encode(collect(args.machine)).decode())
        return 0
    if args.action == "put":
        payload = sys.stdin.buffer.read(1502)
        if len(payload.strip()) > 1500:
            raise ValueError
        raw = json.loads(payload)
        if not isinstance(raw, dict) or not {"job", "area", "owner", "state"} <= raw.keys():
            raise ValueError
        row = record(args.machine, raw["job"]) | raw
        check(row)
        if (row["machine"] != args.machine or row["job"] in {"unreachable", "capacity", "pc-lost"}
                or row["job"].startswith(("quota-", "board-"))):
            raise ValueError
        data = encode(row)
        atomic(ROOT[args.machine]/"status"/(row["job"]+".json"), data)
        print("Saved", len(data), "bytes")
        return 0
    if not NAME.fullmatch(args.reader):
        raise ValueError
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(remote, m) for m in SSH]
        rows, threads = collect("PC")
        jobs, areas = controller()
        rows.extend(jobs)
        for future in futures:
            extra, states = future.result()
            rows.extend(extra)
            threads.update(states)
    gap_rows = [r for r in rows if r.get("machine") == "HP" and r.get("job") == "pc-lost"]
    if gap_rows:
        rows = [r for r in rows if not (r.get("machine") == "HP" and r.get("job") == "pc-lost")]
    for thread in threads:
        if not threads[thread]:
            threads[thread] = thread_status(thread)
    if args.state_only:
        seen_path = ROOT["PC"]/"status"/"seen"/(args.reader+".json")
        try:
            seen = json.loads(seen_path.read_bytes()) if seen_path.exists() else {}
        except (ValueError, OSError):
            seen = {}
        now = int(time.time())
        conds, current = present(rows, areas, threads, seen, now)
        atomic(seen_path, encode(current))
        active = any(r["state"] == "working" and not r["job"].startswith(("quota-", "capacity"))
                     for r in rows)
        print(json.dumps({"present": conds,
                          "machines": sorted({r["machine"] for r in rows}),
                          "active": active}))
        return 20 if any(c["kind"] == "unreachable" for c in conds) else 10 if conds else 0
    if args.full:
        matches = [r for r in rows if args.full in (r["job"], r["machine"]+"/"+r["job"])]
        if len(matches) != 1:
            print("Job unavailable or ambiguous. Specify MACHINE/JOB.")
            return 20 if any(r["job"] == "unreachable" for r in rows) else 10
        print(encode(check(matches[0])).decode())
        return 0
    path = ROOT["PC"]/"status"/"seen"/(args.reader+".json")
    ack_path = ROOT["PC"]/"status"/"seen"/"pc_gap.json"
    events = gap_events(gap_rows)
    with patrol_lock(ROOT["PC"]/"status"/"seen"/"patrol.lock"):
        seen = json.loads(path.read_bytes()) if path.exists() else {}
        acked = load_gap_acks(ack_path)
        pending_events = [(eid, line) for eid, line in events if eid not in acked]
        output, code, current, printed = _changes(rows, areas, threads, seen, int(time.time()), pending_events)
        data = None
        if current != seen:
            data = encode(current)
            if len(data) >= 10000:
                print("Reader snapshot too large")
                return 10
        print(output)
        sys.stdout.flush()
        if data is not None:
            atomic(path, data)
        if printed:
            save_gap_acks(ack_path, acked | set(printed))
            code = 20 if code == 20 else 10
        return code


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.exit(main())
    except (ValueError, OSError, TypeError, OverflowError, RecursionError):
        print("Invalid patrol record or status file unavailable")
        sys.exit(10)
