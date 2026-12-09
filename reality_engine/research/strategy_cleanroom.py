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
"""

from __future__ import annotations

import argparse
import bisect
import json
from collections import deque
from dataclasses import dataclass, field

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


def load_bundle(snapshot: str, panel_path: str, features_path: str,
                cfg: dict) -> Bundle:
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
            [cfg["px_start"], str(WINDOW_END.date())],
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
                         if WINDOW_START <= pd.Timestamp(d) <= WINDOW_END})
    return Bundle(tax_rules=tax_rules, index_series=index_series, px_raw=px_raw,
                  sessions=sess_dates, panel_dates=panel_dates,
                  panel_entities=panel_entities, features=features)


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


def compute_selections(bundle: Bundle, px: dict[str, _Px], cfg: dict):
    """Top-20 lists per signal date: [(entity, feature, adv20)].

    Also returns the ADV20 of each selected name for the 10% cap.
    """
    if cfg["first_signal_mode"] == "pre_window":
        first_sig = max(d for d in bundle.panel_dates if d < WINDOW_START)
    else:
        first_sig = min(d for d in bundle.panel_dates if d >= WINDOW_START)
    mdates = _market_dates(px) if cfg.get("adv_window") == "market20" else None
    selections = {}
    for d in bundle.panel_dates:
        if d < first_sig or d > WINDOW_END:
            continue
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


def run_bundle(bundle: Bundle, cfg: dict | None = None) -> dict:
    cfg = {**default_config(), **(cfg or {})}
    px = _prepare_px(bundle, cfg)
    sessions = bundle.sessions
    mdates = _market_dates(px) if cfg.get("adv_window") == "market20" else None
    selections = compute_selections(bundle, px, cfg)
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
    pre = [d for d in bundle_sessions_before(bundle, sessions)]
    nav_dates = ([pre[-1]] if pre else [WINDOW_START - pd.Timedelta(days=1)]) + list(sim["nav_dates"])
    nav_values = [CAPITAL] + list(sim["nav"])

    result: dict = {"config": {k: cfg[k] for k in sorted(cfg)},
                    "windows": {}, "indices": {}, "beaten": {},
                    "totals": {k: sim[k] for k in
                               ("costs_inr", "tax_inr", "orders", "buy_orders",
                                "sell_orders", "executed_slices", "cancelled_orders",
                                "dropped_buy_orders", "dropped_buy_value_inr",
                                "forced_sell_orders", "pending_at_end", "min_cash",
                                "days_cash_only", "final_nav", "cash")},
                    "final_holdings_n": len(sim["holdings"])}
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
    result["diagnostics"] = {"order_outcomes": sim["outcomes"]}
    result["passes_all_five"] = bool(all_beaten)
    result["n_beaten"] = int(sum(result["beaten"].values()))
    return result


def bundle_sessions_before(bundle: Bundle, sessions):
    # sessions strictly before the window still present in px data
    out = set()
    for a in bundle.px_raw.values():
        for d in a["dates"]:
            ts = pd.Timestamp(d)
            if ts < WINDOW_START:
                out.add(ts)
    return sorted(out)


def run_cleanroom(snapshot: str, panel: str, features: str,
                  cfg: dict | None = None) -> dict:
    cfg = {**default_config(), **(cfg or {})}
    bundle = load_bundle(snapshot, panel, features, cfg)
    return run_bundle(bundle, cfg)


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
    args = ap.parse_args(argv)
    cfg = default_config()
    if args.config:
        with open(args.config, encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    result = run_cleanroom(args.snapshot, args.panel, args.features, cfg)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, default=str)
    for w in ("learn", "check", "prove"):
        m = result["windows"][w]
        print(f"{w}: CAGR {_fmt_pct(m['cagr'])}  Sharpe {m['sharpe']:.4f}  "
              f"maxDD {_fmt_pct(m['max_dd'])}  final Rs {m['final']:,.2f}")
    t = result["totals"]
    print(f"costs Rs {t['costs_inr']:,.2f}  tax Rs {t['tax_inr']:,.2f}  "
          f"orders {t['orders']} (buy {t['buy_orders']}, sell {t['sell_orders']})  "
          f"slices {t['executed_slices']}  dropped buys {t['dropped_buy_orders']}  "
          f"forced sells {t['forced_sell_orders']}")
    print(f"beaten {result['n_beaten']}/5  passes_all_five={result['passes_all_five']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
