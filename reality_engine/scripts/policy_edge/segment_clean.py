"""Deterministic filters for presentation segment/product/geography/plant facts.

Reads ``decks.db`` read-only via ``connect_ro``.  A fact row is kept only when it
survives four deterministic filters:

1. ``whole_company_as_segment`` -- scope is the company itself (name/group/short
   abbreviation, e.g. ``Siyaram's``, ``EID Parry group``, ``bpl``).
2. ``industry_macro_as_company`` -- scope/metric describes an industry or macro
   figure (India/global consumption, GDP, water stress, market size), not the
   company.
3. ``non_segment_bucket`` -- AR ageing buckets (``< 90 Days`` / ``> 180 Days``),
   chart/section/logo labels, blank ``scope_name``, ``not_a_fact`` rows, or
   prose-blob amounts.
4. ``scope_kind_mismatch`` -- scope kind is invalid: e.g. ``geography`` is
   ``Sedan``/``SUV`` rather than a real geography, or a physical capacity
   metric is printed as a ``%``.

CLI::

    python -B -m reality_engine.scripts.policy_edge.segment_clean probe \
        --decks-db D:/RealityEngine/experiments/deck_trial_20261222/store/decks.db
    python -B -m reality_engine.scripts.policy_edge.segment_clean clean \
        --decks-db ... --as-of 2024-07-23 --json-out SIDE/clean.json
"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts.policy_edge import DEFAULT_DECKS_DB, guard_output_path

SCOPE_KINDS: tuple[str, ...] = ("segment", "product", "geography", "plant", "subsidiary", "channel")
PRIMARY_SCOPE_KINDS: tuple[str, ...] = ("segment", "product", "geography", "plant")

DROP_WHOLE_COMPANY = "whole_company_as_segment"
DROP_INDUSTRY_MACRO = "industry_macro_as_company"
DROP_NON_SEGMENT_BUCKET = "non_segment_bucket"
DROP_SCOPE_KIND_MISMATCH = "scope_kind_mismatch"
DROP_REASONS = (
    DROP_WHOLE_COMPANY,
    DROP_INDUSTRY_MACRO,
    DROP_NON_SEGMENT_BUCKET,
    DROP_SCOPE_KIND_MISMATCH,
)

# ---------------------------------------------------------------------------
# Text normalisation and company aliases
# ---------------------------------------------------------------------------

_CORP_SUFFIXES = {
    "limited",
    "ltd",
    "pvt",
    "private",
    "plc",
    "inc",
    "incorporated",
    "company",
    "co",
    "corp",
    "corporation",
    "enterprises",
    "industries",
    "the",
}
_COUNTRY_STYLE = {"india", "indian", "international", "global"}
_WHOLE_MARKERS = {
    "group",
    "company",
    "standalone",
    "consolidated",
    "total",
    "overall",
    "entity",
    "business",
}
_GENERIC_WHOLE_LABELS = {
    "company",
    "the company",
    "group",
    "standalone",
    "consolidated",
    "total",
    "overall",
    "entity",
    "whole company",
    "total company",
    "company total",
    "company level",
    "standalone business",
    "consolidated business",
    "business as a whole",
}
_GENERIC_FIRST_TOKENS = {
    "india",
    "indian",
    "national",
    "global",
    "general",
    "standard",
    "united",
    "new",
    "shree",
    "sri",
    "the",
}


def _norm_text(value: Any) -> str:
    """Lower-case, strip possessives/punctuation and collapse whitespace."""

    if value is None:
        return ""
    s = unicodedata.normalize("NFKC", str(value))
    s = re.sub(r"['’`]s\b", "", s, flags=re.I)
    s = s.replace("&", " and ")
    s = re.sub(r"[^0-9A-Za-z]+", " ", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _strip_whole_markers(norm: str) -> str:
    tokens = norm.split()
    while tokens and tokens[-1] in _WHOLE_MARKERS:
        tokens.pop()
    while tokens and tokens[0] in {"the", "total", "whole"}:
        tokens.pop(0)
    return " ".join(tokens)


@lru_cache(maxsize=1024)
def _company_aliases(company_name: str, symbol: str | None = None) -> frozenset[str]:
    norm = _norm_text(company_name)
    if not norm:
        return frozenset()
    tokens = norm.split()
    core = [t for t in tokens if t not in _CORP_SUFFIXES]
    core_no_country = [t for t in core if t not in _COUNTRY_STYLE]
    aliases: set[str] = {norm}
    if core:
        aliases.add(" ".join(core))
    if core_no_country:
        aliases.add(" ".join(core_no_country))
    # Acronyms with and without corporate suffixes (Bharat Parenterals Limited -> BPL).
    if len(tokens) >= 2:
        aliases.add("".join(t[0] for t in tokens if t))
    if len(core) >= 2:
        aliases.add("".join(t[0] for t in core if t))
    if len(core_no_country) >= 2:
        aliases.add("".join(t[0] for t in core_no_country if t))
    # Brand/first-word alias (Siyaram Silk Mills Limited -> Siyaram).
    if tokens and len(tokens[0]) >= 5 and tokens[0] not in _GENERIC_FIRST_TOKENS:
        aliases.add(tokens[0])
    if symbol:
        sym = _norm_text(symbol)
        if len(sym) >= 3:
            aliases.add(sym)
    return frozenset(a for a in aliases if len(a.replace(" ", "")) >= 3 or a == norm)


def _whole_company_label(scope_name: Any, company_name: Any, symbol: Any) -> bool:
    norm = _norm_text(scope_name)
    if not norm:
        return False
    if norm in _GENERIC_WHOLE_LABELS:
        return True
    core = _strip_whole_markers(norm)
    if core in _GENERIC_WHOLE_LABELS:
        return True
    aliases = _company_aliases(str(company_name or ""), str(symbol) if symbol else None)
    if not aliases:
        return False
    if norm in aliases or core in aliases:
        return True
    norm_tokens = norm.split()
    core_tokens = core.split()
    for alias in aliases:
        if len(alias.replace(" ", "")) < 4:
            continue
        if norm == alias or core == alias:
            return True
        alias_tokens = alias.split()
        # Multi-word alias at the start of the scope label, e.g. "bharat parenterals limited (bpl)".
        if len(alias_tokens) >= 2:
            if norm_tokens[: len(alias_tokens)] == alias_tokens:
                return True
            if core_tokens[: len(alias_tokens)] == alias_tokens:
                return True
    return False


# ---------------------------------------------------------------------------
# Filter 2: industry / macro as company
# ---------------------------------------------------------------------------

_MACRO_STRONG_RE = re.compile(
    r"\b("
    r"gdp|gross domestic product|water stress|water scarcity|water demand|water supply|"
    r"finished steel consumption|steel consumption|potash demand|"
    r"urbani[sz]ation|population|per capita|market size|market demand|addressable|"
    r"opportunity size|industry demand|global market|india market|domestic market|"
    r"foodservice market|demand for|real gdp|ranking in|rank among(?:\s+\w+){0,4}\s+markets|"
    r"countries with extremely high|developing economies|developing countries|production in india|"
    r"rx volume in india"
    r")\b",
    re.I,
)
_MACRO_GEO_RE = re.compile(
    r"\b(india|indian|global|world|worldwide|china|us|usa|united states|europe|asia|africa)\b",
    re.I,
)
_MACRO_METRIC_RE = re.compile(
    r"\b(consumption|demand|market|gdp|water stress|water scarcity|urbani[sz]ation|population|"
    r"penetration|opportunity|ranking|rank among|addressable|production|cagr|rx volume)\b",
    re.I,
)


def _is_industry_macro(row: dict[str, Any]) -> bool:
    metric = str(row.get("metric") or "")
    region = str(row.get("region") or "")
    entity = str(row.get("entity") or "")
    qualifiers = str(row.get("qualifiers") or "")
    combined = " | ".join(x for x in (metric, region, entity, qualifiers) if x)
    if _MACRO_STRONG_RE.search(combined):
        return True
    scope_name = str(row.get("scope_name") or "")
    if scope_name and _MACRO_GEO_RE.search(scope_name) and _MACRO_METRIC_RE.search(metric):
        return True
    return False


# ---------------------------------------------------------------------------
# Filter 3: non-segment buckets
# ---------------------------------------------------------------------------

_AGEING_SCOPE_RE = re.compile(
    r"^\s*(?:<|<=|>|>=|upto|up to)?\s*\d+\s*(?:(?:-|–|—|to)\s*\d+\s*)?(?:days?|d)\s*$",
    re.I,
)
_AGEING_TEXT_RE = re.compile(
    r"\b(ageing|aging|receivable\s+ageing|account\s+receivable\s+ageing|ageing\s+bucket|"
    r"ageing\s+profile|days\s+outstanding|outstanding\s+days)\b",
    re.I,
)
_LABEL_METRIC_RE = re.compile(
    r"\b("
    r"heading|title|label|legend|footnote|logo|wordmark|paragraph|bullet|subtitle|caption|"
    r"axis|page\s+number|printed\s+page\s+number|chart\s+unit|chart\s+panel|section\s+list\s+item|"
    r"panel\s+text|page\s+subtitle|slice\s+label|annotation|commentary|quote|"
    r"banner\s+text|transition\s+text|faint\s+text|sign-off|signatory|website|phone|fax|"
    r"date|reporting\s+period|results\s+period|quarter\s+ended|subject|company\s+logo|brand\s+logo|"
    r"note\s*\d+|management\s+commentary|map\s+marker|marker\s+number|map\s+callout|"
    r"photo\s+overlay|gps\s+map|facility\s+unit\s+map"
    r")\b",
    re.I,
)
_LABEL_SCOPE_RE = re.compile(
    r"^(chart|section|page|slide|panel|logo|legend|footnote|axis|donut\s+chart)\b", re.I
)


def looks_like_prose_blob(value: Any) -> bool:
    """Return True when an amount field is prose, not a figure."""

    if value is None:
        return False
    s = str(value).strip()
    if not s:
        return False
    words = re.findall(r"[A-Za-z]+", s)
    if len(words) >= 8:
        return True
    if len(s) > 90 and len(words) >= 4:
        return True
    if re.search(r"[.;]\s+[A-Za-z]", s) and len(words) >= 4:
        return True
    if re.search(
        r"\b(is|are|was|were|will|shall|has|have|had|helped|projected|expected|"
        r"increased|decreased|constituted|contributed|represents|standalone|derived|"
        r"we|our|company|offers?|provides?|operates?|produces?|manufactures?|exports?|"
        r"sells?|distributes?|serves?|presence|leading|established|incorporated)\b",
        s,
        re.I,
    ) and len(words) >= 3:
        return True
    # Short narrative sentence without a verb from the list above (e.g. "Largest manufacturer of pipes").
    if len(words) >= 4 and not re.search(r"\d", s):
        return True
    if ":" in s and len(words) >= 2:
        return True
    return False


def _is_non_segment_bucket(row: dict[str, Any]) -> tuple[bool, str | None]:
    not_a_fact = row.get("not_a_fact")
    if not_a_fact not in (None, "", 0, "0"):
        return True, f"not_a_fact:{not_a_fact}"

    scope_name = row.get("scope_name")
    if scope_name is None or not str(scope_name).strip():
        return True, "blank_scope_name"

    scope_text = str(scope_name).strip()
    if _AGEING_SCOPE_RE.match(scope_text):
        return True, "ar_ageing_bucket"
    metric = str(row.get("metric") or "")
    region = str(row.get("region") or "")
    entity = str(row.get("entity") or "")
    combined_text = " | ".join((scope_text, metric, region, entity))
    if _AGEING_TEXT_RE.search(combined_text):
        return True, "ar_ageing_bucket"

    if _LABEL_METRIC_RE.search(metric) or _LABEL_SCOPE_RE.match(scope_text):
        return True, "chart_or_section_label"

    if looks_like_prose_blob(row.get("amount")):
        return True, "prose_blob_amount"
    return False, None


# ---------------------------------------------------------------------------
# Filter 4: scope-kind sanity
# ---------------------------------------------------------------------------

_GEOGRAPHY_NAMES: frozenset[str] = frozenset(
    {
        # Countries / territories
        "india", "bharat", "usa", "us", "u s", "united states", "united states of america", "america", "americas",
        "canada", "mexico", "brazil", "argentina", "chile", "peru", "colombia", "venezuela",
        "bolivia", "guatemala", "costa rica", "panama", "uruguay", "paraguay", "ecuador",
        "congo", "dr congo", "democratic republic of congo", "s korea", "south korea",
        "uk", "u k", "united kingdom", "britain", "england", "scotland", "wales", "ireland",
        "france", "germany", "italy", "spain", "portugal", "netherlands", "holland", "belgium",
        "luxembourg", "switzerland", "austria", "sweden", "norway", "denmark", "finland",
        "iceland", "poland", "czech republic", "czechia", "slovakia", "slovenia", "hungary",
        "romania", "bulgaria", "croatia", "serbia", "greece", "turkey", "turkiye", "russia",
        "ukraine", "belarus", "moldova", "lithuania", "latvia", "estonia", "kazakhstan",
        "uzbekistan", "turkmenistan", "kyrgyzstan", "tajikistan", "china", "japan", "south korea",
        "korea", "north korea", "taiwan", "hong kong", "macau", "singapore", "malaysia",
        "indonesia", "thailand", "vietnam", "viet nam", "philippines", "myanmar", "cambodia",
        "laos", "brunei", "mongolia", "bangladesh", "pakistan", "sri lanka", "nepal", "bhutan",
        "afghanistan", "maldives", "mauritius", "seychelles", "uae", "united arab emirates",
        "saudi arabia", "qatar", "kuwait", "oman", "bahrain", "iraq", "iran", "israel", "jordan",
        "lebanon", "syria", "yemen", "egypt", "morocco", "algeria", "tunisia", "libya", "sudan",
        "ethiopia", "kenya", "tanzania", "uganda", "rwanda", "nigeria", "ghana", "ivory coast",
        "senegal", "cameroon", "south africa", "zimbabwe", "zambia", "mozambique", "botswana",
        "namibia", "angola", "madagascar", "australia", "new zealand", "fiji", "papua new guinea",
        # Regions / blocks / exposure labels
        "europe", "eu", "european union", "european", "north america", "south america",
        "latin america", "latam", "central america", "caribbean", "asia", "asia pacific", "apac",
        "asean", "saarc", "middle east", "mena", "gcc", "africa", "sub-saharan africa",
        "north africa", "west africa", "east africa", "southern africa", "cis", "brics",
        "oceania", "nordics", "scandinavia", "benelux", "iberia", "southeast asia", "south east asia",
        "south asia", "central asia", "west asia", "eastern europe", "western europe", "global",
        "worldwide", "world", "international", "domestic", "overseas", "export", "exports",
        "others", "other countries", "other regions", "rest of world", "rest of the world",
        "row", "rowa", "rotw", "outside india", "foreign", "abroad", "pan india", "ncr",
        "regional", "north", "south", "east", "west", "central", "colombo", "mumbai market",
        "haliyal", "bagalkot", "ramdurg", "morbi", "himmatnagar", "idar", "dholka", "mehsana",
        "other states", "other state", "metro", "mini metro", "urban", "semi urban", "rural",
        "town", "towns", "city", "cities", "tier 1", "tier 2", "tier 3", "tier 1 city",
        "tier 2 city", "tier 3 city", "top 8 cities", "top cities", "dr congo", "s korea",
        # Indian states and union territories
        "andhra pradesh", "arunachal pradesh", "assam", "bihar", "chhattisgarh", "goa", "gujarat",
        "haryana", "himachal pradesh", "jharkhand", "karnataka", "kerala", "madhya pradesh",
        "maharashtra", "manipur", "meghalaya", "mizoram", "nagaland", "odisha", "orissa", "punjab",
        "rajasthan", "sikkim", "tamil nadu", "telangana", "tripura", "uttar pradesh", "uttarakhand",
        "west bengal", "delhi", "new delhi", "delhi ncr", "jammu and kashmir", "jammu kashmir",
        "ladakh", "puducherry", "pondicherry", "chandigarh", "andaman and nicobar islands",
        "andaman nicobar", "lakshadweep", "dadra and nagar haveli", "daman and diu",
        # Major Indian commercial cities sometimes used as geography splits
        "mumbai", "pune", "chennai", "bangalore", "bengaluru", "hyderabad", "ahmedabad", "surat",
        "kolkata", "jaipur", "indore", "coimbatore", "nagpur", "vadodara", "ludhiana", "kochi",
        "noida", "gurgaon", "gurugram", "faridabad", "aurangabad", "nashik", "rajkot", "vapi",
        "bhiwadi", "neemrana", "sanand", "hosur", "tirupur", "panipat", "baddi", "sricity",
        "visakhapatnam", "vizag", "bhubaneswar", "raipur", "dehradun", "jodhpur", "kanpur",
        "lucknow", "patna", "ranchi", "guwahati",
    }
)
_GEO_PHRASES = (
    "middle east",
    "latin america",
    "south east asia",
    "southeast asia",
    "north america",
    "south america",
    "rest of world",
    "rest of the world",
    "european union",
    "united states",
    "united kingdom",
    "united arab emirates",
    "saudi arabia",
    "south africa",
    "new zealand",
    "sri lanka",
    "hong kong",
    "south korea",
    "north korea",
    "papua new guinea",
    "czech republic",
    "andaman",
    "jammu",
    "uttar pradesh",
    "madhya pradesh",
    "andhra pradesh",
    "arunachal pradesh",
    "himachal pradesh",
    "tamil nadu",
    "west bengal",
    "dadra",
    "daman",
)
_GEO_CONNECTORS = {"and", "of", "the", "north", "south", "east", "west", "central", "other", "rest", "greater", "pan", "dr", "s"}
_GEO_META_TOKENS = {"global", "world", "worldwide", "international", "others", "foreign", "abroad"}
_GEO_SUFFIX_TOKENS = {"region", "regions", "market", "markets", "district", "districts", "dist", "business"}
_GEO_ROLE_TOKENS = {"domestic", "export", "exports", "overseas", "international"}
_INDIAN_STATE_CODE_RE = re.compile(
    r"\((?:TN|AP|KN|KA|MH|GJ|UP|MP|WB|RJ|PB|HR|KL|TS|TG|OR|OD|BR|JH|CG|UK|HP|GA|DL)\)", re.I
)


def _fold_ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")


def is_geography_name(scope_name: Any) -> bool:
    """True when *scope_name* looks like a country/state/region (not Sedan/SUV/Petrol)."""

    if scope_name is None:
        return False
    s = unicodedata.normalize("NFKC", str(scope_name)).strip()
    if not s:
        return False
    if _INDIAN_STATE_CODE_RE.search(s):
        return True
    s = _fold_ascii(s)
    s = re.sub(r"^(state|country|region|city|province)\s*[:\-]\s*", "", s, flags=re.I).strip()
    # Drop parenthetical qualifiers such as "Asia (Excluding India)" / "Americas (North + South)".
    s = re.sub(r"\([^)]*\)", " ", s)
    norm = _norm_text(s)
    if not norm:
        return False
    if norm in _GEOGRAPHY_NAMES:
        return True
    for phrase in _GEO_PHRASES:
        if phrase in norm:
            return True
    tokens = [t for t in norm.split() if t not in _GEO_CONNECTORS and t not in _GEO_SUFFIX_TOKENS]
    if not tokens:
        return False
    # All meaningful tokens must be known geographies (e.g. "europe and north america").
    if all(t in _GEOGRAPHY_NAMES for t in tokens):
        return True
    # Exposure role labels with at most one qualifier: "Seafood Exports", "Exports Petroleum",
    # "Domestic LPG".  Do not accept OCR labels such as "India flag column".
    if len(tokens) <= 2 and any(t in _GEO_ROLE_TOKENS for t in tokens):
        return True
    return False


_CAPACITY_METRIC_RE = re.compile(
    r"\b(installed\s+capacity|production\s+capacity|manufacturing\s+capacity|total\s+capacity|"
    r"capacity)\b",
    re.I,
)
_UTILISATION_RE = re.compile(r"utili[sz]ation|capacity\s+utili[sz]", re.I)


def _is_capacity_percent_mismatch(row: dict[str, Any]) -> bool:
    metric = str(row.get("metric") or "")
    if not _CAPACITY_METRIC_RE.search(metric) or _UTILISATION_RE.search(metric):
        return False
    unit = str(row.get("unit") or "").strip().lower()
    if unit in {"%", "percent", "percentage", "pct"}:
        return True
    if str(row.get("figure_kind") or "").strip().lower() == "percent":
        return True
    amount = str(row.get("amount") or "").strip()
    if amount.endswith("%"):
        return True
    return False


def _is_scope_kind_mismatch(row: dict[str, Any]) -> tuple[bool, str | None]:
    scope_value = str(row.get("scope_value") or "").strip().lower()
    scope_name = row.get("scope_name")
    if scope_value == "geography" and not is_geography_name(scope_name):
        return True, "geography_not_geography"
    if _is_capacity_percent_mismatch(row):
        return True, "capacity_percent_mismatch"
    return False, None


# ---------------------------------------------------------------------------
# Public classifier / cleaner
# ---------------------------------------------------------------------------


def classify_fact(row: dict[str, Any]) -> tuple[bool, str | None, str | None]:
    """Classify one presentation fact row.

    Returns ``(keep, drop_reason, drop_detail)``.  When ``keep`` is True both
    ``drop_reason`` and ``drop_detail`` are None.
    """

    # Capacity printed as a percentage is a scope-kind/metric mismatch even when
    # scope_name is blank (e.g. Megastar "Installed Capacity (MTPA) = 85%").
    if _is_capacity_percent_mismatch(row):
        return False, DROP_SCOPE_KIND_MISMATCH, "capacity_percent_mismatch"

    # Filter 3 pieces run before filter 1 so label rows such as
    # "Asian Granito Chart section heading" get the more specific non-segment reason.
    is_bucket, bucket_detail = _is_non_segment_bucket(row)
    if is_bucket:
        return False, DROP_NON_SEGMENT_BUCKET, bucket_detail

    if _is_industry_macro(row):
        return False, DROP_INDUSTRY_MACRO, "macro_or_industry_indicator"

    scope_kind = str(row.get("scope_value") or "").strip().lower()
    if scope_kind not in {"subsidiary", "plant"} and _whole_company_label(
        row.get("scope_name"), row.get("company_name"), row.get("symbol")
    ):
        return False, DROP_WHOLE_COMPANY, "scope_is_company"

    mismatch, mismatch_detail = _is_scope_kind_mismatch(row)
    if mismatch:
        return False, DROP_SCOPE_KIND_MISMATCH, mismatch_detail

    return True, None, None


def clean_facts(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Split rows into ``kept`` and ``dropped`` (with explicit ``drop_reason``)."""

    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    by_reason: dict[str, int] = {r: 0 for r in DROP_REASONS}
    by_detail: dict[str, int] = {}
    by_scope: dict[str, dict[str, int]] = {}

    for row in rows:
        scope_value = str(row.get("scope_value") or "")
        scope_stats = by_scope.setdefault(
            scope_value, {"total": 0, "kept": 0, "dropped": 0}
        )
        scope_stats["total"] += 1
        keep, reason, detail = classify_fact(row)
        if keep:
            kept.append(dict(row))
            scope_stats["kept"] += 1
        else:
            out = dict(row)
            out["drop_reason"] = reason
            out["drop_detail"] = detail
            dropped.append(out)
            scope_stats["dropped"] += 1
            if reason:
                by_reason[reason] = by_reason.get(reason, 0) + 1
            detail_key = f"{reason}:{detail}" if detail else str(reason)
            by_detail[detail_key] = by_detail.get(detail_key, 0) + 1

    return {
        "kept": kept,
        "dropped": dropped,
        "stats": {
            "total": len(kept) + len(dropped),
            "kept": len(kept),
            "dropped": len(dropped),
            "dropped_by_reason": by_reason,
            "dropped_by_detail": by_detail,
            "by_scope_value": by_scope,
        },
    }


_FACT_SQL_COLUMNS = (
    "f.id AS fact_id, f.deck_id, f.page, f.region, f.metric, f.amount, f.unit, f.currency, "
    "f.period, f.basis, f.entity, f.qualifiers, f.evidence, f.not_a_fact, f.period_type, "
    "f.period_start, f.period_end, f.basis_value, f.scope_value, f.scope_name, "
    "f.figure_kind, f.nature, f.scale, d.sha256 AS deck_sha256, d.isin, d.company_name, "
    "d.symbol, d.exchange, d.sector, d.known_at, d.quarter, d.kind AS deck_kind, "
    "d.title AS deck_title"
)


def load_presentation_facts(
    decks_db: str | Path = DEFAULT_DECKS_DB,
    *,
    as_of: str | None = None,
    scope_kinds: Iterable[str] = SCOPE_KINDS,
    include_not_a_fact: bool = False,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Read presentation facts bounded by scope kind, PIT date and optional limit."""

    kinds = tuple(scope_kinds)
    if not kinds:
        return []
    placeholders = ",".join("?" for _ in kinds)
    sql = (
        f"SELECT {_FACT_SQL_COLUMNS} FROM fact f JOIN deck d ON d.id = f.deck_id "
        f"WHERE f.scope_value IN ({placeholders})"
    )
    params: list[Any] = list(kinds)
    if not include_not_a_fact:
        sql += " AND f.not_a_fact IS NULL"
    if as_of:
        sql += " AND substr(d.known_at, 1, 10) <= ?"
        params.append(str(as_of)[:10])
    sql += " ORDER BY d.id, f.page, f.id"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))

    con = connect_ro(decks_db)
    try:
        cur = con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        con.close()


def count_raw_presentation_facts(decks_db: str | Path = DEFAULT_DECKS_DB) -> dict[str, int]:
    """Raw counts per scope kind (including not_a_fact rows) for probe reporting."""

    placeholders = ",".join("?" for _ in SCOPE_KINDS)
    con = connect_ro(decks_db)
    try:
        rows = con.execute(
            f"SELECT scope_value, COUNT(*) FROM fact WHERE scope_value IN ({placeholders}) "
            "GROUP BY scope_value",
            list(SCOPE_KINDS),
        ).fetchall()
        return {str(k): int(v) for k, v in rows}
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Probe: concrete Section 2 examples
# ---------------------------------------------------------------------------

# Clean examples from POLICY_EDGE_PLAN.md Section 2.
CLEAN_EXAMPLES: dict[int, str] = {
    348607: "Happiest Minds BFSI 12.2%",
    349017: "Happiest Minds IMSS 21.2%",
    268165: "Arisinfra Services 4%",
    396223: "Cosmo Ferrites Europe 28%",
    271626: "Info Edge Real estate 663 mn",
    237776: "Sportking Unit III - Spinning Unit 3,12,672 Spindles",
}

# Error examples from POLICY_EDGE_PLAN.md Section 2 (bucket -> fact ids).
FAILURE_EXAMPLES: dict[str, list[tuple[int, str]]] = {
    DROP_WHOLE_COMPANY: [
        (218497, "Siyaram's revenue growth CAGR (whole company as segment)"),
        (218498, "Siyaram's gross profit growth CAGR (whole company as segment)"),
        (226872, "EID Parry group revenue from operations (Group)"),
        (360032, "Bharat Parenterals bpl standalone revenue (channel bpl)"),
    ],
    DROP_INDUSTRY_MACRO: [
        (370529, "SAIL product: India Finished Steel Consumption=88.7 mtpa"),
        (316491, "EMS geography: India Water stress=66%"),
    ],
    DROP_NON_SEGMENT_BUCKET: [
        (262458, "Justo segment: <90 Days AR ageing"),
        (262464, "Justo segment: < 90 Days AR ageing table"),
        (236209, "Asian Granito Chart section heading (Q2FY25)"),
        (236228, "Asian Granito Chart section heading (H1FY25)"),
    ],
    DROP_SCOPE_KIND_MISMATCH: [
        (393077, "Hyundai geography: Sedan"),
        (393065, "Hyundai geography: SUV"),
        (316322, "Megastar Installed Capacity (MTPA)=85%"),
    ],
}


def probe_decks(
    decks_db: str | Path = DEFAULT_DECKS_DB,
    *,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Run the deterministic filters read-only and verify Section 2 examples."""

    rows = load_presentation_facts(decks_db, as_of=as_of, include_not_a_fact=False)
    cleaned = clean_facts(rows)
    raw_counts = count_raw_presentation_facts(decks_db)

    by_id_kept = {int(r["fact_id"]): r for r in cleaned["kept"]}
    by_id_dropped = {int(r["fact_id"]): r for r in cleaned["dropped"]}

    clean_checks: list[dict[str, Any]] = []
    for fid, label in CLEAN_EXAMPLES.items():
        row = by_id_kept.get(fid)
        if row is None:
            dropped = by_id_dropped.get(fid, {})
            clean_checks.append(
                {
                    "fact_id": fid,
                    "label": label,
                    "expected": "keep",
                    "ok": False,
                    "drop_reason": dropped.get("drop_reason"),
                    "drop_detail": dropped.get("drop_detail"),
                }
            )
        else:
            clean_checks.append(
                {
                    "fact_id": fid,
                    "label": label,
                    "expected": "keep",
                    "ok": True,
                    "scope_value": row.get("scope_value"),
                    "scope_name": row.get("scope_name"),
                    "metric": row.get("metric"),
                    "amount": row.get("amount"),
                    "unit": row.get("unit"),
                }
            )

    failure_checks: list[dict[str, Any]] = []
    for expected_reason, items in FAILURE_EXAMPLES.items():
        for fid, label in items:
            dropped = by_id_dropped.get(fid)
            actual_reason = dropped.get("drop_reason") if dropped else None
            actual_detail = dropped.get("drop_detail") if dropped else None
            failure_checks.append(
                {
                    "fact_id": fid,
                    "label": label,
                    "expected_reason": expected_reason,
                    "actual_reason": actual_reason,
                    "actual_detail": actual_detail,
                    "ok": actual_reason == expected_reason,
                }
            )

    return {
        "decks_db": str(decks_db),
        "as_of": as_of,
        "raw_scope_counts_including_not_a_fact": raw_counts,
        "stats": cleaned["stats"],
        "clean_examples": clean_checks,
        "failure_examples": failure_checks,
        "all_examples_ok": all(c["ok"] for c in clean_checks)
        and all(c["ok"] for c in failure_checks),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _write_json(path: Path, payload: Any) -> None:
    out = guard_output_path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("probe", "clean"):
        p = sub.add_parser(name)
        p.add_argument("--decks-db", default=str(DEFAULT_DECKS_DB))
        p.add_argument("--as-of", default=None, help="PIT cutoff YYYY-MM-DD (deck known_at <= as_of)")
        p.add_argument("--json-out", default=None, help="optional guarded side JSON output")
        p.add_argument("--summary-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "probe":
        result = probe_decks(args.decks_db, as_of=args.as_of)
    else:
        rows = load_presentation_facts(args.decks_db, as_of=args.as_of)
        cleaned = clean_facts(rows)
        result = {
            "decks_db": str(args.decks_db),
            "as_of": args.as_of,
            "stats": cleaned["stats"],
            "kept": [] if args.summary_only else cleaned["kept"],
            "dropped": [] if args.summary_only else cleaned["dropped"],
        }
    if args.json_out:
        _write_json(Path(args.json_out), result)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":  # pragma: no cover - module CLI
    raise SystemExit(main())
