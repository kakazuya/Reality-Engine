"""Development scoring kernel for prepared third-family inputs. No I/O or final run."""
from collections import Counter, defaultdict
from datetime import date
from statistics import fmean, median

from . import bookrun, gates, inference, matching_f3 as match, signals_f3, splits, step5
from .costs_tax import ROUND_TRIP_COST
from .splits import DEV, FIT, TUNE

PERIODS = {
    FIT: splits.SplitSpec(FIT, step5.DATA_START, date(2024, 12, 31)),
    TUNE: splits.SplitSpec(TUNE, date(2025, 1, 1), step5.DEV_END),
    DEV: splits.SplitSpec(DEV, step5.DATA_START, step5.DEV_END),
}


def variant_id(card, universe):
    prefix = "U2" if card in ("H03_v2", "H05_v2") else "U"
    return f"{card}|{prefix}_10cr_{universe}|{signals_f3.HORIZONS[card]}"


GRID = {variant_id(c, u): (c, u) for c in signals_f3.HORIZONS for u in ("covered", "all")}


def _fill(market, i, members, horizon, end, excluded):
    """Never replace an unfillable member with a lower-ranked stock."""
    filled = []
    for j in members:
        reason = market.fill_block(i + 1, j)
        row = reason or market.outcome(i, j, horizon, end)
        if isinstance(row, str):
            excluded[row] += 1
        else:
            filled.append(row)
    return filled


def admit(market, card, hits):
    """A stock event has one leg. A basket keeps its last actual release as the lock."""
    cal = market.panel.calendar
    days = cal.days
    if days[-1] > step5.DEV_END:
        raise ValueError("2026 is sealed")
    h = signals_f3.HORIZONS[card]
    events = []
    for rank, (i, members) in enumerate(hits):
        if not 0 <= i < len(days) or not members or len(set(members)) != len(members):
            raise ValueError("invalid event")
        if len(members) > (15 if card == match.BASKET else 1):
            raise ValueError("wrong number of event legs")
        events.append(dict(row_id=rank, i=i, members=members, forecast_date=days[i],
                           entry_date=days[i+1] if i+1 < len(days) else None,
                           exit_date=days[i+1+h] if i+1+h < len(days) else None))
    separate = splits._assign(events, [PERIODS[FIT], PERIODS[TUNE]], cal, h)
    pooled = splits._assign(events, [PERIODS[DEV]], cal, h)
    audit = dict(split=separate["audit"], pooled=pooled["audit"], exclusions={})
    admitted, book_rows = {}, []
    for split, group in {**separate["splits"], **pooled["splits"]}.items():
        admitted[split] = []
        lock = {}
        excluded = defaultdict(Counter)
        # scan orders each signal date by score and ISIN. Preserve that order
        # in the book without using any realised figure as a tie-breaker.
        for event in sorted(group, key=lambda e: e["i"]):
            i, members = event["i"], event["members"]
            key = None if card == match.BASKET else members[0]
            counts = excluded[days[i].year]
            busy = i + 1 <= lock.get(key, -1)
            if busy:
                counts["occupied"] += 1
                if split != DEV or key is None:
                    continue
            legs = _fill(market, i, members, h, PERIODS[split].end, counts)
            if split == DEV:
                for n, leg in enumerate(legs):
                    book_rows.append(dict(leg, score=-(16 * event["row_id"] + n), long_leg=True))
            if legs and not busy:
                admitted[split].append(legs)
                lock[key] = max(market.index[r["release_date"]] for r in legs)
        audit["exclusions"][split] = {y: dict(v) for y, v in excluded.items()}
    return admitted, book_rows, audit


def _event_mean(legs, field="net_excess"):
    return fmean(r[field] for r in legs)


def placebo(market, card, events, pools):
    """Same-session stock controls or same-quarter non-trigger basket dates."""
    grouped, choices = defaultdict(list), {}
    h = signals_f3.HORIZONS[card]
    days = market.panel.calendar.days
    basket = card == match.BASKET
    excluded = Counter()
    for legs in events:
        i, j = legs[0]["i"], legs[0]["j"]
        if basket:
            key = match.quarter(days[i])
            candidates = pools.get(key, ())
        else:
            members = pools[i, j]
            key = i, members
            candidates = ((i, (name,)) for name in members)
        grouped[key].append(_event_mean(legs))
        if key in choices:
            continue
        controls = choices[key] = []
        for t, names in candidates:
            filled = _fill(market, t, names, h, step5.DEV_END, excluded)
            if filled:
                release = max(market.index[r["release_date"]] for r in filled)
                controls.append(match.Control(t+1, release, None if basket else names[0], _event_mean(filled)))
    return {**match.paired(grouped, choices), "control_exclusions": dict(excluded)}


def _mean(values):
    return fmean(values) if values else None


def statistics(market, vid, split, events):
    legs = [r for event in events for r in event]
    spec = PERIODS[split]
    monthly = market.series(legs, spec)
    second = market.series(legs, spec, key="second_price")
    stress = market.series(legs, spec, cost=.005)
    regime = market.b5_months()
    live = {m: x for m, (x, n) in monthly.items() if n}
    years = {m[:4] for m in monthly}
    by_side = {k: [x for m, x in live.items() if regime[m] == k] for k in ("up", "down")}
    values = [_event_mean(e) for e in events]
    return dict(
        variant_id=vid, n_events=len(events), monthly=monthly,
        **inference.derive(split, monthly, len(events), wild_block=1),
        per_year={y: _mean([x for m, x in live.items() if m.startswith(y)]) for y in sorted(years)},
        regimes={k: dict(months=len(v), mean=_mean(v)) for k, v in by_side.items()},
        mean_net_excess=_mean(values), median_net_excess=median(values) if values else None,
        mean_net_excess_second=_mean([_event_mean(e, "second_excess") for e in events]),
        mean_net_excess_lower_circuit=_mean([_event_mean(e, "lower_circuit_excess") for e in events]),
        mean_monthly_excess_second=fmean(x for x, _ in second.values()),
        # Descriptive only. Keep B5, sell-date tax and the registered gates unchanged.
        mean_net_excess_50bp=_mean([v - (.005 - ROUND_TRIP_COST) for v in values]),
        mean_monthly_excess_50bp=fmean(x for x, _ in stress.values()),
        exit_status=dict(Counter(r["status"] for r in legs)),
        locked_exit_days=sum(r["locked_exit"] for r in legs))


def _score(market, prepared):
    """All ten grids from a caller-supplied Market. No path, ledger or seal access."""
    if market.panel is not prepared.panel:
        raise ValueError("different panel for signals and scoring")
    out = {}
    for vid, (card, u) in GRID.items():
        rows, fillable, audit = admit(market, card, prepared.events[card, u])
        grid = out[vid] = {s: statistics(market, vid, s, events) for s, events in rows.items()}
        dev = grid[DEV]
        dev["audit"] = {**audit, "preflight": prepared.audit}
        dev.update(placebo(market, card, rows[DEV], prepared.pools[card, u]))
        dev["book"] = bookrun.book(market, fillable, first_day=step5.DATA_START, last_day=step5.DEV_END,
                                   stop="relative_b5", rebase=True) if fillable else None
        dev["gates"] = gates.development_gates(dev, grid[FIT], grid[TUNE], avoid=False)
        if any(r["state"] != "ok" for r in grid.values()):
            dev["state"], dev["p"] = "insufficient", 1.
    return out
