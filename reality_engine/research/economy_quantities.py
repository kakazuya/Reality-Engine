"""T-297 (W7): point-in-time quantitative supply/demand/cost/trade & commodity layer.

Materialises ``economy_quantities.duckdb`` with strictly point-in-time
(``known_at``) series for cost/trade structure, physical capacity and volume,
order books, and free official commodity/FX series, plus a monthly panel
aligned to the forward panel for W7 propagation and W2/W3 consumption.

Every row carries ``run_id``, ``src_table``, ``src_doc``, ``src_page`` (or
``src_row``), ``known_at`` and ``derivation_method``. The store is built into
``<out>.tmp`` sorted by its load keys and atomically renamed (SSD protocol A);
live stores under ``reality_engine/data`` are never written.

    python -m reality_engine.research.economy_quantities \
        --snapshot D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb \
        --equity-db reality_engine/data/equity_intelligence.db \
        --panel D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet \
        --out D:/RealityEngine/ontology/economy_quantities.duckdb
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.db.readonly import connect_ro
from reality_engine.identity import entity_for_isin, isin_entity_windows_sql
from reality_engine.pilot3 import order_wins
from reality_engine.research import factor_weights as fw
from reality_engine.research.build_run import BuildRun

MIN_REV_INR = 1e5          # ratios need |revenue| >= Rs 1 lakh (brief guard)
ADV_MIN_INR = 50 * 1e5     # strategy universe: ADV >= Rs 50 lakh
OUTLIER_CR = 5e5           # order values above Rs 5,00,000 crore are flagged out
STALE_DAYS = 270           # same staleness rule as forecaster_targets

TS = "TIMESTAMP"
DATE = "DATE"
TEXT = "VARCHAR"
DBL = "DOUBLE"
INT = "BIGINT"

# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested offline)
# --------------------------------------------------------------------------- #
_UNIT_TEXT = re.compile(r"[^a-z0-9₹]+")


def _norm_unit(unit) -> str:
    return _UNIT_TEXT.sub(" ", str(unit or "").lower()).strip()


def money_to_cr(value, unit) -> float | None:
    """Convert a money ``value`` in ``unit`` to INR crore; ``None`` when not money.

    Handles Rs lakh/lacs, Rs million/mn, Rs crore/cr, Rs billion/bn, plain
    lakh/million/crore, Rs thousand, and bare Rs/INR (raw rupees). Percent,
    physical and unknown units return ``None``.
    """
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v):
        return None
    if "%" in str(unit or ""):
        return None
    u = _norm_unit(unit)
    if not u:
        return None  # unlabelled values have no knowable scale
    if u in {"inr", "rs", "rupees", "₹"}:
        return v / 1e7
    if "thousand" in u:
        return v * 1e3 / 1e7
    if "crore" in u or u.endswith(" cr") or " cr" in u:
        return v
    if "billion" in u or u.endswith(" bn") or " bn" in u:
        return v * 100.0
    if "million" in u or u.endswith(" mn") or " mn" in u:
        return v * 0.1
    if "lakh" in u or "lac" in u:
        return v * 0.01
    return None


def pct_to_share(value, unit) -> float | None:
    """A percent value as a share in [0, 1]; fractions pass through, >100% rejected."""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v):
        return None
    u = _norm_unit(unit)
    if "%" in str(unit or "") or u in {"percent", "percentage", "pct"}:
        return v / 100.0 if 0.0 <= v <= 100.0 else None
    if 0.0 <= v <= 1.0:
        return v
    return None


def utilisation_pct(value, unit) -> float | None:
    """Capacity utilisation as a percent; rejects corrupt values above 150%."""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v):
        return None
    u = _norm_unit(unit)
    if "%" in str(unit or "") or u in {"percent", "percentage", "pct"}:
        pct = v
    elif 0.0 <= v <= 1.5:
        pct = v * 100.0
    else:
        return None
    return pct if 0.0 <= pct <= 150.0 else None


def guarded_ratio(num, den, min_den=MIN_REV_INR) -> float | None:
    """``num/den`` with the brief's tiny-denominator guard (``|den| < 1e5`` -> None)."""
    if num is None or den is None:
        return None
    try:
        n, d = float(num), float(den)
    except (TypeError, ValueError):
        return None
    if not (np.isfinite(n) and np.isfinite(d)) or abs(d) < min_den:
        return None
    return n / d


def gross_input_margin(cost_materials, purchases_stock, changes_inventories, revenue) -> float | None:
    """``1 - (materials + purchases + inventory change) / revenue``; needs all inputs."""
    if any(x is None for x in (cost_materials, purchases_stock, changes_inventories, revenue)):
        return None
    r = guarded_ratio(1.0, revenue)
    if r is None:
        return None
    return 1.0 - (float(cost_materials) + float(purchases_stock) + float(changes_inventories)) / float(revenue)


def choose_basis(n_consolidated_known: int) -> str:
    """Causal reporting basis (``forecaster_targets``): Consolidated once >= 4
    distinct Consolidated period_ends are public, else Standalone."""
    return "Consolidated" if int(n_consolidated_known) >= 4 else "Standalone"


def is_order_outlier(value_cr) -> bool:
    """Order sizes above Rs 5,00,000 crore are extreme outliers (flagged, dropped)."""
    return value_cr is not None and np.isfinite(float(value_cr)) and abs(float(value_cr)) > OUTLIER_CR


_NON_WIN_ORDER_RE = re.compile(
    r"\b(?:income[- ]tax\s+refund|tax\s+demand|tax\s+officer|commercial\s+tax|sales\s+tax|state\s+tax|"
    r"gst\s+authority|commissioner\s+(?:of\s+)?(?:cgst|sgst|igst|gst|customs|excise|income\s+tax|sales\s+tax)|"
    r"(?:joint|assistant|deputy|additional|principal)\s+commissioner|adjudicating\s+authority|appellate\s+authority|"
    r"order\s+(?:from|by|of)\s+(?:the\s+)?(?:sebi|rbi|reserve\s+bank\s+of\s+india)\b|"
    r"(?:impos\w+|demand\w+)\s+(?:a\s+)?penalt\w+|dropping\s+(?:the\s+)?demand|"
    r"cancelling\s+(?:the\s+)?demand|reduction\s+in\s+demand|adverse\s+order|show\s+cause)\b",
    re.I,
)


def is_court_tax_order(text: str) -> bool:
    """True when ``text`` reads as a court/tax/regulator order, not a customer win."""
    t = str(text or "")
    return bool(order_wins.NOT_A_WIN.search(t) or _NON_WIN_ORDER_RE.search(t))


def clean_unit(unit) -> str:
    """Normalise a physical unit label (case/space/punctuation only, no conversion)."""
    u = re.sub(r"\s+", " ", str(unit or "").strip())
    return u


_UTIL_RE = re.compile(r"utilis|utiliz", re.I)
_CAP_RE = re.compile(r"capacit", re.I)
_REAL_RE = re.compile(r"realis|realiz", re.I)
_ASP_RE = re.compile(r"\basp\b", re.I)
_VOLUME_RE = re.compile(r"volume|production|dispatch|sales volume|output", re.I)


def classify_metric(metric: str) -> str:
    """Physical-quantity kind from deck/concall wording: utilisation | realisation |
    capacity | volume | other. Unrealised/exchange-gain lines are not realisations."""
    m = str(metric or "")
    low = m.lower()
    if _UTIL_RE.search(m):
        return "utilisation"
    if _REAL_RE.search(m) and "unreal" not in low and "exchange gain" not in low:
        return "realisation"
    if _ASP_RE.search(m):
        return "realisation"
    if _CAP_RE.search(m):
        return "capacity"
    if _VOLUME_RE.search(m):
        return "volume"
    return "other"


def commodity_known_at(obs: date, source: str) -> tuple[pd.Timestamp, float]:
    """Conservative PIT stamp for held commodity rows: daily closes are known the
    next day, monthly (World Bank vintage) values a week after month-end."""
    if "monthly" in str(source):
        return pd.Timestamp(obs + timedelta(days=7)), 0.5
    return pd.Timestamp(obs + timedelta(days=1)), 0.5


def slug(text) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")


# --------------------------------------------------------------------------- #
# Source readers (read-only)
# --------------------------------------------------------------------------- #
def _has_table(con, name: str) -> bool:
    return bool(con.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = ?", [name]).fetchone())


def _entity_map(con) -> pd.DataFrame:
    """(isin, entity_id, valid_from, valid_to) segment windows (T-307 r3)."""
    return con.execute(isin_entity_windows_sql(con)).df()


def read_panel_universe(panel_path: Path, limit_entities: int | None) -> tuple[pd.DataFrame, pd.DatetimeIndex]:
    """(entity_id, isin) universe with ADV >= Rs 50 lakh ever, and panel month-ends."""
    import pyarrow.parquet as pq

    cols = [c for c in pq.ParquetFile(panel_path).schema_arrow.names
            if c in ("entity_id", "isin", "date", "adv_20d")]
    panel = pd.read_parquet(panel_path, columns=cols)
    panel["entity_id"] = panel["entity_id"].astype(str)
    panel["date"] = pd.to_datetime(panel["date"]).dt.normalize()
    panel = panel[panel["date"] >= "2020-01-01"]
    if "adv_20d" in panel:
        keep = panel.loc[pd.to_numeric(panel["adv_20d"], errors="coerce") >= ADV_MIN_INR, "entity_id"]
        panel = panel[panel["entity_id"].isin(set(keep))].copy()
    universe = (panel.dropna(subset=["entity_id", "isin"])
                .drop_duplicates(["entity_id", "isin"])
                .sort_values(["entity_id", "isin"]).reset_index(drop=True))
    if limit_entities:
        universe = universe.head(limit_entities).reset_index(drop=True)
        panel = panel[panel["entity_id"].isin(set(universe["entity_id"]))].copy()
    dates = pd.DatetimeIndex(sorted(panel["date"].unique()))
    return universe, dates


def _load_results(con) -> pd.DataFrame:
    cols = con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name='results_key'").df()
    have = set(cols["column_name"])
    want = ["file", "trading_isin", "consolidated", "period_start", "period_end", "known_at_utc",
            "RevenueFromOperations", "CostOfMaterialsConsumed", "EmployeeBenefitExpense",
            "FinanceCosts", "DepreciationDepletionAndAmortisationExpense", "Expenses",
            "ProfitLossForPeriod", "ytd_RevenueFromOperations"]
    sel = [c for c in want if c in have]
    df = con.execute(f"SELECT {', '.join(sel)} FROM results_key").df()
    if "ytd_RevenueFromOperations" not in df:
        df["ytd_RevenueFromOperations"] = np.nan
    df = df.rename(columns={"trading_isin": "isin"})
    facts = con.execute(
        """SELECT file, concept, max(value) AS value FROM results_facts
           WHERE value IS NOT NULL AND (
               (context = 'OneD' AND concept IN (
                   'PurchasesOfStockInTrade',
                   'ChangesInInventoriesOfFinishedGoodsWorkInProgressAndStockInTrade',
                   'PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities'))
               OR (context IN ('OneD', 'OneI') AND concept = 'Inventories')
           )
           GROUP BY ALL""").df()
    if len(facts):
        short = {"PurchasesOfStockInTrade": "purchase_stock",
                 "ChangesInInventoriesOfFinishedGoodsWorkInProgressAndStockInTrade": "changes_inv",
                 "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": "capex_ppe",
                 "Inventories": "inventories"}
        facts["col"] = facts["concept"].map(short)
        wide = facts.pivot_table(index="file", columns="col", values="value", aggfunc="max").reset_index()
        df = df.merge(wide, on="file", how="left")
    for c in ("purchase_stock", "changes_inv", "capex_ppe", "inventories"):
        if c not in df:
            df[c] = np.nan
    # Time-aware (T-307 r3): segment whose window holds known_at_utc; no fan-out.
    df = fw._attach_entity(df, con, isin_col="isin", date_col="known_at_utc", how="left")
    df = df.dropna(subset=["entity_id", "period_end", "known_at_utc"]).copy()
    df["entity_id"] = df["entity_id"].astype(str)
    df["basis"] = np.where(df["consolidated"].astype("string").eq("Consolidated"), "Consolidated",
                           np.where(df["consolidated"].astype("string").isin(
                               ["Standalone", "Non-Consolidated"]), "Standalone", None))
    df = df[df["basis"].notna()].copy()
    df["period_end"] = pd.to_datetime(df["period_end"], errors="coerce").dt.normalize()
    df["known_at"] = pd.to_datetime(df["known_at_utc"], errors="coerce", utc=True).dt.tz_localize(None)
    df = df.dropna(subset=["period_end", "known_at"])
    return df.sort_values(["entity_id", "known_at", "period_end"]).reset_index(drop=True)


_AR_TRADE_EXCLUDE_RE = re.compile(
    r"\b(?:projection|forecast|crisil|industry|market\s+size|previous\s+year|prior\s+year|"
    r"unrealis\w*|unrealiz\w*|cagr|trend)\b",
    re.I,
)


def _load_ar_trade(con, ent: pd.DataFrame) -> pd.DataFrame:
    """Annual-report FX/exports/customer rows as INR-crore amounts per (isin, fiscal_year)."""
    df = con.execute(
        """SELECT isin, fiscal_year, category, item, value, unit, doc_id, page, known_at_utc
           FROM ar_facts
           WHERE lower(category) IN ('foreign_exchange', 'exports', 'customer_concentration')
             AND value IS NOT NULL""").df()
    if df.empty:
        return df
    df["known_at"] = pd.to_datetime(df["known_at_utc"], errors="coerce", utc=True).dt.tz_localize(None)
    df["fiscal_year"] = pd.to_datetime(df["fiscal_year"], errors="coerce").dt.normalize()
    df = df.dropna(subset=["isin", "fiscal_year", "known_at"])
    item_raw = df["item"].astype("string").fillna("")
    df = df[~item_raw.str.contains(_AR_TRADE_EXCLUDE_RE, na=False)].copy()
    if df.empty:
        return df
    vals = [None if (v is not None and abs(v) > OUTLIER_CR) else v
            for v in (money_to_cr(v, u) for v, u in zip(df["value"], df["unit"]))]
    df["value_cr"] = vals
    df["share"] = [pct_to_share(v, u) for v, u in zip(df["value"], df["unit"])]
    item = df["item"].astype("string").str.lower().fillna("")
    cat = df["category"].astype("string").str.lower()
    df["side"] = np.where(
        cat.eq("foreign_exchange") & item.str.contains("expenditure|outgo|import|paid", regex=True), "import",
        np.where(cat.eq("foreign_exchange") & item.str.contains("earning|receipt|export", regex=True), "export",
                 np.where(cat.eq("exports") & item.str.contains("export", regex=True), "export",
                          np.where(cat.eq("customer_concentration"), "customer", ""))))
    df = df[df["side"].ne("") | df["share"].notna()].copy()
    # Time-aware (T-307 r3): segment whose window holds known_at_utc; no fan-out.
    # ``ent`` is kept in the signature for callers; the pick reads windows from ``con``.
    df = fw._attach_entity(df, con, isin_col="isin", date_col="known_at_utc", how="inner")
    df["entity_id"] = df["entity_id"].astype(str)
    return df.sort_values(["entity_id", "fiscal_year", "known_at"]).reset_index(drop=True)


def build_cost_trade(results: pd.DataFrame, ar_trade: pd.DataFrame, run_id: str) -> pd.DataFrame:
    """Per-filing-version cost ratios plus annual AR trade overlay (PIT: known_at is
    the later of the filing and the AR disclosure when the overlay is present)."""
    r = results.copy()
    rev = pd.to_numeric(r["RevenueFromOperations"], errors="coerce")
    r["revenue_inr"] = rev
    r["raw_material_to_rev"] = [guarded_ratio(a, b) for a, b in
                                zip(r["CostOfMaterialsConsumed"], rev)]
    r["purchase_stock_to_rev"] = [guarded_ratio(a, b) for a, b in zip(r["purchase_stock"], rev)]
    r["employee_to_rev"] = [guarded_ratio(a, b) for a, b in zip(r["EmployeeBenefitExpense"], rev)]
    r["finance_to_rev"] = [guarded_ratio(a, b) for a, b in zip(r["FinanceCosts"], rev)]
    r["gross_input_margin"] = [gross_input_margin(a, b, c, d) for a, b, c, d in zip(
        r["CostOfMaterialsConsumed"], r["purchase_stock"], r["changes_inv"], rev)]
    r["capex_to_rev"] = [guarded_ratio(a, b) for a, b in zip(r["capex_ppe"], rev)]
    r["inventory_to_rev"] = [guarded_ratio(a, b) for a, b in zip(r["inventories"], rev)]
    r["export_revenue_cr"] = np.nan
    r["export_share"] = np.nan
    r["import_outgo_cr"] = np.nan
    r["import_share"] = np.nan
    r["net_fx_share"] = np.nan
    r["top_customer_share"] = np.nan
    known = r["known_at"].copy()
    if ar_trade is not None and len(ar_trade):
        agg = (ar_trade.groupby(["entity_id", "fiscal_year", "side"], as_index=False)
               .agg(value_cr=("value_cr", "max"), share=("share", "max"), known_at=("known_at", "max")))
        wide = agg.pivot_table(index=["entity_id", "fiscal_year"],
                               columns="side", values="value_cr", aggfunc="max").reset_index()
        share_wide = agg.pivot_table(index=["entity_id", "fiscal_year"],
                                     columns="side", values="share", aggfunc="max").reset_index()
        known_wide = agg.pivot_table(index=["entity_id", "fiscal_year"],
                                     columns="side", values="known_at", aggfunc="max").reset_index()
        key = list(zip(r["entity_id"], r["period_end"]))
        exp_map = {(e, f): v for e, f, v in zip(wide["entity_id"], wide["fiscal_year"],
                                                wide.get("export", pd.Series([np.nan] * len(wide))))}
        imp_map = {(e, f): v for e, f, v in zip(wide["entity_id"], wide["fiscal_year"],
                                                wide.get("import", pd.Series([np.nan] * len(wide))))}
        exp_share_map = {(e, f): v for e, f, v in zip(share_wide["entity_id"], share_wide["fiscal_year"],
                                                      share_wide.get("export", pd.Series([np.nan] * len(share_wide))))}
        imp_share_map = {(e, f): v for e, f, v in zip(share_wide["entity_id"], share_wide["fiscal_year"],
                                                      share_wide.get("import", pd.Series([np.nan] * len(share_wide))))}
        cust_map = {(e, f): v for e, f, v in zip(share_wide["entity_id"], share_wide["fiscal_year"],
                                                 share_wide.get("customer", pd.Series([np.nan] * len(share_wide))))}
        cust_cr = {(e, f): v for e, f, v in zip(wide["entity_id"], wide["fiscal_year"],
                                                wide.get("customer", pd.Series([np.nan] * len(wide))))}
        ar_known = {}
        for side in ("export", "import", "customer"):
            if side in known_wide:
                for e, f, v in zip(known_wide["entity_id"], known_wide["fiscal_year"], known_wide[side]):
                    ar_known[(e, f)] = max(ar_known.get((e, f), pd.Timestamp.min), pd.Timestamp(v)) \
                        if pd.notna(v) else ar_known.get((e, f), pd.Timestamp.min)
        ytd = pd.to_numeric(r.get("ytd_RevenueFromOperations"), errors="coerce")
        denom_cr = (ytd.fillna(rev) / 1e7).to_numpy()
        for i, k in enumerate(key):
            if k not in exp_map and k not in imp_map and k not in cust_map and k not in exp_share_map:
                continue
            d = denom_cr[i]
            ok = np.isfinite(d) and abs(d * 1e7) >= MIN_REV_INR
            ev, iv = exp_map.get(k, np.nan), imp_map.get(k, np.nan)
            r.loc[r.index[i], "export_revenue_cr"] = ev
            r.loc[r.index[i], "import_outgo_cr"] = iv
            if ok:
                es = ev / d if ev is not None and np.isfinite(ev) else np.nan
                if not (es is not None and np.isfinite(es) and 0.0 <= es <= 1.0):
                    es_pct = exp_share_map.get(k, np.nan)
                    es = es_pct if (es_pct is not None and np.isfinite(es_pct) and 0.0 <= es_pct <= 1.0) else np.nan
                is_ = iv / d if iv is not None and np.isfinite(iv) else np.nan
                if not (is_ is not None and np.isfinite(is_) and 0.0 <= is_ <= 1.5):
                    is_pct = imp_share_map.get(k, np.nan)
                    is_ = is_pct if (is_pct is not None and np.isfinite(is_pct) and 0.0 <= is_pct <= 1.0) else np.nan
                r.loc[r.index[i], "export_share"] = es
                r.loc[r.index[i], "import_share"] = is_
                if es is not None and is_ is not None and np.isfinite(es) and np.isfinite(is_):
                    r.loc[r.index[i], "net_fx_share"] = es - is_
                cs = cust_map.get(k, np.nan)
                if cs is None or not np.isfinite(cs):
                    cv = cust_cr.get(k, np.nan)
                    cs = cv / d if cv is not None and np.isfinite(cv) else np.nan
                r.loc[r.index[i], "top_customer_share"] = cs if (cs is not None and np.isfinite(cs)
                                                                and 0.0 <= cs <= 1.0) else np.nan
            ak = ar_known.get(k)
            if ak is not None and ak is not pd.Timestamp.min:
                known.iloc[i] = max(known.iloc[i], ak)
    out = pd.DataFrame({
        "entity_id": r["entity_id"].astype(str), "isin": r["isin"].astype(str),
        "period_end": r["period_end"], "known_at": known, "basis": r["basis"].astype(str),
        "revenue_inr": r["revenue_inr"], "raw_material_to_rev": r["raw_material_to_rev"],
        "purchase_stock_to_rev": r["purchase_stock_to_rev"], "employee_to_rev": r["employee_to_rev"],
        "finance_to_rev": r["finance_to_rev"], "gross_input_margin": r["gross_input_margin"],
        "capex_to_rev": r["capex_to_rev"], "inventory_to_rev": r["inventory_to_rev"],
        "export_revenue_cr": r["export_revenue_cr"], "export_share": r["export_share"],
        "import_outgo_cr": r["import_outgo_cr"], "import_share": r["import_share"],
        "net_fx_share": r["net_fx_share"], "top_customer_share": r["top_customer_share"],
        "run_id": run_id, "src_table": "results_key+results_facts+ar_facts",
        "src_doc": r["file"].astype(str), "src_page": np.nan, "src_row": np.nan,
        "derivation_method": "results_key ratios (guard |rev|>=1e5 INR); AR FX/exports overlay at fiscal year-end, known_at=max(filing, AR); causal basis applied in monthly panel",
    })
    return out.sort_values(["entity_id", "isin", "known_at", "period_end"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Capacity / volume
# --------------------------------------------------------------------------- #
def _cap_clean(df: pd.DataFrame, kind_col: str) -> pd.DataFrame:
    df = df.copy()
    df["value_num"] = pd.to_numeric(df["value"], errors="coerce")
    df = df[df["value_num"].notna()].copy()
    util = df[kind_col].eq("utilisation")
    adj = [utilisation_pct(v, u) if k == "utilisation" else v
           for v, u, k in zip(df["value_num"], df["unit"], df[kind_col])]
    df["value_num"] = adj
    df[kind_col] = np.where(util & df["value_num"].isna(), "other", df[kind_col])
    neg_cap = df[kind_col].isin(["capacity", "volume"]) & (df["value_num"] < 0)
    df = df[~neg_cap].copy()
    df["unit_norm"] = df["unit"].map(clean_unit)
    return df


def load_capacity_volume(con, ent: pd.DataFrame, universe_entities: set[str], run_id: str) -> pd.DataFrame:
    frames = []
    if _has_table(con, "ar_facts"):
        df = con.execute(
            """SELECT isin, doc_id, page, category, item, value, unit, fiscal_year, known_at_utc
               FROM ar_facts
               WHERE lower(category) IN ('capacity', 'production', 'fleet_capacity')
                 AND value IS NOT NULL""").df()
        if len(df):
            df["kind"] = np.where(df["category"].astype("string").str.lower().eq("production"), "volume",
                                  np.where(df["unit"].astype("string").str.strip().eq("%"), "utilisation", "capacity"))
            df["known_at"] = pd.to_datetime(df["known_at_utc"], errors="coerce", utc=True).dt.tz_localize(None)
            df["period_end"] = pd.to_datetime(df["fiscal_year"], errors="coerce").dt.normalize()
            df["label"] = df["item"].astype(str)
            df["src_table"], df["src_doc"] = "ar_facts", df["doc_id"].astype(str)
            df["src_page"], df["src_row"] = df["page"], np.nan
            frames.append(df)
    if _has_table(con, "cc_items"):
        df = con.execute(
            """SELECT c.doc_id, c.list_name, c.isin, c.metric, c.value, c.unit, c.period,
                      c.statement, c.quote, c.filed_at, c.known_at_utc, k.direction_supported
               FROM cc_items c LEFT JOIN cc_item_checks k
                 ON c.doc_id = k.doc_id AND c.list_name = k.list_name AND c.idx = k.idx
               WHERE c.list_name IN ('capacity_and_projects', 'pricing_and_competition')
                 AND c.value IS NOT NULL""").df()
        if len(df):
            df = df[df["direction_supported"].isna() | (df["direction_supported"] != 0)].copy()
            kinds = [classify_metric(m) for m in df["metric"]]
            kinds = ["realisation" if k == "realisation" and ln == "pricing_and_competition" else k
                     for k, ln in zip(kinds, df["list_name"])]
            df["kind"] = kinds
            df["known_at"] = pd.to_datetime(df["known_at_utc"], errors="coerce", utc=True).dt.tz_localize(None)
            df["period_end"] = pd.NaT
            df["label"] = df["metric"].astype("string").fillna(df["statement"].astype("string")).astype(str)
            df["src_table"], df["src_doc"] = "cc_items", df["doc_id"].astype(str)
            df["src_page"], df["src_row"] = np.nan, df["quote"].astype(str)
            frames.append(df)
    if _has_table(con, "deck_facts"):
        df = con.execute(
            """SELECT isin, sha256, page_no, metric, value, unit, period, known_at_utc
               FROM deck_facts WHERE value IS NOT NULL AND metric IS NOT NULL AND (
                 lower(metric) LIKE '%capacit%' OR lower(metric) LIKE '%utilis%'
                 OR lower(metric) LIKE '%utiliz%' OR lower(metric) LIKE '%realis%'
                 OR lower(metric) LIKE '%realiz%' OR lower(metric) LIKE '%volume%'
                 OR lower(metric) LIKE '%production%' OR lower(metric) LIKE '%dispatch%')""").df()
        if len(df):
            kinds = [classify_metric(m) for m in df["metric"]]
            df = df[np.array(kinds) != "other"].copy()
            df["kind"] = [k for k in kinds if k != "other"]
            df["known_at"] = pd.to_datetime(df["known_at_utc"], errors="coerce", utc=True).dt.tz_localize(None)
            df["period_end"] = pd.NaT
            df["label"] = df["metric"].astype(str)
            df["src_table"], df["src_doc"] = "deck_facts", df["sha256"].astype(str)
            df["src_page"], df["src_row"] = df["page_no"], np.nan
            frames.append(df)
    if not frames:
        return pd.DataFrame(columns=["entity_id", "isin", "known_at", "period_end", "kind", "value",
                                     "unit", "label", "run_id", "src_table", "src_doc", "src_page",
                                     "src_row", "derivation_method"])
    all_df = pd.concat(frames, ignore_index=True, sort=False)
    all_df = all_df.dropna(subset=["isin", "known_at"]).copy()
    # Time-aware (T-307 r3): segment whose window holds known_at; no fan-out.
    all_df = fw._attach_entity(all_df, con, isin_col="isin", date_col="known_at", how="inner")
    all_df["entity_id"] = all_df["entity_id"].astype(str)
    if universe_entities:
        all_df = all_df[all_df["entity_id"].isin(universe_entities)].copy()
    all_df = _cap_clean(all_df, "kind")
    out = pd.DataFrame({
        "entity_id": all_df["entity_id"].astype(str), "isin": all_df["isin"].astype(str),
        "known_at": pd.to_datetime(all_df["known_at"]), "period_end": all_df["period_end"],
        "kind": all_df["kind"].astype(str), "value": pd.to_numeric(all_df["value_num"], errors="coerce"),
        "unit": all_df["unit_norm"].astype(str), "label": all_df["label"].astype(str),
        "run_id": run_id, "src_table": all_df["src_table"].astype(str),
        "src_doc": all_df["src_doc"].astype(str), "src_page": all_df["src_page"],
        "src_row": all_df["src_row"],
        "derivation_method": "ar_facts capacity/production + cc_items (checked) + deck_facts keyword kinds; utilisation % bounded [0,150], negative capacity/volume rejected",
    })
    return out.sort_values(["entity_id", "isin", "known_at", "kind"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Order book
# --------------------------------------------------------------------------- #
def build_order_book(con, ent: pd.DataFrame, universe_entities: set[str], run_id: str) -> pd.DataFrame:
    rows = []

    def add(entity, isin, known, kind, value_cr, value_usd, months, text, src_table, src_doc, src_page, src_row):
        rows.append({"entity_id": str(entity), "isin": str(isin), "known_at": known, "kind": kind,
                     "value_cr": value_cr, "value_usd_mn": value_usd, "duration_months": months,
                     "label": str(text or "")[:300], "run_id": run_id, "src_table": src_table,
                     "src_doc": str(src_doc or ""), "src_page": src_page, "src_row": src_row,
                     "derivation_method": "order/PIT rules in module docstring; outliers >5e5 cr excluded, court/tax excluded"})

    # Time-aware (T-307 r3): each dated row picks the segment whose window holds its
    # known_at_utc IST day; a reused ISIN never lands on both segments. ``ent`` (the
    # windows frame from _entity_map) is the fallback source when con has no windows.
    windows = fw._windows_from_map(ent) if ent is not None and len(ent) else fw._isin_windows(con)
    all_ents = {e for segs in windows.values() for _vf, _vt, e in segs}

    def ent_for(isin, known):
        if not isin or str(isin) not in windows:
            return None
        day = fw.ist_date(pd.Series([known])).iloc[0] if pd.notna(known) else None
        return entity_for_isin(windows, str(isin), day)

    if _has_table(con, "ar_facts"):
        df = con.execute(
            """SELECT isin, doc_id, page, item, value, unit, known_at_utc FROM ar_facts
               WHERE lower(category) = 'order_book' AND value IS NOT NULL""").df()
        for r in df.itertuples(index=False):
            v = money_to_cr(r.value, r.unit)
            if v is None or is_order_outlier(v):
                continue
            e = ent_for(str(r.isin), r.known_at_utc)
            if e and (not universe_entities or e in universe_entities):
                add(e, r.isin, r.known_at_utc, "backlog_ar", v, None, None, r.item,
                    "ar_facts", r.doc_id, r.page, None)
    if _has_table(con, "cc_items"):
        df = con.execute(
            """SELECT c.doc_id, c.isin, c.value, c.unit, c.known_at_utc, c.statement, k.direction_supported
               FROM cc_items c LEFT JOIN cc_item_checks k
                 ON c.doc_id = k.doc_id AND c.list_name = k.list_name AND c.idx = k.idx
               WHERE c.list_name = 'order_book' AND c.value IS NOT NULL""").df()
        df = df[df["direction_supported"].isna() | (df["direction_supported"] != 0)]
        for r in df.itertuples(index=False):
            v = money_to_cr(r.value, r.unit)
            usd = None
            if "million" in _norm_unit(r.unit) and "usd" in _norm_unit(r.unit):
                try:
                    usd = float(r.value)
                except (TypeError, ValueError):
                    usd = None
            if v is not None and is_order_outlier(v):
                continue
            e = ent_for(str(r.isin), r.known_at_utc)
            if e and (not universe_entities or e in universe_entities) and (v is not None or usd is not None):
                add(e, r.isin, r.known_at_utc, "backlog_cc", v, usd, None, r.statement,
                    "cc_items", r.doc_id, None, None)
    if _has_table(con, "tg_orders"):
        df = con.execute(
            """SELECT isin, order_id, value_cr, duration_months, description, known_at_utc
               FROM tg_orders WHERE value_cr IS NOT NULL""").df()
        for r in df.itertuples(index=False):
            if is_order_outlier(r.value_cr):
                continue
            e = ent_for(str(r.isin), r.known_at_utc)
            if e and (not universe_entities or e in universe_entities):
                add(e, r.isin, r.known_at_utc, "inflow_tg", float(r.value_cr), None,
                    r.duration_months, r.description, "tg_orders", r.order_id, None, None)
    if _has_table(con, "bse_ann"):
        bse_cols = set(con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='bse_ann'").df()["column_name"])
        scrip_sel = "SCRIP_CD" if "SCRIP_CD" in bse_cols else "NULL AS SCRIP_CD"
        sym_sel = "symbol" if "symbol" in bse_cols else "NULL AS symbol"
        q = f"""SELECT NEWSID, {scrip_sel}, {sym_sel}, HEADLINE, NEWSSUB, known_at_utc FROM bse_ann
                WHERE known_at_utc IS NOT NULL
                  AND (lower(HEADLINE) LIKE '%order%' OR lower(NEWSSUB) LIKE '%order%')"""
        df = con.execute(q).df()
        scrip_to_isin: dict[str, str] = {}
        if _has_table(con, "bse_code_isin"):
            bc = con.execute("SELECT CAST(sc_code AS VARCHAR) sc, isin FROM bse_code_isin WHERE isin IS NOT NULL").df()
            for a, b in zip(bc.get("sc", []), bc.get("isin", [])):
                s = str(a or "").strip().removesuffix(".0").lstrip("0")
                if s:
                    scrip_to_isin[s] = str(b).upper()
        sym_to_isin: dict[str, str] = {}
        if _has_table(con, "entity"):
            ec = con.execute("SELECT latest_symbol, latest_isin FROM entity WHERE latest_symbol IS NOT NULL AND latest_isin IS NOT NULL").df()
            for a, b in zip(ec.get("latest_symbol", []), ec.get("latest_isin", [])):
                sym_to_isin[str(a).strip().upper()] = str(b).upper()
        if _has_table(con, "nse_symbol_isin"):
            nc = con.execute("SELECT symbol, isin FROM nse_symbol_isin WHERE symbol IS NOT NULL AND isin IS NOT NULL").df()
            for a, b in zip(nc.get("symbol", []), nc.get("isin", [])):
                sym_to_isin.setdefault(str(a).strip().upper(), str(b).upper())
        seen: set = set()
        for r in df.itertuples(index=False):
            headline = re.sub(r"<[^>]+>", " ", str(r.HEADLINE or ""))[:2000]
            subj = str(r.NEWSSUB or "")[:500]
            text = f"{subj} {headline}"
            if is_court_tax_order(text):
                continue
            # Cheap pre-filter: a win verb or the prescribed size label must appear
            # in the headline/subject window, else the full table parse cannot fire.
            window = (headline + " " + subj)[:2500]
            if not (order_wins.WIN.search(window) or "broad consideration" in window.lower()):
                continue
            sc_raw = "" if pd.isna(r.SCRIP_CD) else str(r.SCRIP_CD).strip().removesuffix(".0").lstrip("0")
            sym_raw = "" if pd.isna(r.symbol) else str(r.symbol).strip().upper()
            isin = scrip_to_isin.get(sc_raw) or sym_to_isin.get(sym_raw)
            e = ent_for(isin, r.known_at_utc) if isin else (sym_raw if sym_raw in all_ents else None)
            if not e or (universe_entities and e not in universe_entities):
                continue
            try:
                recs = order_wins.parse(headline, headline + " " + subj)
            except Exception:  # noqa: BLE001 - one bad headline must not stop the build
                continue
            for rec in recs:
                v = rec.get("value_cr")
                if v is None or is_order_outlier(v):
                    continue
                key = (e, str(r.known_at_utc)[:10], round(float(v), 2))
                if key in seen:
                    continue
                seen.add(key)
                known = pd.Timestamp(r.known_at_utc)
                add(e, isin or sym_raw, known, "inflow_bse", float(v), rec.get("value_usd_mn"),
                    rec.get("duration_months"), rec.get("awarder") or headline,
                    "bse_ann", r.NEWSID, None, rec.get("quote"))
    out = pd.DataFrame(rows)
    if out.empty:
        return pd.DataFrame(columns=["entity_id", "isin", "known_at", "kind", "value_cr", "value_usd_mn",
                                     "duration_months", "label", "run_id", "src_table", "src_doc",
                                     "src_page", "src_row", "derivation_method"])
    out["known_at"] = pd.to_datetime(out["known_at"], errors="coerce", utc=True).dt.tz_localize(None)
    out = out.dropna(subset=["known_at"]).copy()
    out["entity_id"] = out["entity_id"].astype(str)
    return out.sort_values(["entity_id", "isin", "known_at", "kind"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Commodity / FX series
# --------------------------------------------------------------------------- #
def build_commodity_series(commodity_dir: Path, equity_db: Path | None, run_id: str) -> pd.DataFrame:
    rows: list[dict] = []
    csv_path = Path(commodity_dir) / "commodity_series.csv" if commodity_dir else None
    official_codes: set[str] = set()
    if csv_path and csv_path.exists():
        df = pd.read_csv(csv_path)
        for r in df.itertuples(index=False):
            d = pd.to_datetime(r.date, errors="coerce")
            if pd.isna(d):
                continue
            known = pd.to_datetime(r.known_at, errors="coerce", utc=True)
            known = known.tz_localize(None) if known.tzinfo else known
            rows.append({"series_code": str(r.series_code), "obs_date": d.normalize(),
                         "close": float(r.close), "unit": str(r.unit or ""),
                         "known_at": known, "pit_conf": float(r.pit_conf),
                         "source": str(r.source), "run_id": run_id,
                         "src_table": "fetch_commodity_series",
                         "src_doc": "commodity_series.csv", "src_page": np.nan,
                         "src_row": f"{r.series_code}:{r.date}",
                         "derivation_method": "official free fetch (pink workbook date / FRED lag / RBI 13:00 IST)"})
            official_codes.add(str(r.series_code))
    if equity_db and Path(equity_db).exists():
        eq = connect_ro(equity_db, timeout_s=120)
        try:
            try:
                cur = eq.execute("SELECT date, commodity, close, adj_close, source FROM mkt_commodity_daily")
                cols = [d[0] for d in cur.description]
                daily = pd.DataFrame(cur.fetchall(), columns=cols)
            except Exception:  # noqa: BLE001
                daily = pd.DataFrame()
            try:
                cur = eq.execute("SELECT month, series, unit, value, source FROM mkt_commodity_monthly")
                cols = [d[0] for d in cur.description]
                monthly = pd.DataFrame(cur.fetchall(), columns=cols)
            except Exception:  # noqa: BLE001
                monthly = pd.DataFrame()
        finally:
            eq.close()
        for r in daily.itertuples(index=False):
            d = pd.to_datetime(r.date, errors="coerce")
            v = r.close if r.close is not None else r.adj_close
            if pd.isna(d) or v is None:
                continue
            known, pit = commodity_known_at(d.date(), "daily")
            rows.append({"series_code": f"daily_{slug(r.commodity)}", "obs_date": d.normalize(),
                         "close": float(v), "unit": "", "known_at": known, "pit_conf": pit,
                         "source": str(r.source or "mkt_commodity_daily"), "run_id": run_id,
                         "src_table": "mkt_commodity_daily", "src_doc": str(r.commodity),
                         "src_page": np.nan, "src_row": f"{r.commodity}:{r.date}",
                         "derivation_method": "held daily close stamped obs_date+1d (no close-date look-ahead)"})
        for r in monthly.itertuples(index=False):
            code = slug(r.series)
            if code in official_codes or any(code in c or c.lstrip("wb_") == code for c in official_codes):
                continue
            d = pd.to_datetime(str(r.month) + "-01", errors="coerce")
            if pd.isna(d):
                continue
            month_end = (d + pd.offsets.MonthEnd(0)).normalize()
            known, pit = commodity_known_at(month_end.date(), "monthly")
            rows.append({"series_code": code, "obs_date": month_end, "close": float(r.value),
                         "unit": str(r.unit or ""), "known_at": known, "pit_conf": pit,
                         "source": str(r.source or "mkt_commodity_monthly"), "run_id": run_id,
                         "src_table": "mkt_commodity_monthly", "src_doc": str(r.series),
                         "src_page": np.nan, "src_row": f"{r.series}:{r.month}",
                         "derivation_method": "held World Bank monthly stamped month_end+7d"})
    out = pd.DataFrame(rows)
    if out.empty:
        return pd.DataFrame(columns=["series_code", "obs_date", "close", "unit", "known_at", "pit_conf",
                                     "source", "run_id", "src_table", "src_doc", "src_page", "src_row",
                                     "derivation_method"])
    out = (out.sort_values(["series_code", "obs_date", "known_at"])
           .drop_duplicates(["series_code", "obs_date"], keep="first").reset_index(drop=True))
    return out


# --------------------------------------------------------------------------- #
# Monthly PIT panel
# --------------------------------------------------------------------------- #
COST_COLS = ["raw_material_to_rev", "capex_to_rev", "inventory_to_rev", "export_share",
             "import_share", "net_fx_share", "top_customer_share"]
PANEL_COLS = (["date", "entity_id", "isin"] + COST_COLS +
              ["capacity_utilisation_pct", "capacity_yoy_pct", "volume_yoy_pct",
               "order_book_to_rev", "order_inflow_6m_to_rev", "order_inflow_12m_to_rev",
               "revenue_inr", "known_at", "run_id", "src_table", "src_doc", "src_page",
               "src_row", "derivation_method"])


def build_monthly_panel(cost: pd.DataFrame, cap: pd.DataFrame, orders: pd.DataFrame,
                        universe: pd.DataFrame, dates: pd.DatetimeIndex, run_id: str) -> pd.DataFrame:
    """As-of panel: for each (date, entity) only rows with ``known_at <= date`` count.
    Ratio columns come from the causally chosen basis (Consolidated once >= 4
    distinct Consolidated period_ends are known by ``date``, else Standalone)."""
    dates_idx = pd.DatetimeIndex(sorted(pd.to_datetime(dates).normalize().unique()))
    dates_ns = dates_idx.to_numpy(dtype="datetime64[ns]")
    n_dates = len(dates_idx)
    entities = sorted(universe["entity_id"].astype(str).unique())
    isin_map = universe.drop_duplicates("entity_id").set_index("entity_id")["isin"].astype(str).to_dict()

    # Pre-group inputs by entity_id (O(N) once instead of O(E * T * N) DataFrame slicing).
    cost_by_ent_basis: dict[tuple[str, str], pd.DataFrame] = {}
    cons_known_first: dict[str, np.ndarray] = {}
    if cost is not None and len(cost):
        c = cost.copy()
        c["known_at"] = pd.to_datetime(c["known_at"]).dt.normalize()
        c["period_end"] = pd.to_datetime(c["period_end"]).dt.normalize()
        c["entity_id"] = c["entity_id"].astype(str)
        c = c.dropna(subset=["known_at", "period_end"]).sort_values(["entity_id", "basis", "known_at", "period_end"])
        for (ent, bas), g in c.groupby(["entity_id", "basis"], sort=False):
            cost_by_ent_basis[(str(ent), str(bas))] = g.reset_index(drop=True)
            if str(bas) == "Consolidated":
                first_pe = g.groupby("period_end", as_index=False)["known_at"].min()
                cons_known_first[str(ent)] = np.sort(first_pe["known_at"].to_numpy(dtype="datetime64[ns]"))

    cap_by_ent_kind: dict[tuple[str, str], dict] = {}
    if cap is not None and len(cap):
        cp = cap.copy()
        cp["known_at"] = pd.to_datetime(cp["known_at"]).dt.normalize()
        cp["value"] = pd.to_numeric(cp["value"], errors="coerce")
        cp["entity_id"] = cp["entity_id"].astype(str)
        cp = cp.dropna(subset=["known_at", "value"]).sort_values(["entity_id", "kind", "known_at"])
        for (ent, knd), g in cp.groupby(["entity_id", "kind"], sort=False):
            g = g.reset_index(drop=True)
            units_l = g["unit"].astype(str).str.lower().to_numpy()
            by_unit: dict[str, tuple[np.ndarray, np.ndarray]] = {}
            for u_val in np.unique(units_l):
                mask = units_l == u_val
                by_unit[str(u_val)] = (
                    g.loc[mask, "known_at"].to_numpy(dtype="datetime64[ns]"),
                    g.loc[mask, "value"].to_numpy(dtype=float),
                )
            cap_by_ent_kind[(str(ent), str(knd))] = {
                "known": g["known_at"].to_numpy(dtype="datetime64[ns]"),
                "val": g["value"].to_numpy(dtype=float),
                "unit": units_l,
                "by_unit": by_unit,
            }

    backlog_by_ent: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    inflow_by_ent: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    if orders is not None and len(orders):
        od = orders.copy()
        od["known_at"] = pd.to_datetime(od["known_at"]).dt.normalize()
        od["value_cr"] = pd.to_numeric(od["value_cr"], errors="coerce")
        od["entity_id"] = od["entity_id"].astype(str)
        od = od.dropna(subset=["known_at"]).sort_values(["entity_id", "known_at"])
        bl = od[od["kind"].isin(["backlog_ar", "backlog_cc"])]
        for ent, g in bl.groupby("entity_id", sort=False):
            backlog_by_ent[str(ent)] = (
                g["known_at"].to_numpy(dtype="datetime64[ns]"),
                g["value_cr"].to_numpy(dtype=float),
            )
        inf = od[od["kind"].isin(["inflow_tg", "inflow_bse"]) & od["value_cr"].notna()]
        for ent, g in inf.groupby("entity_id", sort=False):
            inflow_by_ent[str(ent)] = (
                g["known_at"].to_numpy(dtype="datetime64[ns]"),
                np.cumsum(g["value_cr"].to_numpy(dtype=float)),
            )

    stale_ns = np.timedelta64(STALE_DAYS, "D")
    year_ns = np.timedelta64(365, "D")
    half_year_ns = np.timedelta64(182, "D")

    chunks: list[pd.DataFrame] = []
    out_val_cols = (COST_COLS +
                    ["capacity_utilisation_pct", "capacity_yoy_pct", "volume_yoy_pct",
                     "order_book_to_rev", "order_inflow_6m_to_rev", "order_inflow_12m_to_rev",
                     "revenue_inr"])
    for ent in entities:
        isin_arr = np.full(n_dates, isin_map.get(ent, ""), dtype=object)
        arrs = {c: np.full(n_dates, np.nan, dtype=float) for c in out_val_cols}
        known_max = np.full(n_dates, np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
        ttm_cr = np.full(n_dates, np.nan, dtype=float)

        # 1) Cost / trade structure with causal basis
        ck = cons_known_first.get(ent)
        n_cons_arr = np.searchsorted(ck, dates_ns, side="right") if ck is not None else np.zeros(n_dates, dtype=int)
        for bas_name, use_mask in (("Consolidated", n_cons_arr >= 4), ("Standalone", n_cons_arr < 4)):
            if not use_mask.any():
                continue
            g = cost_by_ent_basis.get((ent, bas_name))
            if g is None or g.empty:
                continue
            g_known = g["known_at"].to_numpy(dtype="datetime64[ns]")
            g_pe = g["period_end"].to_numpy(dtype="datetime64[ns]")
            g_isin = g["isin"].astype(str).to_numpy()
            g_rev = pd.to_numeric(g["revenue_inr"], errors="coerce").to_numpy(dtype=float)
            g_cost = {col: pd.to_numeric(g[col], errors="coerce").to_numpy(dtype=float) for col in COST_COLS}
            idxs = np.searchsorted(g_known, dates_ns, side="right")
            # Precompute cumulative max period_end and TTM revenue per filing prefix
            n_g = len(g_pe)
            cum_max_pe = np.maximum.accumulate(g_pe)
            ttm_by_end = np.full(n_g, np.nan, dtype=float)
            pe_map: dict[np.datetime64, float] = {}
            for k_pos in range(n_g):
                pe_map[g_pe[k_pos]] = g_rev[k_pos]
                if len(pe_map) >= 4:
                    last4 = [pe_map[k] for k in sorted(pe_map.keys())[-4:]]
                    if all(np.isfinite(v) for v in last4):
                        ttm_by_end[k_pos] = float(sum(last4)) / 1e7
            for t_i in np.flatnonzero(use_mask):
                end = int(idxs[t_i])
                if end == 0:
                    continue
                row_i = end - 1
                if (dates_ns[t_i] - cum_max_pe[row_i]) > stale_ns:
                    continue
                isin_arr[t_i] = g_isin[row_i]
                arrs["revenue_inr"][t_i] = g_rev[row_i]
                for col in COST_COLS:
                    arrs[col][t_i] = g_cost[col][row_i]
                known_max[t_i] = g_known[row_i]
                ttm_cr[t_i] = ttm_by_end[row_i]

        # 2) Capacity / volume as-of values and YoY
        u_rec = cap_by_ent_kind.get((ent, "utilisation"))
        if u_rec is not None:
            u_idx = np.searchsorted(u_rec["known"], dates_ns, side="right") - 1
            valid = u_idx >= 0
            if valid.any():
                arrs["capacity_utilisation_pct"] = np.where(valid, u_rec["val"][np.maximum(u_idx, 0)], np.nan)
                uk = u_rec["known"][np.maximum(u_idx, 0)]
                known_max = np.where(valid & (np.isnat(known_max) | (uk > known_max)), uk, known_max)

        for knd, col_name in (("capacity", "capacity_yoy_pct"), ("volume", "volume_yoy_pct")):
            k_rec = cap_by_ent_kind.get((ent, knd))
            if k_rec is None:
                continue
            k_idx = np.searchsorted(k_rec["known"], dates_ns, side="right") - 1
            for t_i in np.flatnonzero(k_idx >= 0):
                pos = int(k_idx[t_i])
                cur_v = k_rec["val"][pos]
                if not np.isfinite(cur_v):
                    continue
                unit_l = str(k_rec["unit"][pos])
                u_known, u_vals = k_rec["by_unit"][unit_l]
                p_pos = int(np.searchsorted(u_known, dates_ns[t_i] - year_ns, side="right")) - 1
                if p_pos >= 0:
                    prev_v = u_vals[p_pos]
                    if np.isfinite(prev_v) and prev_v > 0:
                        arrs[col_name][t_i] = float(cur_v / prev_v - 1.0)
                        ck_val = k_rec["known"][pos]
                        if np.isnat(known_max[t_i]) or ck_val > known_max[t_i]:
                            known_max[t_i] = ck_val

        # 3) Order book backlog and 6m/12m inflows over TTM revenue
        valid_ttm = np.isfinite(ttm_cr) & (ttm_cr > 0)
        if valid_ttm.any():
            bl_rec = backlog_by_ent.get(ent)
            if bl_rec is not None:
                b_k, b_v = bl_rec
                b_idx = np.searchsorted(b_k, dates_ns, side="right") - 1
                mask = valid_ttm & (b_idx >= 0)
                if mask.any():
                    sel = np.maximum(b_idx, 0)
                    arrs["order_book_to_rev"] = np.where(
                        mask & np.isfinite(b_v[sel]), b_v[sel] / np.where(valid_ttm, ttm_cr, 1.0), np.nan)
                    bk = b_k[sel]
                    known_max = np.where(mask & (np.isnat(known_max) | (bk > known_max)), bk, known_max)
            inf_rec = inflow_by_ent.get(ent)
            if inf_rec is not None:
                i_k, i_csum = inf_rec
                hi_idx = np.searchsorted(i_k, dates_ns, side="right") - 1
                lo12_idx = np.searchsorted(i_k, dates_ns - year_ns, side="right") - 1
                lo6_idx = np.searchsorted(i_k, dates_ns - half_year_ns, side="right") - 1
                has_12 = valid_ttm & (hi_idx > lo12_idx) & (hi_idx >= 0)
                if has_12.any():
                    hi_s = np.where(hi_idx >= 0, i_csum[np.maximum(hi_idx, 0)], 0.0)
                    lo12_s = np.where(lo12_idx >= 0, i_csum[np.maximum(lo12_idx, 0)], 0.0)
                    lo6_s = np.where(lo6_idx >= 0, i_csum[np.maximum(lo6_idx, 0)], 0.0)
                    arrs["order_inflow_12m_to_rev"] = np.where(has_12, (hi_s - lo12_s) / np.where(valid_ttm, ttm_cr, 1.0), np.nan)
                    arrs["order_inflow_6m_to_rev"] = np.where(has_12, (hi_s - lo6_s) / np.where(valid_ttm, ttm_cr, 1.0), np.nan)
                    ik = i_k[np.maximum(hi_idx, 0)]
                    known_max = np.where(has_12 & (np.isnat(known_max) | (ik > known_max)), ik, known_max)

        data = {"date": dates_idx, "entity_id": ent, "isin": isin_arr}
        data.update(arrs)
        data["known_at"] = pd.to_datetime(known_max)
        chunks.append(pd.DataFrame(data))

    panel = pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(columns=PANEL_COLS)
    panel["run_id"] = run_id
    panel["src_table"] = "derived:company_cost_trade_structure+company_capacity_volume+company_order_book"
    panel["src_doc"] = "monthly_quantity_panel"
    panel["src_page"] = np.nan
    panel["src_row"] = panel["entity_id"].astype(str) + ":" + pd.to_datetime(panel["date"]).dt.strftime("%Y-%m-%d")
    panel["derivation_method"] = "as-of join known_at<=date; causal basis (>=4 Cons periods); stale>270d blanked; TTM rev = last 4 chosen quarters"
    return panel[PANEL_COLS].sort_values(["entity_id", "date"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Store writing (SSD protocol A: new tmp file, sorted, indexes after load)
# --------------------------------------------------------------------------- #
SCHEMAS = {
    "company_cost_trade_structure": [
        ("entity_id", TEXT), ("isin", TEXT), ("period_end", DATE), ("known_at", TS),
        ("basis", TEXT), ("revenue_inr", DBL), ("raw_material_to_rev", DBL),
        ("purchase_stock_to_rev", DBL), ("employee_to_rev", DBL), ("finance_to_rev", DBL),
        ("gross_input_margin", DBL), ("capex_to_rev", DBL), ("inventory_to_rev", DBL),
        ("export_revenue_cr", DBL), ("export_share", DBL), ("import_outgo_cr", DBL),
        ("import_share", DBL), ("net_fx_share", DBL), ("top_customer_share", DBL),
        ("run_id", TEXT), ("src_table", TEXT), ("src_doc", TEXT), ("src_page", INT),
        ("src_row", TEXT), ("derivation_method", TEXT)],
    "company_capacity_volume": [
        ("entity_id", TEXT), ("isin", TEXT), ("known_at", TS), ("period_end", DATE),
        ("kind", TEXT), ("value", DBL), ("unit", TEXT), ("label", TEXT),
        ("run_id", TEXT), ("src_table", TEXT), ("src_doc", TEXT), ("src_page", INT),
        ("src_row", TEXT), ("derivation_method", TEXT)],
    "company_order_book": [
        ("entity_id", TEXT), ("isin", TEXT), ("known_at", TS), ("kind", TEXT),
        ("value_cr", DBL), ("value_usd_mn", DBL), ("duration_months", DBL), ("label", TEXT),
        ("run_id", TEXT), ("src_table", TEXT), ("src_doc", TEXT), ("src_page", INT),
        ("src_row", TEXT), ("derivation_method", TEXT)],
    "macro_commodity_series": [
        ("series_code", TEXT), ("obs_date", DATE), ("close", DBL), ("unit", TEXT),
        ("known_at", TS), ("pit_conf", DBL), ("source", TEXT),
        ("run_id", TEXT), ("src_table", TEXT), ("src_doc", TEXT), ("src_page", INT),
        ("src_row", TEXT), ("derivation_method", TEXT)],
    "monthly_quantity_panel": [
        ("date", DATE), ("entity_id", TEXT), ("isin", TEXT),
        ("raw_material_to_rev", DBL), ("capex_to_rev", DBL), ("inventory_to_rev", DBL),
        ("export_share", DBL), ("import_share", DBL), ("net_fx_share", DBL),
        ("top_customer_share", DBL), ("capacity_utilisation_pct", DBL),
        ("capacity_yoy_pct", DBL), ("volume_yoy_pct", DBL), ("order_book_to_rev", DBL),
        ("order_inflow_6m_to_rev", DBL), ("order_inflow_12m_to_rev", DBL),
        ("revenue_inr", DBL), ("known_at", TS),
        ("run_id", TEXT), ("src_table", TEXT), ("src_doc", TEXT), ("src_page", INT),
        ("src_row", TEXT), ("derivation_method", TEXT)],
}


def _guard_out(out: Path) -> None:
    p = str(out).replace("\\", "/").lower()
    if "/reality_engine/data/" in p or p.endswith(("truth_2026-12-08.duckdb", "truth_2026-12-10.duckdb", "truth_2026-12-11.duckdb")):
        raise ValueError(f"refusing to write live store path: {out}")


def write_store(frames: dict[str, pd.DataFrame], out: Path, run: BuildRun) -> Path:
    _guard_out(out)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    con = duckdb.connect(str(tmp))
    try:
        run.write(con)
        for name, cols in SCHEMAS.items():
            df = frames.get(name)
            ddl = ", ".join(f'"{c}" {t}' for c, t in cols)
            con.execute(f'CREATE TABLE "{name}" ({ddl})')
            if df is None or not len(df):
                continue
            use = df.copy()
            for c, t in cols:
                if c not in use:
                    use[c] = np.nan
            use = use[[c for c, _ in cols]]
            for c, t in cols:
                if t == TS:
                    use[c] = pd.to_datetime(use[c], errors="coerce")
                elif t == DATE:
                    use[c] = pd.to_datetime(use[c], errors="coerce").dt.normalize()
                elif t == DBL:
                    use[c] = pd.to_numeric(use[c], errors="coerce")
                elif t == INT:
                    use[c] = pd.to_numeric(use[c], errors="coerce").astype("Int64")
            reg = f"_eq_{name}"
            con.register(reg, use)
            con.execute(f'INSERT INTO "{name}" SELECT * FROM {reg}')
            con.unregister(reg)
        size = tmp.stat().st_size if tmp.exists() else 0
        run.finish(con, bytes_written=size, notes="T-297 economy_quantities build")
    finally:
        con.close()
    os.replace(tmp, out)
    return out


def fetch_official(commodity_dir: Path) -> dict:
    """Run/reuse the free official fetchers; any network failure is reported, not fatal."""
    from reality_engine.scripts.fetch_commodity_series import main as fetch_main

    info: dict = {"status": "ok"}
    try:
        Path(commodity_dir).mkdir(parents=True, exist_ok=True)
        # Held mkt_commodity_daily already carries USDINR history; fetch RBI 2023+
        # for explicit stamps without 300 monthly POSTs.
        rc = fetch_main(["--sources", "pink,fred,rbi", "--out", str(commodity_dir),
                         "--from", "2023-01-01", "--to", "2026-12-31"])
        info["returncode"] = rc
    except Exception as exc:  # noqa: BLE001 - offline fallback to held series is by design
        info = {"status": "failed", "reason": str(exc)[:300]}
    return info


def build(snapshot: Path, equity_db: Path, panel_path: Path, commodity_dir: Path,
          out: Path, fetch: bool, limit_entities: int | None) -> dict:
    _guard_out(Path(out))
    universe, dates = read_panel_universe(Path(panel_path), limit_entities)
    universe_entities = set(universe["entity_id"].astype(str))
    fetch_info: dict = {"status": "skipped"}
    if fetch:
        fetch_info = fetch_official(Path(commodity_dir))
    run = BuildRun.start(
        method="economy_quantities T-297", script=__file__,
        reason="W7 quantitative supply/demand/cost/trade & commodity layer",
        input_files=[str(snapshot), str(equity_db), str(panel_path)],
        model="none (script)", gateway="none", harness="python")
    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        ent = _entity_map(con)
        print("stage: results", flush=True)
        results = _load_results(con)
        print("stage: ar_trade", flush=True)
        ar_trade = _load_ar_trade(con, ent)
        cost = build_cost_trade(results, ar_trade, run.run_id)
        if universe_entities:
            cost = cost[cost["entity_id"].isin(universe_entities)].reset_index(drop=True)
        print(f"stage: capacity (cost rows={len(cost)})", flush=True)
        cap = load_capacity_volume(con, ent, universe_entities, run.run_id)
        print(f"stage: orders (cap rows={len(cap)})", flush=True)
        orders = build_order_book(con, ent, universe_entities, run.run_id)
        print(f"stage: panel prep (order rows={len(orders)})", flush=True)
    finally:
        con.close()
    macro = build_commodity_series(Path(commodity_dir), Path(equity_db) if equity_db else None, run.run_id)
    panel = build_monthly_panel(cost, cap, orders, universe, dates, run.run_id)
    print(f"stage: write (panel rows={len(panel)}, macro rows={len(macro)})", flush=True)
    frames = {"company_cost_trade_structure": cost, "company_capacity_volume": cap,
              "company_order_book": orders, "macro_commodity_series": macro,
              "monthly_quantity_panel": panel}
    write_store(frames, Path(out), run)
    size = Path(out).stat().st_size
    summary = {
        "run_id": run.run_id, "out": str(out), "bytes": size,
        "fetch_official": fetch_info,
        "universe_entities": int(len(universe)),
        "panel_dates": [str(dates.min().date()), str(dates.max().date())] if len(dates) else [],
        "tables": {},
    }
    for name, df in frames.items():
        entry = {"rows": int(len(df))}
        if "entity_id" in df:
            entry["entities"] = int(df["entity_id"].nunique())
        if name == "monthly_quantity_panel" and len(df):
            entry["known_le_date_violations"] = int((pd.to_datetime(df["known_at"]) > pd.to_datetime(df["date"])).sum())
            entry["nonnull_by_col"] = {c: int(df[c].notna().sum()) for c in df.columns
                                       if c not in ("date", "entity_id", "isin", "run_id", "src_table",
                                                    "src_doc", "src_page", "src_row", "derivation_method", "known_at")}
        if name == "macro_commodity_series" and len(df):
            entry["series"] = int(df["series_code"].nunique())
        if name == "company_order_book" and len(df):
            entry["by_kind"] = {str(k): int(v) for k, v in df["kind"].value_counts().items()}
        summary["tables"][name] = entry
    summary_path = Path(out).with_name("economy_quantities_summary.json")
    summary_path.write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--snapshot", default="D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb")
    ap.add_argument("--equity-db", default="reality_engine/data/equity_intelligence.db")
    ap.add_argument("--panel", default="D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet")
    ap.add_argument("--commodity-dir", default="D:/RealityEngine/raw/commodity_series")
    ap.add_argument("--out", default="D:/RealityEngine/ontology/economy_quantities.duckdb")
    ap.add_argument("--fetch-official", action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument("--limit-entities", type=int, default=None)
    args = ap.parse_args(argv)
    try:
        summary = build(Path(args.snapshot), Path(args.equity_db), Path(args.panel),
                        Path(args.commodity_dir), Path(args.out),
                        fetch=bool(args.fetch_official), limit_entities=args.limit_entities)
    except Exception:
        import traceback

        traceback.print_exc()
        print("BUILD FAILED (see traceback above)", flush=True)
        return 3
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
