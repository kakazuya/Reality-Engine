"""PC advisory planner and completion check. No live delivery exists."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from . import receipt_check as rc
    from . import role_router as rr
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import receipt_check as rc
    import role_router as rr

DEFAULT_ROOT = Path("D:/RealityEngine/controller/command")
ROOT = DEFAULT_ROOT
SHADOW_DIRNAME = "shadow"
SETTLE_TIMEOUT = 120
SETTLE_MAX_STATUS = "needs_review"
MACHINES = frozenset({"PC", "MSI", "HP"})
NOT_STARTED = frozenset({
    "ready", "waiting", "cancelled", "canceled", "cancel", "pending", "blocked", "queued",
    "never-ran", "never_ran", "never ran", "never-run", "never_run", "never run",
    "not_started", "not started", "unstarted",
})
FIELDS = (
    "role",
    "tier",
    "damage",
    "attempt",
    "previous",
    "author",
    "size",
    "runway_seconds",
    "allowed_models",
    "allowed_roles",
    "deadline",
)


def key(card):
    if not rr.identifier(card["id"]) or any(
        type(card[f]) is not int or card[f] < 1 for f in ("attempt", "revision")
    ):
        raise ValueError("invalid decision key")
    return f"{card['id']}:{card['attempt']}:{card['revision']}"


def _base_paths(root=None, ledger=None):
    if ledger is not None:
        ledger = Path(ledger)
    elif root is not None and Path(root) != DEFAULT_ROOT:
        ledger = Path(root) / "jobs.json"
    else:
        ledger = rr.LEDGER
    if root is None:
        root = ROOT
        if root == DEFAULT_ROOT:
            # A redirected ledger must never wake the production board.
            parent = ledger.parent
            root = (parent.parent if parent.name == "role_router" else parent) / "command"
    return Path(root), Path(ledger)


def _copy_input(source, target, *, replace):
    source, target = Path(source), Path(target)
    try:
        if not source.is_file() or (not replace and target.exists()):
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    except OSError:
        pass


def _refresh_goal_book(shadow_path, live_path):
    """Merge live goals over shadow-only goals; live wins. Never writes live."""
    shadow_goals = {}
    if shadow_path.is_file():
        try:
            shadow_goals = rr.load_goal_book(shadow_path)
        except (OSError, ValueError, TypeError, KeyError):
            shadow_goals = {}
    if not live_path.is_file():
        return
    try:
        live_goals = rr.load_goal_book(live_path)
    except (OSError, ValueError, TypeError, KeyError):
        # Live wins even when damaged; the planner then refuses safely.
        _copy_input(live_path, shadow_path, replace=True)
        return
    merged = dict(shadow_goals)
    merged.update(live_goals)
    if merged:
        try:
            rr.save(shadow_path, merged)
        except OSError:
            pass


def _seed_shadow(base_root, base_ledger, shadow_root):
    """Refresh base inputs into the dispatcher's own shadow folder; never write base."""
    shadow_root.mkdir(parents=True, exist_ok=True)
    _copy_input(base_root / "cards.json", shadow_root / "cards.json", replace=True)
    _copy_input(base_root / "board.json", shadow_root / "board.json", replace=True)
    _copy_input(
        base_ledger.with_name("readings.jsonl"),
        shadow_root / "readings.jsonl",
        replace=True,
    )
    _copy_input(base_ledger, shadow_root / "jobs.json", replace=True)
    _refresh_goal_book(
        shadow_root / "jobs.goals.json", base_ledger.with_suffix(".goals.json")
    )
    for source, name in (
        (base_root / "dispatch_shadow.json", "dispatch_shadow.json"),
        (base_ledger.with_suffix(".freezes.json"), "jobs.freezes.json"),
    ):
        _copy_input(source, shadow_root / name, replace=False)
    return shadow_root, shadow_root / "jobs.json"


def paths(root=None, ledger=None, *, live_state=False, create_shadow=True):
    """Default writes go only to <root>/shadow; --live-state opts into base paths."""
    base_root, base_ledger = _base_paths(root, ledger)
    if live_state:
        return base_root, base_ledger
    shadow_root = base_root / SHADOW_DIRNAME
    if create_shadow or shadow_root.exists():
        return _seed_shadow(base_root, base_ledger, shadow_root)
    return shadow_root, shadow_root / "jobs.json"


def observe(entry, jobs, cfg, now):
    job = entry["ledger_job"]
    if job not in jobs:
        return
    status = rr.job_status(jobs, job, now)["status"]
    entry["observed"] = status
    if isinstance(jobs[job], dict):
        alias = jobs[job].get("before", {}).get("alias")
        if alias in cfg["targets"]:
            entry["actual"] = alias


def _ledger_goal(job):
    if not isinstance(job, dict):
        return None
    shadow = job.get("before", {}).get("shadow")
    if not isinstance(shadow, dict):
        return None
    card = shadow.get("card")
    if isinstance(card, dict) and card.get("goal") is not None:
        try:
            return rr.normalized_goal(card["goal"])
        except (TypeError, ValueError):
            return None
    return None


def refusal(card, board, done, now, pc_online):
    machine = card.get("machine")
    if not isinstance(machine, str) or machine not in MACHINES:
        return "invalid_machine"
    if machine == "HP":
        return "HP meter unknown"
    if card.get("role") == "review":
        if not isinstance(card.get("owner"), str) or not card["owner"].strip():
            return "missing_owner"
        if not card.get("deadline"):
            return "missing_deadline"
    if card.get("not_before") is not None and now < rr.instant(card["not_before"]):
        return "not_before"
    if not pc_online:
        return "pc_offline"
    if board.get(card.get("area"), {}).get("status") != "open":
        return "area_not_open"
    if card.get("privacy") not in ("public", "project"):
        return "privacy"
    if card.get("role") == "review" and not card.get("author"):
        return "missing_author"
    if card.get("start_unknown"):
        return "reconcile_start"
    if (
        not isinstance(card.get("depends_on"), list)
        or not set(card["depends_on"]) <= done
    ):
        return "dependency"
    if rr.instant(card["deadline"]).timestamp() <= now.timestamp() + card.get(
        "runway_seconds", 0
    ):
        return "deadline"
    return None


def why(cfg, request, state, now):
    w, held, issues, history, samples, _ = state
    ranked = rr.rank(
        cfg,
        w,
        held,
        request["role"],
        now,
        issues=issues,
        history=history,
        samples=samples,
        author=request.get("author"),
        size=request.get("size", "standard"),
        runway_seconds=request.get("runway_seconds", 0),
    )
    allowed = request.get("allowed_models")
    reasons = {
        reason.split(":")[-1]
        for row in ranked["blocked"]
        if allowed is None
        or row["name"] in allowed
        or cfg["targets"][row["name"]]["target"]["model"] in allowed
        for reason in row["reasons"]
    }
    return ",".join(sorted(reasons)) or "restricted_or_no_capacity"


def evaluate(cards, board, jobs, entries, now, pc_online, cfg, ledger, card_goals):
    for entry in entries.values():
        observe(entry, jobs, cfg, now)
    done = {c["id"] for c in cards if c.get("status") == "accepted"}
    batch, pending = [], []
    unresolved = {
        k.split(":")[0]
        for k, e in entries.items()
        if e["observed"] in {"open_held", "reconcile_held", "finished_without_match"}
    }
    completed = {
        (k.split(":")[0], int(k.split(":")[1]))
        for k, e in entries.items()
        if e["observed"] == "finished"
    }
    # Old logs have no card_goals map; seed it from their entries.
    for k, entry in entries.items():
        parent = entry.get("parent")
        if parent is None:
            continue
        try:
            goal = rr.normalized_goal(parent)
        except (TypeError, ValueError):
            continue
        cid = k.split(":")[0].lower()
        if cid in card_goals and card_goals[cid] != goal:
            raise ValueError("conflicting card goal")
        card_goals.setdefault(cid, goal)
    refusals = {}
    with rr.goal_book(jobs) as frozen:
        conflict_keys = set()
        for k, entry in entries.items():
            if all(f in entry for f in ("parent", "tier", "damage")):
                try:
                    rr.remember(frozen, entry["parent"], entry["tier"], entry["damage"])
                except (TypeError, ValueError):
                    conflict_keys.add(k)
        for card in cards:
            try:
                k = key(card)
            except (KeyError, TypeError, ValueError):
                continue
            try:
                goal = rr.normalized_goal(card.get("parent", card["id"]))
            except (TypeError, ValueError):
                refusals[k] = "invalid_card"
                continue
            cid = card["id"].lower()
            bound = card_goals.get(cid)
            if bound is not None and bound != goal:
                refusals[k] = "goal_changed"
                continue
            card_goals[cid] = goal
            if k in conflict_keys:
                refusals[k] = "goal_changed"
                continue
            try:
                rr.remember(frozen, goal, card.get("tier"), card.get("damage"))
            except (TypeError, ValueError) as exc:
                refusals[k] = "goal_changed" if str(exc) == "goal changed" else "invalid_card"
        linked = {}
        for k, entry in entries.items():
            job = entry.get("ledger_job")
            if rr.identifier(job):
                linked.setdefault(job, k.split(":")[0])
        for card in sorted(cards, key=lambda c: (-c.get("priority", 0), key(c))):
            k = key(card)
            if k in refusals:
                if card.get("status") != "ready":
                    continue
                if k in entries:
                    entry = entries[k]
                    observe(entry, jobs, cfg, now)
                    entry["reason"] = refusals[k]
                    if refusals[k] == "goal_changed":
                        entry["choice"] = None
                    continue
                job = card.get("ledger_job", card["id"])
                if not rr.identifier(job):
                    continue
                entry = {
                    "ledger_job": job,
                    "at": now.isoformat(),
                    "actual": None,
                    "observed": None,
                    "choice": None,
                    "reason": refusals[k],
                }
                bound = card_goals.get(card["id"].lower())
                pair = frozen.get(bound) if bound is not None else None
                if bound is not None and pair:
                    entry["parent"], entry["tier"], entry["damage"] = bound, pair[0], pair[1]
                entries[k] = entry
                observe(entry, jobs, cfg, now)
                continue
            if entries.get(k, {}).get("choice") is not None or card.get("status") != "ready":
                continue
            job = card.get("ledger_job", card["id"])
            if not rr.identifier(job) or linked.setdefault(job, card["id"]) != card["id"]:
                raise ValueError("invalid ledger link")
            entry = {
                "ledger_job": job,
                "at": now.isoformat(),
                "actual": None,
                "observed": None,
                "choice": None,
                "reason": "invalid_card",
            }
            entries[k] = entry
            observe(entry, jobs, cfg, now)
            goal = card_goals.get(card["id"].lower(), rr.normalized_goal(card.get("parent", card["id"])))
            entry.update(parent=goal, tier=card["tier"], damage=card["damage"])
            recorded = _ledger_goal(jobs[job]) if job in jobs else None
            if recorded is not None and recorded != goal:
                entry["reason"] = "goal_changed"
                continue
            if entry["observed"]:
                entry["reason"] = entry["observed"]
                continue
            try:
                if card["id"] in unresolved or (
                    card["attempt"] > 1
                    and (card["id"], card["attempt"] - 1) not in completed
                ):
                    entry["reason"] = "reconcile_start"
                    continue
                reason = refusal(card, board, done, now, pc_online)
                if reason:
                    entry["reason"] = reason
                    continue
                req = {f: card[f] for f in FIELDS if f in card}
                req["goal"] = goal
                if not rr.identifier(req["goal"]) or req["role"] not in cfg["roles"]:
                    continue
                rr.router_tier.card(
                    cfg,
                    req["tier"],
                    req["damage"],
                    req["attempt"],
                    req.get("previous"),
                    req["goal"],
                )
                rr.author_families(req.get("author"), cfg)
                if req.get("size", "standard") not in rr.qa.SIZE:
                    continue
                seconds = req.get("runway_seconds", 0)
                if type(seconds) is not int or not 0 <= seconds <= 31536000:
                    continue
                for field, check in [
                    ("allowed_models", rr.model_identifier),
                    ("allowed_roles", cfg["roles"].__contains__),
                ]:
                    if field in req and (
                        not isinstance(req[field], list) or not all(map(check, req[field]))
                    ):
                        raise ValueError("invalid constraints")
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
                continue
            batch.append(req)
            pending.append(entry)
    if not batch:
        return
    state = rr.inputs(
        cfg, rr.CACHE, jobs, now, ledger.with_name("readings.jsonl"), append=False
    )
    result = rr.plan(cfg, batch, now, state, jobs=jobs)
    for entry, req, detail in zip(
        pending, batch, result["shadow"]["comparisons"], strict=True
    ):
        reason = detail["reason"]
        if reason == "unavailable":
            reason = why(cfg, req, state, now)
        if detail["choice"] is None and reason in ("too few", "points × scarcity"):
            reason = "batch_capacity_or_family"
        entry.update(
            choice=detail["choice"],
            reason=reason,
            baseline=detail["actual"],
            evidence=detail["evidence"],
        )


def run(root=None, ledger=None, now=None, *, pc_online=True, live_state=False):
    root, ledger = paths(root, ledger, live_state=live_state)
    cards_path = root / "cards.json"
    if not cards_path.exists():
        return 0
    if not (root / "board.json").is_file() or not ledger.is_file():
        raise ValueError("missing authoritative snapshot")
    path = root / "dispatch_shadow.json"
    cfg = rr.read(rr.POLICY)
    rr.validate(cfg)
    with rr.ledger(root / "board.json", write=False) as board:
        payload = rr.read(cards_path)
        cards = payload["cards"]
        if (
            payload["version"] != 1
            or not isinstance(cards, list)
            or len(cards) > 500
            or any(type(c.get("priority", 0)) is not int for c in cards)
            or len({key(c) for c in cards}) != len(cards)
            or len({c["id"] for c in cards}) != len(cards)
        ):
            raise ValueError("invalid active cards")
        doc = rr.read(path) if path.exists() else {"version": 1, "entries": {}}
        if doc["version"] != 1 or not isinstance(doc["entries"], dict):
            raise ValueError("invalid shadow log")
        entries = doc["entries"]
        card_goals = doc.get("card_goals")
        if card_goals is None:
            card_goals = {}
        if not isinstance(card_goals, dict):
            raise ValueError("invalid shadow log")
        normalized = {}
        for cid, goal in card_goals.items():
            if not rr.identifier(cid):
                raise ValueError("invalid shadow log")
            key_id = cid.lower()
            goal = rr.normalized_goal(goal)
            if key_id in normalized and normalized[key_id] != goal:
                raise ValueError("conflicting card goal")
            normalized[key_id] = goal
        doc["card_goals"] = card_goals = normalized
        before = json.dumps(doc)
        now = now or datetime.now(UTC)
        overdue = []
        for card in cards:
            if card.get("role") != "review" or card.get("status") in {"accepted", "cancelled"}:
                continue
            try:
                if rr.instant(card.get("deadline")) <= now:
                    overdue.append({f: card.get(f) for f in ("id", "tier", "owner", "deadline")})
            except (ValueError, OverflowError):
                continue
        doc["overdue_reviews"] = sorted(overdue, key=lambda r: -r["tier"] if type(r["tier"]) is int else 0)
        with rr.ledger(ledger, write=False) as jobs:
            doc["no_tier"] = sum(
                isinstance(j, dict)
                and j.get("finished") is None
                and not j.get("before", {}).get("shadow", {}).get("card", {}).get("tier")
                for j in jobs.values()
            )
            evaluate(
                cards,
                board,
                jobs,
                entries,
                now,
                pc_online,
                cfg,
                ledger,
                card_goals,
            )
        if json.dumps(doc) != before:
            rr.save(path, doc)
        return len(entries)


def notify(*, pc_online=True, ledger=None, root=None, live_state=False):
    try:
        return run(root, ledger, pc_online=pc_online, live_state=live_state)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, ArithmeticError):
        # A planner fault must not turn a completed reservation into a failed close.
        print(
            "Shadow planner unavailable. Check board, cards, meters and comparison log.",
            file=sys.stderr,
        )
        return None


def _card_goal(card):
    if not isinstance(card, dict):
        return None
    try:
        return rr.normalized_goal(card.get("parent", card.get("id")))
    except (TypeError, ValueError):
        return None


def _entry_goal(entry):
    if not isinstance(entry, dict):
        return None
    try:
        return rr.normalized_goal(entry.get("parent"))
    except (TypeError, ValueError):
        return None


def _load_goal_book_lenient(path):
    """Read a valid goal book, salvaging entries from a damaged one."""
    path = Path(path)
    if not path.exists():
        return {}, False
    try:
        raw = rr.read(path)
    except (OSError, ValueError, TypeError):
        return {}, True
    if not isinstance(raw, dict):
        return {}, True
    frozen, damaged = {}, False
    for key, pair in raw.items():
        try:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("invalid goal book")
            rr.remember(frozen, key, pair[0], pair[1])
        except (TypeError, ValueError, KeyError):
            damaged = True
    return frozen, damaged


def _evidence_grades(jobs, entries, cards):
    for job in jobs.values():
        if isinstance(job, dict):
            shadow = job.get("before", {}).get("shadow")
            card = shadow.get("card") if isinstance(shadow, dict) else None
            if isinstance(card, dict):
                goal = _card_goal(card)
                if goal is not None:
                    yield goal, card.get("tier"), card.get("damage")
    for entry in entries.values():
        goal = _entry_goal(entry)
        if goal is not None:
            yield goal, entry.get("tier"), entry.get("damage")
    for card in cards or []:
        goal = _card_goal(card)
        if goal is not None:
            yield goal, card.get("tier"), card.get("damage")


def _known_goals(frozen, jobs, entries, cards):
    known = set(frozen)
    for goal, _, _ in _evidence_grades(jobs, entries, cards):
        known.add(goal)
    return known


def correct_goal(goal, tier, damage, reason, *, root=None, ledger=None, now=None,
                 live_state=False):
    """Audited correction of one goal grade across goal book, ledger, log and cards.

    Unknown goals are refused. The audit record is saved before the goal book;
    a damaged goal book is rebuilt from ledger, log and card evidence. Without
    --live-state writes stay in the dispatcher's own shadow folder.
    """
    goal = rr.normalized_goal(goal)
    if type(tier) is not int or not 1 <= tier <= 5 or damage not in rr.router_tier.FLOOR:
        raise ValueError("invalid grade")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason required")
    root, ledger = paths(root, ledger, live_state=live_state)
    now = now or datetime.now(UTC)
    with rr.ledger(root / "board.json", write=False):
        with rr.ledger(ledger, write=True) as jobs:
            goal_path = getattr(jobs, "goal_path", ledger.with_suffix(".goals.json"))
            shadow_path = root / "dispatch_shadow.json"
            doc = rr.read(shadow_path) if shadow_path.exists() else {"version": 1, "entries": {}}
            if doc.get("version") != 1 or not isinstance(doc.get("entries"), dict):
                raise ValueError("invalid shadow log")
            entries = doc["entries"]
            cards_path = root / "cards.json"
            cards_payload = None
            cards = []
            if cards_path.exists():
                cards_payload = rr.read(cards_path)
                if (
                    cards_payload.get("version") != 1
                    or not isinstance(cards_payload.get("cards"), list)
                ):
                    raise ValueError("invalid active cards")
                cards = cards_payload["cards"]
            frozen, damaged = _load_goal_book_lenient(goal_path)
            if damaged:
                for g, t, d in _evidence_grades(jobs, entries, cards):
                    if g in frozen:
                        continue
                    try:
                        rr.remember(frozen, g, t, d)
                    except (TypeError, ValueError, KeyError):
                        pass
            if goal not in _known_goals(frozen, jobs, entries, cards):
                raise ValueError("unknown goal")
            if goal not in frozen:
                for g, t, d in _evidence_grades(jobs, entries, cards):
                    if g == goal:
                        try:
                            rr.remember(frozen, g, t, d)
                        except (TypeError, ValueError, KeyError):
                            pass
                        if goal in frozen:
                            break
            previous = frozen.get(goal)
            jobs_changed = 0
            for job in jobs.values():
                if not isinstance(job, dict):
                    continue
                shadow = job.get("before", {}).get("shadow")
                if not isinstance(shadow, dict):
                    continue
                card = shadow.get("card")
                if not isinstance(card, dict) or card.get("goal") is None:
                    continue
                try:
                    jgoal = rr.normalized_goal(card["goal"])
                except (TypeError, ValueError):
                    continue
                if jgoal != goal:
                    continue
                if card.get("tier") != tier or card.get("damage") != damage or card.get("goal") != goal:
                    jobs_changed += 1
                card["goal"], card["tier"], card["damage"] = goal, tier, damage
                if "floor" in shadow:
                    shadow["floor"] = rr.router_tier.FLOOR[damage]
            entries_changed = 0
            for entry in entries.values():
                if not isinstance(entry, dict):
                    continue
                try:
                    parent = rr.normalized_goal(entry.get("parent"))
                except (TypeError, ValueError):
                    continue
                if parent != goal:
                    continue
                changed = (
                    entry.get("tier") != tier
                    or entry.get("damage") != damage
                    or entry.get("parent") != goal
                    or entry.get("choice") is not None
                    or entry.get("reason") == "goal_changed"
                )
                entry["parent"], entry["tier"], entry["damage"] = goal, tier, damage
                if entry.get("choice") is not None or entry.get("reason") == "goal_changed":
                    entry["choice"] = None
                    entry["reason"] = "grade_corrected"
                    entry.pop("baseline", None)
                    entry.pop("evidence", None)
                entries_changed += 1 if changed else 0
            cards_changed = 0
            for card in cards:
                if not isinstance(card, dict) or not rr.identifier(card.get("id")):
                    continue
                if _card_goal(card) == goal and (
                    card.get("tier") != tier or card.get("damage") != damage
                ):
                    card["tier"], card["damage"] = tier, damage
                    cards_changed += 1
            freeze_path = freeze_book_path(ledger)
            freezes_payload = None
            freezes_changed = 0
            if freeze_path.exists():
                try:
                    old_book = rr.read(freeze_path)
                except (OSError, ValueError, TypeError):
                    old_book = None
                if (
                    isinstance(old_book, dict)
                    and old_book.get("version") == 1
                    and isinstance(old_book.get("freezes"), dict)
                ):
                    for record in old_book["freezes"].values():
                        if not isinstance(record, dict):
                            continue
                        old_body = {k: v for k, v in record.items() if k != "hash"}
                        if record.get("hash") != _digest(old_body):
                            continue
                        view = record.get("card_view")
                        try:
                            rgoal = rr.normalized_goal(
                                view.get("goal") if isinstance(view, dict) else record.get("goal")
                            )
                        except (TypeError, ValueError):
                            continue
                        if rgoal != goal:
                            continue
                        if isinstance(view, dict):
                            view["tier"], view["damage"] = tier, damage
                        record["goal"], record["tier"], record["damage"] = goal, tier, damage
                        record.pop("hash", None)
                        record["hash"] = _digest(record)
                        freezes_changed += 1
                    if freezes_changed:
                        freezes_payload = old_book
            frozen[goal] = [tier, damage]
            corrections = doc.setdefault("corrections", [])
            if not isinstance(corrections, list):
                raise ValueError("invalid shadow log")
            record = {
                "at": now.isoformat(),
                "goal": goal,
                "previous": previous,
                "tier": tier,
                "damage": damage,
                "reason": reason.strip(),
                "entries_changed": entries_changed,
                "jobs_changed": jobs_changed,
                "cards_changed": cards_changed,
                "freezes_changed": freezes_changed,
                "repaired": damaged,
            }
            corrections.append(record)
            # The audit record is durable before any grade is replaced.
            rr.save(shadow_path, doc)
            rr.save(goal_path, frozen)
            if cards_changed:
                rr.save(cards_path, cards_payload)
            if freezes_payload is not None:
                rr.save(freeze_path, freezes_payload)
            return record


def _pick(mapping, names):
    if not isinstance(mapping, dict):
        return None
    for name in names:
        if mapping.get(name) is not None:
            return mapping[name]
    return None


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _file_digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def freeze_book_path(ledger):
    return Path(ledger).with_suffix(".freezes.json")


def _read_freeze_book(path):
    path = Path(path)
    if not path.exists():
        return {}
    raw = rr.read(path)
    if (
        not isinstance(raw, dict)
        or raw.get("version") != 1
        or not isinstance(raw.get("freezes"), dict)
    ):
        raise ValueError("invalid freeze book")
    return raw["freezes"]


def _save_freeze_book(path, freezes):
    rr.save(Path(path), {"version": 1, "freezes": freezes})


def _git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")
    return env


def _git(repo, *args, check=True):
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_git_env(),
        timeout=30,
    )
    if check and proc.returncode != 0:
        raise ValueError("git command failed")
    return proc


def _repo_toplevel(repo):
    if not isinstance(repo, (str, os.PathLike)) or not str(repo).strip():
        return None
    path = Path(repo)
    if not path.is_absolute() or not path.is_dir():
        return None
    try:
        proc = _git(path, "rev-parse", "--show-toplevel", check=False)
        if proc.returncode != 0:
            return None
        top = Path(proc.stdout.strip()).resolve()
        if not top.is_dir():
            return None
        if not os.path.samefile(path.resolve(), top):
            return None
        return top
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _head_commit(repo):
    try:
        proc = _git(repo, "rev-parse", "--verify", "HEAD", check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    sha = proc.stdout.strip()
    if proc.returncode == 0 and re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        return sha.lower()
    return None


def _accept_command(card):
    for name in ("accept_command", "accept", "accept_cmd"):
        if card.get(name) is not None:
            return card.get(name)
    return None


def _normalize_runner(value):
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("runner missing")
        if text.lower() in ("pytest", "py.test"):
            return "pytest"
        return text
    if isinstance(value, (list, tuple)):
        if not value or not all(isinstance(part, str) and part.strip() for part in value):
            raise ValueError("invalid runner")
        return list(value)
    raise ValueError("invalid runner")


def _normalize_tests(value, repo, validate_files):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("accept test files missing")
    out = []
    for raw in value:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("invalid accept test file")
        clean = raw.strip().replace("\\", "/")
        if clean.startswith("/") or re.match(r"^[A-Za-z]:", clean):
            raise ValueError("accept test file must be relative")
        parts = [part for part in clean.split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts) or parts[0].startswith("-"):
            raise ValueError("invalid accept test file")
        rel = "/".join(parts)
        if rel in out:
            raise ValueError("duplicate accept test file")
        if validate_files:
            if repo is None:
                raise ValueError("repository invalid")
            target = repo.joinpath(*parts)
            try:
                resolved = target.resolve()
                inside = resolved.is_relative_to(repo.resolve())
            except OSError:
                raise ValueError("accept test file missing") from None
            if not inside or not resolved.is_file():
                raise ValueError("accept test file missing")
        out.append(rel)
    return out


def _runner_for_card(card, tests_raw):
    runner_raw = _pick(card, ("runner", "accept_runner"))
    command_raw = _accept_command(card)
    if runner_raw is not None and command_raw is not None:
        runner = _normalize_runner(runner_raw)
        command = _normalize_runner(command_raw)
        return command if command != runner else runner
    if runner_raw is not None:
        return _normalize_runner(runner_raw)
    if command_raw is not None:
        return _normalize_runner(command_raw)
    if tests_raw is not None:
        return "pytest"
    raise ValueError("runner missing")


def _extract_card(card, *, validate_files):
    if not isinstance(card, dict):
        raise ValueError("invalid card")
    cid = card.get("id")
    if not rr.identifier(cid):
        raise ValueError("invalid card id")
    cid = cid.lower()
    tier, damage = card.get("tier"), card.get("damage")
    if type(tier) is not int or not 1 <= tier <= 5 or damage not in rr.router_tier.FLOOR:
        raise ValueError("invalid grade")
    try:
        goal = rr.normalized_goal(card.get("parent", cid))
    except (TypeError, ValueError):
        raise ValueError("invalid goal") from None
    ledger_job = card.get("ledger_job", cid)
    if not rr.identifier(ledger_job):
        raise ValueError("invalid ledger job")
    repo_raw = _pick(card, ("repository", "repo", "worktree"))
    if not isinstance(repo_raw, (str, os.PathLike)) or not str(repo_raw).strip():
        raise ValueError("repository missing")
    repo = Path(repo_raw)
    if not repo.is_absolute():
        raise ValueError("repository must be absolute")
    top = _repo_toplevel(repo)
    if top is None:
        raise ValueError("repository invalid")
    tests_raw = _pick(card, ("accept_test_files", "test_files"))
    runner = _runner_for_card(card, tests_raw)
    allowed = card.get("allowed_skips", 0)
    if allowed is None:
        allowed = 0
    if type(allowed) is not int or allowed < 0:
        raise ValueError("invalid allowed skips")
    timeout_raw = _pick(card, ("accept_timeout_seconds", "timeout_seconds"))
    timeout = SETTLE_TIMEOUT if timeout_raw is None else timeout_raw
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or not 0 < timeout <= 3600
    ):
        raise ValueError("invalid timeout")
    if runner == "pytest":
        if tests_raw is None:
            raise ValueError("accept test files missing")
        tests = _normalize_tests(tests_raw, top, validate_files)
    else:
        tests = (
            _normalize_tests(tests_raw, top, validate_files)
            if tests_raw is not None
            else []
        )
    hashes = (
        {rel: _file_digest(top.joinpath(*rel.split("/"))) for rel in tests}
        if validate_files
        else {}
    )
    view = {
        "id": cid,
        "tier": tier,
        "damage": damage,
        "goal": goal,
        "ledger_job": ledger_job,
        "attempt": card.get("attempt"),
        "revision": card.get("revision"),
        "repository": str(top),
        "accept_test_files": tests,
        "runner": runner,
        "allowed_skips": allowed,
        "timeout_seconds": timeout,
    }
    return view, top, tests, hashes, runner, allowed, timeout


def _freeze_record(card_id, card, now):
    card_id = rr.normalized_goal(card_id)
    status = card.get("status")
    if isinstance(status, str) and status.strip().lower() in {"cancelled", "canceled"}:
        raise ValueError("card cancelled")
    if card.get("start_unknown"):
        raise ValueError("card start unknown")
    view, top, tests, hashes, runner, allowed, timeout = _extract_card(
        card, validate_files=True
    )
    base_commit = _head_commit(top)
    if not isinstance(base_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", base_commit):
        raise ValueError("base commit missing")
    body = {
        "card": card_id,
        "goal": view["goal"],
        "tier": view["tier"],
        "damage": view["damage"],
        "repository": view["repository"],
        "base_commit": base_commit,
        "accept_test_files": view["accept_test_files"],
        "test_hashes": hashes,
        "runner": runner,
        "allowed_skips": allowed,
        "timeout_seconds": timeout,
        "card_view": view,
        "frozen_at": now.isoformat(),
    }
    body["hash"] = _digest(body)
    return body


def _find_card(root, card_id):
    cards_path = Path(root) / "cards.json"
    if not cards_path.is_file():
        return None, "cards file not found"
    try:
        payload = rr.read(cards_path)
    except (OSError, ValueError, TypeError):
        return None, "invalid cards file"
    cards = payload.get("cards") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("version") != 1 or not isinstance(cards, list):
        return None, "invalid cards file"
    if not rr.identifier(card_id):
        return None, "card not found"
    wanted = card_id.lower()
    matches = [
        card for card in cards
        if isinstance(card, dict)
        and isinstance(card.get("id"), str)
        and rr.identifier(card["id"])
        and card["id"].lower() == wanted
    ]
    if len(matches) != 1:
        return None, "card not found"
    return matches[0], None


def freeze_card(card_id, *, root=None, ledger=None, now=None, live_state=False):
    """Freeze a card before start; default writes stay in the shadow folder."""
    if not rr.identifier(card_id):
        raise ValueError("card not found")
    card_key = card_id.lower()
    root, ledger = paths(root, ledger, live_state=live_state)
    now = now or datetime.now(UTC)
    with rr.ledger(root / "board.json", write=False):
        with rr.ledger(ledger, write=True) as jobs:
            card, error = _find_card(root, card_id)
            if error:
                raise ValueError(error)
            record = _freeze_record(card_key, card, now)
            path = freeze_book_path(ledger)
            try:
                freezes = _read_freeze_book(path)
            except (OSError, ValueError, TypeError):
                raise ValueError("freeze record damaged") from None
            existing = freezes.get(card_key)
            if existing is not None:
                if not isinstance(existing, dict):
                    raise ValueError("freeze record damaged")
                prior = {k: v for k, v in existing.items() if k not in ("hash", "frozen_at")}
                current = {k: v for k, v in record.items() if k not in ("hash", "frozen_at")}
                if prior == current and existing.get("hash") == _digest(
                    {k: v for k, v in existing.items() if k != "hash"}
                ):
                    return existing
                raise ValueError("card already frozen differently")
            goal_path = getattr(jobs, "goal_path", ledger.with_suffix(".goals.json"))
            with rr.goal_book(jobs) as frozen_goals:
                pair = frozen_goals.get(record["goal"])
                if pair is not None and pair != [record["tier"], record["damage"]]:
                    raise ValueError("goal changed")
                rr.remember(frozen_goals, record["goal"], record["tier"], record["damage"])
            freezes[card_key] = record
            _save_freeze_book(path, freezes)
            return record


def _receipt_fields(card):
    receipt = card.get("receipt")
    nested = receipt if isinstance(receipt, dict) else {}

    def pick(names):
        value = _pick(nested, names)
        return _pick(card, names) if value is None else value

    return (
        pick(("repo", "repository", "worktree")),
        pick(("commit", "full_commit")),
        pick(("path", "file")),
        pick(("sha256", "hash", "digest")),
    )


def _receipt_repo_matches(frozen_repo, value):
    if value is None:
        return True
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        return False
    path = Path(value)
    if not path.is_absolute():
        return False
    top = _repo_toplevel(path)
    if top is None:
        return False
    try:
        return os.path.samefile(top, Path(frozen_repo))
    except OSError:
        return top.resolve() == Path(frozen_repo).resolve()


def verify_receipt(card, repository=None):
    """Compatibility helper: verify a commit or file receipt without raising."""
    repo_value, commit, path_value, digest = _receipt_fields(card)
    if commit is not None:
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
            return False, "receipt commit invalid", None
        if repository is not None:
            if not _receipt_repo_matches(repository, repo_value):
                return False, "receipt repository differs or invalid", None
            target = Path(repository)
        elif isinstance(repo_value, (str, os.PathLike)) and str(repo_value).strip():
            target = Path(repo_value)
        else:
            return False, "receipt commit missing repository", None
        try:
            verified = rc.commit_exists(target, commit)
        except (OSError, ValueError, subprocess.SubprocessError):
            verified = False
        if not verified:
            return False, "receipt commit not found", None
        return True, "commit receipt verified", target
    if path_value is not None or digest is not None:
        if (
            not isinstance(path_value, (str, os.PathLike))
            or not str(path_value).strip()
            or not isinstance(digest, str)
        ):
            return False, "receipt file missing path or sha256", None
        try:
            verified = rc.file_matches(path_value, digest)
        except (OSError, ValueError, subprocess.SubprocessError):
            verified = False
        if not verified:
            return False, "receipt file missing or hash mismatch", None
        return True, "file receipt verified", Path(path_value).parent
    return False, "receipt missing", None


class _WindowsJob:
    """Kill-on-timeout job object: every child and grandchild inherits it."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.wintypes = wintypes
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        self.kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel32.AssignProcessToJobObject.argtypes = [
            wintypes.HANDLE, wintypes.HANDLE,
        ]
        self.kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        self.kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.kernel32.TerminateJobObject.restype = wintypes.BOOL
        self.kernel32.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.LPDWORD,
        ]
        self.kernel32.QueryInformationJobObject.restype = wintypes.BOOL
        self.kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel32.CloseHandle.restype = wintypes.BOOL
        handle = self.kernel32.CreateJobObjectW(None, None)
        self.handle = handle if handle else None

    def assign(self, proc):
        if not self.handle:
            return False
        try:
            handle = int(proc._handle)
        except (AttributeError, TypeError, ValueError):
            return False
        return bool(self.kernel32.AssignProcessToJobObject(self.handle, handle))

    def terminate(self):
        if not self.handle:
            return
        self.kernel32.TerminateJobObject(self.handle, 1)

        class Accounting(self.ctypes.Structure):
            _fields_ = [
                ("TotalUserTime", self.ctypes.c_int64),
                ("TotalKernelTime", self.ctypes.c_int64),
                ("ThisPeriodTotalUserTime", self.ctypes.c_int64),
                ("ThisPeriodTotalKernelTime", self.ctypes.c_int64),
                ("TotalPageFaultCount", self.wintypes.DWORD),
                ("TotalProcesses", self.wintypes.DWORD),
                ("ActiveProcesses", self.wintypes.DWORD),
                ("TotalTerminatedProcesses", self.wintypes.DWORD),
            ]

        deadline = time.monotonic() + 6
        info = Accounting()
        while time.monotonic() < deadline:
            if self.kernel32.QueryInformationJobObject(
                self.handle, 1, self.ctypes.byref(info), self.ctypes.sizeof(info), None
            ) and info.ActiveProcesses == 0:
                break
            time.sleep(0.05)

    def close(self):
        if self.handle:
            self.kernel32.CloseHandle(self.handle)
            self.handle = None


def _kill_tree(proc, job=None):
    if job is not None:
        job.terminate()
    if os.name == "nt":
        if job is None:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=15,
                )
            except (OSError, subprocess.SubprocessError):
                pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _run_tree(command, *, cwd, timeout, shell, out_path, err_path, env=None):
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or not 0 < timeout <= 3600
    ):
        return {"error": "invalid timeout", "timed_out": False, "returncode": None}
    try:
        out = Path(out_path).open("wb")
        err = Path(err_path).open("wb")
    except OSError:
        return {"error": "accept could not run", "timed_out": False, "returncode": None}
    job = None
    try:
        options = {
            "cwd": str(cwd),
            "shell": shell,
            "stdin": subprocess.DEVNULL,
            "stdout": out,
            "stderr": err,
        }
        if env is not None:
            options["env"] = env
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                job = _WindowsJob()
            except (OSError, AttributeError, ValueError):
                job = None
        else:
            options["start_new_session"] = True
        try:
            proc = subprocess.Popen(command, **options)
        except (OSError, ValueError, subprocess.SubprocessError):
            if job is not None:
                job.close()
            return {"error": "accept could not run", "timed_out": False, "returncode": None}
        if job is not None and not job.assign(proc):
            job.close()
            job = None
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc, job)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        if job is not None:
            job.close()
        return {"error": None, "timed_out": timed_out, "returncode": proc.returncode}
    finally:
        for stream in (out, err):
            try:
                stream.close()
            except OSError:
                pass


def _git_archive(repo, commit, dest):
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "archive", "--format=tar", commit],
            capture_output=True,
            timeout=60,
            env=_git_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    if not proc.stdout.strip(b"\x00"):
        return True
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as archive:
            archive.extractall(path=dest, filter="data")
    except (OSError, tarfile.TarError, ValueError):
        try:
            tree = _git(repo, "ls-tree", "-r", "--name-only", commit, check=False)
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
        return tree.returncode == 0 and not tree.stdout.strip()
    return True


def _diff_names(repo, base, commit):
    if not base or base == commit:
        return set()
    try:
        proc = _git(repo, "diff", "--name-only", base, commit, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return set()
    if proc.returncode != 0:
        return set()
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def _is_ancestor(repo, base, commit):
    try:
        proc = _git(repo, "merge-base", "--is-ancestor", base, commit, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


TEST_CONFIG_NAMES = frozenset({
    "pytest.ini", "conftest.py", "tox.ini", "setup.cfg", "pyproject.toml",
})


def _looks_like_test(name):
    base = str(name).rsplit("/", 1)[-1]
    return (
        base in TEST_CONFIG_NAMES
        or (base.startswith("test_") and base.endswith(".py"))
        or base.endswith("_test.py")
    )


def _attr_int(node, name):
    try:
        return max(0, int(node.attrib.get(name, 0)))
    except (TypeError, ValueError):
        return 0


def _junit_counts(path):
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    if root.tag == "testsuites":
        suites = list(root.findall("testsuite")) or [root]
    elif root.tag == "testsuite":
        suites = [root]
    else:
        suites = list(root.iter("testsuite")) or [root]
    tests = failures = errors = skipped = 0
    for suite in suites:
        tests += _attr_int(suite, "tests")
        failures += _attr_int(suite, "failures")
        errors += _attr_int(suite, "errors")
        skipped += _attr_int(suite, "skipped")
    cases = list(root.iter("testcase"))
    skipped_names = []
    for case in cases:
        if case.find("skipped") is not None:
            classname = case.attrib.get("classname", "")
            name = case.attrib.get("name", "")
            skipped_names.append(f"{classname}::{name}" if classname else name)
    case_failures = sum(case.find("failure") is not None for case in cases)
    case_errors = sum(case.find("error") is not None for case in cases)
    case_skipped = sum(case.find("skipped") is not None for case in cases)
    tests = max(tests, len(cases))
    failures = max(failures, case_failures)
    errors = max(errors, case_errors)
    skipped = max(skipped, case_skipped)
    passed = max(0, tests - failures - errors - skipped)
    return {
        "tests_passed": passed,
        "tests_failed": failures,
        "tests_errors": errors,
        "skipped": skipped,
        "skipped_tests": skipped_names,
    }


def _frozen_error(record, card_id):
    if not isinstance(record, dict):
        return "card not frozen"
    if not rr.identifier(card_id):
        return "freeze record damaged"
    card_id = card_id.lower()
    if record.get("card") != card_id:
        return "freeze record damaged"
    body = {k: v for k, v in record.items() if k != "hash"}
    if not isinstance(record.get("hash"), str) or record["hash"] != _digest(body):
        return "freeze record damaged"
    view = record.get("card_view")
    if (
        not isinstance(view, dict)
        or view.get("id") != card_id
        or record.get("repository") != view.get("repository")
        or record.get("tier") != view.get("tier")
        or record.get("damage") != view.get("damage")
        or record.get("goal") != view.get("goal")
        or record.get("accept_test_files") != view.get("accept_test_files")
        or record.get("runner") != view.get("runner")
        or record.get("allowed_skips") != view.get("allowed_skips")
        or record.get("timeout_seconds") != view.get("timeout_seconds")
    ):
        return "freeze record damaged"
    base = record.get("base_commit")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}", base):
        return "freeze record damaged"
    files = record.get("accept_test_files")
    hashes = record.get("test_hashes")
    if not isinstance(files, list) or not isinstance(hashes, dict):
        return "freeze record damaged"
    if record.get("runner") == "pytest":
        if not files or set(hashes) != set(files):
            return "freeze record damaged"
    elif not set(hashes) <= set(files):
        return "freeze record damaged"
    if any(
        not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
        for value in hashes.values()
    ):
        return "freeze record damaged"
    return None


def _result(card_id, status, reason, **extra):
    """The single gate for advisory settlement: never returns positive acceptance."""
    final = "needs_command" if status == "needs_command" else SETTLE_MAX_STATUS
    return {"card": card_id, "status": final, "reason": reason, **extra}


def _settle_frozen(card, record, *, ledger=None, timeout=None):
    card_id = card["id"]
    error = _frozen_error(record, card_id)
    if error:
        return _result(card_id, "needs_command", error)
    status = card.get("status")
    if (
        not isinstance(status, str)
        or not status.strip()
        or status.strip().lower() in NOT_STARTED
    ):
        return _result(card_id, "needs_command", "card cancelled or not started")
    if card.get("start_unknown"):
        return _result(card_id, "needs_command", "card start unknown")
    if ledger is not None:
        try:
            goals = rr.load_goal_book(Path(ledger).with_suffix(".goals.json"))
        except (OSError, ValueError, TypeError, KeyError):
            return _result(card_id, "needs_command", "goal book damaged")
        goal = record["goal"]
        if goal not in goals:
            return _result(card_id, "needs_command", "goal missing from goal book")
        if goals[goal] != [record["tier"], record["damage"]]:
            return _result(card_id, "needs_command", "goal changed after freeze")
    if ledger is not None and Path(ledger).exists():
        try:
            jobs_doc = rr.read(Path(ledger))
            jobs = jobs_doc.get("jobs", {}) if isinstance(jobs_doc, dict) else {}
        except (OSError, ValueError, TypeError):
            jobs = {}
        job_id = record["card_view"].get("ledger_job", card_id)
        if isinstance(jobs, dict) and jobs.get(job_id) == "cancelled":
            return _result(card_id, "needs_command", "card cancelled")
    try:
        current, _, _, _, _, _, _ = _extract_card(card, validate_files=False)
    except (OSError, ValueError, TypeError, KeyError):
        return _result(card_id, "needs_command", "card differs or repository invalid")
    if current != record["card_view"]:
        return _result(card_id, "needs_command", "card differs from frozen record")
    tier, damage = current["tier"], current["damage"]
    frozen_repo = Path(record["repository"])
    repo_value, commit, path_value, digest = _receipt_fields(card)
    if commit is None and path_value is None and digest is None:
        reason = "receipt commit missing" if repo_value is not None else "receipt missing"
        return _result(card_id, "needs_command", reason)
    if commit is not None:
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
            return _result(card_id, "needs_command", "receipt commit invalid")
        if not _receipt_repo_matches(frozen_repo, repo_value):
            return _result(card_id, "needs_command", "receipt repository differs or invalid")
        try:
            verified = rc.commit_exists(frozen_repo, commit)
        except (OSError, ValueError, subprocess.SubprocessError):
            verified = False
        if not verified:
            return _result(card_id, "needs_command", "receipt commit not found")
        receipt_kind = "commit"
    elif path_value is not None or digest is not None:
        if (
            not isinstance(path_value, (str, os.PathLike))
            or not str(path_value).strip()
            or not isinstance(digest, str)
        ):
            return _result(card_id, "needs_command", "receipt file missing path or sha256")
        try:
            verified = rc.file_matches(path_value, digest)
        except (OSError, ValueError, subprocess.SubprocessError):
            verified = False
        if not verified:
            return _result(card_id, "needs_command", "receipt file missing or hash mismatch")
        return _result(card_id, "needs_review", "file-only receipt requires review")
    else:
        return _result(card_id, "needs_command", "receipt missing")
    if receipt_kind != "commit":
        return _result(card_id, "needs_command", "receipt missing")
    base_commit = record["base_commit"]
    if not _is_ancestor(frozen_repo, base_commit, commit):
        return _result(
            card_id,
            "needs_command",
            "receipt is older than frozen base or not descended from it",
            commit=commit,
        )

    runner = record["runner"]
    if not (
        (isinstance(runner, str) and runner.strip())
        or (isinstance(runner, list) and runner)
    ):
        return _result(card_id, "needs_command", "invalid frozen runner")
    run_timeout = timeout if timeout is not None else record.get(
        "timeout_seconds", SETTLE_TIMEOUT
    )
    if (
        isinstance(run_timeout, bool)
        or not isinstance(run_timeout, (int, float))
        or not math.isfinite(run_timeout)
        or not 0 < run_timeout <= 3600
    ):
        return _result(card_id, "needs_command", "invalid timeout")
    with tempfile.TemporaryDirectory(
        prefix="dispatch-settle-", ignore_cleanup_errors=True
    ) as tmp:
        base = Path(tmp)
        export = base / "export"
        report = base / "report"
        export.mkdir()
        report.mkdir()
        if not _git_archive(frozen_repo, commit, export):
            return _result(card_id, "needs_command", "cannot export receipt commit")
        hashes = dict(record.get("test_hashes", {}))
        diff = _diff_names(frozen_repo, base_commit, commit)
        extra = sorted(
            name
            for name in diff
            if _looks_like_test(name) and name not in set(record["accept_test_files"])
        )
        if extra:
            return _result(
                card_id,
                "needs_review",
                "unfrozen test files changed: " + ", ".join(extra),
                commit=commit,
                hashes=hashes,
            )
        changed = []
        for rel, expected in hashes.items():
            target = export.joinpath(*str(rel).split("/"))
            try:
                inside = target.resolve().is_relative_to(export.resolve())
                actual = _file_digest(target) if inside and target.is_file() else None
            except OSError:
                actual = None
            if actual != expected:
                changed.append(str(rel))
        if changed:
            named = [name for name in changed if name in diff]
            reason = "frozen test files changed: " + ", ".join(changed)
            if named:
                reason += " (diff names " + ", ".join(named) + ")"
            return _result(card_id, "needs_review", reason, commit=commit, hashes=hashes)
        out_path, err_path = report / "accept.out", report / "accept.err"
        if isinstance(runner, str) and runner == "pytest":
            xml_path = report / "junit.xml"
            ini_path = report / "pytest.ini"
            ini_path.write_text("[pytest]\n", encoding="utf-8")
            command = [
                sys.executable,
                "-I",
                "-B",
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "-c",
                str(ini_path),
                "--rootdir",
                str(export),
                "--noconftest",
                f"--junitxml={xml_path}",
                *record["accept_test_files"],
            ]
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS")
            }
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
            run = _run_tree(
                command,
                cwd=export,
                timeout=run_timeout,
                shell=False,
                out_path=out_path,
                err_path=err_path,
                env=env,
            )
            if run["error"]:
                return _result(card_id, "needs_command", run["error"])
            if run["timed_out"]:
                return _result(card_id, "needs_command", "pytest timed out")
            if not xml_path.is_file():
                return _result(
                    card_id,
                    "needs_command",
                    f"pytest exited {run['returncode']} with no junit xml",
                )
            counts = _junit_counts(xml_path)
            if counts is None:
                return _result(card_id, "needs_command", "invalid junit xml")
            fields = {**counts, "commit": commit, "hashes": hashes}
            if counts["tests_failed"] or counts["tests_errors"]:
                return _result(
                    card_id,
                    "needs_command",
                    f"pytest reported {counts['tests_failed']} failed and "
                    f"{counts['tests_errors']} errors",
                    **fields,
                )
            if run["returncode"] != 0:
                return _result(
                    card_id,
                    "needs_command",
                    f"pytest exited {run['returncode']}",
                    **fields,
                )
            if counts["tests_passed"] < 1:
                return _result(card_id, "needs_command", "no passing tests", **fields)
            review = []
            if counts["skipped"] > record.get("allowed_skips", 0):
                review.append(
                    f"{counts['skipped']} skipped exceeds frozen "
                    f"{record.get('allowed_skips', 0)}"
                )
            if damage == "high":
                review.append("high damage")
            if tier >= 4:
                review.append(f"tier {tier}")
            if review:
                return _result(card_id, "needs_review", "; ".join(review), **fields)
            return _result(
                card_id,
                "needs_review",
                f"advisory: pytest passed {counts['tests_passed']} in clean export of "
                "receipt commit; independent review required",
                **fields,
            )
        else:
            run = _run_tree(
                runner,
                cwd=export,
                timeout=run_timeout,
                shell=isinstance(runner, str),
                out_path=out_path,
                err_path=err_path,
            )
            if run["error"]:
                return _result(card_id, "needs_command", run["error"])
            if run["timed_out"]:
                return _result(card_id, "needs_command", "accept timed out")
            if run["returncode"] != 0:
                return _result(
                    card_id, "needs_command", f"accept exited {run['returncode']}"
                )
            review = ["runner is not pytest"]
            if damage == "high":
                review.append("high damage")
            if tier >= 4:
                review.append(f"tier {tier}")
            return _result(
                card_id, "needs_review", "; ".join(review), commit=commit, hashes=hashes
            )


def settle(card, *, root=None, ledger=None, timeout=None, frozen=None, live_state=False):
    """Advisory settlement against a frozen record. Never returns acceptance."""
    if isinstance(card, str):
        return settle_card(card, root=root, ledger=ledger, timeout=timeout,
                           live_state=live_state)
    if not isinstance(card, dict) or not rr.identifier(card.get("id")):
        return _result(None, "needs_command", "invalid card")
    card_id = card["id"]
    card_key = card_id.lower()
    if frozen is None:
        _, ledger_path = paths(
            root, ledger, live_state=live_state, create_shadow=False
        )
        try:
            frozen = _read_freeze_book(freeze_book_path(ledger_path)).get(card_key)
        except (OSError, ValueError, TypeError):
            return _result(card_id, "needs_command", "freeze record damaged")
        if frozen is None:
            return _result(card_id, "needs_command", "card not frozen")
    elif root is not None or ledger is not None:
        _, ledger_path = paths(
            root, ledger, live_state=live_state, create_shadow=False
        )
    else:
        ledger_path = None
    error = _frozen_error(frozen, card_id)
    if error:
        return _result(card_id, "needs_command", error)
    return _settle_frozen(card, frozen, ledger=ledger_path, timeout=timeout)


def settle_card(card_id, *, root=None, ledger=None, timeout=None, live_state=False):
    root, ledger = paths(root, ledger, live_state=live_state, create_shadow=False)
    card, error = _find_card(root, card_id)
    if error:
        return _result(card_id, "needs_command", error)
    try:
        freezes = _read_freeze_book(freeze_book_path(ledger))
    except (OSError, ValueError, TypeError):
        return _result(card_id, "needs_command", "freeze record damaged")
    record = freezes.get(card_id.lower() if rr.identifier(card_id) else card_id)
    if record is None:
        return _result(card_id, "needs_command", "card not frozen")
    error = _frozen_error(record, card_id)
    if error:
        return _result(card_id, "needs_command", error)
    return _settle_frozen(card, record, ledger=ledger, timeout=timeout)


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if not args or args[0].startswith("-"):
        parser = argparse.ArgumentParser(prog="dispatch.py", allow_abbrev=False)
        parser.add_argument("--live-state", action="store_true")
        parser.add_argument("--root", type=Path)
        parser.add_argument("--ledger", type=Path)
        ns = parser.parse_args(args)
        return (
            0
            if notify(
                root=ns.root, ledger=ns.ledger, live_state=ns.live_state
            ) is not None
            else 1
        )
    if args[0] == "freeze":
        parser = argparse.ArgumentParser(prog="dispatch.py freeze", allow_abbrev=False)
        parser.add_argument("card")
        parser.add_argument("--root", type=Path)
        parser.add_argument("--ledger", type=Path)
        parser.add_argument("--live-state", action="store_true")
        ns = parser.parse_args(args[1:])
        try:
            record = freeze_card(
                ns.card, root=ns.root, ledger=ns.ledger, live_state=ns.live_state
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(json.dumps({"status": "error", "reason": str(exc)}, allow_nan=False))
            return 1
        print(json.dumps({"status": "frozen", **record}, allow_nan=False))
        return 0
    if args[0] == "settle":
        parser = argparse.ArgumentParser(prog="dispatch.py settle", allow_abbrev=False)
        parser.add_argument("card")
        parser.add_argument("--root", type=Path)
        parser.add_argument("--ledger", type=Path)
        parser.add_argument("--timeout", type=float)
        parser.add_argument("--live-state", action="store_true")
        ns = parser.parse_args(args[1:])
        try:
            result = settle_card(
                ns.card,
                root=ns.root,
                ledger=ns.ledger,
                timeout=ns.timeout,
                live_state=ns.live_state,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            result = {"card": ns.card, "status": "needs_command", "reason": "invalid cards file"}
            print(json.dumps(result, allow_nan=False))
            return 1
        print(json.dumps(result, allow_nan=False))
        return (
            1
            if result.get("reason") in {"card not found", "cards file not found", "invalid cards file"}
            else 0
        )
    if args[0] in {"correct-goal", "correct"}:
        parser = argparse.ArgumentParser(prog="dispatch.py correct-goal", allow_abbrev=False)
        parser.add_argument("goal")
        parser.add_argument("--tier", type=int, required=True)
        parser.add_argument("--damage", choices=sorted(rr.router_tier.FLOOR), required=True)
        parser.add_argument("--reason", required=True)
        parser.add_argument("--root", type=Path)
        parser.add_argument("--ledger", type=Path)
        parser.add_argument("--live-state", action="store_true")
        ns = parser.parse_args(args[1:])
        try:
            record = correct_goal(
                ns.goal,
                ns.tier,
                ns.damage,
                ns.reason,
                root=ns.root,
                ledger=ns.ledger,
                live_state=ns.live_state,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(json.dumps({"status": "error", "reason": str(exc)}, allow_nan=False))
            return 1
        print(json.dumps({"status": "corrected", **record}, allow_nan=False))
        return 0
    print(
        "Shadow only. Use --live-state to leave the shadow folder, or "
        "freeze CARD / settle CARD / correct-goal GOAL.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
