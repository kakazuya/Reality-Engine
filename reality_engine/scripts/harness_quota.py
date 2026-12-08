"""Pick the harness with the most quota left for a heartbeat verifier or ticket worker (Shivam 8 Dec 2026).

Reads the usage windows T3 caches in ``~/.t3/caches``. Candidates: Claude (Sonnet 5.5 high) and the two
Antigravity accounts (Gemini 4 Hydrogen high). OpenCode Go is not a candidate. Quota left is the smallest
remainder over an account's windows. Disabled accounts and caches older than 3 hours are skipped.

Until ``CLAUDE_FIRST_UNTIL`` (Shivam 9 Dec: Claude first until its weekly window resets) Claude is picked while
both its windows have quota. A window gone: best Antigravity. Weekly gone with a free reset still unused: no
pick, ask for it to be redeemed.

    python -m reality_engine.scripts.harness_quota     # JSON: {"pick": ... or null, "mode", "note", "all": [...]}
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
GONE_PCT = 2.0
CLAUDE_FIRST_UNTIL = dt.datetime(2026, 12, 11, 18, 0, tzinfo=dt.timezone.utc)  # 11 Dec 23:30 IST, weekly reset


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


def choose(caches: Path, now: dt.datetime, claude_first_until: dt.datetime | None = CLAUDE_FIRST_UNTIL) -> dict[str, Any]:
    rows = []
    claude: dict[str, Any] = {}
    for instance, prefix, selection in CANDIDATES:
        try:
            cache = json.loads((caches / f"{instance}.json").read_text(encoding="utf-8"))
            left, why = quota_left(cache, prefix, now)
            claude = cache if instance == "claudeAgent" else claude
        except (OSError, ValueError):
            left, why = None, "unreadable"
        rows.append({"instanceId": instance, **selection, "left": None if left is None else round(left, 1), "why": why})
    usable = [r for r in rows if r["left"] is not None and r["left"] >= FLOOR_PCT]
    best = max(usable, key=lambda r: r["left"]) if usable else None
    out = {"pick": best, "mode": "most-quota", "note": "", "all": rows}
    row = rows[-1]  # Claude is the last candidate
    if claude_first_until is None or now >= claude_first_until or row["left"] is None:
        return out
    out["mode"] = "claude-first"
    weekly, _ = quota_left(claude, "seven_day", now)
    five, _ = quota_left(claude, "five_hour", now)
    others = [r for r in usable if r["instanceId"] != "claudeAgent"]
    fallback = max(others, key=lambda r: r["left"]) if others else None
    credits = ((claude.get("usageLimits") or {}).get("resetCredits") or {}).get("availableCount", 0)
    if weekly is not None and weekly < GONE_PCT:
        if credits:
            out.update(pick=None, note="Claude weekly quota used up: redeem the free reset")
        else:
            out.update(pick=fallback, note="Claude weekly quota used up until it resets")
    elif five is not None and five < GONE_PCT:
        out.update(pick=fallback, note="Claude 5-hour window used up")
    else:
        out["pick"] = row
    return out


if __name__ == "__main__":
    print(json.dumps(choose(Path.home() / ".t3" / "caches", dt.datetime.now(dt.timezone.utc))))
