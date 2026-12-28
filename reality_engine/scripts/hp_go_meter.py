"""Fixed stdin program for the HP. No provider metadata crosses SSH."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

MODEL = "opencode-go/deepseek-v4.1-flash"
NAMES = {"go_rolling", "go_weekly", "go_monthly"}


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError
    return stamp.astimezone(timezone.utc).isoformat()


def project(data, now):
    limits = data["usageLimits"]
    rows = limits["windows"]
    if len(rows) != 3 or {r["id"] for r in rows} != NAMES:
        raise ValueError
    windows = {}
    for row in rows:
        used = row["usedPercent"]
        if type(used) not in (int, float) or not 0 <= used <= 100:
            raise ValueError
        windows[row["id"]] = [100 - used, timestamp(row["resetsAt"]) if row.get("resetsAt") else None]
    sample = dict(machine="HP", clock=now.isoformat(), checked=timestamp(limits["checkedAt"]),
                  windows=windows)
    if any(pair[1] is None for pair in windows.values()):
        return sample, 6
    models = [m for m in data["models"] if m["slug"] == MODEL]
    if not (data.get("instanceId") == "opencode" and data["enabled"] is True
            and data["installed"] is True and data["status"] == "ready"
            and len(models) == 1 and models[0]["isCustom"] is False
            and any(d["id"] == "variant" and any(v["id"] == "max" for v in d["options"])
                    for d in models[0]["capabilities"]["optionDescriptors"])):
        return sample, 2
    if (data.get("auth") or {}).get("status") != "authenticated":
        return sample, 3
    return sample, 0


def main():
    try:
        if os.environ.get("COMPUTERNAME", "").upper().replace("-", "_") != "USER2_HP":
            return 5
        root = Path.home() / ".t3"
        cache = root / "caches" / "opencode.json"
        if cache.is_symlink() or cache.resolve() != cache:
            return 5
        data = json.loads(cache.read_bytes(), object_pairs_hook=unique)
        sample, status = project(data, datetime.now(timezone.utc))
        print(json.dumps(sample, allow_nan=False))
        return status
    except Exception:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
