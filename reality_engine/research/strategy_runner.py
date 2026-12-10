"""T-258: continuous FRAMEWORK strategy runner and cumulative trial ledger.

Runs every registered FRAMEWORK book (``forward_backtest.V1/V2/V3_BOOKS`` plus
the pre-registered ``T258_BOOKS``) through the existing Stage-3 executor
(``forward_backtest.run_stage3_comparison`` -> ``run_portfolio_book`` ->
``trading_limits``) over Prove (2021-2025) and Live (2026), and appends every
result to one cumulative ledger so no trial is ever forgotten (FRAMEWORK s5:
"Every test ever run is logged in one ledger (passes and failures)").

Nothing here re-implements execution, sizing, cost, tax, kill or benchmark
logic: those stay in ``forward_backtest.run_portfolio_book`` and
``processing/trading_limits.py``. This module only resolves inputs, decides
whether a run is needed (fingerprint), and keeps the ledger honest:

* ``runs.jsonl``   one line per executed run (append only).
* ``trials.csv``   every (fingerprint, phase, book) result ever produced, the
                   latest result kept per key; global BH q-values and deflated
                   Sharpe are recomputed over the whole ledger each run with
                   ``m_total_cumulative`` = every distinct strategy ever tested.
* ``scoreboard.csv`` / ``scoreboard.md``  latest result per strategy, ranked.

Usage::

    python -m reality_engine.research.strategy_runner --if-stale
    python -m reality_engine.research.strategy_runner --check-only
    python -m reality_engine.research.strategy_runner --books t258 --workers 6
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import hashlib
import json
import math
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from reality_engine.harness.stats import bh_fdr
from reality_engine.processing import trading_limits as tl
from reality_engine.research import forward_backtest as fb
from reality_engine.research.forward_backtest import BookSpec

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_GLOB = "truth_*.duckdb"
DEFAULT_SNAPSHOT_DIRS: Tuple[Path, ...] = (
    Path("D:/RealityEngine/rebuild_2026-12"),
    REPO_ROOT / "reality_engine" / "data" / "snapshots",
    Path("C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots"),
)
DEFAULT_PANEL = Path("D:/RealityEngine/rebuild_2026-12/panel_2026-12-10/forward_panel.parquet")
DEFAULT_REG30 = Path("D:/RealityEngine/rebuild_2026-12/panel_2026-12-10/bse_reg30_vetoes.parquet")
DEFAULT_LEDGER_DIR = Path("D:/RealityEngine/backtest_ledger")
PHASES: Tuple[str, ...] = ("prove", "live")
CLI_DEFAULT_WORKERS = 6

# Same load windows as ``forward_backtest.run_cli`` Stage 3.
MARKET_START = "2020-11-01"
INDEX_START = "2019-01-01"
DATA_END = "2026-12-04"

RUNS_FILE = "runs.jsonl"
TRIALS_FILE = "trials.csv"
SCOREBOARD_CSV = "scoreboard.csv"
SCOREBOARD_MD = "scoreboard.md"

# --------------------------------------------------------------------------- #
# Pre-registered T-258 books (fixed before any 2026 result is seen)
# --------------------------------------------------------------------------- #
HAS_BREADTH = "breadth_gate" in BookSpec.__dataclass_fields__
_BREADTH_KW: Dict[str, Any] = (
    {"breadth_gate": True, "breadth_low_thresh": 0.45, "breadth_low_scale": 0.40}
    if HAS_BREADTH else {}
)
_COMMON_KW: Dict[str, Any] = {
    "apply_v1_veto": True,
    "apply_v2_veto": True,
    "apply_reg30_veto": True,
    "vol_lookback_days": 20,
    "regime_gate": True,
    "regime_bear_scale": 0.50,
}
_CLEAN_KW: Dict[str, Any] = {
    "exclude_financial_ocf": True,
    "exclude_split_gap": True,
    "exclude_exceptional_heavy": True,
}
_BREADTH_NOTE = " + breadth gate (<45% -> 0.40x)" if HAS_BREADTH else " (breadth gate pending merge)"

T258_BOOKS: Tuple[BookSpec, ...] = (
    BookSpec(
        name="t258_breadth_combo_stop",
        score_cols=("tech_52w_high_prox", "tech_dist_sma200", "earnings_yield_recurring", "fwd_ocf_yield_1y"),
        weights=(0.25, 0.25, 0.25, 0.25),
        target_ann_vol=0.065,
        trailing_stop_pct=0.12,
        trailing_stop_atr_mult=3.5,
        description="t258 Tech + Recurring EY + Non-Fin Fwd OCF + Reg30 + V1/V2 + 6.5% vol"
                    " + wide -12%/3.5xATR stop + NIFTY500 SMA200 gate" + _BREADTH_NOTE,
        **_COMMON_KW, **_CLEAN_KW, **_BREADTH_KW,
    ),
    BookSpec(
        name="t258_breadth_tech_ey",
        score_cols=("tech_52w_high_prox", "earnings_yield_recurring", "fwd_ocf_yield_1y"),
        weights=(1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0),
        target_ann_vol=0.065,
        description="t258 52w High Prox + Recurring EY + Non-Fin Fwd OCF + Reg30 + V1/V2 + 6.5% vol"
                    " + NIFTY500 SMA200 gate" + _BREADTH_NOTE,
        **_COMMON_KW, **_CLEAN_KW, **_BREADTH_KW,
    ),
    BookSpec(
        name="t258_breadth_pure_tech",
        score_cols=("tech_52w_high_prox", "tech_dist_sma200"),
        weights=(0.5, 0.5),
        target_ann_vol=0.065,
        description="t258 52w High Prox + SMA200 Dist + Reg30 + V1/V2 + 6.5% vol"
                    " + NIFTY500 SMA200 gate" + _BREADTH_NOTE,
        **_COMMON_KW, **_BREADTH_KW,
    ),
    BookSpec(
        name="t258_low_vol_quality",
        score_cols=("tech_52w_high_prox", "op_margin_pctile", "fwd_ocf_yield_1y", "earnings_yield_recurring"),
        weights=(0.25, 0.25, 0.25, 0.25),
        target_ann_vol=0.060,
        description="t258 52w High Prox + Margin Pctile + Non-Fin Fwd OCF + Recurring EY + Reg30 + V1/V2"
                    " + 6.0% vol + NIFTY500 SMA200 gate" + _BREADTH_NOTE,
        **_COMMON_KW, **_CLEAN_KW, **_BREADTH_KW,
    ),
)

T262_BOOKS: Tuple[BookSpec, ...] = (
    BookSpec(
        name="t262_rs_ocf_flow_core",
        score_cols=("tech_52w_high_prox", "earnings_yield_recurring", "fwd_ocf_yield_1y", "delivery_3m", "insider_net_to_mcap", "vol_12m"),
        weights=(0.20, 0.20, 0.20, 0.15, 0.10, -0.15),
        top_n=22,
        target_ann_vol=0.15,
        inv_vol_power=1.0,
        dd_brake_start=0.036,
        dd_brake_full=0.062,
        dd_brake_min_scale=0.12,
        dd_brake_power=1.8,
        regime_bear_scale=0.80,
        breadth_gate=True,
        breadth_low_thresh=0.40,
        breadth_low_scale=0.80,
        description="t262 RS + Recurring EY + Non-Fin Fwd OCF + Delivery + Insider + LowVol + InvVol + Causal DD Brake",
        **{k: v for k, v in _COMMON_KW.items() if k != "regime_bear_scale"},
        **_CLEAN_KW,
    ),
    BookSpec(
        name="t262_rs_ocf_flow_trail_stop",
        score_cols=("tech_52w_high_prox", "earnings_yield_recurring", "fwd_ocf_yield_1y", "delivery_3m", "insider_net_to_mcap", "vol_12m"),
        weights=(0.20, 0.20, 0.20, 0.15, 0.10, -0.15),
        top_n=22,
        target_ann_vol=0.15,
        inv_vol_power=1.0,
        trailing_stop_pct=0.18,
        trailing_stop_atr_mult=4.5,
        dd_brake_start=0.036,
        dd_brake_full=0.062,
        dd_brake_min_scale=0.12,
        dd_brake_power=1.8,
        regime_bear_scale=0.80,
        breadth_gate=True,
        breadth_low_thresh=0.40,
        breadth_low_scale=0.80,
        description="t262 RS + Recurring EY + Non-Fin Fwd OCF + Delivery + Insider + LowVol + InvVol + Wide -18%/4.5xATR Stop + Causal DD Brake",
        **{k: v for k, v in _COMMON_KW.items() if k != "regime_bear_scale"},
        **_CLEAN_KW,
    ),
    BookSpec(
        name="t262_ey_blend_ocf_flow",
        score_cols=("tech_52w_high_prox", "earnings_yield_recurring", "fwd_ey_1y", "fwd_ocf_yield_1y", "delivery_3m", "insider_net_to_mcap", "vol_12m"),
        weights=(0.20, 0.12, 0.08, 0.20, 0.15, 0.10, -0.15),
        top_n=22,
        target_ann_vol=0.15,
        inv_vol_power=1.0,
        dd_brake_start=0.036,
        dd_brake_full=0.062,
        dd_brake_min_scale=0.12,
        dd_brake_power=1.8,
        regime_bear_scale=0.80,
        breadth_gate=True,
        breadth_low_thresh=0.40,
        breadth_low_scale=0.80,
        description="t262 RS + Recurring/Fwd EY Blend + Non-Fin Fwd OCF + Delivery + Insider + LowVol + InvVol + Causal DD Brake",
        **{k: v for k, v in _COMMON_KW.items() if k != "regime_bear_scale"},
        **_CLEAN_KW,
    ),
    BookSpec(
        name="t262_pead_ocf_flow",
        score_cols=("tech_52w_high_prox", "earnings_yield_recurring", "fwd_ocf_yield_1y", "q_pat_yoy", "delivery_3m", "insider_net_to_mcap", "vol_12m"),
        weights=(0.20, 0.15, 0.20, 0.10, 0.10, 0.10, -0.15),
        top_n=18,
        target_ann_vol=0.14,
        inv_vol_power=1.0,
        dd_brake_start=0.034,
        dd_brake_full=0.060,
        dd_brake_min_scale=0.10,
        dd_brake_power=1.5,
        regime_bear_scale=0.75,
        breadth_gate=True,
        breadth_low_thresh=0.40,
        breadth_low_scale=0.75,
        description="t262 RS + Recurring EY + Non-Fin Fwd OCF + PEAD Q-PAT YoY + Delivery + Insider + LowVol + InvVol + Causal DD Brake",
        **{k: v for k, v in _COMMON_KW.items() if k != "regime_bear_scale"},
        **_CLEAN_KW,
    ),
)

BOOK_SETS: Dict[str, Tuple[BookSpec, ...]] = {
    "v1": fb.V1_BOOKS,
    "v2": fb.V2_BOOKS,
    "v3": fb.V3_BOOKS,
    "t258": T258_BOOKS,
    "t262": T262_BOOKS,
    "all": (*fb.V1_BOOKS, *fb.V2_BOOKS, *fb.V3_BOOKS, *T258_BOOKS, *T262_BOOKS),
}


def books_for(book_set: str) -> Tuple[BookSpec, ...]:
    """Registered books for ``book_set`` (v1, v2, v3, t258, all)."""
    if book_set not in BOOK_SETS:
        raise ValueError(f"unknown book set {book_set!r}; choose from {sorted(BOOK_SETS)}")
    return BOOK_SETS[book_set]


# --------------------------------------------------------------------------- #
# Input resolution and fingerprint
# --------------------------------------------------------------------------- #
def find_latest_snapshot(search_dirs: Optional[Iterable[Path]] = None) -> Path:
    """Newest ``truth_<date>.duckdb`` across ``search_dirs`` (name date, then mtime)."""
    dirs: List[Path] = []
    root = os.environ.get("REALITY_DATA_ROOT")
    if search_dirs is not None:
        dirs = [Path(d) for d in search_dirs]
    else:
        if root:
            dirs.append(Path(root) / "snapshots")
        dirs.extend(DEFAULT_SNAPSHOT_DIRS)
    found: List[Path] = []
    for d in dirs:
        if d.is_dir():
            found.extend(p for p in d.glob(SNAPSHOT_GLOB) if p.is_file())
    if not found:
        raise FileNotFoundError(f"no {SNAPSHOT_GLOB} in {[str(d) for d in dirs]}")
    return max(found, key=lambda p: (p.name, p.stat().st_mtime))


def _mtime(path: Optional[Path]) -> Optional[float]:
    if path is None:
        return None
    try:
        return round(Path(path).stat().st_mtime, 3)
    except OSError:
        return None


_T262_SPEC_DEFAULTS: Mapping[str, Any] = {
    "inv_vol_power": 0.0,
    "dd_brake_start": None,
    "dd_brake_full": None,
    "dd_brake_min_scale": 0.10,
    "dd_brake_power": 1.5,
}


def spec_hash(spec: BookSpec) -> str:
    """Stable 12-hex hash of every ``BookSpec`` field (a tweak is a new trial).

    T-262 extension fields equal to their no-op defaults are omitted so prior
    ``V1``/``V2``/``V3``/``T258`` ledger hashes stay identical across upgrades.
    """
    payload = dataclasses.asdict(spec)
    for k, default_v in _T262_SPEC_DEFAULTS.items():
        if payload.get(k) == default_v:
            payload.pop(k, None)
    blob = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def book_set_hash(books: Sequence[BookSpec]) -> str:
    """Order-sensitive hash over every book's spec hash."""
    blob = "|".join(f"{b.name}@{spec_hash(b)}" for b in books)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def compute_fingerprint(
    snapshot: Path,
    panel: Optional[Path],
    reg30: Optional[Path],
    books: Sequence[BookSpec],
) -> Dict[str, Any]:
    """Fingerprint = snapshot name + mtime + panel mtime + reg30 mtime + book-set hash."""
    comps = {
        "snapshot_name": Path(snapshot).name,
        "snapshot_mtime": _mtime(snapshot),
        "panel": str(panel) if panel is not None else None,
        "panel_mtime": _mtime(panel),
        "reg30": str(reg30) if reg30 is not None else None,
        "reg30_mtime": _mtime(reg30),
        "book_set_hash": book_set_hash(books),
    }
    key = {k: comps[k] for k in ("snapshot_name", "snapshot_mtime", "panel_mtime", "reg30_mtime", "book_set_hash")}
    fp = hashlib.sha256(json.dumps(key, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    return {"fingerprint": fp, "components": comps}


# --------------------------------------------------------------------------- #
# Ledger I/O (small text files, atomic replace)
# --------------------------------------------------------------------------- #
def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_runs(ledger_dir: Path) -> List[Dict[str, Any]]:
    """Every run recorded in ``runs.jsonl`` (oldest first)."""
    path = Path(ledger_dir) / RUNS_FILE
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def fingerprint_seen(ledger_dir: Path, fingerprint: str) -> bool:
    return any(r.get("fingerprint") == fingerprint for r in read_runs(ledger_dir))


def append_run(ledger_dir: Path, meta: Mapping[str, Any]) -> None:
    path = Path(ledger_dir) / RUNS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(meta), sort_keys=True, default=str) + "\n")


def read_trials(ledger_dir: Path) -> pd.DataFrame:
    path = Path(ledger_dir) / TRIALS_FILE
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path)


# --------------------------------------------------------------------------- #
# Honest global statistics over the whole ledger
# --------------------------------------------------------------------------- #
def global_bh_qvalues(pvals: Sequence[float], m_total: int) -> List[float]:
    """BH q-values over ``m_total`` tests: untested/superseded slots count as p=1."""
    ps = [float(p) if p is not None and math.isfinite(float(p)) else 1.0 for p in pvals]
    pad = max(0, int(m_total) - len(ps))
    return bh_fdr(ps + [1.0] * pad)[: len(ps)]


_GLOBAL_COLS = (
    "is_latest", "m_total_cumulative", "global_bh_q", "global_bh_survive",
    "global_deflated_sharpe", "global_sr_var",
)


def recompute_global_stats(trials: pd.DataFrame) -> pd.DataFrame:
    """Recompute global BH / deflated Sharpe on every run's cumulative trials.

    * ``m_total_cumulative`` = distinct ``book_key`` (name@spec_hash) ever tested,
      in any phase; a renamed or tweaked book is a new trial, never a free retry.
    * Family per phase = the latest row per ``book_key`` (``is_latest``); BH uses
      ``trading_limits.bh_survivors(q=0.10, m_total=m_total_cumulative)`` and the
      q-values pad untested slots with p=1; deflated Sharpe uses
      ``n_trials=m_total_cumulative`` and the cross-trial Sharpe variance of the family.
    * Superseded rows stay in the ledger (and in ``m_total``) with NaN global stats.
    """
    if trials.empty:
        return trials
    df = trials.copy()
    for col in _GLOBAL_COLS:
        df[col] = np.nan
    df["is_latest"] = False
    df["global_bh_survive"] = pd.Series([None] * len(df), index=df.index, dtype=object)
    m_total = int(df["book_key"].nunique())
    df["m_total_cumulative"] = m_total
    df = df.sort_values(["ran_at_utc", "run_id"], kind="mergesort")
    latest_idx = df.groupby(["phase", "book_key"], sort=False).tail(1).index
    df.loc[latest_idx, "is_latest"] = True
    for phase in df["phase"].dropna().unique():
        fam = df.loc[latest_idx]
        fam = fam[fam["phase"] == phase]
        if fam.empty:
            continue
        pvals = [float(p) if pd.notna(p) and math.isfinite(float(p)) else 1.0 for p in fam["p_value"]]
        qv = global_bh_qvalues(pvals, m_total)
        surv = tl.bh_survivors(pvals, q=tl.BH_Q, m_total=m_total)
        srs = [float(s) for s in fam["sharpe_period"] if pd.notna(s) and math.isfinite(float(s))]
        sr_var = float(np.var(srs, ddof=1)) if len(srs) >= 2 else 0.0
        dsr: List[float] = []
        for _, r in fam.iterrows():
            sr, n_obs = r.get("sharpe_period"), r.get("n_obs")
            if pd.notna(sr) and math.isfinite(float(sr)) and pd.notna(n_obs) and int(n_obs) >= 2:
                dsr.append(tl.deflated_sharpe(
                    float(sr), n_trials=max(1, m_total), n_obs=int(n_obs),
                    skew=float(r.get("skew", 0.0) if pd.notna(r.get("skew")) else 0.0),
                    kurt=float(r.get("kurt", 3.0) if pd.notna(r.get("kurt")) else 3.0),
                    trials_sr_var=sr_var,
                ))
            else:
                dsr.append(float("nan"))
        df.loc[fam.index, "global_bh_q"] = qv
        df.loc[fam.index, "global_bh_survive"] = [bool(s) for s in surv]
        df.loc[fam.index, "global_deflated_sharpe"] = dsr
        df.loc[fam.index, "global_sr_var"] = sr_var
    return df.sort_index()


def merge_trials(existing: pd.DataFrame, new_rows: pd.DataFrame) -> pd.DataFrame:
    """Append ``new_rows``; keep the latest row per ``(fingerprint, phase, book_key)``."""
    frames = [f for f in (existing, new_rows) if f is not None and not f.empty]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True, sort=False)
    df = df.drop(columns=[c for c in _GLOBAL_COLS if c in df.columns])
    df = df.sort_values(["ran_at_utc", "run_id"], kind="mergesort")
    df = df.drop_duplicates(["fingerprint", "phase", "book_key"], keep="last")
    return recompute_global_stats(df.reset_index(drop=True))


# --------------------------------------------------------------------------- #
# Scoreboard
# --------------------------------------------------------------------------- #
_LIVE_ORDER = {"PASS": 0, "LAG_B5": 1, "DD_OVER_8": 2, "KILLED": 3, "N/A": 4}


def _truthy(x: Any) -> bool:
    """Bool from a ledger cell (bool, 0/1, 'True'/'False', NaN -> False)."""
    if x is None:
        return False
    if isinstance(x, str):
        return x.strip().lower() in ("true", "1", "yes")
    try:
        if pd.isna(x):
            return False
    except (TypeError, ValueError):
        pass
    return bool(x)


def _phase_status(row: Optional[Mapping[str, Any]]) -> str:
    if row is None:
        return "N/A"
    if str(row.get("status")) == "event_test":
        return "EVENT_TEST"  # event-level contrast: counted in m, not a book
    if _truthy(row.get("strategy_killed_flag")) or _truthy(row.get("portfolio_breach_flag")):
        return "KILLED"
    dd = row.get("max_strategy_dd")
    if pd.notna(dd) and float(dd) > tl.STRATEGY_KILL_DD:
        return "DD_OVER_8"
    ex = row.get("excess_cagr")
    if pd.isna(ex) or float(ex) <= 0.0:
        return "LAG_B5"
    return "PASS"


def build_scoreboard(trials: pd.DataFrame) -> pd.DataFrame:
    """One row per strategy (``book_key``), latest Prove and Live results side by side.

    Ranked by Live status (PASS, LAG_B5, DD_OVER_8, KILLED, N/A), then Prove
    survival (Prove PASS and global BH survivor), then Prove excess CAGR vs B5.
    Live ranking is display only; promotion is decided on Prove (FRAMEWORK s5).
    """
    if trials.empty:
        return pd.DataFrame()
    latest = trials[trials["is_latest"].map(_truthy)]
    rows: List[Dict[str, Any]] = []
    for key, grp in latest.groupby("book_key", sort=False):
        by_phase = {str(r["phase"]): r for _, r in grp.iterrows()}
        pr, lv = by_phase.get("prove"), by_phase.get("live")
        any_r = pr if pr is not None else lv
        prove_status = _phase_status(pr)
        live_status = _phase_status(lv)
        prove_surv = bool(pr is not None and prove_status == "PASS" and _truthy(pr.get("global_bh_survive")))

        def g(r: Optional[Mapping[str, Any]], col: str) -> Any:
            return r.get(col) if r is not None else np.nan

        rows.append({
            "book": any_r["book"],
            "book_key": key,
            "snapshot": any_r.get("snapshot"),
            "ran_at_utc": max(str(r.get("ran_at_utc")) for r in by_phase.values()),
            "live_status": live_status,
            "prove_status": prove_status,
            "prove_survive": prove_surv,
            "prove_excess_cagr": g(pr, "excess_cagr"),
            "prove_strategy_cagr": g(pr, "strategy_cagr"),
            "prove_b5_cagr": g(pr, "b5_cagr"),
            "prove_max_dd": g(pr, "max_strategy_dd"),
            "prove_global_bh_q": g(pr, "global_bh_q"),
            "prove_global_dsr": g(pr, "global_deflated_sharpe"),
            "live_excess_cagr": g(lv, "excess_cagr"),
            "live_strategy_cagr": g(lv, "strategy_cagr"),
            "live_b5_cagr": g(lv, "b5_cagr"),
            "live_max_dd": g(lv, "max_strategy_dd"),
            "live_kill_reason": g(lv, "kill_reason"),
            "m_total_cumulative": any_r.get("m_total_cumulative"),
            "description": any_r.get("description"),
        })
    sb = pd.DataFrame(rows)
    sb["_live"] = sb["live_status"].map(_LIVE_ORDER).fillna(9)
    sb["_surv"] = (~sb["prove_survive"].astype(bool)).astype(int)
    sb["_ex"] = -pd.to_numeric(sb["prove_excess_cagr"], errors="coerce").fillna(-np.inf)
    sb = sb.sort_values(["_live", "_surv", "_ex", "book"], kind="mergesort").drop(columns=["_live", "_surv", "_ex"])
    sb.insert(0, "rank", range(1, len(sb) + 1))
    return sb.reset_index(drop=True)


def _pct(x: Any) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "-"
    return f"{v * 100:.2f}%" if math.isfinite(v) else "-"


def _num(x: Any, nd: int = 3) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "-"
    return f"{v:.{nd}f}" if math.isfinite(v) else "-"


def scoreboard_markdown(sb: pd.DataFrame, run_meta: Mapping[str, Any]) -> str:
    lines = [
        "# FRAMEWORK strategy scoreboard (T-258)",
        "",
        f"- Last run: `{run_meta.get('run_id')}` at {run_meta.get('ran_at_utc')} on `{run_meta.get('snapshot')}`",
        f"- Fingerprint: `{run_meta.get('fingerprint')}`; book set `{run_meta.get('book_set')}`",
        f"- Strategies ever tested (m_total_cumulative): **{int(sb['m_total_cumulative'].max()) if not sb.empty else 0}**"
        " - every global BH q-value and deflated Sharpe below is corrected for all of them.",
        "- Prove = 2021-2025 (selection window); Live = 2026 (live record, never tuned on).",
        "- Status: PASS = beat B5 after tax/cost, max DD <= 8%, no kill or breach.",
        "",
        "| # | Book | Live | Prove | Prove survives | Prove excess vs B5 | Prove max DD | Prove BH q | Prove DSR"
        " | Live excess vs B5 | Live max DD |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for _, r in sb.iterrows():
        lines.append(
            f"| {r['rank']} | {r['book']} | {r['live_status']} | {r['prove_status']} | "
            f"{'yes' if r['prove_survive'] else 'no'} | {_pct(r['prove_excess_cagr'])} | {_pct(r['prove_max_dd'])} | "
            f"{_num(r['prove_global_bh_q'])} | {_num(r['prove_global_dsr'])} | {_pct(r['live_excess_cagr'])} | "
            f"{_pct(r['live_max_dd'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_ledger(ledger_dir: Path, trials: pd.DataFrame, run_meta: Mapping[str, Any]) -> pd.DataFrame:
    """Rewrite ``trials.csv`` and both scoreboards (small files, atomic replace)."""
    ledger_dir = Path(ledger_dir)
    _atomic_write_text(ledger_dir / TRIALS_FILE, trials.to_csv(index=False, float_format="%.10g"))
    sb = build_scoreboard(trials)
    _atomic_write_text(ledger_dir / SCOREBOARD_CSV, sb.to_csv(index=False, float_format="%.6g"))
    _atomic_write_text(ledger_dir / SCOREBOARD_MD, scoreboard_markdown(sb, run_meta))
    return sb


# --------------------------------------------------------------------------- #
# Inputs (read-only) and execution through forward_backtest
# --------------------------------------------------------------------------- #
Loader = Callable[[Path, Path, Optional[Path], Sequence[BookSpec]], Dict[str, Any]]


def load_inputs(
    snapshot: Path,
    panel_path: Path,
    reg30_path: Optional[Path],
    books: Sequence[BookSpec],
) -> Dict[str, Any]:
    """Load the Stage-3 inputs exactly as ``forward_backtest.run_cli`` does (DuckDB read-only)."""
    if not Path(panel_path).exists():
        raise FileNotFoundError(f"panel not found: {panel_path}")
    con = fb.connect_duckdb_ro(Path(snapshot))
    try:
        panel = pd.read_parquet(panel_path)
        panel["date"] = pd.to_datetime(panel["date"])
        missing_tech = [c for c in fb.TECH_FACTORS if c not in panel.columns]
        if missing_tech:
            tech = fb.build_technicals_from_duckdb(con, start=INDEX_START, end=DATA_END)
            if not tech.empty:
                panel = panel.merge(tech[["date", "entity_id", *missing_tech]], on=["date", "entity_id"], how="left")
        prep = fb.prepare_forward_panel(panel)
        split_gap = fb.flag_split_between_filing_and_rebal(con, prep)
        if "split_between_filing_and_date" in prep.columns:
            prep["split_between_filing_and_date"] = prep["split_between_filing_and_date"].fillna(False).astype(bool) | split_gap
        else:
            prep["split_between_filing_and_date"] = split_gap
        reg30 = pd.read_parquet(reg30_path) if reg30_path is not None and Path(reg30_path).exists() else None
        entities = prep["entity_id"].dropna().astype(str).unique().tolist()
        return {
            "signals_df": prep,
            "daily_market": fb.load_daily_market_from_duckdb(con, entities, start=MARKET_START, end=DATA_END),
            "index_closes": fb.load_index_closes_from_duckdb(con, start=INDEX_START, end=DATA_END),
            "veto_events": fb.build_t235_vetoes_from_duckdb(con, start=INDEX_START, end=DATA_END),
            "reg30_vetoes": reg30,
        }
    finally:
        con.close()


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def run(
    *,
    snapshot: Optional[Path] = None,
    panel: Path = DEFAULT_PANEL,
    reg30_vetoes: Optional[Path] = DEFAULT_REG30,
    ledger_dir: Path = DEFAULT_LEDGER_DIR,
    book_set: str = "all",
    workers: int = 1,
    if_stale: bool = False,
    check_only: bool = False,
    snapshot_dirs: Optional[Iterable[Path]] = None,
    loader: Optional[Loader] = None,
) -> Dict[str, Any]:
    """Resolve inputs, skip when unchanged (``if_stale``), run books, update the ledger."""
    t0 = time.time()
    books = books_for(book_set)
    snap = Path(snapshot) if snapshot is not None else find_latest_snapshot(snapshot_dirs)
    if not snap.exists():
        raise FileNotFoundError(f"snapshot not found: {snap}")
    reg30 = Path(reg30_vetoes) if reg30_vetoes is not None else None
    fp = compute_fingerprint(snap, Path(panel), reg30, books)
    seen = fingerprint_seen(Path(ledger_dir), fp["fingerprint"])
    base = {
        "snapshot": snap.name,
        "fingerprint": fp["fingerprint"],
        "components": fp["components"],
        "book_set": book_set,
        "ledger_dir": str(ledger_dir),
    }
    if check_only:
        return {"status": "up_to_date" if seen else "stale", **base}
    if if_stale and seen:
        return {"status": "up_to_date", **base}

    inputs = (loader or load_inputs)(snap, Path(panel), reg30, books)
    workers_n = max(1, int(workers))
    res = fb.run_stage3_comparison(
        books,
        inputs["signals_df"],
        inputs["daily_market"],
        inputs["index_closes"],
        veto_events=inputs.get("veto_events"),
        reg30_vetoes=inputs.get("reg30_vetoes"),
        phases=PHASES,
        workers=workers_n,
    )
    run_id = f"{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
    ran_at = _utc_now()
    hashes = {b.name: spec_hash(b) for b in books}
    new_rows = res.copy()
    if not new_rows.empty:
        new_rows = new_rows.rename(columns={
            "n_trials": "run_n_trials", "bh_q": "run_bh_q",
            "bh_survive": "run_bh_survive", "deflated_sharpe": "run_deflated_sharpe",
        })
        new_rows.insert(0, "book_key", [f"{b}@{hashes.get(b, '')}" for b in new_rows["book"]])
        new_rows.insert(0, "spec_hash", [hashes.get(b, "") for b in new_rows["book"]])
        new_rows.insert(0, "fingerprint", fp["fingerprint"])
        new_rows.insert(0, "snapshot", snap.name)
        new_rows.insert(0, "ran_at_utc", ran_at)
        new_rows.insert(0, "run_id", run_id)

    trials = merge_trials(read_trials(Path(ledger_dir)), new_rows)
    meta = {
        "run_id": run_id,
        "ran_at_utc": ran_at,
        "snapshot": snap.name,
        "fingerprint": fp["fingerprint"],
        "components": fp["components"],
        "book_set": book_set,
        "book_set_hash": fp["components"]["book_set_hash"],
        "breadth_gate_available": HAS_BREADTH,
        "workers": workers_n,
        "n_books_run": int(new_rows["book"].nunique()) if not new_rows.empty else 0,
        "n_rows": int(len(new_rows)),
        "seconds": round(time.time() - t0, 2),
    }
    sb = write_ledger(Path(ledger_dir), trials, meta) if not trials.empty else pd.DataFrame()
    append_run(Path(ledger_dir), meta)
    return {
        "status": "ran",
        **base,
        "run_id": run_id,
        "n_books_run": meta["n_books_run"],
        "m_total_cumulative": int(trials["book_key"].nunique()) if not trials.empty else 0,
        "seconds": meta["seconds"],
        "top": sb.head(5)[["rank", "book", "live_status", "prove_status", "prove_excess_cagr"]].to_dict("records")
        if not sb.empty else [],
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="T-258 continuous FRAMEWORK strategy runner and trial ledger")
    ap.add_argument("--snapshot", type=Path, default=None, help="truth_*.duckdb (default: newest found)")
    ap.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    ap.add_argument("--reg30-vetoes", type=Path, default=DEFAULT_REG30)
    ap.add_argument("--ledger-dir", type=Path, default=DEFAULT_LEDGER_DIR)
    ap.add_argument("--books", choices=tuple(BOOK_SETS), default="all")
    ap.add_argument("--workers", type=int, default=CLI_DEFAULT_WORKERS)
    ap.add_argument("--if-stale", action="store_true", help="skip when the fingerprint is already in runs.jsonl")
    ap.add_argument("--check-only", action="store_true", help="print staleness and exit without running")
    args = ap.parse_args(argv)
    out = run(
        snapshot=args.snapshot,
        panel=args.panel,
        reg30_vetoes=args.reg30_vetoes,
        ledger_dir=args.ledger_dir,
        book_set=args.books,
        workers=args.workers,
        if_stale=args.if_stale,
        check_only=args.check_only,
    )
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
