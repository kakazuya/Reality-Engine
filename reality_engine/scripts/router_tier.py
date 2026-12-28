"""Advisory tier decisions. Never change the live ranking or its holds."""

from __future__ import annotations

import json
import math
from pathlib import Path

TABLE = Path(__file__).with_suffix(".json")
FLOOR = {"low": 0.6, "medium": 0.75, "high": 0.9}
FIELDS = ("tier", "damage", "attempt", "previous", "goal")
LEVELS = {
    1: {"ember", "helium", "helium_sv", "gemini_decision2"},
    2: {
        "sonnet",
        "sonnet56",
        "deepseek",
        "hydrogen",
        "hydrogen_sv",
        "neo_sonnet55_medium",
        "neo_sonnet55_high",
    },
    3: {
        "astra",
        "astra_medium",
        "neon",
        "opus56",
        "opus56_high",
        "neo_opus55_medium",
        "neo_opus55_high",
    },
}


def level(name):
    return next((n for n, names in LEVELS.items() if name in names), 0)


def card(cfg, tier=None, damage=None, attempt=None, previous=None, goal=None):
    if all(x is None for x in (tier, damage, attempt, previous, goal)):
        return None
    attempt = 1 if attempt is None else attempt
    if (
        type(tier) is not int
        or not 1 <= tier <= 5
        or damage not in FLOOR
        or type(attempt) is not int
        or attempt < 1
    ):
        raise ValueError("invalid job card")
    aliases = [
        a for a, s in cfg["targets"].items() if previous in (a, s["target"]["model"])
    ]
    if (previous is not None or attempt > 1) and not any(map(level, aliases)):
        raise ValueError("unknown previous model")
    return {
        "tier": tier,
        "damage": damage,
        "attempt": attempt,
        "previous": previous,
        "previous_level": max(map(level, aliases), default=0),
        "goal": goal,
    }


def price(row, ratios):
    """Weekly points priced in monthly capacity, with the tightest window binding."""
    scarcity = 0.0
    expires = False
    for key, w in row["windows"].items():
        hours = w["hours"]
        free = w["left_pct"] - w["held_pct"]
        weekly = key.endswith(("/primary", "weekly", "/seven_day"))
        reserve = 10
        if (weekly or key.endswith("/go_monthly")) and free - w["hold_pct"] < reserve:
            return None, False
        if weekly:
            expires = hours <= 1 and w["unused_pct"] >= w["hold_pct"]
        period = 168 if weekly else 720 if key.endswith("/go_monthly") else 5
        scarcity = max(scarcity, min(1.0, hours / period) * 100 / max(free, 0.01))
    return max(0.01, scarcity) / ratios, expires


def _propose(cfg, ranked, job, data):
    """Return the comparison and a separate assignment option list."""
    actual = ranked[0]["name"] if ranked else None
    notes, choices = [], []
    floor = FLOOR[job["damage"]]

    def result(reason, rows):
        return {
            "actual": actual,
            "choice": rows[0]["name"] if rows else None,
            "reason": reason,
            "floor": floor,
            "evidence": notes,
            "card": job,
        }, rows

    if not ranked:
        return result("unavailable", [])
    if job["attempt"] > 3:
        return result("return to command", [])
    for row in ranked:
        name = row["name"]
        spec = cfg["targets"][name]["target"]
        model = spec["model"]
        cell = data.get("models", {}).get(model, {}).get(str(job["tier"]), {})
        n = cell.get("decided", 0)
        note = {"name": name, "decided": n, "verdict_used": cell.get("verdict_used", 0)}
        notes.append(note)
        if type(n) is not int or n < 0:
            raise ValueError("invalid observations")
        if n >= 5 and (
            cell["prior_only"] is not False
            or not 0 <= cell["success"] <= 1
            or not math.isclose(cell["first"] / n, cell["success"], abs_tol=0.000001)
        ):
            raise ValueError("invalid success rate")
        if job["attempt"] == 3 and level(name) <= job["previous_level"]:
            note["reason"] = "escalate"
            continue
        if "windows" not in row:
            return result("too few", ranked)
        months = data.get("refills", {}).get(spec["providerInstanceId"], 4.35)
        factor, expires = price(row, months)
        if factor is None:
            note["reason"] = "reserve"
        elif job["tier"] <= 2 and level(name) == 3 and not expires:
            note["reason"] = "commando"
        elif n < 5:
            note["reason"] = "too few"
            choices.append((None, row))
        elif cell["success"] < floor:
            note.update(reason="below floor", success=cell["success"])
        else:
            cost = cell["points_per_try"] * factor
            if not math.isfinite(cost) or cost <= 0:
                raise ValueError("invalid cost")
            note.update(reason="eligible", cost=cost, success=cell["success"])
            choices.append((cost, row))
    if not choices:
        return result(notes[0]["reason"], [])
    if choices[0][0] is None and choices[0][1]["name"] == actual:
        return result("too few", [r for _, r in choices])
    ordered = sorted(
        ((cost, r) for cost, r in choices if cost is not None), key=lambda x: x[0]
    )
    if not ordered:
        return result("no qualified replacement", [])
    return result(
        "points × scarcity",
        [dict(r, expected_value=1 / (1 + cost)) for cost, r in ordered],
    )


def propose(cfg, ranked, job, data=None):
    """A broken evidence file must not prevent live routing."""
    try:
        if data is None:
            data = json.loads(TABLE.read_text(encoding="utf8"))
        if data["version"] != 1:
            raise ValueError("invalid version")
        return _propose(cfg, ranked, job, data)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
        actual = ranked[0]["name"] if ranked else None
        return {
            "actual": actual,
            "choice": None,
            "reason": "invalid tier evidence",
            "evidence": [],
            "card": job,
        }, []
