"""One inference method for all 56 variants: the calendar-time monthly series.

A series is ``{"YYYY-MM": [excess, live_days]}`` over every month of a split;
a day without a position adds 0. p and t use the months with a live position.
"""
from datetime import date
from functools import lru_cache
import math

import numpy as np

from .stats import student_p

LAG = 3
MIN_LIVE_MONTHS = 24
MIN_TUNE_EVENTS = 30
BLOCK = 3
DRAWS = 1999
SEED = 20261225
WILD_DRAWS = 99_999


def months_between(start, end):
    out, day = [], date(start.year, start.month, 1)
    while day <= end:
        out.append(day.strftime("%Y-%m"))
        day = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return out


def newey_west_t(values, lag=LAG):
    """t of the mean with Bartlett weights; ``None`` when there is no variance."""
    x = np.asarray(values, dtype=float)
    n = len(x)
    if n < 2:
        return None
    u = x - x.mean()
    s = float(u @ u)
    for k in range(1, min(lag, n - 1) + 1):
        s += 2 * (1 - k / (lag + 1)) * float(u[k:] @ u[:-k])
    var = s / n / n
    if var <= 1e-24:
        return None
    return float(x.mean()) / math.sqrt(var)


@lru_cache(maxsize=64)
def _signs(blocks, draws, seed):
    """Rademacher signs ``draws x blocks``; the same for equal shapes."""
    return np.random.default_rng(seed).integers(0, 2, (draws, blocks), dtype=np.int8) * 2 - 1


def wild_p(values, block_ids, *, lag=LAG, draws=WILD_DRAWS, seed=SEED):
    """Two-sided p of the mean's Newey-West t by a wild bootstrap with the null imposed.

    Under a zero mean the residuals are the values themselves; each block of
    months gets one random sign and every draw is studentised like the observed
    t. A draw without variance counts as reaching it.
    """
    x = np.asarray(values, dtype=float)
    observed, n = newey_west_t(x, lag), len(x)
    if observed is None:
        return 1.0
    _, column = np.unique(np.asarray(block_ids), return_inverse=True)
    signs = _signs(int(column.max()) + 1, draws, seed)
    exceed, bar = 0, abs(observed) * (1 - 1e-12)
    for start in range(0, draws, 10_000):
        star = signs[start:start + 10_000][:, column] * x
        mean = star.mean(axis=1)
        u = star - mean[:, None]
        s = np.einsum("ij,ij->i", u, u)
        for k in range(1, min(lag, n - 1) + 1):
            s += 2 * (1 - k / (lag + 1)) * np.einsum("ij,ij->i", u[:, k:], u[:, :-k])
        var = s / n / n
        t = np.where(var > 1e-24, np.abs(mean) / np.sqrt(np.maximum(var, 1e-24)), np.inf)
        exceed += int((t >= bar).sum())
    return (1 + exceed) / (1 + draws)


def t_for_p(p, df):
    """The |t| whose two-sided p is ``p``."""
    low, high = 0.0, 1e3
    for _ in range(100):
        middle = (low + high) / 2
        low, high = (middle, high) if student_p(middle, df) > p else (low, middle)
    return low


def derive(split, monthly, n_events, wild_block=None):
    """The figures a ledger row of this split must carry; nothing else is trusted.

    ``fit`` and ``dev``: insufficient below 24 live months or without variance.
    ``tune`` and the final year have at most 18 months: insufficient below 30
    events (tune), and p stays 1 unless 24 live months exist.

    With ``wild_block`` (second family: months per bootstrap block) ``p`` is the
    larger of the registered p and the wild-bootstrap p; both are returned.
    """
    values = [monthly[m][0] for m in sorted(monthly)]
    live = [monthly[m][0] for m in sorted(monthly) if monthly[m][1] > 0]
    t = newey_west_t(live)  # described whenever defined; p needs 24 live months
    tested = t is not None and len(live) >= MIN_LIVE_MONTHS
    p = student_p(t, len(live) - 1) if tested else 1.0
    both = {}
    if wild_block is not None:
        wild = None
        if tested:
            blocks = [n // wild_block for n, m in enumerate(sorted(monthly)) if monthly[m][1] > 0]
            wild = wild_p(live, blocks)
        both = {"p_registered": p, "p_wild": wild}
        p = p if wild is None else max(p, wild)
    if split == "tune":
        enough = n_events >= MIN_TUNE_EVENTS and bool(live)
    elif split == "final_test_2026":
        enough = bool(live)
    else:
        enough = tested
    return {"state": "ok" if enough else "insufficient", "t_stat": t, "p": p if enough else 1.0,
            "months": len(values), "live_months": len(live),
            "mean_monthly_excess": sum(values) / len(values) if values else None, **both}


def reality_check(series, *, draws=DRAWS, seed=SEED, used_p=None):
    """Max-|t| circular block bootstrap; ``{variant: monthly}`` -> ``{variant: p}``.

    The same 3-month blocks for every variant, each centred on its own live
    mean. A draw in which a variant has no variance counts as reaching the
    observed value. A variant below 24 live months gets 1 and takes no part.
    """
    months = sorted({m for monthly in series.values() for m in monthly})
    n = len(months)
    data, observed = {}, {}
    for vid, monthly in series.items():
        x = np.array([monthly.get(m, (0.0, 0))[0] for m in months], dtype=float)
        live = np.array([monthly.get(m, (0.0, 0))[1] > 0 for m in months])
        if live.sum() < MIN_LIVE_MONTHS:
            continue
        t = newey_west_t(x[live])
        if t is None:
            continue
        data[vid] = (x - x[live].mean(), live)
        observed[vid] = abs(t)
        if used_p and vid in used_p:  # a stricter p shrinks the observed statistic to match
            observed[vid] = min(abs(t), t_for_p(used_p[vid], int(live.sum()) - 1))
    rng = np.random.default_rng(seed)
    exceed = dict.fromkeys(observed, 0)
    for _ in range(draws if observed else 0):
        starts = rng.integers(0, n, math.ceil(n / BLOCK))
        pick = ((starts[:, None] + np.arange(BLOCK)) % n).ravel()[:n]
        top = 0.0
        for centred, live in data.values():
            t = newey_west_t(centred[pick][live[pick]])
            top = max(top, math.inf if t is None else abs(t))
        for vid, value in observed.items():
            exceed[vid] += top >= value
    return {vid: (1 + exceed[vid]) / (1 + draws) if vid in observed else 1.0 for vid in series}
