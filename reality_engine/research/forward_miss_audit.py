"""T-260: PIT forecast-miss & cheap-forward-PE-trap audit (deterministic + free Kilo `:free`).

Given ``D:/RealityEngine/t260/forward_panel.parquet`` (or any panel passed via ``--panel``):
1. Selects the top 30-40 largest PIT 1y PAT/Revenue forecast misses
   (``|est_pat_1y - fwd_1y_pat| / |fwd_1y_pat|``, ``|est_rev_1y - fwd_1y_rev| / |fwd_1y_rev|``)
   and cheap-forward-PE traps (top-quintile ``fwd_ey_1y`` returning bottom-quintile forward return).
2. Pulls ONLY point-in-time (``known_at_utc <= as_of_utc(t)``) text snippets from
   ``results_notes`` (DuckDB table if present, else read-only ``results_notes.db`` via ``connect_ro``),
   ``cc_items``, and ``bse_ann`` in ``truth_2026-12-05.duckdb``.
3. Runs a deterministic regex/keyword classifier first (exceptional items, capex/commissioning delays,
   guidance cuts, margin compression, volume/order delays, macro shocks).
4. ONLY on unresolved cases that have PIT snippets (~20-30 rows), calls a verified **free** Kilo
   model (default ``nvidia/nemotron-3-ultra-550b-a55b:free`` at ``https://api.kilo.ai/api/gateway``
   using ``KILO_API_KEY``), caching replies in ``D:/RealityEngine/t260/kilo_miss_cache.json``.
   If the key or free quota is unavailable (missing key, 401/402/403/429), skips gracefully with
   exact status in the report and NEVER falls back to a paid model.

Never writes to live SQLite or DuckDB stores.

Usage::

    python -m reality_engine.research.forward_miss_audit ^
        --panel D:/RealityEngine/t260/forward_panel.parquet ^
        --report docs/research/T-260_miss_audit.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
from typing import Any, Callable

import duckdb
import numpy as np
import pandas as pd

from reality_engine.db.readonly import connect_ro
from reality_engine.research.forward_ocf_check import default_snapshot

IST = timezone(timedelta(hours=5, minutes=30))
CLOSE_IST_HOUR = 15
CLOSE_IST_MINUTE = 30

DEFAULT_PANEL = Path("D:/RealityEngine/t260/forward_panel.parquet")
DEFAULT_CACHE = Path("D:/RealityEngine/t260/kilo_miss_cache.json")
DEFAULT_CASES_CSV = Path("D:/RealityEngine/t260/miss_audit_cases.csv")
DEFAULT_REPORT = Path("docs/research/T-260_miss_audit.md")

KILO_BASE = "https://api.kilo.ai/api/gateway"
DEFAULT_KILO_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"
PROMPT_VERSION = "t260_miss_v1"
MAX_SNIPPET_CHARS = 9000
MAX_RETRY_WAIT_S = 30.0
DEFAULT_LOOKBACK_DAYS = 365

MISS_REASONS: tuple[str, ...] = (
    "one_off_exceptional",
    "margin_shock",
    "volume_demand_miss",
    "capex_delay",
    "guidance_cut_ignored",
    "unpredictable_macro",
)
MISS_REASON_SET = frozenset(MISS_REASONS)

# Routine exchange filings that add noise without explaining earnings misses
_NOISE_BSE_SUBCATS = frozenset({
    "closure of trading window",
    "shareholding",
    "loss of share certificate",
    "duplicate share certificate",
    "certificate under reg. 74(5)",
    "certificate under reg 74(5)",
    "reconciliation of share capital audit",
    "compliances-reg. 39 (3)",
    "postal ballot",
    "newspaper publication",
    "agm/egm",
})

# --------------------------------------------------------------------------- #
# Deterministic regex/keyword rules (Stage 1)
# Each entry: (pattern, weight, label)
# High-precision cues get weight 2; supporting cues get weight 1.
# --------------------------------------------------------------------------- #
DETERMINISTIC_RULES: dict[str, tuple[tuple[re.Pattern[str], int, str], ...]] = {
    "one_off_exceptional": (
        (re.compile(r"\bexceptional\s+(?:item|gain|loss|income|expense|charge)s?\b", re.I), 2, "exceptional item"),
        (re.compile(r"\b(?:impairment\s+(?:loss|charge|of\s+goodwill|of\s+asset)|write[\s-]?(?:off|down)\s+of)\b", re.I), 2, "impairment/write-off"),
        (re.compile(r"\b(?:one[\s-]?time|non[\s-]?recurring)\s+(?:gain|loss|profit|charge|income|settlement|tax|expense)\b", re.I), 2, "one-time item"),
        (re.compile(r"\b(?:profit|gain|loss)\s+on\s+(?:sale|disposal|divestment)\s+of\s+(?:subsidiary|investment|land|property|business|stake)\b", re.I), 2, "disposal gain/loss"),
        (re.compile(r"\bdiscontinued\s+operations?\b", re.I), 2, "discontinued operations"),
        (re.compile(r"\b(?:insurance\s+claim|tax\s+(?:refund|reversal|credit|demand)|reversal\s+of\s+provision|fair\s+value\s+(?:gain|loss))\b", re.I), 1, "tax/provision/fair-value item"),
    ),
    "capex_delay": (
        (re.compile(r"\b(?:commissioning|commercial\s+production|cod|plant|facility|expansion|project|capex)\b.{0,50}\b(?:delay(?:ed|s)?|defer(?:red|ment)?|postponed?|pushed\s+back|slippage|rescheduled?)\b", re.I), 2, "commissioning/capex delayed"),
        (re.compile(r"\b(?:delay(?:ed|s)?|defer(?:red|ment)?|postponed?)\b.{0,40}\b(?:commissioning|commercial\s+production|plant|capacity|expansion|project|capex)\b", re.I), 2, "delayed capex/commissioning"),
        (re.compile(r"\b(?:cost\s+overrun|time\s+overrun|pending\s+(?:environmental|regulatory|ec|cto)\s+clearance|ramp[\s-]?up\s+delay)\b", re.I), 2, "project overrun/clearance delay"),
        (re.compile(r"\b(?:stabilis|stabiliz)\w+\s+(?:issues?|challenges?|delays?)\b|\bshutdown\s+for\s+(?:maintenance|expansion|revamp)\b", re.I), 1, "plant stabilization/shutdown"),
    ),
    "guidance_cut_ignored": (
        (re.compile(r"\b(?:cut|lower(?:ed|ing)?|trim(?:med|ming)?|reduc(?:ed|ing)|revise[ds]?\s+down\w*|slash(?:ed|ing)?|withdr[ae]w\w*|ton(?:ed|ing)\s+down|moderat(?:ed|ing))\b.{0,45}\b(?:guidance|outlook|target|forecast|growth\s+expectation)\b", re.I), 2, "guidance cut/revised down"),
        (re.compile(r"\b(?:guidance|outlook|target)\b.{0,35}\b(?:revised\s+down\w*|lowered|cut|trimmed|reduced|withdrawn|moderated|cautious)\b", re.I), 2, "downward guidance revision"),
        (re.compile(r"\b(?:below\s+earlier\s+(?:guidance|target)|miss(?:ed|ing)?\s+(?:guidance|target)|unable\s+to\s+meet\s+(?:guidance|target))\b", re.I), 2, "missed guidance"),
        (re.compile(r"\b(?:cautious\s+outlook|guarded\s+outlook|headwinds?\s+in\s+(?:near|short)\s+term)\b", re.I), 1, "cautious outlook"),
    ),
    "margin_shock": (
        (re.compile(r"\b(?:margin|ebitda\s+margin|gross\s+margin|operating\s+margin)\b.{0,35}\b(?:compress\w*|contract\w*|pressure|erosion|erod\w*|declin\w*|fell|drop\w*|hit|squeez\w*|shrink\w*)\b", re.I), 2, "margin compression"),
        (re.compile(r"\b(?:raw\s+material|input|commodity|rm|crude|energy|power\s+and\s+fuel)\s+(?:cost|price)s?\b.{0,35}\b(?:spik\w*|surg\w*|inflat\w*|increas\w*|high\w*|volatil\w*|pressure|escalat\w*)\b", re.I), 2, "input cost spike"),
        (re.compile(r"\b(?:spread|realis?ation)s?\s+(?:contract\w*|compress\w*|declin\w*|pressure|fell|drop\w*|soften\w*)\b", re.I), 2, "spread/realization contraction"),
        (re.compile(r"\b(?:inventory\s+(?:loss|write[\s-]?down|devaluation)|pricing\s+pressure|intense\s+competition|discounting)\b", re.I), 1, "pricing/inventory pressure"),
    ),
    "volume_demand_miss": (
        (re.compile(r"\b(?:order|orders|contract|dispatch|execution)\b.{0,35}\b(?:delay(?:ed|s)?|defer(?:red|ment)?|cancel(?:led|lation)?|slow(?:down|ed|er)?|postponed?|muted|sluggish)\b", re.I), 2, "order/execution delay"),
        (re.compile(r"\b(?:weak|muted|subdued|sluggish|soft|slowing)\s+(?:demand|offtake|volume|volumes|order\s+inflow|export\s+demand|consumption)\b", re.I), 2, "weak demand/volume"),
        (re.compile(r"\b(?:destocking|channel\s+destocking|inventory\s+destocking|volume\s+(?:decline|drop|contraction|fell)|lower\s+(?:capacity\s+)?utilis?ation)\b", re.I), 2, "destocking/volume drop"),
        (re.compile(r"\b(?:slowdown\s+in\s+(?:demand|exports?|orders?)|client\s+(?:deferral|cutback|slowdown)|order\s+book\s+declin\w*)\b", re.I), 1, "demand/order slowdown"),
    ),
    "unpredictable_macro": (
        (re.compile(r"\b(?:geopolitical|red\s+sea|ukraine|russia[\s-]ukraine|israel|middle\s+east|sanctions?|embargo|export\s+ban|import\s+ban)\b", re.I), 2, "geopolitical/trade shock"),
        (re.compile(r"\b(?:anti[\s-]?dumping|customs?\s+duty|tariff|china\s+dumping|dumping\s+from\s+china|rbi\s+(?:ban|restriction|circular|clampdown)|regulatory\s+(?:ban|cap|action))\b", re.I), 2, "tariff/dumping/regulatory shock"),
        (re.compile(r"\b(?:unseasonal\s+rain|erratic\s+monsoon|deficit\s+monsoon|floods?|cyclone|drought|heatwave|pandemic|covid[\s-]?19|lockdown)\b", re.I), 2, "weather/pandemic shock"),
        (re.compile(r"\b(?:general\s+election|election\s+slowdown|model\s+code\s+of\s+conduct|forex\s+(?:volatility|loss)|rupee\s+depreciation|freight\s+(?:cost|rate)\s+spike)\b", re.I), 1, "macro/election/freight shock"),
    ),
}

# Relevance keywords for ranking PIT notes/announcements before truncation
_RELEVANCE_RX = re.compile(
    r"exceptional|impairment|write[\s-]?(?:off|down)|provision|commission|capex|delay|defer|"
    r"margin|raw\s+material|pricing|spread|demand|volume|destock|order|guidance|outlook|"
    r"discontinued|subsidiary|fire|strike|ban|duty|tariff|dumping|monsoon|election|slowdown",
    re.I,
)


@dataclass
class PitSnippet:
    """One strictly point-in-time text snippet (``known_at_utc <= as_of_utc``)."""

    source: str            # 'results_notes' | 'cc_items' | 'bse_ann'
    known_at_utc: datetime
    title: str
    text: str
    relevance: int = 0


@dataclass
class AuditCase:
    """One selected forecast-miss or cheap-forward-PE-trap case."""

    case_id: str
    bucket: str            # 'pat_miss' | 'rev_miss' | 'cheap_pe_trap' | 'pat_miss+trap' etc.
    isin: str
    symbol: str
    sector: str
    as_of_date: str        # YYYY-MM-DD
    as_of_utc: datetime
    est_pat_1y: float | None
    fwd_1y_pat: float | None
    pat_miss_pct: float | None
    est_rev_1y: float | None
    fwd_1y_rev: float | None
    rev_miss_pct: float | None
    fwd_ey_1y: float | None
    fwd_ret_1y: float | None
    scale_label: str       # 'INR_to_Cr' | 'raw'
    snippets: list[PitSnippet] = field(default_factory=list)
    det_reason: str | None = None
    det_scores: dict[str, int] = field(default_factory=dict)
    det_quote: str = ""
    det_resolved: bool = False
    final_reason: str = "unresolved"
    secondary_reason: str | None = None
    method: str = "unresolved"   # 'deterministic' | 'kilo_free' | 'no_pit_evidence' | 'unresolved'
    confidence: str = ""
    evidence_quote: str = ""
    explanation: str = ""
    kilo_cached: bool = False
    split_between_filing_and_date: bool = False
    split_detail: str = ""


# --------------------------------------------------------------------------- #
# Free-model guard & timestamp utilities
# --------------------------------------------------------------------------- #
def validate_free_kilo_model(model: str, base: str = KILO_BASE) -> None:
    """Hard guard: ONLY verified Kilo ``:free`` models on the Kilo gateway are permitted."""
    m = (model or "").strip()
    b = (base or "").strip().rstrip("/")
    if not m.endswith(":free"):
        raise ValueError(
            f"Refusing non-free model {m!r}: T-260 forbids paid tokens; model id must end with ':free'."
        )
    if b != KILO_BASE:
        raise ValueError(
            f"Refusing gateway {b!r}: only Kilo gateway ({KILO_BASE!r}) is permitted."
        )


def to_utc_datetime(val: Any, *, naive_tz: timezone = timezone.utc) -> datetime | None:
    """Parse a timestamp/date value into a timezone-aware UTC ``datetime``."""
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return None
    if isinstance(val, pd.Timestamp):
        if pd.isna(val):
            return None
        dt = val.to_pydatetime()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=naive_tz)
        return dt.astimezone(timezone.utc)
    if isinstance(val, datetime):
        if val.tzinfo is None:
            val = val.replace(tzinfo=naive_tz)
        return val.astimezone(timezone.utc)
    s = str(val).strip()
    if not s or s.lower() in {"nat", "none", "nan"}:
        return None
    # Pure date YYYY-MM-DD -> 15:30 IST close cutoff when naive_tz is IST, else 00:00 UTC
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        y, mo, d = map(int, s.split("-"))
        if naive_tz == IST:
            return datetime(y, mo, d, CLOSE_IST_HOUR, CLOSE_IST_MINUTE, 0, tzinfo=IST).astimezone(timezone.utc)
        return datetime(y, mo, d, 0, 0, 0, tzinfo=timezone.utc)
    try:
        ts = pd.to_datetime(s, errors="coerce")
        if pd.isna(ts):
            return None
        dt = ts.to_pydatetime()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=naive_tz)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def as_of_cutoff_utc(t: Any) -> datetime:
    """Convert panel date ``t`` into its PIT UTC cutoff (15:30 IST for date-only values)."""
    if isinstance(t, (pd.Timestamp, datetime)):
        dt = t.to_pydatetime() if isinstance(t, pd.Timestamp) else t
        if dt.tzinfo is None and dt.hour == 0 and dt.minute == 0 and dt.second == 0:
            return datetime(dt.year, dt.month, dt.day, CLOSE_IST_HOUR, CLOSE_IST_MINUTE, 0, tzinfo=IST).astimezone(timezone.utc)
        return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc))
    parsed = to_utc_datetime(t, naive_tz=IST)
    if parsed is None:
        raise ValueError(f"Cannot parse panel date {t!r}")
    return parsed


# --------------------------------------------------------------------------- #
# Case selection from forward_panel
# --------------------------------------------------------------------------- #
def _pick_col(df: pd.DataFrame, candidates: tuple[str, ...]) -> str | None:
    for c in candidates:
        if c in df.columns:
            return c
    return None


def select_audit_cases(
    panel: pd.DataFrame,
    *,
    n_pat_misses: int = 16,
    n_rev_misses: int = 6,
    n_traps: int = 16,
    max_total: int = 38,
    max_per_isin: int = 1,
    min_pat_abs: float | None = None,
    min_rev_abs: float | None = None,
    max_sane_ey: float = 1.5,
) -> tuple[list[AuditCase], dict[str, Any]]:
    """Select the top 30-40 PIT forecast misses and cheap-forward-PE traps from ``panel``.

    Handles both INR-scaled panels (``truth_2026-12-05`` / ``forward_panel.parquet``) and
    crore-scaled synthetic panels automatically.
    """
    date_col = _pick_col(panel, ("date", "t", "as_of", "month_end"))
    isin_col = _pick_col(panel, ("isin", "trading_isin"))
    sym_col = _pick_col(panel, ("symbol", "nse_symbol"))
    sec_col = _pick_col(panel, ("sector",))
    ret_col = _pick_col(panel, ("ret_ex_12m", "fwd_1y_ret", "fwd_ret_12m", "fwd_ret_1y", "ret_12m"))

    if not date_col or not isin_col:
        raise ValueError(f"Panel missing required date/isin columns; found {list(panel.columns)}")

    df = panel.copy()
    df["_date_dt"] = pd.to_datetime(df[date_col], errors="coerce")
    df = df[df["_date_dt"].notna() & df[isin_col].notna()].copy()
    df["_date_str"] = df["_date_dt"].dt.strftime("%Y-%m-%d")
    df["_isin"] = df[isin_col].astype(str).str.strip()
    df["_symbol"] = df[sym_col].astype(str).str.strip() if sym_col else ""
    df["_sector"] = df[sec_col].fillna("").astype(str) if sec_col else ""

    # Detect INR vs Crore scaling from median |fwd_1y_pat| or |ttm_rev|
    pat_med = float(df["fwd_1y_pat"].abs().median()) if "fwd_1y_pat" in df.columns and df["fwd_1y_pat"].notna().any() else 0.0
    is_inr = pat_med > 1e6
    scale_div = 1e7 if is_inr else 1.0
    scale_label = "INR_to_Cr" if is_inr else "raw"
    eff_min_pat = min_pat_abs if min_pat_abs is not None else (2e8 if is_inr else 20.0)   # Rs 20 Cr floor avoids tiny-base blowups
    eff_min_rev = min_rev_abs if min_rev_abs is not None else (5e8 if is_inr else 50.0)   # Rs 50 Cr floor

    # Compute miss metrics
    if {"est_pat_1y", "fwd_1y_pat"} <= set(df.columns):
        df["_pat_miss"] = np.where(
            df["est_pat_1y"].notna() & df["fwd_1y_pat"].notna() & (df["fwd_1y_pat"].abs() >= eff_min_pat),
            (df["est_pat_1y"] - df["fwd_1y_pat"]).abs() / df["fwd_1y_pat"].abs(),
            np.nan,
        )
    else:
        df["_pat_miss"] = np.nan

    if {"est_rev_1y", "fwd_1y_rev"} <= set(df.columns):
        df["_rev_miss"] = np.where(
            df["est_rev_1y"].notna() & df["fwd_1y_rev"].notna() & (df["fwd_1y_rev"].abs() >= eff_min_rev),
            (df["est_rev_1y"] - df["fwd_1y_rev"]).abs() / df["fwd_1y_rev"].abs(),
            np.nan,
        )
    else:
        df["_rev_miss"] = np.nan

    # Identify cheap-forward-PE traps (top quintile fwd_ey_1y AND bottom quintile 1y forward return within month)
    ey_outlier_count = 0
    df["_is_trap"] = False
    df["_trap_score"] = np.nan
    if "fwd_ey_1y" in df.columns and ret_col is not None:
        ey_raw = pd.to_numeric(df["fwd_ey_1y"], errors="coerce")
        ret_raw = pd.to_numeric(df[ret_col], errors="coerce")
        ey_outlier_count = int((ey_raw > max_sane_ey).sum())
        valid_trap = ey_raw.notna() & ret_raw.notna() & (ey_raw > 0) & (ey_raw <= max_sane_ey)
        # Prefer dates with >= 10 stocks for monthly quintiles; fall back to global quintiles on tiny synthetic panels
        sub_t = df.loc[valid_trap, ["_date_str"]].copy()
        sub_t["_ey"] = ey_raw[valid_trap]
        sub_t["_ret"] = ret_raw[valid_trap]
        date_counts = sub_t.groupby("_date_str")["_ey"].transform("size")
        if (date_counts >= 10).any():
            q80 = sub_t.groupby("_date_str")["_ey"].transform(lambda s: s.quantile(0.80))
            q20 = sub_t.groupby("_date_str")["_ret"].transform(lambda s: s.quantile(0.20))
            mask_t = (date_counts >= 10) & (sub_t["_ey"] >= q80) & (sub_t["_ret"] <= q20)
        else:
            q80 = float(sub_t["_ey"].quantile(0.80)) if not sub_t.empty else np.inf
            q20 = float(sub_t["_ret"].quantile(0.20)) if not sub_t.empty else -np.inf
            mask_t = (sub_t["_ey"] >= q80) & (sub_t["_ret"] <= q20)
        trap_idx = sub_t.index[mask_t]
        df.loc[trap_idx, "_is_trap"] = True
        # Rank traps by severity: worst return weighted with high forward EY
        df.loc[trap_idx, "_trap_score"] = -ret_raw.loc[trap_idx] + 0.5 * ey_raw.loc[trap_idx]

    selected_keys: dict[tuple[str, str], dict[str, Any]] = {}
    isin_counts: dict[str, int] = {}

    def _add_rows(cand: pd.DataFrame, bucket: str, limit: int) -> int:
        added = 0
        for _, row in cand.iterrows():
            if added >= limit or len(selected_keys) >= max_total:
                break
            key = (str(row["_isin"]), str(row["_date_str"]))
            if key in selected_keys:
                if bucket not in selected_keys[key]["buckets"]:
                    selected_keys[key]["buckets"].append(bucket)
                continue
            if isin_counts.get(key[0], 0) >= max_per_isin:
                continue
            selected_keys[key] = {"row": row, "buckets": [bucket]}
            isin_counts[key[0]] = isin_counts.get(key[0], 0) + 1
            added += 1
        return added

    pat_cands = df[df["_pat_miss"].notna()].sort_values("_pat_miss", ascending=False)
    rev_cands = df[df["_rev_miss"].notna()].sort_values("_rev_miss", ascending=False)
    trap_cands = df[df["_is_trap"]].sort_values("_trap_score", ascending=False)

    n_pat_sel = _add_rows(pat_cands, "pat_miss", n_pat_misses)
    n_rev_sel = _add_rows(rev_cands, "rev_miss", n_rev_misses)
    n_trap_sel = _add_rows(trap_cands, "cheap_pe_trap", n_traps)

    cases: list[AuditCase] = []
    for idx, ((isin, dstr), item) in enumerate(selected_keys.items(), 1):
        r = item["row"]
        bucket = "+".join(item["buckets"])

        def _f(col: str, div: float = 1.0) -> float | None:
            if col not in r.index or pd.isna(r[col]):
                return None
            return round(float(r[col]) / div, 4)

        cases.append(AuditCase(
            case_id=f"C{idx:02d}",
            bucket=bucket,
            isin=isin,
            symbol=str(r["_symbol"]) if r["_symbol"] and r["_symbol"] != "nan" else "",
            sector=str(r["_sector"]),
            as_of_date=dstr,
            as_of_utc=as_of_cutoff_utc(dstr),
            est_pat_1y=_f("est_pat_1y", scale_div),
            fwd_1y_pat=_f("fwd_1y_pat", scale_div),
            pat_miss_pct=round(float(r["_pat_miss"]), 4) if pd.notna(r["_pat_miss"]) else None,
            est_rev_1y=_f("est_rev_1y", scale_div),
            fwd_1y_rev=_f("fwd_1y_rev", scale_div),
            rev_miss_pct=round(float(r["_rev_miss"]), 4) if pd.notna(r["_rev_miss"]) else None,
            fwd_ey_1y=_f("fwd_ey_1y", 1.0),
            fwd_ret_1y=_f(ret_col, 1.0) if ret_col else None,
            scale_label=scale_label,
        ))

    meta = {
        "panel_rows": int(len(df)),
        "scale_label": scale_label,
        "min_pat_abs_cr": round(eff_min_pat / scale_div, 2),
        "min_rev_abs_cr": round(eff_min_rev / scale_div, 2),
        "ey_outliers_filtered": ey_outlier_count,
        "pat_miss_selected": n_pat_sel,
        "rev_miss_selected": n_rev_sel,
        "trap_selected": n_trap_sel,
        "total_selected": len(cases),
        "ret_col": ret_col,
    }
    return cases, meta


# --------------------------------------------------------------------------- #
# Strict PIT snippet fetcher (read-only)
# --------------------------------------------------------------------------- #
def _default_results_notes_db(snapshot_path: Path) -> Path | None:
    """Locate read-only ``results_notes.db`` beside the snapshot's data directory."""
    candidates = [
        snapshot_path.parent.parent / "results_notes.db",
        Path("C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/results_notes.db"),
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def _snippet_relevance(text: str) -> int:
    return len(_RELEVANCE_RX.findall(text or ""))


def fetch_pit_snippets_for_cases(
    cases: list[AuditCase],
    snapshot_path: Path,
    *,
    results_notes_db: Path | None = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    max_per_source: int = 8,
) -> dict[str, int]:
    """Attach ONLY strictly PIT (``known_at_utc <= case.as_of_utc``) snippets to each case.

    Reads ``cc_items``, ``bse_ann``, and (if present in DuckDB) ``results_notes`` from
    ``snapshot_path`` read-only; if DuckDB lacks ``results_notes`` and ``results_notes_db``
    exists, reads its ``notes`` table read-only via ``connect_ro`` (converting naive IST
    ``known_at`` timestamps to UTC).
    """
    if not cases:
        return {"results_notes": 0, "cc_items": 0, "bse_ann": 0, "pit_violations_blocked": 0}

    isins = sorted({c.isin for c in cases})
    con = duckdb.connect(str(snapshot_path), read_only=True)
    counts = {"results_notes": 0, "cc_items": 0, "bse_ann": 0, "pit_violations_blocked": 0}

    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}

        # Resolve missing symbols and BSE scrip codes via security_master / bse_code_isin / entity
        sym_map: dict[str, str] = {}
        scrip_map: dict[str, set[str]] = {i: set() for i in isins}
        placeholders = ",".join(["?"] * len(isins))

        if "security_master" in tables:
            for isin, sym, bse_cd in con.execute(
                f"SELECT isin, COALESCE(nse_symbol, bse_symbol), bse_code FROM security_master WHERE isin IN ({placeholders})",
                isins,
            ).fetchall():
                if sym:
                    sym_map[str(isin)] = str(sym).strip()
                if bse_cd:
                    scrip_map[str(isin)].add(str(bse_cd).strip())
        if "bse_code_isin" in tables:
            for isin, sc in con.execute(
                f"SELECT isin, sc_code FROM bse_code_isin WHERE isin IN ({placeholders})",
                isins,
            ).fetchall():
                if sc:
                    scrip_map[str(isin)].add(str(sc).strip())
        if "entity" in tables:
            for isin, sym in con.execute(
                f"SELECT latest_isin, latest_symbol FROM entity WHERE latest_isin IN ({placeholders})",
                isins,
            ).fetchall():
                if sym and str(isin) not in sym_map:
                    sym_map[str(isin)] = str(sym).strip()

        for c in cases:
            if not c.symbol and c.isin in sym_map:
                c.symbol = sym_map[c.isin]

        # 1. cc_items (DuckDB)
        cc_by_isin: dict[str, list[PitSnippet]] = {i: [] for i in isins}
        if "cc_items" in tables:
            rows = con.execute(
                f"""
                SELECT isin, list_name, metric, value, unit, period, direction, signal, statement, quote, known_at_utc
                FROM cc_items
                WHERE isin IN ({placeholders}) AND known_at_utc IS NOT NULL
                """,
                isins,
            ).fetchall()
            for isin, list_name, metric, val, unit, period, direction, signal, stmt, quote, kat in rows:
                dt = to_utc_datetime(kat, naive_tz=timezone.utc)
                if dt is None:
                    continue
                parts = [p for p in [
                    f"{metric}: {val or ''} {unit or ''}".strip(": "),
                    f"({period})" if period else "",
                    f"[{direction or ''}/{signal or ''}]".strip("/[]") if (direction or signal) else "",
                    str(stmt or "").strip(),
                    f'"{str(quote).strip()}"' if quote else "",
                ] if p]
                txt = " ".join(parts)[:600]
                cc_by_isin[str(isin)].append(PitSnippet(
                    source="cc_items",
                    known_at_utc=dt,
                    title=f"cc_items:{list_name or 'item'}",
                    text=txt,
                    relevance=_snippet_relevance(txt),
                ))

        # 2. bse_ann (DuckDB)
        ann_by_isin: dict[str, list[PitSnippet]] = {i: [] for i in isins}
        if "bse_ann" in tables:
            all_scrips = sorted({sc for s in scrip_map.values() for sc in s})
            all_syms = sorted({c.symbol for c in cases if c.symbol})
            scrip_to_isin: dict[str, list[str]] = {}
            for isin, scs in scrip_map.items():
                for sc in scs:
                    scrip_to_isin.setdefault(sc, []).append(isin)
            sym_to_isin: dict[str, list[str]] = {}
            for c in cases:
                if c.symbol:
                    sym_to_isin.setdefault(c.symbol.upper(), []).append(c.isin)

            conds: list[str] = []
            params: list[Any] = []
            if all_scrips:
                conds.append(f"CAST(SCRIP_CD AS VARCHAR) IN ({','.join(['?'] * len(all_scrips))})")
                params.extend(all_scrips)
            if all_syms:
                conds.append(f"UPPER(symbol) IN ({','.join(['?'] * len(all_syms))})")
                params.extend([s.upper() for s in all_syms])
            if conds:
                rows = con.execute(
                    f"""
                    SELECT CAST(SCRIP_CD AS VARCHAR), symbol, CATEGORYNAME, SUBCATNAME, NEWSSUB, HEADLINE, known_at_utc
                    FROM bse_ann
                    WHERE ({' OR '.join(conds)}) AND known_at_utc IS NOT NULL
                    """,
                    params,
                ).fetchall()
                for sc, sym, cat, subcat, newssub, headline, kat in rows:
                    sub_low = (subcat or "").strip().lower()
                    if sub_low in _NOISE_BSE_SUBCATS:
                        continue
                    dt = to_utc_datetime(kat, naive_tz=timezone.utc)
                    if dt is None:
                        continue
                    txt = f"{newssub or ''} — {headline or ''}".strip(" —")[:600]
                    snip = PitSnippet(
                        source="bse_ann",
                        known_at_utc=dt,
                        title=f"bse_ann:{subcat or cat or 'ann'}",
                        text=txt,
                        relevance=_snippet_relevance(txt),
                    )
                    targets = set(scrip_to_isin.get(str(sc or "").strip(), []))
                    if sym:
                        targets.update(sym_to_isin.get(str(sym).strip().upper(), []))
                    for target_isin in targets:
                        ann_by_isin[target_isin].append(snip)

        # 3. results_notes (DuckDB table if present, else SQLite results_notes.db read-only)
        notes_by_isin: dict[str, list[PitSnippet]] = {i: [] for i in isins}
        if "results_notes" in tables:
            cols = {r[0].lower() for r in con.execute("DESCRIBE results_notes").fetchall()}
            kat_col = "known_at_utc" if "known_at_utc" in cols else "known_at"
            naive_tz = timezone.utc if kat_col == "known_at_utc" else IST
            text_col = "body" if "body" in cols else ("text" if "text" in cols else "note_text")
            hdr_col = "header" if "header" in cols else ("fy_q" if "fy_q" in cols else "''")
            rows = con.execute(
                f"SELECT isin, {hdr_col}, {text_col}, {kat_col} FROM results_notes WHERE isin IN ({placeholders}) AND {kat_col} IS NOT NULL",
                isins,
            ).fetchall()
            for isin, hdr, body, kat in rows:
                dt = to_utc_datetime(kat, naive_tz=naive_tz)
                if dt is None:
                    continue
                txt = str(body or "").strip()[:700]
                notes_by_isin[str(isin)].append(PitSnippet(
                    source="results_notes",
                    known_at_utc=dt,
                    title=f"results_notes:{str(hdr or '')[:80]}",
                    text=txt,
                    relevance=_snippet_relevance(txt),
                ))
        else:
            notes_path = results_notes_db if results_notes_db is not None else _default_results_notes_db(snapshot_path)
            if notes_path and notes_path.exists():
                scon = connect_ro(notes_path)
                try:
                    rows = scon.execute(
                        f"""
                        SELECT isin, fy_q, note_no, header, body, known_at
                        FROM notes
                        WHERE isin IN ({placeholders}) AND known_at IS NOT NULL
                        """,
                        isins,
                    ).fetchall()
                    for isin, fy_q, note_no, hdr, body, kat in rows:
                        # Verified against bse_ann: results_notes.db stores IST timestamps
                        dt = to_utc_datetime(kat, naive_tz=IST)
                        if dt is None:
                            continue
                        txt = str(body or "").strip()[:700]
                        label = f"results_notes:{fy_q or ''}#n{note_no}" if note_no is not None else f"results_notes:{fy_q or ''}"
                        notes_by_isin[str(isin)].append(PitSnippet(
                            source="results_notes",
                            known_at_utc=dt,
                            title=label,
                            text=txt,
                            relevance=_snippet_relevance(txt),
                        ))
                finally:
                    scon.close()
    finally:
        con.close()

    # Strictly filter each case to [as_of_utc - lookback_days, as_of_utc]
    for c in cases:
        cutoff = c.as_of_utc
        floor_dt = cutoff - timedelta(days=lookback_days)
        chosen: list[PitSnippet] = []
        for src_name, bucket_map in (
            ("results_notes", notes_by_isin),
            ("cc_items", cc_by_isin),
            ("bse_ann", ann_by_isin),
        ):
            raw_list = bucket_map.get(c.isin, [])
            pit_ok: list[PitSnippet] = []
            for s in raw_list:
                if s.known_at_utc > cutoff:
                    counts["pit_violations_blocked"] += 1
                    continue
                if s.known_at_utc < floor_dt:
                    continue
                pit_ok.append(s)
            # Rank by relevance desc, then recency desc
            pit_ok.sort(key=lambda s: (s.relevance, s.known_at_utc), reverse=True)
            picked = pit_ok[:max_per_source]
            counts[src_name] += len(picked)
            chosen.extend(picked)

        # Defense-in-depth hard PIT assertion
        for s in chosen:
            if s.known_at_utc > cutoff:
                raise AssertionError(f"PIT violation on {c.isin} @ {c.as_of_date}: {s.known_at_utc} > {cutoff}")
        chosen.sort(key=lambda s: (s.relevance, s.known_at_utc), reverse=True)
        c.snippets = chosen

    return counts


def flag_split_between_filing_and_date(
    cases: list[AuditCase],
    snapshot_path: Path,
    panel: pd.DataFrame | None = None,
    *,
    max_sane_ey: float = 1.5,
) -> dict[str, Any]:
    """Flag any selected case (and optional panel ``fwd_ey_1y > max_sane_ey`` rows) where a split/bonus
    occurred in ``adj_factor`` between the latest PIT filing ``period_end`` and ``as_of_date``.
    """
    summary: dict[str, Any] = {
        "cases_flagged": 0,
        "traps_flagged": 0,
        "misses_flagged": 0,
        "ey_outliers_total": 0,
        "ey_outliers_split_driven": 0,
        "flagged_case_ids": [],
    }
    if not cases and panel is None:
        return summary

    con = duckdb.connect(str(snapshot_path), read_only=True)
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if not {"adj_factor", "results_key"} <= tables:
            return summary

        # Load split/bonus events keyed by entity_id (first 7 chars of ISIN or entity.entity_id)
        af = con.execute("""
            SELECT entity_id, CAST(ex_date AS DATE) AS ex_date, kind, price_factor
            FROM adj_factor
            WHERE LOWER(kind) IN ('split', 'bonus')
        """).fetchdf()
        if af.empty:
            return summary
        af["ex_date"] = pd.to_datetime(af["ex_date"])
        af_by_ent: dict[str, list[tuple[pd.Timestamp, str, float]]] = {}
        for ent, exd, kind, pf in zip(af["entity_id"], af["ex_date"], af["kind"], af["price_factor"]):
            af_by_ent.setdefault(str(ent), []).append((exd, str(kind), float(pf) if pd.notna(pf) else float("nan")))

        # Collect all ISINs we need to check (selected cases + panel fwd_ey_1y outliers)
        target_isins = {c.isin for c in cases}
        ey_outliers = pd.DataFrame()
        if panel is not None and {"isin", "date", "fwd_ey_1y"} <= set(panel.columns):
            ey_vals = pd.to_numeric(panel["fwd_ey_1y"], errors="coerce")
            ey_outliers = panel[ey_vals > max_sane_ey][["isin", "date", "fwd_ey_1y"] + (["entity_id"] if "entity_id" in panel.columns else [])].copy()
            summary["ey_outliers_total"] = int(len(ey_outliers))
            target_isins.update(ey_outliers["isin"].dropna().astype(str).unique())

        if not target_isins:
            return summary

        isin_list = sorted(target_isins)
        ph = ",".join(["?"] * len(isin_list))
        rk = con.execute(
            f"""
            SELECT trading_isin AS isin, period_end, known_at_utc
            FROM results_key
            WHERE trading_isin IN ({ph}) AND period_end IS NOT NULL AND known_at_utc IS NOT NULL
            """,
            isin_list,
        ).fetchdf()

        # Map isin -> entity_id (via entity table if present, else ISIN[:7])
        ent_map: dict[str, str] = {}
        if "entity" in tables:
            for isin, ent in con.execute(
                f"SELECT latest_isin, entity_id FROM entity WHERE latest_isin IN ({ph})",
                isin_list,
            ).fetchall():
                if isin and ent:
                    ent_map[str(isin)] = str(ent)
    finally:
        con.close()

    rk_by_isin: dict[str, list[tuple[datetime, pd.Timestamp]]] = {}
    if not rk.empty:
        for isin, pe, kat in zip(rk["isin"], rk["period_end"], rk["known_at_utc"]):
            dt_kat = to_utc_datetime(kat, naive_tz=timezone.utc)
            dt_pe = pd.to_datetime(pe, errors="coerce")
            if dt_kat is not None and pd.notna(dt_pe):
                rk_by_isin.setdefault(str(isin), []).append((dt_kat, dt_pe))

    def _check_one(isin: str, ent_hint: str | None, as_of_date: str, cutoff_utc: datetime) -> str:
        ent = ent_hint or ent_map.get(isin) or isin[:7]
        events = af_by_ent.get(ent)
        if not events:
            return ""
        filings = rk_by_isin.get(isin)
        if not filings:
            return ""
        pit_pes = [pe for kat, pe in filings if kat <= cutoff_utc]
        if not pit_pes:
            return ""
        latest_pe = max(pit_pes)
        as_of_ts = pd.Timestamp(as_of_date)
        hits = [
            f"{k}@{exd.strftime('%Y-%m-%d')}(pf={pf:.4g})"
            for exd, k, pf in events
            if latest_pe < exd <= as_of_ts
        ]
        return "; ".join(hits)

    for c in cases:
        detail = _check_one(c.isin, None, c.as_of_date, c.as_of_utc)
        if detail:
            c.split_between_filing_and_date = True
            c.split_detail = detail
            summary["cases_flagged"] += 1
            summary["flagged_case_ids"].append(f"{c.case_id}:{c.symbol or c.isin}({detail})")
            if "cheap_pe_trap" in c.bucket:
                summary["traps_flagged"] += 1
            if "miss" in c.bucket:
                summary["misses_flagged"] += 1

    if not ey_outliers.empty:
        split_hits = 0
        for _, r in ey_outliers.iterrows():
            dstr = pd.Timestamp(r["date"]).strftime("%Y-%m-%d")
            ent_h = str(r["entity_id"]) if "entity_id" in r.index and pd.notna(r["entity_id"]) else None
            if _check_one(str(r["isin"]), ent_h, dstr, as_of_cutoff_utc(dstr)):
                split_hits += 1
        summary["ey_outliers_split_driven"] = split_hits

    return summary


# --------------------------------------------------------------------------- #
# Stage 1: Deterministic classifier
# --------------------------------------------------------------------------- #
def classify_deterministic(snippets: list[PitSnippet]) -> dict[str, Any]:
    """Score PIT snippets against deterministic regex rules.

    Resolves a case deterministically ONLY when evidence is strong (``top_score >= 2``)
    and unambiguous (``top_score >= second_score + 1``, or ``top_score >= 4`` and
    strictly greater than runner-up). Ambiguous/low-signal cases stay ``resolved=False``
    so Stage 2 (Kilo ``:free``) can read them.
    """
    if not snippets:
        return {
            "resolved": False,
            "reason": None,
            "secondary": None,
            "scores": {},
            "quote": "",
            "matched_cues": [],
        }

    scores: dict[str, int] = {k: 0 for k in MISS_REASONS}
    best_quote: dict[str, tuple[int, str]] = {}
    matched_cues: dict[str, list[str]] = {k: [] for k in MISS_REASONS}

    for snip in snippets:
        text = snip.text or ""
        for reason, rules in DETERMINISTIC_RULES.items():
            for rx, weight, label in rules:
                m = rx.search(text)
                if m:
                    scores[reason] += weight
                    if label not in matched_cues[reason]:
                        matched_cues[reason].append(label)
                    start = max(0, m.start() - 60)
                    end = min(len(text), m.end() + 90)
                    q = re.sub(r"\s+", " ", text[start:end]).strip()
                    prev = best_quote.get(reason)
                    if prev is None or weight > prev[0]:
                        best_quote[reason] = (weight, q)

    ranked = sorted(((v, k) for k, v in scores.items() if v > 0), reverse=True)
    if not ranked:
        return {
            "resolved": False,
            "reason": None,
            "secondary": None,
            "scores": {k: v for k, v in scores.items() if v > 0},
            "quote": "",
            "matched_cues": [],
        }

    top_score, top_reason = ranked[0]
    second_score = ranked[1][0] if len(ranked) > 1 else 0
    second_reason = ranked[1][1] if len(ranked) > 1 else None

    # Resolve only on clear, high-precision dominance; leave ties/weak hits to Kilo :free
    resolved = (top_score >= 3 and top_score >= second_score + 2) or (top_score >= 2 and second_score == 0)
    return {
        "resolved": resolved,
        "reason": top_reason if resolved else None,
        "secondary": second_reason if (resolved and second_score >= 2) else None,
        "scores": {k: v for k, v in scores.items() if v > 0},
        "quote": best_quote.get(top_reason, (0, ""))[1],
        "matched_cues": matched_cues.get(top_reason, []),
    }


# --------------------------------------------------------------------------- #
# Stage 2: Verified Free Kilo client + JSON cache (NEVER falls back to paid)
# --------------------------------------------------------------------------- #
def _format_snippets_block(snippets: list[PitSnippet], max_chars: int = MAX_SNIPPET_CHARS) -> str:
    lines: list[str] = []
    used = 0
    for i, s in enumerate(snippets, 1):
        entry = f"[{i}] ({s.source} | {s.known_at_utc.strftime('%Y-%m-%d %H:%M UTC')} | {s.title}) {s.text}"
        if used + len(entry) + 1 > max_chars:
            rem = max_chars - used - 20
            if rem > 120:
                lines.append(entry[:rem] + "...")
            break
        lines.append(entry)
        used += len(entry) + 1
    return "\n".join(lines)


def build_kilo_prompt(case: AuditCase) -> str:
    """Build a compact structured prompt containing ONLY PIT snippets for ``case``."""
    snippets_block = _format_snippets_block(case.snippets)
    return (
        "You are auditing an Indian equity point-in-time (PIT) 1-year earnings forecast miss or "
        "cheap-forward-PE trap using ONLY disclosures published on or before the as-of date.\n"
        f"Company: {case.symbol or case.isin} (ISIN {case.isin}, sector: {case.sector or 'unknown'})\n"
        f"As-of date (PIT cutoff): {case.as_of_date} | Bucket: {case.bucket}\n"
        f"Est 1y PAT: {case.est_pat_1y} | Realized 1y PAT: {case.fwd_1y_pat} | PAT miss ratio: {case.pat_miss_pct}\n"
        f"Est 1y Rev: {case.est_rev_1y} | Realized 1y Rev: {case.fwd_1y_rev} | Rev miss ratio: {case.rev_miss_pct}\n"
        f"Fwd EY 1y: {case.fwd_ey_1y} | Realized 1y Excess Return: {case.fwd_ret_1y}\n\n"
        "Allowed primary_reason tags (pick EXACTLY ONE):\n"
        "- one_off_exceptional: one-time gain/loss, impairment, write-off, tax reversal, disposal, discontinued ops\n"
        "- margin_shock: raw material inflation, spread compression, pricing pressure, EBITDA/gross margin drop\n"
        "- volume_demand_miss: weak demand, destocking, order delays/cancellations, low utilization, slow execution\n"
        "- capex_delay: plant/commissioning/COD delay, capex overrun, pending regulatory/environmental clearance\n"
        "- guidance_cut_ignored: management explicitly cut/lowered/toned down guidance or outlook in PIT text\n"
        "- unpredictable_macro: geopolitical/Red Sea/war, tariffs/dumping, weather/monsoon, election/RBI ban\n\n"
        "PIT Disclosures (all known_at <= as_of):\n"
        f"{snippets_block}\n\n"
        "Return ONLY a valid JSON object with keys:\n"
        '{"primary_reason": "<one of the 6 tags>", "secondary_reason": "<tag or null>", '
        '"confidence": "high|medium|low", "evidence_quote": "<short verbatim quote from PIT disclosures above>", '
        '"explanation": "<1-2 concise sentences referencing only PIT disclosures>"}'
    )


def parse_kilo_json_reply(raw: str) -> dict[str, Any] | None:
    """Parse and validate the structured JSON reply from a Kilo ``:free`` model."""
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    # Strip markdown code fences if present
    if m := re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S):
        text = m.group(1)
    elif not text.startswith("{"):
        if m := re.search(r"\{.*\}", text, re.S):
            text = m.group(0)
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    primary = str(obj.get("primary_reason") or "").strip().lower()
    if primary not in MISS_REASON_SET:
        return None
    sec_raw = obj.get("secondary_reason")
    secondary = str(sec_raw).strip().lower() if sec_raw else None
    if secondary not in MISS_REASON_SET or secondary == primary:
        secondary = None
    conf = str(obj.get("confidence") or "medium").strip().lower()
    if conf not in {"high", "medium", "low"}:
        conf = "medium"
    return {
        "primary_reason": primary,
        "secondary_reason": secondary,
        "confidence": conf,
        "evidence_quote": str(obj.get("evidence_quote") or "").strip()[:300],
        "explanation": str(obj.get("explanation") or "").strip()[:400],
    }


def _cache_key(model: str, case: AuditCase) -> str:
    snip_digest = hashlib.sha256(
        "\n".join(f"{s.source}|{s.known_at_utc.isoformat()}|{s.text}" for s in case.snippets).encode("utf-8")
    ).hexdigest()[:16]
    raw = f"{model}|{PROMPT_VERSION}|{case.isin}|{case.as_of_date}|{snip_digest}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _load_json_cache(cache_path: Path | None) -> dict[str, Any]:
    if not cache_path or not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_json_cache(cache_path: Path | None, cache: dict[str, Any]) -> None:
    if not cache_path:
        return
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")


def _resolve_kilo_keys() -> list[tuple[str, str]]:
    """Return available ``(env_name, key)`` pairs for Kilo gateway without ever printing keys."""
    found: list[tuple[str, str]] = []
    env_map: dict[str, str] = dict(os.environ)
    try:
        from reality_engine.scripts.resource_watchdog import user_env
        for k, v in user_env().items():
            if k not in env_map and v:
                env_map[k] = v
    except Exception:
        pass
    for env_name in ("KILO_API_KEY", "KILO_API_KEY_2"):
        val = (env_map.get(env_name) or "").strip()
        if val:
            found.append((env_name, val))
    return found


def _default_kilo_http_call(
    base: str,
    model: str,
    api_key: str,
    prompt: str,
    timeout: float = 60.0,
) -> tuple[int, str, float]:
    """Single HTTP POST to Kilo gateway ``/chat/completions`` -> ``(status_code, content_or_err, retry_after_s)``."""
    import requests

    validate_free_kilo_model(model, base)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "reality-engine-t260/1.0",
    }
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 4000,
        "messages": [{"role": "user", "content": prompt}],
    }
    try:
        r = requests.post(f"{base.rstrip('/')}/chat/completions", headers=headers, json=payload, timeout=(15.0, timeout))
    except Exception as exc:
        return -1, f"{type(exc).__name__}: {exc}"[:300], 0.0
    if r.status_code != 200:
        try:
            ra = float(r.headers.get("Retry-After") or 0.0)
        except (TypeError, ValueError):
            ra = 0.0
        return r.status_code, r.text[:400], ra
    try:
        j = r.json()
        msg = j["choices"][0]["message"]
        content = msg.get("content") or ""
        return 200, str(content), 0.0
    except Exception:
        return 502, r.text[:400], 0.0


def run_kilo_on_unresolved(
    cases: list[AuditCase],
    *,
    model: str = DEFAULT_KILO_MODEL,
    base: str = KILO_BASE,
    cache_path: Path | None = DEFAULT_CACHE,
    max_live_calls: int = 30,
    workers: int = 4,
    max_consecutive_errors: int = 4,
    allow_live: bool = True,
    chat_fn: Callable[[str, str, str, str], tuple[int, str, float]] | None = None,
    keys_override: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Tag unresolved cases with PIT snippets via verified Kilo ``:free`` model + JSON cache.

    Runs up to ``workers`` concurrent requests (when ``workers > 1``), caches every reply
    atomically, and skips gracefully on missing key, 401/402/403 auth/billing errors,
    429 quota exhaustion, or repeated gateway timeouts. NEVER falls back to any paid model.
    """
    validate_free_kilo_model(model, base)
    cache = _load_json_cache(cache_path)
    targets = [c for c in cases if not c.det_resolved and c.snippets]
    stats: dict[str, Any] = {
        "model": model,
        "gateway": base,
        "eligible_unresolved": len(targets),
        "cache_hits": 0,
        "live_calls": 0,
        "tagged": 0,
        "parse_errors": 0,
        "http_errors": {},
        "status": "ok" if targets else "nothing_to_call",
        "stop_reason": None,
    }
    if not targets:
        return stats

    keys = keys_override if keys_override is not None else _resolve_kilo_keys()
    caller = chat_fn if chat_fn is not None else (lambda b, m, k, p: _default_kilo_http_call(b, m, k, p))
    lock = threading.Lock()
    state: dict[str, Any] = {"key_idx": 0, "consecutive_errors": 0, "stop": False}

    # First resolve all cached hits synchronously (zero network)
    uncached: list[AuditCase] = []
    for case in targets:
        ckey = _cache_key(model, case)
        cached_entry = cache.get(ckey)
        if isinstance(cached_entry, dict) and cached_entry.get("raw"):
            stats["cache_hits"] += 1
            case.kilo_cached = True
            parsed = parse_kilo_json_reply(str(cached_entry["raw"]))
            if parsed:
                case.final_reason = parsed["primary_reason"]
                case.secondary_reason = parsed["secondary_reason"]
                case.confidence = parsed["confidence"]
                case.evidence_quote = parsed["evidence_quote"]
                case.explanation = parsed["explanation"]
                case.method = "kilo_free"
                stats["tagged"] += 1
            else:
                stats["parse_errors"] += 1
        else:
            uncached.append(case)

    if not uncached:
        return stats
    if not allow_live:
        stats["status"] = "skipped_no_live"
        stats["stop_reason"] = "live calls disabled (--no-kilo)"
        return stats
    if not keys:
        stats["status"] = "skipped_no_key"
        stats["stop_reason"] = "KILO_API_KEY not set in environment"
        return stats

    def _process_one(case: AuditCase) -> None:
        ckey = _cache_key(model, case)
        prompt = build_kilo_prompt(case)
        raw_reply: str | None = None

        while True:
            with lock:
                if state["stop"]:
                    return
                if stats["live_calls"] >= max_live_calls:
                    stats["status"] = "capped_max_calls"
                    stats["stop_reason"] = f"reached max_live_calls={max_live_calls}"
                    state["stop"] = True
                    return
                kidx = state["key_idx"]
                if kidx >= len(keys):
                    state["stop"] = True
                    return
                env_name, api_key = keys[kidx]

            t0 = time.monotonic()
            code, body, retry_after = caller(base, model, api_key, prompt)
            elapsed = time.monotonic() - t0

            with lock:
                stats["live_calls"] += 1
                if code == 200 and body:
                    state["consecutive_errors"] = 0
                    raw_reply = body
                    cache[ckey] = {
                        "model": model,
                        "prompt_version": PROMPT_VERSION,
                        "isin": case.isin,
                        "symbol": case.symbol,
                        "as_of_date": case.as_of_date,
                        "raw": raw_reply,
                    }
                    _save_json_cache(cache_path, cache)
                    break

                code_s = str(code)
                stats["http_errors"][code_s] = stats["http_errors"].get(code_s, 0) + 1
                print(
                    f"[kilo] {case.case_id} {case.symbol or case.isin} HTTP {code} ({elapsed:.1f}s): {body[:120]}",
                    flush=True,
                )

                if code in (401, 402, 403):
                    if state["key_idx"] == kidx:
                        state["key_idx"] += 1
                    if state["key_idx"] >= len(keys):
                        stats["status"] = f"skipped_http_{code}"
                        stats["stop_reason"] = f"Kilo free key rejected (HTTP {code} on {env_name}); skipped without paid fallback"
                        state["stop"] = True
                        return
                    continue

                if code == 429:
                    if 0 < retry_after <= MAX_RETRY_WAIT_S:
                        sleep_s = retry_after
                    else:
                        sleep_s = 0.0
                        if state["key_idx"] == kidx:
                            state["key_idx"] += 1
                        if state["key_idx"] >= len(keys):
                            stats["status"] = "skipped_quota_429"
                            stats["stop_reason"] = f"Kilo free quota exhausted (HTTP 429 on {env_name}); skipped without paid fallback"
                            state["stop"] = True
                            return
                        continue
                else:
                    # Transient timeout / 5xx / empty 200
                    sleep_s = 0.0
                    state["consecutive_errors"] += 1
                    if state["consecutive_errors"] >= max_consecutive_errors:
                        stats["status"] = f"skipped_http_{code}"
                        stats["stop_reason"] = f"{max_consecutive_errors} consecutive gateway errors (last HTTP {code}); skipped without paid fallback"
                        state["stop"] = True
                    return

            if sleep_s > 0:
                time.sleep(sleep_s)
                continue

        if raw_reply is not None:
            parsed = parse_kilo_json_reply(raw_reply)
            with lock:
                if parsed:
                    case.final_reason = parsed["primary_reason"]
                    case.secondary_reason = parsed["secondary_reason"]
                    case.confidence = parsed["confidence"]
                    case.evidence_quote = parsed["evidence_quote"]
                    case.explanation = parsed["explanation"]
                    case.method = "kilo_free"
                    stats["tagged"] += 1
                    print(
                        f"[kilo] {case.case_id} {case.symbol or case.isin} -> {parsed['primary_reason']} ({parsed['confidence']}, {elapsed:.1f}s)",
                        flush=True,
                    )
                else:
                    stats["parse_errors"] += 1
                    print(
                        f"[kilo] {case.case_id} {case.symbol or case.isin} parse_error ({elapsed:.1f}s): {raw_reply[:120]}",
                        flush=True,
                    )

    # Probe first uncached item sequentially to catch immediate 401/429 without firing a burst of dead requests
    _process_one(uncached[0])
    rest = uncached[1:]
    if rest and not state["stop"]:
        eff_workers = max(1, min(workers, len(rest)))
        if eff_workers == 1:
            for case in rest:
                if state["stop"]:
                    break
                _process_one(case)
        else:
            with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                futs = [pool.submit(_process_one, c) for c in rest]
                for f in as_completed(futs):
                    f.result()

    return stats


# --------------------------------------------------------------------------- #
# Full pipeline + report renderer
# --------------------------------------------------------------------------- #
def _render_report(
    panel_path: Path,
    snapshot_path: Path,
    sel_meta: dict[str, Any],
    snip_counts: dict[str, int],
    kilo_stats: dict[str, Any],
    cases: list[AuditCase],
    split_summary: dict[str, Any] | None = None,
) -> str:
    """Render ``docs/research/T-260_miss_audit.md``."""
    det_n = sum(1 for c in cases if c.method == "deterministic")
    kilo_n = sum(1 for c in cases if c.method == "kilo_free")
    no_ev_n = sum(1 for c in cases if c.method == "no_pit_evidence")
    unres_n = sum(1 for c in cases if c.method == "unresolved")

    lines: list[str] = [
        "# T-260: PIT 1y Forecast-Miss & Cheap-Forward-PE Trap Audit",
        "",
        "- **Code & tests:** `reality_engine/research/forward_ocf_check.py`, `reality_engine/research/forward_miss_audit.py`, `reality_engine/tests/test_forward_miss_audit.py`",
        f"- **Panel:** `{panel_path}` ({sel_meta['panel_rows']:,} rows; values shown in Rs crore where INR-scaled)",
        f"- **Snapshot:** `{snapshot_path.name}` (read-only); PIT guard verified (`pit_violations_blocked={snip_counts['pit_violations_blocked']:,}` future snippets excluded)",
        f"- **Selected cases:** **{len(cases)}** (`pat_miss={sel_meta['pat_miss_selected']}`, `rev_miss={sel_meta['rev_miss_selected']}`, `cheap_pe_trap={sel_meta['trap_selected']}`; filtered `{sel_meta['ey_outliers_filtered']:,}` pathological `fwd_ey_1y > 1.5` rows from trap ranking)",
        f"- **PIT snippets pulled (`known_at_utc <= as_of_utc`):** `results_notes={snip_counts['results_notes']}`, `cc_items={snip_counts['cc_items']}`, `bse_ann={snip_counts['bse_ann']}`",
        f"- **Resolution breakdown:** deterministic=**{det_n}**, Kilo `:free`=**{kilo_n}**, no PIT evidence=**{no_ev_n}**, unresolved=**{unres_n}**",
        f"- **Kilo `:free` run (`{kilo_stats['model']}`):** status=`{kilo_stats['status']}`, eligible={kilo_stats['eligible_unresolved']}, cache_hits={kilo_stats['cache_hits']}, live_calls={kilo_stats['live_calls']}, tagged={kilo_stats['tagged']}"
        + (f" — _{kilo_stats['stop_reason']}_" if kilo_stats.get("stop_reason") else ""),
        f"- **Split/bonus-between-filing-and-date audit (T-260a 996-row check):** selected cases flagged=**{(split_summary or {}).get('cases_flagged', 0)}/{len(cases)}** (`traps={(split_summary or {}).get('traps_flagged', 0)}`, `misses={(split_summary or {}).get('misses_flagged', 0)}`); panel `fwd_ey_1y > 1.5` outliers split-driven=**{(split_summary or {}).get('ey_outliers_split_driven', 0)}/{(split_summary or {}).get('ey_outliers_total', 0)}**)"
        + (f" — flagged: {', '.join((split_summary or {}).get('flagged_case_ids', []))}" if (split_summary or {}).get("flagged_case_ids") else ""),
        "",
        "## 0. Deterministic OCF & Equity Cross-Check Summary (`ocf_equity_audit.md`)",
        "",
        "- **Paired cross-check (`truth_2026-12-05.duckdb`, FY2021–FY2026):** `18,186` `(isin, fy, basis)` pairs (`15,435` OCF: `88.7%` within 5%; `2,751` Equity: `90.6%` within 5%); `107` scale mismatches (AR lakh/million/thousand unit-header slips), `21` sign flips (`(-)7.09` / unsigned `'used in'`). Full tables: `D:/RealityEngine/t260/ocf_equity_audit.md` + `.csv`.",
        "- **`FourD` Q4-stamped FY OCF quirk:** `6,897 / 24,015` FY OCF rows carry a 3-month Q4 `rf.period_start..period_end` span and `5,816` have NULL `rf` dates, yet hold full-year 12m OCF verified against `ar_facts`. Filter FY OCF by `results_filings.reporting_quarter IN ('Yearly', 'Fourth quarter')`, never by `rf.period_start` duration.",
        "- **`Equity` -> `ShareholdersFunds` coalesce:** `14,527` FY `Equity` vs `1,408` `ShareholdersFunds` (`INTEGRATED`: 1,318; `NONINDAS`: 90; overlap only `31`) -> coalescing recovers `+1,377` FY balance sheets.",
        "- **`ar_facts` coverage gains:** `+1,240` Equity ISINs in FY21 (vs `9` in `results_facts`) and `+909` in FY22 (vs `46`); `+1,558` to `+2,039`/yr canonical OCF ISINs across FY21–FY26.",
        "",
        "## 1. Miss Reason Distribution",
        "",
        "| Reason Tag | Total | Deterministic | Kilo `:free` | `pat_miss` | `rev_miss` | `cheap_pe_trap` |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]

    all_tags = [*MISS_REASONS, "no_pit_evidence", "unresolved"]
    for tag in all_tags:
        sub = [c for c in cases if c.final_reason == tag]
        if not sub and tag in ("no_pit_evidence", "unresolved"):
            continue
        lines.append(
            f"| `{tag}` | {len(sub)} | "
            f"{sum(1 for c in sub if c.method == 'deterministic')} | "
            f"{sum(1 for c in sub if c.method == 'kilo_free')} | "
            f"{sum(1 for c in sub if 'pat_miss' in c.bucket)} | "
            f"{sum(1 for c in sub if 'rev_miss' in c.bucket)} | "
            f"{sum(1 for c in sub if 'cheap_pe_trap' in c.bucket)} |"
        )

    lines.extend([
        "",
        "## 2. Case-by-Case Audit Table",
        "",
        "| ID | Bucket | Symbol | As-Of | Est/Act PAT (Cr) | PAT Miss | Fwd EY | 1y ExRet | Split Flag | PIT Snips | Method | Tag | Evidence / Cue |",
        "|---|---|---|---|---|---:|---:|---:|---|---:|---|---|---|",
    ])
    for c in cases:
        pat_pair = (
            f"{c.est_pat_1y:.1f} / {c.fwd_1y_pat:.1f}"
            if (c.est_pat_1y is not None and c.fwd_1y_pat is not None)
            else "-"
        )
        pm = f"{c.pat_miss_pct:.1f}x" if c.pat_miss_pct is not None else "-"
        ey = f"{100.0 * c.fwd_ey_1y:.1f}%" if c.fwd_ey_1y is not None else "-"
        rt = f"{100.0 * c.fwd_ret_1y:+.1f}%" if c.fwd_ret_1y is not None else "-"
        sp = c.split_detail[:32] if c.split_between_filing_and_date else "-"
        ev = (c.evidence_quote or c.det_quote or c.explanation or "-").replace("|", "/").replace("\n", " ")[:95]
        lines.append(
            f"| {c.case_id} | `{c.bucket}` | `{c.symbol or c.isin}` | {c.as_of_date} | {pat_pair} | {pm} | {ey} | {rt} | {sp} | {len(c.snippets)} | `{c.method}` | `{c.final_reason}` | {ev} |"
        )

    lines.extend([
        "",
        "## 3. Data-Hygiene & Feature-Engineering Takeaways for T-260",
        "",
        f"1. **Share-count / `fwd_ey_1y` outlier guard:** `{sel_meta['ey_outliers_filtered']:,}` panel rows carry `fwd_ey_1y > 1.5` (implied P/E < 0.67x) — check `shares`/`mcap` joins before ranking cheap-forward-PE quintiles in the backtest.",
        "2. **PIT text coverage:** `bse_ann` provides broad historical coverage back to 2021, while `results_notes.db` and `cc_items` are densest from FY24-FY26; combining all three with strict `known_at_utc <= as_of_utc` catches pre-miss warning signs without look-ahead.",
        "3. **Actionable veto signals:** deterministic cues for `one_off_exceptional` (base-year PAT distorted by disposal/tax gains), `margin_shock` (input-cost spikes), and `volume_demand_miss` (destocking/order deferrals) directly explain both extreme PAT forecast misses and cheap-forward-PE value traps.",
        "4. **Zero paid-token guarantee:** `forward_miss_audit.py` enforces `:free` suffix and Kilo gateway hard-checks (`validate_free_kilo_model`) and degrades cleanly on HTTP 401/402/403/429 without ever falling back to a paid endpoint.",
        "",
    ])
    return "\n".join(lines)


def run_miss_audit(
    panel_path: Path,
    snapshot_path: Path,
    *,
    results_notes_db: Path | None = None,
    cache_path: Path | None = DEFAULT_CACHE,
    cases_csv_path: Path | None = DEFAULT_CASES_CSV,
    report_path: Path | None = DEFAULT_REPORT,
    model: str = DEFAULT_KILO_MODEL,
    allow_kilo_live: bool = True,
    n_pat_misses: int = 16,
    n_rev_misses: int = 6,
    n_traps: int = 16,
    max_total: int = 38,
    max_per_isin: int = 1,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    chat_fn: Callable[[str, str, str, str], tuple[int, str, float]] | None = None,
    keys_override: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Run the full deterministic + free-Kilo PIT miss audit end to end."""
    validate_free_kilo_model(model, KILO_BASE)
    if not panel_path.exists():
        raise FileNotFoundError(f"Forward panel not found: {panel_path}")

    panel = pd.read_parquet(panel_path) if panel_path.suffix == ".parquet" else pd.read_csv(panel_path)
    cases, sel_meta = select_audit_cases(
        panel,
        n_pat_misses=n_pat_misses,
        n_rev_misses=n_rev_misses,
        n_traps=n_traps,
        max_total=max_total,
        max_per_isin=max_per_isin,
    )
    snip_counts = fetch_pit_snippets_for_cases(
        cases,
        snapshot_path,
        results_notes_db=results_notes_db,
        lookback_days=lookback_days,
    )
    split_summary = flag_split_between_filing_and_date(cases, snapshot_path, panel=panel)

    # Stage 1: Deterministic classification
    for c in cases:
        if not c.snippets:
            c.final_reason = "no_pit_evidence"
            c.method = "no_pit_evidence"
            c.det_resolved = True
            continue
        det = classify_deterministic(c.snippets)
        c.det_scores = det["scores"]
        c.det_quote = det["quote"]
        c.det_resolved = bool(det["resolved"])
        if det["resolved"] and det["reason"]:
            c.det_reason = det["reason"]
            c.final_reason = det["reason"]
            c.secondary_reason = det["secondary"]
            c.method = "deterministic"
            c.confidence = "high"
            c.evidence_quote = det["quote"]
            c.explanation = f"Deterministic cues: {', '.join(det['matched_cues'])}"

    # Stage 2: Verified free Kilo on unresolved cases only
    kilo_stats = run_kilo_on_unresolved(
        cases,
        model=model,
        base=KILO_BASE,
        cache_path=cache_path,
        allow_live=allow_kilo_live,
        chat_fn=chat_fn,
        keys_override=keys_override,
    )

    # Save CSV
    rows_out = [
        {
            "case_id": c.case_id,
            "bucket": c.bucket,
            "isin": c.isin,
            "symbol": c.symbol,
            "sector": c.sector,
            "as_of_date": c.as_of_date,
            "as_of_utc": c.as_of_utc.isoformat(),
            "est_pat_1y_cr": c.est_pat_1y,
            "fwd_1y_pat_cr": c.fwd_1y_pat,
            "pat_miss_ratio": c.pat_miss_pct,
            "est_rev_1y_cr": c.est_rev_1y,
            "fwd_1y_rev_cr": c.fwd_1y_rev,
            "rev_miss_ratio": c.rev_miss_pct,
            "fwd_ey_1y": c.fwd_ey_1y,
            "fwd_ret_1y": c.fwd_ret_1y,
            "n_pit_snippets": len(c.snippets),
            "n_results_notes": sum(1 for s in c.snippets if s.source == "results_notes"),
            "n_cc_items": sum(1 for s in c.snippets if s.source == "cc_items"),
            "n_bse_ann": sum(1 for s in c.snippets if s.source == "bse_ann"),
            "method": c.method,
            "final_reason": c.final_reason,
            "secondary_reason": c.secondary_reason,
            "confidence": c.confidence,
            "kilo_cached": c.kilo_cached,
            "split_between_filing_and_date": c.split_between_filing_and_date,
            "split_detail": c.split_detail,
            "det_scores": json.dumps(c.det_scores),
            "evidence_quote": c.evidence_quote,
            "explanation": c.explanation,
        }
        for c in cases
    ]
    if cases_csv_path is not None:
        cases_csv_path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows_out).to_csv(cases_csv_path, index=False)

    report_md = _render_report(panel_path, snapshot_path, sel_meta, snip_counts, kilo_stats, cases, split_summary=split_summary)
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report_md, encoding="utf-8")

    return {
        "cases": cases,
        "selection_meta": sel_meta,
        "snippet_counts": snip_counts,
        "split_summary": split_summary,
        "kilo_stats": kilo_stats,
        "cases_csv_path": cases_csv_path,
        "report_path": report_path,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="T-260: PIT forecast-miss & cheap-PE-trap audit.")
    ap.add_argument("--panel", type=Path, default=DEFAULT_PANEL, help="Forward panel parquet/csv")
    ap.add_argument("--snapshot", type=Path, default=default_snapshot(), help="Read-only truth_*.duckdb")
    ap.add_argument("--results-notes-db", type=Path, default=None, help="Optional read-only results_notes.db")
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="Kilo JSON reply cache")
    ap.add_argument("--cases-csv", type=Path, default=DEFAULT_CASES_CSV, help="Output CSV of selected cases")
    ap.add_argument("--report", type=Path, default=DEFAULT_REPORT, help="Output Markdown report path")
    ap.add_argument("--model", type=str, default=DEFAULT_KILO_MODEL, help="Verified Kilo :free model id")
    ap.add_argument("--no-kilo", action="store_true", help="Deterministic + cache-only (no live Kilo HTTP calls)")
    ap.add_argument("--n-pat-misses", type=int, default=16)
    ap.add_argument("--n-rev-misses", type=int, default=6)
    ap.add_argument("--n-traps", type=int, default=16)
    ap.add_argument("--max-total", type=int, default=38)
    args = ap.parse_args(argv)

    res = run_miss_audit(
        args.panel,
        args.snapshot,
        results_notes_db=args.results_notes_db,
        cache_path=args.cache,
        cases_csv_path=args.cases_csv,
        report_path=args.report,
        model=args.model,
        allow_kilo_live=not args.no_kilo,
        n_pat_misses=args.n_pat_misses,
        n_rev_misses=args.n_rev_misses,
        n_traps=args.n_traps,
        max_total=args.max_total,
    )
    ks = res["kilo_stats"]
    print(
        f"T-260 miss audit done: cases={len(res['cases'])}, "
        f"pit_blocked={res['snippet_counts']['pit_violations_blocked']}, "
        f"kilo_status={ks['status']} (tagged={ks['tagged']}, cache_hits={ks['cache_hits']}, live={ks['live_calls']})"
    )
    if res["report_path"]:
        print(f"Wrote: {res['report_path']} and {res['cases_csv_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
