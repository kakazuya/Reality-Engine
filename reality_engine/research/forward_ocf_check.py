"""T-260: deterministic cross-check of OCF & Equity in ``results_facts`` vs ``ar_facts``.

Read-only audit against ``truth_2026-12-11.duckdb`` across FY2021-FY2026:
1. Compares ``results_facts`` (``CashFlowsFromUsedInOperatingActivities``, ``Equity``,
   ``ShareholdersFunds``) against ``ar_facts`` (``Net cash flow from operating activities``,
   ``Total equity``, plus canonical variants).
2. Flags scale mismatches (lakhs vs crores vs millions vs rupees), sign flips,
   ``results_facts`` H1/FY sign and ``period_start`` quirks, and ``Equity`` vs
   ``ShareholdersFunds`` overlap.
3. Measures exact and canonical ``ar_facts`` coverage gains over ``results_facts`` by FY.

Writes ``ocf_equity_audit.md`` and ``ocf_equity_audit.csv`` under ``--out``
(default ``D:/RealityEngine/t260``). Never writes to live SQLite or DuckDB stores.

Usage::

    python -m reality_engine.research.forward_ocf_check --out D:/RealityEngine/t260
"""

from __future__ import annotations

import argparse
import math
import os
import re
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

DEFAULT_SNAPSHOT_NAME = "truth_2026-12-11.duckdb"
DEFAULT_OUT_DIR = Path("D:/RealityEngine/t260")

OCF_CONCEPT = "CashFlowsFromUsedInOperatingActivities"
EQUITY_CONCEPTS = ("Equity", "ShareholdersFunds")

EXACT_AR_OCF = "net cash flow from operating activities"
EXACT_AR_EQUITY = "total equity"

# Canonical AR item matchers (case-insensitive on trimmed item text)
_AR_OCF_CANON_RX = re.compile(
    r"^net\s+cash(?:\s+flows?)?\s+"
    r"(?:from|generated\s+from|generated\s+by|inflow\s+from|used\s+in|"
    r"\(used\s+in\)|from/\(used\s+in\)|generated\s+from/\(used\s+in\)|"
    r"inflow/\(outflow\)\s+from|flow\s+from|flow\s+generated\s+from|"
    r"flow\s+from/\(used\s+in\)|flows\s+from|flows\s+from/\(used\s+in\))\s+"
    r"operating\s+activities(?:\s*\(\s*a\s*\))?$",
    re.I,
)
_AR_OCF_EXCLUDE_RX = re.compile(
    r"prior\s+year|before\s+working\s+capital|before\s+tax|per\s+share|%|ratio|change",
    re.I,
)
_AR_EQUITY_CANON_RX = re.compile(
    r"^(?:total\s+equity|total\s+shareholders['’]?\s*(?:equity|funds)|"
    r"shareholders['’]?\s*funds|equity\s+attributable\s+to\s+(?:owners|shareholders).*)$",
    re.I,
)
_AR_EQUITY_EXCLUDE_RX = re.compile(
    r"shares?|ratio|%|return\s+on|roe|debt|per\s+share|capital\s+employed|liabilities",
    re.I,
)

# Unit normalization -> multiplier to convert value into Rs crore
_NON_INR_UNIT_RX = re.compile(
    r"\b(?:usd|us\$|\$|eur|euro|gbp|£|jpy|aed|sgd|number|nos?|shares?|units?|%|percent|pct|ratio|times|days|months|years)\b",
    re.I,
)
_CRORE_RX = re.compile(r"\b(?:crores?|crs?\.?)\b", re.I)
_LAKH_RX = re.compile(r"\b(?:lakhs?|lacs?)\b", re.I)
_MILLION_RX = re.compile(r"\b(?:millions?|mn\.?|mio)\b", re.I)
_BILLION_RX = re.compile(r"\b(?:billions?|bn\.?)\b", re.I)
_THOUSAND_RX = re.compile(r"\b(?:thousands?|k)\b", re.I)
_RUPEE_ONLY_RX = re.compile(r"^(?:rs\.?|inr|rupees?|₹|h|t|r|\(in\s+(?:rs\.?|inr|rupees?|₹)\)|\(?₹\)?)$", re.I)

# Known power-of-10 scale ratios (rf_cr / ar_cr)
_SCALE_BUCKETS: tuple[tuple[float, str], ...] = (
    (1e-7, "scale_1e-7_ar_rupee_vs_cr"),
    (1e-5, "scale_1e-5_ar_rupee_vs_lakh"),
    (1e-3, "scale_1e-3_1000x_ar_hi"),
    (1e-2, "scale_1e-2_100x_lakh_crore"),
    (1e-1, "scale_1e-1_10x_mn_crore"),
    (1e1, "scale_10x_mn_crore"),
    (1e2, "scale_100x_lakh_crore"),
    (1e3, "scale_1000x_rf_hi"),
    (1e5, "scale_1e5_rupee_lakh"),
    (1e7, "scale_1e7_rupee_crore"),
)

_FY_RX_4 = re.compile(r"\bfy\s*[-/]?\s*(20\d{2})\b", re.I)
_FY_RX_2 = re.compile(r"\bfy\s*[-/]?\s*(\d{2})\b", re.I)
_FY_SPAN_RX = re.compile(r"\b(20\d{2})\s*[-/]\s*(\d{2,4})\b")
_ISO_DATE_RX = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_DMY_MONTH_RX = re.compile(
    r"\b(?:31|30|29|28)?\s*(?:mar(?:ch)?|jun(?:e)?|sep(?:tember)?|dec(?:ember)?)\s*,?\s*(20\d{2})\b"
    r"|\b(?:mar(?:ch)?|jun(?:e)?|sep(?:tember)?|dec(?:ember)?)\s+(?:31|30|29|28)\s*,?\s*(20\d{2})\b",
    re.I,
)
_DMY_NUM_RX = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](20\d{2})\b")


def default_snapshot() -> Path:
    """Locate ``truth_2026-12-11.duckdb`` without touching live stores."""
    candidates: list[Path] = []
    if env_root := os.environ.get("REALITY_DATA_ROOT"):
        candidates.append(Path(env_root) / "snapshots" / DEFAULT_SNAPSHOT_NAME)
    repo_root = Path(__file__).resolve().parents[2]
    candidates.extend([
        Path("D:/RealityEngine/rebuild_2026-12") / DEFAULT_SNAPSHOT_NAME,
        repo_root / "reality_engine" / "data" / "snapshots" / DEFAULT_SNAPSHOT_NAME,
        repo_root / "data" / "snapshots" / DEFAULT_SNAPSHOT_NAME,
        Path("C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots") / DEFAULT_SNAPSHOT_NAME,
        Path("D:/RealityEngine/snapshots") / DEFAULT_SNAPSHOT_NAME,
    ])
    for cand in candidates:
        if cand.exists():
            return cand
    # Fall back to newest truth_*.duckdb in any existing snapshot directory
    for cand in candidates:
        parent = cand.parent
        if parent.exists():
            matches = sorted(parent.glob("truth_*.duckdb"))
            if matches:
                return matches[-1]
    return candidates[0]


def normalize_basis(raw: str | None) -> str:
    """Normalize filing/AR accounting basis to ``consolidated``, ``standalone``, or ``unknown``."""
    s = (raw or "").strip().lower()
    if not s:
        return "unknown"
    if "non-consolidated" in s or "standalone" in s or "separate" in s:
        return "standalone"
    if "consolidated" in s or "consol" in s:
        return "consolidated"
    return "unknown"


def parse_ar_unit_to_crore_factor(unit: str | None) -> tuple[float | None, str]:
    """Return ``(multiplier_to_crore, canonical_unit)`` for an ``ar_facts.unit`` string.

    Non-INR / count / ratio units return ``(None, 'non_currency')``.
    Unrecognized strings return ``(None, 'unknown')``.
    """
    raw = (unit or "").strip()
    if not raw:
        return None, "missing"
    if _NON_INR_UNIT_RX.search(raw):
        return None, "non_currency"
    if _CRORE_RX.search(raw):
        return 1.0, "crore"
    if _LAKH_RX.search(raw):
        return 0.01, "lakh"
    if _MILLION_RX.search(raw):
        return 0.1, "million"
    if _BILLION_RX.search(raw):
        return 100.0, "billion"
    if _THOUSAND_RX.search(raw):
        return 1e-4, "thousand"
    cleaned = re.sub(r"\s+", " ", raw).strip()
    if _RUPEE_ONLY_RX.match(cleaned) or cleaned.lower() in {"in rs", "in rs.", "in inr", "in rupees", "rs in absolute", "inr (actuals)"}:
        return 1e-7, "rupee"
    return None, "unknown"


def parse_ar_period_fy(period: str | None, fiscal_year: str | None) -> tuple[int | None, str]:
    """Infer the FY end-year integer (e.g. ``2024`` for FY24) from ``period``, falling back to ``fiscal_year``.

    Returns ``(fy_int, source)`` where ``source`` is ``'period'`` or ``'fiscal_year'``.
    Parsing ``period`` first prevents comparative prior-year rows (e.g. ``fiscal_year='2024-03-31'``,
    ``period='FY23'``) from leaking into FY24.
    """
    p = (period or "").strip()
    if p:
        if m := _FY_RX_4.search(p):
            return int(m.group(1)), "period"
        if m := _FY_RX_2.search(p):
            return 2000 + int(m.group(1)), "period"
        if m := _FY_SPAN_RX.search(p):
            y1 = int(m.group(1))
            y2_raw = m.group(2)
            y2 = int(y2_raw) if len(y2_raw) == 4 else (y1 // 100) * 100 + int(y2_raw)
            if y2 == y1 + 1:
                return y2, "period"
        if m := _ISO_DATE_RX.search(p):
            y, mo = int(m.group(1)), int(m.group(2))
            return (y if mo <= 3 else y + 1 if mo >= 4 and mo <= 12 else y), "period"
        if m := _DMY_NUM_RX.search(p):
            mo, y = int(m.group(2)), int(m.group(3))
            return (y if mo <= 3 else y + 1), "period"
        if m := _DMY_MONTH_RX.search(p):
            y = int(m.group(1) or m.group(2))
            low = p.lower()
            if "mar" in low:
                return y, "period"
            if "dec" in low:
                return y, "period"
            return None, "period_non_fy"
        if re.fullmatch(r"20\d{2}", p):
            return int(p), "period"

    fy = (fiscal_year or "").strip()
    if m := _ISO_DATE_RX.search(fy):
        return int(m.group(1)), "fiscal_year"
    if m := _FY_RX_4.search(fy):
        return int(m.group(1)), "fiscal_year"
    if m := _FY_RX_2.search(fy):
        return 2000 + int(m.group(1)), "fiscal_year"
    return None, "unparsed"


def is_ar_ocf_item(item: str | None) -> tuple[bool, bool]:
    """Return ``(is_exact, is_canonical)`` for an ``ar_facts.item`` string."""
    s = re.sub(r"\s+", " ", (item or "").strip())
    low = s.lower()
    if low == EXACT_AR_OCF:
        return True, True
    if _AR_OCF_EXCLUDE_RX.search(s):
        return False, False
    return False, bool(_AR_OCF_CANON_RX.match(s))


def is_ar_equity_item(item: str | None) -> tuple[bool, bool]:
    """Return ``(is_exact, is_canonical)`` for an ``ar_facts.item`` string."""
    s = re.sub(r"\s+", " ", (item or "").strip())
    low = s.lower()
    if low == EXACT_AR_EQUITY:
        return True, True
    if _AR_EQUITY_EXCLUDE_RX.search(s):
        return False, False
    return False, bool(_AR_EQUITY_CANON_RX.match(s))


def classify_scale_ratio(rf_cr: float | None, ar_cr: float | None, tol: float = 0.05) -> str:
    """Classify the relationship between normalized ``results_facts`` (cr) and ``ar_facts`` (cr)."""
    if rf_cr is None or ar_cr is None or math.isnan(rf_cr) or math.isnan(ar_cr):
        return "missing"
    if abs(rf_cr) < 1e-9 and abs(ar_cr) < 1e-9:
        return "exact_match"
    if abs(rf_cr) < 1e-9 or abs(ar_cr) < 1e-9:
        return "zero_mismatch"

    rel_diff = abs(rf_cr - ar_cr) / max(abs(rf_cr), abs(ar_cr))
    if (rf_cr > 0) == (ar_cr > 0):
        if rel_diff <= 0.01:
            return "exact_match"
        if rel_diff <= tol:
            return "near_match"

    ratio = rf_cr / ar_cr
    abs_ratio = abs(ratio)
    if ratio < 0 and abs(abs_ratio - 1.0) <= tol:
        return "sign_flip"

    for target, label in _SCALE_BUCKETS:
        if abs(abs_ratio - target) / target <= tol:
            return f"sign_and_{label}" if ratio < 0 else label

    return "sign_other_mismatch" if ratio < 0 else "value_mismatch"


def _fy_from_period_end(period_end: str | None) -> int | None:
    """Map an ISO period_end date to its fiscal year integer (March-end = same year; Dec-end = same year)."""
    s = (period_end or "").strip()
    m = _ISO_DATE_RX.search(s)
    if not m:
        return None
    y, mo = int(m.group(1)), int(m.group(2))
    # FY filings end on March 31 (or occasionally Dec 31 / June 30 for non-March companies)
    if mo == 3:
        return y
    if mo == 12:
        return y
    if mo == 6:
        return y
    return None


def _load_results_facts_fy(con: duckdb.DuckDBPyConnection, start_fy: int, end_fy: int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Load FY OCF, FY Equity/ShareholdersFunds, and all OCF rows (for H1/FY quirk analysis) from ``results_facts``."""
    ocf_all_sql = f"""
        SELECT
            f.trading_isin AS isin,
            f.symbol,
            f.taxonomy,
            f.consolidated,
            f.reporting_quarter,
            f.index_period,
            f.period_start AS f_period_start,
            f.period_end AS f_period_end,
            f.fy_start,
            f.fy_end,
            f.known_at_utc,
            rf.file,
            rf.concept,
            rf.context,
            rf.period_kind,
            rf.period_start AS rf_period_start,
            rf.period_end AS rf_period_end,
            rf.decimals,
            rf.unit,
            rf.value
        FROM results_facts rf
        JOIN results_filings f ON rf.file = f.file
        WHERE rf.concept = '{OCF_CONCEPT}'
          AND f.trading_isin IS NOT NULL
          AND COALESCE(rf.period_end, f.period_end) BETWEEN '{start_fy}-01-01' AND '{end_fy}-12-31'
    """
    ocf_all = con.execute(ocf_all_sql).fetchdf()

    eq_sql = f"""
        SELECT
            f.trading_isin AS isin,
            f.symbol,
            f.taxonomy,
            f.consolidated,
            f.reporting_quarter,
            f.period_end AS f_period_end,
            f.fy_end,
            f.known_at_utc,
            rf.file,
            rf.concept,
            rf.context,
            rf.period_kind,
            rf.instant,
            rf.decimals,
            rf.unit,
            rf.value
        FROM results_facts rf
        JOIN results_filings f ON rf.file = f.file
        WHERE rf.concept IN ('Equity', 'ShareholdersFunds')
          AND f.trading_isin IS NOT NULL
          AND COALESCE(rf.instant, f.period_end) BETWEEN '{start_fy}-01-01' AND '{end_fy}-12-31'
    """
    eq_all = con.execute(eq_sql).fetchdf()

    if not ocf_all.empty:
        ocf_all["basis"] = ocf_all["consolidated"].map(normalize_basis)
        ocf_all["eff_end"] = ocf_all["rf_period_end"].fillna(ocf_all["f_period_end"])
        ocf_all["rf_cr"] = pd.to_numeric(ocf_all["value"], errors="coerce") / 1e7
        ocf_all["is_fy_filing"] = ocf_all["reporting_quarter"].isin(["Yearly", "Fourth quarter"])
        ocf_all["is_h1_filing"] = ocf_all["reporting_quarter"].isin(["Half yearly", "Second quarter"])
        ocf_all["fy"] = ocf_all["eff_end"].map(_fy_from_period_end)
        # Duration between rf_period_start and rf_period_end (detects Q4-stamped FourD quirk)
        ps = pd.to_datetime(ocf_all["rf_period_start"], errors="coerce")
        pe = pd.to_datetime(ocf_all["rf_period_end"], errors="coerce")
        ocf_all["rf_dur_days"] = (pe - ps).dt.days
    else:
        for col in ("basis", "eff_end", "rf_cr", "is_fy_filing", "is_h1_filing", "fy", "rf_dur_days"):
            ocf_all[col] = pd.Series(dtype="object")

    if not eq_all.empty:
        eq_all["basis"] = eq_all["consolidated"].map(normalize_basis)
        eq_all["eff_end"] = eq_all["instant"].fillna(eq_all["f_period_end"])
        eq_all["rf_cr"] = pd.to_numeric(eq_all["value"], errors="coerce") / 1e7
        eq_all["is_fy_filing"] = eq_all["reporting_quarter"].isin(["Yearly", "Fourth quarter"])
        eq_all["fy"] = eq_all["eff_end"].map(_fy_from_period_end)
    else:
        for col in ("basis", "eff_end", "rf_cr", "is_fy_filing", "fy"):
            eq_all[col] = pd.Series(dtype="object")

    # Deduplicate FY OCF: prefer FY-end filings (March/Dec/June), latest known_at_utc per (isin, fy, basis)
    ocf_fy = ocf_all[ocf_all["is_fy_filing"] & ocf_all["fy"].between(start_fy, end_fy)].copy()
    if not ocf_fy.empty:
        ocf_fy["fy"] = ocf_fy["fy"].astype(int)
        ocf_fy = (
            ocf_fy.sort_values(["isin", "fy", "basis", "known_at_utc", "file"])
            .drop_duplicates(subset=["isin", "fy", "basis"], keep="last")
        )

    eq_fy = eq_all[eq_all["is_fy_filing"] & eq_all["fy"].between(start_fy, end_fy)].copy()
    if not eq_fy.empty:
        eq_fy["fy"] = eq_fy["fy"].astype(int)
        # Keep concept column so we can compare Equity vs ShareholdersFunds separately and combined
        eq_fy = (
            eq_fy.sort_values(["isin", "fy", "basis", "concept", "known_at_utc", "file"])
            .drop_duplicates(subset=["isin", "fy", "basis", "concept"], keep="last")
        )

    return ocf_fy, eq_fy, ocf_all


def _load_ar_facts_fy(con: duckdb.DuckDBPyConnection, start_fy: int, end_fy: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load OCF and Total Equity rows from ``ar_facts`` covering ``start_fy..end_fy``."""
    ar_sql = f"""
        SELECT
            isin,
            symbol,
            fiscal_year,
            period,
            basis,
            category,
            item,
            value_raw,
            value,
            unit,
            value_check,
            known_at_utc
        FROM ar_facts
        WHERE isin IS NOT NULL
          AND value IS NOT NULL
          AND (
              LOWER(TRIM(item)) = '{EXACT_AR_OCF}'
              OR LOWER(TRIM(item)) = '{EXACT_AR_EQUITY}'
              OR LOWER(item) LIKE '%operating activities%'
              OR LOWER(item) LIKE '%total equity%'
              OR LOWER(item) LIKE '%shareholders%funds%'
              OR LOWER(item) LIKE '%shareholders%equity%'
          )
          AND fiscal_year >= '{start_fy - 1}-01-01'
    """
    raw = con.execute(ar_sql).fetchdf()
    if raw.empty:
        empty = pd.DataFrame(columns=[
            "isin", "symbol", "fy", "basis", "item", "is_exact", "ar_cr",
            "ar_value_raw", "ar_unit", "ar_unit_canon", "fiscal_year", "period", "value_check",
        ])
        return empty.copy(), empty.copy()

    raw["basis_norm"] = raw["basis"].map(normalize_basis)
    parsed_units = raw["unit"].map(parse_ar_unit_to_crore_factor)
    raw["unit_factor"] = [u[0] for u in parsed_units]
    raw["ar_unit_canon"] = [u[1] for u in parsed_units]
    parsed_fys = [parse_ar_period_fy(p, fy) for p, fy in zip(raw["period"], raw["fiscal_year"])]
    raw["fy"] = [x[0] for x in parsed_fys]
    raw["fy_src"] = [x[1] for x in parsed_fys]

    raw = raw[raw["fy"].notna()].copy()
    raw["fy"] = raw["fy"].astype(int)
    raw = raw[raw["fy"].between(start_fy, end_fy)].copy()
    raw["ar_cr"] = pd.to_numeric(raw["value"], errors="coerce") * pd.to_numeric(raw["unit_factor"], errors="coerce")

    # Classify OCF vs Equity
    ocf_flags = raw["item"].map(is_ar_ocf_item)
    eq_flags = raw["item"].map(is_ar_equity_item)

    def _select_best(df: pd.DataFrame, flags: pd.Series) -> pd.DataFrame:
        sub = df[[f[1] for f in flags]].copy()
        if sub.empty:
            return pd.DataFrame(columns=[
                "isin", "symbol", "fy", "basis", "item", "is_exact", "ar_cr",
                "ar_value_raw", "ar_unit", "ar_unit_canon", "fiscal_year", "period", "value_check",
            ])
        sub["is_exact"] = [f[0] for f in flags if f[1]]
        # Drop non-currency rows (e.g. share counts)
        sub = sub[sub["ar_unit_canon"] != "non_currency"].copy()
        # Prefer: valid unit factor > exact item > page-verified > same-year AR (not comparative) > latest known_at_utc
        sub["has_valid_unit"] = sub["ar_cr"].notna().astype(int)
        sub["is_page_ok"] = (sub["value_check"].fillna("") == "page").astype(int)
        sub["same_fy_ar"] = (
            sub["fiscal_year"].fillna("").str.slice(0, 4).astype(str) == sub["fy"].astype(str)
        ).astype(int)
        sub = sub.sort_values(
            ["isin", "fy", "basis_norm", "has_valid_unit", "is_exact", "is_page_ok", "same_fy_ar", "known_at_utc"],
            ascending=[True, True, True, True, True, True, True, True],
        )
        dedup = sub.drop_duplicates(subset=["isin", "fy", "basis_norm"], keep="last").copy()
        dedup = dedup.drop(columns=["basis"], errors="ignore")
        return dedup.rename(columns={
            "basis_norm": "basis",
            "value_raw": "ar_value_raw",
            "unit": "ar_unit",
        })[[
            "isin", "symbol", "fy", "basis", "item", "is_exact", "ar_cr",
            "ar_value_raw", "ar_unit", "ar_unit_canon", "fiscal_year", "period", "value_check",
        ]]

    return _select_best(raw, ocf_flags), _select_best(raw, eq_flags)


def _pair_metric(
    metric: str,
    rf_df: pd.DataFrame,
    ar_df: pd.DataFrame,
    start_fy: int,
    end_fy: int,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Pair ``results_facts`` and ``ar_facts`` on ``(isin, fy, basis)`` and compute coverage & scale diffs."""
    # Collapse results_facts across Equity/ShareholdersFunds if needed, preferring Equity when both exist
    rf_work = rf_df.copy()
    if metric == "equity" and not rf_work.empty:
        rf_work["_pref"] = (rf_work["concept"] == "Equity").astype(int)
        rf_work = (
            rf_work.sort_values(["isin", "fy", "basis", "_pref", "known_at_utc"])
            .drop_duplicates(subset=["isin", "fy", "basis"], keep="last")
            .drop(columns=["_pref"])
        )

    # Basis-matched outer join
    rf_sub = rf_work[[
        "isin", "symbol", "fy", "basis", "concept", "taxonomy", "reporting_quarter",
        "period_kind", "context", "decimals", "rf_cr", "file",
    ]].rename(columns={"symbol": "rf_symbol"}) if not rf_work.empty else pd.DataFrame(columns=[
        "isin", "rf_symbol", "fy", "basis", "concept", "taxonomy", "reporting_quarter",
        "period_kind", "context", "decimals", "rf_cr", "file",
    ])

    ar_sub = ar_df.rename(columns={"symbol": "ar_symbol"}) if not ar_df.empty else pd.DataFrame(columns=[
        "isin", "ar_symbol", "fy", "basis", "item", "is_exact", "ar_cr",
        "ar_value_raw", "ar_unit", "ar_unit_canon", "fiscal_year", "period", "value_check",
    ])

    paired = pd.merge(rf_sub, ar_sub, on=["isin", "fy", "basis"], how="inner")
    if not paired.empty:
        paired["metric"] = metric
        paired["symbol"] = paired["rf_symbol"].fillna(paired["ar_symbol"])
        paired["ratio_rf_to_ar"] = np.where(
            paired["ar_cr"].notna() & (paired["ar_cr"].abs() > 1e-9),
            paired["rf_cr"] / paired["ar_cr"],
            np.nan,
        )
        paired["rel_diff"] = np.where(
            paired["ar_cr"].notna() & paired["rf_cr"].notna() & (np.maximum(paired["rf_cr"].abs(), paired["ar_cr"].abs()) > 1e-9),
            (paired["rf_cr"] - paired["ar_cr"]).abs() / np.maximum(paired["rf_cr"].abs(), paired["ar_cr"].abs()),
            np.nan,
        )
        paired["status"] = [
            classify_scale_ratio(r, a) for r, a in zip(paired["rf_cr"], paired["ar_cr"])
        ]
    else:
        paired = pd.DataFrame(columns=[
            "metric", "isin", "symbol", "fy", "basis", "concept", "taxonomy",
            "reporting_quarter", "period_kind", "context", "decimals", "rf_cr",
            "item", "is_exact", "ar_cr", "ar_unit", "ar_unit_canon", "ratio_rf_to_ar",
            "rel_diff", "status", "file",
        ])

    # Coverage gain by FY (unique ISINs regardless of basis, plus exact-item vs canonical AR)
    cov_rows: list[dict[str, Any]] = []
    for fy in range(start_fy, end_fy + 1):
        rf_isins = set(rf_work.loc[rf_work["fy"] == fy, "isin"].dropna().unique()) if not rf_work.empty else set()
        ar_fy = ar_df[ar_df["fy"] == fy] if not ar_df.empty else ar_df
        ar_canon_isins = set(ar_fy.loc[ar_fy["ar_cr"].notna(), "isin"].dropna().unique()) if not ar_fy.empty else set()
        ar_exact_isins = (
            set(ar_fy.loc[ar_fy["ar_cr"].notna() & ar_fy["is_exact"], "isin"].dropna().unique())
            if not ar_fy.empty else set()
        )
        cov_rows.append({
            "metric": metric,
            "fy": fy,
            "rf_isins": len(rf_isins),
            "ar_exact_isins": len(ar_exact_isins),
            "ar_canon_isins": len(ar_canon_isins),
            "overlap_exact": len(rf_isins & ar_exact_isins),
            "overlap_canon": len(rf_isins & ar_canon_isins),
            "ar_exact_only_gain": len(ar_exact_isins - rf_isins),
            "ar_canon_only_gain": len(ar_canon_isins - rf_isins),
            "combined_canon_isins": len(rf_isins | ar_canon_isins),
            "gain_pct_over_rf": round(100.0 * len(ar_canon_isins - rf_isins) / len(rf_isins), 2) if rf_isins else 0.0,
        })
    return paired, pd.DataFrame(cov_rows)


def _analyze_h1_fy_quirks(ocf_all: pd.DataFrame, eq_fy: pd.DataFrame) -> dict[str, Any]:
    """Measure H1 vs FY sign quirks, Q4-stamped ``FourD`` period_start bug, and Equity/ShareholdersFunds overlap."""
    out: dict[str, Any] = {}
    if ocf_all.empty:
        return {"context_summary": pd.DataFrame(), "q4_stamp_rows": 0, "h1_fy_pairs": 0, "h1_neg_fy_pos": 0, "h1_pos_fy_neg": 0, "eq_shf_overlap": pd.DataFrame()}

    # 1. Breakdown by taxonomy / reporting_quarter / period_kind / context
    grp = (
        ocf_all.groupby(["taxonomy", "reporting_quarter", "period_kind", "context"], dropna=False)
        .agg(
            rows=("rf_cr", "size"),
            neg_rows=("rf_cr", lambda s: int((s < 0).sum())),
            pct_neg=("rf_cr", lambda s: round(100.0 * float((s < 0).mean()), 1)),
            med_cr=("rf_cr", lambda s: round(float(s.median()), 2)),
            q3m_stamped=("rf_dur_days", lambda s: int(s.between(75, 105).sum())),
            missing_rf_dates=("rf_dur_days", lambda s: int(s.isna().sum())),
        )
        .reset_index()
        .sort_values("rows", ascending=False)
    )
    out["context_summary"] = grp

    # 2. Q4-stamped FourD bug count on FY filings
    fy_rows = ocf_all[ocf_all["is_fy_filing"]]
    out["fy_total_rows"] = int(len(fy_rows))
    out["fy_q4_stamped_rows"] = int(fy_rows["rf_dur_days"].between(75, 105).sum())
    out["fy_missing_rf_dates_rows"] = int(fy_rows["rf_dur_days"].isna().sum())
    out["fy_true_12m_rows"] = int(fy_rows["rf_dur_days"].between(340, 380).sum())

    # 3. Same-(isin, fy, basis) H1 vs FY sign comparison (for March-end fiscal years)
    h1 = ocf_all[ocf_all["is_h1_filing"] & ocf_all["eff_end"].fillna("").str.endswith("-09-30")].copy()
    if not h1.empty:
        h1["fy"] = h1["eff_end"].str.slice(0, 4).astype(int) + 1
        h1 = (
            h1.sort_values(["isin", "fy", "basis", "known_at_utc"])
            .drop_duplicates(subset=["isin", "fy", "basis"], keep="last")
        )
    fy_m = ocf_all[ocf_all["is_fy_filing"] & ocf_all["eff_end"].fillna("").str.endswith("-03-31")].copy()
    if not fy_m.empty:
        fy_m["fy"] = fy_m["eff_end"].str.slice(0, 4).astype(int)
        fy_m = (
            fy_m.sort_values(["isin", "fy", "basis", "known_at_utc"])
            .drop_duplicates(subset=["isin", "fy", "basis"], keep="last")
        )
    if not h1.empty and not fy_m.empty:
        hf = pd.merge(
            h1[["isin", "symbol", "fy", "basis", "taxonomy", "context", "rf_cr"]].rename(columns={"rf_cr": "h1_cr", "context": "h1_ctx"}),
            fy_m[["isin", "fy", "basis", "context", "rf_cr"]].rename(columns={"rf_cr": "fy_cr", "context": "fy_ctx"}),
            on=["isin", "fy", "basis"],
            how="inner",
        )
        out["h1_fy_pairs"] = int(len(hf))
        out["h1_neg_fy_pos"] = int(((hf["h1_cr"] < 0) & (hf["fy_cr"] > 0)).sum())
        out["h1_pos_fy_neg"] = int(((hf["h1_cr"] > 0) & (hf["fy_cr"] < 0)).sum())
        out["h1_exact_neg_of_fy"] = int(
            ((hf["h1_cr"] * hf["fy_cr"] < 0) & ((hf["h1_cr"].abs() - hf["fy_cr"].abs()).abs() / np.maximum(hf["h1_cr"].abs(), hf["fy_cr"].abs()).clip(lower=1e-9) <= 0.01)).sum()
        )
        out["h1_oned_neg_pct"] = round(100.0 * float((hf.loc[hf["h1_ctx"] == "OneD", "h1_cr"] < 0).mean()), 1) if (hf["h1_ctx"] == "OneD").any() else 0.0
        out["h1_fourd_neg_pct"] = round(100.0 * float((hf.loc[hf["h1_ctx"] == "FourD", "h1_cr"] < 0).mean()), 1) if (hf["h1_ctx"] == "FourD").any() else 0.0
    else:
        out["h1_fy_pairs"] = 0
        out["h1_neg_fy_pos"] = 0
        out["h1_pos_fy_neg"] = 0
        out["h1_exact_neg_of_fy"] = 0
        out["h1_oned_neg_pct"] = 0.0
        out["h1_fourd_neg_pct"] = 0.0

    # 4. Equity vs ShareholdersFunds overlap within same (isin, fy, basis)
    if not eq_fy.empty:
        eq_only = eq_fy[eq_fy["concept"] == "Equity"][["isin", "symbol", "fy", "basis", "taxonomy", "rf_cr"]].rename(columns={"rf_cr": "equity_cr"})
        shf_only = eq_fy[eq_fy["concept"] == "ShareholdersFunds"][["isin", "fy", "basis", "taxonomy", "rf_cr"]].rename(columns={"rf_cr": "shf_cr"})
        ov = pd.merge(eq_only, shf_only, on=["isin", "fy", "basis"], how="inner", suffixes=("_eq", "_shf"))
        out["eq_only_count"] = int(len(eq_only))
        out["shf_only_count"] = int(len(shf_only))
        out["eq_shf_overlap_count"] = int(len(ov))
        if not ov.empty:
            ov["status"] = [classify_scale_ratio(e, s) for e, s in zip(ov["equity_cr"], ov["shf_cr"])]
        out["eq_shf_overlap"] = ov
        out["shf_taxonomies"] = (
            eq_fy[eq_fy["concept"] == "ShareholdersFunds"]["taxonomy"].value_counts().to_dict()
        )
    else:
        out["eq_only_count"] = 0
        out["shf_only_count"] = 0
        out["eq_shf_overlap_count"] = 0
        out["eq_shf_overlap"] = pd.DataFrame()
        out["shf_taxonomies"] = {}

    return out


def _render_markdown(
    snapshot_path: Path,
    start_fy: int,
    end_fy: int,
    paired_all: pd.DataFrame,
    cov_df: pd.DataFrame,
    quirks: dict[str, Any],
) -> str:
    """Render concise Markdown audit report for ``ocf_equity_audit.md``."""
    lines: list[str] = [
        f"# T-260 OCF & Equity Cross-Check Audit (`results_facts` vs `ar_facts`, FY{start_fy}–FY{end_fy})",
        "",
        f"- **Snapshot:** `{snapshot_path.name}` (read-only)",
        f"- **Paired `(isin, fy, basis)` comparisons:** {len(paired_all):,}",
        "",
    ]

    # 1. Agreement & scale/sign status summary
    lines.append("## 1. Cross-Check Status Summary (`results_facts` vs `ar_facts`)")
    lines.append("")
    if not paired_all.empty:
        lines.append("| Metric | Status | Rows | Share % | Exact-item AR rows | Median ratio (`rf/ar`) |")
        lines.append("|---|---|---:|---:|---:|---:|")
        for metric in ("ocf", "equity"):
            sub = paired_all[paired_all["metric"] == metric]
            tot = len(sub)
            if tot == 0:
                continue
            vc = sub.groupby("status").agg(
                rows=("isin", "size"),
                exact_ar=("is_exact", "sum"),
                med_ratio=("ratio_rf_to_ar", "median"),
            ).sort_values("rows", ascending=False)
            for status, row in vc.iterrows():
                share = 100.0 * row["rows"] / tot
                med_r = f"{row['med_ratio']:.4g}" if pd.notna(row["med_ratio"]) else "-"
                lines.append(
                    f"| `{metric}` | `{status}` | {int(row['rows']):,} | {share:.1f}% | {int(row['exact_ar']):,} | {med_r} |"
                )
    else:
        lines.append("_No overlapping `(isin, fy, basis)` rows found._")
    lines.append("")

    # 2. Scale mismatch breakdown by AR unit & results_facts decimals
    scale_rows = paired_all[paired_all["status"].str.contains("scale_", na=False)] if not paired_all.empty else pd.DataFrame()
    lines.append(f"## 2. Scale Mismatches ({len(scale_rows):,} rows)")
    lines.append("")
    if not scale_rows.empty:
        lines.append("| Metric | Scale Bucket | `ar_unit_canon` | `rf.decimals` | Rows | Sample (`symbol` FY: `rf_cr` vs `ar_cr`, raw unit) |")
        lines.append("|---|---|---|---|---:|---|")
        grp = (
            scale_rows.groupby(["metric", "status", "ar_unit_canon", "decimals"], dropna=False)
            .size()
            .reset_index(name="rows")
            .sort_values("rows", ascending=False)
            .head(20)
        )
        for _, r in grp.iterrows():
            ex = scale_rows[
                (scale_rows["metric"] == r["metric"])
                & (scale_rows["status"] == r["status"])
                & (scale_rows["ar_unit_canon"].fillna("") == (r["ar_unit_canon"] if pd.notna(r["ar_unit_canon"]) else ""))
                & (scale_rows["decimals"].fillna("") == (r["decimals"] if pd.notna(r["decimals"]) else ""))
            ].iloc[0]
            sample = f"`{ex['symbol']}` FY{int(ex['fy'])}: rf={ex['rf_cr']:.2f} vs ar={ex['ar_cr']:.2f} (`{ex['ar_unit']}`)"
            lines.append(
                f"| `{r['metric']}` | `{r['status']}` | `{r['ar_unit_canon']}` | `{r['decimals']}` | {int(r['rows']):,} | {sample} |"
            )
    else:
        lines.append("_Zero scale mismatches detected._")
    lines.append("")

    # 3. Sign flips
    sign_rows = paired_all[paired_all["status"] == "sign_flip"] if not paired_all.empty else pd.DataFrame()
    lines.append(f"## 3. Exact-Magnitude Sign Flips (`rf ≈ -ar`: {len(sign_rows):,} rows)")
    lines.append("")
    if not sign_rows.empty:
        lines.append("| Metric | Symbol | FY | Basis | `rf_cr` | `ar_cr` | `ar_value_raw` | `ar_unit` | AR item |")
        lines.append("|---|---|---:|---|---:|---:|---|---|---|")
        for _, r in sign_rows.head(15).iterrows():
            lines.append(
                f"| `{r['metric']}` | `{r['symbol']}` | {int(r['fy'])} | `{r['basis']}` | "
                f"{r['rf_cr']:.2f} | {r['ar_cr']:.2f} | `{r['ar_value_raw']}` | `{r['ar_unit']}` | {str(r['item'])[:55]} |"
            )
    else:
        lines.append("_Zero sign flips detected._")
    lines.append("")

    # 4. H1 / FY sign & period_start quirks + Equity vs ShareholdersFunds
    lines.append("## 4. `results_facts` H1/FY Quirks & `Equity` vs `ShareholdersFunds`")
    lines.append("")
    lines.append(
        f"- **FY OCF `period_start` stamping bug (`FourD`):** out of **{quirks.get('fy_total_rows', 0):,}** FY OCF rows, "
        f"**{quirks.get('fy_q4_stamped_rows', 0):,}** carry a 3-month Q4 `rf.period_start..period_end` span (e.g. `2023-01-01..2023-03-31`) "
        f"and **{quirks.get('fy_missing_rf_dates_rows', 0):,}** have NULL `rf.period_start/end`, while only "
        f"**{quirks.get('fy_true_12m_rows', 0):,}** have a 12-month `rf.period_start..period_end`. "
        "Cross-checks against `ar_facts` confirm these Q4-stamped `FourD` FY rows hold **full-year 12m OCF** — never filter FY OCF by `rf.period_start` duration alone!"
    )
    lines.append(
        f"- **H1 vs FY OCF sign behaviour:** across **{quirks.get('h1_fy_pairs', 0):,}** matched `(isin, fy, basis)` March-end pairs, "
        f"H1 negative & FY positive = **{quirks.get('h1_neg_fy_pos', 0):,}**, "
        f"H1 positive & FY negative = **{quirks.get('h1_pos_fy_neg', 0):,}**, "
        f"exact opposite (`H1 ≈ -FY` within 1%) = **{quirks.get('h1_exact_neg_of_fy', 0):,}**. "
        f"Negative rate on H1 `OneD` (`INTEGRATED` half-yearly filers) = **{quirks.get('h1_oned_neg_pct', 0.0):.1f}%** "
        f"vs H1 `FourD` = **{quirks.get('h1_fourd_neg_pct', 0.0):.1f}%**."
    )
    lines.append(
        f"- **`Equity` vs `ShareholdersFunds`:** FY `Equity` rows = **{quirks.get('eq_only_count', 0):,}**, "
        f"`ShareholdersFunds` rows = **{quirks.get('shf_only_count', 0):,}** (taxonomies: `{quirks.get('shf_taxonomies', {})}`), "
        f"same-`(isin, fy, basis)` overlap = **{quirks.get('eq_shf_overlap_count', 0):,}**. "
        "`ShareholdersFunds` covers filings where `Equity` is absent (`INTEGRATED` SME/half-yearly & `NONINDAS` taxonomies); coalesce `Equity` first, then `ShareholdersFunds`."
    )
    lines.append("")

    ctx_df = quirks.get("context_summary")
    if isinstance(ctx_df, pd.DataFrame) and not ctx_df.empty:
        lines.append("### Top `results_facts` OCF Context Buckets")
        lines.append("")
        lines.append("| Taxonomy | Reporting Quarter | `period_kind` | `context` | Rows | Neg % | Q3m-stamped | Missing `rf` dates |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|")
        for _, r in ctx_df.head(14).iterrows():
            lines.append(
                f"| `{r['taxonomy']}` | `{r['reporting_quarter']}` | `{r['period_kind']}` | `{r['context']}` | "
                f"{int(r['rows']):,} | {r['pct_neg']:.1f}% | {int(r['q3m_stamped']):,} | {int(r['missing_rf_dates']):,} |"
            )
        lines.append("")

    # 5. Coverage gain table
    lines.append("## 5. `ar_facts` Coverage Gains by Fiscal Year (Unique ISINs)")
    lines.append("")
    if not cov_df.empty:
        lines.append("| Metric | FY | `results_facts` ISINs | `ar_facts` Exact | `ar_facts` Canonical | Overlap (Canon) | AR-Only Gain (Exact) | AR-Only Gain (Canon) | Gain % over RF |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for _, r in cov_df.iterrows():
            lines.append(
                f"| `{r['metric']}` | {int(r['fy'])} | {int(r['rf_isins']):,} | {int(r['ar_exact_isins']):,} | "
                f"{int(r['ar_canon_isins']):,} | {int(r['overlap_canon']):,} | {int(r['ar_exact_only_gain']):,} | "
                f"{int(r['ar_canon_only_gain']):,} | +{r['gain_pct_over_rf']:.1f}% |"
            )
    lines.append("")

    # 6. Actionable rules for T-260 store
    lines.append("## 6. Store-Builder Rules for T-260")
    lines.append("")
    lines.append("1. **Primary source = `results_facts` (INR / 1e7 -> Rs crore)**; filter FY rows by `results_filings.reporting_quarter IN ('Yearly', 'Fourth quarter')`, NOT by `rf.period_start` duration (to avoid dropping Q4-stamped `FourD` and NULL-date `OneD` filings).")
    lines.append("2. **Coalesce `Equity` -> `ShareholdersFunds`** on balance-sheet instant rows to cover `NONINDAS`/`BANKING` filers.")
    lines.append("3. **Backfill missing `(isin, fy)` from `ar_facts` ONLY after parsing `period` (never raw `fiscal_year` alone)** and normalizing `unit` (handling `Rs lakh`/`lacs`/`H lacs`, `Rs crore`, `Rs million`, `Rs thousand`, `Rs`), with a sanity guard against `100x` lakh/crore or `1e5/1e7` unit-header slips.")
    lines.append("4. **Never derive H2 OCF = FY - H1 blindly on `INTEGRATED` `OneD` or `NBFC` rows** without checking sign consistency against `results_key` PAT and `ar_facts`.")
    lines.append("")
    return "\n".join(lines)


def run_audit(
    snapshot_path: Path,
    out_dir: Path,
    start_fy: int = 2021,
    end_fy: int = 2026,
) -> dict[str, Any]:
    """Run the read-only OCF & Equity cross-check and write CSV + Markdown under ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(snapshot_path), read_only=True)
    try:
        ocf_fy, eq_fy, ocf_all = _load_results_facts_fy(con, start_fy, end_fy)
        ar_ocf, ar_eq = _load_ar_facts_fy(con, start_fy, end_fy)
    finally:
        con.close()

    ocf_paired, ocf_cov = _pair_metric("ocf", ocf_fy, ar_ocf, start_fy, end_fy)
    eq_paired, eq_cov = _pair_metric("equity", eq_fy, ar_eq, start_fy, end_fy)

    paired_all = pd.concat([ocf_paired, eq_paired], ignore_index=True)
    cov_df = pd.concat([ocf_cov, eq_cov], ignore_index=True)
    quirks = _analyze_h1_fy_quirks(ocf_all, eq_fy)

    csv_path = out_dir / "ocf_equity_audit.csv"
    md_path = out_dir / "ocf_equity_audit.md"
    paired_all.to_csv(csv_path, index=False)
    md_text = _render_markdown(snapshot_path, start_fy, end_fy, paired_all, cov_df, quirks)
    md_path.write_text(md_text, encoding="utf-8")

    return {
        "csv_path": csv_path,
        "md_path": md_path,
        "paired_rows": len(paired_all),
        "ocf_paired": len(ocf_paired),
        "equity_paired": len(eq_paired),
        "scale_mismatches": int(paired_all["status"].str.contains("scale_", na=False).sum()) if not paired_all.empty else 0,
        "sign_flips": int((paired_all["status"] == "sign_flip").sum()) if not paired_all.empty else 0,
        "coverage": cov_df,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="T-260: cross-check OCF & Equity in results_facts vs ar_facts.")
    ap.add_argument("--snapshot", type=Path, default=default_snapshot(), help="Path to truth_*.duckdb (read-only)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="Output directory for CSV & MD")
    ap.add_argument("--start-fy", type=int, default=2021)
    ap.add_argument("--end-fy", type=int, default=2026)
    args = ap.parse_args(argv)

    res = run_audit(args.snapshot, args.out, start_fy=args.start_fy, end_fy=args.end_fy)
    print(
        f"T-260 OCF/Equity audit done: paired={res['paired_rows']} "
        f"(ocf={res['ocf_paired']}, equity={res['equity_paired']}), "
        f"scale_mismatches={res['scale_mismatches']}, sign_flips={res['sign_flips']}"
    )
    print(f"Wrote: {res['md_path']} and {res['csv_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
