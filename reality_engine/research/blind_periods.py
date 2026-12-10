"""Blind periods (Shivam ruling 10 Dec 2026, FACTOR_LOOP.md rule 7).

Single source of truth imported by ``factor_loop``, ``strategy_check``
and ``strategy_cleanroom`` (never copied). Bounds are inclusive ISO
dates. ``LIVE_YEAR`` is the period with its own live guard: a blind
look never covers a window overlapping it.
"""

from __future__ import annotations

from typing import Tuple

BLIND_PERIODS: Tuple[Tuple[str, str], ...] = (
    ("2010-01-01", "2015-12-31"),
    ("2027-01-01", "2027-06-30"),
)
LIVE_YEAR: Tuple[str, str] = ("2026-01-01", "2026-12-31")
