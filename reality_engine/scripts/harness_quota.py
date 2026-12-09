"""Pick the harness and model for a heartbeat verifier or ticket worker (Shivam 8-9 Dec 2026).

Reads the usage windows T3 caches in ``~/.t3/caches``. Quota left is the smallest remainder over an account's
windows.

Until ``CLAUDE_FIRST_UNTIL`` (Shivam 9 Dec: until Claude's weekly window resets) a fixed order applies: Claude
(Sonnet 5.5 high), Antigravity SV, Antigravity Neo (both Gemini 4 Hydrogen high), then OpenCode Go (DeepSeek
V4.1 Flash max). The first enabled account whose windows all have quota is picked; an old reading is still used,
so an account that has sat idle is not skipped. Claude's weekly window gone with a free reset still unused: no
pick, ask for it to be redeemed.

After that: most quota left among Claude and the two Antigravity accounts, skipping readings older than 3 hours
and anything under 15%. OpenCode Go is not used.

Makers (ticket workers), Shivam 9 Dec: until ``MUSE_FREE_UNTIL`` (end of 15 Dec IST) a worker runs on free Muse Ember 1.1
through OpenCode (``MUSE_FREE``) whenever OpenCode is enabled and installed; verifiers keep ``pick``. The JSON key
``task_chain`` orders the Ember lanes for workers (Meta through Muse Code, then OpenCode Zen, then OpenCode Go) and
``ember_chain`` for every other Ember use (Zen, Go, Meta); ``maker`` and ``maker_alt`` are the first two task lanes.
Muse Ember always runs at max effort; no Kilo, no DeepSeek that week.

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
LAST_RESORT = ("opencode", "go_", {"model": "opencode-go/deepseek-v4.1-flash", "options": {"variant": "max"}})
PRIORITY = ["claudeAgent", "antigravity", "antigravity_neo", "opencode"]
FLOOR_PCT = 15.0
STALE_MINUTES = 180
GONE_PCT = 2.0
CLAUDE_FIRST_UNTIL = dt.datetime(2026, 12, 11, 18, 0, tzinfo=dt.timezone.utc)  # 11 Dec 23:30 IST, weekly reset
# Muse Ember lanes (Shivam 9 Dec), always max effort. Kilo is never used.
EMBER_ZEN = ("opencode", {"model": "opencode/muse-ember-1.1-free", "options": {"variant": "max"}})
EMBER_GO = ("opencode", {"model": "opencode-go/muse-ember-1.1-free", "options": {"variant": "max"}})
EMBER_META = ("muse", {"model": "muse-ember-1.1", "options": {"reasoningEffort": "max"}})
# Running tasks (workers): Meta first, then OpenCode Zen, then OpenCode Go.
TASK_CHAIN = [EMBER_META, EMBER_ZEN, EMBER_GO]
# Everything else on Ember (the heartbeat thread, short calls): Zen, then Go, then Meta.
EMBER_CHAIN = [EMBER_ZEN, EMBER_GO, EMBER_META]
MUSE_FREE_UNTIL = dt.datetime(2026, 12, 15, 18, 30, tzinfo=dt.timezone.utc)  # 16 Dec 00:00 IST
# Shivam 9 Dec evening: every NEW thread (orchestrator, worker, checker) starts on Claude until the weekly reset,
# unless Claude's 5-hour window has under 10% left; then the Ember chains apply.
CLAUDE_NEW_THREADS = ("claudeAgent", {"model": "claude-sonnet-5-5", "options": {"effort": "high"}})
CLAUDE_FIVE_HOUR_FLOOR = 10.0


def _time(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def quota_left(cache: dict[str, Any], prefix: str, now: dt.datetime,
               max_age: float | None = STALE_MINUTES) -> tuple[float | None, str]:
    """Percent left and the reason when it cannot be used. ``max_age`` None accepts an old reading."""
    if not (cache.get("enabled") and cache.get("installed")):
        return None, "disabled"
    limits = cache.get("usageLimits") or {}
    if not limits.get("checkedAt"):
        return None, "stale"
    if max_age is not None and (now - _time(limits["checkedAt"])).total_seconds() > max_age * 60:
        return None, "stale"
    left = []
    for window in limits.get("windows") or []:
        if not window.get("id", "").startswith(prefix) or window.get("usedPercent") is None:
            continue
        reset = window.get("resetsAt")
        left.append(100.0 if reset and _time(reset) <= now else 100.0 - float(window["usedPercent"]))
    return (min(left), "") if left else (None, "no windows")


def _lane_on(caches: Path, instance: str) -> bool:
    try:
        cache = json.loads((caches / f"{instance}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(cache.get("enabled") and cache.get("installed"))


def choose(caches: Path, now: dt.datetime, claude_first_until: dt.datetime | None = CLAUDE_FIRST_UNTIL,
           muse_free_until: dt.datetime | None = MUSE_FREE_UNTIL) -> dict[str, Any]:
    """Verifier ``pick``; while Muse Ember is free, ``task_chain`` (workers: Meta, Zen, Go) and ``ember_chain``
    (other Ember use: Zen, Go, Meta), each holding only lanes whose provider is on. Try them in order and move to the
    next when one is unavailable. ``maker`` / ``maker_alt`` are the first two of ``task_chain``."""
    out = _choose(caches, now, claude_first_until)
    out["maker"] = out["pick"]
    if muse_free_until is not None and now < muse_free_until:
        on = {i: _lane_on(caches, i) for i in ("opencode", "muse")}
        lane = lambda l: {"instanceId": l[0], **l[1], "left": None, "why": "free until 15 Dec"}  # noqa: E731
        out["task_chain"] = [lane(l) for l in TASK_CHAIN if on[l[0]]]
        out["ember_chain"] = [lane(l) for l in EMBER_CHAIN if on[l[0]]]
        if out["task_chain"]:
            out["maker"] = out["task_chain"][0]
        if len(out["task_chain"]) > 1:
            out["maker_alt"] = out["task_chain"][1]
    claude = _claude_lane(caches, now, claude_first_until)
    if claude is not None:
        out["task_chain"] = [claude, *out.get("task_chain", [])]
        out["maker"] = out["maker_alt"] = claude
    out["new_thread"] = out["maker"]
    return out


def _claude_lane(caches: Path, now: dt.datetime, until: dt.datetime | None) -> dict[str, Any] | None:
    """Claude Sonnet high for every new thread until ``until`` while its 5-hour window has >= 10% left."""
    if until is None or now >= until:
        return None
    try:
        cache = json.loads((caches / "claudeAgent.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    five, _ = quota_left(cache, "five_hour", now, None)
    weekly, _ = quota_left(cache, "seven_day", now, None)
    if five is None or five < CLAUDE_FIVE_HOUR_FLOOR or (weekly is not None and weekly < GONE_PCT):
        return None
    instance, selection = CLAUDE_NEW_THREADS
    return {"instanceId": instance, **selection, "left": round(five, 1),
            "why": "Claude first for new threads until 11 Dec 23:30 IST"}


def _choose(caches: Path, now: dt.datetime, claude_first_until: dt.datetime | None) -> dict[str, Any]:
    rows: dict[str, dict[str, Any]] = {}
    data: dict[str, tuple[dict[str, Any], str]] = {}
    for instance, prefix, selection in [*CANDIDATES, LAST_RESORT]:
        try:
            cache = json.loads((caches / f"{instance}.json").read_text(encoding="utf-8"))
            left, why = quota_left(cache, prefix, now)
            data[instance] = (cache, prefix)
        except (OSError, ValueError):
            left, why = None, "unreadable"
        rows[instance] = {"instanceId": instance, **selection,
                          "left": None if left is None else round(left, 1), "why": why}
    usable = [rows[i] for i, _, _ in CANDIDATES if rows[i]["left"] is not None and rows[i]["left"] >= FLOOR_PCT]
    best = max(usable, key=lambda r: r["left"]) if usable else None
    out = {"pick": best, "mode": "most-quota", "note": "", "all": list(rows.values())}
    if claude_first_until is None or now >= claude_first_until:
        return out
    out.update(mode="claude-first", pick=None)
    claude = data.get("claudeAgent", ({}, ""))[0]
    credits = ((claude.get("usageLimits") or {}).get("resetCredits") or {}).get("availableCount", 0)
    weekly, _ = quota_left(claude, "seven_day", now, None)
    if weekly is not None and weekly < GONE_PCT and credits:
        out["note"] = "Claude weekly quota used up: redeem the free reset"
        return out
    skipped = []
    for instance in PRIORITY:
        cache, prefix = data.get(instance, ({}, ""))
        left, why = quota_left(cache, prefix, now, None)
        if left is not None and left >= GONE_PCT:
            out["pick"] = {**rows[instance], "left": round(left, 1), "why": ""}
            break
        skipped.append(f"{instance} {why or 'used up'}")
    out["note"] = "skipped: " + ", ".join(skipped) if skipped else ""
    return out


if __name__ == "__main__":
    print(json.dumps(choose(Path.home() / ".t3" / "caches", dt.datetime.now(dt.timezone.utc))))
