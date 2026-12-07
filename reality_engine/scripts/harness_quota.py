"""Pick the harness with the most quota left for a heartbeat verifier or ticket worker (Shivam 8 Dec 2026).

Reads the usage windows T3 caches in ``~/.t3/caches``. Candidates: Claude (Sonnet 5.5 high) and the two
Antigravity accounts (Gemini 4 Hydrogen high). OpenCode Go is not a candidate. Quota left is the smallest
remainder over an account's windows. Disabled accounts and caches older than 3 hours are skipped.

    python -m reality_engine.scripts.harness_quota     # JSON: {"pick": ... or null, "all": [...]}
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

HYDROGEN = {"model": "gemini-4-hydrogen", "options": {"thought_level": "high"}}
# Order breaks ties: Claude last, so equal quota spends Antigravity first.
CANDIDATES = [
    ("antigravity_neo", "gemini-", HYDROGEN),
    ("antigravity", "gemini-", HYDROGEN),
    ("claudeAgent", "", {"model": "claude-sonnet-5-5", "options": {"effort": "high"}}),
]
FLOOR_PCT = 15.0
STALE_MINUTES = 180


def _time(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def quota_left(cache: dict[str, Any], prefix: str, now: dt.datetime) -> tuple[float | None, str]:
    """Percent left and the reason when it cannot be used."""
    if not (cache.get("enabled") and cache.get("installed")):
        return None, "disabled"
    limits = cache.get("usageLimits") or {}
    if not limits.get("checkedAt") or (now - _time(limits["checkedAt"])).total_seconds() > STALE_MINUTES * 60:
        return None, "stale"
    left = []
    for window in limits.get("windows") or []:
        if not window.get("id", "").startswith(prefix) or window.get("usedPercent") is None:
            continue
        reset = window.get("resetsAt")
        left.append(100.0 if reset and _time(reset) <= now else 100.0 - float(window["usedPercent"]))
    return (min(left), "") if left else (None, "no windows")


def choose(caches: Path, now: dt.datetime) -> dict[str, Any]:
    rows = []
    for instance, prefix, selection in CANDIDATES:
        try:
            cache = json.loads((caches / f"{instance}.json").read_text(encoding="utf-8"))
            left, why = quota_left(cache, prefix, now)
        except (OSError, ValueError):
            left, why = None, "unreadable"
        rows.append({"instanceId": instance, **selection, "left": None if left is None else round(left, 1), "why": why})
    usable = [r for r in rows if r["left"] is not None and r["left"] >= FLOOR_PCT]
    return {"pick": max(usable, key=lambda r: r["left"]) if usable else None, "all": rows}


if __name__ == "__main__":
    print(json.dumps(choose(Path.home() / ".t3" / "caches", dt.datetime.now(dt.timezone.utc))))
