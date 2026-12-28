#!/usr/bin/env python3
"""Catalogue of held Indian investor presentations (titles and filing metadata only).

Usage:
  python -I -B reality_engine/scripts/deck_catalogue.py \
      inputs/list_msi.json inputs/list_hp.json inputs/companies.csv out/deck_catalogue.csv \
      --filed-years out/fiscal_years_not_march.csv
"""
import argparse
import collections
import csv
import datetime
import difflib
import html
import json
import os
import random
import re
import sys

MONTHS = {}
for _i, _m in enumerate(
    "january february march april may june july august september october november december".split(), 1
):
    MONTHS[_m] = _i
    MONTHS[_m[:3]] = _i

MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
DATE_RE = re.compile(
    r"(?:(?P<d1>\d{1,2})(?:st|nd|rd|th)?[\s-]+(?P<m1>" + MON + r")\.?[\s,-]+(?P<y1>(?:19|20)\d{2}|\d{2})(?!\d))"
    r"|(?:(?P<m2>" + MON + r")\.?[\s,-]+(?P<d2>\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(?P<y2>(?:19|20)\d{2})(?!\d))"
    r"|(?:(?P<m3>" + MON + r")\.?[\s,-]+(?P<y3>(?:19|20)\d{2})(?!\d))"
    r"|(?:(?P<d4>\d{1,2})[./-](?P<m4>\d{1,2})[./-](?P<y4>(?:19|20)\d{2})(?!\d))",
    re.I,
)
FY_RE = re.compile(
    r"(?<![a-z])(?:fy|f\.y\.?|financial\s+year|f\.?)\s*['\u2019]{0,2}\s*[:\-]?\s*"
    r"(?P<a>(?:19|20)\d{2}|(?:[23]\d){2}|\d{2})"
    r"(?:(?P<sep>\s*[-/]\s*|\s+)(?P<b>(?:19|20)?\d{2}))?(?!\d)",
    re.I,
)
FY_RANGE_RE = re.compile(r"(?<![\d.])((?:19|20)\d{2})\s*[-/]\s*((?:19|20)\d{2}|\d{2})(?!\d)")
QYR_RE = re.compile(r"(?<=q[1-4])((?:19|20)\d{2})\s*[-/]\s*((?:19|20)\d{2}|\d{2})(?!\d)", re.I)
CY_RE = re.compile(r"(?<![a-z])(?:cy|calendar\s+year)\s*[:\-]?\s*((?:19|20)\d{2}|\d{2})(?!\d)", re.I)
Q_RE = re.compile(
    r"(?<![a-z0-9])q\s*[:\-]?\s*([1-4])(?=(?:19|20)\d{2}|[^0-9]|$)"
    r"|(?<![a-z0-9])([1-4])\s*(?:st|nd|rd|th)\s*(?:quarter|qtr)\b"
    r"|\bquarter\s*[:\-]\s*([1-4])\b"
    r"|\b(?:first|second|third|fourth)\s+quarter\b"
    r"|\bqtr\s*[:\.\-]?\s*([1-4])\b",
    re.I,
)
QW = {"first": 1, "second": 2, "third": 3, "fourth": 4}
PERIOD_END_RE = re.compile(
    r"(?:quarter|qtr|period|year|half\s*year|nine\s*months?|financial\s+year)[^;]{0,45}?"
    r"(?:ended|ending|end(?:ed)?\s+on)\s*(?:on)?\s*[:\-]?\s*",
    re.I,
)

NOT_RX = re.compile(r"\btranscripts?\b|newspaper|news\s+paper", re.I)
REC_RX = re.compile(r"\brecording\b|\baudio\s+and\s+video\b|youtube|youtu\.be|\bweb\s*link\b", re.I)
PR_RX = re.compile(r"\bpress\s+release\b", re.I)
NOTICE_RX = re.compile(r"\bintimation\b|\bintimate\b|\bschedule\b|\bnotice\b|\bwebinar\b", re.I)
CALL_RX = re.compile(r"\bcall\b|\bmeet(?:ing)?s?\b|\bconference\b|\broad\s?show\b|\bone[\s-]?on[\s-]?one\b", re.I)
PRES_RX = re.compile(r"presentation|presenation|\bppt\b|\bdeck\b|\bslides?\b", re.I)
RES_RX = re.compile(
    r"\bresults?\b|\bearnings?\b|\bearrings?\b|\bfinancial\s+results?\b|\bunaudited\b|\bun-audited\b"
    r"|\baudited\b|\bquarter(?:ly)?\b|\bq[\s\-]?[1-4](?=(?:19|20)\d{2}|[^0-9]|$)|\bhalf[\s-]?year\b"
    r"|\bnine\s+months?\b|\b9m(?=fy|[^a-z0-9]|$)|\bh1(?=fy|[^a-z0-9]|$)"
    r"|\bperiod\s+ended\b|\byear\s+ended\b|\bperformance\b|\bhighlights?\b|\bkpi\b|\bfact\s*sheet\b"
    r"|\bfinancial\s+performance\b|\bresults?\s+presentation\b|\bq[\s\-]?[1-4]\s*fy",
    re.I,
)
PROFILE_RX = re.compile(
    r"\bcorporate\s+presentation\b|\bcompany\s+profile\b|\bcorporate\s+profile\b|\bannual\s+report\b"
    r"|\bannual\s+general\s+meeting\b|\bagm\b|\bgeneral\s+presentation\b|\banalyst\s+day\b|\binvestor\s+day\b",
    re.I,
)
CONF_RX = re.compile(
    r"\bconference\b|\bconference\s+call\b|\bconcall\b|\broad\s?show\b|\bnon[\s-]?deal\b|\bndr\b"
    r"|\binvestor[s]?'?\s+meet|\banalyst[s]?'?\s*(?:/|&|and)?\s*(?:investor[s]?)?\s+meet"
    r"|\binvestor[s]?'?\s*(?:/|&|and)\s*analyst[s]?'?\s+meet"
    r"|\banalyst[s]?'?\s*(?:/|&|and)\s*(?:institutional\s+)?investor[s]?'?\s+meet"
    r"|\binstitutional\s+investor[s]?\b|\bone[\s-]?on[\s-]?one\b|\bsummit\b|\bforum\b|\bwebinar\b"
    r"|\bparticipat(?:e|ing|ion)\b|\binteractions?\b[^.]{0,40}\bscheduled\b"
    r"|\bscheduled\b[^.]{0,40}\binteractions?\b",
    re.I,
)
REV_RX = re.compile(
    r"\brevis(?:ed|ion|e)\b|\bcorrigend(?:um|a)\b|\bcorrect(?:ed|ion)\b|\bupdated\b|\bupdation\b"
    r"|\bsupers(?:ed|ession)\b|\bre[\s-]?submi|\bre[\s-]?upload|\bre[\s-]?intimation\b|\bfinal\b",
    re.I,
)
STOPWORDS = {
    "the", "a", "an", "of", "for", "to", "and", "in", "on", "as", "per", "please", "find", "attached",
    "enclosed", "herewith", "hereby", "submission", "submitting", "submit", "copy", "company", "limited",
    "ltd", "announcement", "under", "regulation", "lodr", "sebi", "listing", "obligations", "disclosure",
    "requirements", "regulations", "2015", "30", "pursuant", "read", "with", "part", "schedule", "iii", "reg",
}

KINDS = ("results_presentation", "conference_or_roadshow", "company_profile", "not_presentation", "unclear")
FIELDS = [
    "order", "sha256", "isin", "isin_filed", "company_name", "sector", "known_at", "exchange", "symbol",
    "quarter", "quarter_source", "quarter_certain", "fiscal_calendar", "group", "duplicate", "replaces",
    "kind", "title",
]

CY_TOKEN_RE = re.compile(r"(?<![a-z])cy(?:\s*(?:20)?\d{2})?(?![a-z0-9])|calendar\s+year", re.I)
NINE_MONTHS_END_RE = re.compile(r"(?:nine[\s-]*months?|\b9m)\s+ended\s+", re.I)
HALF_YEAR_END_RE = re.compile(r"(?:half(?:\s+financial)?[\s-]*year|six[\s-]*months?)\s+ended\s+", re.I)
AMBIG_CAL_RE = re.compile(r"\bquarter\s+year\s+ended\b", re.I)
REPLACE_RX = re.compile(r"\b(?:revised|corrected|correction|corrigendum|corrigenda|updated)\b", re.I)
MONTH_RANGE_RE = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?"
    r"|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s*,?\s*(?:19|20)\d{2}"
    r"\s*(?:to|till|until|through)\s*"
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?"
    r"|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
    re.I,
)

# Duplicate guard: unit/currency, language and named organisation/brand words.
CUR_PATTERNS = [
    (r"\bus\s+dollars?\b|\busd\b|us\$|\bdollars?\b", "usd"),
    (r"\bindian\s+rupees?\b|\binr\b|\brupees?\b|\brs\.?(?![a-z])\b|\u20b9", "inr"),
    (r"\beuros?\b|\beur\b", "eur"), (r"\bpounds?\b|\bgbp\b", "gbp"),
    (r"\byen\b|\bjpy\b", "jpy"), (r"\byuan\b|\brmb\b|\bcny\b", "cny"),
    (r"(?:\bin\s*|\(\s*in\s*|\b(?:usd|inr|rs\.?|us\$|eur|gbp)\s+)(?:millions?|mn)\b", "mn"),
    (r"(?:\bin\s*|\(\s*in\s*|\b(?:usd|inr|rs\.?|us\$|eur|gbp)\s+)(?:billions?|bn)\b", "bn"),
    (r"(?:\bin\s*|\(\s*in\s*|\b(?:usd|inr|rs\.?|us\$|eur|gbp)\s+)crores?\b", "crore"),
    (r"(?:\bin\s*|\(\s*in\s*|\b(?:usd|inr|rs\.?|us\$|eur|gbp)\s+)lakhs?\b", "lakh"),
    (r"(?:\bin\s*|\(\s*in\s*|\b(?:usd|inr|rs\.?|us\$|eur|gbp)\s+)thousands?\b", "thousand"),
]
LANGUAGE_WORDS = set(
    "english hindi marathi gujarati bengali bangla tamil telugu kannada malayalam punjabi odia oriya "
    "urdu assamese kashmiri konkani sindhi sanskrit bilingual trilingual".split())
DESC_GENERIC = set("""a an the of for to and in on at by with from this that these those is are was were has have
had will would shall should may might can could our your their its it we you they he she as per via regarding about
into over under after before new revised corrected correction corrigendum corrigenda updated final additional annexure
addendum version note notes page pages slide slides shareholder shareholders analyst analysts institutional meeting meet
call conference roadshow agenda schedule outcome intimation intimations disclosure announcement regulation regulations
sebi lodr listing obligations obligation requirements requirement 2015 30 33 46 sub subject dear sir madam kind kindly
attention please find attached enclosed herewith copy submission submitting submit refer reference furtherance
continuation pursuant read part schedule iii reg q1 q2 q3 q4 h1 h2 9m fy cy full year half nine months month quarter
quarterly business update updates earning earnings result results financial finance investor investors presentation
presentations company limited ltd private pvt standalone consolidated audited unaudited review data board highlights
revision reissue annual day access outlook overview performance operations operational financials fact sheet press media
release transcript call first second third fourth ended ending end on ma am ist ref no para provisions provision exchange
stock nse bse corporate further enclosing detailed communication while hours inadvertent rectification disclosures
securities india board material event scheme arrangement reorganisation reorganization proposed equity creditors
several funds code practices credit summary firm registration audit committee statutory auditors chartered accountants
payments payment dividend bonus split listing compliance applicable provisions thereof therein hereby aforesaid
aforesaid""".split())
DESC_MONTHS = set("january february march april may june july august september october november december jan feb mar apr jun jul aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday sunday".split())
DESC_LEGAL = {"limited", "ltd", "inc", "incorporated", "llc", "llp", "plc", "private", "pvt", "company", "co", "corp", "corporation"}


def clean(s):
    s = html.unescape(s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = (s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"')
         .replace("\u201d", '"').replace("\u2013", "-").replace("\u2014", "-").replace("\xa0", " "))
    return re.sub(r"\s+", " ", s).strip()


def body(t):
    t = clean(t)
    if "|" in t:
        b = t.split("|", 1)[1].strip()
        if b:
            return b
    return t


def qstr(q, fy):
    return "Q%dFY%02d" % (q, fy) if q and fy is not None else None


QLABEL_RE = re.compile(r"^Q([1-4])(FY|CY)(\d{2})$")


def valid_quarter(q):
    m = QLABEL_RE.match(q or "")
    return bool(m) and 20 <= int(m.group(3)) <= 31


def quarter_index(q):
    m = QLABEL_RE.match(q or "")
    return int(m.group(3)) * 4 + int(m.group(1)) if m else None


def q_end_month(q, fiscal_end=3):
    """Calendar month in which quarter q of a fiscal year ending in fiscal_end ends."""
    ends = [(fiscal_end - 9 - 1) % 12 + 1, (fiscal_end - 6 - 1) % 12 + 1,
            (fiscal_end - 3 - 1) % 12 + 1, fiscal_end]
    return ends[q - 1]


def q_from_month(mon, fiscal_end=3):
    for q in (1, 2, 3, 4):
        if q_end_month(q, fiscal_end) == mon:
            return q
    return None


def quarter_end(q, fiscal_end=3):
    m = QLABEL_RE.match(q or "")
    if not m:
        return None
    qn, kind, fy = int(m.group(1)), m.group(2), 2000 + int(m.group(3))
    fe = 12 if kind == "CY" else fiscal_end
    month = q_end_month(qn, fe)
    year = fy if month <= fe else fy - 1
    day = 31 if month in (3, 12) else 30
    return datetime.date(year, month, day)


def month_quarter(mon, year):
    if mon not in (3, 6, 9, 12):
        return None
    q = {3: 4, 6: 1, 9: 2, 12: 3}[mon]
    fy = year % 100 if mon == 3 else (year + 1) % 100
    return q, fy


def _year(s):
    return int(s) if len(s) == 4 else 2000 + int(s)


def parse_date_at(t, pos):
    m = DATE_RE.match(t, pos)
    if not m:
        return None
    if m.group("m1"):
        return _year(m.group("y1")), MONTHS[m.group("m1").lower()[:3]]
    if m.group("m2"):
        return int(m.group("y2")), MONTHS[m.group("m2").lower()[:3]]
    if m.group("m3"):
        return int(m.group("y3")), MONTHS[m.group("m3").lower()[:3]]
    return int(m.group("y4")), int(m.group("m4"))


def range_end(a, b):
    if len(b) == 4:
        end = int(b)
        start = int(a) if len(a) == 4 else 2000 + int(a)
    else:
        start = int(a) if len(a) == 4 else 2000 + int(a)
        end = 2000 + int(b)
    return end if end == start + 1 else None


def fy_end_year(a, b, sep=None):
    if b:
        if sep and not any(c in sep for c in "-/"):
            b4 = int(b) if len(b) == 4 else 2000 + int(b)
            if len(a) == 4:
                if b4 == int(a) + 1:
                    return b4
                return int(a)
            if b4 == 2000 + int(a) + 1:
                return b4
            return 2000 + int(a)
        return range_end(a, b)
    if len(a) == 4:
        first, last = int(a[:2]), int(a[2:])
        if 19 <= first <= 30 and last == first + 1:
            return 2000 + last
        return int(a)
    return 2000 + int(a)


def fy_matches(t):
    out = []
    for m in FY_RE.finditer(t):
        end = fy_end_year(m.group("a"), m.group("b"), m.group("sep"))
        if end is not None:
            out.append((m.start(), m.end(), end % 100))
    for m in FY_RANGE_RE.finditer(t):
        end = range_end(m.group(1), m.group(2))
        if end is not None:
            out.append((m.start(), m.end(), end % 100))
    for m in QYR_RE.finditer(t):
        end = range_end(m.group(1), m.group(2))
        if end is not None:
            out.append((m.start(), m.end(), end % 100))
    out.sort(key=lambda x: x[0])
    return out


def q_matches(t):
    out = []
    for m in Q_RE.finditer(t):
        if m.group(1) or m.group(2) or m.group(3) or m.group(4):
            q = int(next(g for g in m.groups()[:4] if g))
        else:
            q = QW[m.group(0).split()[0].lower()]
        out.append((m.start(), m.end(), q))
    return out


def ended_date(t):
    for m in PERIOD_END_RE.finditer(t):
        d = parse_date_at(t, m.end())
        if d:
            mq = month_quarter(d[1], d[0])
            if mq:
                return mq
    return None


def cy_quarter(t, qs):
    m = CY_RE.search(t)
    if not m:
        return None
    ys = m.group(1)
    y = int(ys) if len(ys) == 4 else 2000 + int(ys)
    if qs:
        q = qs[0][2]
    elif re.search(r"\b(?:half\s*year|h1)\b", t):
        q = 2
    else:
        return None
    if q == 1:
        return qstr(4, y % 100)
    return qstr({2: 1, 3: 2, 4: 3}[q], (y + 1) % 100)


def parse_quarter_title(title):
    """Return (quarter, source, reason). Quarter may be 'Qn' if FY is absent."""
    t = clean(title).lower().replace("_", " ")
    t = re.sub(r"\b(9m|h1|h2)fy", r"\1 fy", t)
    qs = q_matches(t)
    cy = cy_quarter(t, qs)
    if cy:
        return cy, "title", "cy"
    fys = fy_matches(t)
    if qs:
        qs_pos, qs_end, q = qs[0]
        ed = ended_date(t)
        if ed:
            return qstr(ed[0], ed[1]), "title", "q_enddate"
        cands = []
        for fs, fe, fy in fys:
            if 0 <= fs - qs_end <= 70:
                cands.append((fs - qs_end, fy))
            elif 0 <= qs_pos - fe <= 30:
                cands.append((qs_pos - fe + 0.5, fy))
        if cands:
            cands.sort()
            return qstr(q, cands[0][1]), "title", "qfy"
        dm = DATE_RE.search(t, qs_end, min(len(t), qs_end + 55))
        if dm:
            d = parse_date_at(t, dm.start())
            if d:
                mq = month_quarter(d[1], d[0])
                if mq:
                    return qstr(mq[0], mq[1]), "title", "q_date"
        return "Q%d" % q, None, "q_only"
    ed = ended_date(t)
    if ed:
        return qstr(ed[0], ed[1]), "title", "enddate"
    for pat, q in (
        (r"\bh1(?=fy|[^a-z0-9]|$)", 2),
        (r"\bhalf\s*year\b", 2),
        (r"(?:\b9m(?=fy|[^a-z0-9]|$)|\bnine\s*months?\b)", 3),
    ):
        m = re.search(pat, t)
        if m:
            cands = []
            for fs, fe, fy in fys:
                if 0 <= fs - m.end() <= 45:
                    cands.append((fs - m.end(), fy))
                elif 0 <= m.start() - fe <= 25:
                    cands.append((m.start() - fe + 0.5, fy))
            if cands:
                cands.sort()
                return qstr(q, cands[0][1]), "title", "h1_9m"
    return None, None, "none"


def filing_quarter(known_at):
    d = datetime.date.fromisoformat(str(known_at)[:10])
    m, y = d.month, d.year
    if m in (1, 2, 3):
        q, fy = 3, y % 100
    elif m in (4, 5, 6):
        q, fy = 4, y % 100
    elif m in (7, 8, 9):
        q, fy = 1, (y + 1) % 100
    else:
        q, fy = 2, (y + 1) % 100
    return qstr(q, fy)


def _date_after(t, pos):
    """Parse a date immediately after pos, allowing spaces and an optional 'on'."""
    seg = t[pos:pos + 70]
    m = re.match(r"\s*(?:as\s+on\s+|on\s+)?", seg, re.I)
    return parse_date_at(t, pos + m.end())


def calendar_evidence(title):
    """Return months (3, 6, 9 or 12) suggested by title wording as fiscal year-end."""
    t = clean(title).lower().replace("_", " ")
    ev = []
    if CY_TOKEN_RE.search(t):
        ev.append((12, "CY"))
    for m in re.finditer(r"year\s+ended\s+", t):
        pre = t[max(0, m.start() - 35):m.start()]
        if re.search(r"(?:half|hal)[\s-]*(?:financial[\s-]*)?$", pre):
            continue
        if re.search(r"period[\s-]*$", pre):
            continue
        if re.search(r"quarter[\s/]*$", pre) and not re.search(r"(?:quarter|qtr)\s*(?:and|&)\s*(?:financial\s+)?$", pre):
            continue
        d = _date_after(t, m.end())
        if d and d[1] in (3, 6, 9, 12):
            ev.append((d[1], "YE"))
    for m in NINE_MONTHS_END_RE.finditer(t):
        d = _date_after(t, m.end())
        if d and d[1] in (3, 6, 9, 12):
            ev.append((((d[1] + 3 - 1) % 12) + 1, "9M"))
    for m in HALF_YEAR_END_RE.finditer(t):
        d = _date_after(t, m.end())
        if d and d[1] in (3, 6, 9, 12):
            ev.append((((d[1] + 6 - 1) % 12) + 1, "HY"))
    qs = q_matches(t)
    if qs:
        for m in re.finditer(r"(?:ended|ending)\s*(?:on)?\s*", t):
            d = _date_after(t, m.end())
            if not d or d[1] not in (3, 6, 9, 12):
                continue
            q = qs[0][2]
            for M in (3, 6, 9, 12):
                if q_end_month(q, M) == d[1]:
                    ev.append((M, "QM"))
                    break
            break
    return ev


def filing_period_date(d):
    block = (d.month - 1) // 3
    if block == 0:
        return datetime.date(d.year - 1, 12, 31)
    if block == 1:
        return datetime.date(d.year, 3, 31)
    if block == 2:
        return datetime.date(d.year, 6, 30)
    return datetime.date(d.year, 9, 30)


def label_period_date(pd, M):
    q = q_from_month(pd.month, M)
    if not q:
        return None
    fy = pd.year if pd.month <= M else pd.year + 1
    suffix = "CY" if M == 12 else "FY"
    return "Q%d%s%02d" % (q, suffix, fy % 100)


def period_date_for_label(q, M):
    m = QLABEL_RE.match(q or "")
    if not m:
        return None
    qn, kind, fy = int(m.group(1)), m.group(2), 2000 + int(m.group(3))
    fe = 12 if kind == "CY" else M
    mon = q_end_month(qn, fe)
    year = fy if mon <= fe else fy - 1
    day = 31 if mon in (3, 12) else 30
    return datetime.date(year, mon, day)


def find_period_date(t):
    for m in PERIOD_END_RE.finditer(t):
        d = _date_after(t, m.end())
        if d and d[1] in (3, 6, 9, 12):
            return d
    qs = q_matches(t)
    if qs:
        dm = DATE_RE.search(t, qs[0][1], min(len(t), qs[0][1] + 55))
        if dm:
            d = parse_date_at(t, dm.start())
            if d and d[1] in (3, 6, 9, 12):
                return d
    return None


def parse_quarter_calendar(title, date_str, kind, M):
    """Quarter for a company whose fiscal year ends in month M (12 = Jan-Dec)."""
    t = clean(title).lower().replace("_", " ")
    fd = datetime.date.fromisoformat(str(date_str)[:10])
    qs = q_matches(t)
    suffix = "CY" if M == 12 else "FY"

    def make(q, fy_year):
        return "Q%d%s%02d" % (q, suffix, fy_year % 100)

    # explicit CY year (Jan-Dec companies)
    if M == 12:
        mcy = re.search(r"(?<![a-z])cy\s*[:\-]?\s*((?:19|20)\d{2}|\d{2})(?!\d)", t)
        if mcy:
            y = _year(mcy.group(1))
            if qs:
                lab = make(qs[0][2], y)
                pd = period_date_for_label(lab, M)
                if pd and pd <= fd:
                    return lab, "title", "yes"
            elif re.search(r"\bfull\s+year\b|\bfinancial\s+year\b|\bfy\b", t):
                lab = make(4, y)
                pd = period_date_for_label(lab, M)
                if pd and pd <= fd:
                    return lab, "title", "yes"

    # period-end date stated in the title
    pd = find_period_date(t)
    if pd:
        yr, mon = pd
        q = q_from_month(mon, M)
        if q:
            fy = yr if mon <= M else yr + 1
            lab = make(q, fy)
            pend = period_date_for_label(lab, M)
            if pend and pend <= fd:
                certain = "yes"
                if qs and qs[0][2] != q:
                    certain = "no"
                return lab, "title", certain

    # explicit quarter number with FY/CY/year token
    if qs:
        q = qs[0][2]
        yy = None
        fys = fy_matches(t)
        if fys:
            cands = []
            for fs, fe, fy in fys:
                if 0 <= fs - qs[0][1] <= 70:
                    cands.append((fs - qs[0][1], fy))
                elif 0 <= qs[0][0] - fe <= 30:
                    cands.append((qs[0][0] - fe + 0.5, fy))
            if cands:
                cands.sort()
                yy = cands[0][1]
        if yy is None:
            m = re.search(
                r"q\s*[:\-]?\s*%d\s*(?:and|&)?\s*(?:h1|h2|9m|half\s*year|full\s*year)?\s*[:\-]?\s*(?:fy|cy)?\s*((?:19|20)\d{2})" % q,
                t)
            if m:
                yy = int(m.group(1)) % 100
        if yy is not None:
            lab = "Q%d%s%02d" % (q, suffix, yy)
            pend = period_date_for_label(lab, M)
            if pend and pend <= fd:
                return lab, "title", "yes"
        # quarter number but no usable year: filing-date band keeps the stated quarter
        band = label_period_date(filing_period_date(fd), M)
        if band:
            bq = int(band[1])
            byy = int(band[-2:])
            lab = "Q%d%s%02d" % (q, suffix, byy)
            pend = period_date_for_label(lab, M)
            if pend and pend > fd:
                return band, "filing_date", "no"
            return lab, "filing_date", "no"

    # FY token alone (e.g., "Investor Presentation for FY 2025")
    if M == 12:
        fys = fy_matches(t)
        if fys and re.search(r"\bfy\b|financial\s+year|full\s+year", t):
            lab = make(4, fys[0][2])
            pend = period_date_for_label(lab, M)
            if pend and pend <= fd:
                return lab, "title", "yes"

    if kind in ("company_profile", "conference_or_roadshow", "not_presentation"):
        return "", "unclear", "no"
    band = label_period_date(filing_period_date(fd), M)
    return band or "", "filing_date", "no"


def detect_calendars(rows):
    """Decide each company's fiscal year-end month from title evidence."""
    byco = collections.defaultdict(list)
    for i, r in enumerate(rows):
        byco[r["_company_key"]].append(i)
    plan = {}
    for key, idxs in byco.items():
        support = collections.Counter()
        dates = collections.defaultdict(list)
        reasons = collections.defaultdict(set)
        row_months = {}
        for i in idxs:
            ev = rows[i]["_cal_ev"]
            ms = {m for m, _ in ev}
            row_months[i] = ms
            for m, why in ev:
                reasons[m].add(why)
            for m in ms:
                support[m] += 1
                dates[m].append(rows[i]["_date"])
        non3 = [m for m in support if m != 3]
        if not non3:
            plan[key] = {"mode": "standard", "month": 3, "generic": 3, "doubt": False}
            continue
        if len(non3) > 1:
            plan[key] = {"mode": "doubtful", "month": 3, "generic": 3, "doubt": True}
            continue
        M = non3[0]
        if support[3] == 0:
            strong = support[M] >= 2 or bool(reasons[M] & {"CY", "YE"})
            if strong:
                plan[key] = {"mode": "fixed", "month": M, "generic": M, "doubt": False}
            else:
                plan[key] = {"mode": "doubtful", "month": 3, "generic": 3, "doubt": True}
            continue
        # both standard and non-standard evidence
        d_non = max(dates[M])
        d_std = min(dates[3])
        if support[M] >= 2:
            if d_non < d_std and (d_std - d_non).days > 60:
                boundary = d_non + (d_std - d_non) / 2
                plan[key] = {"mode": "transition", "early": M, "late": 3, "boundary": boundary,
                             "month": M, "generic": 3, "doubt": False}
                continue
            if max(dates[3]) < min(dates[M]) and (min(dates[M]) - max(dates[3])).days > 60:
                boundary = max(dates[3]) + (min(dates[M]) - max(dates[3])) / 2
                plan[key] = {"mode": "transition", "early": 3, "late": M, "boundary": boundary,
                             "month": M, "generic": 3, "doubt": False}
                continue
        plan[key] = {"mode": "doubtful", "month": 3, "generic": 3, "doubt": True}
    return plan


def calendar_for_row(plan, row):
    mode = plan["mode"]
    if mode in ("standard", "doubtful"):
        return 3, "Mar", plan["doubt"]
    if mode == "fixed":
        M = plan["month"]
        return M, {12: "Dec", 6: "Jun", 9: "Sep"}.get(M, str(M)), False
    # transition
    row_months = {m for m, _ in row["_cal_ev"]}
    M = None
    if plan["early"] in row_months and plan["late"] not in row_months:
        M = plan["early"]
    elif plan["late"] in row_months and plan["early"] not in row_months:
        M = plan["late"]
    elif not row_months:
        M = plan["early"] if row["_date"] <= plan["boundary"] else plan["late"]
    else:
        M = plan["late"] if plan["late"] in row_months else plan["early"]
    return M, {3: "Mar", 12: "Dec", 6: "Jun", 9: "Sep"}.get(M, str(M)), False


def load_filed_years(path):
    """{isin: [(first day, last day), ...]} from the CSV of deck_fiscal_years.py."""
    years = collections.defaultdict(list)
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            years[r["isin"]].append((datetime.date.fromisoformat(r["fy_start"]),
                                     datetime.date.fromisoformat(r["fy_end"])))
    return {isin: sorted(v) for isin, v in years.items()}


def filed_year_end(years, day):
    """(year-end month, certain) of the filed financial year valid on day."""
    inside = [(s, e) for s, e in years if s <= day <= e]
    # months 13 and later of a lengthened year have no quarter number of their own
    usable = [s for s, _ in inside if (day.year - s.year) * 12 + day.month - s.month < 12]
    if usable:
        certain = len(usable) == len(inside) and len({s.month for s in usable}) == 1
        return (usable[0].month - 2) % 12 + 1, certain
    if inside:
        return inside[0][1].month, False
    start, end = min(years, key=lambda y: max((y[0] - day).days, (day - y[1]).days))
    return ((start.month - 2) % 12 + 1 if day < start else end.month), False


def title_period_day(title, date_str):
    """Last day of the period a title dates, else of the quarter before the filing."""
    found = find_period_date(clean(title).lower().replace("_", " "))
    if not found:
        return filing_period_date(datetime.date.fromisoformat(str(date_str)[:10]))
    year, month = found
    return datetime.date(year, month, 31 if month in (3, 12) else 30)


def states_quarter(title):
    """True when the title itself gives the quarter number and its year."""
    t = clean(title).lower().replace("_", " ")
    return bool(q_matches(t) and (fy_matches(t) or CY_RE.search(t)))


def classify_kind(title):
    full = clean(title).lower()
    b = body(title).lower()
    b = re.sub(r"^.*? has informed the exchange (?:about|regarding) ", "", b)
    # explicit non-presentation documents
    if NOT_RX.search(b):
        return "not_presentation"
    if PR_RX.search(b) and not PRES_RX.search(b):
        return "not_presentation"
    if REC_RX.search(b):
        if not PRES_RX.search(b):
            return "not_presentation"
        link_only = re.search(r"recording\s+(?:link|of|for)|audio\s+recording\s+(?:link|of)|video\s+recording\s+(?:link|of)", b)
        paired = re.search(r"presentation\s+and\s+(?:audio|video)|(?:audio|video)\s+recording\s+and\s+presentation", b)
        if link_only and not paired:
            return "not_presentation"
    attaching = bool(re.search(r"\b(?:enclos\w*|attach\w*|annex\w*|submit\w*)\b", b))
    notice_doc = bool(re.search(
        r"\b(?:intimation|notice)\b\s*(?:is\s+|are\s+)?(?:enclosed|attached|annexed)"
        r"|(?:enclosed|attached|annexed)\s+(?:herewith\s+)?(?:the\s+)?intimation"
        r"|captioned\s+subject.{0,25}intimation|intimation\s+(?:letter|in\s+captioned)"
        r"|please\s+find\s+(?:our\s+)?intimation|see\s+attached\s+the\s+intimation"
        r"|as\s+per\s+the\s+attached\s+intimation", b))
    if (NOTICE_RX.search(b) and CALL_RX.search(b) and not PRES_RX.search(b)
            and (not attaching or notice_doc)):
        return "not_presentation"
    if re.search(r"\bintimation\b", b) and not PRES_RX.search(b) and not re.search(
        r"investor\s+update|financial|results|quarter|q[1-4]", b
    ) and (not attaching or notice_doc):
        return "not_presentation"
    # presentation kinds (full title carries BSE/NSE category cues too)
    if RES_RX.search(full):
        return "results_presentation"
    if re.search(r"\b(?:earnings?|analyst|investor|conference|con)\s*call\b|\bconcall\b", full) and PRES_RX.search(b):
        return "results_presentation"
    if PROFILE_RX.search(full):
        return "company_profile"
    if CONF_RX.search(full):
        return "conference_or_roadshow"
    return "unclear"


def norm_title(title):
    s = body(title).lower()
    s = re.sub(r"^.*? has informed the exchange (?:about|regarding) ", "", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    toks = [w for w in s.split() if w not in STOPWORDS]
    return " ".join(toks)


def title_sim(a, b):
    na, nb = norm_title(a), norm_title(b)
    if not na and not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def load_decks(paths):
    decks = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            obj = json.load(f)
        decks.extend(obj.get("decks") or [])
    return decks


def load_companies(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def quarter_for_title(title, date_str, kind, M=3, cal_doubt=False):
    """Shared calendar-aware quarter assignment used by catalogue and missing queue."""
    title = clean(title)
    if M != 3:
        q, qsrc, certain = parse_quarter_calendar(title, date_str, kind, M)
        return q or "", qsrc, certain
    q, qsrc, why = parse_quarter_title(title)
    certain = "no"
    fd = datetime.date.fromisoformat(str(date_str)[:10])
    if q and qsrc == "title" and valid_quarter(q):
        if quarter_end(q) and quarter_end(q) > fd:
            q, qsrc, why = None, None, "future_title"
        else:
            certain = "yes"
    if q and re.fullmatch(r"Q[1-4]", q):
        q = q + "FY" + filing_quarter(date_str)[-2:]
        qsrc, certain = "filing_date", "no"
    elif q and not valid_quarter(q):
        q = None
    if not q:
        if kind == "not_presentation" or MONTH_RANGE_RE.search(title):
            q, qsrc, certain = "", "unclear", "no"
        else:
            q, qsrc, certain = filing_quarter(date_str), "filing_date", "no"
    if kind in ("company_profile", "conference_or_roadshow") and qsrc == "filing_date":
        q, qsrc, certain = "", "unclear", "no"
    if certain == "yes" and (cal_doubt or AMBIG_CAL_RE.search(title)):
        certain = "no"
    return q or "", qsrc or "unclear", certain


def _name_key(s):
    s = clean(s).lower().replace("&", " and ")
    toks = re.findall(r"[a-z0-9]+", s)
    legal = {"limited", "ltd", "private", "pvt", "company", "co", "corporation", "corp", "inc"}
    while toks and toks[-1] in legal:
        toks.pop()
    return "".join(toks)


def _real_company_name(name, symbol=""):
    n = clean(name)
    if not n or len(n) < 3:
        return ""
    if not re.search(r"[A-Za-z]", n):
        return ""  # numeric BSE scrip, not a name
    if symbol and n.upper() == str(symbol).strip().upper():
        return ""
    if " " not in n and not any(c.islower() for c in n):
        return ""  # ticker slug, not a company name
    if re.match(r"^(?:announcement\s+under|disclosure\s+under|pursuant\s+to|investor\s+presentation|"
                r"earnings?\s+presentation|general\s+updates?)", n, re.I):
        return ""
    return n


def _company_name_agrees(raw_company, symbol, master):
    raw = _real_company_name(raw_company, symbol)
    mast = _real_company_name(master.get("company_name"), master.get("nse_symbol"))
    if not raw or not mast:
        return False
    a, b = _name_key(raw), _name_key(mast)
    return bool(a and a == b)


def _lookup_company(fallback, raw_company, symbol):
    """Resolve symbol/scrip candidates: a unique identifier when no real company
    name is stated, otherwise the candidate whose name agrees. Ambiguous or
    conflicting lookups return None (leave company empty)."""
    if not fallback:
        return None
    if len(fallback) == 1:
        cand = fallback[0]
        if _real_company_name(raw_company, symbol) and not _company_name_agrees(
                raw_company, symbol, cand):
            return None
        return cand
    agree = [c for c in fallback if _company_name_agrees(raw_company, symbol, c)]
    return agree[0] if len(agree) == 1 else None


SPAN_GAP_DAYS = 10  # year-split or holiday gap inside one (symbol, ISIN) span


def merge_history(records):
    """{(exchange, symbol): [(isin, first_day, last_day)]} from symbol_isin_history rows."""
    spans = collections.defaultdict(list)
    for exchange, symbol, isin, first, last in records:
        if not (symbol and isin) or isin.startswith("INE_AUTO"):
            continue
        spans[(exchange.upper(), symbol.upper(), isin)].append(
            (datetime.date.fromisoformat(first), datetime.date.fromisoformat(last)))
    out = collections.defaultdict(list)
    for (exchange, symbol, isin), days in spans.items():
        merged = []
        for first, last in sorted(days):
            if merged and (first - merged[-1][1]).days <= SPAN_GAP_DAYS:
                merged[-1][1] = max(merged[-1][1], last)
            else:
                merged.append([first, last])
        out[(exchange, symbol)].extend((isin, first, last) for first, last in merged)
    return dict(out)


def load_symbol_history(db_path):
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if root not in sys.path:
        sys.path.insert(0, root)
    from reality_engine.db.readonly import connect_ro
    db = connect_ro(db_path)
    try:
        return merge_history(tuple(r) for r in db.execute(
            "SELECT exchange, symbol, isin, first_date, last_date FROM symbol_isin_history").fetchall())
    finally:
        db.close()


def isin_on_date(history, exchange, keys, day):
    """(isin, "") when exactly one ISIN traded under the symbol on the day, else ("", reason).
    A span that starts after the day or ended before it never counts."""
    day = datetime.date.fromisoformat(str(day)[:10])
    spans = [x for k in keys if k for x in history.get(((exchange or "").upper(), str(k).upper()), [])]
    if not spans:
        return "", "no_symbol_history"
    valid = {isin for isin, first, last in spans if first <= day <= last}
    if len(valid) == 1:
        return valid.pop(), ""
    return "", "several_isins_on_date" if valid else "not_valid_on_date"


def fill_identity(rows, companies, history):
    """Give rows with a blank ISIN the ISIN their symbol traded under on the filing date.

    Returns (new rows, still-blank list). Nothing else changes, except that name and
    sector come from the master when the master holds that ISIN. The CSV has no scrip
    code, so BSE rows are looked up by symbol only."""
    master = {r["isin"]: r for r in companies if r.get("isin")}
    listed = {(r.get("nse_symbol") or "").upper() for r in companies} - {""}
    out, blank = [], []
    for row in rows:
        row = dict(row)
        out.append(row)
        if row.get("isin"):
            continue
        symbol = (row.get("symbol") or "").upper()
        if row.get("exchange") == "NSE" and symbol in listed:
            isin, reason = "", "master_row_not_accepted"
        else:
            isin, reason = isin_on_date(history, row.get("exchange"), [symbol], row.get("known_at"))
        if not isin:
            blank.append({"sha256": row.get("sha256", ""), "exchange": row.get("exchange", ""),
                          "symbol": row.get("symbol", ""), "known_at": row.get("known_at", ""), "reason": reason})
            continue
        row["isin"] = isin
        if isin in master:
            row["company_name"] = master[isin]["company_name"]
            row["sector"] = master[isin].get("sector", "")
    return out, blank


def build_rows(decks, companies, filed_years=None, history=None):
    byisin = collections.defaultdict(list)
    bynse = collections.defaultdict(list)
    bybse = collections.defaultdict(list)
    for r in companies:
        if r.get("isin"):
            byisin[r["isin"]].append(r)
        if r.get("nse_symbol"):
            bynse[r["nse_symbol"].upper()].append(r)
        if r.get("bse_code"):
            bybse[str(r["bse_code"])].append(r)
    rows = []
    for d in decks:
        filed_isin = (d.get("isin") or "").strip()
        sym = (d.get("symbol") or "").upper()
        scrip = str(d.get("scrip") or "")
        cands = byisin.get(filed_isin, [])
        master = cands[0] if len(cands) == 1 else None
        status = "matched" if master else ("missing" if not filed_isin else "not_in_master")
        if not master:
            fallback = []
            if d.get("exchange") == "NSE" and sym:
                fallback = bynse.get(sym, [])
                kind_lookup = "symbol"
            elif d.get("exchange") == "BSE" and scrip:
                fallback = bybse.get(scrip, [])
                kind_lookup = "scrip"
            else:
                kind_lookup = ""
            matched = _lookup_company(fallback, d.get("company"), sym)
            if matched is not None:
                master = matched
                if kind_lookup == "symbol":
                    status = "old_isin_by_symbol" if filed_isin else "resolved_by_symbol"
                else:
                    status = "old_isin_by_scrip" if filed_isin else "resolved_by_scrip"
            elif len(fallback) > 1:
                status = "ambiguous_%s" % kind_lookup
            elif fallback:
                status = "name_mismatch_%s" % kind_lookup
        history_isin = ""
        if master is None and history and d.get("exchange") in ("NSE", "BSE") \
                and not (bynse.get(sym) if d.get("exchange") == "NSE" else bybse.get(scrip)):
            history_isin, _reason = isin_on_date(history, d["exchange"], [sym, scrip], d.get("known_at"))
            held = byisin.get(history_isin, [])
            master = held[0] if len(held) == 1 else None
            if history_isin:
                status = "history_by_symbol"
        company_resolved = master is not None or bool(history_isin)
        if master:
            isin = master["isin"]
            name = master["company_name"]
            sector = master.get("sector", "")
        else:
            # No ISIN match and no acceptable unique/name-agreed lookup:
            # leave company empty (filed ISIN kept separately in isin_filed).
            isin = history_isin
            name = ""
            sector = ""
        key = isin or ("%s:%s" % (d.get("exchange", ""), d.get("symbol") or scrip))
        kind = classify_kind(d.get("title") or "")
        filing_date = datetime.date.fromisoformat(str(d.get("known_at"))[:10])
        title_clean = clean(d.get("title", ""))
        rows.append({
            "sha256": d.get("sha256", ""),
            "isin": isin,
            "isin_filed": filed_isin,
            "company_name": name,
            "sector": sector,
            "known_at": d.get("known_at", ""),
            "exchange": d.get("exchange", ""),
            "symbol": d.get("symbol", ""),
            "quarter": "",
            "quarter_source": "unclear",
            "quarter_certain": "no",
            "fiscal_calendar": "Mar",
            "replaces": "",
            "kind": kind,
            "title": title_clean,
            "_company_key": key,
            "_isin_status": status,
            "_company_resolved": company_resolved,
            "_date": filing_date,
            "_ts": datetime.datetime.fromisoformat(str(d.get("known_at"))).timestamp(),
            "_cal_ev": calendar_evidence(d.get("title") or ""),
        })

    cal_plan = detect_calendars(rows)
    for r in rows:
        M, cal_name, cal_doubt = calendar_for_row(cal_plan[r["_company_key"]], r)
        years = (filed_years or {}).get(r["isin"] or r["isin_filed"])
        sure = True
        if years:
            M, sure = filed_year_end(years, title_period_day(r["title"], r["known_at"]))
            cal_name = {3: "Mar", 6: "Jun", 9: "Sep", 12: "Dec"}[M]
            cal_doubt = False
        r["fiscal_calendar"] = cal_name
        q, qsrc, certain = quarter_for_title(r["title"], r["known_at"], r["kind"], M, cal_doubt)
        if not sure and not states_quarter(r["title"]):
            certain = "no"
        if not r.get("_company_resolved"):
            certain = "no"
        r["quarter"], r["quarter_source"], r["quarter_certain"] = q or "", qsrc or "unclear", certain
    return rows


def _desc_word(w):
    w = w.lower().strip(".'-&")
    return re.sub(r"'s$", "", w)


def proper_entities(raw, company_name):
    raw = (raw or "").replace("\u2019", "'")
    raw = re.sub(r"\b([A-Za-z]+)'s\b", r"\1", raw)
    ctoks = set(re.findall(r"[a-z]+", (company_name or "").lower()))
    pat = re.compile(r"\b([A-Z][A-Za-z&.'-]*(?:\s+(?:[A-Z][A-Za-z&.'-]*|of|and|&|de|the)){1,})\b")
    ents = set()
    for m in pat.finditer(raw):
        seq = m.group(1)
        words = [_desc_word(w) for w in re.findall(r"[A-Za-z&]+", seq)]
        words = [w for w in words if w and w not in {"of", "and", "de", "the"}]
        if len(words) < 2 or all(w in DESC_GENERIC for w in words):
            continue
        keep = []
        for w in words:
            if w in DESC_GENERIC or w in ctoks or w in DESC_MONTHS or w in LANGUAGE_WORDS or w in DESC_LEGAL:
                continue
            if len(w) <= 1:
                continue
            if w.isupper() and len(w) <= 5:
                continue
            keep.append(w)
        if len(keep) >= 2:
            ents.add(" ".join(keep))
    return frozenset(ents)


def title_descriptors(title, company_name):
    raw = body(title)
    raw = re.sub(r"^.*?\bhas informed the (?:exchange|bse|nse)\b.*?(?:about|regarding)\s+", "", raw, flags=re.I)
    low = raw.lower()
    units = set()
    for pat, canon in CUR_PATTERNS:
        if re.search(pat, low, re.I):
            units.add(canon)
    langs = {w for w in re.findall(r"[a-z]+", low) if w in LANGUAGE_WORDS}
    ents = proper_entities(raw, company_name)
    return frozenset(units), frozenset(langs), ents


def descriptors_conflict(da, db):
    ua, la, ea = da
    ub, lb, eb = db
    if ua != ub:
        return True
    if la != lb:
        return True
    if ea and eb and ea != eb:
        return True
    return False


def assign_groups(rows):
    parent = {}
    qsets = {}
    dsets = {}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra == rb:
            return
        sa, sb = qsets[ra], qsets[rb]
        if sa and sb and sa != sb:
            return
        da, db = dsets[ra], dsets[rb]
        if descriptors_conflict(da, db):
            return
        ua, la, ea = da
        ub, lb, eb = db
        parent[rb] = ra
        qsets[ra] = sa | sb
        dsets[ra] = (ua or ub, la or lb, ea or eb)

    for i, r in enumerate(rows):
        parent[i] = i
        qsets[i] = {r["quarter"]} if (r["quarter_certain"] == "yes" and r["quarter"]) else set()
        dsets[i] = title_descriptors(r["title"], r["company_name"])
        r["_idx"] = i
    byco = collections.defaultdict(list)
    for i, r in enumerate(rows):
        byco[r["_company_key"]].append(i)
    for idxs in byco.values():
        idxs.sort(key=lambda i: (rows[i]["known_at"], rows[i]["sha256"]))
        for p in range(len(idxs)):
            a = rows[idxs[p]]
            for q in range(p + 1, len(idxs)):
                b = rows[idxs[q]]
                delta = (b["_date"] - a["_date"]).days
                if delta > 3:
                    continue
                qa, qb = a["quarter"], b["quarter"]
                if qa and qb and a["quarter_certain"] == "yes" and b["quarter_certain"] == "yes" and qa != qb:
                    continue
                # A revision word never bypasses title similarity; when unsure, keep separate.
                if title_sim(a["title"], b["title"]) >= 0.55:
                    union(a["_idx"], b["_idx"])
    clusters = collections.defaultdict(list)
    for i in range(len(rows)):
        clusters[find(i)].append(i)
    ordered = sorted(clusters.values(), key=lambda m: (rows[m[0]]["_company_key"], rows[m[0]]["known_at"], rows[m[0]]["sha256"]))
    for gnum, members in enumerate(ordered, 1):
        gid = "G%06d" % gnum
        dup = "yes" if len(members) > 1 else "no"
        for i in members:
            rows[i]["group"] = gid
            rows[i]["duplicate"] = dup
    return rows


def replace_base_title(title):
    s = body(title).lower()
    s = re.sub(r"\b(?:revised|corrected|correction|corrigendum|corrigenda|updated)\b", " ", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    toks = [w for w in s.split() if w not in STOPWORDS]
    return " ".join(toks)


def _revision_text(title):
    return re.sub(r"_+", " ", title or "")


def assign_replaces(rows):
    """Link a revision to the best older row of the same company (same quarter when known,
    or best title-similar older row when the revision has no quarter)."""
    for r in rows:
        r["replaces"] = ""
    byco = collections.defaultdict(list)
    for r in rows:
        byco[r["_company_key"]].append(r)
    for rs in byco.values():
        rs.sort(key=lambda r: (r["known_at"], r["sha256"]))
        for i, r in enumerate(rs):
            if not REPLACE_RX.search(_revision_text(r["title"])):
                continue
            older = rs[:i]
            if not older:
                continue
            br = replace_base_title(r["title"])
            def bsim(o):
                return difflib.SequenceMatcher(None, br, replace_base_title(o["title"])).ratio()
            if r["quarter"] and valid_quarter(r["quarter"]):
                pool = [o for o in older if o["quarter"] == r["quarter"] and valid_quarter(o["quarter"])]
                if not pool:
                    continue
                best = max(pool, key=lambda o: (bsim(o), o["known_at"], o["sha256"]))
                r["replaces"] = best["sha256"]
            else:
                # Revision without a quarter: link only when the older title clearly matches.
                pool = [o for o in older if bsim(o) >= 0.55]
                if not pool:
                    continue
                best = max(pool, key=lambda o: (bsim(o), o["known_at"], o["sha256"]))
                r["replaces"] = best["sha256"]
    return rows


def assign_order(rows):
    byco = collections.defaultdict(list)
    for r in rows:
        byco[r["_company_key"]].append(r)
    info = {}
    for key, rs in byco.items():
        present = [r for r in rs if r["kind"] != "not_presentation"]
        certain_q = sorted({quarter_index(r["quarter"]) for r in present
                            if r["quarter_certain"] == "yes" and quarter_index(r["quarter"]) is not None})
        best = run = 0
        prev = None
        for qi in certain_q:
            run = run + 1 if prev is not None and qi == prev + 1 else 1
            best = max(best, run)
            prev = qi
        latest = max((r["_ts"] for r in present), default=0.0)
        info[key] = (best, latest)
    kind_rank = {"results_presentation": 0, "conference_or_roadshow": 1, "company_profile": 2,
                 "unclear": 3, "not_presentation": 4}

    companies = []
    non_presentations = []
    for key, rs in byco.items():
        best, latest = info[key]
        pres = [r for r in rs if r["kind"] != "not_presentation"]
        nonp = [r for r in rs if r["kind"] == "not_presentation"]
        pres.sort(key=lambda r: (-r["_ts"], kind_rank.get(r["kind"], 9), r["sha256"]))
        nonp.sort(key=lambda r: (-r["_ts"], r["sha256"]))
        if pres:
            tier = 0 if best >= 2 else 1
            companies.append((tier, -latest, -best, key, pres))
        non_presentations.extend(nonp)
    companies.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
    non_presentations.sort(key=lambda r: (-r["_ts"], r["sha256"]))
    order = 1
    for _, _, _, _, rs in companies:
        for r in rs:
            r["order"] = order
            order += 1
    for r in non_presentations:
        r["order"] = order
        order += 1
    return rows


def gap_stats(rows):
    by_year = collections.defaultdict(lambda: {"rows": 0, "company_keys": set(), "results": 0, "results_q": set()})
    for r in rows:
        y = str(r["known_at"])[:4]
        b = by_year[y]
        b["rows"] += 1
        if r["kind"] != "not_presentation":
            b["company_keys"].add(r["_company_key"])
        if r["kind"] == "results_presentation":
            b["results"] += 1
            if r["quarter_certain"] == "yes" and r["quarter"]:
                b["results_q"].add((r["_company_key"], r["quarter"]))
    year_rows = []
    for y in sorted(by_year):
        b = by_year[y]
        year_rows.append({
            "year": y, "rows": b["rows"], "companies": len(b["company_keys"]),
            "results": b["results"],
        })
    quarters_by_co = collections.defaultdict(set)
    for r in rows:
        if r["kind"] != "not_presentation" and r["quarter"] and valid_quarter(r["quarter"]):
            quarters_by_co[r["_company_key"]].add(quarter_index(r["quarter"]))
    regular = 0
    with_gaps = 0
    missing_total = 0
    gaps_by_year = collections.Counter()
    expected_by_year = collections.Counter()
    for key, qs in quarters_by_co.items():
        if len(qs) < 4:
            continue
        lo, hi = min(qs), max(qs)
        span = hi - lo + 1
        if span <= 0 or len(qs) / span < 0.5:
            continue
        regular += 1
        miss = [q for q in range(lo, hi + 1) if q not in qs]
        for q in range(lo, hi + 1):
            fy = q // 4
            qn = q % 4 or 4
            if qn == 4:
                fy -= 1
            label = "FY%02d" % (fy % 100)
            expected_by_year[label] += 1
            if q not in qs:
                gaps_by_year[label] += 1
        if miss:
            with_gaps += 1
            missing_total += len(miss)
    fy_rows = [{"fy": k, "expected": expected_by_year[k], "missing": gaps_by_year[k]}
               for k in sorted(expected_by_year)]
    return {"years": year_rows, "regular": regular, "with_gaps": with_gaps,
            "missing_total": missing_total, "gaps_by_fy": fy_rows}


def write_csv(rows, path):
    out = sorted(rows, key=lambda r: r["order"])
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in out:
            w.writerow(r)
    return out


def print_summary(rows, stats):
    kinds = collections.Counter(r["kind"] for r in rows)
    qsrc = collections.Counter(r["quarter_source"] for r in rows)
    dup_groups = {r["group"] for r in rows if r["duplicate"] == "yes"}
    dup_rows = sum(1 for r in rows if r["duplicate"] == "yes")
    groups = {r["group"] for r in rows}
    print("rows=%d companies=%d" % (len(rows), len({r["_company_key"] for r in rows})))
    print("kinds: " + ", ".join("%s=%d" % (k, kinds[k]) for k in KINDS))
    print("quarter_source: " + ", ".join("%s=%d" % kv for kv in sorted(qsrc.items())))
    print("groups: all=%d duplicate_groups=%d duplicate_rows=%d" % (len(groups), len(dup_groups), dup_rows))
    replaced = sum(1 for r in rows if r.get("replaces"))
    cal = collections.Counter(r.get("fiscal_calendar", "Mar") for r in rows)
    print("replaces=%d fiscal_calendar=%s" % (replaced, dict(cal)))
    print("year,rows,companies_with_presentations,results_presentations")
    for y in stats["years"]:
        print("%s,%d,%d,%d" % (y["year"], y["rows"], y["companies"], y["results"]))
    print("regular_companies=%d with_gaps=%d missing_company_quarters=%d" % (
        stats["regular"], stats["with_gaps"], stats["missing_total"]))
    print("fy,expected_company_quarters,missing_company_quarters")
    for g in stats["gaps_by_fy"]:
        print("%s,%d,%d" % (g["fy"], g["expected"], g["missing"]))


def fill_main(argv):
    ap = argparse.ArgumentParser(description="Fill blank ISINs of an existing catalogue.")
    ap.add_argument("catalogue")
    ap.add_argument("companies")
    ap.add_argument("out_csv")
    ap.add_argument("--history", required=True, help="equity_intelligence.db (read only)")
    ap.add_argument("--blank-report", required=True, help="CSV of the rows still blank, with the reason")
    args = ap.parse_args(argv)
    if os.path.exists(args.out_csv):
        ap.error("out_csv exists; write a new version beside the old one")
    with open(args.catalogue, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        rows, fields = list(reader), reader.fieldnames
    out, blank = fill_identity(rows, load_companies(args.companies), load_symbol_history(args.history))
    for path, names, data in ((args.out_csv, fields, out),
                              (args.blank_report, ["sha256", "exchange", "symbol", "known_at", "reason"], blank)):
        with open(path, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=names)
            w.writeheader()
            w.writerows(data)
    print("rows=%d gained=%d still_blank=%d %s" % (
        len(out), sum(bool(a["isin"]) and not b["isin"] for a, b in zip(out, rows)), len(blank),
        dict(collections.Counter(b["reason"] for b in blank))))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["fill"]:
        return fill_main(argv[1:])
    ap = argparse.ArgumentParser(description="Build the held investor-presentation catalogue.")
    ap.add_argument("list_msi")
    ap.add_argument("list_hp")
    ap.add_argument("companies")
    ap.add_argument("out_csv")
    ap.add_argument("--filed-years", default=None, help="CSV from deck_fiscal_years.py")
    ap.add_argument("--sample-out", default=None, help="optional CSV of a random sample for hand-checking")
    ap.add_argument("--sample-size", type=int, default=60)
    ap.add_argument("--seed", type=int, default=20261222)
    ap.add_argument("--history", default=None, help="equity_intelligence.db, for symbols the master list lacks")
    args = ap.parse_args(argv)
    history = load_symbol_history(args.history) if args.history else None
    decks = load_decks([args.list_msi, args.list_hp])
    companies = load_companies(args.companies)
    years = load_filed_years(args.filed_years) if args.filed_years else None
    rows = build_rows(decks, companies, years, history)
    assign_groups(rows)
    assign_replaces(rows)
    assign_order(rows)
    write_csv(rows, args.out_csv)
    stats = gap_stats(rows)
    print_summary(rows, stats)
    if args.sample_out:
        rng = random.Random(args.seed)
        sample = rng.sample(sorted(rows, key=lambda r: r["sha256"]), min(args.sample_size, len(rows)))
        with open(args.sample_out, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS + ["check_company", "check_quarter", "check_kind"],
                               extrasaction="ignore")
            w.writeheader()
            for r in sample:
                w.writerow(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
