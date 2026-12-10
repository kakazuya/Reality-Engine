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
``task_chain`` orders the Ember lanes for workers (Meta through Muse Code, then OpenCode Go, then OpenCode Zen) and
``ember_chain`` for every other Ember use (Go, Zen, Meta); ``maker`` and ``maker_alt`` are the first two task lanes.
The constants ``TASK_CHAIN`` / ``EMBER_CHAIN`` below are the one home for lane order (T-316): docs link here.
Muse Ember always runs at max effort; no Kilo, no DeepSeek that week.

Orchestrators (Shivam 10 Dec): ``orchestrator`` picks among the paid lanes only (Claude Sonnet high, Antigravity SV
Hydrogen high, Antigravity Neo Hydrogen high, Antigravity Neo Claude Sonnet high) the one with the most budget left in
its current 5-hour window, where the budget spreads the weekly remainder evenly to the weekly reset. ``lanes`` lists
every lane with ``handover`` true below 15% of its 5-hour window. Each run logs the readings to ``QUOTA_LOG`` so the
weekly cost of a 5-hour window is measured per lane. No Muse Ember orchestrators.

Lane reservation (T-317, Shivam 11 Dec 2026): ``RESERVED_LANES`` below keeps ``neo_hydrogen`` out of every pick
(``orchestrator``, and the worker/verifier ``pick``/``maker`` chain in ``choose``) until its ``reserved_until``
time, while its quota readings are still read and logged; ``lanes[...]["reserved_until"]`` reports the reservation.
After that time the lane is pickable again with no further change.

    python -m reality_engine.scripts.harness_quota     # JSON: pick, mode, note, all, maker..., orchestrator, lanes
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
# Shivam 10 Dec: OpenCode Go before Zen everywhere (Zen's free tier hit its cap twice on 10 Dec; Go never has).
# Shivam 10 Dec ~22:45 IST: never OpenCode Zen; the same Ember is on OpenCode Go. EMBER_ZEN stays defined
# only so old rows/threads can be recognised; it is in no chain.
# Running tasks (workers): Meta first, then OpenCode Go.
TASK_CHAIN = [EMBER_META, EMBER_GO]
# Everything else on Ember (the heartbeat thread, short calls): Go, then Meta.
EMBER_CHAIN = [EMBER_GO, EMBER_META]
MUSE_FREE_UNTIL = dt.datetime(2026, 12, 15, 18, 30, tzinfo=dt.timezone.utc)  # 16 Dec 00:00 IST
# Shivam 9 Dec evening: new threads on Claude until the weekly reset. Superseded 10 Dec 03:30 IST: Claude quota is
# kept for orchestrators (``orchestrator_budget``); workers stay on Ember. Kept off (CLAUDE_NEW_THREADS_ON False).
CLAUDE_NEW_THREADS = ("claudeAgent", {"model": "claude-sonnet-5-5", "options": {"effort": "high"}})
CLAUDE_FIVE_HOUR_FLOOR = 10.0
CLAUDE_NEW_THREADS_ON = False
# T-317 (Shivam 11 Dec 2026): Gemini 4 Neon has no quota window of its own; it shares gemini-weekly with
# neo_hydrogen, which was ~90.5% used, so the remaining ~9.5% is reserved for stateless Neon architect consults
# (~0.5% each) until the gemini-weekly reset (13 Dec 03:22 IST). A reserved lane is never picked (orchestrator,
# worker or verifier) before its time; readings/logging continue and picks resume automatically afterwards.
# Lane id -> (reserved_until, reason). The CANDIDATES entry for antigravity_neo in ``_choose`` is this lane
# (Gemini Hydrogen); the neo_claude lane on the same instance is a different lane and is not reserved.
RESERVED_LANES: dict[str, tuple[dt.datetime, str]] = {
    "neo_hydrogen": (dt.datetime(2026, 12, 12, 21, 52, 13, tzinfo=dt.timezone.utc),
                     "reserved for Neon architect consults, T-317"),
}


def _time(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def _active_reservation(lane: str, now: dt.datetime,
                        reserved_lanes: dict[str, Any] | None) -> tuple[dt.datetime, str] | None:
    """(reserved_until, reason) when ``lane`` is reserved at ``now``, else None. Accepts ISO strings or datetimes."""
    if not reserved_lanes or lane not in reserved_lanes:
        return None
    until_raw, reason = reserved_lanes[lane]
    until = _time(until_raw) if isinstance(until_raw, str) else until_raw
    return (until, str(reason)) if now < until else None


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
           muse_free_until: dt.datetime | None = MUSE_FREE_UNTIL,
           reserved_lanes: dict[str, Any] | None = None) -> dict[str, Any]:
    """Verifier ``pick``; while Muse Ember is free, ``task_chain`` (workers: Meta, Go, Zen) and ``ember_chain``
    (other Ember use: Go, Zen, Meta), each holding only lanes whose provider is on. Try them in order and move to the
    next when one is unavailable. ``maker`` / ``maker_alt`` are the first two of ``task_chain``. A lane in
    ``RESERVED_LANES`` (default; pass ``{}`` for none) is never picked while its reservation is active."""
    reserved = RESERVED_LANES if reserved_lanes is None else reserved_lanes
    out = _choose(caches, now, claude_first_until, reserved)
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
    claude = _claude_lane(caches, now, claude_first_until) if CLAUDE_NEW_THREADS_ON else None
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


def _choose(caches: Path, now: dt.datetime, claude_first_until: dt.datetime | None,
            reserved_lanes: dict[str, Any] | None = None) -> dict[str, Any]:
    reserved = RESERVED_LANES if reserved_lanes is None else reserved_lanes
    # The antigravity_neo CANDIDATES entry is the neo_hydrogen lane (Gemini Hydrogen); reserve that entry only.
    neo = _active_reservation("neo_hydrogen", now, reserved)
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
                          "left": None if left is None else round(left, 1), "why": why,
                          "reserved_until": neo[0].isoformat() if instance == "antigravity_neo" and neo else None}
    usable = [rows[i] for i, _, _ in CANDIDATES
              if rows[i]["left"] is not None and rows[i]["left"] >= FLOOR_PCT
              and not (i == "antigravity_neo" and neo)]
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
        if instance == "antigravity_neo" and neo:
            skipped.append(f"{instance} reserved until {neo[0].isoformat()}: {neo[1]}")
            continue
        cache, prefix = data.get(instance, ({}, ""))
        left, why = quota_left(cache, prefix, now, None)
        if left is not None and left >= GONE_PCT:
            out["pick"] = {**rows[instance], "left": round(left, 1), "why": ""}
            break
        skipped.append(f"{instance} {why or 'used up'}")
    out["note"] = "skipped: " + ", ".join(skipped) if skipped else ""
    return out


# ---- Orchestrator budget (Shivam 10 Dec 03:30 IST) --------------------------------------------------------------
# Orchestrators run only on paid lanes with quota headroom (no Muse Ember orchestration until he decides). Each lane
# may spend, per 5-hour window, the share of its weekly remainder that spreads it evenly to the weekly reset, so no
# weekly quota is wasted and no orchestrator is started where it would die mid-session.
ORCH_LANES = [  # (lane id, instance, 5h window id, weekly window id, selection)
    ("claude", "claudeAgent", "five_hour", "seven_day",
     {"model": "claude-sonnet-5-5", "options": {"effort": "high"}}),
    ("sv_hydrogen", "antigravity", "gemini-5h", "gemini-weekly", HYDROGEN),
    ("neo_hydrogen", "antigravity_neo", "gemini-5h", "gemini-weekly", HYDROGEN),
    ("neo_claude", "antigravity_neo", "3p-5h", "3p-weekly",
     {"model": "claude-sonnet-5-5", "options": {"thought_level": "high"}}),
]
DEFAULT_WEEKLY_PER_WINDOW = 12.7  # weekly % one full 5h window costs; measured on Claude 9-10 Dec (63% of 5h = 8% wk)
LANE_WEEKLY_PER_WINDOW = {"neo_claude": 50.0}  # measured 10 Dec: one full 5h window = ~50% of its week
HANDOVER_PCT = 15.0  # an orchestrator hands over (writes its log, ends its turn) below this much 5h quota left
QUOTA_LOG = Path("D:/RealityEngine/quota/quota_log.jsonl")


def _window(cache: dict[str, Any], wid: str, now: dt.datetime) -> tuple[float | None, dt.datetime | None]:
    for w in (cache.get("usageLimits") or {}).get("windows") or []:
        if w.get("id") == wid and w.get("usedPercent") is not None:
            reset = _time(w["resetsAt"]) if w.get("resetsAt") else None
            used = 0.0 if reset is not None and reset <= now else float(w["usedPercent"])
            return used, (None if reset is not None and reset <= now else reset)
    return None, None


def lane_readings(caches: Path, now: dt.datetime) -> list[dict[str, Any]]:
    """Current 5h and weekly use per orchestrator lane (enabled, installed lanes with both windows only)."""
    out = []
    for lane, instance, five_id, week_id, selection in ORCH_LANES:
        try:
            cache = json.loads((caches / f"{instance}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not (cache.get("enabled") and cache.get("installed")):
            continue
        five, five_reset = _window(cache, five_id, now)
        week, week_reset = _window(cache, week_id, now)
        if five is None or week is None:
            continue
        out.append({"lane": lane, "instanceId": instance, **selection,
                    "checkedAt": (cache.get("usageLimits") or {}).get("checkedAt"),
                    "five_used": five, "five_reset": five_reset.isoformat() if five_reset else None,
                    "week_used": week, "week_reset": week_reset.isoformat() if week_reset else None})
    return out


def weekly_per_window(log_rows: list[dict[str, Any]], lane: str) -> float:
    """Weekly % one full 5h window costs on ``lane``, from logged readings inside the same windows; default until
    at least 20 points of 5h use have been seen."""
    rows = sorted((r for r in log_rows if r.get("lane") == lane), key=lambda r: r.get("checkedAt") or "")
    d5 = dw = 0.0
    for a, b in zip(rows, rows[1:]):
        if a["five_reset"] != b["five_reset"] or a["week_reset"] != b["week_reset"]:
            continue
        if b["five_used"] > a["five_used"] and b["week_used"] >= a["week_used"]:
            d5 += b["five_used"] - a["five_used"]
            dw += b["week_used"] - a["week_used"]
    return 100.0 * dw / d5 if d5 >= 20 else LANE_WEEKLY_PER_WINDOW.get(lane, DEFAULT_WEEKLY_PER_WINDOW)


def orchestrator_budget(caches: Path, now: dt.datetime, log_rows: list[dict[str, Any]] | None = None,
                        reserved_lanes: dict[str, Any] | None = None) -> dict[str, Any]:
    """Per lane: the share of each 5h window it may use (``allowed_pct``), what is left of that in the current
    window (``allowance``), and ``handover`` when its 5h window is under 15%. ``orchestrator`` = the eligible lane
    with the largest allowance (at least 15 points), else None with the earliest reset in ``note``. A lane in
    ``RESERVED_LANES`` (default; pass ``{}`` for none) is ineligible while reserved; its ``reserved_until`` is
    reported in ``lanes`` and its readings are still returned (and logged by the caller)."""
    reserved = RESERVED_LANES if reserved_lanes is None else reserved_lanes
    log_rows = log_rows or []
    lanes = []
    for r in lane_readings(caches, now):
        week_left = 100.0 - r["week_used"]
        five_left = 100.0 - r["five_used"]
        week_reset = _time(r["week_reset"]) if r["week_reset"] else now + dt.timedelta(days=7)
        windows_left = max((week_reset - now).total_seconds() / 3600 / 5, 1.0)
        per_window = weekly_per_window(log_rows, r["lane"])
        allowed = min(100.0, 100.0 * week_left / (windows_left * per_window))
        allowance = max(0.0, min(five_left, allowed - r["five_used"]))
        active = _active_reservation(r["lane"], now, reserved)
        lanes.append({**r, "five_left": round(five_left, 1), "week_left": round(week_left, 1),
                      "weekly_per_window": round(per_window, 1), "allowed_pct": round(allowed, 1),
                      "allowance": round(allowance, 1), "handover": five_left < HANDOVER_PCT,
                      "reserved_until": active[0].isoformat() if active else None})
    ok = [l for l in lanes if l["allowance"] >= HANDOVER_PCT and not l["handover"]
          and l["week_left"] >= GONE_PCT and l["reserved_until"] is None]
    best = max(ok, key=lambda l: l["allowance"]) if ok else None
    note = ""
    if best is None:
        resets = sorted(l["five_reset"] for l in lanes if l["five_reset"])
        note = f"no paid lane has headroom; earliest 5h reset {resets[0] if resets else 'unknown'}"
        held = [l for l in lanes if l["reserved_until"] and l["allowance"] >= HANDOVER_PCT
                and not l["handover"] and l["week_left"] >= GONE_PCT]
        if held:
            note += "; reserved: " + ", ".join(f"{l['lane']} until {l['reserved_until']}" for l in held)
    pick = None if best is None else {k: best[k] for k in ("lane", "instanceId", "model", "options", "allowance")}
    return {"orchestrator": pick, "orchestrator_note": note, "lanes": lanes}


def _read_log(path: Path) -> list[dict[str, Any]]:
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return []


def append_log(path: Path, readings: list[dict[str, Any]], seen: list[dict[str, Any]]) -> None:
    """Append readings not logged yet (one row per lane and cache ``checkedAt``)."""
    have = {(r.get("lane"), r.get("checkedAt")) for r in seen}
    new = [r for r in readings if (r["lane"], r["checkedAt"]) not in have]
    if not new:
        return
    keep = ("lane", "checkedAt", "five_used", "five_reset", "week_used", "week_reset")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for r in new:
            fh.write(json.dumps({k: r[k] for k in keep}) + "\n")


if __name__ == "__main__":
    caches, now = Path.home() / ".t3" / "caches", dt.datetime.now(dt.timezone.utc)
    rows = _read_log(QUOTA_LOG)
    append_log(QUOTA_LOG, lane_readings(caches, now), rows)
    print(json.dumps({**choose(caches, now), **orchestrator_budget(caches, now, _read_log(QUOTA_LOG))}))
