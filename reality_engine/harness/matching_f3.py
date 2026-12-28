"""Third-family preflight, matched controls and return-blind pairing.

No connections are opened here. The signal scan runs before fill or outcome
lookup. A later filing can change an audit count, never a historical signal.
"""
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
import re
from types import SimpleNamespace

import numpy as np

from . import count_family3, signals, signals_f2, signals_f3, step5
from ..research.first_release import build_index, parse_ist

DRAWS = 499
SEED = 20261225
BASKET = "H08_v2"


def hidden_releases(cal, notices, releases, first):
    """Count notice candidates with public text hidden by a later evidence time."""
    table = build_index(releases)
    counts = Counter()
    for (issuer, q), history in notices.items():
        row = table.get((issuer, q))
        if not row or not row.get("public_by") or not row.get("known_at"):
            continue
        hit = signals_f3.meeting(cal, issuer, q, history, table, first.get((issuer, q)))
        if hit:
            day = cal.days[hit[0]]
            if day >= step5.DATA_START and (parse_ist(row["public_by"])[0] < signals_f3.cut(day)
                                           <= parse_ist(row["known_at"])[0]):
                counts[day.year] += 1
    return dict(counts)


def untyped_revisions(connection, notices):
    """Possible schedule changes during an open notice, never a signal veto."""
    pending = defaultdict(list)
    for (issuer, _), history in notices.items():
        pending[issuer].extend(signals_f2.in_force(history))
    rows = connection.execute("""
        WITH master AS (SELECT isin, min(issuer) AS issuer FROM security_master
                        GROUP BY isin HAVING count(DISTINCT issuer)=1)
        SELECT issuer, known_at_utc, purpose, description
        FROM board_meetings JOIN master USING (isin)
        WHERE known_at_precision='second' AND known_at_utc IS NOT NULL
    """).fetchall()
    counts = Counter()
    for issuer, known, purpose, description in rows:
        text = f"{purpose or ''} {description or ''}".lower()
        if signals_f2.RESULT_MEETING.search(text) or not re.search(
                r"postpon|cancel|reschedul|defer|adjourn", text):
            continue
        stamp = signals_f2._utc(known)
        if step5.DATA_START <= stamp.date() <= step5.DEV_END and any(
                start < stamp and (not end or stamp < end) and stamp.date() <= meeting
                for start, end, meeting in pending.get(issuer, ())):
            counts[stamp.year] += 1
    return dict(counts)


def eligible(days, p, i, cols, card):
    start = i - (24 if card == "H03_v2" else 20)
    if start < 0:
        return cols[:0]
    span = slice(start, i + 1)
    values = p.value[span, cols]
    ok = count_family3.window(days[span], values, p.breaks[span, cols])
    ok &= (values > 0).all(axis=0)
    if card in ("H03_v2", "H05_v2"):
        pct = p.pct[span, cols]
        ok &= ((pct > 0) & (pct <= 100)).all(axis=0) & ~p.split[i, cols]
    return cols[ok]


def thirds(cells, turnover, triggers, quiet):
    """Compute thirds before removing triggers and noisy controls."""
    result = {}
    for group in signals._terciles(turnover, cells):
        controls = tuple(int(j) for j in group if j not in triggers and (quiet is None or quiet[j]))
        for j in group:
            if j in triggers:
                result[int(j)] = controls
    if set(result) != triggers:
        raise ValueError("trigger outside eligible window")
    return result


def quarter(day):
    return day.year, (day.month - 1) // 3 + 1


def basket_controls(days, flows, candidates):
    pools = defaultdict(list)
    for i in range(1, len(days) - 1 - signals_f3.HORIZONS[BASKET]):
        pair = flows.get(days[i - 1])
        if (days[i] < step5.DATA_START or not pair or
                any(x is None or not np.isfinite(x) for x in pair) or signals_f3.flow_on(days, i, flows)):
            continue
        cells, turnover, isins = candidates(i)
        if len(cells):
            order = signals_f3.basket(turnover, isins)
            pools[quarter(days[i])].append((i, tuple(int(j) for j in cells[order])))
    return dict(pools)


@dataclass
class Prepared:
    panel: object
    events: dict
    pools: dict
    audit: dict


def prepare(connection, panel, universes, flows):
    """Build ten signal lists and pools using the same panel indices as Market."""
    count_family3.verify_plan()
    cal = panel.calendar
    days = cal.days
    if days[-1] != step5.DEV_END or any(d > step5.DEV_END for d in flows):
        raise ValueError("requires the development cut only, 2026 is sealed")
    results, audit = signals_f3.result_signals(connection, cal)
    releases = signals_f2.releases_of(connection)
    filings, _ = signals_f2.h01_filings(connection)
    notices, _ = signals_f2.results_notices(connection)
    first = {}
    for issuer, history in filings.items():
        for fact in history:
            first.setdefault((issuer, fact["period_end"]), fact["known"])
    audit["hidden_public_text_before_liquidity"] = hidden_releases(cal, notices, releases, first)
    audit["possible_untyped_revisions"] = untyped_revisions(connection, notices)
    audit["coverage"] = {k: v for k, v in universes.items() if k not in ("covered", "all")}
    quiet = signals_f2.quiet_companies(panel, releases, filings, notices)
    breaks = np.zeros(panel.value_inr.shape, dtype=bool)
    for entity, dates in panel.breaks.items():
        if entity in panel.col:
            for d in dates:
                i = bisect_left(days, d)
                if i < len(days):
                    breaks[i, panel.col[entity]] = True
    # Keep the original count artefacts intact. For scoring, a zero value
    # cannot prove a trade. Apply this before basket ranking, also to controls.
    audit["zero_value_cells"] = int((panel.value_inr == 0).sum())
    p = SimpleNamespace(value=np.where(panel.value_inr > 0, panel.value_inr, np.nan),
                        pct=np.where(panel.u2 & (panel.deliverable_qty > 0), panel.delivery_pct, np.nan),
                        breaks=breaks, split=signals._split_days(panel, step5.split_ex_sessions(connection)),
                        entities=panel.entities, isins=panel.isins, isin_code=panel.isin_code)
    events, audit["windows"] = count_family3.scan(cal, p, universes, results, flows)
    pools = {}
    for (card, u), hits in events.items():
        mask = universes[u]
        if card == BASKET:
            def candidates(i):
                cells = eligible(days, p, i, np.flatnonzero(mask[i]), card)
                return cells, p.value[i-20:i, cells].mean(axis=0), [panel.actual_isin(i, j) for j in cells]
            pools[card, u] = basket_controls(days, flows, candidates)
            continue
        by_day = defaultdict(set)
        for i, (j,) in hits:
            if i + 1 + signals_f3.HORIZONS[card] < len(days):
                by_day[i].add(j)
        groups = {}
        for i, triggers in by_day.items():
            cells = eligible(days, p, i, np.flatnonzero(mask[i]), card)
            controls = thirds(cells, panel.adtv20[i], triggers, quiet(i) if card == "H01_v4" else None)
            for j, members in controls.items():
                groups[i, j] = members
        pools[card, u] = groups
    return Prepared(panel, events, pools, audit)


@dataclass(frozen=True)
class Control:
    entry: int
    release: int
    issuer: int | None  # None locks the entire market basket
    value: float


def paired(events, pools):
    """Pair after admission, including when several events share one pool."""
    rng = np.random.default_rng(SEED)
    picker = np.random.default_rng([SEED, 1])
    sums, observed, counts = np.zeros(DRAWS), np.zeros(DRAWS), np.zeros(DRAWS)
    # Stock groups are chronological. Keep only the last release per issuer.
    # Basket dates are shuffled within quarters, requiring full intervals.
    occupied = [{} for _ in range(DRAWS)]
    baskets = [[] for _ in range(DRAWS)]
    possible = 0
    for key in sorted(events):
        pool = pools.get(key, ())
        if len(pool) < 5:
            continue
        values = events[key]
        needed = min(len(values), len(pool))
        possible += needed
        for draw, held in enumerate(occupied):
            got = 0
            for idx in rng.permutation(len(pool)):
                candidate = pool[idx]
                if candidate.issuer is None:
                    history = baskets[draw]
                    if any(candidate.entry <= b and a <= candidate.release for a, b in history):
                        continue
                    history.append((candidate.entry, candidate.release))
                else:
                    if candidate.entry <= held.get(candidate.issuer, -1):
                        continue
                    held[candidate.issuer] = candidate.release
                sums[draw] += candidate.value
                got += 1
                if got == needed:
                    break
            counts[draw] += got
            if got == len(values):
                observed[draw] += sum(values)
            elif got:
                observed[draw] += picker.choice(values, got, replace=False).sum()
    total = sum(map(len, events.values()))
    unmatched = total - float(counts.mean())
    out = dict(placebo_unmatched=unmatched, placebo_short=possible - float(counts.mean()),
               placebo_p=None, placebo_observed=None, placebo_mean=None)
    if counts.all() and unmatched <= .20 * total:
        null, paired_events = sums / counts, observed / counts
        extreme = np.count_nonzero(np.abs(null) >= np.abs(paired_events) - 1e-12)
        out.update(placebo_p=(1 + extreme) / (1 + DRAWS), placebo_mean=float(null.mean()),
                   placebo_observed=float(np.median(paired_events)))
    return out
