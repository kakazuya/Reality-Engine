"""T-278: independent recomputation and lock record for a locked strategy.

This module recomputes a locked TrialSpec-format strategy from raw inputs
(snapshot DuckDB + panel/extra-feature parquets) with its own day-loop. It
imports nothing from the trial engine (``factor_loop``), ``forward_backtest``
or ``strategy_runner``: the point is a second code path that must land on the
same numbers. The semantics it reproduces are documented in
``docs/research/FACTOR_LOOP.md`` (money/universe/sizing, tax, engine v2 index
gate, engine v3 staged execution) and stated inline where they bite.

Role: this module is the lock/verify tool of record. Imports are clean, but
its staged-fill, tax and gate conventions are shared with the engine (see
"Conventions shared with the engine" in ``docs/research/STRATEGY_CHECK.md``),
so it does not by itself supply independence certification; true independent
recomputation is supplied by the clean-room check (T-293).

Supported spec subset (anything else is refused with a clear error, never
silently ignored):

- one score column ``(column, sign, weight)``, percentile rank per signal
  date, signed weight folded in, ties broken by entity_id ascending;
- ``n_stocks`` 15..30, ``weighting="equal"`` (each chosen name targets
  ``open_nav / n_stocks``, even when fewer than n_stocks pass the universe
  tests), monthly rebalance: signal on the panel date, trade at the next
  trading session's open (TR open, falling back to TR close);
- ``filters`` restrict the ranked pool (ranks are still computed on the full
  panel first), ``vetoes`` drop names at selection with backfill;
- optional score ``sleeves`` (engine v4, equal weight only): each sleeve
  ``{score, filters, vetoes, n_stocks 1..30, weight}`` selects monthly with
  its own ranking (a sleeve score may name several ``(column, sign, weight)``
  entries, percentile-rank composited exactly like the one-score path);
  sleeve weights sum to 1 and a name picked by several sleeves holds the sum
  of its ``sleeve_weight x within_weight`` contributions (within weight
  ``1/n_stocks``); the merged book is filled to 15 unique names from the
  largest sleeve and trimmed to 30 by combined raw weight, then ADV-capped
  once per name and run through the same daily gate/staged/cost/tax book.
  Top-level ``score``/``n_stocks``/``filters``/``vetoes`` must be empty when
  sleeves are set;
- universe: ADV20 (mean of the last 20 valid traded-value sessions, present
  only with >= 5 valid sessions in the deque) backed by >= 15 valid sessions
  and >= Rs 50 lakh, raw price >= Rs 10 at the signal; daily re-entry checks
  repeat ADV/price at the prior close;
- position cap ``0.10 * ADV20``; cost 0.15% a side; FIFO lots, short/long
  split at 365 days, FY-netted tax at the rate in force on each sale date
  (snapshot ``tax_rules`` when complete for that date, else the documented
  fallback schedule; cess rows ignored);
- optional daily ``index_gate`` (index TR vs trailing SMA over market
  sessions from 2020-09-01, confirm days, ``all_cash`` or ``half``), traded
  at the next open pro rata into the most recent month-end target weights,
  folded into a monthly rebalance when it lands on one; ``index`` may be a
  list of 2..5 names, gated on the daily-rebalanced equal-weight composite
  of the members' TRI returns (engine rule mirrored in ``_composite_series``);
- optional staged ``execution={"participation": p, "max_sessions": m}``:
  slices at each open capped by ``p`` x the previous session's traded value
  (ADV20 fallback), unfilled buys dropped and sells force-sold after ``m``
  sessions, later decisions resize pending orders on the same side.

Refused (non-default or set): inv_vol weighting (top-level or per sleeve),
rank buffer (top-level or per sleeve), cash_rule regime/drawdown and its
tuning fields, stop rules, breadth/dd-brake/vol/sector-cap/tax-aware/
corr_skip rules, extended warm-up, phase live/stress, multiple top-level
score columns, event-triggered sleeves, unknown spec keys, and
future-outcome columns anywhere a signal input is taken (sleeve scores,
filters, vetoes and extra features included). ``phase`` learn/check/prove all run the one
2021-2025 path and slice it, exactly as the engine does.

Windowed runs (T-295): ``check ... --window live --lock-file LOCK.json``
recomputes the 2026 window (2026-01-01 to the last day of data) from
Rs 1 crore cash, but only after the engine's one logged look: the lock
must verify, carry an ``engine_signature``, match the spec on the command
line, and ``live_looks.jsonl`` must hold exactly one entry for its
``lock_id``. ``--window-start/--window-end`` entirely before 2026-01-01
runs a fresh-cash research window with no lock. First-signal rule: the
engine's rule, same as the legacy prove path — the last panel signal
before the window trades at the window's first session (for 2026, the
2025-12-31 signal builds the book on the first 2026 session), later
in-window signals rebalance as usual, and the daily gate/universe tests
apply from the first window day (their histories still come from the
full loaded data). ``--first-signal in_window`` keeps the alternative
in-window-signals-only reading selectable for analysis; it is refused
for ``--window live``. The result reports one window (``live`` or
``custom``) with totals and per-index beaten verdicts. A window touching
2026 without ``--window live`` is refused.

CLI::

    python -m reality_engine.research.strategy_check check SPEC.json \
        --snapshot SNAP.duckdb --panel PANEL.parquet \
        [--extra-feature EXTRA.parquet ...] [--expect EXPECT.json] [--out R.json]
    python -m reality_engine.research.strategy_check check SPEC.json \
        --snapshot SNAP.duckdb --panel PANEL.parquet \
        [--extra-feature EXTRA.parquet ...] --window live \
        --lock-file LOCK.json [--live-looks LOOKS.jsonl] [--out R.json]
    python -m reality_engine.research.strategy_check check SPEC.json \
        --snapshot SNAP.duckdb --panel PANEL.parquet \
        [--extra-feature EXTRA.parquet ...] \
        --window-start YYYY-MM-DD --window-end YYYY-MM-DD [--out R.json]
    python -m reality_engine.research.strategy_check lock SPEC.json \
        --version v1 --out LOCKS_DIR --snapshot SNAP --panel PANEL \
        [--extra-feature EXTRA.parquet ...]
    python -m reality_engine.research.strategy_check verify LOCK.json
    python -m reality_engine.research.strategy_check seal LOCK.json

``seal`` recomputes and stores ``record_sha256`` (over lock_id,
engine_signature, spec_sha256 and the input file hashes) in a lock
record; ``factor_loop lock`` calls it after adding ``lock_id`` and
``engine_signature`` to the record this tool writes.

Run tests with an empty ``REALITY_DATA_ROOT`` and ``PYTHONPATH=.``.
"""

from __future__ import annotations

import argparse
import bisect
import datetime
import hashlib
import json
import math
import subprocess
import sys
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import duckdb
import numpy as np
import pandas as pd

from reality_engine.research.blind_periods import BLIND_PERIODS, LIVE_YEAR

CAPITAL_INR = 10_000_000.0
HALF_COST = 0.0015
ADV_MIN_INR = 5_000_000.0
ADV_CAP_FRACTION = 0.10
PENNY_PRICE_INR = 10.0
ADV_WINDOW = 20
ADV_MIN_DEQUE = 5       # ADV value exists with >= 5 valid sessions (engine shared helper)
ADV_MIN_SESSIONS = 15   # this checker's universe test (engine ENGINE_ADV_MIN_SESSIONS)
MARKET_START = "2020-09-01"
INDEX_START = "2019-01-01"
DATA_END = "2026-12-31"
WINDOWS: Dict[str, Tuple[str, str]] = {
    "learn": ("2021-01-01", "2023-12-31"),
    "check": ("2024-01-01", "2025-12-31"),
    "prove": ("2021-01-01", "2025-12-31"),
}
LIVE_START = "2026-01-01"
# Blind periods (Shivam ruling 10 Dec 2026, FACTOR_LOOP.md rule 7): a
# windowed recomputation overlapping one runs only after the engine's one
# logged look for the lock in that period (check_blind_lock). Defined once
# in blind_periods.py and re-exported here (never copied).
DEFAULT_LIVE_LOOKS = Path("D:/RealityEngine/objective/live_looks.jsonl")
INDEX5: Tuple[str, ...] = (
    "NIFTY SMALLCAP 250", "BSE 250 SMALLCAP", "NIFTY MIDCAP 150",
    "BSE SENSEX", "BSE IPO",
)
_GATE_INDEX_BY_LOWER = {n.lower(): n for n in (*INDEX5, "NIFTY 500")}
_FILTER_OPS = (">=", "<=", ">", "<", "==", "!=")


# --------------------------------------------------------------------------- #
# Future-outcome columns (never a signal input)
# --------------------------------------------------------------------------- #
_FORBIDDEN_OUTCOME_COLUMNS = frozenset({
    "ret_ex_6m", "ret_ex_12m", "ret_ex_24m", "known_6m", "known_12m", "known_24m",
    "fwd_1y_rev", "fwd_1y_pat", "fwd_1y_ocf", "fwd_1y_known_date",
    "realised_rev_1y", "realised_pat_1y", "realised_ocf_1y",
    "realised_rev_growth_1y", "realised_pat_growth_1y", "realised_ocf_growth_1y",
    "realised_ocf_pat_1y", "excess_126", "excess_252",
    "surprise_rev", "surprise_pat", "surprise_ocf",
    "surprise_rev_growth", "surprise_pat_growth", "surprise_ocf_growth",
})
_FORBIDDEN_PREFIXES = ("ret_ex_", "known_", "fwd_1y_", "realised_", "excess_", "surprise_")
_ALLOWED_ESTIMATE_COLUMNS = frozenset({
    "fwd_pe_1y", "fwd_ocf_yield_1y", "fwd_p_sales_1y", "fwd_ev_ebitda_1y",
    "fwd_ebitda_ev_1y", "fwd_value_rank", "fwd_vs_ttm_ey_spread", "fwd_valuation_guard",
})
_ALLOWED_ESTIMATE_PREFIXES = ("fwd_ey_1y", "est_")


def is_future_outcome_column(col: Any) -> bool:
    c = str(col).strip().lower()
    if c in _ALLOWED_ESTIMATE_COLUMNS or c.startswith(_ALLOWED_ESTIMATE_PREFIXES):
        return False
    if c in _FORBIDDEN_OUTCOME_COLUMNS or c.startswith(_FORBIDDEN_PREFIXES):
        return True
    return c.startswith("fwd_")


def _reject_future(col: Any, where: str) -> str:
    c = str(col)
    if is_future_outcome_column(c):
        raise ValueError(
            f"future-outcome column {c!r} refused as {where}: it is a realised/future "
            "value that may be used only as the evaluation target, not as a "
            "score, filter, veto or extra feature")
    return c


def _d(day: Any) -> datetime.date:
    return datetime.date.fromisoformat(str(day)[:10])


# --------------------------------------------------------------------------- #
# Spec parsing: locked TrialSpec format, supported subset only
# --------------------------------------------------------------------------- #
_SPEC_KEYS = frozenset({
    "hypothesis", "expected", "score", "filters", "vetoes", "n_stocks",
    "weighting", "rank_buffer", "cash_rule", "stop_rule", "phase", "lock_id",
    "regime_bear_scale", "regime_sma_window", "dd_brake_start", "dd_brake_full",
    "dd_brake_min_scale", "dd_brake_power", "index_gate", "breadth_gate",
    "dd_brake_daily", "vol_target", "sector_cap", "tax_aware_hold",
    "execution", "extended_warmup", "trial_id", "sleeves", "corr_skip",
})


@dataclass
class CheckedSpec:
    hypothesis: str = ""
    expected: str = ""
    score_col: str = ""
    score_sign: int = 1
    score_weight: float = 1.0
    filters: Tuple[Dict[str, Any], ...] = ()
    vetoes: Tuple[Dict[str, Any], ...] = ()
    n_stocks: Optional[int] = 20
    phase: str = "prove"
    index_gate: Optional[Dict[str, Any]] = None
    execution: Optional[Dict[str, Any]] = None
    trial_id: Optional[str] = None
    sleeves: Optional[Tuple[Dict[str, Any], ...]] = None

    def to_dict(self) -> Dict[str, Any]:
        if self.sleeves is not None:
            return {
                "hypothesis": self.hypothesis,
                "expected": self.expected,
                "score": [],
                "filters": [],
                "vetoes": [],
                "n_stocks": None,
                "weighting": "equal",
                "phase": self.phase,
                "cash_rule": "none",
                "index_gate": dict(self.index_gate) if self.index_gate else None,
                "execution": dict(self.execution) if self.execution else None,
                "trial_id": self.trial_id,
                "sleeves": [_sleeve_to_dict(s) for s in self.sleeves],
            }
        return {
            "hypothesis": self.hypothesis,
            "expected": self.expected,
            "score": [[self.score_col, self.score_sign, self.score_weight]],
            "filters": [dict(r) for r in self.filters],
            "vetoes": [dict(r) for r in self.vetoes],
            "n_stocks": self.n_stocks,
            "weighting": "equal",
            "phase": self.phase,
            "cash_rule": "none",
            "index_gate": dict(self.index_gate) if self.index_gate else None,
            "execution": dict(self.execution) if self.execution else None,
            "trial_id": self.trial_id,
        }


def _canon_gate_index(name: Any) -> str:
    key = str(name).strip().lower()
    if key not in _GATE_INDEX_BY_LOWER:
        raise ValueError(
            f"unknown index {name!r}; index_gate index must be one of "
            f"{sorted(set(_GATE_INDEX_BY_LOWER.values()))}")
    return _GATE_INDEX_BY_LOWER[key]


def _norm_gate_index(v: Any) -> Any:
    """Canonical gate index: one name (str) or a list of 2..5 names.

    Mirrors the engine: a list keeps the caller's order, entries are
    canonicalised and must be distinct; a str keeps today's path exactly.
    """
    if isinstance(v, str):
        return _canon_gate_index(v)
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
            out.append(_canon_gate_index(name))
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
    bad = set(v) - {"index", "sma_days", "mode", "confirm_days"}
    if bad:
        raise ValueError(f"index_gate keys must be index/sma_days/mode/confirm_days, got {sorted(bad)}")
    if "index" not in v:
        raise ValueError("index_gate needs index")
    mode = str(v.get("mode", "all_cash")).strip().lower()
    if mode not in ("all_cash", "half"):
        raise ValueError(f"index_gate mode must be all_cash/half, got {mode!r}")
    sma, confirm = int(v.get("sma_days", 200)), int(v.get("confirm_days", 1))
    if sma < 1 or confirm < 1:
        raise ValueError("index_gate sma_days and confirm_days must be >= 1")
    return {"index": _norm_gate_index(v["index"]), "sma_days": sma,
            "mode": mode, "confirm_days": confirm}


def _norm_execution(v: Any) -> Optional[Dict[str, Any]]:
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


def _norm_rules(raw: Any, where: str) -> Tuple[Dict[str, Any], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f"{where} must be a list of rules, got {raw!r}")
    out = []
    for r in raw:
        if not isinstance(r, Mapping) or set(r) != {"column", "op", "value"}:
            raise ValueError(f"{where} entry needs exactly column/op/value: {r!r}")
        _reject_future(r["column"], where[:-1] if where.endswith("s") else where)
        op = str(r["op"])
        if op not in _FILTER_OPS and op != "in":
            raise ValueError(f"{where} op must be one of {_FILTER_OPS} or 'in', got {op!r}")
        val = r["value"]
        if op in (">=", "<=", ">", "<"):
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise ValueError(f"{where} numeric op {op!r} needs a finite numeric value, got {val!r}")
        out.append({"column": str(r["column"]), "op": op, "value": val})
    return tuple(out)


_SLEEVE_KEYS = frozenset({
    "score", "filters", "vetoes", "n_stocks", "weight", "weighting",
    "rank_buffer", "event",
})


def _sleeve_to_dict(s: Mapping[str, Any]) -> Dict[str, Any]:
    """Serialise one normalised score sleeve exactly as the engine does:
    ``{score, filters, vetoes, n_stocks, weight, weighting, rank_buffer}``
    with score entries and rules as lists."""
    return {
        "score": [[str(c), int(sg), float(w)] for c, sg, w in s.get("score") or ()],
        "filters": [dict(r) for r in s.get("filters") or ()],
        "vetoes": [dict(r) for r in s.get("vetoes") or ()],
        "n_stocks": int(s["n_stocks"]),
        "weight": float(s["weight"]),
        "weighting": s.get("weighting"),
        "rank_buffer": int(s.get("rank_buffer", 0)),
    }


def _norm_score_entries(score: Any, where: str) -> Tuple[Tuple[str, int, float], ...]:
    if not isinstance(score, (list, tuple)) or len(score) == 0:
        raise ValueError(
            f"{where} must name at least one (column, sign, weight), got {score!r}")
    out: List[Tuple[str, int, float]] = []
    for entry in score:
        if not isinstance(entry, (list, tuple)) or len(entry) != 3:
            raise ValueError(f"{where} entry must be (column, sign, weight), got {entry!r}")
        col, sign, weight = str(entry[0]), entry[1], entry[2]
        _reject_future(col, "score")
        try:
            sign_ok = int(sign) in (1, -1) and float(sign) == int(sign)
        except (TypeError, ValueError):
            sign_ok = False
        if isinstance(sign, bool) or not sign_ok:
            raise ValueError(f"score sign for {col!r} must be +1 or -1, got {sign!r}")
        try:
            wt = float(weight)
        except (TypeError, ValueError):
            wt = float("nan")
        if not (math.isfinite(wt) and wt > 0.0):
            raise ValueError(f"score weight for {col!r} must be positive, got {weight!r}")
        out.append((col, int(sign), float(weight)))
    return tuple(out)


def _norm_sleeves(v: Any) -> Tuple[Dict[str, Any], ...]:
    """Validate/normalise score sleeves (engine v4 subset: equal weight,
    no rank buffer). Event sleeves stay refused with a clear error."""
    if isinstance(v, (str, bytes)) or not isinstance(v, (list, tuple)):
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
        if s.get("event") is not None:
            raise ValueError(
                "unsupported spec: event-triggered sleeve (sleeves[].event); "
                "the checker refuses event sleeves — it recomputes only the "
                "locked single-score subset, never event-triggered entries")
        if "score" not in s:
            raise ValueError(f"sleeves[{i}] needs score")
        if "n_stocks" not in s:
            raise ValueError(f"sleeves[{i}] needs n_stocks")
        if "weight" not in s:
            raise ValueError(f"sleeves[{i}] needs weight (sleeve capital weight)")
        score = _norm_score_entries(s["score"], f"sleeves[{i}] score")
        n_raw = s["n_stocks"]
        try:
            n_int = int(n_raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            n_int = -1
        if isinstance(n_raw, bool) or n_int != n_raw or not (1 <= n_int <= 30):
            raise ValueError(f"sleeves[{i}] n_stocks must be 1..30, got {n_raw!r}")
        wt_raw = s["weight"]
        try:
            wt = float(wt_raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            wt = float("nan")
        if isinstance(wt_raw, bool) or not (math.isfinite(wt) and wt > 0.0):
            raise ValueError(f"sleeves[{i}] weight must be positive, got {wt_raw!r}")
        total += wt
        weighting = s.get("weighting", None)
        if weighting == "inv_vol":
            raise ValueError(
                f"unsupported spec: sleeves[{i}] weighting='inv_vol' "
                "(inv_vol weighting is engine-only); the checker supports only "
                "equal weight (top-level or per sleeve)")
        if weighting is not None and weighting != "equal":
            raise ValueError(
                f"sleeves[{i}] weighting must be equal/inv_vol or omitted, got {weighting!r}")
        rb_raw = s.get("rank_buffer", 0)
        if rb_raw is None:
            rb = 0
        else:
            try:
                rb = int(rb_raw)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                raise ValueError(
                    f"sleeves[{i}] rank_buffer must be 0 (off) or >= its "
                    f"n_stocks ({n_int}), got {rb_raw!r}") from None
        if rb != 0:
            raise ValueError(
                f"unsupported spec: sleeves[{i}] rank_buffer={rb} "
                "(rank_buffer is engine-only); the checker supports sleeve "
                "selection without a rank buffer")
        out.append({
            "score": score,
            "filters": _norm_rules(s.get("filters"), f"sleeves[{i}] filters"),
            "vetoes": _norm_rules(s.get("vetoes"), f"sleeves[{i}] vetoes"),
            "n_stocks": n_int,
            "weight": wt,
            "weighting": weighting,
            "rank_buffer": 0,
        })
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"sleeve weights must sum to 1, got {total!r}")
    return tuple(out)


def _refuse_unless(field_name: str, value: Any, allowed: Any, why: str) -> None:
    if value != allowed:
        raise ValueError(
            f"unsupported spec: {field_name}={value!r} ({why}); "
            "the checker supports only the locked-spec subset "
            "(equal weight, one score, cash_rule none, index_gate/staged execution)")


def parse_spec(raw: Any) -> CheckedSpec:
    """Validate a TrialSpec-format dict; refuse anything outside the subset."""
    if isinstance(raw, Mapping) and "spec" in raw and isinstance(raw["spec"], Mapping) \
            and set(raw) <= {"spec"}:
        raw = raw["spec"]
    if not isinstance(raw, Mapping):
        raise ValueError(
            f"spec must be a single JSON object (TrialSpec format), got {type(raw).__name__}; "
            "extract the one spec from a list file first")
    _sleeves_raw = raw.get("sleeves")
    if _sleeves_raw:
        _has_event = False
        try:
            _has_event = any(isinstance(_s, Mapping) and _s.get("event") is not None
                              for _s in _sleeves_raw)
        except TypeError:
            _has_event = False
        if _has_event:
            raise ValueError(
                "unsupported spec: event-triggered sleeve (sleeves[].event); "
                "the checker refuses event sleeves — it recomputes only the "
                "locked single-score subset, never event-triggered entries")
    unknown = set(raw) - _SPEC_KEYS
    if unknown:
        raise ValueError(
            f"unsupported spec keys {sorted(unknown)}: the checker refuses spec fields it "
            f"does not support (supported keys: {sorted(_SPEC_KEYS)})")

    sleeves_norm: Optional[Tuple[Dict[str, Any], ...]] = None
    if raw.get("sleeves") is not None:
        if raw.get("score"):
            raise ValueError(
                "when sleeves is set, top-level score must be empty (); "
                "put each sleeve's score inside its sleeve dict")
        if raw.get("n_stocks") is not None:
            raise ValueError(
                "when sleeves is set, top-level n_stocks must be empty (None); "
                "set n_stocks inside each sleeve dict")
        if raw.get("filters"):
            raise ValueError(
                "when sleeves is set, top-level filters must be empty; "
                "set filters inside each sleeve dict")
        if raw.get("vetoes"):
            raise ValueError(
                "when sleeves is set, top-level vetoes must be empty; "
                "set vetoes inside each sleeve dict")
        sleeves_norm = _norm_sleeves(raw["sleeves"])
        col, sign, weight = "", 1, 1.0
        n_stocks = None
    else:
        score = raw.get("score")
        if not score:
            raise ValueError("score must name exactly one (column, sign, weight)")
        if len(score) != 1:
            raise ValueError(
                f"unsupported spec: score has {len(score)} columns; the checker supports "
                "exactly one score column (top-N by one score)")
        entry = score[0]
        if not isinstance(entry, (list, tuple)) or len(entry) != 3:
            raise ValueError(f"score entry must be (column, sign, weight), got {entry!r}")
        col, sign, weight = str(entry[0]), entry[1], entry[2]
        _reject_future(col, "score")
        if isinstance(sign, bool) or int(sign) not in (1, -1) or float(sign) != int(sign):
            raise ValueError(f"score sign for {col!r} must be +1 or -1, got {sign!r}")
        if not (math.isfinite(float(weight)) and float(weight) > 0.0):
            raise ValueError(f"score weight for {col!r} must be positive, got {weight!r}")

        n_stocks = raw.get("n_stocks", 20)
        if isinstance(n_stocks, bool) or int(n_stocks) != n_stocks or not (15 <= int(n_stocks) <= 30):
            raise ValueError(f"n_stocks must be 15..30, got {n_stocks!r}")
        n_stocks = int(n_stocks)

    phase = str(raw.get("phase", "prove"))
    if phase not in ("learn", "check", "prove"):
        raise ValueError(
            f"unsupported spec: phase={phase!r}; the checker recomputes the locked "
            "2021-2025 path (learn/check/prove slices) and refuses live/stress windows")

    _refuse_unless("weighting", raw.get("weighting", "equal"), "equal",
                   "inv_vol weighting is engine-only")
    _refuse_unless("rank_buffer", raw.get("rank_buffer", 0), 0, "rank_buffer is engine-only")
    _refuse_unless("cash_rule", raw.get("cash_rule", "none"), "none",
                   "monthly regime/drawdown cash rules are engine-only; use the daily index_gate")
    if raw.get("stop_rule") is not None:
        raise ValueError("unsupported spec: stop_rule is engine-only; the checker refuses trailing stops")
    if raw.get("lock_id"):
        raise ValueError("unsupported spec: lock_id is set; the checker refuses live/locked-window specs")
    _refuse_unless("regime_bear_scale", raw.get("regime_bear_scale", 0.50), 0.50,
                   "non-default regime tuning is engine-only")
    _refuse_unless("regime_sma_window", raw.get("regime_sma_window", 200), 200,
                   "non-default regime tuning is engine-only")
    _refuse_unless("dd_brake_start", raw.get("dd_brake_start", None), None,
                   "drawdown cash brake is engine-only")
    _refuse_unless("dd_brake_full", raw.get("dd_brake_full", None), None,
                   "drawdown cash brake is engine-only")
    _refuse_unless("dd_brake_min_scale", raw.get("dd_brake_min_scale", 0.10), 0.10,
                   "non-default brake tuning is engine-only")
    _refuse_unless("dd_brake_power", raw.get("dd_brake_power", 1.5), 1.5,
                   "non-default brake tuning is engine-only")
    for f in ("breadth_gate", "dd_brake_daily", "vol_target", "sector_cap"):
        if raw.get(f) is not None:
            raise ValueError(f"unsupported spec: {f}={raw.get(f)!r}; only the daily index_gate is supported")
    tah = raw.get("tax_aware_hold", None)
    if tah is not None and tah is not False:
        raise ValueError(f"unsupported spec: tax_aware_hold={tah!r}; tax-aware holds are engine-only")
    if raw.get("extended_warmup", False):
        raise ValueError(
            "unsupported spec: extended_warmup=True needs early-start engine data; "
            "the checker builds from the legacy starts (market 2020-09-01, indices 2019-01-01)")
    if raw.get("corr_skip") is not None:
        raise ValueError(
            f"unsupported spec: corr_skip={raw.get('corr_skip')!r}; "
            "correlation-aware selection is engine-only")

    return CheckedSpec(
        hypothesis=str(raw.get("hypothesis") or ""),
        expected=str(raw.get("expected") or ""),
        score_col=col,
        score_sign=int(sign),
        score_weight=float(weight),
        filters=_norm_rules(raw.get("filters"), "filters"),
        vetoes=_norm_rules(raw.get("vetoes"), "vetoes"),
        n_stocks=(None if sleeves_norm is not None else int(n_stocks)),
        phase=phase,
        index_gate=_norm_index_gate(raw.get("index_gate")),
        execution=_norm_execution(raw.get("execution")),
        trial_id=(str(raw["trial_id"]) if raw.get("trial_id") else None),
        sleeves=sleeves_norm,
    )


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def spec_sha256(spec: CheckedSpec) -> str:
    return hashlib.sha256(canonical_json(spec.to_dict()).encode("utf-8")).hexdigest()


# Engine-hash mirror (factor_loop TrialSpec.spec_hash / locked_signature).
# The checker refuses every non-default value for the omitted fields, so the
# full TrialSpec-shaped payload is reconstructible from CheckedSpec plus the
# TrialSpec defaults below. Sleeves serialise exactly as the engine does
# (see _sleeve_to_dict), and the JSON encoding mirrors the engine's dumps
# call byte for byte. These hashes are not written to the lock record (that
# keeps spec_sha256 above, plus the engine_signature factor_loop lock adds);
# they exist so tests can prove checker and engine hash the same economic
# spec identically, for plain and sleeve specs alike.
_V2_HASH_FIELDS = ("index_gate", "breadth_gate", "dd_brake_daily",
                   "vol_target", "sector_cap", "tax_aware_hold")


# The checker canonicalises gate names to upper case; the engine stores the
# two BSE names in its own spelling, which enters its spec hash. The hash
# payload maps them back so the mirror hashes equal the engine's (check D1).
_ENGINE_GATE_SPELLING = {"BSE SENSEX": "BSE Sensex",
                         "BSE 250 SMALLCAP": "BSE 250 SmallCap"}


def _engine_gate(gate: Any) -> Any:
    if not isinstance(gate, Mapping) or "index" not in gate:
        return gate
    g = dict(gate)
    idx = g["index"]
    if isinstance(idx, (list, tuple)):
        g["index"] = [_ENGINE_GATE_SPELLING.get(str(x), x) for x in idx]
    else:
        g["index"] = _ENGINE_GATE_SPELLING.get(str(idx), idx)
    return g


def trial_payload(spec: CheckedSpec) -> Dict[str, Any]:
    """Full TrialSpec-shaped dict for a supported-subset CheckedSpec."""
    d = spec.to_dict()
    d["index_gate"] = _engine_gate(d["index_gate"])
    return {
        "hypothesis": spec.hypothesis,
        "expected": spec.expected,
        "score": d["score"],
        "filters": d["filters"],
        "vetoes": d["vetoes"],
        "n_stocks": spec.n_stocks,
        "weighting": "equal",
        "rank_buffer": 0,
        "cash_rule": "none",
        "stop_rule": None,
        "phase": spec.phase,
        "lock_id": None,
        "regime_bear_scale": 0.50,
        "regime_sma_window": 200,
        "dd_brake_start": None,
        "dd_brake_full": None,
        "dd_brake_min_scale": 0.10,
        "dd_brake_power": 1.5,
        "index_gate": d["index_gate"],
        "breadth_gate": None,
        "dd_brake_daily": None,
        "vol_target": None,
        "sector_cap": None,
        "tax_aware_hold": None,
        "execution": d["execution"],
        "extended_warmup": False,
        "sleeves": d.get("sleeves"),
        "corr_skip": None,
        "trial_id": spec.trial_id,
    }


def _engine_hash(payload: Mapping[str, Any]) -> str:
    blob = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def spec_hash(spec: CheckedSpec) -> str:
    """12-hex mirror of ``TrialSpec.spec_hash()`` for the supported subset."""
    payload = trial_payload(spec)
    payload.pop("trial_id", None)
    for k in _V2_HASH_FIELDS:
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
    return _engine_hash(payload)[:12]


def locked_signature(spec: CheckedSpec) -> str:
    """16-hex mirror of ``factor_loop.locked_signature`` (the record's
    ``engine_signature``): economic fields only (hypothesis, expected,
    phase, lock_id, trial_id excluded; sleeves kept, even when null)."""
    payload = trial_payload(spec)
    for k in ("hypothesis", "expected", "phase", "lock_id", "trial_id"):
        payload.pop(k, None)
    for k in _V2_HASH_FIELDS:
        if payload.get(k) is None:
            payload.pop(k, None)
    if payload.get("execution") is None:
        payload.pop("execution", None)
    if payload.get("corr_skip") is None:
        payload.pop("corr_skip", None)
    if not payload.get("extended_warmup"):
        payload.pop("extended_warmup", None)
    return _engine_hash(payload)[:16]


# --------------------------------------------------------------------------- #
# Tax: FY-netted FIFO capital gains at each sale's own rate regime
# --------------------------------------------------------------------------- #
def _fallback_rates(day: str) -> Tuple[float, float, float]:
    if str(day)[:10] >= "2024-07-23":
        return 0.20, 0.125, 125_000.0
    return 0.15, 0.10, 100_000.0


def _fy_key(day: str) -> int:
    d = _d(day)
    return d.year + 1 if d.month >= 4 else d.year


class FiscalYearTax:
    """Incremental FY tax: pools per FY by bucket and sale-date rate regime.

    Losses net within their bucket first (latest gain pools first); an
    excess short-term loss then offsets long-term gains in the same FY
    before the LT exemption; a long-term loss never offsets short-term
    gains. The LT exemption (largest cap seen in the FY's pools) is
    consumed chronologically. ``charge`` returns the change in the FY
    total since the previous charge (negative = refund).
    """

    def __init__(self, rules: Optional[Sequence[Dict[str, Any]]] = None) -> None:
        self.rules = list(rules) if rules else None
        self._st: Dict[int, Dict[float, Dict[str, Any]]] = {}
        self._lt: Dict[int, Dict[Tuple[float, float], Dict[str, Any]]] = {}
        self._paid: Dict[int, float] = {}

    def rates(self, day: str) -> Tuple[float, float, float]:
        day = str(day)[:10]
        if self.rules:
            vals: Dict[str, float] = {}
            for r in self.rules:
                if r["from"] <= day <= r["to"]:
                    vals[r["rule"]] = float(r["value"])
            if {"stcg_rate", "ltcg_rate", "ltcg_exemption_inr"} <= set(vals):
                return vals["stcg_rate"], vals["ltcg_rate"], vals["ltcg_exemption_inr"]
        return _fallback_rates(day)

    @staticmethod
    def _offset(pools: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], float]:
        gains = [dict(p, amount=float(p["net"])) for p in pools if float(p["net"]) > 0.0]
        excess = 0.0
        for p in pools:
            net = float(p["net"])
            if net >= 0.0:
                continue
            rem = -net
            for g in reversed(gains):
                if rem <= 0.0:
                    break
                take = min(rem, float(g["amount"]))
                g["amount"] = float(g["amount"]) - take
                rem -= take
            excess += rem
        return [g for g in gains if float(g["amount"]) > 1e-9], excess

    def _fy_tax(self, fy: int) -> float:
        st_pools = sorted(self._st.get(fy, {}).values(),
                           key=lambda p: (str(p["first"]), float(p["rate"])))
        lt_pools = sorted(self._lt.get(fy, {}).values(),
                           key=lambda p: (str(p["first"]), float(p["rate"]), float(p["exempt"])))
        st_gains, excess_st = self._offset(st_pools)
        tax = sum(float(g["amount"]) * float(g["rate"]) for g in st_gains)
        lt_gains, _ = self._offset(lt_pools)
        if excess_st > 0.0 and lt_gains:
            rem = float(excess_st)
            for g in reversed(lt_gains):
                if rem <= 0.0:
                    break
                take = min(rem, float(g["amount"]))
                g["amount"] = float(g["amount"]) - take
                rem -= take
            lt_gains = [g for g in lt_gains if float(g["amount"]) > 1e-9]
        used = cap_seen = 0.0
        for g in lt_gains:
            cap_seen = max(cap_seen, float(g["exempt"]))
            take = min(float(g["amount"]), max(0.0, cap_seen - used))
            used += take
            tax += (float(g["amount"]) - take) * float(g["rate"])
        return float(tax)

    def charge(self, day: str, st_gain: float, lt_gain: float) -> float:
        day = str(day)[:10]
        fy = _fy_key(day)
        stcg, ltcg, exempt = self.rates(day)
        sp = self._st.setdefault(fy, {}).setdefault(
            float(stcg), {"net": 0.0, "first": day, "rate": float(stcg)})
        sp["net"] = float(sp["net"]) + float(st_gain)
        sp["first"] = min(str(sp["first"]), day)
        lp = self._lt.setdefault(fy, {}).setdefault(
            (float(ltcg), float(exempt)),
            {"net": 0.0, "first": day, "rate": float(ltcg), "exempt": float(exempt)})
        lp["net"] = float(lp["net"]) + float(lt_gain)
        lp["first"] = min(str(lp["first"]), day)
        total = self._fy_tax(fy)
        incr = total - self._paid.get(fy, 0.0)
        self._paid[fy] = total
        return float(incr)


def buy_hold_after_tax_multiple(start: str, end: str, gross_multiple: float,
                                rules: Optional[Sequence[Dict[str, Any]]],
                                capital: float = CAPITAL_INR) -> float:
    gain = (float(gross_multiple) - 1.0) * float(capital)
    if gain <= 0.0 or float(capital) <= 0.0:
        return float(gross_multiple)
    days = (_d(end) - _d(start)).days
    tax = FiscalYearTax(rules)
    if days > 365:
        incr = tax.charge(str(end)[:10], 0.0, gain)
    else:
        incr = tax.charge(str(end)[:10], gain, 0.0)
    return float(gross_multiple) - incr / float(capital)


# --------------------------------------------------------------------------- #
# Statistics (rf = 0, daily; years = calendar days / 365.25)
# --------------------------------------------------------------------------- #
def slice_stats(dates: Sequence[str], navs: Sequence[float]) -> Dict[str, Any]:
    nav = np.asarray(navs, dtype=np.float64)
    dts = [str(d)[:10] for d in dates]
    out: Dict[str, Any] = {
        "cagr": float("nan"), "sharpe_ann": float("nan"), "max_dd": float("nan"),
        "n": int(len(nav)), "start": dts[0] if dts else None, "end": dts[-1] if dts else None,
    }
    if len(nav) < 3 or np.any(~np.isfinite(nav)) or np.any(nav <= 0.0):
        return out
    years = max(1e-6, (_d(dts[-1]) - _d(dts[0])).days / 365.25)
    out["years"] = years
    out["cagr"] = float((nav[-1] / nav[0]) ** (1.0 / years) - 1.0)
    rets = nav[1:] / nav[:-1] - 1.0
    sd = float(np.std(rets, ddof=1)) if len(rets) > 1 else 0.0
    out["sharpe_ann"] = float(np.mean(rets)) / sd * math.sqrt(252.0) if sd > 1e-12 else 0.0
    peak = np.maximum.accumulate(nav)
    out["max_dd"] = float(np.min(nav / peak - 1.0))
    return out


def _window_slice(dates: Sequence[str], navs: Sequence[float], window: str):
    lo, hi = WINDOWS[window]
    keep = [i for i, d in enumerate(dates) if lo <= str(d)[:10] <= hi]
    arr = np.asarray(navs, dtype=np.float64)
    return [str(dates[i])[:10] for i in keep], arr[keep] if keep else np.empty(0)


# --------------------------------------------------------------------------- #
# Panel + point-in-time extra features
# --------------------------------------------------------------------------- #
def _normalize_panel(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out["entity_id"] = out["entity_id"].astype(str)
    return out


def _isin_to_entity(panel: pd.DataFrame) -> Dict[str, str]:
    if "isin" not in panel.columns or "entity_id" not in panel.columns:
        return {}
    sub = panel.dropna(subset=["isin", "entity_id"])
    if sub.empty:
        return {}
    modal = sub.groupby(sub["isin"].astype(str))["entity_id"].agg(
        lambda s: s.astype(str).mode().iloc[0])
    return {str(k): str(v) for k, v in modal.items()}


def pit_join_features(panel: pd.DataFrame, extra: pd.DataFrame,
                      isin_to_entity: Optional[Mapping[str, str]] = None) -> pd.DataFrame:
    """Latest extra row with known_at <= signal date (date when no known_at)."""
    if extra is None or extra.empty:
        return panel
    ex = extra.copy()
    if "entity_id" in ex.columns:
        ex["entity_id"] = ex["entity_id"].astype(str)
    elif "isin" in ex.columns:
        if not isin_to_entity:
            raise ValueError("extra features keyed by isin need an isin->entity map")
        mapped = ex["isin"].astype(str).map(isin_to_entity)
        if mapped.isna().all():
            raise ValueError("extra features keyed by isin: no isin maps to a panel entity")
        ex["entity_id"] = mapped
        ex = ex.dropna(subset=["entity_id"])
    else:
        raise ValueError("extra features must carry entity_id or isin")
    known_col = "known_at" if "known_at" in ex.columns else "date"
    if known_col not in ex.columns:
        raise ValueError("extra features must carry known_at or date")
    ex["_known"] = pd.to_datetime(ex[known_col]).astype("datetime64[ns]")
    drop = {"entity_id", "isin", "date", "known_at", "_known"}
    for c in ex.columns:
        if c not in drop:
            _reject_future(c, "extra feature")
    value_cols = [c for c in ex.columns if c not in drop and pd.api.types.is_numeric_dtype(ex[c])]
    if not value_cols:
        return panel
    ex = ex.sort_values(["entity_id", "_known"], kind="mergesort")
    ex = ex.drop_duplicates(["entity_id", "_known"], keep="last")
    ex = ex.sort_values("_known", kind="mergesort")
    left = panel.copy()
    left["_signal"] = pd.to_datetime(left["date"]).astype("datetime64[ns]")
    left = left.sort_values("_signal", kind="mergesort")
    merged = pd.merge_asof(
        left, ex[["entity_id", "_known", *value_cols]],
        left_on="_signal", right_on="_known", by="entity_id",
        direction="backward", allow_exact_matches=True)
    return merged.drop(columns=["_signal", "_known"], errors="ignore")


def load_panel(panel_path: Path, extra_paths: Sequence[Path] = ()) -> pd.DataFrame:
    raw = pd.read_parquet(panel_path)
    if "entity_id" not in raw.columns and "isin" in raw.columns:
        raw = raw.copy()
        raw["entity_id"] = raw["isin"]
    for need in ("date", "entity_id"):
        if need not in raw.columns:
            raise ValueError(f"panel {panel_path} lacks column {need!r}")
    panel = raw.copy()
    # Minimal point-in-time derivations mirrored from the panel preparation:
    # reciprocal estimate yields and implied PAT growth (only when absent).
    if "fwd_ey_1y" not in panel.columns and "fwd_pe_1y" in panel.columns:
        pe = pd.to_numeric(panel["fwd_pe_1y"], errors="coerce")
        panel["fwd_ey_1y"] = np.where(pe > 0.0, 1.0 / pe, np.nan)
    if "fwd_pe_1y" not in panel.columns and "fwd_ey_1y" in panel.columns:
        ey = pd.to_numeric(panel["fwd_ey_1y"], errors="coerce")
        panel["fwd_pe_1y"] = np.where(ey > 0.0, 1.0 / ey, np.nan)
    if "implied_pat_growth" not in panel.columns \
            and {"est_pat_1y", "ttm_pat"}.issubset(panel.columns):
        denom = pd.to_numeric(panel["ttm_pat"], errors="coerce")
        num = pd.to_numeric(panel["est_pat_1y"], errors="coerce")
        panel["implied_pat_growth"] = np.where(
            denom.abs() > 1e-6, (num - denom) / denom.abs(), np.nan)
    panel = _normalize_panel(panel)
    isin_map = _isin_to_entity(panel)
    for xp in extra_paths or ():
        panel = pit_join_features(panel, pd.read_parquet(Path(xp)), isin_map)
        panel = _normalize_panel(panel)
    return panel


# --------------------------------------------------------------------------- #
# Market data built from frames (snapshot query or in-memory test frames)
# --------------------------------------------------------------------------- #
@dataclass
class Market:
    days: List[str]
    ent_to_idx: Dict[str, int]
    raw_mat: np.ndarray
    open_mat: np.ndarray
    close_mat: np.ndarray
    adv_mat: np.ndarray
    sess_mat: np.ndarray
    value_mat: np.ndarray
    index_series: Dict[str, List[Tuple[str, float]]]
    tax_rules: Optional[List[Dict[str, Any]]]

    @property
    def all_idx(self) -> Dict[str, int]:
        return {d: i for i, d in enumerate(self.days)}


def _clean_pos(values: Any) -> np.ndarray:
    arr = pd.to_numeric(pd.Series(list(values)), errors="coerce").to_numpy(dtype=np.float64) \
        if not isinstance(values, np.ndarray) else pd.to_numeric(
            values, errors="coerce").astype(np.float64)
    return np.where(np.isfinite(arr) & (arr > 0.0), arr, np.nan)


def build_market(daily: pd.DataFrame,
                 index_series: Mapping[str, Sequence[Tuple[Any, Any]]],
                 tax_rules: Optional[Sequence[Dict[str, Any]]] = None) -> Market:
    """Matrices for panel entities from raw/open/close/value rows.

    ``daily`` needs entity_id, date, raw_close, tr_open, tr_close, value_inr.
    ADV at a row is the mean of the last 20 valid traded values over the
    entity's own rows (needs >= 5 in the deque); sessions behind it are the
    cumulative valid count capped at 20. Cells with no row that day stay NaN.
    """
    frame = daily.copy()
    frame["entity_id"] = frame["entity_id"].astype(str)
    frame["date"] = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
    frame = frame.sort_values(["entity_id", "date"], kind="mergesort")
    frame = frame.drop_duplicates(["entity_id", "date"], keep="last").reset_index(drop=True)
    days = sorted(frame["date"].unique().tolist())
    ents = sorted(frame["entity_id"].unique().tolist())
    ent_to_idx = {e: i for i, e in enumerate(ents)}
    day_idx = {d: i for i, d in enumerate(days)}
    shape = (len(ents), len(days))
    mats = {k: np.full(shape, np.nan, dtype=np.float64)
            for k in ("raw", "open", "close", "value", "adv", "sess")}
    if len(frame):
        ei = frame["entity_id"].map(ent_to_idx).to_numpy(dtype=int)
        di = frame["date"].map(day_idx).to_numpy(dtype=int)
        mats["raw"][ei, di] = _clean_pos(frame["raw_close"].to_numpy())
        mats["open"][ei, di] = _clean_pos(frame["tr_open"].to_numpy())
        mats["close"][ei, di] = _clean_pos(frame["tr_close"].to_numpy())
        mats["value"][ei, di] = _clean_pos(frame["value_inr"].to_numpy())
        vals = pd.to_numeric(frame["value_inr"], errors="coerce").to_numpy(dtype=np.float64)
        for e_name, grp in frame.groupby("entity_id", sort=True):
            e = ent_to_idx[str(e_name)]
            hist: deque = deque(maxlen=ADV_WINDOW)
            cum_valid = 0
            idxs = grp.index.to_numpy()
            for row_pos, v in zip(idxs, vals[idxs]):
                if math.isfinite(float(v)) and float(v) > 0.0:
                    hist.append(float(v))
                    cum_valid += 1
                j = day_idx[str(frame.at[row_pos, "date"])[:10]]
                mats["sess"][e, j] = float(min(cum_valid, ADV_WINDOW))
                if len(hist) >= ADV_MIN_DEQUE:
                    mats["adv"][e, j] = sum(hist) / len(hist)
    idx: Dict[str, List[Tuple[str, float]]] = {}
    for name, pairs in (index_series or {}).items():
        clean = [(str(d)[:10], float(v)) for d, v in pairs
                 if v is not None and math.isfinite(float(v)) and float(v) > 0.0]
        idx[str(name)] = sorted(clean)
    return Market(days=days, ent_to_idx=ent_to_idx, raw_mat=mats["raw"],
                  open_mat=mats["open"], close_mat=mats["close"], adv_mat=mats["adv"],
                  sess_mat=mats["sess"], value_mat=mats["value"], index_series=idx,
                  tax_rules=list(tax_rules) if tax_rules else None)


def load_snapshot_frames(snapshot: Path, entities: Sequence[str]):
    """Read daily prices, index TRI and tax rules from a snapshot read-only."""
    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        edf = pd.DataFrame({"entity_id": sorted(set(str(e) for e in entities))})
        con.register("_sc_ents", edf)
        try:
            daily = con.execute(
                """WITH px AS (
                     SELECT p.entity_id, CAST(p.date AS VARCHAR) AS date,
                            p.close AS raw_close,
                            COALESCE(p.adj_open * NULLIF(p.cum_div_factor, 0),
                                     p.tr_close, p.adj_close, p.close) AS tr_open,
                            COALESCE(p.tr_close, p.adj_close, p.close) AS tr_close,
                            p.value_inr,
                            row_number() OVER (PARTITION BY p.entity_id, p.date
                                               ORDER BY (p.exch = 'NSE') DESC) AS rn
                     FROM px_daily p JOIN _sc_ents e ON p.entity_id = e.entity_id
                     WHERE p.date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
                   )
                   SELECT entity_id, date, raw_close, tr_open, tr_close, value_inr
                   FROM px WHERE rn = 1 ORDER BY entity_id, date""",
                [MARKET_START, DATA_END]).df()
        finally:
            con.unregister("_sc_ents")
        aliases = {n.upper(): n for n in (*INDEX5, "NIFTY 500")}
        series: Dict[str, List[Tuple[str, float]]] = {n: [] for n in (*INDEX5, "NIFTY 500")}
        for nm, dt, tri in con.execute(
                """SELECT UPPER(index_name) AS nm, CAST(date AS VARCHAR) AS dt, tri
                   FROM index_tri
                   WHERE CAST(date AS DATE) BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
                     AND tri IS NOT NULL ORDER BY dt""",
                [INDEX_START, DATA_END]).fetchall():
            if str(nm) in aliases and tri is not None and math.isfinite(float(tri)) and float(tri) > 0:
                series[aliases[str(nm)]].append((str(dt)[:10], float(tri)))
        rules = None
        try:
            df = con.execute(
                "SELECT rule, value, effective_from, effective_to FROM tax_rules").df()
            if not df.empty:
                rules = [{"rule": str(r.rule), "value": float(r.value),
                          "from": str(r.effective_from)[:10],
                          "to": str(r.effective_to)[:10]}
                         for r in df.itertuples(index=False)]
        except Exception:
            rules = None
        return daily, series, rules
    finally:
        con.close()


def load_market(snapshot: Path, panel: pd.DataFrame) -> Market:
    entities = sorted(panel["entity_id"].dropna().unique().tolist())
    daily, series, rules = load_snapshot_frames(Path(snapshot), entities)
    return build_market(daily, series, rules)


# --------------------------------------------------------------------------- #
# Signals: percentile rank, filters, vetoes
# --------------------------------------------------------------------------- #
def _eval_rule_mask(df: pd.DataFrame, rules: Sequence[Mapping[str, Any]]) -> pd.Series:
    mask = pd.Series(True, index=df.index)
    for r in rules or []:
        _reject_future(r["column"], "filter/veto")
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
            else:
                hit = num < t
        mask = mask & hit.fillna(False)
    return mask


def _prepare_sleeve_signals(sleeve: Mapping[str, Any], panel: pd.DataFrame):
    """Ranked/vetoed names per date for one sleeve's score+filters+vetoes.

    The sleeve score is the percentile-rank composite over its entries
    (signed weights folded in, exactly the ``prepare_signals`` formula
    generalised to several entries); ranks are on the full panel, filters
    then restrict the pool, ties break by entity_id ascending.
    """
    entries = list(sleeve.get("score") or ())
    needed = [str(c) for c, _, _ in entries] \
        + [str(r["column"]) for r in sleeve.get("filters") or ()] \
        + [str(r["column"]) for r in sleeve.get("vetoes") or ()]
    missing = [c for c in dict.fromkeys(needed) if c not in panel.columns]
    if missing:
        raise ValueError(f"panel lacks signal column(s) {missing} for this spec")
    total = pd.Series(0.0, index=panel.index, dtype=np.float64)
    w_sum = pd.Series(0.0, index=panel.index, dtype=np.float64)
    for col, sign, wt in entries:
        signed_w = float(sign) * float(wt)
        ranks = panel.groupby("date")[str(col)].rank(pct=True)
        ok = ranks.notna()
        total = total.add(ranks.fillna(0.0) * signed_w, fill_value=0.0)
        w_sum = w_sum.add(np.where(ok, abs(signed_w), 0.0), fill_value=0.0)
    scores = total.where(w_sum > 0) / w_sum.where(w_sum > 0)
    filt = _eval_rule_mask(panel, sleeve.get("filters") or ())
    work = panel.assign(_score=scores, _filt=filt)
    ranked_by_date: Dict[str, List[str]] = {}
    veto_by_date: Dict[str, frozenset] = {}
    for s_date, g in work.groupby("date", sort=True):
        g = g[g["_filt"] & g["_score"].notna()]
        if g.empty:
            ranked_by_date[str(s_date)] = []
            veto_by_date[str(s_date)] = frozenset()
            continue
        if sleeve.get("vetoes"):
            veto_mask = _eval_rule_mask(g, sleeve.get("vetoes") or ())
            veto_by_date[str(s_date)] = frozenset(g.loc[~veto_mask, "entity_id"].astype(str))
        else:
            veto_by_date[str(s_date)] = frozenset()
        gg = g.sort_values(["_score", "entity_id"], ascending=[False, True], kind="mergesort")
        ranked_by_date[str(s_date)] = [str(e) for e in gg["entity_id"]]
    return ranked_by_date, veto_by_date


def prepare_signals(spec: CheckedSpec, panel: pd.DataFrame):
    """Ranked entity lists per signal date (score desc, entity asc on ties).

    Ranks are percentile ranks on the full panel; filters then restrict the
    pool and vetoes are recorded per date for selection-time backfill.
    Every panel date is a key, even when its ranked list is empty.
    Sleeve specs return one (ranked, vetoed) dict pair per sleeve instead.
    """
    if getattr(spec, "sleeves", None) is not None:
        ranked_list: List[Dict[str, List[str]]] = []
        veto_list: List[Dict[str, frozenset]] = []
        for sleeve in spec.sleeves or ():
            r_i, v_i = _prepare_sleeve_signals(sleeve, panel)
            ranked_list.append(r_i)
            veto_list.append(v_i)
        return ranked_list, veto_list
    needed = [spec.score_col] + [str(r["column"]) for r in spec.filters] \
        + [str(r["column"]) for r in spec.vetoes]
    missing = [c for c in dict.fromkeys(needed) if c not in panel.columns]
    if missing:
        raise ValueError(f"panel lacks signal column(s) {missing} for this spec")
    ranks = panel.groupby("date")[spec.score_col].rank(pct=True)
    signed = ranks * (float(spec.score_sign) * float(spec.score_weight))
    denom = np.where(ranks.notna(), abs(float(spec.score_weight)), 0.0)
    scores = (signed / denom).where(denom > 0) if len(panel) else signed
    filt = _eval_rule_mask(panel, spec.filters)
    work = panel.assign(_score=scores, _filt=filt)
    ranked_by_date: Dict[str, List[str]] = {}
    veto_by_date: Dict[str, frozenset] = {}
    for s_date, g in work.groupby("date", sort=True):
        g = g[g["_filt"] & g["_score"].notna()]
        if g.empty:
            ranked_by_date[str(s_date)] = []
            veto_by_date[str(s_date)] = frozenset()
            continue
        if spec.vetoes:
            veto_mask = _eval_rule_mask(g, spec.vetoes)
            veto_by_date[str(s_date)] = frozenset(g.loc[~veto_mask, "entity_id"].astype(str))
        else:
            veto_by_date[str(s_date)] = frozenset()
        gg = g.sort_values(["_score", "entity_id"], ascending=[False, True], kind="mergesort")
        ranked_by_date[str(s_date)] = [str(e) for e in gg["entity_id"]]
    return ranked_by_date, veto_by_date


# --------------------------------------------------------------------------- #
# The day-loop book
# --------------------------------------------------------------------------- #
def _align_index(series: Sequence[Tuple[str, float]], days: Sequence[str]) -> np.ndarray:
    by_date: Dict[str, float] = {}
    for d, v in series or []:
        if v is not None and math.isfinite(float(v)) and float(v) > 0:
            by_date[str(d)[:10]] = float(v)
    out = np.full(len(days), np.nan, dtype=np.float64)
    ordered = sorted(by_date)
    j = -1
    for i, day in enumerate(days):
        while j + 1 < len(ordered) and ordered[j + 1] <= str(day)[:10]:
            j += 1
        if j >= 0:
            out[i] = by_date[ordered[j]]
    return out


def _series_for_name(
    index_series: Mapping[str, Sequence[Tuple[str, float]]], name: Any,
) -> List[Tuple[str, float]]:
    """Index TRI pairs for a name (case-insensitive fallback)."""
    if name in index_series:
        return list(index_series[name])
    for k, v in index_series.items():
        if str(k).strip().lower() == str(name).strip().lower():
            return list(v)
    return []


def _composite_series(
    member_series: Sequence[Sequence[Tuple[str, float]]],
) -> List[Tuple[str, float]]:
    """Equal-weight daily-rebalanced composite (engine rule, mirrored).

    Only dates where every member has a value enter, in date order; the
    level is 1.0 on the first such date and each later kept date multiplies
    by ``1 + mean(member returns since the previous kept date)``.
    """
    dicts: List[Dict[str, float]] = []
    for s in member_series or []:
        by_date: Dict[str, float] = {}
        for d, v in s or []:
            if v is not None and math.isfinite(float(v)) and float(v) > 0:
                by_date[str(d)[:10]] = float(v)
        dicts.append(by_date)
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


def _gate_states(vals: Sequence[float], sma_days: int, confirm_days: int) -> List[bool]:
    w, k = int(sma_days), int(confirm_days)
    arr = np.asarray(vals, dtype=np.float64)
    on, below, above = True, 0, 0
    out: List[bool] = []
    for i in range(len(arr)):
        v = float(arr[i])
        if i + 1 >= w and math.isfinite(v):
            win = arr[i - w + 1:i + 1]
            if bool(np.all(np.isfinite(win))):
                if v >= float(np.mean(win)):
                    above += 1
                    below = 0
                    if above >= k:
                        on = True
                else:
                    below += 1
                    above = 0
                    if below >= k:
                        on = False
        out.append(on)
    return out


FIRST_SIGNAL_MODES = ("pre_window", "in_window")


def run_book(spec: CheckedSpec, panel: pd.DataFrame, market: Market,
             window: Optional[Tuple[str, str]] = None,
             first_signal: str = "pre_window",
             blind_authorized: bool = False) -> Dict[str, Any]:
    """Run the day-loop book.

    ``window=None`` is the legacy prove path (2021-2025). A ``(lo, hi)``
    window starts a fresh Rs 1 crore cash book on its first session; the
    gate and ADV histories still come from the full market/index data
    loaded into ``market``. First-signal rule (engine rule, the default):
    the last panel signal before the window maps onto the window's first
    session, exactly as the legacy path (and the engine) do — for a 2026
    window that is the 2025-12-31 signal. ``first_signal="in_window"``
    (analysis only, refused for live) instead uses only signals dated
    inside the window, so the book sits in cash until the first
    in-window signal trades at the next session.
    """
    if first_signal not in FIRST_SIGNAL_MODES:
        raise ValueError(f"first_signal must be one of {FIRST_SIGNAL_MODES}, got {first_signal!r}")
    ranked_by_date, veto_by_date = prepare_signals(spec, panel)
    sleeve_mode = getattr(spec, "sleeves", None) is not None
    windowed = window is not None
    if windowed:
        lo, hi = str(window[0])[:10], str(window[1])[:10]
    else:
        lo, hi = WINDOWS["prove"]
    _refuse_blind_window(lo, hi, blind_authorized)
    days = [d for d in market.days if lo <= d <= hi]
    if len(days) < 2:
        raise ValueError(f"insufficient trading days in window {lo}..{hi}: {len(days)}")
    exec_by_day: Dict[str, str] = {}
    _signal_dates = (
        sorted({d for rd in ranked_by_date for d in rd}) if sleeve_mode
        else sorted(ranked_by_date))
    for s_date in _signal_dates:
        if windowed and first_signal == "in_window" and not (lo <= str(s_date)[:10] <= hi):
            continue
        pos = bisect.bisect_right(days, s_date)
        if pos < len(days):
            exec_by_day[days[pos]] = s_date

    staged = bool(spec.execution)
    participation = float(spec.execution["participation"]) if staged else 0.0
    max_sessions = int(spec.execution["max_sessions"]) if staged else 0
    gate = spec.index_gate
    day_idx = market.all_idx

    def _mat_at(mat: np.ndarray, ent: str, day: str) -> Optional[float]:
        ei = market.ent_to_idx.get(ent)
        di = day_idx.get(str(day)[:10])
        if ei is None or di is None:
            return None
        v = float(mat[ei, di])
        return v if math.isfinite(v) else None

    def _exec_px(ent: str, day: str) -> Optional[float]:
        op = _mat_at(market.open_mat, ent, day)
        cl = _mat_at(market.close_mat, ent, day)
        return op or cl

    def _adv_at(ent: str, day: str) -> Optional[float]:
        adv = _mat_at(market.adv_mat, ent, day)
        if adv is None:
            return None
        sess = _mat_at(market.sess_mat, ent, day)
        if sess is None or sess < float(ADV_MIN_SESSIONS):
            return None
        return adv

    def _raw_at(ent: str, day: str) -> Optional[float]:
        ei = market.ent_to_idx.get(ent)
        if ei is None:
            return None
        pos = bisect.bisect_right(market.days, str(day)[:10]) - 1
        if pos < 0:
            return None
        v = float(market.raw_mat[ei, pos])
        return v if math.isfinite(v) else None

    def _adv_pass(ent: str, day: str) -> Optional[float]:
        adv = _adv_at(ent, day)
        if adv is None or adv < ADV_MIN_INR:
            return None
        raw = _raw_at(ent, day)
        if raw is None or raw < PENNY_PRICE_INR:
            return None
        return adv

    counts = {"vetoed": 0, "adv_reject": 0, "penny_reject": 0, "adv_capped": 0}
    sessions_needed: List[int] = []
    # Sessions-needed diagnostic: at the spec's staged participation when
    # staged execution is on, else the 2%-of-ADV-per-day build diagnostic.
    diag_build_fraction = participation if staged else 0.02

    def _select(s_date: str, open_nav: float):
        diag = dict(counts)
        vetoed = veto_by_date.get(s_date, frozenset())
        chosen: List[Tuple[str, float]] = []
        for ent in ranked_by_date.get(s_date, []):
            if len(chosen) >= spec.n_stocks:
                break
            if ent in vetoed:
                counts["vetoed"] += 1
                continue
            adv = _adv_at(ent, s_date)
            if adv is None or adv < ADV_MIN_INR:
                counts["adv_reject"] += 1
                continue
            raw = _raw_at(ent, s_date)
            if raw is None or raw < PENNY_PRICE_INR:
                counts["penny_reject"] += 1
                continue
            chosen.append((ent, float(adv)))
        desired: Dict[str, float] = {}
        if chosen and open_nav > 0.0:
            w = 1.0 / float(spec.n_stocks)
            for ent, adv in chosen:
                tgt = open_nav * w
                cap = ADV_CAP_FRACTION * adv
                if tgt > cap:
                    counts["adv_capped"] += 1
                    tgt = cap
                if tgt > 0.0:
                    desired[ent] = tgt
                    per_day = diag_build_fraction * adv
                    sessions_needed.append(int(math.ceil(tgt / per_day)) if per_day > 0 else 5)
        return desired

    def _select_sleeves(s_date: str, open_nav: float):
        """Merged sleeve selection for one signal (engine v4, equal only).

        Each sleeve walks its own ranked stream (full scan: veto, ADV
        >= Rs 50 lakh with 15 sessions, price >= Rs 10) and takes its first
        ``n_stocks`` eligible names at within weight ``1/n_stocks``. A name
        in several sleeves holds the summed ``sleeve_weight x within``
        contributions. Below 15 unique names, fill in ranked order from the
        largest-weight sleeve's remaining eligible candidates (that sleeve's
        within weights rescale over the enlarged membership, so its capital
        share is unchanged). Above 30 unique names, keep the 30 largest
        combined raw weights (tie entity asc), drop the rest from every
        membership, and rescale the kept raw weights to the pre-trim total.
        The combined target is ADV-capped once per name (10% of ADV20).
        """
        sleeves = list(spec.sleeves or [])
        streams: List[List[Tuple[str, float]]] = []
        memberships: List[List[Tuple[str, float]]] = []
        adv_by_ent: Dict[str, float] = {}
        for i, sleeve in enumerate(sleeves):
            vetoed_i = veto_by_date[i].get(s_date, frozenset()) \
                if isinstance(veto_by_date, list) else frozenset()
            ranked_i = ranked_by_date[i].get(s_date, []) \
                if isinstance(ranked_by_date, list) else []
            stream: List[Tuple[str, float]] = []
            for ent in ranked_i:
                if ent in vetoed_i:
                    counts["vetoed"] += 1
                    continue
                adv = _adv_at(ent, s_date)
                if adv is None or adv < ADV_MIN_INR:
                    counts["adv_reject"] += 1
                    continue
                raw = _raw_at(ent, s_date)
                if raw is None or raw < PENNY_PRICE_INR:
                    counts["penny_reject"] += 1
                    continue
                stream.append((ent, float(adv)))
                adv_by_ent.setdefault(ent, float(adv))
            streams.append(stream)
            memberships.append(list(stream[:int(sleeve["n_stocks"])]))

        def _unique(mems: Sequence[Sequence[Tuple[str, float]]]) -> set:
            return {ent for m in mems for ent, _ in m}

        def _within(idx: int, mem: Sequence[Tuple[str, float]]) -> Dict[str, float]:
            top = int(sleeves[idx]["n_stocks"])
            n = len(mem)
            if n == 0:
                return {}
            w = (1.0 / float(top)) if n <= top else (1.0 / float(n))
            return {ent: float(w) for ent, _ in mem}

        def _combined(mems):
            combined: Dict[str, float] = {}
            for j, sl in enumerate(sleeves):
                for ent, w in _within(j, mems[j]).items():
                    combined[ent] = combined.get(ent, 0.0) + float(sl["weight"]) * float(w)
            return combined

        unique = _unique(memberships)
        if sleeves and len(unique) < 15:
            filler_idx = 0
            for j in range(1, len(sleeves)):
                if float(sleeves[j]["weight"]) > float(sleeves[filler_idx]["weight"]):
                    filler_idx = j
            member_set = {ent for ent, _ in memberships[filler_idx]}
            for cand in streams[filler_idx]:
                if len(unique) >= 15:
                    break
                ent = cand[0]
                if ent in unique or ent in member_set:
                    continue
                memberships[filler_idx].append(cand)
                member_set.add(ent)
                unique.add(ent)

        combined = _combined(memberships)
        if len(unique) > 30:
            pre_total = float(sum(combined.values()))
            keep = sorted(unique, key=lambda e: (-float(combined.get(e, 0.0)), e))[:30]
            keep_set = set(keep)
            memberships = [[c for c in m if c[0] in keep_set] for m in memberships]
            combined = _combined(memberships)
            kept_total = float(sum(combined.values()))
            if kept_total > 0.0 and pre_total > 0.0:
                rescale = pre_total / kept_total
                combined = {e: float(v) * rescale for e, v in combined.items()}
            unique = keep_set

        desired2: Dict[str, float] = {}
        if combined and open_nav > 0.0:
            for ent in sorted(combined, key=lambda e: (-float(combined[e]), e)):
                adv = adv_by_ent.get(ent)
                if adv is None:
                    continue
                tgt = open_nav * float(combined[ent])
                cap = ADV_CAP_FRACTION * float(adv)
                if tgt > cap:
                    counts["adv_capped"] += 1
                    tgt = cap
                if tgt > 0.0:
                    desired2[ent] = float(tgt)
                    per_day = diag_build_fraction * float(adv)
                    sessions_needed.append(
                        int(math.ceil(tgt / per_day)) if per_day > 0 else 5)
        return desired2

    tax = FiscalYearTax(market.tax_rules)
    cash_at = CAPITAL_INR
    cash_pt = CAPITAL_INR
    lots: Dict[str, List[Dict[str, Any]]] = {}
    stale: Dict[str, float] = {}
    total_costs = 0.0
    total_taxes = 0.0
    trades = 0
    traded_value = 0.0
    nav_at_list: List[float] = []
    nav_pt_list: List[float] = []
    cash_share_list: List[float] = []
    no_holdings_days = 0

    pending_orders: Dict[str, Dict[str, Any]] = {}
    order_records: List[Dict[str, Any]] = []
    cancelled_orders = 0

    def _sell_fifo(ent: str, qty: float, price: float, day: str) -> None:
        nonlocal cash_at, cash_pt, total_costs, total_taxes, trades, traded_value
        tranches = lots.get(ent, [])
        if not tranches or qty <= 0.0 or price <= 0.0:
            return
        rem = min(qty, sum(t["qty"] for t in tranches))
        proceeds = rem * price
        fee = proceeds * HALF_COST
        sell_d = _d(day)
        st_gain = lt_gain = 0.0
        kept: List[Dict[str, Any]] = []
        for tr in tranches:
            if rem <= 1e-12:
                kept.append(tr)
                continue
            take = min(rem, tr["qty"])
            gain = take * (price - tr["buy_price"])
            if (sell_d - _d(tr["buy_date"])).days > 365:
                lt_gain += gain
            else:
                st_gain += gain
            left = tr["qty"] - take
            rem -= take
            if left > 1e-12:
                kept.append({"buy_date": tr["buy_date"], "qty": left,
                             "buy_price": tr["buy_price"]})
        tax_incr = tax.charge(day, st_gain, lt_gain)
        total_costs += fee
        traded_value += proceeds
        total_taxes += tax_incr
        cash_at += proceeds - fee - tax_incr
        cash_pt += proceeds - fee
        trades += 1
        if sum(t["qty"] for t in kept) > 1e-9:
            lots[ent] = kept
        else:
            lots.pop(ent, None)

    def _cap_value(ent: str, day: str) -> Optional[float]:
        ei = market.ent_to_idx.get(ent)
        di = day_idx.get(str(day)[:10])
        if ei is None or di is None or di <= 0:
            return None
        prev = di - 1
        val = float(market.value_mat[ei, prev])
        if not (math.isfinite(val) and val > 0.0):
            val = _mat_at(market.adv_mat, ent, market.days[prev])
        if val is None or not math.isfinite(float(val)) or float(val) <= 0.0:
            return None
        return participation * float(val)

    def _record_order(o: Mapping[str, Any], status: str, dropped_value: float = 0.0) -> None:
        order_records.append({
            "entity_id": o["ent"], "side": o["side"],
            "sessions": int(o.get("sessions", 0)), "status": status,
            "filled_value_inr": float(o.get("filled_value", 0.0)),
            "dropped_value_inr": float(dropped_value),
            "created_day": o.get("created_day"), "finished_day": o.get("_today"),
        })

    def _register_orders(desired: Mapping[str, float], day: str) -> int:
        nonlocal cancelled_orders
        ops = 0
        buys_raw: Dict[str, Tuple[float, float]] = {}
        sell_proceeds = 0.0
        for ent in sorted(set(lots.keys()) | set(desired.keys())):
            px = _exec_px(ent, day)
            if px is None or px <= 0.0:
                continue
            cur_qty = sum(t["qty"] for t in lots.get(ent, []))
            delta_qty = float(desired.get(ent, 0.0)) / px - cur_qty
            old = pending_orders.get(ent)
            if abs(delta_qty * px) <= 1.0:
                if old is not None:
                    cancelled_orders += 1
                    pending_orders.pop(ent, None)
                continue
            if delta_qty < 0.0:
                qty = min(cur_qty, -delta_qty)
                if qty <= 1e-12:
                    pending_orders.pop(ent, None)
                    continue
                keep_s = int(old.get("sessions", 0)) if old and old.get("side") == "sell" else 0
                keep_f = float(old.get("filled_value", 0.0)) if old and old.get("side") == "sell" else 0.0
                if old is not None and old.get("side") != "sell":
                    cancelled_orders += 1
                pending_orders[ent] = {"ent": ent, "side": "sell", "qty_rem": float(qty),
                                       "sessions": keep_s, "filled_value": keep_f,
                                       "created_day": day}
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
            keep_s = int(old.get("sessions", 0)) if old and old.get("side") == "buy" else 0
            keep_f = float(old.get("filled_value", 0.0)) if old and old.get("side") == "buy" else 0.0
            if old is not None and old.get("side") != "buy":
                cancelled_orders += 1
            pending_orders[ent] = {"ent": ent, "side": "buy", "qty_rem": float(qty),
                                   "sessions": keep_s, "filled_value": keep_f,
                                   "created_day": day}
            ops += 1
        return ops

    def _execute_pending(day: str) -> int:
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
            elif int(o["sessions"]) >= max_sessions:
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
                    cash_at -= principal + fee
                    cash_pt -= principal + fee
                    total_costs += fee
                    traded_value += principal
                    lots.setdefault(ent, []).append(
                        {"buy_date": day, "qty": exec_qty, "buy_price": px})
                    o["filled_value"] = float(o.get("filled_value", 0.0)) + principal
                    trades += 1
                    executed += 1
                else:
                    exec_qty = 0.0
                rem = float(o["qty_rem"]) - exec_qty
                if rem <= 1e-9:
                    _record_order(o, "completed")
                    pending_orders.pop(ent, None)
                elif int(o["sessions"]) >= max_sessions:
                    _record_order(o, "dropped_buy", dropped_value=rem * px)
                    pending_orders.pop(ent, None)
                else:
                    o["qty_rem"] = rem
        return executed

    def _trade_to(desired: Mapping[str, float], day: str) -> int:
        if staged:
            return _register_orders(desired, day)
        nonlocal cash_at, cash_pt, total_costs, trades, traded_value
        ops = 0
        for ent in list(lots.keys()):
            px = _exec_px(ent, day)
            if px is None or px <= 0.0:
                continue
            cur_val = sum(t["qty"] for t in lots[ent]) * px
            tgt = float(desired.get(ent, 0.0))
            if tgt <= 0.0:
                _sell_fifo(ent, sum(t["qty"] for t in lots[ent]), px, day)
                ops += 1
            elif cur_val > tgt + 1.0:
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
            cash_at -= principal + fee
            cash_pt -= principal + fee
            total_costs += fee
            traded_value += principal
            lots.setdefault(ent, []).append(
                {"buy_date": day, "qty": principal / px, "buy_price": px})
            trades += 1
            ops += 1
        return ops

    # Daily index gate state by market day (legacy warm-up from MARKET_START).
    index_on_by_day: Dict[str, bool] = {}
    if gate:
        if isinstance(gate["index"], (list, tuple)):
            members = [_series_for_name(market.index_series, n)
                       for n in gate["index"]]
            vals = _align_index(_composite_series(members), market.days)
        else:
            series = market.index_series.get(gate["index"])
            if series is None:
                for k, v in market.index_series.items():
                    if str(k).strip().lower() == str(gate["index"]).strip().lower():
                        series = v
                        break
            vals = _align_index(series or [], market.days)
        pos0 = bisect.bisect_left(market.days, MARKET_START)
        states = [True] * pos0 + _gate_states(
            vals[pos0:], int(gate["sma_days"]), int(gate["confirm_days"]))
        index_on_by_day = dict(zip(market.days, states))

    pending_scale: Optional[float] = None
    pending_changed: List[str] = []
    prev_component = 1.0
    last_target_weights: Dict[str, float] = {}
    gate_off_days = 0
    daily_ops = 0

    def _open_nav(day: str) -> float:
        total = cash_at
        for ent, trs in lots.items():
            px = _exec_px(ent, day) or stale.get(ent, trs[0]["buy_price"])
            total += sum(t["qty"] for t in trs) * px
        return total

    def _run_daily_open(day: str) -> None:
        nonlocal pending_scale, pending_changed, daily_ops
        scale = float(pending_scale) if pending_scale is not None else 1.0
        changed = list(pending_changed)
        pending_scale = None
        pending_changed = []
        if not changed or (not last_target_weights and not lots):
            return
        day_pos = day_idx.get(day, 0)
        prev_day = market.days[day_pos - 1] if day_pos > 0 else day
        open_nav = _open_nav(day)
        if open_nav <= 0.0:
            return
        desired: Dict[str, float] = {}
        for ent, w in last_target_weights.items():
            adv = _adv_pass(ent, prev_day)
            if adv is None:
                continue
            tgt = min(open_nav * float(w) * scale, ADV_CAP_FRACTION * float(adv))
            if tgt > 0.0:
                desired[ent] = tgt
        ops = _trade_to(desired, day)
        if ops:
            daily_ops += int(ops)

    for day in days:
        if pending_scale is not None and day not in exec_by_day:
            _run_daily_open(day)
        if day in exec_by_day:
            s_date = exec_by_day[day]
            open_nav = _open_nav(day)
            folded_scale = pending_scale
            folded_changed = list(pending_changed) if pending_scale is not None else []
            pending_scale = None
            pending_changed = []
            desired = _select_sleeves(s_date, open_nav) if sleeve_mode \
                else _select(s_date, open_nav)
            if gate and open_nav > 0.0:
                last_target_weights = {e: float(v) / float(open_nav)
                                        for e, v in desired.items()}
            if folded_scale is not None:
                desired = {e: float(v) * float(folded_scale)
                           for e, v in desired.items() if float(v) * float(folded_scale) > 0.0}
            ops = _trade_to(desired, day)
            if folded_changed and ops:
                daily_ops += int(ops)
        if staged:
            _execute_pending(day)
        holdings_val = 0.0
        for ent, trs in lots.items():
            cl = _mat_at(market.close_mat, ent, day)
            if cl is not None:
                stale[ent] = cl
            holdings_val += sum(t["qty"] for t in trs) * stale.get(ent, trs[0]["buy_price"])
        if cash_at < -1e-6:
            raise AssertionError(f"cash book borrowed on {day}: {cash_at}")
        nav_at = cash_at + holdings_val
        nav_at_list.append(nav_at)
        nav_pt_list.append(cash_pt + holdings_val)
        cash_share_list.append(cash_at / nav_at if nav_at > 0 else 1.0)
        if holdings_val <= 0.0:
            no_holdings_days += 1
        if gate:
            on = index_on_by_day.get(day, True)
            comp = 1.0 if on else (0.0 if gate["mode"] == "all_cash" else 0.5)
            changed = ["index_gate"] if abs(comp - prev_component) > 1e-9 else []
            if comp < 1.0:
                gate_off_days += 1
            prev_component = comp
            pending_scale = float(comp)
            pending_changed = changed

    if staged and pending_orders:
        last_c = days[-1]
        for ent in sorted(list(pending_orders.keys())):
            o = pending_orders[ent]
            o["_today"] = last_c
            if o.get("side") == "buy":
                cl = _mat_at(market.close_mat, ent, last_c)
                px = cl or stale.get(ent) or 0.0
                _record_order(o, "dropped_buy",
                              dropped_value=float(o["qty_rem"]) * float(px or 0.0))
            else:
                _record_order(o, "completed")
        pending_orders.clear()
    if lots:
        last = days[-1]
        for ent in list(lots.keys()):
            cl = _mat_at(market.close_mat, ent, last)
            px = cl or stale.get(ent)
            if px is not None and px > 0.0:
                _sell_fifo(ent, sum(t["qty"] for t in lots[ent]), px, last)
        nav_at_list[-1] = cash_at
        nav_pt_list[-1] = cash_pt
        cash_share_list[-1] = 1.0

    sess = [int(r["sessions"]) for r in order_records]
    dropped = [r for r in order_records if r["status"] == "dropped_buy"]
    forced = [r for r in order_records if r["status"] == "forced_sell"]
    v3_stats: Dict[str, Any] = {
        "participation": participation if staged else None,
        "max_sessions_limit": max_sessions if staged else None,
        "orders": int(len(order_records)),
        "buy_orders": int(sum(1 for r in order_records if r["side"] == "buy")),
        "sell_orders": int(sum(1 for r in order_records if r["side"] == "sell")),
        "cancelled_orders": int(cancelled_orders),
        "dropped_buy_orders": int(len(dropped)),
        "dropped_buy_value_inr": float(sum(float(r["dropped_value_inr"]) for r in dropped)),
        "forced_sell_orders": int(len(forced)),
        "forced_sell_value_inr": float(sum(float(r["dropped_value_inr"]) for r in forced)),
        "avg_sessions": float(np.mean(sess)) if sess else 0.0,
        "max_sessions_observed": int(max(sess)) if sess else 0,
        "multi_session_share": float(sum(1 for s in sess if s > 1) / len(sess)) if sess else 0.0,
        "cash_drag_inr": float(sum(float(r["dropped_value_inr"]) for r in dropped)),
    }
    return {
        "dates": days,
        "nav_after_tax": nav_at_list,
        "nav_pre_tax": nav_pt_list,
        "cash_share": cash_share_list,
        "costs_inr": float(total_costs),
        "taxes_inr": float(total_taxes),
        "trades": int(trades),
        "counts": counts,
        "sessions_needed": sessions_needed,
        "days_in_cash": int(no_holdings_days),
        "days_cash_over_half": int(sum(1 for s in cash_share_list if s > 0.5)),
        "avg_cash_share": float(np.mean(cash_share_list)) if cash_share_list else 0.0,
        "turnover": float(traded_value / float(np.mean(nav_at_list)))
        if nav_at_list and float(np.mean(nav_at_list)) > 0 else 0.0,
        "daily_rule_trades": int(daily_ops),
        "gate_off_days": int(gate_off_days),
        "v3": v3_stats,
        "final_cash": float(cash_at),
    }


# --------------------------------------------------------------------------- #
# Windows, indices, verdict legs, and the full check result
# --------------------------------------------------------------------------- #
def _index_stats_range(market: Market, name: str, lo: str, hi: str) -> Dict[str, Any]:
    pairs = [(str(d)[:10], float(v)) for d, v in market.index_series.get(name, [])
             if lo <= str(d)[:10] <= hi]
    if len(pairs) < 3:
        return {"cagr": float("nan"), "sharpe_ann": float("nan"), "max_dd": float("nan"),
                "after_tax_cagr": float("nan"), "total_return": float("nan"),
                "n": len(pairs)}
    st = slice_stats([p[0] for p in pairs], [p[1] for p in pairs])
    gross_mult = pairs[-1][1] / pairs[0][1] if pairs[0][1] > 0 else float("nan")
    net_mult = buy_hold_after_tax_multiple(pairs[0][0], pairs[-1][0], gross_mult,
                                           market.tax_rules)
    years = float(st.get("years") or float("nan"))
    at_cagr = float(net_mult ** (1.0 / years) - 1.0) \
        if years and math.isfinite(years) and net_mult > 0 else float("nan")
    return {**st, "after_tax_cagr": at_cagr, "gross_multiple": gross_mult,
            "total_return": float(gross_mult - 1.0) if math.isfinite(gross_mult)
            else float("nan")}


def _index_stats(market: Market, name: str, window: str) -> Dict[str, Any]:
    lo, hi = WINDOWS[window]
    return _index_stats_range(market, name, lo, hi)


def _clean(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, (np.floating,)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, (np.integer,)):
        return int(obj)
    return obj


def _beaten_legs(sst: Mapping[str, Any], ist: Mapping[str, Any]) -> Dict[str, bool]:
    def _depth(x: Any) -> float:
        return abs(float(x)) if x is not None and math.isfinite(float(x)) else float("nan")

    def _fin(x: Any) -> bool:
        return x is not None and math.isfinite(float(x))

    return {
        "cagr": bool(_fin(sst.get("cagr")) and _fin(ist.get("cagr"))
                     and float(sst["cagr"]) > float(ist["cagr"])),
        "sharpe": bool(_fin(sst.get("sharpe_ann")) and _fin(ist.get("sharpe_ann"))
                       and float(sst["sharpe_ann"]) > float(ist["sharpe_ann"])),
        "drawdown": bool(_depth(sst.get("max_dd")) <= _depth(ist.get("max_dd"))),
    }


def _total_return(navs: Sequence[float]) -> float:
    if len(navs) < 2 or float(navs[0]) <= 0.0:
        return float("nan")
    return float(navs[-1]) / float(navs[0]) - 1.0


def _refuse_2026_window(lo: str, hi: str, label: Optional[str],
                        live_authorized: bool) -> None:
    """Function-level live guard: a window overlapping the 2026 year (or
    labelled live) computes only through the guarded live path, which
    sets ``live_authorized`` after :func:`check_live_lock` passes. A
    window entirely after 2026 is the blind guard's business, not this
    one's (blind authorisation never sets ``live_authorized``)."""
    if live_authorized:
        return
    lo, hi = str(lo)[:10], str(hi)[:10]
    if label == "live" or (lo <= LIVE_YEAR[1] and hi >= LIVE_YEAR[0]):
        raise ValueError(
            f"refusing window {lo}..{hi}: it touches 2026; a 2026 window runs only "
            "through the guarded live path (verified lock with engine_signature, "
            "matching loaded files, exactly one logged engine look) — "
            "use `check --window live --lock-file LOCK.json`")


def _blind_overlaps(lo: str, hi: str) -> List[Tuple[str, str]]:
    """Blind periods overlapped (inclusively) by the outcome window lo..hi."""
    lo, hi = str(lo)[:10], str(hi)[:10]
    return [(blo, bhi) for blo, bhi in BLIND_PERIODS if lo <= bhi and hi >= blo]


def _blind_period_label(period: Tuple[str, str]) -> str:
    return f"{period[0]}..{period[1]}"


def _refuse_blind_window(lo: str, hi: str, blind_authorized: bool) -> None:
    """Function-level blind guard (rule 7): a window overlapping a blind
    period computes only through the guarded blind path, which sets
    ``blind_authorized`` after :func:`check_blind_lock` passes. A window
    overlapping both a blind period and the 2026 live year refuses even
    then: blind authorisation never covers 2026."""
    lo_s, hi_s = str(lo)[:10], str(hi)[:10]
    overlaps = _blind_overlaps(lo_s, hi_s)
    if overlaps and lo_s <= LIVE_YEAR[1] and hi_s >= LIVE_YEAR[0]:
        raise ValueError(
            f"refusing window {lo_s}..{hi_s}: it overlaps blind period "
            f"{_blind_period_label(overlaps[0])} and the 2026 live year "
            f"{LIVE_YEAR[0]}..{LIVE_YEAR[1]}; a blind look covers blind periods "
            "only — run windows touching 2026 through the live guard")
    if blind_authorized:
        return
    if overlaps:
        raise ValueError(
            f"refusing window {str(lo)[:10]}..{str(hi)[:10]}: it overlaps blind period "
            f"{_blind_period_label(overlaps[0])}; a blind window recomputes only "
            "through the guarded blind path (verified lock matching the spec "
            "signature, exactly one logged engine look in that blind period) — "
            "see check_blind_lock/run_blind_check")


def _count_blind_looks(lock_id: str, blind_period: str, live_looks: Path) -> int:
    """Looks logged for ``lock_id`` in ``blind_period`` (fail closed, like
    :func:`_count_live_looks`): a malformed line raises ValueError."""
    p = Path(live_looks)
    if not p.exists():
        return 0
    try:
        text = p.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"malformed live-looks file {p}: not valid UTF-8 ({exc})") from exc
    n = 0
    for i, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            raise ValueError(f"malformed line {i} in live-looks file {p}: blank line")
        try:
            entry = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"malformed line {i} in live-looks file {p}: {exc}") from exc
        if not isinstance(entry, Mapping) or not isinstance(entry.get("lock_id"), str):
            raise ValueError(
                f"malformed line {i} in live-looks file {p}: "
                "expected a JSON object with a string lock_id")
        if entry["lock_id"] == lock_id and entry.get("blind_period") == blind_period:
            n += 1
    return n


def compute_result(spec: CheckedSpec, panel: pd.DataFrame, market: Market,
                   window: Optional[Tuple[str, str]] = None,
                   window_label: Optional[str] = None,
                   first_signal: str = "pre_window",
                   live_authorized: bool = False,
                   blind_authorized: bool = False) -> Dict[str, Any]:
    """Legacy (``window=None``) learn/check/prove result, or a single
    windowed result labelled ``live``/``custom`` when ``window`` is given.
    ``live_authorized`` is internal: only the verified live path sets it;
    ``blind_authorized`` likewise for the verified blind path."""
    if window is not None:
        # Blind first: a mixed blind+2026 window gets the blind refusal
        # (blind authorisation never covers 2026) even when authorised.
        _refuse_blind_window(str(window[0])[:10], str(window[1])[:10],
                             blind_authorized)
        _refuse_2026_window(str(window[0])[:10], str(window[1])[:10],
                            window_label, live_authorized)
        return _compute_windowed_result(spec, panel, market, window,
                                        window_label or "custom",
                                        first_signal=first_signal,
                                        blind_authorized=blind_authorized)
    book = run_book(spec, panel, market)
    dates = book["dates"]
    windows: Dict[str, Any] = {}
    strat_by_window: Dict[str, Dict[str, Any]] = {}
    for w in ("learn", "check", "prove"):
        wd, wn_at = _window_slice(dates, book["nav_after_tax"], w)
        _, wn_pt = _window_slice(dates, book["nav_pre_tax"], w)
        st_at = slice_stats(wd, wn_at)
        st_pt = slice_stats(wd, wn_pt)
        strat_by_window[w] = st_at
        windows[w] = {"after_tax": st_at, "pre_tax": st_pt}
    indices: Dict[str, Any] = {}
    legs: Dict[str, Any] = {}
    n_beaten = 0
    for name in INDEX5:
        per: Dict[str, Any] = {}
        beat_all = True
        for w in ("learn", "check", "prove"):
            ist = _index_stats(market, name, w)
            sst = strat_by_window[w]
            leg = _beaten_legs(sst, ist)
            beaten = bool(leg["cagr"] and leg["sharpe"] and leg["drawdown"])
            beat_all = beat_all and beaten
            per[w] = {"strategy": sst, "index": ist, "beaten": beaten, "legs": leg}
        indices[name] = per
        legs[name] = {w: {"beaten": per[w]["beaten"], "legs": per[w]["legs"]}
                      for w in per}
        if beat_all:
            n_beaten += 1
    result = {
        "spec": spec.to_dict(),
        "spec_sha256": spec_sha256(spec),
        "strategy": {
            "windows": windows,
            "costs_inr": book["costs_inr"],
            "taxes_inr": book["taxes_inr"],
            "trades": book["trades"],
            "days_in_cash": book["days_in_cash"],
            "days_cash_over_half": book["days_cash_over_half"],
            "avg_cash_share": book["avg_cash_share"],
            "daily_rule_trades": book["daily_rule_trades"],
            "gate_off_days": book["gate_off_days"],
            "turnover": book["turnover"],
            "counts": book["counts"],
            "final_nav_inr": float(book["nav_after_tax"][-1]) if book["nav_after_tax"] else None,
            "final_nav_pre_tax_inr": float(book["nav_pre_tax"][-1]) if book["nav_pre_tax"] else None,
            "v3": book["v3"],
        },
        "indices": indices,
        "verdict": {
            "legs": legs,
            "n_beaten": int(n_beaten),
            "passes_all_five": bool(n_beaten == len(INDEX5)),
        },
        "nav_path": {
            "dates": list(dates),
            "after_tax": [float(x) for x in book["nav_after_tax"]],
            "pre_tax": [float(x) for x in book["nav_pre_tax"]],
        },
    }
    return _clean(result)


def _compute_windowed_result(spec: CheckedSpec, panel: pd.DataFrame, market: Market,
                             window: Tuple[str, str], label: str,
                             first_signal: str = "pre_window",
                             blind_authorized: bool = False) -> Dict[str, Any]:
    lo, hi = str(window[0])[:10], str(window[1])[:10]
    book = run_book(spec, panel, market, window=(lo, hi), first_signal=first_signal,
                    blind_authorized=blind_authorized)
    dates = book["dates"]
    st_at = dict(slice_stats(dates, book["nav_after_tax"]))
    st_pt = dict(slice_stats(dates, book["nav_pre_tax"]))
    st_at["total_return"] = _total_return(book["nav_after_tax"])
    st_pt["total_return"] = _total_return(book["nav_pre_tax"])
    indices: Dict[str, Any] = {}
    legs: Dict[str, Any] = {}
    n_beaten = 0
    for name in INDEX5:
        ist = _index_stats_range(market, name, lo, hi)
        leg = _beaten_legs(st_at, ist)
        beaten = bool(leg["cagr"] and leg["sharpe"] and leg["drawdown"])
        indices[name] = {label: {"strategy": st_at, "index": ist,
                                 "beaten": beaten, "legs": leg}}
        legs[name] = {label: {"beaten": beaten, "legs": leg}}
        if beaten:
            n_beaten += 1
    result = {
        "spec": spec.to_dict(),
        "spec_sha256": spec_sha256(spec),
        "window": {"label": label, "start": lo, "end": hi, "first_signal": first_signal},
        "strategy": {
            "windows": {label: {"after_tax": st_at, "pre_tax": st_pt}},
            "costs_inr": book["costs_inr"],
            "taxes_inr": book["taxes_inr"],
            "trades": book["trades"],
            "days_in_cash": book["days_in_cash"],
            "days_cash_over_half": book["days_cash_over_half"],
            "avg_cash_share": book["avg_cash_share"],
            "daily_rule_trades": book["daily_rule_trades"],
            "gate_off_days": book["gate_off_days"],
            "turnover": book["turnover"],
            "counts": book["counts"],
            "total_return": st_at["total_return"],
            "total_return_pre_tax": st_pt["total_return"],
            "final_nav_inr": float(book["nav_after_tax"][-1]) if book["nav_after_tax"] else None,
            "final_nav_pre_tax_inr": float(book["nav_pre_tax"][-1]) if book["nav_pre_tax"] else None,
            "v3": book["v3"],
        },
        "indices": indices,
        "verdict": {
            "legs": legs,
            "n_beaten": int(n_beaten),
            "passes_all_five": bool(n_beaten == len(INDEX5)),
        },
        "nav_path": {
            "dates": list(dates),
            "after_tax": [float(x) for x in book["nav_after_tax"]],
            "pre_tax": [float(x) for x in book["nav_pre_tax"]],
        },
    }
    return _clean(result)


def run_check(spec_raw: Mapping[str, Any], snapshot: Path, panel_path: Path,
              extra_paths: Sequence[Path] = ()) -> Dict[str, Any]:
    spec = parse_spec(spec_raw)
    panel = load_panel(Path(panel_path), [Path(p) for p in extra_paths or ()])
    market = load_market(Path(snapshot), panel)
    return compute_result(spec, panel, market)


def run_check_windowed(spec_raw: Mapping[str, Any], snapshot: Path, panel_path: Path,
                       extra_paths: Sequence[Path] = (),
                       window: Tuple[str, Optional[str]] = (LIVE_START, None),
                       window_label: Optional[str] = None,
                       first_signal: str = "pre_window",
                       live_authorized: bool = False,
                       blind_authorized: bool = False) -> Dict[str, Any]:
    """Windowed recomputation. ``window[1] is None`` (live) ends the window
    on the last day present in the loaded market data. A window touching
    2026 is refused here (before any file is read) unless
    ``live_authorized`` — set only by :func:`run_live_check` after the
    full live guard passes; likewise a blind-period window is refused
    unless ``blind_authorized`` — set only by :func:`run_blind_check`."""
    lo0 = str(window[0])[:10]
    hi0 = str(window[1])[:10] if window[1] else None
    _refuse_blind_window(lo0, hi0 or lo0, blind_authorized)
    if not live_authorized and (lo0 >= LIVE_START or (hi0 is not None and hi0 >= LIVE_START)):
        _refuse_2026_window(lo0, hi0 or lo0, window_label, live_authorized)
    spec = parse_spec(spec_raw)
    panel = load_panel(Path(panel_path), [Path(p) for p in extra_paths or ()])
    market = load_market(Path(snapshot), panel)
    lo = lo0
    hi = hi0 if hi0 else (market.days[-1] if market.days else lo)
    label = window_label or ("live" if lo == LIVE_START and not window[1] else "custom")
    return compute_result(spec, panel, market, window=(lo, hi), window_label=label,
                          first_signal=first_signal, live_authorized=live_authorized,
                          blind_authorized=blind_authorized)


def run_live_check(spec_raw: Mapping[str, Any], snapshot: Path, panel_path: Path,
                   extra_paths: Sequence[Path] = (), *,
                   lock_path: Path,
                   live_looks_path: Path = DEFAULT_LIVE_LOOKS,
                   index_history_path: Optional[Path] = None) -> Dict[str, Any]:
    """The guarded live path — the only caller allowed to set
    ``live_authorized``: verify the lock, bind the files actually loaded
    to it, require exactly one logged engine look, then recompute 2026.
    ``index_history_path`` (``--index-history``, default off) is bind-only:
    its hash must equal the lock's, but the recomputation still reads index
    TRI from the snapshot's ``index_tri`` (see :func:`check_live_lock` and
    STRATEGY_CHECK.md)."""
    check_live_lock(spec_raw, Path(lock_path), Path(live_looks_path),
                    snapshot_path=Path(snapshot), panel_path=Path(panel_path),
                    extra_paths=[Path(p) for p in extra_paths or ()],
                    index_history_path=Path(index_history_path) if index_history_path else None)
    return run_check_windowed(
        spec_raw, Path(snapshot), Path(panel_path), list(extra_paths or ()),
        window=(LIVE_START, None), window_label="live", live_authorized=True)


# --------------------------------------------------------------------------- #
# --expect comparison
# --------------------------------------------------------------------------- #
_TOLERANCES = {
    "cagr": 0.0005, "sharpe_ann": 0.005, "max_dd": 0.0005,
    "costs_inr": 10.0, "taxes_inr": 10.0,
    "trades": 0.0, "orders": 0.0, "dropped_buy_orders": 0.0,
    "forced_sell_orders": 0.0, "days_in_cash": 0.0, "daily_rule_trades": 0.0,
}


def _num(v: Any, percent_hint: bool = False) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, str):
        s = v.strip()
        if s.endswith("%"):
            try:
                return float(s[:-1]) / 100.0
            except ValueError:
                return None
        try:
            v = float(s)
        except ValueError:
            return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    if percent_hint and abs(f) > 1.5:
        return f / 100.0
    return f


def extract_expected(expect: Any) -> Tuple[Dict[str, float], List[str]]:
    """Pull comparable metrics out of ledger-row / our-output / flat shapes."""
    if isinstance(expect, list) and len(expect) == 1 and isinstance(expect[0], Mapping):
        expect = expect[0]
    if not isinstance(expect, Mapping):
        raise ValueError("EXPECT.json must be a JSON object (or one-row list)")
    exp: Dict[str, float] = {}
    consumed = set()

    def _window_dicts(src: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
        out: Dict[str, Mapping[str, Any]] = {}
        for container_key in ("windows", "strategy"):
            cont = src.get(container_key)
            if isinstance(cont, Mapping):
                for w in ("learn", "check", "prove", "live", "custom"):
                    sub = cont.get(w)
                    if isinstance(sub, Mapping):
                        inner = sub.get("after_tax") if isinstance(sub.get("after_tax"), Mapping) else sub
                        out[w] = inner
        for w in ("learn", "check", "prove", "live", "custom"):
            sub = src.get(w)
            if isinstance(sub, Mapping):
                inner = sub.get("after_tax") if isinstance(sub.get("after_tax"), Mapping) else sub
                out[w] = inner
        return out

    for w, sub in _window_dicts(expect).items():
        for metric, keys in (("cagr", ("cagr",)), ("sharpe_ann", ("sharpe_ann", "sharpe")),
                             ("max_dd", ("max_dd", "maxdd"))):
            for k in keys:
                if k in sub:
                    v = _num(sub[k], percent_hint=(metric != "sharpe_ann"))
                    if v is not None:
                        exp[f"{w}.{metric}"] = v
                        consumed.add((w, k))
                    break
    flat = expect
    for w in ("learn", "check", "prove", "live", "custom"):
        for metric, keys in (
                ("cagr", (f"{w}_cagr", f"cagr_{w}")),
                ("sharpe_ann", (f"{w}_sharpe_ann", f"{w}_sharpe", f"sharpe_{w}")),
                ("max_dd", (f"{w}_max_dd", f"{w}_maxdd", f"max_dd_{w}"))):
            for k in keys:
                if k in flat:
                    v = _num(flat[k], percent_hint=(metric != "sharpe_ann"))
                    if v is not None:
                        exp.setdefault(f"{w}.{metric}", v)
                    consumed.add(k)
                    break
    # Ledger-row spellings (prove window; fractions, max_strategy_dd is a depth).
    ledger_map = [
        ("strategy_cagr", "prove.cagr", False, False),
        ("portfolio_cagr", "prove.cagr", False, False),
        ("raw_sharpe_ann", "prove.sharpe_ann", False, False),
        ("max_strategy_dd", "prove.max_dd", False, True),
        ("costs_inr", "costs_inr", False, False),
        ("taxes_inr", "taxes_inr", False, False),
        ("trades", "trades", False, False),
        ("v2_days_in_cash", "days_in_cash", False, False),
        ("v2_gate_trades", "daily_rule_trades", False, False),
        ("v3_dropped_buy_orders", "dropped_buy_orders", False, False),
        ("v3_forced_sell_orders", "forced_sell_orders", False, False),
    ]
    for key, metric, pct, negate in ledger_map:
        if key in flat:
            v = _num(flat[key], percent_hint=pct)
            if v is not None:
                if negate:
                    v = -abs(v)
                exp.setdefault(metric, v)
            consumed.add(key)
    for key, metric in (("costs", "costs_inr"), ("cost_inr", "costs_inr"),
                        ("tax", "taxes_inr"), ("tax_inr", "taxes_inr"), ("taxes", "taxes_inr"),
                        ("orders", "orders"), ("dropped_buys", "dropped_buy_orders"),
                        ("dropped_buy_orders", "dropped_buy_orders"),
                        ("forced_sell_orders", "forced_sell_orders"),
                        ("cash_days", "days_in_cash"), ("days_in_cash", "days_in_cash")):
        if key in flat:
            v = _num(flat[key])
            if v is not None:
                exp.setdefault(metric, v)
            consumed.add(key)
    unmapped = [str(k) for k in flat if k not in consumed
                and k not in ("windows", "strategy", "learn", "check", "prove",
                              "live", "custom", "window",
                              "after_tax", "pre_tax", "verdict", "indices",
                              "nav_path", "spec", "spec_sha256")]
    return exp, unmapped


def _actual_metric(result: Mapping[str, Any], metric: str) -> Optional[float]:
    parts = metric.split(".")
    strat = result.get("strategy") or {}
    if len(parts) == 2:
        w, m = parts
        sub = ((strat.get("windows") or {}).get(w) or {}).get("after_tax") or {}
        v = sub.get(m)
        return float(v) if v is not None else None
    if metric == "orders":
        return float(((strat.get("v3") or {}).get("orders")))
    if metric in ("dropped_buy_orders", "forced_sell_orders"):
        v = (strat.get("v3") or {}).get(metric)
        return float(v) if v is not None else None
    v = strat.get(metric)
    return float(v) if v is not None else None


def compare_expect(result: Mapping[str, Any], expect: Any) -> Dict[str, Any]:
    exp, unmapped = extract_expected(expect)
    rows = []
    for metric, expected in sorted(exp.items()):
        actual = _actual_metric(result, metric)
        tol_key = metric.split(".")[-1]
        tol = _TOLERANCES.get(tol_key, 0.0)
        if actual is None:
            rows.append({"metric": metric, "expected": expected, "actual": None,
                         "diff": None, "tolerance": tol, "pass": False,
                         "note": "no actual value (metric not produced, e.g. unstaged orders)"})
            continue
        diff = actual - expected
        rows.append({"metric": metric, "expected": expected, "actual": actual,
                     "diff": diff, "tolerance": tol, "pass": bool(abs(diff) <= tol)})
    overall = "PASS" if rows and all(r["pass"] for r in rows) else "FAIL"
    return {"overall": overall, "rows": rows, "unmapped_expected_keys": unmapped,
            "tolerances": {"cagr_fraction": _TOLERANCES["cagr"],
                           "sharpe_ann": _TOLERANCES["sharpe_ann"],
                           "max_dd_fraction": _TOLERANCES["max_dd"],
                           "costs_tax_inr": 10.0, "counts": "exact"}}


# --------------------------------------------------------------------------- #
# Lock record: hashing, writing, verifying
# --------------------------------------------------------------------------- #
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_record(path: Path) -> Dict[str, Any]:
    p = Path(path)
    return {"path": str(p), "name": p.name, "size_bytes": p.stat().st_size,
            "sha256": sha256_file(p)}


def _git_commit() -> Tuple[Optional[str], Optional[bool]]:
    cwd = Path(__file__).resolve().parents[2]
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(cwd),
                              capture_output=True, text=True, timeout=15)
        commit = head.stdout.strip() if head.returncode == 0 else None
        if not commit:
            return None, None
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=str(cwd),
                               capture_output=True, text=True, timeout=15)
        return commit, bool(dirty.stdout.strip()) if dirty.returncode == 0 else None
    except Exception:
        return None, None


def _lock_numbers(result: Mapping[str, Any]) -> Dict[str, Any]:
    strat = result.get("strategy") or {}
    windows = {}
    for w in ("learn", "check", "prove"):
        sub = ((strat.get("windows") or {}).get(w) or {})
        windows[w] = {"after_tax": sub.get("after_tax"), "pre_tax": sub.get("pre_tax")}
    return {
        "windows": windows,
        "costs_inr": strat.get("costs_inr"),
        "taxes_inr": strat.get("taxes_inr"),
        "trades": strat.get("trades"),
        "days_in_cash": strat.get("days_in_cash"),
        "daily_rule_trades": strat.get("daily_rule_trades"),
        "final_nav_inr": strat.get("final_nav_inr"),
        "v3": strat.get("v3"),
        "verdict": result.get("verdict"),
        "indices_prove": {
            name: (per.get("prove") or {}).get("index")
            for name, per in (result.get("indices") or {}).items()},
    }


def _indices_metrics(result: Mapping[str, Any]) -> Dict[str, Any]:
    """Five-index metrics per window (the numbers recorded beside `checker`)."""
    out: Dict[str, Any] = {}
    for name, per in (result.get("indices") or {}).items():
        out[str(name)] = {}
        for w in ("learn", "check", "prove"):
            idx = (per.get(w) or {}).get("index") or {}
            out[str(name)][w] = {k: idx.get(k) for k in
                                 ("cagr", "sharpe_ann", "max_dd", "after_tax_cagr")}
    return out


def _numbers_payload(checker: Any, indices: Any) -> Dict[str, Any]:
    return {"checker": checker, "indices": indices}


def _numbers_sha256(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _diff_paths(a: Any, b: Any, prefix: str = "", limit: int = 10) -> List[str]:
    if len(prefix) > 200:
        return [prefix]
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        out: List[str] = []
        for k in sorted(set(a) | set(b), key=str):
            p = f"{prefix}.{k}" if prefix else str(k)
            if k not in a or k not in b:
                out.append(p)
            else:
                out += _diff_paths(a[k], b[k], p, limit)
            if len(out) >= limit:
                return out[:limit]
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [prefix or "$"]
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += _diff_paths(x, y, f"{prefix}[{i}]", limit)
            if len(out) >= limit:
                return out[:limit]
        return out
    return [] if a == b else [prefix or "$"]


def _record_payload(record: Mapping[str, Any]) -> Dict[str, Any]:
    """Identity fields sealed by ``record_sha256``: who the lock is
    (lock_id, engine signature), which spec, and which input files.

    ``index_history_sha256`` is included only when the record carries an
    ``index_history`` file entry (``factor_loop lock --index-history``), so
    legacy locks without one keep their exact sealed payload and hash.
    """
    payload: Dict[str, Any] = {
        "lock_id": record.get("lock_id") or record.get("lock_version"),
        "engine_signature": record.get("engine_signature"),
        "spec_sha256": record.get("spec_sha256"),
        "snapshot_sha256": (record.get("snapshot") or {}).get("sha256")
        if isinstance(record.get("snapshot"), Mapping) else None,
        "panel_sha256": (record.get("panel") or {}).get("sha256")
        if isinstance(record.get("panel"), Mapping) else None,
        "extra_feature_sha256s": [
            (f or {}).get("sha256") if isinstance(f, Mapping) else None
            for f in record.get("extra_features") or []],
    }
    ih = record.get("index_history")
    if isinstance(ih, Mapping) and ih.get("sha256"):
        payload["index_history_sha256"] = ih.get("sha256")
    return payload


def _record_sha256(record: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(_record_payload(record)).encode("utf-8")).hexdigest()


def seal_record(record: Mapping[str, Any]) -> Dict[str, Any]:
    """Return a copy of a lock record with ``record_sha256`` (re)computed
    over its identity fields. This detects accidental or casual edits;
    it is not a signature — anyone can recompute it."""
    out = dict(record)
    out["record_sha256"] = _record_sha256(out)
    return out


def seal_lock(lock_path: Path) -> Dict[str, Any]:
    """Recompute and store ``record_sha256`` in the lock file at
    ``lock_path``; returns the updated record. ``factor_loop lock``
    calls this after adding ``lock_id``/``engine_signature``."""
    lock_path = Path(lock_path)
    record = json.loads(lock_path.read_text(encoding="utf-8"))
    if not isinstance(record, Mapping):
        raise ValueError(f"lock file {lock_path} must hold one JSON object")
    sealed = seal_record(record)
    lock_path.write_text(json.dumps(sealed, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return sealed


def write_lock(spec_raw: Mapping[str, Any], version: str, out: Path,
               snapshot: Path, panel_path: Path,
               extra_paths: Sequence[Path] = ()) -> Tuple[Path, Dict[str, Any]]:
    spec = parse_spec(spec_raw)
    result = run_check(spec_raw, Path(snapshot), Path(panel_path), list(extra_paths or ()))
    commit, dirty = _git_commit()
    checker_block = _lock_numbers(result)
    indices_metrics = _indices_metrics(result)
    record = {
        "lock_version": version,
        "created_utc": datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
        "spec": spec.to_dict(),
        "spec_sha256": spec_sha256(spec),
        "snapshot": _file_record(Path(snapshot).resolve()),
        "panel": _file_record(Path(panel_path).resolve()),
        "extra_features": [_file_record(Path(p).resolve()) for p in extra_paths or ()],
        "git_commit": commit,
        "git_dirty": dirty,
        "checker": checker_block,
        "indices": indices_metrics,
        "numbers_sha256": _numbers_sha256(
            _numbers_payload(checker_block, indices_metrics)),
    }
    # Sealed here over lock_version-as-lock_id with no engine_signature
    # yet; `factor_loop lock` adds lock_id/engine_signature and re-seals
    # (seal_lock), and `verify` checks this hash on every record.
    record["record_sha256"] = _record_sha256(record)
    out_path = Path(out)
    if out_path.suffix == ".json":
        target = out_path
    else:
        safe = str(version).replace("/", "_").replace("\\", "_").replace("..", "_")
        target = out_path / f"{safe}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return target, record


def verify_lock(lock_path: Path, recompute: bool = False) -> Dict[str, Any]:
    """Check lock hashes; with ``recompute``, also re-run the day-loop and
    fail if the recomputed checker/index numbers differ from those recorded
    (even when a hand edit also updated ``numbers_sha256``)."""
    record = json.loads(Path(lock_path).read_text(encoding="utf-8"))
    checks: List[Dict[str, Any]] = []

    def _check_file(item: str, frec: Any) -> None:
        if not isinstance(frec, Mapping) or "path" not in frec:
            checks.append({"item": item, "path": None, "pass": False,
                           "note": "lock record lacks a file entry"})
            return
        path = Path(str(frec["path"]))
        if not path.exists():
            checks.append({"item": item, "path": str(path), "pass": False,
                           "expected_sha256": frec.get("sha256"), "actual_sha256": None,
                           "note": "file missing"})
            return
        actual = sha256_file(path)
        size = path.stat().st_size
        checks.append({"item": item, "path": str(path),
                       "expected_sha256": frec.get("sha256"), "actual_sha256": actual,
                       "expected_size_bytes": frec.get("size_bytes"),
                       "actual_size_bytes": size,
                       "pass": bool(actual == frec.get("sha256")
                                    and size == frec.get("size_bytes"))})

    _check_file("snapshot", record.get("snapshot"))
    _check_file("panel", record.get("panel"))
    for i, frec in enumerate(record.get("extra_features") or []):
        _check_file(f"extra_feature[{i}]", frec)
    if record.get("index_history") is not None:
        _check_file("index_history", record.get("index_history"))
    stored_spec = record.get("spec") or {}
    try:
        reparsed = parse_spec(stored_spec)
        actual_hash = spec_sha256(reparsed)
        spec_ok = bool(actual_hash == record.get("spec_sha256"))
        # The stored spec must also be byte-identical after canonicalisation,
        # so a hand-edited lock cannot pass with a matching hash alone.
        canon_ok = canonical_json(reparsed.to_dict()) == canonical_json(stored_spec)
        checks.append({"item": "spec", "path": None,
                       "expected_sha256": record.get("spec_sha256"),
                       "actual_sha256": actual_hash,
                       "pass": bool(spec_ok and canon_ok)})
    except Exception as exc:  # noqa: BLE001 - verify reports, never raises
        checks.append({"item": "spec", "path": None, "pass": False, "note": str(exc)})

    stored_checker = record.get("checker")
    stored_indices = record.get("indices")
    if stored_checker is None or stored_indices is None or not record.get("numbers_sha256"):
        checks.append({"item": "numbers", "path": None, "pass": False,
                       "note": "lock lacks checker/indices numbers or numbers_sha256"})
    else:
        actual_numbers = _numbers_sha256(
            _numbers_payload(stored_checker, stored_indices))
        checks.append({"item": "numbers", "path": None,
                       "expected_sha256": record.get("numbers_sha256"),
                       "actual_sha256": actual_numbers,
                       "pass": bool(actual_numbers == record.get("numbers_sha256"))})

    # Identity: the record's lock_id must equal the file's stem (a record
    # copied/renamed under another name is refused), and record_sha256
    # must seal lock_id/engine_signature/spec_sha256/file hashes.
    lock_id_val = record.get("lock_id") or record.get("lock_version")
    stem_ok = bool(lock_id_val) and str(lock_id_val) == Path(lock_path).stem
    checks.append({"item": "lock_id_stem", "path": None,
                   "expected": Path(lock_path).stem,
                   "actual": str(lock_id_val) if lock_id_val else None,
                   "pass": bool(stem_ok),
                   "note": None if stem_ok else
                   "lock_id in the record does not equal the lock file stem"})
    if not record.get("record_sha256"):
        checks.append({"item": "record_sha256", "path": None, "pass": False,
                       "note": "lock lacks record_sha256; seal or re-lock it"})
    else:
        actual_record = _record_sha256(record)
        checks.append({"item": "record_sha256", "path": None,
                       "expected_sha256": record.get("record_sha256"),
                       "actual_sha256": actual_record,
                       "pass": bool(actual_record == record.get("record_sha256"))})

    if recompute:
        try:
            snap_path = Path(str((record.get("snapshot") or {})["path"]))
            panel_path_r = Path(str((record.get("panel") or {})["path"]))
            extras_r = [Path(str(f["path"]))
                        for f in record.get("extra_features") or []]
            result2 = run_check(record.get("spec") or {}, snap_path, panel_path_r, extras_r)
            payload2 = _numbers_payload(_lock_numbers(result2), _indices_metrics(result2))
            stored_payload = _numbers_payload(stored_checker, stored_indices)
            diffs = _diff_paths(stored_payload, payload2)
            checks.append({"item": "recomputed_numbers", "path": None,
                           "expected_numbers_sha256": record.get("numbers_sha256"),
                           "recomputed_numbers_sha256": _numbers_sha256(payload2),
                           "differing_paths": diffs[:10],
                           "pass": bool(not diffs)})
        except Exception as exc:  # noqa: BLE001 - verify reports, never raises
            checks.append({"item": "recomputed_numbers", "path": None,
                           "pass": False, "note": str(exc)})
    overall = "PASS" if checks and all(c["pass"] for c in checks) else "FAIL"
    return {"overall": overall, "lock": str(lock_path), "checks": checks}


# --------------------------------------------------------------------------- #
# Live-window guard (T-295): recompute only after the one logged engine look
# --------------------------------------------------------------------------- #
def _count_live_looks(lock_id: str, live_looks: Path) -> int:
    """Number of live-look entries logged for ``lock_id`` (0 if file absent).

    Fail closed: a malformed line (not a JSON object with a string
    ``lock_id``) raises ValueError instead of being skipped, and lock ids
    are compared exactly (no stripping, no coercion). Blind looks (entries
    carrying ``blind_period``) never count: the pools are separate."""
    p = Path(live_looks)
    if not p.exists():
        return 0
    n = 0
    try:
        text = p.read_bytes().decode("utf-8")  # strict: an invalid byte is a malformed file
    except UnicodeDecodeError as exc:
        raise ValueError(f"malformed live-looks file {p}: not valid UTF-8 ({exc})") from exc
    for i, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            raise ValueError(f"malformed line {i} in live-looks file {p}: blank line")
        try:
            entry = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"malformed line {i} in live-looks file {p}: {exc}") from exc
        if not isinstance(entry, Mapping) or not isinstance(entry.get("lock_id"), str):
            raise ValueError(
                f"malformed line {i} in live-looks file {p}: "
                "expected a JSON object with a string lock_id")
        if entry.get("blind_period"):
            continue
        if entry["lock_id"] == lock_id:
            n += 1
    return n


def _loaded_file_sha256(cli_path: Path, frec: Any, what: str) -> str:
    """SHA-256 of the file actually passed on the command line. When it is
    the locked path itself, ``verify`` already hashed it, so reuse that;
    a substituted copy at another path is hashed here and compared."""
    cli_path = Path(cli_path)
    if not cli_path.is_file():
        raise ValueError(f"--window live: {what} file passed on the command line "
                         f"does not exist or is not a file: {cli_path}")
    locked_path = frec.get("path") if isinstance(frec, Mapping) else None
    if locked_path and cli_path.resolve() == Path(str(locked_path)).resolve():
        return str(frec.get("sha256"))
    return sha256_file(cli_path)


def check_live_lock(spec_raw: Mapping[str, Any], lock_path: Path,
                    live_looks_path: Path = DEFAULT_LIVE_LOOKS,
                    snapshot_path: Optional[Path] = None,
                    panel_path: Optional[Path] = None,
                    extra_paths: Optional[Sequence[Path]] = None,
                    index_history_path: Optional[Path] = None) -> Dict[str, Any]:
    """Refuse (ValueError) unless the lock verifies, carries an
    ``engine_signature`` sealed by a matching ``record_sha256``, matches
    ``spec_raw``, the files actually loaded (``snapshot_path``,
    ``panel_path``, ``extra_paths`` — when given) hash to the locked
    hashes with exactly the locked extra-feature set, and exactly one
    engine look is already logged for its ``lock_id``.

    Index-history binding (``--index-history``, default off): when the lock
    record carries an ``index_history`` file entry,
    ``index_history_path`` must be given and its sha256 must equal the
    locked sha256 (a same-hash copy at another path passes; a missing,
    different, or absent file refuses). A lock made without the override
    refuses a run that passes one. Returns the lock record. This tool
    never writes a look; it only recomputes after one."""
    lock_path = Path(lock_path)
    if not lock_path.exists():
        raise ValueError(f"--window live needs a readable --lock-file: {lock_path} does not exist")
    try:
        record = json.loads(lock_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"lock file {lock_path} is not valid JSON: {exc}") from exc
    if not isinstance(record, Mapping):
        raise ValueError(f"lock file {lock_path} must hold one JSON object")
    outcome = verify_lock(lock_path)
    if outcome["overall"] != "PASS":
        failing = [str(c.get("item")) for c in outcome["checks"] if not c.get("pass")]
        raise ValueError(
            f"lock record {lock_path} does not verify (failing: {failing}); "
            "the locked spec or an input file changed since locking")
    sig = record.get("engine_signature")
    if not sig or not str(sig).strip():
        raise ValueError(
            f"lock record {lock_path} has no engine_signature; "
            "re-lock with the engine lock command before any live recomputation")
    if not record.get("record_sha256"):
        raise ValueError(
            f"lock record {lock_path} has no record_sha256; "
            "seal it (`strategy_check seal`) or re-lock before any live recomputation")
    if _record_sha256(record) != record.get("record_sha256"):
        raise ValueError(
            f"lock record {lock_path} record_sha256 does not match its identity "
            "fields (lock_id/engine_signature/spec_sha256/input hashes were edited); "
            "seal or re-lock it before any live recomputation")
    lock_id = record.get("lock_id") or record.get("lock_version")
    if not lock_id or not str(lock_id).strip():
        raise ValueError(f"lock record {lock_path} has no lock_id; cannot check the logged engine look")
    lock_id = str(lock_id)
    cli_spec = parse_spec(spec_raw)
    try:
        stored_spec = parse_spec(record.get("spec") or {})
    except ValueError as exc:
        raise ValueError(f"lock record {lock_path} spec does not parse: {exc}") from exc
    if spec_sha256(cli_spec) != spec_sha256(stored_spec):
        raise ValueError(
            f"spec does not match lock record {lock_path} "
            f"(spec_sha256 {spec_sha256(cli_spec)} vs lock {record.get('spec_sha256')}); "
            "--window live recomputes the locked spec only")
    # Bind the files actually loaded to the lock: not only the paths
    # recorded in the lock must still hash correctly (verify above), the
    # --snapshot/--panel/--extra-feature files handed to this run must be
    # those files, and the extra-feature set must match exactly.
    if snapshot_path is not None:
        actual = _loaded_file_sha256(Path(snapshot_path), record.get("snapshot"), "snapshot")
        want = (record.get("snapshot") or {}).get("sha256") \
            if isinstance(record.get("snapshot"), Mapping) else None
        if actual != want:
            raise ValueError(
                f"snapshot file passed on the command line ({snapshot_path}, sha256 {actual}) "
                f"does not match the lock record ({want}); refusing substituted input")
    if panel_path is not None:
        actual = _loaded_file_sha256(Path(panel_path), record.get("panel"), "panel")
        want = (record.get("panel") or {}).get("sha256") \
            if isinstance(record.get("panel"), Mapping) else None
        if actual != want:
            raise ValueError(
                f"panel file passed on the command line ({panel_path}, sha256 {actual}) "
                f"does not match the lock record ({want}); refusing substituted input")
    if extra_paths is not None:
        locked_extras = list(record.get("extra_features") or [])
        if len(extra_paths) != len(locked_extras):
            raise ValueError(
                f"extra-feature files passed on the command line ({len(extra_paths)}) do not "
                f"match the lock record set ({len(locked_extras)}); refusing substituted input")
        actual_hashes = sorted(
            _loaded_file_sha256(Path(p), locked_extras[i], f"extra-feature[{i}]")
            if i < len(locked_extras) else sha256_file(Path(p))
            for i, p in enumerate(extra_paths))
        want_hashes = sorted(
            str((f or {}).get("sha256")) if isinstance(f, Mapping) else ""
            for f in locked_extras)
        if actual_hashes != want_hashes:
            raise ValueError(
                "extra-feature files passed on the command line do not match the lock "
                f"record set (sha256 {actual_hashes} vs locked {want_hashes}); "
                "refusing substituted input")
    # Bind the index-history file (when the lock was made with the
    # override) the same way: the file handed to this run must hash to
    # the locked sha256; a lock made without the override refuses one.
    locked_ih = record.get("index_history")
    locked_ih_sha = locked_ih.get("sha256") if isinstance(locked_ih, Mapping) else None
    if locked_ih_sha:
        if index_history_path is None:
            raise ValueError(
                f"lock record {lock_path} was made with --index-history (sha256 {locked_ih_sha}); "
                "pass --index-history <parquet> for the live recomputation")
        actual = _loaded_file_sha256(Path(index_history_path), locked_ih, "index-history")
        if actual != locked_ih_sha:
            raise ValueError(
                f"index-history file passed on the command line ({index_history_path}, sha256 {actual}) "
                f"does not match the lock record ({locked_ih_sha}); refusing substituted input")
    elif index_history_path is not None:
        raise ValueError(
            f"lock record {lock_path} was made without --index-history; refusing "
            f"--index-history {index_history_path}")
    n_looks = _count_live_looks(lock_id, Path(live_looks_path))
    if n_looks != 1:
        raise ValueError(
            f"--window live requires exactly one logged engine look for lock {lock_id!r} "
            f"in {live_looks_path}; found {n_looks}. This tool never authorises a look: "
            "the engine's blind run must have happened first")
    return dict(record)


def check_blind_lock(spec_raw: Mapping[str, Any], lock_path: Path,
                     live_looks_path: Path = DEFAULT_LIVE_LOOKS,
                     *, window: Tuple[str, str],
                     today: Any = None,
                     snapshot_path: Optional[Path] = None,
                     panel_path: Optional[Path] = None,
                     extra_paths: Optional[Sequence[Path]] = None,
                     index_history_path: Optional[Path] = None) -> Dict[str, Any]:
    """Refuse (ValueError) unless a blind-period window may recompute.

    Mirrors :func:`check_live_lock` for blind periods (rule 7): the window
    must overlap a blind period; the 2027 look waits until that period has
    ended; the lock verifies, carries an ``engine_signature`` equal to the
    CLI spec's :func:`locked_signature` sealed by ``record_sha256``,
    matches ``spec_raw``, binds any loaded files actually passed, and
    ``live_looks_path`` holds exactly one logged engine look for its
    ``lock_id`` in each overlapped blind period. This tool never writes a
    look; it only recomputes after one. Returns the lock record."""
    lo, hi = str(window[0])[:10], str(window[1])[:10]
    overlaps = _blind_overlaps(lo, hi)
    if not overlaps:
        raise ValueError(
            f"window {lo}..{hi} does not overlap a blind period; "
            "use a research window (run_check_windowed) for non-blind windows")
    if lo <= LIVE_YEAR[1] and hi >= LIVE_YEAR[0]:
        raise ValueError(
            f"refusing blind recomputation for window {lo}..{hi}: it overlaps "
            f"blind period {_blind_period_label(overlaps[0])} and the 2026 live "
            f"year {LIVE_YEAR[0]}..{LIVE_YEAR[1]}; a blind look covers blind "
            "periods only — run windows touching 2026 through the live guard")
    today_str = str(today)[:10] if today is not None else datetime.date.today().isoformat()
    datetime.date.fromisoformat(today_str)
    for blo, bhi in overlaps:
        if blo >= "2027-01-01" and today_str <= bhi:
            raise ValueError(
                f"refusing blind recomputation for window {lo}..{hi}: it overlaps "
                f"blind period {_blind_period_label((blo, bhi))} and today "
                f"({today_str}) is on or before {bhi}; the blind look waits "
                "until the period has ended")
    lock_path = Path(lock_path)
    if not lock_path.exists():
        raise ValueError(f"blind recomputation needs a readable lock file: {lock_path} does not exist")
    try:
        record = json.loads(lock_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"lock file {lock_path} is not valid JSON: {exc}") from exc
    if not isinstance(record, Mapping):
        raise ValueError(f"lock file {lock_path} must hold one JSON object")
    outcome = verify_lock(lock_path)
    if outcome["overall"] != "PASS":
        failing = [str(c.get("item")) for c in outcome["checks"] if not c.get("pass")]
        raise ValueError(
            f"lock record {lock_path} does not verify (failing: {failing}); "
            "the locked spec or an input file changed since locking")
    sig = record.get("engine_signature")
    if not sig or not str(sig).strip():
        raise ValueError(
            f"lock record {lock_path} has no engine_signature; "
            "re-lock with the engine lock command before any blind recomputation")
    if not record.get("record_sha256"):
        raise ValueError(
            f"lock record {lock_path} has no record_sha256; "
            "seal it (`strategy_check seal`) or re-lock before any blind recomputation")
    if _record_sha256(record) != record.get("record_sha256"):
        raise ValueError(
            f"lock record {lock_path} record_sha256 does not match its identity "
            "fields (lock_id/engine_signature/spec_sha256/input hashes were edited); "
            "seal or re-lock it before any blind recomputation")
    lock_id = record.get("lock_id") or record.get("lock_version")
    if not lock_id or not str(lock_id).strip():
        raise ValueError(f"lock record {lock_path} has no lock_id; cannot check the logged blind look")
    lock_id = str(lock_id)
    cli_spec = parse_spec(spec_raw)
    try:
        stored_spec = parse_spec(record.get("spec") or {})
    except ValueError as exc:
        raise ValueError(f"lock record {lock_path} spec does not parse: {exc}") from exc
    if spec_sha256(cli_spec) != spec_sha256(stored_spec):
        raise ValueError(
            f"spec does not match lock record {lock_path} "
            f"(spec_sha256 {spec_sha256(cli_spec)} vs lock {record.get('spec_sha256')}); "
            "blind recomputation runs the locked spec only")
    if locked_signature(cli_spec) != str(sig):
        raise ValueError(
            f"spec signature differs from lock record {lock_path} engine_signature "
            f"({locked_signature(cli_spec)} vs {sig}); blind recomputation runs "
            "the locked spec only")
    if snapshot_path is not None:
        actual = _loaded_file_sha256(Path(snapshot_path), record.get("snapshot"), "snapshot")
        want = (record.get("snapshot") or {}).get("sha256") \
            if isinstance(record.get("snapshot"), Mapping) else None
        if actual != want:
            raise ValueError(
                f"snapshot file passed on the command line ({snapshot_path}, sha256 {actual}) "
                f"does not match the lock record ({want}); refusing substituted input")
    if panel_path is not None:
        actual = _loaded_file_sha256(Path(panel_path), record.get("panel"), "panel")
        want = (record.get("panel") or {}).get("sha256") \
            if isinstance(record.get("panel"), Mapping) else None
        if actual != want:
            raise ValueError(
                f"panel file passed on the command line ({panel_path}, sha256 {actual}) "
                f"does not match the lock record ({want}); refusing substituted input")
    if extra_paths is not None:
        locked_extras = list(record.get("extra_features") or [])
        if len(extra_paths) != len(locked_extras):
            raise ValueError(
                f"extra-feature files passed on the command line ({len(extra_paths)}) do not "
                f"match the lock record set ({len(locked_extras)}); refusing substituted input")
        actual_hashes = sorted(
            _loaded_file_sha256(Path(p), locked_extras[i], f"extra-feature[{i}]")
            if i < len(locked_extras) else sha256_file(Path(p))
            for i, p in enumerate(extra_paths))
        want_hashes = sorted(
            str((f or {}).get("sha256")) if isinstance(f, Mapping) else ""
            for f in locked_extras)
        if actual_hashes != want_hashes:
            raise ValueError(
                "extra-feature files passed on the command line do not match the lock "
                f"record set (sha256 {actual_hashes} vs locked {want_hashes}); "
                "refusing substituted input")
    locked_ih = record.get("index_history")
    locked_ih_sha = locked_ih.get("sha256") if isinstance(locked_ih, Mapping) else None
    if locked_ih_sha:
        if index_history_path is None:
            raise ValueError(
                f"lock record {lock_path} was made with --index-history (sha256 {locked_ih_sha}); "
                "pass --index-history <parquet> for the blind recomputation")
        actual = _loaded_file_sha256(Path(index_history_path), locked_ih, "index-history")
        if actual != locked_ih_sha:
            raise ValueError(
                f"index-history file passed on the command line ({index_history_path}, sha256 {actual}) "
                f"does not match the lock record ({locked_ih_sha}); refusing substituted input")
    elif index_history_path is not None:
        raise ValueError(
            f"lock record {lock_path} was made without --index-history; refusing "
            f"--index-history {index_history_path}")
    for period in overlaps:
        label = _blind_period_label(period)
        n_looks = _count_blind_looks(lock_id, label, Path(live_looks_path))
        if n_looks != 1:
            raise ValueError(
                f"blind recomputation requires exactly one logged engine look for lock "
                f"{lock_id!r} in blind period {label} in {live_looks_path}; found "
                f"{n_looks}. This tool never authorises a look: the engine's blind "
                "run must have happened first")
    return dict(record)


def run_blind_check(spec_raw: Mapping[str, Any], snapshot: Path, panel_path: Path,
                    extra_paths: Sequence[Path] = (), *,
                    window: Tuple[str, str],
                    lock_path: Path,
                    live_looks_path: Path = DEFAULT_LIVE_LOOKS,
                    index_history_path: Optional[Path] = None,
                    first_signal: str = "pre_window",
                    today: Any = None) -> Dict[str, Any]:
    """The guarded blind path — the only caller allowed to set
    ``blind_authorized``: check the blind lock for ``window``, then
    recompute the blind window. Requires an explicit window end."""
    if not window[1]:
        raise ValueError("blind recomputation needs an explicit window end")
    check_blind_lock(spec_raw, Path(lock_path), Path(live_looks_path),
                     window=(str(window[0])[:10], str(window[1])[:10]), today=today,
                     snapshot_path=Path(snapshot), panel_path=Path(panel_path),
                     extra_paths=[Path(p) for p in extra_paths or ()],
                     index_history_path=Path(index_history_path) if index_history_path else None)
    # Blind authorisation never sets live_authorized: check_blind_lock has
    # already refused any window overlapping the 2026 live year.
    return run_check_windowed(
        spec_raw, Path(snapshot), Path(panel_path), list(extra_paths or ()),
        window=(str(window[0])[:10], str(window[1])[:10]), window_label="custom",
        first_signal=first_signal, blind_authorized=True)


def _validate_window_dates(start: str, end: str) -> Tuple[str, str]:
    try:
        lo = _d(start).isoformat()
        hi = _d(end).isoformat()
    except (ValueError, TypeError) as exc:
        raise ValueError(f"window dates must be YYYY-MM-DD (got start={start!r}, end={end!r}): {exc}") from exc
    if lo > hi:
        raise ValueError(f"window start {lo} is after window end {hi}")
    return lo, hi


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _load_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _summary_line(result: Mapping[str, Any]) -> str:
    strat = result.get("strategy") or {}
    win = result.get("window") or {}
    label = str(win.get("label") or "prove")
    prove = (((strat.get("windows") or {}).get(label) or {}).get("after_tax") or {})
    v3 = strat.get("v3") or {}
    parts = [
        f"{label} CAGR={prove.get('cagr')}",
        f"Sharpe={prove.get('sharpe_ann')}",
        f"maxDD={prove.get('max_dd')}",
        f"costs=Rs {strat.get('costs_inr')}",
        f"tax=Rs {strat.get('taxes_inr')}",
        f"trades={strat.get('trades')}",
        f"cash_days={strat.get('days_in_cash')}",
        f"n_beaten={(result.get('verdict') or {}).get('n_beaten')}",
    ]
    if v3.get("orders") is not None and (v3.get("participation") is not None):
        parts.append(f"orders={v3.get('orders')}")
        parts.append(f"dropped_buys={v3.get('dropped_buy_orders')}")
    return " ".join(parts)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m reality_engine.research.strategy_check",
        description="Independent recomputation and lock record for a locked strategy spec.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="recompute a spec from snapshot+panel")
    p_check.add_argument("spec")
    p_check.add_argument("--snapshot", required=True)
    p_check.add_argument("--panel", required=True)
    p_check.add_argument("--extra-feature", action="append", default=[],
                         help="extra feature parquet (repeatable)")
    p_check.add_argument("--expect", default=None,
                         help="EXPECT.json to compare against (tolerances in docs)")
    p_check.add_argument("--out", default=None, help="write full JSON result here")
    p_check.add_argument("--window", choices=("live",), default=None,
                         help="recompute the 2026 live window (guarded; needs --lock-file)")
    p_check.add_argument("--window-start", default=None,
                         help="research window start YYYY-MM-DD (with --window-end; must end before 2026-01-01)")
    p_check.add_argument("--window-end", default=None,
                         help="research window end YYYY-MM-DD (with --window-start; must end before 2026-01-01)")
    p_check.add_argument("--first-signal", choices=FIRST_SIGNAL_MODES, default="pre_window",
                         help="windowed first-signal rule: pre_window = engine rule (last "
                              "pre-window signal trades at the first window session; default); "
                              "in_window = analysis only, refused for --window live")
    p_check.add_argument("--lock-file", default=None,
                         help="verified lock record required by --window live")
    p_check.add_argument("--live-looks", default=str(DEFAULT_LIVE_LOOKS),
                         help="live-look log checked by --window live (default: %(default)s)")
    p_check.add_argument("--index-history", default=None,
                         help="index-history parquet bound to the lock (only with --window live; "
                              "must hash to the lock's index_history sha256)")

    p_lock = sub.add_parser("lock", help="write a lock record (hashes + checker numbers)")
    p_lock.add_argument("spec")
    p_lock.add_argument("--version", required=True)
    p_lock.add_argument("--out", required=True,
                        help="lock directory (or a .json file path)")
    p_lock.add_argument("--snapshot", required=True)
    p_lock.add_argument("--panel", required=True)
    p_lock.add_argument("--extra-feature", action="append", default=[])

    p_verify = sub.add_parser("verify", help="recompute lock file and numbers hashes")
    p_verify.add_argument("lockfile")
    p_verify.add_argument("--recompute", action="store_true",
                          help="also re-run the check and compare every recorded number")

    p_seal = sub.add_parser("seal", help="recompute and store record_sha256 in a lock record")
    p_seal.add_argument("lockfile")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "check":
            spec_raw = _load_json(Path(args.spec))
            extras = list(args.extra_feature or ())
            if args.index_history and args.window != "live" and not (
                    args.lock_file and args.window_start and args.window_end):
                raise ValueError(
                    "--index-history binds the index-history parquet to the lock and is "
                    "honoured only with --window live or a guarded blind window "
                    "(--window-start/--window-end --lock-file); a non-live check "
                    "reads snapshot indices")
            if args.window == "live":
                if args.window_start or args.window_end:
                    raise ValueError("--window live cannot be combined with --window-start/--window-end")
                if args.first_signal == "in_window":
                    raise ValueError(
                        "--first-signal in_window is analysis-only and is refused for "
                        "--window live: the live recomputation must use the engine "
                        "(pre_window) first-signal rule")
                if not args.lock_file:
                    raise ValueError(
                        "--window live requires --lock-file LOCK.json (a verified lock "
                        "record with an engine_signature and exactly one logged engine look)")
                result = run_live_check(
                    spec_raw, Path(args.snapshot), Path(args.panel), extras,
                    lock_path=Path(args.lock_file),
                    live_looks_path=Path(args.live_looks),
                    index_history_path=Path(args.index_history) if args.index_history else None)
            elif args.window_start or args.window_end:
                if not (args.window_start and args.window_end):
                    raise ValueError("--window-start and --window-end must be given together")
                lo, hi = _validate_window_dates(str(args.window_start), str(args.window_end))
                if args.lock_file:
                    # Guarded blind recomputation (rule 7): the lock must
                    # verify, match the spec signature, and the engine's one
                    # blind look in the overlapped period must already be
                    # logged — see check_blind_lock/run_blind_check.
                    if args.first_signal == "in_window":
                        raise ValueError(
                            "--first-signal in_window is analysis-only and is refused for "
                            "blind recomputation: it must use the engine (pre_window) "
                            "first-signal rule")
                    result = run_blind_check(
                        spec_raw, Path(args.snapshot), Path(args.panel), extras,
                        window=(lo, hi), lock_path=Path(args.lock_file),
                        live_looks_path=Path(args.live_looks),
                        index_history_path=Path(args.index_history) if args.index_history else None)
                else:
                    if hi >= LIVE_START:
                        raise ValueError(
                            f"refusing research window {lo}..{hi}: it touches 2026; "
                            f"use --window live --lock-file LOCK.json after the logged engine look "
                            f"(research windows must end before {LIVE_START})")
                    result = run_check_windowed(
                        spec_raw, Path(args.snapshot), Path(args.panel), extras,
                        window=(lo, hi), window_label="custom",
                        first_signal=args.first_signal)
            else:
                result = run_check(spec_raw, Path(args.snapshot), Path(args.panel), extras)
            result["inputs"] = {
                "spec": str(Path(args.spec)),
                "snapshot": str(Path(args.snapshot)),
                "panel": str(Path(args.panel)),
                "extra_features": [str(p) for p in args.extra_feature or ()],
            }
            if args.window == "live" or (args.lock_file and (args.window_start or args.window_end)):
                result["inputs"]["lock_file"] = str(Path(args.lock_file))
                result["inputs"]["live_looks"] = str(Path(args.live_looks))
                if args.index_history:
                    result["inputs"]["index_history"] = str(Path(args.index_history))
            if args.window == "live" or args.window_start or args.window_end:
                result["inputs"]["first_signal"] = args.first_signal
            expect_result = None
            if args.expect:
                expect_result = compare_expect(result, _load_json(Path(args.expect)))
                result["expect_comparison"] = expect_result
            if args.out:
                Path(args.out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.out).write_text(
                    json.dumps(result, indent=1) + "\n", encoding="utf-8")
                print(_summary_line(result))
                if expect_result:
                    print(f"EXPECT: {expect_result['overall']}")
            else:
                print(json.dumps(result, indent=1))
                if expect_result:
                    print(f"EXPECT: {expect_result['overall']}", file=sys.stderr)
            if expect_result and expect_result["overall"] != "PASS":
                return 1
            return 0
        if args.cmd == "lock":
            target, record = write_lock(
                _load_json(Path(args.spec)), args.version, Path(args.out),
                Path(args.snapshot), Path(args.panel), list(args.extra_feature or ()))
            print(f"lock written: {target}")
            print(f"spec_sha256: {record['spec_sha256']}")
            print(f"version: {record['lock_version']}  git: {record.get('git_commit')}")
            return 0
        if args.cmd == "verify":
            outcome = verify_lock(Path(args.lockfile), recompute=bool(args.recompute))
            print(json.dumps(outcome, indent=1))
            print(f"VERIFY: {outcome['overall']}", file=sys.stderr)
            return 0 if outcome["overall"] == "PASS" else 1
        if args.cmd == "seal":
            sealed = seal_lock(Path(args.lockfile))
            print(f"record_sha256: {sealed['record_sha256']}")
            return 0
    except (ValueError, FileNotFoundError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
