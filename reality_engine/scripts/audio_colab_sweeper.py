"""The independent cutoff for Colab machines, separate from the controller (T-263).

  python audio_colab_sweeper.py sweep | install | remove | status

WHILE INSTALLED, THE COLAB ACCOUNT BELONGS TO THE RUNNER: a hidden Windows task runs `sweep`
every 5 minutes and at logon, and stops every session that no live lease names, whoever
started it. A lease is a file written before the machine is asked for (leases/<name>.json).
It is live until abandoned, closed or past its hard end. It closes, charged in full, only
when its hard end plus 30 minutes has passed and two good lists since then show no such
machine. A damaged file protects nothing. A clock behind any recorded time makes no lease
live and closes nothing. This file imports nothing from the controller. Standard library
only; `install` copies it into the fixed state folder.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

STATE = Path.home() / ".reality_audio_colab"
COLAB = str(Path.home() / ".local" / "bin" / "colab.exe")
GRACE_S = 30 * 60    # after the hard end, before unseen counts for anything
HARD_S = 100 * 60    # a lease is live at most this long from the request
SWEEP_S = 5 * 60     # how late the sweeper can be: the overhead booked on top of the hard end
BEAT_S = 10 * 60     # an older heartbeat: no machine is asked for
SKEW_S = 2           # reading the clock: a time further ahead than this is not believed
VERSION = 4          # of the heartbeat: an older installed sweeper is not trusted
SETTLED = "hard end plus grace passed and two lists showed no machine"
TASK = "RealityAudioColabSweeper"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def colab(*args: str) -> tuple[int, str]:
    done = subprocess.run([COLAB, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=120, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    return done.returncode, done.stdout + done.stderr


def note(text: str) -> None:
    text = re.sub(r"https?://\S+|eyJ[\w.-]+|(token=|Bearer\s+)\S+", "<redacted>", text)
    path = STATE / "sweeper.log"
    if path.exists() and path.stat().st_size > 1_000_000:
        path.replace(STATE / "sweeper.log.1")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{time.strftime('%F %T')} {text}\n")


def listing(run) -> list | None:
    """The sessions, or None when the answer cannot be trusted."""
    try:
        code, out = run("sessions")
    except (OSError, subprocess.TimeoutExpired) as err:
        note(f"cannot list sessions: {type(err).__name__}")
        return None
    rows = re.findall(r"^\[(.*?)\] (\S+) \| Hardware: (\S+)", out, re.M)
    if code or (not rows and "No active sessions found on server" not in out):
        note(f"cannot read the session list: {out.strip()[-200:]}")
        return None
    return rows


# ---------------------------------------------------------------- shared with the controller
def number(value) -> bool:
    """A finite, non-negative, plausible number. NaN, infinity, text and huge values are not."""
    return type(value) in (int, float) and 0 <= value < 1e11


def small_json(path: Path):
    if path.stat().st_size > 4096:
        raise ValueError("too large")
    return json.loads(path.read_text(encoding="utf-8"))


def need(condition: bool) -> None:
    if not condition:
        raise ValueError("bad field")


def read_leases(folder: Path) -> tuple[list[dict], list[str]]:
    """(sound leases, open or closed; names of damaged files). Each file is judged on its own."""
    found, damaged = [], []
    for path in sorted((folder / "leases").glob("*.json")):
        try:
            record = small_json(path)
            need(isinstance(record, dict) and record["name"] == path.stem and record["state"] == "requested")
            need(all(number(record[k]) for k in ("start", "hard_end", "worst_s")))
            need(abs(record["hard_end"] - record["start"] - HARD_S) < 1 and record["worst_s"] == HARD_S + SWEEP_S)
            record["closed"] = None
            if path.with_suffix(".closed").exists():  # only `close` writes one, after the grace, in full
                record["closed"] = closed = small_json(path.with_suffix(".closed"))
                need(closed["why"] == SETTLED and closed["seconds"] == record["worst_s"])
                need(number(closed["at"]) and closed["at"] > record["hard_end"] + GRACE_S)
            endpoint = path.with_suffix(".endpoint")
            record["endpoint"] = endpoint.read_text(encoding="utf-8")[:256] if endpoint.exists() else None
            record["abandoned"] = path.with_suffix(".abandoned").exists()
            found.append(record)
        except Exception:  # whatever the damage, the other files are still handled
            damaged.append(path.name)
    return found, damaged


def put(path: Path, text: str) -> None:
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def beat_age(folder: Path, now: float) -> float | None:
    """Seconds since the heartbeat written inside the file; None when it is not to be believed."""
    try:
        beat = small_json(folder / "sweeper.beat")
        need(beat["version"] == VERSION and number(beat["at"]) and beat["at"] <= now + SKEW_S)
        return now - beat["at"]
    except Exception:
        return None


def installed() -> bool:
    try:
        return subprocess.run(["schtasks", "/Query", "/TN", TASK], capture_output=True, timeout=60,
                              creationflags=NO_WINDOW).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def wake() -> bool:
    """Ask the installed sweeper task to run now (best effort)."""
    try:
        return subprocess.run(["schtasks", "/Run", "/TN", TASK], capture_output=True, timeout=60,
                              creationflags=NO_WINDOW).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def clock_ok(folder: Path, now: float, leases: list[dict]) -> bool:
    """False when the clock is behind any time already written down on this PC."""
    path = folder / "clock"
    try:
        high = small_json(path) if path.exists() else 0
        need(number(high))
    except Exception:
        put(path, json.dumps(now))  # a damaged mark counts once
        return False
    marks = [x["start"] for x in leases] + [x["closed"]["at"] for x in leases if x["closed"]]
    if any(mark > now + SKEW_S for mark in [high, *marks]):
        return False
    put(path, json.dumps(max(now, high)))
    return True


def names(lease: dict, row: tuple) -> bool:
    return row[0] == lease["name"] or (row[0] == "?" and row[1] == lease["endpoint"])


def close(folder: Path, lease: dict, at: float) -> None:
    try:
        with open(folder / "leases" / f"{lease['name']}.closed", "x", encoding="utf-8") as handle:
            json.dump({"seconds": lease["worst_s"], "why": SETTLED, "at": at}, handle)
    except FileExistsError:
        pass  # already closed


def settle(folder: Path, lease: dict, rows: list, now: float) -> bool:
    """The one way a lease is closed, always at its full worst case.

    Call it with a good session list. Nothing counts before the hard end plus the grace, then
    two lists at least half a sweep apart must both lack the machine.
    """
    seen = folder / "leases" / f"{lease['name']}.seen"
    late = lease["hard_end"] + GRACE_S
    if any(names(lease, r) for r in rows) or now <= late:
        seen.unlink(missing_ok=True)
        return False
    try:
        first = small_json(seen)
        need(number(first) and late < first <= now)
    except Exception:
        put(seen, json.dumps(now))
        return False
    if now - first < SWEEP_S / 2:
        return False
    close(folder, lease, now)
    return True


def sweep(run=colab, now=None) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    now = time.time() if now is None else now
    rows = listing(run)
    if rows is None:
        return None
    records, damaged = read_leases(STATE)
    for name in damaged:
        note(f"damaged lease file {name}: it protects nothing")
    sound = clock_ok(STATE, now, records)
    if not sound:
        note("the clock is behind a recorded time: no lease is live, nothing closes, no heartbeat")
    open_leases = [x for x in records if x["closed"] is None]
    live = [x for x in open_leases if sound and not x["abandoned"] and now <= x["hard_end"]]
    doomed = [r for r in rows if not any(names(x, r) for x in live)]
    ended, failed = [], False
    for row in doomed:
        name, endpoint, hardware = row
        for key in ([endpoint] if name == "?" else [name, endpoint]):
            try:
                code, out = run("stop", "-s", key)
            except (OSError, subprocess.TimeoutExpired) as err:
                code, out = 1, type(err).__name__
            if code == 0 and not re.search(r"(?i)failed|not found", out):
                ended.append(row)
                note(f"stop accepted for [{name}] {hardware}: no live lease")
                break
        else:
            failed = True
            note(f"COULD NOT END [{name}] {hardware}: {out.strip()[-200:]}")
    after = listing(run) if doomed else rows
    if after is None:
        return None
    if any(r[1] in {x[1] for x in after} for r in ended):
        failed = True
        note("a stopped session is still listed")
    if not sound:
        return None
    for lease in open_leases:
        if settle(STATE, lease, after, now):
            note(f"lease {lease['name']} closed at its full worst case")
    if not failed:  # the controller asks for no machine without a fresh one of these
        put(STATE / "sweeper.beat", json.dumps({"version": VERSION, "at": now}))


def quiet(run=colab, wait=time.sleep) -> bool:
    """Two good lists, both empty, half a sweep apart."""
    if listing(run) != []:
        return False
    wait(SWEEP_S / 2)
    return listing(run) == []


def install() -> None:
    print("checking twice, 150 s apart, that the Colab account has no session")
    if not quiet():
        sys.exit("NOT installed: a session is running or the list cannot be read")
    STATE.mkdir(parents=True, exist_ok=True)
    target = STATE / "sweeper.py"
    shutil.copyfile(__file__, target)
    pythonw = Path(sys.executable).with_name("pythonw.exe")  # no console, no window
    script = f"""
$a = New-ScheduledTaskAction -Execute '{pythonw}' -Argument '-I -B "{target}" sweep'
$t = @((New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)),
       (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME))
$s = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -MultipleInstances IgnoreNew `
     -ExecutionTimeLimit (New-TimeSpan -Minutes 4) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName '{TASK}' -Action $a -Trigger $t -Settings $s -Force | Out-Null
"""
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, creationflags=NO_WINDOW)
    subprocess.run([sys.executable, "-I", "-B", str(target), "sweep"], check=True, creationflags=NO_WINDOW)
    print(f"installed {TASK}: {target}. The Colab account now belongs to the runner until `remove`.")


def status(run=colab) -> None:
    records, damaged = read_leases(STATE)
    task, age = installed(), beat_age(STATE, time.time())
    print(json.dumps({"installed": task, "heartbeat_age_s": None if age is None else round(age),
                      "sweeper_allows_a_start": task and age is not None and age <= BEAT_S,
                      "sessions": listing(run), "damaged_files": damaged,
                      "open_leases": [x["name"] for x in records if not x["closed"]]}))


def remove() -> None:
    beat = STATE / "sweeper.beat"
    beat.unlink(missing_ok=True)  # no start is permitted from here, whatever happens to the task
    subprocess.run(["schtasks", "/Delete", "/TN", TASK, "/F"], check=True, creationflags=NO_WINDOW)
    beat.unlink(missing_ok=True)  # a sweep that was still running may have written another


def main() -> None:
    commands = {"install": install, "remove": remove, "uninstall": remove, "status": status}
    command = sys.argv[1] if len(sys.argv) == 2 else ""
    if command in commands:
        commands[command]()
    elif command == "sweep":
        try:
            sweep()
        except Exception as err:  # a silent death would look like a quiet account
            note(f"sweeper error: {type(err).__name__}: {err}")
    else:
        print("usage: audio_colab_sweeper.py sweep | install | remove | status", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
