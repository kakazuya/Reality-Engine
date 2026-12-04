"""Trading limits from ``tasks/FRAMEWORK.md`` sections 2-5, as pure checks.

Stdlib only, no database, no model; every backtest or order that claims to
obey the framework passes through here.

* Section 2 (trading rules): cash equities long only; Rs 1 cr actual
  capital (Rs 10 cr only for capacity curves); a position never exceeds 10%
  of ADV; stocks under Rs 10 raw price excluded unless a structural shift
  is confirmed by technicals; fixed 0.30% per round trip; results are
  scored after tax.
* Section 3 (benchmark): one index chosen in advance from five candidates
  by best trailing 12-month return, re-chosen monthly, never using the
  period it judges.
* Section 4 (risk and money management): new strategy allocation 10% of
  capital; strategy killed on drawdown strictly over 8% of its allocation;
  portfolio drawdown limit 5%, widened to 8% only while the benchmark is
  also falling; positions sized inside the ADV cap.
* Section 5 (how a strategy is proven): 2019-2020 warm-up only, 2021-2025
  proof window, all of 2026 live; mandatory fluke control (BH survivors,
  deflated Sharpe, placebo p-values).

Assumptions (ours, not framework text): the 20-session ADV window (minimum
5 valid sessions) is our choice, the framework names no window; cost is a
flat 0.30% subtracted from the round-trip return; tax rates come from
``sip_backtest.TAX_SCHEDULE`` and must be re-verified against the current
Finance Act before live use.
"""

from __future__ import annotations

import bisect
import datetime
import math
import statistics
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from reality_engine.processing import sip_backtest as sb

CAPITAL_INR = 1e7
CAPACITY_CAPITAL_INR = 1e8
ADV_CAP_FRACTION = 0.10
ADV_WINDOW_SESSIONS = 20
ADV_MIN_SESSIONS = 5
PENNY_PRICE_INR = 10.0
ROUND_TRIP_COST = 0.003
STRATEGY_ALLOCATION = 0.10
STRATEGY_KILL_DD = 0.08
PORTFOLIO_DD_LIMIT = 0.05
PORTFOLIO_DD_LIMIT_MARKET_FALLING = 0.08
WARMUP_START = "2019-01-01"
PROVE_START = "2021-01-01"
PROVE_END = "2025-12-31"
LIVE_START = "2026-01-01"
BENCHMARK_CANDIDATES = (
    "NIFTY SMALLCAP 250", "BSE 250 SMALLCAP", "NIFTY MIDCAP 150",
    "BSE SENSEX", "BSE IPO",
)
BENCHMARK_LOOKBACK_MONTHS = 12
BH_Q = 0.10
_EULER_GAMMA = 0.5772156649015329


def limits_summary() -> Dict[str, Any]:
    """Every limit as a snake_case dict, with the full tax schedule."""
    return {
        "capital_inr": CAPITAL_INR, "capacity_capital_inr": CAPACITY_CAPITAL_INR,
        "adv_cap_fraction": ADV_CAP_FRACTION,
        "adv_window_sessions": ADV_WINDOW_SESSIONS,
        "adv_min_sessions": ADV_MIN_SESSIONS,
        "penny_price_inr": PENNY_PRICE_INR, "round_trip_cost": ROUND_TRIP_COST,
        "strategy_allocation": STRATEGY_ALLOCATION,
        "strategy_kill_dd": STRATEGY_KILL_DD,
        "portfolio_dd_limit": PORTFOLIO_DD_LIMIT,
        "portfolio_dd_limit_market_falling": PORTFOLIO_DD_LIMIT_MARKET_FALLING,
        "warmup_start": WARMUP_START, "prove_start": PROVE_START,
        "prove_end": PROVE_END, "live_start": LIVE_START,
        "benchmark_candidates": list(BENCHMARK_CANDIDATES),
        "benchmark_lookback_months": BENCHMARK_LOOKBACK_MONTHS,
        "bh_q": BH_Q, "tax_schedule": list(sb.TAX_SCHEDULE),
    }


def _valid(x: Any) -> Optional[float]:
    """Finite positive float, or None (the usable-price convention)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def _finite(x: Any) -> Optional[float]:
    """Finite float (zeros and negatives allowed), or None."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _row(row: Any, key: str, default: Any = None) -> Any:
    """Read a key from a dict or sqlite3.Row without requiring ``.get``."""
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _d(s: Any) -> datetime.date:
    """Date from the first 10 characters of an ISO date string."""
    return datetime.date.fromisoformat(str(s).strip()[:10])


def _minus_months(date: datetime.date, n: int) -> datetime.date:
    """``date`` shifted back ``n`` months, day clamped to the month end."""
    year, month0 = divmod(date.year * 12 + date.month - 1 - n, 12)
    month = month0 + 1
    if month == 12:
        nxt = datetime.date(year + 1, 1, 1)
    else:
        nxt = datetime.date(year, month + 1, 1)
    last = (nxt - datetime.timedelta(days=1)).day
    return datetime.date(year, month, min(date.day, last))


def adv_traded_value(
    values: Iterable[Any], window: int = ADV_WINDOW_SESSIONS,
    min_sessions: int = ADV_MIN_SESSIONS,
) -> Optional[float]:
    """Mean of the last ``window`` valid values; None below min sessions."""
    kept = [v for v in (_valid(x) for x in (values or [])) if v is not None]
    if len(kept) < min_sessions:
        return None
    tail = kept[-window:] if window and window > 0 else kept
    return sum(tail) / len(tail) if len(tail) >= min_sessions else None


def max_position_value(adv: Any) -> float:
    """Largest allowed position at 10% of ADV; 0.0 when ADV is invalid."""
    a = _valid(adv)
    return ADV_CAP_FRACTION * a if a is not None else 0.0


def cap_position(desired_value: Any, adv: Any) -> float:
    """Desired position clipped to [0, 10% of ADV]; 0.0 for invalid ADV."""
    if _valid(adv) is None:
        return 0.0
    return max(0.0, min(_valid(desired_value) or 0.0, max_position_value(adv)))


def penny_eligible(
    raw_price: Any, structural_shift: bool = False,
    technical_confirm: bool = False,
) -> Tuple[bool, str]:
    """Rs 10 penny gate: both a structural shift and technicals are needed."""
    price = _valid(raw_price)
    if price is None:
        return False, "no_price"
    if price >= PENNY_PRICE_INR:
        return True, "ok"
    if structural_shift and technical_confirm:
        return True, "penny_exception"
    return False, "penny"


def net_return(entry_price: Any, exit_price: Any) -> Optional[float]:
    """Round-trip return after the flat 0.30% cost; None on bad prices."""
    entry, exit_ = _valid(entry_price), _valid(exit_price)
    if entry is None or exit_ is None:
        return None
    return exit_ / entry - 1.0 - ROUND_TRIP_COST


def post_tax_gain(
    buy_date: Any, sell_date: Any, gain: Any, fy_ltcg_used: float = 0.0,
) -> Dict[str, Any]:
    """Tax on one realised gain under the sell date's regime.

    Long iff ``(sell - buy).days > LTCG_MIN_HOLD_DAYS`` (365 days is still
    short, matching ``sip_backtest``); ``fy_ltcg_used`` is the exemption
    already consumed in the sell date's financial year. A non-positive gain
    pays no tax and uses no exemption.
    """
    buy, sell = _d(buy_date), _d(sell_date)
    amount = float(gain)
    holding_days = (sell - buy).days
    regime = sb.rate_for(sell.isoformat())
    is_long = holding_days > sb.LTCG_MIN_HOLD_DAYS
    rate = float(regime["ltcg_rate"] if is_long else regime["stcg_rate"])
    exempt_used = 0.0
    if amount <= 0:
        tax = 0.0
    elif is_long:
        remaining = max(
            0.0, float(regime["ltcg_exempt"]) - float(fy_ltcg_used or 0.0))
        exempt_used = min(remaining, amount)
        tax = rate * (amount - exempt_used)
    else:
        tax = rate * amount
    return {
        "kind": "long" if is_long else "short",
        "holding_days": holding_days, "rate": rate, "tax": tax,
        "net": amount - tax, "exempt_used": exempt_used,
        "fy": sb.fy_of(sell.isoformat()), "regime": str(regime.get("label", "")),
    }


def choose_benchmark(
    index_closes: Mapping[str, Sequence[Tuple[Any, Any]]], as_of: Any,
    lookback_months: int = BENCHMARK_LOOKBACK_MONTHS,
    candidates: Sequence[str] = BENCHMARK_CANDIDATES,
) -> Dict[str, Any]:
    """Best trailing-return candidate known strictly before ``as_of``.

    ``end`` is the last valid close before ``as_of``; ``base`` the last
    valid close on/before ``as_of - lookback_months``, so the judged period
    never leaks into the choice. Candidates missing either are listed in
    ``missing``; ties go to the earlier candidate in ``candidates`` order.
    """
    as_of_day = _d(as_of)
    as_of_iso = as_of_day.isoformat()
    base_cut = _minus_months(as_of_day, lookback_months).isoformat()
    returns: Dict[str, float] = {}
    missing: List[str] = []
    for name in candidates:
        series: List[Tuple[str, float]] = []
        for pair in (index_closes or {}).get(name) or []:
            close = _valid(pair[1])
            if close is None:
                continue
            try:
                series.append((_d(pair[0]).isoformat(), close))
            except (TypeError, ValueError):
                continue
        series.sort()
        if not series:
            missing.append(name)
            continue
        days = [p[0] for p in series]
        i_end = bisect.bisect_left(days, as_of_iso) - 1
        i_base = bisect.bisect_right(days, base_cut) - 1
        if i_end < 0 or i_base < 0:
            missing.append(name)
            continue
        returns[name] = series[i_end][1] / series[i_base][1] - 1.0
    ranked = [n for n in candidates if n in returns]
    index = max(ranked, key=returns.get) if ranked else None
    return {
        "as_of": as_of_iso, "index": index,
        "trailing_return": returns[index] if index is not None else None,
        "lookback_months": lookback_months, "returns": returns,
        "missing": missing,
    }


def benchmark_schedule(
    index_closes: Mapping[str, Sequence[Tuple[Any, Any]]], start: Any,
    end: Any, lookback_months: int = BENCHMARK_LOOKBACK_MONTHS,
) -> List[Dict[str, Any]]:
    """Monthly choices on the 1st from the first 1st on/after ``start``."""
    start_day, end_day = _d(start), _d(end)
    cur = datetime.date(start_day.year, start_day.month, 1)
    if cur < start_day:
        cur = _minus_months(cur, -1)
    out: List[Dict[str, Any]] = []
    while cur <= end_day:
        out.append(choose_benchmark(index_closes, cur.isoformat(), lookback_months))
        cur = _minus_months(cur, -1)
    return out


def max_drawdown(navs: Iterable[Any]) -> float:
    """Max peak-to-trough drop as ``(peak - v) / peak``; 0.0 when empty."""
    peak: Optional[float] = None
    worst = 0.0
    for v in (_valid(x) for x in (navs or [])):
        if v is None:
            continue
        if peak is None or v > peak:
            peak = v
        worst = max(worst, (peak - v) / peak)
    return worst


def strategy_killed(
    navs: Iterable[Any], limit: float = STRATEGY_KILL_DD,
) -> Tuple[bool, Optional[int]]:
    """First index whose drawdown is strictly over ``limit``, else False."""
    peak: Optional[float] = None
    for i, v in enumerate([_valid(x) for x in (navs or [])]):
        if v is None:
            continue
        if peak is None or v > peak:
            peak = v
        if (peak - v) / peak > limit:
            return True, i
    return False, None


def portfolio_dd_limit(market_falling: bool) -> float:
    """5% normally, widened to 8% while the benchmark is also falling."""
    return PORTFOLIO_DD_LIMIT_MARKET_FALLING if market_falling else PORTFOLIO_DD_LIMIT


def portfolio_breach(
    port_navs: Sequence[Any], bench_closes: Sequence[Any],
) -> Optional[int]:
    """First index where the portfolio drawdown beats the allowed limit.

    Peak index ``p`` moves to ``t`` when the portfolio makes a new high
    (``v >= peak``); the market is falling at ``t`` when
    ``bench[t] < bench[p]``.
    """
    port, bench = list(port_navs or []), list(bench_closes or [])
    if len(port) != len(bench):
        raise ValueError("portfolio and benchmark series differ in length")
    peak: Optional[float] = None
    p = 0
    for t, v in enumerate([_valid(x) for x in port]):
        if v is None:
            continue
        if peak is None or v >= peak:
            peak, p = v, t
        dd = (peak - v) / peak if peak > 0 else 0.0
        b_t, b_p = _valid(bench[t]), _valid(bench[p])
        falling = b_t is not None and b_p is not None and b_t < b_p
        if dd > portfolio_dd_limit(falling):
            return t
    return None


def phase_of(date: Any) -> str:
    """'out' before 2019, 'warmup' 2019-2020, 'prove' 2021-2025, else live."""
    iso = str(date).strip()[:10]
    if iso < WARMUP_START:
        return "out"
    if iso < PROVE_START:
        return "warmup"
    return "prove" if iso <= PROVE_END else "live"


def bh_survivors(
    pvals: Iterable[Any], q: float = BH_Q, m_total: Optional[int] = None,
) -> List[bool]:
    """Benjamini-Hochberg survivors in input order.

    ``m`` is ``m_total`` when given (every test ever run, passed or not),
    else the number of p-values here. The largest ``k`` with
    ``p_(k) <= q * k / m`` sets the cutoff; the first ``k`` sorted values
    survive.
    """
    vals = [float(p) for p in (pvals or [])]
    n = len(vals)
    if n == 0:
        return []
    m = int(m_total) if m_total else n
    if m <= 0:
        return [False] * n
    order = sorted(range(n), key=lambda i: vals[i])
    cutoff = 0
    for k, i in enumerate(order, start=1):
        if vals[i] <= q * k / m:
            cutoff = k
    keep = set(order[:cutoff])
    return [i in keep for i in range(n)]


def _norm_cdf(x: float) -> float:
    return statistics.NormalDist().cdf(x)


def _norm_ppf(p: float) -> float:
    return statistics.NormalDist().inv_cdf(p)


def deflated_sharpe(
    sharpe: float, n_trials: int, n_obs: int, skew: float = 0.0,
    kurt: float = 3.0, trials_sr_var: Optional[float] = None,
) -> float:
    """Deflated Sharpe (Bailey & Lopez de Prado 2014), per-period Sharpe.

    SR0 is the expected maximum across ``n_trials`` independent trials at
    the given cross-trial Sharpe variance; one trial, or no variance
    supplied, gives the plain probabilistic Sharpe ratio.
    """
    n_trials, n_obs = int(n_trials), int(n_obs)
    if n_trials < 1:
        raise ValueError("n_trials must be >= 1")
    if n_obs < 2:
        raise ValueError("n_obs must be >= 2")
    sr = float(sharpe)
    if n_trials == 1 or not trials_sr_var:
        sr0 = 0.0
    else:
        g = _EULER_GAMMA
        sr0 = math.sqrt(float(trials_sr_var)) * (
            (1.0 - g) * _norm_ppf(1.0 - 1.0 / n_trials)
            + g * _norm_ppf(1.0 - 1.0 / (n_trials * math.e))
        )
    denom = 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr ** 2
    return _norm_cdf((sr - sr0) * math.sqrt(n_obs - 1) / math.sqrt(denom))


def placebo_p(observed: Any, placebo_values: Iterable[Any]) -> float:
    """(1 + #placebo >= observed) / (1 + n): never zero, finite sample."""
    vals = [float(p) for p in (placebo_values or [])]
    return (1.0 + sum(1 for p in vals if p >= float(observed))) / (1.0 + len(vals))


@dataclass(frozen=True)
class Signal:
    """One point-in-time signal, readable as of ``date_known``."""

    company: str
    date_known: str
    source: str
    name: str
    direction: int
    strength: Optional[float]
    detail: str = ""


def from_flow_signal_rows(rows: Iterable[Any]) -> List[Signal]:
    """Adapt T-235 ``flow_signal`` rows ('up'/'down' only)."""
    out: List[Signal] = []
    for row in rows or []:
        raw_direction = str(_row(row, "direction", "")).strip().lower()
        if raw_direction == "up":
            direction = 1
        elif raw_direction == "down":
            direction = -1
        else:
            raise ValueError(
                "unsupported T-235 direction: %r" % (_row(row, "direction"),))
        out.append(Signal(
            company=str(_row(row, "company", "")),
            date_known=str(_row(row, "date_known", ""))[:10],
            source="T-235", name=str(_row(row, "signal", "")),
            direction=direction, strength=_finite(_row(row, "strength")),
            detail=str(_row(row, "detail", "") or ""),
        ))
    return out


def from_factor_scores(rows: Iterable[Any]) -> List[Signal]:
    """Adapt T-211 factor-score rows; ``sign`` must be +1 or -1."""
    out: List[Signal] = []
    for row in rows or []:
        direction = int(_row(row, "sign"))
        if direction not in (1, -1):
            raise ValueError("unsupported T-211 sign: %r" % (direction,))
        out.append(Signal(
            company=str(_row(row, "company", "")),
            date_known=str(_row(row, "date_known", ""))[:10],
            source="T-211", name=str(_row(row, "factor", "")),
            direction=direction, strength=_finite(_row(row, "score")),
        ))
    return out


@dataclass
class OrderDecision:
    """Outcome of the order gate: accepted or not, sized value, reasons."""

    accepted: bool
    value: float
    reasons: List[str]


def gate_order(
    signal: Signal, *, as_of: Any, raw_price: Any, adv: Any,
    desired_value: Any, strategy_capital: Optional[float] = None,
    structural_shift: bool = False, technical_confirm: bool = False,
) -> OrderDecision:
    """Apply every section-2 order limit, then size within section 4.

    Reject reasons are collected, not short-circuited, so one order shows
    every limit it breaks. When nothing rejects it, the value is clipped to
    the strategy allocation and then to 10% of ADV.
    """
    capital = (STRATEGY_ALLOCATION * CAPITAL_INR
               if strategy_capital is None else float(strategy_capital))
    reasons: List[str] = []
    if str(signal.date_known)[:10] > str(as_of)[:10]:
        reasons.append("lookahead")
    if signal.direction != 1:
        reasons.append("long_only")
    price_ok, penny_reason = penny_eligible(
        raw_price, structural_shift, technical_confirm)
    exception = price_ok and penny_reason == "penny_exception"
    if not price_ok:
        reasons.append(penny_reason)
    if _valid(adv) is None:
        reasons.append("no_adv")
    if reasons:
        if exception:
            reasons.append("penny_exception")
        return OrderDecision(accepted=False, value=0.0, reasons=reasons)
    value = max(0.0, _finite(desired_value) or 0.0)
    if value > capital:
        value = capital
        reasons.append("strategy_cap")
    adv_cap = max_position_value(adv)
    if value > adv_cap:
        value = adv_cap
        reasons.append("adv_cap")
    if exception:
        reasons.append("penny_exception")
    return OrderDecision(accepted=value > 0.0, value=value, reasons=reasons)
