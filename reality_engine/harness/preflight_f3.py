"""Return-free checks shared by the third-family freeze and development run."""
from datetime import date, datetime
import hashlib
import json
import math

from . import count_family3, signals_f3, step5
from ..research.first_release import CLOSE_TIME
from .data import Calendar, IST, as_ist
from .score_family3 import GRID


def verify_vintage(cal, reference, records):
    """Require dated provisional evidence for every observed t-1 input, controls included.

    The reference has one job: detect omitted, invented or changed values.
    Only the independently reviewed publication records supply scoring values.
    """
    if not cal.days or cal.days[-1] > step5.DEV_END:
        raise ValueError("2026 is sealed")
    required = {prev: decision for prev, decision in zip(cal.days, cal.days[1:])
                if decision >= step5.DATA_START and prev in reference}
    verified = {}
    for row in records:
        if not isinstance(row, dict) or set(row) != {
                "date", "published_at", "source_id", "kind", "fii_net_cr", "dii_net_cr"}:
            raise ValueError("missing or unexpected vintage fields")
        d = date.fromisoformat(row["date"])
        if d in verified:
            raise ValueError("duplicate flow date")
        if d not in required:
            raise ValueError("unexpected flow date")
        if (row["kind"] != "provisional" or not isinstance(row["source_id"], str)
                or not row["source_id"].strip()):
            raise ValueError("unproven provisional release")
        published = as_ist(row["published_at"])
        if not datetime.combine(d, CLOSE_TIME, IST) <= published < signals_f3.cut(required[d]):
            raise ValueError(f"flow {d} outside publication window")
        pair = row["fii_net_cr"], row["dii_net_cr"]
        if any(type(x) not in (float, int) or not math.isfinite(x) for x in pair) or pair != reference[d]:
            raise ValueError(f"flow {d} differs from counted inputs")
        verified[d] = pair
    if not required or verified.keys() != required.keys():
        raise ValueError("missing provisional flow evidence")
    return verified


def compare(cal, entities, events, expected):
    """Compare counts before fills, then bind dates, issuers, basket legs and order."""
    if set(events) != set(GRID.values()) or set(expected) != set(GRID):
        raise ValueError("incomplete preflight grid")
    digests = {}
    for vid, pair in GRID.items():
        hits = events[pair]
        actual = json.loads(json.dumps(signals_f3.count(cal, pair[0], hits), default=str))
        for field in actual.keys() | expected[vid].keys():
            # Counts and split audits are exact. Planning power is a floating
            # point estimate, not a count or part of any decision.
            a, b = actual.get(field), expected[vid].get(field)
            if field in ("fit", "tune", "dev_2021_2025"):
                a = {k: v for k, v in a.items() if k != "mde80"}
                if isinstance(b, dict):
                    b = {k: v for k, v in b.items() if k != "mde80"}
            if a != b:
                raise ValueError(f"preflight mismatch {vid} {field}")
        digest = hashlib.sha256()
        for i, members in hits:
            identity = [cal.days[i].isoformat(), [entities[j] for j in members]]
            digest.update((json.dumps(identity, separators=(",", ":")) + "\n").encode())
        digests[vid] = digest.hexdigest()
    return digests


def project(snapshot, reference, records, expected):
    """No open, total-return price, benchmark level, fill or exit is projected."""
    c = snapshot.connection
    cal = Calendar.normal_sessions(d for d, in c.execute("""
        SELECT DISTINCT date FROM index_tri WHERE index_name='NIFTY 50'
        AND date BETWEEN '2019-01-01' AND '2025-12-31'""").fetchall())
    if not cal.days or cal.days[-1] != step5.DEV_END:
        raise ValueError("incomplete development calendar")
    flows = verify_vintage(cal, reference, records)
    p, masks = count_family3.features(c, cal, snapshot.price_breaks)
    # Match scoring's positive-trade check before comparing to the original
    # frozen counts. Any changed event counts require independent resolution.
    p.value[p.value == 0] = float("nan")
    results, _ = signals_f3.result_signals(c, cal)
    events, _ = count_family3.scan(cal, p, masks, results, flows)
    return flows, compare(cal, p.entities, events, expected)
