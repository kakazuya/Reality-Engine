"""Blind periods (Shivam ruling 10 Dec 2026, FACTOR_LOOP.md rule 7).

Single source of truth imported by ``factor_loop``, ``strategy_check``
and ``strategy_cleanroom`` (never copied). Bounds are inclusive ISO
dates. ``LIVE_YEAR`` is the period with its own live guard: a blind
look never covers a window overlapping it.

T-322 extended this module (one home per fact) with the fail-closed
guard helpers ``assert_train_window`` / ``assert_no_outcome_join`` /
``assert_no_blind_dates``; ``reality_engine/research/blind_guard.py``
re-exports them for job scripts. The train window is 2016-2025 only:
no training, labels or outcome joins on 2010-2015, 2026 (train/tune
never) or any 2027 date. Feature warm-up reads of pre-2016 rows for
dates inside the window are unaffected (they carry no outcome here).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Iterable, Iterator, Tuple

BLIND_PERIODS: Tuple[Tuple[str, str], ...] = (
    ("2010-01-01", "2015-12-31"),
    ("2027-01-01", "2027-06-30"),
)
LIVE_YEAR: Tuple[str, str] = ("2026-01-01", "2026-12-31")

TRAIN_WINDOW: Tuple[str, str] = ("2016-01-01", "2025-12-31")
# Outcome joins are forbidden on every blind period, on the 2026 live
# year, and on any 2027 date (the blind period proper ends 2027-06-30;
# T-322 forbids the whole of 2027 for training/outcome use).
OUTCOME_FORBIDDEN_PERIODS: Tuple[Tuple[str, str], ...] = (
    BLIND_PERIODS[0],
    LIVE_YEAR,
    ("2027-01-01", "2027-12-31"),
)

_MISSING_STRINGS = {"", "nat", "nan", "none", "null"}


class BlindGuardError(ValueError):
    """A date fell in a blind period, the 2026 live year, or outside
    the allowed train window (T-322 blind guard)."""


def _parse_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return date.fromisoformat(text[:10].replace("/", "-"))
        except ValueError:
            raise BlindGuardError(f"unparseable date {value!r} (want YYYY-MM-DD)") from None
    date_method = getattr(value, "date", None)
    if callable(date_method):
        try:
            parsed = date_method()
        except (ValueError, OverflowError, OSError):
            raise BlindGuardError(f"unparseable date {value!r} (want YYYY-MM-DD)") from None
        if isinstance(parsed, date):
            return parsed
    raise BlindGuardError(f"unparseable date {value!r} (want YYYY-MM-DD)")


def _iter_dates(dates) -> Iterator[date]:
    if dates is None:
        return
    if isinstance(dates, (str, bytes, date)):
        items: Iterable = (dates,)
    else:
        try:
            items = iter(dates)
        except TypeError:
            items = (dates,)
    for value in items:
        if value is None:
            continue  # missing date carries no outcome/label
        if isinstance(value, str) and value.strip().lower() in _MISSING_STRINGS:
            continue
        if str(value).strip().lower() == "nat":
            continue
        yield _parse_date(value)


def _is_forbidden(day: date) -> bool:
    text = day.isoformat()
    return any(lo <= text <= hi for lo, hi in OUTCOME_FORBIDDEN_PERIODS)


def assert_train_window(dates, lo: str = "2016-01-01", hi: str = "2025-12-31") -> None:
    """Raise BlindGuardError unless every date lies in [lo, hi].

    Defaults are the T-322 train window 2016-01-01..2025-12-31, so
    2010-2015, any 2026 date and any 2027 date all raise. ``dates``
    may be a single date/string or any iterable of them (lists,
    pandas Series, numpy arrays); missing values are skipped.
    """
    lo_d, hi_d = _parse_date(lo), _parse_date(hi)
    for day in _iter_dates(dates):
        if day < lo_d or day > hi_d:
            raise BlindGuardError(
                f"date {day.isoformat()} outside train window "
                f"{lo_d.isoformat()}..{hi_d.isoformat()} "
                "(no training/labels on 2010-2015, 2026 or 2027; T-322 blind guard)")
    return None


def assert_no_blind_dates(dates) -> None:
    """Raise BlindGuardError on any 2010-2015, 2026 or 2027 date."""
    for day in _iter_dates(dates):
        if _is_forbidden(day):
            raise BlindGuardError(
                f"date {day.isoformat()} is in a blind/live period "
                "(2010-2015, 2026 or 2027; T-322 blind guard)")


def assert_no_outcome_join(dates, lo: str = "2016-01-01", hi: str = "2025-12-31") -> None:
    """Raise BlindGuardError if an outcome join would touch forbidden dates.

    Every date must lie inside [lo, hi] (default train window) AND
    outside every blind period, the 2026 live year and any 2027 date --
    so widening lo/hi cannot smuggle a blind-period join through.
    """
    lo_d, hi_d = _parse_date(lo), _parse_date(hi)
    for day in _iter_dates(dates):
        if _is_forbidden(day):
            raise BlindGuardError(
                f"outcome-join date {day.isoformat()} is in a blind/live period "
                "(2010-2015, 2026 or 2027; T-322 blind guard)")
        if day < lo_d or day > hi_d:
            raise BlindGuardError(
                f"outcome-join date {day.isoformat()} outside allowed window "
                f"{lo_d.isoformat()}..{hi_d.isoformat()} (T-322 blind guard)")
