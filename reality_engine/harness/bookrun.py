"""The cash book of one long variant, run twice: main figures and second values."""
from bisect import bisect_right
import math

import numpy as np

from .adapter import ADTV
from .book import run_book
from .data import Calendar
from .step5 import holding_value

MAX_POSITIONS = 15
ZERO = 1e-9  # an executable stand-in for a worthless holding


class _Quotes:
    def __init__(self, panel):
        self.panel = panel
        self.index = {d: i for i, d in enumerate(panel.calendar.days)}

    def get(self, key, default=None):
        j, day = key
        i = self.index.get(day)
        if i is None:
            return default
        return {"open": self.panel.open[i, j], "close": self.panel.close[i, j]}


def _marks(row, key, days):
    """Quotes of one held position after its last real one: valuation and the
    final sale only, never an open to trade at."""
    if row["status"] not in ("price_break", "last_price"):
        return {}
    return {d: {"open": math.nan, "close": max(holding_value(row, key, d), ZERO)}
            for d in days[bisect_right(days, row["quote_date"]):bisect_right(days, row["release_date"])]}


class _Adtv:
    def __init__(self, panel):
        self.inner, self.panel = ADTV(panel), panel

    def get(self, key, default=0.0):
        j, day = key
        return self.inner.get((self.panel.entities[j], day), default)


def _sharpe(navs):
    r = np.diff(navs) / navs[:-1]
    sd = r.std(ddof=1) if len(r) > 1 else 0.0
    return float(r.mean() / sd * math.sqrt(252)) if sd > 0 else None


def book_stops(market, rows, *, first_day, last_day):
    """Both stop bases from one run: ``{basis: {"main": ..., "second": ...}}``."""
    return {stop: book(market, rows, first_day=first_day, last_day=last_day, stop=stop, rebase=True)
            for stop in ("absolute", "relative_b5")}


def book(market, rows, *, first_day, last_day, stop="absolute", rebase=False):
    """``{"main": ..., "second": ...}`` of one variant over one period.

    ``rows``: every fillable signal. Only what the book holds blocks a later
    signal of the same company.
    """
    panel = market.panel
    days = [d for d in panel.calendar.days if d <= last_day]
    calendar = Calendar(days)
    nav = market.benchmark(last_day).book_nav()[0]
    if rebase:  # B5 is 1 at the last session before the period, as the strategy is
        base = nav[max(d for d in nav if d < first_day)] if any(d < first_day for d in nav) else 1.0
        nav = {d: v / base for d, v in nav.items()}
    out = {}
    for name, key in (("main", "exit_price"), ("second", "second_price")):
        events = [{"entry": r["entry"], "exit": r["release_date"], "isin": r["j"],
                   "rank": (-r["score"], str(r["isin"])), "marks": _marks(r, key, days)}
                  for r in rows if r["long_leg"]]
        result = run_book(events, calendar, _Quotes(panel), _Adtv(panel), market.rules,
                          nav, first_day=first_day, last_day=last_day, max_positions=MAX_POSITIONS,
                          stop=stop)
        path = np.array([p["allocation_nav"] for p in result["nav"]])
        bench = np.array([p["b5_unit_nav"] for p in result["nav"]])
        out[name] = {"excess_cagr": result["excess_cagr"], "sharpe": _sharpe(path),
                     "b5_sharpe": _sharpe(bench), "max_drawdown": result["max_drawdown"],
                     "kill_date": str(result["kill_date"]) if result["kill_date"] else None,
                     "unresolved_holdings": len(result["unresolved_holdings"]),
                     "skipped": result["skipped"]}
    return out
