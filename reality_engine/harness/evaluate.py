"""Step 5 outcomes: entry, fill, exit, B5 excess, costs and tax; then the series."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import math
from statistics import median

import numpy as np

from . import step5
from .benchmark import B5Path
from .costs_tax import ROUND_TRIP_COST, sale
from .data import Calendar
from .inference import derive, months_between, newey_west_t
from .splits import DEV, FIT, TUNE, _assign, assign_and_validate_splits


def is_avoid(card_id, settings):
    """Avoid-only variants are scored as cohorts and never bought."""
    family = step5.card_family(card_id)
    if family in ("H06", "H09"):
        return True
    if family == "H01":
        return settings["sign"] == "negative"
    return ((family == "H04" and settings["horizon"] == 30)
            or (family == "H07" and settings["high_low"] == "H" and settings["horizon"] == 20))


def is_gross(card_id, settings):
    """Second-family avoid cohorts: no cost and no tax on either side, per event too."""
    return step5.card_family(card_id) in ("H01", "H06", "H09") and is_avoid(card_id, settings)


class Market:
    """Outcome lookups on a panel. Every figure is cached per cell and period end."""

    def __init__(self, panel, indexes, rules, bands, actions=frozenset()):
        """``actions``: ``{(issuer, day)}`` moving the reference price; the panel's
        price-break file adds its own days."""
        self.panel, self.indexes, self.rules, self.bands = panel, indexes, rules, bands
        self.actions = defaultdict(set)
        for entity, day in actions:
            self.actions[entity].add(day)
        if panel.price_breaks is not None:
            for entity, rows in panel.price_breaks.factors.items():
                self.actions[entity].update(d for d, _ in rows)
        for entity, days in panel.breaks.items():
            self.actions[entity].update(days)
        self.index = {d: i for i, d in enumerate(panel.calendar.days)}
        self._b5, self._b5_return, self._traded, self._raw, self._outcome = {}, {}, {}, {}, {}
        self.b5 = self.benchmark(panel.calendar.days[-1])

    def benchmark(self, end):
        """B5 on the calendar up to ``end``, so liquidation falls at the period's end."""
        if end not in self._b5:
            days = [d for d in self.panel.calendar.days if d <= end]
            self._b5[end] = B5Path(self.indexes, Calendar(days), self.rules)
        return self._b5[end]

    def traded(self, j):
        if j not in self._traded:
            entity = self.panel.entities[j]
            self._traded[j] = self.panel.traded_closes(entity)
            raw = self.panel.raw[:, j]
            self._raw[j] = {self.panel.calendar.days[i]: float(raw[i])
                            for i in np.flatnonzero(np.isfinite(raw) & (raw > 0))}
        return self._traded[j]

    def _previous(self, i, j):
        """Index of the last raw close before ``i``, or ``None``."""
        before = np.flatnonzero(np.isfinite(self.panel.raw[:i, j]) & (self.panel.raw[:i, j] > 0))
        return int(before[-1]) if len(before) else None

    def _circuit_terms(self, i, j):
        """``(previous raw close, adjustment, band, raw factor)`` of session ``i``."""
        p = self.panel
        k, factor = self._previous(i, j), p.price_factor[i, j]
        if k is None or not np.isfinite(factor) or factor <= 0:
            return None
        band = self.bands.get((p.entities[j], p.calendar.days[i]))
        return float(p.raw[k, j]), float(p.price_factor[k, j] / factor), band, float(factor)

    def fill_block(self, i, j):
        """Why the buy at the open of session ``i`` is not filled, or ``None``.

        Only what is known at that open: the previous close, its adjustment
        factor and the day's band. Never the day's own close. The raw open
        follows from the previous factor, so a day with a corporate action
        (no factor known at the open) is not filled.
        """
        p, days = self.panel, self.panel.calendar.days
        k = self._previous(i, j)
        if k is None:
            return "unfilled_locked_at_open"
        if any(days[k] < d <= days[i] for d in self.actions.get(p.entities[j], ())):
            return "unfilled_corporate_action_day"
        factor = float(p.price_factor[k, j])
        if not math.isfinite(factor) or factor <= 0:
            return "unfilled_locked_at_open"
        if step5.opens_at_upper_circuit(float(p.adj_open[i, j]) / factor, float(p.raw[k, j]),
                                        self.bands.get((p.entities[j], days[i]))):
            return "unfilled_locked_at_open"
        return None

    def _at_lower_limit(self, i, j, matrix):
        """Is the adjusted price ``matrix[i, j]`` at or below the day's lower limit?"""
        terms = self._circuit_terms(i, j)
        if terms is None:
            return False
        previous, adjustment, band, factor = terms
        limit = step5.lower_circuit_limit(previous, band, adjustment=adjustment)
        price = float(matrix[i, j]) / factor
        return limit is not None and math.isfinite(price) and price <= limit + 1e-6

    def lower_circuit_sale(self, out, j, period_end):
        """Sensitivity: a locked exit day sells at the next open that is not locked."""
        i = self.index[out["exit_date"]]
        if out["status"] not in ("scheduled", "next_traded") or not self._at_lower_limit(
                i, j, self.panel.adj_close):
            return None
        p = self.panel
        for k in range(i + 1, len(p.calendar.days)):
            if p.calendar.days[k] > period_end:
                break
            if np.isfinite(p.open[k, j]) and p.open[k, j] > 0 and not self._at_lower_limit(k, j, p.adj_open):
                return float(p.open[k, j]), k
        return 0.0, i

    def b5_return(self, entry_i, exit_i):
        key = entry_i, exit_i
        if key not in self._b5_return:
            self._b5_return[key] = self.b5.event_return(entry_i, exit_i)
        return self._b5_return[key]

    def outcome(self, i, j, horizon, period_end, *, at_open=False, gross=False):
        """One entered row, or the reason it was not entered. ``i``: signal session.

        ``at_open``: the scheduled exit is that session's open, not its close.
        ``gross``: excess without cost or tax on either side.
        """
        key = i, j, horizon, period_end, at_open, gross
        if key not in self._outcome:
            self._outcome[key] = self._compute(i, j, horizon, period_end, at_open, gross)
        return self._outcome[key]

    def _compute(self, i, j, horizon, period_end, at_open, gross):
        p, days = self.panel, self.panel.calendar.days
        e = i + 1
        price = float(p.open[e, j])
        if not math.isfinite(price) or price <= 0:
            return "missing_entry_quote"
        entry, scheduled = days[e], days[e + horizon]
        traded, raw = self.traded(j), self._raw[j]
        if at_open:
            traded, raw = self._ending_at_open(traded, raw, e + horizon, j)
        out = step5.position_exit(traded, raw, entry, scheduled, period_end, price,
                                  p.breaks.get(p.entities[j], ()))
        # A break date that is no session takes effect on the next one.
        out["release_date"] = days[bisect_left(days, out["release_date"])]
        b5 = self.b5_return(e, self.index[out["release_date"]])

        def excess(value, sold=out["release_date"], release=None):
            if gross:
                last = self.index[sold] if release is None else release
                return value / price - 1 - float(np.prod(self.b5.factors[e:last + 1]) - 1)
            benchmark = b5 if release is None else self.b5_return(e, release)
            return sale(value / price - 1, entry, sold, self.rules)["net_return"] - benchmark

        later = None if at_open else self.lower_circuit_sale(out, j, period_end)
        lower = excess(out["exit_price"]) if later is None else excess(
            later[0], days[later[1]], later[1])
        return {"i": i, "j": j, "isin": p.actual_isin(i, j), "entry": entry, "scheduled": scheduled,
                "entry_price": price, "exit_date": out["exit_date"], "release_date": out["release_date"],
                "quote_date": out["quote_date"], "exit_price": out["exit_price"],
                "break_date": out["break_date"], "loss_date": out["loss_date"],
                "second_price": out["second_price"], "status": out["status"],
                "net_excess": excess(out["exit_price"]), "second_excess": excess(out["second_price"]),
                "lower_circuit_excess": lower, "locked_exit": later is not None}

    def _ending_at_open(self, traded, raw, x, j):
        """Closes before session ``x``, then its open in place of its close."""
        day, p = self.panel.calendar.days[x], self.panel
        price, factor = float(p.open[x, j]), float(p.price_factor[x, j])
        traded = [(d, v) for d, v in traded if d != day]
        raw = {d: v for d, v in raw.items() if d != day}
        if math.isfinite(price) and price > 0:
            traded = sorted([*traded, (day, price)])
            if math.isfinite(factor) and factor > 0 and math.isfinite(p.adj_open[x, j]):
                raw[day] = float(p.adj_open[x, j]) / factor
        return traded, raw

    def daily(self, row, *, key, cost):
        """``(first session, excess returns)`` of one position against B5, day by day.

        Marks are positive quotes; zero only where ``step5.holding_value``
        states a loss. Costs fall on the entry and release days.
        """
        first, last = self.index[row["entry"]], self.index[row["release_date"]]
        days = self.panel.calendar.days
        closes = self.panel.close[first:last + 1, row["j"]]
        returns = np.zeros(last - first + 1)
        mark = row["entry_price"]
        for n in range(last - first + 1):
            value = step5.holding_value(row, key, days[first + n])
            if value is None:
                value = closes[n] if closes[n] > 0 else math.nan
            if math.isfinite(value) and mark > 0:
                returns[n] = value / mark - 1
                mark = value
        returns[0] -= cost / 2
        returns[-1] -= cost / 2
        return first, returns - (self.b5.factors[first:last + 1] - 1)

    def series(self, rows, spec, *, key="exit_price", cost=ROUND_TRIP_COST):
        """Calendar-time portfolio: ``{month: [sum of daily excess, live days]}``."""
        days = self.panel.calendar.days
        total, count = np.zeros(len(days)), np.zeros(len(days))
        for row in rows:
            first, excess = self.daily(row, key=key, cost=cost)
            total[first:first + len(excess)] += excess
            count[first:first + len(excess)] += 1
        monthly = {m: [0.0, 0] for m in months_between(spec.start, spec.end)}
        for i in np.flatnonzero(count):
            month = days[i].strftime("%Y-%m")
            if month in monthly:
                monthly[month][0] += float(total[i] / count[i])
                monthly[month][1] += 1
        return monthly

    def b5_months(self):
        """``{month: "up" or "down"}`` by B5's own return in the month; zero is down."""
        growth = {}
        for day, factor in zip(self.panel.calendar.days, self.b5.factors):
            month = day.strftime("%Y-%m")
            growth[month] = growth.get(month, 1.0) * float(factor)
        return {m: "up" if g > 1 else "down" for m, g in growth.items()}

    def rows(self, card_id, variant_id, cells, *, data_end, dev, fillable=None, split=None):
        """``{period: [rows]}`` and exclusion counts ``{year: Counter}``.

        ``cells``: ``[(i, j, score, pool_key)]``, or with two more items
        ``(..., end, cap)`` for a block that ends at the open of session ``end``
        and belongs to a period by the session ``cap`` known at its start.
        ``split``: that one period only. ``dev``: the 2021-2025 window.
        Admission order: entry date, then signal strength, then ISIN; no second
        position in a company while one is live. ``fillable``: a dict that gets
        every fillable row per period, without that last rule (for the book).
        """
        settings = step5.variant_settings(card_id, variant_id)
        days, h = self.panel.calendar.days, settings.get("horizon")
        gross = is_gross(card_id, settings)
        blocks = step5.card_family(card_id) == "H06"
        excluded = defaultdict(Counter)
        events = []
        for n, cell in enumerate(cells):
            i = cell[0]
            entry = days[i + 1] if i + 1 < len(days) else None
            if entry is None:
                excluded[days[i].year]["no_entry_session"] += 1
                continue
            # A block belongs to a period by the cap known at its start, never by its realized end.
            last = cell[5] if blocks else i + 1 + h
            exit_d = days[last] if last < len(days) else None
            events.append({"row_id": n, "forecast_date": days[i], "entry_date": entry,
                           "exit_date": exit_d, "cell": cell})
        if blocks:
            specs = [step5.dev_period(card_id)] if dev else step5.periods(card_id, data_end)
            assigned = _assign(events, specs, self.panel.calendar)
        else:
            assigned = assign_and_validate_splits(events, card_id, variant_id=variant_id,
                                                  calendar=self.panel.calendar, data_end=data_end, dev=dev)
        for reason, rows in assigned["excluded"].items():
            for row in rows:
                excluded[row["forecast_date"].year][reason] += 1
        ends = {sp.name: sp.end for sp in assigned["specs"]}
        long_leg = not is_avoid(card_id, settings)
        out = {}
        for name in ([split] if split else [DEV] if dev else [FIT, TUNE]):
            out[name], live_until = [], {}
            ordered = sorted((e["cell"] for e in assigned["splits"][name]),
                             key=lambda c: (c[0], -c[2], str(self.panel.actual_isin(c[0], c[1]))))
            for i, j, score, key, *block_end in ordered:
                live = j in live_until and live_until[j] >= days[i + 1]
                if live:
                    excluded[days[i].year]["already_live"] += 1
                    if fillable is None:
                        continue
                block = self.fill_block(i + 1, j) if long_leg else None
                if blocks:  # a later postponement cannot run past the period
                    last = bisect_right(days, ends[name]) - 1  # an open block is closed there
                    x = last if block_end[0] is None else min(block_end[0], last)
                    row = block or self.outcome(i, j, x - i - 1, ends[name], at_open=True, gross=gross)
                else:
                    row = block or self.outcome(i, j, h, ends[name], gross=gross)
                if isinstance(row, str):
                    if not live:
                        excluded[days[i].year][row] += 1
                    continue
                row = {**row, "score": score, "pool": key, "long_leg": long_leg}
                if fillable is not None:
                    fillable.setdefault(name, []).append(row)
                if not live:
                    live_until[j] = row["release_date"]
                    out[name].append(row)
        return out, excluded


def _mean(values):
    return sum(values) / len(values) if values else None


def non_overlapping(rows, horizon):
    """Described only, for horizons above a month: cohorts (one entry date each)
    taken so that no two overlap, their mean net excess and its t."""
    if horizon <= 21:
        return None
    cohorts = defaultdict(list)
    for row in rows:
        cohorts[row["entry"]].append(row)
    means, free_from = [], None
    for entry in sorted(cohorts):
        if free_from is None or entry > free_from:
            means.append(_mean([r["net_excess"] for r in cohorts[entry]]))
            free_from = max(r["scheduled"] for r in cohorts[entry])
    return {"cohorts": len(means), "mean": _mean(means), "t": newey_west_t(means, lag=0)}


def statistics(market, card_id, variant_id, split, rows, spec):
    """One ledger row of one split (without placebo, book and gates)."""
    settings = step5.variant_settings(card_id, variant_id)
    # An avoid-only cohort is measured without costs: costs alone must not "prove" avoidance.
    cost = 0.0 if is_avoid(card_id, settings) else ROUND_TRIP_COST
    monthly = market.series(rows, spec, cost=cost)
    second = market.series(rows, spec, key="second_price", cost=cost)
    regime = market.b5_months()
    live = {m: v[0] for m, v in monthly.items() if v[1]}
    years = sorted({m[:4] for m in monthly})
    per_year = {y: _mean([v for m, v in live.items() if m.startswith(y)]) for y in years}
    regimes = {side: [v for m, v in live.items() if regime[m] == side] for side in ("up", "down")}
    events = [r["net_excess"] for r in rows]
    return {"variant_id": variant_id, "params": settings, "n_events": len(rows),
            "exit_status": dict(Counter(r["status"] for r in rows)),
            "monthly": monthly,
            **derive(split, monthly, len(rows), step5.wild_block(card_id, settings)),
            "non_overlapping": non_overlapping(rows, settings.get("horizon", 0)),
            "mean_monthly_excess_second": _mean([v[0] for v in second.values()]),
            "mean_net_excess": _mean(events),
            "median_net_excess": median(events) if events else None,
            "mean_net_excess_second": _mean([r["second_excess"] for r in rows]),
            "mean_net_excess_lower_circuit": _mean([r["lower_circuit_excess"] for r in rows]),
            "locked_exit_days": sum(r["locked_exit"] for r in rows),
            "per_year": per_year,
            "regimes": {k: {"months": len(v), "mean": _mean(v)} for k, v in regimes.items()}}


def placebo(market, card_id, settings, rows, pools, *, period_end, draws=499, seed=20261225,
            min_pool=1, max_unmatched=None):
    """Same number of names from the same pools, through the same evaluator and
    the same admission: the signal cooldown (H05, H07) and no second position in
    a company while one is live, within each draw.

    Statistic: mean net excess per event. Events and controls are paired after
    admission, in each draw: a pool that admits ``g`` controls stands against
    exactly ``g`` of its events, drawn without replacement and blind to returns
    (stream ``[seed, 1]``); the rest are left out of both sides. The p-value
    compares the two means of the same draw; ``placebo_observed`` is the median
    of the paired event means, so it is one that was really drawn. ``unmatched`` is the mean number left out per draw, ``short`` the part
    of it that admission caused. A pool of fewer than ``min_pool`` gives no
    control; above ``max_unmatched`` as a share of the events there is no
    placebo result (the gate is then insufficient).
    """
    family, long_leg = step5.card_family(card_id), not is_avoid(card_id, settings)
    gross, blocks = is_gross(card_id, settings), family == "H06"
    cooldown = settings["horizon"] if family in ("H05", "H07", "H09") else 0
    days = market.panel.calendar.days
    spec = step5.dev_period(card_id)

    def pool_values(key):
        found = []
        # A block pool's key names its end session: controls span the same sessions.
        for i, j in pools.get(key, ()):
            horizon = key[1] - i - 1 if blocks else settings["horizon"]
            if blocks:
                horizon = min(key[1], bisect_right(days, period_end) - 1) - i - 1
            if i + 1 + horizon >= len(days) or days[i] < spec.start or days[i + 1 + horizon] > period_end:
                continue
            if long_leg and market.fill_block(i + 1, j):
                continue
            row = market.outcome(i, j, horizon, period_end,
                                 **({"at_open": blocks, "gross": gross} if gross else {}))
            if not isinstance(row, str):
                found.append((i, int(j), market.index[row["release_date"]], row["net_excess"]))
        return found

    grouped = defaultdict(list)
    for row in rows:
        grouped[row["pool"]].append(row["net_excess"])
    rng = np.random.default_rng(seed)
    picker = np.random.default_rng([seed, 1])  # which events are paired
    held = [defaultdict(list) for _ in range(draws)]
    sums, counts, paired = np.zeros(draws), np.zeros(draws), np.zeros(draws)
    total = 0
    for key in sorted(grouped):  # pool keys start with their date, so this is time order
        pool = pool_values(key)
        k = min(len(grouped[key]), len(pool)) if len(pool) >= min_pool else 0
        if not k:
            continue
        for d in range(draws):
            taken, got = held[d], 0
            for n in rng.permutation(len(pool)):
                i, j, release, value = pool[n]
                if any(abs(i - a) <= cooldown or (i + 1 <= end and a + 1 <= release)
                       for a, end in taken[j]):
                    continue
                taken[j].append((i, release))
                sums[d] += value
                counts[d] += 1
                got += 1
                if got == k:
                    break
            values = grouped[key]
            if got < len(values):
                values = [values[n] for n in picker.choice(len(values), got, replace=False)]
            paired[d] += sum(values)
        total += k
    unmatched = len(rows) - float(counts.mean())
    too_few = max_unmatched is not None and unmatched > max_unmatched * len(rows)
    if too_few or not total or not counts.all():
        return {"placebo_p": None, "placebo_mean": None, "placebo_observed": None,
                "placebo_unmatched": unmatched, "placebo_short": None}
    means, seen = sums / counts, paired / counts
    return {"placebo_p": float((1 + (np.abs(means) >= np.abs(seen) - 1e-12).sum()) / (1 + draws)),
            "placebo_mean": float(means.mean()), "placebo_observed": float(np.median(seen)),
            "placebo_unmatched": unmatched, "placebo_short": float(total - counts.mean())}
