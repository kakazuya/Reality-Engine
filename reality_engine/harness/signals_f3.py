"""Third family. Dates, exposures and hypothetical noise only, no outcome interface."""
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date, datetime, time
from statistics import NormalDist

import numpy as np

from . import signals_f2, splits, step5
from .data import IST
from ..research.first_release import build_index, parse_ist, release_window

HORIZONS = {"H03_v2": 20, "H05_v2": 5, "H06_v3": 3, "H08_v2": 5, "H01_v4": 20}
TRIALS = 234 + 56 + 26 + len(HORIZONS) * 2


def cut(day):
    return datetime.combine(day, time(23, 59, 59), IST)


def delivery(card, value, pct):
    """Columns are companies. Missing values and invalid U2 days fail closed."""
    if card not in ("H03_v2", "H05_v2") or value.shape != pct.shape or len(value) != (
            25 if card == "H03_v2" else 21):
        raise ValueError("wrong delivery window")
    valid = (np.isfinite(value) & (value > 0) & (pct > 0) & (pct <= 100)).all(axis=0)
    delivered = value * (pct / 100)
    base = delivered[:20].mean(axis=0)
    recent = delivered[20:]
    if card == "H03_v2":
        hit = (recent >= 1.5 * base).sum(axis=0) >= 4
    else:
        hit = (recent[0] >= 3 * base) & (pct[-1] >= pct[:20].mean(axis=0) + 10)
    with np.errstate(invalid="ignore", divide="ignore"):
        score = recent.mean(axis=0) / base
    return np.where(valid & hit & (base > 0) & np.isfinite(score), score, np.nan)


def meeting(cal, issuer, quarter, notices, table, first_filing):
    """Use the notice in force at the decision, never its later replacement."""
    days = cal.days
    for day in sorted({d for _, d in notices}):
        m = bisect_left(days, day)
        if m < 10 or m == len(days):
            continue
        decision = cut(days[m - 5])
        known = max((s for s, _ in notices if s < decision), default=None)
        if known is None or known >= cut(days[m - 10]):
            continue
        if {d for s, d in notices if s == known} != {day}:
            continue
        if first_filing is not None and first_filing < decision:
            continue
        row = release_window(issuer, quarter, as_of=decision, table=table)
        if row and parse_ist(row["public_by"])[0] < decision and parse_ist(
                row.get("known_at") or row["public_by"])[0] < decision:
            continue
        announced = bisect_left(days, known.date())
        if announced < len(days) and cut(days[announced]) <= known:
            announced += 1
        return m - 5, m - announced
    return None


def drift(cal, issuer, quarter, filings, first_filing, table):
    row = release_window(issuer, quarter, table=table)
    if not row or row["state"] != "usable" or not row.get("known_at"):
        return None
    ready = max(first_filing, parse_ist(row["public_by"])[0])
    i = bisect_left(cal.days, ready.date())
    if i < len(cal.days) and cut(cal.days[i]) <= ready:
        i += 1
    if i >= len(cal.days) or parse_ist(row["known_at"])[0] >= cut(cal.days[i]):
        return None
    scores = []
    for measure in ("PAT", "revenue"):
        value, _ = signals_f2.surprise(filings, quarter, measure, cut(cal.days[i]))
        if value is None or not np.isfinite(value) or value < 1:
            return None
        scores.append(value)
    return i, min(scores)


def result_signals(connection, cal):
    rows = signals_f2.releases_of(connection)
    if len({(r["entity_id"], r["period_end"]) for r in rows}) != len(rows):
        raise ValueError("duplicate release evidence")
    table = build_index(rows)
    filings, audit = signals_f2.h01_filings(connection)
    notices, notice_audit = signals_f2.results_notices(connection)
    audit.update(notice_audit)
    out = {"H01_v4": defaultdict(dict), "H06_v3": defaultdict(dict)}
    first = {}
    for issuer, history in filings.items():
        for fact in history:
            key = issuer, fact["period_end"]
            first.setdefault(key, fact["known"])
    for (issuer, q), stamp in first.items():
        if stamp.year < 2021:
            continue
        row = table.get((issuer, q))
        if not row or row["state"] != "usable":
            audit[f"{stamp.year}_release_" + (row["state"] if row else "missing")] += 1
            continue
        hit = drift(cal, issuer, q, filings[issuer], stamp, table)
        if hit:
            i, score = hit
            out["H01_v4"][i][issuer] = max(out["H01_v4"][i].get(issuer, 0), score)
    for (issuer, q), history in notices.items():
        hit = meeting(cal, issuer, q, history, table, first.get((issuer, q)))
        if hit:
            i, score = hit
            out["H06_v3"][i][issuer] = max(out["H06_v3"][i].get(issuer, 0), score)
    return out, dict(audit)


def flow_on(days, i, flows):
    if i <= 0 or days[i - 1] not in flows:
        return False
    fii, dii = flows[days[i - 1]]
    return all(x is not None and np.isfinite(x) and x > 0 for x in (fii, dii))


def basket(turnover, isins):
    return np.lexsort((isins, -turnover))[:15]


def power(n, months):
    """Known-variance planning sensitivity, in fractions per live month."""
    if months < 24:
        return None
    se = np.sqrt(np.sum(.02**2 / n + .007**2)) / months
    z = NormalDist().inv_cdf
    return {label: float((z(1 - alpha / 2) + z(.8)) * se)
            for label, alpha in (("nominal", .05), ("first_bh", .10 / TRIALS))}


def count(cal, card, events):
    """Assume scheduled fills. Each event is (signal index, tuple of issuer ids)."""
    days = cal.days
    if days[-1] > step5.DEV_END:
        raise ValueError("2026 is sealed")
    h = HORIZONS[card]
    periods = [splits.SplitSpec(splits.FIT, step5.DATA_START, date(2024, 12, 31)),
               splits.SplitSpec(splits.TUNE, date(2025, 1, 1), step5.DEV_END)]
    dev = splits.SplitSpec(splits.DEV, step5.DATA_START, step5.DEV_END)
    rows = []
    for i, members in events:
        if i < 0 or i >= len(days) or not members:
            raise ValueError("invalid event")
        rows.append(dict(row_id=(i, members), forecast_date=days[i], i=i, members=members,
                         entry_date=days[i + 1] if i + 1 < len(days) else None,
                         exit_date=days[i + 1 + h] if i + 1 + h < len(days) else None))
    assigned = splits._assign(rows, periods, cal, h)
    pooled = splits._assign(rows, [dev], cal, h)
    out = {"audit": assigned["audit"], "pooled_boundary": pooled["audit"]["excluded_boundary_crossing"]}
    for name, group in {**assigned["splits"], **pooled["splits"]}.items():
        last, years = {}, Counter()
        held = np.zeros(len(days), dtype=int)
        for row in sorted(group, key=lambda r: r["i"]):
            i, members = row["i"], row["members"]
            key = "basket" if card == "H08_v2" else members[0]
            if i + 1 <= last.get(key, -1):
                continue
            last[key] = i + 1 + h
            held[i + 1:i + h + 2] += len(members)
            years[days[i].year] += 1
        live = np.flatnonzero(held)
        months = len({(days[x].year, days[x].month) for x in live})
        out[name] = dict(events=sum(years.values()), by_year=dict(years), live_days=len(live),
                         occupied=len(group) - sum(years.values()), live_months=months,
                         mde80=power(held[live], months))
    out["size_shortfalls"] = []
    if out[splits.FIT]["live_months"] < 24:
        out["size_shortfalls"].append("fit_months")
    if out[splits.TUNE]["events"] < 30:
        out["size_shortfalls"].append("tune_events")
    return out
