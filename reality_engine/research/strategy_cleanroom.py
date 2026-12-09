"""Clean-room reimplementation of locked candidate v1 ("W3-0115", ticket T-293).

Implemented from the written specification in
``D:/RealityEngine/objective/briefs/T-293_cleanroom.md`` and the allowed
docs only.  No earlier checker/engine code was read.  Every place the
written rules are ambiguous is a named config option whose default is
the most literal reading; ``docs/research/STRATEGY_CLEANROOM.md`` records
each decision and, separately, which change would reproduce the
engine's ledger row.

CLI:
    python -m reality_engine.research.strategy_cleanroom run \
        --snapshot <truth>.duckdb --panel <forward_panel.parquet> \
        --features <insider_features.parquet> [--out result.json]
    # Past window (fresh Rs 1 crore; pre-window signal trades day 1):
    ... run ... --window-start YYYY-MM-DD --window-end YYYY-MM-DD
    # Guarded live window (2026 to last data day; lock + one logged look):
    ... run ... --window live --lock-file LOCK.json [--live-looks PATH]
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import sys
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

CAPITAL = 10_000_000.0  # Rs 1 crore
ADV_MIN = 5_000_000.0  # Rs 50 lakh, 20-session average daily traded value
PRICE_MIN = 10.0  # raw close on the signal date
POS_CAP_FRAC = 0.10  # position at most 10% of ADV20
PARTICIPATION = 0.02  # per session, fraction of previous session traded value
MAX_SESSIONS = 10
COST_FRAC = 0.0015  # per side
N_STOCKS = 20
WINDOW_START = pd.Timestamp("2021-01-01")
WINDOW_END = pd.Timestamp("2025-12-31")
WINDOWS = {
    "learn": (pd.Timestamp("2021-01-01"), pd.Timestamp("2023-12-31")),
    "check": (pd.Timestamp("2024-01-01"), pd.Timestamp("2025-12-31")),
    "prove": (WINDOW_START, WINDOW_END),
}
FEATURE = "buy_to_prior_holding_3m"
GATE_INDEX = "NIFTY 500"
INDEX_NAMES = [
    "NIFTY SMALLCAP 250",
    "BSE 250 SmallCap",
    "NIFTY MIDCAP 150",
    "BSE Sensex",
    "BSE IPO",
]
EPS_QTY = 1e-9
LIVE_START = pd.Timestamp("2026-01-01")
DEFAULT_LIVE_LOOKS_PATH = "D:/RealityEngine/objective/live_looks.jsonl"


class LiveGuardError(ValueError):
    """Refusal of a live/2026 window by the guarded-live checks (exit 2)."""


def default_config() -> dict:
    """Literal-reading defaults; each key is one ambiguity decision."""
    return {
        # tr_open = adj_open * cum_div_factor, valuation = tr_close (the
        # snapshot's total-return series).  Alternative: 'adj'.
        "price_series": "tr",
        # Include the 2020-12-31 month-end signal (its trades execute in
        # January 2021, inside the prove window).  Alternative: 'window'.
        "first_signal_mode": "pre_window",
        # ADV20 = sum of last <=20 valid values / number of valid values.
        # Alternative: 'twenty' (divide by 20 always).
        "adv_denominator": "valid",
        # ADV window: last 20 valid sessions of the name ('valid20'), or
        # the last 20 market sessions counting only valid rows in them
        # ('market20', needs >=15 valid inside the window).
        "adv_window": "valid20",
        # Gate SMA200 uses the full index_tri history.  Alternative:
        # 'from_2020_09_01' counts only closes from 2020-09-01.
        "gate_warmup": "full",
        # Realised gain excludes transaction costs (costs are cash only).
        "tax_cost_in_basis": False,
        # Long-term iff holding days > 365 (literal "more than 365").
        "lt_strict_gt_365": True,
        # An order's session count advances every market session.
        # Alternative: 'entity_row' (only sessions where the name traded).
        "session_count_mode": "market",
        # Gate re-entry keeps 1/N of the stored list; failed names stay
        # cash.  Alternative: renormalise 1/N_survivors.
        "reentry_renormalize": False,
        # Order quantity is fixed from the event-close price.
        # Alternatives: 'exec_open' sizes quantity at the first open;
        # 'value' carries a remaining Rs value instead of a quantity.
        "target_qty_basis": "event_close",
        # Rule (A) (T-293 round 2): NO LEVERAGE.  Buys execute only for
        # what cash on hand can pay including the fee; sells settle
        # (net of fee and sale tax) before any buy; planned buys of a
        # day are scaled down pro rata (one factor for all names) if
        # cash is short, the remainder carrying unfilled.  Alternative
        # 'sequential' allocates cash greedily in entity order;
        # cash_limit_buys=False is the pre-rule literal reading.
        "cash_limit_buys": True,
        "buy_cash_scaling": "pro_rata",
        # 'sells_first' (rule A) or 'mixed_entity' (entity-sorted
        # interleaved fills, sequential cash) — attribution variant.
        "fill_order": "sells_first",
        # With cash-limited buys: 'same_session' (default) lets today's
        # sell proceeds fund today's buys; 'opening' only opening cash.
        "buy_funding": "same_session",
        # NAV valuation when a held name has no price that session:
        # 'last' carries the last price; 'zero_today' values it at 0.
        "nav_missing_price": "last",
        # 'at_sale' deducts FY tax from cash at each sell slice;
        # 'end_of_day' deducts the session's total tax after fills.
        "tax_timing": "at_sale",
        "px_start": "2020-01-01",
    }


# ----------------------------------------------------------------------
# Tax: FIFO fragments pooled per fiscal year, re-totalled on each sale.
# ----------------------------------------------------------------------
def _fy_start_year(d: pd.Timestamp) -> int:
    return d.year if d.month >= 4 else d.year - 1


@dataclass
class _RateRow:
    rule: str
    value: float
    start: pd.Timestamp
    end: pd.Timestamp


class TaxBook:
    """Per-FY tax, paid/re-funded in cash as each sale lands.

    Literal rules implemented: rates/exemption by sale date from
    ``tax_rules``; ST loss offsets ST then LT gains of the same FY;
    LT loss offsets only LT gains; LT exemption against remaining LT
    gains; no cess.  Pooling detail (from the written FACTOR_LOOP tax
    paragraph): fragments pool per FY by bucket and rate regime,
    losses net inside their bucket first (a loss pool offsets the
    latest other-regime gain pools first), excess ST loss then
    offsets LT gains before the exemption, and the exemption is the
    largest cap in force in that FY, consumed chronologically.
    """

    def __init__(self, rules: list[_RateRow], lt_strict_gt_365: bool = True,
                 cost_in_basis: bool = False):
        self.rows = rules
        self.lt_strict = lt_strict_gt_365
        self.cost_in_basis = cost_in_basis
        self.fragments: dict[int, list[dict]] = {}
        self.paid: dict[int, float] = {}

    def _rate(self, rule: str, sale_date: pd.Timestamp) -> _RateRow | None:
        best = None
        for r in self.rows:
            if r.rule == rule and r.start <= sale_date <= r.end:
                if best is None or r.start > best.start:
                    best = r
        return best

    def _exemption_cap(self, fy_year: int) -> float:
        fy_start = pd.Timestamp(fy_year, 4, 1)
        fy_end = pd.Timestamp(fy_year + 1, 3, 31)
        caps = [r.value for r in self.rows
                if r.rule == "ltcg_exemption_inr"
                and r.start <= fy_end and r.end >= fy_start]
        return max(caps) if caps else 0.0

    def is_long_term(self, buy_date, sale_date) -> bool:
        days = (pd.Timestamp(sale_date) - pd.Timestamp(buy_date)).days
        return days > 365 if self.lt_strict else days >= 365

    def _fy_tax(self, fy_year: int) -> float:
        frags = self.fragments.get(fy_year, [])
        # pool: (bucket, rate, regime_start) -> [net, earliest_date]
        pools: dict[tuple, list] = {}
        for f in frags:
            key = (f["bucket"], f["rate"], f["regime_start"])
            if key not in pools:
                pools[key] = [0.0, f["date"]]
            pools[key][0] += f["amount"]
            pools[key][1] = min(pools[key][1], f["date"])

        def split(bucket):
            gains = {k: v for k, v in pools.items()
                     if k[0] == bucket and v[0] > 1e-9}
            losses = {k: -v[0] for k, v in pools.items()
                      if k[0] == bucket and v[0] < -1e-9}
            # loss pools offset the latest other-regime gain pools first
            for lk in sorted(losses, key=lambda k: k[2]):
                amt = losses[lk]
                for gk in sorted(gains, key=lambda k: k[2], reverse=True):
                    take = min(amt, gains[gk][0])
                    gains[gk][0] -= take
                    amt -= take
                    if amt <= 1e-9:
                        break
                losses[lk] = amt
            return gains, sum(losses.values())

        st_gains, st_excess_loss = split("ST")
        lt_gains, _lt_excess_loss = split("LT")  # LT loss never offsets ST
        # excess ST loss offsets LT gains (latest pools first), pre-exemption
        for gk in sorted(lt_gains, key=lambda k: k[2], reverse=True):
            take = min(st_excess_loss, lt_gains[gk][0])
            lt_gains[gk][0] -= take
            st_excess_loss -= take
            if st_excess_loss <= 1e-9:
                break
        # LT exemption, consumed chronologically on remaining LT gains
        cap = self._exemption_cap(fy_year)
        for gk in sorted(lt_gains, key=lambda k: lt_gains[k][1]):
            take = min(cap, lt_gains[gk][0])
            lt_gains[gk][0] -= take
            cap -= take
            if cap <= 1e-9:
                break
        tax = sum(v[0] * k[1] for k, v in st_gains.items())
        tax += sum(v[0] * k[1] for k, v in lt_gains.items())
        return tax

    def add_realised(self, bucket: str, amount: float,
                     sale_date) -> float:
        """Record one fragment; return cash tax delta (outflow > 0).

        A negative delta is a refund of tax already paid this FY.
        """
        sale_date = pd.Timestamp(sale_date)
        rule = "ltcg_rate" if bucket == "LT" else "stcg_rate"
        row = self._rate(rule, sale_date)
        rate = row.value if row else 0.0
        regime_start = row.start if row else sale_date
        fy = _fy_start_year(sale_date)
        self.fragments.setdefault(fy, []).append(
            {"bucket": bucket, "amount": float(amount), "date": sale_date,
             "rate": rate, "regime_start": regime_start})
        total = self._fy_tax(fy)
        delta = total - self.paid.get(fy, 0.0)
        self.paid[fy] = total
        return delta

    @property
    def total_paid(self) -> float:
        return float(sum(self.paid.values()))


# ----------------------------------------------------------------------
# Core staged book simulation (event-provider driven; unit-testable).
# ----------------------------------------------------------------------
@dataclass
class _Order:
    entity: str
    side: str  # 'buy' | 'sell'
    remaining: float  # shares, unless is_value (then Rs remaining)
    sessions_used: int = 0
    forced: bool = False
    is_value: bool = False
    init_value: float = 0.0


@dataclass
class _Px:
    dates: np.ndarray  # datetime64[D], sorted
    exec_price: np.ndarray  # tr_open or adj_open
    val_price: np.ndarray  # tr_close or adj_close
    raw_close: np.ndarray
    value_inr: np.ndarray

    def idx_on(self, d) -> int | None:
        i = int(np.searchsorted(self.dates, np.datetime64(pd.Timestamp(d).date())))
        if i < len(self.dates) and self.dates[i] == np.datetime64(pd.Timestamp(d).date()):
            return i
        return None

    def idx_last_le(self, d) -> int | None:
        i = int(np.searchsorted(self.dates, np.datetime64(pd.Timestamp(d).date()), side="right")) - 1
        return i if i >= 0 else None

    def prev_value(self, d) -> float:
        i = int(np.searchsorted(self.dates, np.datetime64(pd.Timestamp(d).date()))) - 1
        # rows before d (strictly), latest first
        while i >= 0:
            v = self.value_inr[i]
            if np.isfinite(v):
                return float(v)
            i -= 1
        return 0.0


def adv20(px: _Px, d, denominator: str = "valid", window: str = "valid20",
          market_dates: np.ndarray | None = None):
    """Mean traded value over the last <=20 valid sessions up to ``d``.

    Valid = value_inr finite and > 0.  Returns (mean, n_valid).
    ``window='market20'`` instead takes the last 20 market sessions
    (``market_dates``) and counts valid rows inside that window.
    """
    i = px.idx_last_le(d)
    if i is None:
        return 0.0, 0
    if window == "market20" and market_dates is not None and len(market_dates):
        mi = int(np.searchsorted(market_dates, np.datetime64(pd.Timestamp(d).date()),
                                 side="right")) - 1
        if mi < 0:
            return 0.0, 0
        start = market_dates[max(0, mi - 19)]
        lo = int(np.searchsorted(px.dates, start))
        vals = [float(v) for v in px.value_inr[lo:i + 1]
                if np.isfinite(v) and v > 0]
        if not vals:
            return 0.0, 0
        denom = len(vals) if denominator == "valid" else 20
        return sum(vals) / denom, len(vals)
    vals = []
    while i >= 0 and len(vals) < 20:
        v = px.value_inr[i]
        if np.isfinite(v) and v > 0:
            vals.append(float(v))
        i -= 1
    if not vals:
        return 0.0, 0
    denom = len(vals) if denominator == "valid" else 20
    return sum(vals) / denom, len(vals)


def simulate_book(sessions, px: dict[str, _Px], event_provider, tax: TaxBook,
                  capital: float = CAPITAL, cfg: dict | None = None) -> dict:
    """Run the staged book over ``sessions`` (sorted Timestamp-like).

    ``event_provider(session_date, nav_history)`` is called at each
    session open and returns ``None`` (no new desired portfolio) or
    ``(desired_values, event_date)``: desired Rs value per entity
    (absent = 0) and the close date the decision was made on.
    """
    cfg = {**default_config(), **(cfg or {})}
    sessions = [pd.Timestamp(s) for s in sessions]
    cash = float(capital)
    holdings: dict[str, float] = {}
    lots: dict[str, deque] = {}
    pending: dict[str, _Order] = {}
    nav_history: dict[pd.Timestamp, float] = {}
    nav_dates: list[pd.Timestamp] = []
    nav_values: list[float] = []
    costs = 0.0
    tax_cash = 0.0  # net tax paid out of cash (refunds negative)
    n_orders = n_buys = n_sells = n_slices = 0
    n_cancelled = n_dropped_buys = n_forced_sells = 0
    dropped_buy_value = 0.0
    min_cash = cash
    days_cash_only = 0
    outcomes: list[tuple] = []  # (entity, side, outcome, sessions, init_value)

    def close_price(entity: str, d) -> float:
        p = px.get(entity)
        if p is None:
            return 0.0
        i = p.idx_last_le(d)
        if i is None:
            return 0.0
        v = p.val_price[i]
        return float(v) if np.isfinite(v) else 0.0

    def nav_at(d) -> float:
        if cfg.get("nav_missing_price") == "zero_today":
            total = cash
            for e, q in holdings.items():
                if q <= 0:
                    continue
                p = px.get(e)
                i = p.idx_on(d) if p else None
                if i is not None and np.isfinite(p.val_price[i]):
                    total += q * float(p.val_price[i])
            return total
        return cash + sum(q * close_price(e, d) for e, q in holdings.items() if q > 0)

    for sdate in sessions:
        # --- open: new desired portfolio replaces pending orders -------
        ev = event_provider(sdate, nav_history)
        if ev is not None:
            desired, event_date = ev
            entities = set(desired) | {e for e, q in holdings.items() if q > 0} | set(pending)
            for entity in sorted(entities):
                held = holdings.get(entity, 0.0)
                target_val = float(desired.get(entity, 0.0))
                if cfg["target_qty_basis"] == "exec_open":
                    ev_px = close_price(entity, event_date)
                    delta_val = target_val - held * ev_px
                    p = px.get(entity)
                    io = p.idx_on(sdate) if p else None
                    open_px = float(p.exec_price[io]) if io is not None and np.isfinite(p.exec_price[io]) else 0.0
                    target_qty = held + (delta_val / open_px if open_px > 0 else 0.0)
                else:
                    ev_px = close_price(entity, event_date)
                    target_qty = target_val / ev_px if ev_px > 0 else 0.0
                delta = target_qty - held
                is_value = cfg["target_qty_basis"] == "value"
                delta_val = target_val - held * ev_px
                rem_new = abs(delta_val) if is_value else abs(delta)
                eps_new = 1e-6 if is_value else EPS_QTY
                old = pending.get(entity)
                if rem_new <= eps_new:
                    if old is not None:
                        n_cancelled += 1
                        outcomes.append((old.entity, old.side, "cancelled",
                                         old.sessions_used, old.init_value))
                        del pending[entity]
                    continue
                side = "buy" if delta > 0 else "sell"
                if old is not None and old.side == side:
                    old.remaining = rem_new
                    old.is_value = is_value
                    # sessions and forced state carry over on a same-side
                    # resize (an already-forced sell stays forced)
                    continue
                if old is not None:
                    n_cancelled += 1
                    outcomes.append((old.entity, old.side, "cancelled",
                                     old.sessions_used, old.init_value))
                pending[entity] = _Order(entity, side, rem_new, is_value=is_value,
                                         init_value=abs(delta_val))
                n_orders += 1
                if side == "buy":
                    n_buys += 1
                else:
                    n_sells += 1

        # --- open: staged fills ---------------------------------------
        # Plan every pending order's participation-capped fill first,
        # then settle sells (proceeds net of fee and sale tax), then
        # buys.  Rule (A): if cash after sells cannot pay for the
        # day's planned buys including fees, all planned buys scale
        # down by one pro-rata factor; remainders carry unfilled.
        pending_tax = 0.0
        buy_budget = cash if cfg.get("buy_funding") == "opening" else None
        today_ix = {e: px[e].idx_on(sdate) for e in pending if e in px}
        plans: list[list] = []  # [entity, order, price, fill_qty, fill_value]
        for entity in sorted(pending):
            order = pending[entity]
            p = px.get(entity)
            ix = today_ix.get(entity)
            if cfg["session_count_mode"] == "market" or ix is not None:
                order.sessions_used += 1
            if p is None or ix is None:
                continue
            price = float(p.exec_price[ix])
            if not np.isfinite(price) or price <= 0:
                continue
            cap_value = np.inf if order.forced else PARTICIPATION * p.prev_value(sdate)
            if order.is_value:
                fill_value = min(order.remaining, cap_value)
                fill_qty = fill_value / price
                if order.side == "sell":
                    fill_qty = min(fill_qty, holdings.get(entity, 0.0))
                    if fill_qty <= EPS_QTY:
                        order.remaining = 0.0
                        continue
                    fill_value = fill_qty * price
            else:
                fill_qty = min(order.remaining, cap_value / price)
                fill_value = fill_qty * price
            if fill_qty > EPS_QTY:
                plans.append([entity, order, price, fill_qty, fill_value])

        def execute_fill(entity, order, price, fill_qty, fill_value):
            nonlocal cash, costs, n_slices, tax_cash, min_cash, pending_tax, buy_budget
            if fill_qty <= EPS_QTY or fill_value <= 0:
                return
            cost = COST_FRAC * fill_value
            costs += cost
            n_slices += 1
            if buy_budget is not None and order.side == "buy":
                buy_budget -= fill_value + cost
            if order.is_value:
                order.remaining -= fill_value
            else:
                order.remaining -= fill_qty
            if order.side == "buy":
                cash -= fill_value + cost
                holdings[entity] = holdings.get(entity, 0.0) + fill_qty
                lot_price = price * (1 + COST_FRAC) if cfg["tax_cost_in_basis"] in (True, "buy") else price
                lots.setdefault(entity, deque()).append(
                    [fill_qty, sdate, lot_price])
            else:
                cash += fill_value - cost
                holdings[entity] = holdings.get(entity, 0.0) - fill_qty
                # Rule (B): gain gross of fees.
                sell_price = price * (1 - COST_FRAC) if cfg["tax_cost_in_basis"] in (True, "sell") else price
                dq = lots.setdefault(entity, deque())
                left = fill_qty
                while left > EPS_QTY and dq:
                    lot_qty, lot_date, lot_price = dq[0]
                    take = min(left, lot_qty)
                    gain = take * (sell_price - lot_price)
                    bucket = "LT" if tax.is_long_term(lot_date, sdate) else "ST"
                    delta_tax = tax.add_realised(bucket, gain, sdate)
                    if cfg.get("tax_timing") == "end_of_day":
                        pending_tax += delta_tax
                    else:
                        cash -= delta_tax
                        tax_cash += delta_tax
                    left -= take
                    if take >= lot_qty - EPS_QTY:
                        dq.popleft()
                    else:
                        dq[0][0] = lot_qty - take
            min_cash = min(min_cash, cash)

        def sequential_cap(plan):
            entity, order, price, fill_qty, fill_value = plan
            if order.side == "buy" and cfg["cash_limit_buys"]:
                src = buy_budget if buy_budget is not None else cash
                afford_value = max(src, 0.0) / (1 + COST_FRAC)
                if fill_value > afford_value:
                    fill_value = afford_value
                    fill_qty = fill_value / price
            return fill_qty, fill_value

        sell_plans = [pl for pl in plans if pl[1].side == "sell"]
        buy_plans = [pl for pl in plans if pl[1].side == "buy"]
        if cfg.get("fill_order") == "mixed_entity":
            for pl in plans:  # plans are entity-sorted
                fq, fv = sequential_cap(pl)
                execute_fill(pl[0], pl[1], pl[2], fq, fv)
        else:
            for pl in sell_plans:
                execute_fill(pl[0], pl[1], pl[2], pl[3], pl[4])
            if cfg["cash_limit_buys"] and cfg.get("buy_cash_scaling") == "pro_rata" and buy_budget is None:
                total_planned = sum(pl[4] * (1 + COST_FRAC) for pl in buy_plans)
                factor = 1.0
                if total_planned > cash and total_planned > 0:
                    factor = max(cash, 0.0) / total_planned
                for pl in buy_plans:
                    fv = pl[4] * factor
                    execute_fill(pl[0], pl[1], pl[2], fv / pl[2], fv)
            else:
                for pl in buy_plans:
                    fq, fv = sequential_cap(pl)
                    execute_fill(pl[0], pl[1], pl[2], fq, fv)

        if pending_tax:
            cash -= pending_tax
            tax_cash += pending_tax
            min_cash = min(min_cash, cash)

        # --- after fills: completions, drops, forced sells -------------
        for entity in sorted(list(pending)):
            order = pending[entity]
            rem_eps = 1e-6 if order.is_value else EPS_QTY
            done = order.remaining <= rem_eps or (
                order.is_value and order.side == "sell"
                and holdings.get(entity, 0.0) <= EPS_QTY)
            if done:
                outcomes.append((entity, order.side, "complete",
                                 order.sessions_used, order.init_value))
                del pending[entity]
                if holdings.get(entity, 0.0) <= EPS_QTY:
                    holdings.pop(entity, None)
                continue
            if not order.forced and order.sessions_used >= MAX_SESSIONS:
                if order.side == "buy":
                    p = px.get(entity)
                    ix = p.idx_on(sdate) if p else None
                    px_now = float(p.exec_price[ix]) if ix is not None and np.isfinite(p.exec_price[ix]) else close_price(entity, sdate)
                    dropped_buy_value += order.remaining if order.is_value else order.remaining * px_now
                    n_dropped_buys += 1
                    outcomes.append((entity, order.side, "dropped",
                                     order.sessions_used, order.init_value))
                    del pending[entity]
                else:
                    order.forced = True
                    n_forced_sells += 1
                    outcomes.append((entity, order.side, "forced",
                                     order.sessions_used, order.init_value))

        # --- close: NAV --------------------------------------------------
        nav = nav_at(sdate)
        nav_history[sdate] = nav
        nav_dates.append(sdate)
        nav_values.append(nav)
        if not any(q > EPS_QTY for q in holdings.values()):
            days_cash_only += 1

    return {
        "nav_dates": nav_dates,
        "nav": nav_values,
        "final_nav": nav_values[-1] if nav_values else float(capital),
        "cash": cash,
        "holdings": dict(holdings),
        "costs_inr": costs,
        "tax_inr": tax_cash,
        "orders": n_orders,
        "buy_orders": n_buys,
        "sell_orders": n_sells,
        "executed_slices": n_slices,
        "cancelled_orders": n_cancelled,
        "dropped_buy_orders": n_dropped_buys,
        "dropped_buy_value_inr": dropped_buy_value,
        "forced_sell_orders": n_forced_sells,
        "pending_at_end": len(pending),
        "min_cash": min_cash,
        "days_cash_only": days_cash_only,
        "outcomes": outcomes,
        # FIFO lots snapshot ([qty, buy_date, lot_price] per entity) so
        # callers can tax a hypothetical terminal liquidation.
        "lots": {e: [list(lot) for lot in dq] for e, dq in lots.items()},
    }


# ----------------------------------------------------------------------
# Metrics
# ----------------------------------------------------------------------
def window_metrics(dates, values, start, end) -> dict:
    """CAGR / Sharpe / maxDD over one window.

    Baseline value = last observation before ``start``.  Years =
    (end-start).days / 365.25.  Returns are between successive
    observations inside the window (boundary return excluded).
    """
    dates = [pd.Timestamp(d) for d in dates]
    values = [float(v) for v in values]
    base = None
    pts = []
    for d, v in zip(dates, values):
        if d < start:
            base = v
        elif d <= end:
            pts.append(v)
    if not pts:
        return {"cagr": 0.0, "sharpe": 0.0, "max_dd": 0.0, "final": 0.0}
    start_v = base if base is not None else pts[0]
    years = (end - start).days / 365.25
    cagr = (pts[-1] / start_v) ** (1.0 / years) - 1.0 if years > 0 and start_v > 0 else 0.0
    rets = pd.Series(pts).pct_change().dropna().to_numpy()
    if len(rets) >= 2 and np.std(rets, ddof=1) > 0:
        sharpe = float(np.mean(rets) / np.std(rets, ddof=1) * np.sqrt(252))
    else:
        sharpe = 0.0
    series = np.array(([start_v] if base is not None else []) + pts, dtype=float)
    dd = float(np.min(series / np.maximum.accumulate(series) - 1.0))
    return {"cagr": float(cagr), "sharpe": sharpe, "max_dd": dd,
            "final": float(pts[-1]), "n_returns": int(len(rets))}


def _engine_cagr(base: float, final: float, first_date, last_date) -> float:
    """Engine-style window CAGR (T-296 follow-up): base = value at the
    close of the first session in the window, final = after-liquidation
    value, years = (last session - first session).days / 365.25."""
    years = (pd.Timestamp(last_date) - pd.Timestamp(first_date)).days / 365.25
    if years <= 0 or base is None or not np.isfinite(base) or base <= 0 \
            or final is None or not np.isfinite(final) or final < 0:
        return 0.0
    return float((final / base) ** (1.0 / years) - 1.0)


def _index_engine_cagr(dates, values, start, end) -> dict:
    """Engine-style index CAGR on a window: first in-window close as
    base, last in-window close as final, years between those dates."""
    ws, we = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    pts = [(pd.Timestamp(d).normalize(), float(v)) for d, v in zip(dates, values)
           if ws <= pd.Timestamp(d).normalize() <= we and np.isfinite(v)]
    if not pts:
        return {"cagr_engine_style": 0.0, "first": 0.0, "last": 0.0,
                "first_date": None, "last_date": None}
    (fd, fv), (ld, lv) = pts[0], pts[-1]
    return {"cagr_engine_style": _engine_cagr(fv, lv, fd, ld),
            "first": fv, "last": lv,
            "first_date": str(fd.date()), "last_date": str(ld.date())}


def _terminal_liquidation_tax_delta(tax: TaxBook, lots: dict, holdings: dict,
                                    price_of, sale_date) -> float:
    """Cash tax (outflow > 0, refund < 0) from selling every holding at
    ``price_of(entity)`` on ``sale_date``, under the usual FY pooling.

    Works on a deep copy of ``tax`` (the window's own TaxBook, pools
    starting empty at the window start), so the book's paid tax is
    untouched.  Gains are gross of fees (rule B), FIFO by lot.
    """
    import copy as _copy

    tax2 = _copy.deepcopy(tax)
    sale_date = pd.Timestamp(sale_date)
    total = 0.0
    for entity in sorted(holdings):
        qty_hold = float(holdings.get(entity) or 0.0)
        if qty_hold <= EPS_QTY:
            continue
        price = float(price_of(entity) or 0.0)
        if not np.isfinite(price) or price <= 0:
            continue
        remaining = qty_hold
        for lot_qty, lot_date, lot_price in lots.get(entity, []):
            take = min(remaining, float(lot_qty))
            if take <= EPS_QTY:
                continue
            gain = take * (price - float(lot_price))
            bucket = "LT" if tax2.is_long_term(lot_date, sale_date) else "ST"
            total += tax2.add_realised(bucket, gain, sale_date)
            remaining -= take
            if remaining <= EPS_QTY:
                break
    return float(total)


# ----------------------------------------------------------------------
# Data loading (snapshot read-only via DuckDB; panel/features parquet)
# ----------------------------------------------------------------------
@dataclass
class Bundle:
    tax_rules: list[_RateRow]
    index_series: dict[str, tuple[list[pd.Timestamp], np.ndarray]]
    px_raw: dict[str, dict]  # entity -> arrays incl. tr and adj series
    sessions: list[pd.Timestamp]  # simulation sessions (in-window px dates)
    panel_dates: list[pd.Timestamp]
    panel_entities: dict[pd.Timestamp, list[str]]
    features: dict[tuple[pd.Timestamp, str], float]
    window_start: pd.Timestamp = WINDOW_START
    # None means "to the last data day actually loaded" (live mode).
    window_end: pd.Timestamp | None = WINDOW_END


def _coerce_window(window_start, window_end):
    ws = WINDOW_START if window_start is None else pd.Timestamp(window_start)
    we = WINDOW_END if window_end is None else pd.Timestamp(window_end)
    return ws.normalize(), we.normalize()


def load_bundle(snapshot: str, panel_path: str, features_path: str,
                cfg: dict, window_start=None, window_end=None,
                unbounded_end: bool = False) -> Bundle:
    # Effective window: unbounded_end (live) loads to the last data day;
    # otherwise both ends are bounded (defaults = the 2021-2025 prove window).
    if unbounded_end:
        eff_start = LIVE_START if window_start is None else pd.Timestamp(window_start).normalize()
        eff_end = None
    else:
        eff_start, eff_end = _coerce_window(window_start, window_end)
    px_end_str = "9999-12-31" if eff_end is None else str(eff_end.date())
    import duckdb

    panel = pd.read_parquet(panel_path, columns=["entity_id", "date"])
    panel["date"] = pd.to_datetime(panel["date"]).dt.normalize()
    panel_entities: dict[pd.Timestamp, list[str]] = {}
    for d, grp in panel.groupby("date"):
        panel_entities[pd.Timestamp(d)] = sorted(grp["entity_id"].astype(str).tolist())
    panel_dates = sorted(panel_entities)
    entities = sorted({e for v in panel_entities.values() for e in v})

    feats = pd.read_parquet(features_path, columns=["entity_id", "date", FEATURE])
    feats["date"] = pd.to_datetime(feats["date"]).dt.normalize()
    features = {}
    for e, d, v in zip(feats["entity_id"].astype(str), feats["date"], feats[FEATURE]):
        if pd.notna(v) and np.isfinite(v):
            features[(pd.Timestamp(d), e)] = float(v)

    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        con.execute("CREATE TEMP TABLE cr_entities(entity_id VARCHAR)")
        con.executemany("INSERT INTO cr_entities VALUES (?)", [(e,) for e in entities])
        px = con.execute(
            "SELECT p.entity_id, p.date, p.close, p.adj_open, p.adj_close,"
            " p.tr_close, p.value_inr, p.cum_div_factor FROM px_daily p"
            " JOIN cr_entities c ON c.entity_id = p.entity_id"
            " WHERE p.date >= ?::DATE AND p.date <= ?::DATE"
            " ORDER BY p.entity_id, p.date",
            [cfg["px_start"], px_end_str],
        ).fetchdf()
        taxdf = con.execute(
            "SELECT rule, value, effective_from, effective_to FROM tax_rules"
        ).fetchdf()
        idxdf = con.execute(
            "SELECT index_name, date, tri FROM index_tri"
            " WHERE index_name IN (?, ?, ?, ?, ?, ?) ORDER BY index_name, date",
            [GATE_INDEX] + INDEX_NAMES,
        ).fetchdf()
    finally:
        con.close()

    tax_rules = [
        _RateRow(str(r.rule), float(r.value),
                 pd.Timestamp(str(r.effective_from)[:10]),
                 pd.Timestamp(str(r.effective_to)[:10]))
        for r in taxdf.itertuples(index=False)
    ]

    index_series: dict[str, tuple[list[pd.Timestamp], np.ndarray]] = {}
    for name, grp in idxdf.groupby("index_name"):
        ds = pd.to_datetime(grp["date"]).dt.normalize()
        order = np.argsort(ds.to_numpy())
        index_series[str(name)] = (
            [pd.Timestamp(x) for x in ds.to_numpy()[order]],
            grp["tri"].to_numpy(dtype=float)[order],
        )

    px_raw: dict[str, dict] = {}
    px["date"] = pd.to_datetime(px["date"]).dt.normalize()
    for entity, grp in px.groupby("entity_id"):
        grp = grp.sort_values("date")
        dates = grp["date"].to_numpy(dtype="datetime64[D]")
        px_raw[str(entity)] = {
            "dates": dates,
            "raw_close": grp["close"].to_numpy(dtype=float),
            "adj_open": grp["adj_open"].to_numpy(dtype=float),
            "adj_close": grp["adj_close"].to_numpy(dtype=float),
            "tr_close": grp["tr_close"].to_numpy(dtype=float),
            "tr_open": grp["adj_open"].to_numpy(dtype=float) * grp["cum_div_factor"].to_numpy(dtype=float),
            "value_inr": grp["value_inr"].to_numpy(dtype=float),
        }

    sess_dates = sorted({pd.Timestamp(d) for d in px_raw_dates(px_raw)
                         if eff_start <= pd.Timestamp(d)
                         and (eff_end is None or pd.Timestamp(d) <= eff_end)})
    return Bundle(tax_rules=tax_rules, index_series=index_series, px_raw=px_raw,
                  sessions=sess_dates, panel_dates=panel_dates,
                  panel_entities=panel_entities, features=features,
                  window_start=eff_start, window_end=eff_end)


def px_raw_dates(px_raw: dict[str, dict]):
    seen = set()
    for v in px_raw.values():
        for d in v["dates"]:
            seen.add(d)
    return seen


def _prepare_px(bundle: Bundle, cfg: dict) -> dict[str, _Px]:
    out = {}
    for e, a in bundle.px_raw.items():
        if cfg["price_series"] == "adj":
            exec_p, val_p = a["adj_open"], a["adj_close"]
        else:
            exec_p, val_p = a["tr_open"], a["tr_close"]
        out[e] = _Px(dates=a["dates"], exec_price=exec_p, val_price=val_p,
                     raw_close=a["raw_close"], value_inr=a["value_inr"])
    return out


def _raw_close_on(px: dict[str, _Px], entity: str, d) -> float | None:
    p = px.get(entity)
    if p is None:
        return None
    i = p.idx_on(d)
    if i is None:
        return None
    v = p.raw_close[i]
    return float(v) if np.isfinite(v) else None


def _market_dates(px: dict[str, _Px]) -> np.ndarray:
    seen = set()
    for p in px.values():
        seen.update(p.dates.tolist())
    return np.array(sorted(seen), dtype="datetime64[D]")


def _adv_eligible(px: dict[str, _Px], entity: str, d, cfg: dict,
                  market_dates: np.ndarray | None = None):
    p = px.get(entity)
    if p is None:
        return 0.0, 0, False
    mean, n = adv20(p, d, cfg["adv_denominator"],
                    cfg.get("adv_window", "valid20"), market_dates)
    raw = _raw_close_on(px, entity, d)
    ok = n >= 15 and mean >= ADV_MIN and raw is not None and raw >= PRICE_MIN
    return mean, n, ok


def _signal_dates_for_window(panel_dates, window_start, window_end,
                             first_signal_mode: str = "pre_window") -> list:
    """Signal (month-end) dates that trade into a window.

    ``pre_window`` (the locked rule, T-296): the last panel date strictly
    before ``window_start`` is included — it trades on the first session
    of the window — followed by every panel date inside the window
    (``window_start <= d <= window_end``; no upper bound when
    ``window_end`` is None, i.e. live mode).  ``window`` mode drops the
    pre-window signal.  With no pre-window panel date, ``pre_window``
    falls back to the in-window dates only.
    """
    ws = pd.Timestamp(window_start).normalize()
    we = None if window_end is None else pd.Timestamp(window_end).normalize()
    dates = [pd.Timestamp(d).normalize() for d in panel_dates]
    in_window = [d for d in dates if d >= ws and (we is None or d <= we)]
    if first_signal_mode == "pre_window":
        pre = [d for d in dates if d < ws]
        if pre:
            return [max(pre)] + in_window
    return in_window


_UNSET = object()


def compute_selections(bundle: Bundle, px: dict[str, _Px], cfg: dict,
                       window_start=_UNSET, window_end=_UNSET):
    """Top-20 lists per signal date: [(entity, feature, adv20)].

    Also returns the ADV20 of each selected name for the 10% cap.
    Window defaults to the bundle's window (2021-2025 prove by default);
    pass ``window_end=None`` explicitly for "to the last data day".
    """
    ws = getattr(bundle, "window_start", WINDOW_START) if window_start is _UNSET \
        else pd.Timestamp(window_start).normalize()
    if window_end is _UNSET:
        we = getattr(bundle, "window_end", WINDOW_END)
    else:
        we = None if window_end is None else pd.Timestamp(window_end).normalize()
    mdates = _market_dates(px) if cfg.get("adv_window") == "market20" else None
    selections = {}
    for d in _signal_dates_for_window(bundle.panel_dates, ws, we,
                                      cfg.get("first_signal_mode", "pre_window")):
        ranked = []
        for entity in bundle.panel_entities.get(d, []):
            fv = bundle.features.get((d, entity))
            if fv is None:
                continue
            mean, _n, ok = _adv_eligible(px, entity, d, cfg, mdates)
            if not ok:
                continue
            ranked.append((entity, fv, mean))
        ranked.sort(key=lambda t: (-t[1], t[0]))
        selections[d] = ranked[:N_STOCKS]
    return selections


def compute_gate_flips(bundle: Bundle, sessions, cfg: dict):
    """[(decision_date, exec_session, new_on)] for the NIFTY 500 gate."""
    dates, tri = bundle.index_series[GATE_INDEX]
    flips = []
    on = True
    for i in range(len(dates)):
        if cfg["gate_warmup"] == "from_2020_09_01":
            if dates[i] < pd.Timestamp("2020-09-01"):
                continue
            window = [tri[j] for j in range(max(0, i - 199), i + 1)
                      if dates[j] >= pd.Timestamp("2020-09-01")]
            if len(window) < 200:
                continue
        else:
            if i < 199:
                continue
            window = tri[i - 199: i + 1]
        sma = float(np.mean(window))
        new_on = not (tri[i] < sma)
        if new_on != on:
            # first simulation session strictly after the decision close
            k = bisect.bisect_right(sessions, dates[i])
            if k < len(sessions):
                flips.append((dates[i], sessions[k], new_on))
            on = new_on
    return flips


@dataclass
class _Ctx:
    selections: dict
    flips: list
    monthly_by_exec: dict = field(default_factory=dict)
    flip_by_exec: dict = field(default_factory=dict)
    flip_decisions: list = field(default_factory=list)  # sorted dates
    flip_states: list = field(default_factory=list)  # state after each flip


def run_bundle(bundle: Bundle, cfg: dict | None = None,
               window_start=_UNSET, window_end=_UNSET,
               window_label: str | None = None) -> dict:
    """Run the locked strategy on ``bundle`` over one window.

    No explicit window = the bundle's window (2021-2025 prove when the
    bundle was loaded with defaults).  ``window_end=None`` explicitly
    means "to the last session in the bundle" (live mode).  The book
    starts with Rs 1 crore cash on the first session; the last
    month-end signal before the window trades on that first session
    (see ``_signal_dates_for_window``); the gate uses full index
    history; a fresh ``TaxBook`` means fiscal-year tax pools start
    empty at the window start.
    """
    cfg = {**default_config(), **(cfg or {})}
    px = _prepare_px(bundle, cfg)
    ws = getattr(bundle, "window_start", WINDOW_START) if window_start is _UNSET \
        else pd.Timestamp(window_start).normalize()
    we_raw = getattr(bundle, "window_end", WINDOW_END) if window_end is _UNSET \
        else window_end
    sessions = [pd.Timestamp(s) for s in bundle.sessions
                if pd.Timestamp(s) >= ws
                and (we_raw is None or pd.Timestamp(s) <= pd.Timestamp(we_raw).normalize())]
    we_eff = pd.Timestamp(we_raw).normalize() if we_raw is not None \
        else (sessions[-1] if sessions else ws)
    is_default = (ws == WINDOW_START and we_eff == WINDOW_END and window_label is None)
    label = window_label or ("prove" if is_default else "window")
    mdates = _market_dates(px) if cfg.get("adv_window") == "market20" else None
    selections = compute_selections(bundle, px, cfg, ws, we_eff)
    flips = compute_gate_flips(bundle, sessions, cfg)

    ctx = _Ctx(selections=selections, flips=flips)
    for sig_date in selections:
        k = bisect.bisect_right(sessions, sig_date)
        if k < len(sessions):
            ctx.monthly_by_exec[sessions[k]] = sig_date
    for dec, ex, new_on in flips:
        ctx.flip_by_exec.setdefault(ex, []).append((dec, new_on))
    ctx.flip_decisions = [f[0] for f in flips]
    ctx.flip_states = [f[2] for f in flips]

    def gate_on_before(sdate) -> bool:
        # state from flips whose decision close is before this open
        k = bisect.bisect_left(ctx.flip_decisions, sdate) - 1
        return ctx.flip_states[k] if k >= 0 else True

    def nav_at_close_on_or_before(nav_history, d):
        cand = [x for x in nav_history if x <= d]
        if not cand:
            return CAPITAL
        return nav_history[max(cand)]

    def stored_selection_on_or_before(d):
        cand = [x for x in ctx.selections if x <= d]
        if not cand:
            return [], None
        sd = max(cand)
        return ctx.selections[sd], sd

    def provider(sdate, nav_history):
        monthly = ctx.monthly_by_exec.get(sdate)
        today_flips = ctx.flip_by_exec.get(sdate, [])
        if monthly is None and not today_flips:
            return None
        on = gate_on_before(sdate)
        if monthly is not None:
            sel = ctx.selections[monthly]
            if not on or not sel:
                return ({}, monthly)
            nav_sig = nav_at_close_on_or_before(nav_history, monthly)
            per_name = nav_sig / len(sel)
            desired = {e: min(per_name, POS_CAP_FRAC * adv) for e, _f, adv in sel}
            return (desired, monthly)
        # gate flip only (latest decision if several share the exec session)
        dec, new_on = today_flips[-1]
        if not new_on:
            return ({}, dec)
        sel, _sd = stored_selection_on_or_before(dec)
        if not sel:
            return ({}, dec)
        nav_flip = nav_at_close_on_or_before(nav_history, dec)
        survivors = []
        for e, _f, _adv_old in sel:
            mean, _n, ok = _adv_eligible(px, e, dec, cfg, mdates)
            if ok:
                survivors.append((e, mean))
        denom = len(survivors) if cfg["reentry_renormalize"] else len(sel)
        if denom == 0:
            return ({}, dec)
        per_name = nav_flip / denom
        desired = {e: min(per_name, POS_CAP_FRAC * adv) for e, adv in survivors}
        return (desired, dec)

    tax = TaxBook(bundle.tax_rules, lt_strict_gt_365=cfg["lt_strict_gt_365"],
                  cost_in_basis=cfg["tax_cost_in_basis"])
    sim = simulate_book(sessions, px, provider, tax, CAPITAL, cfg)

    # NAV series with the initial point (last session before the window,
    # Rs 1 crore cash) prepended for window baselines.
    pre = [d for d in bundle_sessions_before(bundle, sessions, ws)]
    nav_dates = ([pre[-1]] if pre else [ws - pd.Timedelta(days=1)]) + list(sim["nav_dates"])
    nav_values = [CAPITAL] + list(sim["nav"])

    # Final NAV before/after liquidating holdings at the last close.
    # Engine-style after-liquidation NAV charges the 0.15% fee AND the
    # tax the liquidation sale itself generates under the window's FY
    # pools (a net loss nights to ~Rs 0 tax; a refund is negative tax).
    # The fee-only figure is kept alongside, labelled.
    def _last_close(entity: str) -> float:
        p = px.get(entity)
        if p is None or not sessions:
            return 0.0
        i = p.idx_last_le(sessions[-1])
        if i is None:
            return 0.0
        v = p.val_price[i]
        return float(v) if np.isfinite(v) else 0.0

    final_before = float(sim["final_nav"])
    holdings_at_last = sum(q * _last_close(e) for e, q in sim["holdings"].items() if q > 0)
    liquidation_fee = float(COST_FRAC * holdings_at_last)
    final_after_fee_only = float(sim["cash"] + holdings_at_last - liquidation_fee)
    liquidation_tax = _terminal_liquidation_tax_delta(
        tax, sim.get("lots", {}), sim["holdings"], _last_close,
        sessions[-1] if sessions else ws) if sessions else 0.0
    final_after = float(final_after_fee_only - liquidation_tax)

    totals = {k: sim[k] for k in
              ("costs_inr", "tax_inr", "orders", "buy_orders",
               "sell_orders", "executed_slices", "cancelled_orders",
               "dropped_buy_orders", "dropped_buy_value_inr",
               "forced_sell_orders", "pending_at_end", "min_cash",
               "days_cash_only", "final_nav", "cash")}
    totals["final_nav_before_liquidation"] = final_before
    totals["final_nav_after_liquidation"] = final_after
    totals["final_nav_after_liquidation_fee_only"] = final_after_fee_only
    totals["liquidation_fee_inr"] = liquidation_fee
    totals["liquidation_tax_inr"] = liquidation_tax
    result: dict = {"config": {k: cfg[k] for k in sorted(cfg)},
                    "windows": {}, "indices": {}, "beaten": {},
                    "totals": totals,
                    "window": {"start": str(ws.date()), "end": str(we_eff.date()),
                               "label": label},
                    "final_nav_before_liquidation": final_before,
                    "final_nav_after_liquidation": final_after,
                    "final_nav_after_liquidation_fee_only": final_after_fee_only,
                    "liquidation_fee_inr": liquidation_fee,
                    "liquidation_tax_inr": liquidation_tax,
                    "final_holdings_n": len(sim["holdings"])}
    # Per-window metrics (the effective window) + the five indices on
    # the same window.  Two CAGR definitions are reported, labelled:
    # 'since Rs 1 crore' (the original: base = pre-window NAV,
    # years = (end-start).days/365.25, final = before-liquidation NAV)
    # and engine-style (base = NAV at the first session's close,
    # final = after-liquidation NAV incl. fee+tax, years between the
    # first and last session dates).  Sharpe/DD are the same in both.
    # The per-window beaten verdict uses the engine-style CAGR.
    strat = window_metrics(nav_dates, nav_values, ws, we_eff)
    first_session = sessions[0] if sessions else ws
    last_session = sessions[-1] if sessions else we_eff
    first_nav = float(sim["nav"][0]) if sim.get("nav") else CAPITAL
    years_eng = (last_session - first_session).days / 365.25
    eng_cagr = _engine_cagr(first_nav, final_after, first_session, last_session)
    strat["cagr_since_capital"] = strat["cagr"]
    strat["cagr_engine_style"] = eng_cagr
    strat["base_first_session_nav"] = first_nav
    strat["first_session"] = str(first_session.date())
    strat["years_engine_style"] = float(years_eng)
    result["strategy"] = strat
    result["cagr_since_capital"] = strat["cagr_since_capital"]
    result["cagr_engine_style"] = eng_cagr
    result["strategy_engine_style"] = {
        "cagr": eng_cagr, "cagr_engine_style": eng_cagr,
        "cagr_since_capital": strat["cagr_since_capital"],
        "sharpe": strat["sharpe"], "max_dd": strat["max_dd"],
        "final": final_after, "base_first_session_nav": first_nav,
        "first_session": str(first_session.date()),
        "last_session": str(last_session.date()),
        "years": float(years_eng)}
    result["indices_window"] = {}
    result["indices_window_engine_style"] = {}
    result["beaten_window"] = {}
    for name in INDEX_NAMES:
        ds, tri = bundle.index_series[name]
        im = window_metrics(ds, tri, ws, we_eff)
        eng_idx = _index_engine_cagr(ds, tri, ws, we_eff)
        im["cagr_since_capital"] = im["cagr"]
        im["cagr_engine_style"] = eng_idx["cagr_engine_style"]
        im["first_session_close"] = eng_idx["first"]
        im["last_session_close"] = eng_idx["last"]
        result["indices_window"][name] = im
        result["indices_window_engine_style"][name] = {
            "cagr": eng_idx["cagr_engine_style"],
            "cagr_engine_style": eng_idx["cagr_engine_style"],
            "cagr_since_capital": im["cagr_since_capital"],
            "sharpe": im["sharpe"], "max_dd": im["max_dd"],
            "final": eng_idx["last"], "first": eng_idx["first"],
            "first_date": eng_idx["first_date"],
            "last_date": eng_idx["last_date"]}
        result["beaten_window"][name] = bool(
            eng_cagr > eng_idx["cagr_engine_style"]
            and strat["sharpe"] > im["sharpe"]
            and strat["max_dd"] >= im["max_dd"])
    result["passes_all_five_window"] = bool(all(result["beaten_window"].values()))
    if is_default:
        all_beaten = True
        idx_metrics = {}
        for name in INDEX_NAMES:
            ds, tri = bundle.index_series[name]
            idx_metrics[name] = {w: window_metrics(ds, tri, s, e) for w, (s, e) in WINDOWS.items()}
        for wname, (s, e) in WINDOWS.items():
            result["windows"][wname] = window_metrics(nav_dates, nav_values, s, e)
        for name in INDEX_NAMES:
            result["indices"][name] = idx_metrics[name]
            beat_all = all(
                result["windows"][w]["cagr"] > idx_metrics[name][w]["cagr"]
                and result["windows"][w]["sharpe"] > idx_metrics[name][w]["sharpe"]
                and result["windows"][w]["max_dd"] >= idx_metrics[name][w]["max_dd"]
                for w in WINDOWS)
            result["beaten"][name] = bool(beat_all)
            all_beaten = all_beaten and beat_all
    else:
        result["windows"][label] = strat
        for name in INDEX_NAMES:
            result["indices"][name] = {label: result["indices_window"][name]}
        result["beaten"] = dict(result["beaten_window"])
        all_beaten = result["passes_all_five_window"]
    result["diagnostics"] = {"order_outcomes": sim["outcomes"]}
    result["passes_all_five"] = bool(all_beaten)
    result["n_beaten"] = int(sum(result["beaten"].values()))
    return result


def bundle_sessions_before(bundle: Bundle, sessions, window_start=None):
    # sessions strictly before the window still present in px data
    ws = WINDOW_START if window_start is None else pd.Timestamp(window_start).normalize()
    out = set()
    for a in bundle.px_raw.values():
        for d in a["dates"]:
            ts = pd.Timestamp(d)
            if ts < ws:
                out.add(ts)
    return sorted(out)


# ----------------------------------------------------------------------
# Guarded live mode (T-296): lock + one logged look, else refuse.
#
# What we do about the snapshot hash: we ALWAYS hash the three files
# ourselves (streaming SHA-256), including the snapshot, and never
# reuse a recorded hash.  The permitted reuse shortcut (same path +
# size + mtime as recorded) is therefore never taken, so no size/mtime
# shortcut can smuggle a changed snapshot past the guard.  If the lock
# record does carry a path or a size for a file, those must also match
# the file actually loaded (path compared by basename, so a bare
# filename and a full path to the same file both pass).
# ----------------------------------------------------------------------
def _sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


_KIND_ALIASES = {
    "snapshot": {"snapshot", "truth", "truthsnapshot", "duckdb",
                 "snapshotfile", "snapshotpath", "snapshotduckdb"},
    "panel": {"panel", "forwardpanel", "panelfile", "panelpath"},
    "features": {"features", "feature", "featuresfile", "featurefile",
                 "insiderfeatures", "insiderfeaturefile",
                 "insiderfeaturesfile"},
}
_CONTAINER_KEYS = {"files", "filehashes", "hashes", "sha256", "artifacts",
                   "inputs"}


def _norm_key(k) -> str:
    return "".join(ch for ch in str(k).lower() if ch.isalnum())


def _key_kind(k, kind: str) -> bool:
    nk = _norm_key(k)
    for suffix in ("sha256", "hash", "sha"):
        if nk.endswith(suffix) and len(nk) > len(suffix):
            nk = nk[: -len(suffix)]
            break
    if nk in _KIND_ALIASES[kind]:
        return True
    # filename keys ("truth_2026-12-08.duckdb", "forward_panel.parquet", ...)
    base = _norm_key(Path(str(k)).name)
    if kind == "snapshot" and ("duckdb" in base or "truth" in base or "snapshot" in base):
        return True
    if kind == "panel" and "panel" in base:
        return True
    if kind == "features" and "feature" in base:
        return True
    return False


def _lock_candidates(record: dict, kind: str) -> list:
    found: list = []

    def scan(container):
        if not isinstance(container, dict):
            return
        for k, v in container.items():
            if _key_kind(k, kind):
                found.append(v)
            elif _norm_key(k) in _CONTAINER_KEYS and isinstance(v, dict):
                scan(v)

    scan(record)
    return found


def _normalize_entry(entry, actual_path) -> list[dict]:
    out: list[dict] = []
    if isinstance(entry, list):
        for e in entry:
            out.extend(_normalize_entry(e, actual_path))
    elif isinstance(entry, dict):
        norm = {_norm_key(k): v for k, v in entry.items()}
        h = next((norm[k] for k in ("sha256", "hash", "sha", "value", "digest")
                  if k in norm), None)
        p = next((norm[k] for k in ("path", "file", "filepath", "filename",
                                    "name", "location") if k in norm), None)
        s = next((norm[k] for k in ("size", "sizebytes", "bytes")
                  if k in norm), None)
        out.append({"sha256": None if h is None else str(h),
                    "path": None if p is None else str(p), "size": s})
    elif isinstance(entry, str):
        v = entry.strip()
        if len(v) == 64 and all(c in "0123456789abcdefABCDEF" for c in v):
            out.append({"sha256": v, "path": None, "size": None})
        else:
            out.append({"sha256": None, "path": v, "size": None})
    return out


def _choose_lock_entry(record: dict, kind: str, actual_path) -> dict:
    cands: list[dict] = []
    for raw in _lock_candidates(record, kind):
        cands.extend(_normalize_entry(raw, actual_path))
    if not cands:
        raise LiveGuardError(
            f"lock record has no recorded SHA-256 for the {kind} file")
    actual_base = Path(str(actual_path)).name.lower()
    for c in cands:
        if c["path"] and Path(c["path"]).name.lower() == actual_base:
            return c
    if len(cands) == 1:
        return cands[0]
    for c in cands:
        if c["sha256"] and not c["path"]:
            return c
    return cands[0]


def _raw_dicts_for(record: dict, kind: str) -> list[dict]:
    out: list[dict] = []
    for raw in _lock_candidates(record, kind):
        items = raw if isinstance(raw, list) else [raw]
        for it in items:
            if isinstance(it, dict):
                out.append({str(k): v for k, v in it.items()})
    return out


def _record_seal_candidates(record: dict, snapshot, panel, features) -> set:
    """Candidate ``record_sha256`` values for a lock record.

    Documented definition (STRATEGY_CHECK.md, "Lock record"): the
    SHA-256 of the canonical JSON of the identity fields
    ``lock_id``, ``engine_signature``, ``spec_sha256`` and the
    snapshot/panel/extra-feature file hashes.  Canonical form used
    here, first: ``json.dumps(payload, sort_keys=True,
    separators=(",", ":"))`` with payload
    ``{lock_id, engine_signature, spec_sha256, snapshot_sha256,
    panel_sha256, extra_feature_sha256: {recorded path: hash}}``.
    The doc lists the fields but not the payload's exact key
    spellings for the file hashes, so the straightforward flat and
    nested spellings of the same fields (``snapshot``/``panel``/
    ``extra_features`` entries as recorded, hash-only sub-objects,
    hash lists/dicts under the usual key names) are all generated
    and the seal is accepted if it matches any of them.  Every
    candidate covers every identity field, so editing any one of
    them without re-sealing fails all candidates.
    """
    snap_e = _choose_lock_entry(record, "snapshot", snapshot)
    panel_e = _choose_lock_entry(record, "panel", panel)
    # every recorded feature/extra entry (the seal covers them all)
    feat_entries: list[dict] = []
    seen: set = set()
    for raw in _lock_candidates(record, "features"):
        for e in _normalize_entry(raw, features):
            if e["sha256"] is None:
                continue
            key = (e["path"], e["sha256"].lower())
            if key not in seen:
                seen.add(key)
                feat_entries.append(e)
    if not feat_entries:
        feat_entries = [_choose_lock_entry(record, "features", features)]
    feat_sorted = sorted(feat_entries,
                         key=lambda e: (e["path"] or str(features), e["sha256"] or ""))
    raw_feat = _raw_dicts_for(record, "features")

    def raw_for(kind, chosen):
        for d in _raw_dicts_for(record, kind):
            norm = {_norm_key(k): v for k, v in d.items()}
            h = norm.get("sha256") or norm.get("hash")
            if h is not None and str(h).lower() == str(chosen["sha256"]).lower():
                return d
        return {"sha256": chosen["sha256"]}

    snap_forms = [("snapshot_sha256", snap_e["sha256"]),
                  ("snapshot", snap_e["sha256"]),
                  ("snapshot", {"sha256": snap_e["sha256"]}),
                  ("snapshot", raw_for("snapshot", snap_e))]
    panel_forms = [("panel_sha256", panel_e["sha256"]),
                   ("panel", panel_e["sha256"]),
                   ("panel", {"sha256": panel_e["sha256"]}),
                   ("panel", raw_for("panel", panel_e))]
    extra_forms = [
        {str(e["path"] or features): str(e["sha256"]).lower() for e in feat_sorted},
        [str(e["sha256"]).lower() for e in feat_sorted],
        {Path(str(e["path"] or features)).name: str(e["sha256"]).lower()
         for e in feat_sorted},
        [{"path": str(e["path"] or features), "sha256": str(e["sha256"]).lower()}
         for e in feat_sorted],
    ]
    if len(feat_sorted) == 1:
        extra_forms.append(str(feat_sorted[0]["sha256"]).lower())
    if raw_feat:
        extra_forms.append(raw_feat)
    extra_keys = ["extra_feature_sha256", "extra_features_sha256", "extra_sha256",
                  "features_sha256", "feature_sha256", "extra_features"]
    payloads: list[dict] = []
    seen_json: set = set()
    for skey, sval in snap_forms:
        for pkey, pval in panel_forms:
            for ekey in extra_keys:
                for eval_ in extra_forms:
                    payload = {"lock_id": record.get("lock_id"),
                               "engine_signature": record.get("engine_signature"),
                               "spec_sha256": record.get("spec_sha256"),
                               skey: sval, pkey: pval, ekey: eval_}
                    blob = json.dumps(payload, sort_keys=True,
                                      separators=(",", ":"))
                    if blob not in seen_json:
                        seen_json.add(blob)
                        payloads.append(payload)
    candidates: set = set()
    for payload in payloads:
        for separators in ((",", ":"), (", ", ": ")):
            for ensure_ascii in (True, False):
                blob = json.dumps(payload, sort_keys=True, separators=separators,
                                  ensure_ascii=ensure_ascii).encode("utf-8")
                candidates.add(hashlib.sha256(blob).hexdigest())
    return candidates


def _verify_record_seal(record: dict, snapshot, panel, features) -> str:
    """Verify ``record_sha256``; refuse on absence or mismatch."""
    recorded = record.get("record_sha256")
    if not isinstance(recorded, str) or not recorded.strip():
        raise LiveGuardError(
            "lock record has no record_sha256 seal; refuse (re-seal or re-lock it)")
    recorded = recorded.strip().lower()
    if len(recorded) != 64 or any(c not in "0123456789abcdef" for c in recorded):
        raise LiveGuardError(f"lock record_sha256 {recorded!r} is not 64 hex chars")
    spec = record.get("spec_sha256")
    if not isinstance(spec, str) or not spec.strip():
        raise LiveGuardError(
            "lock record has no spec_sha256; cannot verify the record_sha256 seal")
    candidates = _record_seal_candidates(record, snapshot, panel, features)
    if recorded not in candidates:
        raise LiveGuardError(
            f"record_sha256 mismatch: lock records {recorded}, but the canonical "
            f"JSON of its identity fields (lock_id, engine_signature, "
            f"spec_sha256, snapshot/panel/extra file hashes) hashes to a "
            f"different value; the record was edited after sealing")
    return recorded


def validate_live_looks(live_looks_path, lock_id: str) -> int:
    """Every line must be valid UTF-8 JSON with a string ``lock_id``;
    exactly one line must carry ``lock_id``.  Returns 1 on success."""
    path = Path(DEFAULT_LIVE_LOOKS_PATH if live_looks_path is None else live_looks_path)
    if not path.is_file():
        raise LiveGuardError(f"live-looks file not found: {path}")
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LiveGuardError(
            f"live-looks file {path} is not valid UTF-8: {exc}") from exc
    except OSError as exc:
        raise LiveGuardError(f"cannot read live-looks file {path}: {exc}") from exc
    lines = text.splitlines()
    if not lines:
        raise LiveGuardError(f"live-looks file {path} is empty: no logged look")
    matches = 0
    for i, line in enumerate(lines, 1):
        if not line.strip():
            raise LiveGuardError(f"live-looks line {i} in {path} is empty")
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LiveGuardError(
                f"live-looks line {i} in {path} is not valid JSON: {exc}") from exc
        if not isinstance(obj, dict) or not isinstance(obj.get("lock_id"), str):
            raise LiveGuardError(
                f"live-looks line {i} in {path} has no string lock_id")
        if obj["lock_id"] == lock_id:
            matches += 1
    if matches != 1:
        raise LiveGuardError(
            f"live-looks file {path} has {matches} line(s) with lock_id "
            f"{lock_id!r}; exactly one logged look is required")
    return matches


def validate_live_lock(lock_file, snapshot, panel, features,
                       live_looks_path=None) -> dict:
    """Guard checks for live mode; raises ``LiveGuardError`` on any failure.

    (a) recorded SHA-256 of snapshot, panel and features equal the
    hashes of the files actually loaded (hashed here, streamed);
    (b) non-empty ``engine_signature``, ``lock_id`` equal to the
    lock file stem, and a valid ``record_sha256`` seal over those
    identity fields plus ``spec_sha256`` (absent or mismatched seal
    refuses); (c) the looks file holds exactly one look for
    this ``lock_id`` (see ``validate_live_looks``).
    """
    lp = Path(lock_file)
    if not lp.is_file():
        raise LiveGuardError(f"lock file not found: {lp}")
    try:
        record = json.loads(lp.read_bytes().decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise LiveGuardError(f"lock file {lp} is not valid UTF-8: {exc}") from exc
    except (json.JSONDecodeError, OSError) as exc:
        raise LiveGuardError(f"lock file {lp} is not valid JSON: {exc}") from exc
    if not isinstance(record, dict):
        raise LiveGuardError(f"lock file {lp} does not contain a JSON object")
    lock_id = record.get("lock_id")
    if not isinstance(lock_id, str) or not lock_id:
        raise LiveGuardError("lock record has no non-empty string lock_id")
    if lock_id != lp.stem:
        raise LiveGuardError(
            f"lock_id {lock_id!r} does not equal the lock file stem {lp.stem!r}")
    sig = record.get("engine_signature")
    if not isinstance(sig, str) or not sig.strip():
        raise LiveGuardError("lock record has no non-empty engine_signature")
    seal = _verify_record_seal(record, snapshot, panel, features)
    hashes = {}
    for kind, actual in (("snapshot", snapshot), ("panel", panel),
                         ("features", features)):
        entry = _choose_lock_entry(record, kind, actual)
        recorded = entry["sha256"]
        if recorded is None:
            raise LiveGuardError(
                f"lock record has no recorded SHA-256 for the {kind} file")
        recorded = recorded.strip().lower()
        if len(recorded) != 64 or any(c not in "0123456789abcdef" for c in recorded):
            raise LiveGuardError(
                f"lock record {kind} SHA-256 {recorded!r} is not 64 hex chars")
        if entry["path"] and Path(entry["path"]).name.lower() != Path(str(actual)).name.lower():
            raise LiveGuardError(
                f"lock record {kind} path {entry['path']!r} is not the file "
                f"being loaded ({actual})")
        try:
            actual_hash = _sha256_file(actual)
        except OSError as exc:
            raise LiveGuardError(
                f"cannot hash the {kind} file {actual}: {exc}") from exc
        if recorded != actual_hash:
            raise LiveGuardError(
                f"{kind} SHA-256 mismatch: lock records {recorded}, "
                f"but {actual} hashes to {actual_hash}")
        if entry["size"] is not None:
            try:
                recorded_size = int(float(str(entry["size"]).replace(",", "")))
            except (TypeError, ValueError):
                recorded_size = None
            if recorded_size is not None and recorded_size != Path(str(actual)).stat().st_size:
                raise LiveGuardError(
                    f"{kind} size mismatch: lock records {recorded_size} bytes, "
                    f"but {actual} is {Path(str(actual)).stat().st_size} bytes")
        hashes[kind] = actual_hash
    validate_live_looks(live_looks_path, lock_id)
    return {"lock_id": lock_id, "sha256": hashes, "record_sha256": seal}


def _parse_window_date(value, label: str) -> pd.Timestamp:
    try:
        ts = pd.Timestamp(value)
    except (ValueError, TypeError) as exc:
        raise LiveGuardError(f"invalid {label} date {value!r}: {exc}") from exc
    if pd.isna(ts):
        raise LiveGuardError(f"invalid {label} date {value!r}")
    return ts.normalize()


def _refuse_2026(start, end, live: bool = False):
    if not live and pd.Timestamp(end).normalize() >= LIVE_START:
        raise LiveGuardError(
            f"window {pd.Timestamp(start).date()}..{pd.Timestamp(end).date()} "
            f"touches 2026; refused without --window live "
            f"(blind 2026 needs the lock and the one logged look)")


def run_cleanroom(snapshot: str, panel: str, features: str,
                  cfg: dict | None = None, window_start=None, window_end=None,
                  live: bool = False, lock_file=None, live_looks=None,
                  window_label: str | None = None) -> dict:
    """Run the clean-room strategy (default window 2021-2025).

    ``window_start``/``window_end`` together run that past window.
    ``live=True`` runs 2026-01-01 to the last data day and requires
    ``lock_file`` (guarded; see ``validate_live_lock``).  Any window
    touching 2026 without ``live`` raises ``LiveGuardError``.
    """
    cfg = {**default_config(), **(cfg or {})}
    if live:
        if window_start is not None or window_end is not None:
            raise LiveGuardError(
                "--window live cannot be combined with --window-start/--window-end")
        if not lock_file:
            raise LiveGuardError("--window live requires --lock-file LOCK.json")
        guard = validate_live_lock(lock_file, snapshot, panel, features, live_looks)
        bundle = load_bundle(snapshot, panel, features, cfg,
                             window_start=LIVE_START, unbounded_end=True)
        result = run_bundle(bundle, cfg, window_start=LIVE_START, window_end=None,
                            window_label=window_label or "live")
        result["live_lock"] = guard
        return result
    if lock_file or live_looks:
        raise LiveGuardError(
            "--lock-file/--live-looks are only used with --window live")
    if window_start is None and window_end is None:
        bundle = load_bundle(snapshot, panel, features, cfg)
        return run_bundle(bundle, cfg)
    if window_start is None or window_end is None:
        raise LiveGuardError(
            "--window-start and --window-end must be given together")
    ws = _parse_window_date(window_start, "window-start")
    we = _parse_window_date(window_end, "window-end")
    if ws > we:
        raise LiveGuardError(
            f"window-start {ws.date()} is after window-end {we.date()}")
    _refuse_2026(ws, we)
    bundle = load_bundle(snapshot, panel, features, cfg, ws, we)
    return run_bundle(bundle, cfg, ws, we, window_label=window_label)


def _fmt_pct(x: float) -> str:
    return f"{x * 100:+.4f}%"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strategy_cleanroom")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--snapshot", required=True)
    r.add_argument("--panel", required=True)
    r.add_argument("--features", required=True)
    r.add_argument("--out", default=None)
    r.add_argument("--config", default=None,
                   help="JSON file with config overrides (sensitivity runs)")
    r.add_argument("--window-start", default=None, metavar="YYYY-MM-DD",
                   help="past window start (with --window-end); refused if it touches 2026")
    r.add_argument("--window-end", default=None, metavar="YYYY-MM-DD",
                   help="past window end (with --window-start)")
    r.add_argument("--window", default=None, metavar="live",
                   help="only 'live' is accepted: guarded 2026 run, needs --lock-file")
    r.add_argument("--lock-file", default=None,
                   help="LOCK.json for --window live (lock_id must equal the file stem)")
    r.add_argument("--live-looks", default=None,
                   help=f"looks file for --window live (default {DEFAULT_LIVE_LOOKS_PATH})")
    args = ap.parse_args(argv)
    cfg = default_config()
    if args.config:
        with open(args.config, encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    if args.window is not None and args.window != "live":
        print(f"refused: --window {args.window!r} is not accepted; "
              f"use --window live or --window-start/--window-end", file=sys.stderr)
        return 2
    try:
        result = run_cleanroom(
            args.snapshot, args.panel, args.features, cfg,
            window_start=args.window_start, window_end=args.window_end,
            live=args.window == "live", lock_file=args.lock_file,
            live_looks=args.live_looks)
    except LiveGuardError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, default=str)
    if set(result["windows"]) == {"learn", "check", "prove"}:
        for w in ("learn", "check", "prove"):
            m = result["windows"][w]
            print(f"{w}: CAGR {_fmt_pct(m['cagr'])}  Sharpe {m['sharpe']:.4f}  "
                  f"maxDD {_fmt_pct(m['max_dd'])}  final Rs {m['final']:,.2f}")
    else:
        m = result["strategy"]
        winfo = result["window"]
        print(f"window {winfo['label']} {winfo['start']}..{winfo['end']}: "
              f"CAGR since Rs 1 crore {_fmt_pct(m['cagr_since_capital'])}  "
              f"CAGR engine-style {_fmt_pct(m['cagr_engine_style'])}  "
              f"Sharpe {m['sharpe']:.4f}  "
              f"maxDD {_fmt_pct(m['max_dd'])}  final Rs {m['final']:,.2f}")
        print(f"final NAV before liquidation Rs {result['final_nav_before_liquidation']:,.2f}  "
              f"after liquidation (0.15% fee only) Rs {result['final_nav_after_liquidation_fee_only']:,.2f}  "
              f"after liquidation (fee+tax) Rs {result['final_nav_after_liquidation']:,.2f}  "
              f"liquidation fee Rs {result['liquidation_fee_inr']:,.2f}  "
              f"liquidation tax Rs {result['liquidation_tax_inr']:,.2f}")
        for name, im in result["indices_window"].items():
            print(f"  {name}: CAGR since-window-start {_fmt_pct(im['cagr_since_capital'])}  "
                  f"CAGR engine-style {_fmt_pct(im['cagr_engine_style'])}  "
                  f"Sharpe {im['sharpe']:.4f}  "
                  f"maxDD {_fmt_pct(im['max_dd'])}  final {im['final']:,.2f}  "
                  f"beaten={result['beaten_window'][name]}")
        print(f"passes_all_five_window={result['passes_all_five_window']}")
    t = result["totals"]
    print(f"costs Rs {t['costs_inr']:,.2f}  tax Rs {t['tax_inr']:,.2f}  "
          f"orders {t['orders']} (buy {t['buy_orders']}, sell {t['sell_orders']})  "
          f"slices {t['executed_slices']}  dropped buys {t['dropped_buy_orders']}  "
          f"forced sells {t['forced_sell_orders']}")
    print(f"beaten {result['n_beaten']}/5  passes_all_five={result['passes_all_five']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
