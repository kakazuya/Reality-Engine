"""Release-day commands for the sealed forecast log (T-266). Order and file shapes: docs/FORECAST_LOG.md."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

from . import forecast_log as fl
from . import forecast_score as fs

NEEDS = {"init": "remote", "january": "inputs remote", "log": "rows isins remote", "event": "rows remote", "outcome": "rows remote",
         "copy": "remote", "rebuild": "folder remote", "verify": "remote", "score": "remote"}
TIMEOUT = 120  # seconds for one rclone call

def _unique(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise fl.ForecastRefused(f"duplicate key in JSON: {[key for key, _ in pairs]}")
    return dict(pairs)

def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)

def _rclone(program, *args):
    """One headless rclone call. Its messages are never printed: they can name the remote's settings."""
    try:
        return subprocess.run([program, *args, "--ask-password=false"], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise fl.ForecastRefused(f"rclone {args[0]} did not finish: {type(exc).__name__}") from exc

def drive_listing(program, remote) -> list[tuple[str, str, str]]:
    """A fresh listing as (seal name, sha256, time Drive created the file)."""
    done = _rclone(program, "lsjson", "--hash", "--drive-use-created-date", remote)
    if done.returncode == 3:  # the folder does not exist yet
        return []
    if done.returncode:
        raise fl.ForecastRefused(f"Drive listing failed: rclone exit {done.returncode}")
    found = []
    for entry in json.loads(done.stdout.decode("utf-8")):
        name = entry["Name"]
        if entry.get("IsDir") or not (name.startswith("seal_") and name.endswith(".txt")):
            continue
        hashes = {key.lower().replace("-", ""): value for key, value in entry.get("Hashes", {}).items()}
        if "sha256" not in hashes:
            raise fl.ForecastRefused(f"no sha256 in the listing for {name}")
        found.append((name, hashes["sha256"].lower(), entry["ModTime"]))
    return found

def check(program, remote, store) -> tuple[dict, list[str]]:
    """Database, local seals and a fresh listing side by side."""
    checked = fl.verify(store, outside=drive_listing(program, remote))
    missing = sorted({r["seal_no"] for r in checked["records"] if r["drive_time"] is None})
    return checked, [*checked["failures"], *(f"{fl.seal_name(n)} is not on Drive" for n in missing)]

def copy_seals(program, remote, store) -> None:
    """Send every seal Drive lacks, then check. Without a database only the files are sent."""
    try:
        # Serialize uploaders separately so slow Drive never blocks local sealing.
        folder = fl.seal_folder(store)
        if not folder.is_dir():
            raise fl.ForecastRefused("missing seal folder")
        lock = sqlite3.connect(folder / "copy.lock", timeout=60, isolation_level=None)
        try:
            lock.execute("BEGIN EXCLUSIVE")
            _copy_locked(program, remote, store)
        finally:
            lock.close()
    except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
        raise fl.ForecastRefused(f"saved, copy pending: {exc}; run the copy step") from exc

def _copy_locked(program, remote, store):
    if Path(store).is_file():
        fl.write_seals(store)
    files = {p.name: p for p in fl.seal_folder(store).glob("seal_*.txt")}
    if not files:
        raise fl.ForecastRefused("no local seals")

    def inventory():
        listing = drive_listing(program, remote)
        if Path(store).is_file():
            result = fl.verify(store, outside=listing)
            if not result["ok"]:
                raise fl.ForecastRefused("; ".join(result["failures"]))
        have = set()
        for name, digest, _ in listing:
            if name in have or name not in files or fl._sha(files[name].read_bytes()) != digest:
                raise fl.ForecastRefused(f"conflicting Drive seal: {name}")
            have.add(name)
        return have

    have = inventory()
    for name in sorted(files.keys() - have, key=lambda n: int(n[5:-4])):
        target = remote if remote.endswith(":") else remote.rstrip("/") + "/"
        done = _rclone(program, "copyto", "--immutable", str(files[name]), target + name)
        if done.returncode:
            raise fl.ForecastRefused(f"copy of {name} failed: rclone exit {done.returncode}")
    missing = files.keys() - inventory()
    if missing:
        raise fl.ForecastRefused(f"{sorted(missing)[0]} is not on Drive")

def run(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="forecast_cli", description=__doc__)
    parser.add_argument("step", choices=NEEDS)
    parser.add_argument("--store", default=str(fl.DEFAULT_STORE))
    options = {"inputs": "January JSON {batch_id, inputs}: turnover and provenance only",
               "rows": "JSON {batch_id, rows} for log, event, outcome", "isins": "JSON list of ISINs, for log",
               "prices": "csv date,id,close, for outcome", "folder": "folder of seal files, for rebuild",
               "remote": "rclone name:folder that holds the seals", "calendar": "calendar file to approve or use"}
    for name, text in options.items():
        parser.add_argument(f"--{name}", help=text)
    parser.add_argument("--rclone", default="rclone", help="the rclone program")
    args = parser.parse_args(argv)
    missing = [f"--{name}" for name in NEEDS[args.step].split() if getattr(args, name) is None]
    if missing:
        parser.error(f"{args.step} needs {' '.join(missing)}")
    try:
        if not re.match(r"[^:\\/]{2,}:", args.remote):
            raise fl.ForecastRefused("--remote must be an rclone name:folder, not a local path")
        remote, store = (args.rclone, args.remote), args.store
        if args.step in ("init", "log", "january", "event", "outcome"):
            if args.step == "january":
                batch = _load(args.inputs)
                if set(batch) != {"batch_id", "inputs"} or args.rows or args.isins or args.calendar:
                    raise fl.ForecastRefused("January accepts only batch_id and inputs")
                done = fl.log_january(store, batch["batch_id"], batch["inputs"])
            elif args.step == "init" and args.calendar and Path(store).exists():
                done = fl.approve_calendar(store, args.calendar)
            elif args.step == "init":
                done = fl.init(store, args.calendar or fl.CALENDAR)
            else:
                batch = _load(args.rows)
                name, rows = batch["batch_id"], batch["rows"]
                if args.step == "log":
                    done = fl.log_batch(store, name, rows, known_isins=set(_load(args.isins)))
                elif args.step == "event":
                    done = fl.record_events(store, name, rows)
                else:
                    done = fl.record_outcomes(store, name, rows, prices=args.prices,
                                              calendar=args.calendar or fl.CALENDAR)
            for item in done["records"]:
                print(*(item.get(key, "") for key in ("isin", "event", "horizon", "method", "sha256")),
                      item[f"{item['kind']}_id"])
            copy_seals(*remote, store)
            print(f"saved and on Drive: {len(done['records'])} rows, {done['seal_name']}")
        elif args.step == "copy":
            copy_seals(*remote, store)
            print("local seals are on Drive")
        elif args.step == "rebuild":
            print(f"rebuilt {fl.rebuild(args.folder, store, drive_listing(*remote))} batches into {store}")
        elif args.step == "score":
            print(fs.format_report(fs.score(store, outside=drive_listing(*remote))))
        else:
            checked, problems = check(*remote, store)
            for text in problems:
                print(text)
            print(f"ok={not problems} seals={checked['seals']} (integrity only, not timing)")
            return 1 if problems else 0
        return 0
    except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(run())
