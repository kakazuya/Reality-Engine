"""Indian fiscal-year period helpers for the second-order deck calculation layer.

This module only handles query-side period specs and arithmetic on period labels supplied by `deck-labels`
(`quarter`, `half`, `nine_months`, `year`, `span`, `point`, `year_label`).  Row text is never parsed here.
"""

from __future__ import annotations

import calendar
import re
from datetime import date

# Types `deck-labels` emits.  `year_label` (a bare calendar year) and `span` (a range of years) are kept in the
# database for provenance but never aligned as a normal period.
LABEL_TYPES = ("quarter", "half", "nine_months", "year", "span", "point", "year_label")
FLOW_TYPES = ("quarter", "half", "nine_months", "year")
ALIGNABLE_TYPES = FLOW_TYPES + ("point",)
UNALIGNABLE_TYPES = ("span", "year_label")

PART_TYPES = {"q1": "quarter", "q2": "quarter", "q3": "quarter", "q4": "quarter",
              "h1": "half", "h2": "half", "9m": "nine_months"}


def normalize_period_type(value) -> str | None:
    if value is None:
        return None
    s = re.sub(r"[\s\-]+", "_", str(value).strip().lower())
    return {
        "nine_months": "nine_months", "nine_month": "nine_months", "9m": "nine_months", "9_m": "nine_months",
        "half_year": "half", "halfyear": "half", "h": "half",
        "year_label": "year_label", "yearlabel": "year_label",
        "years": "year", "quarters": "quarter",
    }.get(s, s)


def is_alignable_type(ptype) -> bool:
    return normalize_period_type(ptype) in ALIGNABLE_TYPES


def parse_iso_date(value) -> date | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            return date.fromisoformat(s)
        except ValueError:
            return None
    if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", s):
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    return None


def _last_day(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def _iso(y: int, m: int, d: int) -> str:
    return date(y, m, d).isoformat()


def indian_fy_span(part: str, fy_year: int) -> tuple[str, str]:
    """Start/end dates of Q1-Q4/H1-H2/9M/FY for an Indian fiscal year ending 31 March `fy_year`."""
    part = part.lower().replace(" ", "")
    if part == "fy":
        return _iso(fy_year - 1, 4, 1), _iso(fy_year, 3, 31)
    if part == "q1":
        return _iso(fy_year - 1, 4, 1), _iso(fy_year - 1, 6, 30)
    if part == "q2":
        return _iso(fy_year - 1, 7, 1), _iso(fy_year - 1, 9, 30)
    if part == "q3":
        return _iso(fy_year - 1, 10, 1), _iso(fy_year - 1, 12, 31)
    if part == "q4":
        return _iso(fy_year, 1, 1), _iso(fy_year, 3, 31)
    if part == "h1":
        return _iso(fy_year - 1, 4, 1), _iso(fy_year - 1, 9, 30)
    if part == "h2":
        return _iso(fy_year - 1, 10, 1), _iso(fy_year, 3, 31)
    if part == "9m":
        return _iso(fy_year - 1, 4, 1), _iso(fy_year - 1, 12, 31)
    raise ValueError(f"unknown period part {part!r}")


def period_label(ptype, start=None, end=None, *, calendar_end_month: int = 3, raw_hint: str | None = None) -> str:
    """Canonical compact label for a structured period, preserving CY vs Indian FY issuer calendar."""
    ptype = normalize_period_type(ptype)
    if ptype == "point":
        return f"as of {end}" if end else "point"
    d = parse_iso_date(end)
    if d is None:
        return f"{ptype or 'period'}" + (f" ending {end}" if end else "")
    last = d.day == _last_day(d.year, d.month)
    use_cy = (calendar_end_month == 12) or bool(raw_hint and re.search(r"(?i)\b(?:Q[1-4]|H[12]|9M)?\s*CY\s*\d{2,4}\b", str(raw_hint)))
    if use_cy:
        if ptype == "quarter" and last and d.month in (3, 6, 9, 12):
            q = {3: 1, 6: 2, 9: 3, 12: 4}[d.month]
            return f"Q{q}CY{d.year % 100:02d}"
        if ptype == "half" and last and d.month in (6, 12):
            h = 1 if d.month == 6 else 2
            return f"H{h}CY{d.year % 100:02d}"
        if ptype == "nine_months" and last and d.month == 9:
            return f"9MCY{d.year % 100:02d}"
        if ptype == "year" and last and d.month == 12:
            return f"CY{d.year}"
        return f"{ptype or 'period'} ending {d.isoformat()}"
    if ptype == "quarter" and last and d.month in (6, 9, 12, 3):
        q = {6: 1, 9: 2, 12: 3, 3: 4}[d.month]
        fy = d.year + 1 if d.month > 3 else d.year
        return f"Q{q}FY{fy % 100:02d}"
    if ptype == "half" and last and d.month in (9, 3):
        h = 1 if d.month == 9 else 2
        fy = d.year + 1 if d.month == 9 else d.year
        return f"H{h}FY{fy % 100:02d}"
    if ptype == "nine_months" and last and d.month == 12:
        return f"9MFY{(d.year + 1) % 100:02d}"
    if ptype == "year" and last and d.month == 3:
        return f"FY{d.year % 100:02d}"
    if ptype == "year" and last and d.month == 12 and d.day == 31:
        return f"CY{d.year}"
    return f"{ptype or 'period'} ending {d.isoformat()}"


def period_matches(row: dict, spec: dict) -> bool:
    """Does a labeled_fact row match a parsed target period spec? Unalignable types never match."""
    ptype = normalize_period_type(row.get("period_type"))
    if ptype not in ALIGNABLE_TYPES:
        return False
    end = parse_iso_date(row.get("period_end"))
    if end is None:
        return False
    if spec.get("type") is not None and normalize_period_type(spec["type"]) != ptype:
        return False
    want_end = parse_iso_date(spec.get("end"))
    if want_end is None:
        return False
    return end == want_end


def months_between(start: date | str, end: date | str) -> int:
    a = parse_iso_date(start) if not isinstance(start, date) else start
    b = parse_iso_date(end) if not isinstance(end, date) else end
    if a is None or b is None:
        raise ValueError("invalid date for months_between")
    return (b.year - a.year) * 12 + (b.month - a.month)


def _expand_year(token: str, following: str | None = None) -> int:
    y = int(token)
    if y < 100:
        y += 2000
    if following is not None:
        y2 = int(following)
        if y2 < 100:
            y2 += 2000
        if y2 != y + 1:
            raise ValueError("fiscal-year range is not consecutive")
        return y2
    return y


_PART_FY = re.compile(r"^(q[1-4]|h[12]|9\s?m)[\s,'-]*(?:fy)?[\s'\-]*(\d{4})\b$")
_PART_FY2 = re.compile(r"^(q[1-4]|h[12]|9\s?m)[\s,'-]*(?:fy)?[\s'\-]*(\d{2})\b$")
_FY = re.compile(r"^fy[\s'\-]*(\d{4})(?:\s*[-/]\s*(\d{2,4}))?$")
_FY2 = re.compile(r"^fy[\s'\-]*(\d{2})(?:\s*[-/]\s*(\d{2,4}))?$")
_POINT = re.compile(r"^(?:point\s*:|as\s+(?:on|at|of)\s+)(\d{4}-\d{2}-\d{2})$")
_ISO = re.compile(r"^(\d{4}-\d{2}-\d{2})$")


def parse_period_spec(spec) -> dict:
    """Parse a query-side period selector into {'type','start','end','label'}.

    Accepted: dict with type/start/end; 'Q3FY25', 'Q3 FY2025', 'H1FY25', '9MFY25', 'FY25', 'FY2024-25',
    'point:2024-12-31', 'as of 2024-12-31', or a bare ISO date 'YYYY-MM-DD' (matches any alignable type ending then).
    Raises ValueError when the selector is not understood.
    """
    if isinstance(spec, dict):
        ptype = normalize_period_type(spec.get("type"))
        if ptype is not None and ptype not in ALIGNABLE_TYPES:
            raise ValueError(f"period type {ptype!r} is not alignable")
        end_d = parse_iso_date(spec.get("end"))
        if end_d is None:
            raise ValueError("period spec dict needs an ISO end date")
        start_d = parse_iso_date(spec.get("start"))
        return {"type": ptype, "start": start_d.isoformat() if start_d else None, "end": end_d.isoformat(),
                "label": period_label(ptype, spec.get("start"), end_d.isoformat()) if ptype else f"ending {end_d.isoformat()}"}
    if spec is None:
        raise ValueError("period spec is empty")
    s = re.sub(r"\s+", " ", str(spec).strip().lower()).replace("–", "-").replace("—", "-")
    if not s:
        raise ValueError("period spec is empty")
    m = _POINT.match(s)
    if m:
        d = parse_iso_date(m.group(1))
        if d is None:
            raise ValueError(f"invalid date in period spec {spec!r}")
        return {"type": "point", "start": None, "end": d.isoformat(), "label": f"as of {d.isoformat()}"}
    m = _ISO.match(s)
    if m:
        d = parse_iso_date(m.group(1))
        if d is None:
            raise ValueError(f"invalid date in period spec {spec!r}")
        return {"type": None, "start": None, "end": d.isoformat(), "label": f"ending {d.isoformat()}"}
    m = _PART_FY.match(s) or _PART_FY2.match(s)
    if m:
        part = m.group(1).replace(" ", "")
        fy_year = int(m.group(2)) + (2000 if len(m.group(2)) == 2 else 0)
        start, end = indian_fy_span(part, fy_year)
        ptype = PART_TYPES[part]
        return {"type": ptype, "start": start, "end": end,
                "label": period_label(ptype, start, end)}
    m = _FY.match(s) or _FY2.match(s)
    if m:
        fy_year = _expand_year(m.group(1), m.group(2))
        start, end = indian_fy_span("fy", fy_year)
        return {"type": "year", "start": start, "end": end, "label": period_label("year", start, end)}
    raise ValueError(f"period spec not understood: {spec!r}")


def period_from_row(row: dict) -> dict:
    """Structured period dict from a labeled_fact row; alignable flag is false for missing/span/year_label."""
    ptype = normalize_period_type(row.get("period_type"))
    start = parse_iso_date(row.get("period_start"))
    end = parse_iso_date(row.get("period_end"))
    return {
        "type": ptype,
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "alignable": bool(ptype in ALIGNABLE_TYPES and end is not None),
        "label": period_label(ptype, start, end) if ptype and end else (ptype or ""),
    }
