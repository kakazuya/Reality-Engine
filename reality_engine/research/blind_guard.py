"""Blind-period guard helpers for job scripts (T-322).

One home per fact: the periods and the implementation live in
``reality_engine/research/blind_periods.py`` (imported by factor_loop,
strategy_check and strategy_cleanroom). This module only re-exports
them under the name job scripts (e.g. the Colab forecaster) import.

Train window is 2016-2025 only: no training, labels or outcome joins
on 2010-2015, 2026 or any 2027 date (Shivam ruling 10 Dec 2026,
FACTOR_LOOP rule 7; T-322).
"""

from __future__ import annotations

from reality_engine.research.blind_periods import (
    BLIND_PERIODS,
    LIVE_YEAR,
    OUTCOME_FORBIDDEN_PERIODS,
    TRAIN_WINDOW,
    BlindGuardError,
    assert_no_blind_dates,
    assert_no_outcome_join,
    assert_train_window,
)

__all__ = [
    "BLIND_PERIODS",
    "LIVE_YEAR",
    "OUTCOME_FORBIDDEN_PERIODS",
    "TRAIN_WINDOW",
    "BlindGuardError",
    "assert_no_blind_dates",
    "assert_no_outcome_join",
    "assert_train_window",
]
