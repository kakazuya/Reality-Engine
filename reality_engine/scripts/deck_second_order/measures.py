"""Approved measure-name registry for the second-order calculation layer.

The War Room approved list (`names_approved_20261222.csv`) splits printed names into `same`, `near`, `own` and
`not_a_measure`.  Only `same` rows may enter a calculation.  `near` and `own` stay visible for display and
nearest-support but are never added, grown or compared.  If the approved CSV is absent, the older
`deck_measure_map.map_name` is used as a deterministic fallback and logged in `measure_source`.

Lookup keys printed names by exact whitespace-normalised lowercase text first.  The `deck_measure_map.clean()`
fallback is only used when the exact printed name is not in the list, and every cross-`match` collision in that
fallback resolves to the worst (most restrictive) match priority (`not_a_measure > own > near > same`) so a
`near`/`own`/`not_a_measure` printed name can never be promoted to `same` by cleaning.
"""

from __future__ import annotations

import csv
import functools
import re
from pathlib import Path

from reality_engine.scripts.deck_measure_map import clean, map_name

DEFAULT_APPROVED_CSV = Path("D:/RealityEngine/controller/command/from_hp/measures/names_approved_20261222.csv")

# Higher number = more restrictive / worst-case fail-closed.
_PRIORITY = {"same": 0, "near": 1, "own": 2, "not_a_measure": 3}
_INVENTORY_WORD = r"(?:inventor(?:y|ies)|stocks?)"
_SIGN_SENSITIVE = (
    # "(Increase)/Decrease in Inventory/Inventories/Stock/Stocks" and symmetric spellings.
    re.compile(r"(?:\(\s*)?(?:inc\.?|increase)\s*\)?\s*/?\s*\(?\s*(?:dec\.?|decrease)\b.*\b"
               + _INVENTORY_WORD, re.I),
    re.compile(r"(?:\(\s*)?(?:dec\.?|decrease)\s*\)?\s*/\s*\(?\s*(?:inc\.?|increase)\b.*\b"
               + _INVENTORY_WORD, re.I),
    # Cash-flow lines: "Net Increase/(Decrease) in Cash", "Net Inc/(Dec) in Cash", both orders,
    # with or without brackets around either direction.
    re.compile(r"\bnet\s+(?:\(\s*)?(?:inc\.?|increase)\s*\)?\s*/\s*\(?\s*(?:dec\.?|decrease)\b.*\bin\s+cash\b",
               re.I),
    re.compile(r"\bnet\s+(?:\(\s*)?(?:dec\.?|decrease)\s*\)?\s*/\s*\(?\s*(?:inc\.?|increase)\b.*\bin\s+cash\b",
               re.I),
    re.compile(r"exceptional\s+item\s*\(\s*gain\s*\)\s*/\s*loss", re.I),
)


def exact_key(name) -> str:
    """Whitespace-normalised lowercase printed name used as the primary approved-list key."""
    return " ".join(str(name or "").strip().lower().split())


def _entry(row: dict) -> dict | None:
    match = (row.get("match") or "").strip().lower()
    if match not in _PRIORITY:
        return None
    return {
        "printed_name": row.get("printed_name") or "",
        "measure_id": (row.get("measure_id") or "").strip(),
        "unit_family": (row.get("unit_family") or "").strip(),
        "how": (row.get("how") or "").strip(),
        "match": match,
        "note": (row.get("note") or "").strip(),
        "source": "approved_20261222",
    }


def _worst_entry(entries: list[dict], *, fallback_conflict_note: str = "approved list key conflict") -> dict:
    """Resolve a key collision toward the most restrictive match; never promote a non-same row to same."""
    worst_rank = max(_PRIORITY[e["match"]] for e in entries)
    worst = [e for e in entries if _PRIORITY[e["match"]] == worst_rank]
    chosen = sorted(worst, key=lambda e: (exact_key(e["printed_name"]), e["measure_id"]))[0]
    if worst_rank == 0:
        ids = {e["measure_id"] for e in entries}
        if len(ids) > 1 or any(not e["measure_id"] for e in entries):
            chosen = {**chosen, "match": "own", "measure_id": "", "note": fallback_conflict_note}
    return dict(chosen)


@functools.lru_cache(maxsize=8)
def _load_approved(path_text: str) -> dict | None:
    """Return {'E:<exact printed name>': entry, 'C:<clean()>': worst-case entry} or None when CSV absent."""
    path = Path(path_text)
    if not path.exists():
        return None
    exact_buckets: dict[str, list[dict]] = {}
    clean_buckets: dict[str, list[dict]] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            entry = _entry(row)
            if entry is None:
                continue
            ek = exact_key(entry["printed_name"])
            if ek:
                exact_buckets.setdefault(ek, []).append(entry)
            ck = clean(entry["printed_name"])
            if ck:
                clean_buckets.setdefault(ck, []).append(entry)
    registry: dict[str, dict] = {}
    for ek, entries in exact_buckets.items():
        registry["E:" + ek] = _worst_entry(entries, fallback_conflict_note="approved list exact-name conflict")
    for ck, entries in clean_buckets.items():
        registry["C:" + ck] = _worst_entry(entries, fallback_conflict_note="approved list clean-key conflict")
    return registry


def approved_registry(path: Path | str | None = None) -> dict | None:
    return _load_approved(str(path or DEFAULT_APPROVED_CSV))


@functools.lru_cache(maxsize=8)
def _registry_rows(path_text: str) -> tuple[tuple, ...] | None:
    registry = _load_approved(path_text)
    if registry is None:
        return None
    return tuple((key, e.get("printed_name") or "", e.get("measure_id") or "", e.get("unit_family") or "",
                  e.get("how") or "", e.get("match") or "", e.get("note") or "", e.get("source") or "")
                 for key, e in sorted(registry.items()))


def registry_rows(path: Path | str | None = None) -> list[tuple] | None:
    rows = _registry_rows(str(path or DEFAULT_APPROVED_CSV))
    return list(rows) if rows is not None else None


def lookup_approved(metric_raw, approved_path: Path | str | None = None) -> dict | None:
    """Exact whitespace-normalised name first, then the worst-case clean() fallback bucket."""
    registry = _load_approved(str(approved_path or DEFAULT_APPROVED_CSV))
    if registry is None:
        return None
    ek = exact_key(metric_raw)
    if ek:
        hit = registry.get("E:" + ek)
        if hit is not None:
            return dict(hit)
    ck = clean(metric_raw)
    if ck:
        hit = registry.get("C:" + ck)
        if hit is not None:
            return dict(hit)
    return None


def map_measure(metric_raw, approved_path: Path | str | None = None) -> dict:
    """Map a printed metric name to {measure_id, unit_family, match, how, note, source}."""
    registry = _load_approved(str(approved_path or DEFAULT_APPROVED_CSV))
    if registry is not None:
        hit = lookup_approved(metric_raw, approved_path)
        if hit is not None:
            return hit
        mid, fam, how = map_name(metric_raw)
        return {"printed_name": str(metric_raw or ""), "measure_id": mid if how != "not_a_measure" else "",
                "unit_family": fam if how != "not_a_measure" else "",
                "how": how, "match": "not_a_measure" if how == "not_a_measure" else "unapproved",
                "note": "", "source": "approved_20261222"}
    # Portable fallback when the controller-side approved list is not mounted.
    mid, fam, how = map_name(metric_raw)
    if how == "not_a_measure":
        match = "not_a_measure"
    elif mid:
        match = "same"
    else:
        match = "unapproved"
    return {"printed_name": str(metric_raw or ""), "measure_id": mid, "unit_family": fam, "how": how,
            "match": match, "note": "approved CSV absent; legacy map_name fallback", "source": "map_name_fallback"}


def can_calculate(entry: dict | None) -> bool:
    return bool(entry and entry.get("match") == "same" and entry.get("measure_id"))


def block_reason(entry: dict | None) -> str | None:
    """None when the row may enter a calculation; otherwise a fail-closed reason code."""
    if can_calculate(entry):
        return None
    match = (entry or {}).get("match")
    return {
        "near": "measure_near_not_comparable",
        "own": "measure_own_not_comparable",
        "not_a_measure": "not_a_measure",
        "unapproved": "measure_unapproved",
    }.get(match, "measure_not_approved_same")


def is_sign_sensitive(metric_raw) -> bool:
    text = str(metric_raw or "")
    return any(rx.search(text) for rx in _SIGN_SENSITIVE)


# Canonical measure kinds separated before any alignment or calculation:
# amount | percent | growth | margin | per_share | quantity | unknown
MEASURE_KINDS = ("amount", "percent", "growth", "margin", "per_share", "quantity", "unknown")

_GROWTH_METRIC_RE = re.compile(
    r"(?i)\b(?:growth|yoy|qoq|mom|cagr|decline|expansion|improvement|contraction|"
    r"bps\s*(?:change|chg|expansion|improvement|decline))\b"
)
_GROWTH_ID_RE = re.compile(r"(?i)(?:growth|cagr|yoy|qoq|change_bps|decline|expansion|improvement)")
_MARGIN_METRIC_RE = re.compile(r"(?i)\b(?:margin|margins|nim|net\s+interest\s+margin)\b")
_PER_SHARE_RE = re.compile(
    r"(?i)\b(?:eps|earnings\s+per\s+share|book\s+value\s+per\s+share|bvps|"
    r"dividend\s+per\s+share|dps|per\s+share)\b"
)
_PER_SHARE_UNIT_RE = re.compile(r"(?i)(?:/\s*share\b|\bper\s+share\b)")
_PER_SHARE_IDS = {"eps", "basic_eps", "diluted_eps", "dps", "bvps", "book_value_per_share", "dividend_per_share"}
_PERCENT_UNIT_RE = re.compile(r"(?i)^(?:%|percent|percentage|bps|bp|basis\s+points?|x|times)$")
_PERCENT_METRIC_RE = re.compile(
    r"(?i)(?:^%\s*|\b(?:percent|percentage|ratio|roe|roce|roa|gnpa|nnpa|ownership|"
    r"utilisation|utilization|share\s+of)\b)"
)
_QUANTITY_UNIT_RE = re.compile(
    r"(?i)(?:\b(?:mt|mtpa|ktpa|mmtpa|tpa|tpd|ktpd|mtpd|kt|mmt|mnt|mn\s*t|kg|tonnes?|tons?|mw|mwp|gw|kw|mwh|gwh|kwh|"
    r"litres?|liters?|kl|mld|kld|mmscmd|bpd|boepd|sq\.?\s*ft\.?|sqft|mn\s*sq\.?\s*ft\.?|sqm|m2|acres?|ha|hectares?|"
    r"garments?|nos?\.?|pieces?|pcs|units?|products?|skus?|stores?|beds?|outlets?|branches?|"
    r"rooms?|keys?|clinics?|hospitals?|offices?|centres?|centers?|"
    r"employees?|headcount|spindles?|vehicles?|quintals?|qtl\.?|barrels?|bbl|msf)\b|"
    r"\b(?:tonnes?|mt)\s*/\s*(?:day|annum|year|d|yr|pa)\b|"
    r"\bper\s+(?:qtl\.?|quintal|tonne|mt|kg|unit|kwh|sqft|sq\.?\s*ft\.?|litre|liter|barrel|bbl|day|month|year)\b|"
    r"/\s*(?:qtl\.?|quintal|mt|tonne|kg|unit|kwh|sqft|litre|liter))"
)
_MONEY_SCALE_RE = re.compile(
    r"(?i)\b(?:crore|crores|cr\.?|crs\.?|lakh|lakhs|lac|lacs|"
    r"million|millions|mn\.?|mns|billion|billions|bn\.?|thousand)\b"
)
_MONEY_UNIT_RE = re.compile(
    r"(?i)(?:₹|\$|€|£|\b(?:inr|rs\.?|usd|eur|gbp|crore|crores|cr\.?|crs\.?|"
    r"lakh|lakhs|lac|lacs|million|millions|mn\.?|mns|billion|billions|bn\.?)\b)"
)
_QUANTITY_DIMS = {
    "mass", "mass_annual", "mass_daily", "power", "energy", "length",
    "volume", "area", "count", "pieces_count", "time", "money_per_unit",
}
_LEGAL_SUFFIX_RE = re.compile(
    r"(?:\b(?:limited|ltd|private|pvt|inc|incorporated|corp|corporation|plc|llc|co|company)\b\s*)+$",
    re.I,
)


def classify_measure_kind(
    metric_raw,
    *,
    unit_raw="",
    currency_raw="",
    figure_kind="",
    unit_family="",
    dimension="",
    amount_raw="",
    measure_id="",
) -> str:
    """Classify a fact into one of amount | percent | growth | margin | per_share | quantity | unknown."""
    metric = str(metric_raw or "").strip()
    unit = str(unit_raw or "").strip()
    cur = str(currency_raw or "").strip()
    fk = str(figure_kind or "").strip().lower()
    ufam = str(unit_family or "").strip().lower()
    dim = str(dimension or "").strip().lower()
    amt = str(amount_raw or "").strip()
    mid = str(measure_id or "").strip().lower()

    has_percent_signal = (
        fk in ("growth", "percent")
        or ufam in ("percent", "bps", "ratio")
        or dim in ("percent", "ratio")
        or bool(_PERCENT_UNIT_RE.fullmatch(unit))
        or unit.endswith("%")
        or amt.rstrip("* ").endswith("%")
    )
    has_quantity_unit = (
        dim in _QUANTITY_DIMS
        or ufam in (_QUANTITY_DIMS | {"quantity", "per_unit"})
        or bool(_QUANTITY_UNIT_RE.search(unit))
        or bool(re.search(
            r"(?i)\d\s*(?:mnt|mmt|mtpa|ktpa|mmtpa|tpd|ktpd|mtpd|mt|kt|kg|mw|gw|kw|mwh|gwh|kwh|km|cm|mm|msf|sqft)\b",
            amt,
        ))
    )
    has_money_scale = dim == "money" or ufam == "money" or bool(_MONEY_SCALE_RE.search(unit))
    has_money_unit = has_money_scale or bool(cur) or bool(_MONEY_UNIT_RE.search(unit))
    has_non_rate_unit = (has_money_scale or has_quantity_unit) and not has_percent_signal
    has_per_share = (
        ufam == "per_share" or dim == "per_share" or mid in _PER_SHARE_IDS
        or "per_share" in mid or bool(_PER_SHARE_RE.search(metric)) or bool(_PER_SHARE_UNIT_RE.search(unit))
    )

    if fk == "growth" or (not has_non_rate_unit and ((mid and _GROWTH_ID_RE.search(mid)) or _GROWTH_METRIC_RE.search(metric))):
        return "growth"
    if has_per_share and not has_percent_signal:
        return "per_share"
    if not has_non_rate_unit:
        if "margin" in mid or mid == "nim" or _MARGIN_METRIC_RE.search(metric):
            return "margin"
        if has_percent_signal or _PERCENT_METRIC_RE.search(metric):
            return "percent"
    if has_quantity_unit:
        return "quantity"
    if has_money_unit:
        return "amount"
    return "unknown"


def _entity_stem(name) -> str:
    s = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()
    if not s:
        return ""
    stemmed = _LEGAL_SUFFIX_RE.sub("", s).strip()
    return stemmed or s


def is_company_entity_name(scope_name, company_name, symbol=None) -> bool:
    """True when a company-scoped row's scope_name is the issuer's own legal name or symbol.

    Safe issuer-prefix matching: the scope tokens must form a leading prefix of the issuer's
    legal-name tokens (no extra tokens absent from the issuer name), so short names such as
    "Protean" for "Protean eGov Technologies Limited" match, while non-issuer parts stay
    distinct -- "CDMO", "Sugar" (not a leading token of the issuer name), "Adani Power
    Payments Bank" and "NSDL Payments Bank" (extra tokens) never match the issuer total.
    """
    sn = _entity_stem(scope_name)
    if not sn:
        return False
    cn = _entity_stem(company_name)
    if cn and sn == cn:
        return True
    sym = re.sub(r"[^a-z0-9]+", " ", str(symbol or "").lower()).strip()
    if sym and len(sym) >= 2 and sn == sym:
        return True
    if cn:
        s_toks, c_toks = sn.split(), cn.split()
        if s_toks and len(s_toks) <= len(c_toks) and len(s_toks[0]) >= 2:
            if s_toks == c_toks[: len(s_toks)]:
                return True
            if (
                len(s_toks) >= 2
                and s_toks[:-1] == c_toks[: len(s_toks) - 1]
                and len(s_toks[-1]) >= 4
                and c_toks[len(s_toks) - 1].startswith(s_toks[-1])
            ):
                return True
    return False


def is_issuer_itself(part_name, company_name, symbol=None, aliases=()) -> bool:
    """True only when `part_name` provably IS the issuer itself (whole company).

    Accepts the legal-suffix-trimmed issuer name, a leading short form of it, its symbol,
    a verified exact alias, or an all-caps acronym equal to the initials of the issuer's
    own name words. A subsidiary/JV/geography/brand/segment merely sharing a word with the
    issuer (extra tokens such as "Europe", "US", "Paints", "Clinics") never matches.
    """
    part = str(part_name or "").strip()
    if not part:
        return False
    if is_company_entity_name(part, company_name, symbol):
        return True
    stem = _entity_stem(part)
    for alias in aliases or ():
        if stem and stem == _entity_stem(alias):
            return True
    letters = re.sub(r"[^A-Za-z]", "", part)
    if letters and len(letters) >= 2 and letters.isupper() and part.replace(" ", "").replace(".", "") == letters:
        cn = _entity_stem(company_name)
        if cn and "".join(t[0] for t in cn.split() if t).upper() == letters.upper():
            return True
    return False
