"""Expanding monthly baseline replay. Pure functions, no snapshot access or scoring."""
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from dataclasses import dataclass
from itertools import groupby
from math import isfinite

from .baseline_split import DEFAULT_REGISTRY, PHASES, Freeze, partition, phase
from .baseline_inputs import (
    START, STOP, HORIZONS, INDEX_NAMES, Features, Sessions, barriers, index_for, universe, local, month, priced, shift,
)

METHODS = ("pool", "sector", "sector_vol", "own")


@dataclass(frozen=True)
class Origin:
    features: Features
    seal: datetime
    horizon: str
    event: str
    benchmark: str | None = None
    calendar_known: datetime | None = None

    @property
    def key(self):
        return self.features.isin, self.horizon, self.event


@dataclass(frozen=True)
class Observation:
    origin: Origin
    start: datetime
    end: datetime
    available: datetime
    value: float  # percent for D1/D5, percentage points for 6M/12M


def validate(o):
    if o.horizon not in HORIZONS or not o.event or not o.features.isin:
        raise ValueError("invalid forecast identity")
    if not START <= local(o.seal) < STOP or local(o.features.cutoff) >= o.seal:
        raise ValueError("invalid replay time")
    if o.horizon.startswith("D"):
        if o.calendar_known is None or local(o.calendar_known) > o.seal:
            raise ValueError("calendar unavailable at seal")
    elif o.benchmark is not None and o.benchmark not in INDEX_NAMES:
        raise ValueError("unknown benchmark")


def horizon_origins(calendar: Sessions, close, members, series):
    """Seal just before a month-end close, using only the previous session."""

    if close not in calendar.month_ends():
        raise ValueError("not a replay month end")
    i = bisect_left(calendar.closes, close)
    if i < 5:
        raise ValueError("incomplete prior sessions")
    cutoff = calendar.closes[i-1]
    seal = close - timedelta(microseconds=1)
    index = index_for(calendar, seal, series)
    for f in universe(calendar, cutoff, members).values():
        for h in ("6M", "12M"):
            yield Origin(f, seal, h, local(close).date().isoformat(), index)


def results_origins(features, seal, period_end, calendar_known):
    """Input comes from a dated calendar. No actual release time is used here."""
    for h in ("D1", "D5"):
        o = Origin(features, seal, h, period_end.isoformat(), calendar_known=calendar_known)
        validate(o)
        yield o


def resolve(calendar, o, anchor, available_at, stock_pct, index_pct=None):
    """Join externally verified total returns to a replay origin, never to a live seal."""
    validate(o)
    start, end = calendar.window(o.horizon, anchor)
    if o.features.exclusion or o.seal >= start or local(available_at) < end:
        raise ValueError("ineligible, late or premature")
    if o.horizon in ("6M", "12M"):
        if (not o.benchmark or o.event != local(start).date().isoformat()
                or month(o.seal) != month(start) or index_pct is None):
            raise ValueError("incomplete excess target")
        value = stock_pct - index_pct
    else:
        value = stock_pct
    if not isfinite(value):
        raise ValueError("missing or nonfinite return")
    return Observation(o, start, end, available_at, value)


class BlockedReturn(ValueError):
    def __init__(self, reasons):
        self.reasons = reasons
        super().__init__(", ".join(reasons))


def from_levels(calendar: Sessions, o: Origin, anchor: datetime, stock, indices, known_at):
    """Resolve a verified first release or month end using point-in-time TRI levels.

    known_at includes event verification time. A missing/invalid close is pending,
    never a zero or a forward-filled price. No access to post-2026 levels.
    """
    validate(o)
    start, end = calendar.window(o.horizon, anchor)
    if o.seal >= start:
        raise ValueError("void forecast: seal too late")
    if end >= STOP or local(known_at) >= STOP:
        return None
    series = [stock]
    if o.horizon.endswith("M"):
        if o.benchmark is None:
            raise ValueError("missing benchmark")
        series.append(indices.get(o.benchmark, {}))
    timestamps = [end, known_at]
    returns = []
    for bars in series:
        pair = [bars.get(local(t).date()) for t in (start, end)]
        if not all(priced(b, STOP) and b.known < STOP for b in pair):
            return None
        reasons = barriers(*pair)
        if reasons:
            raise BlockedReturn(reasons)
        timestamps.extend(b.known for b in pair)
        returns.append(100 * (pair[1].total_return_level / pair[0].total_return_level - 1))
    return resolve(calendar, o, anchor, max(timestamps), *returns)


def coverage(estimates):
    """One count per forecast opportunity per method, never pooled across methods."""
    counts = Counter()
    for x in estimates:
        f = x.origin.features
        status = ("excluded" if f.exclusion else
                  "abstained" if x.probability is None else "issued")
        counts[(month(x.origin.seal), x.origin.horizon, x.method, status, x.reason)] += 1
    return counts


def folds():
    """Half-open IST months, including cold starts."""
    left = START
    while left < STOP:
        right = datetime.combine(shift(left.date(), 1), left.timetz())
        yield left, right
        left = right


def matured(obs, boundary):
    return (START <= obs.origin.seal < obs.start < obs.end < boundary
            and obs.end <= obs.available < boundary <= STOP)


@dataclass(frozen=True)
class Estimate:
    origin: Origin
    method: str
    group: str | None
    n: int
    issuers: int
    dates: int
    last_available: datetime | None
    probability: float | None
    quantiles: tuple[float, ...] | None
    reason: str
    descriptive_only: bool = True
    own_overlap_pairs: int = 0


def groups(f):
    yield ("pool",)
    if f.sector:
        yield ("sector", f.sector)
        if f.bucket is not None:
            yield ("sector_vol", f.sector, f.bucket)
    yield ("own", f.isin)


def distribution(rows):
    counts = Counter(local(x.origin.seal).date() for x in rows)
    ordered = sorted(rows, key=lambda x: x.value)
    pairs = [(x.value, 1/(len(counts)*counts[local(x.origin.seal).date()])) for x in ordered]
    qs = []
    cum = 0
    for v, w in pairs:
        cum += w
        while len(qs) < 3 and cum + 1e-12 >= (.1, .5, .9)[len(qs)]:
            qs.append(v)
    # Preserve empirical rates except at the endpoints forbidden by the log.
    p = sum(w for v, w in pairs if v > 0)
    if all(v > 0 for v, _ in pairs) or all(v <= 0 for v, _ in pairs):
        p = (sum(v > 0 for v, _ in pairs) + .5)/(len(rows)+1)
    return p, tuple(qs), len(counts), max(x.available for x in rows)


def overlap_pairs(rows):
    """Distinct pairs sharing at least one outcome day, endpoints included."""
    from heapq import heappop, heappush
    ends = []
    total = 0
    for row in sorted(rows, key=lambda x: x.start):
        while ends and ends[0] < local(row.start).date():
            heappop(ends)
        total += len(ends)
        heappush(ends, local(row.end).date())
    return total


def fit_month(history, boundary):
    samples = defaultdict(list)
    for x in history:
        if matured(x, boundary):
            for key in groups(x.origin.features):
                samples[x.origin.horizon, key].append(x)
    fits = {}
    for key, rows in samples.items():
        n = len(rows)
        issuers = len({x.origin.features.isin for x in rows})
        if (n >= 12 if key[1][0] == "own" else n >= 50 and issuers >= 10):
            overlap = overlap_pairs(rows) if key[1][0] == "own" else 0
            fits[key] = (n, issuers, *distribution(rows), overlap)
    return fits


def estimate(o, method, fits):
    f = o.features
    reason = f.exclusion
    if not reason and o.horizon.endswith("M") and not o.benchmark:
        reason = "missing benchmark"
    if not reason:
        order = {"pool": ("pool",), "own": ("own","pool"),
                 "sector": ("sector","pool"), "sector_vol": ("sector_vol","sector","pool")}
        keys = {k[0]:k for k in groups(f)}
        for name in order[method]:
            choice = fits.get((o.horizon, keys.get(name)))
            if choice:
                n, issuers, p, qs, dates, last, overlap = choice
                return Estimate(o, method, name, n, issuers, dates, last, p, qs,
                                "" if name == method else "missing feature or sparse group",
                                own_overlap_pairs=overlap)
    return Estimate(o, method, None, 0, 0, 0, None, None, None, reason or "cold start")


@dataclass(frozen=True)
class Replay:
    forecasts: tuple
    scorable: dict
    reports: dict

    def __iter__(self):
        return iter(self.forecasts)

    def print_report(self, stream):
        import json
        print(json.dumps(self.reports, sort_keys=True), file=stream)


def replay(origins, observations, *, cutoff=None, freeze: Freeze | None = None):
    """Validate the whole batch before any forecasts or scores can be returned."""
    if freeze is not None and cutoff is None:
        raise ValueError("final replay needs explicit verified data cutoff")
    if cutoff is None:
        cutoff = STOP - timedelta(microseconds=1)
    cutoff = local(cutoff)
    first = {}
    for o in origins:
        validate(o)
        if o.seal > cutoff:
            raise ValueError("origin after data cutoff")
        existing = first.get(o.key)
        if existing is None or o.seal < existing.seal:
            first[o.key] = o
        elif existing.seal == o.seal and existing != o:
            raise ValueError("conflicting simultaneous origins")
    history = {}
    for x in observations:
        o = x.origin
        if (first.get(o.key) != o or o.key in history or o.features.exclusion
                or (o.horizon.endswith("M") and not o.benchmark)
                or not isfinite(x.value) or not o.seal < local(x.start) < local(x.end) <= local(x.available)):
            raise ValueError("invalid, duplicate or revised training observation")
        history[o.key] = x
    reports, scorable = {}, {}
    final = any(phase(o) == "final" for o in first.values())
    if final and freeze is None:
        raise ValueError("final replay requires frozen method")
    for h in HORIZONS:
        members = [o for o in first.values() if o.horizon == h]
        if not members:
            continue
        parts, report = partition(h, members,
                                  (x for x in history.values() if x.origin.horizon == h), cutoff,
                                  freeze.registry if freeze else DEFAULT_REGISTRY)
        if any(phase(o) == "final" for o in members):
            if not all(parts[n] for n in PHASES):
                raise ValueError("incomplete final evaluation")
            report["method_hash"] = freeze.digest
        report["excluded"] = dict(Counter(o.features.exclusion for o in members if o.features.exclusion))
        reports[h] = report
        scorable[h] = {n: tuple(parts[n]) for n in PHASES}
    if final:
        if {h for h in reports if "method_hash" in reports[h]} != set(HORIZONS):
            raise ValueError("final requires all four horizons")
        methods = freeze.reserve()
    else:
        methods = METHODS
    ordered = sorted((o for o in first.values() if phase(o)), key=lambda o: (o.seal, o.key))
    allowed = [x for split in scorable.values() for rows in split.values() for x in rows]
    forecasts = []
    for boundary, batch in groupby(ordered, key=lambda o: month(o.seal)):
        fits = fit_month(allowed, boundary)
        for o in batch:
            for method in methods:
                forecasts.append(estimate(o, method, fits))
    for h, report in reports.items():
        report["max_own_overlap_pairs"] = max(
            (x.own_overlap_pairs for x in forecasts if x.origin.horizon == h), default=0)
    for (fold, h, method, status, reason), n in coverage(forecasts).items():
        reports[h].setdefault("coverage", []).append({
            "month": fold.date().isoformat(), "method": method, "status": status,
            "reason": reason, "count": n,
        })
    return Replay(tuple(forecasts), scorable, reports)
