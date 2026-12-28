"""Local T3 quota adapter and subscription-only routing decisions. See docs/CONTROLLER.md."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from bisect import bisect_right
import copy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from time import perf_counter
from typing import Any, Iterator, NotRequired, TypedDict

if __package__:
    from . import quota_allocator as qa
    from . import public_api, router_tier, hp_go
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import quota_allocator as qa
    import public_api
    import router_tier
    import hp_go

POLICY = Path(__file__).with_suffix(".json")
CACHE = Path.home() / ".t3" / "caches"
LEDGER = Path("D:/RealityEngine/controller/role_router/jobs.json")
EFFORT = {"reasoningEffort", "effort", "thought_level", "variant"}
UTC = timezone.utc
SETTLE_SECONDS = 60
Record = dict[str, Any]


class Target(TypedDict):
    providerInstanceId: str
    model: str
    options: dict[str, str]


class Decision(TypedDict):
    target: Target | None
    ranked: list[Record]
    blocked: list[Record]
    shadow: NotRequired[Record]


class RouterError(ValueError):
    """Safe diagnostic without cache or filesystem details."""


class RouterParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '{"status":"error","reason":"invalid arguments","target":null}\n')


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise RouterError(reason)


def identifier(s: object) -> bool:
    return isinstance(s, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", s))


def model_identifier(s: object) -> bool:
    # T3 model slugs may be provider-prefixed with a slash (e.g. opencode-go/...).
    # Providers stay strict identifiers above: they become cache file names.
    return isinstance(s, str) and len(s) <= 191 and bool(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]*(/[A-Za-z0-9][A-Za-z0-9_.\-]*)*", s))


def normalized_goal(value: object) -> str:
    """Goal IDs are case-insensitive; P and p are the same grade."""
    require(isinstance(value, str) and identifier(value), "invalid goal")
    return value.lower()


def target_family(target: Record) -> str:
    """Model family of a T3 target: a family never reviews its own work."""
    provider = str(target.get("providerInstanceId", "")).lower()
    model = str(target.get("model", "")).lower()
    if provider == "claudeagent" or "claude" in model:
        return "claude"
    if provider == "codex" or "gpt" in model or "astra" in model:
        return "gpt"
    if provider in ("antigravity", "antigravity_sv") or "gemini" in model:
        return "gemini"
    if provider == "muse" or model.startswith("muse-") or "/muse" in model:
        return "muse"
    if "deepseek" in model:
        return "deepseek"
    if provider == "opencode":
        return "opencode"
    return provider


def author_families(author: str | None, cfg: Record) -> set[str]:
    """Families an --author value blocks, built from every target in the config.

    Valid names are each target's alias, provider, model slug and family
    (opencode and its DeepSeek/Gemini models included), case-insensitive.
    An unknown name is an error listing the valid names.
    """
    if author is None:
        return set()
    names: dict[str, tuple[set[str], set[str]]] = {}
    for alias, spec in cfg.get("targets", {}).items():
        if not isinstance(spec, dict):
            continue
        target = spec["target"]
        family = target_family(target)
        for display in (alias, target["providerInstanceId"], target["model"], family):
            displays, families = names.setdefault(str(display).lower(), (set(), set()))
            displays.add(str(display))
            families.add(family)
    entry = names.get(author.strip().lower())
    if entry is None:
        valid = sorted({d for displays, _ in names.values() for d in displays})
        raise RouterError(f"unknown author family {author!r}: valid authors: {', '.join(valid)}")
    return set(entry[1])


def option_value(s: object) -> bool:
    # OpenCode variant values include the provider default marker "t3:default".
    return isinstance(s, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-:]{0,95}", s))


def number(x: object) -> bool:
    return type(x) in (float, int) and 0 <= x <= 100 and math.isfinite(x)


def instant(value: str) -> datetime:
    require(isinstance(value, str), "timestamp missing")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(dt.tzinfo is not None, "timestamp needs offset")
    return dt.astimezone(UTC)


def unique(pairs: list) -> dict:
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON field")
    return result


def read(path: Path) -> Record:
    data = json.loads(path.read_bytes(), object_pairs_hook=unique)
    require(isinstance(data, dict), "expected JSON object")
    return data


def validate(cfg: Record) -> None:
    required = {"version", "roles", "targets", "max_age_seconds", "buffer_pct"}
    require(required <= cfg.keys() <= required | {"preference", "expiry_horizon_hours", "allocator", "starter", "owner_resets", "owner_hold"}, "policy fields")
    hold = cfg.get("owner_hold", [])
    require(isinstance(hold, list) and all(identifier(p) for p in hold), "invalid owner hold")
    resets = cfg.get("owner_resets", {})
    require(isinstance(resets, dict) and all(identifier(k) and instant(v) for k, v in resets.items()), "invalid owner reset")
    if "starter" in cfg:
        starter = cfg["starter"]
        require(isinstance(starter, dict) and set(starter) == {"floor_pct", "short_hours", "long_hours"}
                and number(starter["floor_pct"]) and starter["floor_pct"] < 100
                and starter["short_hours"] in (5, 168, 720) and starter["long_hours"] in (5, 168, 720)
                and starter["short_hours"] < starter["long_hours"] and "allocator" in cfg,
                "invalid starter policy")
    horizon = cfg.get("expiry_horizon_hours", 24)
    require(type(horizon) is int and 0 < horizon <= 168, "invalid expiry horizon")
    require(type(cfg["version"]) is int and cfg["version"] == 1, "policy version")
    age = cfg["max_age_seconds"]
    require(type(age) is int and 0 < age <= 3600, "invalid freshness limit")
    require(number(cfg["buffer_pct"]) and cfg["buffer_pct"] < 100, "invalid buffer")
    targets = cfg["targets"]
    require(isinstance(targets, dict) and targets, "targets missing")
    for name, spec in targets.items():
        require(identifier(name) and isinstance(spec, dict), "invalid target")
        fields = {"target", "subscription_only", "costs"}
        require(fields <= spec.keys() <= fields | {"unrelated", "effort_suffix", "expiry_windows"}, "target fields")
        require(type(spec.get("effort_suffix", False)) is bool, "invalid effort suffix flag")
        require(type(spec["subscription_only"]) is bool, "subscription flag")
        t = spec["target"]
        require(isinstance(t, dict) and set(t) == {"providerInstanceId", "model", "options"}, "T3 target fields")
        provider = t["providerInstanceId"]
        require(identifier(provider) and model_identifier(t["model"]), "invalid T3 model or provider")
        require(not t["model"].endswith("fast"), "fast modes cut the usage limit 10-20 times (Owner, 22 Dec 2026)")
        opts = t["options"]
        require(isinstance(opts, dict) and len(opts) == 1 and opts.keys() <= EFFORT
                and option_value(next(iter(opts.values()))), "one effort option required")
        costs = spec["costs"]
        require(isinstance(costs, dict) and costs, "window costs required")
        for key, cost in costs.items():
            require(key.startswith(provider + "/") and identifier(key.split("/", 1)[1])
                    and number(cost) and cost > 0, "invalid window cost or provider")
        long_ids = spec.get("expiry_windows", [])
        require(isinstance(long_ids, list) and all(identifier(w) and provider + "/" + w in costs
                for w in long_ids) and len(set(long_ids)) == len(long_ids), "invalid expiry window")
        exclusions = spec.get("unrelated", {})
        require(isinstance(exclusions, dict) and exclusions.keys() <= {t["model"]}, "check model window binding")
        unrelated = exclusions.get(t["model"], [])
        require(isinstance(unrelated, list) and all(identifier(w) and provider + "/" + w not in costs
                for w in unrelated), "unrelated windows")
    if "deepseek" in targets:
        require("deepseek" in cfg.get("allocator", {}).get("blocked_ist", {}), "missing peak hours")
    if "allocator" in cfg:
        policy = cfg["allocator"]
        require(set(policy) == {"plan_units", "window_hours", "blocked_ist"}
                and all(identifier(p) and number(n) and n >= 1 for p, n in policy["plan_units"].items())
                and all(qa.duration(policy, k) in (5, 168, 720) for s in targets.values() for k in s["costs"]),
                "invalid allocator policy")
        for name, rule in policy["blocked_ist"].items():
            require(name in targets and rule["weekdays"] and rule["intervals"]
                    and all(type(d) is int and 0 <= d <= 6 for d in rule["weekdays"])
                    and all(a < b and all(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", t)
                                          for t in (a, b)) for a, b in rule["intervals"]), "invalid peak hours")
    roles = cfg["roles"]
    require(isinstance(roles, dict) and roles, "roles missing")
    for role, names in roles.items():
        require(identifier(role) and isinstance(names, list) and names and len(set(names)) == len(names)
                and set(names) <= targets.keys(), "invalid role or target reference")
    if "preference" in cfg:
        pref = cfg["preference"]
        require(isinstance(pref, dict) and set(pref) == {"roles", "name", "window", "from", "until"},
                "preference fields")
        require(isinstance(pref["roles"], list) and pref["roles"] and
                all(pref["name"] in roles.get(r, []) for r in pref["roles"])
                and pref["window"] in targets[pref["name"]]["costs"]
                and instant(pref["from"]) < instant(pref["until"]), "invalid preference")


def identity(data: Record) -> bytes | None:
    """In-memory equality input only. Do not retain or print account metadata."""
    auth = data.get("auth")
    if not isinstance(auth, dict) or auth.get("status") != "authenticated":
        return None
    email = auth.get("email")
    if not isinstance(email, str) or not email.strip():
        return None
    return hashlib.sha256(json.dumps([data.get("driver"), email.strip().casefold(),
                                      auth.get("workspaceId")]).encode()).digest()


def same_identity(before: Record, current: bytes | None) -> bool:
    return bool(current and before.get("binding") and
                hashlib.sha256(bytes.fromhex(before["salt"]) + current).hexdigest() == before["binding"])


def snapshot(cfg: Record, directory: Path, *, identities: dict | None = None) -> tuple[dict, dict]:
    """Project only named limits. Do not return provider metadata, errors or identifiers from disk."""
    windows, issues, caches = {}, {}, {}
    for name, spec in cfg["targets"].items():
        t = spec["target"]
        provider = t["providerInstanceId"]
        try:
            if provider not in caches:
                caches[provider] = read(directory / (provider + ".json"))
            data = caches[provider]
            if data.get("instanceId", provider) != provider:
                issues[name] = ["wrong_instance"]
                continue
            if identities is not None:
                identities[provider] = identity(data)
            if data.get("enabled") is not True or data.get("installed") is not True or data.get("status") != "ready":
                issues[name] = ["provider_unavailable"]
                continue
            limits = data["usageLimits"]
            rows = limits["windows"]
            ids = [row["id"] for row in rows]
            if not all(map(identifier, ids)) or len(set(ids)) != len(ids):
                issues[name] = ["invalid_window_list"]
                continue
            required = {key.split("/", 1)[1] for key in spec["costs"]}
            if set(ids) - required - set(spec.get("unrelated", {}).get(t["model"], [])):
                issues[name] = ["unmapped_quota_window"]
                continue
            for row in rows:
                if row["id"] in required:
                    used = row.get("usedPercent")
                    key = provider + "/" + row["id"]
                    windows[key] = {
                        "observed_at": limits.get("checkedAt"), "resets_at": row.get("resetsAt"),
                        "remaining_pct": 100 - used if number(used) else None,
                    }
                    if key.startswith("antigravity/3p-") and number(used) and not row.get("resetsAt"):
                        horizon = qa.unused_horizon(key, row, instant(limits["checkedAt"]))
                        if horizon:
                            windows[key].update(resets_at=horizon, provisional=True)
            models = [m for m in data["models"] if m["slug"] == t["model"]]
            if len(models) != 1 or models[0].get("isCustom") is not False:
                issues[name] = ["model_unavailable"]
                continue
            option, effort = next(iter(t["options"].items()))
            descriptors = models[0]["capabilities"]["optionDescriptors"]
            if not any(d["id"] == option and any(v["id"] == effort for v in d["options"])
                       for d in descriptors):
                issues[name] = ["effort_unavailable"]
        except (OSError, TypeError, KeyError, ValueError, AttributeError, OverflowError):
            issues[name] = ["cache_missing_or_invalid"]
    return windows, issues


def machine_policy(cfg, machine):
    """Translate meter keys only. T3 identity and family remain opencode."""
    require(machine in ("PC", "MSI", "HP"), "unknown machine")
    if machine != "HP":
        return cfg
    cfg = copy.deepcopy(cfg)
    spec = cfg["targets"]["deepseek"]
    require(spec["target"] == dict(providerInstanceId="opencode", model=hp_go.meter.MODEL,
                                   options={"variant": "max"}), "unknown HP target")
    spec["costs"] = {hp_go.POOL + "/" + k.split("/")[1]: v for k, v in spec["costs"].items()}
    require(spec["costs"].keys() == hp_go.KEYS, "unknown HP windows")
    cfg.pop("starter", None)
    return cfg


def hp_job(job):
    return bool(job.get("costs", {}).keys() & hp_go.KEYS)


def check_machine(job, machine):
    require(machine in ("PC", "MSI", "HP") and hp_job(job) == (machine == "HP"),
            "execution machine mismatch")
    if machine == "HP":
        require(job["costs"].keys() == hp_go.KEYS
                and all(job["before"].get(k) == v for k, v in hp_go.BINDING.items())
                and job["before"].get("environment_digest") == hp_go.ENVIRONMENT_SHA256
                and job.get("expected") == ["opencode", hp_go.meter.MODEL, "max"], "invalid HP binding")


def spent_before_reset(cfg: Record, jobs: dict, windows: Record, now: datetime) -> dict[str, float]:
    """Holds of jobs that finished before the short window's known reset.

    Such a job cannot be the starter of the new window. Its hold still counts
    against the long window, but it must not refuse the starter: only a starter
    brings the reading that would release the hold.
    """
    starter, policy, spent = cfg.get("starter"), cfg.get("allocator"), Counter()
    if not starter or not policy:
        return {}
    for job in jobs.values():
        if job == "cancelled" or job["finished"] is None:
            continue
        try:
            short = [k for k in job["costs"] if qa.duration(policy, k) == starter["short_hours"]]
            if len(short) != 1:
                continue
            row = windows[short[0]]
            observed, reset = instant(row["observed_at"]), instant(row["resets_at"])
            if not observed < reset <= now or (reset - instant(job["finished"])).total_seconds() < SETTLE_SECONDS:
                continue
            if (observed - instant(job["finished"])).total_seconds() > SETTLE_SECONDS:
                continue  # already released by a later reading
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        for key, cost in job["costs"].items():
            spent[key] += Decimal(str(cost))
    return {key: float(v) for key, v in spent.items()}


def starter_adjustment(cfg: Record, windows: Record, reserved: Record, now: datetime,
                       costs: Record, spent: Record | None = None) -> dict | None:
    """Adjusted window rows for one starter job on a stale subscription, else None.

    Generic and policy-driven (``starter`` in role_router.json): the reading is
    old, the short window has reset since it was taken, and the long window's
    last reading less its holds is still above the floor. Any existing hold on
    the subscription, except one ``spent`` before that reset, refuses a second
    starter, and an unknown or already-reset
    long window refuses outright, so the next job waits for the fresh reading
    the starter's own run brings through T3.
    """
    starter, policy = cfg.get("starter"), cfg.get("allocator")
    if not starter or not policy:
        return None
    try:
        short = [k for k in costs if qa.duration(policy, k) == starter["short_hours"]]
        long = [k for k in costs if qa.duration(policy, k) == starter["long_hours"]]
    except (KeyError, TypeError):
        return None
    if len(short) != 1 or len(long) != 1 or short[0] == long[0]:
        return None
    for key in costs:
        hold = reserved.get(key, 0)
        if not number(hold) or Decimal(str(hold)) > Decimal(str((spent or {}).get(key, 0))):
            return None
    adjusted = {}
    for key in costs:
        row = windows.get(key)
        if not isinstance(row, dict) or row.get("provisional") or not number(row.get("remaining_pct")):
            return None
        try:
            observed, reset = instant(row.get("observed_at")), instant(row.get("resets_at"))
        except (TypeError, ValueError, OverflowError):
            return None
        if (now - observed).total_seconds() < cfg["max_age_seconds"]:
            return None  # fresh reading: the ordinary path applies unchanged
        if key == short[0]:
            if not observed < reset <= now:
                return None  # no known reset since the reading: never guess
            period = timedelta(hours=starter["short_hours"])
            steps = int((now - reset) / period) + 1
            adjusted[key] = {"remaining_pct": 100.0, "observed_at": now.isoformat(),
                             "resets_at": (reset + steps * period).isoformat()}
        else:
            if reset <= now:
                return None
            adjusted[key] = {**row, "observed_at": now.isoformat()}
    left = Decimal(str(adjusted[long[0]]["remaining_pct"])) - Decimal(str(reserved.get(long[0], 0)))
    if left <= Decimal(str(starter["floor_pct"])):
        return None  # at or below the floor (including at the limit): no starter
    return adjusted


def assess(windows: Record, costs: Record, reserved: Record, now: datetime,
           max_age: int, buffer_pct: float = 0, runway_seconds: int = 0) -> Record:
    """Score expiring capacity with a penalty for the tightest long-lived limit."""
    reasons, headroom = [], {}
    protection, urgency = 1.0, 0.0
    for key, cost in costs.items():
        row = windows.get(key)
        held = reserved.get(key, 0)
        if not isinstance(row, dict):
            reasons.append(f"{key}:missing")
            continue
        left = row.get("remaining_pct")
        if not number(left) or not number(held) or not number(cost) or cost <= 0:
            reasons.append(f"{key}:invalid_percent")
            continue
        try:
            age = (now - instant(row.get("observed_at"))).total_seconds()
            ttl = (instant(row.get("resets_at")) - now).total_seconds()
        except (TypeError, ValueError, OverflowError):
            reasons.append(f"{key}:invalid_time")
            continue
        if age < 0 or age >= max_age:
            reasons.append(f"{key}:future" if age < 0 else f"{key}:stale")
        if ttl <= 0:
            reasons.append(f"{key}:reset_needs_refresh")
        elif ttl <= runway_seconds:
            reasons.append(f"{key}:insufficient_runway")
        # Percentage points, not fractions. Avoid rejecting an exact decimal fit.
        free = Decimal(str(left)) - Decimal(str(held))
        after = free - Decimal(str(cost))
        if after < Decimal(str(buffer_pct)):
            reasons.append(f"{key}:insufficient")
            continue
        if ttl <= 0:
            continue
        headroom[key] = round(float(after), 6)
        horizon = ttl / (ttl + 6 * 3600)
        health = float(after / free) * float(after) / 100
        protection = min(protection, 1 - horizon + horizon * health)
        # An expiring window can improve the bottleneck score by at most 5%.
        if ttl >= 600:
            urgency = max(urgency, (1 - horizon) * float(free) / 100)
    if not costs:
        reasons.append("no_windows")
    return {"eligible": not reasons, "reasons": reasons,
            "score": round(protection * (1 + 0.05 * urgency), 8) if not reasons else 0.0,
            "headroom": headroom if not reasons else {}}


def rank(config: Record, windows: Record, reserved: Record, role: str, now: datetime,
         *, provider: str | None = None, model: str | None = None, effort: str | None = None,
         issues: dict[str, list[str]] | None = None, runway_seconds: int = 0,
         size: str = "standard", history: dict | None = None, samples: dict | None = None,
         author: str | None = None, spent: Record | None = None,
         tier=None, damage=None, attempt=None, previous=None, goal=None) -> Decision:
    """Rank only the role's allowlist. A requested target is a filter, never a hint."""
    require(now.tzinfo is not None, "aware clock required")
    require(type(runway_seconds) is int and runway_seconds >= 0, "invalid runway seconds")
    require(role in config["roles"], "unknown role")
    require(size in qa.SIZE, "unknown size")
    require(author is None or model_identifier(author), "invalid author family")
    if goal is not None:
        goal = normalized_goal(goal)
    card = router_tier.card(config, tier, damage, attempt, previous, goal)
    authored_by = author_families(author, config)
    policy = config.get("allocator")
    restricted = mode(windows, now, history or {}) == "orchestrate_only"
    ranked, blocked = [], []
    pref = config.get("preference")
    for name in config["roles"][role]:
        spec = config["targets"][name]
        target = spec["target"]
        if ((provider is not None and target["providerInstanceId"] != provider)
                or (model is not None and target["model"] != model)
                or (effort is not None and effort not in target["options"].values())):
            blocked.append({"name": name, "reasons": ["explicit_target_mismatch"]})
            continue
        reasons = list((issues or {}).get(name, []))
        if target["providerInstanceId"] in config.get("owner_hold", []):
            reasons.append("owner_hold")
        if spec.get("subscription_only") is not True:
            reasons.append("subscription_not_confirmed")
        costs, prediction = spec["costs"], {}
        if "antigravity/3p-5h" in costs:
            if role != "review" or size != "small" or not author:
                reasons.append("small_review_with_author_only")
        if any((windows.get(k) or {}).get("provisional") for k in costs) and any(reserved.get(k) for k in costs):
            reasons.append("unused_window_held")
        if authored_by and target_family(target) in authored_by:
            reasons.append("author_family")
        if restricted and target["providerInstanceId"] == "claudeAgent" and role != "planning":
            reasons.append("orchestrate_only: use astra_medium or astra for review and test")
        if policy:
            rule = policy["blocked_ist"].get(name)
            if rule and (qa.peak(rule, now) or qa.next_peak(rule, now) <= now + timedelta(seconds=runway_seconds)):
                reasons.append("peak_hours")
            estimates = qa.estimates(policy, costs, size, (samples or {}).get((name, role, size), {}),
                                     history or {}, now=now)
            costs = {k: v.hold_pct for k, v in estimates.items()}
        adjusted = starter_adjustment(config, windows, reserved, now, spec["costs"], spent)
        if adjusted:
            # The starter deliberately trades on the pre-reset reading; other
            # evidence faults (rollback, identity change) still block it.
            reasons = [r for r in reasons if r != "pre_reset_reading"]
        effective = {**windows, **adjusted} if adjusted else windows
        result = assess(effective, costs, reserved, now, config["max_age_seconds"],
                        config.get("buffer_pct", 0), runway_seconds)
        reasons.extend(result["reasons"])
        if costs.keys() == hp_go.KEYS:
            if any(result["headroom"].get(k, 0) < 10 for k in costs if not k.endswith("/go_rolling")):
                reasons.append("HP long window reserve")
        if policy and not reasons:
            prediction = qa.forecast(policy, effective, reserved, now, estimates, target["providerInstanceId"])
            if prediction["finish_probability"] < qa.MIN_FINISH:
                reasons.append("finish_probability_below_threshold")
        if reasons:
            blocked.append({"name": name, "reasons": reasons})
            continue
        preferred = bool(pref and name == pref["name"] and role in pref["roles"]
                         and instant(pref["from"]) <= now < instant(pref["until"])
                         and instant(effective[pref["window"]]["resets_at"]) == instant(pref["until"]))
        # Only compare expiring long windows for equivalent, explicitly constrained work.
        # Exact provider pins and ordinary cross-model ranking retain their prior semantics.
        expiry = None
        if provider is None and model and effort:
            for window in spec.get("expiry_windows", []):
                key = (hp_go.POOL if costs.keys() == hp_go.KEYS else target["providerInstanceId"]) + "/" + window
                reset = instant(effective[key]["resets_at"])
                if reset <= now + timedelta(hours=config.get("expiry_horizon_hours", 24)):
                    expiry = min(expiry or reset, reset)
        ranked.append({"name": name, "score": result["score"], "preferred": preferred,
                       "expiry_priority_at": expiry.isoformat() if expiry else None,
                       "after_job_pct": result["headroom"],
                       **({"starter": True} if adjusted else {}), **prediction})
    # In Claude orchestrate-only mode a review not written by GPT prefers Astra.
    astra_first = restricted and role == "review" and "gpt" not in authored_by
    astra_rank = {"astra_medium": 0, "astra": 1}
    ranked.sort(key=lambda row: (not row["preferred"],
                                 astra_rank.get(row["name"], 2) if astra_first else 2,
                                 row["expiry_priority_at"] or "~",
                                 -row.get("expected_value", row["score"])))
    winner = config["targets"][ranked[0]["name"]] if ranked else None
    decision = {"target": winner["target"] if winner else None, "ranked": ranked, "blocked": blocked}
    # Explicit standard service prevents inheritance of a fast parent tier.
    if winner and ranked[0]['name'] == 'astra_medium':
        target = winner['target']
        require(target['options'] == {'reasoningEffort': 'medium'}, 'invalid Astra medium effort')
        decision['target'] = {**target, 'options': {**target['options'], 'serviceTier': 'default'}}
    if card:
        decision["shadow"] = router_tier.propose(config, ranked, card)[0]
    return decision


def save(path, document):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as stream:
            json.dump(document, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


class Cancelled(str):
    """Keep the grade in memory while retaining the ledger's cancelled wire value."""

    def __new__(cls, card):
        value = super().__new__(cls, "cancelled")
        value.card = card
        return value


class LedgerJobs(dict):
    """Path available while the caller owns the ledger lock."""

    def __init__(self, jobs, path):
        super().__init__(jobs)
        self.goal_path = path.with_suffix(".goals.json")


def remember(frozen, goal, tier, damage):
    goal = normalized_goal(goal)
    require(type(tier) is int and 1 <= tier <= 5
            and damage in router_tier.FLOOR, "invalid goal")
    pair = [tier, damage]
    require(frozen.setdefault(goal, pair) == pair, "goal changed")


def load_goal_book(path):
    if not path or not Path(path).exists():
        return {}
    raw = read(Path(path))
    require(isinstance(raw, dict), "invalid goal book")
    frozen = {}
    for key, pair in raw.items():
        require(isinstance(pair, list) and len(pair) == 2, "invalid goal book")
        remember(frozen, key, pair[0], pair[1])
    return frozen


@contextmanager
def goal_book(jobs):
    """Caller holds the jobs lock. Advisory metadata survives cancelled holds."""
    path = getattr(jobs, "goal_path", None)
    frozen = load_goal_book(path)
    before = len(frozen)
    for job in jobs.values():
        card = job.card if isinstance(job, Cancelled) else None
        if isinstance(job, dict):
            card = job.get("before", {}).get("shadow", {}).get("card")
        if card and card.get("goal"):
            remember(frozen, card["goal"], card["tier"], card["damage"])
    try:
        yield frozen
    finally:
        if path and len(frozen) != before:
            save(path, frozen)


@contextmanager
def ledger(path: Path, *, write: bool, create_lock: bool = False) -> Iterator[dict]:
    """Serialise reservations on a stable sidecar. Never lock the file we replace."""
    marker = path.with_suffix(".lock")
    if not write and not create_lock and not marker.exists() and not path.exists():
        yield {}
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with marker.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = read(path)
        except FileNotFoundError:
            require(not os.fstat(lock.fileno()).st_size, "ledger missing after prior activity")
            state = {"version": 1, "jobs": {}}
        require(set(state) == {"version", "jobs"} and type(state["version"]) is int
                and state["version"] == 1 and isinstance(state["jobs"], dict), "invalid ledger")
        state["jobs"] = LedgerJobs(state["jobs"], path)
        yield state["jobs"]
        if write:
            save(path, state)
            if not os.fstat(lock.fileno()).st_size:
                lock.write(b"1")
                lock.flush()
                os.fsync(lock.fileno())


def validate_before(job: Record, start: datetime) -> None:
    before = job["before"]
    require(isinstance(before, dict) and type(before["version"]) is int and before["version"] == 1
            and identifier(before["role"]) and identifier(before["alias"])
            and re.fullmatch("[0-9a-f]{32}", before["salt"])
            and (before["binding"] is None or re.fullmatch("[0-9a-f]{64}", before["binding"]))
            and before["windows"].keys() == job["costs"].keys(), "invalid baseline")
    deadline = instant(before["deadline"])
    for row in before["windows"].values():
        require(number(row["remaining_pct"]) and
                instant(row["observed_at"]) <= start < deadline <= instant(row["resets_at"]),
                "invalid baseline window")


def outstanding(jobs: dict, windows: Record, now: datetime) -> dict[str, float]:
    """Hold across reset. Completed work counts until this pool has a later reading."""
    held = Counter()
    for job_id, job in jobs.items():
        require(identifier(job_id), "invalid ledger job")
        if job == "cancelled":
            continue
        fields = {"started", "finished", "costs"}
        require(isinstance(job, dict) and fields <= job.keys() <= fields | {"expected", "verified", "before", "sample"}
                and isinstance(job["costs"], dict) and job["costs"], "invalid ledger entry")
        if hp_job(job) or (isinstance(job.get("before"), dict) and job["before"].get("machine") == "HP"):
            check_machine(job, "HP")
        start = instant(job["started"])
        end = instant(job["finished"]) if job["finished"] is not None else None
        require(start <= now and (end is None or start <= end <= now), "ledger clock mismatch")
        if "before" in job:
            validate_before(job, start)
        for key, cost in job["costs"].items():
            require(key.count("/") == 1 and all(map(identifier, key.split("/")))
                    and number(cost) and cost > 0, "invalid ledger cost")
            if end is not None:
                try:
                    observed = instant(windows[key]["observed_at"])
                    if observed <= now and (observed - end).total_seconds() > SETTLE_SECONDS:
                        continue
                except (ValueError, KeyError, TypeError, OverflowError):
                    pass
            held[key] += Decimal(str(cost))
    return {key: float(v) for key, v in held.items()}


def job_status(jobs: dict, name: str, now: datetime, *, machine="PC") -> Record:
    """Recovery only. A missing T3 acknowledgement is never a cancellation."""
    require(name in jobs, "unknown job")
    job = jobs[name]
    if job == "cancelled":
        return {"version": 1, "status": "cancelled"}
    check_machine(job, machine)
    require(machine != "HP" or hp_go.linked(), "HP environment mismatch")
    deadline = job.get("before", {}).get("deadline")
    if job["finished"] is not None:
        state = "finished" if job.get("verified") is True else "finished_without_match"
    elif deadline and now < instant(deadline) and not job["before"].get("reconcile"):
        state = "open_held"
    else:
        state = "reconcile_held"
    return {"version": 1, "status": state, "dispatch_before": deadline, "target": None,
            **(hp_go.BINDING if machine == "HP" else {})}


def evidence_issues(cfg, jobs, windows, identities, issues, now):
    """Reject regressed readings on shared pools, including after a process restart."""
    for name, spec in cfg["targets"].items():
        provider = spec["target"]["providerInstanceId"]
        # the owner emptied this meter by hand: only here may use fall inside a window
        by_owner = cfg.get("owner_resets", {}).get(provider)
        for job in jobs.values():
            if name in issues:
                break
            if job == "cancelled" or "before" not in job:
                continue
            before = job["before"]
            shared = job["costs"].keys() & spec["costs"].keys() & windows.keys()
            for key in shared:
                old, new = before["windows"][key], windows[key]
                try:
                    stamp = instant(new["observed_at"])
                    reset = instant(old["resets_at"])
                    if stamp < instant(old["observed_at"]):
                        issues[name] = ["cache_rollback"]
                    elif ((before["binding"] or identities.get(provider))
                          and not same_identity(before, identities.get(provider))):
                        if not job["finished"] or (stamp - instant(job["finished"])).total_seconds() <= SETTLE_SECONDS:
                            issues[name] = ["identity_changed"]
                    elif stamp < reset <= now:
                        issues[name] = ["pre_reset_reading"]
                    elif stamp < reset and new["remaining_pct"] > old["remaining_pct"] and not (
                            by_owner and instant(old["observed_at"]) < instant(by_owner) <= stamp):
                        issues[name] = ["usage_rollback"]
                except (ValueError, TypeError, OverflowError):
                    issues[name] = ["invalid_evidence"]


def settle(jobs: dict, name: str, now: datetime, *, cancelled: bool,
           actual: list[str] | None = None, machine="PC") -> Record:
    job = jobs.get(name)
    require(isinstance(job, dict) and job["finished"] is None and instant(job["started"]) <= now,
            "job missing, already closed or invalid clock")
    check_machine(job, machine)
    require(machine != "HP" or hp_go.linked(), "HP environment mismatch")
    if cancelled:
        card = job.get("before", {}).get("shadow", {}).get("card")
        if card:
            # Import pre-registry reservations before dropping their metadata.
            # A damaged goal book must never leave a cancelled hold in place.
            try:
                with goal_book(jobs) as frozen:
                    remember(frozen, card["goal"], card["tier"], card["damage"])
            except (OSError, TypeError, ValueError, KeyError):
                pass
        jobs[name] = Cancelled(card) if card else "cancelled"
        return {"version": 1, "status": "cancelled"}
    job["finished"] = now.isoformat()
    job["verified"] = actual is not None and actual == job.get("expected")
    status = "awaiting_fresh_usage" if job["verified"] else "mismatch" if actual else "unverified"
    return {"version": 1, "status": status, **(hp_go.BINDING if machine == "HP" else {})}


def quota_summary(windows: Record, now: datetime) -> Record:
    """Only return strongly typed non-identifying values for explicitly mapped limits."""
    out = {}
    for key, row in windows.items():
        if isinstance(row, dict) and number(row.get("remaining_pct")):
            try:
                observed = instant(row.get("observed_at"))
                reset = instant(row.get("resets_at"))  # missing reset: skip like a bad one
            except (ValueError, TypeError, OverflowError):
                continue
            out[key] = {**({"provisional": True} if row.get("provisional") else {}),
                        "remaining_pct": round(row["remaining_pct"], 4),
                        "age_seconds": round((now - observed).total_seconds(), 1),
                        "resets_at": reset.isoformat()}
    return out


def intake_warnings(decision: Decision, windows: Record, now: datetime, seconds: int) -> list[Record]:
    """Expose specific missed boundaries, even if a different subscription fits."""
    warnings = []
    for row in decision["blocked"]:
        for reason in row["reasons"]:
            key, _, cause = reason.partition(":")
            if cause not in ("insufficient_runway", "reset_needs_refresh", "stale"):
                continue
            reset = instant(windows[key]["resets_at"])
            warnings.append({"name": row["name"], "window": key, "reason": cause,
                             "seconds_to_reset": (reset - now).total_seconds(),
                             "start_before": (reset - timedelta(seconds=seconds)).isoformat()})
    return warnings


def route(cfg: Record, directory: Path, jobs: dict, now: datetime, role: str, *,
          machine="PC", hp_sample=None, reserve: str | None = None, provider: str | None = None,
          model: str | None = None, effort: str | None = None, runway_seconds: int = 0,
          setup_seconds: int | None = None, auto_provider: bool = False,
          size: str = "standard", sample_path: Path | None = None,
          author: str | None = None, write_readings: bool | None = None,
          tier=None, damage=None, attempt=None, previous=None, goal=None) -> Record:
    validate(cfg)
    cfg = machine_policy(cfg, machine)
    require(not auto_provider or (provider is None and model_identifier(model) and identifier(effort)),
            "auto provider requires model and effort without a provider pin")
    require(type(runway_seconds) is int and runway_seconds >= 0, "invalid runtime seconds")
    if setup_seconds is not None:
        require(reserve is None and type(setup_seconds) is int and setup_seconds >= 0 and runway_seconds > 0,
                "intake requires setup and positive runtime, without a reservation")
    required_seconds = (setup_seconds or 0) + runway_seconds
    if goal is not None:
        goal = normalized_goal(goal)
    if reserve is not None:
        require(identifier(reserve) and reserve not in jobs, "invalid or duplicate job")
        require(machine == "HP" or not reserve.lower().startswith("hp-"), "hp- jobs require --machine HP")
        require(machine != "HP" or hp_go.linked(), "HP environment mismatch")
        if tier is not None:
            require(
                goal is not None,
                "goal required for retry"
                if attempt not in (None, 1) or previous is not None
                else "goal required for graded reservation",
            )
    if goal is not None and tier is None and damage is None and reserve is not None:
        # An ungraded production job has no comparison and cannot change a grade.
        goal = None
    if goal is not None and tier is not None:
        with goal_book(jobs) as frozen:
            remember(frozen, goal, tier, damage)
    windows, held, issues, history, samples, identities = inputs(
        cfg, directory, jobs, now, sample_path, machine=machine, hp_sample=hp_sample,
        append=(sample_path is not None) if write_readings is None else write_readings)
    spent = spent_before_reset(cfg, jobs, windows, now)
    ranked = rank(cfg, windows, held, role, now, provider=provider, model=model,
                  effort=effort, issues=issues, runway_seconds=required_seconds,
                  size=size, samples=samples, history=history, author=author, spent=spent,
                  tier=tier, damage=damage, attempt=attempt, previous=previous, goal=goal)
    decision: Record = dict(ranked)
    if machine == "HP":
        decision.update(hp_go.BINDING)
        if "deepseek" in issues:
            decision["reason"] = issues["deepseek"][0]
    decision["mode"] = "pinned" if provider else "auto_provider" if model and effort else "role"
    if setup_seconds is not None:
        decision["intake"] = {"setup_seconds": setup_seconds, "runway_seconds": runway_seconds,
                              "required_seconds": required_seconds,
                              "warnings": intake_warnings(ranked, windows, now, required_seconds)}
    if decision["target"] and reserve is not None:
        spec = cfg["targets"][decision["ranked"][0]["name"]]
        t = decision["target"]
        level = next(iter(t["options"].values()))
        executed = t["model"] + ("-" + level if spec.get("effort_suffix") else "")
        forecast = decision["ranked"][0].get("windows", {})
        holds = {k: w["hold_pct"] for k, w in forecast.items()} or spec["costs"]
        jobs[reserve] = {"costs": holds, "started": now.isoformat(), "finished": None,
                         "expected": [t["providerInstanceId"], executed, level]}
        deadline = now + timedelta(seconds=60)
        rule = cfg.get("allocator", {}).get("blocked_ist", {}).get(decision["ranked"][0]["name"])
        if rule:
            deadline = min(deadline, qa.next_peak(rule, now).astimezone(UTC) - timedelta(seconds=runway_seconds))
        adjusted = starter_adjustment(cfg, windows, held, now, spec["costs"], spent) \
            if decision["ranked"][0].get("starter") else None
        effective = {**windows, **adjusted} if adjusted else windows
        for key in spec["costs"]:
            expiry = instant(effective[key]["observed_at"]) + timedelta(seconds=cfg["max_age_seconds"])
            latest = instant(effective[key]["resets_at"]) - timedelta(seconds=runway_seconds)
            deadline = min(deadline, expiry, latest)
        decision["dispatch_before"] = deadline.isoformat()
        salt = os.urandom(16)
        principal = identities.get(t["providerInstanceId"])
        jobs[reserve]["before"] = {
            "version": 1, "role": role, "alias": decision["ranked"][0]["name"],
            "deadline": decision["dispatch_before"], "salt": salt.hex(),
            "binding": hashlib.sha256(salt + principal).hexdigest() if principal else None,
            "windows": {k: effective[k] for k in spec["costs"]},
        }
        if machine == "HP":
            jobs[reserve]["before"].update(hp_go.BINDING, environment_digest=hp_go.ENVIRONMENT_SHA256)
        if "shadow" in decision:
            jobs[reserve]["before"]["shadow"] = copy.deepcopy(decision["shadow"])
        if size != "standard":
            jobs[reserve]["before"]["size"] = size
    return {"version": 1, "role": role, "as_of": now.isoformat(),
            "status": ("reserved" if reserve else "preview") if decision["target"] else "unavailable",
            "held_before_pct": held, "windows": quota_summary(windows, now), **decision}


def verify_persisted_reservation(path: Path, job_id: str, result: Record, *,
                                 now: datetime, machine="PC") -> Record:
    """Re-read the ledger after the write lock is released and confirm the hold.

    Confirms a persisted ``open_held`` job with the same identity (role, alias,
    expected provider/model/effort, start) and deadline as ``result`` and not
    yet expired at ``now``. Raises RouterError on any mismatch or expiry.
    Read-only: a rejected verification never alters or releases the hold, so
    it stays recoverable via status/finish/cancel.
    """
    require(identifier(job_id), "invalid job")
    require(getattr(now, "tzinfo", None) is not None and now.tzinfo.utcoffset(now) is not None,
            "aware clock required")
    require(result.get("status") == "reserved" and result.get("target"), "reservation not successful")
    require(isinstance(result.get("dispatch_before"), str), "deadline missing")
    try:
        deadline = instant(result["dispatch_before"])
    except (TypeError, ValueError, OverflowError) as exc:
        raise RouterError("readback mismatch") from exc
    require(deadline > now, "reservation expired")
    try:
        with ledger(path, write=False) as jobs:
            status = job_status(jobs, job_id, now, machine=machine)
            if machine == "HP":
                require(all(result.get(k) == v for k, v in hp_go.BINDING.items())
                        and result["target"] == dict(providerInstanceId="opencode", model=hp_go.meter.MODEL,
                                                    options={"variant": "max"}), "HP dispatch mismatch")
            job = jobs[job_id]
            require(status["status"] == "open_held", "readback mismatch")
            require(isinstance(job, dict) and job.get("finished") is None, "readback mismatch")
            require(job.get("started") == result.get("as_of"), "readback mismatch")
            require(isinstance(job.get("costs"), dict) and bool(job["costs"]), "readback mismatch")
            before = job.get("before")
            require(isinstance(before, dict), "readback mismatch")
            require(before.get("shadow") == result.get("shadow"), "readback mismatch")
            require(before.get("deadline") == result["dispatch_before"], "readback mismatch")
            require(before.get("role") == result.get("role"), "readback mismatch")
            ranked = result.get("ranked")
            require(isinstance(ranked, list) and ranked
                    and before.get("alias") == ranked[0].get("name"), "readback mismatch")
            target = result["target"]
            expected = job.get("expected")
            require(isinstance(expected, list) and len(expected) == 3, "readback mismatch")
            require(expected[0] == target["providerInstanceId"]
                    and expected[2] in target["options"].values()
                    and expected[1] in (target["model"], target["model"] + "-" + str(expected[2])),
                    "readback mismatch")
            return copy.deepcopy(job)
    except RouterError:
        raise
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError) as exc:
        raise RouterError("readback mismatch") from exc


def hp_dispatch_target(path: Path, job_id: str, result: Record, *, now: datetime) -> Record:
    """Construct the T3 target in memory only. Never serialize the link identifier."""
    verify_persisted_reservation(path, job_id, result, now=now, machine="HP")
    environment = os.environ.get("T3_HP_ENVIRONMENT_ID", "")
    require(hashlib.sha256(environment.encode()).hexdigest() == hp_go.ENVIRONMENT_SHA256,
            "HP environment mismatch")
    return {**result["target"], "environmentId": environment}


def reserve_and_verify(cfg: Record, directory: Path, path: Path, role: str, *,
                       job: str, machine="PC", now: datetime | None = None,
                       provider: str | None = None, model: str | None = None,
                       effort: str | None = None, runway_seconds: int = 0,
                       auto_provider: bool = False, size: str = "standard",
                       author: str | None = None, tier=None, damage=None,
                       attempt=None, previous=None, goal=None) -> Record:
    """Reserve ``job`` under the ledger lock, then verify it persisted.

    The successful result is returned only after the write lock is released
    (the ledger write has committed) and :func:`verify_persisted_reservation`
    re-reads a matching ``open_held`` job with the same identity and deadline.
    A failed write propagates unchanged and returns nothing. A readback
    mismatch or an expired reservation raises RouterError with no target and
    leaves the persisted hold untouched (recoverable), never releasing an
    ambiguous hold. An unavailable route (no target) returns as before with
    no job persisted.
    """
    require(now is None or (getattr(now, "tzinfo", None) is not None
                            and now.tzinfo.utcoffset(now) is not None), "aware clock required")
    hp_sample = hp_go.fetch() if machine == "HP" else None
    with ledger(path, write=True) as jobs:
        effective_now = now if now is not None else datetime.now(UTC)
        result = route(cfg, directory, jobs, effective_now, role, reserve=job, machine=machine, hp_sample=hp_sample,
                       provider=provider, model=model, effort=effort,
                       runway_seconds=runway_seconds, auto_provider=auto_provider, size=size,
                       author=author, tier=tier, damage=damage, attempt=attempt, previous=previous, goal=goal,
                       sample_path=path.with_name("readings.jsonl") if "allocator" in cfg else None)
        intended = copy.deepcopy(jobs.get(job))
    if result["target"] is None:
        return result
    saved = verify_persisted_reservation(path, job, result, now=effective_now, machine=machine)
    require(json.dumps(saved, sort_keys=True) == json.dumps(intended, sort_keys=True),
            "reservation changed during readback")
    # Waiting on a contended ledger can consume the whole dispatch window.
    checked_at = now if now is not None else datetime.now(UTC)
    require(effective_now <= checked_at < instant(result["dispatch_before"]),
            "reservation expired or clock moved backwards")
    return result


def learn(jobs: dict, history: dict, identities: dict, now: datetime, cfg: Record) -> dict:
    """Attribute settled meter movement only to verified, non-overlapping jobs."""
    samples = defaultdict(lambda: defaultdict(list))
    cutoff = now - timedelta(days=qa.HISTORY_DAYS)
    intervals = defaultdict(list)
    for job in jobs.values():
        if job == "cancelled":
            continue
        end = instant(job["finished"]) if job["finished"] else now
        if end < cutoff - timedelta(hours=2):
            continue
        for key in job["costs"]:
            intervals[key].append((instant(job["started"]), end, job))
    for key, spans in intervals.items():
        rows = [(instant(r["time"]), r) for r in history.get(key, [])]
        spans.sort(key=lambda span: span[0])
        last_end = cutoff - timedelta(hours=2)
        for i, (start, end, job) in enumerate(spans):
            previous, last_end = last_end, max(last_end, end)
            meta = job.get("before")
            if not meta or job.get("verified") is not True or not job["finished"] or end < cutoff:
                continue
            alias = meta["alias"]
            spec = cfg["targets"].get(alias)
            if not spec or key not in spec["costs"]:
                continue
            if hp_job(job):
                check_machine(job, "HP")
                if not identities.get(hp_go.POOL):
                    continue
            elif not same_identity(meta, identities.get(key.split("/")[0])):
                continue
            target = spec["target"]
            effort = next(iter(target["options"].values()))
            model = target["model"] + ("-" + effort if spec.get("effort_suffix") else "")
            if job.get("expected") != [target["providerInstanceId"], model, effort]:
                continue
            old = meta["windows"][key]
            first = instant(old["observed_at"])
            if previous >= first - timedelta(minutes=10) or start-first > timedelta(minutes=10):
                continue
            after = job.get("sample", {}).get("after", {}).get(key)
            if after:
                stamp, reset, left = instant(after["observed_at"]), instant(after["resets_at"]), after["remaining_pct"]
            else:
                index = bisect_right(rows, end + timedelta(seconds=SETTLE_SECONDS), key=lambda pair: pair[0])
                if index >= len(rows):
                    continue
                stamp, row = rows[index]
                reset, left = instant(row["reset"]), 100-row["used"]
            if i+1 < len(spans) and spans[i+1][0] <= stamp:
                continue
            if (end + timedelta(seconds=SETTLE_SECONDS) < stamp <= min(now, end + timedelta(minutes=10))
                    and stamp < reset == instant(old["resets_at"]) and number(left)
                    and 0 < left <= old["remaining_pct"]):
                group = (alias, meta["role"], meta.get("size", "standard"))
                samples[group][key].append(old["remaining_pct"] - left)
    return samples


def mode(windows: Record, now: datetime, history: dict) -> str:
    row = windows.get(qa.CLAUDE, {})
    try:
        reset = instant(row.get("resets_at"))
        low = any(r["used"] > 80 and now < instant(r["reset"]) for r in history.get(qa.CLAUDE, []))
        if (not low and now < reset and number(row.get("remaining_pct")) and row["remaining_pct"] >= 20
                and 0 <= (now-instant(row.get("observed_at"))).total_seconds() < 3600):
            return "work"
    except (ValueError, TypeError, OverflowError):
        pass
    return "orchestrate_only"


class RoutingInputs(tuple):
    """Keep the job snapshot alongside the six existing quota inputs."""


def inputs(cfg: Record, directory: Path, jobs: dict, now: datetime,
           sample_path: Path | None = None, append: bool = False, *, machine="PC", hp_sample=None) -> tuple:
    identities = {}
    if machine == "HP":
        require(cfg["targets"]["deepseek"]["costs"].keys() == hp_go.KEYS, "HP policy required")
        issues = {name: ["not_HP_deepseek"] for name in cfg["targets"] if name != "deepseek"}
        try:
            windows = hp_go.windows(hp_sample, now, cfg["max_age_seconds"])
            hp_go.separate_account(directory, windows, now)
            identities[hp_go.POOL] = True
        except hp_go.Refused as exc:
            windows = {}
            issues["deepseek"] = [str(exc)]
        except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
            windows = {}
            issues["deepseek"] = ["HP_meter_unavailable"]
        for job in jobs.values():
            if job != "cancelled" and hp_job(job) and not job["finished"] and (
                    job["before"].get("reconcile") or now >= instant(job["before"]["deadline"])):
                issues["deepseek"] = ["HP_reconcile_held"]
    else:
        windows, issues = snapshot(cfg, directory, identities=identities)
    held = outstanding(jobs, windows, now)
    evidence_issues(cfg, jobs, windows, identities, issues, now)
    measured = {key: row for key, row in windows.items() if not row.get("provisional")}
    if machine == "HP" and sample_path and measured:
        prior = qa.readings(sample_path, dict.fromkeys(measured, {"observed_at": None}), now, False)
        for key, rows in prior.items():
            if rows and hp_go.regressed(rows[-1], measured[key]):
                issues["deepseek"] = ["HP_meter_rollback"]
    if machine == "HP" and "deepseek" in issues:
        # Bad evidence must neither settle earlier charges nor teach the estimator.
        identities.clear()
        windows = measured = {}
        held = outstanding(jobs, windows, now)
        append = False
    history = qa.readings(sample_path, measured, now, append) if sample_path else {}
    samples = learn(jobs, history, identities, now, cfg) if "allocator" in cfg else {}
    state = RoutingInputs((windows, held, issues, history, samples, identities))
    state.jobs = jobs
    return state


BUILD_ROLES = {"implementation", "complex_solo", "routine_coding"}


def is_build_role(role: str) -> bool:
    return role in BUILD_ROLES or role.endswith("_coding")


def plan(cfg: Record, requests: list, now: datetime, state: tuple, *, jobs=None) -> Record:
    require(isinstance(requests, list) and 0 < len(requests) <= 500, "expected 1-500 jobs")
    requests = [
        dict(r, goal=normalized_goal(r["goal"]))
        if isinstance(r, dict) and r.get("goal") is not None else r
        for r in requests
    ]
    if jobs is None:
        jobs = getattr(state, "jobs", {})
    if any(isinstance(r, dict) and r.get("goal") is not None for r in requests):
        with goal_book(jobs) as frozen:
            for request in requests:
                if isinstance(request, dict) and request.get("goal") is not None:
                    remember(frozen, request["goal"], request.get("tier"), request.get("damage"))
    windows, held, issues, history, samples, _ = state
    options, memo, cards = [], {}, []
    for job in requests:
        require(isinstance(job, dict) and "role" in job and job.keys() <= {
            "role", "size", "allowed_roles", "allowed_models", "deadline", "runway_seconds",
            "author", *router_tier.FIELDS}, "job fields")
        card = router_tier.card(cfg, **{k: job[k] for k in router_tier.FIELDS if k in job})
        cards.append(card)
        role, size = job["role"], job.get("size", "standard")
        runway = job.get("runway_seconds", 0)
        author = job.get("author")
        require(role in cfg["roles"] and size in qa.SIZE and type(runway) is int and runway >= 0
                and (author is None or model_identifier(author)),
                "invalid role, size or runway")
        author_families(author, cfg)  # unknown author names fail here, listing the valid ones
        roles, models = job.get("allowed_roles", [role]), job.get("allowed_models")
        require(isinstance(roles, list) and all(r in cfg["roles"] for r in roles)
                and (models is None or isinstance(models, list) and all(map(model_identifier, models))),
                "invalid restrictions")
        if role not in roles or ("deadline" in job and instant(job["deadline"]) <= now + timedelta(seconds=runway)):
            options.append([])
            continue
        key = role, size, runway, author
        if key not in memo:
            memo[key] = rank(cfg, windows, held, role, now, issues=issues, runway_seconds=runway,
                             size=size, history=history, samples=samples, author=author)["ranked"]
        options.append([
            dict(r, tier_reserve=True) if r.get("windows", {}).keys() == hp_go.KEYS else r
            for r in memo[key] if models is None or r["name"] in models
            or cfg["targets"][r["name"]]["target"]["model"] in models
        ])
    # Only build roles author a review in the same plan; test, research and planning do not.
    review_idx = [i for i, job in enumerate(requests) if job["role"] == "review"]
    build_idx = [i for i, job in enumerate(requests) if is_build_role(job["role"])]
    families = {name: target_family(spec["target"]) for name, spec in cfg["targets"].items()}

    def assign(rows):
        return qa.assign(rows, cfg["buffer_pct"], families=families,
                         disjoint=(review_idx, build_idx) if review_idx and build_idx else None)

    actual = assign(options)
    shadow, comparisons = [], []
    for i, job in enumerate(requests):
        card = cards[i]
        if not card:
            shadow.append(options[i])
            comparisons.append(None)
            continue
        comparison, rows = router_tier.propose(cfg, options[i], card)
        comparisons.append(comparison)
        shadow.append([dict(row, tier_reserve=True) for row in rows])
    if any(comparisons):
        proposed = assign(shadow)
        for i, comparison in enumerate(comparisons):
            if comparison:
                comparison.update(actual=actual["assignments"][i], choice=proposed["assignments"][i])
        actual["shadow"] = dict(proposed, comparisons=comparisons)
    return actual


def pool_activity(jobs: dict, key: str, now: datetime) -> tuple[str, int]:
    """Hours since last routed job finished and today's starts, never account activity."""
    rows = [j for j in jobs.values() if isinstance(j, dict) and key in j["costs"]]
    today = now.astimezone(qa.IST).date()
    starts = sum(instant(j["started"]).astimezone(qa.IST).date() == today for j in rows)
    if not rows:
        return "-", starts
    if any(j["finished"] is None for j in rows):
        return "0.0", starts
    idle = now - max(instant(j["finished"]) for j in rows)
    return f"{idle.total_seconds()/3600:.1f}", starts


def api_board(now: datetime, held: bool = False) -> str:
    if held:
        return "OpenAI API held by Owner's ruling: no use"
    local = now.astimezone(qa.IST)
    try:
        day = local.date().isoformat()
        used, blocked, last, _ = public_api.usage(day)
        idle = (local - datetime.fromisoformat(last).replace(tzinfo=qa.IST)).total_seconds()/3600 if last else None
        reset = (local + timedelta(days=1)).strftime("%m-%d 00:00")
        action = "wait" if blocked or used >= public_api.daily_cap(day) else "public judge/extract"
        if not public_api.AUTH.is_file():
            action = "credential unavailable"
        return (f"OpenAI API daily tokens used={used} left={max(0, public_api.daily_cap(day)-used)} "
                f"reset={reset} IST idle_h={round(idle, 1) if idle is not None else '-'} {action}")
    except (OSError, ValueError, KeyError, TypeError, public_api.Stop):
        return "OpenAI API daily tokens unknown, check usage ledger"


def board(cfg: Record, now: datetime, state: tuple, jobs: dict | None = None) -> str:
    windows, held, issues, history, samples, _ = state
    uses = {}
    for role in ("review", "test", "implementation", "routine_research", "complex_solo", "planning"):
        if role not in cfg["roles"]:
            continue
        for row in rank(cfg, windows, held, role, now, issues=issues, history=history, samples=samples)["ranked"]:
            for key in row["windows"]:
                uses.setdefault(key, role + " " + row["name"])
    # A hypothetical independent author for display only. Dispatch needs the real author.
    if "review" in cfg["roles"] and "neo_opus55_medium" in cfg["targets"]:
        eligible = rank(cfg, windows, held, "review", now, issues=issues, history=history,
                        samples=samples, size="small", author="gpt")["ranked"]
        for row in eligible:
            for key in row["windows"]:
                if key.startswith("antigravity/3p-"):
                    uses.setdefault(key, "small non-Claude review " + row["name"])
    hp_only = cfg["targets"].get("deepseek", {}).get("costs", {}).keys() == hp_go.KEYS
    lines = ["User2_HP Go" if hp_only else api_board(now, "openai_api" in cfg.get("owner_hold", [])),
             "Subscription    Window         Jobs Idle_h  Used%  Left%  Reset IST    Pace     Unused% Next fit"]
    if hp_only and "deepseek" in issues:
        lines.insert(1, issues["deepseek"][0])
    summary = quota_summary(windows, now)
    for key in sorted({k for spec in cfg["targets"].values() for k in spec["costs"]}):
        provider, name = key.split("/")
        if hp_only and key not in hp_go.KEYS:
            continue
        idle, count = pool_activity(jobs or {}, key, now)
        prefix = f"{provider:<15} {name:<14} {count:4} {idle:>6}"
        row = summary.get(key)
        if not row or not 0 <= row["age_seconds"] < cfg["max_age_seconds"] or instant(row["resets_at"]) <= now:
            lines.append(prefix + "      -      -  unknown                 - refresh")
            continue
        hours = (instant(row["resets_at"])-now).total_seconds()/3600
        left = row["remaining_pct"]
        pace = qa.pace(left, held.get(key, 0), hours, qa.duration(cfg["allocator"], key))
        label = "even" if abs(pace.ahead_pct) < 1 else "ahead" if pace.ahead_pct > 0 else "behind"
        reset = instant(row["resets_at"]).astimezone(qa.IST).strftime("%m-%d %H:%M")
        if row.get("provisional"):
            reset, label = "unstarted", "unused"
        action = uses.get(key, "wait")
        if action == "wait":
            for alias, rule in cfg["allocator"]["blocked_ist"].items():
                if key in cfg["targets"][alias]["costs"] and qa.peak(rule, now):
                    action = f"peak hold, recheck {alias} after interval"
                    break
        lines.append(f"{prefix} {100-left:6.1f} {left:6.1f} {reset:<12} {label:<8} {pace.unused_pct:6.1f} "
                     + action)
    return "\n".join(lines)



def main(argv=None) -> int:
    parser = RouterParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("role", nargs="?", help="policy role, e.g. implementation or review")
    routing = parser.add_mutually_exclusive_group()
    routing.add_argument("--provider")
    routing.add_argument("--auto-provider", action="store_true", help="same model and effort only")
    parser.add_argument("--setup-seconds", type=int, help="preview before preparation, requires --runway-seconds")
    parser.add_argument("--tier", type=int, choices=range(1, 6))
    parser.add_argument("--damage", choices=router_tier.FLOOR)
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--previous")
    parser.add_argument("--goal")
    parser.add_argument("--machine", choices=("PC", "MSI", "HP"), default="PC")
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument("--author", metavar="MODEL_FAMILY",
                        help="family that authored the work under review; its targets are blocked")
    parser.add_argument("--runway-seconds", type=int, default=0, help="required time before every reset")
    ops = parser.add_mutually_exclusive_group()
    parser.add_argument("--size", choices=qa.SIZE)
    ops.add_argument("--plan", type=Path)
    ops.add_argument("--board", action="store_true")
    ops.add_argument("--mode", choices=["claudeAgent"])
    ops.add_argument("--reserve", metavar="JOB")
    ops.add_argument("--finish", metavar="JOB")
    ops.add_argument("--cancel", metavar="JOB")
    ops.add_argument("--status", metavar="JOB", help="inspect a hold without releasing it")
    parser.add_argument("--unverified", action="store_true", help="terminal failure without model evidence")
    args = parser.parse_args(argv)
    started = perf_counter()
    try:
        extra = {k: getattr(args, k) for k in router_tier.FIELDS if getattr(args, k) is not None}
        require(not extra or args.role is not None, "tier options require a role")
        sample_path = LEDGER.with_name("readings.jsonl")
        machine = args.machine
        require(not args.mode or machine != "HP", "Claude mode unavailable on HP")
        hp_sample = hp_go.fetch() if machine == "HP" and not any(
            x is not None for x in (args.reserve, args.finish, args.status, args.cancel)) else None
        if args.board or args.mode or args.plan:
            require(not any((args.role, args.provider, args.model, args.effort, args.auto_provider,
                             args.runway_seconds, args.unverified, args.size, args.author))
                    and args.setup_seconds is None, "unexpected routing options")
            cfg = read(POLICY)
            validate(cfg)
            cfg = machine_policy(cfg, machine)
            with ledger(LEDGER, write=False, create_lock=bool(args.plan)) as jobs:
                now = datetime.now(UTC)
                state = inputs(cfg, CACHE, jobs, now, sample_path, append=False, machine=machine, hp_sample=hp_sample)
                if args.plan:
                    requests = json.loads(args.plan.read_bytes(), object_pairs_hook=unique)
                    result = plan(cfg, requests, now, state, jobs=jobs)
            if args.plan and machine == "HP":
                result.update(hp_go.BINDING)
            if args.mode:
                print(mode(state[0], now, state[3]))
            elif args.board:
                print(board(cfg, now, state, jobs))
            else:
                print(json.dumps(dict(status="preview", **result), allow_nan=False))
            return 0
        require(not args.size or args.role, "size requires role")
        close = args.finish is not None or args.cancel is not None
        require(args.role is not None or (not args.runway_seconds and not args.auto_provider
                                        and args.setup_seconds is None), "routing requires a role")
        require((args.role is None) == (close or args.status is not None), "supply one role or job operation")
        require(not args.unverified or args.finish is not None, "unverified requires finish")
        actual = None
        fields = [args.provider, args.model, args.effort]
        if args.finish is not None and not args.unverified:
            require(identifier(args.provider) and model_identifier(args.model) and option_value(args.effort),
                    "finish needs executed provider, model and effort")
            actual = fields
        elif close or args.status is not None:
            require(all(x is None for x in fields) and args.author is None,
                    "unexpected target when closing")
        if args.reserve is not None:
            require(args.setup_seconds is None, "setup is for intake only")
            result = reserve_and_verify(read(POLICY), CACHE, LEDGER, args.role,
                                        job=args.reserve, machine=machine, provider=args.provider, model=args.model,
                                        effort=args.effort, runway_seconds=args.runway_seconds,
                                        auto_provider=args.auto_provider, size=args.size or "standard",
                                        author=args.author, **extra)
        elif close or args.status is not None:
            with ledger(LEDGER, write=close) as jobs:
                if args.status is not None:
                    result = job_status(jobs, args.status, datetime.now(UTC), machine=machine)
                else:
                    result = settle(jobs, args.finish or args.cancel, datetime.now(UTC),
                                    cancelled=args.cancel is not None, actual=actual, machine=machine)
                    # Finish/cancel may compact the readings file, under this lock.
                    qa.readings(sample_path, {}, datetime.now(UTC), True)
            # Release the ledger before the planner takes board -> ledger locks.
            if args.finish is not None:
                try:
                    if __package__:
                        from . import dispatch
                    else:
                        import dispatch
                    dispatch.notify(ledger=LEDGER)
                except Exception:
                    print("Shadow planner unavailable", file=sys.stderr)
        else:
            with ledger(LEDGER, write=False, create_lock=bool(extra)) as jobs:
                result = route(read(POLICY), CACHE, jobs, datetime.now(UTC), args.role,
                               reserve=None, machine=machine, hp_sample=hp_sample, provider=args.provider, model=args.model,
                               effort=args.effort, runway_seconds=args.runway_seconds,
                               setup_seconds=args.setup_seconds, auto_provider=args.auto_provider,
                               size=args.size or "standard", sample_path=sample_path,
                               author=args.author, write_readings=False, **extra)
        result["elapsed_ms"] = round((perf_counter() - started) * 1000, 2)
        print(json.dumps(result, allow_nan=False))
        return {"unavailable": 2, "mismatch": 3, "unverified": 3}.get(result["status"], 0)
    except (OSError, TypeError, ValueError, KeyError, AttributeError, OverflowError) as exc:
        # Never pass through raw cache contents, filesystem errors or private keys.
        print(json.dumps({"status": "error", "target": None,
                          "reason": str(exc) if isinstance(exc, RouterError) else "invalid input or ledger unavailable"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
