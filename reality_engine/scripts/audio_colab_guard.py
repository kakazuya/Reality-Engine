"""Runs on the Colab machine: ends the machine at a fixed time, with or without the PC (T-263).

  python guard.py LEASE_SECONDS [BATCH_DIR]

Armed before any work. It releases the runtime through the same local request that
`google.colab.runtime.unassign()` sends (POST http://$TBE_RUNTIME_ADDR/unassign) at the
first of: the lease end, or 10 minutes after the worker finished. It retries until the
request is accepted. Standard library only.
"""
from __future__ import annotations

import os
import sys
import time
import urllib.request

IDLE_AFTER_DONE_S = 600.0


def release(address: str) -> bool:
    try:
        with urllib.request.urlopen(urllib.request.Request(f"http://{address}/unassign", method="POST", data=b""),
                                    timeout=30) as reply:
            return reply.status == 200
    except OSError:
        return False


def main() -> None:
    lease, batch = float(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else ""
    address = os.environ["TBE_RUNTIME_ADDR"]
    retry = float(os.environ.get("GUARD_RETRY_S", "20"))
    deadline = time.monotonic() + lease
    done = os.path.join(batch, "DONE") if batch else ""
    while time.monotonic() < deadline:
        if done and os.path.exists(done) and time.time() - os.path.getmtime(done) > IDLE_AFTER_DONE_S:
            break
        time.sleep(min(10.0, max(0.05, deadline - time.monotonic())))
    while not release(address):
        print("release refused, retrying", flush=True)
        time.sleep(retry)
    print("released", flush=True)


if __name__ == "__main__":
    main()
