"""Batch runner: call recordings to engine outputs on a Colab T4 (T-263).

  python -m reality_engine.scripts.audio_colab allow UNITS --reason TEXT
  python -m reality_engine.scripts.audio_colab run --queue queue.jsonl --out DIR
  python -m reality_engine.scripts.audio_colab next --queues Q... --root DIR --done-in DIRS --batch 12
  python -m reality_engine.scripts.audio_colab stop

One command asks for at most one machine, once. Before the request its worst case is booked
against the allowance and written down as a lease; whatever goes wrong, the booking stays and
the open lease blocks every start until proven stopped (abandoned, stop accepted, two good
empty account lists >= 60 s apart) or the sweeper's grace rule closes it. A run ends when its
machine ends; unfinished calls are left for a later, deliberate start. The independent cutoff is
the sweeper (audio_colab_sweeper.py); nothing is asked for without its fresh heartbeat. The
machine also carries its own timer (audio_colab_guard.py). One controller at a time; every
engine's output is saved on the PC as it appears, into a fresh folder, and a call counts only
after audio_colab_check.py passes. See docs/CALLS_AUDIO.md.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from reality_engine.scripts import audio_colab_sweeper as sweeper
from reality_engine.scripts.audio_colab_check import (
    AUDIO_NOTE,
    BINDING,
    ENGINES,
    MODELS,
    flaw,
    problems,
    read_json,
    scrub,
    seal,
    write_atomic,
)

HERE = Path(__file__).resolve().parent
GPU = "T4"
MAX_RATE = 1.5          # units per hour; T4 measured 1.32 on 23 Dec 2026
UNIT_FLOOR = 20.0
LEASE_S = 90 * 60
HARD_S, SWEEP_S, GRACE_S, BEAT_S = sweeper.HARD_S, sweeper.SWEEP_S, sweeper.GRACE_S, sweeper.BEAT_S
PROOF_GAP_S = 60        # seconds between two good empty account lists after an accepted stop
STALL_S = 25 * 60
BATCH = 12              # calls a start of `next` takes at most
FRONT = 3 * BATCH       # the first unfinished rows are Colab's; the local card takes from the other end
WAITS = (3600, 4 * 3600, 86400, 7 * 86400)  # a failed call is left this long, never for good
LOOK = 4                # failures after which a call is listed for someone to look at
RESERVED = ("failed", "duplicates", "rejected", "unfinished")  # the run's own records
REMOTE = "/content/batch"
TOOL_PYTHON = Path.home() / "AppData/Roaming/uv/tools/google-colab-cli/Scripts/python.exe"
DRIVE = "gdrive_neo:InfoDiffusion_archive/call_audio"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STATE = Path.home() / ".reality_audio_colab"  # one place per PC: lock, leases, allowance, failed list, alert


class ColabError(RuntimeError):
    pass


class Abort(RuntimeError):
    """A condition under which no further money may be spent."""


class Busy(RuntimeError):
    pass


def state_dir() -> Path:
    STATE.mkdir(parents=True, exist_ok=True)
    return STATE


@contextlib.contextmanager
def controller_lock():
    """The operating system drops this lock if the process or the PC dies."""
    handle = open(state_dir() / "controller.lock", "a+b")
    try:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Busy("another controller is running") from None
        yield
    finally:
        handle.close()


# ---------------------------------------------------------------- the command line tool
def cli(args: list[str], timeout: float) -> tuple[int, str]:
    proc = subprocess.run(["colab", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, creationflags=NO_WINDOW)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def colab(*args: str, timeout: float = 600) -> str:
    try:
        code, out = cli(list(args), timeout)
    except (subprocess.TimeoutExpired, OSError) as err:
        raise ColabError(f"colab {args[0]}: {type(err).__name__}") from None
    out = scrub(out)
    # the CLI exits 0 on several failures, so the text is checked too; quoted paths are not text
    # (downloading failed/<id>.json once read as a failed download and ended a live lease)
    if code or re.search(r"\[colab\] .*(failed|Failed|HTTP \d{3}|not found)", re.sub(r"'[^'\n]*'", "''", out)):
        raise ColabError(f"colab {args[0]}: {out.strip()[-600:]}")
    return out


def usage() -> tuple[float, float, int]:
    out = colab("usage", timeout=120)
    found = [re.search(p, out) for p in (r"balance:\s*([\d.]+)", r"rate:\s*([\d.]+)", r"assignments:\s*(\d+)")]
    if not all(found):
        raise ColabError("cannot read the unit balance, rate and assignments")
    try:
        balance, rate, count = float(found[0][1]), float(found[1][1]), int(found[2][1])
    except ValueError:
        raise ColabError("cannot read the unit balance, rate and assignments") from None
    if not all(map(sweeper.number, (balance, rate, count))):
        raise ColabError("the unit balance, rate or assignments are out of range")
    return balance, rate, count


def assignments() -> list[tuple[str, str, str]]:
    """(name, endpoint, hardware) of everything running on the account. Unknown is an error, never empty."""
    out = colab("sessions", timeout=120)
    rows = re.findall(r"^\[(.*?)\] (\S+) \| Hardware: (\S+)", out, re.M)
    if not rows and "No active sessions found on server" not in out:
        raise ColabError("cannot read the session list")
    return rows


# ---------------------------------------------------------------- leases
# One file per request for a machine, never rewritten: <name>.json. Beside it, written once:
# .endpoint, .abandoned (no controller is using it), .stopped (JSON proof: stop_at, first_empty,
# second_empty from two good empty account lists >= PROOF_GAP_S apart) and .closed (only by sweeper.settle).
def lease_file(name: str, kind: str = "json") -> Path:
    folder = state_dir() / "leases"
    folder.mkdir(exist_ok=True)
    return folder / f"{name}.{kind}"


def open_lease(name: str, grant: str | None = None, balance: float | None = None) -> dict:
    """Written and flushed before the machine is asked for, with its worst case."""
    now = time.time()
    record = {"name": name, "state": "requested", "grant": grant, "balance": balance, "start": now, "hard_end": now + HARD_S, "worst_s": HARD_S + SWEEP_S}
    write_atomic(lease_file(name), json.dumps(record))
    return record


def all_leases() -> list[dict]:
    found, damaged = sweeper.read_leases(state_dir())
    if damaged:
        raise Abort(f"unreadable lease record {', '.join(damaged)} in {state_dir() / 'leases'}; "
                    "check `colab sessions` by hand")
    return found


def lease_open() -> bool:
    """A sound open lease. A damaged file blocks spending (all_leases) but holds no call."""
    return any(x["closed"] is None for x in sweeper.read_leases(state_dir())[0])


def open_leases() -> list[dict]:
    return [x for x in all_leases() if x["closed"] is None]


def sweeper_alive() -> None:
    now = time.time()
    if not sweeper.clock_ok(state_dir(), now, all_leases()):
        raise Abort("the clock is behind a time already recorded on this PC, so no machine is asked for; "
                    f"set the clock right (then delete {state_dir() / 'clock'} if it was ahead before)")
    age = sweeper.beat_age(state_dir(), now)
    if not sweeper.installed() or age is None or age > BEAT_S:
        raise Abort("the sweeper is not installed or has given no good heartbeat in the last 10 minutes, so no machine "
                    "is asked for; run `python reality_engine/scripts/audio_colab_sweeper.py install` and see sweeper.log")


def mine(record: dict, rows: list) -> list:
    return [r for r in rows if r[0] == record["name"] or (r[1] == record["endpoint"] and r[0] == "?")]


def read_proof(record: dict, now: float | None = None) -> dict | None:
    """Partial or complete stopped proof for a lease; None if missing, damaged, or ahead of clock."""
    now = time.time() if now is None else now
    try:
        data = sweeper.small_json(lease_file(record["name"], "stopped"))
        if not isinstance(data, dict):
            return None
        stop_at, first, second = data.get("stop_at"), data.get("first_empty"), data.get("second_empty")
        if not sweeper.number(stop_at) or not (record["start"] <= stop_at <= now + sweeper.SKEW_S):
            return None
        if first is not None and (not sweeper.number(first) or not (stop_at <= first <= now + sweeper.SKEW_S)):
            return None
        if second is not None and (first is None or not sweeper.number(second)
                                   or not (second - first >= PROOF_GAP_S and second <= now + sweeper.SKEW_S)):
            return None
        return {"stop_at": stop_at, "first_empty": first, "second_empty": second}
    except Exception:
        return None


# Invariant: an open lease releases the next start iff abandoned, its stop was accepted, and
# two good empty account lists at least PROOF_GAP_S apart since then are recorded <= now.
def stopped_proof(record: dict, now: float | None = None) -> dict | None:
    if not record.get("abandoned"):
        return None
    proof = read_proof(record, now)
    return proof if proof and proof["second_empty"] is not None else None


def blocking_leases(now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    return [x for x in open_leases() if stopped_proof(x, now) is None]


def revoke_proofs() -> None:
    """A machine showed while a lease is still open: drop stopped proofs and wake the sweeper."""
    open_now = open_leases()
    if not open_now:
        return
    for record in open_now:
        lease_file(record["name"], "stopped").unlink(missing_ok=True)
    sweeper.wake()


def stop_owned(log=print, tries: int = 5, pause: float = 20) -> None:
    """Ask every open lease's machine to stop. A stop closes nothing: the lease stays open and charged.

    Raises unless each lease is abandoned, had a stop accepted, and has two good empty account lists
    at least PROOF_GAP_S apart since then (written as .stopped proof).
    """
    left = open_leases()
    was_proven = {r["name"] for r in left if stopped_proof(r) is not None}
    for record in left:
        lease_file(record["name"], "abandoned").touch()  # from here the sweeper stops it on sight
        record["abandoned"] = True
    last = ""
    pending = [r for r in left if r["name"] not in was_proven]
    for attempt in range(tries):
        try:
            rows = assignments()
        except ColabError as err:
            rows, last = None, str(err)
        wake = False
        latest_empty = rows == []
        foreign = bool(rows) and any(not any(mine(o, [r]) for o in left) for r in rows)
        if rows:
            for record in list(left):
                if record["name"] in was_proven and (foreign or mine(record, rows)):
                    lease_file(record["name"], "stopped").unlink(missing_ok=True)
                    was_proven.discard(record["name"])
                    if record not in pending:
                        pending.append(record)
                    wake = True
        for record in pending:
            stopped = lease_file(record["name"], "stopped")
            now = time.time()
            proof = read_proof(record, now)
            if rows and (mine(record, rows) or foreign):
                if stopped.exists():
                    stopped.unlink(missing_ok=True)
                    wake = True
                proof = None
            if proof is None:
                ours = mine(record, rows) if rows else []
                keys = [k for n, e, _ in ours for k in ([e] if n == "?" else [n, e])]
                stop_at = None
                for key in keys or [record["name"]]:  # a list can lag: ask by name too
                    try:
                        colab("stop", "-s", key, timeout=180)
                        stop_at = time.time()
                        break
                    except ColabError as err:
                        last = str(err)
                if stop_at is not None:
                    write_atomic(stopped, json.dumps({"stop_at": stop_at, "first_empty": None, "second_empty": None}))
                    if rows is not None:
                        try:
                            after = assignments()
                        except ColabError as err:
                            last = str(err)
                            latest_empty = False
                        else:
                            latest_empty = not after
                            if latest_empty:
                                write_atomic(stopped, json.dumps(
                                    {"stop_at": stop_at, "first_empty": time.time(), "second_empty": None}))
                            else:
                                stopped.unlink(missing_ok=True)
                                wake = True
            elif rows == []:
                if proof["first_empty"] is None:
                    write_atomic(stopped, json.dumps(
                        {"stop_at": proof["stop_at"], "first_empty": now, "second_empty": None}))
                elif now - proof["first_empty"] >= PROOF_GAP_S:
                    write_atomic(stopped, json.dumps(
                        {"stop_at": proof["stop_at"], "first_empty": proof["first_empty"], "second_empty": now}))
        if wake:
            sweeper.wake()
        pending = [x for x in pending if stopped_proof(x) is None]
        if not pending:
            break
        if attempt + 1 < tries:
            now = time.time()
            partials = [read_proof(x, now) for x in pending] if (latest_empty and not wake) else []
            if partials and all(p and p["first_empty"] is not None for p in partials):
                wait = max(1.0, max(p["first_empty"] + PROOF_GAP_S - now for p in partials) + 1.0)
            else:
                wait = pause * attempt
            time.sleep(wait)
    if not pending:
        (state_dir() / "ALERT.txt").unlink(missing_ok=True)
        return
    alert = (f"{time.strftime('%F %T')} could not confirm that {', '.join(x['name'] for x in pending)} stopped: {last}. "
             "The lease stays open and charged; the sweeper stops the session if it shows, and closes the lease "
             "after its hard end plus 30 minutes.")
    log("ALERT " + alert)
    try:
        write_atomic(state_dir() / "ALERT.txt", alert + "\n")
    except OSError as err:
        log(f"ALERT file not written: {type(err).__name__}")
    raise Abort(alert)


# ---------------------------------------------------------------- the allowance
# One file: the units a person allowed, and every booking made against them. Bookings never fall.
BOOKING = (HARD_S + SWEEP_S) / 3600 * MAX_RATE  # one request at its worst


def allowance() -> dict:
    """The grant, checked against every request made under it, counted anew from the leases."""
    data = read_json(state_dir() / "allowance.json")
    if not (isinstance(data, dict) and all(sweeper.number(data.get(k)) for k in ("units", "booked", "at"))
            and data["at"] <= time.time() + sweeper.SKEW_S
            and all(isinstance(data.get(k), str) and data[k].strip() for k in ("id", "reason"))):
        raise Abort("no usable allowance, so nothing is started; set one with `allow UNITS --reason TEXT`")
    made = sorted((x for x in all_leases() if x.get("grant") == data["id"]), key=lambda x: x["start"])
    if abs(data["booked"] - len(made) * BOOKING) > 1e-6 or data.get("first") != (made[0].get("balance") if made else None):
        raise Abort(f"damaged allowance: it says {data['booked']:g} booked from balance {data.get('first')}, but "
                    f"{len(made)} requests were made under it; nothing is started")
    return data


def allow(units: float, reason: str) -> None:
    if not sweeper.number(units) or not reason.strip():
        raise Abort("`allow` needs a finite number of units, not negative, and a reason")
    if open_leases():
        raise Abort("a lease is still open; its booking would be forgotten")
    write_atomic(state_dir() / "allowance.json", json.dumps(
        {"id": uuid.uuid4().hex, "units": units, "booked": 0.0, "first": None, "reason": reason.strip(),
         "at": time.time()}))


def used_up(data: dict) -> str | None:
    if data["booked"] + BOOKING > data["units"] + 1e-9:
        return f"allowance: {data['booked']:.3f} of {data['units']:g} units booked, {BOOKING:.3f} more does not fit"
    return None


def below_floor(data: dict, balance: float, floor: float) -> str | None:
    first = balance if data["first"] is None else data["first"]  # a late balance is not spent twice
    if not min(balance, first - data["booked"]) - BOOKING > floor:
        return f"units: balance {balance}, {data['booked']:.3f} booked, less {BOOKING:.3f} does not stay above {floor}"
    return None


def read_account() -> dict:
    """One look at the account: balance and what runs on it, or why it cannot be read."""
    try:
        balance, _, count = usage()
        return {"balance": balance, "count": count, "strangers": [r[0] for r in assignments()]}
    except ColabError as err:
        return {"error": str(err)[-300:]}


def cannot_start(floor: float = UNIT_FLOOR, account=read_account) -> str | None:
    """Why no machine should be asked for now, else None. Asks, books, starts and stops nothing."""
    try:
        sweeper_alive()
        data = allowance()
    except Abort as err:
        return str(err)
    if why := used_up(data) or paused(state_dir() / "pause.json"):
        return why
    seen = account()
    if "error" in seen:
        return f"the account cannot be read: {seen['error']}"
    if seen["count"] or seen["strangers"]:
        if account is read_account:
            revoke_proofs()
        return f"another Colab machine is on this account: {seen['strangers']}"
    return below_floor(data, seen["balance"], floor)


def book(balance: float, floor: float, log) -> str:
    """Charge one request at its worst, before it is made, or refuse. Returns the grant it is made under."""
    data = allowance()
    if why := used_up(data) or below_floor(data, balance, floor):
        raise Abort(why)
    first = balance if data["first"] is None else data["first"]
    data.update(booked=data["booked"] + BOOKING, first=first)
    write_atomic(state_dir() / "allowance.json", json.dumps(data))
    log(f"booked {BOOKING:.3f} units: {data['booked']:.3f} of {data['units']:g} allowed")
    return data["id"]


def result_dirs() -> list[Path]:
    """Every result folder either card has written into on this PC."""
    found = read_json(state_dir() / "results.json")
    return [Path(x) for x in found if isinstance(x, str)] if isinstance(found, list) else []


def note_dir(folder: Path) -> None:
    known, folder = result_dirs(), Path(folder).resolve()
    if folder not in known:
        write_atomic(state_dir() / "results.json", json.dumps([str(x) for x in [*known, folder]]))


def source_of(job: dict) -> str:
    return hashlib.sha256(str(job.get("url") or job.get("file")).encode()).hexdigest()


def same_recording(record: dict, job: dict) -> bool:
    """A saved result or part counts only for the recording now asked for: id, ISIN, date, and the
    queue's SHA-256 when it pins one, else the same source address. A result saved before sources were
    written down has none, and counts."""
    if not all(record.get(k) == job.get(k) for k in ("id", "isin", "call_date")):
        return False
    if job.get("sha256"):
        return record.get("sha256") == job["sha256"]
    return record.get("source") in (None, source_of(job))


SOUND: dict = {}  # a result is read and checked once while it stays as it is


def sound(path: Path, job: dict) -> bool:
    try:
        key = (str(path), path.stat().st_mtime_ns, job["isin"], job["call_date"], job.get("sha256"), source_of(job))
    except OSError:
        return False
    if key not in SOUND:
        doc = read_json(path)
        SOUND[key] = isinstance(doc, dict) and not flaw(doc) and same_recording(doc, job)
    return SOUND[key]


def batch_ids() -> set[str]:
    """The calls of the batch now being heard: while a controller runs or its lease is open."""
    try:
        with controller_lock():
            if not lease_open():
                return set()
    except Busy:
        pass
    return set(read_json(state_dir() / "batch.json") or [])


def unfinished(jobs: list[dict], waits: Path | None = None) -> list[dict]:
    """The list in queue order: rows with no sound result in any result folder and no failure of this
    card still waiting (`waits` is its failed list; Colab's when none). Colab's are the first FRONT of
    its own view."""
    folders = result_dirs()
    table = read_json(waits or state_dir() / "failed.json") or {}
    twins = set().union(*(read_json(d / "_run" / "duplicates.json") or {} for d in folders))
    listed = [(d, {p.name.casefold() for p in d.glob("*.json")}) for d in folders]  # one look per folder
    rows, seen, now = [], set(), time.time()
    for job in jobs:
        name, key = job["id"].casefold(), (job["isin"], job.get("url") or job.get("file"))
        if name in seen or key in seen:
            continue
        seen |= {name, key}
        entry = table.get(job["id"], {})
        if (job["id"] in twins
                or (now < entry.get("not_before", 0) and entry.get("source") == source_of(job))
                or any(f"{name}.json" in names and sound(d / f"{job['id']}.json", job) for d, names in listed)):
            continue
        rows.append(job)
    return rows


def later(table: dict, call: str, reason: str, source: str | None, log) -> None:
    """A failed call, whatever the cause, is only left for a while: 1 h, 4 h, a day, then a week."""
    fails = table.get(call, {}).get("fails", 0) + 1
    wait = WAITS[min(fails, len(WAITS)) - 1]
    table[call] = {"fails": fails, "not_before": time.time() + wait, "reason": scrub(reason)[:300],
                   "at": time.strftime("%F %T"), "source": source}
    log(f"{call} failed {fails} times, waiting {wait / 3600:.0f} h: {table[call]['reason'][:120]}")
    if fails >= LOOK:
        path = state_dir() / "needs_a_look.json"
        write_atomic(path, json.dumps((read_json(path) or {}) | {call: table[call]}, indent=1))
        log(f"LOOK AT {call}: listed in {path}")


def machine_fault(pause: Path, calls: list[str], reason: str, log, waits: tuple = ()) -> list[str]:
    """A failure that hit every call of a run: no call waits, the next start does (`waits`). Returns
    the calls an earlier such run already held, which do wait, so that they cannot stop the others."""
    old = read_json(pause) or {}
    hit = set(old.get("hit", []))
    faults = old.get("faults", 0) + 1
    wait = waits[min(faults, len(waits)) - 1] if waits else WAITS[0]
    write_atomic(pause, json.dumps({"not_before": time.time() + wait, "faults": faults,
                                    "hit": sorted(hit | set(calls)), "reason": scrub(reason)[:300]}))
    log(f"machine fault ({scrub(reason)[:120]}): next start in {wait / 3600:.0f} h")
    return [c for c in calls if c in hit]


def paused(pause: Path) -> str | None:
    seen = read_json(pause) or {}
    if time.time() < seen.get("not_before", 0):
        return f"waiting after a machine fault: {seen.get('reason')}"
    return None


def remote(op: str, body: str, work: Path, session: str, args: dict | None = None, timeout: int = 180) -> dict:
    """Run code on the machine; it must answer with one line `OK::{json}`. Nothing secret goes in the code."""
    script = work / "_exec.py"
    script.write_text(f"# op:{op} {json.dumps(args or {})}\nimport json, os, subprocess, sys, time, shutil\n"
                      f"A = json.loads({json.dumps(json.dumps(args or {}))})\n{body}\nprint('OK::' + json.dumps(R))\n",
                      encoding="utf-8")
    out = colab("exec", "-s", session, "-f", str(script), "--timeout", str(timeout), timeout=timeout + 60)
    match = re.search(r"^OK::(.*)$", out, re.M)
    if not match:
        raise ColabError(f"remote {op} gave no answer: {out.strip()[-300:]}")
    return json.loads(match[1])


ARM = """
g = subprocess.Popen([sys.executable, '/content/guard.py', str(A['seconds']), A['batch']],
                     stdout=open('/content/guard.log', 'w'), stderr=subprocess.STDOUT, start_new_session=True)
time.sleep(2)
card = subprocess.run(['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'], capture_output=True, text=True)
for d in ('in', 'meta', 'parts', 'failed'):
    os.makedirs(A['batch'] + '/' + d, exist_ok=True)
R = {'armed': g.poll() is None and bool(os.environ.get('TBE_RUNTIME_ADDR')), 'gpu': card.stdout.strip()}
"""
START = """
done = A['batch'] + '/DONE'
if os.path.exists(done):
    os.remove(done)
subprocess.Popen('python /content/worker.py %s --engines %s > %s/log.txt 2>&1; echo $? > %s' %
                 (A['batch'], A['engines'], A['batch'], done), shell=True, start_new_session=True)
R = {'started': True}
"""
POLL = """
b = A['batch']
found = [d + '/' + n for d in ('meta', 'parts', 'failed') for n in os.listdir(b + '/' + d) if n.endswith('.json')]
files = {f: [os.stat(b + '/' + f).st_size, os.stat(b + '/' + f).st_mtime_ns] for f in found}
log = open(b + '/log.txt', errors='replace').read().splitlines() if os.path.exists(b + '/log.txt') else []
R = {'files': files, 'steps': [l[:200] for l in log if l.startswith('STEP')][-3:],
     'done': open(b + '/DONE').read().strip() if os.path.exists(b + '/DONE') else None,
     'free_gb': shutil.disk_usage(b).free / 1e9}
"""


# ---------------------------------------------------------------- queue and results
def load_queue(path: Path) -> tuple[list[dict], list[tuple[str, str]]]:
    jobs, bad, seen = [], [], set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            job = json.loads(line)
            assert re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,120}", job["id"]), "bad id"
            assert job["id"].casefold() not in RESERVED, "reserved id"
            assert re.fullmatch(r"IN[A-Z0-9]{10}", job["isin"]), "bad or missing isin"
            if job.get("call_date") in (None, "", "unknown"):  # never guessed
                job["call_date"] = "unknown"
                job.setdefault("call_date_note", "date not known: the queue gives none")
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}|unknown", job["call_date"]), "bad call date"
            assert job.get("url", "").startswith("https://") or job.get("file"), "no https url or file"
            assert job.get("duration_s") is None or sweeper.number(job["duration_s"]), "bad duration"
            if job.get("file"):  # a file can be hashed here, so its recording is pinned
                with open(job["file"], "rb") as handle:
                    sha = hashlib.file_digest(handle, "sha256").hexdigest()
                assert job.get("sha256", sha) == sha, "the file is not the recording the queue names"
                job["sha256"] = sha
            key = (job["isin"], job.get("url") or job.get("file"))
            name = job["id"].casefold()  # Windows files do not tell the cases apart
            assert name not in seen and key not in seen, "duplicate call"
            seen |= {name, key}
            jobs.append(job)
        except (ValueError, KeyError, TypeError, AssertionError, OSError) as err:
            bad.append((f"line {number}", str(err)))
    return jobs, bad


class Store:
    """Everything that survives a lost machine: parts, checked results, the lasting failed list."""

    def __init__(self, out: Path, commit: str, engines: tuple, sources: dict | None = None, log=print):
        self.out, self.commit, self.engines = out, commit, engines
        self.sources = sources or {}
        self.log = log
        self.failures: dict[str, str] = {}     # what went wrong in this run, by call: the last reason
        self.parts = out / "_parts"
        self.records = out / "_run"  # the run's own files, apart from results
        for folder in (self.records, out / "_quarantine", *(self.parts / d for d in ("meta", "parts", "failed"))):
            folder.mkdir(parents=True, exist_ok=True)
        self.failed = self._table(state_dir() / "failed.json")
        for call, entry in list(self.failed.items()):
            if call in self.sources and entry.get("source") != self.sources[call]:
                del self.failed[call]  # another address under the same id
        self.duplicates = self._table(self.records / "duplicates.json")
        self.checked: set[str] = set()   # results already checked in this run
        self.recordings = None           # (isin, sha256) -> id, read once when first needed

    def _table(self, path: Path) -> dict:
        if not path.exists():
            return {}
        data = read_json(path)
        if isinstance(data, dict):
            return data
        self.quarantine(path)
        return {}

    def save_failed(self) -> None:
        for folder in (state_dir(), self.records):
            write_atomic(folder / "failed.json", json.dumps(self.failed, indent=1))

    def waiting(self, call: str) -> bool:
        return time.time() < self.failed.get(call, {}).get("not_before", 0)

    def quarantine(self, path: Path) -> None:
        os.replace(path, self.out / "_quarantine" / f"{path.name}.{time.time_ns()}")

    def done(self, job: dict) -> bool:
        if job["id"] in self.duplicates or job["id"] in self.checked:
            return True
        path = self.out / f"{job['id']}.json"
        if not path.exists():
            return False
        doc = read_json(path)
        if (isinstance(doc, dict) and not flaw(doc) and same_recording(doc, job)
                and not problems(doc, job, self.engines, self.commit)):
            self.checked.add(job["id"])
            return True
        self.quarantine(path)  # a broken or outdated result is redone, never skipped or relabelled
        return False

    def meta_ok(self, job: dict, meta) -> bool:
        return isinstance(meta, dict) and bool(meta.get("sha256")) and same_recording(meta, job)

    def part_ok(self, job: dict, meta: dict, engine: str, data) -> bool:
        """The one test of a saved engine output, fresh or old: bound to this call, recording, code and
        model, and passing the checks a finished result passes (shape, timing, coverage)."""
        model, revision = MODELS[engine]
        if not (isinstance(data, dict) and all(data.get(k) == meta.get(k) for k in BINDING)
                and (data.get("model"), data.get("revision")) == (model, revision)):
            return False
        alone = {**{k: meta.get(k) for k in BINDING}, "search_only": True, "duration_s": meta.get("duration_s"),
                 "chunks": meta.get("chunks"), "models": {engine: {"model": model, "revision": revision}},
                 "engines": {engine: data.get("items")}}
        return not problems(alone, job, (engine,), meta.get("code_commit"))

    def adopt(self, job: dict, folders: list[Path]) -> None:
        """Copy (never move) the sound parts an earlier run saved for this recording, made by the same
        worker and check files."""
        meta_path, *part_paths = self.files(job["id"])
        for folder in map(Path, folders):
            if (folder / "_parts").is_dir():
                folder = folder / "_parts"
            meta = read_json(folder / "meta" / f"{job['id']}.json")
            if not (self.meta_ok(job, meta) and same_code(meta.get("code_commit"), self.commit)):
                continue
            if (meta.get("source") is None and not job.get("sha256")
                    and source_in_queue(folder, job["id"]) != source_of(job)):
                continue  # no proof of the address it came from: hear it again
            old, meta = meta, meta | {"code_commit": self.commit, "source": source_of(job)}
            held_meta = read_json(meta_path) if meta_path.exists() else None
            if held_meta and held_meta.get("sha256") != meta["sha256"]:
                continue
            for engine, path in zip(self.engines, part_paths):
                data = read_json(folder / "parts" / f"{job['id']}.{engine}.json")
                if path.exists() or not (isinstance(data, dict) and data.get("code_commit") == old["code_commit"]):
                    continue
                data = data | {"code_commit": self.commit}
                if self.part_ok(job, meta, engine, data):
                    if not meta_path.exists():
                        write_atomic(meta_path, json.dumps(meta))
                    write_atomic(path, json.dumps(data))

    def files(self, call: str) -> list[Path]:
        return [self.parts / "meta" / f"{call}.json",
                *(self.parts / "parts" / f"{call}.{e}.json" for e in self.engines)]

    def usable(self, job: dict) -> list[Path]:
        """The saved files that count: the meta, then each sound part. Others are moved aside."""
        meta_path, *part_paths = self.files(job["id"])
        meta = read_json(meta_path) if meta_path.exists() else None
        if not (self.meta_ok(job, meta) and meta.get("code_commit") == self.commit):
            want = {k: job.get(k) for k in ("id", "isin", "call_date", "sha256") if job.get(k)} | {"code_commit": self.commit}
            differs = ", ".join(k for k, v in want.items() if (meta or {}).get(k) != v) or "source address"
            for path in (meta_path, *part_paths):
                if path.exists():
                    self.quarantine(path)
                    self.failures[job["id"]] = f"saved output differs from the queue in: {differs}"
            return []
        good = [meta_path]
        for engine, path in zip(self.engines, part_paths):
            if not path.exists():
                continue
            if self.part_ok(job, meta, engine, read_json(path)):
                good.append(path)
            else:
                self.quarantine(path)
                self.failures[job["id"]] = f"{engine}: output failed the checks"
        return good

    def assemble(self, job: dict) -> bool:
        try:
            return self._assemble(job)
        except (OSError, MemoryError):
            raise
        except Exception as err:  # one malformed call never stops the rest
            for path in self.files(job["id"]):
                if path.exists():
                    self.quarantine(path)
            self.failures[job["id"]] = f"malformed saved output: {type(err).__name__}"
            return False

    def _assemble(self, job: dict) -> bool:
        good = self.usable(job)
        if len(good) != 1 + len(self.engines):
            return False
        meta, *parts = [read_json(p) for p in good]
        if self.recordings is None:
            self.recordings = {}
            for other in self.out.glob("*.json"):
                doc = read_json(other)
                if isinstance(doc, dict) and doc.get("sha256"):
                    self.recordings[doc.get("isin"), doc["sha256"]] = other.stem
        original = self.recordings.get((job["isin"], meta["sha256"]))
        if original and original != job["id"]:
            self.duplicates[job["id"]] = original  # one row per company and recording
            write_atomic(self.records / "duplicates.json", json.dumps(self.duplicates, indent=1))
            return True
        doc = {**{k: meta.get(k) for k in BINDING}, "search_only": True, "sure": False, "audio_note": AUDIO_NOTE,
               "call_date_note": job.get("call_date_note"),
               "filed_at": job.get("filed_at"), "company": job.get("company"), "source": meta.get("source"),
               "duration_s": meta.get("duration_s"), "chunks": meta.get("chunks"),
               "sent_s": sum(b - a for a, b in meta.get("chunks") or []), "drive_copy": meta.get("drive_copy"),
               "models": {e: {k: p.get(k) for k in ("model", "revision", "versions")}
                          for e, p in zip(self.engines, parts)},
               "engines": {e: p.get("items") for e, p in zip(self.engines, parts)},
               "seconds": {e: p.get("seconds") for e, p in zip(self.engines, parts)}}
        if job.get("file"):
            doc["recording_file"] = str(Path(job["file"]).resolve())
        doc["seal"] = seal(doc)
        wrong = problems(doc, job, self.engines, self.commit)
        if wrong:
            for path in good:
                self.quarantine(path)
            self.failures[job["id"]] = "check: " + "; ".join(wrong)
            return False
        write_atomic(self.out / f"{job['id']}.json", json.dumps(doc))
        self.recordings[job["isin"], doc["sha256"]] = job["id"]
        self.checked.add(job["id"])
        if self.failed.pop(job["id"], None):
            self.save_failed()
        return True

    def todo(self, jobs: list[dict]) -> list[dict]:
        return [job for job in jobs
                if not (self.done(job) or self.assemble(job)) and not self.waiting(job["id"])]

    def heard(self, jobs: list[dict]) -> int:
        """Sound engine outputs held for these calls. The meta alone, or a bad output, is no progress."""
        count = 0
        for job in jobs:
            with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):  # malformed: counts nothing
                count += max(0, len(self.usable(job)) - 1)
        return count


MADE_BY = ("audio_colab_worker.py", "audio_colab_check.py")  # the files that shape an output


def plain(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def source_in_queue(folder: Path, call: str) -> str | None:
    """The address the run that wrote `folder` was started with, from the queue kept in or beside it."""
    folder = folder.parent if folder.name == "_parts" else folder
    for path in (folder / "_run" / "remaining.jsonl", folder.parent / f"{folder.name}_queue.jsonl"):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip() and (row := json.loads(line))["id"] == call:
                    return source_of(row)
    return None


def code_commit() -> str:
    """A hash of the files that decide the content, so another change to the repo keeps saved parts usable."""
    digest = hashlib.sha256()
    for name in MADE_BY:
        digest.update(name.encode() + b"\0" + plain((HERE / name).read_bytes()) + b"\0")
    return "files-" + digest.hexdigest()


def same_code(old, current: str) -> bool:
    """`old` is `current`, or a git commit (as earlier runs stored) whose versions of these files are byte-identical."""
    if old == current:
        return True
    if not (isinstance(old, str) and re.fullmatch(r"[0-9a-f]{40}", old)):
        return False
    for name in MADE_BY:
        then = subprocess.run(["git", "-C", str(HERE), "show", f"{old}:./{name}"], capture_output=True,
                              creationflags=NO_WINDOW)
        if then.returncode or plain(then.stdout) != plain((HERE / name).read_bytes()):
            return False
    return True


def relay(job: dict, session: str, remote_path: str) -> dict:
    """A recording refused to Colab: PC memory to Drive and to the machine, never to the SSD."""
    proc = subprocess.run([str(TOOL_PYTHON), str(HERE / "audio_colab_relay.py"), session, remote_path,
                           f"{DRIVE}/{job['isin']}/{job['id']}"], input=job["url"], capture_output=True, text=True,
                          timeout=900, creationflags=NO_WINDOW)
    if proc.returncode:
        raise ColabError("relay: " + scrub(proc.stderr.strip()[-300:]))
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------- one lease
def allocate(floor: float, log) -> str:
    """The one request of this command. Anything but a clear success leaves it charged and open."""
    if blocking_leases():
        raise Abort("a lease is still open")
    try:
        balance, _, count = usage()
        strangers = assignments()
    except ColabError as err:
        raise Abort(f"the account cannot be read, so nothing is asked for: {str(err)[-300:]}") from None
    if count or strangers:
        revoke_proofs()
        raise Abort(f"another Colab machine is on this account; nothing started beside it: {[r[0] for r in strangers]}")
    sweeper_alive()  # immediately before the booking and the request
    grant = book(balance, floor, log)
    session = open_lease("audio-" + uuid.uuid4().hex[:8], grant, balance)["name"]
    try:
        colab("new", "-s", session, "--gpu", GPU, timeout=300)
    except ColabError as err:  # no text counts as a harmless refusal
        raise Abort(f"no {GPU}: {str(err)[-300:]}") from None
    rows = assignments()
    ours = [r for r in rows if r[0] == session]
    if len(ours) != 1 or len(rows) != 1 or GPU not in ours[0][2]:
        raise Abort(f"expected exactly one {GPU} of ours, got {[(r[0], r[2]) for r in rows]}")
    write_atomic(lease_file(session, "endpoint"), ours[0][1])
    return session


def check_rate(log, tries: int = 12, pause: float = 15) -> float:
    for _ in range(tries):
        _, rate, count = usage()
        if rate > MAX_RATE or count > 1:
            raise Abort(f"charge {rate}/h with {count} machines is more than one {GPU}")
        if rate > 0 and count == 1:
            return rate
        time.sleep(pause)
    raise Abort("the charge still reads 0: a stale reading is not trusted")


def fetch(name: str, size: int, work: Path, store: Store, session: str) -> bool:
    """One small file off the machine: to a temporary path, parsed, then moved into place."""
    temp = work / "download.tmp"
    temp.unlink(missing_ok=True)
    colab("download", "-s", session, f"{REMOTE}/{name}", str(temp), timeout=300)
    if not temp.exists() or temp.stat().st_size != size or not isinstance(read_json(temp), dict):
        return False
    if name.startswith("meta/"):  # which address this recording came from
        data = read_json(temp)
        call = name.split("/", 1)[1].removesuffix(".json")
        write_atomic(temp, json.dumps(data | {"source": store.sources.get(call)}))
    os.replace(temp, store.parts / name)
    return True


def lease(jobs: list[dict], store: Store, work: Path, *,
          lease_s: float, floor: float, poll_s: float, stall_s: float, log) -> str:
    """One machine from allocation to confirmed stop."""
    began = time.time()
    why = "lost"
    try:
        session = allocate(floor, log)
        began = time.time()
        colab("upload", "-s", session, str(HERE / "audio_colab_guard.py"), "/content/guard.py")
        armed = remote("arm", ARM, work, session, {"seconds": lease_s, "batch": REMOTE})
        if not armed["armed"]:
            raise Abort("the machine could not arm its own timer")
        if GPU not in armed["gpu"] or "\n" in armed["gpu"]:
            raise Abort(f"not one {GPU}: {armed['gpu']}")
        log(f"{time.strftime('%H:%M:%S')} lease armed: {session} ends itself in {lease_s / 60:.0f} min ({armed['gpu']})")
        log(f"charge {check_rate(log)}/h")
        for name in ("audio_colab_worker.py", "audio_colab_check.py"):
            colab("upload", "-s", session, str(HERE / name), "/content/" + name.replace("audio_colab_worker", "worker"))
        jobs_file = work / "jobs.json"
        try:
            listing = []
            for job in jobs:
                item = {k: job[k] for k in ("id", "isin", "call_date", "url", "duration_s", "sha256") if k in job}
                item["code_commit"] = store.commit
                if job.get("file"):
                    item["file"] = f"{REMOTE}/in/{job['id']}.src"
                    colab("upload", "-s", session, job["file"], item["file"])
                listing.append(item)
            jobs_file.write_text(json.dumps(listing), encoding="utf-8")
            colab("upload", "-s", session, str(jobs_file), f"{REMOTE}/jobs.json")
        finally:
            jobs_file.unlink(missing_ok=True)  # it holds the addresses
        for job in jobs:  # the machine skips an engine whose output it is given
            for path in store.usable(job):
                colab("upload", "-s", session, str(path), f"{REMOTE}/{path.parent.name}/{path.name}")
        why = watch(jobs, store, work, session, began, lease_s=lease_s, floor=floor, poll_s=poll_s,
                    stall_s=stall_s, log=log)
    finally:
        stop_owned(log)
        log(f"machine stopped after {(time.time() - began) / 60:.0f} min")
    return why


def watch(jobs: list[dict], store: Store, work: Path, session: str, began: float, *, lease_s: float, floor: float,
          poll_s: float, stall_s: float, log) -> str:
    """Returns why the lease ended: done, lost, stalled, lease over, disk full or units."""
    by_id = {j["id"]: j for j in jobs}
    args = {"batch": REMOTE, "engines": ",".join(store.engines)}
    remote("start", START, work, session, args)
    errors, readings, got, relayed, waiting = 0, 0, {}, {}, set()
    last_change, seen = time.time(), None
    end = began + lease_s - min(300.0, lease_s / 5)
    tick = getattr(store, "tick", None)  # a store that feeds a running machine (slide_feeder) sends its next work here
    while True:
        time.sleep(poll_s)
        try:
            state = remote("poll", POLL, work, session, args)
            broken = 0
            for name, stamp in sorted(state["files"].items()):
                size = stamp[0]
                call = name.split("/", 1)[1].removesuffix(".json")
                if name.startswith("parts/"):
                    call = call.rsplit(".", 1)[0]
                if got.get(name) == stamp or call not in by_id:
                    continue
                if not fetch(name, size, work, store, session):
                    broken += 1
                    continue
                got[name] = stamp
                if call in relayed and name.startswith("meta/"):
                    meta = read_json(store.parts / name)
                    if meta.get("sha256") != relayed[call]["sha256"]:
                        store.quarantine(store.parts / name)
                        store.failures[call] = "the machine did not receive the recording that was relayed"
                        continue
                    meta["drive_copy"] = relayed[call]["drive"]
                    write_atomic(store.parts / name, json.dumps(meta))
                if name.startswith("failed/"):
                    reason = (read_json(store.parts / name) or {}).get("reason", "unknown")
                    (store.parts / name).unlink()
                    job = by_id[call]
                    if reason.startswith("fetch") and job.get("url") and call not in relayed:
                        try:
                            copy = relay(job, session, f"{REMOTE}/in/{call}.src")
                            relayed[call] = copy
                            waiting.add(call)
                        except (ColabError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as err:
                            store.failures[call] = f"{reason}; {err}"
                    else:
                        store.failures[call] = reason
                if not (store.out / f"{call}.json").exists() and store.assemble(by_id[call]):
                    log(f"checked {call}")  # results after every call
            errors = errors + 1 if broken else 0
            if tick and state["done"] is None:
                tick(session)  # it must handle its own upload failures
        except ColabError as err:
            errors += 1
            log(f"poll failed: {str(err)[-200:]}")
            state = None
        if errors >= 3:
            log("three failures in a row: ending this lease")
            return "lost"
        if state:
            now = (state["files"], state["steps"], state["done"])
            if now != seen:
                seen, last_change = now, time.time()
                log(f"{time.strftime('%H:%M:%S')} {scrub(' | '.join(state['steps']))}")
            complete = all(got.get(n) == s for n, s in state["files"].items()
                           if not n.startswith("failed/"))
            if state["done"] is not None and complete:
                if waiting and time.time() < end:
                    waiting.clear()
                    got = {n: s for n, s in got.items() if not n.startswith("failed/")}
                    remote("start", START, work, session, args)
                    seen, last_change = None, time.time()
                    continue
                if state["done"] != "0":
                    log(f"worker ended with status {state['done']}")
                return "done"
            if state["free_gb"] < 3:
                log("machine disk nearly full: ending this lease")
                return "disk full"
        if time.time() > end:
            log("lease nearly over")
            return "lease over"
        if time.time() - last_change > stall_s:
            log("no progress: ending this lease")
            return "stalled"
        try:
            balance, rate, count = usage()
            readings = 0
        except ColabError:
            readings += 1
            if readings >= 3:
                log("three failed unit readings in a row: ending this lease")
                return "units"
            continue
        if balance < floor or rate > MAX_RATE or count > 1:
            log(f"units {balance} at {rate}/h with {count} machines: ending this lease")
            return "units"


def run(queue_file: Path, out: Path, *, batch: int = 20, floor: float = UNIT_FLOOR, lease_s: float = LEASE_S,
        poll_s: float = 45, stall_s: float = STALL_S, engines: tuple = ENGINES, log=print,
        parts_from: list[Path] = ()) -> dict:
    with controller_lock():
        return _run(queue_file, out, batch=batch, floor=floor, lease_s=lease_s, poll_s=poll_s, stall_s=stall_s,
                    engines=engines, log=log, parts_from=parts_from)


def _run(queue_file: Path, out: Path, *, batch: int = 20, floor: float = UNIT_FLOOR, lease_s: float = LEASE_S,
         poll_s: float = 45, stall_s: float = STALL_S, engines: tuple = ENGINES, log=print,
         parts_from: list[Path] = ()) -> dict:
    """`run`, for a caller that already holds the controller lock."""
    if not (sweeper.number(floor) and floor >= UNIT_FLOOR and sweeper.number(lease_s) and 0 < lease_s <= LEASE_S):
        raise Abort(f"a lease is over 0 and at most {LEASE_S / 60:.0f} min and the floor at least {UNIT_FLOOR}")
    if batch < 1:
        raise Abort("a batch is at least one call")
    if out.exists() and any(out.iterdir()):
        raise Abort(f"{out} is not empty; every run writes into a fresh folder")
    out.mkdir(parents=True, exist_ok=True)
    work = out / "_work"
    work.mkdir(exist_ok=True)
    if "cohere" not in engines or "nemotron" not in engines or not set(engines) <= set(MODELS):
        raise Abort("engines must be known and include cohere (main text) and nemotron (voices)")
    if blocking_leases():
        stop_owned(log)  # whatever a lost controller left behind
        raise Abort("an earlier lease is still open and blocks every start; the sweeper closes it after its "
                    "hard end plus 30 minutes")
    jobs, bad = load_queue(queue_file)
    sources = {j["id"]: source_of(j) for j in jobs}
    store = Store(out, code_commit(), engines, sources, log)
    for line, reason in bad:
        log(f"refused queue {line}: {reason}")
    write_atomic(store.records / "rejected.json", json.dumps(dict(bad), indent=1))
    note_dir(out)
    for job in jobs:
        store.adopt(job, parts_from)
    group, why = store.todo(jobs)[:batch], "nothing to do"
    before = store.heard(group)
    try:
        if group:
            if shutil.disk_usage(out).free < 2e9:
                raise Abort("under 2 GB free for results")
            why = "lost"
            write_atomic(state_dir() / "batch.json", json.dumps([j["id"] for j in group]))  # before the lease
            booked = (read_json(state_dir() / "allowance.json") or {}).get("booked")
            try:
                why = lease(group, store, work, lease_s=lease_s, floor=floor, poll_s=poll_s,
                            stall_s=stall_s, log=log)
            except ColabError as err:
                log(f"lease failed: {str(err)[-300:]}")
            except Abort:  # a guard refused before any machine was asked for: nothing to weigh
                if (read_json(state_dir() / "allowance.json") or {}).get("booked") == booked:
                    group = []
                raise
    finally:  # also when the run is stopped: what is unfinished, ready for the next start
        weigh(store, group, why, store.heard(group) <= before, log)
        left = [j for j in jobs if not store.done(j)]
        write_atomic(store.records / "unfinished.json", json.dumps(
            {j["id"]: store.failed.get(j["id"], {}).get("reason") or f"not reached: {why}" for j in left}, indent=1))
        write_atomic(store.records / "remaining.jsonl", "".join(json.dumps(j) + "\n" for j in left))
    return {"stopped": why, "left": len(left),
            "failed": sorted(j["id"] for j in left if store.failed.get(j["id"], {}).get("fails", 0) >= LOOK),
            "refused": len(bad), "duplicates": len(store.duplicates), "leases": int(bool(group))}


def weigh(store: Store, group: list[dict], why: str, nothing: bool, log) -> None:
    """Turn what went wrong in a run into waiting times. It is the machine's fault when no failure is
    about one recording and either no sound engine output was saved, or no call finished and the machine
    gave out or all failed alike. Such faults pace the next start 1 h, 4 h, a day, until an output."""
    if not group:
        return
    pause = state_dir() / "pause.json"
    done = {j["id"] for j in group if store.done(j)}
    wrong = {c: r for c, r in store.failures.items() if c not in done}
    one_recording = any(r.split(":")[0] not in MODELS for r in wrong.values())
    alike = not done and len(group) > 1 and (why in ("lost", "stalled") or len(wrong) == len(group))
    if not nothing:
        pause.unlink(missing_ok=True)
    if not one_recording and (nothing or alike):
        ids = [j["id"] for j in group]
        reason = next(iter(wrong.values()), f"machine {why}")
        wrong = {c: reason for c in machine_fault(pause, ids, reason, log, WAITS[:3])}
    for call, reason in wrong.items():
        later(store.failed, call, reason, store.sources.get(call), log)
    store.save_failed()


# ---------------------------------------------------------------- the starter
NEXT_ENGINES = ("whisper", "cohere", "nemotron", "ultra")  # the local card's set plus Colab's speaker model


def next_batch(queues: list[Path], root: Path, done_in: list[Path] = (), *, batch: int = BATCH,
               parts_from: list[Path] = (), engines: tuple = NEXT_ENGINES, log=print, **options) -> dict:
    """Run the first unfinished rows of the queues, inside the existing allowance only.

    Nothing is started, and it says why, when any guard would refuse.
    """
    try:
        with controller_lock():
            try:
                if blocking_leases():
                    return {"stopped": "a lease is open", "leases": 0}
            except Abort as err:  # a damaged lease file: nothing is spent
                return {"stopped": str(err), "leases": 0}
            if why := cannot_start():
                return {"stopped": why, "leases": 0}
            root.mkdir(parents=True, exist_ok=True)
            earlier = sorted((p for p in root.glob("c*") if p.is_dir() and p.name[1:].isdigit()),
                             key=lambda p: int(p.name[1:]))
            for folder in [*done_in, *earlier]:
                note_dir(folder)
            jobs = unfinished([j for q in queues for j in load_queue(q)[0]])[:min(batch, BATCH)]
            if not jobs:
                return {"stopped": "nothing to do", "leases": 0}
            number = 1 + max((int(m[1]) for p in root.glob("c*") if (m := re.match(r"c(\d+)(?:_|$)", p.name))),
                             default=0)
            queue_path, out = root / f"c{number}_queue.jsonl", root / f"c{number}"
            write_atomic(queue_path, "".join(json.dumps(j) + "\n" for j in jobs))

            def both(message: str) -> None:  # a hidden task has no screen
                with open(root / f"c{number}.log", "a", encoding="utf-8") as handle:
                    handle.write(message + "\n")
                log(message)

            summary = _run(queue_path, out, batch=len(jobs), engines=engines, log=both,
                           parts_from=[*earlier, *parts_from], **options)
            both(json.dumps(summary))
            return summary
    except Busy:
        return {"stopped": "another controller is running", "leases": 0}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["run", "next", "stop", "allow"])
    parser.add_argument("units", type=float, nargs="?", help="for `allow`")
    parser.add_argument("--reason", default="", help="for `allow`")
    parser.add_argument("--queue", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--batch", type=int, help="run: 20; next: 12")
    parser.add_argument("--queues", type=Path, nargs="+", help="for `next`, front first")
    parser.add_argument("--root", type=Path, help="for `next`: holds cN_queue.jsonl and cN")
    parser.add_argument("--done-in", type=Path, nargs="*", default=[], help="for `next`: other result folders")
    parser.add_argument("--parts-from", type=Path, nargs="*", default=[], help="earlier runs' saved parts, copied")
    parser.add_argument("--floor", type=float, default=UNIT_FLOOR)
    parser.add_argument("--lease-min", type=float, default=LEASE_S / 60)
    parser.add_argument("--engines", help="add witnesses: turbo, ultra")
    args = parser.parse_args()
    log = lambda m: print(m, flush=True)
    try:
        if args.command == "allow":
            with controller_lock():
                allow(args.units, args.reason)
            print(json.dumps(allowance()))
            return
        if args.command == "stop":
            with controller_lock():
                stop_owned(log)
            print(assignments() or "no sessions")
            return
        engines = tuple(args.engines.split(",")) if args.engines else None
        if args.command == "next":
            if not (args.queues and args.root):
                parser.error("next needs --queues and --root")
            summary = next_batch(args.queues, args.root, args.done_in, batch=args.batch or 12,
                                 parts_from=args.parts_from, engines=engines or NEXT_ENGINES, floor=args.floor,
                                 lease_s=args.lease_min * 60, log=log)
            if summary["leases"] == 0:
                if summary["stopped"] != "a lease is open":
                    log(summary["stopped"])
                return
        else:
            summary = run(args.queue, args.out, batch=args.batch or 20, floor=args.floor,
                          lease_s=args.lease_min * 60, engines=engines or ENGINES, log=log,
                          parts_from=args.parts_from)
        print(json.dumps(summary))
        if summary["left"] or summary["refused"]:
            sys.exit(2)  # some row of the queue is unfinished
    except (Abort, Busy, ColabError) as err:
        print(f"STOPPED: {err}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
