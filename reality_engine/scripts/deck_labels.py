"""Add period, basis and scope to deck reader rows, beside the reader's own words and never over them (T-258).

    python -m reality_engine.scripts.deck_labels ROWS.jsonl OUT.jsonl

ROWS.jsonl: one object per figure with the reader's fields (region, metric, amount, entity, series, period, basis,
qualifiers) plus `sha` (the deck), `page`, `symbol`, `heading` (see slide_heading), `company` and `filed` (the deck's filing date, kept apart from the period). Each label says where
it came from: row, column, table heading or slide heading. What the slide does not settle stays unresolved, with the
reason. `not_a_fact` says why a row is no business fact (empty when it is one). Deterministic: no model calls.
"""

from __future__ import annotations

import argparse
import calendar
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from reality_engine.scripts.deck_reader_check import not_a_fact

_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MON = r"(?<![a-z])(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])"
_DATE = (rf"(?:\d{{1,2}}[./-]\d{{1,2}}[./-](?:\d{{4}}|\d{{2}})"
         rf"|\d{{1,2}}(?:st|nd|rd|th)?[\s-]*{_MON}[\s,'-]*(?:\d{{4}}|\d{{2}})"
         rf"|{_MON}\s*\d{{1,2}}(?:st|nd|rd|th)?\s*[,']\s*(?:\d{{4}}|\d{{2}})"
         rf"|{_MON}[\s,'./-]*(?:\d{{4}}|\d{{2}}))(?!\d)")
_YEARS = r"(\d{4}\s*-\s*\d{2,4}|\d{2}\s*-\s*\d{2}|\d{4}|\d{2})"
_PART = r"((?:[1-4]\s*q|q[1-4])|h[12]|9\s?m)"
_ENDED = r"\b(quarter|qtr|half[\s-]?year|six[\s-]months?|nine[\s-]months?|financial year|year)(?:\s+period)?[\s-]+(?:ended|ending)(?:\s+on)?"
_LENGTH = {"quarter": 3, "qtr": 3, "half": 6, "six": 6, "nine": 9, "financial": 12, "year": 12}
_TYPE = {3: "quarter", 6: "half", 9: "nine_months", 12: "year"}
_BARE_PART = "quarter or half without a year"

# Ordered: each match is blanked before the next pattern runs.
_PATTERNS = (
    # "JQ'21" style calendar quarters: June, September, December and March quarter of that calendar year.
    ("month_q", r"\b(jq|sq|dq|mq)[\s'-]*(\d{2}|20\d\d)\b"),
    ("fy_month_range", rf"\b((?:19|20)\d\d)\s*[-/]\s*(\d{{2}})\s*\(\s*{_MON}\s*(?:to|[-–—])\s*{_MON}\s*\)"),
    ("month_range_year", rf"\b{_MON}\s*(?:to|[-–—])\s*{_MON}[\s,]+((?:19|20)\d\d)\s*[-/]\s*(\d{{2}})\b"),
    # Two printed endpoints ("Jan-Mar 2025", "Apr'24 to Mar'25", "01.04.2024 to 31.03.2025").
    ("range", rf"(?<![a-z])(?:(?P<sd1>\d{{1,2}})(?:st|nd|rd|th)?[\s-]*)?(?P<sm>{_MON})(?:\s*(?P<sd2>\d{{1,2}})(?:st|nd|rd|th)?\s*,)?[\s,'.-]*(?P<sy>(?:19|20)\d\d|\d\d)?\s*(?:to|[-–—])\s*(?:(?P<ed1>\d{{1,2}})(?:st|nd|rd|th)?[\s-]*)?(?P<em>{_MON})(?:\s*(?P<ed2>\d{{1,2}})(?:st|nd|rd|th)?\s*,)?[\s,'.-]*(?P<ey>(?:19|20)\d\d|\d\d)(?![\d-])(?!\s*\()"),
    ("day_range", r"\b(?P<d1>\d{1,2})[./-](?P<m1>\d{1,2})[./-](?P<y1>\d{4}|\d\d)\s*(?:to|[-–—])\s*(?P<d2>\d{1,2})[./-](?P<m2>\d{1,2})[./-](?P<y2>\d{4}|\d\d)\b"),
    # "=>FY29", "FY27 & beyond", "post FY27": open or target periods, never a plain year.
    ("open_target", rf"(?:=>|⇒|->|→)\s*(?:fy|cy)?[\s'-]*{_YEARS}\b|\b(?:fy|cy)[\s'-]*{_YEARS}\s*(?:&|and)\s*(?:beyond|onwards?|later|more)\b|\b(?:post|after|beyond)\s+(?:fy|cy)[\s'-]*{_YEARS}\b"),
    ("ytd_fy", rf"\bytd[\s,'-]*(?:fy[\s'’-]*{_YEARS}|{_YEARS})\b"),
    ("quarters", rf"\bq([1-4])\s*(?:&|and|\+|to|-)\s*q([1-4])[\s,'-]*fy[\s'-]*{_YEARS}\b"),
    ("qi_fy", rf"\bqi[\s,'-]*(?:fy[\s'-]*)?{_YEARS}\b"),
    ("till", rf"\b(?:till|upto|up to|ytd)[\s-]*q([1-4])[\s,'-]*fy[\s'-]*{_YEARS}\b"),
    ("ended_fy", rf"{_ENDED}[\s:,-]*fy[\s'-]*{_YEARS}\b"),
    ("part_cy", rf"\b{_PART}[\s,'-]*cy[\s'’-]*{_YEARS}[eapf]?\b"),
    ("part_fy", rf"\b{_PART}[\s,'-]*(?:of\s+)?fy[\s'’-]*{_YEARS}[eapf]?\b"),
    ("short_months_fy", rf"\b(3|6|9|12)\s?m[\s,'-]*(?:of\s+)?fy[\s'’-]*{_YEARS}\b"),
    ("fy_part", rf"\bfy[\s'-]*{_YEARS}[\s,'-]*{_PART}\b"),
    ("part_years", rf"\b{_PART}[\s,'-]+(\d{{4}}-\d{{2}}|\d{{2}}-\d{{2}})\b"),
    ("part_year", rf"\b{_PART}(?:\s*'\s*(\d{{2}})|[\s,./-]+(20\d\d)|[\s./-]+(\d{{2}}))[ep]?\b(?!\s*-\s*\d)"),
    ("ended", rf"{_ENDED}\s*[:-]?\s*({_DATE})?"),
    ("asof", rf"\bas\s+(?:on|at|of)\s+({_DATE})"),
    ("ytd", rf"\bytd[\s,'-]*({_DATE})"),
    ("fy", rf"\bfy[\s'-]*{_YEARS}[eapf]?\b"),
    ("cy", r"\bcy[\s'-]*(\d{4}|\d{2})[eap]?\b"),
    ("year_day", rf"\b((?:19|20)\d\d)\s*\(\s*{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?\s*\)"),
    ("date", rf"\b({_DATE})"),
    ("years", r"\b(20\d\d\s*-\s*(?:20)?\d\d)\b"),
    ("bare_part", r"\b(q[1-4]|h[12]|9m)\b"),
    ("bare_year", r"\b((?:19|20)\d\d)[eapf]?\b"),
)


def _fy(text: str) -> int | None:
    """Ending calendar year of a fiscal year written as 22, 2022, 21-22 or 2021-22; None for a span of years."""
    parts = [int(p) for p in re.findall(r"\d+", text)]
    years = [p + 2000 if p < 100 else p for p in parts]
    if len(years) == 2 and years[1] != years[0] + 1:
        return None
    return years[-1]


def _is_fy(year_kind) -> bool:
    return bool(re.fullmatch(r"fy(?:[-_:]?\d{1,2})?", str(year_kind or "").lower()))


def _filed_end_month(year_kind, default: int = 3) -> int:
    """Fiscal year end month encoded in a year kind ("fy" = March, "fy-12" = December, "cy" = December)."""
    s = str(year_kind or "").lower()
    m = re.fullmatch(r"fy[-_:]?(\d{1,2})", s)
    if m and 1 <= int(m[1]) <= 12:
        return int(m[1])
    if s == "fy":
        return 3
    if s == "cy":
        return 12
    return default


def _fy_end_for_labels(year_kind) -> int:
    return _filed_end_month(year_kind, 3) if _is_fy(year_kind) else 3


def _filed_year_month(filed_year) -> int | None:
    """Month of a filed fiscal year (fy_start, fy_end) when its length is 11 to 18 months; None otherwise."""
    if not filed_year:
        return None
    start = end = None
    if isinstance(filed_year, dict):
        start = filed_year.get("fy_start") or filed_year.get("start")
        end = filed_year.get("fy_end") or filed_year.get("end")
    elif isinstance(filed_year, (list, tuple)) and len(filed_year) >= 2:
        start, end = filed_year[0], filed_year[1]
    else:
        end = filed_year
    try:
        end_d = date.fromisoformat(str(end)[:10]) if end else None
        start_d = date.fromisoformat(str(start)[:10]) if start else None
    except ValueError:
        return None
    if not end_d:
        return None
    if start_d:
        months = (end_d.year - start_d.year) * 12 + (end_d.month - start_d.month) + (1 if end_d.day >= start_d.day else 0)
        if not 11 <= months <= 18:
            return None
    return end_d.month


def _span(end_year: int, end_month: int, months: int, end_day: int | None = None) -> tuple[str, str]:
    start_month, start_year = end_month - months + 1, end_year
    if start_month < 1:
        start_month, start_year = start_month + 12, start_year - 1
    end_day = end_day or calendar.monthrange(end_year, end_month)[1]
    return date(start_year, start_month, 1).isoformat(), date(end_year, end_month, end_day).isoformat()


def _date_parts(text: str) -> tuple[int, int, int | None] | None:
    """(year, month, day or None) of one date written in any of the forms in _DATE; None when impossible."""
    numeric = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", text)
    if numeric:
        day, month, year = int(numeric[1]), int(numeric[2]), int(numeric[3])
    else:
        word = re.search(_MON, text)
        numbers = re.findall(r"\d+", text)
        if not word or not numbers:
            return None
        month = _MONTHS[word[1][:3]]
        year = int(numbers[-1])
        day = int(numbers[0]) if len(numbers) > 1 else None
    year = year + 2000 if year < 100 else year
    if not (1990 <= year <= 2060 and 1 <= month <= 12):
        return None
    if day is not None and not 1 <= day <= calendar.monthrange(year, month)[1]:
        return None
    return year, month, day


def _result(kind: str | None, span: tuple[str | None, str | None] = (None, None), reason: str = "") -> dict:
    return {"type": kind, "start": span[0], "end": span[1], "reason": reason}


def _part(part: str, year: int | None, end_month: int = 3) -> dict:
    part = part.replace(" ", "").lower()
    if len(part) == 2 and part[0] in "1234" and part[1] == "q":
        part = "q" + part[0]
    if year is None:
        return _result(None, reason="range of years")
    months, before = {"q1": (3, 9), "q2": (3, 6), "q3": (3, 3), "q4": (3, 0),
                      "h1": (6, 6), "h2": (6, 0), "9m": (9, 3)}[part]
    total = year * 12 + (end_month - 1) - before
    y, month0 = divmod(total, 12)
    return _result(_TYPE[months], _span(y, month0 + 1, months))


def _read(name: str, m: re.Match, year_kind: str | None) -> dict | None:
    end_m = _fy_end_for_labels(year_kind)
    if name in ("fy_month_range", "month_range_year"):
        if name == "fy_month_range":
            year = _fy(f"{m[1]}-{m[2]}")
            sm, em = _MONTHS[m[3][:3]], _MONTHS[m[4][:3]]
        else:
            year = _fy(f"{m[3]}-{m[4]}")
            sm, em = _MONTHS[m[1][:3]], _MONTHS[m[2][:3]]
        if year is None:
            return _result(None, reason="range of years")
        # A fiscal year ending in `end_m` of `year` runs from end_m+1 of year-1 through end_m of year.
        sy = year if sm <= end_m else year - 1
        ey = year if em <= end_m else year - 1
        if (ey, em) < (sy, sm):
            return _result(None, reason="month range outside the named financial year")
        months = (ey * 12 + em) - (sy * 12 + sm) + 1
        if months not in _TYPE:
            return _result(None, reason="month range without a period length")
        start_d = date(sy, sm, 1)
        end_d = date(ey, em, calendar.monthrange(ey, em)[1])
        fy_start, fy_end = (date.fromisoformat(x) for x in _span(year, end_m, 12))
        if start_d < fy_start or end_d > fy_end:
            return _result(None, reason="month range outside the named financial year")
        return _result(_TYPE[months], (start_d.isoformat(), end_d.isoformat()))
    if name in ("range", "day_range"):
        year = lambda y: int(y) + (2000 if len(y) == 2 else 0)
        if name == "range":
            sm, em = _MONTHS[m["sm"][:3]], _MONTHS[m["em"][:3]]
            ey = year(m["ey"])
            sy = year(m["sy"]) if m["sy"] else ey - (sm > em)
            sd_txt = m["sd1"] or m["sd2"]
            ed_txt = m["ed1"] or m["ed2"]
        else:
            sm, em, sy, ey = int(m["m1"]), int(m["m2"]), year(m["y1"]), year(m["y2"])
            sd_txt, ed_txt = m["d1"], m["d2"]
        if not (1 <= sm <= 12 and 1 <= em <= 12):
            return _result(None, reason="invalid month in range")
        months = (ey - sy) * 12 + em - sm + 1
        if not 0 < months <= 24:
            return _result(None, reason="range ends before it starts or spans more than 24 months")
        if sd_txt is None and ed_txt is None:
            span = _span(ey, em, months) if months <= 12 else (None, None)
            if months not in _TYPE:
                return _result(None, (None, span[1]), "month range without a period length")
            return _result(_TYPE[months], span)
        sd, ed = (int(sd_txt) if sd_txt else None), (int(ed_txt) if ed_txt else None)
        if sd is None or ed is None:
            return _result(None, reason="incomplete day range")
        try:
            start_d, end_d = date(sy, sm, sd), date(ey, em, ed)
        except ValueError:
            return _result(None, reason="invalid date in range")
        if end_d < start_d:
            return _result(None, reason="range ends before it starts")
        span = (start_d.isoformat(), end_d.isoformat())
        last = calendar.monthrange(ey, em)[1]
        if sd == 1 and ed == last and months in _TYPE:
            return _result(_TYPE[months], span)
        reason = ("day range is not a full period" if months in _TYPE else "month range without a period length")
        return _result(None, span, reason)
    if name == "short_months_fy":
        months, year = int(m[1]), _fy(m[2])
        if year is None:
            return _result(None, reason="range of years")
        if months == 12:
            return _result("year", _span(year, end_m, 12))
        return _part({3: "q1", 6: "h1", 9: "9m"}[months], year, end_m)
    if name == "open_target":
        return _result(None, reason="open or target period")
    if name == "ytd_fy":
        return _result(None, reason="year-to-date without a date or length")
    if name == "month_q":
        year = int(m[2]) + (2000 if len(m[2]) == 2 else 0)
        return _result("quarter", _span(year, {"jq": 6, "sq": 9, "dq": 12, "mq": 3}[m[1]], 3))
    if name == "quarters":
        first, last, year = int(m[1]), int(m[2]), _fy(m[3])
        if year is None or last <= first:
            return _result(None, reason="range of quarters")
        start = _part(f"q{first}", year, end_m)["start"]
        end = _part(f"q{last}", year, end_m)["end"]
        kind = {(1, 2): "half", (3, 4): "half", (1, 3): "nine_months", (1, 4): "year"}.get((first, last), "span")
        return _result(kind, (start, end))
    if name == "qi_fy":
        return _part("q1", _fy(m[1]), end_m)
    if name == "part_year":
        part, year = m[1].replace(" ", "").lower(), int(m[2] or m[3] or m[4]) + (2000 if (m[2] or m[4]) else 0)
        if len(part) == 2 and part[0] in "1234" and part[1] == "q":
            part = "q" + part[0]
        if _is_fy(year_kind) or (year_kind is None and m[2] is not None):
            return _part(part, year, end_m if year_kind else 3)
        if year_kind == "cy":
            month, months = {"q1": (3, 3), "q2": (6, 3), "q3": (9, 3), "q4": (12, 3),
                             "h1": (6, 6), "h2": (12, 6), "9m": (9, 9)}[part]
            return _result(_TYPE[months], _span(year, month, months))
        return _result(None, reason="year without FY or CY")
    if name == "till":
        year, k = _fy(m[2]), int(m[1])
        if year is None:
            return _result(None, reason="range of years")
        months = k * 3
        start = _part("q1", year, end_m)["start"]
        end = _part(f"q{k}", year, end_m)["end"]
        return _result(_TYPE.get(months, "span"), (start, end))
    if name == "ended_fy":
        year, months = _fy(m[2]), _LENGTH[re.split(r"[\s-]", m[1])[0]]
        if year is None:
            return _result(None, reason="range of years")
        if months == 12:
            return _result("year", _span(year, end_m, 12))
        if months in (6, 9):
            return _part("h1" if months == 6 else "9m", year, end_m)
        return _result(None, reason="quarter of the year not named")
    if name == "part_cy":
        return _part(m[1], _fy(m[2]), 12)
    if name == "part_fy":
        return _part(m[1], _fy(m[2]), end_m)
    if name == "fy_part":
        return _part(m[2], _fy(m[1]), end_m)
    if name == "part_years":
        return _part(m[1], _fy(m[2]), end_m)
    if name == "year_day":
        try:
            end = date(int(m[1]), _MONTHS[m[2][:3]], int(m[3])).isoformat()
        except ValueError:
            return None
        return _result("point", (None, end))
    if name in ("ended", "asof", "ytd", "date"):
        text = m[2] if name == "ended" else m[1]
        if text is None:
            return _result(None, reason=f"'{m[0].strip(' :-')}' without a date")
        parts = _date_parts(text)
        if parts is None:
            return None
        year, month, day = parts
        end = date(year, month, day or calendar.monthrange(year, month)[1]).isoformat()
        if name == "ended":
            months = _LENGTH[re.split(r"[\s-]", m[1])[0]]
            return _result(_TYPE[months], _span(year, month, months, day))
        if name == "asof":
            return _result("point", (None, end))
        if name == "ytd":
            fy_end = _filed_end_month(year_kind, 3) if year_kind else 3
            start_month = fy_end % 12 + 1
            months = (month - start_month) % 12 + 1
            if months not in _TYPE:
                return _result(None, (None, end), "year to date of an odd length")
            return _result(_TYPE[months], _span(year, month, months, day))
        if day:
            return _result("point", (None, end))
        return _result(None, (None, end), "month without a period length")
    if name == "fy" or name == "years":
        year = _fy(m[1])
        return _result(None, reason="range of years") if year is None else _result("year", _span(year, end_m, 12))
    if name == "cy":
        year = int(m[1]) + (2000 if len(m[1]) == 2 else 0)
        return _result("year", _span(year, 12, 12))
    if name == "bare_part":
        return _result(None, reason=_BARE_PART)
    year = int(m[1])
    return _result("year_label", _span(year, 12, 12))

_YEAR_TOKEN = r"(?:(?:fy|cy)[\s'-]*(?:\d{4}|\d{2})(?:\s*-\s*\d{2,4})?|(?:19|20)\d\d(?:\s*-\s*\d{2,4})?)"
# A label naming two lengths ("Quarter and Year Ended", "Q4 & FY25", "Q 4 FY 23", "Q1-Q4 YTD") settles nothing.
_TWO_LENGTH = re.compile(
    r"(?i)\bquarter\s*(?:and|&|\+)\s*(?:(?:financial\s+)?year|half(?:\s*[- ]?\s*year)?|(?:nine|9)\s*[- ]?\s*months?|9\s*m)\b"
    r"|\bq\s*[1-4]\s*(?:fy\s*'?\s*\d\d\s*)?(?:&|\+|and)\s*(?:9\s*m|(?:nine|9)\s*[- ]?\s*months?)\b"
    r"|\bq\s*[1-4]\s*(?:&|\+|and)\s*(?:fy|cy)\b"
    r"|\bq\s+[1-4]\s*(?:(?:&|\+|and)\s*)?(?:fy|cy)\b"
    r"|\bq\s*1\s*(?:-|to)\s*q\s*4\b"
    r"|\b(?:h\s*[12]|9\s*m|half\s*[- ]?year|(?:six|9|nine)\s*months?)\s*(?:&|\+|and)\s*(?:fy|cy)\b")
# A length written in words. It counts only beside a year, so "added in nine months" stays untouched.
_LENGTH_WORDS = (("9m", r"(?:nine|9)[\s-]*months?"), ("h2", r"second[\s-]*half(?:[\s-]*year)?"),
                 ("h1", r"(?:first[\s-]*half(?:[\s-]*year)?|half[\s-]*year(?:ly)?|(?:six|6)[\s-]*months?)"),
                 ("", r"(?:twelve|12)[\s-]*months?"))
_PART_BEFORE_YEAR = re.compile(r"\b(q[1-4]|[1-4]q|h[12]|9m)\b")


def _length_words(s: str) -> str:
    """Write "nine months FY25", "FY26 (Q3)" and "2025-26 (Q4)" as the part-and-year forms the patterns read."""
    s = re.sub(rf"\(\s*({_PART})\s*\)", r" \1 ", s)
    s = re.sub(rf"\b({_PART_BEFORE_YEAR.pattern[3:-3]})\s*\(\s*({_YEAR_TOKEN})\s*\)", r"\1 \2", s)
    for part, words in _LENGTH_WORDS:
        s = re.sub(rf"\b{words}(?:\s+period)?(?=[\s,'-]*(?:of\s+|in\s+|&\s*|and\s+)?{_YEAR_TOKEN}\b)", part, s)
        s = re.sub(rf"(?<![\d.])({_YEAR_TOKEN})([\s,'-]+){words}\b(?!\s*(?:ended|ending))", rf"\g<1>\g<2>{part}", s)
    # The part goes in front of its year: "fy26 q3" and "2025-26 q4" become "q3 fy26" and "q4 2025-26".
    return re.sub(rf"(?<![\d.&])((?:(?:fy|cy)[\s'-]*)?(?:19|20)\d\d\s*-\s*(?:20)?\d{{2}}|(?:fy|cy)[\s'-]*(?:\d{{4}}|\d{{2}})(?!\s*-\s*\d))[\s,]+{_PART_BEFORE_YEAR.pattern}"
                  rf"(?![\s,'-]*(?:of\s+)?(?:fy|cy|\d))", r"\2 \1", s)


# "Feb 2020-21" is February of the April-March year 2020-21, so February 2021. A month range before it is read elsewhere.
_MONTH_OF_FY = re.compile(rf"\b(?P<mon>{_MON})[\s,']*(?P<y>(?:19|20)\d\d)\s*-\s*(?P<z>\d\d)(?![\d-])(?![.,]\d)(?!\s*%)")
_MONTH_BEFORE = re.compile(rf"\b(?:{_MON})[\s,']*(?:-|to)\s*$")  # "Jan - Mar 2020-21": a range, not one month


def _month_of_fy(m: re.Match) -> str:
    if (int(m["y"]) + 1) % 100 != int(m["z"]) or _MONTH_BEFORE.search(m.string[:m.start()]):
        return m[0]
    return f"{m['mon']} {int(m['y']) + (_MONTHS[m['mon'][:3]] <= 3)}"


def periods(text: str | None, year_kind: str | None = None) -> list[dict]:
    """Every distinct period the text names, in reading order."""
    s = re.sub(r"[‘’`´]", "'", str(text or "").lower())
    s = re.sub(r"[–—]", "-", s)
    s = re.sub(r"\bfiscal(?: year)?(?=\s*['-]?\s*\d{2,4}\b)", "fy", s)
    s = re.sub(r"\b(?:3|three)[ -]months? ended(?: in the previous year)?(?=\s+\d)", "quarter ended", s)
    s = re.sub(r"\b(?:12|twelve)[ -]months?(?: period)? ended", "year ended", s)
    s = re.sub(r"(\d{4}\s*-\s*)'(?=\d\d\b)", r"\1", s)  # "2026-'27" is one year, not 2026
    s = _MONTH_OF_FY.sub(_month_of_fy, s)  # also in a deck that writes CY elsewhere: "2020-21" is never a calendar year
    if _TWO_LENGTH.search(s):
        return [_result(None, reason="more than one period named")]
    s = _length_words(s)
    found = []
    for name, pattern in _PATTERNS:
        for m in list(re.finditer(pattern, s)):
            got = _read(name, m, year_kind)
            if got is None:
                continue
            found.append((m.start(), got))
            s = s[:m.start()] + "#" * len(m[0]) + s[m.end():]
    out: list[dict] = []
    for _, got in sorted(found, key=lambda x: x[0]):
        if got not in out:
            out.append(got)
    return out


def _comparison(text: str, year_kind: str | None) -> dict | None:
    """"Q1FY23 vs Q1FY22": the later period is the current one, the earlier the base."""
    if not re.search(r"\b(vs\.?|v/s|versus|over)(?![a-z])", text, re.I):
        return None
    found = [p for p in periods(text, year_kind) if p["type"] or p["end"]]
    if len(found) != 2 or found[0]["type"] != found[1]["type"] or found[0]["end"] == found[1]["end"]:
        return None
    base, current = sorted(found, key=lambda p: p["end"])
    return {**current, "base": {k: base[k] for k in ("type", "start", "end")}}


def parse_period(text: str | None, year_kind: str | None = None) -> dict | None:
    """The one period in the text; None when it names none. Two different periods stay unresolved."""
    found = periods(text, year_kind)
    if not found:
        return None
    pair = _comparison(str(text), year_kind)
    if pair:
        return pair
    if any(p["reason"] == _BARE_PART for p in found) and any(p["type"] == "year" for p in found):
        return _result(None, reason="more than one period named")  # "Q4 & FY25"
    full = [p for p in found if p["type"] or p["end"]] or found
    dated = [p for p in full if p["type"]] or full
    ends = {p["end"] for p in full}
    if len(dated) == 1 and ends <= {dated[0]["end"], None}:
        if re.search(r"(?i)\bby\s+(?:fy|cy)\s*['’-]?\s*\d", str(text)):
            return _result(None, (None, dated[0]["end"]), "deadline")
        return dated[0]
    return _result(None, reason="more than one period named")


def basis_of(text: str | None) -> str | None:
    """'standalone', 'consolidated', 'both' or None."""
    s = str(text or "").lower()
    alone = bool(re.search(r"\bstand[\s-]?alone|\bstand(?=\s+(?:(?:quarterly|annual)\s+)?financial\s+highlights\b)", s))
    group = bool(re.search(r"\bconsolidated\b|\bconsol\b", s))  # "cargo consolidation" is no basis
    if alone and group:
        return "both"
    return "standalone" if alone else "consolidated" if group else None


_PLANT = re.compile(r"\b(plants?|facility|facilities|refinery|smelter|data cent(?:er|re)|unit[\s-]+(?:[ivx]+|\d+))\b", re.I)
_FILLER = {"limited", "ltd", "the", "and", "company", "india", "pvt", "private", "of"}
# What a table heading says its row names are. First match wins.
_SLICE = re.compile(r"(?i)\b(?:(?:top|bottom|first|second|third|fourth|fifth|sixth|last|upper|lower|left|right|middle|"
                    r"largest|smallest|outer|inner|topmost|bottommost|colou?red|dark|light|stacked)\s+segments?|"
                    r"segments?\s+(?:label|slice|of\s+(?:the\s+)?(?:bar|chart|pie|donut|doughnut)))\b")
_KINDS = (
    ("subsidiary", re.compile(r"\bsubsidiar(?:y|ies)\b", re.I)),
    ("geography", re.compile(r"\bgeograph|\bregion|\bstate[\s-]?wise\b|\bcountr(?:y|ies)\b|\bexports?\b|\bdomestic\b|\bpresence\b|\bnetwork map\b", re.I)),
    ("channel", re.compile(r"\bchannels?\b|\bdistribution mix\b|\bsales mix by (?:trade|channel)\b", re.I)),
    ("product", re.compile(r"\bproducts?\b|\bproduction\b|\bportfolios?\b|\bbrands?\b|\bcategor(?:y|ies)\b|\bapplications?\b", re.I)),
    ("segment", re.compile(r"\bsegment(?:s|al)?\b|\bverticals?\b|\bdivision(?:s|al)?\b|\bsbus?\b|\bbusiness[\s-]?(?:wise|mix|units?)\b", re.I)),
)
_STATEMENT = re.compile(r"\bprofit\s*(?:and|&|\+)\s*loss|\bp\s*&\s*l\b|\bincome statement|\bstatement of profit|\bbalance sheet|\bcash[\s-]?flow|"
                        r"\bfinancial (?:highlights|results|snapshot|summary|performance|ratios)|\bresults summary|\bkey ratios|"
                        r"\bperformance highlights", re.I)
# Words that make a series or entity a measure, a basis or a column label rather than the name of a part.
_NOT_NAME = re.compile(r"sales$|others?$|\b(?:revenues?|incomes?|expen[cs]es?|costs?|profit(?:s|ability)?|ebitda|ebidta|ebdita|pbidt|pbdit|ebit|pa?bt|pat|"
                       r"margins?|assets?|liabilit(?:y|ies)|borrowings?|debts?|equity|ratios?|growth|totals?|capital|cash|volumes?|"
                       r"prices?|rates?|shares?|actuals?|reported|adjusted|estimate[sd]?|targets?|consolidated|imports?|stand[\s-]?alone|"
                       r"yoy|qoq|cagr|no|counts?|numbers?|operations?|operational|continued|continuing|discontinued|shareholders?|"
                       r"cash[\s-]?flows?)\b", re.I)
_GENERIC_NAME = re.compile(r"(?i)^(?:kpis?|kras?|esg|csr|misc(?:ellaneous)?|others?|totals?|grand\s+total|subtotal|overall)$")
_SHAREHOLDER = re.compile(r"(?i)\b(?:shareholder(?:s)?(?:\s+(?:pattern|holding|table|list))?|shareholding|equity\s+(?:pattern|structure|mix)|promoter\s+(?:group|holding|shareholding)|promoter\s+and\s+promoter\s+group|public\s+shareholding|cap\s*table|fii|dii|shares?\s+held|holding\s+pattern|top\s+shareholders?|ownership\s+(?:pattern|structure))\b")
_CUSTOMER = re.compile(r"(?i)\b(?:top\s+\d+\s+(?:customers?|clients?)|key\s+(?:customers?|clients?)|major\s+(?:customers?|clients?)|customer\s+(?:concentration|table|list|profile)|clients?\s+(?:concentration|table|list|profile)|share\s+of\s+(?:customers?|clients?)|%\s+of\s+(?:customers?|clients?))\b")
_RESULTS_SLIDE = re.compile(
    r"(?i)(?:\b(?:results?|financials?)\b|"
    r"\bfinancial\s+(?:overview|analysis|performance|results?|highlights?|summary|track\s*record|charts?|growth|trends?)\b|"
    r"\b(?:profitability|earnings|consolidated|standalone|historical|quarterly|annual|half[\s-]?year|nine[\s-]?month(?:ly)?|multi[\s-]?year)\s+(?:results?|performance|financials?|highlights?|summary|overview|trends?)\b|"
    r"\b(?:result|performance|profitability|earnings|financial)\s+(?:summary|highlights?|overview|update|snapshot|track\s*record)\b|"
    r"\b(?:financial|company|overall|business|strong)\s+performance\b|"
    r"\b(?:q[1-4]|h[12]|9m|fy|cy)\s*[\u2019' -]?\s*(?:fy|cy)?\s*\d{2,4}\b.*\b(?:highlights?|results?|performance|financials?|comparison|trends?)\b|"
    r"\b(?:q[1-4]|9m)\s*(?:fy)?\s*\d{2,4}\s*(?:vs\.?|versus|over)\s+(?:q[1-4]|9m)\s*(?:fy)?\s*\d{2,4}\b|"
    r"\b(?:yoy|sequential)\s+(?:comparison|q[1-4])\b)")
_BUSINESS_WORD = re.compile(
    r"(?i)\b(?:revenue|revenues|sales|income|cost|costs|expense|expenses|overhead|ebitda|ebit|pbt|pat|profit|margin|"
    r"volume|volumes|order|orders|booking|bookings|cash|cashflow|debt|asset|assets|liabilit\w*|equity|capital|eps|dividend|"
    r"capex|inventory|receivable|payable|tax|interest|depreciation|amorti[sz]ation|roce|roe|ratio|aum|disburs\w*|"
    r"collection|production|capacity|spread|yield|net\s+worth|working\s+capital|borrowing|loan|advance|deposit|headcount|"
    r"employee|employees|client|clients|customer|customers|share|price|market\s+capitali[sz]ation|realization|realisation|"
    r"area|value|units?|count|number|people|beneficiar\w*|trees?|inflow|outflow|spend|investment|goodwill|intangible|inventor\w*|"
    r"provisions?|equivalents?|exceptional|prior\s+period|share\s+capital|other\s+equity|reserves?|surplus|right[\s-]?of[\s-]?use|"
    r"capital\s+work|cwip|property|plant|equipment|ppe|non[\s-]?current|current|deferred|minority|non[\s-]?controlling|"
    r"owners?\s+of|share\s+of\s+profit|comprehensive\s+income|total\s+equity|total\s+assets|total\s+liabilit\w*|trade|"
    r"finance\s+lease|other\s+financial|other\s+income|cfo|ocf|ebidta|pbdit|pbit|turnover|operations?|material|benefit|"
    r"payable|receivable|borrowing|loan|advance|deposit|balance|assets?|liabilit\w*|equity|investment|tax|interest|"
    r"depreciation|amorti[sz]ation)\b")
_NOT_FY = re.compile(
    r"(?i)\b(?:aspir(?:e|es|ed|ing|ation|ations|ational)|ambition|ambitious|target(?:s|ed|ing)?|guidance|outlook|"
    r"forecast|project(?:ed|ion|ions)?|plan(?:s|ned)?|vision|roadmap|goal(?:s)?|"
    r"jan(?:uary)?\s*(?:[-–—]|to)\s*dec(?:ember)?|calendar(?:\s+year)?)\b")
_PART_MARK = re.compile(
    r"(?i)(?:\bq[1-4](?=\s*(?:fy|cy|\d)|[^a-z0-9]|$)|\b[1-4]\s?q(?:tr|uarter)?(?=\s*(?:fy|cy|\d)|[^a-z0-9]|$)|"
    r"\bh[12](?=\s*(?:fy|cy|\d)|[^a-z0-9]|$)|\b9\s?m(?![a-z0-9])|\bnine[\s-]?months?\b|"
    r"\bsix[\s-]?months?\b|\bhalf[\s-]?year\b|\bquarter(?:ly)?\b|\bytd\b|\byear[\s-]?to[\s-]?date\b)")


# Figures about a market, an economy or an investee are not about a part of the company.
_OUTSIDE = re.compile(r"\bmarket (?:size|share|growth)\b|\baddressed\s+market\b|\bcompetition\b|\bcompetitor\w*\b|\bmarket\b[^.;]{0,50}\b(?:size|share|growth|grow|growing|fastest|estimate|demand|opportunit\w*)\b|\bindustry\b|\beconom(?:y|ic|ics|ies)\b|\bgovernment\b|\bbudget(?:s|ary)?\b|"
                      r"\b(?:siam|acma)\b|\bvehicle\s+production\b|\bproduction\s*[-–]\s*quantity\b|\bindustry\s+estimates?\b|"
                      r"\bworld\b|\bprice trends?\b|\binvest(?:ee|ment)s?\b|\bpeers?\b|\bbenchmarks?\b|\bcompetitors?\b|\bimports?\b|"
                      r"\bper capita\b|\bsector(?:al)? (?:demand|growth|outlook)\b|\bpassenger\s+traffic\b|\bair\s+traffic\b|"
                      r"\btraffic\s+trends?\b|\baddressable\b|\brainways?\b|\btam\b|\btotal\s+addressable\s+market\b", re.I)
# A holder, scenario, industry category or program list is never a business part of the issuer.
_OUTSIDE_CATEGORY = re.compile(
    r"\b(?:scenario|sensitivity|base\s+case|stress|mortality|morbidity|persistency|discount\s+rate|inflation|"
    r"public|promoters?|non[\s-]?promoter|retail\s+investors?|fii|dii|institutions?|mutual\s+funds?|"
    r"bodies\s+corporate|foreign\s+portfolio|employee\s+trust|"
    r"peers?|competitors?|industry|market|country\s+peers?|patient\s+programs?|screening\s+camps?)\b", re.I)
# A whole name that is just a holder category ("Banks", "Promoters"), never a part; but not "NSDL Payments Bank".
_OUTSIDE_EXACT = re.compile(
    r"(?i)^\s*(?:banks?|insurance\s+companies?|public|promoters?|non[\s-]?promoter|retail(?:\s+investors?)?|fii|dii|"
    r"institutions?|mutual\s+funds?|peers?|competitors?|industry|market)\s*$")
# Product cards, print ads and badges name a product brand, not the issuer's own accounts.
_PRODUCT_CARD = re.compile(r"(?i)\b(?:product\s+(?:image|strip|card)|print\s+ad|creative|badge|pack|jar|toothpaste|wrapper|label\s+design)\b")
# Lines of a company's own accounts: with no part named anywhere on the row they probably speak for the whole company.
# Only a hint: under a headline such as "Pharmaceuticals performance" or a deal page they are a part's figure.
PROBABLY_COMPANY = "an account line that names no part: probably the whole company, not stated"
_ACCOUNT = re.compile(r"\b(?:revenues?|total income|(?:ebitda|ebidta|ebdita|pbidt|pbdit|ebit)[rm]?|pa?bt|pat|profit(?:s|ability)?|depreciation|ro[ce]?e|borrowings?|"
                      r"net worth|eps|disburs(?:al|ement|ed)s?|collections?|net debt)\b", re.I)


def _words(name: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", name.lower())} - _FILLER


def _norm(name: str) -> str:
    return " ".join(re.findall(r"[a-z0-9&]+", str(name or "").lower()))


_SAME_FIRM = {"standalone", "consolidated", "group", "co", "corporation", "corp", "inc"}  # words that add no other unit
# Words after the company's own name that describe it and name no other unit.
_ABOUT = set("continuing operation overall total performance financial journey history timeline milestone technology".split())


_LEGAL_FORM = {"limited", "ltd", "pvt", "private", "inc", "llp", "llc", "plc", "gmbh", "pte", "bv"}


def _describes(name: str, theirs: list[str], mine: list[str]) -> bool:
    """The words added to the company's name only describe it: none of them is followed by a legal form of its own."""
    extra = theirs[len(mine):]
    if theirs[:len(mine)] != mine or not set(extra) <= _ABOUT:
        return False
    words = _norm(re.sub(r"\([^)]*\)", " ", name)).split()
    at = max((i for i, w in enumerate(words) if w.rstrip("s") in extra or w in extra), default=len(words))
    return not _LEGAL_FORM & set(words[at + 1:])  # "Acme Motors Technology Limited" is another company


_OTHER_FIRM = re.compile(r"\b(bank|insurance|finance|securities|foundation|pte|inc|llc|gmbh)\b", re.I)
_LEGAL = re.compile(r"\b(bank|limited|ltd|pvt|private|inc|llc|llp|gmbh|plc|bv|pte|insurance|finance|securities|foundation)\b", re.I)


def _own(name: str) -> list[str]:
    """A name's words without its bracketed short form, plural endings and words that add no other unit."""
    words = _norm(re.sub(r"\([^)]*\)", " ", name)).split()
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
            for w in words if w not in _FILLER | _SAME_FIRM]


def _is_company(name: str, company: str, symbol: str = "") -> bool:
    mine, theirs = _own(company), _own(name)
    if mine and theirs and (set(theirs) <= set(mine) or "".join(theirs) == "".join(mine)  # "Healthcare" is "Health Care"
                            or "".join(theirs).startswith("".join(mine)) and _describes(name, theirs, mine)):
        # One word of a multi-word company name ("Zinc" of Hindustan Zinc Limited) is a part, not the whole company.
        if len(theirs) == 1 and len(mine) > 1 and theirs != mine:
            return False
        return True
    short = "".join(w for w in _norm(name).split() if w not in _FILLER | _SAME_FIRM)
    company_words = _norm(company).split()
    if len(company_words) >= 4 and company_words[-1] in ("limited", "ltd") and _norm(name) == "".join(w[0] for w in company_words):
        return True
    # The issuer's own initials or short name ("tdps" for TD Power Systems Limited) are the whole company.
    sig = [w for w in company_words if w not in _FILLER | _SAME_FIRM | _LEGAL_FORM]
    abbrs = set()
    if sig:
        abbrs.add("".join(w[0] for w in sig))
        abbrs.add(sig[0] + "".join(w[0] for w in sig[1:]))
        abbrs.add("".join(w[0] for w in company_words if w not in _FILLER))
        if company_words[-1] in ("limited", "ltd"):
            abbrs.add("".join(w[0] for w in company_words))
    if short in {a for a in abbrs if len(a) >= 3}:
        return True
    ticker = symbol.lower()
    if ticker and short == ticker:
        return True
    words = _norm(name).split()
    if len(words) >= 3 and words[-1] in ("limited", "ltd") and "".join(w[0] for w in words) == ticker:
        return True  # "Varvee Global Limited" under the ticker VGL
    if not mine and ticker and theirs and _norm(name).split()[-1] in ("limited", "ltd") and not _OTHER_FIRM.search(name):
        return "".join(theirs).startswith(ticker)  # no company name held: "Acme Services Limited" under ticker ACME
    return len(short) >= 4 and bool(ticker) and ticker.startswith(short)


def _issuer_name(name: str, company: str, symbol: str = "") -> bool:
    """The issuer's own name or brand: first word equals the company's first word or starts the ticker."""
    words = _norm(name).split()
    own = _own(company)
    ticker = _norm(symbol)
    if not words or len(words) > 2:
        return False
    first = words[0]
    return bool((own and len(own[0]) >= 3 and first == own[0])
                or (len(ticker) >= 4 and (first == ticker or len(first) >= 4 and ticker.startswith(first))))


def _issuer_brand(name: str, company: str, symbol: str = "") -> bool:
    """An issuer brand or vertical with more words than its own name ("House of Nykaa - Beauty", "KIMS Hospitals")."""
    if _is_company(name, company, symbol):
        return False
    # A name that carries the full multi-word company name plus extra words is a branch, unit or other firm,
    # not an issuer brand ("Acme Insurance Company Hyderabad", "Acme Motors Technology Limited").
    own_words = [w for w in _norm(company).split() if w not in _FILLER | _SAME_FIRM]
    if len(own_words) >= 2 and set(own_words) <= set(_norm(name).split()):
        return False
    tokens = set(_norm(name).split())
    ticker = _norm(symbol)
    own = _own(company)
    brands = {b for b in ([ticker] if len(ticker) >= 4 else []) + ([own[0]] if own and len(own[0]) >= 4 else []) if b}
    if tokens & brands:
        return True
    return (not re.search(r"(?i)\b(?:limited|ltd\.?|pvt|private)\s*$", name)
            and any(len(t) >= 3 and len(ticker) >= 4 and (ticker.startswith(t) or t.startswith(ticker)) for t in tokens))


def _sister(name: str, company: str, symbol: str = "") -> bool:
    """The company's name or ticker with more words that make it another legal unit: "NSDL Payments Bank" of NSDL."""
    mine, theirs, words = set(_own(company)), set(_own(name)), _own(name)
    bare = _norm(re.sub(r"\([^)]*\)", " ", name)).split()
    carries = bool(mine and mine < theirs) or bool(symbol and len(words) > 1 and words[0] == symbol.lower())
    known = set(_norm(company).split()) | mine | {symbol.lower()}
    if known & {"limited", "ltd"}:  # the company's own "Ltd" proves nothing
        known |= {"limited", "ltd"}
    return carries and bool(_LEGAL.search(" ".join(w for w in bare if w not in known and w.rstrip("s") not in known)))


_FINANCIAL_PRODUCT = re.compile(r"\b(?:loans?|finance|insurance|deposits?|cards?|lending)\b", re.I)


_SITE_OR_FIRM = re.compile(r"\b(?:at|in|near) [A-Z][a-z]|\b(?:Limited|Ltd\.?)\s*$")
_SHORT_FORM = re.compile(r"((?:[A-Z][\w&.'-]* +){1,6}(?i:Limited|Ltd\.?)) *\(([A-Z]{2,6})\)")


def _block_region(region: str) -> str:
    """Strip a prefixed '<slide title> > ' so a slide title never drives kind or non-business checks."""
    s = str(region or "")
    return s.rsplit(" > ", 1)[-1].strip() if " > " in s else s


def _kind(text: str) -> str | None:
    text = _SLICE.sub(" ", _block_region(text))
    return next((kind for kind, rx in _KINDS if rx.search(text)), None)


def _usable(name: str, metrics: set[str]) -> bool:
    n = _norm(name)
    return (3 <= len(n) <= 40 and len(n.split()) <= 5 and bool(re.search(r"[a-z]{3}", n)) and n not in metrics
            and not _NOT_NAME.search(n) and not _GENERIC_NAME.fullmatch(n) and not periods(name)
            and not re.search(r"[-–—:;,(]$", n))


def learn_parts(rows: list[dict]) -> dict[str, str]:
    """One deck's own names of parts: {normalised name: kind or 'unknown'}.

    A name counts when it stands as entity or series under a heading that says what the names are (segments,
    geographies, products, channels, subsidiaries), or recurs as an entity on two or more pages of the deck.
    """
    metrics = {_norm(r.get("metric")) for r in rows}
    # Names printed in the deck's logo/letterhead are the issuer's own brand, not a reported part.
    masthead = {_norm(str(r.get(f) or "")) for r in rows
                if re.search(r"(?i)\b(?:company\s+)?logos?\b|\bletterheads?\b|\bcompany\s+name\b", str(r.get("metric") or ""))
                for f in ("entity", "series")
                if _issuer_name(str(r.get(f) or ""), str(r.get("company") or ""), str(r.get("symbol") or ""))}
    kinds: dict[str, Counter] = defaultdict(Counter)
    pages: dict[str, set] = defaultdict(set)
    for r in rows:
        region, heading, metric = (str(r.get(k) or "") for k in ("region", "heading", "metric"))
        block_region = _block_region(region)
        kind = _kind(block_region)
        skip = bool(_non_business(r, block_region, heading) or _SHAREHOLDER.search(f"{block_region} {heading} {metric}")
                    or _CUSTOMER.search(f"{block_region} {heading} {metric}"))
        for field in ("entity", "series"):
            name = str(r.get(field) or "")
            company, symbol = str(r.get("company") or ""), str(r.get("symbol") or "")
            if not _usable(name, metrics) or _is_company(name, company, symbol):
                continue
            key = _norm(name)
            if kind and key not in masthead and not skip:
                kinds[key][kind] += 1
            if field == "entity" and (not skip or key in masthead):
                pages[key].add(r.get("page"))
    parts = {key: c.most_common(1)[0][0] for key, c in kinds.items()}
    for key, kind in parts.items():  # "Home Finance" on a branch map is what is sold there, not a place or a channel
        if kind in ("geography", "channel") and _FINANCIAL_PRODUCT.search(key):
            parts[key] = "product"
    for key, seen in pages.items():
        if len(seen) >= 2:
            parts.setdefault(key, "unknown")
    # The name that stands on most of the deck's entity pages is the company itself (former or short name).
    named = {r.get("page") for r in rows if r.get("entity")}
    for key, seen in pages.items():
        if parts.get(key) == "unknown" and len(seen) >= 3 and len(seen) >= 0.3 * len(named):
            parts[key] = "company"
    return parts


def learn_calendar(rows: list[dict], filed_year=None) -> str | None:
    """How the deck counts years: 'cy' when it writes CY years or "12M 2023", 'fy' when it writes FY, else None.

    A filed fiscal year that does not end in March (a dict with fy_start/fy_end, a (start, end) pair or an end date)
    wins over the slides and returns the fiscal end month ("fy-12", "fy-09", "fy-06"); years shorter than 11 or
    longer than 18 months are ignored as stubs or typing errors.
    """
    month = _filed_year_month(filed_year)
    if month and month != 3:
        return f"fy-{month:02d}"
    text = " ".join(str(r.get(k) or "") for r in rows for k in ("period", "series", "region", "heading")).lower()
    if re.search(r"\bcy[\s']*\d\d|\b12\s?m\s*'?20\d\d", text):
        return "cy"
    return "fy" if re.search(r"\bfy[\s'-]*\d\d|[qh][1-4]\s*fy", text) else None


_BARE_MONTH = "month without a period length"


def quarterly_pages(rows: list[dict]) -> set:
    """Pages whose month columns step by a quarter (Jun-22, Mar-22, ...): each column is a quarter."""
    ends: dict = defaultdict(set)
    for r in rows:
        for field in ("period", "series"):
            got = parse_period(r.get(field))
            if got and got["reason"] == _BARE_MONTH and int(got["end"][5:7]) % 3 == 0:
                ends[r.get("page")].add(int(got["end"][:4]) * 12 + int(got["end"][5:7]))
    return {page for page, months in ends.items() if any(m + 3 in months for m in months)}


_NON_BUSINESS_METRIC = re.compile(
    r"(?i)\b(?:page|slide|cover|presentation)\s+(?:no\.?|number|title|heading|event|caption|subtitle)|"
    r"\bheadline\b|\btagline\b|\blogo\b|digital\s+signature|signature\s+(?:date|time|block)|"
    r"\bpin\s*code\b|\bpostal\s+code\b|\b(?:registration|identification|cin|gstin?|pan)\s*(?:number|no\.?|code|id)\b|"
    r"\brating\s+scale\b|\bicon\b|\baddress\b|\bemail\b|\bwebsite\b|"
    r"\bphone\b|\bdisclaimer\b|\blegend\b|\bserial\b|\baccounting\s+standard\b|\bind-?as\s*\d+")
_NON_BUSINESS_SOFT = re.compile(r"(?i)\b(?:callout|marker|caption|diagram|description|award|recognition|band|scale\s+marking|speedometer|gauge|dial)\b")
_NON_BUSINESS_REGION = re.compile(
    r"(?i)\b(?:header|footer|cover\s+slide|address\s+block|contact\s+block|signature\s+block|digital\s+stamp|logo|tagline|"
    r"page\s+heading|page\s+\d+\s*[-–]|signature|disclaimer)\b")
_NON_BUSINESS_REGION_SOFT = re.compile(
    r"(?i)\b(?:photo\s+caption|caption\s+bar|drawing|illustration|mini-?map|diagram|legend|rating\s+scale|marker)\b")
_METRIC_PART = re.compile(r"(?i)^\s*(segment|division|vertical|product|brand|category|geography|region|channel)\b[^:|]{0,40}?[:|]\s*(.+)$")
_METRIC_PART_DASH = re.compile(r"(?i)^\s*(segment|division|vertical|product|brand|category|geography|region|channel)\b[^:]{0,40}?\s+[-–—]\s+(.+)$")
_METRIC_OF = re.compile(
    r"(?i)^\s*(?:cost|costs|revenue|revenues|sales|income|profit|profitability|ebitda|ebit|pat|pbt|margin|volume|volumes|"
    r"growth|order|orders|booking|bookings|area|capacity|production|spend|capex|investment|inflow|inflows|outflow|outflows|"
    r"cash\s+inflow|cash\s+outflow|expense|expenses)\s+(?:of|for|from|in)\s+(?:the\s+)?(.+)$")
_METRIC_MEASURE = re.compile(
    r"(?i)\b(?:cashflow|cash\s+flow|cash|sales|revenue|revenues|income|cost|costs|expense|expenses|ebitda|ebit|profit|"
    r"pat|pbt|margin|volume|volumes|growth|inflow|inflows|outflow|outflows|orders?|bookings?|value|area|capacity|production|"
    r"spend|capex|investment|realisation|realization|collections?|disbursements?|eps)\b")
_PARTISH = re.compile(
    r"(?i)\b(?:project|projects|plant|facility|terminal|mine|mining|"
    r"refinery|smelter|mill|factory|works|subsidiar(?:y|ies)|segment|division|vertical|portfolio|hotel|solar|wind|"
    r"hydro|metal|metals)\b")


def _non_business(row: dict, region: str, heading: str) -> str:
    """A page number, serial, registration, heading, tagline, legend or drawing callout is no business quantity."""
    region = _block_region(region)
    metric = str(row.get("metric") or "")
    if _NON_BUSINESS_METRIC.search(metric):
        return "not a business quantity"
    m = _norm(metric)
    if re.fullmatch(r"(?:sr\.?|s\.?\s*no\.?|serial(?:\s+no\.?)?|#)", m) or re.search(r"(?i)\b(?:sr|s\.?no|serial)\s+column\b", region):
        return "not a business quantity"
    soft = bool(_NON_BUSINESS_SOFT.search(metric) or _NON_BUSINESS_REGION_SOFT.search(f"{region} {heading}"))
    business = bool(_ACCOUNT.search(metric))
    if _NON_BUSINESS_REGION.search(f"{region} {heading}"):
        return "not a business quantity"
    amount = str(row.get("amount") or "").strip()
    if (len(amount.split()) >= 6 and not _ACCOUNT.search(metric)
            and re.search(r"(?i)\b(?:bullet|note|paragraph|statement|text|comment|headline|message|profile|biography|description|subtitle|takeaways?|context|list\s+items?)\b", metric)):
        return "not a business quantity"
    if (soft and not business) or re.search(r"(?i)\b(?:esg|risk)\b.*\b(?:band|scale)\b", metric) or re.search(r"(?i)\brating\s+scale\b", region):
        return "not a business quantity"
    return ""


def _metric_part(metric: str, parts: dict[str, str], explicit_only: bool = False) -> tuple[str, str] | None:
    """A part named in the metric text itself (\"Segment revenue: Zinc\", \"cost of the pumped-storage project\")."""
    trial_only = re.compile(r"(?i)\b(?:real[\s-]?estate|bullion|pumped[\s-]?storage|units?)\b")
    for rx in (_METRIC_PART, _METRIC_PART_DASH):
        m = rx.match(metric)
        if m:
            name = re.sub(r"(?i)\s+(?:segment|business|division|vertical|revenue|sales|income|cost|costs|expense|expenses)\s*$", "", m.group(2).strip()).strip(" -–—:()")
            if name and _usable(name, set()) and not trial_only.search(name):
                return (_kind(m.group(1)) or "segment"), name
    if explicit_only:
        return None
    m = _METRIC_OF.match(metric)
    if m:
        name = m.group(1).strip(" -–—:()")
        if (name and _usable(name, set()) and _PARTISH.search(name) and not trial_only.search(name)
                and not re.fullmatch(r"(?i)(?:goods\s+sold|sales|operations|materials?|finance\s+costs?|borrowings?|employees?|employee\s+benefits?|production|services?|revenue|income|funds?|capital|debt|equity|assets?|liabilit(?:y|ies)|tax|depreciation|interest)", name)):
            return "unknown", name
    first = _METRIC_MEASURE.search(metric)
    if first and first.start() > 0:
        lead = metric[:first.start()].strip(" -–—:()")
        tokens = _norm(lead).split()
        _LEAD_STOP = {"total", "net", "gross", "operating", "operational", "adjusted", "consolidated", "standalone",
                      "stand-alone", "other", "others", "reported", "group", "company", "overall", "basic", "diluted",
                      "finance", "financial", "employee", "employees", "raw", "material", "materials", "average", "per",
                      "share", "current", "prior", "previous", "year", "annual", "quarterly", "segment", "segmental",
                      "segments", "wise", "contribution", "to", "of", "from", "in", "for", "the", "and", "by", "across",
                      "business", "vertical", "division", "product", "geography", "region", "channel"}
        if (lead and 1 <= len(tokens) <= 4 and _PARTISH.search(lead) and not trial_only.search(lead)
                and not all(re.fullmatch(r"(?i)" + "|".join(map(re.escape, _LEAD_STOP)), t) for t in tokens)
                and _usable(lead, set())):
            return "unknown", lead
    return None


def scope_of(row: dict, heading: str, parts: dict[str, str]) -> dict:
    """{value: segment|geography|product|channel|subsidiary|plant|unknown|company, name, source}; None when unsettled.

    No part and no whole company on a non-business quantity, shareholder/customer name or chart series. A line of the
    accounts with no part named on the row or its headings stays unsettled, with the reason PROBABLY_COMPANY.
    """
    company, symbol = str(row.get("company") or ""), str(row.get("symbol") or "")
    metric = str(row.get("metric") or "")
    region = _block_region(str(row.get("region") or ""))

    def got(value, source, name="", rule=""):
        return {"value": value, "name": name, "source": source, "reason": "", "rule": rule}

    def none(reason):
        return {"value": None, "name": "", "source": None, "reason": reason, "rule": None}

    def series_part(sname, source="column"):
        if not sname or outside:
            return None
        if _is_company(sname, company, symbol) or _issuer_brand(sname, company, symbol):
            return None
        key = _norm(sname)
        slide_kind = _kind(base_text)
        usable = _usable(sname, {_norm(metric)})

        def named(value, name=sname):
            # The value's own legend first, then its panel: keep the panel word with the legend when both are names.
            entity = str(row.get("entity") or "")
            if (entity and _usable(entity, {_norm(metric)}) and not _is_company(entity, company, symbol)
                    and not _issuer_brand(entity, company, symbol) and not _OUTSIDE_CATEGORY.search(entity)
                    and not _OUTSIDE_EXACT.fullmatch(entity)
                    and _norm(entity) not in key and key not in _norm(entity)):
                name = f"{entity} {name}"
            return got(value, source, name, "column_series")

        if usable and slide_kind and key in parts:
            return named(parts[key])
        if usable and slide_kind and _kind(sname) == "segment":
            return named("segment")
        known = [(k, v) for k, v in parts.items() if v not in ("unknown", "company") and len(k) >= 3 and k != key and k in key]
        if not slide_kind and known:
            k, v = max(known, key=lambda x: len(x[0]))
            return named(v)
        if not slide_kind:
            stop = {"the", "and", "for", "business", "segment", "consolidated", "standalone", "group", "company",
                    "india", "global", "other", "others", "total", "limited", "ltd", "services", "solutions", "revenue"}
            toks = {t for t in key.split() if len(t) >= 3 and t not in stop}
            hits = [(k, v) for k, v in parts.items() if v != "company" and toks & set(k.split()) and set(k.split()) != toks]
            if hits:
                k, v = max(hits, key=lambda x: len(set(x[0].split()) & toks))
                return named(v)
        if usable and slide_kind and key not in parts:
            return named(slide_kind)
        return None

    why = _non_business(row, region, heading)
    if why:
        return none(why)
    outside = bool(_OUTSIDE.search(f"{region} {heading} {metric}")) or bool(
        re.search(r"(?i)\b(?:government|railways?|industry|market|peers?|competitors?)\b",
                  f"{row.get('entity') or ''} {row.get('series') or ''}"))
    base_text = f"{region} {heading}"
    share_ctx = bool(_SHAREHOLDER.search(f"{base_text} {metric} {row.get('qualifiers') or ''}"))
    customer_ctx = bool(_CUSTOMER.search(f"{base_text} {metric} {row.get('qualifiers') or ''}"))
    business = (not metric) or bool(re.search(r"\d", str(row.get("amount") or ""))) or bool(_ACCOUNT.search(metric))

    # An explicit metric-named part ("Segment revenue: Zinc") wins; a part merely guessed from the metric lead
    # ("Solar module capacity") comes after the row's own legend and panel.
    inferred_part = None
    if not outside:
        named_part = _metric_part(metric, parts, explicit_only=True)
        if named_part:
            kind, name = named_part
            return got(kind, "metric", name, "metric_part")
        inferred_part = _metric_part(metric, parts)

    unassigned_series = ""
    # A value takes its own chart legend (series) first, then its row/panel (entity).
    for field, source in (("series", "column"), ("entity", "row")):
        name = str(row.get(field) or "")
        if _norm(name) in ("company", "the company", "group"):
            if business:
                return got("company", source, name, "row_company_literal")
            continue
        if not name or _is_company(name, company, symbol):
            if name and _is_company(name, company, symbol) and business:
                sp = series_part(str(row.get("series") or "").strip()) if field == "entity" else None
                return sp or got("company", source, name, "row_company_name")
            continue
        if share_ctx:
            return none("shareholder or shareholding, not a business part")
        if customer_ctx:
            return none("customer, not a business part")
        if (_OUTSIDE_CATEGORY.search(name) or _OUTSIDE_EXACT.fullmatch(name)) and not _PLANT.search(name):
            return none("outside category, scenario or holder, not a business part")
        if _PLANT.search(name):
            return got("plant", source, name, "row_plant")
        if field == "entity" and not outside and _kind(name) == "segment":
            return got("segment", source, name, "row_segment_name")
        if _GENERIC_NAME.fullmatch(_norm(name)):
            return none(f"cut-off or generic word '{name[:40]}', not a business part")
        if not _usable(name, {_norm(metric)}):
            continue
        if _sister(name, company, symbol):
            return got("subsidiary", source, name, "row_subsidiary")
        if _issuer_brand(name, company, symbol):
            # A deck's own learned part wins ("Reliance Retail" is a part of Reliance, not the issuer);
            # a product card or print ad names a product brand, not the issuer; the issuer's own name is no part.
            key = _norm(name)
            if len(key.split()) > 1 and key in parts and parts[key] in ("unknown", "product", "segment", "plant", "subsidiary"):
                kind = parts[key]
                rule = "row_company_learned" if kind == "company" else "row_part_unknown" if kind == "unknown" else "row_part_known"
                return got(kind, source, name, rule)
            if outside or _PRODUCT_CARD.search(f"{region} {heading} {metric} {row.get('qualifiers') or ''}"):
                return none("issuer brand or product card, not a business part")
            if business:
                return got("company", source, name, "row_issuer_name")
            return none("issuer name, not a business part")
        key = _norm(name)
        if field == "entity":
            if not outside and key in parts:
                kind = parts[key]
                rule = "row_company_learned" if kind == "company" else "row_part_unknown" if kind == "unknown" else "row_part_known"
                return got(kind, source, name, rule)
        else:  # a chart series or column name is a part only with evidence on this slide or the deck
            sp = series_part(name, source)
            if sp:
                return sp
            unassigned_series = name
    if inferred_part and not outside:
        kind, pname = inferred_part
        return got(kind, "metric", pname, "metric_part")
    for key, kind in sorted(parts.items(), key=lambda x: -len(x[0])):
        if not outside and kind not in ("unknown", "company") and re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", _norm(region)):
            return got(kind, "table heading", key, "table_heading_part")
    for source, text in (("table heading", region), ("slide heading", heading)):
        if _PLANT.search(text):
            return got("plant", source, "", "table_heading_plant")
        if re.search(r"(?i)\bsubsidiar(?:y|ies)\b", text):
            return got("subsidiary", source, "", "table_heading_subsidiary")
    entity = str(row.get("entity") or "")
    for name, short in _SHORT_FORM.findall(f"{region} | {heading}"):
        if entity and re.search(rf"\b{short}\b", entity) and not _is_company(name := re.sub(r"^(?:About|Our|The) ", "", name.strip()), company, symbol):
            shared = set(_own(name)) & set(_own(company))
            return got("subsidiary" if shared else "unknown", "table heading", name, "short_form_part")
    name = entity or str(row.get("series") or "").strip()
    named = bool(entity and (_usable(entity, {_norm(metric)}) or len(_norm(entity).split()) > 5 and _SITE_OR_FIRM.search(entity)))
    part_keys = [key for key, kind in parts.items() if kind not in ("unknown", "company") and len(key) >= 4]
    part_heading = bool(_kind(base_text) or _PLANT.search(base_text) or _PART_TITLE.search(heading)
                        or any(re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", _norm(base_text)) for key in part_keys))
    title_market = re.search(r"(?i)\b(?:market|industry|growing|growth|opportunity|demand|outlook|customer|shareholder|competition|competitive|peer|economy)\b", heading)
    if name and not outside and _PART_TITLE.search(heading) and not title_market:
        kind = _kind(heading)
        if kind and _usable(name, {_norm(metric)}) and re.search(
                rf"(?<![a-z0-9]){re.escape(_norm(name))}(?![a-z0-9])", _norm(heading)):
            return got(kind, "slide heading", name, "slide_heading_part")
    if unassigned_series and not _issuer_brand(unassigned_series, company, symbol) and not parts.get(_norm(unassigned_series)) == "unknown":
        return none("chart series, not a business part")
    # A results statement that names no part speaks for the whole company.
    business_metric = (not metric) or bool(_ACCOUNT.search(metric) or _BUSINESS_WORD.search(metric))
    if not outside and not named and not part_heading:
        for source, text in (("table heading", region), ("slide heading", heading)):
            if _STATEMENT.search(text):
                return got("company", source, "", "statement_company")
        if business_metric and _RESULTS_SLIDE.search(heading):
            return got("company", "slide heading", "", "results_slide_company")
    if not named and not outside and _ACCOUNT.search(metric) and not _kind(base_text):
        return {"value": None, "name": "", "source": None, "reason": PROBABLY_COMPANY, "rule": None}
    reason = f"entity '{entity[:40]}' is not known to be a part or the whole" if entity else "nothing names the scope"
    return {"value": None, "name": "", "source": None, "reason": reason, "rule": None}

_BALANCE_SHEET = re.compile(r"\bbalance[\s-]?sheet|\bassets?\s*(?:and|&)\s*liabilit|\bequity\s*(?:and|&)\s*liabilit", re.I)
_CASH_FLOW = re.compile(r"\bcash[\s-]?flows?\b|\bcash (?:from|used in|generated)|\bnet cf\b|"
                        r"\boperating activities\b|\binvesting activities\b|\bfinancing activities\b", re.I)
# Balance-sheet items, shareholding, capacities, counts and dated scores are snapshots: never a duration.
_STOCK_SNAPSHOT = re.compile(
    r"(?i)\b(?:shareholding|holding\s+pattern|shares?\s+held|aum|assets?\s+under\s+management|capacity|capacities|"
    r"installed\s+capacity|book\s+value|net\s+worth|borrowings?|debts?|receivables?|inventor(?:y|ies)|"
    r"trade\s+payables?|payables?|cash\s+and\s+cash\s+equivalents?|cash\s+balance|total\s+assets|total\s+equity|"
    r"share\s+capital|reserves?|goodwill|intangible\s+assets?|capital\s+work|cwip|non[\s-]?current\s+investments?|"
    r"current\s+investments?|loans?\s+and\s+advances?|other\s+financial\s+assets?|deferred\s+tax|provisions?|"
    r"percentile|score|rating|rank|badge|number\s+of|no\.\s+of|#\s*of|count\s+of|headcount)\b")
_POINT_WORD = re.compile(
    r"(?i)\b(?:as[\s-]+(?:of|at|on)|through|since|until|up\s*to|to date|cumulative|"
    r"closing|at (?:the )?end|at (?:the )?close|inception)\b")
_DEADLINE = re.compile(
    r"(?i)\b(?:road[\s-]?map|target(?:ed)? for|planned (?:production|output)|"
    r"(?:by|till)\s+(?:(?:the )?end of\s+)?(?:(?:fy|cy|q[1-4]|h[12]|[1-4]q)\s*['’-]?\s*|20\d\d|"
    rf"{_DATE}))"
    r"|(?<![a-z])(?:(?:fy|cy)\s*['’-]?\s*\d{2,4}(?:-\d\d)?|20\d\d)(?:[ep]\b|\s*\([ep]\))")
_CALENDAR_MARK = re.compile(r"(?i)(?<![a-z])(fy|cy|fiscal(?: year)?)\s*['’-]?\s*\d{2,4}(?!\d)")
_BARE_QUARTER = re.compile(rf"(?i)\b{_PART}[\s,'’./-]*(?:20)?\d\d[eapf]?\b")
_BARE_YEAR = re.compile(r"(?i)\b(?:19|20)\d\d[eapf]?\b")
_DATED = re.compile(rf"(?i){_DATE}|\b(?:19|20)\d\d\s*[-/]\s*(?:20)?\d\d\b|\b(?:jq|sq|dq|mq)[\s'-]*\d{{2,4}}\b")


def unmarked_period(text: str | None) -> bool:
    if not text or _CALENDAR_MARK.search(text):
        return False
    if _BARE_QUARTER.search(text):
        return True
    return bool(_BARE_YEAR.search(text) and not _DATED.search(text))


def slide_calendar(text: str, year_kind: str | None) -> str | None:
    """Only an unambiguous marked period on this page can anchor a bare quarter or year."""
    marks = {"cy" if m.lower() == "cy" else "fy" for m in _CALENDAR_MARK.findall(text)}
    if marks == {"fy"}:
        return year_kind if _is_fy(year_kind) else "fy"
    return "cy" if marks == {"cy"} else None


def _row_text(row: dict, heading: str) -> str:
    return " ".join([heading, *(str(row.get(k) or "") for k in
                               ("metric", "period", "series", "region", "qualifiers", "evidence"))])


def has_time_boundary(row: dict, heading: str = "") -> bool:
    """A statement heading cannot turn an explicit point or deadline into an annual flow."""
    text = _row_text(row, heading)
    return bool(_DEADLINE.search(text) or _POINT_WORD.search(text))


# Length of a figure read from its own column or row label (24 Dec). Never for these.
_NO_LABEL_LENGTH = re.compile(r"(?i)\b(?:ttm|ltm|trailing|annuali[sz]ed|roe|roce|roa|return on|targets?|guidance|cagr|since)\b")
# The closed list of balance-sheet and order-book measures that are a point on the date. The whole label must be one
# of these (after numbering, footnote marks, brackets and entity words are taken off).
_BALANCE_LABEL = re.compile(
    r"^(?:"
    r"(?:(?:sub\s*total|total|other|segment|fixed|tangible|intangible|net|current|non\s*current|non\s*financial|"
    r"right\s*of\s*use|financial|tax|income\s*tax|deferred\s*tax)\s+)*assets?(?:\s+total)?"
    r"|contract\s+assets?"
    r"|(?:(?:sub\s*total|total|other|segment|current|non\s*current|tax|income\s*tax|lease|long\s*terms?|"
    r"short\s*terms?|financial|trade|net|deferred\s*tax)\s+)*liabilit(?:y|ies)(?:\s+and\s+provisions?)?"
    r"|contract\s+liabilit(?:y|ies)"
    r"|(?:(?:total|other)\s+)?equity(?:\s+and\s+liabilities)?"
    r"|net\s*worth|networth"
    r"|paid\s*up\s+(?:equity\s+)?share\s+capital|(?:total\s+|other\s+)?(?:equity\s+)?share\s+capital"
    r"|(?:other\s+|total\s+)?reserves?(?:\s+and\s+surplus)?"
    r"|(?:cash|bank)\s+balances?|other\s+bank\s+balances?"
    r"|cash\s+and\s+(?:bank(?:\s+balances?)?|cash\s+equivalents?|equivalents?|investments|treasury\s+investments)"
    r"|cash\s+equivalents?|cash\s+position|total\s+cash|cash"
    r"|(?:(?:net|gross|total|long\s*term|short\s*term)\s+)?(?:debt|borrowings?)|net\s+cash"
    r"|(?:trade\s+)?receivables?|(?:trade\s+)?payables?|inventor(?:y|ies)"
    r"|(?:net\s+)?working\s+capital|capital\s+employed"
    r"|goodwill|cwip|capital\s+work\s+in\s+progress|capital\s+wip|investment\s+property|right\s+of\s+use\s+assets?"
    r"|property\s+plant\s+and\s+equipment|net\s*block|intangible\s+assets?\s+under\s+development"
    r"|(?:non\s*current\s+|current\s+|treasury\s+)?investments"
    r"|investments?\s+in\s+(?:fds?|mfs?|mutual\s+funds?)"
    r"|(?:long\s*terms?\s+|short\s*terms?\s+|other\s+)?loans?(?:\s+and\s+advances?)?|loan\s+book|advances?"
    r"|(?:term\s+)?deposits?"
    r"|(?:total\s+|current\s+|non\s*current\s+|long\s*term\s+|short\s*term\s+)?provisions?"
    r"|provisions?\s+(?:current|non\s*current|long\s*term|short\s*term)|provision\s+for\s+tax(?:es)?"
    r"|(?:total\s+)?order\s*book|order\s+backlog"
    r"|government\s+grants?"
    r")$")
# A cash-flow statement, movement or adjustment never turns a balance label into a point on its date.
_BALANCE_BAD_CONTEXT = re.compile(
    r"(?i)\bcash[\s-]?flows?\b|\bcash (?:from|used in|generated)\b|\bnet cf\b|"
    r"\b(?:operating|investing|financing) activities\b|\bmovements?\b|\badjustments?\b|"
    r"\bchanges?\s+in\b|\bsources? (?:and|&) uses?\b|\bstatement of (?:cash\s+)?flows?\b")
# Targets, guidance, timeline events and future dates are not reported periods.
_TARGET_STATED = re.compile(
    r"(?i)\b(?:targets?|targeted|targeting|guidance|guidelines?|outlook|on\s+track|aspiration(?:s|al)?|"
    r"aspire[sd]?|roadmap|projected|projection|forecast(?:s|ed)?|estimates?|estimated)\b")
_TIMELINE_STATED = re.compile(
    r"(?i)\b(?:timelines?|milestones?|journeys?|history|founded|established|incorporated|inception|"
    r"since\s+(?:19|20)\d\d|commission(?:ing|ed)|commence(?:d|ment)?|likely\s+to\s+be|"
    r"to\s+be\s+(?:commissioned|operational|launched|completed)|start(?:ed|ing)?\s+period)\b")
_FUTURE_STATED_LABEL = re.compile(
    r"(?i)\b(?:(?:starts?|starting)\s+(?:in|from|on)|future|upcoming|made\s+and\s+starting|"
    r"to\s+be\s+(?:added|opened|commissioned|launched|operational|completed))\b")
_EXPECTED_STATED = re.compile(
    r"(?i)\b(?:expect(?:s|ed|ing)?|proposed|proposal|planned|planning|we\s+plan|plans?\s+to)\b")
_FORECAST_PERIOD = re.compile(
    r"(?i)\b(?:fy|cy)\s*'?\s*\d{2,4}\s*(?:\(\s*[pef]\s*\)|[pef](?![a-z&]))")
_FOREIGN_PERIOD = re.compile(
    r"(?i)(?:\b(?:period|quarter|year|date)\b[^;|]{0,30}?\bfrom\b[^;|]{0,60}?"
    r"\b(?<!table )(?<!column )(?<!chart )(?:footer|footnote|title|heading)\b|"
    r"\b(?:page|slide)\s+(?:footer|footnote|title|heading)\s+period\b)")


def _balance_key(metric: str) -> str:
    """The whole label without numbering, footnote marks, brackets and entity words."""
    s = str(metric or "").lower()
    s = re.sub(r"[\u00b9\u00b2\u00b3\u2070-\u209f*#\u2020\u2021]+", " ", s)
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[&+]", " and ", s)
    s = re.sub(r"[\u2010-\u2015/\-]", " ", s)
    s = re.sub(r"[^a-z0-9%\s.]", " ", s)
    s = re.sub(r"\b(?:consolidated|standalone|group|company)\b", " ", s)
    s = re.sub(r"^\s*\d+\s*[.)]?\s*", " ", s)
    return re.sub(r"\s+", " ", s).strip(" .")


_NON_BALANCE_LABEL = re.compile(
    r"(?i)(?:\b(?:days?|ratios?|rates?|margins?|yields?|turnovers?|returns?|per\s+share|per\s+unit|intensity)\b|"
    r"%|/\s*(?:share|ton\w*|unit\w*|day|kg|ebitda|equity|sales|revenue)\b)")


def is_balance_measure(metric: str, on_sheet: bool = False) -> bool:
    """True only when the whole label is one of the closed list of balance-sheet or order-book measures."""
    if _NON_BALANCE_LABEL.search(str(metric or "")):
        return False
    key = _balance_key(metric)
    return bool(key and _BALANCE_LABEL.fullmatch(key)) or (on_sheet and key == "investment")


def _foreign_period(row: dict) -> bool:
    return bool(_FOREIGN_PERIOD.search(str(row.get("qualifiers") or "")))


EVENT_YEAR = "event year, not a reporting period"
TARGET_REASON = "target or guidance, not a reported period"
TIMELINE_REASON = "timeline event, not a reporting period"
FUTURE_REASON = "future date, not a reported period"
FOREIGN_PERIOD_REASON = "period not from the row's own label"
_EVENT_WORDS = re.compile(r"(?i)\b(?:founded|established|incorporated|inception|launch(?:ed)?|commissioned|set up|milestones?)\b")


# The only proofs of a length or a point (24 Dec, round 4). Nothing else in this file makes either one sure.
_NOT_ONE_STATEMENT = re.compile(
    r"(?i)\b(?:bridge|walk|water[\s-]?fall|(?:price|volume)\s*/\s*mix|bonus\s+(?:issue|shares?)|(?:stock|share)\s+split|"
    r"sub[\s-]?division|record\s+date|foot[\s-]?notes?)\b|\b\d\s*:\s*\d\s+bonus\b|^\s*notes?\b|[•●▪]|:\s*[\d₹].*:\s*[\d₹]")
ONE_STATEMENT_REASON = "note, event, bridge or more than one statement"
_MOVEMENT_LINE = re.compile(r"(?i)\b(?:changes?\s+in|(?:increase|decrease)\w*|proceeds|repayments?|repaid|movements?)\b")
_CLOSING_CASH = re.compile(r"(?i)\bclosing\b.{0,40}\bcash\b|\bcash\b.{0,60}\b(?:closing|at (?:the )?(?:end|close)\b)")
_CASH_FLOW_LINE = re.compile(r"(?i)\b(?:(?:from|used in|generated from)\s+)?(?:operating|investing|financing) activities\b")
_LENGTH_TYPES = ("quarter", "half", "nine_months", "year")


def _point_proof(row: dict, heading: str, year_kind: str | None) -> bool:
    """A closed-list balance with a printed date; in a cash-flow statement only closing cash."""
    metric = str(row.get("metric") or "")
    end = row.get("period_end")
    percent = "%" in str(row.get("amount") or "") or str(row.get("unit") or "").lower() in ("%", "percent", "percentage")
    if not end or percent or _MOVEMENT_LINE.search(metric) or _OPENING_BALANCE.search(metric):
        return False
    if not any(p["end"] == end for text in (row.get("period"), row.get("series"), row.get("region"), heading)
               for p in periods(text, year_kind)):
        return False
    context = f"{row.get('region') or ''} {heading}"
    closing = bool(_CLOSING_CASH.search(metric))
    if row.get("cash_flow_table") or _CASH_FLOW.search(context):
        return closing
    if _BALANCE_BAD_CONTEXT.search(context):
        return False
    on_sheet = row.get("period_rule") in ("balance_sheet_point", "net_balance_point")
    return closing or is_balance_measure(metric, on_sheet)


def _label_length(row: dict, year_kind: str | None) -> dict | None:
    """The one period the row's own period or column label prints, when it has a length and ends on the held date."""
    end, found = row.get("period_end"), []
    for key in ("period", "series"):
        text = str(row.get(key) or "")
        got = periods(text, year_kind)
        if not got:
            continue
        pair = _comparison(text, year_kind) if len(got) == 2 else None
        one = pair or (got[0] if len(got) == 1 else None)
        if (not one or one["type"] not in _LENGTH_TYPES or one["end"] != end
                or _POINT_WORD.search(text) or _DEADLINE.search(text)):
            return None
        found.append({k: one[k] for k in ("type", "start", "end")})
    if not end or not found or any(x != found[0] for x in found):
        return None
    return found[0]


def _length_proof(row: dict, heading: str, year_kind: str | None) -> dict | None:
    """The own label prints the duration and the whole measure label is a listed flow."""
    text = " ".join(str(row.get(k) or "") for k in ("metric", "period", "series", "qualifiers"))
    if _NO_LABEL_LENGTH.search(text) or has_time_boundary(row, heading) or not is_flow_measure(row.get("metric")):
        return None
    got = _label_length(row, year_kind)
    if not got:
        return None
    if got["type"] == "year" and any(_mark_governs(t, {**row, **got}, year_kind) for t in (row.get("region"), heading)):
        return None
    for key in ("metric", "qualifiers"):
        own = re.split(r"(?i)\b(?:vs\.?|v/s|versus|over|from|compared)(?![a-z])", str(row.get(key) or ""))[0]
        if any((p["type"] or p["reason"] == _BARE_PART) and (p["type"], p["end"]) != (got["type"], got["end"])
               for p in periods(own, year_kind)):
            return None  # the row itself also names another period
    return got


def _event_year(row: dict) -> bool:
    """A bare year beside founded, launched or commissioned dates the event, not a reporting period."""
    bare = any(re.fullmatch(r"\s*'?(?:19|20)\d\d\s*", str(row.get(k) or "")) for k in ("period", "series", "amount"))
    said = " ".join(str(row.get(k) or "") for k in ("metric", "period", "series", "qualifiers"))
    return bare and bool(_EVENT_WORDS.search(said)) and not _ACCOUNT.search(str(row.get("metric") or ""))


# Round 3: a length needs positive proof that the measure runs over a period. FLOW_MEASURES is the closed list,
# chosen by hand from the most frequent labels; a doubtful label (volumes, occupancy, days, price) is left out.
# The whole cleaned label must be listed, after only the decorations in _FLOW_DECORATION are taken off.
NOT_PROVEN_REASON = "at_the_date_or_over_the_period_not_proven"
FLOW_MEASURES = tuple((
    "% ebit on sales;% ebitda on sales;% ebt on sales;actual production;add amortisation of intangibles;"
    "add depreciation amortization;add ind as 115 adjustments;add share based payment expenses;adj ebitda;"
    "adj ebitda margin;adj operational revenue;adjusted ebitda;adjusted pat;adjusted profit after tax;"
    "adjustment for non operating items;adjustments for non cash items;"
    "adjustments for non cash items other investment or financial items;administrative expenses;"
    "advertisement spend;arpu;basic eps;billing;brand contribution;brand wise sales break up;capex spent;"
    "capital distributed to shareholders;capital expenditure as % of revenue from services;cash flow;"
    "cash flow from financing activities;cash flow from investing activities;cash flow from operating activities;"
    "cash flow from operations;cash generated from operations;cash profit;castings volume;certification revenue;"
    "change in inventories of stock in trade;changes in inventories of finished goods and work in progress;"
    "changes in inventories of finished goods stock in trade and wip;changes in working capital;cogs;"
    "consumption expenses;contribution margin;contribution profit;core pat;core pat margin;corporate overheads;"
    "corporate overheads as % of revenue from services;cost of goods sold;cost of materials consumed;"
    "cost of revenue;cost of services;cross border services revenue;crude oil production;csd sales volume;"
    "currency movement;d and a;depreciation;depreciation amortization;depreciation and amortisation;"
    "depreciation and amortisation expense;depreciation and amortisation expenses;depreciation and amortization;"
    "depreciation and amortization expense;depreciation and amortization on assets;depreciation expenses;"
    "depreciation impairment and amortisation expense;diluted earnings per share;diluted eps;"
    "direct operating cost and other expenses;direct tax paid;direct taxes paid;disbursements;"
    "dividend income from subsidiaries;dividend on mutual funds;dividend paid;dlm revenue;"
    "domestic markets revenue;domestic mutual fund investor solutions revenue;earnings after tax;"
    "earnings before tax;earnings per share;earnings per share basic;earnings per share diluted;ebidta;ebit;"
    "ebit margin;ebitda;ebitda contribution;ebitda from operations;ebitda margin;ebitda per ton;ebitda ton;"
    "ebitdar;ebitdar margin;ebt;employee benefit expense;employee benefit expense excl. share based payments;"
    "employee benefit expense share based payments;employee benefit expenses;employee benefits expense;"
    "employee cost;employee costs;employee expenses;eps;esop cost;esop expenses;etr;exceptional expenses;"
    "exceptional gain;exceptional gain loss;exceptional item;exceptional item gain;exceptional items;"
    "exchange and commodity gain;exchange and commodity loss;exchange and commodity variation;exchange gain;"
    "expenses;export break up;export break up by geography;export markets revenue;export volumes;"
    "express parcel revenue;express parcel shipments;f and b raw material expenses;fcf;fcf services;"
    "fees to lemon tree hotels;ferro alloys volume;finance cost;finance costs;finance income;financial cost;"
    "financial expenses;financing activities;fixed overheads;foreign exchange gain;forex gain;forgings volume;"
    "free cash flow;free cash flow generated ii;fy 26 revenue;garment ebitda;garment revenue;"
    "geography wise revenue;gross contribution;gross margin;gross product sales;gross product sales share;"
    "gross profit;gross profit margin;gross revenue;gross sales;h. b wires volume;hcs offering revenue;"
    "hotel level ebitdar margin;hotel level ebitdar room;hotel level ebitdar room qtr;hotel network revenue;"
    "in fair value gain on treasury investments;income from operations;"
    "income tax relating to items that will not be reclassified to profit or loss;increase decrease in stock;"
    "interest and finance charges;interest dividend and misc. income;interest earned;interest expense;"
    "interest income;interest income from deposits with banks;interest on borrowings;"
    "interest on investments deposits;interest on it refunds;interest received;"
    "international and other investor solutions revenue;investment income;iron ore production;iron ore sales;"
    "iron ore sales quantity;issuer solutions revenue;items that will be reclassified to profit or loss;"
    "items that will not be reclassified to profit or loss;large deals won;less actual lease rent paid;"
    "less advertising and sales promotion;less capex;less finance income;less other expenses;less other sg and a;"
    "less taxes;license sold;management fees from fleur hotels;manpower cost;manpower expenses;"
    "manufacturing expenses;material consumption;material cost;material costs;miscellaneous expenses;"
    "mtm gain on account of foreign currency fluctuations;ncb sales volume;net addition reduction;"
    "net cash flow from operations;net cash flows generated from operating activities;"
    "net cash from financing activities;net cash from investing activities;net cash from operating activities;"
    "net cash from operating activities continuing and discontinued operations;"
    "net cash from operating activities continuing operations;net cash generated from operating activities;"
    "net change in cash;net ebitda;net ebitda margin;net ebitda post management fees;net finance cost;"
    "net finance cost breakdown;net income;net increase in cash and cash equivalents;net interest income;"
    "net new units;net profit;net profit after tax;net profit for the period;net profit margin;net revenue;"
    "net revenue from operations;net sale of services;net sale of services revenue;net sales;new clients added;"
    "new license sold;new order wins;non cash and non operating items;non cash items;non operating income;"
    "normalised ebit;normalised pat;one off exceptional item;op ebitda;operating cash flow;"
    "operating cf after wc changes;operating ebitda;operating expense;operating expenses;operating margin;"
    "operating profit;operating profit before wc changes;operating profit before working capital changes;"
    "operating revenue;operating revenues;operational ebitda;operational expenses;operational revenue;"
    "order inflow;order intake;order wins;other comprehensive income;other expense;other expenses;"
    "other expenses excl mtm gain loss on account of foreign currency fluctuations;other financial charges;"
    "other financing activities;other income;other income and export incentive revenue;"
    "other income excl gain on account of forex fluctuations;other operating expenses;other operating income;"
    "other operating revenue;other wc changes;own brands revenue by categories;pat;pat contribution;pat margin;"
    "payout to shareholders;payroll expenses;pbit;pbit margin;pbt;pbt after exceptional;"
    "pbt after exceptional items;pbt before exceptional item;pbt before exceptional items;pbt margin;"
    "personnel costs;personnel expenses;portfolio revenue;power and fuel cost;power and fuel expenses;"
    "pre provision operating profit;pricol sales;pricol sales value;proceeds from issue of shares;"
    "proceeds from sale of property plant and equipment;proceeds from short term borrowings;"
    "product category wise revenue;product category wise sales break up;product revenue;product revenue share;"
    "product wise revenue split;production volume;production volume total;production volumes;profit;"
    "profit after exceptional item and tax;profit after tax;profit after tax from continuing operations;"
    "profit after tax margin;profit before exceptional item and tax;profit before exceptional items;"
    "profit before exceptional items and tax;profit before tax;profit before tax and after exceptional;"
    "profit before tax and exceptional;profit before tax and exceptional items;profit before tax and interest;"
    "profit before tax as a % of nr;profit before tax from continuing operations;"
    "profit before tax from discontinued operations;profit before tax margin;profit for the period;"
    "profit for the period attributable to non controlling interests;"
    "profit for the period attributable to shareholders of the;profit for the period year;"
    "profit for the quarter year;profit for the year;profit from operations;"
    "profit from operations before other comprehensive income;profit from operations before other income;"
    "ptl freight revenue;purchase of stock in trade;purchases of stock in trade;r and d expenses;"
    "raw material consumed;raw material costs;realised gains on fwd contracts;"
    "reduction in depreciation and amortization expense;rents received;reported ebit margin;reported ebitda;"
    "reported eps;reported net profit;retail ebitda;retail revenue;revenue;revenue beverage sales;"
    "revenue break up;revenue break up share;revenue by business segments;revenue by business unit;"
    "revenue by currency;revenue by geography;revenue by product;revenue by specialties;revenue by vertical;"
    "revenue contribution;revenue development by region;revenue distribution;"
    "revenue domestic mutual fund investor solutions;revenue from hcs offering;revenue from operation;"
    "revenue from operations;revenue from operations share;revenue from services;revenue from services share;"
    "revenue international and other investor solutions;revenue issuer solutions;revenue mix;"
    "revenue non beverage sales;revenue share;revenue share by business unit;revenue share by geography;"
    "revenue split by business segments;revenues;reversal of old provisions;revpar;s. p. retail revenue;"
    "sales and marketing expenses;sales composition;sales mix;sales volume;sales volumes;sector wise sales;"
    "segment ebitda;segment profit;segment result;segment results;segment results % of nr;"
    "segment results as % of nr;segment results as a % of nr;segment revenue;segment revenue total;"
    "segmental revenue contribution;selling and distribution expenses;service ebitda;service ebitda % margin;"
    "services revenue;sg and a expenses;share of p l of associates and jv;share of profit from associate;"
    "share of profit of associates;share of profit of investments gain;share of total network revenue;"
    "sip inflows;spuk ebitda;spuk revenue;sssg;sub contracting expenses;supply chain services revenue;"
    "tax expense;tax expenses;tax incentives on export of merchandise;top 10% arpu;total comprehensive income;"
    "total comprehensive income attributable to non controlling interests;"
    "total comprehensive income attributable to shareholders of the;total comprehensive income for the period;"
    "total comprehensive income for the period year;total ebitda;total expenditure;total expenses;"
    "total expenses excluding depreciation amortization and finance cost;total income;"
    "total income from operations;total institutional cable sale including export contribution;"
    "total institutional sale including export;total management fees;total other comprehensive income;"
    "total other comprehensive income for the period year;total other expenses;total revenue;"
    "total revenue breakup;total revenue from continuing operations;total sales volume;total service ebitda;"
    "total tax expense;unallocable expenses;unallocable income;us business sales;"
    "value added service revenue as % of overall revenue;vehicle production;vehicle production quantity;"
    "volume produced;volume sold;wages;water sales volume;wire rod volume;yearly sales"
).split(";"))
_FLOW_SET = frozenset(FLOW_MEASURES)
_FLOW_DECORATION = re.compile(
    r"^(?:(?:consolidated|reported|adjusted|adj\.?|total)\s+)|"
    r"\s*%$|\s+(?:in\s+%|y\s*o\s*y|q\s*o\s*q|growth|margins?|per\s+(?:share|ton|tonne|unit|kg)|ton|tonne)$")
_CURRENCY_UNIT = re.compile(
    r"(?i)(?:\u20b9|\brs\b\.?|\binr\b|\busd\b)\s*(?:in\s+)?(?:crores?\b|crs?\b\.?|lakhs?\b|lacs?\b|millions?\b|mn\b|bn\b)?")
# Outlook and estimate words in the heading or column. BE and RE (budget, revised estimate) only beside a year.
_OUTLOOK_PLACE = re.compile(r"(?i)\b(?:outlook|guidance|estimates?|estimated)\b")
_BUDGET_ESTIMATE = re.compile(
    r"(?:(?:FY\s*'?\d{2}(?:\d\d)?|\d{4})(?:\s*-\s*\d{2})?\s*\(?\s*(?:BE|RE)(?![A-Za-z]))|"
    r"(?:(?<![A-Za-z])(?:BE|RE)\s*\)?\s*(?:FY\s*'?\d\d|\d{4}))")


def _flow_key(metric: str) -> str:
    return _balance_key(_CURRENCY_UNIT.sub(" ", str(metric or "")))


def is_flow_measure(metric: str) -> bool:
    """True when the whole cleaned label is a listed flow, or a margin, growth or per-unit value of one."""
    key = _flow_key(metric)
    seen = [key]
    for key in seen:
        if key in _FLOW_SET:
            return True
        for m in _FLOW_DECORATION.finditer(key):
            shorter = (key[:m.start()] + key[m.end():]).strip(" .")
            if shorter and shorter not in seen:
                seen.append(shorter)
    return False


_NOT_SUMMABLE = re.compile(r"(?i)%|\b(?:margins?|ratios?|rates?|per|mix|share|growth|contribution|eps|earnings per share|arpu|"
                           r"revpar|etr|sssg|currency movement|ebitda\s*/?\s*ton(?:ne)?|room)\b")


def is_summable(metric: str, amount: str = "") -> bool:
    """False for a ratio, margin, per-unit value or share: its length holds, its periods cannot be added or netted."""
    return not (_NOT_SUMMABLE.search(str(metric or "")) or "%" in str(amount or ""))


def _demote(row: dict, reason: str) -> None:
    row.update(period_type=None, period_start=None, period_reason=reason)
    if row.get("period_base"):
        base = json.loads(row["period_base"])
        base.update(start=None, type=None)
        row["period_base"] = json.dumps(base)


def _stated_stop(row: dict, heading: str) -> str | None:
    """Targets, timelines, future dates and periods that are not the figure's own."""
    said = " ".join(str(row.get(k) or "") for k in ("metric", "qualifiers"))
    future_said = f"{said} {row.get('amount') or ''}"
    place = " | ".join([heading, *(str(row.get(k) or "") for k in ("period", "series", "region"))])
    if _FORECAST_PERIOD.search(str(row.get("period") or "")):
        return "deadline"
    if (_TARGET_STATED.search(said) or _EXPECTED_STATED.search(f"{future_said} {row.get('period') or ''}")
            or _OUTLOOK_PLACE.search(place) or _BUDGET_ESTIMATE.search(place)):
        return TARGET_REASON
    if _TIMELINE_STATED.search(f"{future_said} {heading}"):
        return TIMELINE_REASON
    if _FUTURE_STATED_LABEL.search(future_said):
        return FUTURE_REASON
    if _foreign_period(row) or row.get("period_source") == "slide heading":
        return FOREIGN_PERIOD_REASON
    if any(_NOT_ONE_STATEMENT.search(str(row.get(k) or "")) for k in ("metric", "period", "series", "region", "amount")):
        return ONE_STATEMENT_REASON
    return None


def _limit_duration(row: dict, heading: str, year_kind: str | None = None, title_only: bool = False) -> None:
    """Decide length or point from the proofs alone; whatever an earlier step inferred is dropped."""
    had_length = row.get("period_type") in (*_LENGTH_TYPES, "month") or bool(_label_length(row, year_kind))
    stop = _stated_stop(row, heading)
    if stop:
        _demote(row, stop)
        return
    reason = row.get("period_reason") or ""
    if reason not in ("", "point or unknown", _BARE_MONTH):
        if "day range" in reason or reason == "month range without a period length":
            row["period_type"] = None
        else:
            row.update(period_type=None, period_start=None)
        if _DEADLINE.search(_row_text(row, heading)):
            row["period_reason"] = "deadline"
        return
    if _point_proof(row, heading, year_kind):
        row.update(period_type="point", period_start=None, period_reason="")
        return
    got = _length_proof(row, heading, year_kind)
    if got and not title_only:
        row.update(period_type=got["type"], period_start=got["start"], period_reason="")
        return
    if got:
        _demote(row, FOREIGN_PERIOD_REASON)
    elif _DEADLINE.search(_row_text(row, heading)):
        _demote(row, "deadline")
    elif has_time_boundary(row, heading):
        _demote(row, "point or unknown")
    else:
        _demote(row, NOT_PROVEN_REASON if had_length else "point or unknown")


def _is_snapshot_metric(metric: str, row: dict, heading: str) -> bool:
    text = f"{metric} {row.get('region') or ''} {heading} {row.get('qualifiers') or ''}"
    if _SHAREHOLDER.search(text):
        return True
    if re.search(r"(?i)\b(?:change|increase|decrease|movement|additions?|purchase|proceeds|repayment)\b", metric) and \
            re.search(r"(?i)\b(?:receivables?|payables?|inventor\w*|borrowings?|loans?|investments?|assets?|liabilit\w*)\b", metric):
        return False  # working-capital movements on a cash-flow statement are flows
    return bool(_STOCK_SNAPSHOT.search(metric))


_DURATIONS = ("year", "quarter", "half", "nine_months", "month", "span")
_SOURCE_RULES = {"row": "row_period", "column": "column_period", "table heading": "table_heading_period",
                 "slide heading": "slide_heading_period", "sentence": "sentence_period"}
_TWO_YEAR = re.compile(r"^\s*(\d{2})\s*[-–—]\s*(\d{2})\s*$")
_NET_BALANCE = re.compile(
    r"(?i)\b(?:(?:net\s+(?:debt|cash)(?!\s*(?:flow|flows|from|used|generated|in|out|change|increase|decrease|reduction|"
    r"repayment|movement|conversion|margin|/|to\b|ebitda|equity)))|(?:cash\s+and\s+cash\s+equivalents?)|(?:cash\s+balance))\b")
_OPENING_BALANCE = re.compile(r"(?i)\b(?:beginning|opening|start(?:ing)?\s+(?:of|balance)|brought\s+forward|b\/f)\b")


def _mark_governs(text, chosen: dict, year_kind=None) -> bool:
    """A quarter/half/9M/YTD mark in this text is a part-year of the chosen year, not a different year's chart."""
    s = str(text or "")
    if not _PART_MARK.search(s):
        return False
    if re.search(r"(?i)\bytd\b|\byear[\s-]?to[\s-]?date\b", s):
        years = re.findall(r"(?i)(?:fy|cy)?[\s'-]*((?:19|20)?\d{2})\b", s)
        if not years or any(str(chosen.get("end") or "")[:4].endswith(y[-2:]) for y in years):
            return True
    start, end = chosen.get("start"), chosen.get("end")
    for p in periods(s, year_kind):
        if p.get("type") in ("quarter", "half", "nine_months") and p.get("end") and end:
            if (start and start <= p["end"] <= end) or (not start and p["end"][:4] == end[:4]):
                return True
    return False
_FY_EVENT = re.compile(r"\b(?:journey|timeline|milestone|since|history|founded|established|career|award|"
                       r"regulation|product|model|cover|experience|patent|registration|certif|vision|target|goal)\b", re.I)
_PART_TITLE = re.compile(r"(?i)\b(?:segment|vertical|division|product|geograph\w*|region)[\s-]*"
                         r"(?:wise|overview|update|summary|break-?up|split|mix|portfolio|performance|highlights?)\b|"
                         r"\b(?:by|across)\s+(?:segment|product|geograph\w*|region|vertical|division)s?\b|"
                         r"^\s*(?:business\s+)?(?:segment|vertical|division)\s*[-–:]\s*")


def _two_year(text, end_month: int = 3) -> dict | None:
    """A full fiscal-year span like 17-18 or 2024-25 in a row or column."""
    m = _TWO_YEAR.match(str(text or ""))
    if not m:
        return None
    a, b = int(m[1]), int(m[2])
    a = a + 1900 if a >= 70 else a + 2000
    b = b + 1900 if b >= 70 else b + 2000
    return _result("year", _span(b, end_month, 12)) if b == a + 1 else None


def period_of(row: dict, heading: str, year_kind: str | None = None, quarterly: bool = False) -> dict:
    """Row, column, the row's own table heading, then the slide title: the first that names a period wins.

    A sentence value is read last, and only when it names exactly one period. A month or year column of a balance
    sheet is a point in time.
    """
    sources = [("row", row.get("period")), ("column", row.get("series")),
               ("table heading", row.get("region")), ("slide heading", heading)]
    bare = re.fullmatch(r"(?i)\s*(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s*",
                        str(row.get("period") or ""))
    if bare:
        col = parse_period(row.get("series"), year_kind)
        if col and col.get("type") in ("year", "year_label", "half", "quarter", "nine_months", "month") and col.get("start") and col.get("end"):
            mon = _MONTHS[bare[1].lower()[:3]]
            for yy in {int(col["start"][:4]), int(col["end"][:4])}:
                d = date(yy, mon, calendar.monthrange(yy, mon)[1])
                if date.fromisoformat(col["start"]) <= d <= date.fromisoformat(col["end"]):
                    return {**_result("month", (d.replace(day=1).isoformat(), d.isoformat())), "source": "row",
                            "rule": "row_period"}
    chosen = None
    for source, text in sources:
        got = parse_period(text, year_kind)
        if got is None and source in ("row", "column") and (
                _ACCOUNT.search(str(row.get("metric") or "")) or (source == "column" and _is_fy(year_kind))):
            got = _two_year(text, _fy_end_for_labels(year_kind))
        if got and got["type"] == "year_label" and source not in ("row", "column"):
            got = _result(None, reason="year without FY or CY")  # a bare number in a heading may not be a year
        if got:
            chosen = {**got, "source": source}
            break
    if chosen is None:
        for text in (row.get("amount"), row.get("qualifiers")):
            sentence = str(text or "")
            explicit_fy = re.search(r"(?i)\(fy\s*\d{2,4}\)", sentence)
            found = periods(text, year_kind) if len(sentence.split()) >= 4 or explicit_fy else []
            # "during the quarter ... vs Q4 FY22" names only the comparison period.
            if re.search(r"(?i)during the (?:quarter|year|period)|\bvs\b|\bvis-", str(text or "")):
                found = []
            if len(found) == 1 and (found[0]["type"] not in (None, "year_label") or found[0]["end"] and not found[0]["type"]):
                chosen = {**found[0], "source": "sentence"}
                break
    if chosen is None:
        reason = "period words not understood" if row.get("period") else "no period in row or heading"
        return {**_result(None, reason=reason), "source": None, "rule": None}
    metric = str(row.get("metric") or "")
    around = f"{row.get('region') or ''} {heading}"
    chosen["rule"] = _SOURCE_RULES.get(chosen.get("source"))
    if (chosen.get("type") == "year_label" and chosen.get("source") in ("row", "column")
            and _is_fy(year_kind) and re.fullmatch(r"\s*(?:19|20)\d\d\s*",
                                                    str(row.get("period" if chosen["source"] == "row" else "series") or ""))
            and _ACCOUNT.search(metric) and not _OUTSIDE.search(f"{around} {metric}")
            and not _FY_EVENT.search(f"{around} {metric}") and not _NOT_FY.search(f"{around} {metric}")):
        year = int(chosen["end"][:4])
        chosen = {**_result("year", _span(year, _fy_end_for_labels(year_kind), 12)), "source": chosen["source"],
                  "rule": "bare_year_fy"}
    # Stock, shareholding and counts at a date are snapshots: keep only the end date. An opening balance names
    # the start of a period that is not stated, so it stays unsettled before the snapshot rule can touch it.
    net_balance = bool(_NET_BALANCE.search(f"{metric} {row.get('region') or ''}"))
    if (net_balance and chosen.get("end") and chosen.get("type") in ("year", "year_label", "half", "quarter", "nine_months", "month", "span")
            and _OPENING_BALANCE.search(f"{metric} {row.get('region') or ''}")):
        return {**_result(None, reason="opening balance: start date not stated"), "source": chosen.get("source"), "rule": None}
    if chosen.get("end") and _is_snapshot_metric(metric, row, heading) and (
            chosen.get("type") in _DURATIONS or chosen.get("reason") == _BARE_MONTH):
        chosen.update(type="point", start=None, reason="")
        chosen["rule"] = "snapshot_point"
    if (net_balance and chosen.get("rule") != "snapshot_point" and chosen["end"]
            and chosen.get("type") in ("year", "year_label", "half", "quarter", "nine_months", "month", "span")):
        chosen.update(type="point", start=None, reason="")
        chosen["rule"] = "net_balance_point"
    flow = _CASH_FLOW.search(f"{metric} {row.get('region') or ''}") or re.search(r"(?i)\bcash[\s-]?flow\s+statement\b", heading)
    if chosen["end"] and chosen["type"] in (None, "year") and _BALANCE_SHEET.search(around) and not flow:
        chosen.update(type="point", start=None, reason="")
        chosen["rule"] = "balance_sheet_point"
    if chosen["reason"] == _BARE_MONTH:
        before = chosen.get("type")
        _month_column(chosen, row, heading, quarterly, year_kind)
        if chosen.get("type") and chosen.get("rule") in (None, "row_period", "column_period"):
            chosen["rule"] = "snapshot_point" if _is_snapshot_metric(metric, row, heading) else "month_column"
    if chosen.get("type") in ("year", "year_label"):
        governed = (row.get("period"), row.get("series"), row.get("region"), heading)
        if any(_mark_governs(t, chosen, year_kind) for t in governed):
            return {**_result(None, reason="quarter/half/9M/YTD mark is not a full year"), "source": chosen.get("source"), "rule": None}
    if not chosen.get("type") and not chosen.get("end"):
        chosen["rule"] = None
    return chosen


def _month_column(chosen: dict, row: dict, heading: str, quarterly: bool, year_kind: str | None = None) -> None:
    """Give a bare month its length where the slide says it: a price, a named period ending then, or the columns."""
    around = f"{row.get('region') or ''} {heading}"
    if re.search(r"(?i)\bstock price|\bshare price|\bmarket cap", f"{row.get('metric') or ''} {around}"):
        chosen.update(type="point", reason="")
        return
    metric = str(row.get("metric") or "")
    if re.fullmatch(r"(?i)(?:restructured (?:standard )?advances?|(?:on & off book )?aum(?: share)?|assets under management)", metric):
        chosen.update(type="point", reason="")
        return
    named = [p for p in periods(around, year_kind) if p["end"] == chosen["end"] and p["type"] in _TYPE.values()]
    if named:
        chosen.update(type=named[0]["type"], start=named[0]["start"], reason="")
        return
    ended = re.search(rf"(?i){_ENDED}", around)
    months = _LENGTH[re.split(r"[\s-]", ended[1].lower())[0]] if ended else 3 if quarterly or re.search(r"(?i)\bquarterly\b", around) else 0
    if months:
        end = date.fromisoformat(chosen["end"])
        chosen.update(type=_TYPE[months], start=_span(end.year, end.month, months)[0], reason="")


def basis_label(row: dict, heading: str) -> dict:
    """Standalone or consolidated from the row, else the headings; never from elsewhere in the deck."""
    for source, rule, text in (("row", "row_basis", row.get("basis")), ("row", "row_entity_basis", row.get("entity")),
                               ("column", "column_basis", row.get("series")),
                               ("table heading", "table_heading_basis", row.get("region")),
                               ("slide heading", "slide_heading_basis", heading)):
        got = basis_of(text)
        if got == "both":
            return {"value": None, "source": source, "reason": "both bases named", "rule": None}
        if got:
            return {"value": got, "source": source, "reason": "", "rule": rule}
    return {"value": None, "source": None, "reason": "no basis in row or heading", "rule": None}


# ---- what the whole presentation says once: reporting period, basis, money scale ----

_SCALE_WORD = r"(crores?|cr|lakhs?|lacs?|millions?|mn|billions?|bn)"
_SCALE_SAID = re.compile(rf"(?:(?:\(|\bin\b|figures in|amounts? in)\s*)(?:(?:rs\.?|inr|₹|`)\s*(?:in\s+)?)?{_SCALE_WORD}\b\.?"
                         rf"|(?:rs\.?|inr|₹)\s*(?:in\s+)?{_SCALE_WORD}\b\.?\s*(?:\)|unless)", re.I)
_SCALES = {"cr": "crore", "cro": "crore", "lak": "lakh", "lac": "lakh", "mil": "million", "mn": "million",
           "bil": "billion", "bn": "billion"}
_PREPARED = re.compile(r"basis of preparation|unless (?:otherwise )?(?:stated|mentioned|specified)|"
                       r"(?:figures|financials|numbers|results) (?:are|is|shown|presented)[^.\n]{0,40}(?:consolidated|stand[\s-]?alone)", re.I)


def _scales(text: str) -> set[str]:
    words = (m[1] or m[2] for m in _SCALE_SAID.finditer(text))
    return {_SCALES.get(w.lower()[:3], _SCALES.get(w.lower()[:2], w.lower())) for w in words}


def deck_context(pages: list[str], title: str, filed: str, year_kind=None) -> dict:
    """What the presentation states once, each with the slide it came from (0 = filing title). No default on a clash.

    pages: the text of every page in order. The reporting period comes from the filing title and slides 1 to 3, the
    basis from those and any statement of how the figures are prepared, the money scale from every declaration.
    Pass a non-March fiscal year kind (or the filed year) so the reporting period uses that year end, never March.
    """
    if isinstance(year_kind, (dict, list, tuple)):
        m = _filed_year_month(year_kind)
        year_kind = f"fy-{m:02d}" if m else None
    kind = year_kind if year_kind and (_is_fy(year_kind) or year_kind == "cy") else "fy"
    front = [(0, title)] + [(n, t) for n, t in enumerate(pages[:3], 1)]
    out: dict = {"reporting_period": None, "default_basis": None, "default_scale": None}
    day = date.fromisoformat(filed[:10]) if filed else None

    # The period the deck reports: ended before the filing, not long before it.
    ends: dict[str, dict] = {}
    for n, text in front:
        # "Q3 & 9M FY23", "Q4 & FY25": the deck reports the quarter.
        text = re.sub(r"(?i)\b(q[1-4])\s*(?:&|and)\s*(?:9\s?m|h[12]|fy)[\s,'-]*(?:fy)?[\s'-]*(\d{2,4}(?:-\d{2})?)",
                      r"\1 FY\2", text)
        for got in periods(text, kind):
            if got["type"] in _TYPE.values() and day and 0 <= (day - date.fromisoformat(got["end"])).days <= 150:
                kept = ends.get(got["end"])
                if not kept or got["start"] > kept["start"]:  # "Q3 & 9M FY23": the quarter
                    ends[got["end"]] = {**got, "slide": n}
    if len(ends) == 1:
        out["reporting_period"] = next(iter(ends.values()))

    # Basis: one basis only in the whole deck, and it is said on the front or in a preparation note.
    anywhere = {b for t in [title, *pages] for b in [basis_of(t)] if b}
    said = [(n, basis_of(t)) for n, t in front if basis_of(t)]
    for n, t in enumerate(pages, 1):
        said += [(n, basis_of(t[max(0, m.start() - 150):m.end() + 150])) for m in _PREPARED.finditer(t)]
    said = [(n, b) for n, b in said if b]
    if said and anywhere == {said[0][1]} and said[0][1] != "both" and {b for _, b in said} == {said[0][1]}:
        out["default_basis"] = {"value": said[0][1], "slide": said[0][0]}

    declared = [(n, w) for n, t in enumerate(pages, 1) for w in _scales(t)]
    if len({w for _, w in declared}) == 1:
        out["default_scale"] = {"value": declared[0][1], "slide": declared[0][0]}
    return out


_GUIDANCE = re.compile(r"\btarget(?:s|ed|ing)?\b(?!\s+audience)|\bguidance\b|\boutlook\b(?!\s+(?:mail|express|server))|\baspir(?:e|es|ed|ing|ation|ations|ational)\b|\bwill\b|"
                       r"\bplan(?:s|ned)?\b|\bexpected\b|\baim(?:s|ed|ing)?\b|\bvision\b|\broad[\s-]?map\b|"
                       r"\bby (?:(?:fy|cy)\s*'?(?:20)?\d\d|20[2-9]\d)\b", re.I)  # "by 69%" is no year
_FORECAST = re.compile(r"\bproject(?:ed|ions?)\b|\bforecast(?:s|ed)?\b|\bcagr\b|\bexpected\b|\bestimated\b|\bby (?:fy\s*'?)?20\d\d", re.I)
_ADJUSTED = re.compile(r"\badjusted\b|\badj\.|\bpro[\s-]?forma\b|\blike[\s-]for[\s-]like\b|\bnormali[sz]ed\b", re.I)


_RECLASSIFIED = re.compile(r"(?i)\bwill (?:not )?(?:be )?(?:subsequently )?re-?classified")
_FUTURE_STATED = re.compile(
    r"(?i)\b(?:announc\w*|schedul\w*|propos(?:e|ed|al)|upcoming|commissioning|to\s+be\s+(?:commissioned|operational|launched|completed)|"
    r"expected|estimated|guidance|target(?:s|ed)?|aspir\w*|plan(?:s|ned)?|forecast|vision|roadmap|goal(?:s)?|"
    r"launch\w*|commence\w*|completion|commercial\s+production|operationali[sz]\w*|mou|tie-?up|partnership|acquisition|acquired|bagged|awarded|"
    r"to\s+(?:reach|grow|achieve|expand|add|commission|complete|be))\b|"
    r"=>|&\s*beyond|\b(?:by|post|beyond)\s+(?:fy|cy)\b")
_ESTIMATE_PERIOD = re.compile(r"(?i)\b(?:fy|cy)\s*'?\d\d(?:\d\d)?(?:[epf]\b| ?\([epf]\)| e\b(?![-&]))")


def stated_future(row: dict, heading: str = "") -> bool:
    """The row itself says target, guidance, estimate or an announced date: a later period is then allowed."""
    text = " ".join(str(row.get(k) or "") for k in ("metric", "region", "entity", "series", "period", "qualifiers", "amount"))
    text = _RECLASSIFIED.sub("", f"{text} {heading or ''}")
    return bool(_DEADLINE.search(_row_text(row, heading)) or _FUTURE_STATED.search(text)
                or _GUIDANCE.search(text) or _FORECAST.search(text) or _ESTIMATE_PERIOD.search(text))


def nature_of(row: dict, heading: str, period: dict) -> dict:
    """actual, guidance (or target), projection (by others, about a market) or adjusted (or pro forma)."""
    text = " ".join(str(row.get(k) or "") for k in ("metric", "region", "entity", "series", "period", "qualifiers"))
    text = _RECLASSIFIED.sub("", f"{text} {heading}")  # "will not be reclassified to profit or loss" plans nothing
    later = bool(period.get("ends_after_filing"))
    if period.get("type") == "year_label":  # a bare year is a plan only when it is past the year of the filing
        later = later and str(period.get("end"))[:4] > str(row.get("filed") or "")[:4]
    estimate = bool(re.search(r"(?i)\b(?:fy|cy)\s*'?\d\d(?:\d\d)?(?:[epf]\b| ?\([epf]\)| e\b(?![-&]))", text))  # "FY24 P&L" is no estimate
    if _OUTSIDE.search(text) and (later or estimate or _FORECAST.search(text)):
        return {"value": "projection", "source": "row"}
    if later or estimate or _GUIDANCE.search(text):
        return {"value": "guidance", "source": "row"}
    if _ADJUSTED.search(text):
        return {"value": "adjusted", "source": "row"}
    return {"value": "actual", "source": "none said"}


# A deck-wide period or scale does not fit these: spans of years, pipelines and figures that are not money.
_NOT_ONE_PERIOD = re.compile(r"\bcagr\b|\bjourney\b|\byears?\b|\bhistory\b|\bsince\b|\bpipeline\b|\bannual(?:i[sz]ed)?\b|\blimits?\b|"
                             r"\bpro[\s-]?forma\b|\bover the\b", re.I)
_NOT_MONEY = re.compile(r"\beps\b|\bper share\b|\bratios?\b|\bmargins?\b|\bro[ce]?e\b|\bgrowth\b|\bshares?\b|\bdays\b|\btimes\b|"
                        r"\byields?\b|\bvolumes?\b|\bcounts?\b|\bnumbers?\b", re.I)
_OWN_WORDS = re.compile(r"(?i)%|\bx\b|\b(?:crores?|cr|lakhs?|lacs?|mn|million|bn|billion)\b")


def _defaults(row: dict, labels: dict, context: dict) -> None:
    """Fill only what neither the row nor its slide says, marked deck_default; scale and period only on accounts."""
    money = bool(_ACCOUNT.search(str(row.get("metric") or ""))) and labels["nature"]["value"] in ("actual", "adjusted")
    outside = bool(_OUTSIDE.search(f"{row.get('region') or ''} {row.get('heading') or ''} {row.get('metric') or ''}"))
    basis = context.get("default_basis")
    if basis and labels["basis"]["value"] is None and labels["basis"]["source"] is None and money and not outside:
        labels["basis"] = {"value": basis["value"], "source": "deck_default", "slide": basis["slide"], "reason": "",
                           "rule": "deck_default"}
    period = context.get("reporting_period")
    around = " ".join(str(row.get(k) or "") for k in ("metric", "region", "heading"))
    short = len(str(row.get("amount") or "").split()) <= 3
    if (period and money and not outside and short and not _NOT_ONE_PERIOD.search(around)
            and labels["period"]["reason"] == "no period in row or heading"):
        labels["period"] = {**period, "source": "deck_default", "reason": "", "rule": "deck_default"}
    own = str(row.get("unit") or "")
    if own:
        labels["scale"] = {"value": own, "source": "row"}
    elif (context.get("default_scale") and money and not outside and short
          and not _NOT_MONEY.search(str(row.get("metric") or "")) and not _OWN_WORDS.search(str(row.get("amount") or ""))):
        labels["scale"] = {**context["default_scale"], "source": "deck_default"}
    else:
        labels["scale"] = {"value": None, "source": None}


_CHANGE = re.compile(r"(?i)\by\s*-?\s*o\s*-?\s*y\b|\bq\s*-?\s*o\s*-?\s*q\b|\bgrowth\b|\bchange\b|\bcagr\b|\bincrease\b|"
                     r"\bdecrease\b|\bde-?growth\b|\bvs\b")


def figure_kind(row: dict, period: dict | None = None) -> str | None:
    """'growth' or 'percent' when the figure is not an amount of what the metric names, else None."""
    amount, unit = str(row.get("amount") or ""), str(row.get("unit") or "").strip().lower()
    if not (re.search(r"(?i)\d\)?\s*(?:%|bps\b|per ?cent(?:age)?\b)", amount) or unit in ("%", "percent", "percentage", "bps")):
        return None
    said = " ".join(str(row.get(k) or "") for k in ("metric", "qualifiers", "series", "unit"))
    return "growth" if (period or {}).get("base") or _CHANGE.search(said) else "percent"


_TITLE_ROW = re.compile(r"(?i)\b(?:page|slide|main) (?:title|heading)\b|^title\b")


def title_basis(rows: list[dict]) -> dict:
    """{page: basis} for slides whose title row states one basis and only one."""
    said: dict = defaultdict(set)
    for r in rows:
        if _TITLE_ROW.search(str(r.get("metric") or "")) or _TITLE_ROW.search(str(r.get("region") or "")):
            got = basis_of(f"{r.get('amount') or ''} {r.get('basis') or ''}")
            if got:
                said[r.get("page")].add(got)
    return {page: next(iter(v)) for page, v in said.items() if len(v) == 1 and v != {"both"}}


_HEADING_ROW = re.compile(r"(?i)\s*(?:(?:slide|page|footer|main) (?:title|heading)|section heading|column period)\s*$")
# A heading that states a figure about something ("Power Demand grew by 10% in FY23") is a claim and is kept: a figure
# with a unit, a currency, a grouped number, a count of named things or a movement. Dates, periods and numbering are not.
_CLAIM = re.compile(r"(?i)\d\s*(?:%|×|x\b|\+|bps\b|crores?\b|cr\b|mn\b|million|bn\b|billion|lakhs?\b|[MG]W[ph]?\b|[KM]TPA\b|[KM]LPD\b|"
                    r"MT\b|tonnes?\b|msf\b|GSM\b)|(?:₹|\bRs\.?|\bINR|US\$|\$)\s*\d|\d,\d{2}|\b(?:over|top|crossed|grew|up|down)\s+(?!(?:19|20)\d\d\b)\d|"
                    r"\b\d+(?:\s*[–-]\s*\d+)?[- ](?:(?!current\b)[a-z]+ )?(?:cities|towns|countries|states|dealerships|dealers|stores|"
                    r"outlets|branches|lenders|clients|customers|properties|verticals|formats|projects|plants|brands|employees|days|partnership|facilities|languages|commitments|minutes?)\b|"
                    r"\b\d+[- ]month tenures|\b\d+ years (?:of|young)\b|\b\d+ out (?:of )?\d+\b|\b\d+(?:st|nd|rd|th) time\b|"
                    r"(?:#|\bno\.\s*)\d+\b|\b\d+(?:\.\d+)?L\b|\b(?:legacy of|in less than|in less) \d+ years\b")
_THRESHOLD = re.compile(r"(?i)\((?:more|less|above|below|over|under|at least)\b[^)]*\)")  # "(More than 1%)" says who is listed
_SIGNATURE = re.compile(r"(?i)\b(?:digital(?:ly)?[\s-]?sign\w*|signature)\b.*\b(?:time(?:stamp|zone)?|date|stamp)\b|"
                        r"\b(?:time(?:stamp)?|date)\b.*\b(?:digital signature|digitally signed)\b|"
                        r"\b(?:time(?:stamp)?|date) of signature\b")


def set_aside(row: dict) -> str:
    """The reader check's reason why a row is no fact, else a signature stamp or a sentence standing as a measure's value."""
    why = not_a_fact(row.get("metric"), row.get("amount"))
    if why:
        return why
    metric = str(row.get("metric") or "")
    if _HEADING_ROW.match(metric) and not _CLAIM.search(_THRESHOLD.sub(" ", str(row.get("amount") or ""))):
        return "a heading, not a value"
    if _SIGNATURE.search(metric):
        return "digital signature"
    if len(str(row.get("amount") or "").split()) >= 12 and _ACCOUNT.search(metric):
        return "sentence, not a value"
    return ""


_NOTE_ROW = re.compile(r"(?i)\b(?:section|panel|sub)[\s-]?(?:heading|title|header)\b|\bsubtitle\b|\bfoot[\s-]?note\b|\bnote\b|"
                       r"\b(?:reporting )?basis\b|\b(?:chart|table) title\b")


def note_basis(rows: list[dict]) -> dict:
    """{page: basis} where a section heading or note states one basis and no row of the slide names the other."""
    said: dict = defaultdict(set)
    named: dict = defaultdict(set)
    for r in rows:
        where = f"{r.get('metric') or ''} | {r.get('region') or ''}"
        got = basis_of(" ".join(str(r.get(k) or "") for k in ("basis", "entity", "series", "region")))
        if _NOTE_ROW.search(where) and not re.search(r"(?i)\baxis\b|\btick", where):
            got = basis_of(f"{r.get('amount') or ''} {r.get('basis') or ''}") or got
            if got:
                said[r.get("page")].add(got)
        if got:
            named[r.get("page")].add(got)
    return {page: next(iter(v)) for page, v in said.items() if len(v) == 1 and v != {"both"} and named[page] <= v}


def label_row(row: dict, parts: dict[str, str] | None = None, year_kind: str | None = None,
              quarterly: bool = False, slide_basis: str | None = None,
              section_basis: str | None = None) -> dict:
    """The row's fields untouched, plus `labels`. `parts`, `year_kind`, `quarterly` and
    `slide_basis` come from the row's deck: learn_parts, learn_calendar, quarterly_pages and title_basis."""
    heading = str(row.get("heading") or "")
    region = _block_region(str(row.get("region") or ""))
    why_not_fact = _non_business(row, region, heading)
    filed = str(row.get("filed") or "")[:10]
    cleared_after = False
    if why_not_fact:
        period = {**_result(None, reason=why_not_fact), "source": None, "rule": None}
        basis = {"value": None, "source": None, "reason": why_not_fact, "rule": None}
    else:
        period = period_of(row, heading, year_kind, quarterly)
        if period["end"] and filed:
            period["ends_after_filing"] = period["end"] > filed
            business_row = (not _OUTSIDE.search(f"{region} {heading} {row.get('metric') or ''}") and (
                bool(re.search(r"\d", str(row.get("amount") or ""))) or bool(_ACCOUNT.search(str(row.get("metric") or "")))))
            if period["ends_after_filing"] and business_row and not stated_future(row, heading) and not row.get("calendar_unproven"):
                cleared_after = True
                period = {**_result(None, reason="period ends after the presentation's filing date"),
                          "source": period.get("source"), "ends_after_filing": True, "rule": None}
        basis = basis_label(row, heading)
    nature_period = {**period, "ends_after_filing": False} if cleared_after else period
    labels = {"period": period, "basis": basis, "scope": scope_of(row, heading, parts or {}),
              "nature": nature_of(row, heading, nature_period), "figure_kind": figure_kind(row, period)}
    if not why_not_fact and slide_basis and labels["basis"]["value"] is None and labels["basis"]["source"] is None:
        labels["basis"] = {"value": slide_basis, "source": "slide", "reason": "", "rule": "slide_title_basis"}
    unsaid = labels["basis"]["value"] is None and labels["basis"]["source"] is None
    _defaults(row, labels, row.get("context") or {})
    if not why_not_fact and section_basis and unsaid:  # right on 28 of 60 graded rows: a hint, never the row's basis
        labels["basis_hint"] = {"value": section_basis, "source": "section heading", "rule": "section_heading_basis"}
    return {**row, "not_a_fact": set_aside(row), "labels": labels}


ALL_RULES = (
    # period
    "row_period", "column_period", "table_heading_period", "slide_heading_period", "sentence_period",
    "bare_year_fy", "snapshot_point", "net_balance_point", "balance_sheet_point", "flow_duration",
    "month_column", "pdf_column",
    # basis
    "row_basis", "row_entity_basis", "column_basis", "table_heading_basis", "slide_heading_basis",
    "slide_title_basis", "pdf_column_basis",
    # scope
    "metric_part", "row_company_literal", "row_company_name", "row_issuer_name", "row_plant", "row_segment_name",
    "row_subsidiary", "row_learned_part", "row_company_learned", "row_part_known", "row_part_unknown",
    "column_series", "table_heading_part", "table_heading_plant",
    "table_heading_subsidiary", "short_form_part", "slide_heading_part", "statement_company",
    "results_slide_company", "printed_series", "printed_rows",
)
# A rule settles a label only when its evidence has proved itself on the judged rows (see docs/DECK_STORE.md):
# >=95% right on >=10 judged rows, or (for rules with fewer judged rows) right on 20 trial-archive rows by eye.
# Every other rule stays a hint (status "unsettled") and its label moves to the hint_ columns.
SETTLED_RULES = {
    # period
    "row_period", "month_column", "balance_sheet_point", "snapshot_point", "bare_year_fy",
    # basis
    "row_basis", "table_heading_basis",
    # scope
    "statement_company", "printed_rows", "column_series",
    "results_slide_company", "slide_heading_part",
}


def rule_status(rule) -> str:
    return "settled" if rule in SETTLED_RULES else "unsettled"


def filed_year_from_calendar(value):
    """Catalogue fiscal_calendar ("Mar", "Dec", "Sep", "Jun") -> filed-year end for learn_calendar/deck_context."""
    s = str(value or "").strip().lower()
    if not s:
        return None
    m = re.match(r"([a-z]{3,9})", s)
    month = _MONTHS.get(m[1][:3]) if m else (int(s) if re.fullmatch(r"\d{1,2}", s) and 1 <= int(s) <= 12 else None)
    if not month or month == 3:
        return None
    return {"fy_end": f"2000-{month:02d}-28"}


_EXCLUDED_PART = re.compile(
    r"(?i)\b(?:customers?|clients?|cohorts?|promoters?|shareholders?|directors?|management|"
    r"experience|employees?|staff|personnel|people|founders?|leadership|board members?|"
    r"industry|market (?:size|share|potential|opportunity|category)|addressable market|global market)\b")


def _excluded_part(row: dict, heading: str) -> bool:
    parts = [str(row.get(k) or "") for k in ("entity", "series", "metric", "qualifiers")]
    parts.append(_block_region(str(row.get("region") or "")))
    text = " ".join(parts)
    context = f"{heading} {text}"
    return any(rx.search(context) for rx in (_EXCLUDED_PART, _OUTSIDE, _SHAREHOLDER, _OUTSIDE_CATEGORY))


def part_pages(rows: list[dict]) -> dict[str, set]:
    """Independent pages naming a part under an issuer measure, indexed once per deck."""
    pages = defaultdict(set)
    for row in rows:
        metric = str(row.get("metric") or "")
        heading = str(row.get("heading") or "")
        region = _block_region(str(row.get("region") or ""))
        if (row.get("not_a_fact") or row.get("doubt") or row.get("check_result") == "unchecked"
                or not re.search(r"\d", str(row.get("amount") or ""))
                or not (_BUSINESS_WORD.search(metric) or _ACCOUNT.search(metric))
                or _excluded_part(row, heading) or _non_business(row, region, heading)):
            continue
        title = f"{region} {heading}"
        if not (_PLANT.search(title) or re.search(
                r"(?i)\b(?:segments?|verticals?|divisions?|products?|brands?|geograph\w*|regions?|countries|"
                r"country|state[\s-]?wise|domestic|exports?)\b", title)):
            continue
        for field in ("entity", "series"):
            name = str(row.get(field) or "")
            if (name and _usable(name, {_norm(metric)})
                    and not _is_company(name, row.get("company") or "", row.get("symbol") or "")):
                pages[_norm(name)].add(row["page"])
    return pages


_PERIOD_LIMIT = re.compile(
    r"(?i)\b(?:only (?:for )?(?:the )?month of|from (?:the )?(?:date of acquisition|acquisition date)|"
    r"from [^.;]{1,40}being (?:the )?acquisition date|annuali[sz]ed|exclud(?:es?|ing|ed) [^.;]{1,120}\buntil)\b")
_EXTERNAL_FIGURE = re.compile(
    r"(?i)\b(?:industry|sector(?:al)?|competition|competitors?|peers?|benchmarks?|macroeconomic|gdp|"
    r"(?:addressable|total|global|domestic|indian) market|market (?:size|growth|demand|outlook|opportunity))\b")
_STATEMENT_MONEY = re.compile(
    r"(?i)\b(?:revenues?|sales|income|expenses?|costs?|profits?|loss|ebitda|ebit|pbt|pat|interest|"
    r"tax|depreciation|amorti[sz]ation|cash|assets?|liabilities|equity|borrowings?|debt|net\s*worth|"
    r"receivables?|payables?|inventor(?:y|ies)|reserves?|share capital|investments?|capex|dividends?)\b")
_NOT_STATEMENT = re.compile(
    r"(?i)\b(?:ind[\s-]*as|ifrs|standards?|regulation|dates?|notes?|footnotes?|citations?|"
    r"ratios?|margins?|growth|per share|headings?)\b")


def period_limited(text: str) -> bool:
    normalised = re.sub(r"(?i)\bnot annuali[sz]ed\b", "", " ".join(text.split()))
    return bool(_PERIOD_LIMIT.search(normalised))


def _money_statement(row: dict, heading: str) -> bool:
    metric, region, amount, unit = (str(row.get(k) or "") for k in ("metric", "region", "amount", "unit"))
    return bool(_STATEMENT_MONEY.search(metric) and _STATEMENT.search(f"{region} {heading}")
                and not _NOT_STATEMENT.search(f"{metric} {region} {heading}")
                and not re.search(r"(?i)%|\b(?:bps|percent|times|x|days|shares|units)\b", f"{amount} {unit}")
                and re.fullmatch(r"[\s₹$()+,.\d-]+", amount) and re.search(r"\d", amount)
                and not re.fullmatch(r"\s*\d{1,4}[.-]\d{1,2}[.-]\d{2,4}\s*", amount)
                and (row.get("currency") or re.search(
                    r"(?i)₹|\$|\b(?:rs|inr|usd|crores?|cr|lakhs?|mn|million|bn|billion)\b", unit)))


# ---- whole-company statement scope proof: nothing left over on an explicit Consolidated/Standalone statement ----
# A settled scope=company label on an account line is allowed only when the proof holds on the row's
# own table: the slide title or that table's heading names an explicit Consolidated or Standalone
# profit and loss, balance sheet or cash-flow statement ("(IndAS)" / "Ind AS" is a statement word), the
# same table holds numeric core lines for that statement, and nothing is left over once the statement
# words, basis words, period, unit and the issuer's full legal name (with its usual legal endings) are
# removed from the slide title, table heading, row, column, series and qualifier. Every word in any
# script is tokenized and checked; only the short written set of layout location words below is
# allowed to be ignored, and everything else in or after the table heading is checked. Every account
# line must match a known account label as a whole; part words block everywhere except the written whole-line
# exception list (list numbering, Add:/Less: signs, formula/footnote marks ignored, &/+ = and) and dates must be
# exact month names/abbreviations, FY/CY/Q/H/9M forms or plain years. "Highlights", "Performance", "Key",
# "Annexure" and "Parameters" are neutral only on a table with an explicit basis, one issuer, matching core rows
# (revenue, EBITDA or operating profit and PAT), all labels known, and never from a chart or banner. Bare
# footnote marks and &/+ joiners stay in the shown labels; "Main", "top" and "Total" are neutral, "Other",
# "Others" and "sub" block outside the exceptions.
# Segment/subsidiary/geography names, "excluding Zenith", "pro forma", "discontinued operations" and
# "KPI" pages therefore stay unproven unless every word they use is one of the allowed proof words.
_FUNCTION_WORDS = frozenset("""
and or of the a an in on at to for from by with as is are was were be been being its it this that
these those per into over under than then both all each any not no yes also
""".split())
_BASIS_WORDS = frozenset("consolidated consolidate standalone stand alone consol".split())
_STATEMENT_WORDS = frozenset("""
profit profits loss losses pl pnl statement statements income financial financials result results
balance sheet sheets cash flow flows cashflow cashflows summary summaries comprehensive position
account accounts assets asset liabilities liability equity audited unaudited reported adjusted
actual actuals ind indas ifrs gaap igaap
""".split())
_PERIOD_WORDS = frozenset("""
fy cy fiscal year years yearly annual annually quarter quarters quarterly qtr qtrs half halves
halfyear halfyearly month months monthly date dated period periods ending ended end historical
historically prior previous current ytd qtd mtd nine six three twelve full yoy qoq hoh
january february march april may june july august september october november december
jan feb mar apr jun jul aug sep sept oct nov dec through till since between
""".split())
_UNIT_WORDS = frozenset("""
rs inr usd eur gbp jpy aed sgd aud cad chf crore crores cr crs lakh lakhs lac lacs mn mln million
millions bn bln billion billions thousand thousands k amount amounts figure figures
""".split())
_LAYOUT_WORDS = frozenset("""
table tables row rows column columns col cols panel panels page pages header headers heading headings
footer footers top bottom left right centre center corner chart charts graph graphs legend legends
title titles line lines item items scale scales axis axes tick ticks particulars particular main
section sections cell cells i ii iii iv v vi vii viii ix x xi xii xiii xiv xv
""".split())
_QUALIFIER_WORDS = frozenset("""
scale visual estimate estimates estimated approx approximate derived read computed unit
change changes growth margin margins percent percentage bps ratio ratios yoy qoq hoh
applies apply vs versus printed shows show shown calculated label labels increased decreased
surged drastically negative positive sign minus plus
""".split())
_LINE_LABEL_WORDS = frozenset("""
revenue revenues sales turnover income incomes interest total totals operating operational operation operations
net gross profit profits loss losses ebitda ebidta ebdita ebit pbt pat pbit pbdit pbidt
tax taxes taxation deferred current non controlling
expense expenses expenditure cost costs depreciation amortisation amortization
growth change margin margins ratio ratios eps earnings basic diluted per share shares
percentage percent bps comprehensive oci operating activities activity financing investing
""".split())
_GENERIC_COMPANY_WORDS = frozenset("company companies group".split())
_NEUTRAL_WORDS = frozenset({"highlights", "performance", "key", "annexure", "parameters"})
_IGNORED_LAYOUT_WORDS = frozenset("""
row rows column columns col cols cell cells section sections
""".split())
_TITLE_ALLOWED = (_FUNCTION_WORDS | _BASIS_WORDS | _STATEMENT_WORDS | _PERIOD_WORDS | _UNIT_WORDS
                  | _LAYOUT_WORDS | _LINE_LABEL_WORDS | _GENERIC_COMPANY_WORDS)
_ENTITY_ALLOWED = _TITLE_ALLOWED
_SERIES_ALLOWED = _TITLE_ALLOWED | _QUALIFIER_WORDS
_QUALIFIER_ALLOWED = _SERIES_ALLOWED | frozenset({"unit"})
_ACCOUNT_EXTRA_WORDS = frozenset("""
operations operation revenue revenues sales turnover income incomes interest total totals operating
operational operational expense expenses expenditure cost costs materials material consumed consumption
purchases purchase purchases inventory inventories stock changes change in employee employees staff
personnel benefits benefit wages wage salaries salary power fuel electricity energy royalty royalties
cess nccd marketing selling freight logistics travel rent repair maintenance administrative
administration professional legal audit insurance communication csr corporate social impairment write
off back down provisions provision exceptional prior period tax taxes taxation deferred profitability
pbt pat ebitda ebidta ebdita ebit pbit pbdit pbidt margins margin depreciation amortisation
amortization finance charges charge comprehensive oci non controlling share
eps earnings basic diluted continuing issue refund subsidy grant
dividend gains gain overheads overhead gross net nii cost opex worth working capital fund funds based fee
fees commission brokerage premium claims claim loans loan advances advance deposits deposit treasury
money warrants warrant proceeds sale repayment repayments closing opening beginning cwip property
plant equipment right use used generated investing financing activities activity tangible intangibles
intangible goodwill investments investment receivables receivable payables payable borrowings
borrowing leases lease reserves reserve surplus assets asset liabilities liability equity noncurrent
fixed block ppe less add
shareholders shareholder stockholders stockholder
direct service goods sold excise duty compressed natural gas traded trade debt securities derivative
instruments subordinated government short long term bank balance cash equivalents equivalent
development under progress work application allotment securities debentures statutory deposits
receipts payment payments interest income tax expenses total committed contingent people incl foreign
exchange differences difference option options balance balances inflow outflow increase decrease above
below adjustment adjustments raw finished inc esop fair value expected credit held holder holders
terms misc due dues outstanding msme micro small enterprise indirect construction exp consolidation
revaluation fg wip secured unsecured pending contractor component components earning including contracts
contract customers customer remeasurements remeasurement defined plans plan relating will reclassified
reclassify offs exceptional post manpower capex free roce roe bvps lt st
rupee rupees face value cogs trading ton tons mt
""".split())
_METRIC_ALLOWED = (_FUNCTION_WORDS | _BASIS_WORDS | _PERIOD_WORDS | _UNIT_WORDS | _LINE_LABEL_WORDS
                   | _STATEMENT_WORDS | _QUALIFIER_WORDS | frozenset("""
after before attributable owners owner parent interests interest
exceptional extraordinary extra ordinary less item items prior period periods dividend dividends fee
fees commission brokerage premium rental earned paid normalised normalized
""".split()))
_ACCOUNT_ALLOWED = (_METRIC_ALLOWED | _LAYOUT_WORDS | _ACCOUNT_EXTRA_WORDS | frozenset({"formulamarker"}))
_ACCOUNT_WORD_SET = ((_LINE_LABEL_WORDS | _ACCOUNT_EXTRA_WORDS
                      | frozenset({"revenue", "revenues", "sales", "turnover", "income", "incomes",
                                   "ebitda", "ebidta", "ebdita", "ebit", "pbt", "pat", "pbit", "pbdit",
                                   "pbidt", "profit", "profits", "eps"}))
                     - (_FUNCTION_WORDS | _PERIOD_WORDS | _UNIT_WORDS | _LAYOUT_WORDS | _BASIS_WORDS))
_TABLE_TAIL_ALLOWED = (_TITLE_ALLOWED | _ACCOUNT_ALLOWED) - frozenset({"formulamarker"})
_MEASURE_TOKENS = frozenset("""
revenue revenues sales turnover income incomes ebitda ebidta ebdita ebit pbt pat pbit pbdit pbidt
profit profits eps
""".split())
_LEGAL_ENDINGS = frozenset("""
limited ltd pvt private inc incorporated llp plc gmbh pte bv co company corp corporation llc
""".split())
_YEAR_NUM = r"(?:(?:19|20)\d{2}|\d{2})"
_MONTH_TOKEN = (r"(?:january|february|march|april|may|june|july|august|september|october|november|december|"
                r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)")
_PERIOD_TOKEN = re.compile(
    rf"(?i)(?:{_MONTH_TOKEN}(?:{_YEAR_NUM})?|(?:fy|cy)(?:{_YEAR_NUM})?"
    rf"|(?:q[1-4]|[1-4]q|h[12]|[12]h|9m)(?:(?:fy|cy)?(?:{_YEAR_NUM}))?)")
_NUMBER_TOKEN = re.compile(r"(?i)\d+(?:st|nd|rd|th)?")
_FORMULA_PATTERNS = (
    re.compile(r"\(\s*[A-Za-z]\s*=\s*[A-Za-z](?:\s*[+\-/*]\s*[A-Za-z])*\s*\)"),
    re.compile(r"\(\s*[A-Za-z](?:\s*[+\-/]\s*[A-Za-z])+\s*\)"),
    re.compile(r"\(\s*[A-Za-z]\s*\)"),
)
_REGION_SPLIT = re.compile(
    r"(?i)(?<=\btable)\s*,"
    r"|\s*,\s*(?=(?:row|rows|column|columns|col|cols|cell|cells)\b)"
    r"|\s*;\s*(?=(?:row|rows|column|columns|col|cols|cell|cells)\b)")
_TAIL_MARKERS = _IGNORED_LAYOUT_WORDS
_NEUTRAL_EBITDA = re.compile(
    r"^(?:(?:adjusted|reported|normalised|normalized|operating)\s+)*"
    r"(?:ebitda|ebidta|ebdita|operating\s+profit|ebit)$")
_NEUTRAL_PAT = re.compile(
    r"^(?:(?:adjusted|reported|normalised|normalized)\s+)?(?:"
    r"pat|net\s+pat|net\s+profit|"
    r"(?:net\s+)?profit(?:\s+loss)?\s+after\s+tax(?:es)?|"
    r"(?:net\s+)?profit(?:\s+loss)?\s+for\s+the\s+(?:year|period|quarter|half)(?:\s+ended)?"
    r"(?:\s+[a-z]+\s+\d{1,2}\s+\d{4})?)$")
_CHART_BANNER_WORDS = re.compile(
    r"(?i)\b(?:charts?|graphs?|plots?|axis|axes|bars?|pie|donut|bullets?|call[\s-]?outs?|banners?|"
    r"text[-\s]?box|boxes|box|paragraphs?|infographics?|tiles?|cards?|legends?|"
    r"honeycomb|hexagons?|arrows?|badges?|dashboards?)\b")


def _words(text: str) -> list[str]:
    """Every word in any script, with combining marks kept inside its word; punctuation is not a word."""
    out: list[str] = []
    cur: list[str] = []
    for ch in str(text or ""):
        if ch != "_" and (ch.isalnum() or unicodedata.category(ch).startswith("M")):
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def _normalise_words(text: str) -> str:
    """Join written forms (P&L, W-I-P, y-o-y) and label single-letter formula notation as a checked token."""
    s = str(text or "")
    s = re.sub(r"(?i)(?<![a-z0-9])p\s*(?:&|and|/)\s*l(?![a-z0-9])", " PL ", s)
    s = re.sub(r"(?i)\bw\s*[-./]\s*i\s*[-./]\s*p\b", " WIP ", s)
    s = re.sub(r"(?i)\by\s*-\s*o\s*-\s*y\b", " YoY ", s)
    s = re.sub(r"(?i)\bq\s*-\s*o\s*-\s*q\b", " QoQ ", s)
    s = re.sub(r"(?i)\bh\s*-\s*o\s*-\s*h\b", " HoH ", s)
    for rx in _FORMULA_PATTERNS:
        s = rx.sub(" formulamarker ", s)
    return s


def _region_parts(region: str) -> tuple[str, str]:
    """The table heading and the reader's location tail (never silently dropped from the proof)."""
    s = str(region or "")
    parts = _REGION_SPLIT.split(s, maxsplit=1)
    if len(parts) == 1:
        return s.strip(), ""
    return parts[0].strip(), parts[1].strip()


def _table_heading(region: str) -> str:
    """The table heading of a row's region, for grouping rows of one table."""
    return _region_parts(region)[0]


def _stmt_tokens(text: str) -> list[str]:
    return _words(_normalise_words(text))


def _issuer_stem(company: str) -> list[str]:
    toks = [t.lower() for t in _words(company)]
    while toks and toks[-1] in _LEGAL_ENDINGS:
        toks.pop()
    while toks and toks[0] == "the":
        toks.pop(0)
    return toks


def _issuer_mask(toks: list[str], company: str) -> list[bool]:
    low = [t.lower() for t in toks]
    used = [False] * len(low)
    stem = _issuer_stem(company)
    if stem:
        n = len(stem)
        i = 0
        while i <= len(low) - n:
            if not any(used[i:i + n]) and low[i:i + n] == stem:
                end = i + n
                for j in range(i, end):
                    used[j] = True
                extra = 0
                while end < len(low) and extra < 3 and low[end] in _LEGAL_ENDINGS:
                    used[end] = True
                    end += 1
                    extra += 1
                i = end
            else:
                i += 1
    return used


def _remaining_lower(text: str, company: str = "") -> list[str]:
    toks = _stmt_tokens(text)
    used = _issuer_mask(toks, company)
    return [t.lower() for t, u in zip(toks, used) if not u]


def _leftover_from_tokens(toks: list[str], company: str, parts: dict[str, str] | None,
                          allowed: frozenset[str]) -> list[str]:
    used = _issuer_mask(toks, company)
    out: list[str] = []
    seen: set[str] = set()
    for tok, gone in zip(toks, used):
        if gone:
            continue
        low = tok.lower()
        if _NUMBER_TOKEN.fullmatch(low) or _PERIOD_TOKEN.fullmatch(low) or low in allowed:
            continue
        if low not in seen:
            seen.add(low)
            out.append(tok)
    if parts:
        norm_text = " " + " ".join(t.lower() for t in toks) + " "
        for key, kind in parts.items():
            if kind != "company" and len(key) >= 3 and f" {key} " in norm_text:
                if not any(w in seen for w in key.split()):
                    out.append(key.split()[0])
    return out


def _leftover_words(text: str, company: str = "", parts: dict[str, str] | None = None,
                    allowed: frozenset[str] = _TITLE_ALLOWED) -> list[str]:
    """Words left after removing the allowed words and the issuer's full legal name (with its endings)."""
    out = _leftover_from_tokens(_stmt_tokens(text), company, parts, allowed)
    seen = {w.casefold() for w in out}
    for hit in _part_line_hits(text):
        # Tokens are already checked against the allowed set; a phrase whose words are each allowed
        # ("share of", "joint venture") still needs the phrase itself checked.
        if hit in _ACCOUNT_PART_PHRASES and hit not in seen:
            out.append(hit)
            seen.add(hit)
    return out


def _tail_leftovers(tail: str, company: str, parts: dict[str, str] | None, allowed: frozenset[str],
                    ignored: list[str]) -> list[str]:
    """Check the reader's location tail; only the short layout markers are ignored, everything else is checked."""
    toks = _stmt_tokens(tail)
    keep: list[str] = []
    for tok in toks:
        if tok.lower() in _TAIL_MARKERS:
            ignored.append(tok.lower())
        else:
            keep.append(tok)
    if keep and _account_line_exception(" ".join(keep)):
        return []
    out = _leftover_from_tokens(keep, company, parts, allowed)
    seen = {w.casefold() for w in out}
    for hit in _part_line_hits(" ".join(keep)):
        if hit not in seen:
            out.append(hit)
            seen.add(hit)
    return out


def _leftover_reason(where: str, words: list[str]) -> str:
    return f"leftover word(s) in {where}: {' '.join(words[:8])}"


def _has_basis_tokens(toks: list[str]) -> bool:
    return any(t in ("consolidated", "standalone", "consol") for t in toks) or any(
        a == "stand" and b == "alone" for a, b in zip(toks, toks[1:]))


def _statement_kinds_tokens(toks: list[str]) -> set[str]:
    kinds: set[str] = set()
    pairs = set(zip(toks, toks[1:]))
    triples = set(zip(toks, toks[1:], toks[2:]))
    if (any(t in ("pl", "pnl") for t in toks) or any(t in ("profit", "profits", "loss", "losses") for t in toks)
            or ("income", "statement") in pairs or ("statement", "of", "profit") in triples
            or ("statement", "of", "income") in triples or ("statement", "of", "comprehensive") in triples
            or ("profit", "and", "loss") in triples or ("profit", "loss") in pairs
            or ("profit", "or", "loss") in triples):
        kinds.add("pnl")
    if (("balance", "sheet") in pairs or ("financial", "position") in pairs
            or ("assets", "and", "liabilities") in triples or ("statement", "of", "assets") in triples
            or ("statement", "of", "financial") in triples):
        kinds.add("bs")
    if (any(t in ("cashflow", "cashflows") for t in toks)
            or any(a == "cash" and b in ("flow", "flows") for a, b in pairs)):
        kinds.add("cf")
    if (("financial", "results") in pairs or ("financial", "result") in pairs
            or ("financial", "statements") in pairs or ("financial", "statement") in pairs
            or any(t in ("financials", "financial") for t in toks)
            or ("results", "statement") in pairs or ("financial", "summary") in pairs
            or ("summary", "financials") in pairs or ("summary", "financial") in pairs):
        kinds.add("any")
    return kinds


def _explicit_whole_company_statement(text: str, company: str = "") -> bool:
    toks = _remaining_lower(text, company)
    return _has_basis_tokens(toks) and bool(_statement_kinds_tokens(toks))


def _without_company(text: str, company: str = "", symbol: str = "") -> str:
    """Drop the issuer's own name or ticker for the older part-indicator checks."""
    s = str(text or "")
    if company:
        s = re.sub(re.escape(company), " ", s, flags=re.I)
        bare = re.sub(r"(?i)\b(?:limited|ltd|pvt|private|inc|llp|plc|gmbh|pte|bv)\b\.?", " ", company).strip()
        if len(bare) >= 3:
            s = re.sub(re.escape(bare), " ", s, flags=re.I)
    if symbol and len(symbol) >= 3:
        s = re.sub(rf"(?i)(?<![a-z0-9]){re.escape(symbol)}(?![a-z0-9])", " ", s)
    return s


def _core_metric(metric: str) -> str:
    return _norm(re.sub(r"\([^)]*\)", " ", str(metric or "")))


_PART_SCOPE_WORDS = re.compile(
    r"(?i)\b(?:discontinu\w*|associate[sd]?|joint\s+ventures?|jvs?|minority|"
    r"excl\w*|exclud\w*|except(?:ion|ions)?|ex|share\s+of|other(?:s)?|"
    r"sub[\s-]?segments?|subsidiar(?:y|ies)|sub|"
    r"segments?|segmental|geograph\w*|regions?|region[\s-]?wise|state[\s-]?wise|"
    r"countr(?:y|ies)|domestic|international|overseas|exports?|brands?|products?|"
    r"categories|category|portfolios?|verticals?|divisions?|divisional|business\s+units?|units?|"
    r"\bsbus?\b|channels?|plants?|facilities|refiner(?:y|ies)|smelters?|factories|"
    r"works|unit[\s-]?wise|unit[\s-]+(?:[ivx]+|\d+)|business[\s-]?(?:wise|mix|units?)|"
    r"break[\s-]?down|break[\s-]?up|split|mix|composition)\b")
_ACCOUNT_PART_PHRASES = frozenset({"share of", "joint venture"})
# One written list of whole account-line exceptions to the part-word veto.
_PART_EXCEPTION_LINES = (
    # share of profit/loss lines of associates and joint ventures
    "Share of profit of associate",
    "Share of profit of associates",
    "Share of loss of associate",
    "Share of loss of associates",
    "Share of profit/(loss) of associate",
    "Share of profit/(loss) of associates",
    "Share of profit / (loss) of associates",
    "Share of net profit of associate",
    "Share of net profit of associates",
    "Share in profit of associate",
    "Share in profit of associates",
    "Share in profit/(loss) of associate",
    "Share in profit/(loss) of associates",
    "Share of profit from associate",
    "Share of profit from associates",
    "Share of loss from associate",
    "Share of loss from associates",
    "Share of profit of joint venture",
    "Share of profit of joint ventures",
    "Share of loss of joint venture",
    "Share of loss of joint ventures",
    "Share of profit/(loss) of joint venture",
    "Share of profit/(loss) of joint ventures",
    "Share of net profit of joint venture",
    "Share of net profit of joint ventures",
    "Share of profit from joint venture",
    "Share of profit from joint ventures",
    "Share of loss from joint venture",
    "Share of loss from joint ventures",
    "Share of profit of joint venture (net of tax)",
    "Share of profit of joint venture company",
    "Share of profit of associates and joint venture",
    "Share of profit of associates and joint ventures",
    "Share of loss of associates and joint venture",
    "Share of loss of associates and joint ventures",
    "Share of profit/(loss) of associates and joint ventures",
    "Share of profit/(loss) of associates and joint ventures, net",
    "Share of profit of JVs / Associates",
    "Share of profit/(loss) of JVs / Associates",
    "Share of profit / (loss) from Associate",
    "Share of profit / (loss) in associates / joint ventures (net of tax)",
    "Share of Profit / (Loss) from Associate or JV",
    "Share of Profit / Loss in Associates",
    "Share in Profit / (Loss) of JVs / Associates",
    "Add: Share in Profit / (Loss) of JVs / Associates",
    "Add: Share of Profit/(loss) from joint ventures",
    "Add: Share of Profit/ (loss) from associates",
    # minority interest and non-part account lines
    "Minority Interest",
    "Minority Interests",
    "EBITDA excluding Other Income",
    "EBITDA Excl Other Income",
    "EBITDA excluding OI",
    "EBITDA Excl OI",
    "EBITDA excluding OI & EI",
    "EBITDA Excl OI & EI",
    "EBITDA excluding Other Income & Exceptional Items",
    "Adjusted EBITDA Excluding Other Income",
    "Adjusted EBITDA Excl Other Income",
    "Other Income",
    "Other Income/(Loss)",
    "Other Expenses",
    "Other Expense",
    "Other Expenditure",
    "Other Costs",
    "Other Tax",
    "Total Other Income",
    "Total Other Expenses",
    "Total Other Operating Expenses",
    "Other Operating Income",
    "Other Operating Expense",
    "Other Operating Expenses",
    "Other Administrative Expenses",
    "Other Indirect Expenses",
    "Other Comprehensive Income",
    "Total Other Comprehensive Income",
    "Other Comprehensive Income / (Loss)",
    "Total Other Comprehensive Income / (Loss)",
    "Other Comprehensive Income (OCI)",
    "Other Comprehensive Profit / Loss",
    "Other Comprehensive Income net of taxes",
    "Other Comprehensive Income net of tax",
    "Other Comprehensive Income/(Loss) (net of tax expense)",
    "Other Equity",
    "Other Current Asset",
    "Other Current Assets",
    "Other Non-Current Asset",
    "Other Non-Current Assets",
    "Other Non Current Asset",
    "Other Non Current Assets",
    "Other Financial Asset",
    "Other Financial Assets",
    "Other Current Financial Asset",
    "Other Current Financial Assets",
    "Other Non-Current Financial Asset",
    "Other Non-Current Financial Assets",
    "Other Non Current Financial Asset",
    "Other Non Current Financial Assets",
    "Other Asset",
    "Other Assets",
    "Other Current Liability",
    "Other Current Liabilities",
    "Other Non-Current Liability",
    "Other Non-Current Liabilities",
    "Other Non Current Liability",
    "Other Non Current Liabilities",
    "Other Financial Liability",
    "Other Financial Liabilities",
    "Other Current Financial Liability",
    "Other Current Financial Liabilities",
    "Other Non-Current Financial Liability",
    "Other Non-Current Financial Liabilities",
    "Other Non Current Financial Liability",
    "Other Non Current Financial Liabilities",
    "Other Liability",
    "Other Liabilities",
    "Other Intangible Asset",
    "Other Intangible Assets",
    "Other Bank Balance",
    "Other Bank Balances",
    "Other Investment",
    "Other Investments",
    "Other Borrowing",
    "Other Borrowings",
    "Other Non-Current Borrowing",
    "Other Non-Current Borrowings",
    "Other Non Current Borrowing",
    "Other Non Current Borrowings",
    "Other Long Term Borrowing",
    "Other Long Term Borrowings",
    "Other Long-Term Borrowing",
    "Other Long-Term Borrowings",
    "Other Long Term Liability",
    "Other Long Term Liabilities",
    "Other Long-Term Liability",
    "Other Long-Term Liabilities",
    "Other Long Terms Liabilities",
    "Other Non-Financial Asset",
    "Other Non-Financial Assets",
    "Other Non Financial Asset",
    "Other Non Financial Assets",
    "Other Non-Financial Liability",
    "Other Non-Financial Liabilities",
    "Other Non Financial Liability",
    "Other Non Financial Liabilities",
    "Other Lease Liabilities",
    "Other Financial Assets Non-Current",
    "Other Financial Assets Non Current",
    "Other Financial Liabilities Non-Current",
    "Other Financial Liabilities Non Current",
    "Other Payable",
    "Other Payables",
    "Other Receivable",
    "Other Receivables",
    "Other Reserve",
    "Other Reserves",
    "Other Component of Equity",
    "Other Components of Equity",
    "Bank Balances other than Above",
    "Bank Balances other than above",
    "Total Expenses excluding Depreciation Amortization Finance Cost",
    "Total Expenses excluding Depreciation Amortization and Finance Cost",
    "Total Expenses excluding Finance Cost Depreciation",
    "Total Expenses excluding Finance Cost and Depreciation",
    "Total Expenses Excluding Finance Cost and Depreciation",
    "Employee Cost Excl ESOP",
    "Borrowings other than Debt Securities",
    "Property Plant and Equipment",
    "Property Plant and Equipment held for Sale",
    "Property Plant Equipment",
    "Plant and Equipment",
    "Plant and Machinery",
)
_FOOTNOTE_PAREN = re.compile(r"\(\s*(?:\d+|[ivxlcdm]+)\s*\)", re.I)
_LINE_ENUM = re.compile(
    r"^\s*(?:(?:\(\s*(?:i|ii|iii|iv|v|vi|vii|viii|ix|x|xi|xii|xiii|xiv|xv|[a-z]|\d+)\s*\))"
    r"|(?:(?:i|ii|iii|iv|v|vi|vii|viii|ix|x|xi|xii|xiii|xiv|xv|[a-z]|\d+)\s*[).]))\s*", re.I)
_LINE_BULLET = re.compile(r"^\s*[-–—•·]\s*")
_LINE_SIGN = re.compile(r"^\s*(?:add|less)\b\s*:?\s*", re.I)


def _line_key_words(text: str) -> tuple[str, ...]:
    """Whole-line key: layout enumeration/sign prefixes and footnote/formula marks ignored, &/+ = and."""
    s = re.sub(r"[&+]", " and ", str(text or ""))
    s = _FOOTNOTE_PAREN.sub(" ", s)
    for _ in range(4):
        prev = s
        s = _LINE_BULLET.sub("", s)
        s = _LINE_ENUM.sub("", s)
        s = _LINE_SIGN.sub("", s)
        if s == prev:
            break
    return tuple(t.lower() for t in _stmt_tokens(s) if t.lower() != "formulamarker")


_PART_EXCEPTION_KEYS = frozenset(_line_key_words(x) for x in _PART_EXCEPTION_LINES)


def _account_line_exception(text: str) -> bool:
    """Only a whole account line on the written exception list escapes the part-word veto."""
    return _line_key_words(text) in _PART_EXCEPTION_KEYS


def _part_line_hits(text: str) -> list[str]:
    """Every part word/phrase in text, including a share-of pair split by & or +."""
    s = str(text or "")
    hits = [m.group(0).lower() for m in _PART_SCOPE_WORDS.finditer(s)]
    toks = [t.lower() for t in _stmt_tokens(s)]
    for a, b in zip(toks, toks[1:]):
        if a == "share" and b == "of":
            hits.append("share of")
        elif a == "joint" and b in ("venture", "ventures"):
            hits.append("joint venture")
    return list(dict.fromkeys(hits))
_PART_METRIC = re.compile(
    r"(?i)^\s*(?:subsidiaries|subsidiary|segment(?:s|al)?|divisions?|divisional|brands?|products?|"
    r"geograph\w*|regions?|verticals?|business\s+units?|plants?|units?|channels?|categories|"
    r"jv|joint\s+venture|associates?)\b|"
    r"\b(?:by|across|wise)\s+(?:segment|product|geography|region|brand|division|unit|plant|channel|subsidiar\w*|vertical)\b|"
    r"\b(?:segment|division|brand|geography|region|plant)[\s-]+(?:wise|revenue|results?|breakdown|break-?up|mix|split)\b")
_CORE_NOT_TOTAL = re.compile(
    r"(?i)(?:%|\b(?:margins?|growth|cagr|percent|percentage|bps|per\s+share|share\s+of|"
    r"contribution|break[\s-]?up|breakdown|mix|split|ratios?|yields?|returns?|net\s+debt|eps|"
    r"cash\s+profit|cash\s+pat|working\s+capital)\b)")
_WHOLE_TOP_TOTAL = re.compile(
    r"^(?:(?:total|net|gross|operating|operational)\s+)*(?:revenues?|sales|turnover)(?:\s+from\s+operations?)?$"
    r"|^(?:(?:total|gross|operating|operational)\s+)*income(?:\s+from\s+operations?)?$"
    r"|^(?:(?:total|net)\s+)?interest\s+income$")
_WHOLE_PROFIT_TOTAL = re.compile(
    r"^(?:(?:adjusted|adj|reported|normalized|normalised|operating)\s+)*"
    r"(?:ebitda|ebidta|ebdita|ebit|pbidt|pbdit|pbt|pat|operating\s+profit|"
    r"net\s+profit(?:\s+(?:before|after)\s+tax(?:es)?)?|"
    r"(?:net\s+)?profit\s+(?:before|after)\s+(?:exceptional\s+items?\s+and\s+)?tax(?:es)?(?:\s+for\s+the\s+(?:year|period|quarter|half))?|"
    r"(?:net\s+)?profit\s+(?:loss\s+)?for\s+the\s+(?:year|period|quarter|half)(?:\s+ended)?)$")
_WHOLE_BS_TOTAL = re.compile(
    r"^(?:total\s+)?(?:assets?|liabilit(?:y|ies)|equity|net\s+worth)$"
    r"|^(?:total\s+)?(?:shareholders?|stockholders?)\s+(?:funds?|equity)$"
    r"|^(?:total\s+)?(?:liabilities\s+and\s+)?(?:(?:shareholders?|stockholders?)\s+)?equity$"
    r"|^(?:total\s+)?liabilit(?:y|ies)\s+and\s+(?:(?:shareholders?|stockholders?)\s+)?equity$"
    r"|^(?:total\s+)?equity\s+and\s+liabilit(?:y|ies)$"
    r"|^(?:total\s+)?equity\s+and\s+liabilities$"
    r"|^(?:total\s+)?(?:liabilities\s+and\s+equity)$"
    r"|^(?:total\s+)?sources?\s+of\s+funds?$"
    r"|^(?:total\s+)?application\s+of\s+funds?$")
_WHOLE_CF_TOTAL = re.compile(
    r"^(?:net\s+)?cash\s+(?:flow|flows)?\s*(?:from|used\s+in|generated\s+from|arising\s+from)?\s*"
    r"(?:operating|investing|financing)\s+activities$"
    r"|^(?:net\s+)?cash\s+(?:flow|flows)?\s+from\s+operations?$"
    r"|^(?:net\s+)?cash\s+(?:generated|used)\s+(?:from|in)\s+(?:operations?|operating\s+activities)$"
    r"|^(?:net\s+)?cash\s+(?:flow|flows)$"
    r"|^(?:net\s+)?(?:increase|decrease)\s*(?:/\s*)?(?:decrease|increase)?\s+in\s+cash"
    r"(?:\s+and\s+cash\s+equivalents?)?$"
    r"|^(?:closing|opening)\s+cash\s+and\s+cash\s+equivalents?(?:\s+at\s+(?:the\s+)?(?:end|beginning))?$"
    r"|^cash\s+and\s+cash\s+equivalents?(?:\s+at\s+(?:the\s+)?(?:end|beginning|close|opening))?"
    r"(?:\s+of\s+(?:the\s+)?(?:year|period|quarter|half))?$")


def _known_account_label_leftover(metric: str, company: str = "") -> list[str]:
    toks = _stmt_tokens(metric)
    if not toks:
        return []
    return _leftover_from_tokens(toks, company, None, _ACCOUNT_ALLOWED)


def _known_account_label_ok(metric: str, company: str = "", symbol: str = "",
                            parts: dict[str, str] | None = None) -> bool:
    m = str(metric or "").strip()
    if not m or _BAD_STMT_METRIC.search(m) or _FOOTNOTE_METRIC.search(m):
        return False
    if _explicit_whole_company_statement(m, company):
        return False
    if _account_line_exception(m):
        return True
    if _part_line_hits(m):
        return False
    if _PART_METRIC.search(m):
        return False
    if parts:
        nm = " " + _norm(m) + " "
        if any(kind != "company" and len(key) >= 3 and f" {key} " in nm for key, kind in parts.items()):
            return False
    if _metric_part(m, parts or {}, explicit_only=True) is not None:
        return False
    if _metric_name_leftover(m, company, parts) is not None:
        return False
    if _known_account_label_leftover(m, company):
        return False
    toks = _stmt_tokens(m)
    used = _issuer_mask(toks, company)
    lows = [t.lower() for t, gone in zip(toks, used) if not gone]
    return any(t in _ACCOUNT_WORD_SET for t in lows)


def _row_leftover_fields(row: dict, company: str = "", parts: dict[str, str] | None = None):
    for field, allowed in (("entity", _ENTITY_ALLOWED), ("series", _SERIES_ALLOWED),
                           ("qualifiers", _QUALIFIER_ALLOWED), ("scope_name", _ENTITY_ALLOWED),
                           ("period", _TITLE_ALLOWED | _QUALIFIER_WORDS),
                           ("basis", _TITLE_ALLOWED)):
        val = str(row.get(field) or "")
        if not val:
            continue
        left = _leftover_words(val, company, parts, allowed)
        if left:
            return field, left
    return None


def _single_issuer(rows: list[dict], company: str, symbol: str, parts: dict[str, str] | None) -> bool:
    generic = _GENERIC_COMPANY_WORDS | _BASIS_WORDS | _FUNCTION_WORDS | _PERIOD_WORDS
    for r in rows:
        if r.get("not_a_fact") or r.get("doubt"):
            continue
        if _row_leftover_fields(r, company, parts) is not None:
            return False
        for field in ("entity", "scope_name"):
            val = str(r.get(field) or "").strip()
            if not val:
                continue
            if (_is_company(val, company, symbol) or _issuer_name(val, company, symbol)
                    or _issuer_brand(val, company, symbol)):
                continue
            toks = [t.lower() for t in _stmt_tokens(val)]
            if not toks or not all(t in generic or _NUMBER_TOKEN.fullmatch(t) or _PERIOD_TOKEN.fullmatch(t)
                                   for t in toks):
                return False
    return True


def _all_labels_known(rows: list[dict], company: str, symbol: str, parts: dict[str, str] | None) -> bool:
    for r in rows:
        if r.get("not_a_fact") or r.get("doubt") or r.get("check_result") == "doubtful":
            continue
        amount = str(r.get("amount") or "")
        if not re.search(r"\d", amount):
            continue
        if not _known_account_label_ok(str(r.get("metric") or ""), company, symbol, parts):
            return False
    return True


_LAYOUT_PERIOD = re.compile(
    r"(?i)\b(?:q[1-4]\s*(?:fy|cy)?\s*(?:19|20)?\d{2}|(?:fy|cy)\s*(?:19|20)?\d{2}|"
    r"h[12]\s*(?:fy|cy)?\s*(?:19|20)?\d{2}|9m[\s-]*(?:fy|cy)?\s*(?:19|20)?\d{2})\b")
_LAYOUT_STOP = frozenset("""
inr rs rupee rupees crore crores cr crs lakh lakhs lac lacs mn mln million millions bn bln billion
billions thousand thousands k from and the with for limited ltd inc pvt private llp plc gmbh pte
bv co company corp corporation llc ind indas ifrs gaap igaap per share shares amount amounts figure
figures
""".split())


def _layout_text(text: str) -> str:
    s = str(text or "").lower().replace(",", "")
    s = re.sub(r"[^a-z0-9.]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _layout_word_probe(metric: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9]+", str(metric or "").lower()) if len(w) >= 3]
    words = [w for w in words if w not in _LAYOUT_STOP]
    if not words:
        words = re.findall(r"[a-z0-9]+", str(metric or "").lower())
    return words[:2]


def _find_amount_in_text(text: str, amount: str) -> int:
    clean = re.sub(r"[^0-9.]", "", str(amount or "").replace(",", "")).strip(".")
    if not clean:
        return -1
    m = re.search(r"(?<![0-9.])" + re.escape(clean) + r"(?![0-9])", text)
    return m.start() if m else -1


def _table_layout_evidence(rows: list[dict], page_text: str) -> bool:
    """True when the page's own text shows table rows (label before its values), not a chart/banner."""
    text = _layout_text(page_text)
    if not text:
        return False
    raw_lines = [_layout_text(line) for line in str(page_text or "").splitlines() if line.strip()]
    seen: set[tuple[str, str]] = set()
    assessed = before = same_line = 0
    labels: set[str] = set()
    for r in rows:
        if r.get("not_a_fact") or r.get("doubt") or r.get("check_result") == "doubtful":
            continue
        metric = str(r.get("metric") or "")
        amount = str(r.get("amount") or "")
        if not metric.strip() or not re.search(r"\d", amount):
            continue
        key = (re.sub(r"[^a-z0-9]+", " ", metric.lower()).strip(), amount.replace(",", "").strip())
        if key in seen:
            continue
        seen.add(key)
        label_key = re.sub(r"\([^)]*\)", " ", metric.lower())
        label_key = re.sub(r"[^a-z0-9]+", " ", label_key).strip()
        if label_key:
            labels.add(label_key)
        words = _layout_word_probe(metric)
        a_pos = _find_amount_in_text(text, amount)
        if a_pos < 0 or not words:
            continue
        lab_pos = -1
        if len(words) >= 2:
            m = re.search(r"(?<![a-z0-9])" + re.escape(" ".join(words)) + r"(?![a-z0-9])", text)
            if m:
                lab_pos = m.start()
        if lab_pos < 0:
            m = re.search(r"(?<![a-z0-9])" + re.escape(words[0]) + r"(?![a-z0-9])", text)
            if m:
                lab_pos = m.start()
        if lab_pos < 0:
            continue
        assessed += 1
        if lab_pos < a_pos:
            before += 1
        probe = " ".join(words) if len(words) >= 2 else words[0]
        if any(_find_amount_in_text(line, amount) >= 0
               and re.search(r"(?<![a-z0-9])" + re.escape(probe) + r"(?![a-z0-9])", line)
               for line in raw_lines):
            same_line += 1
    if assessed < 3 or before / assessed < 0.5:
        return False
    periods = [m.group(0).lower().replace(" ", "") for m in _LAYOUT_PERIOD.finditer(str(page_text or ""))]
    max_period_repeat = max((periods.count(p) for p in set(periods)), default=0)
    return (len(labels) >= 8 or max_period_repeat <= 2
            or (len(labels) >= 3 and max_period_repeat <= 3 and same_line >= 1))


def _table_evidence(rows: list[dict], heading: str, table_heading: str,
                    page_text: str | None = None) -> bool:
    if _CHART_BANNER_WORDS.search(f"{heading} {table_heading}"):
        return False
    for r in rows:
        if r.get("not_a_fact") or r.get("doubt"):
            continue
        blob = " ".join(str(r.get(k) or "") for k in ("region", "evidence", "qualifiers"))
        if _CHART_BANNER_WORDS.search(blob):
            return False
        if re.search(r"(?i)\bpanels?\b", blob) and "table" not in blob.casefold():
            return False
    if page_text is not None:
        return _table_layout_evidence(rows, page_text)
    return True


def whole_company_statement_proof(rows: list[dict], heading: str = "", parts: dict[str, str] | None = None,
                                  company: str = "", symbol: str = "",
                                  table_heading: str | None = None,
                                  page_text: str | None = None) -> dict:
    """Fail-closed proof of whole-company scope for one table of an explicit Consolidated/Standalone statement.

    ok is True only when (a) the slide title or this table's heading names an explicit Consolidated or
    Standalone P&L, balance sheet or cash-flow statement and no word is left over in the slide title,
    table heading or reader location tail (only layout markers may be ignored; every word in any script
    is checked), (b) this same table holds numeric core lines for that statement (revenue/total-income
    plus EBITDA/PBT/PAT/net-profit for a P&L; a total-assets/total-equity/total-liabilities line for a
    balance sheet; a net cash-flow/cash-equivalent line for a cash-flow statement), (c) no known part
    indicator appears in the slide title, table heading or any row scope field, no row in the table has
    a non-company scope value, and (d) every account line matches a known account label as a whole.
    "Highlights", "Performance", "Key", "Annexure" and "Parameters" are neutral only on a table with an explicit
    basis, one issuer, matching core rows (revenue, EBITDA or operating profit, and PAT), all labels known, and
    never a chart or banner. Part words block everywhere except whole account lines on the written exception list.
    """
    rows = list(rows or ())
    parts = parts or {}
    ignored: list[str] = []
    if table_heading is None:
        heads = {_table_heading(r.get("region") or "") for r in rows}
        table_heading = next(iter(heads)) if len(heads) == 1 else ""
    th, th_tail = _region_parts(table_heading)
    table_left = _leftover_words(th, company, parts, _TITLE_ALLOWED)
    if th_tail:
        table_left.extend(_tail_leftovers(th_tail, company, parts, _TABLE_TAIL_ALLOWED, ignored))
    seen_regions: set[str] = set()
    for r in rows:
        reg = str(r.get("region") or "")
        if not reg or reg in seen_regions:
            continue
        seen_regions.add(reg)
        _h, tail = _region_parts(reg)
        if tail:
            table_left.extend(_tail_leftovers(tail, company, parts, _TABLE_TAIL_ALLOWED, ignored))
    table_left = list(dict.fromkeys(table_left))
    table_heading = th
    head_left_all = _leftover_words(heading, company, parts, _TITLE_ALLOWED)
    head_neutral_all = [w for w in head_left_all if w.lower() in _NEUTRAL_WORDS]
    table_neutral_all = [w for w in table_left if w.lower() in _NEUTRAL_WORDS]
    neutral_present = bool(head_neutral_all or table_neutral_all)
    head_other = [w for w in head_left_all if w.lower() not in _NEUTRAL_WORDS]
    table_other = [w for w in table_left if w.lower() not in _NEUTRAL_WORDS]
    ignored_bad = [w for w in ignored if w.lower() not in _IGNORED_LAYOUT_WORDS]
    h_toks = _remaining_lower(heading, company)
    t_toks = _remaining_lower(table_heading, company)
    basis = _has_basis_tokens(h_toks) or _has_basis_tokens(t_toks)
    h_kinds = _statement_kinds_tokens(h_toks)
    t_kinds = _statement_kinds_tokens(t_toks)
    kinds = h_kinds | t_kinds
    explicit_title = bool(basis and (kinds or neutral_present))

    part_reasons: list[str] = []

    def has_part(text: str) -> bool:
        t = _without_company(text, company, symbol)
        if not t:
            return False
        if _PART_SCOPE_WORDS.search(t) or _PLANT.search(t) or _PART_TITLE.search(t) or _part_line_hits(t):
            return True
        norm_t = " " + _norm(t) + " "
        return any(kind != "company" and len(key) >= 3 and f" {key} " in norm_t
                   for key, kind in parts.items())

    for where, text in (("slide heading", heading), ("table heading", table_heading)):
        if has_part(text):
            part_reasons.append(f"{where}: {str(text or '')[:80]}")
    for r in rows:
        if r.get("not_a_fact") or r.get("doubt"):
            continue
        for field in ("entity", "series", "scope_name", "period", "basis"):
            val = str(r.get(field) or "")
            if not val:
                continue
            if field in ("entity", "scope_name") and (
                    _is_company(val, company, symbol) or _issuer_name(val, company, symbol)
                    or _issuer_brand(val, company, symbol)):
                continue
            if has_part(val):
                part_reasons.append(f"{field}: {val[:80]}")
                break
        q = str(r.get("qualifiers") or "")
        q_part = re.sub(r"(?i)\bunits?\s+(?:from|of)\b[^;]*", " ", q)
        if q_part.strip() and has_part(q_part):
            part_reasons.append(f"qualifiers: {q[:80]}")
        sv = r.get("scope_value")
        if sv and sv != "company":
            part_reasons.append(f"scope_value: {sv}")
        metric = str(r.get("metric") or "")
        if not _account_line_exception(metric):
            if _PART_METRIC.search(metric) or _metric_part(metric, parts, explicit_only=True):
                part_reasons.append(f"metric: {metric[:80]}")

    top: list[str] = []
    profit: list[str] = []
    bs_totals: list[str] = []
    cf_totals: list[str] = []
    neutral_rev: list[str] = []
    neutral_eb: list[str] = []
    neutral_pat: list[str] = []
    for r in rows:
        if r.get("not_a_fact") or r.get("doubt") or r.get("check_result") == "doubtful":
            continue
        if _row_leftover_fields(r, company, parts) is not None:
            continue
        metric = str(r.get("metric") or "")
        if not _known_account_label_ok(metric, company, symbol, parts):
            continue
        cleaned = _core_metric(metric)
        if not cleaned or _CORE_NOT_TOTAL.search(metric) or _CORE_NOT_TOTAL.search(cleaned):
            continue
        amount = str(r.get("amount") or "")
        if not re.search(r"\d", amount) or "%" in amount:
            continue
        unit = str(r.get("unit") or "")
        if re.search(r"(?i)%|\bpercent\b|\bbps\b|per\s+share|/\s*share", unit):
            continue
        if str(r.get("figure_kind") or "") in ("growth", "percent"):
            continue
        if _WHOLE_TOP_TOTAL.fullmatch(cleaned):
            top.append(metric)
            neutral_rev.append(metric)
        elif _WHOLE_PROFIT_TOTAL.fullmatch(cleaned):
            profit.append(metric)
        elif _WHOLE_BS_TOTAL.fullmatch(cleaned):
            bs_totals.append(metric)
        elif _WHOLE_CF_TOTAL.fullmatch(cleaned):
            cf_totals.append(metric)
        if _NEUTRAL_EBITDA.fullmatch(cleaned):
            neutral_eb.append(metric)
        if _NEUTRAL_PAT.fullmatch(cleaned):
            neutral_pat.append(metric)
    pnl_core = bool(top) and bool(profit)
    bs_core = bool(bs_totals)
    cf_core = bool(cf_totals)
    neutral_core = bool(neutral_rev) and bool(neutral_eb) and bool(neutral_pat)
    core_ok = (("pnl" in kinds and pnl_core) or ("bs" in kinds and bs_core) or ("cf" in kinds and cf_core)
               or ("any" in kinds and (pnl_core or bs_core or cf_core))
               or (neutral_present and neutral_core))
    part_free = not part_reasons
    single_issuer = table_evidence = None
    all_labels_known = None
    neutral_ok = False
    neutral_reason = None
    if neutral_present:
        all_labels_known = _all_labels_known(rows, company, symbol, parts)
        single_issuer = _single_issuer(rows, company, symbol, parts)
        table_evidence = _table_evidence(rows, heading, table_heading, page_text)
        neutral_ok = bool(basis and not head_other and not table_other and not ignored_bad
                          and neutral_core and all_labels_known and single_issuer and table_evidence
                          and part_free)
        title_ok = neutral_ok
        if neutral_core and not neutral_ok and not head_other and not table_other and not ignored_bad:
            if not all_labels_known:
                for r in rows:
                    if r.get("not_a_fact") or r.get("doubt") or r.get("check_result") == "doubtful":
                        continue
                    if not re.search(r"\d", str(r.get("amount") or "")):
                        continue
                    metric = str(r.get("metric") or "").strip()
                    if not _known_account_label_ok(metric, company, symbol, parts):
                        left = _known_account_label_leftover(metric, company)
                        neutral_reason = _leftover_reason("row", left or [metric or "unknown account label"])
                        break
            elif not single_issuer:
                for r in rows:
                    if r.get("not_a_fact") or r.get("doubt") or r.get("check_result") == "doubtful":
                        continue
                    row_left = _row_leftover_fields(r, company, parts)
                    if row_left is not None:
                        neutral_reason = _leftover_reason(row_left[0], row_left[1][:8])
                        break
                    for field in ("entity", "scope_name"):
                        val = str(r.get(field) or "").strip()
                        if not val or (_is_company(val, company, symbol) or _issuer_name(val, company, symbol)
                                       or _issuer_brand(val, company, symbol)):
                            continue
                        neutral_reason = _leftover_reason(field, [val[:60]])
                        break
                    if neutral_reason:
                        break
                neutral_reason = neutral_reason or "more than one issuer"
            elif not table_evidence:
                neutral_reason = "chart or banner, not a table"
            elif not part_free:
                neutral_reason = part_reasons[0] if part_reasons else "part named in table"
    else:
        title_ok = bool(explicit_title and not head_left_all and not table_left and not ignored_bad)
    if neutral_present and neutral_ok:
        head_left = head_other
        table_left_out = table_other
    else:
        head_left = head_left_all
        table_left_out = table_left
    word_reason = None
    if ignored_bad:
        word_reason = _leftover_reason("ignored", ignored_bad)
    elif head_other or table_other:
        if head_other:
            word_reason = _leftover_reason("slide title", head_other)
        else:
            word_reason = _leftover_reason("table heading", table_other)
    elif neutral_present and not neutral_ok:
        word_reason = neutral_reason or _leftover_reason("slide title", head_neutral_all or table_neutral_all)
    elif head_left:
        word_reason = _leftover_reason("slide title", head_left)
    elif table_left_out:
        word_reason = _leftover_reason("table heading", table_left_out)
    source = ("slide heading"
              if (_has_basis_tokens(h_toks) and (bool(h_kinds) or head_neutral_all))
              else "table heading")
    ok = bool(title_ok and core_ok and part_free and not ignored_bad and not head_left
              and not table_left_out and (not neutral_present or neutral_ok))
    return {"ok": ok, "title": title_ok, "core": core_ok, "part_free": part_free,
            "top": top, "profit": profit, "bs": bs_totals, "cf": cf_totals,
            "parts": part_reasons[:20], "leftover": {"slide title": head_left, "table heading": table_left_out},
            "ignored": sorted(set(ignored)),
            "word_reason": word_reason if not ok else None,
            "source": source, "kinds": sorted(kinds),
            "neutral": sorted(w.lower() for w in head_neutral_all + table_neutral_all),
            "neutral_ok": neutral_ok, "neutral_core": neutral_core,
            "all_labels_known": all_labels_known,
            "single_issuer": single_issuer, "table_evidence": table_evidence}


_STMT_LINE_WORD = re.compile(
    r"(?i)\b(?:revenues?|sales|turnover|incomes?|interest|totals?|operating|operations?|operational|expenses?|"
    r"expenditure|costs?|materials?|consum\w*|purchases?|inventor(?:y|ies)|stock|changes?\s+in|employees?|staff|"
    r"personnel|benefits?|wages?|salar\w*|power|fuel|electricity|energy|royalt\w*|cess|nccd|marketing|selling|"
    r"freight|logistics|travel|rent|repair|maintenance|administrat\w*|professional|legal|audit|insurance|"
    r"communication|csr|corporate\s+social|impairment|write[\s-]?(?:off|back|down)|provisions?|exceptional|"
    r"prior\s+period|tax|taxes|taxation|deferred|profits?|profitability|loss|losses|pbt|pat|ebitda|ebidta|ebdita|ebit|"
    r"pbit|pbdit|pbidt|margins?|depreciation|amorti[sz]ation|finance\s+(?:cost|costs|charge|charges|expense|"
    r"expenses|income)|comprehensive|oci|minority|non[\s-]?controlling|share\s+of|share\s+in|associates?|"
    r"joint\s+venture|eps|earnings?\s+per\s+share|basic|diluted|discontinued|continuing|share\s+issue|refund|"
    r"subsidy|grant|dividend|gains?|charges?|overheads?|gross\s+income|gross\s+profit|gross\s+margin|"
    r"net\s+(?:sales|revenue|revenues|income|profit|interest\s+income)|nii|cost\s+to\s+income|opex|net\s+worth|"
    r"working\s+capital|fund\s+based|fee\s+income|commission|brokerage|premium|claims?|loans?|advances?|"
    r"deposits?|treasury|provision\s+for|deferred\s+tax|current\s+tax|tax\s+expense|share\s+capital|"
    r"minority\s+interest|other\s+comprehensive|comprehensive\s+income|total\s+comprehensive|"
    r"change\s+in\s+inventor|decrease\s*/\s*\(increase\)|cash\s+profit|operating\s+profit|operating\s+income|"
    r"net\s+block|capital\s+work|fixed\s+assets?|ppe|intangibles?|goodwill|investments?|receivables?|payables?|"
    r"total\s+assets?|total\s+liabilit\w*|total\s+equity|shareholders?\s+(?:funds?|equity)|"
    r"stockholders?\s+(?:funds?|equity)|assets?\s+and\s+liabilit\w*|equity\s+and\s+liabilit\w*|"
    r"liabilit\w*\s+and\s+equity|property\s+plant|equipment|cash|equivalents?|balances?|bank|borrowings?|"
    r"leases?|liabilit(?:y|ies)|equity|reserves?|surplus|noncurrent|non[\s-]?current|money|warrants?|proceeds?|"
    r"sale|repayment|repayments|increase|decrease|closing|opening|beginning|cwip|property|equipment|"
    r"right[\s-]?(?:of|to)[\s-]?use|used|generated|investing|financing|activities|activity|tangible|"
    r"other|others|investment\s+property|less)\b")
_BAD_STMT_METRIC = re.compile(
    r"(?i)^\s*(?:[-–—•·*]|%\s*change|note\b|refer\b|amount\s+in\b|figures?\s+in\b|crore\s+of\b|including\b|incuding\b|"
    r"adjusted\s+for\b|and\s*\(|computed\s+as\b|excluding\b|due\s+to\b|as\s+per\b|basis\b)")
_FOOTNOTE_METRIC = re.compile(r"(?i)\brefer\s+note\b|\bamounting\s+to\b|\bwritten\s+back\b.*\bprovided\b")


def _metric_name_leftover(metric: str, company: str = "", parts: dict[str, str] | None = None) -> str | None:
    """A metric that puts a name before or after a measure word (revenue, EBITDA, PAT, ...)."""
    toks = _stmt_tokens(metric)
    if not toks:
        return None
    used = _issuer_mask(toks, company)
    remaining = [(t, t.lower()) for t, u in zip(toks, used) if not u]
    if not any(low in _MEASURE_TOKENS for _, low in remaining):
        return None
    for tok, low in remaining:
        if _NUMBER_TOKEN.fullmatch(low) or _PERIOD_TOKEN.fullmatch(low) or low in _ACCOUNT_ALLOWED:
            continue
        return tok
    return None


def _statement_line_metric_reason(row: dict, company: str = "", symbol: str = "",
                                  parts: dict[str, str] | None = None) -> str | None:
    """None when the row is a known account label as a whole; otherwise why it is not proved."""
    metric = str(row.get("metric") or "").strip()
    if not metric or _BAD_STMT_METRIC.search(metric) or _FOOTNOTE_METRIC.search(metric):
        return PROBABLY_COMPANY
    if _explicit_whole_company_statement(metric, company):
        return PROBABLY_COMPANY
    if _account_line_exception(metric):
        return None
    part_hits = _part_line_hits(metric)
    if part_hits:
        return _leftover_reason("row", _known_account_label_leftover(metric, company) or part_hits)
    m = re.sub(r"[*#]+$", "", metric)
    m = re.sub(r"(?<=\D)\d+$", "", m).strip()
    if parts:
        nm = " " + _norm(m) + " "
        if any(kind != "company" and len(key) >= 3 and f" {key} " in nm for key, kind in parts.items()):
            return PROBABLY_COMPANY
    if _PART_METRIC.search(m) or _metric_part(m, parts or {}, explicit_only=True) is not None:
        return PROBABLY_COMPANY
    nm = _metric_name_leftover(m, company, parts)
    if nm is not None:
        return _leftover_reason("row", [nm])
    left = _known_account_label_leftover(m, company)
    if left:
        if _STMT_LINE_WORD.search(m):
            return _leftover_reason("row", left)
        return PROBABLY_COMPANY
    if not _known_account_label_ok(m, company, symbol, parts):
        return PROBABLY_COMPANY
    return None


def _statement_line_metric(row: dict, company: str = "", symbol: str = "",
                            parts: dict[str, str] | None = None) -> bool:
    """A row that reads like a known account line as a whole, never a footnote fragment or a part name."""
    return _statement_line_metric_reason(row, company, symbol, parts) is None


def label_calendar(row: dict, year_kind: str | None, calendar_kind: str | None) -> str | None:
    """A bare quarter or year is read with its own slide's FY or CY mark, everything else with the deck's year."""
    if calendar_kind and unmarked_period(row.get("period") or row.get("series")):
        return calendar_kind
    return year_kind or calendar_kind


def apply_rule_gate(f: dict, *, calendar_kind=None, heading="", supporting_pages=None, limited=False,
                    company_proof=None, company: str = "", symbol: str = "",
                    parts: dict[str, str] | None = None, year_kind: str | None = None, title_only: bool = False) -> None:
    """Settled labels keep their columns; labels from an unproven rule move to the hint_ columns (status unsettled)."""
    if f.get("period_type") or f.get("period_end"):
        rule = f.get("period_rule")
        source = f.get("series" if f.get("period_source") == "column" else "period") or ""
        ambiguous = unmarked_period(source) and (
            not calendar_kind or (f.get("period_type") == "year_label" and _is_fy(calendar_kind)))
        # "Growth since FY23" supplies only the base. Never serve it as the current end.
        base_only = re.search(r"(?i)\bsince\b", source) and re.search(
            r"(?i)\b(?:growth|change|increase|decline|cagr)\b", str(f.get("metric") or ""))
        restriction = None
        if rule == "row_period":
            context = " ".join(str(f.get(k) or "") for k in ("metric", "region", "entity", "series"))
            if limited or period_limited(_row_text(f, heading)):
                restriction = "slide limits the reporting period"
            elif _EXTERNAL_FIGURE.search(f"{heading} {context}"):
                restriction = "external figure may use another calendar"
        if rule_status(rule) == "unsettled" or ambiguous or base_only or restriction:
            f["hint_period_type"] = f.get("period_type")
            f["hint_period_start"] = f.get("period_start")
            f["hint_period_end"] = f.get("period_end")
            f["hint_period_base"] = f.get("period_base")
            f["hint_period_rule"] = rule
            for k in ("period_type", "period_start", "period_end", "period_base", "period_source", "period_rule", "ends_after_filing"):
                f[k] = None
            f["period_status"] = "unsettled"
            f["period_reason"] = restriction or ("comparison names only the base" if base_only else
                                  "year without FY or CY" if ambiguous else f"unsettled rule: {rule}")
        else:
            f["period_status"] = "settled"
            f["period_rule"] = rule
            _limit_duration(f, heading, label_calendar(f, year_kind, calendar_kind), title_only)
    elif f.get("hint_period_type") or f.get("hint_period_end"):
        f["period_status"] = "unsettled"
    if _event_year(f) and (f.get("period_reason") or f.get("period_type") in (None, "year_label")):
        f["period_reason"] = EVENT_YEAR
    if f.get("basis_value"):
        rule = f.get("basis_rule")
        if rule_status(rule) == "unsettled" or (rule == "table_heading_basis" and not _money_statement(f, heading)):
            f["hint_basis"] = f.get("basis_value")
            f["hint_basis_rule"] = rule
            f["basis_value"] = None
            f["basis_source"] = None
            f["basis_rule"] = None
            f["basis_status"] = "unsettled"
        else:
            f["basis_status"] = "settled"
            f["basis_rule"] = rule
    elif f.get("hint_basis"):
        f["basis_status"] = "unsettled"
    if f.get("scope_value"):
        rule = f.get("scope_rule")
        company_claim = f["scope_value"] == "company"
        proof_ok = bool(company_proof.get("ok")) if isinstance(company_proof, dict) else bool(company_proof)
        if company_claim:
            row_left = _row_leftover_fields(f, company, parts)
            metric_reason = _statement_line_metric_reason(f, company, symbol, parts)
            if proof_ok and row_left is None and metric_reason is None:
                f["scope_status"] = "settled"
                f["scope_rule"] = "statement_company"
                f["scope_source"] = ((company_proof.get("source") if isinstance(company_proof, dict) else None)
                                     or "slide heading")
                f["scope_reason"] = None
                for k in ("hint_scope_value", "hint_scope_name", "hint_scope_rule"):
                    f[k] = None
            else:
                reason = None
                if row_left is not None:
                    field, words = row_left
                    reason = _leftover_reason(field, words)
                elif isinstance(company_proof, dict) and company_proof.get("word_reason"):
                    reason = company_proof["word_reason"]
                elif metric_reason and metric_reason != PROBABLY_COMPANY:
                    reason = metric_reason
                f["hint_scope_value"] = f.get("scope_value")
                f["hint_scope_name"] = f.get("scope_name")
                f["hint_scope_rule"] = rule
                f["scope_value"] = None
                f["scope_name"] = None
                f["scope_source"] = None
                f["scope_rule"] = None
                f["scope_status"] = "unsettled"
                f["scope_reason"] = reason or PROBABLY_COMPANY
        else:
            unsupported = False
            if rule in ("printed_rows", "column_series"):
                pages = (supporting_pages or {}).get(_norm(f.get("scope_name")), set())
                unsupported = len(pages - {f.get("page")}) < 2 or _excluded_part(f, heading)
            if rule_status(rule) == "unsettled" or unsupported:
                f["hint_scope_value"] = f.get("scope_value")
                f["hint_scope_name"] = f.get("scope_name")
                f["hint_scope_rule"] = rule
                f["scope_value"] = None
                f["scope_name"] = None
                f["scope_source"] = None
                f["scope_rule"] = None
                f["scope_status"] = "unsettled"
                f["scope_reason"] = ("part lacks independent issuer evidence" if unsupported
                                     else f"unsettled rule: {rule}")
            else:
                f["scope_status"] = "settled"
                f["scope_rule"] = rule
    elif f.get("scope_reason") is None:
        f["scope_status"] = None


def slide_heading(page) -> str:

    """The slide title: the largest lines in the top quarter of a pymupdf page, clearly bigger than the body text.

    Empty when the page has no text layer or no line stands out; a sentence is never a title.
    """
    lines, sizes = [], []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = " ".join(s["text"] for s in line["spans"]).strip()
            if not re.search(r"[A-Za-z]{3}|FY", text):
                continue
            size = max(s["size"] for s in line["spans"])
            sizes.append(size)
            if line["bbox"][1] < page.rect.height * 0.25 and len(text.split()) <= 14 and not re.search(r"(?<!\.)\.$", text):
                lines.append((size, line["bbox"][1], text))
    if not lines:
        return ""
    body = sorted(sizes)[len(sizes) // 2]
    biggest = max(size for size, _, _ in lines)
    if biggest < 1.2 * body and len(sizes) > 6:
        return ""
    return " ".join(t for size, _, t in sorted(lines, key=lambda x: x[1]) if size >= 0.85 * biggest)[:200]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rows", type=Path)
    ap.add_argument("out", type=Path)
    a = ap.parse_args(argv)
    with a.rows.open(encoding="utf-8") as src:
        rows = [json.loads(line) for line in src]
    decks: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        decks[str(row.get("sha") or "")].append(row)
    parts = {sha: learn_parts(deck) for sha, deck in decks.items()}
    kinds = {sha: learn_calendar(deck) for sha, deck in decks.items()}
    steps = {sha: quarterly_pages(deck) for sha, deck in decks.items()}
    titled = {sha: title_basis(deck) for sha, deck in decks.items()}
    noted = {sha: note_basis(deck) for sha, deck in decks.items()}
    with a.out.open("w", encoding="utf-8") as dst:
        for row in rows:
            sha = str(row.get("sha") or "")
            labelled = label_row(row, parts[sha], kinds[sha], row.get("page") in steps[sha], titled[sha].get(row.get("page")),
                                 noted[sha].get(row.get("page")))
            dst.write(json.dumps(labelled, ensure_ascii=False) + "\n")
    print(f"labelled {len(rows)} rows of {len(decks)} decks -> {a.out}")


if __name__ == "__main__":
    main()
