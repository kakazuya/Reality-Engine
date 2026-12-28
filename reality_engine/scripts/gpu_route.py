"""May this PC's own graphics card take a job? Colab first (the owner, 24 Dec 2026).

  python -m reality_engine.scripts.gpu_route WORKLOAD [--unsuitable "why Colab cannot do it"]

Exit 0: local work allowed; 3: refused. Allowed only while a Colab lease is open or closing (one
machine at a time), while Colab cannot start now (which reason is named), or for work a written
reason of 10+ characters says Colab cannot take. An error in the check itself allows local work:
the rule must never leave both cards idle. The guards are audio_colab.py's own; nothing here books,
starts or stops anything. One line per answer in ~/.reality_audio_colab/route.jsonl.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from reality_engine.scripts import audio_colab as colab
from reality_engine.scripts.audio_colab_check import read_json, scrub, write_atomic

ACCOUNT_S = 300   # one reading of the Colab account serves this long
ASK_S = 60
WAIT_S = 600      # refused: ask again for this long, checks included, then go on locally


def account() -> dict:
    path = colab.state_dir() / "route_account.json"
    seen = read_json(path)
    if isinstance(seen, dict) and 0 <= time.time() - seen.get("at", 0) < ACCOUNT_S:
        return seen
    seen = colab.read_account() | {"at": time.time()}
    write_atomic(path, json.dumps(seen))
    return seen


def decide(unsuitable: str) -> tuple[bool, str]:
    if len(unsuitable.strip()) >= 10:
        return True, f"unsuitable for Colab: {unsuitable.strip()}"
    try:
        if colab.open_leases():
            return True, "a Colab lease is open or closing: one machine at a time"
    except colab.Abort as err:
        return True, f"Colab cannot start now: {err}"
    if why := colab.cannot_start(account=account):
        return True, f"Colab cannot start now: {why}"
    return False, "Colab is free: start it first"


def note(workload: str, allowed: bool, why: str) -> None:
    try:
        line = {"at": time.strftime("%F %T"), "workload": workload, "answer": "allowed" if allowed else "refused",
                "why": why}
        with open(colab.state_dir() / "route.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")
    except OSError:
        pass


def may_run_local(workload: str, unsuitable: str = "") -> tuple[bool, str]:
    try:
        allowed, why = decide(unsuitable)
    except Exception as err:
        allowed, why = True, f"the Colab check itself failed ({type(err).__name__}), so local work is allowed"
    why = scrub(why)[:300]
    note(workload, allowed, why)
    return allowed, why


def wait_local(workload: str, unsuitable: str = "", sleep=None) -> str:
    """Return when local work may go on: at once if allowed, else after at most ten minutes of asking."""
    sleep = sleep or time.sleep
    deadline = time.monotonic() + WAIT_S
    while True:
        allowed, why = may_run_local(workload, unsuitable)
        if allowed:
            return why
        left = deadline - time.monotonic()
        if left <= 0:
            break
        sleep(min(ASK_S, left))
        if time.monotonic() >= deadline:  # no check starts after the deadline
            break
    why = "Colab did not start"
    note(workload, True, why)
    return why


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("workload")
    parser.add_argument("--unsuitable", default="")
    args = parser.parse_args()
    allowed, why = may_run_local(args.workload, args.unsuitable)
    print(why)
    sys.exit(0 if allowed else 3)


if __name__ == "__main__":
    main()
