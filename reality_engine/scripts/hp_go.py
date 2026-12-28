"""HP-only transport and quota namespace. Never forward SSH diagnostics."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess

if __package__:
    from . import hp_go_meter as meter
else:
    import hp_go_meter as meter

POOL = "opencode_hp"
KEYS = {POOL + "/" + name for name in meter.NAMES}
SSH = ("ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
       "-o", "ConnectTimeout=8", "user3@192.0.2.1",
       r"C:\RE\subq-night-20261221\python\cpython-3.12-windows-aarch64-none\python.exe", "-I", "-B", "-")


def fetch():
    try:
        result = subprocess.run(SSH, input=Path(meter.__file__).read_bytes(),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            return result.returncode
        if len(result.stdout) <= 1024:
            return json.loads(result.stdout, object_pairs_hook=meter.unique)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


class Refused(ValueError):
    """Only fixed public reasons and numeric exit codes."""


def separate_account(directory, windows, now):
    try:
        data = json.loads((directory / "opencode.json").read_bytes(), object_pairs_hook=meter.unique)
        if data["instanceId"] != "opencode":
            raise ValueError
        monthly, = [r for r in data["usageLimits"]["windows"] if r["id"] == "go_monthly"]
        pc = datetime.fromisoformat(meter.timestamp(monthly["resetsAt"]))
        if pc <= now:
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        raise Refused("PC_monthly_reset_unavailable") from None
    hp = datetime.fromisoformat(windows[POOL + "/go_monthly"]["resets_at"])
    if abs((hp - pc).total_seconds()) <= 60:
        raise Refused("HP_shared_monthly_reset")


def windows(sample, now, max_age):
    """Validate again inside the PC ledger lock, including time spent waiting."""
    if type(sample) is int:
        raise Refused(f"HP_meter_exit_{sample}")
    if (not isinstance(sample, dict) or set(sample) != {"machine", "clock", "checked", "windows"}
            or sample["machine"] != "HP" or set(sample["windows"]) != meter.NAMES):
        raise ValueError
    clock, checked = [datetime.fromisoformat(meter.timestamp(sample[k])) for k in ("clock", "checked")]
    if (now-checked).total_seconds() >= max_age:
        raise Refused("HP_meter_stale_refresh_T3")
    if abs((now-clock).total_seconds()) > 30 or checked > min(now, clock):
        raise ValueError
    result = {}
    for name, pair in sample["windows"].items():
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError
        left, reset = pair
        if (type(left) not in (int, float) or not 0 <= left <= 100
                or datetime.fromisoformat(meter.timestamp(reset)) <= max(now, clock)):
            raise ValueError
        result[POOL + "/" + name] = dict(observed_at=checked.isoformat(), remaining_pct=left,
                                         resets_at=meter.timestamp(reset))
    return result


# Public T3 execution environment only, independent of provider account data.
ENVIRONMENT_SHA256 = "f89e339bde6bdc2190ea601986f87f96ca53b967439a7133892219d9e5876a37"
BINDING = dict(machine="HP", environment="User2_HP", pool=POOL)


def linked():
    value = os.environ.get("T3_HP_ENVIRONMENT_ID", "")
    return bool(value) and hashlib.sha256(value.encode()).hexdigest() == ENVIRONMENT_SHA256



def regressed(old, row):
    observed = datetime.fromisoformat(row["observed_at"])
    prior = datetime.fromisoformat(old["time"])
    reset = datetime.fromisoformat(old["reset"])
    return (observed < prior
            or (observed == prior and (reset != datetime.fromisoformat(row["resets_at"])
                                       or old["used"] != 100 - row["remaining_pct"]))
            or (observed < reset and old["used"] > 100 - row["remaining_pct"]))
