"""Watch Perfect_Machine from User2_HP once a minute (architecture review 23 Dec 2026, change 2).

Runs hidden on HP as scheduled task RealityEnginePcLossWatch. A miss is a failed TCP probe of the PC
over Tailscale/LAN. Three misses within 3 minutes, with one last 10-second confirmation probe failing,
write C:/RE/Western/status/pc-lost.json with that time and HP slices labelled by their last report.
This proves only "not reachable from the HP", not power or controller health. Running reads continue;
no new claims, merges or reassignments are made. Recoveries are kept by stable event id in the public
file's `gaps` list; the PC patrol prints each once. Writes only when state changes.
"""
import argparse
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_STATUS_DIR = Path("C:/RE/Western/status")
DEFAULT_STATE_DIR = Path("C:/RE/Western/pc_watch")
DEFAULT_TARGETS = (("192.0.2.1", 3773), ("192.0.2.1", 3389),
                   ("192.0.2.1", 3773), ("192.0.2.1", 3389))
LOSS_NAME = "pc-lost.json"
MISSES = 3
MISS_WINDOW = 180
PROBE_TIMEOUT = 1.0
CONFIRM_TIMEOUT = 10.0
SLICE_PROVED_S = 1800
STATE_VERSION = 2
RULE = "PC not reachable from the HP; running reads continue; no new claims, merges or reassignments"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
EVENT_ID = re.compile(r"pc-gap-[0-9]+\Z")
STATE_KEYS = {"version", "miss_times", "lost", "lost_at", "first_miss", "event_id", "slices", "last_gap"}
_THREAD_LOCKS, _THREAD_GUARD = {}, threading.Lock()


def now_iso(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value):
    if not isinstance(value, str):
        raise ValueError("time must be a string")
    when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError("time has no zone")
    return int(when.timestamp())


def parse_targets(spec):
    targets = []
    for item in spec.split(","):
        host, sep, port = item.strip().rpartition(":")
        if not sep or not host or not 0 < int(port) < 65536:
            raise ValueError(f"bad target: {item!r}")
        targets.append((host, int(port)))
    if not targets:
        raise ValueError("no targets")
    return tuple(targets)


def probe(targets, timeout=PROBE_TIMEOUT, total=None):
    deadline = time.monotonic() + (timeout * len(targets) if total is None else total)
    for host, port in targets:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with socket.create_connection((host, port), timeout=min(timeout, remaining)):
                return True
        except OSError:
            continue
    return False


def valid_slices(raw):
    if not isinstance(raw, list) or len(raw) > 100:
        raise ValueError("slices")
    out = []
    for item in raw:
        if isinstance(item, str):
            if not NAME.fullmatch(item):
                raise ValueError("slice name")
            out.append({"job": item, "last_reported": None, "age_seconds": None, "proved_running": False})
        elif isinstance(item, dict):
            job, age, last = item.get("job"), item.get("age_seconds"), item.get("last_reported")
            if not isinstance(job, str) or not NAME.fullmatch(job):
                raise ValueError("slice job")
            if age is not None and (type(age) is not int or age < 0):
                raise ValueError("slice age")
            if last is not None:
                parse_iso(last)
            proved = age is not None and age <= SLICE_PROVED_S
            if "proved_running" in item and (type(item["proved_running"]) is not bool or item["proved_running"] != proved):
                raise ValueError("slice proved")
            out.append({"job": job, "last_reported": last, "age_seconds": age, "proved_running": proved})
        else:
            raise ValueError("slice type")
    return sorted(out, key=lambda s: s["job"])


def running_slices(status_dir, now):
    names = []
    try:
        paths = sorted(Path(status_dir).glob("*.json"))
    except OSError:
        return names
    for path in paths:
        if path.name == LOSS_NAME or not NAME.fullmatch(path.stem):
            continue
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or str(data.get("state", "")).lower() not in ("running", "working"):
            continue
        ts = None
        try:
            ts = parse_iso(data.get("updated"))
        except (ValueError, TypeError):
            pass
        age = None if ts is None else max(0, int(now - ts))
        proved = age is not None and age <= SLICE_PROVED_S
        names.append({"job": path.stem, "last_reported": now_iso(ts) if ts is not None else None,
                      "age_seconds": age, "proved_running": proved})
    return sorted(names, key=lambda s: s["job"])


def fresh_state(last_gap=None):
    return {"version": STATE_VERSION, "miss_times": [], "lost": False, "lost_at": None,
            "first_miss": None, "event_id": None, "slices": [], "last_gap": last_gap}


def parse_lost(data):
    if not isinstance(data, dict) or data.get("state") != "lost":
        raise ValueError("not lost")
    lost_at = data.get("lost_at")
    first_miss = data.get("first_miss", lost_at)
    lost_epoch, first_epoch = parse_iso(lost_at), parse_iso(first_miss)
    if first_epoch > lost_epoch:
        raise ValueError("first after lost")
    event_id = data.get("event_id", f"pc-gap-{lost_epoch}")
    if not isinstance(event_id, str) or not EVENT_ID.fullmatch(event_id):
        raise ValueError("event id")
    slices = valid_slices(data.get("slices", []))
    rule = data.get("rule", RULE)
    if not isinstance(rule, str) or len(rule) > 240:
        raise ValueError("rule")
    return {"state": "lost", "event_id": event_id, "lost_at": lost_at, "first_miss": first_miss,
            "slices": slices, "rule": rule, "lost_epoch": lost_epoch, "first_epoch": first_epoch}


def parse_back(data):
    if not isinstance(data, dict) or data.get("state") != "back":
        raise ValueError("not back")
    lost_at, back_at = data.get("lost_at"), data.get("back_at")
    lost_epoch, back_epoch = parse_iso(lost_at), parse_iso(back_at)
    if back_epoch < lost_epoch:
        raise ValueError("back before lost")
    first_miss = data.get("first_miss", lost_at)
    first_epoch = parse_iso(first_miss)
    if first_epoch > lost_epoch:
        raise ValueError("first after lost")
    if "gap_seconds" in data and (type(data["gap_seconds"]) is not int or data["gap_seconds"] < 0):
        raise ValueError("gap seconds")
    event_id = data.get("event_id", f"pc-gap-{lost_epoch}")
    if not isinstance(event_id, str) or not EVENT_ID.fullmatch(event_id):
        raise ValueError("event id")
    slices = valid_slices(data.get("slices", []))
    rule = data.get("rule", RULE)
    if not isinstance(rule, str) or len(rule) > 240:
        raise ValueError("rule")
    return {"state": "back", "event_id": event_id, "lost_at": lost_at, "first_miss": first_miss,
            "back_at": back_at, "gap_seconds": back_epoch - lost_epoch, "slices": slices, "rule": rule,
            "lost_epoch": lost_epoch, "first_epoch": first_epoch, "back_epoch": back_epoch}


def public_form(record, gaps):
    out = {k: record[k] for k in ("state", "event_id", "lost_at", "first_miss", "slices", "rule")}
    if record["state"] == "back":
        out.update(back_at=record["back_at"], gap_seconds=record["gap_seconds"])
    out["gaps"] = gaps
    return out


def load_public(path):
    result = {"kind": "none", "record": None, "events": [], "raw": None}
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return result
    except OSError:
        result["kind"] = "broken"
        return result
    result["raw"] = raw
    try:
        data = json.loads(raw)
    except ValueError:
        result["kind"] = "broken"
        return result
    if not isinstance(data, dict):
        result["kind"] = "broken"
        return result
    events = []
    gaps = data.get("gaps")
    if gaps is not None and not isinstance(gaps, list):
        result["kind"] = "broken"
    if isinstance(gaps, list):
        for item in gaps:
            try:
                events.append(parse_back(item))
            except (ValueError, TypeError, KeyError, OverflowError):
                pass
    state = data.get("state")
    try:
        if state == "lost":
            result["record"], result["kind"] = parse_lost(data), "lost"
        elif state == "back":
            rec = parse_back(data)
            result["record"], result["kind"] = rec, "back"
            if rec["event_id"] not in {e["event_id"] for e in events}:
                events.append(rec)
        else:
            result["kind"] = "broken"
    except (ValueError, TypeError, KeyError, OverflowError):
        result["kind"] = "broken"
    result["events"] = events
    return result


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(json.dumps(data, sort_keys=True).encode("utf-8"))
    try:
        tmp.replace(path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def load_state(state_dir):
    path = Path(state_dir) / "state.json"
    if not path.exists():
        return fresh_state(), False
    try:
        raw = json.loads(path.read_bytes())
        if not isinstance(raw, dict) or set(raw) != STATE_KEYS:
            raise ValueError("keys")
        if type(raw["version"]) is not int or raw["version"] != STATE_VERSION:
            raise ValueError("version")
        if type(raw["lost"]) is not bool:
            raise ValueError("lost")
        last_gap = raw["last_gap"]
        if last_gap is not None and (type(last_gap) is not int or last_gap < 0):
            raise ValueError("last gap")
        if raw["lost"]:
            lost_at, first_miss = raw["lost_at"], raw["first_miss"]
            if type(lost_at) is not int or lost_at < 0 or type(first_miss) is not int or not 0 <= first_miss <= lost_at:
                raise ValueError("times")
            if raw["miss_times"] != []:
                raise ValueError("miss times")
            if not isinstance(raw["event_id"], str) or raw["event_id"] != f"pc-gap-{lost_at}":
                raise ValueError("event id")
            slices = valid_slices(raw["slices"])
            return {"version": STATE_VERSION, "miss_times": [], "lost": True, "lost_at": lost_at,
                    "first_miss": first_miss, "event_id": raw["event_id"], "slices": slices,
                    "last_gap": last_gap}, False
        times = raw["miss_times"]
        if not isinstance(times, list) or len(times) > MISSES - 1 or any(type(t) is not int or t < 0 for t in times):
            raise ValueError("miss times")
        if any(times[i] > times[i + 1] for i in range(len(times) - 1)):
            raise ValueError("miss order")
        if raw["lost_at"] is not None or raw["event_id"] is not None or raw["slices"] != []:
            raise ValueError("lost fields")
        if (times and raw["first_miss"] != times[0]) or (not times and raw["first_miss"] is not None):
            raise ValueError("first miss")
        return fresh_state(last_gap) | {"miss_times": list(times), "first_miss": times[0] if times else None}, False
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return fresh_state(), True


@contextmanager
def watch_lock(state_dir):
    key = hashlib.sha256(str(Path(state_dir).resolve()).lower().encode("utf-8")).hexdigest()[:16]
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        k32.ReleaseMutex.argtypes = [ctypes.c_void_p]
        k32.ReleaseMutex.restype = ctypes.c_bool
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_bool
        handle = k32.CreateMutexW(None, False, f"Local\\RealityEnginePcLossWatch-{key}")
        if not handle:
            raise OSError("watch mutex unavailable")
        try:
            if k32.WaitForSingleObject(handle, 0xFFFFFFFF) not in (0, 0x80):
                raise OSError("watch mutex wait failed")
            try:
                yield
            finally:
                k32.ReleaseMutex(handle)
        finally:
            k32.CloseHandle(handle)
    else:
        with _THREAD_GUARD:
            lock = _THREAD_LOCKS.setdefault(key, threading.Lock())
        with lock:
            yield


def _restore_lost(record, last_gap=None):
    return {"version": STATE_VERSION, "miss_times": [], "lost": True, "lost_at": record["lost_epoch"],
            "first_miss": record["first_epoch"], "event_id": record["event_id"], "slices": record["slices"],
            "last_gap": last_gap}


def _same_lost(pub, state):
    rec = pub.get("record") or {}
    return (pub.get("kind") == "lost" and rec.get("event_id") == state["event_id"]
            and rec.get("lost_epoch") == state["lost_at"] and rec.get("first_epoch") == state["first_miss"]
            and rec.get("slices") == state["slices"])


def tick(status_dir=None, state_dir=None, targets=DEFAULT_TARGETS, timeout=PROBE_TIMEOUT, now=None, probe_fn=None):
    status_dir, state_dir = Path(status_dir or DEFAULT_STATUS_DIR), Path(state_dir or DEFAULT_STATE_DIR)
    now = int(time.time() if now is None else now)
    if probe_fn is None:
        def probe_fn(t):
            return probe(targets, t, total=CONFIRM_TIMEOUT if t >= CONFIRM_TIMEOUT else None)
    up = bool(probe_fn(timeout))
    with watch_lock(state_dir):
        state_path, loss_path = state_dir / "state.json", status_dir / LOSS_NAME
        state, state_bad = load_state(state_dir)
        pub = load_public(loss_path)
        events = list(pub["events"])
        writes = []

        def save(new):
            nonlocal state
            state = new
            atomic_write(state_path, new)
            writes.append("state")

        def write_loss(record):
            atomic_write(loss_path, record)
            writes.append("pc-lost")

        crash_back = state["lost"] and pub["kind"] == "back" and pub["record"]["event_id"] == state["event_id"]
        crash_lost_at = state["lost_at"] if crash_back else None
        restored = False
        if crash_back:
            state = fresh_state(crash_lost_at)
        elif not state["lost"] and pub["kind"] == "lost":
            state, restored = _restore_lost(pub["record"], state.get("last_gap")), True
        elif state_bad:
            state = fresh_state()

        if up:
            if state["lost"]:
                gap_epoch = state["lost_at"]
                event = {"state": "back", "event_id": state["event_id"], "lost_at": now_iso(gap_epoch),
                         "first_miss": now_iso(state["first_miss"]), "back_at": now_iso(now),
                         "gap_seconds": max(0, now - gap_epoch), "slices": state["slices"], "rule": RULE}
                gaps = [e for e in public_events(events) if e.get("event_id") != state["event_id"]] + [event]
                write_loss(public_form(event | {"lost_epoch": gap_epoch, "first_epoch": state["first_miss"],
                                                "back_epoch": now}, gaps))
                save(fresh_state(gap_epoch))
                return {"action": "back", "writes": writes}
            if crash_back:
                save(state)
                return {"action": "reset", "writes": writes}
            if state["miss_times"]:
                save(fresh_state(state.get("last_gap")))
                return {"action": "reset", "writes": writes}
            return {"action": "ok", "writes": writes}

        if state["lost"]:
            if not _same_lost(pub, state):
                gaps = public_events(events)
                record = {"state": "lost", "event_id": state["event_id"], "lost_at": now_iso(state["lost_at"]),
                          "first_miss": now_iso(state["first_miss"]), "slices": state["slices"], "rule": RULE,
                          "lost_epoch": state["lost_at"], "first_epoch": state["first_miss"]}
                write_loss(public_form(record, gaps))
                action = "lost"
            else:
                action = "still_lost"
            if restored or state_bad:
                save(state)
            return {"action": action, "writes": writes, "repaired": action == "lost"}

        recent = [t for t in state.get("miss_times", []) if 0 <= now - t <= MISS_WINDOW]
        recent.append(now)
        if len(recent) < MISSES:
            save(fresh_state(state.get("last_gap")) | {"miss_times": recent, "first_miss": recent[0]})
            return {"action": "miss", "misses": len(recent), "writes": writes}
        if bool(probe_fn(CONFIRM_TIMEOUT)):
            save(fresh_state(state.get("last_gap")))
            return {"action": "reset", "confirmed": True, "writes": writes}
        lost_epoch, first_epoch = now, recent[0]
        event_id = f"pc-gap-{lost_epoch}"
        slices = running_slices(status_dir, now)
        new_state = {"version": STATE_VERSION, "miss_times": [], "lost": True, "lost_at": lost_epoch,
                     "first_miss": first_epoch, "event_id": event_id, "slices": slices,
                     "last_gap": state.get("last_gap")}
        record = {"state": "lost", "event_id": event_id, "lost_at": now_iso(lost_epoch),
                  "first_miss": now_iso(first_epoch), "slices": slices, "rule": RULE,
                  "lost_epoch": lost_epoch, "first_epoch": first_epoch}
        save(new_state)
        write_loss(public_form(record, public_events(events)))
        return {"action": "lost", "writes": writes}


def public_events(records):
    return [{k: r[k] for k in ("state", "event_id", "lost_at", "first_miss", "back_at", "gap_seconds", "slices", "rule") if k in r}
            for r in records]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status-dir", default=str(DEFAULT_STATUS_DIR))
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    parser.add_argument("--targets", help="comma-separated host:port probes (default Tailscale and LAN)")
    parser.add_argument("--timeout", type=float, default=PROBE_TIMEOUT)
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("tick")
    sub.add_parser("status")
    args = parser.parse_args(argv)
    targets = parse_targets(args.targets) if args.targets else DEFAULT_TARGETS
    if args.action == "status":
        tiny = lambda raw: None if raw is None else {k: v for k, v in raw.items() if k != "gaps"}
        state, bad = load_state(args.state_dir)
        pub = load_public(Path(args.status_dir) / LOSS_NAME)
        out = {"state": state, "state_valid": not bad, "public": tiny(pub["record"]),
               "public_kind": pub["kind"], "events": [e.get("event_id") for e in pub["events"]]}
    else:
        out = tick(args.status_dir, args.state_dir, targets, args.timeout)
    if sys.stdout is not None:
        print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
