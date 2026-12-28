"""Point-in-time inputs and target windows. No filesystem or market-data access."""
from bisect import bisect_left, bisect_right
from calendar import monthrange
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from statistics import stdev
from typing import Mapping

from reality_engine.harness.benchmark import INDEX_NAMES, previous_year

IST = timezone(timedelta(hours=5, minutes=30))
START = datetime(2021, 1, 1, tzinfo=IST)
STOP = datetime(2027, 1, 1, tzinfo=IST)
HORIZONS = ("6M", "12M", "D1", "D5")


def local(t: datetime) -> datetime:
    if t.utcoffset() is None:
        raise ValueError("timestamp needs a timezone")
    return t.astimezone(IST)


def month(t: datetime) -> datetime:
    return local(t).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def shift(day: date, months: int) -> date:
    year, m = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, m + 1, min(day.day, monthrange(year, m + 1)[1]))


@dataclass(frozen=True)
class Sessions:
    """Verified common session closes, including lookback and horizon padding."""
    closes: tuple[datetime, ...]

    days: tuple[date, ...] = field(init=False)

    def __post_init__(self):
        days = tuple(local(t).date() for t in self.closes)
        if not days or tuple(sorted(set(days))) != days:
            raise ValueError("one close per date in ascending order required")
        object.__setattr__(self, "days", days)

    def month_ends(self):
        for t, following in zip(self.closes, self.closes[1:]):
            if START <= t < STOP and month(t) != month(following):
                yield t

    def window(self, horizon, anchor):
        """Anchor is month-end close or actual first release, for resolution only."""
        day = local(anchor).date()
        if horizon in ("D1", "D5"):
            i = bisect_left(self.closes, anchor)
            if i < len(self.closes) and self.closes[i] == anchor:
                raise ValueError("release exactly at close: quarantine")
            j = i + (0 if horizon == "D1" else 4)
        elif horizon in ("6M", "12M"):
            i = bisect_right(self.closes, anchor)
            if not i or self.closes[i-1] != anchor or i == len(self.days) or month(self.closes[i]) == month(anchor):
                raise ValueError("unverified month end")
            j = bisect_left(self.days, shift(day, int(horizon[:-1])))
        else:
            raise ValueError("unknown horizon")
        if not i or j >= len(self.days):
            raise ValueError("calendar incomplete")
        return self.closes[i-1], self.closes[j]


@dataclass(frozen=True)
class Bar:
    known: datetime
    total_return_level: float
    traded_inr: float | None = None
    valid: bool = True
    breaks: int = 0
    pauses: int = 0
    verified_zero_volume: bool = False
    zero_volume_mismatch: bool = False


def barriers(first: Bar, last: Bar) -> tuple[str, ...]:
    """Cumulative counters include the boundary day, so starting on it is safe."""
    return tuple(reason for reason, changed in (
        ("break", first.breaks != last.breaks),
        ("pause_over_30d", first.pauses != last.pauses),
    ) if changed)


@dataclass(frozen=True)
class Filing:
    public: datetime
    held: datetime


@dataclass(frozen=True)
class Member:
    isin: str
    sector: str | None
    known: datetime
    documents: Mapping[str, tuple[Filing, ...]]
    bars: Mapping[date, Bar]
    exclusion: str = ""


@dataclass(frozen=True)
class Features:
    isin: str
    cutoff: datetime
    sector: str | None
    adv: float | None
    vol60: float | None
    bucket: int | None = None
    exclusion: str = ""


    @property
    def adv20(self):
        return self.adv is not None and self.adv >= 200_000_000


def available(bar, cutoff):
    return bar is not None and local(bar.known) <= cutoff and bar.valid


def priced(bar, cutoff):
    return available(bar, cutoff) and isfinite(bar.total_return_level) and bar.total_return_level > 0


def universe(calendar: Sessions, cutoff: datetime, members):
    """Return every candidate, including exclusions. Caller supplies the dated roster."""
    end = bisect_right(calendar.closes, local(cutoff))
    if end < 5 or calendar.closes[end-1] != cutoff:
        raise ValueError("need five sessions through an exact close")
    result = {}
    for m in members:
        if not m.isin or m.isin in result:
            raise ValueError("missing or duplicate ISIN")
        f = Features(m.isin, cutoff, None, None, None)
        if local(m.known) > cutoff:
            result[m.isin] = replace(f, exclusion="roster unavailable")
            continue
        reason = m.exclusion
        for kind in ("call", "annual_report", "results"):
            if not any(max(local(x.public), local(x.held)) <= cutoff for x in m.documents.get(kind, ())):
                reason = reason or "missing " + kind
        bars = [m.bars.get(d) for d in calendar.days[max(end-61, 0):end]]
        adv = vol = None
        if all(b is not None and local(b.known) <= cutoff
               and (b.valid or (b.verified_zero_volume and b.traded_inr == 0))
               and b.traded_inr is not None and isfinite(b.traded_inr)
               and b.traded_inr >= 0 for b in bars[-5:]):
            adv = sum(b.traded_inr for b in bars[-5:]) / 5
            if adv < 100_000_000:
                reason = reason or "below weekly floor"
        else:
            mismatch = any(b is not None and local(b.known) <= cutoff and b.zero_volume_mismatch
                           for b in bars[-5:])
            reason = reason or ("incomplete turnover: zero-volume mismatch" if mismatch
                                else "incomplete turnover")
        if (len(bars) == 61 and all(priced(b, cutoff) for b in bars)
                and not barriers(bars[0], bars[-1])):
            values = [b.total_return_level for b in bars]
            vol = stdev(y/x - 1 for x, y in zip(values, values[1:]))
        result[m.isin] = Features(m.isin, cutoff, m.sector, adv, vol, exclusion=reason)
    vols = sorted(f.vol60 for f in result.values() if not f.exclusion and f.vol60 is not None)
    for key, f in result.items():
        if not f.exclusion and f.vol60 is not None:
            # Equal volatility goes to the same third, using its first rank.
            result[key] = replace(f, bucket=3*bisect_left(vols, f.vol60)//len(vols))
    return result


def index_for(calendar: Sessions, origin: datetime, series):
    """Prior month-end trailing TRI. Require all five on the same dates."""
    boundary = month(origin)
    i = bisect_left(calendar.closes, boundary) - 1
    if i < 0:
        return None
    end = calendar.days[i]
    target = previous_year(end)
    j = bisect_right(calendar.days, target) - 1
    if j < 0 or (target-calendar.days[j]).days > 7 or (boundary.date()-end).days > 7:
        return None
    rates = {}
    for name in INDEX_NAMES:
        a, b = [series.get(name, {}).get(d) for d in (calendar.days[j], end)]
        if not all(priced(v, boundary) and v.known < boundary for v in (a,b)):
            return None
        rates[name] = b.total_return_level / a.total_return_level - 1
    return max(INDEX_NAMES, key=rates.get)
