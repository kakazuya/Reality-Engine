"""Bounded, point-in-time company profile builder (side SQLite store only).

Builds the smallest viable company profile (``POLICY_EDGE_PLAN.md`` Section 3)
strictly from data known on or before ``as_of``:

* universe: non-quarantined companies (excluding ``substrate_quarantine`` and
  synthetic ``INE_AUTO%``) that actually traded in ``[as_of-7d, as_of]`` in
  ``daily_price_delivery`` -- strictly no post-``as_of`` rows, and **never**
  filtered by today's ``is_active=1``;
* cleaned ``decks.db`` presentation segment/product/geography/plant facts with
  ``deck.known_at <= as_of``;
* indexed ``ar_facts.db`` segment / export / geography notes with
  ``filed_at <= as_of`` (graceful fallback when absent or unavailable);
* ``company_industry`` coarse industry metadata;
* 20-day median daily ``turnover_lacs`` (``<= as_of``) and a
  ``was_trading_on_as_of`` flag.

Missing segment / geography shares are never imputed to 0; when segments or
geography exposure are missing, ``data_quality.confidence_cap`` is ``low``.

CLI::

    python -B -m reality_engine.scripts.policy_edge.profile_builder build \
        --as-of 2024-07-23 --out D:/RealityEngine/experiments/policy_edge_20261223/profiles.db \
        --limit 50
    python -B -m reality_engine.scripts.policy_edge.profile_builder show \
        --db D:/RealityEngine/experiments/policy_edge_20261223/profiles.db --isin INE...
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import statistics
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from reality_engine.db.readonly import QueryTimeout, connect_ro
from reality_engine.scripts.policy_edge import (
    DEFAULT_AR_FACTS_DB,
    DEFAULT_DECKS_DB,
    DEFAULT_EI_DB,
    ensure_side_dir,
    guard_output_path,
)
from reality_engine.scripts.policy_edge.segment_clean import (
    SCOPE_KINDS,
    clean_facts,
    is_geography_name,
    load_presentation_facts,
)

ARCHETYPES = (
    "regulated_utility",
    "tollbooth_exchange",
    "bank_nbfc",
    "commodity_upstream",
    "converter_oem",
    "branded_consumer",
    "epc_infra",
    "software_services",
    "pharma_cdmo",
    "trading_distribution",
    "holding_co",
    "unknown",
)

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _iso_date(value: str) -> str:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError as exc:
        raise ValueError(f"invalid as_of date {value!r}; expected YYYY-MM-DD") from exc


def _fy_label(as_of: str) -> str:
    d = date.fromisoformat(as_of)
    end_year = d.year + 1 if d.month >= 4 else d.year
    return f"FY{end_year % 100:02d}"


def parse_number(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(float(raw)) else None
    s = str(raw).strip()
    if not s:
        return None
    s = s.replace(",", "").replace("₹", "").replace("\u20b9", "")
    s = re.sub(r"(?i)\b(?:rs\.?|inr|crores?|crore|cr|lakhs?|lakh|mn|bn|mtpa|mt|gw|spindles)\b", "", s)
    s = s.replace("~", "").strip()
    neg = (s.startswith("(") and s.endswith(")")) or s.startswith("-")
    s = s.strip("()")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        val = float(m.group(0))
    except ValueError:
        return None
    if neg and val > 0:
        val = -val
    return val if math.isfinite(val) else None


def _slug(text: Any) -> str:
    s = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^0-9A-Za-z]+", "_", s.lower()).strip("_")
    return s[:64] or "unknown"


def _share_percent(row: dict[str, Any]) -> float | None:
    unit = str(row.get("unit") or "").strip().lower()
    fk = str(row.get("figure_kind") or "").strip().lower()
    amount = str(row.get("amount") or "").strip()
    if unit in {"%", "percent", "percentage", "pct"} or fk == "percent" or amount.endswith("%"):
        v = parse_number(amount)
        if v is not None and 0 < v <= 100:
            return round(v, 4)
    return None


def _basis_of(row: dict[str, Any]) -> str:
    text = " ".join(str(x or "") for x in (row.get("basis"), row.get("basis_value"))).lower()
    if "consolidated" in text:
        return "consolidated"
    if "standalone" in text:
        return "standalone"
    return "unknown"


_REVENUE_METRIC_RE = re.compile(
    r"\b(revenue\w*|sales|income|turnover|billing|mix|share|contribution|bifurcation|break\s*up|"
    r"breakup|break-up|split)\b|%",
    re.I,
)
_BANNED_REVENUE_RE = re.compile(
    r"\b(growth|cagr|margin|ebitda|pat|pbt|profit|loss|eps|earnings?|nominal|roce|roe|debt|equity|"
    r"dividend|valuation|order|capex|employee|capacity|production|volume|assets?|total|offices?|"
    r"countries|states|stores?|branches?|customers?|liabilities|presence|count|number|"
    r"utilisation|utilization|headcount|area|tonnage|units?)\b|"
    r"\b(?:per\s+share|market\s+share|book\s+value|face\s+value|share\s+capital)\b",
    re.I,
)
_SHARE_OF_TOTAL_RE = re.compile(
    r"\bshare\s+(?:of|in)\s+(?:the\s+)?(?:company\s+)?total\s+revenues?\b", re.I
)


def _strip_share_of_total_phrase(metric: str) -> str:
    """Replace a valid 'share of total revenue' suffix phrase before banned-term checks."""

    return _SHARE_OF_TOTAL_RE.sub("share", str(metric or ""))


def _is_revenue_metric(metric: str) -> bool:
    s = str(metric or "").strip()
    if not s:
        return False
    check = _strip_share_of_total_phrase(s)
    if _BANNED_REVENUE_RE.search(check):
        return False
    return bool(_REVENUE_METRIC_RE.search(check))


def _norm_unit(unit: Any) -> str:
    u = str(unit or "").strip().lower().replace("₹", "inr").replace("rs.", "rs").replace("rs ", "rs")
    u = re.sub(r"\s+", " ", u)
    if u in {"%", "percent", "percentage", "pct"}:
        return "pct"
    if "crore" in u or u in {"cr", "inr cr", "rs cr", "inr crore"}:
        return "inr_crore"
    if "lakh" in u or u in {"lac", "lacs", "inr lakh", "rs lakh"}:
        return "inr_lakh"
    if "mn" in u or "million" in u:
        return "million"
    if u in {"rs mn", "inr mn", "rs million", "inr million"}:
        return "inr_million"
    if u in {"rs", "inr"}:
        return "inr"
    return u or "unknown"


def _deck_provenance(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "store": "decks.db",
        "doc_ref": row.get("deck_sha256"),
        "page": row.get("page"),
        "filed_date": str(row.get("known_at") or "")[:10],
        "fact_id": row.get("fact_id"),
        "metric": row.get("metric"),
        "amount_raw": row.get("amount"),
        "unit": row.get("unit"),
        "period": row.get("period"),
    }


def _ar_provenance(row: dict[str, Any], sha256: str | None) -> dict[str, Any]:
    return {
        "store": "ar_facts.db",
        "doc_ref": sha256 or f"ar_doc:{row.get('doc_id')}",
        "page": row.get("page"),
        "filed_date": str(row.get("filed_at") or "")[:10],
        "doc_id": row.get("doc_id"),
        "category": row.get("category"),
        "item": row.get("item"),
        "period": row.get("period") or row.get("fiscal_year"),
    }


# ---------------------------------------------------------------------------
# Reading inputs (all production inputs read-only)
# ---------------------------------------------------------------------------


def _load_master(ei_con: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = ei_con.execute(
        "SELECT isin, nse_symbol, bse_code, company_name, industry, sector, market_cap_tier, "
        "is_active, is_nifty500, listing_source FROM master_companies"
    ).fetchall()
    out = {}
    for r in rows:
        out[str(r[0])] = {
            "isin": r[0],
            "nse_symbol": r[1],
            "bse_code": r[2],
            "company_name": r[3],
            "industry": r[4],
            "sector": r[5],
            "market_cap_tier": r[6],
            "is_active": r[7],
            "is_nifty500": r[8],
            "listing_source": r[9],
        }
    return out


def _load_quarantined_isins(ei_con: sqlite3.Connection) -> set[str]:
    rows = ei_con.execute(
        "SELECT row_key FROM substrate_quarantine WHERE table_name = 'master_companies'"
    ).fetchall()
    return {str(r[0]) for r in rows}


def _load_company_industry(ei_con: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = ei_con.execute(
        "SELECT isin, symbol, macro, sector, industry, basic_industry, listing_date "
        "FROM company_industry"
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r[0]:
            out[str(r[0])] = {
                "isin": r[0],
                "symbol": r[1],
                "macro": r[2],
                "sector": r[3],
                "industry": r[4],
                "basic_industry": r[5],
                "listing_date": r[6],
            }
    return out


def _traded_universe(
    ei_con: sqlite3.Connection,
    as_of: str,
    *,
    window_before_days: int = 7,
) -> tuple[dict[str, dict[str, Any]], str]:
    """Return non-quarantined companies that traded in ``[as_of-7d, as_of]``.

    Strictly no rows after ``as_of`` are queried.  Deliberately does NOT filter
    by ``master_companies.is_active`` so dead / delisted companies that traded
    on/before ``as_of`` remain in historical profiles (zero survivorship bias).
    """

    d = date.fromisoformat(as_of)
    start = (d - timedelta(days=window_before_days)).isoformat()

    master = _load_master(ei_con)
    quarantined = _load_quarantined_isins(ei_con)

    price_rows = ei_con.execute(
        "SELECT DISTINCT isin, symbol FROM daily_price_delivery WHERE date BETWEEN ? AND ?",
        (start, as_of),
    ).fetchall()
    symbols: dict[str, str] = {}
    for isin, symbol in price_rows:
        if isin:
            symbols.setdefault(str(isin), str(symbol or ""))

    universe: dict[str, dict[str, Any]] = {}
    for isin, symbol in symbols.items():
        if isin.startswith("INE_AUTO"):
            continue
        if isin in quarantined:
            continue
        m = master.get(isin)
        if m is None:
            continue
        item = dict(m)
        item["price_symbol"] = symbol or m.get("nse_symbol")
        universe[isin] = item

    ref_row = ei_con.execute(
        "SELECT MAX(date) FROM daily_price_delivery WHERE date <= ?", (as_of,)
    ).fetchone()
    reference_date = str(ref_row[0]) if ref_row and ref_row[0] else as_of
    return universe, reference_date


def _price_window(
    ei_con: sqlite3.Connection, isin: str, as_of: str, reference_date: str
) -> tuple[bool, float | None, int]:
    d = date.fromisoformat(as_of)
    start = (d - timedelta(days=7)).isoformat()
    rows = ei_con.execute(
        "SELECT date, close, prev_close, turnover_lacs FROM daily_price_delivery "
        "WHERE isin = ? AND date BETWEEN ? AND ? ORDER BY date",
        (isin, start, as_of),
    ).fetchall()
    was_trading = 0
    if rows:
        # was_trading_on_as_of compares against the last market trading day <= as_of.
        if any(str(r[0]) == reference_date for r in rows):
            was_trading = 1
        elif any(str(r[0]) == as_of for r in rows):
            was_trading = 1
    liq_rows = ei_con.execute(
        "SELECT turnover_lacs FROM daily_price_delivery WHERE isin = ? AND date <= ? "
        "ORDER BY date DESC LIMIT 20",
        (isin, as_of),
    ).fetchall()
    values = [float(r[0]) for r in liq_rows if r[0] is not None]
    median = round(float(statistics.median(values)), 2) if values else None
    return bool(was_trading), median, len(values)


def _load_decks_rows(decks_db: str | Path | None, as_of: str) -> tuple[dict[str, list[dict]], bool]:
    if not decks_db:
        return {}, False
    path = Path(decks_db)
    if not path.exists():
        return {}, False
    try:
        rows = load_presentation_facts(path, as_of=as_of, scope_kinds=SCOPE_KINDS, include_not_a_fact=False)
        cleaned = clean_facts(rows)
        grouped: dict[str, list[dict]] = {}
        for row in cleaned["kept"]:
            isin = row.get("isin")
            if isin:
                grouped.setdefault(str(isin), []).append(row)
        return grouped, True
    except (sqlite3.Error, OSError):
        return {}, False


def _load_ar_rows(
    ar_con: sqlite3.Connection | None, isin: str, as_of: str
) -> list[dict[str, Any]]:
    if ar_con is None:
        return []
    cutoff = f"{as_of}T23:59:59.999999"
    sql = (
        "SELECT doc_id, isin, symbol, fiscal_year, filed_at, page, category, item, value_raw, "
        "value, unit, period, basis, quote FROM ar_facts "
        "WHERE isin = ? AND filed_at <= ? "
        "AND (lower(category) LIKE '%segment%' OR lower(category) LIKE '%geograph%' "
        "     OR lower(category) LIKE '%export%' OR lower(item) LIKE '%segment%' "
        "     OR lower(item) LIKE '%export%' OR lower(item) LIKE '%geograph%') "
        "ORDER BY filed_at DESC, page ASC LIMIT 400"
    )
    cur = ar_con.execute(sql, (isin, cutoff))
    cols = [d[0] for d in cur.description]
    rows = []
    for r in cur.fetchall():
        row = dict(zip(cols, r))
        # Defence-in-depth PIT guard independent of SQL comparison.
        if str(row.get("filed_at") or "")[:10] <= as_of:
            rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Profile assembly
# ---------------------------------------------------------------------------


def _stem_industry(text: str) -> str:
    t = str(text or "").lower()
    if any(k in t for k in ("bank", "nbfc", "financial", "insurance", "housing finance", "capital markets")):
        return "bank_nbfc"
    if any(k in t for k in ("exchange", "depository", "registry", "clearing")):
        return "tollbooth_exchange"
    if any(k in t for k in ("software", "information technology", "it services", "consulting", "technology services", "computer")):
        return "software_services"
    if any(k in t for k in ("pharma", "drug", "cdmo", "healthcare", "hospital", "biotech", "medical")):
        return "pharma_cdmo"
    if any(k in t for k in ("power", "utility", "electricity", "gas distribution", "water", "transmission", "renewable")):
        return "regulated_utility"
    if any(k in t for k in ("mining", "steel", "cement", "oil", "gas", "metal", "aluminium", "copper", "commodity", "coal", "iron")):
        return "commodity_upstream"
    if any(k in t for k in ("construction", "infrastructure", "epc", "engineering services", "railway")):
        return "epc_infra"
    if any(k in t for k in ("trading", "distribution", "retail", "e-commerce", "ecommerce", "dealer")):
        return "trading_distribution"
    if any(k in t for k in ("holding", "investment company", "investment trust")):
        return "holding_co"
    if any(k in t for k in ("auto", "component", "machinery", "equipment", "electronics", "electrical", "chemical", "textile", "packaging", "paper", "metal products")):
        return "converter_oem"
    if any(k in t for k in ("consumer", "fmcg", "food", "beverage", "apparel", "garment", "brand", "personal care", "household")):
        return "branded_consumer"
    return "unknown"


def _archetype(identity: dict[str, Any], segments: list[dict[str, Any]]) -> str:
    text = " ".join(
        str(x or "")
        for x in (
            identity.get("bse_nse_coarse_industry"),
            identity.get("own_sector"),
            " ".join(s.get("name", "") for s in segments),
        )
    )
    return _stem_industry(text)


_HOOK_RULES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"steel|iron|metal|coking|coal", re.I), ("steel_customs_bcd", "steel_safeguard_duty")),
    (re.compile(r"textile|apparel|fabric|garment|yarn|home textile|mmf|man.?made fib", re.I), ("mmf_pli", "us_apparel_tariff")),
    (re.compile(r"bank|nbfc|housing finance|financial services", re.I), ("rbi_eblr_repricing",)),
    (re.compile(r"solar|renewable|photovoltaic", re.I), ("solar_customs_bcd", "pli_solar")),
    (re.compile(r"pharma|drug|api|cdmo", re.I), ("pharma_pli", "pharma_price_control")),
    (re.compile(r"auto|vehicle|component|two.?wheeler|passenger car", re.I), ("auto_pli", "steel_safeguard_duty")),
    (re.compile(r"sugar|shrimp|prawn|seafood|fish feed|agri|agricultur|food processing", re.I), ("agri_export_policy", "customs_duty_food")),
    (re.compile(r"cinema|multiplex|media|entertainment|film", re.I), ("state_cinema_price_cap",)),
    (re.compile(r"electronics|telecom|mobile|semiconductor|component", re.I), ("electronics_pli",)),
    (re.compile(r"nuclear|reactor|heavy engineering", re.I), ("nuclear_energy_mission",)),
)


def _regulatory_hooks(text: str) -> list[str]:
    hooks: set[str] = set()
    for pattern, items in _HOOK_RULES:
        if pattern.search(text or ""):
            hooks.update(items)
    return sorted(hooks)


def _build_segments_from_decks(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    absolute_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}

    for row in rows:
        if str(row.get("scope_value") or "") not in {"segment", "product"}:
            continue
        if str(row.get("nature") or "actual").lower() not in {"actual", "adjusted"}:
            continue
        metric = str(row.get("metric") or "")
        if not _is_revenue_metric(metric):
            continue
        name = str(row.get("scope_name") or "").strip()
        if not name:
            continue
        share = _share_percent(row)
        amount_num = parse_number(row.get("amount"))
        entry = {
            "name": name,
            "canonical_activity": _slug(name),
            "revenue_share_pct": share,
            "ebitda_share_pct": None,
            "basis": _basis_of(row),
            "provenance": _deck_provenance(row),
            "_filed_date": str(row.get("known_at") or "")[:10],
            "_fact_id": row.get("fact_id") or 0,
        }
        if share is None and amount_num is not None and amount_num > 0:
            unit_key = _norm_unit(row.get("unit"))
            key = (
                row.get("deck_id"),
                row.get("page"),
                row.get("period"),
                row.get("scope_value"),
                unit_key,
            )
            absolute_groups.setdefault(key, []).append((entry, amount_num))
        else:
            candidates.append(entry)

    for group_key, items in absolute_groups.items():
        if len({str(e["canonical_activity"]) for e, _ in items}) < 2:
            candidates.extend(e for e, _ in items)
            continue
        total = sum(v for _, v in items)
        if total <= 0:
            candidates.extend(e for e, _ in items)
            continue
        for e, v in items:
            e["revenue_share_pct"] = round(v / total * 100.0, 4)
            candidates.append(e)
    return candidates


def _build_geo_from_decks(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    absolute_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in rows:
        if str(row.get("scope_value") or "") != "geography":
            continue
        if str(row.get("nature") or "actual").lower() not in {"actual", "adjusted"}:
            continue
        metric = str(row.get("metric") or "")
        if not (
            _is_revenue_metric(metric)
            or re.search(r"geograph|export|region|country|bifurcation", metric, re.I)
        ):
            continue
        name = str(row.get("scope_name") or "").strip()
        if not name:
            continue
        share = _share_percent(row)
        amount_num = parse_number(row.get("amount"))
        metric_l = metric.lower()
        if re.search(r"capacity|manufactur|plant|asset|facility|production", metric_l):
            role = "manufacturing"
        elif re.search(r"sourc|procure|raw material", metric_l):
            role = "sourcing"
        else:
            role = "sales"
        entry = {
            "region": name,
            "revenue_share_pct": share,
            "role": role,
            "provenance": _deck_provenance(row),
            "_filed_date": str(row.get("known_at") or "")[:10],
            "_fact_id": row.get("fact_id") or 0,
        }
        if share is None and amount_num is not None and amount_num > 0:
            unit_key = _norm_unit(row.get("unit"))
            key = (row.get("deck_id"), row.get("page"), row.get("period"), unit_key)
            absolute_groups.setdefault(key, []).append((entry, amount_num))
        else:
            candidates.append(entry)

    for group_key, items in absolute_groups.items():
        if len({str(e["region"]).lower() for e, _ in items}) < 2:
            candidates.extend(e for e, _ in items)
            continue
        total = sum(v for _, v in items)
        if total <= 0:
            candidates.extend(e for e, _ in items)
            continue
        for e, v in items:
            e["revenue_share_pct"] = round(v / total * 100.0, 4)
            candidates.append(e)
    return candidates


_AR_SEGMENT_GEO_EXCLUDE_RE = re.compile(
    r"\b(within\s+india|outside\s+india|domestic|exports?|geograph\w*|international)\b", re.I
)
_AR_SEGMENT_BAD_CATEGORIES = (
    "customer", "esg", "employee", "csr", "shareholding", "governance",
    "subsidiary", "related_party", "tax", "audit", "remuneration", "borrowing", "receivable",
)
_AR_GEO_ROLE_LABELS = {
    "exports", "export", "domestic", "international", "overseas", "outside india",
    "within india", "others", "rest of world", "row",
}
_AR_SHARE_TOTAL_RE = re.compile(
    r"^(.+?)(?:\s+as)?\s+share\s+(?:of|in)\s+(?:the\s+)?(?:company\s+)?total\s+revenues?\b",
    re.I,
)
_AR_SHARE_SIMPLE_RE = re.compile(r"^(.+?)\s+(?:revenue\s+)?share$", re.I)
_AR_REVENUE_PREFIX_RE = re.compile(r"^revenue\s+(.+)$", re.I)
_AR_EXPORT_REVENUE_RE = re.compile(
    r"^(?:export\s+(?:revenue|turnover|sales)|exports?\s+(?:revenue|turnover|sales))\b", re.I
)


def _fold_label(text: Any) -> str:
    s = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    s = s.lower().replace("&", " and ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s)).strip()


def _format_geo_label(subject: Any) -> str:
    """Clean an AR geography subject while preserving real region names (e.g. Rest of the World, Other Asian)."""

    s = str(subject or "").strip()
    if not s:
        return ""
    # Unwrap patterns like "External (Other Asian)" or "Outside (Europe)" -> "Other Asian" / "Europe"
    m_ext = re.match(r"^(?:external|outside|from)\s*\(([^)]+)\)\s*$", s, re.I)
    if m_ext:
        s = m_ext.group(1).strip()
    # Drop non-geo parenthetical annotations such as "(country of domicile)" or "(FY24)"
    s = re.sub(r"\([^)]*\)", " ", s).strip()
    # Preserve "Outside India" / "Within India" / "Rest of (the) World" intact
    s = re.sub(r"^(?:from|in|customers\s+in|sales\s+in)\s+", "", s, flags=re.I).strip()
    s = re.sub(
        r"\b(?:business|geography|geographic|market|markets|segment|region|regions)\b",
        " ",
        s,
        flags=re.I,
    )
    return re.sub(r"\s+", " ", s).strip(" -:,")


def _clean_geo_subject(subject: Any) -> str:
    return _format_geo_label(subject)


_AR_GEO_BROAD_RE = re.compile(
    r"\b(?:india|rest\s+of\s+(?:the\s+)?world|americas?|europe|asia|asian|africa|middle\s+east|"
    r"latin\s+america|north\s+america|central\s+america|south\s+america|uk|usa|us|uae|"
    r"indonesia|singapore|china|japan|germany|france|australia|canada|country\s+of\s+domicile|"
    r"outside\s+india|within\s+india|overseas|international)\b",
    re.I,
)


def _is_ar_geo_subject(subject: Any) -> bool:
    raw = str(subject or "").strip()
    cleaned = _format_geo_label(raw)
    if not cleaned:
        return False
    norm_raw = _fold_label(re.sub(r"\([^)]*\)", " ", raw))
    norm = _fold_label(cleaned)
    if len(norm_raw) > 65:
        return False
    if _BANNED_REVENUE_RE.search(norm_raw):
        return False
    if norm_raw in _AR_GEO_ROLE_LABELS or norm in _AR_GEO_ROLE_LABELS:
        return True
    if any(t in {"domestic", "export", "exports", "overseas"} for t in norm.split()):
        if norm not in _AR_GEO_ROLE_LABELS:
            return False  # e.g. "Domestic wires" is a product, not a geography label
    if is_geography_name(cleaned):
        return True
    # Composite geography splits like "UK & Europe", "North & Central America", "External (Other Asian)"
    parts = [p.strip(" -:,") for p in re.split(r"(?:&|/|,|\band\b)", cleaned, flags=re.I) if p.strip(" -:,")]
    if len(parts) >= 2 and all(is_geography_name(p) or bool(_AR_GEO_BROAD_RE.fullmatch(p)) for p in parts):
        return True
    if _AR_GEO_BROAD_RE.search(raw):
        # Accept if after removing geo phrases & connectors nothing product-like remains
        rem = _AR_GEO_BROAD_RE.sub(" ", raw)
        rem = re.sub(r"\([^)]*\)", " ", rem)
        rem = re.sub(r"\b(?:from|in|within|outside|external|other|and|the|of|region|regions|geography|geographic|country|countries|domicile|rest|world|segment|revenue|sales)\b", " ", rem, flags=re.I)
        rem = re.sub(r"[^a-zA-Z0-9]+", "", rem)
        if not rem:
            return True
    return False


def _ar_segment_geo(
    ar_rows: list[dict[str, Any]], sha_cache: dict[int, str | None]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract strict segment / geography revenue candidates from bounded AR fact rows."""

    segments: list[dict[str, Any]] = []
    geos: list[dict[str, Any]] = []
    seg_abs_groups: dict[tuple[Any, ...], list[tuple[dict[str, Any], float]]] = {}
    geo_abs_groups: dict[tuple[Any, ...], list[tuple[dict[str, Any], float]]] = {}

    def prov(row: dict[str, Any]) -> dict[str, Any]:
        doc_id = row.get("doc_id")
        sha = sha_cache.get(int(doc_id)) if doc_id is not None else None
        return _ar_provenance(row, sha)

    for row in ar_rows:
        cat = str(row.get("category") or "").lower()
        item = re.sub(r"\s+", " ", str(row.get("item") or "")).strip()
        item_l = item.lower()
        val = row.get("value")
        if val is None:
            val = parse_number(row.get("value_raw"))
        try:
            val_num = float(val) if val is not None else None
        except (TypeError, ValueError):
            val_num = None
        if val_num is None or not math.isfinite(val_num):
            continue
        unit_raw = str(row.get("unit") or "").strip()
        unit_norm = _norm_unit(unit_raw)
        is_pct = unit_norm == "pct"
        basis = str(row.get("basis") or "unknown").strip().lower()
        if "consolidated" in basis:
            basis = "consolidated"
        elif "standalone" in basis:
            basis = "standalone"
        else:
            basis = "unknown"
        period = row.get("period") or row.get("fiscal_year")
        provenance = prov(row)
        filed_date = str(row.get("filed_at") or "")[:10]

        # Explicit export percentage note from operations category (e.g. Indian GAAP export %).
        item_for_ban = re.sub(
            r"\b(?:total\s+)?(?:turnover|sales|revenue)\b", "revenue", item_l
        )
        if (
            re.search(r"\bexports?\b", item_l)
            and is_pct
            and 0 < val_num <= 100
            and not _BANNED_REVENUE_RE.search(item_for_ban)
            and re.search(r"\b(percentage|contribution)\b", item_l)
            and re.search(r"\b(turnover|sales|revenue)\b", item_l)
        ):
            geos.append(
                {
                    "region": "Exports",
                    "revenue_share_pct": round(val_num, 4),
                    "role": "sales",
                    "provenance": provenance,
                    "_filed_date": filed_date,
                }
            )
            continue

        if not _is_revenue_metric(item):
            continue

        # ---- geography revenue / exposure item patterns -----------------------
        geo_region: str | None = None
        share_like = False
        m = _AR_SHARE_TOTAL_RE.match(item)
        if m:
            raw_sub = m.group(1).strip()
            if _is_ar_geo_subject(raw_sub):
                geo_region = _format_geo_label(raw_sub)
                share_like = True
        if geo_region is None:
            m = _AR_REVENUE_PREFIX_RE.match(item)
            if m:
                raw_sub = m.group(1).strip()
                if _is_ar_geo_subject(raw_sub):
                    geo_region = _format_geo_label(raw_sub)
        if geo_region is None and _AR_EXPORT_REVENUE_RE.match(item):
            geo_region = "Exports"
        if geo_region is None:
            m = _AR_SHARE_SIMPLE_RE.match(item)
            if m:
                raw_sub = m.group(1).strip()
                if _is_ar_geo_subject(raw_sub):
                    geo_region = _format_geo_label(raw_sub)
                    share_like = True
        if geo_region:
            share = None
            if (is_pct or (share_like and unit_norm in {"pct", "number", "unknown"})) and 0 < val_num <= 100:
                share = round(val_num, 4)
            entry = {
                "region": geo_region,
                "revenue_share_pct": share,
                "role": "sales",
                "provenance": provenance,
                "_filed_date": filed_date,
            }
            if share is None and val_num > 0:
                key = (row.get("doc_id"), period, row.get("fiscal_year"), unit_norm)
                geo_abs_groups.setdefault(key, []).append((entry, val_num))
            else:
                geos.append(entry)
            continue

        # ---- segment revenue / share item patterns ----------------------------
        cat_ok = ("segment" in cat and not any(x in cat for x in _AR_SEGMENT_BAD_CATEGORIES)) or bool(
            re.match(r"^segment\s+revenue\b", item_l)
        )
        if not cat_ok:
            continue
        name: str | None = None
        m = re.match(r"^segment\s+revenue\s*[-:]\s*(.+)$", item, re.I)
        if m:
            name = re.sub(r"\s*\(FY.*$", "", m.group(1)).strip()
        if name is None:
            m = _AR_SHARE_TOTAL_RE.match(item)
            if m:
                name = m.group(1).strip()
        if name is None:
            m = _AR_SHARE_SIMPLE_RE.match(item)
            if m:
                name = m.group(1).strip()
        if not name:
            continue
        name = re.sub(r"\s+", " ", name).strip()
        if (
            len(name) > 80
            or _BANNED_REVENUE_RE.search(name)
            or _AR_SEGMENT_GEO_EXCLUDE_RE.search(item)
            or _AR_SEGMENT_GEO_EXCLUDE_RE.search(name)
        ):
            continue
        # Never let Ind AS 108 geographical revenue lines enter `segments`; route them to `geos`.
        if _is_ar_geo_subject(name):
            geo_label = _format_geo_label(name)
            if not geo_label:
                continue
            share = round(val_num, 4) if (is_pct and 0 < val_num <= 100) else None
            g_entry = {
                "region": geo_label,
                "revenue_share_pct": share,
                "role": "sales",
                "provenance": provenance,
                "_filed_date": filed_date,
            }
            if share is None and val_num > 0:
                key = (row.get("doc_id"), period, row.get("fiscal_year"), unit_norm)
                geo_abs_groups.setdefault(key, []).append((g_entry, val_num))
            else:
                geos.append(g_entry)
            continue
        share = None
        if is_pct and 0 < val_num <= 100:
            share = round(val_num, 4)
        entry = {
            "name": name,
            "canonical_activity": _slug(name),
            "revenue_share_pct": share,
            "ebitda_share_pct": None,
            "basis": basis,
            "provenance": provenance,
            "_filed_date": filed_date,
        }
        if share is None and val_num > 0:
            key = (row.get("doc_id"), period, row.get("fiscal_year"), unit_norm)
            seg_abs_groups.setdefault(key, []).append((entry, val_num))
        else:
            segments.append(entry)

    for _key, items in seg_abs_groups.items():
        if len({str(e["name"]).lower() for e, _ in items}) < 2:
            segments.extend(e for e, _ in items)
            continue
        total = sum(v for _, v in items)
        if total <= 0:
            segments.extend(e for e, _ in items)
            continue
        for e, v in items:
            e["revenue_share_pct"] = round(v / total * 100.0, 4)
            segments.append(e)

    for _key, items in geo_abs_groups.items():
        if len({str(e["region"]).lower() for e, _ in items}) < 2:
            geos.extend(e for e, _ in items)
            continue
        total = sum(v for _, v in items)
        if total <= 0:
            geos.extend(e for e, _ in items)
            continue
        for e, v in items:
            e["revenue_share_pct"] = round(v / total * 100.0, 4)
            geos.append(e)

    geos.sort(key=lambda e: (e["revenue_share_pct"] is None, -(e["revenue_share_pct"] or 0), str(e["region"]).lower()))
    return segments, geos


def _dedupe_merge(
    deck_items: list[dict[str, Any]],
    ar_items: list[dict[str, Any]],
    *,
    name_key: str,
    cap: int = 12,
) -> list[dict[str, Any]]:
    """Merge deck (preferred) and AR items by canonical name, keeping latest / best share."""

    by_key: dict[str, dict[str, Any]] = {}
    for item in deck_items:
        key = _slug(item.get(name_key))
        prev = by_key.get(key)
        if prev is None or (
            (item.get("revenue_share_pct") is not None, item.get("_filed_date") or "", item.get("_fact_id") or 0)
            > (prev.get("revenue_share_pct") is not None, prev.get("_filed_date") or "", prev.get("_fact_id") or 0)
        ):
            by_key[key] = dict(item)
    for item in ar_items:
        key = _slug(item.get(name_key))
        if key in by_key:
            prev = by_key[key]
            if prev.get("revenue_share_pct") is None and item.get("revenue_share_pct") is not None:
                prev["revenue_share_pct"] = item["revenue_share_pct"]
            continue
        by_key[key] = dict(item)
    items = list(by_key.values())
    if name_key == "name":
        items.sort(key=lambda e: (e.get("revenue_share_pct") is None, -(e.get("revenue_share_pct") or 0), str(e.get("name")).lower()))
    else:
        items.sort(key=lambda e: (e.get("revenue_share_pct") is None, -(e.get("revenue_share_pct") or 0), str(e.get("region")).lower()))
    return items[:cap]


def _strip_internal(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def _market_positions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        metric = str(row.get("metric") or "")
        if not re.search(r"market\s+share|market\s+position|market\s+leader|rank\s+in|ranking\s+in|largest|leading", metric, re.I):
            continue
        share = _share_percent(row)
        rank = None
        raw = str(row.get("amount") or "").strip()
        m = re.match(r"(\d+)\s*(st|nd|rd|th)\b", raw, re.I)
        if m and re.search(r"rank|position", metric, re.I):
            rank = int(m.group(1))
        elif re.search(r"rank|position", metric, re.I):
            num = parse_number(raw)
            if num is not None and float(num).is_integer() and 1 <= int(num) <= 100:
                rank = int(num)
        if share is None and rank is None:
            continue
        scope_name = str(row.get("scope_name") or "").strip()
        market = str(row.get("region") or scope_name or metric).strip()
        text = f"{metric} {scope_name} {row.get('evidence') or ''}"
        if re.search(r"\bglobal|world\b", text, re.I):
            scope = "Global"
        elif any(is_geography_name(tok) for tok in re.findall(r"[A-Za-z]{3,}", scope_name)) or re.search(r"\bIndia\b", text):
            scope = "India" if re.search(r"\bIndia\b", text, re.I) else scope_name
        else:
            scope = "India" if re.search(r"\bindia\b", text, re.I) else "unknown"
        key = (market.lower(), metric.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "market": market,
                "share_pct": share,
                "rank": rank,
                "scope": scope,
                "claim_source": "management_presentation",
                "provenance": _deck_provenance(row),
            }
        )
    return out[:5]


def _capacity_assets(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        if str(row.get("scope_value") or "") != "plant":
            continue
        metric = str(row.get("metric") or "")
        if not re.search(r"capacity|production|plant|unit|installed|facility|manufactur", metric, re.I):
            continue
        asset = str(row.get("scope_name") or "").strip()
        if not asset:
            continue
        amount = str(row.get("amount") or "").strip()
        unit = str(row.get("unit") or "").strip()
        if not amount or not re.search(r"\d", amount):
            continue
        metric_text = f"{amount} {unit}".strip()
        key = (_slug(asset), _slug(metric_text))
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "asset": asset,
                "metric": metric_text,
                "location": None,
                "provenance": _deck_provenance(row),
            }
        )
    return out[:10]


def _confidence_cap(
    segments: list[dict[str, Any]],
    geo: list[dict[str, Any]],
    segment_sum: float | None,
) -> tuple[str, list[str]]:
    missing: list[str] = []
    if not segments:
        missing.append("segments")
    if not geo:
        missing.append("geography_exposure")
    if not segments or not geo:
        return "low", missing
    if not any(s.get("revenue_share_pct") is not None for s in segments) and not any(
        g.get("revenue_share_pct") is not None for g in geo
    ):
        missing.append("revenue_shares")
        return "medium", missing
    if (
        segment_sum is not None
        and 80.0 <= segment_sum <= 120.0
        and len(segments) >= 2
        and any(g.get("revenue_share_pct") is not None for g in geo)
    ):
        return "high", missing
    return "medium", missing


def _liquidity_tier(median: float | None) -> str:
    if median is None:
        return "unknown"
    if median >= 5000:
        return "high"
    if median >= 500:
        return "medium"
    return "low"


def build_one_profile(
    *,
    as_of: str,
    reference_date: str,
    master: dict[str, Any],
    industry_row: dict[str, Any] | None,
    deck_rows: list[dict[str, Any]],
    ar_rows: list[dict[str, Any]],
    ar_sha_cache: dict[int, str | None],
    was_trading: bool,
    liquidity_median: float | None,
    liquidity_days: int,
    decks_available: bool,
    ar_available: bool,
) -> dict[str, Any]:
    isin = str(master["isin"])
    company_name = master.get("company_name") or ""
    symbol = master.get("nse_symbol") or master.get("price_symbol")

    deck_candidates = _build_segments_from_decks(deck_rows)
    ar_candidates, ar_geo = _ar_segment_geo(ar_rows, ar_sha_cache)
    segments_raw = _dedupe_merge(deck_candidates, ar_candidates, name_key="name", cap=12)

    deck_geo = _build_geo_from_decks(deck_rows)
    geo_raw = _dedupe_merge(deck_geo, ar_geo, name_key="region", cap=12)

    segments = [_strip_internal(x) for x in segments_raw]
    geography = [_strip_internal(x) for x in geo_raw]
    for g in geography:
        if g.get("role") not in {"sales", "manufacturing", "sourcing"}:
            g["role"] = "sales"

    market_position = _market_positions(deck_rows)
    capacity_assets = _capacity_assets(deck_rows)
    basic_industry = (industry_row or {}).get("basic_industry") or None
    own_sector = None
    segs_with_share = [s for s in segments if s.get("revenue_share_pct") is not None]
    if segs_with_share:
        own_sector = max(segs_with_share, key=lambda s: s["revenue_share_pct"])["name"]

    identity = {
        "company_name": company_name,
        "nse_symbol": master.get("nse_symbol"),
        "bse_code": master.get("bse_code"),
        "own_sector": own_sector,
        "bse_nse_coarse_industry": basic_industry,
        "business_summary": "",
        "archetype": "unknown",
    }
    identity["archetype"] = _archetype(identity, segments)

    summary_parts = []
    summary_parts.append(
        f"{company_name} ({master.get('nse_symbol') or 'no NSE symbol'}) is listed on BSE/NSE; "
        f"coarse industry: {basic_industry or (industry_row or {}).get('industry') or master.get('industry') or 'not available'}."
    )
    if segments:
        seg_names = ", ".join(
            f"{s['name']} ({s['revenue_share_pct']}%)" if s.get("revenue_share_pct") is not None else s["name"]
            for s in segments[:5]
        )
        summary_parts.append(f"Segment facts filed on or before {as_of}: {seg_names}.")
    else:
        summary_parts.append(f"No cleaned segment facts filed on or before {as_of} are available.")
    if geography:
        geo_names = ", ".join(
            f"{g['region']} ({g['revenue_share_pct']}%)" if g.get("revenue_share_pct") is not None else g["region"]
            for g in geography[:5]
        )
        summary_parts.append(f"Geography exposure filed on or before {as_of}: {geo_names}.")
    identity["business_summary"] = " ".join(summary_parts)

    segment_sum = (
        round(sum(s["revenue_share_pct"] for s in segs_with_share), 2) if segs_with_share else None
    )
    confidence_cap, missing = _confidence_cap(segments, geography, segment_sum)
    if not market_position:
        missing.append("market_position")
    if not capacity_assets:
        missing.append("adjacencies.capacity_assets")
    missing.append("adjacencies.key_inputs")
    missing.append("adjacencies.customer_industries")
    missing.append("adjacencies.direct_peers_and_substitutes")

    hooks_text = " ".join(
        str(x or "")
        for x in (
            basic_industry,
            (industry_row or {}).get("sector"),
            (industry_row or {}).get("industry"),
            " ".join(s["name"] for s in segments),
        )
    )
    sources_used: list[str] = []
    if decks_available and deck_rows:
        sources_used.append("decks")
    if ar_available and ar_rows:
        sources_used.append("ar_notes")
    if industry_row:
        sources_used.append("company_industry")
    sources_used.append("eod_prices")

    field_status = {
        "identity": "verified" if company_name else "unknown",
        "segments": "verified" if segs_with_share else ("partial" if segments else "unknown"),
        "geography_exposure": "verified" if any(g.get("revenue_share_pct") is not None for g in geography) else ("partial" if geography else "unknown"),
        "market_position": "verified" if market_position else "unknown",
        "adjacencies.capacity_assets": "partial" if capacity_assets else "unknown",
        "liquidity": "verified" if liquidity_median is not None else "unknown",
    }

    known_at = f"{as_of}T18:30:00+05:30"
    profile = {
        "isin": isin,
        "known_at": known_at,
        "as_of": as_of,
        "as_of_period": _fy_label(as_of),
        "identity": identity,
        "segments": segments,
        "market_position": market_position,
        "geography_exposure": geography,
        "adjacencies": {
            "key_inputs": [],
            "customer_industries": [],
            "capacity_assets": capacity_assets,
            "regulatory_hooks": _regulatory_hooks(hooks_text),
            "direct_peers_and_substitutes": [],
        },
        "liquidity": {
            "median_20d_turnover_lacs": liquidity_median,
            "trading_days_used": liquidity_days,
            "as_of": as_of,
            "tier": _liquidity_tier(liquidity_median),
            "reference_trading_date": reference_date,
        },
        "was_trading_on_as_of": bool(was_trading),
        "data_quality": {
            "sources_used": sources_used,
            "segment_sum_pct": segment_sum,
            "missing_fields": missing,
            "confidence_cap": confidence_cap,
            "field_status": field_status,
        },
    }
    return profile


# ---------------------------------------------------------------------------
# Output store
# ---------------------------------------------------------------------------

_PROFILE_SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    isin TEXT NOT NULL,
    as_of TEXT NOT NULL,
    known_at TEXT NOT NULL,
    company_name TEXT,
    was_trading_on_as_of INTEGER NOT NULL,
    liquidity_median_20d_turnover_lacs REAL,
    confidence_cap TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    built_at TEXT NOT NULL,
    PRIMARY KEY (isin, as_of, known_at)
);
CREATE TABLE IF NOT EXISTS profile_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of TEXT NOT NULL,
    built_at TEXT NOT NULL,
    summary_json TEXT NOT NULL
);
"""


def _write_profiles(out_path: Path, profiles: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    out_path = guard_output_path(out_path)
    built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(out_path))
    try:
        con.executescript(_PROFILE_SCHEMA)
        con.execute("DELETE FROM profiles WHERE as_of = ?", (summary["as_of"],))
        for p in profiles:
            con.execute(
                "INSERT OR REPLACE INTO profiles "
                "(isin, as_of, known_at, company_name, was_trading_on_as_of, "
                " liquidity_median_20d_turnover_lacs, confidence_cap, profile_json, built_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    p["isin"],
                    p["as_of"],
                    p["known_at"],
                    p["identity"]["company_name"],
                    1 if p["was_trading_on_as_of"] else 0,
                    p["liquidity"]["median_20d_turnover_lacs"],
                    p["data_quality"]["confidence_cap"],
                    json.dumps(p, ensure_ascii=False, sort_keys=True),
                    built_at,
                ),
            )
        con.execute(
            "INSERT INTO profile_runs (as_of, built_at, summary_json) VALUES (?, ?, ?)",
            (summary["as_of"], built_at, json.dumps(summary, ensure_ascii=False, sort_keys=True)),
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_profiles_asof ON profiles(as_of, isin)")
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public build API
# ---------------------------------------------------------------------------


def build_profiles(
    ei_db: str | Path = DEFAULT_EI_DB,
    decks_db: str | Path | None = DEFAULT_DECKS_DB,
    *,
    as_of: str,
    out_db: str | Path,
    ar_facts_db: str | Path | None = DEFAULT_AR_FACTS_DB,
    isins: Iterable[str] | None = None,
    limit: int | None = None,
    use_ar: bool = True,
    ar_timeout_s: float = 8.0,
) -> dict[str, Any]:
    """Build bounded PIT profiles into guarded side SQLite *out_db*."""

    as_of = _iso_date(as_of)
    out_path = guard_output_path(out_db)
    requested_isins = {str(x).strip().upper() for x in isins} if isins else None

    ei_con = connect_ro(ei_db, timeout_s=30.0)
    ar_con = None
    try:
        universe, reference_date = _traded_universe(ei_con, as_of)
        eligible_count = len(universe)
        if requested_isins is not None:
            selected = {k: v for k, v in universe.items() if k.upper() in requested_isins}
        else:
            selected = dict(universe)
        ordered_isins = sorted(selected.keys())
        if limit is not None:
            ordered_isins = ordered_isins[: max(int(limit), 0)]

        industry_map = _load_company_industry(ei_con)
        deck_by_isin, decks_available = _load_decks_rows(decks_db, as_of)

        ar_available = False
        ar_con_error = None
        if use_ar and ar_facts_db and Path(ar_facts_db).exists():
            try:
                ar_con = connect_ro(ar_facts_db, timeout_s=ar_timeout_s)
                ar_available = True
            except (sqlite3.Error, OSError) as exc:
                ar_con_error = str(exc)
                ar_con = None

        ar_sha_cache: dict[int, str | None] = {}
        ar_rows_by_isin: dict[str, list[dict[str, Any]]] = {}
        ar_errors = 0
        if ar_con is not None:
            for isin in ordered_isins:
                try:
                    rows = _load_ar_rows(ar_con, isin, as_of)
                    ar_rows_by_isin[isin] = rows
                    for r in rows:
                        doc_id = r.get("doc_id")
                        if doc_id is not None and int(doc_id) not in ar_sha_cache:
                            try:
                                sha_row = ar_con.execute(
                                    "SELECT sha256 FROM ar_docs WHERE doc_id = ?", (int(doc_id),)
                                ).fetchone()
                                ar_sha_cache[int(doc_id)] = sha_row[0] if sha_row else None
                            except sqlite3.Error:
                                ar_sha_cache[int(doc_id)] = None
                except (sqlite3.Error, QueryTimeout, OSError):
                    ar_errors += 1
                    ar_rows_by_isin[isin] = []

        profiles: list[dict[str, Any]] = []
        inactive_included = 0
        trading_on_as_of = 0
        missing_segments = 0
        missing_geo = 0
        low_confidence = 0
        for isin in ordered_isins:
            master = selected[isin]
            if int(master.get("is_active") or 0) == 0:
                inactive_included += 1
            was_trading, liq_median, liq_days = _price_window(
                ei_con, isin, as_of, reference_date
            )
            profile = build_one_profile(
                as_of=as_of,
                reference_date=reference_date,
                master=master,
                industry_row=industry_map.get(isin),
                deck_rows=deck_by_isin.get(isin, []),
                ar_rows=ar_rows_by_isin.get(isin, []),
                ar_sha_cache=ar_sha_cache,
                was_trading=was_trading,
                liquidity_median=liq_median,
                liquidity_days=liq_days,
                decks_available=decks_available,
                ar_available=ar_available,
            )
            profiles.append(profile)
            if was_trading:
                trading_on_as_of += 1
            if not profile["segments"]:
                missing_segments += 1
            if not profile["geography_exposure"]:
                missing_geo += 1
            if profile["data_quality"]["confidence_cap"] == "low":
                low_confidence += 1
    finally:
        ei_con.close()
        if ar_con is not None:
            ar_con.close()

    summary = {
        "as_of": as_of,
        "out_db": str(out_path),
        "eligible_traded_around_as_of": eligible_count,
        "selected": len(profiles),
        "requested_isins": sorted(requested_isins) if requested_isins else None,
        "inactive_or_delisted_included": inactive_included,
        "was_trading_on_as_of_count": trading_on_as_of,
        "reference_trading_date": reference_date,
        "decks_available": decks_available,
        "ar_available": ar_available,
        "ar_errors": ar_errors,
        "ar_error": ar_con_error,
        "missing_segments": missing_segments,
        "missing_geography": missing_geo,
        "low_confidence": low_confidence,
        "profiles_written": len(profiles),
    }
    _write_profiles(out_path, profiles, summary)
    summary["path"] = str(out_path)
    return summary


def show_profile(db_path: str | Path, isin: str, as_of: str | None = None) -> dict[str, Any]:
    con = connect_ro(db_path)
    try:
        if as_of:
            row = con.execute(
                "SELECT profile_json FROM profiles WHERE isin = ? AND as_of = ? "
                "ORDER BY known_at DESC LIMIT 1",
                (isin, as_of),
            ).fetchone()
        else:
            row = con.execute(
                "SELECT profile_json FROM profiles WHERE isin = ? ORDER BY as_of DESC, known_at DESC LIMIT 1",
                (isin,),
            ).fetchone()
        if not row:
            raise KeyError(f"profile not found for {isin} (as_of={as_of})")
        return json.loads(row[0])
    finally:
        con.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build")
    b.add_argument("--ei-db", default=str(DEFAULT_EI_DB))
    b.add_argument("--decks-db", default=str(DEFAULT_DECKS_DB))
    b.add_argument("--ar-facts-db", default=str(DEFAULT_AR_FACTS_DB))
    b.add_argument("--as-of", required=True)
    b.add_argument("--out", required=True, help="guarded side SQLite path (e.g. SIDE/profiles.db)")
    b.add_argument("--isins", default=None, help="comma-separated ISIN subset")
    b.add_argument("--limit", type=int, default=None)
    b.add_argument("--no-ar", action="store_true")
    b.add_argument("--ar-timeout", type=float, default=8.0)
    s = sub.add_parser("show")
    s.add_argument("--db", required=True)
    s.add_argument("--isin", required=True)
    s.add_argument("--as-of", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "build":
        isins = [x.strip() for x in args.isins.split(",") if x.strip()] if args.isins else None
        summary = build_profiles(
            args.ei_db,
            args.decks_db,
            as_of=args.as_of,
            out_db=args.out,
            ar_facts_db=args.ar_facts_db,
            isins=isins,
            limit=args.limit,
            use_ar=not args.no_ar,
            ar_timeout_s=args.ar_timeout,
        )
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    profile = show_profile(args.db, args.isin, args.as_of)
    print(json.dumps(profile, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":  # pragma: no cover - module CLI
    raise SystemExit(main())
