"""T-275: fast trial engine for the W3 factor loop and W5 books.

One trial = one ``TrialSpec`` (score ranks, filters, vetoes, sizing, cash and
stop rules) run point-in-time on a dated DuckDB snapshot plus a feature panel,
scored after 0.30% round-trip cost and capital-gains tax against EACH of the
five FRAMEWORK indices separately (learn 2021-2023, check 2024-2025, prove
2021-2025), with a Newey-West p-value, 20 same-date shuffle placebos and a
shuffled-month-order test. Every trial appends one row to the shared T-258
ledger (``D:/RealityEngine/backtest_ledger/trials.csv``) so the global BH and
deflated-Sharpe control in ``strategy_runner.recompute_global_stats`` counts
it, and writes a post-mortem skeleton to ``tasks/backtests/postmortems/``.

Deliberate differences from ``forward_backtest.run_portfolio_book`` (the
10%-allocation FRAMEWORK book): this engine runs the full Rs 1 crore capital
(Shivam's week universe, OBJECTIVE section 2), caps each position at
``0.10 * ADV20``, requires at least 15 valid ADV sessions for its universe
test (the shared ``trading_limits.ADV_MIN_SESSIONS`` stays 5 for other
callers), and records how many sessions a 2%-per-day build would need,
applies vetoes with backfill, and nets realised gains/losses per financial
year for same-year set-off. Scoring convention, ADV matrix, penny gate,
causal regime/drawdown helpers, placebo shuffling and tax primitives are
reused from ``forward_backtest`` / ``trading_limits`` unchanged.

Future-outcome panel columns (realised/future returns and their
``known_*`` dates, plus the W2 forecaster's realised ``target_rev_*`` /
``target_pat_*`` columns, engine v4 T-292) are refused as score (plain or
per-sleeve), filter, veto or extra-feature columns: they may be used only
as the evaluation target. Legitimate point-in-time estimate and forecast
columns (``fwd_ey_1y*``, ``fwd_pe_1y``, ``fwd_ocf_yield_1y``,
``fwd_p_sales_1y``, ``fwd_ev_ebitda_1y``, ``fwd_ebitda_ev_1y``,
``fwd_value_rank``, ``fwd_vs_ttm_ey_spread``, ``fwd_valuation_guard``,
``est_*``, ``score_*``, ``pred_*``, ``naive_*``) are not blocked.

Usage::

    python -m reality_engine.research.factor_loop run specs.json \
        --snapshot D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb \
        --panel D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet
"""

from __future__ import annotations

import argparse
import bisect
import dataclasses
import datetime
import hashlib
import json
import math
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from reality_engine.harness.stats import student_p
from reality_engine.processing import trading_limits as tl
from reality_engine.research import forward_backtest as fb
from reality_engine.research import strategy_runner as sr
from reality_engine.identity import entity_for_isin
from reality_engine.research.blind_periods import BLIND_PERIODS, LIVE_YEAR
from reality_engine.research.factor_weights import BENCHMARK, _isin_windows, _panel_isin_windows, newey_west_tstat

REPO_ROOT = Path(__file__).resolve().parents[2]
BOOK_SET = "w3_factor_loop"
INDEX_NAMES: Tuple[str, ...] = tuple(tl.BENCHMARK_CANDIDATES)
REGIME_INDEX = BENCHMARK  # "NIFTY 500"
CAPITAL_INR = float(tl.CAPITAL_INR)  # Rs 1 crore
ADV_MIN_INR = 5_000_000.0  # Rs 50 lakh average daily traded value
ADV_WINDOW = int(tl.ADV_WINDOW_SESSIONS)  # 20 sessions
ADV_CAP_FRACTION = float(tl.ADV_CAP_FRACTION)  # 0.10 of ADV20
DAILY_BUILD_FRACTION = 0.02  # at most 2% of a day's traded value per day
BUILD_SESSIONS_MAX = 5
PENNY_PRICE_INR = float(tl.PENNY_PRICE_INR)
ROUND_TRIP_COST = float(tl.ROUND_TRIP_COST)  # 0.30%
HALF_COST = ROUND_TRIP_COST / 2.0
MARKET_START = "2020-09-01"  # ADV warm-up before the first prove signal
INDEX_START = "2019-01-01"  # SMA-200 regime warm-up
# Engine v3 (T-291): legacy warm-up counted sessions only from MARKET_START /
# INDEX_START above, so a 200-session SMA gate is inactive until ~June 2021.
# Extended warm-up builds market/index data from these earlier starts.
LEGACY_MARKET_START = MARKET_START
LEGACY_INDEX_START = INDEX_START
EARLY_MARKET_START = "2018-01-01"  # >200 sessions before 2019-07-01 for ADV/breadth
EARLY_INDEX_START = "2017-12-01"  # earliest of the five indices in index_tri
# Holdout phase (T-304): signals 2016-07-29..2020-12-31 trade from the next
# session inside this window. Market/index data from 2014-01-01 gives a full
# 200-session index mean and 20-session ADV well before 2016-07-29. The
# verdict covers only the indices that exist for the whole window (BSE
# Sensex, BSE IPO); BSE 250 SmallCap (from 2017-12-01) is information only.
HOLDOUT_MARKET_START = "2014-01-01"
HOLDOUT_INDEX_START = "2014-01-01"
HOLDOUT_INDICES: Tuple[str, ...] = ("BSE SENSEX", "BSE IPO")
HOLDOUT_INFO_INDICES: Tuple[str, ...] = ("BSE 250 SMALLCAP",)
# Optional --index-history override (multi-regime protocol): index TRI
# series read from a parquet instead of the snapshot's ``index_tri``.
# Default off: spec hashes, engine fingerprint, ledger rows/schema, locks
# and NAVs of stored trials are unchanged (not a byte claim). On dates both
# sources cover (2019-01-01..2026-12-04, INDEX_HISTORY.md) the parquet must
# match the snapshot exactly or the build fails loudly.
INDEX_HISTORY_NAMES: Tuple[str, ...] = (*INDEX_NAMES, REGIME_INDEX)
INDEX_OVERLAP_START = "2019-01-01"
INDEX_OVERLAP_END = "2026-12-04"
# Holdout sub-periods (information only, never pass bars): the 2018
# small-cap fall and the 2020 crash/recovery.
HOLDOUT_SUBPERIODS: Tuple[Tuple[str, str], ...] = (
    ("2018-01-01", "2019-08-31"),
    ("2020-01-01", "2020-12-31"),
)
# A verdict index "covers" the holdout window only with no gap over this.
INDEX_COVERAGE_MAX_GAP_DAYS = 31
DATA_END = "2026-12-31"
WINDOWS: Dict[str, Tuple[str, str]] = {
    "learn": ("2021-01-01", "2023-12-31"),
    "check": ("2024-01-01", "2025-12-31"),
    "prove": ("2021-01-01", "2025-12-31"),
    "live": ("2026-01-01", "2026-12-31"),
    # Engine v3 stress phase: signals 2019-07-31..2020-12-31 trade from the
    # next session inside this window (see run_window / _run_book mapping).
    "stress": ("2019-07-31", "2020-12-31"),
    # Holdout phase (T-304): signals 2016-07-29..2020-12-31.
    "holdout": ("2016-07-29", "2020-12-31"),
}
# Blind periods (Shivam ruling 10 Dec 2026, FACTOR_LOOP.md multi-regime
# rule 7): no outcome window may overlap these without a locked look
# (see check_blind_guard). Warm-up/lookback reads before a window are fine.
# Defined once in blind_periods.py and re-exported here (never copied).
PLACEBO_DRAWS = 20
MONTH_SHUFFLE_DRAWS = 20
PLACEBO_BASIS = "pre_tax_cost_only"
NW_LAGS = 10
# This engine's universe test needs >=15 valid ADV sessions. The shared
# ``trading_limits.ADV_MIN_SESSIONS`` (5) is unchanged for other callers;
# only the ADV matrix values it produces are reused here.
ENGINE_ADV_MIN_SESSIONS = 15
ADV_MIN_SESSIONS_ENGINE = ENGINE_ADV_MIN_SESSIONS
DEFAULT_LEDGER_DIR = Path("D:/RealityEngine/backtest_ledger")
DEFAULT_CACHE_DIR = Path("D:/RealityEngine/w3/cache")
DEFAULT_LOCK_DIR = Path("D:/RealityEngine/w3/locks")
DEFAULT_LIVE_LOOKS = Path("D:/RealityEngine/objective/live_looks.jsonl")
DEFAULT_POSTMORTEM_DIR = REPO_ROOT / "tasks" / "backtests" / "postmortems"
_FILTER_OPS = (">=", "<=", ">", "<", "==", "!=")


class LiveGuardError(ValueError):
    """A window touching 2026 was requested without a valid lock record."""


class BlindPeriodError(LiveGuardError):
    """An outcome window overlaps a blind period without a logged locked look."""


class LedgerLockTimeout(TimeoutError):
    """The ledger lock file stayed held past the timeout."""


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _finite(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# --------------------------------------------------------------------------- #
# Future-outcome columns: refused as signal inputs (T-275 fix round 1)
# --------------------------------------------------------------------------- #
# Exact future values in the forward panel (`forward_fundamentals_store.COLUMNS`)
# and the columns `prepare_forward_panel` derives from them
# (`realised_*_1y` from `fwd_1y_*`, `excess_126/252` from `ret_ex_*`).
FORBIDDEN_OUTCOME_COLUMNS = frozenset({
    "ret_ex_6m", "ret_ex_12m", "ret_ex_24m",
    "known_6m", "known_12m", "known_24m",
    "fwd_1y_rev", "fwd_1y_pat", "fwd_1y_ocf", "fwd_1y_known_date",
    "realised_rev_1y", "realised_pat_1y", "realised_ocf_1y",
    "realised_rev_growth_1y", "realised_pat_growth_1y", "realised_ocf_growth_1y",
    "realised_ocf_pat_1y",
    "excess_126", "excess_252",
    "surprise_rev", "surprise_pat", "surprise_ocf",
    "surprise_rev_growth", "surprise_pat_growth", "surprise_ocf_growth",
    # Engine v4 (T-292): W2 forecaster prediction-file columns holding
    # realised future revenue/profit (target_rev_2q/4q/8q, target_pat_*).
    "target_rev_2q", "target_rev_4q", "target_rev_8q",
    "target_pat_2q", "target_pat_4q", "target_pat_8q",
})
FORBIDDEN_SCORE_COLUMNS = FORBIDDEN_OUTCOME_COLUMNS
FORBIDDEN_OUTCOME_PREFIXES: Tuple[str, ...] = (
    "ret_ex_", "known_", "fwd_1y_", "realised_", "excess_", "surprise_",
    # Engine v4 (T-292): realised-future forecaster targets. The PIT
    # prediction columns `score_*` / `pred_*` / `naive_*` stay allowed.
    "target_rev_", "target_pat_",
)
# Point-in-time estimate columns that must stay usable. Checked against
# `STAGE2_V2_OPTIONAL_FACTORS` (`earnings_yield_recurring`, not a `fwd_*`
# name) and the panel schema: every legitimate `fwd_*` column in
# `COLUMNS` / `FWD_VALUATION_COLS` is listed here, and every other
# `fwd_*` name is a future outcome.
ALLOWED_ESTIMATE_COLUMNS = frozenset({
    "fwd_pe_1y", "fwd_ocf_yield_1y", "fwd_p_sales_1y", "fwd_ev_ebitda_1y",
    "fwd_ebitda_ev_1y", "fwd_value_rank", "fwd_vs_ttm_ey_spread",
    "fwd_valuation_guard",
})
ALLOWED_ESTIMATE_PREFIXES: Tuple[str, ...] = ("fwd_ey_1y", "est_")


def is_future_outcome_column(col: Any) -> bool:
    """True if ``col`` is a future/realised outcome, never a PIT signal."""
    c = str(col).strip().lower()
    if c in ALLOWED_ESTIMATE_COLUMNS or c.startswith(ALLOWED_ESTIMATE_PREFIXES):
        return False
    if c in FORBIDDEN_OUTCOME_COLUMNS or c.startswith(FORBIDDEN_OUTCOME_PREFIXES):
        return True
    # Any other `fwd_*` column is a future outcome (`fwd_1y_*`,
    # `fwd_ret_*`, ...); the legitimate estimates are allowlisted above.
    return c.startswith("fwd_")


is_forbidden_outcome_column = is_future_outcome_column
is_forbidden_score_column = is_future_outcome_column


def reject_future_outcome_column(col: Any, where: str = "score") -> str:
    """Return ``col`` or raise ValueError if it is a future outcome."""
    c = str(col)
    if is_future_outcome_column(c):
        raise ValueError(
            f"future-outcome column {c!r} refused as {where}: it is a realised/future "
            "value that may be used only as the evaluation target, not as a "
            "score, filter, veto or extra feature"
        )
    return c


check_no_future_outcome_column = reject_future_outcome_column


# --------------------------------------------------------------------------- #
# Engine v2 daily risk-rule spec normalisers (T-289)
# --------------------------------------------------------------------------- #
_INDEX_CANON: Dict[str, str] = {
    "nifty 500": "NIFTY 500",
    "nifty smallcap 250": "NIFTY SMALLCAP 250",
    "nifty midcap 150": "NIFTY MIDCAP 150",
    "bse sensex": "BSE Sensex",
    "bse 250 smallcap": "BSE 250 SmallCap",
    "bse ipo": "BSE IPO",
}
V2_SPEC_FIELDS: Tuple[str, ...] = (
    "index_gate", "breadth_gate", "dd_brake_daily",
    "vol_target", "sector_cap", "tax_aware_hold",
)


def _canon_index_name(name: Any) -> str:
    key = str(name).strip().lower()
    if key not in _INDEX_CANON:
        raise ValueError(
            f"unknown index {name!r}; index_gate index must be one of "
            f"{sorted(set(_INDEX_CANON.values()))}"
        )
    return _INDEX_CANON[key]


def _norm_gate_index(v: Any) -> Any:
    """Canonical gate index: one name (str) or a list of 2..5 names.

    A list keeps the caller's order (order is part of the spec and is never
    sorted); entries are canonicalised like a single name and must be
    distinct after canonicalisation. A str keeps today's path exactly.
    """
    if isinstance(v, str):
        return _canon_index_name(v)
    if isinstance(v, (list, tuple)):
        if not (2 <= len(v) <= 5):
            raise ValueError(
                f"index_gate index list must have 2..5 distinct non-empty "
                f"index names, got {len(v)}: {list(v)!r}")
        out: List[str] = []
        for name in v:
            if not isinstance(name, str) or not str(name).strip():
                raise ValueError(
                    "index_gate index list entries must be non-empty strings, "
                    f"got {name!r}")
            out.append(_canon_index_name(name))
        if len(set(out)) != len(out):
            raise ValueError(
                f"index_gate index list entries must be distinct, got {out!r}")
        return out
    raise ValueError(
        f"index_gate index must be a string or a list of 2..5 index names, got {v!r}")


def _norm_index_gate(v: Any) -> Optional[Dict[str, Any]]:
    if v is None:
        return None
    if not isinstance(v, Mapping):
        raise ValueError(f"index_gate must be a dict or None, got {v!r}")
    bad = set(v) - {"index", "sma_days", "mode", "confirm_days", "reentry_sma_days"}
    if bad:
        raise ValueError(
            "index_gate keys must be index/sma_days/mode/confirm_days/reentry_sma_days, "
            f"got {sorted(bad)}")
    if "index" not in v:
        raise ValueError("index_gate needs index")
    mode = str(v.get("mode", "all_cash")).strip().lower()
    if mode not in ("all_cash", "half"):
        raise ValueError(f"index_gate mode must be all_cash/half, got {mode!r}")
    sma = int(v.get("sma_days", 200))
    confirm = int(v.get("confirm_days", 1))
    if sma < 1 or confirm < 1:
        raise ValueError("index_gate sma_days and confirm_days must be >= 1")
    # Optional asymmetric re-entry (default off): when set, the gate turns
    # back on after confirm_days closes at/above the shorter reentry mean
    # instead of the sma_days mean. Absent/None emits no key, so stored
    # spec hashes and engine signatures are unchanged.
    reentry_raw = v.get("reentry_sma_days", None)
    reentry = None
    if reentry_raw is not None:
        if isinstance(reentry_raw, bool):
            raise ValueError(f"index_gate reentry_sma_days must be an int, got {reentry_raw!r}")
        try:
            reentry = int(reentry_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"index_gate reentry_sma_days must be an int, got {reentry_raw!r}") from exc
        if reentry != reentry_raw:
            raise ValueError(
                f"index_gate reentry_sma_days must be an int, got {reentry_raw!r}")
        if not (1 <= reentry < sma):
            raise ValueError(
                f"index_gate reentry_sma_days must satisfy 1 <= reentry_sma_days < sma_days "
                f"({sma}), got {reentry}")
    out: Dict[str, Any] = {"index": _norm_gate_index(v["index"]), "sma_days": sma,
                            "mode": mode, "confirm_days": confirm}
    if reentry is not None:
        out["reentry_sma_days"] = reentry
    return out


def _norm_breadth_gate(v: Any) -> Optional[Dict[str, Any]]:
    if v is None:
        return None
    if not isinstance(v, Mapping):
        raise ValueError(f"breadth_gate must be a dict or None, got {v!r}")
    bad = set(v) - {"sma_days", "off_below", "on_above", "mode"}
    if bad:
        raise ValueError(f"breadth_gate keys must be sma_days/off_below/on_above/mode, got {sorted(bad)}")
    mode = str(v.get("mode", "all_cash")).strip().lower()
    if mode not in ("all_cash", "half"):
        raise ValueError(f"breadth_gate mode must be all_cash/half, got {mode!r}")
    sma = int(v.get("sma_days", 50))
    off = float(v.get("off_below", 0.35))
    on = float(v.get("on_above", 0.45))
    if sma < 1 or not (0.0 <= off < on <= 1.0):
        raise ValueError(f"breadth_gate needs sma_days>=1 and 0<=off_below<on_above<=1, got {dict(v)!r}")
    return {"sma_days": sma, "off_below": off, "on_above": on, "mode": mode}


def _norm_dd_brake_daily(v: Any) -> Optional[Dict[str, Any]]:
    if v is None:
        return None
    if not isinstance(v, Mapping):
        raise ValueError(f"dd_brake_daily must be a dict or None, got {v!r}")
    bad = set(v) - {"start", "full", "min_scale", "power", "recover_frac", "cooldown_days"}
    if bad:
        raise ValueError(f"dd_brake_daily keys must be start/full/min_scale/power/recover_frac/cooldown_days, got {sorted(bad)}")
    if "start" not in v or "full" not in v:
        raise ValueError("dd_brake_daily needs start and full")
    start, full = float(v["start"]), float(v["full"])
    min_scale = float(v.get("min_scale", 0.10))
    power = float(v.get("power", 1.5))
    recover = float(v.get("recover_frac", 0.5))
    cooldown = v.get("cooldown_days", None)
    if cooldown is not None:
        cooldown = int(cooldown)
        if cooldown < 1:
            raise ValueError("dd_brake_daily cooldown_days must be >= 1 or None")
    if not (0.0 <= start < full <= 1.0) or not (0.0 <= min_scale <= 1.0) or power <= 0.0 \
            or not (0.0 <= recover <= 1.0):
        raise ValueError(f"dd_brake_daily bad values: {dict(v)!r}")
    return {"start": start, "full": full, "min_scale": min_scale, "power": power,
            "recover_frac": recover, "cooldown_days": cooldown}


def _norm_vol_target(v: Any) -> Optional[Dict[str, Any]]:
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError("vol_target must be a float, dict or None, got bool")
    if isinstance(v, Mapping):
        bad = set(v) - {"target_vol", "vol", "target", "lookback", "window"}
        if bad:
            raise ValueError(f"vol_target keys must be target_vol/lookback, got {sorted(bad)}")
        tgt = v.get("target_vol", v.get("vol", v.get("target")))
        if tgt is None:
            raise ValueError("vol_target dict needs target_vol")
        lookback = int(v.get("lookback", v.get("window", 20)))
    else:
        tgt, lookback = float(v), 20
    tgt = float(tgt)
    if not (math.isfinite(tgt) and 0.0 < tgt <= 2.0) or lookback < 5:
        raise ValueError(f"vol_target needs 0<target_vol<=2 and lookback>=5, got {v!r}")
    return {"target_vol": tgt, "lookback": int(lookback)}


def _norm_sector_cap(v: Any) -> Optional[Dict[str, Any]]:
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError("sector_cap must be an int, dict or None, got bool")
    if isinstance(v, Mapping):
        bad = set(v) - {"max_per_sector", "cap", "max"}
        if bad:
            raise ValueError(f"sector_cap keys must be max_per_sector, got {sorted(bad)}")
        n = v.get("max_per_sector", v.get("cap", v.get("max")))
        if n is None:
            raise ValueError("sector_cap dict needs max_per_sector")
    else:
        n = v
    n = int(n)
    if n < 1:
        raise ValueError(f"sector_cap must be >= 1, got {n}")
    return {"max_per_sector": n}


def _norm_tax_aware_hold(v: Any) -> Optional[Dict[str, Any]]:
    if v is None or v is False:
        return None
    if v is True:
        return {"days": 30}
    if isinstance(v, Mapping):
        bad = set(v) - {"days"}
        if bad:
            raise ValueError(f"tax_aware_hold keys must be days, got {sorted(bad)}")
        days = int(v.get("days", 30))
    elif isinstance(v, (int, float)) and not isinstance(v, bool):
        days = int(v)
    else:
        raise ValueError(f"tax_aware_hold must be bool/int/dict/None, got {v!r}")
    if days < 0:
        raise ValueError(f"tax_aware_hold days must be >= 0, got {days}")
    return {"days": days}


def _norm_v2_fields(spec: Any) -> None:
    for fname, fn in (
        ("index_gate", _norm_index_gate), ("breadth_gate", _norm_breadth_gate),
        ("dd_brake_daily", _norm_dd_brake_daily), ("vol_target", _norm_vol_target),
        ("sector_cap", _norm_sector_cap), ("tax_aware_hold", _norm_tax_aware_hold),
    ):
        object.__setattr__(spec, fname, fn(getattr(spec, fname, None)))


# --------------------------------------------------------------------------- #
# Engine v3 spec normalisers (T-291): staged execution, extended warm-up
# --------------------------------------------------------------------------- #
V3_SPEC_FIELDS: Tuple[str, ...] = ("execution", "extended_warmup")


def _norm_execution(v: Any) -> Optional[Dict[str, Any]]:
    """``{"participation": 0.02, "max_sessions": 10}`` or None (off)."""
    if v is None or v is False:
        return None
    if not isinstance(v, Mapping):
        raise ValueError(f"execution must be a dict or None, got {v!r}")
    bad = set(v) - {"participation", "max_sessions"}
    if bad:
        raise ValueError(f"execution keys must be participation/max_sessions, got {sorted(bad)}")
    part = float(v.get("participation", 0.02))
    max_sessions = int(v.get("max_sessions", 10))
    if not (math.isfinite(part) and 0.0 < part <= 1.0):
        raise ValueError(f"execution participation must be in (0, 1], got {part!r}")
    if max_sessions < 1:
        raise ValueError(f"execution max_sessions must be >= 1, got {max_sessions}")
    return {"participation": part, "max_sessions": max_sessions}


def _norm_v3_fields(spec: Any) -> None:
    object.__setattr__(spec, "execution", _norm_execution(getattr(spec, "execution", None)))
    ew = getattr(spec, "extended_warmup", False)
    if not isinstance(ew, bool):
        raise ValueError(f"extended_warmup must be a bool, got {ew!r}")
    object.__setattr__(spec, "extended_warmup", ew)


# --------------------------------------------------------------------------- #
# Engine v4 spec normaliser (T-292): sleeves (default off)
# --------------------------------------------------------------------------- #
V4_SPEC_FIELDS: Tuple[str, ...] = ("sleeves",)
_SLEEVE_KEYS = {"score", "filters", "vetoes", "n_stocks", "weight", "weighting", "rank_buffer", "event"}
_EVENT_CFG_KEYS = {"file", "value_col", "top_pct", "lookback_days", "hold_sessions",
                   "max_positions", "mode", "season_days"}
EVENT_CFG_DEFAULTS: Dict[str, Any] = {
    "value_col": "surprise", "top_pct": 0.2, "lookback_days": 92,
    "hold_sessions": 63, "max_positions": 10,
}
SEASON_DAYS_DEFAULTS: Dict[str, int] = {"3": 60, "6": 45, "9": 45, "12": 45}


def _is_event_sleeve(sleeve: Any) -> bool:
    return isinstance(sleeve, Mapping) and sleeve.get("event") is not None


def _event_cfg_int(v: Any, key: str, where: str) -> int:
    if isinstance(v, bool):
        raise ValueError(f"{where} {key} must be an int, got {v!r}")
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float) and math.isfinite(v) and float(v).is_integer():
        return int(v)
    raise ValueError(f"{where} {key} must be an int, got {v!r}")


def _norm_season_days(v: Any, where: str) -> Dict[str, int]:
    """Canonicalise ``season_days`` (P10a): quarter-end month -> calendar days."""
    if v is None:
        return {str(m): int(SEASON_DAYS_DEFAULTS[str(m)]) for m in (3, 6, 9, 12)}
    if not isinstance(v, Mapping):
        raise ValueError(f"{where} season_days must be a dict, got {v!r}")
    out = {str(m): int(SEASON_DAYS_DEFAULTS[str(m)]) for m in (3, 6, 9, 12)}
    seen: set = set()
    for k, val in v.items():
        if isinstance(k, bool):
            raise ValueError(f"{where} season_days keys must be quarter-end months 3/6/9/12, got {k!r}")
        if isinstance(k, int):
            mk = int(k)
        elif isinstance(k, float) and math.isfinite(k) and float(k).is_integer():
            mk = int(k)
        elif isinstance(k, str) and k.strip().isdigit():
            mk = int(k.strip())
        else:
            raise ValueError(f"{where} season_days keys must be quarter-end months 3/6/9/12, got {k!r}")
        if mk not in (3, 6, 9, 12):
            raise ValueError(f"{where} season_days keys must be quarter-end months 3/6/9/12, got {k!r}")
        if mk in seen:
            raise ValueError(f"{where} season_days month {mk} given twice")
        seen.add(mk)
        iv = _event_cfg_int(val, f"season_days[{mk}]", where)
        if iv < 1:
            raise ValueError(f"{where} season_days[{mk}] must be >= 1, got {iv}")
        out[str(mk)] = iv
    return out


def _norm_event_cfg(v: Any, where: str) -> Dict[str, Any]:
    """Canonicalise one event-sleeve config (P9c); see FACTOR_LOOP.md.

    Absent ``mode`` is the P9c first-come mode and returns exactly the old
    keys (byte-identical hashes). ``mode="season_batch"`` (P10a) returns
    ``mode``/``season_days`` instead of ``top_pct``/``lookback_days``.
    """
    if not isinstance(v, Mapping):
        raise ValueError(f"{where} must be a dict, got {v!r}")
    bad = set(v) - _EVENT_CFG_KEYS
    if bad:
        raise ValueError(f"{where} keys must be {sorted(_EVENT_CFG_KEYS)}, got {sorted(bad)}")
    mode_raw = v.get("mode", None)
    if mode_raw is not None and (not isinstance(mode_raw, str) or mode_raw.strip() != "season_batch"):
        raise ValueError(f"{where} mode must be 'season_batch' when set (absent = first-come), got {mode_raw!r}")
    season_mode = mode_raw is not None
    if season_mode:
        for _bad_key in ("top_pct", "lookback_days"):
            if _bad_key in v:
                raise ValueError(f"{where} season_batch must not set {_bad_key} (no percentile threshold)")
    elif "season_days" in v:
        raise ValueError(f"{where} season_days needs mode='season_batch'")
    if not str(v.get("file") or "").strip():
        raise ValueError(f"{where} needs file (events parquet path)")
    value_col = str(v.get("value_col", EVENT_CFG_DEFAULTS["value_col"]) or "").strip()
    if not value_col:
        raise ValueError(f"{where} value_col must be a non-empty column name")
    hold = _event_cfg_int(v.get("hold_sessions", EVENT_CFG_DEFAULTS["hold_sessions"]),
                          "hold_sessions", where)
    max_pos = _event_cfg_int(v.get("max_positions", EVENT_CFG_DEFAULTS["max_positions"]),
                             "max_positions", where)
    if hold < 1:
        raise ValueError(f"{where} hold_sessions must be >= 1, got {hold}")
    if not (1 <= max_pos <= 30):
        raise ValueError(f"{where} max_positions must be 1..30, got {max_pos}")
    if season_mode:
        return {
            "file": str(v["file"]).strip(), "value_col": value_col, "mode": "season_batch",
            "season_days": _norm_season_days(v.get("season_days"), where),
            "hold_sessions": hold, "max_positions": max_pos,
        }
    top_raw = v.get("top_pct", EVENT_CFG_DEFAULTS["top_pct"])
    if isinstance(top_raw, bool) or not isinstance(top_raw, (int, float)):
        raise ValueError(f"{where} top_pct must be a float, got {top_raw!r}")
    top_pct = float(top_raw)
    if not (math.isfinite(top_pct) and 0.0 < top_pct <= 1.0):
        raise ValueError(f"{where} top_pct must satisfy 0 < top_pct <= 1, got {top_pct!r}")
    lookback = _event_cfg_int(v.get("lookback_days", EVENT_CFG_DEFAULTS["lookback_days"]),
                              "lookback_days", where)
    if lookback < 1:
        raise ValueError(f"{where} lookback_days must be >= 1, got {lookback}")
    return {
        "file": str(v["file"]).strip(), "value_col": value_col, "top_pct": top_pct,
        "lookback_days": lookback, "hold_sessions": hold, "max_positions": max_pos,
    }


def _norm_rule_tuple(rules: Any, where: str) -> Tuple[Dict[str, Any], ...]:
    if rules is None:
        return ()
    out: List[Dict[str, Any]] = []
    for r in rules:
        if not isinstance(r, Mapping) or not {"column", "op", "value"} <= set(r):
            raise ValueError(f"{where} entry needs column/op/value: {r!r}")
        reject_future_outcome_column(r["column"], where[:-1] if where.endswith("s") else where)
        if r["op"] not in _FILTER_OPS and r["op"] != "in":
            raise ValueError(f"{where} op must be one of {_FILTER_OPS} or 'in', got {r['op']!r}")
        out.append(dict(r))
    return tuple(out)


def _norm_score_tuple(score: Any, where: str) -> Tuple[Tuple[str, int, float], ...]:
    out: List[Tuple[str, int, float]] = []
    for item in score or ():
        try:
            col, sign, wt = item
        except Exception as exc:
            raise ValueError(f"{where} entries must be (column, sign, weight), got {item!r}") from exc
        reject_future_outcome_column(col, where)
        if int(sign) not in (1, -1):
            raise ValueError(f"{where} sign for {col!r} must be +1 or -1, got {sign}")
        if not (math.isfinite(float(wt)) and float(wt) > 0.0):
            raise ValueError(f"{where} weight for {col!r} must be positive, got {wt}")
        out.append((str(col), int(sign), float(wt)))
    return tuple(out)


def _norm_sleeves(v: Any) -> Optional[Tuple[Dict[str, Any], ...]]:
    """Canonicalise ``sleeves``: tuple of dicts with fixed keys, weights summing to 1."""
    if v is None:
        return None
    if isinstance(v, (str, bytes)) or not isinstance(v, Sequence):
        raise ValueError(f"sleeves must be a list of dicts or None, got {v!r}")
    if len(v) == 0:
        raise ValueError("sleeves must name at least one sleeve (or None for a plain spec)")
    out: List[Dict[str, Any]] = []
    total = 0.0
    for i, s in enumerate(v):
        if not isinstance(s, Mapping):
            raise ValueError(f"sleeves[{i}] must be a dict, got {s!r}")
        bad = set(s) - _SLEEVE_KEYS
        if bad:
            raise ValueError(f"sleeves[{i}] keys must be {sorted(_SLEEVE_KEYS)}, got {sorted(bad)}")
        if _is_event_sleeve(s):
            if s.get("score"):
                raise ValueError(
                    f"sleeves[{i}] must set exactly one of score/event, got both")
            if s.get("n_stocks") is not None:
                raise ValueError(
                    f"sleeves[{i}] event sleeve must not set n_stocks (use event.max_positions)")
            if s.get("filters") or s.get("vetoes"):
                raise ValueError(f"sleeves[{i}] event sleeve must not set filters/vetoes")
            if s.get("weighting") is not None:
                raise ValueError(f"sleeves[{i}] event sleeve must not set weighting")
            _rb_ev = s.get("rank_buffer", 0)
            if _rb_ev is None:
                _rb_ev = 0
            if int(_rb_ev) != 0:
                raise ValueError(f"sleeves[{i}] event sleeve must not set rank_buffer")
            if "weight" not in s:
                raise ValueError(f"sleeves[{i}] needs weight (sleeve capital weight)")
            wt_raw_ev = s["weight"]
            if isinstance(wt_raw_ev, bool) or not math.isfinite(float(wt_raw_ev)) or float(wt_raw_ev) <= 0.0:
                raise ValueError(f"sleeves[{i}] weight must be positive, got {wt_raw_ev!r}")
            wt_ev = float(wt_raw_ev)
            total += wt_ev
            out.append({
                "score": (),
                "filters": (),
                "vetoes": (),
                "n_stocks": None,
                "weight": wt_ev,
                "weighting": None,
                "rank_buffer": 0,
                "event": _norm_event_cfg(s["event"], f"sleeves[{i}] event"),
            })
            continue
        if "score" not in s:
            raise ValueError(f"sleeves[{i}] needs score")
        if "n_stocks" not in s:
            raise ValueError(f"sleeves[{i}] needs n_stocks")
        if "weight" not in s:
            raise ValueError(f"sleeves[{i}] needs weight (sleeve capital weight)")
        score = _norm_score_tuple(s["score"], f"sleeves[{i}] score")
        if not score:
            raise ValueError(f"sleeves[{i}] score must name at least one (column, sign, weight)")
        n = s["n_stocks"]
        if isinstance(n, bool) or int(n) != n or not (1 <= int(n) <= 30):
            raise ValueError(f"sleeves[{i}] n_stocks must be 1..30, got {n!r}")
        n = int(n)
        wt_raw = s["weight"]
        if isinstance(wt_raw, bool) or not math.isfinite(float(wt_raw)) or float(wt_raw) <= 0.0:
            raise ValueError(f"sleeves[{i}] weight must be positive, got {wt_raw!r}")
        wt = float(wt_raw)
        total += wt
        weighting = s.get("weighting", None)
        if weighting is not None and weighting not in ("equal", "inv_vol"):
            raise ValueError(f"sleeves[{i}] weighting must be equal/inv_vol or omitted, got {weighting!r}")
        rb = int(s.get("rank_buffer", 0))
        if rb != 0 and rb < n:
            raise ValueError(f"sleeves[{i}] rank_buffer must be 0 (off) or >= its n_stocks ({n}), got {rb}")
        out.append({
            "score": score,
            "filters": _norm_rule_tuple(s.get("filters", ()), f"sleeves[{i}] filters"),
            "vetoes": _norm_rule_tuple(s.get("vetoes", ()), f"sleeves[{i}] vetoes"),
            "n_stocks": n,
            "weight": wt,
            "weighting": weighting,
            "rank_buffer": rb,
        })
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"sleeve weights must sum to 1, got {total!r}")
    return tuple(out)


def _norm_v4_fields(spec: Any) -> None:
    object.__setattr__(spec, "sleeves", _norm_sleeves(getattr(spec, "sleeves", None)))
    sleeves = getattr(spec, "sleeves", None)
    if sleeves is not None:
        top_rb = int(getattr(spec, "rank_buffer", 0) or 0)
        for i, s in enumerate(sleeves):
            if _is_event_sleeve(s):
                continue
            eff = int(s.get("rank_buffer", 0)) or top_rb
            if eff != 0 and eff < int(s["n_stocks"]):
                raise ValueError(
                    f"sleeves[{i}] effective rank_buffer must be 0 or >= its n_stocks "
                    f"({s['n_stocks']}), got {eff}")


# --------------------------------------------------------------------------- #
# Event-triggered sleeves (P9c): events file loading + PIT threshold
# --------------------------------------------------------------------------- #
def _qualify_event_records(
    frame: pd.DataFrame, value_col: str, top_pct: float, lookback_days: int,
) -> List[Dict[str, Any]]:
    """Qualify event rows point-in-time (fixed P9c rules 1-2, threshold half).

    Rows need ``entity_id``, ``known_at`` and ``value_col``. ``known_at`` is
    taken at DATE precision (its calendar-date part). An event qualifies when
    its value is >= the ``(1 - top_pct)`` quantile (numpy linear percentile)
    of all values in the file whose ``known_at`` date lies in the trailing
    ``lookback_days`` calendar days up to and including its own date, i.e.
    ``[known - (lookback_days - 1), known]``. Only rows known by then enter
    the pool, so later events can never change an earlier threshold.
    Returns records sorted by (known_at, entity_id) with keys entity_id,
    known_at (``YYYY-MM-DD``), value, threshold, qualified.
    """
    cols_needed = {"entity_id", "known_at", str(value_col)}
    missing = sorted(cols_needed - set(frame.columns))
    if missing:
        raise ValueError(f"events frame lacks column(s) {missing}; has {sorted(frame.columns)}")
    work = pd.DataFrame({
        "entity_id": frame["entity_id"].astype(str),
        "known_at": pd.to_datetime(frame["known_at"], errors="coerce"),
        "value": pd.to_numeric(frame[str(value_col)], errors="coerce"),
    })
    work = work[work["known_at"].notna() & np.isfinite(work["value"])]
    work = work[work["entity_id"].str.strip().ne("")]
    # DATE precision: drop any time-of-day component.
    work["known_day"] = work["known_at"].dt.normalize()
    work = work.sort_values(["known_day", "entity_id"], kind="mergesort").reset_index(drop=True)
    pct = (1.0 - float(top_pct)) * 100.0
    lookback = int(lookback_days)
    out: List[Dict[str, Any]] = []
    window: List[Tuple[pd.Timestamp, float]] = []  # (known_day, value), date order
    head = 0
    i = 0
    n = len(work)
    while i < n:
        day = work["known_day"].iloc[i]
        j = i
        while j < n and work["known_day"].iloc[j] == day:
            j += 1
        start = day - pd.Timedelta(days=lookback - 1)
        while head < len(window) and window[head][0] < start:
            head += 1
        for k in range(i, j):
            window.append((day, float(work["value"].iloc[k])))
        pool = np.asarray([v for _, v in window[head:]], dtype=np.float64)
        threshold = float(np.percentile(pool, pct)) if pool.size else float("nan")
        for k in range(i, j):
            val = float(work["value"].iloc[k])
            out.append({
                "entity_id": str(work["entity_id"].iloc[k]),
                "known_at": str(day)[:10],
                "value": val,
                "threshold": threshold,
                "qualified": bool(math.isfinite(threshold) and val >= threshold),
            })
        i = j
    return out


def _season_batch_plan(
    frame: pd.DataFrame, value_col: str, season_days: Any, all_days: Sequence[str],
) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]:
    """Season-batch schedule for P10a (see FACTOR_LOOP.md for the exact rules).

    For each calendar quarter end Q (Mar 31, Jun 30, Sep 30, Dec 31) the
    season is the events whose date-precision ``known_at`` lies in
    ``(Q, Q + season_days[month of Q]]``. The batch entry session is the
    first trading session in ``all_days`` strictly after that close date.
    Seasons with no entry session in ``all_days`` are absent; seasons whose
    entry exists but which hold no events still appear (empty list), so the
    previous batch is exited on that session. Within a season there is one
    record per company (its highest value; same-value duplicates keep the
    earliest ``known_at``), ranked value desc then entity asc, and every
    ranked record is ``qualified`` (no percentile threshold). Returns
    ``(schedule, seasons)`` where ``seasons`` carries ``quarter_end``,
    ``season_close``, ``entry_day`` and ``ranked`` per season.
    """
    cols_needed = {"entity_id", "known_at", str(value_col)}
    missing = sorted(cols_needed - set(frame.columns))
    if missing:
        raise ValueError(f"events frame lacks column(s) {missing}; has {sorted(frame.columns)}")
    _sdays = _norm_season_days(season_days, "season_batch")
    work = pd.DataFrame({
        "entity_id": frame["entity_id"].astype(str),
        "known_at": pd.to_datetime(frame["known_at"], errors="coerce"),
        "value": pd.to_numeric(frame[str(value_col)], errors="coerce"),
    })
    work = work[work["known_at"].notna() & np.isfinite(work["value"])]
    work = work[work["entity_id"].str.strip().ne("")]
    work["known_day"] = work["known_at"].dt.normalize()
    days_list = sorted({str(d)[:10] for d in all_days})
    if not days_list:
        return {}, []
    years = [int(days_list[0][:4]), int(days_list[-1][:4])]
    if len(work):
        years += [int(work["known_day"].min().year), int(work["known_day"].max().year)]
    schedule: Dict[str, List[Dict[str, Any]]] = {}
    seasons: List[Dict[str, Any]] = []
    for year in range(min(years) - 1, max(years) + 2):
        for month, qday in ((3, 31), (6, 30), (9, 30), (12, 31)):
            q_end = pd.Timestamp(year=year, month=month, day=qday)
            close = q_end + pd.Timedelta(days=int(_sdays[str(month)]))
            close_s = str(close)[:10]
            pos = bisect.bisect_right(days_list, close_s)
            if pos >= len(days_list):
                continue
            entry = days_list[pos]
            in_season = work[(work["known_day"] > q_end) & (work["known_day"] <= close)]
            records: List[Dict[str, Any]] = []
            if len(in_season):
                cand = in_season.sort_values(
                    ["value", "known_day", "entity_id"], ascending=[False, True, True],
                    kind="mergesort")
                dedup = cand.drop_duplicates("entity_id", keep="first")
                ranked = dedup.sort_values(
                    ["value", "entity_id"], ascending=[False, True], kind="mergesort")
                for _, row in ranked.iterrows():
                    records.append({
                        "entity_id": str(row["entity_id"]),
                        "known_at": str(row["known_day"])[:10],
                        "value": float(row["value"]),
                        "threshold": float("nan"),
                        "qualified": True,
                        "entry_day": entry,
                        "quarter_end": str(q_end)[:10],
                        "season_close": close_s,
                    })
            schedule.setdefault(entry, []).extend(records)
            seasons.append({
                "quarter_end": str(q_end)[:10],
                "season_close": close_s,
                "entry_day": entry,
                "ranked": int(len(records)),
            })
    for entry in schedule:
        schedule[entry].sort(key=lambda r: (-float(r["value"]), r["entity_id"], r["known_at"]))
    return schedule, seasons


def _load_season_batch_schedule(
    cfg: Mapping[str, Any], all_days: Sequence[str],
) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]:
    """``(schedule, seasons)`` for a ``season_batch`` event sleeve (P10a)."""
    path = Path(str(cfg["file"]))
    if not path.exists():
        raise FileNotFoundError(f"event sleeve file not found: {path}")
    frame = pd.read_parquet(path)
    return _season_batch_plan(frame, str(cfg["value_col"]), cfg.get("season_days"), all_days)


def _load_event_schedule(cfg: Mapping[str, Any], all_days: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
    """Entry-session schedule for one event sleeve.

    Entry session = first trading session strictly after ``known_at`` (rule
    1). Events with no later trading session in ``all_days`` have no entry
    and are absent. Within a session, events are ordered value desc, then
    entity asc, then known_at asc (the order max_positions is consumed).
    ``mode="season_batch"`` instead returns the P10a batch schedule (see
    ``_season_batch_plan``).
    """
    if cfg.get("mode") == "season_batch":
        _sched, _seasons = _load_season_batch_schedule(cfg, all_days)
        return _sched
    path = Path(str(cfg["file"]))
    if not path.exists():
        raise FileNotFoundError(f"event sleeve file not found: {path}")
    frame = pd.read_parquet(path)
    records = _qualify_event_records(
        frame, str(cfg["value_col"]), float(cfg["top_pct"]), int(cfg["lookback_days"]))
    days_list = [str(d)[:10] for d in all_days]
    by_day: Dict[str, List[Dict[str, Any]]] = {}
    for rec in records:
        pos = bisect.bisect_right(days_list, rec["known_at"])
        if pos >= len(days_list):
            continue
        entry = days_list[pos]
        by_day.setdefault(entry, []).append({**rec, "entry_day": entry})
    for entry in by_day:
        by_day[entry].sort(key=lambda r: (-float(r["value"]), r["entity_id"], r["known_at"]))
    return by_day


def _event_eligibility(
    data: "EngineData", panel_dates: Sequence[str], ent: str, entry_day: str,
) -> Tuple[bool, Optional[float], Optional[str]]:
    """Monthly-selection eligibility for an event entry (rule 5).

    Uses the panel row of the latest month-end (latest panel date) strictly
    BEFORE the entry session (entry trades at the open, so a month-end that
    is the entry session itself is not yet closed): the name must have a
    panel row there, ADV20 at that date >= Rs 50 lakh backed by >= 15
    sessions, and raw price at that date >= Rs 10. Returns (eligible,
    adv_at_that_date, that_date).
    """
    pos = bisect.bisect_left([str(d)[:10] for d in panel_dates], str(entry_day)[:10]) - 1
    if pos < 0:
        return False, None, None
    s_date = str(panel_dates[pos])[:10]
    if (s_date, str(ent)) not in getattr(data, "panel_meta", {}):
        return False, None, s_date
    adv = _adv_at(data, str(ent), s_date)
    if adv is None or adv < ADV_MIN_INR:
        return False, adv, s_date
    raw = _raw_at_signal(data, str(ent), s_date)
    if raw is None or raw < PENNY_PRICE_INR:
        return False, adv, s_date
    return True, float(adv), s_date


# --------------------------------------------------------------------------- #
# corr_skip spec normaliser (W3/W5 v2 engine option, default off)
# --------------------------------------------------------------------------- #
CORR_SKIP_SPEC_FIELDS: Tuple[str, ...] = ("corr_skip",)
CORR_SKIP_DEFAULTS: Dict[str, Any] = {"lookback": 60, "max_mean_corr": 0.5, "min_obs": 40}


def _corr_skip_int(v: Any, key: str) -> int:
    if isinstance(v, bool):
        raise ValueError(f"corr_skip {key} must be an int, got {v!r}")
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float) and math.isfinite(v) and float(v).is_integer():
        return int(v)
    raise ValueError(f"corr_skip {key} must be an int, got {v!r}")


def _norm_corr_skip(v: Any) -> Optional[Dict[str, Any]]:
    """``{"lookback": 60, "max_mean_corr": 0.5, "min_obs": 40}`` or None (off)."""
    if v is None:
        return None
    if not isinstance(v, Mapping):
        raise ValueError(f"corr_skip must be a dict or None, got {v!r}")
    bad = set(v) - {"lookback", "max_mean_corr", "min_obs"}
    if bad:
        raise ValueError(
            f"corr_skip keys must be lookback/max_mean_corr/min_obs, got {sorted(bad)}")
    lookback = _corr_skip_int(v.get("lookback", CORR_SKIP_DEFAULTS["lookback"]), "lookback")
    min_obs = _corr_skip_int(v.get("min_obs", CORR_SKIP_DEFAULTS["min_obs"]), "min_obs")
    raw_max = v.get("max_mean_corr", CORR_SKIP_DEFAULTS["max_mean_corr"])
    if isinstance(raw_max, bool) or not isinstance(raw_max, (int, float)):
        raise ValueError(f"corr_skip max_mean_corr must be a float, got {raw_max!r}")
    max_mean_corr = float(raw_max)
    if lookback < 20:
        raise ValueError(f"corr_skip lookback must be >= 20, got {lookback}")
    if not (math.isfinite(max_mean_corr) and 0.0 < max_mean_corr < 1.0):
        raise ValueError(
            f"corr_skip max_mean_corr must satisfy 0 < max_mean_corr < 1, got {max_mean_corr!r}")
    if not (10 <= min_obs <= lookback):
        raise ValueError(
            f"corr_skip min_obs must satisfy 10 <= min_obs <= lookback ({lookback}), got {min_obs}")
    return {"lookback": lookback, "max_mean_corr": max_mean_corr, "min_obs": min_obs}


def _norm_corr_skip_field(spec: Any) -> None:
    object.__setattr__(spec, "corr_skip", _norm_corr_skip(getattr(spec, "corr_skip", None)))


def _index_gate_states(
    vals: Sequence[float], sma_days: int, confirm_days: int,
    reentry_sma_days: Optional[int] = None,
) -> List[bool]:
    """Daily on/off state from closes only (causal): off after ``confirm_days``
    consecutive closes below the trailing ``sma_days`` mean (full window
    required), on again after that many closes at/above it. Starts on.

    ``reentry_sma_days`` (optional, default off): once off, the gate turns
    back on after ``confirm_days`` consecutive closes at/above the trailing
    ``reentry_sma_days`` mean (full window required) instead of waiting to
    clear the ``sma_days`` mean. The off transition is unchanged, counters
    restart on every transition, and state for day ``i`` uses closes up to
    ``i`` only. With it absent/None the output is identical to before.
    """
    w, k = int(sma_days), int(confirm_days)
    rw = None if reentry_sma_days is None else int(reentry_sma_days)
    if w < 1 or k < 1:
        raise ValueError("index_gate sma_days and confirm_days must be >= 1")
    if rw is not None and not (1 <= rw < w):
        raise ValueError(
            f"index_gate reentry_sma_days must satisfy 1 <= reentry_sma_days < sma_days "
            f"({w}), got {rw}")
    arr = np.asarray(vals, dtype=np.float64)
    on = True
    below = above = 0
    out: List[bool] = []
    for i in range(len(arr)):
        v = float(arr[i])
        if math.isfinite(v):
            if on:
                # Off transition only: consecutive closes below the long mean.
                if i + 1 >= w:
                    win = arr[i - w + 1:i + 1]
                    if bool(np.all(np.isfinite(win))):
                        if v >= float(np.mean(win)):
                            above += 1
                            below = 0
                        else:
                            below += 1
                            above = 0
                            if below >= k:
                                on = False
                                below = above = 0
            else:
                # On transition: long mean by default, short re-entry mean
                # when reentry_sma_days is set. Counting restarts here, so
                # closes that were above the short mean while still on do
                # not count towards re-entry.
                rw_eff = rw if rw is not None else w
                if i + 1 >= rw_eff:
                    win = arr[i - rw_eff + 1:i + 1]
                    if bool(np.all(np.isfinite(win))):
                        if v >= float(np.mean(win)):
                            above += 1
                            below = 0
                            if above >= k:
                                on = True
                                below = above = 0
                        else:
                            above = 0
                            below += 1
        out.append(on)
    return out


def _breadth_gate_states(shares: Sequence[float], off_below: float, on_above: float) -> List[bool]:
    """Hysteresis state: off below ``off_below``, on above ``on_above``, else hold."""
    on = True
    out: List[bool] = []
    for s in shares:
        v = _finite(s)
        if v is not None:
            if v < float(off_below):
                on = False
            elif v > float(on_above):
                on = True
        out.append(on)
    return out


def _vol_scale(returns_tail: Sequence[float], target_vol: float) -> float:
    """``min(1, target / annualised trailing vol)``; 1.0 with <5 returns."""
    r = np.asarray(list(returns_tail), dtype=np.float64)
    r = r[np.isfinite(r)]
    if len(r) < 5:
        return 1.0
    vol = float(np.std(r, ddof=1)) * math.sqrt(252.0)
    if not (vol > 0.0):
        return 1.0
    return min(1.0, float(target_vol) / vol)


class _DailyBrake:
    """Daily drawdown brake with full-brake latch and re-entry.

    Scale follows ``forward_backtest._causal_dd_brake_scale`` on the day's
    drawdown, except once drawdown reaches ``full`` the scale latches at
    ``min_scale`` until drawdown recovers to ``(1 - recover_frac)`` of the
    worst latched drawdown or ``cooldown_days`` sessions pass (whichever
    first); it then returns to the convex scale for the current drawdown.
    """

    def __init__(self, cfg: Mapping[str, Any]) -> None:
        self.cfg = dict(cfg)
        self.latched = False
        self.latch_i = 0
        self.latch_dd = 0.0

    def update(self, dd: float, day_i: int) -> float:
        cfg = self.cfg
        convex = fb._causal_dd_brake_scale(
            float(dd), start=cfg.get("start"), full=cfg.get("full"),
            min_scale=float(cfg.get("min_scale", 0.10)), power=float(cfg.get("power", 1.5)),
        )
        full = float(cfg.get("full", 1.0))
        if not self.latched and float(dd) >= full:
            self.latched = True
            self.latch_i = int(day_i)
            self.latch_dd = float(dd)
        if self.latched:
            self.latch_dd = max(self.latch_dd, float(dd))
            recover = float(cfg.get("recover_frac", 0.5))
            recovered = float(dd) <= self.latch_dd * (1.0 - recover)
            cooldown = cfg.get("cooldown_days")
            cooled = cooldown is not None and (int(day_i) - self.latch_i) >= int(cooldown)
            if recovered or cooled:
                self.latched = False
                return convex
            return min(1.0, max(0.0, float(cfg.get("min_scale", 0.10))))
        return convex


def _daily_breadth_share_by_day(
    data: "EngineData", sma_days: int, days: Sequence[str],
    start_day: Optional[str] = None,
) -> Dict[str, float]:
    """Per-day share of names closing above their trailing ``sma_days`` mean.

    Causal: day t uses closes up to t only, over names with a full finite
    window in ``ctx.close_mat``. Days with no qualifying name map to NaN
    (the gate then holds its previous state).
    """
    ctx = data.ctx
    w = int(sma_days)
    if not getattr(ctx, "close_mat", None) is not None or len(days) == 0:
        return {}
    all_days = list(ctx.all_days)
    end_pos = ctx.all_idx[days[-1]] if days[-1] in ctx.all_idx else len(all_days) - 1
    # Columns from (first wanted day - w + 1) to last wanted day, clamped.
    first_pos = ctx.all_idx[days[0]] if days[0] in ctx.all_idx else 0
    lo = max(0, first_pos - w + 1)
    if start_day is not None and str(start_day)[:10] in ctx.all_idx:
        # Legacy warm-up (T-291): SMA windows count only sessions on/after
        # start_day, exactly as when the market cache began at MARKET_START.
        lo = max(lo, int(ctx.all_idx[str(start_day)[:10]]))
    close = np.asarray(ctx.close_mat[:, lo:end_pos + 1], dtype=np.float64)
    n_cols = close.shape[1]
    valid = np.isfinite(close) & (close > 0.0)
    filled = np.where(valid, close, 0.0)
    cs = np.concatenate([np.zeros((close.shape[0], 1)), np.cumsum(filled, axis=1)], axis=1)
    cv = np.concatenate([np.zeros((close.shape[0], 1)),
                          np.cumsum(valid.astype(np.float64), axis=1)], axis=1)
    out: Dict[str, float] = {}
    # Window ending at column j (0-based in `close`) needs j >= w-1.
    if n_cols >= w:
        sums = cs[:, w:n_cols + 1] - cs[:, 0:n_cols - w + 1]
        cnts = cv[:, w:n_cols + 1] - cv[:, 0:n_cols - w + 1]
        # sums/cnts columns align to close columns w-1 .. n_cols-1.
        with np.errstate(invalid="ignore", divide="ignore"):
            means = np.where(cnts >= w, sums / np.where(cnts == 0, np.nan, cnts), np.nan)
        ref = close[:, w - 1:]
        ok = np.isfinite(means) & np.isfinite(ref) & (ref > 0.0)
        above = ok & (ref > means)
        denom = ok.sum(axis=0).astype(np.float64)
        numer = above.sum(axis=0).astype(np.float64)
        shares = np.where(denom > 0, numer / np.where(denom == 0, np.nan, denom), np.nan)
        for k, sh in enumerate(shares):
            col = w - 1 + k
            day = all_days[lo + col]
            out[day] = float(sh)
    return out


# --------------------------------------------------------------------------- #
# TrialSpec
# --------------------------------------------------------------------------- #
@dataclasses.dataclass(frozen=True)
class TrialSpec:
    """One factor-loop trial. ``trial_id`` is allocated by the engine."""

    hypothesis: str
    expected: str
    score: Tuple[Tuple[str, int, float], ...]  # (column, sign, weight)
    filters: Tuple[Dict[str, Any], ...] = ()  # {column, op, value}
    vetoes: Tuple[Dict[str, Any], ...] = ()  # {column, op, value}; vetoed names drop out
    n_stocks: int = 20
    weighting: str = "equal"  # "equal" | "inv_vol" (capped)
    rank_buffer: int = 0  # 0 = off; else >= n_stocks, hold until rank exceeds it
    cash_rule: str = "none"  # "none" | "regime" | "drawdown"
    stop_rule: Optional[Dict[str, float]] = None  # {"pct": 0.12} and/or {"atr_mult": 3.5}
    phase: str = "prove"  # "learn" | "check" | "prove" | "live" | "stress" | "holdout"
    lock_id: Optional[str] = None  # required for phase="live"
    regime_bear_scale: float = 0.50
    regime_sma_window: int = 200
    dd_brake_start: Optional[float] = None
    dd_brake_full: Optional[float] = None
    dd_brake_min_scale: float = 0.10
    dd_brake_power: float = 1.5
    # Engine v2 (T-289), all default off (None); see docs "Engine v2".
    index_gate: Optional[Dict[str, Any]] = None  # {index (str or list of 2..5 strs), sma_days, mode, confirm_days[, reentry_sma_days]}
    breadth_gate: Optional[Dict[str, Any]] = None  # {sma_days, off_below, on_above, mode}
    dd_brake_daily: Optional[Dict[str, Any]] = None  # {start, full, min_scale, power, recover_frac, cooldown_days}
    vol_target: Optional[Any] = None  # annual vol float or {target_vol, lookback}
    sector_cap: Optional[Any] = None  # int or {max_per_sector}
    tax_aware_hold: Optional[Any] = None  # bool/int/{days}: defer sells near long-term
    # Engine v3 (T-291), all default off; see docs "Engine v3".
    execution: Optional[Dict[str, Any]] = None  # {participation, max_sessions}: staged fills
    extended_warmup: bool = False  # SMA windows count from the (early) cache start
    # Engine v4 (T-292), default off (None): tuple of sleeve dicts
    # {score, filters, vetoes, n_stocks, weight[, weighting, rank_buffer]}.
    # When set, top-level score must be () and n_stocks must be None.
    sleeves: Optional[Tuple[Dict[str, Any], ...]] = None
    # Correlation-aware selection (W3/W5 v2 option), default off (None):
    # {lookback, max_mean_corr, min_obs}; see _norm_corr_skip / _select.
    corr_skip: Optional[Dict[str, Any]] = None
    trial_id: Optional[str] = None

    def __post_init__(self) -> None:
        _norm_v4_fields(self)  # validate + canonicalise sleeves first (may set score/n_stocks checks below)
        if self.sleeves is not None:
            if self.score:
                raise ValueError(
                    "when sleeves is set, top-level score must be empty (); "
                    "put each sleeve's score inside its sleeve dict")
            if self.n_stocks is not None:
                raise ValueError(
                    "when sleeves is set, top-level n_stocks must be empty (None); "
                    "set n_stocks inside each sleeve dict")
            if self.filters:
                raise ValueError(
                    "when sleeves is set, top-level filters must be empty; "
                    "set filters inside each sleeve dict")
            if self.vetoes:
                raise ValueError(
                    "when sleeves is set, top-level vetoes must be empty; "
                    "set vetoes inside each sleeve dict")
        elif self.n_stocks is None or not (15 <= int(self.n_stocks) <= 30):
            raise ValueError(f"n_stocks must be 15..30, got {self.n_stocks}")
        if self.weighting not in ("equal", "inv_vol"):
            raise ValueError(f"weighting must be 'equal' or 'inv_vol', got {self.weighting!r}")
        if self.cash_rule not in ("none", "regime", "drawdown"):
            raise ValueError(f"cash_rule must be none/regime/drawdown, got {self.cash_rule!r}")
        if self.phase not in WINDOWS:
            raise ValueError(f"phase must be one of {sorted(WINDOWS)}, got {self.phase!r}")
        if self.phase == "live" and not (self.lock_id and str(self.lock_id).strip()):
            raise ValueError("phase='live' requires lock_id")
        if not self.score and self.sleeves is None:
            raise ValueError("score must name at least one (column, sign, weight)")
        for col, sign, wt in self.score:
            reject_future_outcome_column(col, "score")
            if int(sign) not in (1, -1):
                raise ValueError(f"score sign for {col!r} must be +1 or -1, got {sign}")
            if not (math.isfinite(float(wt)) and float(wt) > 0.0):
                raise ValueError(f"score weight for {col!r} must be positive, got {wt}")
        if self.sleeves is None and int(self.rank_buffer) != 0 and int(self.rank_buffer) < int(self.n_stocks):
            raise ValueError("rank_buffer must be 0 (off) or >= n_stocks")
        if self.stop_rule is not None:
            bad = set(self.stop_rule) - {"pct", "atr_mult"}
            if bad:
                raise ValueError(f"stop_rule keys must be pct/atr_mult, got {sorted(bad)}")
            for k, v in self.stop_rule.items():
                if not (math.isfinite(float(v)) and float(v) > 0.0):
                    raise ValueError(f"stop_rule {k} must be positive, got {v}")
        for name, rules in (("filters", self.filters), ("vetoes", self.vetoes)):
            for r in rules:
                if not {"column", "op", "value"} <= set(r):
                    raise ValueError(f"{name} entry needs column/op/value: {r!r}")
                reject_future_outcome_column(r["column"], name[:-1] if name.endswith("s") else name)
                if r["op"] not in _FILTER_OPS and r["op"] != "in":
                    raise ValueError(f"{name} op must be one of {_FILTER_OPS} or 'in', got {r['op']!r}")
        _norm_v2_fields(self)  # validate + canonicalise; raises on bad v2 specs
        _norm_v3_fields(self)  # validate + canonicalise; raises on bad v3 specs
        _norm_corr_skip_field(self)  # validate + canonicalise; raises on bad corr_skip specs

    @property
    def book_weights(self) -> Tuple[float, ...]:
        return tuple(float(sign) * float(wt) for _, sign, wt in self.score)

    @property
    def score_cols(self) -> Tuple[str, ...]:
        return tuple(col for col, _, _ in self.score)

    def spec_hash(self) -> str:
        """Stable 12-hex hash over every economic field (trial_id excluded).

        Unset engine-v2/v3/v4 fields are dropped so pre-v2/v3 specs keep their
        stored hashes (regression anchor for W3-0013/W3-0040). The optional
        ``index_gate.reentry_sma_days`` key is emitted only when set (see
        ``_norm_index_gate``), so specs without it hash exactly as before.
        """
        payload = self.to_dict()
        payload.pop("trial_id", None)
        for k in V2_SPEC_FIELDS:
            if payload.get(k) is None:
                payload.pop(k, None)
        if payload.get("execution") is None:
            payload.pop("execution", None)
        if payload.get("sleeves") is None:
            payload.pop("sleeves", None)
        if not payload.get("extended_warmup"):
            payload.pop("extended_warmup", None)
        if payload.get("corr_skip") is None:
            payload.pop("corr_skip", None)
        blob = json.dumps(payload, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]

    def to_dict(self) -> Dict[str, Any]:
        d = dataclasses.asdict(self)
        d["score"] = [list(s) for s in self.score]
        if self.sleeves is not None:
            ser: List[Dict[str, Any]] = []
            for s in self.sleeves:
                sd = dict(s)
                sd["score"] = [list(t) for t in s.get("score") or ()]
                sd["filters"] = [dict(r) for r in s.get("filters") or ()]
                sd["vetoes"] = [dict(r) for r in s.get("vetoes") or ()]
                if sd.get("event") is not None:
                    sd["event"] = dict(sd["event"])
                ser.append(sd)
            d["sleeves"] = ser
        return d

    @property
    def sleeve_score_cols(self) -> Tuple[Tuple[str, ...], ...]:
        """Per-sleeve score columns (empty tuple when sleeves are off)."""
        if not self.sleeves:
            return ()
        return tuple(tuple(col for col, _, _ in s["score"]) for s in self.sleeves)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "TrialSpec":
        kw = dict(d)
        if "score" in kw and kw["score"] is not None:
            kw["score"] = tuple((str(c), int(s), float(w)) for c, s, w in kw["score"])
        for k in ("filters", "vetoes"):
            if k in kw and kw[k] is not None:
                kw[k] = tuple(dict(r) for r in kw[k])
        if kw.get("sleeves") is not None:
            conv: List[Dict[str, Any]] = []
            for s in kw["sleeves"]:
                sd = dict(s)
                if "score" in sd and sd["score"] is not None:
                    sd["score"] = tuple((str(c), int(sg), float(w)) for c, sg, w in sd["score"])
                for k in ("filters", "vetoes"):
                    if k in sd and sd[k] is not None:
                        sd[k] = tuple(dict(r) for r in sd[k])
                conv.append(sd)
            kw["sleeves"] = tuple(conv)
        known = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in kw.items() if k in known})

    def with_trial_id(self, trial_id: str) -> "TrialSpec":
        return dataclasses.replace(self, trial_id=trial_id)


def run_window(spec: TrialSpec) -> Tuple[str, str]:
    """Single-path backtest window for a spec (slices give learn/check/prove)."""
    if spec.phase in ("live", "stress", "holdout"):
        return WINDOWS[spec.phase]
    return WINDOWS["prove"]


def spec_needs_extended_warmup(spec: TrialSpec) -> bool:
    """True when the spec needs market/index data built from the early starts."""
    return bool(getattr(spec, "extended_warmup", False)
                or spec.phase in ("stress", "holdout"))


def _warmup_starts(specs: Sequence[TrialSpec]) -> Tuple[str, str]:
    """(market_start, index_start) for a batch built by the runner itself.

    Holdout specs need the 2014 starts; stress/extended-warmup specs need
    the 2018/2017-12-01 early starts; everything else keeps the legacy
    starts, so stored prove trials reproduce unchanged.
    """
    if any(s.phase == "holdout" for s in specs):
        return HOLDOUT_MARKET_START, HOLDOUT_INDEX_START
    if any(spec_needs_extended_warmup(s) for s in specs):
        return EARLY_MARKET_START, EARLY_INDEX_START
    return MARKET_START, INDEX_START


# --------------------------------------------------------------------------- #
# Tax: snapshot tax_rules when present, else the sip_backtest schedule.
# Lots are FIFO. Each realised gain is taxed at the rate in force on its
# own sale date (snapshot `tax_rules` rows: `stcg_rate` 0.15 to 2024-07-22
# then 0.20, `ltcg_rate` 0.10 then 0.125, `ltcg_exemption_inr` Rs 1,25,000
# from 2024-04-01; the fallback `sip_backtest.TAX_SCHEDULE` splits at
# 2024-07-23 with exemption Rs 1,00,000 then Rs 1,25,000). Gains/losses are
# pooled per FY by bucket and sell-date rate regime and re-totalled on
# every sale, so a mid-FY rate change never re-taxes earlier gains at the
# new rate. Losses net within the same bucket first (ST vs ST, LT vs LT;
# a loss pool offsets the latest other-regime gain pools first, leaving
# the earliest gains taxed at their own rates); an excess short-term loss
# then offsets long-term gains in the same FY (latest pools first, before
# the LT exemption), while a long-term loss never offsets short-term
# gains. The LT exemption is applied chronologically to the remaining LT
# gains, up to the largest exemption cap in force for pools seen so far
# in the FY. Tax is charged incrementally as tax(running FY total) minus
# tax already charged this FY, so a later loss refunds tax already taken.
# The `cess_rate` (and `surcharge_cap_cg`) rows in `tax_rules` are ignored,
# by this engine and by the repo `sip_backtest` schedule alike: no cess or
# surcharge is charged anywhere in these books.
# --------------------------------------------------------------------------- #
def load_tax_rules(con: Any) -> Optional[List[Dict[str, Any]]]:
    """Read ``tax_rules`` (rule/value/effective window) or None when absent."""
    try:
        df = con.execute(
            "SELECT rule, value, effective_from, effective_to FROM tax_rules"
        ).df()
    except Exception:
        return None
    if df.empty:
        return None
    out: List[Dict[str, Any]] = []
    for r in df.itertuples(index=False):
        out.append({
            "rule": str(r.rule), "value": float(r.value),
            "from": str(r.effective_from)[:10], "to": str(r.effective_to)[:10],
        })
    return out


def tax_rates_for(sell_date: str, rules: Optional[Sequence[Dict[str, Any]]]) -> Tuple[float, float, float]:
    """(stcg_rate, ltcg_rate, ltcg_exemption) for a sell date.

    Only the ``stcg_rate``, ``ltcg_rate`` and ``ltcg_exemption_inr`` rows
    of ``tax_rules`` are read; ``cess_rate``/``surcharge_cap_cg`` rows are
    deliberately ignored (see the tax section note above).
    """
    day = str(sell_date)[:10]
    if rules:
        vals: Dict[str, float] = {}
        for r in rules:
            if r["from"] <= day <= r["to"]:
                vals[r["rule"]] = float(r["value"])
        if {"stcg_rate", "ltcg_rate", "ltcg_exemption_inr"} <= set(vals):
            return vals["stcg_rate"], vals["ltcg_rate"], vals["ltcg_exemption_inr"]
    regime = tl.sb.rate_for(day)
    return float(regime["stcg_rate"]), float(regime["ltcg_rate"]), float(regime["ltcg_exempt"])


class FiscalYearTax:
    """Incremental FY-netted capital-gains tax over FIFO sale fragments.

    Fragments are pooled per FY by bucket and the rate regime in force on
    their own sale date, and the FY total is recomputed from those pools
    on every charge (see the tax section note for the netting order).
    Each gain therefore keeps its own sale-date rate across a mid-FY rate
    change such as 2024-07-23. ``charge`` returns the change in the FY
    total since the previous charge (negative = refund).
    """

    def __init__(self, rules: Optional[Sequence[Dict[str, Any]]] = None) -> None:
        self.rules = list(rules) if rules else None
        self._net_st: Dict[str, float] = {}
        self._net_lt: Dict[str, float] = {}
        self._paid: Dict[str, float] = {}
        # fy -> {rate_key: {"net": signed amount, "first": earliest date, ...}}
        self._st_pools: Dict[str, Dict[float, Dict[str, Any]]] = {}
        self._lt_pools: Dict[str, Dict[Tuple[float, float], Dict[str, Any]]] = {}

    @staticmethod
    def _offset_pools(pools: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], float]:
        """Net loss pools against gain pools (latest gains first).

        ``pools`` are chronological dicts with a signed ``net``. Returns
        the remaining positive pools (copies with ``amount`` set) and the
        excess loss that no gain in this bucket could absorb.
        """
        gains = [dict(p, amount=float(p["net"])) for p in pools if float(p["net"]) > 0.0]
        excess = 0.0
        for p in pools:
            net = float(p["net"])
            if net >= 0.0:
                continue
            rem = -net
            for g in reversed(gains):  # latest gain pools first
                if rem <= 0.0:
                    break
                take = min(rem, float(g["amount"]))
                g["amount"] = float(g["amount"]) - take
                rem -= take
            excess += rem
        gains = [g for g in gains if float(g["amount"]) > 1e-9]
        return gains, excess

    def _fy_tax(self, fy: str) -> float:
        """Total tax for one FY from its rate-regime pools."""
        st_pools = sorted(
            self._st_pools.get(fy, {}).values(),
            key=lambda p: (str(p["first"]), float(p["rate"])),
        )
        lt_pools = sorted(
            self._lt_pools.get(fy, {}).values(),
            key=lambda p: (str(p["first"]), float(p["rate"])),
        )
        st_gains, excess_st_loss = self._offset_pools(st_pools)
        tax = sum(float(g["amount"]) * float(g["rate"]) for g in st_gains)
        lt_gains, _excess_lt_loss = self._offset_pools(lt_pools)
        # An excess ST loss offsets LT gains (latest pools first) before
        # the LT exemption; an excess LT loss never offsets ST gains.
        if excess_st_loss > 0.0 and lt_gains:
            rem = float(excess_st_loss)
            for g in reversed(lt_gains):
                if rem <= 0.0:
                    break
                take = min(rem, float(g["amount"]))
                g["amount"] = float(g["amount"]) - take
                rem -= take
            lt_gains = [g for g in lt_gains if float(g["amount"]) > 1e-9]
        exempt_used = 0.0
        cap_seen = 0.0
        for g in lt_gains:  # chronological exemption consumption
            cap_seen = max(cap_seen, float(g["exempt"]))
            exempt_take = min(float(g["amount"]), max(0.0, cap_seen - exempt_used))
            exempt_used += exempt_take
            tax += (float(g["amount"]) - exempt_take) * float(g["rate"])
        return float(tax)

    def _tax_on_net(self, fy: str, sell_date: str = "") -> float:
        """FY total tax from the pools (kept for callers of the old API).

        ``sell_date`` no longer selects a single rate for the whole FY:
        every pool keeps the rate in force on its own sale dates.
        """
        return self._fy_tax(fy)

    def charge(self, sell_date: str, st_gain: float, lt_gain: float) -> float:
        """Record one sale fragment; return the incremental tax due now."""
        day = str(sell_date)[:10]
        fy = tl.sb.fy_of(day)
        stcg, ltcg, exempt = tax_rates_for(day, self.rules)
        self._net_st[fy] = self._net_st.get(fy, 0.0) + float(st_gain)
        self._net_lt[fy] = self._net_lt.get(fy, 0.0) + float(lt_gain)
        st_pool = self._st_pools.setdefault(fy, {}).setdefault(
            float(stcg), {"net": 0.0, "first": day, "rate": float(stcg)})
        st_pool["net"] = float(st_pool["net"]) + float(st_gain)
        st_pool["first"] = min(str(st_pool["first"]), day)
        lt_key = (float(ltcg), float(exempt))
        lt_pool = self._lt_pools.setdefault(fy, {}).setdefault(
            lt_key, {"net": 0.0, "first": day, "rate": float(ltcg), "exempt": float(exempt)})
        lt_pool["net"] = float(lt_pool["net"]) + float(lt_gain)
        lt_pool["first"] = min(str(lt_pool["first"]), day)
        due_total = self._fy_tax(fy)
        incr = due_total - self._paid.get(fy, 0.0)
        self._paid[fy] = due_total
        return incr


def buy_hold_after_tax_multiple(
    start_date: str, end_date: str, gross_multiple: float,
    rules: Optional[Sequence[Dict[str, Any]]] = None,
    capital: float = CAPITAL_INR,
) -> float:
    """After-tax multiple of buy-and-hold on ``capital`` (information only)."""
    gain_rs = (float(gross_multiple) - 1.0) * float(capital)
    if gain_rs <= 0.0 or float(capital) <= 0.0:
        return float(gross_multiple)
    days = (tl._d(end_date) - tl._d(start_date)).days
    tax = FiscalYearTax(rules)
    if days > int(tl.sb.LTCG_MIN_HOLD_DAYS):
        incr = tax.charge(str(end_date)[:10], 0.0, gain_rs)
    else:
        incr = tax.charge(str(end_date)[:10], gain_rs, 0.0)
    return float(gross_multiple) - incr / float(capital)


# --------------------------------------------------------------------------- #
# Return statistics (rf = 0, daily). CAGR years use calendar days / 365.25
# between the first and last observation in the slice, matching
# forward_backtest and the brief's index numbers.
# --------------------------------------------------------------------------- #
def _slice_stats(dates: Sequence[str], navs: Sequence[float]) -> Dict[str, Any]:
    nav = np.asarray(navs, dtype=np.float64)
    dts = [str(d)[:10] for d in dates]
    out: Dict[str, Any] = {
        "cagr": float("nan"), "vol_ann": float("nan"), "sharpe_ann": float("nan"),
        "sortino_ann": float("nan"), "max_dd": float("nan"), "n": int(len(nav)),
        "start": dts[0] if dts else None, "end": dts[-1] if dts else None,
    }
    if len(nav) < 3 or np.any(~np.isfinite(nav)) or np.any(nav <= 0.0):
        return out
    years = max(1e-6, (tl._d(dts[-1]) - tl._d(dts[0])).days / 365.25)
    out["years"] = years
    out["cagr"] = float((nav[-1] / nav[0]) ** (1.0 / years) - 1.0)
    rets = nav[1:] / nav[:-1] - 1.0
    sd = float(np.std(rets, ddof=1)) if len(rets) > 1 else 0.0
    out["vol_ann"] = sd * math.sqrt(252.0)
    out["sharpe_ann"] = (float(np.mean(rets)) / sd * math.sqrt(252.0)) if sd > 1e-12 else 0.0
    downside = math.sqrt(float(np.mean(np.minimum(rets, 0.0) ** 2))) if len(rets) else 0.0
    out["sortino_ann"] = (
        float(np.mean(rets)) * 252.0 / (downside * math.sqrt(252.0)) if downside > 1e-12 else float("nan")
    )
    peak = np.maximum.accumulate(nav)
    out["max_dd"] = float(np.min(nav / peak - 1.0))
    return out


def window_slice(
    dates: Sequence[str], navs: Sequence[float], window: str
) -> Tuple[List[str], np.ndarray]:
    lo, hi = WINDOWS[window]
    keep = [i for i, d in enumerate(dates) if lo <= str(d)[:10] <= hi]
    return [str(dates[i])[:10] for i in keep], np.asarray(navs, dtype=np.float64)[keep] if keep else np.empty(0)


def align_index_to_days(
    series: Sequence[Tuple[Any, Any]], trading_days: Sequence[str]
) -> np.ndarray:
    """Index TRI levels on trading days (forward-filled, causal)."""
    by_date: Dict[str, float] = {}
    for d, v in series or []:
        fv = _finite(v)
        if fv is not None and fv > 0.0:
            by_date[str(d)[:10]] = fv
    days_sorted = sorted(by_date)
    out = np.full(len(trading_days), np.nan, dtype=np.float64)
    j = -1
    for i, day in enumerate(trading_days):
        while j + 1 < len(days_sorted) and days_sorted[j + 1] <= str(day)[:10]:
            j += 1
        if j >= 0:
            out[i] = by_date[days_sorted[j]]
    return out


def excess_stats(
    strat_navs: Sequence[float], bench_levels: np.ndarray, lags: int = NW_LAGS
) -> Dict[str, Any]:
    """Newey-West one-sided p and excess Sharpe pieces vs an aligned index."""
    s = np.asarray(strat_navs, dtype=np.float64)
    b = np.asarray(bench_levels, dtype=np.float64)
    if len(s) != len(b) or len(s) < 5:
        return {"nw_t": float("nan"), "p_value": 1.0, "sharpe_period": float("nan"),
                "sharpe_ann": float("nan"), "skew": 0.0, "kurt": 3.0, "n_obs": 0}
    ok = np.isfinite(s) & np.isfinite(b) & (s > 0) & (b > 0)
    if ok.sum() < 5:
        return {"nw_t": float("nan"), "p_value": 1.0, "sharpe_period": float("nan"),
                "sharpe_ann": float("nan"), "skew": 0.0, "kurt": 3.0, "n_obs": 0}
    s_rets = s[1:] / s[:-1] - 1.0
    b_rets = b[1:] / b[:-1] - 1.0
    m = ok[1:] & ok[:-1]
    excess = (s_rets - b_rets)[m]
    t_val = newey_west_tstat(excess, lags=lags) if len(excess) >= 5 else float("nan")
    if math.isfinite(t_val) and len(excess) >= 2:
        two = student_p(t_val, len(excess) - 1)
        p_val = 0.5 * two if t_val > 0.0 else 1.0 - 0.5 * two
    else:
        p_val = 1.0
    pieces = fb._period_return_stats_from_returns(excess)
    return {"nw_t": float(t_val), "p_value": float(p_val), **pieces}


# --------------------------------------------------------------------------- #
# Panel filters / vetoes and point-in-time extra-feature joins
# --------------------------------------------------------------------------- #
def eval_rule_mask(df: pd.DataFrame, rules: Sequence[Mapping[str, Any]]) -> pd.Series:
    """Boolean mask of rows passing every {column, op, value} rule."""
    mask = pd.Series(True, index=df.index)
    for r in rules or []:
        reject_future_outcome_column(r["column"], "filter/veto")
        col = str(r["column"])
        if col not in df.columns:
            raise KeyError(f"panel lacks column {col!r} needed by filter/veto {dict(r)!r}")
        vals = df[col]
        op, target = str(r["op"]), r["value"]
        if op == "in":
            hit = vals.isin(list(target)) if isinstance(target, (list, tuple, set)) else vals == target
        elif op == "==":
            hit = vals == target
        elif op == "!=":
            hit = vals != target
        else:
            num = pd.to_numeric(vals, errors="coerce")
            t = pd.to_numeric(pd.Series([target]), errors="coerce").iloc[0]
            if op == ">=":
                hit = num >= t
            elif op == "<=":
                hit = num <= t
            elif op == ">":
                hit = num > t
            elif op == "<":
                hit = num < t
            else:  # pragma: no cover - validated in TrialSpec
                raise ValueError(f"unknown op {op!r}")
        mask = mask & hit.fillna(False)
    return mask


def pit_join_features(
    panel: pd.DataFrame,
    extra: pd.DataFrame,
    isin_to_entity: Optional[Mapping[str, str]] = None,
    isin_windows: Optional[dict] = None,
) -> pd.DataFrame:
    """Join extra features point-in-time: latest row with known_at <= signal date.

    ``extra`` is keyed by (date, entity_id) or (date, isin) and carries a
    ``known_at`` column (falling back to ``date`` when absent). Values whose
    known_at is after the month-end signal date are never used. Isin-keyed
    extras pick their segment by their known date when ``isin_windows`` is
    given (T-307 r3, factor_weights._panel_isin_windows); ``isin_to_entity``
    remains the legacy dateless fallback.
    """
    if extra is None or extra.empty:
        return panel
    ex = extra.copy()
    if "entity_id" in ex.columns:
        ex["entity_id"] = ex["entity_id"].astype(str)
    elif "isin" in ex.columns:
        if isin_windows:
            known_pre = "known_at" if "known_at" in ex.columns else "date" if "date" in ex.columns else None
            if known_pre is None:
                raise ValueError("extra features must carry known_at or date")
            days = pd.to_datetime(ex[known_pre], errors="coerce")
            mapped = pd.Series(
                [entity_for_isin(isin_windows, isin, day)
                 for isin, day in zip(ex["isin"].astype(str), days)],
                index=ex.index, dtype=object)
            if mapped.isna().all():
                raise ValueError("extra features keyed by isin: no isin maps to a panel entity")
            keep = mapped.notna()
            ex = ex.loc[keep].copy()
            ex["entity_id"] = mapped[keep].astype(str)
        elif isin_to_entity:
            mapped = ex["isin"].astype(str).map(isin_to_entity)
            if mapped.isna().all():
                raise ValueError("extra features keyed by isin: no isin maps to a panel entity")
            ex["entity_id"] = mapped
            ex = ex.dropna(subset=["entity_id"])
        else:
            raise ValueError("extra features keyed by isin need an isin->entity map")
    else:
        raise ValueError("extra features must carry entity_id or isin")
    known_col = "known_at" if "known_at" in ex.columns else "date"
    if known_col not in ex.columns:
        raise ValueError("extra features must carry known_at or date")
    ex["_known"] = pd.to_datetime(ex[known_col]).astype("datetime64[ns]")
    drop = {"entity_id", "isin", "date", "known_at", "_known"}
    for c in ex.columns:
        if c not in drop:
            reject_future_outcome_column(c, "extra feature")
    value_cols = [c for c in ex.columns if c not in drop]
    value_cols = [c for c in value_cols if pd.api.types.is_numeric_dtype(ex[c])]
    if not value_cols:
        return panel
    ex = ex.sort_values(["entity_id", "_known"], kind="mergesort")
    # Last row wins when an entity has two values at the same known_at.
    ex = ex.drop_duplicates(["entity_id", "_known"], keep="last")
    ex = ex.sort_values("_known", kind="mergesort")  # merge_asof needs the on-key sorted
    left = panel.copy()
    left["_signal"] = pd.to_datetime(left["date"]).astype("datetime64[ns]")
    left = left.sort_values("_signal", kind="mergesort")
    merged = pd.merge_asof(
        left, ex[["entity_id", "_known", *value_cols]],
        left_on="_signal", right_on="_known", by="entity_id",
        direction="backward", allow_exact_matches=True,
    )
    merged = merged.drop(columns=["_signal", "_known"], errors="ignore")
    return merged  # rows now sorted by signal date; callers group by date


# --------------------------------------------------------------------------- #
# Engine data: panel + daily price/ADV matrices cached once per snapshot
# --------------------------------------------------------------------------- #
@dataclasses.dataclass
class EngineData:
    panel: pd.DataFrame  # date as "YYYY-MM-DD" strings, entity_id as str
    ctx: Any  # forward_backtest._Stage3MarketContext
    index_closes: Dict[str, List[Tuple[str, float]]]
    tax_rules: Optional[List[Dict[str, Any]]]
    snapshot_name: str
    fingerprint_parts: Dict[str, Any]
    isin_to_entity: Dict[str, str]
    panel_meta: Dict[str, Any]  # (date, entity) -> sector/size lookups
    # Valid-session count (capped at ADV_WINDOW) behind each ADV value;
    # the engine universe test requires >= ENGINE_ADV_MIN_SESSIONS (15).
    adv_sessions_mat: Optional[np.ndarray] = None
    # Session traded value (Rs, daily_market value_inr = close x volume as
    # held in the snapshot), aligned to ctx rows/days. Engine v3 staged
    # execution caps a session's slice by the PREVIOUS session's value.
    value_mat: Optional[np.ndarray] = None
    # Lazily precomputed daily close-to-close returns from ctx.close_mat
    # (tr_close), aligned to ctx rows/days; built once on the first
    # corr_skip selection and reused after. None until then (default off
    # paths never build it).
    corr_ret_mat: Optional[np.ndarray] = None
    # --index-history override provenance (None/empty when off, so default
    # builds and fingerprints are unchanged): meta from
    # load_index_history_parquet (path + sha256 + series spans) and the
    # per-index proxy rows found in that file, keyed by canonical name.
    index_history_meta: Optional[Dict[str, Any]] = None
    index_proxies: Dict[str, Any] = dataclasses.field(default_factory=dict)

    @property
    def all_days(self) -> List[str]:
        return self.ctx.all_days

    def aligned_index(self, name: str, days: Sequence[str]) -> np.ndarray:
        return align_index_to_days(self.index_closes.get(name, []), days)


def _panel_meta(panel: pd.DataFrame) -> Dict[Tuple[str, str], Dict[str, Any]]:
    meta: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if "size" in panel.columns:
        try:
            panel = panel.copy()
            panel["size_tercile"] = fb.assign_size_tercile(panel, "size")
        except Exception:
            pass
    has_sector = "sector" in panel.columns
    has_terc = "size_tercile" in panel.columns
    for r in panel.itertuples(index=False):
        d = str(getattr(r, "date"))[:10]
        e = str(getattr(r, "entity_id"))
        meta[(d, e)] = {
            "sector": str(getattr(r, "sector")) if has_sector and pd.notna(getattr(r, "sector")) else None,
            "size_tercile": str(getattr(r, "size_tercile")) if has_terc and pd.notna(getattr(r, "size_tercile")) else None,
        }
    return meta


def _isin_entity_map(panel: pd.DataFrame) -> Dict[str, str]:
    if "isin" not in panel.columns or "entity_id" not in panel.columns:
        return {}
    sub = panel.dropna(subset=["isin", "entity_id"])
    if sub.empty:
        return {}
    modal = sub.groupby(sub["isin"].astype(str))["entity_id"].agg(lambda s: s.astype(str).mode().iloc[0])
    return {str(k): str(v) for k, v in modal.items()}


def _normalize_panel(panel: pd.DataFrame) -> pd.DataFrame:
    out = panel.copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out["entity_id"] = out["entity_id"].astype(str)
    return out


def _adv_sessions_matrix(daily_market: pd.DataFrame, ctx: Any) -> Optional[np.ndarray]:
    """Valid traded-value sessions behind each ADV cell, capped at 20.

    Mirrors ``forward_backtest._compute_adv_array``: the count is the
    number of valid ``value_inr`` sessions up to and including that row
    for the entity, capped at ``ADV_WINDOW`` (the deque length). The
    shared helper itself is unchanged (minimum 5); this engine then
    requires at least ``ENGINE_ADV_MIN_SESSIONS`` (15) of them.
    """
    if daily_market is None or len(daily_market) == 0 or "value_inr" not in daily_market.columns:
        return None
    if not getattr(ctx, "ent_to_idx", None) or not getattr(ctx, "all_days", None):
        return None
    frame = daily_market.copy()
    frame["entity_id"] = frame["entity_id"].astype(str)
    frame["date"] = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
    frame["_valid"] = np.isfinite(fb._clean_pos_np(frame["value_inr"]))
    frame = frame.sort_values(["entity_id", "date"], kind="mergesort")
    frame = frame.drop_duplicates(["entity_id", "date"], keep="last")
    frame["_count"] = (
        frame.groupby("entity_id")["_valid"].cumsum().clip(upper=float(ADV_WINDOW))
    )
    ent_inv = frame["entity_id"].map(ctx.ent_to_idx)
    day_inv = frame["date"].map(ctx.all_idx)
    keep = ent_inv.notna() & day_inv.notna()
    if not bool(keep.any()):
        return None
    mat = np.full((len(ctx.ent_to_idx), len(ctx.all_days)), np.nan, dtype=np.float64)
    mat[ent_inv[keep].astype(int).to_numpy(), day_inv[keep].astype(int).to_numpy()] = (
        frame.loc[keep, "_count"].to_numpy(dtype=np.float64)
    )
    return mat


def _value_matrix(daily_market: pd.DataFrame, ctx: Any) -> Optional[np.ndarray]:
    """Session traded value (Rs) per entity/day from ``value_inr``, or None."""
    if daily_market is None or len(daily_market) == 0 or "value_inr" not in daily_market.columns:
        return None
    if not getattr(ctx, "ent_to_idx", None) or not getattr(ctx, "all_days", None):
        return None
    frame = daily_market.copy()
    frame["entity_id"] = frame["entity_id"].astype(str)
    frame["date"] = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
    frame = frame.sort_values(["entity_id", "date"], kind="mergesort")
    frame = frame.drop_duplicates(["entity_id", "date"], keep="last")
    ent_inv = frame["entity_id"].map(ctx.ent_to_idx)
    day_inv = frame["date"].map(ctx.all_idx)
    keep = ent_inv.notna() & day_inv.notna()
    if not bool(keep.any()):
        return None
    mat = np.full((len(ctx.ent_to_idx), len(ctx.all_days)), np.nan, dtype=np.float64)
    mat[ent_inv[keep].astype(int).to_numpy(), day_inv[keep].astype(int).to_numpy()] = (
        fb._clean_pos_np(frame.loc[keep, "value_inr"])
    )
    return mat


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_index_history_parquet(
    path: Path,
    *,
    start: Optional[str] = None,
    end: Optional[str] = None,
) -> Tuple[Dict[str, List[Tuple[str, float]]], Dict[str, Any]]:
    """Load index TRI series from an index-history parquet (``--index-history``).

    Expected columns ``index_name, date, value, kind, source, proxy`` with
    names ``NIFTY 500``, ``NIFTY MIDCAP 150``, ``NIFTY SMALLCAP 250``,
    ``BSE Sensex``, ``BSE 250 SmallCap``, ``BSE IPO`` (any case). Returns
    ``(closes, meta)`` where ``closes`` is keyed by the canonical snapshot
    names (the five ``INDEX_NAMES`` plus ``NIFTY 500``) exactly like
    ``forward_backtest.load_index_closes_from_duckdb``, and ``meta`` carries
    the file path/sha256/size, per-series spans and the proxy rows found
    (e.g. BSE 250 SmallCap before 2017-12-01 = NIFTY SMALLCAP 250 proxy).
    Non-TRI rows, unknown names, duplicate (index, date) rows and missing
    series raise ``ValueError`` — the override must never silently degrade.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"index-history parquet not found: {path}")
    df = pd.read_parquet(path)
    required = {"index_name", "date", "value", "kind", "source", "proxy"}
    missing_cols = sorted(required - set(df.columns))
    if missing_cols:
        raise ValueError(
            f"index-history parquet {path} lacks columns {missing_cols}; "
            f"need {sorted(required)}")
    aliases = {name.upper(): name for name in INDEX_HISTORY_NAMES}
    dates_all = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    lo = str(start)[:10] if start else None
    hi = str(end)[:10] if end else None
    closes: Dict[str, List[Tuple[str, float]]] = {name: [] for name in INDEX_HISTORY_NAMES}
    seen: Dict[str, set] = {name: set() for name in INDEX_HISTORY_NAMES}
    kinds: Dict[str, set] = {name: set() for name in INDEX_HISTORY_NAMES}
    sources: Dict[str, set] = {name: set() for name in INDEX_HISTORY_NAMES}
    proxy_rows: Dict[str, List[Tuple[str, str]]] = {name: [] for name in INDEX_HISTORY_NAMES}
    for raw_name, d, v, kind, source, proxy in zip(
            df["index_name"], dates_all, df["value"], df["kind"], df["source"], df["proxy"]):
        key = str(raw_name).strip().upper()
        if key not in aliases:
            raise ValueError(
                f"index-history parquet {path} has unknown index {raw_name!r}; "
                f"expected names from {sorted(set(INDEX_HISTORY_NAMES))}")
        if str(kind).strip().lower() != "tri":
            raise ValueError(
                f"index-history parquet {path}: {raw_name!r} on {d} has "
                f"kind {kind!r}, expected 'tri'")
        fv = _finite(v)
        if fv is None or fv <= 0.0:
            raise ValueError(
                f"index-history parquet {path}: {raw_name!r} on {d} has "
                f"invalid value {v!r}")
        canon = aliases[key]
        if d in seen[canon]:
            raise ValueError(
                f"index-history parquet {path}: duplicate row for {canon} on {d}")
        seen[canon].add(d)
        kinds[canon].add(str(kind))
        if source is not None and not (isinstance(source, float) and math.isnan(source)):
            sources[canon].add(str(source))
        if proxy is not None and not (isinstance(proxy, float) and math.isnan(proxy)) \
                and str(proxy).strip() not in ("", "None", "nan"):
            proxy_rows[canon].append((d, str(proxy).strip()))
        if lo is not None and d < lo:
            continue
        if hi is not None and d > hi:
            continue
        closes[canon].append((d, float(fv)))
    for name in INDEX_HISTORY_NAMES:
        if not closes[name]:
            raise ValueError(
                f"index-history parquet {path} has no {'rows in range ' + str(lo) + '..' + str(hi) if lo or hi else 'rows'} "
                f"for {name}; the override must supply every index the engine loads")
        closes[name] = sorted(closes[name])
    proxies: Dict[str, Any] = {}
    for name, rows in proxy_rows.items():
        if rows:
            rows_sorted = sorted(rows)
            proxies[name] = {
                "proxy": ";".join(sorted({p for _, p in rows})),
                "first_date": rows_sorted[0][0],
                "last_date": rows_sorted[-1][0],
                "n_rows": len(rows),
            }
    meta: Dict[str, Any] = {
        "path": str(path),
        "sha256": _sha256_file(path),
        "size_bytes": path.stat().st_size,
        "n_rows": int(sum(len(v) for v in closes.values())),
        "series": {
            name: {
                "first_date": closes[name][0][0],
                "last_date": closes[name][-1][0],
                "n_rows": len(closes[name]),
                "kinds": sorted(kinds[name]),
                "sources": sorted(sources[name]),
            }
            for name in INDEX_HISTORY_NAMES
        },
        "proxies": proxies,
    }
    return closes, meta


def assert_index_history_overlap(
    snapshot_closes: Mapping[str, Sequence[Tuple[Any, Any]]],
    history_closes: Mapping[str, Sequence[Tuple[Any, Any]]],
    *,
    start: str = INDEX_OVERLAP_START,
    end: str = INDEX_OVERLAP_END,
) -> Dict[str, int]:
    """Fail loudly unless the parquet equals ``index_tri`` on common dates.

    Only dates both sources cover inside ``start..end`` are compared (the
    parquet may fill snapshot gaps); on those dates values must be exactly
    equal (INDEX_HISTORY.md: relative difference 0.0). Returns the number
    of common dates compared per index.
    """
    def _by_date(series: Sequence[Tuple[Any, Any]]) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for d, v in series or []:
            ds = str(d)[:10]
            fv = _finite(v)
            if fv is not None and start <= ds <= end:
                out[ds] = float(fv)
        return out

    counts: Dict[str, int] = {}
    problems: List[str] = []
    for name in INDEX_HISTORY_NAMES:
        snap = _by_date((snapshot_closes or {}).get(name, []))
        hist = _by_date((history_closes or {}).get(name, []))
        common = sorted(set(snap) & set(hist))
        if not common:
            problems.append(f"{name}: no common dates in {start}..{end}")
            continue
        counts[name] = len(common)
        bad = [(d, snap[d], hist[d]) for d in common if snap[d] != hist[d]]
        if bad:
            d0, s0, h0 = bad[0]
            problems.append(
                f"{name}: {len(bad)} mismatching common dates in {start}..{end} "
                f"(first {d0}: snapshot {s0!r} != index-history {h0!r})")
    if problems:
        raise ValueError(
            "index-history parquet does not match snapshot index_tri on the "
            "overlap (" + INDEX_OVERLAP_START + ".." + INDEX_OVERLAP_END + "): "
            + "; ".join(problems))
    return counts


def _index_covers_window(data: EngineData, name: str, lo: str, hi: str) -> bool:
    """True when ``name`` has data spanning the whole ``lo..hi`` window.

    Spanning means the series starts on/before ``lo``, ends on/after
    ``hi``, and has no in-window gap over ``INDEX_COVERAGE_MAX_GAP_DAYS``.
    """
    pairs = sorted(_series_by_date(_index_series_for(data, name)).items())
    if not pairs or pairs[0][0] > lo or pairs[-1][0] < hi:
        return False
    # Seed with the last date on/before the window start so a gap
    # straddling `lo` is measured, not skipped. No such date means the
    # series does not cover the window start (already excluded above,
    # kept explicit fail-closed).
    prev = None
    for d, _ in pairs:
        if d <= lo:
            prev = d
        else:
            break
    if prev is None:
        return False
    for d, _ in pairs:
        if d <= lo:
            continue
        # The first date after `hi` closes the window, so a gap straddling
        # `hi` is measured too.
        gap = (datetime.date.fromisoformat(d) - datetime.date.fromisoformat(prev)).days
        if gap > INDEX_COVERAGE_MAX_GAP_DAYS:
            return False
        prev = d
        if d >= hi:
            break
    return True


def build_engine_data_from_frames(
    panel: pd.DataFrame,
    daily_market: pd.DataFrame,
    index_closes: Mapping[str, Sequence[Tuple[Any, Any]]],
    *,
    snapshot_name: str = "synthetic",
    tax_rules: Optional[Sequence[Dict[str, Any]]] = None,
    need_atr: bool = False,
    index_history_meta: Optional[Mapping[str, Any]] = None,
    index_proxies: Optional[Mapping[str, Any]] = None,
) -> EngineData:
    """Build engine data from in-memory frames (synthetic tests, demos).

    ``index_history_meta``/``index_proxies`` (both default off) attach
    ``--index-history`` provenance to synthetic frames so verdict, ledger
    and fingerprint paths see the same fields as a parquet build.
    """
    prep = _normalize_panel(panel)
    idx: Dict[str, List[Tuple[str, float]]] = {}
    for name, pairs in (index_closes or {}).items():
        norm = [(str(d)[:10], float(v)) for d, v in pairs if _finite(v) is not None and float(v) > 0]
        idx[str(name)] = sorted(norm)
    ctx = fb._build_stage3_market_context(
        daily_market, idx, signals_df=None, need_atr=need_atr,
        need_regime_bench=True, phases=("prove",),
    )
    parts: Dict[str, Any] = {"snapshot_name": snapshot_name, "source": "frames"}
    ih_meta = dict(index_history_meta) if index_history_meta else None
    if ih_meta:
        parts["index_history"] = ih_meta.get("path")
        parts["index_history_sha256"] = ih_meta.get("sha256")
    return EngineData(
        panel=prep, ctx=ctx, index_closes=idx,
        tax_rules=list(tax_rules) if tax_rules else None,
        snapshot_name=snapshot_name,
        fingerprint_parts=parts,
        isin_to_entity=_isin_entity_map(prep),
        panel_meta=_panel_meta(prep),
        adv_sessions_mat=_adv_sessions_matrix(daily_market, ctx),
        value_mat=_value_matrix(daily_market, ctx),
        index_history_meta=ih_meta,
        index_proxies={str(k): dict(v) if isinstance(v, Mapping) else v
                       for k, v in (index_proxies or {}).items()},
    )


def _cache_path(cache_dir: Path, snapshot: Path, market_start: str = MARKET_START) -> Path:
    # Legacy builds keep the original cache filename (2020-09-01 onward);
    # extended-warmup builds get their own file so stale rows are never reused.
    if str(market_start)[:10] == MARKET_START:
        return Path(cache_dir) / f"px_{snapshot.stem}.parquet"
    return Path(cache_dir) / f"px_{snapshot.stem}_{str(market_start)[:10]}.parquet"


def _load_daily_market_cached(
    snapshot: Path, entities: Sequence[str], cache_dir: Path,
    market_start: str = MARKET_START,
) -> pd.DataFrame:
    """Daily market for panel entities; one parquet cache file per snapshot."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = _cache_path(cache_dir, snapshot, market_start)
    want = sorted(set(str(e) for e in entities))
    cached: Optional[pd.DataFrame] = None
    if path.exists() and path.stat().st_size > 0:
        try:
            cached = pd.read_parquet(path)
        except Exception:
            cached = None
    have = set(cached["entity_id"].astype(str)) if cached is not None and not cached.empty else set()
    missing = [e for e in want if e not in have]
    if cached is not None and not cached.empty and not missing:
        # A cache built from a later start must never serve an earlier build.
        cached_min = str(pd.to_datetime(cached["date"]).min())[:10]
        if cached_min > str(market_start)[:10]:
            missing = list(want)
            cached = None
    fresh: Optional[pd.DataFrame] = None
    if missing or cached is None:
        con = fb.connect_duckdb_ro(Path(snapshot))
        try:
            fresh = fb.load_daily_market_from_duckdb(
                con, missing or want, start=str(market_start)[:10], end=DATA_END
            )
        finally:
            con.close()
    if cached is None:
        combined = fresh if fresh is not None else pd.DataFrame()
    elif missing:
        combined = pd.concat([cached, fresh], ignore_index=True) if fresh is not None and not fresh.empty else cached
    else:
        combined = cached
    if missing:
        combined = combined.sort_values(["entity_id", "date"], kind="mergesort").reset_index(drop=True)
        tmp = path.with_name(path.name + ".tmp")
        combined.to_parquet(tmp, index=False)
        os.replace(tmp, path)
    return combined[combined["entity_id"].astype(str).isin(want)].reset_index(drop=True)


def build_engine_data(
    snapshot: Path,
    panel_path: Path,
    *,
    extra_feature_paths: Sequence[Path] = (),
    cache_dir: Path = DEFAULT_CACHE_DIR,
    need_atr: bool = False,
    market_start: str = MARKET_START,
    index_start: str = INDEX_START,
    index_history_path: Optional[Path] = None,
) -> EngineData:
    """Load snapshot + panel read-only, join extras PIT, build cached matrices.

    Defaults keep the legacy warm-up (market from 2020-09-01, indices from
    2019-01-01). Pass ``EARLY_MARKET_START`` / ``EARLY_INDEX_START`` for
    extended warm-up (stress phase): ADV20 and close-based SMAs are then
    valid well before 2019-07-01, subject to each index's own history.

    ``index_history_path`` (optional, default off = legacy snapshot build;
    with it off, spec hashes, the trial fingerprint, ledger rows/schema,
    locks and NAVs are unchanged): read every index series from that
    parquet instead of the
    snapshot's ``index_tri``, after asserting exact equality with the
    snapshot on the common overlap dates (2019-01-01..2026-12-04). The
    full parquet history is loaded (the legacy warm-up slices still apply
    downstream for non-extended specs); its path/sha256 go into
    ``fingerprint_parts`` so the trial fingerprint and ledger bind it.
    """
    snapshot = Path(snapshot)
    panel_path = Path(panel_path)
    if not snapshot.exists():
        raise FileNotFoundError(f"snapshot not found: {snapshot}")
    if not panel_path.exists():
        raise FileNotFoundError(f"panel not found: {panel_path}")
    raw_panel = pd.read_parquet(panel_path)
    prep = fb.prepare_forward_panel(raw_panel)
    prep = _normalize_panel(prep)
    entities = sorted(prep["entity_id"].dropna().unique().tolist())
    con = fb.connect_duckdb_ro(snapshot)
    try:
        index_closes = fb.load_index_closes_from_duckdb(con, start=str(index_start)[:10], end=DATA_END)
        tax_rules = load_tax_rules(con)
        snap_windows = _isin_windows(con)  # true px segment windows (T-307 r3)
    finally:
        con.close()
    ih_meta: Optional[Dict[str, Any]] = None
    ih_proxies: Dict[str, Any] = {}
    if index_history_path is not None:
        hist_closes, ih_meta = load_index_history_parquet(
            Path(index_history_path), end=DATA_END)
        overlap_counts = assert_index_history_overlap(index_closes, hist_closes)
        ih_meta["overlap_start"] = INDEX_OVERLAP_START
        ih_meta["overlap_end"] = INDEX_OVERLAP_END
        ih_meta["overlap_n_common"] = overlap_counts
        ih_proxies = dict(ih_meta.get("proxies") or {})
        index_closes = hist_closes
    isin_map = _isin_entity_map(prep)
    for xp in extra_feature_paths or ():
        extra = pd.read_parquet(Path(xp))
        prep = pit_join_features(prep, extra, isin_to_entity=isin_map,
                                 isin_windows=snap_windows or _panel_isin_windows(prep))
        prep = _normalize_panel(prep)
    daily = _load_daily_market_cached(snapshot, entities, Path(cache_dir), str(market_start)[:10])
    ctx = fb._build_stage3_market_context(
        daily, index_closes, signals_df=None, need_atr=need_atr,
        need_regime_bench=True, phases=("prove",),
    )
    parts: Dict[str, Any] = {
        "snapshot_name": snapshot.name,
        "snapshot_mtime": _mtime(snapshot),
        "panel": str(panel_path), "panel_mtime": _mtime(panel_path),
        "extras": [str(p) for p in (extra_feature_paths or ())],
        "cache": str(_cache_path(Path(cache_dir), snapshot, str(market_start)[:10])),
        "market_start": str(market_start)[:10], "index_start": str(index_start)[:10],
    }
    if ih_meta is not None:
        parts["index_history"] = ih_meta.get("path")
        parts["index_history_sha256"] = ih_meta.get("sha256")
        parts["index_history_mtime"] = _mtime(Path(index_history_path)) if index_history_path else None
    return EngineData(
        panel=prep, ctx=ctx, index_closes=index_closes, tax_rules=tax_rules,
        snapshot_name=snapshot.name, fingerprint_parts=parts,
        isin_to_entity=isin_map, panel_meta=_panel_meta(prep),
        adv_sessions_mat=_adv_sessions_matrix(daily, ctx),
        value_mat=_value_matrix(daily, ctx),
        index_history_meta=ih_meta,
        index_proxies=ih_proxies,
    )


def _mtime(path: Optional[Path]) -> Optional[float]:
    try:
        return round(Path(path).stat().st_mtime, 3) if path is not None else None
    except OSError:
        return None


def trial_fingerprint(data: EngineData, spec: TrialSpec) -> str:
    key = {**data.fingerprint_parts, "spec_hash": spec.spec_hash()}
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------- #
# Selection and the daily executor (full Rs 1 cr, monthly rebalance at the
# next session's open, FIFO lots, 0.15% a side, FY-netted tax)
# --------------------------------------------------------------------------- #
def _ctx_quote(data: EngineData, ent: str, day: str) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    ctx = data.ctx
    ei = ctx.ent_to_idx.get(ent)
    di = ctx.all_idx.get(day)
    if ei is None or di is None:
        return (None, None, None)
    rc, op, cl = float(ctx.raw_mat[ei, di]), float(ctx.open_mat[ei, di]), float(ctx.close_mat[ei, di])
    return (rc if rc == rc else None, op if op == op else None, cl if cl == cl else None)


def _ctx_at(data: EngineData, ent: str, day: str, which: str) -> Optional[float]:
    ctx = data.ctx
    ei = ctx.ent_to_idx.get(ent)
    di = ctx.all_idx.get(day)
    mat = getattr(ctx, which, None)
    if ei is None or di is None or mat is None:
        return None
    v = float(mat[ei, di])
    return v if v == v else None


def _adv_sessions_at(data: EngineData, ent: str, s_date: str) -> Optional[float]:
    """Valid ADV sessions behind the ADV cell at ``s_date`` (capped at 20)."""
    mat = getattr(data, "adv_sessions_mat", None)
    if mat is not None:
        ctx = data.ctx
        ei = ctx.ent_to_idx.get(ent)
        di = ctx.all_idx.get(str(s_date)[:10])
        if ei is None or di is None or mat.shape != (len(ctx.ent_to_idx), len(ctx.all_days)):
            return None
        v = float(mat[ei, di])
        return v if v == v else None
    # EngineData built without the sessions matrix cannot prove >= 15 valid
    # sessions: fail closed (no ADV, name not tradable).
    return None


def _adv_at(data: EngineData, ent: str, s_date: str) -> Optional[float]:
    """20-session ADV through the signal close (causal), via the cached matrix.

    Returns None unless at least ``ENGINE_ADV_MIN_SESSIONS`` (15) valid
    sessions back the ADV value. The shared ADV helper still uses its
    minimum of 5 (``trading_limits.ADV_MIN_SESSIONS``) for other callers.
    """
    adv = _ctx_at(data, ent, s_date, "adv_mat")
    if adv is None:
        return None
    sess = _adv_sessions_at(data, ent, s_date)
    if sess is None or sess < float(ENGINE_ADV_MIN_SESSIONS):
        return None
    return adv


def _raw_at_signal(data: EngineData, ent: str, s_date: str) -> Optional[float]:
    ctx = data.ctx
    ei = ctx.ent_to_idx.get(ent)
    if ei is None:
        return None
    pos = bisect.bisect_right(ctx.all_days, s_date) - 1
    if pos < 0:
        return None
    v = float(ctx.raw_mat[ei, pos])
    return v if v == v else None


def _close_returns(close_mat: Any) -> np.ndarray:
    """Daily close-to-close returns from a close matrix (NaN where invalid).

    ``ret[:, t] = close[:, t] / close[:, t-1] - 1`` where both closes are
    finite and > 0, else NaN. Column 0 is NaN (no previous close).
    """
    close = np.asarray(close_mat, dtype=np.float64)
    ret = np.full(close.shape, np.nan, dtype=np.float64)
    if close.ndim != 2 or close.shape[0] == 0 or close.shape[1] < 2:
        return ret
    prev = close[:, :-1]
    cur = close[:, 1:]
    valid = np.isfinite(prev) & np.isfinite(cur) & (prev > 0.0) & (cur > 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        ret[:, 1:] = np.where(valid, cur / np.where(valid, prev, 1.0) - 1.0, np.nan)
    return ret


def _corr_returns_matrix(data: EngineData) -> Optional[np.ndarray]:
    """Precomputed close-to-close returns for ``data`` (built once, cached).

    Returns are from ``ctx.close_mat`` (total-return close ``tr_close``),
    aligned to ``ctx`` rows/days. The matrix is built lazily on the first
    corr_skip selection and stored on the EngineData, so a run pays the
    build once, not once per rebalance, and default-off specs pay nothing.
    """
    ctx = getattr(data, "ctx", None)
    close = getattr(ctx, "close_mat", None)
    if close is None:
        return None
    close_arr = np.asarray(close, dtype=np.float64)
    cached = getattr(data, "corr_ret_mat", None)
    if cached is not None and np.asarray(cached).shape == close_arr.shape:
        return cached
    ret = _close_returns(close_arr)
    try:
        data.corr_ret_mat = ret  # type: ignore[attr-defined]
    except Exception:
        pass
    return ret


def _mean_pairwise_corr_with_selected(
    data: EngineData,
    ent: str,
    selected: Sequence[str],
    s_date: str,
    corr_cfg: Mapping[str, Any],
    ret_mat: Optional[np.ndarray] = None,
) -> Optional[float]:
    """Mean pairwise Pearson correlation of candidate vs already-selected names.

    Daily close-to-close returns over the last ``lookback`` return
    observations up to and including the signal date (strictly causal:
    closes after ``s_date`` are never read). A pair with fewer than
    ``min_obs`` overlapping valid returns, or with zero variance on the
    overlap, is left out of the mean; returns None when no valid pair
    remains (the caller then never skips the candidate).
    """
    if not selected:
        return None
    ctx = getattr(data, "ctx", None)
    if ctx is None:
        return None
    ent_to_idx = getattr(ctx, "ent_to_idx", {}) or {}
    ei = ent_to_idx.get(ent)
    if ei is None:
        return None
    sel_idx = [ent_to_idx[e] for e in selected if e in ent_to_idx]
    if not sel_idx:
        return None
    all_days = list(getattr(ctx, "all_days", []) or [])
    pos = bisect.bisect_right(all_days, str(s_date)[:10]) - 1
    if pos < 1:
        return None
    if ret_mat is None:
        ret_mat = _corr_returns_matrix(data)
    if ret_mat is None or ret_mat.ndim != 2:
        return None
    lookback = int(corr_cfg["lookback"])
    min_obs = int(corr_cfg["min_obs"])
    lo = max(1, pos - lookback + 1)
    cand = np.asarray(ret_mat[ei, lo:pos + 1], dtype=np.float64)
    sel = np.asarray(ret_mat[sel_idx, lo:pos + 1], dtype=np.float64)
    if cand.size == 0 or sel.size == 0:
        return None
    mask = np.isfinite(sel) & np.isfinite(cand)[None, :]
    counts = mask.sum(axis=1)
    if not bool(np.any(counts >= min_obs)):
        return None
    x = np.where(mask, cand[None, :], 0.0)
    y = np.where(mask, sel, 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        n = counts.astype(np.float64)
        sx = x.sum(axis=1)
        sy = y.sum(axis=1)
        sxx = (x * x).sum(axis=1)
        syy = (y * y).sum(axis=1)
        sxy = (x * y).sum(axis=1)
        varx = sxx - sx * sx / np.where(n == 0, np.nan, n)
        vary = syy - sy * sy / np.where(n == 0, np.nan, n)
        cov = sxy - sx * sy / np.where(n == 0, np.nan, n)
        denom = np.sqrt(varx * vary)
        valid = (counts >= min_obs) & np.isfinite(denom) & (denom > 0.0) \
            & np.isfinite(cov) & (varx > 0.0) & (vary > 0.0)
        if not bool(np.any(valid)):
            return None
        corrs = np.clip(cov[valid] / denom[valid], -1.0, 1.0)
    return float(np.mean(corrs)) if corrs.size else None


def _corr_would_skip(
    data: EngineData,
    ent: str,
    selected: Sequence[str],
    s_date: str,
    corr_cfg: Optional[Mapping[str, Any]],
    ret_mat: Optional[np.ndarray] = None,
) -> bool:
    """True when the mean correlation with ``selected`` exceeds the cap."""
    if not corr_cfg or not selected:
        return False
    mean_corr = _mean_pairwise_corr_with_selected(data, ent, selected, s_date, corr_cfg, ret_mat)
    return mean_corr is not None and mean_corr > float(corr_cfg["max_mean_corr"])


def _select(
    spec: TrialSpec,
    data: EngineData,
    s_date: str,
    ranked: Sequence[Tuple[str, float]],
    vetoed: frozenset,
    held: frozenset,
    open_nav: float,
    gross_scale: float,
    excluded: frozenset = frozenset(),
) -> Tuple[Dict[str, float], Dict[str, Any]]:
    """Pick up to n_stocks names and target values (ADV-capped) for one signal."""
    diag: Dict[str, Any] = {"vetoed": 0, "adv_reject": 0, "penny_reject": 0, "adv_capped": 0,
                            "sector_capped": 0, "corr_skipped": 0, "corr_skipped_names": [],
                            "sessions_needed": [], "selected": []}
    rank_of = {ent: i + 1 for i, (ent, _) in enumerate(ranked)}
    if spec.rank_buffer:
        retained = [e for e, _ in ranked if e in held and rank_of[e] <= int(spec.rank_buffer)]
        fresh = [e for e, _ in ranked if e not in held]
        stream = retained + fresh
    else:
        stream = [e for e, _ in ranked]
    sector_cap_n = int(spec.sector_cap["max_per_sector"]) if getattr(spec, "sector_cap", None) else None
    corr_cfg = getattr(spec, "corr_skip", None)
    # Built once per EngineData on the first corr-enabled selection; reused
    # for every later rebalance (and by the fast placebo path via _select).
    corr_ret_mat = _corr_returns_matrix(data) if corr_cfg else None
    sector_counts: Dict[str, int] = {}
    chosen: List[Tuple[str, float, float]] = []  # (ent, adv, vol20)
    chosen_names: List[str] = []
    for ent in stream:
        if len(chosen) >= int(spec.n_stocks):
            break
        if ent in excluded:
            continue
        if ent in vetoed:
            diag["vetoed"] += 1
            continue
        adv = _adv_at(data, ent, s_date)
        if adv is None or adv < ADV_MIN_INR:
            diag["adv_reject"] += 1
            continue
        raw = _raw_at_signal(data, ent, s_date)
        if raw is None or raw < PENNY_PRICE_INR:
            diag["penny_reject"] += 1
            continue
        # Ordering with sector_cap: the sector cap is checked first, then
        # correlation. A name skipped by either rule backfills from the next
        # ranked name and consumes neither a book slot nor a sector slot
        # (sector_counts counts selected names only, incremented below once
        # the candidate is actually chosen).
        sec_key: Optional[str] = None
        if sector_cap_n is not None:
            meta = data.panel_meta.get((str(s_date)[:10], ent)) or {}
            sec_key = str(meta.get("sector")) if meta.get("sector") else f"__ent__:{ent}"
            if sector_counts.get(sec_key, 0) >= sector_cap_n:
                diag["sector_capped"] += 1
                continue
        if corr_cfg and chosen_names and _corr_would_skip(
                data, ent, chosen_names, s_date, corr_cfg, corr_ret_mat):
            diag["corr_skipped"] += 1
            diag["corr_skipped_names"].append(ent)
            continue
        if sector_cap_n is not None and sec_key is not None:
            sector_counts[sec_key] = sector_counts.get(sec_key, 0) + 1
        vol = 1.0
        if spec.weighting == "inv_vol":
            vol = fb._causal_entity_vol_20d(ent, s_date, data.ctx.all_days, data.ctx)
        chosen.append((ent, float(adv), float(vol)))
        chosen_names.append(ent)
    diag["selected"] = [c[0] for c in chosen]
    if not chosen or open_nav <= 0.0:
        return {}, diag
    if spec.weighting == "inv_vol":
        weights = fb._compute_inv_vol_weights([c[2] for c in chosen], 1.0, int(spec.n_stocks))
    else:
        weights = [1.0 / float(spec.n_stocks)] * len(chosen)
    desired: Dict[str, float] = {}
    for (ent, adv, _), w in zip(chosen, weights):
        tgt = open_nav * float(w) * float(gross_scale)
        cap = ADV_CAP_FRACTION * adv
        if tgt > cap:
            diag["adv_capped"] += 1
            tgt = cap
        if tgt > 0.0:
            desired[ent] = tgt
            per_day = DAILY_BUILD_FRACTION * adv
            diag["sessions_needed"].append(int(math.ceil(tgt / per_day)) if per_day > 0 else BUILD_SESSIONS_MAX)
    return desired, diag


def _sector_key(data: EngineData, s_date: str, ent: str) -> str:
    meta = data.panel_meta.get((str(s_date)[:10], ent)) or {}
    return str(meta.get("sector")) if meta.get("sector") else f"__ent__:{ent}"


def _sleeve_eligible_stream(
    spec: TrialSpec, data: EngineData, s_date: str, sleeve: Mapping[str, Any],
    ranked: Sequence[Tuple[str, float]], vetoed: frozenset, held: frozenset,
    excluded: frozenset, diag: Dict[str, Any],
) -> List[Tuple[str, float, float]]:
    """Ordered (ent, adv, vol20) candidates passing veto/ADV/price/sector(*per sleeve*).

    Mirrors ``_select``'s tests and rank-buffer stream order, but scans the
    whole ranked stream (diag counts therefore cover the full scan) so the
    under-15 fill can draw later candidates from the same sleeve.
    """
    weighting = sleeve.get("weighting") or spec.weighting
    rank_buffer = int(sleeve.get("rank_buffer", 0)) or int(spec.rank_buffer or 0)
    if rank_buffer:
        rank_of = {ent: i + 1 for i, (ent, _) in enumerate(ranked)}
        stream = ([e for e, _ in ranked if e in held and rank_of[e] <= rank_buffer]
                  + [e for e, _ in ranked if e not in held])
    else:
        stream = [e for e, _ in ranked]
    sector_cap_n = int(spec.sector_cap["max_per_sector"]) if getattr(spec, "sector_cap", None) else None
    sector_counts: Dict[str, int] = {}
    out: List[Tuple[str, float, float]] = []
    for ent in stream:
        if ent in excluded:
            continue
        if ent in vetoed:
            diag["vetoed"] += 1
            continue
        adv = _adv_at(data, ent, s_date)
        if adv is None or adv < ADV_MIN_INR:
            diag["adv_reject"] += 1
            continue
        raw = _raw_at_signal(data, ent, s_date)
        if raw is None or raw < PENNY_PRICE_INR:
            diag["penny_reject"] += 1
            continue
        if sector_cap_n is not None:
            sec_key = _sector_key(data, s_date, ent)
            if sector_counts.get(sec_key, 0) >= sector_cap_n:
                diag["sector_capped"] += 1
                continue
            sector_counts[sec_key] = sector_counts.get(sec_key, 0) + 1
        vol = 1.0
        if weighting == "inv_vol":
            vol = fb._causal_entity_vol_20d(ent, s_date, data.ctx.all_days, data.ctx)
        out.append((ent, float(adv), float(vol)))
    return out


def _sleeve_within_weights(
    spec: TrialSpec, sleeve: Mapping[str, Any], membership: Sequence[Tuple[str, float, float]]
) -> Dict[str, float]:
    """Within-sleeve weights for one membership (slots beyond n_stocks stay cash).

    Equal: ``1/n_stocks`` per name. Inv-vol: the capped helper at
    ``top_n=n_stocks`` (sum ``len/n_stocks``). When a membership is expanded
    past n_stocks by the under-15 fill, weights are rescaled so the sleeve
    still sums to 1 (its capital spreads over the enlarged membership).
    """
    n = len(membership)
    if n == 0:
        return {}
    top = int(sleeve["n_stocks"])
    weighting = sleeve.get("weighting") or spec.weighting
    if weighting == "inv_vol":
        ws = fb._compute_inv_vol_weights([c[2] for c in membership], 1.0, top)
        if n > top:
            ws = [float(w) * float(top) / float(n) for w in ws]
    else:
        w = (1.0 / float(top)) if n <= top else (1.0 / float(n))
        ws = [w] * n
    return {ent: float(w) for (ent, _, _), w in zip(membership, ws)}


def _select_sleeves(
    spec: TrialSpec, data: EngineData, s_date: str,
    ranked_per_sleeve: Sequence[Sequence[Tuple[str, float]]],
    veto_per_sleeve: Sequence[frozenset],
    held: frozenset, open_nav: float, gross_scale: float,
    excluded: frozenset = frozenset(),
) -> Tuple[Dict[str, float], Dict[str, Any], Dict[str, Any]]:
    """Engine v4 merged selection: each sleeve picks its own names, capital split.

    Method (deterministic): per sleeve take its first ``n_stocks`` eligible
    candidates (own filters/vetoes already applied in the ranking; ADV
    >= Rs 50 lakh with 15 sessions, price >= Rs 10 here). A name in two
    sleeves gets the sum of the sleeve contributions
    ``sleeve_weight * within_weight``. If the merged book has <15 unique
    names, fill in order from the largest-weight sleeve's remaining eligible
    candidates (combined sector cap respected) until 15 or candidates run
    out; that sleeve's within-weights rescale over its enlarged membership
    so its capital share is unchanged. If merged >30 names, keep the 30
    largest combined raw weights (tie entity asc), drop the rest from every
    membership, and rescale kept raw weights proportionally to the pre-trim
    total. The combined target is then ADV-capped once (10% of ADV20) per
    name. A top-level ``sector_cap`` also caps the merged book: sleeves are
    processed largest-weight first and excess memberships are removed.

    ``corr_skip`` (when set) applies **within each sleeve's own selection**
    only: while building a sleeve's membership it walks that sleeve's
    eligible list in order and compares each candidate with the names
    already chosen *in that sleeve* (never with other sleeves' names, so a
    name skipped in one sleeve may still be chosen by another). The
    per-sleeve sector cap inside the eligible stream is checked first,
    then correlation; the merged-book sector cap above still applies
    afterwards. The under-15 fill likewise checks correlation against the
    filler sleeve's current membership.
    """
    sleeves = list(spec.sleeves or [])
    diag: Dict[str, Any] = {"vetoed": 0, "adv_reject": 0, "penny_reject": 0, "adv_capped": 0,
                            "sector_capped": 0, "corr_skipped": 0, "corr_skipped_names": [],
                            "sessions_needed": [], "selected": []}
    corr_cfg = getattr(spec, "corr_skip", None)
    corr_ret_mat = _corr_returns_matrix(data) if corr_cfg else None
    has_event_sleeve = any(_is_event_sleeve(s) for s in sleeves)
    eligible_lists: List[List[Tuple[str, float, float]]] = []
    memberships: List[List[Tuple[str, float, float]]] = []
    adv_by_ent: Dict[str, float] = {}
    for i, sleeve in enumerate(sleeves):
        if _is_event_sleeve(sleeve):
            # Event sleeves select nothing at month-end (daily entries only);
            # their membership/within-weights stay empty here.
            eligible_lists.append([])
            memberships.append([])
            continue
        ranked_i = list(ranked_per_sleeve[i]) if i < len(ranked_per_sleeve) else []
        veto_i = frozenset(veto_per_sleeve[i]) if i < len(veto_per_sleeve) else frozenset()
        elig = _sleeve_eligible_stream(spec, data, s_date, sleeve, ranked_i, veto_i,
                                       held, excluded, diag)
        eligible_lists.append(elig)
        if corr_cfg:
            mem: List[Tuple[str, float, float]] = []
            for cand in elig:
                if len(mem) >= int(sleeve["n_stocks"]):
                    break
                if mem and _corr_would_skip(
                        data, cand[0], [c[0] for c in mem], s_date, corr_cfg, corr_ret_mat):
                    diag["corr_skipped"] += 1
                    diag["corr_skipped_names"].append(cand[0])
                    continue
                mem.append(cand)
            memberships.append(mem)
        else:
            memberships.append(list(elig[:int(sleeve["n_stocks"])]))
        for ent, adv, _vol in elig:
            adv_by_ent.setdefault(ent, float(adv))

    def _unique(mem: Sequence[Sequence[Tuple[str, float, float]]]) -> set:
        return {ent for m in mem for ent, _, _ in m}

    # Combined sector cap (merged book), largest sleeve first.
    if getattr(spec, "sector_cap", None):
        cap_n = int(spec.sector_cap["max_per_sector"])
        order = sorted(range(len(sleeves)), key=lambda i: (-float(sleeves[i]["weight"]), i))
        kept_unique: set = set()
        sec_counts: Dict[str, int] = {}
        removed = 0
        for i in order:
            new_mem: List[Tuple[str, float, float]] = []
            for cand in memberships[i]:
                ent = cand[0]
                if ent in kept_unique:
                    new_mem.append(cand)
                    continue
                key = _sector_key(data, s_date, ent)
                if sec_counts.get(key, 0) >= cap_n:
                    removed += 1
                    continue
                sec_counts[key] = sec_counts.get(key, 0) + 1
                kept_unique.add(ent)
                new_mem.append(cand)
            memberships[i] = new_mem
        diag["sector_capped"] += int(removed)

    unique = _unique(memberships)
    fill_names: List[str] = []
    filler_idx: Optional[int] = None
    # With an event sleeve the score sleeves keep their own n_stocks (P9c:
    # a 10-name monthly sleeve must not be filled to 15); the 15-name floor
    # below applies only to score-only sleeve books, exactly as before.
    if sleeves and not has_event_sleeve and len(unique) < 15:
        filler_idx = 0
        for i in range(1, len(sleeves)):
            if float(sleeves[i]["weight"]) > float(sleeves[filler_idx]["weight"]):
                filler_idx = i
        cap_n2 = int(spec.sector_cap["max_per_sector"]) if getattr(spec, "sector_cap", None) else None
        sec_counts2: Dict[str, int] = {}
        if cap_n2 is not None:
            for ent in unique:
                k = _sector_key(data, s_date, ent)
                sec_counts2[k] = sec_counts2.get(k, 0) + 1
        member_set = {c[0] for c in memberships[filler_idx]} if filler_idx is not None else set()
        for cand in eligible_lists[filler_idx] if filler_idx is not None else []:
            if len(unique) >= 15:
                break
            ent = cand[0]
            if ent in unique or ent in member_set:
                continue
            if cap_n2 is not None:
                k = _sector_key(data, s_date, ent)
                if sec_counts2.get(k, 0) >= cap_n2:
                    diag["sector_capped"] += 1
                    continue
            # corr_skip within the filler sleeve (sector cap checked first):
            # compare against the filler sleeve's current membership only.
            if corr_cfg and _corr_would_skip(
                    data, ent, [c[0] for c in memberships[filler_idx]],
                    s_date, corr_cfg, corr_ret_mat):
                diag["corr_skipped"] += 1
                diag["corr_skipped_names"].append(ent)
                continue
            if cap_n2 is not None:
                sec_counts2[k] = sec_counts2.get(k, 0) + 1
            memberships[filler_idx].append(cand)
            member_set.add(ent)
            unique.add(ent)
            fill_names.append(ent)

    def _raw_weights(mem: List[List[Tuple[str, float, float]]]):
        contribs: List[Dict[str, float]] = []
        combined: Dict[str, float] = {}
        for i, sleeve in enumerate(sleeves):
            within = _sleeve_within_weights(spec, sleeve, mem[i])
            contrib = {ent: float(sleeve["weight"]) * float(w) for ent, w in within.items()}
            contribs.append(contrib)
            for ent, v in contrib.items():
                combined[ent] = combined.get(ent, 0.0) + float(v)
        return contribs, combined

    contribs, combined_raw = _raw_weights(memberships)
    trimmed_names: List[str] = []
    trim_rescale = 1.0
    if len(unique) > 30:
        pre_total = float(sum(combined_raw.values()))
        keep = sorted(unique, key=lambda e: (-float(combined_raw.get(e, 0.0)), e))[:30]
        keep_set = set(keep)
        trimmed_names = sorted(unique - keep_set)
        memberships = [[c for c in m if c[0] in keep_set] for m in memberships]
        contribs, combined_raw = _raw_weights(memberships)
        kept_total = float(sum(combined_raw.values()))
        if kept_total > 0.0 and pre_total > 0.0:
            trim_rescale = pre_total / kept_total
            combined_raw = {e: float(v) * trim_rescale for e, v in combined_raw.items()}
            contribs = [{e: float(v) * trim_rescale for e, v in c.items()} for c in contribs]
        unique = keep_set

    desired: Dict[str, float] = {}
    if combined_raw and open_nav > 0.0:
        for ent in sorted(combined_raw, key=lambda e: (-float(combined_raw[e]), e)):
            adv = adv_by_ent.get(ent)
            if adv is None:
                continue
            tgt = open_nav * float(combined_raw[ent]) * float(gross_scale)
            cap = ADV_CAP_FRACTION * float(adv)
            if tgt > cap:
                diag["adv_capped"] += 1
                tgt = cap
            if tgt > 0.0:
                desired[ent] = float(tgt)
                per_day = DAILY_BUILD_FRACTION * float(adv)
                diag["sessions_needed"].append(
                    int(math.ceil(tgt / per_day)) if per_day > 0 else BUILD_SESSIONS_MAX)
    diag["selected"] = list(desired.keys())
    member_counts: Dict[str, int] = {}
    for m in memberships:
        for ent, _, _ in m:
            member_counts[ent] = member_counts.get(ent, 0) + 1
    info: Dict[str, Any] = {
        "per_sleeve": [
            {
                "index": i, "weight": float(sleeves[i]["weight"]),
                "n_stocks": (int(sleeves[i]["n_stocks"])
                             if sleeves[i].get("n_stocks") is not None else None),
                "names": [c[0] for c in memberships[i]],
                "raw_contrib": dict(contribs[i]),
                "target_contrib_inr": {e: open_nav * float(v) * float(gross_scale)
                                       for e, v in contribs[i].items()},
            }
            for i in range(len(sleeves))
        ],
        "combined_weights": dict(combined_raw),
        "unique_count": int(len(unique)),
        "overlap_names": sorted(e for e, c in member_counts.items() if c >= 2),
        "fill_applied": bool(fill_names),
        "filler_sleeve": filler_idx if fill_names else None,
        "fill_names": list(fill_names),
        "trimmed_names": list(trimmed_names),
        "trim_rescale": float(trim_rescale),
    }
    return desired, diag, info


def _ranked_for_signal(
    panel: pd.DataFrame,
    score: Sequence[Tuple[str, int, float]],
    filters: Sequence[Mapping[str, Any]],
    vetoes: Sequence[Mapping[str, Any]],
    spec: TrialSpec,
) -> Tuple[Dict[str, List[Tuple[str, float]]], Dict[str, frozenset], pd.Series]:
    """Ranked/vetoed names per date for one score+filter+veto set."""
    cols = tuple(col for col, _, _ in score)
    weights = tuple(float(sign) * float(wt) for _, sign, wt in score)
    for c in cols:
        reject_future_outcome_column(c, "score")
    for rules, where in ((filters, "filter"), (vetoes, "veto")):
        for r in rules or []:
            reject_future_outcome_column(r["column"], where)
    missing = [c for c in cols if c not in panel.columns]
    if missing:
        raise KeyError(f"panel lacks score column(s) {missing}; spec={spec.spec_hash()}")
    scores = fb.compute_composite_score(panel, cols, weights)
    filt = eval_rule_mask(panel, filters)
    work = panel.assign(_score=scores, _filt=filt)
    ranked_by_date: Dict[str, List[Tuple[str, float]]] = {}
    veto_by_date: Dict[str, frozenset] = {}
    for s_date, g in work.groupby("date", sort=True):
        g = g[g["_filt"] & g["_score"].notna()]
        if g.empty:
            ranked_by_date[str(s_date)] = []
            veto_by_date[str(s_date)] = frozenset()
            continue
        veto_mask = eval_rule_mask(g, vetoes) if vetoes else pd.Series(True, index=g.index)
        veto_by_date[str(s_date)] = frozenset(g.loc[~veto_mask, "entity_id"].astype(str))
        gg = g.sort_values(["_score", "entity_id"], ascending=[False, True], kind="mergesort")
        ranked_by_date[str(s_date)] = [(str(e), float(s)) for e, s in zip(gg["entity_id"], gg["_score"])]
    return ranked_by_date, veto_by_date, scores


def _prepare_signals(
    spec: TrialSpec, data: EngineData
) -> Tuple[Any, Any, Any]:
    """Per-signal-date ranked eligible names (score desc, entity asc on ties).

    Plain specs return ``(ranked_by_date, veto_by_date, scores)`` dicts/Series
    as before. Sleeve specs (engine v4) return lists with one ranked/veto
    dict per sleeve (and one score Series per sleeve); ``_run_book``,
    ``_fast_placebo_nav`` and ``compute_placebos`` accept both shapes.
    """
    # Refuse future-outcome columns again here (defence in depth: TrialSpec
    # already rejects them at construction).
    if spec.sleeves is not None:
        ranked_list: List[Dict[str, List[Tuple[str, float]]]] = []
        veto_list: List[Dict[str, frozenset]] = []
        scores_list: List[pd.Series] = []
        for s in spec.sleeves:
            if _is_event_sleeve(s):
                ranked_list.append({})
                veto_list.append({})
                scores_list.append(pd.Series(dtype=float))
                continue
            r, v, sc = _ranked_for_signal(data.panel, s["score"], s["filters"], s["vetoes"], spec)
            ranked_list.append(r)
            veto_list.append(v)
            scores_list.append(sc)
        return ranked_list, veto_list, scores_list
    for c in spec.score_cols:
        reject_future_outcome_column(c, "score")
    for rules, where in ((spec.filters, "filter"), (spec.vetoes, "veto")):
        for r in rules or []:
            reject_future_outcome_column(r["column"], where)
    return _ranked_for_signal(data.panel, spec.score, spec.filters, spec.vetoes, spec)


def _index_series_for(data: EngineData, canon_name: str) -> List[Tuple[str, float]]:
    """Index TRI pairs for a canonical name (case-insensitive fallback)."""
    closes = getattr(data, "index_closes", {}) or {}
    if canon_name in closes:
        return closes[canon_name]
    for k, v in closes.items():
        if str(k).strip().lower() == str(canon_name).strip().lower():
            return v
    return []


def _series_by_date(
    series: Sequence[Tuple[Any, Any]],
) -> Dict[str, float]:
    """Finite positive levels by date (last wins, as in alignment)."""
    by_date: Dict[str, float] = {}
    for d, v in series or []:
        fv = _finite(v)
        if fv is not None and fv > 0.0:
            by_date[str(d)[:10]] = fv
    return by_date


def _composite_index_series(
    member_series: Sequence[Sequence[Tuple[Any, Any]]],
) -> List[Tuple[str, float]]:
    """Equal-weight daily-rebalanced composite of member TRI series.

    Only dates where every member has a value enter the composite, in
    date order. The level is 1.0 on the first such date; each later kept
    date multiplies by ``1 + mean(member returns since the previous kept
    date)``. A date dropped because a member is missing contributes no
    return that day — the next kept date's return spans the gap for every
    member, never an average over the members present.
    """
    dicts = [_series_by_date(s) for s in (member_series or [])]
    if not dicts:
        return []
    common = sorted(set(dicts[0]).intersection(*(set(d) for d in dicts[1:])))
    if not common:
        return []
    level = 1.0
    out: List[Tuple[str, float]] = [(common[0], level)]
    prev = common[0]
    for day in common[1:]:
        rets = [float(d[day]) / float(d[prev]) - 1.0 for d in dicts]
        level *= 1.0 + sum(rets) / len(rets)
        out.append((day, level))
        prev = day
    return out


def _index_gate_values(
    data: EngineData, index_value: Any, all_days: Sequence[str],
) -> np.ndarray:
    """Gate input levels on ``all_days`` for a string or list gate index.

    A string keeps today's path exactly (the member series aligned to the
    trading days). A list first builds the composite series (see
    ``_composite_index_series``) from every member via
    ``_index_series_for``, then aligns that composite the same way, so
    timing/warm-up handling downstream is unchanged and causal.
    """
    if isinstance(index_value, (list, tuple)):
        members = [_index_series_for(data, str(n)) for n in index_value]
        return align_index_to_days(_composite_index_series(members), all_days)
    return align_index_to_days(
        _index_series_for(data, str(index_value)), all_days)


def _run_book(
    spec: TrialSpec,
    data: EngineData,
    ranked_by_date: Any,
    veto_by_date: Any,
    *,
    window_override: Optional[Tuple[str, str]] = None,
    locks_dir: Path = DEFAULT_LOCK_DIR,
    live_looks: Path = DEFAULT_LIVE_LOOKS,
    today: Optional[Any] = None,
) -> Dict[str, Any]:
    """Daily FIFO executor: after-tax and pre-tax NAVs on one trade path."""
    lo, hi = tuple(window_override) if window_override is not None else run_window(spec)
    lo, hi = str(lo)[:10], str(hi)[:10]
    extended_warmup = spec_needs_extended_warmup(spec)
    if spec.phase in ("stress", "holdout") and (
            not data.ctx.all_days or data.ctx.all_days[0] > lo):
        _need = ("market_start=HOLDOUT_MARKET_START and "
                 "index_start=HOLDOUT_INDEX_START" if spec.phase == "holdout"
                 else "market_start=EARLY_MARKET_START "
                      "and index_start=EARLY_INDEX_START")
        raise ValueError(
            f"phase={spec.phase!r} needs engine data built from the early market start "
            f"(ctx starts {data.ctx.all_days[0] if data.ctx.all_days else None!r}, "
            f"{spec.phase} window starts {lo}); build with {_need}"
        )
    staged = bool(getattr(spec, "execution", None))
    exec_participation = float(spec.execution["participation"]) if staged else 0.0
    exec_max_sessions = int(spec.execution["max_sessions"]) if staged else 0
    ctx = data.ctx
    days = [d for d in ctx.all_days if lo <= d <= hi]
    if len(days) < 2:
        raise ValueError(f"insufficient trading days in window {lo}..{hi}: {len(days)}")
    if spec.cash_rule == "drawdown" and (spec.dd_brake_start is None or spec.dd_brake_full is None):
        raise ValueError("cash_rule='drawdown' needs dd_brake_start and dd_brake_full")
    # Blind-period guard (rule 7): cheap window validation above runs first
    # so an invalid window never spends the look; check+append then run
    # atomically under the looks lock, before any outcome is computed.
    if _blind_overlaps(lo, hi):
        with _LiveLooksLock(Path(live_looks)):
            for _bp in check_blind_guard(spec, (lo, hi), Path(locks_dir),
                                         Path(live_looks), today=today):
                log_blind_look(spec, (lo, hi), _bp, Path(live_looks))
    has_stop = bool(spec.stop_rule)
    stop_ns = type("StopNs", (), {
        "trailing_stop_pct": (spec.stop_rule or {}).get("pct"),
        "trailing_stop_atr_mult": (spec.stop_rule or {}).get("atr_mult"),
    })()
    sleeve_mode = bool(getattr(spec, "sleeves", None))
    exec_by_day: Dict[str, str] = {}
    _all_signal_dates = (
        sorted({d for rd in ranked_by_date for d in rd}) if sleeve_mode
        else sorted(ranked_by_date)
    )
    for s_date in _all_signal_dates:
        pos = bisect.bisect_right(days, s_date)
        if pos < len(days):
            exec_by_day[days[pos]] = s_date
    tax = FiscalYearTax(data.tax_rules)
    cash_at = CAPITAL_INR
    cash_pt = CAPITAL_INR
    lots: Dict[str, List[Dict[str, Any]]] = {}
    stale: Dict[str, float] = {}
    pos_peak: Dict[str, float] = {}
    pending_stops: set = set()
    entity_pnl: Dict[str, float] = {}
    entity_meta: Dict[str, Dict[str, Any]] = {}
    total_costs = 0.0
    total_taxes = 0.0
    trades = 0
    counts = {"vetoed": 0, "adv_reject": 0, "penny_reject": 0, "adv_capped": 0,
              "sector_capped": 0, "corr_skipped": 0}
    corr_skipped_names: List[str] = []
    sessions_needed: List[int] = []
    exec_scales: Dict[str, float] = {}
    regime_bear_rebalances = 0
    brake_scaled_rebalances = 0
    stopped_out = 0
    nav_at_list: List[float] = []
    nav_pt_list: List[float] = []
    cash_share_list: List[float] = []
    dd_by_day: Dict[str, float] = {}
    peak_nav = CAPITAL_INR
    gross_log: List[float] = []

    # --- Engine v2 daily rules (T-289): evaluated at close, traded next open.
    v2_daily_on = bool(spec.index_gate or spec.breadth_gate or spec.dd_brake_daily or spec.vol_target)
    index_on_by_day: Dict[str, bool] = {}
    if spec.index_gate:
        _vals = _index_gate_values(data, spec.index_gate["index"], ctx.all_days)
        _reentry = spec.index_gate.get("reentry_sma_days")
        if extended_warmup:
            _states = _index_gate_states(
                _vals, int(spec.index_gate["sma_days"]), int(spec.index_gate["confirm_days"]),
                int(_reentry) if _reentry is not None else None)
        else:
            # Legacy warm-up: the SMA window counts only sessions from
            # LEGACY_MARKET_START, as with the original 2020-09-01 cache, even
            # when EngineData was built from the early start. Stored trials
            # (e.g. W3-0077) therefore reproduce unchanged by default.
            _pos0 = bisect.bisect_left(ctx.all_days, LEGACY_MARKET_START)
            _states = [True] * _pos0 + _index_gate_states(
                _vals[_pos0:], int(spec.index_gate["sma_days"]),
                int(spec.index_gate["confirm_days"]),
                int(_reentry) if _reentry is not None else None)
        index_on_by_day = dict(zip(ctx.all_days, _states))
    breadth_share_by_day: Dict[str, float] = {}
    if spec.breadth_gate:
        breadth_share_by_day = _daily_breadth_share_by_day(
            data, int(spec.breadth_gate["sma_days"]), days,
            start_day=None if extended_warmup else LEGACY_MARKET_START)
    brake_daily = _DailyBrake(spec.dd_brake_daily) if spec.dd_brake_daily else None
    pending_scale: Optional[float] = None
    pending_changed: List[str] = []
    prev_components: Dict[str, float] = {}
    br_on = True
    last_target_weights: Dict[str, float] = {}
    last_signal_date: Optional[str] = None
    daily_log: List[Dict[str, Any]] = []
    daily_scale_by_day: Dict[str, float] = {}
    v2_rule_stats: Dict[str, Dict[str, int]] = {
        r: {"trades": 0, "events": 0, "off_days": 0}
        for r in ("index_gate", "breadth_gate", "dd_brake_daily", "vol_target")
    }
    deferred_sells = 0
    traded_value = 0.0
    no_holdings_days = 0

    # --- Engine v3 staged execution (T-291) state.
    # Cap choice (documented): a slice traded at day t's open is capped by
    # participation x the PREVIOUS session's traded value (`value_inr`),
    # because day t's traded value does not exist yet at the open. Falls
    # back to the previous session's ADV20 when no value matrix is present.
    pending_orders: Dict[str, Dict[str, Any]] = {}
    order_records: List[Dict[str, Any]] = []
    cancelled_orders = 0
    bench_dates_local: List[str] = list(getattr(ctx, "bench_dates", []) or [])
    bench_vals_local: List[float] = list(getattr(ctx, "bench_vals", []) or [])
    if not extended_warmup and bench_dates_local:
        _keep_b = [i for i, d in enumerate(bench_dates_local) if str(d)[:10] >= LEGACY_INDEX_START]
        bench_dates_local = [bench_dates_local[i] for i in _keep_b]
        bench_vals_local = [bench_vals_local[i] for i in _keep_b]

    # --- Engine v4 sleeves (T-292) attribution state (inactive when off).
    # Method: a holding's value/P&L splits across sleeves pro-rata to each
    # sleeve's raw target-weight contribution for that name at the most
    # recent selection containing it (current shares for daily MTM, last
    # known shares for realised P&L at sale). Names held outside any current
    # membership (tax-deferred, staged remainders) feed "unattributed".
    _n_sleeves = len(spec.sleeves) if sleeve_mode else 0
    sleeve_pnl_inr: List[float] = [0.0] * _n_sleeves
    sleeve_unattributed_pnl_inr = 0.0
    sleeve_current_shares: Dict[str, Dict[int, float]] = {}
    sleeve_last_shares: Dict[str, Dict[int, float]] = {}
    sleeve_daily_values: List[List[float]] = [[] for _ in range(_n_sleeves)]
    sleeve_rebalances: List[Dict[str, Any]] = []
    sleeve_names_ever: List[set] = [set() for _ in range(_n_sleeves)]

    # --- Event-triggered sleeves (P9c): inactive unless a sleeve has "event".
    # event_states is keyed by sleeve index. Positions are conceptual (open
    # from entry session until the exit session's open, gate sales aside);
    # lots stay merged with the score sleeves (separate sub-positions summed
    # into one holding, FIFO across the merged lots).
    event_states: Dict[int, Dict[str, Any]] = {}
    if sleeve_mode:
        _panel_dates_ev = (
            sorted({str(d)[:10] for d in data.panel["date"]}) if len(data.panel) else []
        )
        for _si_ev, _sl_ev in enumerate(spec.sleeves or []):
            if _is_event_sleeve(_sl_ev):
                _cfg_ev = dict(_sl_ev["event"])
                if _cfg_ev.get("mode") == "season_batch":
                    _sched_ev, _seasons_ev = _load_season_batch_schedule(_cfg_ev, ctx.all_days)
                    _season_by_entry_ev: Dict[str, List[Dict[str, Any]]] = {}
                    for _meta_ev in _seasons_ev:
                        _season_by_entry_ev.setdefault(str(_meta_ev["entry_day"]), []).append(_meta_ev)
                else:
                    _sched_ev = _load_event_schedule(_cfg_ev, ctx.all_days)
                    _season_by_entry_ev = {}
                event_states[_si_ev] = {
                    "cfg": _cfg_ev,
                    "schedule": _sched_ev,
                    "season_by_entry": _season_by_entry_ev,
                    "positions": {},
                    "events_seen": 0, "qualified": 0, "entered": 0,
                    "skipped_max_positions": 0, "skipped_gate": 0,
                    "skipped_ineligible": 0, "skipped_already_held": 0,
                    "seasons_seen": 0, "batches_entered": 0, "batches_skipped": 0,
                    "exits_expiry": 0, "exits_replacement": 0,
                    "ranked_counts": [], "season_log": [],
                    "daily_counts": [], "rebalance_log": [],
                }
    event_active = bool(event_states)
    _event_ctx: Dict[str, Any] = {"changed": False, "stopped": set()}
    last_monthly_weights: Dict[str, float] = {}

    def _exec_px(ent: str, day: str) -> Optional[float]:
        _, op, cl = _ctx_quote(data, ent, day)
        return op or cl

    def _sell_fifo(ent: str, qty: float, price: float, day: str) -> None:
        nonlocal cash_at, cash_pt, total_costs, total_taxes, trades, traded_value
        nonlocal sleeve_unattributed_pnl_inr
        tranches = lots.get(ent, [])
        if not tranches or qty <= 0.0 or price <= 0.0:
            return
        rem = min(qty, sum(t["qty"] for t in tranches))
        proceeds = rem * price
        fee = proceeds * HALF_COST
        sell_d = tl._d(day)
        st_gain = lt_gain = principal = 0.0
        kept: List[Dict[str, Any]] = []
        for tr in tranches:
            if rem <= 1e-12:
                kept.append(tr)
                continue
            take = min(rem, tr["qty"])
            gain = take * (price - tr["buy_price"])
            principal += take * tr["buy_price"]
            if (sell_d - tl._d(tr["buy_date"])).days > int(tl.sb.LTCG_MIN_HOLD_DAYS):
                lt_gain += gain
            else:
                st_gain += gain
            left = tr["qty"] - take
            rem -= take
            if left > 1e-12:
                kept.append({"buy_date": tr["buy_date"], "qty": left, "buy_price": tr["buy_price"]})
        tax_incr = tax.charge(day, st_gain, lt_gain)
        total_costs += fee
        traded_value += proceeds
        total_taxes += tax_incr
        cash_at += proceeds - fee - tax_incr
        cash_pt += proceeds - fee
        entity_pnl[ent] = entity_pnl.get(ent, 0.0) + (proceeds - fee - tax_incr - principal)
        if sleeve_mode:
            _pnl_incr = proceeds - fee - tax_incr - principal
            _shares = sleeve_last_shares.get(ent) or {}
            if _shares:
                for _si, _sh in _shares.items():
                    sleeve_pnl_inr[_si] += float(_pnl_incr) * float(_sh)
            else:
                sleeve_unattributed_pnl_inr += float(_pnl_incr)
        trades += 1
        if sum(t["qty"] for t in kept) > 1e-9:
            lots[ent] = kept
        else:
            lots.pop(ent, None)
            pos_peak.pop(ent, None)

    def _cap_value(ent: str, day: str) -> Optional[float]:
        """Rs cap for one session's slice: participation x prev-session value."""
        ei = ctx.ent_to_idx.get(ent)
        di = ctx.all_idx.get(day)
        if ei is None or di is None or di <= 0:
            return None
        prev = di - 1
        vmat = getattr(data, "value_mat", None)
        val: Optional[float] = None
        if vmat is not None and getattr(vmat, "shape", None) == (len(ctx.ent_to_idx), len(ctx.all_days)):
            raw = float(vmat[ei, prev])
            val = raw if math.isfinite(raw) and raw > 0.0 else None
        if val is None:
            val = _ctx_at(data, ent, ctx.all_days[prev], "adv_mat")
        if val is None or not math.isfinite(float(val)) or float(val) <= 0.0:
            return None
        return exec_participation * float(val)

    def _record_order(o: Mapping[str, Any], status: str, dropped_value: float = 0.0) -> None:
        order_records.append({
            "entity_id": o["ent"], "side": o["side"], "origin": o.get("origin", ""),
            "sessions": int(o.get("sessions", 0)), "status": status,
            "filled_value_inr": float(o.get("filled_value", 0.0)),
            "dropped_value_inr": float(dropped_value),
            "created_day": o.get("created_day"), "finished_day": o.get("_today"),
        })

    def _register_orders(desired: Mapping[str, float], day: str, *, tax_defer=None,
                         meta_date: Optional[str] = None, origin: str = "monthly") -> int:
        """Turn a desired-value map into pending staged orders (no fills yet)."""
        nonlocal cancelled_orders
        ops = 0
        buys_raw: Dict[str, Tuple[float, float]] = {}
        sell_proceeds = 0.0
        for ent in sorted(set(lots.keys()) | set(desired.keys())):
            px = _exec_px(ent, day)
            if px is None or px <= 0.0:
                continue
            cur_qty = sum(t["qty"] for t in lots.get(ent, []))
            tgt_qty = float(desired.get(ent, 0.0)) / px
            delta_qty = tgt_qty - cur_qty
            old = pending_orders.get(ent)
            if abs(delta_qty * px) <= 1.0:
                if old is not None:
                    cancelled_orders += 1
                    pending_orders.pop(ent, None)
                continue
            if delta_qty < 0.0:
                if tax_defer is not None and tax_defer(ent, px, day):
                    if old is not None:
                        cancelled_orders += 1
                        pending_orders.pop(ent, None)
                    continue
                qty = min(cur_qty, -delta_qty)
                if qty <= 1e-12:
                    pending_orders.pop(ent, None)
                    continue
                keep_sessions = int(old.get("sessions", 0)) if old and old.get("side") == "sell" else 0
                keep_filled = float(old.get("filled_value", 0.0)) if old and old.get("side") == "sell" else 0.0
                if old is not None and old.get("side") != "sell":
                    cancelled_orders += 1
                pending_orders[ent] = {
                    "ent": ent, "side": "sell", "qty_rem": float(qty),
                    "sessions": keep_sessions, "filled_value": keep_filled,
                    "origin": origin, "created_day": day, "meta_date": meta_date,
                }
                sell_proceeds += qty * px * (1.0 - HALF_COST)
                ops += 1
            else:
                buys_raw[ent] = (float(delta_qty), float(px))
        total_need = sum(q * p for q, p in buys_raw.values()) * (1.0 + HALF_COST)
        cash_pool = cash_at + sell_proceeds
        buy_scale = min(1.0, cash_pool / total_need) if total_need > 0.0 else 0.0
        for ent, (qty_raw, px) in buys_raw.items():
            qty = qty_raw * buy_scale
            if qty * px <= 1.0:
                pending_orders.pop(ent, None)
                continue
            old = pending_orders.get(ent)
            keep_sessions = int(old.get("sessions", 0)) if old and old.get("side") == "buy" else 0
            keep_filled = float(old.get("filled_value", 0.0)) if old and old.get("side") == "buy" else 0.0
            if old is not None and old.get("side") != "buy":
                cancelled_orders += 1
            pending_orders[ent] = {
                "ent": ent, "side": "buy", "qty_rem": float(qty),
                "sessions": keep_sessions, "filled_value": keep_filled,
                "origin": origin, "created_day": day, "meta_date": meta_date,
            }
            ops += 1
        return ops

    def _execute_pending(day: str) -> int:
        """Execute today's capped slices of pending orders at the open."""
        nonlocal cash_at, cash_pt, total_costs, trades, traded_value
        if not staged or not pending_orders:
            return 0
        executed = 0
        for ent in sorted(list(pending_orders.keys())):
            o = pending_orders.get(ent)
            if o is None or o.get("side") != "sell":
                continue
            o["_today"] = day
            px = _exec_px(ent, day)
            if px is None or px <= 0.0:
                continue
            o["sessions"] = int(o.get("sessions", 0)) + 1
            cap = _cap_value(ent, day)
            rem = float(o["qty_rem"])
            slice_qty = rem if cap is None else min(rem, cap / px)
            if slice_qty > 1e-12:
                _sell_fifo(ent, slice_qty, px, day)
                executed += 1
                o["filled_value"] = float(o.get("filled_value", 0.0)) + slice_qty * px
                rem -= slice_qty
            if rem <= 1e-9:
                _record_order(o, "completed")
                pending_orders.pop(ent, None)
            elif int(o["sessions"]) >= exec_max_sessions:
                _sell_fifo(ent, rem, px, day)
                executed += 1
                o["filled_value"] = float(o.get("filled_value", 0.0)) + rem * px
                _record_order(o, "forced_sell", dropped_value=rem * px)
                pending_orders.pop(ent, None)
            else:
                o["qty_rem"] = rem
        buy_slices: List[Tuple[str, Dict[str, Any], float, float]] = []
        for ent in sorted(list(pending_orders.keys())):
            o = pending_orders.get(ent)
            if o is None or o.get("side") != "buy":
                continue
            o["_today"] = day
            px = _exec_px(ent, day)
            if px is None or px <= 0.0:
                continue
            cap = _cap_value(ent, day)
            rem = float(o["qty_rem"])
            slice_qty = rem if cap is None else min(rem, cap / px)
            buy_slices.append((ent, o, float(px), float(slice_qty)))
        if buy_slices:
            total_slice = sum(q * p for _, _, p, q in buy_slices) * (1.0 + HALF_COST)
            scale = min(1.0, cash_at / total_slice) if total_slice > 0.0 else 0.0
            for ent, o, px, slice_qty in buy_slices:
                o["sessions"] = int(o.get("sessions", 0)) + 1
                exec_qty = slice_qty * scale
                principal = exec_qty * px
                fee = principal * HALF_COST
                if principal > 1.0 and cash_at >= principal + fee - 1e-6:
                    was_held = ent in lots
                    cash_at -= principal + fee
                    cash_pt -= principal + fee
                    total_costs += fee
                    traded_value += principal
                    lots.setdefault(ent, []).append(
                        {"buy_date": day, "qty": exec_qty, "buy_price": px})
                    if not was_held:
                        pos_peak[ent] = px
                    md = o.get("meta_date")
                    if md:
                        meta = data.panel_meta.get((str(md)[:10], ent))
                        if meta:
                            entity_meta[ent] = meta
                    o["filled_value"] = float(o.get("filled_value", 0.0)) + principal
                    trades += 1
                    executed += 1
                else:
                    exec_qty = 0.0
                rem = float(o["qty_rem"]) - exec_qty
                if rem <= 1e-9:
                    _record_order(o, "completed")
                    pending_orders.pop(ent, None)
                elif int(o["sessions"]) >= exec_max_sessions:
                    _record_order(o, "dropped_buy", dropped_value=rem * px)
                    pending_orders.pop(ent, None)
                else:
                    o["qty_rem"] = rem
        return executed

    def _trade_to(desired: Mapping[str, float], day: str, *, tax_defer=None,
                  meta_date: Optional[str] = None, origin: str = "monthly") -> int:
        """Sell/buy at ``day`` open to Rs ``desired`` targets (monthly logic)."""
        if staged:
            return _register_orders(desired, day, tax_defer=tax_defer,
                                    meta_date=meta_date, origin=origin)
        nonlocal cash_at, cash_pt, total_costs, trades, traded_value
        ops = 0
        for ent in list(lots.keys()):
            px = _exec_px(ent, day)
            if px is None or px <= 0.0:
                continue
            cur_val = sum(t["qty"] for t in lots[ent]) * px
            tgt = float(desired.get(ent, 0.0))
            if tgt <= 0.0:
                if tax_defer is not None and tax_defer(ent, px, day):
                    continue
                _sell_fifo(ent, sum(t["qty"] for t in lots[ent]), px, day)
                ops += 1
            elif cur_val > tgt + 1.0:
                if tax_defer is not None and tax_defer(ent, px, day):
                    continue
                _sell_fifo(ent, (cur_val - tgt) / px, px, day)
                ops += 1
        needs: Dict[str, Tuple[float, float]] = {}
        for ent, tgt in desired.items():
            px = _exec_px(ent, day)
            if px is None or px <= 0.0:
                continue
            cur_val = sum(t["qty"] for t in lots.get(ent, [])) * px
            if float(tgt) - cur_val > 1.0:
                needs[ent] = (float(tgt) - cur_val, px)
        total_need = sum(v for v, _ in needs.values()) * (1.0 + HALF_COST)
        buy_scale = min(1.0, cash_at / total_need) if total_need > 0.0 else 0.0
        for ent, (need_val, px) in needs.items():
            principal = need_val * buy_scale
            fee = principal * HALF_COST
            if principal <= 1.0 or cash_at < principal + fee - 1e-6:
                continue
            was_held = ent in lots
            cash_at -= principal + fee
            cash_pt -= principal + fee
            total_costs += fee
            traded_value += principal
            lots.setdefault(ent, []).append({"buy_date": day, "qty": principal / px, "buy_price": px})
            if not was_held:
                pos_peak[ent] = px
            meta = data.panel_meta.get((str(meta_date)[:10], ent)) if meta_date else None
            if meta:
                entity_meta[ent] = meta
            trades += 1
            ops += 1
        return ops

    def _open_nav_at(day: str) -> float:
        total = cash_at
        for _ent, _trs in lots.items():
            _px = _exec_px(_ent, day) or stale.get(_ent, _trs[0]["buy_price"])
            total += sum(t["qty"] for t in _trs) * _px
        return float(total)

    def _event_desired(day: str, open_nav: float, scale: float,
                       excluded: frozenset = frozenset()) -> Tuple[Dict[str, float], Dict[int, Dict[str, float]]]:
        """Event sub-position targets (Rs) at ``day`` open: stored weights x NAV x scale.

        Each open position's target is its stored (unscaled-by-gate) weight
        times open NAV times ``scale``, capped at 10% of its entry-date ADV.
        Returns (combined, per-sleeve) dicts.
        """
        combined: Dict[str, float] = {}
        per_si: Dict[int, Dict[str, float]] = {}
        if not event_active or open_nav <= 0.0 or float(scale) <= 0.0:
            return combined, per_si
        for _si, _st in sorted(event_states.items()):
            for _ent, _pos in _st["positions"].items():
                if _ent in excluded:
                    continue
                _tgt = float(_pos["weight"]) * float(open_nav) * float(scale)
                _adv = _pos.get("adv")
                if _adv is not None:
                    _tgt = min(_tgt, ADV_CAP_FRACTION * float(_adv))
                if _tgt > 0.0:
                    combined[_ent] = combined.get(_ent, 0.0) + float(_tgt)
                    per_si.setdefault(int(_si), {})[_ent] = float(_tgt)
        return combined, per_si

    def _merge_event_shares(combined: Mapping[str, float],
                            per_si: Mapping[int, Mapping[str, float]]) -> None:
        """Fold event-sleeve shares into the v4 attribution share maps."""
        if not sleeve_mode or not per_si:
            return
        _event_tot: Dict[str, float] = {}
        for _mp in per_si.values():
            for _ent, _v in _mp.items():
                _event_tot[_ent] = _event_tot.get(_ent, 0.0) + float(_v)
        for _ent, _etot in _event_tot.items():
            _tot = float(combined.get(_ent, 0.0))
            if _tot <= 0.0:
                continue
            _cur = dict(sleeve_current_shares.get(_ent) or {})
            _score = {_si2: float(_v) for _si2, _v in _cur.items()
                      if _si2 not in event_states}
            _score_sum = sum(_score.values())
            _new: Dict[int, float] = {}
            if _score_sum > 0.0:
                _frac = max(0.0, (_tot - _etot) / _tot)
                for _si2, _v in _score.items():
                    _new[_si2] = float(_v) * _frac / _score_sum if _score_sum > 0 else 0.0
                # _score shares already summed to 1 in the monthly path; the
                # division above is a no-op there and renormalises otherwise.
            for _si2, _mp in per_si.items():
                _v = float(_mp.get(_ent, 0.0))
                if _v > 0.0:
                    _new[int(_si2)] = _v / _tot
            if _new:
                sleeve_current_shares[_ent] = dict(_new)
                sleeve_last_shares[_ent] = dict(_new)
        # Prune stale event shares (current map only; last shares stay for
        # realised-P&L attribution) for names no longer event-held.
        for _ent in list(sleeve_current_shares.keys()):
            if _ent in _event_tot:
                continue
            _cur2 = sleeve_current_shares[_ent]
            if not any(_si2 in event_states for _si2 in _cur2):
                continue
            _keep = {_si2: float(_v) for _si2, _v in _cur2.items()
                     if _si2 not in event_states}
            _ksum = sum(_keep.values())
            if _ksum > 0.0:
                sleeve_current_shares[_ent] = {
                    _si2: float(_v) / _ksum for _si2, _v in _keep.items()}
            else:
                sleeve_current_shares.pop(_ent, None)

    def _process_event_day(day: str, gate_scale: float) -> bool:
        """Apply today's event exits then entries; rebalance weights if changed.

        Exits first (a slot freed at today's open can be reused today).
        Entries in value-desc/entity-asc order. Skip precedence for a
        qualified event: already held, then gate fully off, then ineligible,
        then max_positions reached. Returns True when positions changed.

        ``season_batch`` (P10a): on a batch entry session the hold-expiry
        exits run first (counted as expiry), then every still-open position
        is exited as a replacement exit, then the new batch is entered in
        ranking order. A gate scale of exactly 0 on the batch session skips
        the whole batch (counted once as a skipped batch, once per ranked
        name as ``skipped_gate``); the previous batch has still been exited,
        so the sleeve stays empty until the next batch.
        """
        if not event_active:
            return False
        _day_i = ctx.all_idx.get(day)
        if _day_i is None:
            return False
        _any_changed = False
        _open_nav = _open_nav_at(day)
        for _si, _st in sorted(event_states.items()):
            _cfg = _st["cfg"]
            _positions = _st["positions"]
            _season_mode = _cfg.get("mode") == "season_batch"
            _changed = False
            _batch_expiry = 0
            _batch_replacement = 0
            _batch_entered = 0
            _batch_ineligible = 0
            for _ent in [e for e, p in _positions.items() if p.get("exit_day") == day]:
                del _positions[_ent]
                _changed = True
                _batch_expiry += 1
                if _season_mode:
                    _st["exits_expiry"] += 1
            _evs = _st["schedule"].get(day) or []
            _is_batch = bool(_season_mode and day in _st["schedule"])
            _batch_gate_off = False
            _season_meta: Dict[str, Any] = {}
            if _is_batch:
                _metas = (_st.get("season_by_entry") or {}).get(day) or []
                if _metas:
                    _season_meta = dict(_metas[0])
                for _ent in list(_positions.keys()):
                    del _positions[_ent]
                    _changed = True
                    _batch_replacement += 1
                    _st["exits_replacement"] += 1
                _st["seasons_seen"] += 1
                _st["ranked_counts"].append(int(len(_evs)))
                if float(gate_scale) <= 0.0:
                    _batch_gate_off = True
                    _st["batches_skipped"] += 1
                    _st["events_seen"] += int(len(_evs))
                    _st["qualified"] += int(len(_evs))
                    _st["skipped_gate"] += int(len(_evs))
                    _st["season_log"].append({
                        "entry_day": day,
                        "quarter_end": _season_meta.get("quarter_end"),
                        "season_close": _season_meta.get("season_close"),
                        "ranked": int(len(_evs)),
                        "entered": 0,
                        "ineligible": 0,
                        "skipped_gate": int(len(_evs)),
                        "gate_off": True,
                        "exits_expiry": int(_batch_expiry),
                        "exits_replacement": int(_batch_replacement),
                    })
                else:
                    _st["batches_entered"] += 1
            if not _batch_gate_off:
                for _ev in _evs:
                    _st["events_seen"] += 1
                    if not _ev["qualified"]:
                        continue
                    _st["qualified"] += 1
                    _ent = str(_ev["entity_id"])
                    if _ent in _positions:
                        _st["skipped_already_held"] += 1
                        continue
                    if float(gate_scale) <= 0.0:
                        _st["skipped_gate"] += 1
                        continue
                    _ok, _adv, _s_date = _event_eligibility(data, _panel_dates_ev, _ent, day)
                    if not _ok:
                        _st["skipped_ineligible"] += 1
                        _batch_ineligible += 1
                        continue
                    if len(_positions) >= int(_cfg["max_positions"]):
                        _st["skipped_max_positions"] += 1
                        continue
                    _exit_i = int(_day_i) + int(_cfg["hold_sessions"])
                    _exit_day = ctx.all_days[_exit_i] if _exit_i < len(ctx.all_days) else None
                    _pos_rec: Dict[str, Any] = {
                        "entry_day": day, "exit_day": _exit_day, "exit_index": _exit_i,
                        "adv": float(_adv) if _adv is not None else None,
                        "signal_date": _s_date, "known_at": _ev["known_at"],
                        "value": float(_ev["value"]), "threshold": float(_ev["threshold"]),
                        "weight": 0.0,
                    }
                    if _season_mode:
                        _pos_rec["quarter_end"] = _ev.get("quarter_end")
                        _pos_rec["season_close"] = _ev.get("season_close")
                    _positions[_ent] = _pos_rec
                    _st["entered"] += 1
                    _batch_entered += 1
                    _changed = True
                    if sleeve_mode and int(_si) < len(sleeve_names_ever):
                        sleeve_names_ever[int(_si)].add(_ent)
            if _is_batch and not _batch_gate_off:
                _st["season_log"].append({
                    "entry_day": day,
                    "quarter_end": _season_meta.get("quarter_end"),
                    "season_close": _season_meta.get("season_close"),
                    "ranked": int(len(_evs)),
                    "entered": int(_batch_entered),
                    "ineligible": int(_batch_ineligible),
                    "skipped_gate": 0,
                    "gate_off": False,
                    "exits_expiry": int(_batch_expiry),
                    "exits_replacement": int(_batch_replacement),
                })
            if _changed:
                _any_changed = True
                _n_open = len(_positions)
                if _n_open > 0:
                    _base_w = float(spec.sleeves[_si]["weight"]) / float(_n_open)
                    for _ent, _pos in _positions.items():
                        _w = _base_w
                        if _pos.get("adv") is not None and _open_nav > 0.0:
                            _w = min(_w, ADV_CAP_FRACTION * float(_pos["adv"]) / float(_open_nav))
                        _pos["weight"] = float(_w)
                _st["rebalance_log"].append({
                    "date": day,
                    "open_positions": sorted(_positions.keys()),
                    "weights": {e: float(p["weight"]) for e, p in sorted(_positions.items())},
                })
        return _any_changed

    def _event_only_open(day: str) -> None:
        """Combined open trade on an event-change day with no daily/monthly trade."""
        _scale = float(pending_scale) if pending_scale is not None else 1.0
        _open_nav = _open_nav_at(day)
        if _open_nav <= 0.0:
            return
        _desired: Dict[str, float] = {}
        if last_monthly_weights:
            _day_pos = ctx.all_idx.get(day, 0)
            _prev_day = ctx.all_days[_day_pos - 1] if _day_pos > 0 else day
            for _ent, _w in last_monthly_weights.items():
                if _ent in _event_ctx["stopped"]:
                    continue
                _adv = _adv_at(data, _ent, _prev_day)
                if _adv is None or _adv < ADV_MIN_INR:
                    continue
                _raw = _raw_at_signal(data, _ent, _prev_day)
                if _raw is None or _raw < PENNY_PRICE_INR:
                    continue
                _tgt = min(_open_nav * float(_w) * _scale, ADV_CAP_FRACTION * float(_adv))
                if _tgt > 0.0:
                    _desired[_ent] = float(_tgt)
        _ev_combined, _per_si = _event_desired(
            day, _open_nav, _scale, excluded=frozenset(_event_ctx["stopped"]))
        for _ent, _v in _ev_combined.items():
            _desired[_ent] = _desired.get(_ent, 0.0) + float(_v)
        if not _desired and not lots:
            return
        _ops = _trade_to(_desired, day, tax_defer=None, meta_date=last_signal_date, origin="event")
        if _ops:
            _merge_event_shares(_desired, _per_si)
            daily_log.append({"date": day, "scale": _scale, "changed": ["event_sleeve"],
                              "ops": int(_ops), "via": "event"})

    def _run_daily_open(day: str) -> None:
        """Next-open trade for yesterday's close-evaluated v2 scale."""
        nonlocal pending_scale, pending_changed
        scale = float(pending_scale) if pending_scale is not None else 1.0
        changed = list(pending_changed)
        pending_scale = None
        pending_changed = []
        _ev_changed = bool(_event_ctx.get("changed"))
        if not _ev_changed and (not changed or (not last_target_weights and not lots)):
            return
        if _ev_changed and not changed and not last_target_weights and not lots \
                and not any(_st["positions"] for _st in event_states.values()):
            return
        day_pos = ctx.all_idx.get(day, 0)
        prev_day = ctx.all_days[day_pos - 1] if day_pos > 0 else day
        open_nav = cash_at
        for ent, trs in lots.items():
            px = _exec_px(ent, day) or stale.get(ent, trs[0]["buy_price"])
            open_nav += sum(t["qty"] for t in trs) * px
        if open_nav <= 0.0:
            return
        desired: Dict[str, float] = {}
        for ent, w in last_target_weights.items():
            if ent in pending_stops:
                continue
            adv = _adv_at(data, ent, prev_day)
            if adv is None or adv < ADV_MIN_INR:
                continue
            raw = _raw_at_signal(data, ent, prev_day)
            if raw is None or raw < PENNY_PRICE_INR:
                continue
            tgt = min(open_nav * float(w) * scale, ADV_CAP_FRACTION * float(adv))
            if tgt > 0.0:
                desired[ent] = tgt
        _ev_per_si: Dict[int, Dict[str, float]] = {}
        if event_active:
            _ev_combined, _ev_per_si = _event_desired(
                day, open_nav, scale,
                excluded=frozenset(set(pending_stops) | set(_event_ctx.get("stopped") or set())))
            for _ent, _v in _ev_combined.items():
                desired[_ent] = desired.get(_ent, 0.0) + float(_v)
        ops = _trade_to(desired, day, tax_defer=None, meta_date=last_signal_date, origin="daily")
        if ops:
            if event_active:
                _merge_event_shares(desired, _ev_per_si)
            for r in changed:
                if r in v2_rule_stats:
                    v2_rule_stats[r]["trades"] += int(ops)
                    v2_rule_stats[r]["events"] += 1
            daily_log.append({"date": day, "scale": scale, "changed": changed,
                              "ops": int(ops), "via": "daily"})

    for day_i, day in enumerate(days):
        stopped_today: set = set()
        if pending_stops:
            for ent in sorted(pending_stops):
                if ent not in lots:
                    pending_stops.discard(ent)
                    continue
                if staged:
                    # Staged stop: register a sell for the whole holding; the
                    # capped slices (and any force-sell) run in _execute_pending.
                    _old = pending_orders.get(ent)
                    if _old is not None and _old.get("side") != "sell":
                        cancelled_orders += 1
                    pending_orders[ent] = {
                        "ent": ent, "side": "sell",
                        "qty_rem": float(sum(t["qty"] for t in lots[ent])),
                        "sessions": int(_old.get("sessions", 0)) if _old and _old.get("side") == "sell" else 0,
                        "filled_value": float(_old.get("filled_value", 0.0)) if _old and _old.get("side") == "sell" else 0.0,
                        "origin": "stop", "created_day": day, "meta_date": None,
                    }
                    stopped_out += 1
                    stopped_today.add(ent)
                else:
                    px = _exec_px(ent, day)
                    if px is not None and px > 0.0:
                        _sell_fifo(ent, sum(t["qty"] for t in lots[ent]), px, day)
                        stopped_out += 1
                        stopped_today.add(ent)
                pending_stops.discard(ent)
        _event_ctx["stopped"] = set(stopped_today)
        _event_ctx["changed"] = False
        if event_active:
            _gate_scale_today = float(pending_scale) if pending_scale is not None else 1.0
            _event_ctx["changed"] = bool(_process_event_day(day, _gate_scale_today))
        if pending_scale is not None and day not in exec_by_day:
            _run_daily_open(day)
        elif event_active and _event_ctx["changed"] and day not in exec_by_day:
            _event_only_open(day)
        if day in exec_by_day:
            s_date = exec_by_day[day]
            open_nav = cash_at
            for ent, trs in lots.items():
                px = _exec_px(ent, day) or stale.get(ent, trs[0]["buy_price"])
                open_nav += sum(t["qty"] for t in trs) * px
            if spec.cash_rule == "regime":
                scale = fb._causal_regime_scale_weight(
                    bench_dates_local, bench_vals_local, s_date,
                    bear_scale=float(spec.regime_bear_scale), sma_window=int(spec.regime_sma_window),
                )
                if scale < 1.0:
                    regime_bear_rebalances += 1
            elif spec.cash_rule == "drawdown":
                scale = fb._causal_dd_brake_scale(
                    dd_by_day.get(s_date, 0.0), start=spec.dd_brake_start, full=spec.dd_brake_full,
                    min_scale=float(spec.dd_brake_min_scale), power=float(spec.dd_brake_power),
                )
                if scale < 1.0:
                    brake_scaled_rebalances += 1
            else:
                scale = 1.0
            folded_scale: Optional[float] = pending_scale
            folded_changed: List[str] = list(pending_changed) if pending_scale is not None else []
            pending_scale = None
            pending_changed = []
            exec_scales[day] = float(scale) * (float(folded_scale) if folded_scale is not None else 1.0)
            gross_log.append(float(exec_scales[day]))
            held_now = frozenset(e for e, trs in lots.items() if sum(t["qty"] for t in trs) > 1e-9)
            sleeve_info: Optional[Dict[str, Any]] = None
            if sleeve_mode:
                desired, diag, sleeve_info = _select_sleeves(
                    spec, data, s_date,
                    [rd.get(s_date, []) for rd in ranked_by_date],
                    [vd.get(s_date, frozenset()) for vd in veto_by_date],
                    held_now, open_nav, float(scale),
                    excluded=frozenset(stopped_today),
                )
            else:
                desired, diag = _select(
                    spec, data, s_date, ranked_by_date.get(s_date, []),
                    veto_by_date.get(s_date, frozenset()), held_now, open_nav, float(scale),
                    excluded=frozenset(stopped_today),
                )
            for k in counts:
                counts[k] += int(diag.get(k, 0))
            corr_skipped_names.extend(str(e) for e in diag.get("corr_skipped_names", []))
            sessions_needed.extend(diag.get("sessions_needed", []))
            if v2_daily_on and open_nav > 0.0:
                last_target_weights = {e: float(v) / float(open_nav) for e, v in desired.items()}
                last_signal_date = s_date
            if event_active and open_nav > 0.0:
                # Score-sleeve weights (pre-fold) for event-only combined trades.
                last_monthly_weights = {e: float(v) / float(open_nav) for e, v in desired.items()}
                last_signal_date = s_date
            if folded_scale is not None:
                desired = {e: float(v) * float(folded_scale)
                           for e, v in desired.items() if float(v) * float(folded_scale) > 0.0}
            _ev_per_si_monthly: Dict[int, Dict[str, float]] = {}
            if event_active:
                _ev_scale_m = float(scale) * (float(folded_scale) if folded_scale is not None else 1.0)
                _ev_combined_m, _ev_per_si_monthly = _event_desired(
                    day, open_nav, _ev_scale_m, excluded=frozenset(stopped_today))
                for _ent_ev, _v_ev in _ev_combined_m.items():
                    desired[_ent_ev] = desired.get(_ent_ev, 0.0) + float(_v_ev)

            def _tax_defer(ent: str, px: float, _day: str, _s_date: str = s_date) -> bool:
                nonlocal deferred_sells
                if not spec.tax_aware_hold:
                    return False
                trs = lots.get(ent) or []
                if not trs or ent in pending_stops or ent in stopped_today:
                    return False
                held_days = (tl._d(_day) - tl._d(min(t["buy_date"] for t in trs))).days
                lt_min = int(tl.sb.LTCG_MIN_HOLD_DAYS)
                if held_days > lt_min or (lt_min - held_days) > int(spec.tax_aware_hold["days"]):
                    return False
                tot_qty = sum(t["qty"] for t in trs)
                if tot_qty <= 0.0:
                    return False
                wavg = sum(t["qty"] * t["buy_price"] for t in trs) / tot_qty
                if px <= wavg:  # gain must be positive
                    return False
                _pool = (
                    {e for rd in ranked_by_date for e, _ in rd.get(_s_date, [])}
                    if sleeve_mode else {e for e, _ in ranked_by_date.get(_s_date, [])}
                )
                if ent not in _pool:
                    return False  # left the eligible universe: sell proceeds
                adv = _adv_at(data, ent, _s_date)
                if adv is None or adv < ADV_MIN_INR:
                    return False
                raw = _raw_at_signal(data, ent, _s_date)
                if raw is None or raw < PENNY_PRICE_INR:
                    return False
                deferred_sells += 1
                return True

            _ops = _trade_to(desired, day,
                             tax_defer=(_tax_defer if spec.tax_aware_hold else None),
                             meta_date=s_date)
            if sleeve_mode and sleeve_info is not None:
                _combined = sleeve_info.get("combined_weights") or {}
                _new_shares: Dict[str, Dict[int, float]] = {}
                for _ent, _cum in _combined.items():
                    if float(_cum) <= 0.0:
                        continue
                    _sh: Dict[int, float] = {}
                    for _ps in sleeve_info.get("per_sleeve") or []:
                        _cv = float((_ps.get("raw_contrib") or {}).get(_ent, 0.0))
                        if _cv > 0.0:
                            _sh[int(_ps["index"])] = _cv / float(_cum)
                    if _sh:
                        _new_shares[_ent] = _sh
                sleeve_current_shares.clear()
                sleeve_current_shares.update(_new_shares)
                sleeve_last_shares.update(_new_shares)
                for _ps in sleeve_info.get("per_sleeve") or []:
                    sleeve_names_ever[int(_ps["index"])].update(_ps.get("names") or [])
                sleeve_rebalances.append({
                    "signal_date": s_date, "exec_day": day,
                    "unique_count": int(sleeve_info.get("unique_count", 0)),
                    "overlap_names": list(sleeve_info.get("overlap_names") or []),
                    "fill_names": list(sleeve_info.get("fill_names") or []),
                    "trimmed_names": list(sleeve_info.get("trimmed_names") or []),
                    "per_sleeve_names": [list(_ps.get("names") or [])
                                         for _ps in (sleeve_info.get("per_sleeve") or [])],
                    "combined_weights": dict(_combined),
                })
                if event_active:
                    _merge_event_shares(desired, _ev_per_si_monthly)
                    for _si_ev in event_states:
                        sleeve_rebalances[-1]["per_sleeve_names"][_si_ev] = sorted(
                            event_states[_si_ev]["positions"].keys())
            elif event_active:
                _merge_event_shares(desired, _ev_per_si_monthly)
            if folded_changed and _ops:
                for _r in folded_changed:
                    if _r in v2_rule_stats:
                        v2_rule_stats[_r]["trades"] += int(_ops)
                        v2_rule_stats[_r]["events"] += 1
                daily_log.append({"date": day, "scale": float(folded_scale),
                                  "changed": folded_changed, "ops": int(_ops), "via": "monthly_fold"})
        if staged:
            _execute_pending(day)
        holdings_val = 0.0
        for ent, trs in lots.items():
            _, _, cl = _ctx_quote(data, ent, day)
            if cl is not None:
                stale[ent] = cl
            holdings_val += sum(t["qty"] for t in trs) * stale.get(ent, trs[0]["buy_price"])
        if cash_at < -1e-6:
            raise AssertionError(f"cash book borrowed on {day}: {cash_at}")
        nav_at = cash_at + holdings_val
        nav_at_list.append(nav_at)
        nav_pt_list.append(cash_pt + holdings_val)
        cash_share_list.append(cash_at / nav_at if nav_at > 0 else 1.0)
        if sleeve_mode:
            _vals = [0.0] * _n_sleeves
            for _ent, _trs in lots.items():
                _qty = sum(t["qty"] for t in _trs)
                if _qty <= 0.0:
                    continue
                _px = stale.get(_ent, _trs[0]["buy_price"])
                for _si, _sh in (sleeve_current_shares.get(_ent) or {}).items():
                    _vals[_si] += _qty * float(_px) * float(_sh)
            for _si in range(_n_sleeves):
                sleeve_daily_values[_si].append(float(_vals[_si]))
        if event_active:
            for _st_ev in event_states.values():
                _st_ev["daily_counts"].append(int(len(_st_ev["positions"])))
        peak_nav = max(peak_nav, nav_at)
        dd_now = (peak_nav - nav_at) / peak_nav if peak_nav > 0 else 0.0
        dd_by_day[day] = dd_now
        if has_stop:
            for ent in list(lots.keys()):
                _, _, cl = _ctx_quote(data, ent, day)
                if cl is None or cl <= 0.0:
                    continue
                pk = max(pos_peak.get(ent, cl), cl)
                pos_peak[ent] = pk
                dist = fb._compute_trailing_stop_dist(stop_ns, _ctx_at(data, ent, day, "atr_mat"))
                if dist is not None and pk > 0.0 and (pk - cl) / pk >= dist:
                    pending_stops.add(ent)
        if holdings_val <= 0.0:
            no_holdings_days += 1
        if v2_daily_on:
            comps: Dict[str, float] = {}
            if spec.index_gate:
                _on = index_on_by_day.get(day, True)
                comps["index_gate"] = 1.0 if _on else (
                    0.0 if spec.index_gate["mode"] == "all_cash" else 0.5)
            if spec.breadth_gate:
                _sv = _finite(breadth_share_by_day.get(day, float("nan")))
                if _sv is not None:
                    if _sv < float(spec.breadth_gate["off_below"]):
                        br_on = False
                    elif _sv > float(spec.breadth_gate["on_above"]):
                        br_on = True
                comps["breadth_gate"] = (0.0 if spec.breadth_gate["mode"] == "all_cash" else 0.5) \
                    if not br_on else 1.0
            if brake_daily is not None:
                comps["dd_brake_daily"] = float(brake_daily.update(dd_now, day_i))
            if spec.vol_target:
                _lb = int(spec.vol_target["lookback"])
                _navs = nav_at_list[-(_lb + 1):]
                _rets = [_navs[k] / _navs[k - 1] - 1.0 for k in range(1, len(_navs)) if _navs[k - 1] > 0]
                comps["vol_target"] = _vol_scale(_rets, float(spec.vol_target["target_vol"]))
            combined = 1.0
            for _v in comps.values():
                combined *= float(_v)
            changed = [k for k, v in comps.items()
                       if abs(float(v) - prev_components.get(k, 1.0)) > 1e-9]
            for k, v in comps.items():
                if float(v) < 1.0:
                    v2_rule_stats[k]["off_days"] += 1
            prev_components.update(comps)
            daily_scale_by_day[day] = float(combined)
            pending_scale = float(combined)
            pending_changed = changed
    if staged and pending_orders:
        # Book closure: unfilled buys are dropped (counted as cash drag);
        # holdings are liquidated below in full at the last close.
        _last_c = days[-1]
        for _ent in sorted(list(pending_orders.keys())):
            _o = pending_orders[_ent]
            _o["_today"] = _last_c
            if _o.get("side") == "buy":
                _, _, _cl = _ctx_quote(data, _ent, _last_c)
                _px = _cl or stale.get(_ent) or 0.0
                _record_order(_o, "dropped_buy", dropped_value=float(_o["qty_rem"]) * float(_px or 0.0))
            else:
                _record_order(_o, "completed")
        pending_orders.clear()
    if lots:
        last = days[-1]
        for ent in list(lots.keys()):
            _, _, cl = _ctx_quote(data, ent, last)
            px = cl or stale.get(ent)
            if px is not None and px > 0.0:
                _sell_fifo(ent, sum(t["qty"] for t in lots[ent]), px, last)
        nav_at_list[-1] = cash_at
        nav_pt_list[-1] = cash_pt
        cash_share_list[-1] = 1.0
    _sess = [int(r["sessions"]) for r in order_records]
    _dropped_buys = [r for r in order_records if r["status"] == "dropped_buy"]
    _forced_sells = [r for r in order_records if r["status"] == "forced_sell"]
    v3_stats: Dict[str, Any] = {
        "participation": exec_participation if staged else None,
        "max_sessions_limit": exec_max_sessions if staged else None,
        "avg_sessions": float(np.mean(_sess)) if _sess else 0.0,
        "max_sessions_observed": int(max(_sess)) if _sess else 0,
        "multi_session_share": float(sum(1 for s in _sess if s > 1) / len(_sess)) if _sess else 0.0,
        "orders": int(len(order_records)),
        "buy_orders": int(sum(1 for r in order_records if r["side"] == "buy")),
        "sell_orders": int(sum(1 for r in order_records if r["side"] == "sell")),
        "dropped_buy_orders": int(len(_dropped_buys)),
        "dropped_buy_value_inr": float(sum(float(r["dropped_value_inr"]) for r in _dropped_buys)),
        "forced_sell_orders": int(len(_forced_sells)),
        "forced_sell_value_inr": float(sum(float(r["dropped_value_inr"]) for r in _forced_sells)),
        "cancelled_orders": int(cancelled_orders),
        # Cash drag from unfilled buys: value (at the drop-day open) of buy
        # quantity never invested because max_sessions ran out (or the book
        # ended). It stayed in cash, earning 0% in this engine.
        "cash_drag_inr": float(sum(float(r["dropped_value_inr"]) for r in _dropped_buys)),
        "records": order_records,
    }
    # Engine v4 sleeve attribution summary. Drawdown contribution of a sleeve
    # = attributed holdings value lost between the book's running-peak day
    # and its worst drawdown trough day, as a share of that peak NAV
    # (cash, costs, tax and unattributed holdings are the residual).
    _v4_dd_contrib: List[float] = [0.0] * _n_sleeves
    _v4_peak_day: Optional[int] = None
    _v4_trough_day: Optional[int] = None
    if sleeve_mode and nav_at_list:
        _peak = -1.0
        _peak_i = 0
        _best_ratio = 1.0
        for _i, _nv in enumerate(nav_at_list):
            if float(_nv) > _peak:
                _peak = float(_nv)
                _peak_i = _i
            _ratio = float(_nv) / _peak if _peak > 0.0 else 1.0
            if _ratio < _best_ratio:
                _best_ratio = _ratio
                _v4_trough_day = _i
                _v4_peak_day = _peak_i
        if _v4_peak_day is not None and _v4_trough_day is not None and float(nav_at_list[_v4_peak_day]) > 0.0:
            for _si in range(_n_sleeves):
                _series = sleeve_daily_values[_si]
                if len(_series) == len(nav_at_list):
                    _v4_dd_contrib[_si] = float(
                        (_series[_v4_peak_day] - _series[_v4_trough_day])
                        / float(nav_at_list[_v4_peak_day]))
    _v4_overlap_shares = [
        (len(r["overlap_names"]) / float(r["unique_count"])) if r["unique_count"] else 0.0
        for r in sleeve_rebalances
    ]
    event_sleeves_out: List[Dict[str, Any]] = []
    for _si_ev in sorted(event_states):
        _st_ev = event_states[_si_ev]
        _avg_hold = (float(np.mean(_st_ev["daily_counts"]))
                     if _st_ev["daily_counts"] else 0.0)
        _entry_ev: Dict[str, Any] = {
            "index": int(_si_ev),
            "sleeve_index": int(_si_ev),
            "weight": float(spec.sleeves[_si_ev]["weight"]),
            "config": dict(_st_ev["cfg"]),
            "event": dict(_st_ev["cfg"]),
            "events_seen": int(_st_ev["events_seen"]),
            "qualified": int(_st_ev["qualified"]),
            "entered": int(_st_ev["entered"]),
            "skipped_max_positions": int(_st_ev["skipped_max_positions"]),
            "skipped_gate": int(_st_ev["skipped_gate"]),
            "skipped_ineligible": int(_st_ev["skipped_ineligible"]),
            "skipped_already_held": int(_st_ev["skipped_already_held"]),
            "skipped": {
                "max_positions": int(_st_ev["skipped_max_positions"]),
                "gate": int(_st_ev["skipped_gate"]),
                "ineligible": int(_st_ev["skipped_ineligible"]),
                "already_held": int(_st_ev["skipped_already_held"]),
            },
            "average_holding_count": float(_avg_hold),
            "average_holdings": float(_avg_hold),
            "avg_holdings": float(_avg_hold),
            "rebalance_log": list(_st_ev["rebalance_log"]),
            "placebo": "held_as_observed",
        }
        if _st_ev["cfg"].get("mode") == "season_batch":
            _ranked_counts = [int(c) for c in _st_ev.get("ranked_counts") or []]
            _median_ranked = float(np.median(_ranked_counts)) if _ranked_counts else 0.0
            _entry_ev.update({
                "mode": "season_batch",
                "seasons_seen": int(_st_ev.get("seasons_seen", 0)),
                "batches_entered": int(_st_ev.get("batches_entered", 0)),
                "batches_skipped": int(_st_ev.get("batches_skipped", 0)),
                "batches_skipped_gate": int(_st_ev.get("batches_skipped", 0)),
                "names_ranked_per_season_median": float(_median_ranked),
                "median_names_ranked_per_season": float(_median_ranked),
                "ranked_per_season": list(_ranked_counts),
                "ranked_counts": list(_ranked_counts),
                "ineligible_skips": int(_st_ev["skipped_ineligible"]),
                "exits_expiry": int(_st_ev.get("exits_expiry", 0)),
                "exits_by_expiry": int(_st_ev.get("exits_expiry", 0)),
                "exits_replacement": int(_st_ev.get("exits_replacement", 0)),
                "exits_by_replacement": int(_st_ev.get("exits_replacement", 0)),
                "exits": {
                    "expiry": int(_st_ev.get("exits_expiry", 0)),
                    "replacement": int(_st_ev.get("exits_replacement", 0)),
                },
                "season_log": list(_st_ev.get("season_log") or []),
            })
        event_sleeves_out.append(_entry_ev)
    v4_stats: Dict[str, Any] = {
        "enabled": bool(sleeve_mode),
        "method": (
            "Sleeve P&L: the engine's realised entity P&L (sale proceeds net of "
            "sell cost and tax, minus buy principal; buy-side cost stays in cash "
            "unallocated, as in the sector/size P&L tables) split pro-rata to each "
            "sleeve's raw target-weight contribution for the name at its most recent "
            "selection. Daily MTM: holding close value split by the current "
            "selection's contributions. Drawdown contribution: attributed value "
            "lost from the peak day of the worst drawdown episode to its trough day, as a share of the NAV on that peak day (the contributions sum to the book's worst drawdown less the unattributed residual)."),
        "per_sleeve": [
            {
                "index": _si,
                "weight": float(spec.sleeves[_si]["weight"]) if sleeve_mode else 0.0,
                "n_stocks": (int(spec.sleeves[_si]["n_stocks"])
                             if sleeve_mode and spec.sleeves[_si].get("n_stocks") is not None else None),
                "event": (dict(spec.sleeves[_si]["event"])
                          if sleeve_mode and _is_event_sleeve(spec.sleeves[_si]) else None),
                "score": [list(t) for t in spec.sleeves[_si]["score"]] if sleeve_mode else [],
                "names_ever": sorted(sleeve_names_ever[_si]),
                "n_names_ever": int(len(sleeve_names_ever[_si])),
                "avg_membership_size": (
                    float(np.mean([len(r["per_sleeve_names"][_si])
                                   for r in sleeve_rebalances
                                   if _si < len(r["per_sleeve_names"])]))
                    if sleeve_rebalances else 0.0),
                "pnl_inr": float(sleeve_pnl_inr[_si]),
                "dd_contribution": float(_v4_dd_contrib[_si]),
            }
            for _si in range(_n_sleeves)
        ],
        "unattributed_pnl_inr": float(sleeve_unattributed_pnl_inr),
        "avg_overlap_names": float(np.mean([len(r["overlap_names"]) for r in sleeve_rebalances]))
        if sleeve_rebalances else 0.0,
        "avg_overlap_share": float(np.mean(_v4_overlap_shares)) if _v4_overlap_shares else 0.0,
        "rebalances": sleeve_rebalances,
        "daily_attributed_value_inr": sleeve_daily_values,
        "dd_peak_day": days[_v4_peak_day] if _v4_peak_day is not None else None,
        "dd_trough_day": days[_v4_trough_day] if _v4_trough_day is not None else None,
    }
    return {
        "dates": days, "nav_after_tax": nav_at_list, "nav_pre_tax": nav_pt_list,
        "cash_share": cash_share_list, "exec_scales": exec_scales,
        "entity_pnl": entity_pnl, "entity_meta": entity_meta,
        "costs_inr": total_costs, "taxes_inr": total_taxes, "trades": trades,
        "counts": counts, "sessions_needed": sessions_needed,
        "corr_skip": {
            "enabled": bool(getattr(spec, "corr_skip", None)),
            "config": dict(spec.corr_skip) if getattr(spec, "corr_skip", None) else None,
            "skipped": int(counts.get("corr_skipped", 0)),
            "skipped_names": list(corr_skipped_names),
        },
        "regime_bear_rebalances": regime_bear_rebalances,
        "brake_scaled_rebalances": brake_scaled_rebalances,
        "stopped_out_count": stopped_out,
        "avg_gross_weight": float(np.mean(gross_log)) if gross_log else 1.0,
        "final_cash": cash_at,
        "v2": {
            "days_in_cash": int(no_holdings_days),
            "days_cash_over_half": int(sum(1 for s in cash_share_list if s > 0.5)),
            "turnover": float(traded_value / float(np.mean(nav_at_list)))
            if nav_at_list and float(np.mean(nav_at_list)) > 0 else 0.0,
            "traded_value_inr": float(traded_value),
            "daily_trades": int(sum(int(e["ops"]) for e in daily_log)),
            "index_gate": dict(v2_rule_stats["index_gate"]),
            "breadth_gate": dict(v2_rule_stats["breadth_gate"]),
            "dd_brake_daily": dict(v2_rule_stats["dd_brake_daily"]),
            "vol_target": dict(v2_rule_stats["vol_target"]),
            "sector_cap_capped": int(counts.get("sector_capped", 0)),
            "tax_aware_deferred_sells": int(deferred_sells),
            "trade_log": daily_log,
            "daily_scale": daily_scale_by_day,
        },
        "v3": v3_stats,
        "v4": v4_stats,
        "event_sleeves": event_sleeves_out,
        "event_sleeve": event_sleeves_out[0] if event_sleeves_out else None,
    }


# --------------------------------------------------------------------------- #
# Placebos: 20 same-date score shuffles (fast cost-only path, observed cash
# scales reused, trailing stops off) and shuffled month order on monthly
# pre-tax returns (path statistic: maximum drawdown).
# --------------------------------------------------------------------------- #
def _fast_placebo_nav(
    spec: TrialSpec,
    data: EngineData,
    ranked_by_date: Any,
    veto_by_date: Any,
    exec_scales: Mapping[str, float],
    *,
    event_weights_by_day: Optional[Mapping[str, Mapping[str, float]]] = None,
    daily_scale_by_day: Optional[Mapping[str, float]] = None,
) -> List[float]:
    _sleeve_mode = bool(getattr(spec, "sleeves", None))
    lo, hi = run_window(spec)
    ctx = data.ctx
    days = [d for d in ctx.all_days if lo <= d <= hi]
    exec_by_day: Dict[str, str] = {}
    _dates = sorted({d for rd in ranked_by_date for d in rd}) if _sleeve_mode else sorted(ranked_by_date)
    for s_date in _dates:
        pos = bisect.bisect_right(days, s_date)
        if pos < len(days):
            exec_by_day[days[pos]] = s_date
    qty: Dict[str, float] = {}
    cash = CAPITAL_INR
    stale: Dict[str, float] = {}
    navs: List[float] = []

    def _px(ent: str, day: str, open_first: bool) -> Optional[float]:
        _, op, cl = _ctx_quote(data, ent, day)
        return (op or cl) if open_first else (cl or op)

    def _fast_apply(day: str, desired: Mapping[str, float]) -> None:
        nonlocal cash
        for ent in list(qty.keys()):
            px = _px(ent, day, True)
            if px is None or px <= 0.0:
                continue
            cur_val = qty[ent] * px
            tgt = desired.get(ent, 0.0)
            if tgt <= 0.0:
                cash += cur_val * (1.0 - HALF_COST)
                qty.pop(ent, None)
            elif cur_val > tgt + 1.0:
                sell_val = cur_val - tgt
                cash += sell_val * (1.0 - HALF_COST)
                qty[ent] -= sell_val / px
        needs = {}
        for ent, tgt in desired.items():
            px = _px(ent, day, True)
            if px is None or px <= 0.0:
                continue
            need = tgt - qty.get(ent, 0.0) * px
            if need > 1.0:
                needs[ent] = (need, px)
        total_need = sum(v for v, _ in needs.values()) * (1.0 + HALF_COST)
        buy_scale = min(1.0, cash / total_need) if total_need > 0.0 else 0.0
        for ent, (need_val, px) in needs.items():
            principal = need_val * buy_scale
            fee = principal * HALF_COST
            if principal <= 1.0 or cash < principal + fee - 1e-6:
                continue
            cash -= principal + fee
            qty[ent] = qty.get(ent, 0.0) + principal / px

    _event_w: Mapping[str, Mapping[str, float]] = event_weights_by_day or {}
    _daily_scale: Mapping[str, float] = daily_scale_by_day or {}
    _last_fast_base: Dict[str, float] = {}

    for _day_i, day in enumerate(days):
        if day in exec_by_day:
            s_date = exec_by_day[day]
            open_nav = cash + sum(q * (_px(e, day, True) or stale.get(e, 0.0)) for e, q in qty.items())
            if _sleeve_mode:
                desired, _, _info = _select_sleeves(
                    spec, data, s_date,
                    [rd.get(s_date, []) for rd in ranked_by_date],
                    [vd.get(s_date, frozenset()) for vd in veto_by_date],
                    frozenset(qty), open_nav, float(exec_scales.get(day, 1.0)),
                )
            else:
                desired, _ = _select(
                    spec, data, s_date, ranked_by_date.get(s_date, []),
                    veto_by_date.get(s_date, frozenset()), frozenset(qty),
                    open_nav, float(exec_scales.get(day, 1.0)),
                )
            _exec_scale_day = float(exec_scales.get(day, 1.0))
            if _event_w and _exec_scale_day > 0.0 and open_nav > 0.0:
                _last_fast_base = {
                    e: float(v) / _exec_scale_day / float(open_nav)
                    for e, v in desired.items() if float(v) > 0.0
                }
            if _event_w and day in _event_w:
                # Event sleeve held as observed: observed weights replayed.
                for _ent_ev, _w_ev in _event_w[day].items():
                    desired[_ent_ev] = desired.get(_ent_ev, 0.0) + float(_w_ev) * open_nav * _exec_scale_day
            _fast_apply(day, desired)
        elif _event_w and day in _event_w:
            _scale_prev = float(_daily_scale.get(days[_day_i - 1], 1.0)) if _day_i > 0 else 1.0
            _open_nav_ev = cash + sum(
                q * (_px(e, day, True) or stale.get(e, 0.0)) for e, q in qty.items())
            if _open_nav_ev > 0.0:
                _desired_ev: Dict[str, float] = {
                    e: float(w) * _open_nav_ev * _scale_prev
                    for e, w in _last_fast_base.items() if float(w) > 0.0
                }
                for _ent_ev, _w_ev in _event_w[day].items():
                    _desired_ev[_ent_ev] = (
                        _desired_ev.get(_ent_ev, 0.0)
                        + float(_w_ev) * _open_nav_ev * _scale_prev)
                _fast_apply(day, _desired_ev)
        val = cash
        for ent, q in qty.items():
            _, _, cl = _ctx_quote(data, ent, day)
            if cl is not None:
                stale[ent] = cl
            val += q * stale.get(ent, 0.0)
        navs.append(val)
    if qty and navs:
        last = days[-1]
        for ent, q in list(qty.items()):
            px = _px(ent, last, False) or stale.get(ent)
            if px is not None and px > 0.0:
                cash += q * px * (1.0 - HALF_COST)
        navs[-1] = cash
    return navs


def compute_placebos(
    spec: TrialSpec,
    data: EngineData,
    result: Mapping[str, Any],
    ranked_by_date: Any,
    veto_by_date: Any,
    strongest_prove_cagr: float,
    *,
    draws: int = PLACEBO_DRAWS,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """Same-date shuffle p (cost-only excess CAGR) + shuffled-month DD p.

    The shuffle p is pre-tax and cost-only (``placebo_basis``): observed
    and null NAVs both exclude tax, so the placebo p-value is
    anti-conservative when after-tax excess is small.
    """
    rng = np.random.default_rng(int(spec.spec_hash()[:8], 16) if seed is None else int(seed))
    dates = list(result["dates"])
    nav_pt = np.asarray(result["nav_pre_tax"], dtype=np.float64)
    obs_stats = _slice_stats(dates, nav_pt)
    obs_excess = float(obs_stats["cagr"] - strongest_prove_cagr) if math.isfinite(obs_stats["cagr"]) else float("nan")
    null_excess: List[float] = []
    # Event sleeves are held as observed in the placebo: the observed
    # rebalance weight snapshots replay unchanged in every draw (only the
    # score sleeves are shuffled). See docs/research/FACTOR_LOOP.md.
    _event_weights_by_day: Dict[str, Dict[str, float]] = {}
    _has_event_sleeve = bool(result.get("event_sleeves"))
    for _ev_out in result.get("event_sleeves") or []:
        for _rb in _ev_out.get("rebalance_log") or []:
            _day_w = _event_weights_by_day.setdefault(str(_rb["date"]), {})
            for _ent_w, _w_w in (_rb.get("weights") or {}).items():
                _day_w[str(_ent_w)] = _day_w.get(str(_ent_w), 0.0) + float(_w_w)

    def _shuffle_ranked(ranked_map: Mapping[str, List[Tuple[str, float]]]) -> Dict[str, List[Tuple[str, float]]]:
        out_sh: Dict[str, List[Tuple[str, float]]] = {}
        for s_date, rows in ranked_map.items():
            if len(rows) < 2:
                out_sh[s_date] = list(rows)
                continue
            ents = [e for e, _ in rows]
            scs = np.asarray([s for _, s in rows], dtype=np.float64)
            rng.shuffle(scs)
            pairs = sorted(zip(ents, scs), key=lambda t: (-t[1], t[0]))
            out_sh[s_date] = [(e, float(s)) for e, s in pairs]
        return out_sh

    for _ in range(int(draws)):
        if getattr(spec, "sleeves", None):
            # Shuffle each sleeve's scores independently (same-date null per sleeve).
            shuffled_any: Any = [_shuffle_ranked(rd) for rd in ranked_by_date]
        else:
            shuffled_any = _shuffle_ranked(ranked_by_date)
        navs = _fast_placebo_nav(
            spec, data, shuffled_any, veto_by_date, result.get("exec_scales", {}),
            event_weights_by_day=_event_weights_by_day,
            daily_scale_by_day=(result.get("v2") or {}).get("daily_scale") or {},
        )
        st = _slice_stats(dates, navs)
        if math.isfinite(st["cagr"]):
            null_excess.append(float(st["cagr"] - strongest_prove_cagr))
    # Shuffled month order: recompose monthly pre-tax returns, compare max DD.
    months: Dict[str, float] = {}
    prev = CAPITAL_INR
    by_month: Dict[str, float] = {}
    for d, v in zip(dates, nav_pt):
        by_month[str(d)[:7]] = float(v)
    mkeys = sorted(by_month)
    mrets = []
    for k in mkeys:
        mrets.append(by_month[k] / prev - 1.0)
        prev = by_month[k]
    obs_dd = abs(float(obs_stats["max_dd"])) if math.isfinite(obs_stats["max_dd"]) else float("nan")
    null_dd: List[float] = []
    for _ in range(MONTH_SHUFFLE_DRAWS):
        order = rng.permutation(len(mrets)) if mrets else []
        lvl, peak, worst = CAPITAL_INR, CAPITAL_INR, 0.0
        for j in order:
            lvl *= (1.0 + float(mrets[int(j)]))
            peak = max(peak, lvl)
            worst = max(worst, (peak - lvl) / peak if peak > 0 else 0.0)
        null_dd.append(float(worst))
    p_placebo = tl.placebo_p(obs_excess, null_excess) if null_excess and math.isfinite(obs_excess) else 1.0
    p_month = (
        (1.0 + sum(1 for v in null_dd if v >= obs_dd)) / (1.0 + len(null_dd))
        if null_dd and math.isfinite(obs_dd) else 1.0
    )
    _placebo_out: Dict[str, Any] = {
        "placebo_basis": PLACEBO_BASIS,
        "observed_excess_cagr_pretax": obs_excess,
        "placebo_excess_cagrs": null_excess,
        "placebo_p": float(p_placebo),
        "placebo_mean": float(np.mean(null_excess)) if null_excess else float("nan"),
        "shuffled_month_p": float(p_month),
        "shuffled_month_maxdds": null_dd,
        "n_months": len(mrets),
    }
    if _has_event_sleeve:
        _placebo_out["event_sleeve_placebo"] = "held_as_observed"
    return _placebo_out


# --------------------------------------------------------------------------- #
# Verdict against each of the five indices
# --------------------------------------------------------------------------- #
def _index_window_stats(
    data: EngineData, name: str, window: str
) -> Dict[str, Any]:
    lo, hi = WINDOWS[window]
    return _index_stats_between(data, name, lo, hi)


def _index_stats_between(
    data: EngineData, name: str, lo: str, hi: str
) -> Dict[str, Any]:
    pairs = [(str(d)[:10], float(v)) for d, v in data.index_closes.get(name, []) if lo <= str(d)[:10] <= hi]
    if len(pairs) < 3:
        return {"cagr": float("nan"), "sharpe_ann": float("nan"), "max_dd": float("nan"),
                "after_tax_cagr": float("nan"), "n": len(pairs)}
    st = _slice_stats([p[0] for p in pairs], [p[1] for p in pairs])
    gross_mult = pairs[-1][1] / pairs[0][1] if pairs[0][1] > 0 else float("nan")
    net_mult = buy_hold_after_tax_multiple(pairs[0][0], pairs[-1][0], gross_mult, data.tax_rules)
    years = float(st.get("years", float("nan")))
    at_cagr = float(net_mult ** (1.0 / years) - 1.0) if years and math.isfinite(years) and net_mult > 0 else float("nan")
    return {**st, "after_tax_cagr": at_cagr, "gross_multiple": gross_mult}


def compute_verdict(spec: TrialSpec, data: EngineData, result: Mapping[str, Any]) -> Dict[str, Any]:
    """BEATEN only if CAGR >, Sharpe > and DD no deeper in every window.

    Holdout (T-304, multi-regime protocol): when every one of the five
    indices has data for the whole 2016-07-29..2020-12-31 window (e.g. via
    ``--index-history``), all five count toward ``n_beaten``/``n_indices``
    and any proxy rows are recorded under ``index_proxies``. Otherwise the
    legacy behaviour is kept: only ``HOLDOUT_INDICES`` (BSE SENSEX, BSE IPO)
    count, the rest are information only, and ``n_indices`` says so.
    ``passes_all_five`` keeps its literal meaning (all five beaten), so a
    legacy-coverage holdout book can at most beat 2. Holdout also reports
    ``sub_periods`` (2018 small-cap fall, 2020 crash/recovery: book vs each
    index return and worst fall) as information, never as pass bars.
    """
    holdout_all_five = False
    if spec.phase == "live":
        windows = ("live",)
        verdict_indices = INDEX_NAMES
    elif spec.phase == "stress":
        windows = ("stress",)
        verdict_indices = INDEX_NAMES
    elif spec.phase == "holdout":
        windows = ("holdout",)
        _hlo, _hhi = WINDOWS["holdout"]
        if all(_index_covers_window(data, _nm, _hlo, _hhi) for _nm in INDEX_NAMES):
            verdict_indices = INDEX_NAMES
            holdout_all_five = True
        else:
            verdict_indices = HOLDOUT_INDICES
    else:
        windows = ("learn", "check", "prove")
        verdict_indices = INDEX_NAMES
    dates = list(result["dates"])
    nav_at = np.asarray(result["nav_after_tax"], dtype=np.float64)
    strat_by_window: Dict[str, Dict[str, Any]] = {}
    for w in windows:
        wd, wn = window_slice(dates, nav_at, w)
        strat_by_window[w] = _slice_stats(wd, wn)
    indices: Dict[str, Dict[str, Any]] = {}
    n_beaten = 0
    for name in verdict_indices:
        per: Dict[str, Any] = {}
        beaten_all = True
        for w in windows:
            ist = _index_window_stats(data, name, w)
            sst = strat_by_window[w]
            def _depth(x: Any) -> float:
                v = _finite(x)
                return abs(v) if v is not None else float("nan")
            beaten = bool(
                math.isfinite(float(sst["cagr"])) and math.isfinite(float(ist["cagr"]))
                and float(sst["cagr"]) > float(ist["cagr"])
                and math.isfinite(float(sst["sharpe_ann"])) and math.isfinite(float(ist["sharpe_ann"]))
                and float(sst["sharpe_ann"]) > float(ist["sharpe_ann"])
                and _depth(sst["max_dd"]) <= _depth(ist["max_dd"])
            )
            beaten_all = beaten_all and beaten
            per[w] = {"strategy": sst, "index": ist, "beaten": beaten}
        indices[name] = per
        if beaten_all:
            n_beaten += 1
    # Information-only indices for holdout (T-304): stats over the part of
    # the window where the index exists; never counted in n_beaten. Only
    # when all five do not cover the window (legacy coverage).
    info_indices: Dict[str, Dict[str, Any]] = {}
    if spec.phase == "holdout" and not holdout_all_five:
        for _nm in HOLDOUT_INFO_INDICES:
            _ist = _index_window_stats(data, _nm, "holdout")
            info_indices[_nm] = {
                "holdout": {"strategy": strat_by_window["holdout"],
                            "index": _ist, "beaten": False},
                "note": "information only: index exists from 2017-12-01, "
                        "stats cover 2017-12-01..2020-12-31 within the window",
            }
    # Proxy rows (from --index-history): which index rows are a stated
    # proxy for another index, e.g. BSE 250 SMALLCAP before 2017-12-01.
    _proxies_all = getattr(data, "index_proxies", {}) or {}
    index_proxies: Dict[str, Any] = {
        str(k): (dict(v) if isinstance(v, Mapping) else v)
        for k, v in _proxies_all.items() if str(k) in INDEX_NAMES
    }
    # Holdout sub-periods: book vs each index, return + worst fall.
    # Information only — never pass bars, never counted in n_beaten.
    sub_periods: Dict[str, Any] = {}
    if spec.phase == "holdout":
        for _lo, _hi in HOLDOUT_SUBPERIODS:
            _keep = [i for i, d in enumerate(dates) if _lo <= str(d)[:10] <= _hi]
            _sd = [str(dates[i])[:10] for i in _keep]
            _sn = nav_at[_keep] if _keep else np.empty(0)
            _sst = _slice_stats(_sd, _sn)
            _sret = float(_sn[-1] / _sn[0] - 1.0) if len(_sn) >= 2 and _sn[0] > 0 else float("nan")
            _idx_sub: Dict[str, Any] = {}
            for _nm in INDEX_NAMES:
                _ist2 = _index_stats_between(data, _nm, _lo, _hi)
                _gm = _ist2.get("gross_multiple")
                _idx_sub[_nm] = {
                    "index": _ist2,
                    "return": float(_gm - 1.0) if _gm is not None and math.isfinite(float(_gm)) else float("nan"),
                    "worst_fall": _ist2.get("max_dd"),
                }
            sub_periods[f"{_lo}..{_hi}"] = {
                "start": _lo, "end": _hi,
                "strategy": {**_sst, "return": _sret, "worst_fall": _sst.get("max_dd")},
                "indices": _idx_sub,
                "note": "information only; not a pass bar",
            }
    # Strongest assessed index by CAGR in the ledger window.
    ledger_window = spec.phase if spec.phase in ("live", "stress", "holdout") else "prove"
    cagrs = {n: float(indices[n][ledger_window]["index"]["cagr"]) for n in verdict_indices}
    finite = {n: c for n, c in cagrs.items() if math.isfinite(c)}
    strongest = max(finite, key=finite.get) if finite else None
    excess_by_window: Dict[str, Dict[str, Any]] = {}
    sd, sn = window_slice(dates, nav_at, ledger_window)
    if strongest is not None and len(sn) >= 5:
        bench = data.aligned_index(strongest, sd)
        excess_by_window[ledger_window] = excess_stats(sn, bench)
        strongest_cagr = float(finite[strongest])
    else:
        strongest_cagr = float("nan")
    return {
        "windows": list(windows),
        "strategy": strat_by_window,
        "indices": indices,
        "n_beaten": int(n_beaten),
        "n_indices": int(len(verdict_indices)),
        "info_indices": info_indices,
        "index_proxies": index_proxies,
        "holdout_all_five": bool(holdout_all_five),
        "sub_periods": sub_periods,
        "index_history_sha256": str((getattr(data, "index_history_meta", None) or {}).get("sha256") or "") or None,
        "passes_all_five": bool(n_beaten == len(INDEX_NAMES)),
        "strongest_index": strongest,
        "strongest_cagr": strongest_cagr,
        "excess": excess_by_window,
    }


# --------------------------------------------------------------------------- #
# Ledger: locked trial-id allocation and one-row atomic append in the
# existing trials.csv schema (global BH / deflated Sharpe count every trial)
# --------------------------------------------------------------------------- #
class LedgerLock:
    """Exclusive .lock file in the ledger dir (one writer at a time)."""

    def __init__(self, ledger_dir: Path, timeout: float = 120.0) -> None:
        self._dir = Path(ledger_dir)
        self._path = self._dir / ".lock"
        self._timeout = float(timeout)

    def __enter__(self) -> "LedgerLock":
        self._dir.mkdir(parents=True, exist_ok=True)
        start = time.time()
        while True:
            try:
                fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {_utc_now()}\n".encode("utf-8"))
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    age = time.time() - self._path.stat().st_mtime
                except OSError:
                    age = 0.0
                if age > 600.0:  # stale lock from a dead writer: steal it
                    try:
                        self._path.unlink()
                        continue
                    except OSError:
                        pass
                if time.time() - start > self._timeout:
                    raise LedgerLockTimeout(f"ledger lock held > {self._timeout}s: {self._path}")
                time.sleep(0.05)

    def __exit__(self, *exc: Any) -> None:
        try:
            self._path.unlink()
        except OSError:
            pass


def allocate_trial_id(ledger_dir: Path) -> str:
    """Next W3-<NNNN> id from the ledger (call under LedgerLock)."""
    mx = 0
    path = Path(ledger_dir) / sr.TRIALS_FILE
    if path.exists() and path.stat().st_size > 0:
        try:
            df = pd.read_csv(path, usecols=["book"])
            for b in df["book"].astype(str):
                m = b.strip()
                if m.startswith("W3-") and m[3:].isdigit():
                    mx = max(mx, int(m[3:]))
        except Exception:
            pass
    return f"W3-{mx + 1:04d}"


def _ledger_row(
    spec: TrialSpec,
    data: EngineData,
    result: Optional[Mapping[str, Any]],
    verdict: Optional[Mapping[str, Any]],
    placebos: Optional[Mapping[str, Any]],
    *,
    fingerprint: str,
    run_id: str,
    ran_at: str,
    seconds: float,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    phase = "live" if spec.phase == "live" else "prove"
    row: Dict[str, Any] = {
        "run_id": run_id, "ran_at_utc": ran_at, "snapshot": data.snapshot_name,
        "fingerprint": fingerprint, "spec_hash": spec.spec_hash(),
        "book_key": f"{spec.trial_id}@{spec.spec_hash()}", "book": spec.trial_id,
        "description": f"{spec.hypothesis} | {spec.expected}"[:500],
        "phase": phase, "status": "error" if error else "ok",
        "start": None, "end": None, "days": 0, "years": float("nan"),
        "initial_alloc_inr": CAPITAL_INR, "final_alloc_inr": float("nan"),
        "strategy_cagr": float("nan"), "b5_cagr": float("nan"), "excess_cagr": float("nan"),
        "portfolio_cagr": float("nan"), "max_strategy_dd": float("nan"), "max_portfolio_dd": float("nan"),
        "strategy_killed_flag": False, "portfolio_breach_flag": False,
        "kill_date": None, "kill_reason": error or None, "kill_missing_quote": 0,
        "costs_inr": float("nan"), "taxes_inr": float("nan"), "trades": 0,
        "vetoed_count": 0, "reg30_vetoed_count": 0, "penny_rejected": 0,
        "penny_exception_count": 0, "adv_capped_count": 0, "stopped_out_count": 0,
        "clean_excluded_count": 0, "regime_bear_rebalances": 0, "breadth_bear_rebalances": 0,
        "avg_gross_weight": 1.0, "sharpe_period": float("nan"), "sharpe_ann": float("nan"),
        "raw_sharpe_ann": float("nan"), "skew": 0.0, "kurt": 3.0, "n_obs": 0,
        "excess_nw_t": float("nan"), "p_value": 1.0,
        "run_n_trials": float("nan"), "run_bh_q": float("nan"), "run_bh_survive": None,
        "run_deflated_sharpe": float("nan"), "dd_brake_trims": 0,
        "trial_id": spec.trial_id, "spec_phase": spec.phase,
        "n_beaten": float("nan"), "passes_all_five": None,
        "placebo_basis": PLACEBO_BASIS,
        "placebo_p": float("nan"), "shuffled_month_p": float("nan"),
        "compute_seconds": round(float(seconds), 3), "pretax_cagr": float("nan"),
        "brake_scaled_rebalances": 0, "name_capped": float("nan"),
        "avg_cash_share": float("nan"), "days_cash_over_half": float("nan"),
        "v2_days_in_cash": 0, "v2_gate_trades": 0, "v2_brake_trades": 0,
        "v2_vol_trades": 0, "v2_turnover": float("nan"), "v2_deferred_tax_sells": 0,
        "v3_avg_sessions": float("nan"), "v3_max_sessions": float("nan"),
        "v3_multi_session_share": float("nan"), "v3_dropped_buy_value_inr": float("nan"),
        "v3_dropped_buy_orders": 0, "v3_forced_sell_orders": 0,
    }
    # --index-history provenance: columns added only when the override was
    # used, so default-off ledger rows keep their exact legacy schema.
    _ih = getattr(data, "index_history_meta", None) or {}
    if _ih.get("sha256"):
        row["index_history_path"] = _ih.get("path")
        row["index_history_sha256"] = _ih.get("sha256")
    if error or result is None or verdict is None:
        return row
    dates = list(result["dates"])
    nav_at = np.asarray(result["nav_after_tax"], dtype=np.float64)
    ledger_window = spec.phase if spec.phase in ("live", "stress", "holdout") else "prove"
    strat = verdict["strategy"][ledger_window]
    excess = (verdict.get("excess") or {}).get(ledger_window, {})
    depth = abs(float(strat["max_dd"])) if math.isfinite(float(strat.get("max_dd", float("nan")))) else float("nan")
    counts = result.get("counts", {})
    cash_share = np.asarray(result.get("cash_share", []), dtype=np.float64)
    pret = _slice_stats(dates, np.asarray(result["nav_pre_tax"], dtype=np.float64))
    row.update({
        "start": dates[0], "end": dates[-1], "days": len(dates),
        "years": float(strat.get("years", float("nan"))),
        "final_alloc_inr": float(nav_at[-1]) if len(nav_at) else float("nan"),
        "strategy_cagr": float(strat["cagr"]), "b5_cagr": float(verdict["strongest_cagr"]),
        "excess_cagr": float(strat["cagr"] - verdict["strongest_cagr"])
        if math.isfinite(float(verdict["strongest_cagr"])) else float("nan"),
        "portfolio_cagr": float(strat["cagr"]),
        "max_strategy_dd": depth, "max_portfolio_dd": depth,
        "kill_reason": None,
        "costs_inr": float(result["costs_inr"]), "taxes_inr": float(result["taxes_inr"]),
        "trades": int(result["trades"]),
        "vetoed_count": int(counts.get("vetoed", 0)), "penny_rejected": int(counts.get("penny_reject", 0)),
        "adv_capped_count": int(counts.get("adv_capped", 0)),
        "stopped_out_count": int(result.get("stopped_out_count", 0)),
        "regime_bear_rebalances": int(result.get("regime_bear_rebalances", 0)),
        "avg_gross_weight": float(result.get("avg_gross_weight", 1.0)),
        "sharpe_period": float(excess.get("sharpe_period", float("nan"))),
        "sharpe_ann": float(excess.get("sharpe_ann", float("nan"))),
        "raw_sharpe_ann": float(strat["sharpe_ann"]),
        "skew": float(excess.get("skew", 0.0)), "kurt": float(excess.get("kurt", 3.0)),
        "n_obs": int(excess.get("n_obs", 0)), "excess_nw_t": float(excess.get("nw_t", float("nan"))),
        "p_value": float(excess.get("p_value", 1.0)),
        "dd_brake_trims": int(result.get("brake_scaled_rebalances", 0)),
        "brake_scaled_rebalances": int(result.get("brake_scaled_rebalances", 0)),
        "n_beaten": int(verdict["n_beaten"]), "passes_all_five": bool(verdict["passes_all_five"]),
        "placebo_basis": str((placebos or {}).get("placebo_basis") or PLACEBO_BASIS),
        "placebo_p": float((placebos or {}).get("placebo_p", float("nan"))),
        "shuffled_month_p": float((placebos or {}).get("shuffled_month_p", float("nan"))),
        "pretax_cagr": float(pret["cagr"]),
        "avg_cash_share": float(np.mean(cash_share)) if len(cash_share) else float("nan"),
        "days_cash_over_half": int(np.sum(cash_share > 0.5)) if len(cash_share) else 0,
        "v2_days_in_cash": int((result.get("v2") or {}).get("days_in_cash", 0)),
        "v2_gate_trades": int(((result.get("v2") or {}).get("index_gate") or {}).get("trades", 0))
        + int(((result.get("v2") or {}).get("breadth_gate") or {}).get("trades", 0)),
        "v2_brake_trades": int(((result.get("v2") or {}).get("dd_brake_daily") or {}).get("trades", 0)),
        "v2_vol_trades": int(((result.get("v2") or {}).get("vol_target") or {}).get("trades", 0)),
        "v2_turnover": float((result.get("v2") or {}).get("turnover", float("nan"))),
        "v2_deferred_tax_sells": int((result.get("v2") or {}).get("tax_aware_deferred_sells", 0)),
        "v3_avg_sessions": float((result.get("v3") or {}).get("avg_sessions", float("nan"))),
        "v3_max_sessions": float((result.get("v3") or {}).get("max_sessions_observed", float("nan"))),
        "v3_multi_session_share": float((result.get("v3") or {}).get("multi_session_share", float("nan"))),
        "v3_dropped_buy_value_inr": float((result.get("v3") or {}).get("dropped_buy_value_inr", float("nan"))),
        "v3_dropped_buy_orders": int((result.get("v3") or {}).get("dropped_buy_orders", 0)),
        "v3_forced_sell_orders": int((result.get("v3") or {}).get("forced_sell_orders", 0)),
    })
    return row


def append_trial_row(
    ledger_dir: Path,
    spec: TrialSpec,
    data: EngineData,
    result: Optional[Mapping[str, Any]],
    verdict: Optional[Mapping[str, Any]],
    placebos: Optional[Mapping[str, Any]],
    *,
    seconds: float,
    error: Optional[str] = None,
) -> Tuple[str, str]:
    """Allocate the trial id and append one ledger row under the lock."""
    ledger_dir = Path(ledger_dir)
    run_id = f"{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
    ran_at = _utc_now()
    fp = trial_fingerprint(data, spec)
    with LedgerLock(ledger_dir):
        trial_id = allocate_trial_id(ledger_dir)
        spec_id = spec.with_trial_id(trial_id)
        row = _ledger_row(spec_id, data, result, verdict, placebos,
                          fingerprint=fp, run_id=run_id, ran_at=ran_at,
                          seconds=seconds, error=error)
        new_rows = pd.DataFrame([row])
        trials = sr.merge_trials(sr.read_trials(ledger_dir), new_rows)
        meta = {"run_id": run_id, "ran_at_utc": ran_at, "snapshot": data.snapshot_name,
                "fingerprint": fp, "book_set": BOOK_SET, "seconds": round(float(seconds), 3)}
        if not trials.empty:
            sr.write_ledger(ledger_dir, trials, meta)
        sr.append_run(ledger_dir, {**meta, "trial_id": trial_id, "book_set": BOOK_SET,
                                   "n_rows": 1, "components": data.fingerprint_parts})
    return trial_id, run_id


# --------------------------------------------------------------------------- #
# Post-mortem skeleton and breakdowns
# --------------------------------------------------------------------------- #
def _pct(x: Any) -> str:
    v = _finite(x)
    return "n/a" if v is None else f"{v * 100.0:+.1f}%"


def _num(x: Any, dp: int = 2) -> str:
    v = _finite(x)
    return "n/a" if v is None else f"{v:.{dp}f}"


def _regime_bull_mask(data: EngineData, days: Sequence[str]) -> np.ndarray:
    """True where NIFTY 500 TRI >= its trailing 200-day mean (causal, EOD)."""
    levels = data.aligned_index(REGIME_INDEX, days)
    out = np.ones(len(days), dtype=bool)
    for i in range(len(days)):
        lo = max(0, i - 199)
        win = levels[lo:i + 1]
        win = win[np.isfinite(win)]
        if len(win) >= 200 and np.isfinite(levels[i]):
            out[i] = bool(levels[i] >= float(np.mean(win)))
    return out


def _monthly_returns(dates: Sequence[str], navs: Sequence[float]) -> List[Tuple[str, float]]:
    by_month: Dict[str, float] = {}
    for d, v in zip(dates, navs):
        by_month[str(d)[:7]] = float(v)
    out: List[Tuple[str, float]] = []
    prev = CAPITAL_INR
    for k in sorted(by_month):
        out.append((k, by_month[k] / prev - 1.0 if prev > 0 else 0.0))
        prev = by_month[k]
    return out


def _group_pnl(
    entity_pnl: Mapping[str, float], entity_meta: Mapping[str, Mapping[str, Any]], key: str
) -> List[Tuple[str, float, int]]:
    agg: Dict[str, List[float]] = {}
    for ent, pnl in entity_pnl.items():
        g = str((entity_meta.get(ent) or {}).get(key) or "unknown")
        slot = agg.setdefault(g, [0.0, 0.0])
        slot[0] += float(pnl)
        slot[1] += 1.0
    return sorted(((g, v[0], int(v[1])) for g, v in agg.items()), key=lambda t: -t[1])


def _write_postmortem_file(
    trial_id: str,
    spec: TrialSpec,
    data: EngineData,
    result: Optional[Mapping[str, Any]],
    verdict: Optional[Mapping[str, Any]],
    placebos: Optional[Mapping[str, Any]],
    out_dir: Path,
    *,
    error: Optional[str] = None,
    seconds: Optional[float] = None,
) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{trial_id}.md"
    lines: List[str] = [
        f"# {trial_id} post-mortem (T-275 factor loop)",
        "",
        f"- Snapshot: `{data.snapshot_name}`; spec hash `{spec.spec_hash()}`; phase `{spec.phase}`",
        f"- Score: {list(spec.score)}; n_stocks {spec.n_stocks}; sleeves {spec.sleeves}; weighting `{spec.weighting}`; "
        f"rank_buffer {spec.rank_buffer}; cash `{spec.cash_rule}`; stop {spec.stop_rule}",
        f"- Filters: {list(spec.filters) or 'none'}; vetoes: {list(spec.vetoes) or 'none'}",
        f"- Compute seconds (warm cache): {_num(seconds, 2)}",
        "",
        "## Hypothesis and expected",
        "",
        f"Hypothesis: {spec.hypothesis}",
        "",
        f"Expected: {spec.expected}",
        "",
    ]
    if error or result is None or verdict is None:
        lines += [
            "## Result",
            "",
            f"ERROR: {error}",
            "",
            "## Why it worked or failed",
            "",
            "TODO",
            "",
            "## Next trial and why",
            "",
            "TODO",
            "",
        ]
        path.write_text("\n".join(lines), encoding="utf-8")
        return path
    windows = verdict["windows"]
    lines += ["## Results by index and window (strategy after cost and tax)", ""]
    lines.append("| Index | Window | Strat CAGR | Index CAGR | Strat Sharpe | Index Sharpe | Strat maxDD | Index maxDD | Index after-tax CAGR | Beaten |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for name in [n for n in INDEX_NAMES if n in verdict["indices"]]:
        for w in windows:
            cell = verdict["indices"][name][w]
            s, i = cell["strategy"], cell["index"]
            lines.append(
                f"| {name} | {w} | {_pct(s['cagr'])} | {_pct(i['cagr'])} | {_num(s['sharpe_ann'])} | "
                f"{_num(i['sharpe_ann'])} | {_pct(s['max_dd'])} | {_pct(i['max_dd'])} | "
                f"{_pct(i.get('after_tax_cagr'))} | {'yes' if cell['beaten'] else 'no'} |"
            )
    lines += [
        "",
        f"Indices beaten in every window: **{verdict['n_beaten']}/{verdict.get('n_indices', 5)}**; passes all five: **{verdict['passes_all_five']}**.",
        f"Strongest index (ledger window): `{verdict['strongest_index']}` CAGR {_pct(verdict['strongest_cagr'])}.",
        "",
    ]
    if verdict.get("index_history_sha256"):
        lines.append(
            f"Index history (--index-history): sha256 `{verdict['index_history_sha256']}` "
            f"(from `{(getattr(data, 'index_history_meta', None) or {}).get('path')}`).")
    _prox = verdict.get("index_proxies") or {}
    if _prox:
        lines.append("Index proxy rows (stated proxies, not native history):")
        for _pn in sorted(_prox):
            _pi = _prox[_pn] if isinstance(_prox[_pn], Mapping) else {}
            lines.append(
                f"- {_pn}: {_pi.get('proxy')} proxy rows {_pi.get('first_date')}..{_pi.get('last_date')} "
                f"({ _pi.get('n_rows')} rows; e.g. BSE 250 SmallCap before 2017-12-01 = NIFTY SMALLCAP 250 proxy).")
    if verdict.get("sub_periods"):
        lines += [
            "",
            "## Holdout sub-periods (information only, not pass bars)",
            "",
            "| Sub-period | Series | Return | Worst fall |",
            "|---|---|---|---|",
        ]
        for _lab in verdict["sub_periods"]:
            _sub = verdict["sub_periods"][_lab]
            _ss = _sub.get("strategy") or {}
            lines.append(f"| {_lab} | Strategy (after cost and tax) | {_pct(_ss.get('return'))} | {_pct(_ss.get('worst_fall'))} |")
            for _nm in INDEX_NAMES:
                _cell = (_sub.get("indices") or {}).get(_nm) or {}
                lines.append(f"| {_lab} | {_nm} | {_pct(_cell.get('return'))} | {_pct(_cell.get('worst_fall'))} |")
        lines.append("")
    lines += [
        "## By calendar year (after-tax strategy vs strongest index, total return)",
        "",
        "| Year | Strategy | Index |",
        "|---|---|---|",
    ]
    dates = list(result["dates"])
    nav_at = np.asarray(result["nav_after_tax"], dtype=np.float64)
    bench = data.aligned_index(verdict["strongest_index"] or INDEX_NAMES[0], dates) if verdict["strongest_index"] else np.full(len(dates), np.nan)
    years = sorted({str(d)[:4] for d in dates})
    for yr in years:
        idxs = [k for k, d in enumerate(dates) if str(d)[:4] == yr]
        if not idxs:
            continue
        base = idxs[0] - 1
        s_ret = float(nav_at[idxs[-1]] / (nav_at[base] if base >= 0 else CAPITAL_INR) - 1.0)
        b0 = bench[base] if base >= 0 else bench[idxs[0]]
        b_ret = float(bench[idxs[-1]] / b0 - 1.0) if np.isfinite(b0) and np.isfinite(bench[idxs[-1]]) and b0 else float("nan")
        lines.append(f"| {yr} | {_pct(s_ret)} | {_pct(b_ret)} |")
    lines += [
        "",
        "## By market regime (NIFTY 500 TRI vs 200-day average)",
        "",
        "| Regime | Days | Compounded strategy return | Daily Sharpe (ann.) |",
        "|---|---|---|---|",
    ]
    bull = _regime_bull_mask(data, dates)
    if len(nav_at) == len(dates) and len(nav_at) > 1:
        rets = nav_at[1:] / nav_at[:-1] - 1.0
        for label, mask in (("above (bull)", bull[1:]), ("below (bear)", ~bull[1:])):
            r = rets[mask]
            comp = float(np.prod(1.0 + r) - 1.0) if len(r) else float("nan")
            sd = float(np.std(r, ddof=1)) if len(r) > 1 else 0.0
            shp = float(np.mean(r)) / sd * math.sqrt(252.0) if sd > 1e-12 else float("nan")
            lines.append(f"| {label} | {len(r)} | {_pct(comp)} | {_num(shp)} |")
    lines += ["", "## By sector and size tercile (realised P&L, Rs)", "", "| Sector | P&L | Names |", "|---|---|---|"]
    for g, pnl, n in _group_pnl(result.get("entity_pnl", {}), result.get("entity_meta", {}), "sector"):
        lines.append(f"| {g} | {pnl:,.0f} | {n} |")
    lines += ["", "| Size tercile | P&L | Names |", "|---|---|---|"]
    for g, pnl, n in _group_pnl(result.get("entity_pnl", {}), result.get("entity_meta", {}), "size_tercile"):
        lines.append(f"| {g} | {pnl:,.0f} | {n} |")
    monthly = _monthly_returns(dates, nav_at)
    hit = (sum(1 for _, r in monthly if r > 0.0) / len(monthly)) if monthly else float("nan")
    lines += [
        "",
        f"Month hit rate: {_pct(hit)} ({sum(1 for _, r in monthly if r > 0.0)}/{len(monthly)} positive months).",
        "",
        "## Best and worst holdings (realised P&L, Rs)",
        "",
    ]
    pnl_sorted = sorted((result.get("entity_pnl") or {}).items(), key=lambda kv: -kv[1])
    lines.append("Best: " + ("; ".join(f"{e} {v:,.0f}" for e, v in pnl_sorted[:5]) or "none") + ".")
    lines.append("")
    lines.append("Worst: " + ("; ".join(f"{e} {v:,.0f}" for e, v in pnl_sorted[-5:][::-1]) or "none") + ".")
    sess = result.get("sessions_needed") or []
    lines += [
        "",
        f"Build sessions needed (2% of ADV/day): max {max(sess) if sess else 'n/a'}, mean {_num(float(np.mean(sess)) if sess else float('nan'), 1)}.",
        f"Costs Rs {float(result.get('costs_inr', 0.0)):,.0f}; tax Rs {float(result.get('taxes_inr', 0.0)):,.0f}; trades {result.get('trades', 0)}.",
        "",
        "## Placebo",
        "",
        f"Same-date shuffle p (cost-only excess CAGR vs strongest): {_num((placebos or {}).get('placebo_p'), 3)} "
        f"(observed {_pct((placebos or {}).get('observed_excess_cagr_pretax'))}, null mean {_pct((placebos or {}).get('placebo_mean'))}). "
        f"Shuffled-month-order p (max DD): {_num((placebos or {}).get('shuffled_month_p'), 3)}.",
        "",
        f"- Placebo basis: `{(placebos or {}).get('placebo_basis') or PLACEBO_BASIS}` "
        "(`placebo_basis=pre_tax_cost_only`): cost-only and pre-tax; the shuffles reuse "
        "the observed cash scales and run without tax or trailing stops.",
        "- The placebo p-value is anti-conservative when after-tax excess is small: "
        "tax drag is absent from both the observed and null placebo paths, so a "
        "pre-tax edge can look significant while the after-tax edge is not.",
        "",
        "## Engine v2 daily risk rules",
        "",
    ]
    _v2 = result.get("v2") or {}
    lines.append(f"Days in cash (no holdings at close): {_v2.get('days_in_cash', 0)} of {len(dates)}; "
                 f"days with cash over half: {_v2.get('days_cash_over_half', 0)}.")
    lines.append(f"Daily-rule trades: {_v2.get('daily_trades', 0)}; "
                 f"turnover (traded value / mean NAV): {_num(_v2.get('turnover'), 2)}x.")
    for _rule in ("index_gate", "breadth_gate", "dd_brake_daily", "vol_target"):
        _st = _v2.get(_rule) or {}
        lines.append(f"- {_rule}: trades {_st.get('trades', 0)}, events {_st.get('events', 0)}, "
                     f"days scaled below 1 {_st.get('off_days', 0)}.")
    lines.append(f"Tax-aware hold deferred sells: {_v2.get('tax_aware_deferred_sells', 0)}; "
                 f"sector-cap rejections: {_v2.get('sector_cap_capped', 0)}.")
    lines.append(
        f"Spec: index_gate {spec.index_gate}; breadth_gate {spec.breadth_gate}; "
        f"dd_brake_daily {spec.dd_brake_daily}; vol_target {spec.vol_target}; "
        f"sector_cap {spec.sector_cap}; tax_aware_hold {spec.tax_aware_hold}."
    )
    _v3 = result.get("v3") or {}
    lines += [
        "",
        "## Engine v3 staged execution and warm-up",
        "",
        f"Spec: execution {spec.execution}; extended_warmup {spec.extended_warmup}; phase `{spec.phase}`.",
        f"Orders: {_v3.get('orders', 0)} (buys {_v3.get('buy_orders', 0)}, sells {_v3.get('sell_orders', 0)}, "
        f"cancelled {_v3.get('cancelled_orders', 0)}); average sessions {_num(_v3.get('avg_sessions'), 2)}, "
        f"maximum sessions observed {_v3.get('max_sessions_observed', 0)}, "
        f"share needing more than one session {_num(_v3.get('multi_session_share'), 3)}.",
        f"Dropped buys: {_v3.get('dropped_buy_orders', 0)} holding Rs {_num(_v3.get('dropped_buy_value_inr'), 0)} "
        f"never invested (cash drag); forced sells after max_sessions: {_v3.get('forced_sell_orders', 0)} "
        f"(Rs {_num(_v3.get('forced_sell_value_inr'), 0)}).",
        "",
    ]
    _v4 = result.get("v4") or {}
    lines += [
        "",
        "## Engine v4 sleeves",
        "",
        f"Sleeves enabled: {_v4.get('enabled', False)}; spec sleeves: {spec.sleeves}.",
        f"Method: {_v4.get('method', 'n/a')}",
        f"Average overlap between sleeves: {_num(_v4.get('avg_overlap_share'), 3)} share of unique names "
        f"({_num(_v4.get('avg_overlap_names'), 1)} names per rebalance).",
        "",
        "| Sleeve | Weight | n_stocks | Names ever | Avg membership | P&L (Rs) | Drawdown contribution |",
        "|---|---|---|---|---|---|---|",
    ]
    for _ps in _v4.get("per_sleeve") or []:
        lines.append(
            f"| {_ps.get('index')} | {_num(_ps.get('weight'), 2)} | {_ps.get('n_stocks')} | "
            f"{_ps.get('n_names_ever')} | {_num(_ps.get('avg_membership_size'), 1)} | "
            f"{float(_ps.get('pnl_inr', 0.0)):,.0f} | {_pct(_ps.get('dd_contribution'))} |"
        )
    lines.append(f"Unattributed P&L (Rs): {float(_v4.get('unattributed_pnl_inr', 0.0)):,.0f}.")
    for _ev_out in result.get("event_sleeves") or []:
        lines.append(
            f"Event sleeve {_ev_out.get('index')} (weight {_ev_out.get('weight')}, "
            f"config {_ev_out.get('config')}): events seen {_ev_out.get('events_seen')}, "
            f"qualified {_ev_out.get('qualified')}, entered {_ev_out.get('entered')}, "
            f"skipped max_positions {_ev_out.get('skipped_max_positions')}, "
            f"gate {_ev_out.get('skipped_gate')}, ineligible {_ev_out.get('skipped_ineligible')}, "
            f"already held {_ev_out.get('skipped_already_held')}; "
            f"average holding count {_num(_ev_out.get('average_holding_count'), 2)}.")
        if _ev_out.get("mode") == "season_batch":
            lines.append(
                f"Season-batch sleeve {_ev_out.get('index')}: seasons seen {_ev_out.get('seasons_seen')}, "
                f"batches entered {_ev_out.get('batches_entered')}, batches skipped (gate) "
                f"{_ev_out.get('batches_skipped')}, names ranked per season median "
                f"{_num(_ev_out.get('names_ranked_per_season_median'), 1)}, entered {_ev_out.get('entered')}, "
                f"ineligible skips {_ev_out.get('skipped_ineligible')}, exits by hold expiry "
                f"{_ev_out.get('exits_expiry')}, exits by batch replacement {_ev_out.get('exits_replacement')}.")
    if result.get("event_sleeves"):
        lines.append(
            "Event-sleeve placebo: held as observed (observed rebalance weights replay "
            "unchanged in every shuffle draw; only score sleeves are shuffled; "
            "`event_sleeve_placebo=held_as_observed`).")
    lines.append(
        f"Drawdown window: peak {_v4.get('dd_peak_day')}, trough {_v4.get('dd_trough_day')} "
        "(contributions are attributed holdings value lost from the worst-drawdown episode peak day to its trough day, as a share of the NAV on that peak day).")
    lines += [
        "",
        "## Why it worked or failed",
        "",
        "TODO",
        "",
        "## Next trial and why",
        "",
        "TODO",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def postmortem_complete(trial_id: str, postmortem_dir: Path = DEFAULT_POSTMORTEM_DIR) -> bool:
    """True only when the post-mortem exists and no TODO marker remains."""
    path = Path(postmortem_dir) / f"{trial_id}.md"
    if not path.exists():
        return False
    return "TODO" not in path.read_text(encoding="utf-8", errors="ignore")


# --------------------------------------------------------------------------- #
# 2026 guard and live-look logging
# --------------------------------------------------------------------------- #
LOCK_SIGNATURE_EXCLUDE = frozenset({"hypothesis", "expected", "phase", "lock_id", "trial_id"})


def locked_signature(spec: TrialSpec) -> str:
    """Hash of the economic fields of a spec (text, phase, lock id and trial id excluded).

    A lock record stores it as ``engine_signature``; the 2026 guard refuses
    any live spec whose signature differs, so the strategy that runs blind
    is the strategy that was locked. ``index_gate.reentry_sma_days`` is an
    economic field inside the gate dict and is present in the payload only
    when set on the spec, so unlocked/unset specs keep their signature.
    ``corr_skip`` is likewise present only when set, so default-off specs
    (including the locked v1) keep their signature.
    """
    payload = spec.to_dict()
    for k in LOCK_SIGNATURE_EXCLUDE:
        payload.pop(k, None)
    for k in V2_SPEC_FIELDS:
        if payload.get(k) is None:
            payload.pop(k, None)
    if payload.get("execution") is None:
        payload.pop("execution", None)
    if payload.get("corr_skip") is None:
        payload.pop("corr_skip", None)
    if not payload.get("extended_warmup"):
        payload.pop("extended_warmup", None)
    blob = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _live_looks_for(lock_id: str, live_looks: Path) -> int:
    """Number of live (2026) looks logged for ``lock_id``.

    Blind looks (entries carrying ``blind_period``) never count here:
    one look per lock per period, and the pools are separate."""
    p = Path(live_looks)
    if not p.exists():
        return 0
    n = 0
    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise LiveGuardError(f"live looks file {p} is not valid UTF-8: {exc}") from exc
    for i, line in enumerate(text.splitlines(), 1):
        try:
            entry = json.loads(line)
        except ValueError as exc:
            # Fail closed, like the blind counter and the checker's counters.
            raise LiveGuardError(f"live looks file {p} line {i} is malformed: {exc}") from exc
        if not isinstance(entry, Mapping):
            raise LiveGuardError(f"live looks file {p} line {i} is not a JSON object")
        if entry.get("blind_period"):
            continue
        if entry.get("lock_id") == lock_id:
            n += 1
    return n


def check_live_guard(spec: TrialSpec, locks_dir: Path = DEFAULT_LOCK_DIR,
                     live_looks: Path = DEFAULT_LIVE_LOOKS,
                     index_history_path: Optional[Path] = None) -> None:
    """Refuse any window touching 2026 unless a matching lock record allows ONE look.

    Rules (Shivam: 2026 is looked at once per locked version): the lock record
    must exist; its ``engine_signature`` must equal the live spec's
    :func:`locked_signature` (a record without one never authorises a run);
    and no live look may be logged for that lock id yet (a second look needs
    a new locked version).

    Index-history binding (``--index-history``, default off): when the lock
    record carries an ``index_history`` file entry, the run must pass that
    file (``index_history_path``) and its sha256 must equal the locked
    sha256 — a missing file, a different file, or no file refuses (a
    same-hash copy at another path passes). A lock made without the
    override refuses a run that passes one. Locks without the entry plus
    runs without it are unchanged.
    """
    lo, hi = run_window(spec)
    if hi < "2026-01-01" and spec.phase != "live":
        return
    lock_id = (spec.lock_id or "").strip()
    if lock_id:
        locks_dir = Path(locks_dir)
        for cand in (locks_dir / f"{lock_id}.json", locks_dir / lock_id):
            if not cand.exists():
                continue
            try:
                rec = json.loads(cand.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise LiveGuardError(f"lock record {cand} is not valid JSON: {exc}") from exc
            sig = rec.get("engine_signature")
            if not sig:
                raise LiveGuardError(f"lock record {cand} has no engine_signature; re-lock with the engine lock command")
            if sig != locked_signature(spec):
                raise LiveGuardError(
                    f"live spec differs from the locked strategy (signature {locked_signature(spec)} vs {sig})")
            locked_ih = rec.get("index_history")
            locked_ih_sha = locked_ih.get("sha256") if isinstance(locked_ih, Mapping) else None
            if locked_ih is not None and not locked_ih_sha:
                raise LiveGuardError(
                    f"lock record {cand} has an index_history entry without a sha256; "
                    "re-lock with the engine lock command")
            if locked_ih_sha:
                if index_history_path is None:
                    raise LiveGuardError(
                        f"lock {lock_id!r} was made with --index-history (sha256 {locked_ih_sha}); "
                        "pass that file (--index-history) for the live run")
                ih_path = Path(index_history_path)
                if not ih_path.is_file():
                    raise LiveGuardError(
                        f"index-history file passed for the live run does not exist or is not a file: {ih_path}")
                actual_ih_sha = _sha256_file(ih_path)
                if actual_ih_sha != locked_ih_sha:
                    raise LiveGuardError(
                        f"index-history file {ih_path} (sha256 {actual_ih_sha}) does not match "
                        f"the lock record's index-history sha256 ({locked_ih_sha}); "
                        "refusing substituted input")
            elif index_history_path is not None:
                raise LiveGuardError(
                    f"lock {lock_id!r} was made without --index-history; refusing a live run "
                    f"that passes one ({index_history_path})")
            if _live_looks_for(lock_id, Path(live_looks)) > 0:
                raise LiveGuardError(
                    f"lock {lock_id!r} already had its one 2026 look (see {live_looks}); a second look needs a new locked version")
            return
    raise LiveGuardError(
        f"refusing window {lo}..{hi}: 2026 needs --lock-id with a record in {locks_dir} "
        f"(got lock_id={lock_id or None!r})"
    )


def log_live_look(spec: TrialSpec, live_looks: Path) -> None:
    live_looks = Path(live_looks)
    live_looks.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts_utc": _utc_now(), "trial_id": spec.trial_id, "lock_id": spec.lock_id,
           "phase": spec.phase, "window": list(run_window(spec)), "spec_hash": spec.spec_hash()}
    with live_looks.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")


class _LiveLooksLock:
    """Exclusive ``.lock`` beside the live-looks file (the LedgerLock pattern).

    Held across blind check+append so two writers cannot both spend the
    one look per lock per blind period."""

    def __init__(self, live_looks: Path, timeout: float = 120.0) -> None:
        self._path = Path(str(live_looks) + ".lock")
        self._timeout = float(timeout)

    def __enter__(self) -> "_LiveLooksLock":
        self._path.parent.mkdir(parents=True, exist_ok=True)
        start = time.time()
        while True:
            try:
                fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {_utc_now()}\n".encode("utf-8"))
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    age = time.time() - self._path.stat().st_mtime
                except OSError:
                    age = 0.0
                if age > 600.0:  # stale lock from a dead writer: steal it
                    try:
                        self._path.unlink()
                        continue
                    except OSError:
                        pass
                if time.time() - start > self._timeout:
                    raise BlindPeriodError(
                        f"live-looks lock held > {self._timeout}s: {self._path}")
                time.sleep(0.05)

    def __exit__(self, *exc: Any) -> None:
        try:
            self._path.unlink()
        except OSError:
            pass


def _blind_overlaps(lo: str, hi: str) -> List[Tuple[str, str]]:
    """Blind periods overlapped (inclusively) by the outcome window lo..hi."""
    lo, hi = str(lo)[:10], str(hi)[:10]
    return [(blo, bhi) for blo, bhi in BLIND_PERIODS if lo <= bhi and hi >= blo]


def _blind_period_label(period: Tuple[str, str]) -> str:
    return f"{period[0]}..{period[1]}"


def _blind_looks_for(lock_id: str, blind_period: str, live_looks: Path) -> int:
    """Looks logged for ``lock_id`` in ``blind_period`` (fail closed).

    A malformed line (blank, not a JSON object with a string ``lock_id``)
    or invalid UTF-8 raises :class:`BlindPeriodError` instead of being
    skipped, mirroring the checker's blind counter."""
    p = Path(live_looks)
    if not p.exists():
        return 0
    try:
        text = p.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BlindPeriodError(f"malformed live-looks file {p}: not valid UTF-8 ({exc})") from exc
    n = 0
    for i, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            raise BlindPeriodError(f"malformed line {i} in live-looks file {p}: blank line")
        try:
            entry = json.loads(line)
        except ValueError as exc:
            raise BlindPeriodError(f"malformed line {i} in live-looks file {p}: {exc}") from exc
        if not isinstance(entry, Mapping) or not isinstance(entry.get("lock_id"), str):
            raise BlindPeriodError(
                f"malformed line {i} in live-looks file {p}: "
                "expected a JSON object with a string lock_id")
        if entry["lock_id"] == lock_id and entry.get("blind_period") == blind_period:
            n += 1
    return n


def check_blind_guard(spec: TrialSpec,
                      window: Optional[Tuple[str, str]] = None,
                      locks_dir: Path = DEFAULT_LOCK_DIR,
                      live_looks: Path = DEFAULT_LIVE_LOOKS,
                      today: Optional[Any] = None) -> List[Tuple[str, str]]:
    """Refuse an outcome window overlapping a blind period without a locked look.

    Rule 7 (FACTOR_LOOP.md): each locked version gets ONE look per blind
    period. The lock record must exist under ``locks_dir`` and its
    ``engine_signature`` must equal the spec's :func:`locked_signature`;
    ``live_looks`` must hold no earlier look for that lock id in that
    blind period. The forward blind period (2027 H1) also refuses while
    today is on or before its end. Returns the overlapping blind periods
    (empty when the window is clear). Warm-up/lookback reads outside the
    outcome window are unaffected.
    """
    lo, hi = tuple(window) if window is not None else run_window(spec)
    lo, hi = str(lo)[:10], str(hi)[:10]
    overlaps = _blind_overlaps(lo, hi)
    if not overlaps:
        return []
    if lo <= LIVE_YEAR[1] and hi >= LIVE_YEAR[0]:
        raise BlindPeriodError(
            f"refusing window {lo}..{hi}: it overlaps blind period "
            f"{_blind_period_label(overlaps[0])} and the 2026 live year "
            f"{LIVE_YEAR[0]}..{LIVE_YEAR[1]}; a blind look covers blind periods "
            "only — run windows touching 2026 through the live guard")
    today_str = str(today)[:10] if today is not None else datetime.date.today().isoformat()
    datetime.date.fromisoformat(today_str)  # validate; a clear ValueError otherwise
    for blo, bhi in overlaps:
        if blo > LIVE_YEAR[1] and today_str <= bhi:
            raise BlindPeriodError(
                f"refusing window {lo}..{hi}: it overlaps blind period "
                f"{_blind_period_label((blo, bhi))} and today ({today_str}) is on or "
                f"before {bhi}; the blind look waits until the period has ended")
    lock_id = (spec.lock_id or "").strip()
    if not lock_id:
        raise BlindPeriodError(
            f"refusing window {lo}..{hi}: it overlaps blind period "
            f"{_blind_period_label(overlaps[0])}; needs a lock_id with a record in "
            f"{locks_dir} (got lock_id={lock_id or None!r})")
    locks_dir = Path(locks_dir)
    record = None
    record_path: Optional[Path] = None
    for cand in (locks_dir / f"{lock_id}.json", locks_dir / lock_id):
        if not cand.exists():
            continue
        try:
            record = json.loads(cand.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise BlindPeriodError(f"lock record {cand} is not valid JSON: {exc}") from exc
        record_path = cand
        break
    if record is None:
        raise BlindPeriodError(
            f"refusing window {lo}..{hi}: it overlaps blind period "
            f"{_blind_period_label(overlaps[0])}; no lock record for {lock_id!r} in {locks_dir}")
    sig = record.get("engine_signature")
    if not sig:
        raise BlindPeriodError(
            f"lock record {record_path} has no engine_signature; re-lock with the engine lock command")
    if sig != locked_signature(spec):
        raise BlindPeriodError(
            f"blind spec differs from the locked strategy (signature {locked_signature(spec)} vs {sig})")
    for period in overlaps:
        label = _blind_period_label(period)
        if _blind_looks_for(lock_id, label, Path(live_looks)) > 0:
            raise BlindPeriodError(
                f"lock {lock_id!r} already had its one look in blind period {label} "
                f"(see {live_looks}); a second look needs a new locked version")
    return overlaps


def log_blind_look(spec: TrialSpec, window: Tuple[str, str],
                   blind_period: Tuple[str, str], live_looks: Path) -> None:
    """Log one authorised blind look (with the count of earlier looks)."""
    live_looks = Path(live_looks)
    live_looks.parent.mkdir(parents=True, exist_ok=True)
    label = _blind_period_label(blind_period)
    lock_id = (spec.lock_id or "").strip()
    rec = {"ts_utc": _utc_now(), "trial_id": spec.trial_id, "lock_id": spec.lock_id,
           "phase": spec.phase, "window": [str(window[0])[:10], str(window[1])[:10]],
           "spec_hash": spec.spec_hash(), "blind_period": label,
           "earlier_looks": _blind_looks_for(lock_id, label, live_looks)}
    with live_looks.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")


# --------------------------------------------------------------------------- #
# Trial runner (single and batch) and CLI
# --------------------------------------------------------------------------- #
def demo_specs() -> Tuple[TrialSpec, TrialSpec]:
    """The two brief demos: forward-earnings value rank and pure momentum."""
    return (
        TrialSpec(
            hypothesis="Sector-relative 1y forward earnings yield predicts 6m-2y outperformance",
            expected="Top-20 equal-weight fwd_ey_1y_secz beats each index on CAGR and Sharpe in learn and check",
            score=(("fwd_ey_1y_secz", 1, 1.0),), n_stocks=20, weighting="equal",
            phase="prove",
        ),
        TrialSpec(
            hypothesis="12-1 month momentum persists beyond the 1y forward-earnings signal",
            expected="Top-20 equal-weight mom_12_1 beats each index on CAGR and Sharpe in learn and check",
            score=(("mom_12_1", 1, 1.0),), n_stocks=20, weighting="equal",
            phase="prove",
        ),
    )


def run_trial(
    spec: TrialSpec,
    data: Optional[EngineData] = None,
    *,
    snapshot: Optional[Path] = None,
    panel_path: Optional[Path] = None,
    extra_feature_paths: Sequence[Path] = (),
    cache_dir: Path = DEFAULT_CACHE_DIR,
    ledger_dir: Path = DEFAULT_LEDGER_DIR,
    postmortem_dir: Path = DEFAULT_POSTMORTEM_DIR,
    locks_dir: Path = DEFAULT_LOCK_DIR,
    live_looks: Path = DEFAULT_LIVE_LOOKS,
    placebo_draws: int = PLACEBO_DRAWS,
    write_ledger: bool = True,
    write_postmortem: bool = True,
    market_start: Optional[str] = None,
    index_start: Optional[str] = None,
    index_history_path: Optional[Path] = None,
    today: Optional[Any] = None,
) -> Dict[str, Any]:
    """Run one trial end to end; errors still get a ledger row and post-mortem.

    ``index_history_path`` (default off) is forwarded to ``build_engine_data``
    when data is built here; with pre-built ``data`` it raises, so the
    override can never be silently ignored. The live guard binds the
    override file to the lock (see :func:`check_live_guard`): the effective
    path is the parameter, or the pre-built data's recorded path.
    """
    if data is not None and index_history_path is not None:
        raise ValueError(
            "run_trial got both data and index_history_path; build the data "
            "with build_engine_data(..., index_history_path=...) instead")
    effective_ih_path: Optional[Path] = index_history_path
    if effective_ih_path is None and data is not None:
        _ih_meta = getattr(data, "index_history_meta", None) or {}
        if _ih_meta.get("path"):
            effective_ih_path = Path(str(_ih_meta["path"]))
    check_live_guard(spec, Path(locks_dir), Path(live_looks),
                     index_history_path=Path(effective_ih_path) if effective_ih_path else None)
    t0 = time.perf_counter()
    if data is None:
        if snapshot is None or panel_path is None:
            raise ValueError("run_trial needs data or both snapshot and panel_path")
        need_atr = bool(spec.stop_rule and "atr_mult" in spec.stop_rule)
        _ms, _is = _warmup_starts([spec])
        data = build_engine_data(
            Path(snapshot), Path(panel_path),
            extra_feature_paths=extra_feature_paths, cache_dir=Path(cache_dir), need_atr=need_atr,
            market_start=market_start or _ms,
            index_start=index_start or _is,
            index_history_path=Path(index_history_path) if index_history_path else None,
        )
    if spec.phase == "live":
        # Re-check and log under the looks-file lock so two concurrent live
        # runs cannot both pass the guard and double-log (merge review).
        with _LiveLooksLock(Path(live_looks)):
            check_live_guard(spec, Path(locks_dir), Path(live_looks),
                             index_history_path=Path(effective_ih_path) if effective_ih_path else None)
            log_live_look(spec, Path(live_looks))
    result: Optional[Dict[str, Any]] = None
    verdict: Optional[Dict[str, Any]] = None
    placebos: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    try:
        ranked_by_date, veto_by_date, _ = _prepare_signals(spec, data)
        result = _run_book(spec, data, ranked_by_date, veto_by_date,
                           locks_dir=Path(locks_dir), live_looks=Path(live_looks),
                           today=today)
        verdict = compute_verdict(spec, data, result)
        placebos = compute_placebos(
            spec, data, result, ranked_by_date, veto_by_date,
            float(verdict["strongest_cagr"]), draws=placebo_draws,
        )
    except LiveGuardError:
        raise
    except Exception as exc:  # failed trials still count in the ledger
        error = f"{type(exc).__name__}: {exc}"
    seconds = time.perf_counter() - t0  # includes any data build in this call
    trial_id: Optional[str] = spec.trial_id
    run_id: Optional[str] = None
    if write_ledger:
        trial_id, run_id = append_trial_row(
            Path(ledger_dir), spec, data, result, verdict, placebos,
            seconds=seconds, error=error,
        )
    spec_id = spec.with_trial_id(trial_id) if trial_id else spec
    pm_path: Optional[Path] = None
    if write_postmortem:
        if trial_id is None:
            raise ValueError("post-mortem needs a trial_id: enable the ledger or set spec.trial_id")
        pm_path = _write_postmortem_file(trial_id, spec_id, data, result, verdict, placebos,
                                   Path(postmortem_dir), error=error, seconds=seconds)
    out: Dict[str, Any] = {
        "trial_id": trial_id, "run_id": run_id, "spec_hash": spec.spec_hash(),
        "status": "error" if error else "ok", "error": error, "seconds": round(seconds, 3),
        "postmortem": str(pm_path) if pm_path else None,
        "n_beaten": (verdict or {}).get("n_beaten"), "passes_all_five": (verdict or {}).get("passes_all_five"),
        "strongest_index": (verdict or {}).get("strongest_index"),
        "index_history_sha256": str((getattr(data, "index_history_meta", None) or {}).get("sha256") or "") or None,
        "placebo_p": (placebos or {}).get("placebo_p"),
        "verdict": verdict, "placebos": placebos, "result": result,
    }
    return out


def run_trials(
    specs: Sequence[TrialSpec],
    workers: int = 1,
    *,
    data: Optional[EngineData] = None,
    snapshot: Optional[Path] = None,
    panel_path: Optional[Path] = None,
    extra_feature_paths: Sequence[Path] = (),
    cache_dir: Path = DEFAULT_CACHE_DIR,
    ledger_dir: Path = DEFAULT_LEDGER_DIR,
    postmortem_dir: Path = DEFAULT_POSTMORTEM_DIR,
    locks_dir: Path = DEFAULT_LOCK_DIR,
    live_looks: Path = DEFAULT_LIVE_LOOKS,
    placebo_draws: int = PLACEBO_DRAWS,
    write_ledger: bool = True,
    write_postmortem: bool = True,
    market_start: Optional[str] = None,
    index_start: Optional[str] = None,
    index_history_path: Optional[Path] = None,
    today: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Batch API: build data once, run every spec (threads when workers > 1).

    ``index_history_path`` (default off) builds the shared data with the
    index-history override (see ``build_engine_data``); with pre-built
    ``data`` it raises rather than being silently ignored.
    """
    specs = list(specs)
    if data is not None and index_history_path is not None:
        raise ValueError(
            "run_trials got both data and index_history_path; build the data "
            "with build_engine_data(..., index_history_path=...) instead")
    if data is None and specs:
        if snapshot is None or panel_path is None:
            raise ValueError("run_trials needs data or both snapshot and panel_path")
        need_atr = any(s.stop_rule and "atr_mult" in s.stop_rule for s in specs)
        _ms, _is = _warmup_starts(specs)
        data = build_engine_data(
            Path(snapshot), Path(panel_path),
            extra_feature_paths=extra_feature_paths, cache_dir=Path(cache_dir), need_atr=need_atr,
            market_start=market_start or _ms,
            index_start=index_start or _is,
            index_history_path=Path(index_history_path) if index_history_path else None,
        )
    kw = dict(data=data, cache_dir=Path(cache_dir), ledger_dir=Path(ledger_dir),
              postmortem_dir=Path(postmortem_dir), locks_dir=Path(locks_dir),
              live_looks=Path(live_looks), placebo_draws=placebo_draws,
              write_ledger=write_ledger, write_postmortem=write_postmortem, today=today)
    if int(workers) <= 1 or len(specs) <= 1:
        return [run_trial(s, **kw) for s in specs]
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=int(workers)) as ex:
        return list(ex.map(lambda s: run_trial(s, **kw), specs))


def run_grid(
    base_spec: TrialSpec,
    variants: Sequence[Any],
    data: Optional[EngineData] = None,
    *,
    snapshot: Optional[Path] = None,
    panel_path: Optional[Path] = None,
    **kw: Any,
) -> List[Dict[str, Any]]:
    """Run ``base_spec`` variants in one process, sharing the price cache.

    Each variant is a ``TrialSpec`` (used as-is) or a dict of field
    overrides applied to ``base_spec`` (validated on construction).
    Extra keyword arguments are forwarded to ``run_trials`` (ledger and
    post-mortem dirs, ``placebo_draws``, ``workers``...). Data is built
    once for the whole grid.
    """
    specs: List[TrialSpec] = []
    for v in variants:
        if isinstance(v, TrialSpec):
            specs.append(v)
        elif isinstance(v, Mapping):
            d = dict(v)
            if "score" in d and d["score"] is not None:
                d["score"] = tuple((str(c), int(s), float(w)) for c, s, w in d["score"])
            for k in ("filters", "vetoes"):
                if k in d and d[k] is not None:
                    d[k] = tuple(dict(r) for r in d[k])
            specs.append(dataclasses.replace(base_spec, **d))
        else:
            raise TypeError(f"run_grid variant must be TrialSpec or dict, got {type(v).__name__}")
    return run_trials(specs, data=data, snapshot=snapshot, panel_path=panel_path, **kw)


def _month_window(start: Any, length_months: int) -> Tuple[str, str]:
    """(first-of-month, last-of-month) for a rolling window; 2021-2024 starts."""
    s = str(start)[:10]
    try:
        y, m = int(s[:4]), int(s[5:7])
    except Exception as exc:
        raise ValueError(f"rolling start must be YYYY-MM or YYYY-MM-DD, got {start!r}") from exc
    if not (1 <= m <= 12):
        raise ValueError(f"rolling start month must be 1..12, got {start!r}")
    n = int(length_months)
    if n < 1:
        raise ValueError(f"length_months must be >= 1, got {length_months}")
    lo = datetime.date(y, m, 1)
    if lo < datetime.date(2021, 1, 1) or lo > datetime.date(2024, 12, 1):
        raise ValueError(f"rolling starts must be within 2021-01..2024-12, got {start!r}")
    end_total = (y * 12 + (m - 1)) + (n - 1)
    ey, em0 = divmod(end_total, 12)
    em = em0 + 1
    nxt = datetime.date(ey + 1, 1, 1) if em == 12 else datetime.date(ey, em + 1, 1)
    hi = nxt - datetime.timedelta(days=1)
    if hi > datetime.date(2025, 12, 31):
        raise ValueError(
            f"rolling window {lo}..{hi} touches 2026; starts/length must end by 2025-12-31")
    return lo.isoformat(), hi.isoformat()


def run_rolling(
    base_spec: TrialSpec,
    starts: Sequence[Any],
    length_months: int = 24,
    data: Optional[EngineData] = None,
    *,
    snapshot: Optional[Path] = None,
    panel_path: Optional[Path] = None,
    extra_feature_paths: Sequence[Path] = (),
    cache_dir: Path = DEFAULT_CACHE_DIR,
    market_start: Optional[str] = None,
    index_start: Optional[str] = None,
    out_csv: Optional[Path] = None,
    locks_dir: Path = DEFAULT_LOCK_DIR,
    live_looks: Path = DEFAULT_LIVE_LOOKS,
    today: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Rolling-start robustness for one fixed spec (descriptive, NOT ledger trials).

    For each start month (2021-01..2024-12) the same spec runs over a
    ``length_months`` window starting that month (first signal trades at the
    next session in the window, as in prove). No ledger row is written and
    no placebo is computed: rows are analysis of a fixed spec. Each row
    reports after-cost-and-tax CAGR, Sharpe and max drawdown plus how many
    of the five indices it beats in that single window (same beaten logic:
    CAGR and Sharpe higher, drawdown no deeper). Windows touching 2026 are
    refused. Writes the table to ``out_csv`` when given.
    """
    if data is None:
        if snapshot is None or panel_path is None:
            raise ValueError("run_rolling needs data or both snapshot and panel_path")
        _ms, _is = _warmup_starts([base_spec])
        data = build_engine_data(
            Path(snapshot), Path(panel_path), extra_feature_paths=extra_feature_paths,
            cache_dir=Path(cache_dir),
            need_atr=bool(base_spec.stop_rule and "atr_mult" in base_spec.stop_rule),
            market_start=market_start or _ms,
            index_start=index_start or _is,
        )
    ranked_by_date, veto_by_date, _ = _prepare_signals(base_spec, data)
    rows: List[Dict[str, Any]] = []
    for start in starts:
        lo, hi = _month_window(start, int(length_months))
        result = _run_book(base_spec, data, ranked_by_date, veto_by_date,
                           window_override=(lo, hi), locks_dir=Path(locks_dir),
                           live_looks=Path(live_looks), today=today)
        strat = _slice_stats(result["dates"], result["nav_after_tax"])
        beaten: List[str] = []
        for name in INDEX_NAMES:
            ist = _index_stats_between(data, name, lo, hi)
            def _depth2(x: Any) -> float:
                v = _finite(x)
                return abs(v) if v is not None else float("nan")
            if (math.isfinite(float(strat["cagr"])) and math.isfinite(float(ist["cagr"]))
                    and float(strat["cagr"]) > float(ist["cagr"])
                    and math.isfinite(float(strat["sharpe_ann"]))
                    and math.isfinite(float(ist["sharpe_ann"]))
                    and float(strat["sharpe_ann"]) > float(ist["sharpe_ann"])
                    and _depth2(strat["max_dd"]) <= _depth2(ist["max_dd"])):
                beaten.append(name)
        rows.append({
            "start": lo[:7], "window_start": lo, "window_end": hi,
            "length_months": int(length_months),
            "spec_hash": base_spec.spec_hash(),
            "cagr": float(strat["cagr"]), "sharpe_ann": float(strat["sharpe_ann"]),
            "max_dd": float(strat["max_dd"]), "n_beaten": int(len(beaten)),
            "beaten_indices": ";".join(beaten),
            "costs_inr": float(result["costs_inr"]), "taxes_inr": float(result["taxes_inr"]),
        })
    if out_csv is not None:
        out_csv = Path(out_csv)
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_csv(out_csv, index=False)
    return rows


def _apply_field_override(spec: TrialSpec, field: str, value: Any) -> TrialSpec:
    if field == "sma_days":
        ig = dict(spec.index_gate) if spec.index_gate else {
            "index": "NIFTY 500", "sma_days": 200, "mode": "all_cash", "confirm_days": 1}
        ig["sma_days"] = int(value)
        return dataclasses.replace(spec, index_gate=ig)
    if field == "signal_window":
        if isinstance(value, str):
            score = ((str(value), 1, 1.0),)
        else:
            score = tuple((str(c), int(s), float(w)) for c, s, w in value)
        return dataclasses.replace(spec, score=score)
    if "." in field:
        head, tail = field.split(".", 1)
        cur = getattr(spec, head, None)
        if not isinstance(cur, Mapping):
            raise ValueError(f"cannot set {field!r}: {head!r} is not a dict on the base spec")
        d = dict(cur)
        d[tail] = value
        return dataclasses.replace(spec, **{head: d})
    if field == "score" and value is not None:
        value = tuple((str(c), int(s), float(w)) for c, s, w in value)
    if field in ("filters", "vetoes") and value is not None:
        value = tuple(dict(r) for r in value)
    return dataclasses.replace(spec, **{field: value})


def expand_variants(
    base_spec: TrialSpec, field_values: Mapping[str, Sequence[Any]]
) -> List[TrialSpec]:
    """Cartesian-expand lists of values for named spec fields into variants.

    Plain fields (``n_stocks``, ``phase``, ``execution`` ...) set the spec
    field directly. Two conveniences: ``sma_days`` sets ``index_gate``
    ``sma_days`` (creating a default NIFTY 500 all-cash gate when the base
    has none), and ``signal_window`` sets ``score`` to a single column name
    (or a full ``(column, sign, weight)`` spec). Dotted names such as
    ``index_gate.sma_days`` update one key of a dict field.
    """
    import itertools
    items = [(str(k), list(v)) for k, v in (field_values or {}).items()]
    if not items:
        return [base_spec]
    out: List[TrialSpec] = []
    for combo in itertools.product(*[v for _, v in items]):
        spec = base_spec
        for (fname, _), val in zip(items, combo):
            spec = _apply_field_override(spec, fname, val)
        out.append(spec)
    return out


def write_grid_csv(
    results: Sequence[Mapping[str, Any]], path: Path,
    variants: Optional[Sequence[TrialSpec]] = None,
) -> Path:
    """Compact CSV of grid results (one row per run_trial result)."""
    diff_fields: List[str] = []
    if variants:
        for f in dataclasses.fields(TrialSpec):
            if f.name == "trial_id":
                continue
            try:
                vals = {str(getattr(v, f.name, None)) for v in variants}
            except Exception:
                continue
            if len(vals) > 1:
                diff_fields.append(f.name)
    rows: List[Dict[str, Any]] = []
    for i, r in enumerate(results):
        verdict = r.get("verdict") or {}
        spec = (variants[i] if variants and i < len(variants) else None)
        wkey = "prove"
        if spec is not None and spec.phase in ("live", "stress", "holdout"):
            wkey = spec.phase
        strat = ((verdict.get("strategy") or {}).get(wkey) or {})
        res = r.get("result") or {}
        row: Dict[str, Any] = {
            "trial_id": r.get("trial_id"), "spec_hash": r.get("spec_hash"),
            "status": r.get("status"), "error": r.get("error"),
            "cagr": strat.get("cagr"), "sharpe_ann": strat.get("sharpe_ann"),
            "max_dd": strat.get("max_dd"),
            "n_beaten": verdict.get("n_beaten"),
            "passes_all_five": verdict.get("passes_all_five"),
            "costs_inr": res.get("costs_inr"), "taxes_inr": res.get("taxes_inr"),
            "v3_avg_sessions": (res.get("v3") or {}).get("avg_sessions"),
            "v3_max_sessions": (res.get("v3") or {}).get("max_sessions_observed"),
            "v3_multi_session_share": (res.get("v3") or {}).get("multi_session_share"),
        }
        if spec is not None:
            for fname in diff_fields:
                row[fname] = str(getattr(spec, fname, None))
        rows.append(row)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


def run_grid_expanded(
    base_spec: TrialSpec,
    field_values: Mapping[str, Sequence[Any]],
    data: Optional[EngineData] = None,
    *,
    snapshot: Optional[Path] = None,
    panel_path: Optional[Path] = None,
    out_csv: Optional[Path] = None,
    **kw: Any,
) -> List[Dict[str, Any]]:
    """Expand ``field_values`` into variants and run them via ``run_grid``.

    Each variant is a counted ledger trial when the ledger is on (the
    ``run_trials`` defaults). Writes a compact results CSV to ``out_csv``
    when given. Extra kwargs forward to ``run_trials``.
    """
    variants = expand_variants(base_spec, field_values)
    results = run_grid(base_spec, variants, data=data, snapshot=snapshot,
                       panel_path=panel_path, **kw)
    if out_csv is not None:
        write_grid_csv(results, Path(out_csv), variants)
    return results


def lock_strategy(spec_path: Path, version: str, snapshot: Path, panel: Path,
                  extra_features: Sequence[Path], locks_dir: Path,
                  index_history_path: Optional[Path] = None) -> int:
    """Write the lock record the 2026 guard needs.

    The independent checker (`strategy_check lock`) writes the record with the
    recomputed numbers and the input hashes; this adds the engine signature of
    the spec so that only this exact strategy can run in 2026, once. When
    ``index_history_path`` is given (default off), its file record is added
    before sealing, so the seal binds the index-history input hash.
    """
    import subprocess
    import sys

    spec_path = Path(spec_path)
    raw = json.loads(spec_path.read_text(encoding="utf-8"))
    item = raw[0] if isinstance(raw, list) else raw
    spec = TrialSpec.from_dict(dict(item))
    locks_dir = Path(locks_dir)
    locks_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "reality_engine.research.strategy_check", "lock", str(spec_path),
           "--version", version, "--out", str(locks_dir), "--snapshot", str(snapshot),
           "--panel", str(panel)]
    for ef in extra_features:
        cmd += ["--extra-feature", str(ef)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    sys.stdout.write(res.stdout)
    if res.returncode != 0:
        sys.stderr.write(res.stderr)
        return res.returncode
    rec_path = locks_dir / f"{version}.json"
    if not rec_path.exists():
        print(json.dumps({"status": "error", "error": f"strategy_check wrote no {rec_path}"}))
        return 3
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    rec["lock_id"] = version
    rec["engine_signature"] = locked_signature(spec)
    rec["engine_signature_fields_excluded"] = sorted(LOCK_SIGNATURE_EXCLUDE)
    if index_history_path is not None:
        _ih_path = Path(index_history_path).resolve()
        if not _ih_path.exists():
            print(json.dumps({"status": "error",
                              "error": f"index-history parquet not found: {_ih_path}"}))
            return 3
        rec["index_history"] = {
            "path": str(_ih_path), "name": _ih_path.name,
            "size_bytes": _ih_path.stat().st_size,
            "sha256": _sha256_file(_ih_path),
        }
    rec_path.write_text(json.dumps(rec, indent=1, sort_keys=True), encoding="utf-8")
    seal = subprocess.run([sys.executable, "-m", "reality_engine.research.strategy_check", "seal",
                           str(rec_path)], capture_output=True, text=True)
    if seal.returncode != 0:
        sys.stderr.write(seal.stderr)
        print(json.dumps({"status": "error", "error": "strategy_check seal failed"}))
        return seal.returncode
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    print(json.dumps({"status": "locked", "lock_id": version, "record": str(rec_path),
                      "engine_signature": rec["engine_signature"]}))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="T-275 fast factor-loop trial engine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run", help="run trials from a specs JSON file")
    run_p.add_argument("specs", type=Path)
    run_p.add_argument("--snapshot", type=Path, required=True)
    run_p.add_argument("--panel", type=Path, required=True)
    run_p.add_argument("--extra-feature", type=Path, action="append", default=[])
    run_p.add_argument("--ledger-dir", type=Path, default=DEFAULT_LEDGER_DIR)
    run_p.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    run_p.add_argument("--postmortem-dir", type=Path, default=DEFAULT_POSTMORTEM_DIR)
    run_p.add_argument("--locks-dir", type=Path, default=DEFAULT_LOCK_DIR)
    run_p.add_argument("--live-looks", type=Path, default=DEFAULT_LIVE_LOOKS)
    run_p.add_argument("--lock-id", default=None)
    run_p.add_argument("--index-history", type=Path, default=None,
                       help="index TRI parquet read instead of snapshot index_tri "
                            "(overlap asserted exact; default off = legacy snapshot)")
    run_p.add_argument("--workers", type=int, default=1)
    run_p.add_argument("--no-ledger", action="store_true")
    run_p.add_argument("--no-postmortem", action="store_true")
    lock_p = sub.add_parser(
        "lock", help="lock a strategy: strategy_check lock record plus the engine signature")
    lock_p.add_argument("spec", type=Path)
    lock_p.add_argument("--version", required=True)
    lock_p.add_argument("--snapshot", type=Path, required=True)
    lock_p.add_argument("--panel", type=Path, required=True)
    lock_p.add_argument("--extra-feature", type=Path, action="append", default=[])
    lock_p.add_argument("--index-history", type=Path, default=None,
                        help="bind this index-history parquet hash into the sealed lock record")
    lock_p.add_argument("--locks-dir", type=Path, default=DEFAULT_LOCK_DIR)
    args = ap.parse_args(argv)
    if args.cmd == "lock":
        return lock_strategy(args.spec, args.version, args.snapshot, args.panel,
                             args.extra_feature, args.locks_dir,
                             index_history_path=args.index_history)
    raw = json.loads(Path(args.specs).read_text(encoding="utf-8"))
    items = raw["specs"] if isinstance(raw, dict) else raw
    specs: List[TrialSpec] = []
    for it in items:
        d = dict(it)
        if args.lock_id:
            d["lock_id"] = args.lock_id
        specs.append(TrialSpec.from_dict(d))
    try:
        results = run_trials(
            specs, workers=args.workers, snapshot=args.snapshot, panel_path=args.panel,
            extra_feature_paths=args.extra_feature, cache_dir=args.cache_dir,
            ledger_dir=args.ledger_dir, postmortem_dir=args.postmortem_dir,
            locks_dir=args.locks_dir, live_looks=args.live_looks,
            write_ledger=not args.no_ledger, write_postmortem=not args.no_postmortem,
            index_history_path=args.index_history,
        )
    except LiveGuardError as exc:
        print(json.dumps({"status": "refused", "error": str(exc)}))
        return 2
    bad = 0
    for r in results:
        bad += 0 if r["status"] == "ok" else 1
        print(json.dumps({
            "trial_id": r["trial_id"], "status": r["status"], "error": r["error"],
            "n_beaten": r["n_beaten"], "passes_all_five": r["passes_all_five"],
            "strongest_index": r["strongest_index"], "placebo_p": r["placebo_p"],
            "index_history_sha256": r.get("index_history_sha256"),
            "seconds": r["seconds"], "postmortem": r["postmortem"],
            "v2_days_in_cash": ((r.get("result") or {}).get("v2") or {}).get("days_in_cash"),
            "v2_daily_trades": ((r.get("result") or {}).get("v2") or {}).get("daily_trades"),
            "v3_avg_sessions": ((r.get("result") or {}).get("v3") or {}).get("avg_sessions"),
            "v3_max_sessions": ((r.get("result") or {}).get("v3") or {}).get("max_sessions_observed"),
            "v3_dropped_buy_value_inr": ((r.get("result") or {}).get("v3") or {}).get("dropped_buy_value_inr"),
        }, default=str))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
