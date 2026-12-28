"""Exact Decimal number parsing and unit conversion for the second-order deck layer.

All money is normalised within one currency only: INR to INR Cr, other currencies to <CUR> mn.  Cross-currency
comparison requires an explicit FX rate supplied by the caller; nothing here guesses a rate.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, localcontext

PREC = 28
MONEY_SIZE_INR = Decimal("10000000")      # 1 crore
MONEY_SIZE_OTHER = Decimal("1000000")     # 1 million


class UnitError(ValueError):
    """A unit or amount that cannot be normalised deterministically; `.code` is a stable reason code."""

    def __init__(self, code: str, message: str = ""):
        self.code = code
        super().__init__(message or code)


_NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_ISO_CODES = {
    "INR", "USD", "EUR", "GBP", "ZAR", "AUD", "JPY", "AED", "SGD", "CAD", "CHF", "CNY", "HKD", "NZD",
    "SEK", "NOK", "DKK", "BRL", "MXN", "KRW", "TWD", "THB", "IDR", "MYR", "PHP", "VND", "SAR", "QAR",
    "KWD", "BHD", "OMR", "EGP", "NGN", "KES", "PLN", "TRY", "ILS", "CZK", "HUF", "RON", "BGN", "HRK",
    "ISK", "RUB", "UAH", "ARS", "CLP", "COP", "PEN", "PKR", "BDT", "LKR", "NPR", "TZS", "UGX", "MAD",
}
# Complete official SIX Group ISO-4217 Table A.1 active code list (published 2026-09-17, 178 codes) plus recent
# historic filing codes (ANG, BGN, CUC, HRK, SLL, ZWL) used to block currency-bearing custom units/denominators.
# MNT stays out of lowercase _CURRENCIES so Indian-filing "MnT" still parses as Million Tonnes in _PHYSICAL.
_ALL_ISO_4217 = _ISO_CODES | {
    "AED", "AFN", "ALL", "AMD", "ANG", "AOA", "ARS", "AUD", "AWG", "AZN", "BAM", "BBD", "BDT", "BGN",
    "BHD", "BIF", "BMD", "BND", "BOB", "BOV", "BRL", "BSD", "BTN", "BWP", "BYN", "BZD", "CAD", "CDF",
    "CHE", "CHF", "CHW", "CLF", "CLP", "CNY", "COP", "COU", "CRC", "CUC", "CUP", "CVE", "CZK", "DJF",
    "DKK", "DOP", "DZD", "EGP", "ERN", "ETB", "EUR", "FJD", "FKP", "GBP", "GEL", "GHS", "GIP", "GMD",
    "GNF", "GTQ", "GYD", "HKD", "HNL", "HRK", "HTG", "HUF", "IDR", "ILS", "INR", "IQD", "IRR", "ISK",
    "JMD", "JOD", "JPY", "KES", "KGS", "KHR", "KMF", "KPW", "KRW", "KWD", "KYD", "KZT", "LAK", "LBP",
    "LKR", "LRD", "LSL", "LYD", "MAD", "MDL", "MGA", "MKD", "MMK", "MNT", "MOP", "MRU", "MUR", "MVR",
    "MWK", "MXN", "MXV", "MYR", "MZN", "NAD", "NGN", "NIO", "NOK", "NPR", "NZD", "OMR", "PAB", "PEN",
    "PGK", "PHP", "PKR", "PLN", "PYG", "QAR", "RON", "RSD", "RUB", "RWF", "SAR", "SBD", "SCR", "SDG",
    "SEK", "SGD", "SHP", "SLE", "SLL", "SOS", "SRD", "SSP", "STN", "SVC", "SYP", "SZL", "THB", "TJS",
    "TMT", "TND", "TOP", "TRY", "TTD", "TWD", "TZS", "UAH", "UGX", "USD", "USN", "UYI", "UYU", "UYW",
    "UZS", "VED", "VES", "VND", "VUV", "WST", "XAD", "XAF", "XAG", "XAU", "XBA", "XBB", "XBC", "XBD",
    "XCD", "XCG", "XDR", "XOF", "XPD", "XPF", "XPT", "XSU", "XTS", "XUA", "XXX", "YER", "ZAR", "ZMW",
    "ZWG", "ZWL",
}
_CURRENCIES = {code.lower(): code for code in _ISO_CODES}

_ALIAS = {
    "rs": "inr", "inr": "inr", "usd": "usd", "us$": "usd", "eur": "eur", "gbp": "gbp",
    "rupee": "inr", "rupees": "inr", "dollar": "usd", "dollars": "usd", "euro": "eur", "euros": "eur",
    "pound": "gbp", "pounds": "gbp",
    "crores": "crore", "crore": "crore", "cr": "crore", "crs": "crore",
    "lakhs": "lakh", "lakh": "lakh", "lacs": "lakh", "lac": "lakh",
    "millions": "million", "million": "million", "mn": "million", "mns": "million", "mln": "million",
    "mil": "million",
    "billions": "billion", "billion": "billion", "bn": "billion", "bln": "billion", "bil": "billion",
    "thousands": "thousand", "thousand": "thousand", "k": "thousand", "000": "thousand",
    "percentage": "%",
    "basis": "basis", "point": "point", "points": "point", "bps": "bps", "bp": "bps",
    "nos": "no", "no": "no", "number": "no", "numbers": "no", "count": "no", "pcs": "pieces",
    "piece": "pieces", "pieces": "pieces", "share": "no", "shares": "no", "unit": "no", "units": "no",
    "employee": "no", "employees": "no", "people": "no", "person": "no", "persons": "no",
    "years": "year", "year": "year", "yrs": "year", "yr": "year",
    "months": "month", "month": "month",
    "tonnes": "tonne", "tonne": "tonne", "tons": "ton", "ton": "tonne", "metric": "metric",
    "kg": "kg", "g": "g", "mt": "mt", "kt": "kt", "mmt": "mmt",
    "mw": "mw", "gw": "gw", "kw": "kw", "w": "w",
    "mwh": "mwh", "gwh": "gwh", "kwh": "kwh", "wh": "wh",
    "sq": "sq", "square": "sq", "mtrs": "m", "mtr": "m", "meters": "m", "meter": "m",
    "metres": "m", "metre": "m", "m": "m", "sqm": "sqm", "m2": "m2",
    "ft": "ft", "feet": "ft", "foot": "ft", "sqft": "sqft", "ft2": "ft2",
    "miles": "mile", "mile": "mile",
    "ha": "ha", "hectare": "ha", "hectares": "ha", "acre": "acre", "acres": "acre",
    "km": "km", "cm": "cm", "mm": "mm", "km2": "km2",
    "litres": "l", "liters": "l", "liter": "l", "litre": "l", "ltr": "l", "l": "l",
    "ml": "ml", "kl": "kl", "m3": "m3",
    "times": "times", "fold": "fold", "multiple": "times", "x": "x",
    "in": "", "of": "", "the": "", "amount": "", "amounts": "", "amt": "", "figure": "", "figures": "",
    "value": "", "values": "", "only": "", "approx": "", "absolute": "",
}

_MONEY_SCALE = {
    "thousand": Decimal("1000"), "lakh": Decimal("100000"), "million": Decimal("1000000"),
    "crore": Decimal("10000000"), "billion": Decimal("1000000000"),
}

# exact physical conversions: key -> (canonical unit, dimension, factor to canonical)
_PHYSICAL = {
    "kg": ("MT", "mass", "0.001"), "g": ("MT", "mass", "0.000001"),
    "tonne": ("MT", "mass", "1"), "mt": ("MT", "mass", "1"), "metric tonne": ("MT", "mass", "1"),
    "metric mt": ("MT", "mass", "1"),
    "kt": ("MT", "mass", "1000"), "thousand tonne": ("MT", "mass", "1000"),
    "thousand mt": ("MT", "mass", "1000"),
    "mmt": ("MT", "mass", "1000000"), "million tonne": ("MT", "mass", "1000000"),
    "million mt": ("MT", "mass", "1000000"), "lakh tonne": ("MT", "mass", "100000"),
    "mnt": ("MT", "mass", "1000000"), "mn t": ("MT", "mass", "1000000"),
    "million t": ("MT", "mass", "1000000"), "lakh t": ("MT", "mass", "100000"),
    "thousand t": ("MT", "mass", "1000"),
    "billion tonne": ("MT", "mass", "1000000000"),
    "w": ("MW", "power", "0.000001"), "kw": ("MW", "power", "0.001"), "mw": ("MW", "power", "1"),
    "gw": ("MW", "power", "1000"),
    "wh": ("MWh", "energy", "0.000001"), "kwh": ("MWh", "energy", "0.001"),
    "mwh": ("MWh", "energy", "1"), "gwh": ("MWh", "energy", "1000"),
    "mm": ("m", "length", "0.001"), "cm": ("m", "length", "0.01"), "m": ("m", "length", "1"),
    "km": ("m", "length", "1000"), "ft": ("m", "length", "0.3048"), "mile": ("m", "length", "1609.344"),
    "ml": ("litres", "volume", "0.001"), "l": ("litres", "volume", "1"),
    "kl": ("litres", "volume", "1000"), "m3": ("litres", "volume", "1000"),
    "sq m": ("sq m", "area", "1"), "sqm": ("sq m", "area", "1"), "m2": ("sq m", "area", "1"),
    "sq ft": ("sq m", "area", "0.09290304"), "sqft": ("sq m", "area", "0.09290304"),
    "ft2": ("sq m", "area", "0.09290304"),
    "acre": ("sq m", "area", "4046.8564224"), "ha": ("sq m", "area", "10000"),
    "sq km": ("sq m", "area", "1000000"), "sqkm": ("sq m", "area", "1000000"), "km2": ("sq m", "area", "1000000"),
    # Annualised mass (Indian filings): MTPA = metric tonnes per annum; KTPA = 1,000 MTPA; MMTPA = 1,000,000 MTPA
    "mtpa": ("MTPA", "mass_annual", "1"), "metric tonne pa": ("MTPA", "mass_annual", "1"),
    "ktpa": ("MTPA", "mass_annual", "1000"), "thousand mtpa": ("MTPA", "mass_annual", "1000"),
    "mmtpa": ("MTPA", "mass_annual", "1000000"), "million mtpa": ("MTPA", "mass_annual", "1000000"),
    # Daily mass rate, canonical TPD
    "tpd": ("TPD", "mass_daily", "1"), "mtpd": ("TPD", "mass_daily", "1"),
    "tonne day": ("TPD", "mass_daily", "1"), "ktpd": ("TPD", "mass_daily", "1000"),
    # Area in million/lakh square feet, canonical sq m (1 sq ft = 0.09290304 sq m)
    "msf": ("sq m", "area", "92903.04"),
    "million sqft": ("sq m", "area", "92903.04"), "million sq ft": ("sq m", "area", "92903.04"),
    "mn sqft": ("sq m", "area", "92903.04"), "mn sq ft": ("sq m", "area", "92903.04"),
    "lakh sqft": ("sq m", "area", "9290.304"), "lakh sq ft": ("sq m", "area", "9290.304"),
    # Piece counts are their own dimension, strictly separate from generic count/employees
    "pieces": ("pieces", "pieces_count", "1"),
    "thousand pieces": ("pieces", "pieces_count", "1000"),
    "lakh pieces": ("pieces", "pieces_count", "100000"),
    "million pieces": ("pieces", "pieces_count", "1000000"),
    "mn pieces": ("pieces", "pieces_count", "1000000"),
}


_APPROXIMATE_RE = re.compile(r"(?i)(?:~|≈|\bapprox\.?|\baround\b|\babout\b|\broughly\b|\bc\.\s|\bcirca\b)")


def is_approximate_amount(raw) -> bool:
    """True when a printed amount carries an approximate marker (~, ≈, approx., around, about, roughly, c., circa).

    Approximate readings keep their numeric value for arithmetic but are recorded (never silently
    stripped): callers flag them `approximate_input` and keep results cautious.
    """
    return bool(_APPROXIMATE_RE.search(str(raw or "")))


def parse_decimal(raw) -> Decimal | None:
    """Parse a printed amount as an exact Decimal.  Handles commas, Indian grouping, currency marks, % suffix."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        try:
            return Decimal(str(raw))
        except InvalidOperation:
            return None
    s = str(raw).strip()
    if not s:
        return None
    s = re.sub(r"[*#†‡^§¶¹²³⁴⁵⁶⁷⁸⁹⁰°]", "", s)
    s = s.replace("\u00a0", " ").replace(",", "")
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1].strip()
    s = re.sub(r"^(?:rs\.?|inr|usd|us\$|eur|gbp|₹|\$|€|£|`)\s*", "", s, flags=re.I)
    s = re.sub(r"\s*(?:%|percent|bps)$", "", s, flags=re.I)
    s = re.sub(r"\s*(?:crs?|crores?|lakhs?|lacs?|mn|millions?|bn|billions?|thousand|nos?\.?)$", "", s, flags=re.I)
    s = s.strip().replace(" ", "")
    s = s.lstrip("~")
    if not _NUMBER.match(s):
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return -d if neg else d


def normalize_currency(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    up = s.upper()
    if "₹" in s or "`" in s or re.search(r"\b(?:INR|RS|RE|RUPEE|RUPEES)\b", up):
        return "INR"
    if "$" in s or re.search(r"\b(?:USD|US\$|DOLLAR|DOLLARS)\b", up):
        return "USD"
    if "€" in s or re.search(r"\b(?:EUR|EURO|EUROS)\b", up):
        return "EUR"
    if "£" in s or re.search(r"\b(?:GBP|POUND|POUNDS)\b", up):
        return "GBP"
    for token in re.findall(r"[A-Z]{3}", up):
        if token in _ISO_CODES:
            return token
    cleaned = up.strip(" .")
    if cleaned in _ISO_CODES:
        return cleaned
    if re.fullmatch(r"[A-Z]{3}", cleaned):
        return cleaned
    # Composite strings such as "INR (₹)" already returned above; unknown text is not a currency.
    return None


def canonical_money_unit(currency: str) -> str:
    return "INR Cr" if currency == "INR" else f"{currency} mn"


def money_unit_size(currency: str) -> Decimal:
    return MONEY_SIZE_INR if currency == "INR" else MONEY_SIZE_OTHER


def parse_fx_rates(fx_rates) -> dict[tuple[str, str], Decimal]:
    """Parse explicit FX rates: {'USD/INR': 83} means 1 USD = 83 INR."""
    out: dict[tuple[str, str], Decimal] = {}
    if not fx_rates:
        return out
    if isinstance(fx_rates, dict):
        items = fx_rates.items()
    else:
        items = fx_rates
    for key, value in items:
        if isinstance(value, dict):
            frm = normalize_currency(value.get("from"))
            to = normalize_currency(value.get("to"))
            rate = parse_decimal(value.get("rate"))
        else:
            if isinstance(key, (tuple, list)) and len(key) == 2:
                frm, to = normalize_currency(key[0]), normalize_currency(key[1])
            else:
                parts = [p for p in re.split(r"\s*(?:/|:|->|_)\s*", str(key).strip()) if p]
                if len(parts) != 2:
                    raise ValueError(f"FX key not understood: {key!r}")
                frm, to = normalize_currency(parts[0]), normalize_currency(parts[1])
            rate = parse_decimal(value)
        if not frm or not to or frm == to or rate is None or rate <= 0:
            raise ValueError(f"invalid FX rate {key!r}: {value!r}")
        out[(frm, to)] = rate
    return out


def lookup_fx(fx_rates, frm: str, to: str) -> Decimal | None:
    if not fx_rates:
        return None
    rates = fx_rates if all(isinstance(k, tuple) for k in fx_rates) else parse_fx_rates(fx_rates)
    if (frm, to) in rates:
        return rates[(frm, to)]
    if (to, frm) in rates:
        with localcontext() as ctx:
            ctx.prec = PREC
            return Decimal(1) / rates[(to, frm)]
    return None


def convert_money(value: Decimal, from_currency: str, to_currency: str, fx_rates=None) -> Decimal | None:
    """Convert a canonical money amount (INR Cr or <CUR> mn) across currencies with an explicit FX rate."""
    frm, to = normalize_currency(from_currency), normalize_currency(to_currency)
    if not frm or not to:
        return None
    if frm == to:
        return value
    parsed = parse_fx_rates(fx_rates) if fx_rates else {}
    with localcontext() as ctx:
        ctx.prec = PREC
        s_from, s_to = money_unit_size(frm), money_unit_size(to)
        if (frm, to) in parsed:
            return value * s_from * parsed[(frm, to)] / s_to
        if (to, frm) in parsed:
            return value * s_from / (parsed[(to, frm)] * s_to)
    return None


def _rate_physical(tokens: list[str]):
    """Map tokenised mass-rate expressions to (canonical, dimension, factor-to-canonical)."""
    if len(tokens) != 3 or tokens[1] != "/":
        return None
    num, den = tokens[0], tokens[2]
    mass_num = {"tonne": "1", "mt": "1", "kt": "1000", "mmt": "1000000"}
    if num not in mass_num:
        return None
    if den == "day":
        return (("TPD", "mass_daily", mass_num[num]))
    if den in ("annum", "year"):
        return (("MTPA", "mass_annual", mass_num[num]))
    return None


_RANGE_RE = re.compile(
    r"^\s*([+-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)\s*(%)?\s*(?:-|–|—|\bto\b)\s*"
    r"([+-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)\s*(%|[A-Za-z]+)?\s*[*#†‡^§¶¹²³⁴⁵⁶⁷⁸⁹⁰°]*\s*$"
)
_BOUND_RE = re.compile(r"^\s*(<=|>=|<|>|≤|≥)\s*(-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+(?:\.\d+)?)\s*%?\s*[*#†‡^§¶¹²³⁴⁵⁶⁷⁸⁹⁰°]*\s*$")


def parse_range_bound(raw) -> dict | None:
    """Parse a printed range ("5 to 6", "2.5-3.5", "125-135") or bound ("< 4%", ">= 15%") amount.

    Returns {"kind": "range", "low": Decimal, "high": Decimal} or
    {"kind": "bound", "op": "<"|"<="|">"|">=", "value": Decimal}, else None for a plain amount.
    """
    if raw is None or isinstance(raw, (int, float, Decimal)):
        return None
    s = str(raw).strip()
    if not s:
        return None
    m = _BOUND_RE.match(s)
    if m:
        op = {"≤": "<=", "≥": ">="}.get(m.group(1), m.group(1))
        val = parse_decimal(m.group(2))
        return {"kind": "bound", "op": op, "value": val} if val is not None else None
    m = _RANGE_RE.match(s)
    if m and not (m.group(2) and m.group(4) not in (None, "%")):  # "10%-15" is a percent range, "10%-15 bps" is not
        # A fiscal-year span ("2025-26", "2025-2026") is a period label, never a numeric range.
        if re.fullmatch(r"(?:19|20)\d{2}", m.group(1).replace(",", "")) and re.fullmatch(
            r"(?:19|20)?\d{2}", m.group(3).replace(",", "")
        ):
            return None
        lo, hi = parse_decimal(m.group(1)), parse_decimal(m.group(3))
        if lo is None or hi is None:
            return None
        # Endpoints stay in printed order: an inverted range is invalid (callers refuse it),
        # never silently swapped and never collapsed to a midpoint.
        return {"kind": "range", "low": lo, "high": hi, "inverted": hi < lo,
                "unit_suffix": (m.group(4) if m.group(4) and m.group(4) != "%" else None)}
    return None


_AMOUNT_UNIT_RE = re.compile(
    r"^\s*[*#†‡^§¶¹²³⁴⁵⁶⁷⁸⁹⁰°]*\s*([~><≤≥]*)\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([A-Za-z%]+)?\s*"
    r"[*#†‡^§¶¹²³⁴⁵⁶⁷⁸⁹⁰°]*\s*$"
)

_SCALE_WORDS = {
    "cr": Decimal("10000000"), "crore": Decimal("10000000"), "crores": Decimal("10000000"),
    "lakh": Decimal("100000"), "lakhs": Decimal("100000"), "lac": Decimal("100000"), "lacs": Decimal("100000"),
    "mn": Decimal("1000000"), "mns": Decimal("1000000"), "million": Decimal("1000000"),
    "millions": Decimal("1000000"), "mln": Decimal("1000000"), "mil": Decimal("1000000"),
    "bn": Decimal("1000000000"), "billion": Decimal("1000000000"), "billions": Decimal("1000000000"),
    "bln": Decimal("1000000000"), "bil": Decimal("1000000000"),
    "k": Decimal("1000"), "thousand": Decimal("1000"), "thousands": Decimal("1000"),
}


def split_amount_unit(raw) -> dict | None:
    """Split an amount string into its Decimal value and any attached unit suffix.

    Handles plain numbers, an optional leading ~/>/< bound mark, and compact forms with
    no space before the unit ("22MnT", "21.96MnT", "5.5MTPA", "22M") or a single spaced
    suffix ("22 Mn"). Returns None when the text is not number[+suffix] at all, so
    malformed numbers ("22..5MnT") stay unparseable to callers.
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float, Decimal)):
        dec = parse_decimal(raw)
        return {"value": dec, "suffix": None, "prefix": ""} if dec is not None else None
    s = str(raw).replace("\u00a0", " ").strip()
    if not s:
        return None
    m = _AMOUNT_UNIT_RE.match(s)
    if not m:
        return None
    dec = parse_decimal(m.group(2))
    if dec is None:
        return None
    return {"value": dec, "suffix": m.group(3), "prefix": m.group(1) or ""}


def embedded_unit_info(suffix: str, currency_hint: str | None = None) -> dict:
    """Normalise a compact attached unit suffix ("MnT", "MT", "M", "Mn", "INR", "%").

    Case is significant for single letters: "M" is the million scale, "m" is metres,
    and a bare "T"/"t" is ambiguous (UnitError) -- never mass. "MT" is one metric tonne
    while "MnT" is a million metric tonnes. A bare scale suffix ("M"/"Mn") is the
    million scale (money when a currency is known, otherwise a plain count), never mass.
    """
    suf = str(suffix or "").strip()
    if not suf:
        raise UnitError("unit_missing", "no embedded unit suffix")
    if suf == "%":
        return {"unit": "%", "dimension": "percent_ratio", "factor": Decimal(1),
                "currency": None, "unit_family": "percent"}
    if suf in ("T", "t"):
        raise UnitError("unit_ambiguous", f"bare {suf!r} is ambiguous (tonne/thousand)")
    if suf == "M":
        scale = Decimal("1000000")
    elif suf == "m":
        phys = _PHYSICAL["m"]
        return {"unit": phys[0], "dimension": phys[1], "factor": Decimal(phys[2]),
                "currency": None, "unit_family": f"physical_{phys[1]}"}
    else:
        low = suf.lower()
        if low == "tpa":
            return {"unit": "MTPA", "dimension": "mass_annual", "factor": Decimal(1),
                    "currency": None, "unit_family": "physical_mass_annual"}
        if low in _PHYSICAL:
            phys = _PHYSICAL[low]
            return {"unit": phys[0], "dimension": phys[1], "factor": Decimal(phys[2]),
                    "currency": None, "unit_family": f"physical_{phys[1]}"}
        cur = normalize_currency(suf) if suf.upper() in _CURRENCIES else None
        if cur:
            with localcontext() as ctx:
                ctx.prec = PREC
                factor = Decimal(1) / money_unit_size(cur)
            return {"unit": canonical_money_unit(cur), "dimension": "money", "factor": factor,
                    "currency": cur, "unit_family": "money"}
        if low in ("rs", "rupee", "rupees"):
            with localcontext() as ctx:
                ctx.prec = PREC
                factor = Decimal(1) / MONEY_SIZE_INR
            return {"unit": canonical_money_unit("INR"), "dimension": "money", "factor": factor,
                    "currency": "INR", "unit_family": "money"}
        if low not in _SCALE_WORDS:
            raise UnitError("unit_unrecognized", f"unrecognized embedded unit {suffix!r}")
        scale = _SCALE_WORDS[low]
    cur = normalize_currency(currency_hint) if currency_hint else None
    if cur:
        with localcontext() as ctx:
            ctx.prec = PREC
            factor = scale / money_unit_size(cur)
        return {"unit": canonical_money_unit(cur), "dimension": "money", "factor": factor,
                "currency": cur, "unit_family": "money"}
    return {"unit": "count", "dimension": "count", "factor": scale,
            "currency": None, "unit_family": "count"}


def normalize_embedded(amount_dec: Decimal, suffix: str, currency_hint: str | None = None) -> dict:
    """Scale `amount_dec` by a compact embedded unit suffix; same shape as `normalize_value`."""
    info = embedded_unit_info(suffix, currency_hint)
    with localcontext() as ctx:
        ctx.prec = PREC
        value = amount_dec * info["factor"]
    return {"value": value, "unit": info["unit"], "factor": info["factor"],
            "currency": info.get("currency"), "unit_family": info["unit_family"],
            "dimension": info["dimension"]}


def range_bound_value(info: dict | None) -> Decimal | None:
    """The single Decimal a range/bound contributes to arithmetic (midpoint, or the bound itself)."""
    if not info:
        return None
    if info["kind"] == "range":
        with localcontext() as ctx:
            ctx.prec = PREC
            return (info["low"] + info["high"]) / 2
    return info["value"]


def bound_met(info: dict, actual: Decimal) -> bool:
    """True when `actual` satisfies a parsed bound (strict for </>, inclusive for <=/>=)."""
    op, bound = info["op"], info["value"]
    return {"<": actual < bound, "<=": actual <= bound, ">": actual > bound, ">=": actual >= bound}[op]


def _prep_tokens(unit_text) -> list[str]:
    s = str(unit_text or "").strip().lower()
    s = (s.replace("₹", " inr ").replace("`", " inr ").replace("$", " usd ")
          .replace("€", " eur ").replace("£", " gbp ").replace("–", "-").replace("—", "-").replace("’", "'"))
    s = re.sub(r"\bper\s*cent\b", "percent", s)
    s = re.sub(r"\bpercent\b", " % ", s)
    s = re.sub(r"\bpct\b", " % ", s)
    s = re.sub(r"\bper\b", " / ", s)
    s = re.sub(r"\brs\.?(?![a-z])", " inr ", s)
    s = re.sub(r"\brupees?\b", " inr ", s)
    s = re.sub(r"\bdollars?\b", " usd ", s)
    s = re.sub(r"\beuros?\b", " eur ", s)
    s = re.sub(r"\bpounds?\b", " gbp ", s)
    s = s.replace("'000", " thousand ")
    s = re.sub(r"[^a-z0-9%/]+", " ", s)
    raw = re.findall(r"%|/|[a-z0-9]+", s)
    tokens = [_ALIAS.get(t, t) if t not in ("%", "/") else t for t in raw]
    return [t for t in tokens if t]


def _money_info(tokens: list[str], currency: str | None, raw: str, per_unit: bool = False) -> dict:
    if currency is None:
        raise UnitError("currency_missing", f"no currency for money unit {raw!r}")
    scale = Decimal(1)
    for t in tokens:
        if t in _MONEY_SCALE:
            scale *= _MONEY_SCALE[t]
        else:
            raise UnitError("unit_unrecognized", f"unrecognized money unit {raw!r}")
    size = money_unit_size(currency)
    with localcontext() as ctx:
        ctx.prec = PREC
        factor = scale / size
    unit = canonical_money_unit(currency)
    if per_unit:
        unit = f"{unit} per unit"
    return {"unit": unit, "dimension": "money_per_unit" if per_unit else "money",
            "factor": factor, "currency": currency,
            "family": "money_per_unit" if per_unit else "money", "raw": raw}


def _parse_tokens(tokens: list[str], *, family: str | None, currency: str | None, explicit_currency: bool,
                  raw: str) -> dict:
    family = family or None

    # Blank unit (after currency/filler removal).
    if not tokens:
        if explicit_currency or family in ("money", "money_per_unit"):
            return _money_info([], currency, raw, per_unit=(family == "money_per_unit"))
        if family == "percent":
            return {"unit": "%", "dimension": "percent_ratio", "factor": Decimal(1), "currency": None,
                    "family": "percent", "raw": raw}
        if family == "bps":
            return {"unit": "bps", "dimension": "percent_ratio", "factor": Decimal(1), "currency": None,
                    "family": "bps", "raw": raw}
        if family == "ratio":
            return {"unit": "x", "dimension": "ratio", "factor": Decimal(1), "currency": None,
                    "family": "ratio", "raw": raw}
        if family == "count":
            return {"unit": "count", "dimension": "count", "factor": Decimal(1), "currency": None,
                    "family": "count", "raw": raw}
        if family == "time":
            return {"unit": "years", "dimension": "time", "factor": Decimal(1), "currency": None,
                    "family": "time", "raw": raw}
        raise UnitError("unit_missing", f"no unit for {raw!r}")

    # Mass rates written with a slash ("tonnes/day", "MT per annum") are physical rates, not money per unit.
    if "/" in tokens:
        rate = _rate_physical(tokens)
        if rate is not None:
            canonical, dimension, factor_s = rate
            if family is None:
                fam_out = f"physical_{dimension}"
            elif family == "capacity" or family == dimension:
                fam_out = family
            else:
                raise UnitError("unit_family_mismatch", f"unit {raw!r} ({dimension}) does not fit family {family!r}")
            return {"unit": canonical, "dimension": dimension, "factor": Decimal(factor_s), "currency": None,
                    "family": fam_out, "raw": raw}

    # Per-unit expressions: money / physical-or-count.
    if "/" in tokens:
        if tokens.count("/") != 1:
            raise UnitError("unit_unrecognized", f"unit {raw!r} has more than one '/'")
        i = tokens.index("/")
        num_t, den_t = tokens[:i], tokens[i + 1:]
        if (not num_t and not (explicit_currency or currency)) or not den_t:
            raise UnitError("unit_unrecognized", f"incomplete per-unit expression {raw!r}")
        if family not in (None, "money", "money_per_unit"):
            raise UnitError("unit_family_mismatch", f"per-unit unit {raw!r} does not fit family {family!r}")
        num = _parse_tokens(num_t, family="money", currency=currency, explicit_currency=explicit_currency, raw=raw)
        if num["dimension"] != "money":
            raise UnitError("unit_unrecognized", f"numerator of {raw!r} is not money")
        try:
            den = _parse_tokens(den_t, family=None, currency=None, explicit_currency=False, raw=raw)
        except UnitError:
            if len(den_t) == 1 and re.fullmatch(r"[a-z]+", den_t[0]) and den_t[0].upper() not in _ALL_ISO_4217:
                tok = den_t[0]
                if tok.endswith("ies") and len(tok) > 4:
                    den_stem = tok[:-3] + "y"
                elif tok.endswith(("ches", "shes", "xes", "zes", "sses")) and len(tok) > 4:
                    den_stem = tok[:-2]
                elif tok.endswith("s") and not tok.endswith("ss") and len(tok) > 3:
                    den_stem = tok[:-1]
                else:
                    den_stem = tok
                den = {"unit": den_stem, "dimension": f"custom:{den_stem}", "factor": Decimal(1), "currency": None,
                       "family": "count", "raw": raw}
            else:
                raise
        if den["dimension"] in ("money", "money_per_unit", "percent_ratio"):
            raise UnitError("unit_family_mismatch", f"denominator of {raw!r} is not a physical/count unit")
        with localcontext() as ctx:
            ctx.prec = PREC
            factor = num["factor"] / den["factor"]
        return {"unit": f"{num['unit']} per {den['unit']}", "dimension": "money_per_unit", "factor": factor,
                "currency": num["currency"], "family": "money_per_unit", "raw": raw}

    # Money-scale letters "M"/"L" must be read as million/lakh in money context, before _PHYSICAL sees "m"/"l"
    # as metres/litres.  Only remap when the family/currency says this is a money unit.
    money_ctx = family in ("money", "money_per_unit") or explicit_currency or (
        family is None and currency is not None)
    if money_ctx:
        tokens = ["million" if t == "m" else "lakh" if t == "l" else t for t in tokens]

    # Percent / basis points / ratio units.
    has_pct = "%" in tokens
    has_bps = ("bps" in tokens or "bp" in tokens or ("basis" in tokens and "point" in tokens))
    ratio_tokens = {"x", "times", "fold"}
    has_ratio = any(t in ratio_tokens for t in tokens)
    if has_pct or has_bps or has_ratio:
        consumed = set(tokens)
        consumed.discard("%")
        for t in ("bps", "bp", "basis", "point", "x", "times", "fold"):
            consumed.discard(t)
        if consumed:
            raise UnitError("unit_unrecognized", f"mixed unit {raw!r}")
        target = family
        if target is None:
            if has_pct:
                return {"unit": "%", "dimension": "percent_ratio", "factor": Decimal(1), "currency": None,
                        "family": "percent", "raw": raw}
            if has_bps:
                return {"unit": "bps", "dimension": "percent_ratio", "factor": Decimal(1), "currency": None,
                        "family": "bps", "raw": raw}
            return {"unit": "x", "dimension": "ratio", "factor": Decimal(1), "currency": None,
                    "family": "ratio", "raw": raw}
        if target == "percent":
            factor = Decimal(1) if has_pct else Decimal("0.01") if has_bps else Decimal(100)
            return {"unit": "%", "dimension": "percent_ratio", "factor": factor, "currency": None,
                    "family": "percent", "raw": raw}
        if target == "bps":
            factor = Decimal(100) if has_pct else Decimal(1) if has_bps else Decimal(10000)
            return {"unit": "bps", "dimension": "percent_ratio", "factor": factor, "currency": None,
                    "family": "bps", "raw": raw}
        if target == "ratio":
            factor = Decimal("0.01") if has_pct else Decimal("0.0001") if has_bps else Decimal(1)
            return {"unit": "x", "dimension": "ratio", "factor": factor, "currency": None,
                    "family": "ratio", "raw": raw}
        raise UnitError("unit_family_mismatch", f"unit {raw!r} is not a {target!r} unit")

    # Physical SI units.
    joined = " ".join(tokens)
    phys = _PHYSICAL.get(joined)
    if phys is not None:
        canonical, dimension, factor_s = phys
        if family is None:
            fam_out = f"physical_{dimension}"
        elif family == "capacity" and dimension in (
            "mass", "mass_annual", "mass_daily", "pieces_count", "power", "energy", "area", "length"
        ):
            fam_out = "capacity"
        elif family in ("area", "length", "energy", "volume") and dimension == family:
            fam_out = family
        elif family == f"physical_{dimension}":
            fam_out = family
        else:
            raise UnitError("unit_family_mismatch", f"unit {raw!r} ({dimension}) does not fit family {family!r}")
        return {"unit": canonical, "dimension": dimension, "factor": Decimal(factor_s), "currency": None,
                "family": fam_out, "raw": raw}

    # Ratio family with no ratio token and non-empty tokens.
    if family == "ratio":
        raise UnitError("unit_unrecognized", f"not a ratio unit {raw!r}")

    # Time.
    if family == "time" or (family is None and all(t in ("year", "month") for t in tokens) and tokens):
        if tokens == ["year"]:
            return {"unit": "years", "dimension": "time", "factor": Decimal(1), "currency": None,
                    "family": "time", "raw": raw}
        if tokens == ["month"]:
            with localcontext() as ctx:
                ctx.prec = PREC
                factor = Decimal(1) / Decimal(12)
            return {"unit": "years", "dimension": "time", "factor": factor, "currency": None,
                    "family": "time", "raw": raw}
        raise UnitError("unit_unrecognized", f"unrecognized time unit {raw!r}")

    # Count.
    if family == "count" or (family is None and all(t == "no" for t in tokens)):
        if explicit_currency:
            raise UnitError("unit_family_mismatch", f"count unit {raw!r} has a currency")
        scale = Decimal(1)
        for t in tokens:
            if t in _MONEY_SCALE:
                scale *= _MONEY_SCALE[t]
        return {"unit": "count", "dimension": "count", "factor": scale, "currency": None,
                "family": "count", "raw": raw}

    # Money (explicit currency token, currency hint with a scale word, or money family).
    looks_money = family in ("money", "money_per_unit") or explicit_currency
    if not looks_money and currency is not None and any(t in _MONEY_SCALE for t in tokens):
        looks_money = True
    if looks_money:
        if family not in (None, "money", "money_per_unit"):
            raise UnitError("unit_family_mismatch", f"money unit {raw!r} does not fit family {family!r}")
        return _money_info(tokens, currency, raw, per_unit=(family == "money_per_unit"))

    raise UnitError("unit_unrecognized", f"unrecognized unit {raw!r}")


def parse_unit(unit_text, *, family: str | None = None, currency_hint: str | None = None,
               strict_currency_hint: bool = False) -> dict:
    """Parse a printed unit into canonical unit, dimension, scale factor, currency and inferred family."""
    raw = str(unit_text or "").strip()
    tokens = _prep_tokens(raw)
    family = family or None
    currency_tokens = [t for t in tokens if t in _CURRENCIES]
    distinct = sorted(set(currency_tokens))
    if len(distinct) > 1:
        raise UnitError("currency_conflict", f"unit {raw!r} names more than one currency")
    explicit_cur = _CURRENCIES[distinct[0]].upper() if distinct else None
    hint = normalize_currency(currency_hint) if currency_hint else None
    if explicit_cur and hint and explicit_cur != hint and strict_currency_hint:
        raise UnitError("currency_conflict", f"unit currency {explicit_cur} conflicts with row currency {hint}")
    currency = explicit_cur or hint
    tokens = [t for t in tokens if t not in _CURRENCIES]
    return _parse_tokens(tokens, family=family, currency=currency, explicit_currency=explicit_cur is not None, raw=raw)


def normalize_value(amount_dec: Decimal | None, unit_text="", family: str | None = None, *,
                    amount_raw="", currency_hint: str | None = None, strict_currency_hint: bool = False) -> dict:
    """Scale a Decimal amount to its canonical unit for `family` / unit text. Raises UnitError."""
    if amount_dec is None:
        raise UnitError("amount_unparseable")
    eff = str(unit_text or "").strip()
    fam = family or None
    if not eff:
        if fam is None and "%" in str(amount_raw or ""):
            fam = "percent"
        if fam == "percent":
            info = {"unit": "%", "dimension": "percent_ratio", "factor": Decimal(1), "family": "percent",
                    "currency": None}
        elif fam == "bps":
            info = {"unit": "bps", "dimension": "percent_ratio", "factor": Decimal(1), "family": "bps",
                    "currency": None}
        elif fam == "ratio":
            info = {"unit": "x", "dimension": "ratio", "factor": Decimal(1), "family": "ratio", "currency": None}
        elif fam == "count":
            info = {"unit": "count", "dimension": "count", "factor": Decimal(1), "family": "count",
                    "currency": None}
        elif fam == "time":
            info = {"unit": "years", "dimension": "time", "factor": Decimal(1), "family": "time",
                    "currency": None}
        else:
            raise UnitError("unit_missing", "no unit text")
    else:
        info = parse_unit(eff, family=fam, currency_hint=currency_hint, strict_currency_hint=strict_currency_hint)
    with localcontext() as ctx:
        ctx.prec = PREC
        value = amount_dec * info["factor"]
    return {"value": value, "unit": info["unit"], "factor": info["factor"], "currency": info.get("currency"),
            "unit_family": info["family"], "dimension": info["dimension"]}


def infer_family(unit_text, currency_hint: str | None = None, *, family_hint: str | None = None) -> str | None:
    """Infer a unit family for an unmapped printed name from its explicit unit, or None."""
    try:
        info = parse_unit(unit_text, family=family_hint, currency_hint=currency_hint)
    except UnitError:
        return None
    return info["family"]
