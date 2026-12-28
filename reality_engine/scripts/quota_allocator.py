"""Quota forecasts and assignment primitives. Eligibility belongs to role_router."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import statistics
import tempfile
from typing import NamedTuple

IST = timezone(timedelta(hours=5, minutes=30))
SIZE = {"small": .5, "standard": 1., "large": 2.}
MIN_FINISH = .95
CLAUDE = "claudeAgent/five_hour"
HISTORY_DAYS = 30  # readings retention and job matching share this window


def peak(rule: dict, now: datetime) -> bool:
    local = now.astimezone(IST)
    return local.weekday() in rule["weekdays"] and any(
        start <= local.strftime("%H:%M") < end for start, end in rule["intervals"])


def next_peak(rule: dict, now: datetime) -> datetime:
    local = now.astimezone(IST)
    return min(datetime.combine(day, datetime.strptime(start, "%H:%M").time(), IST)
               for offset in range(8) if (day := local.date() + timedelta(days=offset)).weekday() in rule["weekdays"]
               for start, _ in rule["intervals"]
               if offset or start > local.strftime("%H:%M"))


def duration(policy: dict, key: str) -> int:
    return policy["window_hours"][key.split("/")[1]]


def unused_horizon(key: str, row: dict, observed: datetime) -> str | None:
    """T3 omits reset for unused third-party windows. Never infer remaining quota."""
    minutes = {"antigravity/3p-5h": 300, "antigravity/3p-weekly": 10080}.get(key)
    if minutes and row.get("windowDurationMins") == minutes and row.get("usedPercent") == 0:
        return (observed + timedelta(minutes=minutes)).isoformat()
    return None


class History(defaultdict):
    """Reading history carrying the count of skipped corrupt lines."""
    corrupt_lines = 0


def _stamp(value) -> datetime | None:
    """A readable time with its zone, else None: a time without zone cannot be compared and would stop every decision."""
    try:
        when = datetime.fromisoformat(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return when if when.tzinfo else None


def readings(path: Path, windows: dict, now: datetime, append: bool) -> dict:
    """Bound I/O to the last 512 KiB. One record per changed meter timestamp.

    Truncated or corrupt lines are skipped and counted on the returned
    history (``corrupt_lines``), never raised. Past 512 KiB, and only on a
    writing call (which callers hold under the ledger lock), the file is
    compacted atomically to the last HISTORY_DAYS days when that removes
    at least a quarter of it.
    """
    history = History(list)
    corrupt = 0
    compact = False
    kept: list[str] = []
    cutoff = now - timedelta(days=HISTORY_DAYS)
    if path.exists():
        size = path.stat().st_size
        compact = append and size > 524288
        with path.open("rb") as stream:
            if not compact and stream.seek(0, 2) > 524288:
                stream.seek(-524288, 2)
            else:
                stream.seek(0)
            for raw in stream:
                line = raw.decode("utf8", errors="replace").strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    instance, name = row["instance"], row["window"]
                    used, when = row["used"], _stamp(row["time"])
                    if not (isinstance(instance, str) and isinstance(name, str)
                            and isinstance(used, (int, float)) and not isinstance(used, bool)
                            and 0 <= used <= 100 and when and _stamp(row["reset"])):
                        raise ValueError("invalid reading")
                except (ValueError, TypeError, KeyError, OverflowError):
                    corrupt += 1
                    continue
                key = instance + "/" + name
                if key in windows:
                    history[key].append(row)
                if compact and when >= cutoff:
                    kept.append(line)
    additions = []
    for key, window in windows.items():
        try:
            stamp = datetime.fromisoformat(window["observed_at"])
            reset = datetime.fromisoformat(window["resets_at"])
            left = window["remaining_pct"]
            if not (0 <= left <= 100 and stamp <= now < reset):
                continue
        except (ValueError, TypeError, OverflowError):
            continue
        rows = history[key]
        if rows and datetime.fromisoformat(rows[-1]["time"]) >= stamp:
            continue
        instance, name = key.split("/")
        row = dict(instance=instance, window=name, used=100-left,
                   reset=reset.isoformat(), time=stamp.isoformat())
        rows.append(row)
        additions.append(json.dumps(row, separators=(",", ":")) + "\n")
    history.corrupt_lines = corrupt
    if compact:
        size = path.stat().st_size
        compact = sum(len(line) + 1 for line in kept) * 4 <= size * 3  # drops >= a quarter
    if append and compact:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf8") as stream:
                stream.writelines(line + "\n" for line in kept)
                stream.writelines(additions)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)
    elif append and additions:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf8") as stream:
            stream.writelines(additions)
    return history


def _when(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    dt = value if isinstance(value, datetime) else _stamp(value)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def weekly_ratio(short: list, weekly: list, prior: float, now=None) -> float:
    """Configured prior, raised only by recent evidence, never straddling a reset.

    The prior (always above zero in the policy) stands unless at least five
    valid paired intervals in the last 3 days (unchanged resets on both
    meters, at least five short points each) have a higher median ratio;
    then the result is that median, capped at three times the prior.
    """
    paired = {r["time"]: r for r in weekly if isinstance(r, dict) and "time" in r}
    ref = _when(now) if now is not None else None
    if ref is None:
        stamps = [t for t in (_when(r.get("time")) for r in list(short) + list(weekly)
                              if isinstance(r, dict)) if t is not None]
        ref = max(stamps) if stamps else None
    cutoff = ref - 3 * 86400 if ref is not None else None
    ratios = []
    first = None
    for s in short:
        if not isinstance(s, dict):
            continue
        w = paired.get(s.get("time"))
        if not w:
            continue
        if first:
            a, b = first
            try:
                ds, dw = s["used"] - a["used"], w["used"] - b["used"]
                same_reset = (a["reset"], b["reset"]) == (s["reset"], w["reset"])
            except (KeyError, TypeError):
                ds = dw = -1
                same_reset = False
            if same_reset and min(ds, dw) >= 0:
                if ds < 5:
                    continue  # keep accumulating from the same base reading
                starts, ends = _when(a.get("time")), _when(s.get("time"))
                if cutoff is None or (starts is not None and ends is not None
                                      and starts >= cutoff):
                    ratios.append(dw / ds)
                first = s, w
                continue
        first = s, w
    if len(ratios) >= 5 and prior > 0:
        median = statistics.median(ratios)
        if median > prior:
            return min(median, 3 * prior)
    return prior


class Cost(NamedTuple):
    mean_pct: float
    sd_pct: float
    samples: int
    hold_pct: float


def estimates(policy: dict, costs: dict, size: str, samples: dict, history: dict, now=None) -> dict[str, Cost]:
    short = next((k for k in costs if duration(policy, k) == 5), None)
    out = {}
    for key in sorted(costs, key=lambda k: duration(policy, k)):
        prior = floor = costs[key] * SIZE[size]
        if short and duration(policy, key) == 168:
            prior = out[short].mean_pct * weekly_ratio(
                history.get(short, []), history.get(key, []), costs[key] / costs[short],
                now=now)
        data = samples.get(key, [])
        n = len(data)
        mean = (4 * prior + sum(data)) / (4 + n)
        variance = (4 * ((.3 * prior)**2 + (prior-mean)**2)
                    + sum((x-mean)**2 for x in data)) / (4+n)
        out[key] = Cost(mean, math.sqrt(variance), n, max(floor, mean))
    return out


class Pace(NamedTuple):
    ahead_pct: float
    unused_pct: float
    value: float


def pace(left_pct: float, held_pct: float, hours: float, period_hours: int) -> Pace:
    free = max(0., left_pct-held_pct)
    elapsed = max(0., period_hours-hours)
    ahead = 100 - free - 100 * elapsed / period_hours
    projected = (100-left_pct) * hours / max(elapsed, .01)
    unused = max(0., free-projected)
    # Price a deficit more heavily than a nearly expiring short window.
    bonus = unused / 100 / (1 + hours)
    if period_hours >= 168:
        bonus += 3 * unused / 100 / (1 + hours/24)
    penalty = max(0., ahead) / 100 * (3 if period_hours >= 168 else 1)
    reserve = .3 * free / 100 if period_hours >= 168 else 0.
    return Pace(ahead, unused, bonus + reserve - penalty)


def failure(free_pct: float, mean_pct: float, sd_pct: float) -> float:
    return .5 * math.erfc((free_pct-mean_pct) / (math.sqrt(2)*sd_pct))


def forecast(policy: dict, windows: dict, held: dict, now: datetime,
             costs: dict[str, Cost], provider: str) -> dict:
    risk = price = 0.
    units = policy["plan_units"].get(provider, 1)
    detail = {}
    for key, cost in costs.items():
        row = windows[key]
        hours = (datetime.fromisoformat(row["resets_at"])-now).total_seconds()/3600
        left, reserved = row["remaining_pct"], held.get(key, 0)
        free = left-reserved
        p = pace(left, reserved, hours, duration(policy, key))
        risk += failure(free, cost.mean_pct, cost.sd_pct)
        price += p.value - cost.mean_pct / (free * units)
        detail[key] = dict(cost._asdict(), left_pct=left, held_pct=reserved,
                           hours=hours, unused_pct=p.unused_pct, ahead_pct=p.ahead_pct)
        if row.get("provisional"):
            detail[key]["provisional"] = True
    probability = max(0., 1-risk)
    value = probability * (1 + .15*math.log(units) + price)
    return dict(finish_probability=probability, expected_value=round(value, 8), windows=detail)


def assign(options: list[list[dict]], buffer_pct: float, *,
           families: dict | None = None, disjoint: tuple | None = None) -> dict:
    """Maximise count then snapshot expected value. Each key is one shared pool.

    ``disjoint=(review_indexes, build_indexes)`` with ``families`` mapping an
    option name to its model family forbids a review landing on the family
    chosen for a build job in the same plan.
    """
    review_idx, build_idx = (set(disjoint[0]), set(disjoint[1])) if disjoint else (set(), set())
    families = families or {}

    def separated(index: int, name: str, taken: dict) -> bool:
        if not families or not (review_idx or build_idx):
            return True
        family = families.get(name)
        if index in review_idx:
            others = build_idx
        elif index in build_idx:
            others = review_idx
        else:
            return True
        return all(families.get(taken[i]) != family for i in others if i in taken)
    order = sorted(range(len(options)), key=lambda i: len(options[i]))
    exact = len(options) <= 4
    best = (-1, -math.inf)
    answer = {}
    chosen = {}
    # Holds, expected consumption and variance by window.
    pools = {}

    def extend(row: dict) -> dict | None:
        updated = {}
        risk = 0.
        for key, w in row["windows"].items():
            held, mean, variance, reserve = pools.get(key, (0., 0., 0., buffer_pct))
            if row.get("tier_reserve") and key.endswith(("weekly", "/seven_day", "/primary", "/go_monthly")):
                reserve = max(reserve, 10)
            if held and w.get("provisional"):
                return None
            held += w["hold_pct"]
            mean += w["mean_pct"]
            variance += w["sd_pct"]**2
            free = w["left_pct"] - w["held_pct"]
            if held + reserve > free:
                return None
            risk += failure(free, mean, math.sqrt(variance))
            updated[key] = held, mean, variance, reserve
        return updated if risk <= 1-MIN_FINISH else None

    def search(depth: int, score: float) -> None:
        nonlocal best, answer
        if len(chosen) + len(order)-depth < best[0]:
            return
        if depth == len(order):
            if (len(chosen), score) > best:
                best, answer = (len(chosen), score), chosen.copy()
            return
        i = order[depth]
        for row in options[i]:
            if not separated(i, row["name"], chosen):
                continue
            updates = extend(row)
            if updates is None:
                continue
            old = pools.copy()
            pools.update(updates)
            chosen[i] = row["name"]
            search(depth+1, score+row["expected_value"])
            del chosen[i]
            pools.clear()
            pools.update(old)
        search(depth+1, score)

    if exact:
        search(0, 0.)
    else:
        score = 0.
        for i in order:
            for row in options[i]:
                if not separated(i, row["name"], answer):
                    continue
                updates = extend(row)
                if updates is not None:
                    pools.update(updates)
                    answer[i] = row["name"]
                    score += row["expected_value"]
                    break
        best = len(answer), score
    # Relax shared limits: best individual scores for a solution of equal count.
    maxima = sorted((max(r["expected_value"] for r in rows) for rows in options if rows), reverse=True)
    upper = math.fsum(maxima[:best[0]])
    # A pool every option for a job must use also bounds the achievable count.
    mandatory = defaultdict(list)
    capacity = {}
    for rows in options:
        if rows:
            for key in set.intersection(*(set(r["windows"]) for r in rows)):
                w = rows[0]["windows"][key]
                capacity[key] = w["left_pct"] - w["held_pct"] - buffer_pct
                mandatory[key].append(min(r["windows"][key]["hold_pct"] for r in rows))
    count_upper = len(maxima)
    for key, charges in mandatory.items():
        used = 0.
        for i, charge in enumerate(sorted(charges)):
            used += charge
            if used > capacity[key] + 1e-8:
                count_upper = min(count_upper, len(maxima) - len(charges) + i)
                break
    if best[0] > count_upper or best[1] > upper + 1e-7:
        raise ValueError("assignment bound")
    return dict(method="exact" if exact else "greedy", assigned=best[0],
                count_upper=best[0] if exact else count_upper, score=round(best[1], 8),
                same_count_score_upper=round(best[1] if exact else upper, 8),
                assignments=[answer.get(i) for i in range(len(options))])
