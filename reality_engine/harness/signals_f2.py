"""Signals of the second family: H01_v3, H06_v2 and H09 (H09 is H07's lower-hit code).

Release times come only from ``research.first_release.release_window``. A
filing, a notice or a release row counts from the moment it was public; nothing
here reads a price after the signal session.
"""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
import re
from statistics import stdev

import numpy as np

from . import signals, step5
from .cards.h01_pead import quarter_back
from .data import IST, as_date
from ..research.first_release import build_index, parse_ist, release_window

# The results-meeting rule of results_calendar.py.
RESULT_MEETING = re.compile(r"financial result|unaudited.*result|audited.*result|quarterly.*result|"
                            r"half.?yearly.*result")
LATE = {"late_1530": (time(15, 30), 0.75), "late_2100": (time(21, 0), 0.50)}
RELEASE_COLUMNS = ("entity_id", "isin", "period_end", "not_before", "public_by", "state", "known_at")
WINDOW = 21
QUIET_SESSIONS = 10


def releases_of(connection):
    """The release table of a development file."""
    rows = connection.execute(f"SELECT {','.join(RELEASE_COLUMNS)} FROM first_release").fetchall()
    return [dict(zip(RELEASE_COLUMNS, r)) for r in rows]


def _open_of(calendar, i):
    return datetime.combine(calendar.days[i], step5.MARKET_OPEN_IST, tzinfo=IST)


def _utc(stamp):
    return stamp.replace(tzinfo=timezone.utc).astimezone(IST)


class _Universe:
    """Universe cells whose 21-session window is usable, and why an event is not one."""

    def __init__(self, panel, universe):
        self.universe = universe
        self.masks = signals.window_masks(panel, WINDOW)
        self.ok = universe.copy()
        for mask in self.masks.values():
            self.ok &= ~mask

    def why_not(self, i, j):
        if not self.universe[i, j]:
            return "outside_universe"
        return next((name for name, mask in self.masks.items() if mask[i, j]), None)


# ------------------------------------------------------------------ H01_v3

def h01_filings(connection):
    """``{issuer: [filing]}`` in order of publication; values checked against the facts."""
    rows = connection.execute("""
        WITH facts AS (
          SELECT file, concept, CASE WHEN count(*)=1 THEN max(value) END AS value
          FROM results_facts WHERE context='OneD' AND period_kind='quarter' AND unit='INR'
          GROUP BY file, concept),
        master AS (SELECT DISTINCT isin, issuer FROM security_master)
        SELECT m.issuer, f.known_at_utc, k.taxonomy, k.consolidated, f.period_start, f.period_end,
          CASE WHEN p.value=k.ProfitLossForPeriod THEN p.value END,
          CASE WHEN r.value=k.RevenueFromOperations THEN r.value END,
          CASE WHEN n.value=k.InterestEarned THEN n.value END
        FROM results_key k JOIN results_filings f ON f.file=k.file
        JOIN master m ON m.isin=f.trading_isin
        LEFT JOIN facts p ON p.file=k.file AND p.concept='ProfitLossForPeriod'
        LEFT JOIN facts r ON r.file=k.file AND r.concept='RevenueFromOperations'
        LEFT JOIN facts n ON n.file=k.file AND n.concept='InterestEarned'
        WHERE f.status='ok' AND f.same_issuer=1 AND f.known_at_precision='second'
          AND f.known_at_utc IS NOT NULL
        ORDER BY f.known_at_utc, k.file""").fetchall()
    out, audit = defaultdict(list), Counter()
    for issuer, known, taxonomy, basis, start, end, pat, revenue, interest in rows:
        q = as_date(end) if end else None
        if (q is None or quarter_back(q, 0) is None or not start
                or not 80 <= (q - as_date(start)).days <= 100):
            audit["not_a_quarter_filing"] += 1
            continue
        if not basis:
            audit["no_basis"] += 1
            continue
        out[issuer].append({"known": _utc(known), "period_end": q, "bank": taxonomy == "BANKING",
                            "basis": "Consolidated" if basis == "Consolidated" else "Standalone",
                            "PAT": pat, "RevenueFromOperations": revenue, "InterestEarned": interest})
    return dict(out), audit


def surprise(filings, q, measure, decided):
    """``(SUE, None)`` from filings public before ``decided``, or ``(None, reason)``.

    Basis: consolidated if this quarter's consolidated filing is public by then,
    else standalone; all 13 quarters in that basis, each from its first filing.
    """
    known = [f for f in filings if f["known"] < decided]
    basis = ("Consolidated" if any(f["period_end"] == q and f["basis"] == "Consolidated" for f in known)
             else "Standalone")
    first = {}
    for f in known:  # already in order of publication
        if f["basis"] == basis:
            first.setdefault(f["period_end"], f)
    quarters = [quarter_back(q, k) for k in range(13)]
    if any(x not in first for x in quarters):
        return None, "short_history_13_quarters_same_basis"
    field = "PAT"
    if measure == "revenue":
        field = "InterestEarned" if any(f["bank"] for f in known) else "RevenueFromOperations"
    values = [first[x][field] for x in quarters]
    if any(v is None or not np.isfinite(v) for v in values):
        return None, "missing_or_unvalidated_measure"
    spread = stdev(values[k] - values[k + 4] for k in range(1, 9))
    if not spread > 0:
        return None, "zero_dispersion"
    return (values[0] - values[4]) / spread, None


def in_force(notices):
    """``[(public from, replaced from or None, meeting date)]`` of one issuer-quarter."""
    ordered = sorted(notices)
    return [(known, ordered[n + 1][0] if n + 1 < len(ordered) else None, day)
            for n, (known, day) in enumerate(ordered)]


def quiet_companies(panel, releases, filings, notices):
    """``quiet(i) -> mask`` of companies that can be a control on entry ``i+1``.

    Excluded, using only what was public at that open: a results release
    (``public_by``, or first structured figures of a quarter) within the 10
    sessions up to it, and a results meeting dated from the signal day to the
    entry day by the latest notice of its issuer and quarter.
    """
    calendar = panel.calendar
    public = defaultdict(set)
    for row in releases:
        if row["public_by"] and row["known_at"]:
            stamp = max(parse_ist(row["public_by"])[0], parse_ist(row["known_at"])[0])
            public[row["entity_id"]].add(stamp)
    for entity, found in filings.items():
        first = {}
        for f in found:
            first.setdefault(f["period_end"], f["known"])
        public[entity].update(first.values())
    public = {e: sorted(v) for e, v in public.items() if e in panel.col}
    meetings = defaultdict(list)  # meeting day -> (public from, replaced from, company)
    for (entity, _), found in notices.items():
        if entity in panel.col:
            for known, replaced, day in in_force(found):
                meetings[day].append((known, replaced, panel.col[entity]))

    cache = {}

    def quiet(i):
        if i not in cache:
            opened = _open_of(calendar, i + 1)
            since = _open_of(calendar, max(i + 1 - QUIET_SESSIONS, 0))
            mask = np.ones(len(panel.entities), dtype=bool)
            for entity, stamps in public.items():
                k = bisect_left(stamps, since)
                if k < len(stamps) and stamps[k] < opened:
                    mask[panel.col[entity]] = False
            day = calendar.days[i]
            while day <= calendar.days[i + 1]:
                for known, replaced, j in meetings.get(day, ()):
                    if known < opened and not (replaced and replaced < opened):
                        mask[j] = False
                day += timedelta(1)
            cache[i] = mask
        return cache[i]

    return quiet


def h01(card_id, panel, universes, connection, releases):
    calendar = panel.calendar
    index = {d: i for i, d in enumerate(calendar.days)}
    table = build_index(releases)
    filings, audit = h01_filings(connection)
    early = defaultdict(Counter)
    events = []  # (signal index, issuer, quarter, decision time)
    for entity, found in filings.items():
        figures = {}
        for f in found:
            figures.setdefault(f["period_end"], f["known"])
        for q, out_at in figures.items():
            if out_at.year < step5.DATA_START.year:
                continue
            row = release_window(entity, q, table=table)
            if row is None:
                early[out_at.year]["no_release_row"] += 1
                continue
            if row["state"] != "usable":
                early[out_at.year][f"release_state_{row['state']}"] += 1
                continue
            day = step5.first_open_after(calendar, max(parse_ist(row["public_by"])[0], out_at))
            if day is None:
                early[out_at.year]["no_entry_session"] += 1
                continue
            i = index[day] - 1
            if i < 0 or calendar.days[i] < step5.DATA_START:
                continue
            decided = _open_of(calendar, i + 1)
            if parse_ist(row["known_at"])[0] >= decided:
                early[calendar.days[i].year]["release_known_at_not_before_entry"] += 1
                continue
            events.append((i, entity, q, decided))
    events.sort(key=lambda e: (e[0], e[1], e[2]))
    quiet = quiet_companies(panel, releases, filings, results_notices(connection)[0])
    out, cache, sue, parts_of = {}, {}, {}, {}
    for vid, s in step5.variants(card_id):
        v = out[vid] = signals._Variant()
        name = s["universe"]
        if name not in cache:
            cache[name] = _Universe(panel, signals._universe(universes, name))
        held = cache[name]
        for year, counts in early.items():
            v.excluded[year].update(counts)
        v.excluded[0].update(audit)  # year 0: whole file, left out before any quarter is formed
        for i, entity, q, decided in events:
            year = calendar.days[i].year
            j = panel.col.get(entity)
            reason = "no_price_series" if j is None else held.why_not(i, j)
            if reason:
                v.excluded[year][reason] += 1
                continue
            key = entity, q, s["measure"], decided
            if key not in sue:
                sue[key] = surprise(filings[entity], q, s["measure"], decided)
            value, reason = sue[key]
            if reason:
                v.excluded[year][reason] += 1
                continue
            sign = 1 if s["sign"] == "positive" else -1
            if value * sign <= 0:
                continue
            if (name, i) not in parts_of:
                cells = np.flatnonzero(held.ok[i] & np.isfinite(panel.adtv20[i]))
                parts_of[name, i] = signals._terciles(panel.adtv20[i], cells)
            parts = parts_of[name, i]
            tercile = next((t for t, part in enumerate(parts) if j in part), None)
            if tercile is None:
                v.excluded[year]["no_turnover_for_matching"] += 1
                continue
            if (i, tercile) not in v.pools:
                mask = quiet(i)
                v.pools[i, tercile] = [(i, int(c)) for c in parts[tercile] if mask[c]]
            v.signals.append((i, j, float(value * sign), (i, tercile)))
    return out


# ------------------------------------------------------------------ H06_v2

def results_notices(connection):
    """``{(issuer, quarter end): [(public from, meeting date)]}`` of results meetings."""
    master = dict(connection.execute("SELECT isin,issuer FROM security_master").fetchall())
    history = defaultdict(list)
    for symbol, isin, first, last in connection.execute(
            "SELECT symbol,isin,first_date,last_date FROM symbol_isin_history WHERE exchange='NSE'").fetchall():
        history[symbol].append((as_date(first), as_date(last), master.get(isin)))
    out, audit = defaultdict(set), Counter()
    for symbol, isin, meeting, purpose, text, known in connection.execute("""
            SELECT symbol,isin,meeting_date,purpose,description,known_at_utc FROM board_meetings
            WHERE known_at_precision='second' AND known_at_utc IS NOT NULL""").fetchall():
        if not RESULT_MEETING.search(f"{purpose or ''} {text or ''}".lower()) or not meeting:
            continue
        stamp, day = _utc(known), as_date(meeting)
        found = {e for a, b, e in history.get(symbol, ()) if e and a <= stamp.date() <= b}
        if not found and master.get(isin):
            found = {master[isin]}
        if len(found) != 1:
            audit["notice_unmapped_or_ambiguous"] += 1
            continue
        if stamp.date() >= day:
            audit["notice_not_before_meeting_day"] += 1
            continue
        quarter = 3 * ((day.month - 1) // 3)
        q = (datetime(day.year, quarter + 1, 1) - timedelta(days=1)).date()
        out[next(iter(found)), q].add((stamp, day))
    return {k: sorted(v) for k, v in out.items()}, audit


def h06_block(calendar, notices, row):
    """``(start, end, cap, start notice)`` as sessions, or a reason.

    Start: the first open after the notice, or five sessions before the meeting,
    whichever is later, by the notice in force then. End: the first open after
    ``public_by``, at the latest the 10th session after the meeting day in force.
    ``end`` is ``None`` while the data has not reached it.
    """
    days = calendar.days
    steps = []  # (first open that knows it, meeting index, cap index, notice)
    for known, meeting in notices:
        first = step5.first_open_after(calendar, known)
        if first is None:
            continue
        m = bisect_left(days, meeting)
        cap = bisect_right(days, meeting) + 9
        steps.append((bisect_left(days, first), m, cap, known, meeting))
    start = None
    for n, (seen, m, cap, known, meeting) in enumerate(steps):
        s = max(seen, m - 5)
        replaced = n + 1 < len(steps) and steps[n + 1][0] <= s
        if meeting <= days[-1] and not replaced and s < len(days) and days[s] <= meeting:
            start = s, cap, known
            break
    if start is None:
        return "no_block_before_meeting"
    s, cap, known = start

    def public_at(x):
        return (row is not None and parse_ist(row["public_by"])[0] < _open_of(calendar, x)
                and parse_ist(row["known_at"])[0] < _open_of(calendar, x))

    if public_at(s):
        return "already_public_at_start"
    for x in range(s + 1, len(days)):
        in_force = [step for step in steps if step[0] <= x][-1]
        if public_at(x) or x >= in_force[2]:
            return s, x, cap, known
    return s, None, cap, known


def late_share(releases, q, noticed, since):
    """Share of the last 8 earlier usable releases at or after ``since``; 4 needed."""
    times = []
    for row in releases:  # one issuer's usable rows, by quarter
        public = parse_ist(row["public_by"])[0]
        if (as_date(row["period_end"]) < q and public < noticed
                and parse_ist(row["known_at"])[0] < noticed):
            times.append(public.time())
    times = times[-8:]
    return None if len(times) < 4 else sum(t >= since for t in times) / len(times)


def h06(card_id, panel, universes, connection, releases):
    calendar = panel.calendar
    table = build_index(releases)
    usable = defaultdict(list)
    for row in sorted(releases, key=lambda r: str(r["period_end"])):
        if row["state"] == "usable":
            usable[row["entity_id"]].append(row)
    notices, audit = results_notices(connection)
    early, blocks, pending = defaultdict(Counter), [], []
    for (entity, q), found in sorted(notices.items()):
        j = panel.col.get(entity)
        if j is not None:  # for the controls: the meeting in force at each open
            pending.extend((known, replaced, meeting, j) for known, replaced, meeting in in_force(found))
        block = h06_block(calendar, found, release_window(entity, q, table=table))
        year = found[0][1].year
        if isinstance(block, str):
            early[year][block] += 1
            continue
        s, x, cap, noticed = block
        if x is None:  # still open when the data ends: the evaluator closes it at the period's end
            x = len(calendar.days)
        i = s - 1
        if i < 0 or calendar.days[i] < step5.DATA_START:
            continue
        if j is None:
            early[calendar.days[i].year]["no_price_series"] += 1
            continue
        blocks.append((i, j, x, cap, noticed, q, entity))
    blocks.sort(key=lambda b: (b[0], b[1]))

    def busy(i, x):
        """Companies whose meeting, as known at the open of ``i+1``, falls in ``[i+1, x]``."""
        opened = _open_of(calendar, i + 1)
        # The same last session as the block itself: an open one is closed at the period's end.
        last = calendar.days[min(x, bisect_right(calendar.days, step5.dev_period(card_id).end) - 1)]
        return {j for known, replaced, meeting, j in pending
                if calendar.days[i + 1] <= meeting <= last
                and known < opened and not (replaced and replaced < opened)}

    treated = defaultdict(set)  # a company in the same block is not its own control
    for i, j, x, *_ in blocks:
        treated[i, x].add(j)

    out, cache, pool_cache, busy_cache = {}, {}, {}, {}
    for vid, s in step5.variants(card_id):
        v = out[vid] = signals._Variant()
        name = s["universe"]
        if name not in cache:
            cache[name] = _Universe(panel, signals._universe(universes, name))
        held = cache[name]
        for year, counts in early.items():
            v.excluded[year].update(counts)
        v.excluded[0].update(audit)  # year 0: whole file, notices left out before any block
        for i, j, x, cap, noticed, q, entity in blocks:
            year = calendar.days[i].year
            reason = held.why_not(i, j)
            if reason:
                v.excluded[year][reason] += 1
                continue
            if s["filter"] != "all":
                since, floor = LATE[s["filter"]]
                share = late_share(usable.get(entity, ()), q, noticed, since)
                if share is None or share < floor:
                    v.excluded[year]["late_unknown" if share is None else "not_late"] += 1
                    continue
            if (name, i) not in pool_cache:
                cells = np.flatnonzero(held.ok[i] & np.isfinite(panel.adtv20[i]))
                pool_cache[name, i] = signals._terciles(panel.adtv20[i], cells)
            parts = pool_cache[name, i]
            tercile = next((t for t, part in enumerate(parts) if j in part), None)
            if tercile is None:
                v.excluded[year]["no_turnover_for_matching"] += 1
                continue
            key = i, x, tercile
            if key not in v.pools:
                if (i, x) not in busy_cache:
                    busy_cache[i, x] = busy(i, x) | treated[i, x]
                v.pools[key] = [(i, int(c)) for c in parts[tercile] if int(c) not in busy_cache[i, x]]
            v.signals.append((i, j, 0.0, key, x, cap))
    return out


def build(card_id, panel, universes, connection, releases):
    family = step5.card_family(card_id)
    if family == "H09":
        return signals.build(card_id, panel, universes, connection)
    return {"H01": h01, "H06": h06}[family](card_id, panel, universes, connection, releases)
