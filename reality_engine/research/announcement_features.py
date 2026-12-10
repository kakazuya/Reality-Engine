"""Point-in-time event features from BSE announcements (T-277, W3).

Rule-based features (no model calls) from the snapshot ``bse_ann`` table:
order wins, fund raises, capex, acquisitions, buybacks, dividends, credit
ratings, results board meetings and adverse events. Monthly per-company
features at each panel (rebalance) date, built for the factor engine
(``factor_loop`` extra-feature joins, keyed ``(date, entity_id)``).

Point in time: an announcement counts at signal date D only if its
``known_at_utc`` (the earliest source-published time in the snapshot) is at
or before 15:30 IST on D, i.e. 10:00 UTC on D. Anything published later
counts from the next signal date. Output rows are one per panel
(entity, date) with ``date`` = the signal date and no ``known_at`` column,
so the factor-loop PIT join uses ``date`` (a 10:00 UTC ``known_at`` would
miss the same-day midnight signal date in its merge_asof).

Company identity is the ISIN, never the symbol: SCRIP_CD is resolved
through the dated ``bse_code_isin`` windows ASOF the announcement's IST
day (greatest first_date on or before it; earliest window before all
windows — the windows are observation bounds, ``observed`` from
2024-07-01, so containment would drop pre-2024 history), then
``isin_entity`` to entity_id. Rows whose ``known_at`` is not a real
published second (``known_at_precision != 'second'`` or NULL) carry no
usable published time: they are flagged, excluded from features, and
listed in the coverage JSON (the "month-shard fallback" bucket of the
brief; in truth_2026-12-08 this is 7 rows with precision ``unknown``).

Reads snapshot tables by name so it re-runs on the W1-rebuilt snapshot.
Output is one new parquet written once (sorted), plus coverage JSON and a
precision-sample CSV beside it. No live store is touched; the snapshot is
opened read-only.

Usage:
    python -m reality_engine.research.announcement_features \
        --snapshot <truth_*.duckdb> [--panel D:/RealityEngine/t260_v5/forward_panel.parquet] \
        [--out-dir D:/RealityEngine/w3/features]
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.identity import entity_for_isin, isin_entity_windows_sql
from reality_engine.research.factor_weights import _windows_from_map

CLASSIFIER_VERSION = "announcement_features_v1"
IST_OFFSET = pd.Timedelta(hours=5, minutes=30)
CUTOFF_UTC = pd.Timedelta(hours=10)  # 15:30 IST

EVENT_CLASSES = (
    "order_win", "fundraise", "capex", "acquisition", "buyback", "dividend",
    "credit_rating", "results_meeting", "adverse_default", "adverse_fraud",
    "adverse_auditor_resign", "adverse_kmp_resign", "adverse_regulatory",
    "other",
)
FUNDRAISE_TYPES = ("qip", "preferential", "rights", "ncd", "warrants", "fpo", "other")

EVENT_COLUMNS = [
    "entity_id", "isin", "scrip_cd", "newsid", "event_class", "fundraise_type",
    "amount_inr", "amount_suspect", "meeting_date", "known_at", "known_at_quality",
    "newssub", "headline_norm",
]


# --------------------------------------------------------------------------- #
# Text cleaning and amount / date parsing (pure, synthetic-testable)
# --------------------------------------------------------------------------- #
def clean_text(text) -> str:
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return ""
    s = str(text)
    if "<" in s or "&" in s:
        s = html.unescape(s)
        s = re.sub(r"<[^>]+>", " ", s)
    return " ".join(s.split())


def headline_norm(text) -> str:
    s = clean_text(text).lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()[:300]


_NUM = r"(?<![\d,])(\d{1,3}(?:,\s*\d{2,3})*(?:\.\d+)?|\d+(?:\.\d+)?)(?![\d,])"
_UNIT_MULT = {"crore": 1e7, "crores": 1e7, "cr": 1e7, "crs": 1e7, "lakh": 1e5,
              "lakhs": 1e5, "lac": 1e5, "lacs": 1e5,
              "million": 1e6, "millions": 1e6, "mn": 1e6, "mns": 1e6,
              "billion": 1e9, "billions": 1e9}
_UNIT_RE = r"(crores?|crs\.?|cr\.?|lakhs?|lacs?|millions?|mns?|billions?)"
#: Parsed amounts above Rs 5 lakh crore are flagged suspect and excluded
#: from value features (see build_events / build_monthly_features).
AMOUNT_SUSPECT_LIMIT = 5e12
_AMOUNT_CONTEXT = (
    r"(?:worth|valued\s+at|valued|aggregate\s+(?:value|amount|consideration)|"
    r"contract\s+value|order\s+value|amounting\s+to|consideration\s+of|"
    r"issue\s+size|order\s+inflow\s+of|capex\s+of|investment\s+of)"
)
_AMOUNT_A = re.compile(
    _AMOUNT_CONTEXT + r"\s*(?:rs\.?|inr|rupees)?\s*" + _NUM + r"\s*" + _UNIT_RE + r"\b",
    re.I)
_AMOUNT_B = re.compile(r"(?:rs\.?|inr|rupees)\s*" + _NUM + r"\s*" + _UNIT_RE + r"\b", re.I)
_AMOUNT_B2 = re.compile(_NUM + r"\s*" + _UNIT_RE + r"\b", re.I)
_AMOUNT_C = re.compile(r"(?:rs\.?|inr|rupees)\s*" + _NUM + r"\b", re.I)
_PER_SHARE_RE = re.compile(r"per\s+(?:equity\s+)?share|face\s+value", re.I)
_USD_RE = re.compile(r"(?:\$|usd|us\s*dollar|€|eur|euro|gbp|pound\s+sterling)", re.I)


def _to_float(num: str) -> float:
    return float(str(num).replace(",", "").replace(" ", ""))


def _valid_grouping(num: str) -> bool:
    """True when a comma-grouped number follows Indian or Western grouping.

    Malformed groups ("28,00,0000") are unparseable (None upstream), never
    silently re-read as a sub-token ("0000" -> 0.0).
    """
    intpart = str(num).split(".")[0].replace(" ", "")
    if "," not in intpart:
        return intpart.isdigit()
    g = intpart.split(",")
    if not all(x.isdigit() for x in g):
        return False
    western = len(g[0]) <= 3 and all(len(x) == 3 for x in g[1:])
    indian = len(g) >= 2 and len(g[-1]) == 3 and all(len(x) == 2 for x in g[1:-1]) and len(g[0]) <= 3
    return western or indian


def _apply_unit(base: float, unit: str) -> float:
    """Multiply by the unit word, unless the number is already in rupees.

    A rupee figure already at crore scale followed by a spurious unit word
    ("Rs 7,50,00,00,000 crores") must not be multiplied again.
    """
    if base >= 1e7:
        return base
    return base * _UNIT_MULT[unit.lower().rstrip(".")]


def _amount_ok(text: str, num_start: int, end: int, value: float) -> bool:
    """Reject foreign-currency amounts and per-share/face-value figures.

    The currency guard looks only 15 characters before the number itself,
    so a dual-stated "USD 14.01 million / Rs 99.94 crore" still parses the
    rupee figure. Small bare amounts followed by "each" (face value per
    warrant/share) are rejected.
    """
    before = text[max(0, num_start - 15):num_start]
    if _USD_RE.search(before):
        return False
    after = text[end:end + 40]
    if _PER_SHARE_RE.search(after):
        return False
    if value < 100_000 and re.search(r"\beach\b", after[:25], re.I):
        return False
    return True


def parse_amount_inr(text) -> float:
    """First stated amount in ``text`` parsed to rupees (NaN when none).

    Priority: an amount tied to worth/valued/aggregate/order-value context,
    then an Rs/INR amount with a crore/lakh/million/billion unit, then any
    bare number with a unit, then a bare Rs/INR figure (Indian comma
    formatting allowed). Per-share and face-value figures are skipped and
    dollar amounts are not converted (returned as no amount), so a parsed
    value is always rupees as stated. Word numbers ("two hundred crore")
    are not parsed.
    """
    s = clean_text(text)
    if not s:
        return np.nan
    for m in _AMOUNT_A.finditer(s):
        if not _valid_grouping(m.group(1)):
            continue
        v = _apply_unit(_to_float(m.group(1)), m.group(2))
        if _amount_ok(s, m.start(1), m.end(), v):
            return v
    for rgx in (_AMOUNT_B, _AMOUNT_B2):
        for m in rgx.finditer(s):
            if not _valid_grouping(m.group(1)):
                continue
            v = _apply_unit(_to_float(m.group(1)), m.group(2))
            if _amount_ok(s, m.start(1), m.end(), v):
                return v
    for m in _AMOUNT_C.finditer(s):
        if not _valid_grouping(m.group(1)):
            continue
        v = _to_float(m.group(1))
        # bare figures below Rs 1 lakh with no unit word are truncated-unit
        # or face-value artefacts (e.g. "Rs 61.77 Mn" before Mn parsing)
        if v < 100_000:
            continue
        if _amount_ok(s, m.start(1), m.end(), v):
            return v
    return np.nan


_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_MONTH_RE = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE_PATTERNS = [
    re.compile(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\b"),
    re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + _MONTH_RE + r"\s*,?\s*(\d{4})\b", re.I),
    re.compile(r"\b" + _MONTH_RE + r"\s+(\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(\d{4})\b", re.I),
    re.compile(r"\b(\d{1,2})\-([A-Za-z]{3,9})\-(\d{4})\b"),
]


def _month_no(name: str) -> int | None:
    return _MONTHS.get(str(name).lower()[:3])


def parse_board_meeting_date(text) -> pd.Timestamp:
    """Announced board-meeting date stated in ``text`` (NaT when none found).

    Handles DD/MM/YYYY, DD-MM-YYYY, "12 February 2020", "February 12, 2020"
    (ordinals allowed) and DD-Mon-YYYY. When several dates appear, the one
    nearest a scheduled/held/meeting phrase wins. Years are restricted to
    2019-2028 so period-ends in results text are not mistaken for meetings
    when a meeting-phrase date exists.
    """
    s = clean_text(text)
    if not s:
        return pd.NaT
    found: list[tuple[int, pd.Timestamp]] = []
    for pat in _DATE_PATTERNS:
        for m in pat.finditer(s):
            g = m.groups()
            try:
                if pat is _DATE_PATTERNS[0]:
                    d = pd.Timestamp(int(g[2]), int(g[1]), int(g[0]))
                elif pat is _DATE_PATTERNS[1]:
                    mo = _month_no(g[1])
                    if mo is None:
                        continue
                    d = pd.Timestamp(int(g[2]), mo, int(g[0]))
                elif pat is _DATE_PATTERNS[2]:
                    mo = _month_no(g[0])
                    if mo is None:
                        continue
                    d = pd.Timestamp(int(g[2]), mo, int(g[1]))
                else:
                    mo = _month_no(g[1])
                    if mo is None:
                        continue
                    d = pd.Timestamp(int(g[2]), mo, int(g[0]))
            except (ValueError, OverflowError):
                continue
            if 2019 <= d.year <= 2028:
                found.append((m.start(), d))
    if not found:
        return pd.NaT
    low = s.lower()
    best, best_score = None, -1.0
    for pos, d in found:
        ctx = low[max(0, pos - 60):pos + 10]
        score = 0.0
        for kw in ("scheduled on", "will be held on", "to be held on", "held on", "meeting on"):
            if kw in ctx:
                score = 2.0
                break
        if "meeting" in ctx:
            score = max(score, 1.0)
        if score > best_score:
            best, best_score = d, score
    return best if best is not None else pd.NaT


# --------------------------------------------------------------------------- #
# Rule-based classifier (explicit regexes, fixed precedence)
# --------------------------------------------------------------------------- #
def _has(pat: str, t: str) -> bool:
    return re.search(pat, t) is not None


_FRAUD_RE = r"\bfraud\b|\bwilful\s+defaulter\b"
_DEFAULT_RE = r"(\bdefault(s|ed)?\b.*\b(payment|loan|interest|principal|repayment|debt|amount)\b|\b(payment|loan)\s+default\b|\bdefaults?\s+on\s+(payment|interest)|\bdefaults?\s+in\s+(payment|repayment)|\binsolvenc\w+|\bcorporate\s+insolvency\s+resolution\b|\bcirp\b|\bnon[-\s]?performing\s+asset|\bnpa\b)"
_AUDITOR_RESIGN_RE = r"(resign\w*.{0,80}auditor|auditor.{0,80}resign\w*)"
_KMP_RESIGN_RE = r"(resign\w*.{0,80}(director|company\s+secretary|compliance\s+officer|\bcfo\b|chief\s+\w+|key\s+managerial|\bkmp\b|managing\s+director|whole[-\s]?time\s+director)|(director|company\s+secretary|compliance\s+officer|\bcfo\b|key\s+managerial|\bkmp\b).{0,80}resign\w*)"
_REGULATORY_RE = r"((sebi|\bbse\b|\bnse\b|stock\s+exchange|exchange|market\s+regulator).{0,80}(penal\w+|fine|impos\w+|debar\w+|restrain\w+|show\s+cause|suspend\w+|direct\w+\s+.{0,30}not\s+to)|(penal\w+|fine)\s+(imposed|levied).{0,60}(sebi|\bbse\b|\bnse\b|exchange)|show\s+cause\s+notice.{0,60}(sebi|\bbse\b|\bnse\b|exchange)|enforcement\s+directorate.{0,80}(investigat\w+|attach\w+|seiz\w+|provisional)|investigation\s+by\s+(sebi|enforcement\s+directorate|\bed\b))"
_RESULTS_RE = r"((board\s+meeting|meeting\s+of\s+the\s+board).{0,120}(result|financial\s+result|audited\s+accounts|to\s+declare|consider.{0,60}result)|(consider|scheduled|intimation).{0,80}(financial\s+results?|quarterly\s+results?|audited\s+results?|annual\s+audited).{0,80}(board|meeting))"
_ORDER_STRONG_RE = r"(award[_ ]of[_ ]order|receipt\s+of\s+order|order\s+(win\w*|won|bagged|received|awarded|inflow|booking)|win\w*\s+.{0,40}(orders?|contracts?)\b|contracts?\s+(win|wins|won)\b|bag\w*\s+.{0,40}orders?\b|secur\w+\s+.{0,40}(orders?|contracts?)\b|receiv\w+\s+.{0,40}(orders?|work[-\s]+order|letter\s+of\s+(intent|award))|work[-\s]+order|letter\s+of\s+(intent|award)|\bloa\b|orders?\s+worth|contract(s)?\s+(awarded|worth|valued)|award\w*\s+.{0,40}contracts?\b|new\s+orders?\b|order\s+bookings?\s+of|sign\w*\s+.{0,40}(supply\s+contract|service\s+contract|contract\s+worth)|enter\w*\s+into\s+.{0,40}contracts?\b)"
#: Strong commercial cue that rescues a tax/tribunal-token announcement
#: (bare "supply"/"contract" words do not: tax demand orders mention both).
_ORDER_COMMERCIAL_STRONG_RE = r"(work[-\s]+order|purchase\s+order|supply\s+(contract|order|agreement)s?\b|contracts?\s+(won|wins|win|awarded|worth|valued)\b|letter\s+of\s+(intent|award)|\bloa\b|bag\w*\s+.{0,40}orders?\b|win\w*\s+.{0,40}(orders?|contracts?)\b|enter\w*\s+into\s+.{0,40}contracts?\b|sign\w*\s+.{0,40}(supply\s+contract|service\s+contract|contract\s+worth))"
_COURT_ORDER_RE = r"(nclt|court|tribunal).{0,40}order|order\s+dated|dated\s+\d{1,2}."
_CAPEX_RE = r"(\bcapex\b|capital\s+expenditure.{0,60}(approv\w+|plan|project|invest\w+|announc\w+)|capacity\s+(expansion|addition|enhancement|augmentation|increase|added)|expansion\s+of\s+.{0,40}capacity|expand\w+\s+.{0,40}(capacity|manufacturing)|doubl\w+\s+.{0,40}capacity|capacity\s+.{0,40}doubl\w+|new\s+(plant|factory|units?\b|facility|manufacturing\s+facility|manufacturing\s+plant)|set\w*\s+up\s+.{0,40}(plant|factory|units?\b|facility)|setting\s+up\s+.{0,40}(plant|factory)|greenfield|brownfield|\bcommission(?:ing|ed)\s+.{0,60}(plant|capacity|units?\b|facility)|(plant|capacity).{0,40}\bcommissioned|inaugur\w+\s+.{0,40}(factory|plant|facility|units?\b)|commencement\s+of\s+(commercial\s+)?(production|operations).{0,60}(plant|facility|\bunit\b|capacity)|commenc\w+\s+(production|operations).{0,40}(plant|facility|\bunit\b))"
_ACQUISITION_RE = r"(\bacquis\w+|acquir\w+\s+.{0,40}stake|stake\s+.{0,40}acquir\w+|majority\s+stake|merger|amalgamation|takeover|purchase\s+of\s+.{0,40}stake)"
_SAST_BOILER_RE = r"(exchange\s+has\s+received\s+the\s+disclosure|disclosure\s+under\s+regulation\s+29|cost\s+of\s+acquisition\s+of\s+equity)"
_ESOP_RE = r"(allotment\s+of\s+(esop|esps|espp)|shares\s+granted\s+to\s+the\s+eligible\s+employees|scheme\s+of\s+arrangement\s+to\s+shareholders|stock\s+option)"
_FUNDRAISE_PATTERNS = [
    ("qip", r"(\bqip\b|qualified\s+institutional\s+placement|institutional\s+placement|qualified\s+institutional\s+buyers)"),
    ("rights", r"(rights?\s+issue)"),
    ("ncd", r"(non[-\s]?convertible\s+debentures?|\bncds?\b|issue\s+of\s+.{0,40}debentures?|debentures?\s+.{0,40}issue)"),
    ("warrants", r"((issue|allotment|issu\w+|allott\w+).{0,50}warrants?|warrants?.{0,50}(allott\w+|convert\w+|issue)|issue\s+of\s+warrants?)"),
    ("preferential", r"(preferential\s+(allotment|issue|offer|basis))"),
    ("fpo", r"(\bfpo\b|further\s+public\s+offer)"),
    ("other", r"(fund[-\s]?raising|raising\s+of\s+funds|raise\s+.{0,30}funds|fund[-\s]?rais\w+\s+committee|proposals?\s+for\s+fund)"),
]
_NCD_NEG_RE = r"(no\s+(outstanding|non[-\s]?convertible)|does\s+not\s+have\s+any\s+outstanding|nil\s+outstanding)"
_RATING_RE = r"(credit\s+rating|(issuer\s+rating|long[-\s]?term\s+rating|bank\s+facilit\w+\s+rating).{0,80}(affirm\w+|revis\w+|assign\w+|upgrad\w+|downgrad\w+|outlook)|(affirm\w+|revis\w+|upgrad\w+|downgrad\w+).{0,60}(credit\s+rating|issuer\s+rating|outlook))"
_ESG_RE = r"\besg\s+rating\b"

#: Round 7 shared non-event guard (order_win / fundraise / capex alike):
#: cancellation/withdrawal/termination/annulment, penalty/show-cause/
#: interim-order/demand-notice/adjudication, clarification of news/
#: rumour/price movement, shareholding pattern, meeting intimations or
#: cancellations with no outcome, and L1 declarations (incl. the OCR
#: form "declared as LI"). A row matching a family is not an event of
#: the class unless it also carries a fresh-action cue (company-voice
#: announcement of a new order/raise/capex, assessed outside quoted
#: news references) AND no cancellation-family word.
_CANCEL_WORD_RE = r"\bcancell\w+|\bwithdraw\w*|\bterminat\w+|\bannul\w*|\brevok\w*"
_SHARED_PENALTY_RE = r"penalty\s+orders?\b|show\s+cause|interim\s+order|demand\s+notice|adjudicat\w+"
_SHARED_CLARIFY_RE = (r"clarification\s+(?:on|sought|regarding|from|in\s+relation\s+to)\b"
                      r"|clarification.{0,60}\brumou?rs?\b|\brumou?rs?\b.{0,60}clarification"
                      r"|news\s+item|media\s+report|price\s+movement|spurt\s+in\s+volume")
_SHARED_SHAREHOLDING_RE = r"shareholding\s+pattern"
_SHARED_L1_RE = (r"declare\w*.{0,80}\bl[-\s]*1\b|declare\w*.{0,80}\bas\s+li\b"
                 r"|(?:declare\w*|emerg\w+|identified)\s+as\s+(?:the\s+)?(?:l[-\s]*1|lowest)\b"
                 r"|\bl[-\s]*1\b.{0,40}(?:bidder|declare\w*)|lowest\s+bidder\b")
#: A same-text announcement of a NEW raise (board approval, allotment,
#: issue opening or pricing of an issue) -- rescues a Reg-32 statement
#: and counts as the fundraise fresh-action cue.
_NEW_RAISE_RE = (r"(?:issue\s+opening|opening\s+of\s+(?:the\s+)?issue|pricing\s+of\s+(?:the\s+)?issue"
                r"|approv\w+.{0,80}(?:qip|qualified\s+institutional|rights?\s+issue"
                r"|preferential\s+(?:issue|allotment|offer)|fund[-\s]?rais\w+"
                r"|issue\s+of\s+(?:equity|shares|non[-\s]?convertible|debentures?)"
                r"|non[-\s]?convertible\s+debentures?|debentures?\s+on\s+private\s+placement)"
                r"|board\s+approv\w+.{0,80}(?:issues?\s+of\s+(?:shares?|equity|debentures?)|allotment)"
                r"|allot\w+.{0,80}(?:equity\s+shares?|debentures?|ncds?\b|warrants?|shares?\s+on\s+(?:a\s+)?preferential)"
                r"|propos\w+\s+to\s+(?:issue|raise))")


def _strip_quoted(t: str) -> str:
    """Text outside quoted references, for fresh-action assessment.

    A clarification headline quoting a news title ("NTPC Form JV For
    Setting Up ... Plant") must not supply its own fresh cue from the
    quoted words. Opening quotes at a word boundary only, so
    contractions ("company's") are untouched; an unclosed quote after
    "quoting" drops the rest of the text.
    """
    # bse_ann headlines store literal \x27 / \x22 escape sequences for
    # quotes; normalise them before stripping quoted references.
    t = t.replace("\\x27", "'").replace("\\x22", '"')
    t = re.sub(r"https?://\S+|www\.\S+", " ", t)
    s = re.sub(r"(^|\s)'[^']*'(?=[\s\.,]|$)", r"\1 ", t)
    s = re.sub(r'(^|\s)"[^"]*"(?=[\s\.,]|$)', r"\1 ", s)
    m = re.search(r'\s"[^"]*$', s)
    if m:
        s = s[:m.start()]
    return s


def _fresh_action_cue(t: str, cls: str) -> bool:
    """Company-voice announcement of a new order / raise / capex."""
    ft = _strip_quoted(t)
    if cls == "order_win":
        return _has(r"(?:receiv\w+|bag\w+|won|wins?\b|secur\w+|award\w+|sign\w*|enter\w*)"
                    r".{0,80}(?:work[-\s]+orders?|purchase\s+orders?"
                    r"|supply\s+(?:contracts?|orders?|agreements?)|orders?\s+worth"
                    r"|contracts?\s+(?:worth|awarded|won|wins|valued)"
                    r"|letters?\s+of\s+(?:award|intent|acceptance)|\bloa\b|\bloi\b|new\s+orders?\b)"
                    r"|work[-\s]+orders?\b.{0,60}(?:receiv\w+|awarded|bagged)"
                    r"|\borders?\s+worth\b.{0,80}(?:rs\.?|inr|crores?|lakhs?)", ft)
    if cls == "fundraise":
        return _has(_NEW_RAISE_RE, ft) or _has(
            r"(?:consider\w*|approv\w+).{0,100}(?:fund[-\s]?rais\w+|raising\s+of\s+funds?"
            r"|proposals?\s+(?:for|of)\s+(?:fund|raising))"
            r"|(?:fund[-\s]?rais\w+|raising\s+of\s+funds?|rights?\s+issue|warrants?).{0,200}consider\w*"
            r"|fund[-\s]?rais\w+\s+committee.{0,80}(?:approv\w+|allot\w+|consider\w*)", ft)
    if cls == "capex":
        return _has(r"(?:approv\w+|announc\w+|commission\w+|inaugur\w+|construct\w+"
                    r"|set\w*\s+up|setting\s+up|expand\w+|capacity\s+(?:addition|expansion|augmentation)"
                    r"|capex\s+(?:of|plan|budget)|capital\s+expenditure\s+(?:plan|approv\w+))"
                    r".{0,80}(?:capex|capital\s+expenditure|capacity|plant|factory|units?\b|facility)"
                    r"|(?:capex|capital\s+expenditure|capacity|plant|factory|facility)"
                    r".{0,80}(?:approv\w+|commission\w+|announc\w+)", ft)
    return False


def _meeting_nonevent(t: str) -> bool:
    """Committee/board meeting intimation or cancellation, no outcome.

    A meeting intimation that states a proposal to consider (fund
    raising, capex, issue/allotment, results, dividend) is not caught.
    """
    if _has(r"(?:board|committee).{0,80}meeting.{0,80}(?:cancell\w+|postpon\w+|defer\w+)"
            r"|(?:cancell\w+|postpon\w+).{0,80}(?:board|committee).{0,40}meeting", t):
        return True
    if _has(r"(?:board|committee)\s+meeting", t) and _has(
            r"intimation|scheduled|to\s+be\s+held|will\s+be\s+held|convened|notice\s+of\s+(?:the\s+)?meeting", t):
        # A stated proposal keeps the row: a consider/approve verb tied
        # to the proposal anywhere in the text (the agenda list often
        # sits past the 100-char window), or the subject itself naming
        # the proposal ("Intimation for Issuance Of Equity Shares On
        # Preferential Basis", "Meeting Of Rights Issue Committee").
        if not _has(r"outcome|resolved|approv\w+.{0,80}(?:fund|capex|capacity|issue|allotment|dividend)"
                    r"|board\s+meeting\s+intimation\s+for\b.{0,250}(?:fund[-\s]?rais\w+|raising\s+of\s+funds?|raise\s+funds?|rights?\s+issue|warrants?|preferential|qip|debentures?|ncds?\b|further\s+public\s+offer|\bfpo\b|issu\w+\s+of)"
                    r"|(?:fund[-\s]?rais\w+|rights?\s+issue|preferential\s+issue|qualified\s+institutional\s+placement|\bqip\b)\s+committee\b"
                    r"|debentures?\b.{0,40}committee\b"
                    r"|committee\s+meeting\s+for\s+(?:raising|issuance|allotment|fund|debenture)"
                    r"|(?:fund[-\s]?rais\w+|raising\s+of\s+funds?|raise\s+funds?|rights?\s+issue|preferential|warrants?|\bqip\b|debentures?|ncds?\b|further\s+public\s+offer|\bfpo\b).{0,200}(?:board|committee)\s+meeting"
                    r"|(?:board|committee)\s+meeting.{0,200}(?:fund[-\s]?rais\w+|raising\s+of\s+funds?|raise\s+funds?|rights?\s+issue|preferential|warrants?|\bqip\b|debentures?|ncds?\b|further\s+public\s+offer|\bfpo\b)"
                    r"|consider\w*.{0,100}(?:fund[-\s]?rais\w+|raising\s+of\s+funds?|qip|preferential|rights|capex"
                    r"|capital\s+expenditure|capacity|issue|allotment|dividend|financial\s+results?)"
                    r"|proposals?\s+(?:for|of)\s+(?:fund|raising|capex|issue)"
                    r"|to\s+consider\s+(?:and\s+approve\s+)?(?:a\s+)?(?:[a-z]+\s+){0,4}"
                    r"(?:raising|issuance|issue|preferential|rights|qip|fund|capex|capacity|proposal)"
                    r"|(?:raising|issuance|issue)\s+of\s+(?:equity|shares?|non[-\s]?convertible|debentures?)"
                    r"|(?:issuance|issue|proposal)\s+of\s+(?:equity|shares?|non[-\s]?convertible|debentures?)"
                    r"|offering\s+of\s+(?:unlisted|non[-\s]?convertible|debentures?)"
                    r"|conversion\s+of\s+\d.{0,60}warrants?"
                    r"|including\s+.{0,60}(?:capex|capacity|fund)", t):
            return True
    return False


def _shared_nonevent(t: str, cls: str) -> bool:
    """Round-7 shared guard: True when ``t`` is not an event of ``cls``.

    Families: cancellation/withdrawal/termination/annulment; penalty
    order / show cause / interim order / demand notice / adjudication;
    clarification on/sought/regarding news, rumour or price movement
    (news item, media report, spurt in volume); shareholding pattern;
    committee/board meeting intimation or cancellation with no outcome;
    L1 declarations incl. the OCR "declared as LI" form. Rescued only by
    a fresh-action cue with no cancellation-family word (see above).
    """
    # Round 8: an order/contract/work order that is "yet to be received"
    # (lowest-bidder press release) is not yet a win, fresh cue or not.
    if cls == "order_win" and _has(
            r"(?:work[-\s]+order|contracts?|orders?).{0,80}yet\s+to\s+be\s+(?:receiv\w*|award\w*)"
            r"|yet\s+to\s+be\s+(?:receiv\w*|award\w*)", t):
        return True
    matched = (_has(_CANCEL_WORD_RE, t) or _has(_SHARED_PENALTY_RE, t)
               or _has(_SHARED_CLARIFY_RE, t) or _has(_SHARED_SHAREHOLDING_RE, t)
               or _has(_SHARED_L1_RE, t) or _meeting_nonevent(t))
    if not matched:
        return False
    if _has(_CANCEL_WORD_RE, t):
        return True
    if _has(_SHARED_CLARIFY_RE, t):
        # A clarification rescues only on a company-voice noun-form
        # fresh cue in the announcement's own text ("work order
        # received", "receipt of letter of award", board approval of
        # capex) -- never on words inside the referenced news item,
        # its URL slug, or a headline the exchange is asking about
        # ("has received only bid opening information ...").
        ft = _strip_quoted(t)
        if cls == "order_win":
            return not _has(r"(?:work[-\s]+orders?|purchase\s+orders?|letters?\s+of\s+awards?|\bloa\b)"
                            r".{0,60}(?:receiv\w+|has\s+been\s+received)"
                            r"|receipt\s+of\s+(?:a\s+)?(?:letters?\s+of\s+awards?|work\s+orders?)", ft)
        if cls == "capex":
            return not _has(r"(?:approv\w+.{0,80}(?:capex|capital\s+expenditure|capacity\s+(?:expansion|addition))"
                            r"|(?:capex|capital\s+expenditure).{0,60}approv\w+)", ft)
        if cls == "fundraise":
            return not _has(r"approv\w+.{0,80}(?:qip|rights?\s+issue|preferential\s+(?:issue|allotment)"
                            r"|fund[-\s]?rais\w+|issue\s+of\s+(?:equity|shares|debentures?))", ft)
        return True
    # Round 8: a "Letter of Acceptance (LOA) for ..." subject rescues an
    # L1/lowest-bidder reference (the LOA itself is the award; da328587).
    if cls == "order_win" and _has(_SHARED_L1_RE, t) and _has(
            r"letters?\s+of\s+acceptance\s*\(?\s*loa\s*\)?\s+for\b", t):
        return False
    if _fresh_action_cue(t, cls):
        return False
    return True


def match_fundraise_type(t: str) -> str:
    """Fund-raise type from lowered text, '' when no fund raise is stated.

    Instrument beats route (a preferential allotment of warrants is
    ``warrants``). ESOP/scheme allotments and "no outstanding NCD"
    compliance lines are not fund raises.
    """
    if _has(_ESOP_RE, t) and not _has(r"\b(qip|preferential|rights?\s+issue|warrants?|debentures?|fund[-\s]?raising)\b", t):
        return ""
    # Round 8: a preferential issue for consideration other than cash
    # (share swap for an acquisition) raises no cash (f5d0906b).
    if _has(r"consideration\s+other\s+than\s+cash", t):
        return ""
    # Reg-32 deviation/variation statements (incl. the slash variant
    # "utilisation/ deviation of funds"), utilisation certificates and
    # monitoring-agency reports report on a past raise; they are not new
    # fund-raise announcements. Withdrawn issues are not raises either.
    # Monitoring-agency wording runs both ways ("report of the monitoring
    # agency", "monitoring agency's statement" as well as the adjacent
    # form); appointment/termination/resignation of the agency is likewise
    # a post-raise compliance step, not the raise itself.
    # Round 7 Reg-32 exclusion: a Regulation-32 statement (deviation/
    # variation/derivation or its non-applicability, a "not raised any
    # money/funds" nil return, "fully utilised" / utilisation-of-proceeds
    # confirmations, a statement/declaration of the proceeds of a PAST
    # issue, or a variation in the objects/terms of an existing issue)
    # reports on a past raise -- or on no raise at all; it is not a new
    # fund-raise announcement unless the same text announces a NEW raise
    # (board approval / allotment / opening / pricing of an issue).
    # Round 6 patterns are kept inside the cue (derivation mis-spelling,
    # deviation/variation statements, utilisation wording).
    # Hard cues never announce a new raise: deviation/derivation/
    # utilisation wording, fully-utilised and utilisation-of-proceeds
    # confirmations, and variation in the objects/terms of an existing
    # issue all report on a past raise (a historical "allotment of ..."
    # mention inside such a statement does not rescue it).
    if _has(r"(deviation|derivation|utili[sz]ation)", t) \
            or _has(r"fully\s+utili[sz]\w*|utili[sz]ation\s+of\s+(?:issue\s+)?proceeds", t) \
            or _has(r"variation\s+in\s+(?:terms|objects)\b|variation\s+of\s+objects\b"
                    r"|variation.{0,60}(?:objects|terms)\s+of\s+(?:the\s+)?(?:rights\s+issue|issue|preference)", t):
        return ""
    # Soft Reg-32 cues (the regulation reference itself, a "not raised
    # any money/funds" nil return, a statement/declaration of the
    # proceeds of a past issue) yield only to a same-text announcement
    # of a NEW raise in the strict sense: issue opening/pricing, a
    # proposal to issue/raise, or board approval of the new issue.
    _reg32_soft = (
        _has(r"non[-\s]?applicability.{0,80}(?:derivation|deviation|variation)"
             r"|(?:derivation|deviation|variation).{0,80}non[-\s]?applicability"
             r"|statement.{0,60}(?:derivation|variation)"
             r"|(?:derivation|variation).{0,60}statement"
             r"|statement\s+(?:on\s+|of\s+)?(?:deviation|variation)"
             r"|(?:deviation|variation)\s+statement", t)
        or _has(r"reg(?:ulation)?\.?\s*32(?!\d)", t)
        or _has(r"not\s+raised\s+(?:any\s+)?(?:money|funds?)\b", t)
        or _has(r"statement.{0,60}proceeds\s+of\s+(?:the\s+)?(?:issue|preferential|qip|rights)"
                r"|(?:declare\w+|confirm\w+).{0,80}proceeds\s+of\s+(?:the\s+)?"
                r"(?:issue|preferential\s+issue|issue\s+proceeds)", t))
    _new_raise_strict = _has(
        r"(?:issue\s+opening|opening\s+of\s+(?:the\s+)?issue|pricing\s+of\s+(?:the\s+)?issue"
        r"|propos\w+\s+to\s+(?:issue|raise)"
        r"|board\s+approv\w+.{0,60}(?:qip|rights?\s+issue|preferential\s+(?:issue|allotment)"
        r"|fund[-\s]?rais\w+|issue\s+of\s+(?:equity|shares|non[-\s]?convertible|debentures?)))", t)
    if _reg32_soft and not _new_raise_strict:
        return ""
    if _has(r"monitoring\s+agency", t) and _has(
            r"(report|statement|appointment|termination|resign\w+|undertaking|agreement).{0,60}monitoring\s+agency|monitoring\s+agency.{0,60}(report|statement|appointment|termination|resign\w+|agreement)", t) \
            and not _has(r"issue\s+opening|opening\s+of\s+the\s+issue|propos\w+\s+to\s+(issue|raise)", t):
        return ""
    if _has(r"withdraw\w*.{0,50}(issue|allotment|preferential|qip|rights)", t):
        return ""
    # Explicit no-raise replies ("not planning to raise funds pursuant
    # to preferential issue") are negations, not fund-raise proposals.
    if _has(r"(not\s+planning\s+to\s+(raise|issue)|no\s+proposal\s+to\s+(raise|issue)"
            r"|does\s+not\s+propose\s+to\s+(raise|issue)|not\s+proposing\s+to\s+(raise|issue))", t):
        return ""
    # Outbound investment: subscribing to a subsidiary/associate/JV's
    # rights issue spends the company's funds; it is not the company
    # raising funds. An explicit rights issue of the company itself
    # (its own raise, e.g. subscription-period/basis-of-allotment
    # process rows carry no subsidiary object) is preserved.
    _sub = r"(subsidiary|associate|joint\s+venture|\bwos\b)"
    _inv_sub = r"(investment|invest\w*|subscription|subscrib\w*|participat\w*|infusion)"
    _own_rights = _has(r"rights?\s+issue\s+of\s+(?:the\s+)?(?:listed\s+)?company\b"
                       r"|company'?s\s+(?:own\s+)?rights?\s+issue", t)
    # Round 6: "participating in the rights issue of our subsidiary",
    # "infusion of capital (via right issue) in [subsidiary]", subscription
    # to a subsidiary's instruments offered on rights terms, and a
    # subsidiary that "has made a right issue offer to strategic
    # investors" all spend/raise the subsidiary's funds, not the listed
    # company's. The 140-char chain is kept, and the subject-level
    # co-occurrence (subsidiary/associate token + rights issue +
    # invest/subscribe/participate/infusion token anywhere in the
    # NEWSSUB+HEADLINE text) catches headlines truncated past 140 chars.
    if ((_has(rf"{_inv_sub}.{{0,140}}{_sub}.{{0,140}}rights?\s+issue"
              rf"|{_sub}.{{0,140}}{_inv_sub}.{{0,140}}rights?\s+issue"
              rf"|{_inv_sub}.{{0,140}}rights?\s+issue.{{0,140}}{_sub}"
              rf"|{_sub}.{{0,140}}rights?\s+issue.{{0,140}}{_inv_sub}"
              rf"|rights?\s+issue.{{0,140}}{_sub}.{{0,140}}{_inv_sub}", t))
            or (_has(_sub, t) and _has(r"rights?\s+issue", t)
                and _has(_inv_sub, t))) \
            and not _own_rights:
        return ""
    # NCD servicing is repayment/compliance, not raising: Reg-57
    # certificates and intimations, interest/premium payment and
    # record-date notices, interest-rate revisions, payment-term
    # rescheduling, refinancing of existing debt, and redemption /
    # repayment / pre-payment of debentures. Historical "issued ...
    # allotment of ..." mentions do not rescue them. Hard servicing
    # triggers yield to an allotment announcement voice (allotment on
    # partly-paid balance payment, allotment with record dates, fresh
    # issue voice); redemption/repayment yields only to a fresh-issue
    # cue (allotment/issue of NEW debentures, refinance by new issue).
    # "Redeemable"/"principal protected" debentures are unaffected (no
    # redemption or servicing word).
    if _has(r"(debentures?|ncds?)\b", t):
        # Round 8: settlement of debentures under an approved resolution
        # plan is a plan settlement, not a fund raise (468a47a5).
        if _has(r"settlement.{0,200}resolution\s+plan|resolution\s+plan.{0,200}settlement", t):
            return ""
        _allot_voice = _has(r"allot\w*\s+of\s+.{0,60}(debentur|ncds?|equity|shares)", t)
        _fresh_issue = _has(r"allot\w*.{0,80}\b(new|fresh)\b|(issue|issuance)\s+of\s+.{0,60}(new|fresh)\s+.{0,40}(debentur|ncds?)|refinanc\w+.{0,60}(issue|issuance|new)", t)
        _ncd_hard = _has(r"(certificate.{0,60}(interest|principal|payment)"
                         r"|(interest|principal)\s+payment|interest\s+payment"
                         r"|payment\s+of\s+(?:\w+[-\w]*\s+){0,3}(interest|principal|premium|coupon)"
                         r"|payment\s+of\s+.{0,80}(debentures?|ncds?)\b"
                         r"|coupon\s+payment|interest\s*/\s*premium|record\s+date"
                         r"|regulation\s*57|reg\.\s*57|compliance[-\s]*57\b|\b57\s*\(\d\)"
                         r"|pre[-\s]?pay\w+|timely\s+payment\s+of|payment\s+to\s+(the\s+)?holders?"
                         r"|notice\s+for\s+payment|reschedul\w+|payment\s+terms"
                         r"|modif\w*.{0,80}(debentur|ncds?)|(debentur|ncds?).{0,80}modif\w*"
                         r"|(revision|revised|revising).{0,40}interest\s+rate|interest\s+rate.{0,40}(revision|revised)"
                         r"|coupon\s+rate.{0,80}(change|modif\w*|alter\w*|revis\w*)"
                         r"|(change|modif\w*|alter\w*|revis\w*).{0,80}coupon\s+rate"
                         r"|regulation\s*52\s*\(\s*(?:4|5)\s*\)|reg\.?\s*52\s*\(\s*(?:4|5)\s*\)"
                         r"|regulation\s*54\b|reg\.?\s*54\b"
                         r"|regulation\s*61\s*\(\s*4\s*\)|reg\.?\s*61\s*\(\s*4\s*\)"
                         r"|regulation\s*7\s*\(\s*3\s*\)|reg\.?\s*7\s*\(\s*3\s*\)"
                         r"|asset\s+cover|certificate.{0,60}debenture\s+trustee|debenture\s+trustee.{0,60}certificate"
                         r"|sebi\s+circular\s+dated\s+may\s*19,?\s*2022"
                         r"|reporting\s+of\s+.{0,100}(debentur|ncds?)|data\s+pertaining\s+to\s+.{0,60}(debentur|ncds?)"
                         r"|compliance\s+certificate.{0,120}(debentur|ncds?)|(debentur|ncds?).{0,120}compliance\s+certificate"
                         r"|refinanc\w+|takeover\s+of\s+existing)", t)
        _ncd_redeem = _has(r"(redemption|redeemed|redeeming|re[-\s]?(pay\w+|pai\w+))", t)
        _ncd_repurchase = _has(r"(?:repurchas\w*|re[-\s]?purchas\w*).{0,80}(debentur|ncds?)|(debentur|ncds?).{0,80}(?:repurchas\w*|re[-\s]?purchas\w*)", t)
        if _ncd_redeem and not _fresh_issue:
            return ""
        if _ncd_repurchase and not _fresh_issue:
            return ""
        if _ncd_hard and not _allot_voice and not _fresh_issue:
            return ""
    # Large-corporate templates under the SEBI DDHS circular (2018/144):
    # initial/annual confirmations of identified or not-large-corporate
    # status ("does not fall under the category", "not being a large
    # corporate", applicability framework) trigger the fund-raising
    # pattern only via the circular title. A concrete raise cue
    # (QIP/rights/preferential/warrants/allotment/issue of shares or
    # debentures) preserves a genuine raise that mentions the status.
    if _has(r"large\s+(corporates?|entity|entities|companies)\b", t) and _has(
            r"(disclos\w+|confirm\w+|identified|applicab\w+|categor\w+|criteria"
            r"|does\s+not\s+fall|not\s+fall\w*|not\s+being|not\s+a\s+large"
            r"|non[-\s]?applicability|annual|initial|declaration|undertaking"
            r"|2018/144|ddhs|fund\s+raising\s+by\s+issuance\s+of\s+debt\s+securities\s+by\s+large"
            r"|not\s+obliged|threshold)", t) \
            and not _has(r"(\bqip\b|preferential|rights?\s+issue|warrants?|further\s+public\s+offer|\bfpo\b|allotment"
                         r"|issue\s+of\s+(equity|shares|non[-\s]?convertible|debentures?|ncds?)"
                         r"|propos\w+\s+to\s+(issue|raise)|raising\s+of\s+funds\s+through|funds?\s+raised\s+through)", t):
        return ""
    # DDHS-circular templates whose large-entity phrase is elided in the
    # truncated headline (non-applicability / applicability /
    # disclosure-confirmation / Chapter-XIV reporting rows citing
    # 2018/144 or a DDHS circular, with no concrete instrument cue).
    if _has(r"\bddhs\b|2018/144", t) and _has(
            r"(non[-\s]?applicability|applicab\w+|disclos\w+|confirm\w+|declaration"
            r"|reporting|half\s+yearly|chapter\s+xiv|outstanding"
            r"|fund\s+raising\s+by\s+issuance)", t) \
            and not _has(r"(\bqip\b|preferential|rights?\s+issue|warrants?|further\s+public\s+offer|\bfpo\b|allotment"
                         r"|issue\s+of\s+(equity|shares|non[-\s]?convertible|debentures?|ncds?)"
                         r"|issuance\s+of\s+.{0,60}(non[-\s]?convertible|debentures?|ncds?)"
                         r"|private\s+placement|propos\w+\s+to\s+(issue|raise))", t):
        return ""
    for typ, pat in _FUNDRAISE_PATTERNS:
        if typ == "ncd" and _has(_NCD_NEG_RE, t) and not _has(r"(issue|issu\w+|propos\w+).{0,60}debenture|debenture.{0,40}issue", t):
            continue
        # NCD servicing (certificates, payment/record-date intimations,
        # prepayment, redemption) is excluded at function top; historical
        # "issued on private placement" mentions no longer rescue it.
        # a credit-rating action on existing debentures is not a raise
        if typ == "ncd" and _has(r"rating", t) and not _has(
                r"(issue|issu\w+|allot\w+|propos\w+|private\s+placement).{0,60}debenture|debenture.{0,40}(issue|allot\w+)", t):
            continue
        if _has(pat, t):
            return typ
    return ""


def classify_announcement(newssub, headline) -> tuple[str, str]:
    """Primary event class for one announcement, by fixed precedence.

    Text is NEWSSUB + HEADLINE cleaned and lowered (NEWSSUB carries the
    subject on most BSE rows; HEADLINE carries the amount/narrative).
    Precedence: adverse (fraud/default, auditor resign, KMP resign,
    regulatory) > results meeting > fund raise > order win > capex >
    acquisition > buyback > dividend > credit rating > other.
    Returns ``(event_class, fundraise_type)`` (type '' unless fundraise).
    """
    t = (clean_text(newssub) + " " + clean_text(headline)).lower()
    return _classify_lowered(t, clean_text(headline).lower())


def _classify_lowered(t: str, hl_low: str = "") -> tuple[str, str]:
    """Precedence battery on already-cleaned, lowered text."""
    if not t:
        return "other", ""
    # Cheap substring gates (supersets of each regex's triggers) keep the
    # full regex battery off rows that cannot match it.
    if "fraud" in t or "wilful" in t or "default" in t or "insolven" in t \
            or "cirp" in t or "npa" in t or "non-performing" in t or "non performing" in t:
        fraud = _has(_FRAUD_RE, t)
        if fraud or _has(_DEFAULT_RE, t):
            return ("adverse_fraud" if fraud else "adverse_default"), ""
    if "auditor" in t and "resign" in t and _has(_AUDITOR_RESIGN_RE, t):
        return "adverse_auditor_resign", ""
    if "resign" in t and _has(_KMP_RESIGN_RE, t):
        return "adverse_kmp_resign", ""
    if any(k in t for k in ("penal", "show cause", "enforcement directorate",
                             "debar", "restrain", "investigation by", "fine")) \
            and _has(_REGULATORY_RE, t):
        return "adverse_regulatory", ""
    if ("result" in t or "audited accounts" in t) and _has(_RESULTS_RE, t):
        return "results_meeting", ""
    if any(k in t for k in ("qip", "institutional", "preferential", "rights issue",
                             "right issue", "debenture", "ncd", "warrant",
                             "fund", "further public offer", "fpo")):
        ftype = match_fundraise_type(t)
        if ftype and not _shared_nonevent(t, "fundraise"):
            return "fundraise", ftype
    if "order" in t or "contract" in t or "letter of" in t or "loa" in t:
        t_order = re.sub(r"\bin\s+order\s+to\b", "inorderto", t)
        # a tax/adjudicating-authority order (GST, income-tax, SEBI, SAT,
        # court, tribunal, Lok Adalat, arbitration, adjudication, ED,
        # regional-director/MCA orders, bare or qualified forms alike) is
        # not a commercial order win, unless a commercial cue is present
        # (work/purchase order, supply, contract, LOA/letter of award).
        # An amendment to an existing agreement is not a new order either.
        _auth = (r"(commissioner|commercial\s+tax(?:es)?|service\s+tax"
                 r"|income\s+tax|customs|central\s+excise"
                 r"|securities\s+and\s+exchange\s+board\s+of\s+india"
                 r"|trade\s*(?:&|and)\s*taxes"
                 r"|tax\s+(department|officer)|appellate\s+authority|\bsebi\b|\bsat\b"
                 r"|securities\s+appellate\s+tribunal|lok\s+adalat|arbitrat\w+|competition\s+commission"
                 r"|adjudicat\w+|enforcement\s+directorate|\bed\b"
                 r"|regional\s+director|\bcourt\b|\btribunal\b)")
        _commercial = _has(r"(work[-\s]+order|purchase\s+order|supply|contracts?\b"
                           r"|letter\s+of\s+(intent|award)|\bloa\b)", t_order)
        # Bare "gst" only at tight proximity to "order" here ("GST order
        # received"); prefixed CGST-family forms are document-level below,
        # so a genuine "order worth ... inclusive of GST" price survives.
        # A parenthetical GST price phrase ("(with GST)", "incl GST",
        # "(exclusive of GST)") is a price, not a tax authority: drop
        # those phrases before the tax-order proximity tests (round-7
        # lost-wins audit; "GST order received" still fires).
        t_gst = re.sub(r"\((?:with|incl\.?|including|excluding|excl\.?|exclusive\s+of)[^)]{0,16}?gst[^)]{0,12}\)"
                       r"|\b(?:with|incl\.?|including|excluding|excl\.?|exclusive\s+of)\s*(?:\d+(?:\.\d+)?\s*%\s*)?gst@?\s*\d*\s*%?\)?"
                       r"|@\s*\d+(?:\.\d+)?\s*%\s*gst|plus\s+gst\b",
                       " ", t_order)
        tax_order = (_has(_auth + r".{0,60}orders?\b|orders?\b.{0,60}" + _auth, t_order)
                     or _has(r"\bgst\b.{0,30}orders?\b|orders?\b.{0,30}\bgst\b", t_gst)) \
            and not _commercial
        # Document-level tax/arbitration tokens (CGST-family forms and
        # orders, DRC notices, commercial-taxes departments, income-tax
        # assessments, arbitration/arbitral awards, tribunal/ITAT orders)
        # sit beyond the 60-char proximity window in real headlines, and
        # the Award_of_Order subject alone triggers the strong pattern.
        # Prefixed state-GST forms (CGST/SGST/IGST/UTGST/UPGST/TNGST/
        # MGST/KGST, \b[a-z]{1,2}gst\b) never occur in commercial wins;
        # bare GST fires only with tax context nearby -- an "inclusive
        # of / excluding / with GST" order price is not a tax order
        # (round-7 lost-wins audit). A strong commercial cue rescues.
        _tax_doc = _has(r"(\b[a-z]{1,2}gst\b"
                        r"|commercial\s+tax(?:es)?|service\s+tax|(central|state)\s+tax(?:es)?|demand\s+and\s+penalt\w+|\bnclt\b|income\s+tax|customs"
                        r"|central\s+excise|drc[-\s]?\d|form\s+gst\b"
                        r"|goods?\s+and\s+services?\s+tax|arbitrat\w+|tax\s+authorit\w+"
                        r"|assessment\s+(order|year)|\bitat\b|\btribunal\b|\bcestat\b|municipal\s+tax|excise\s+and\s+taxation|taxation\s+(office|department)"
                        r"|trade\s*(?:&|and)\s*taxes|department\s+of\s+trade|drop\s+proceedings"
                        r"|scheme\s+of\s+(arrangement|amalgamation)|approv\w+\s+the\s+scheme"
                        r"|\bgst\b(?![\s\.,]*\()"
                        r"|compound\w*\s+orders?\b|orders?\b.{0,30}compound\w*"
                        r"|\bgst\b.{0,60}(act\b|department|dept\b|authority|authorities|officer|commissioner|demand|notice|proceedings|assessment)"
                        r"|(act\b|department|dept\b|authority|officer|commissioner|demand|notice|proceedings|assessment).{0,60}\bgst\b)", t_gst)
        # Round 6: the rescue from document-level tax tokens is narrowed --
        # a bare LOI/letter mention no longer rescues (a CBIC/customs LOI
        # leaked); a work/purchase/supply order, a won/worth contract, a
        # bagged order is required (a bare Rs figure does not rescue --
        # tax demand orders state penalty amounts).
        if _tax_doc and _has(r"work[-\s]+orders?|purchase\s+order|purchased\s+order|sold\s+order|sale\s+order"
                             r"|supply\s+(?:contracts?|orders?|agreements?)"
                             r"|contracts?\s+(?:won|wins|win|awarded|worth|valued)\b"
                             r"|\borders?\s+worth\b|(?:bagged|bags)\s+(?:a\s+|an\s+|new\s+)?.{0,30}orders?\b", t_order):
            _tax_doc = False
        amendment = _has(r"amendment\s+agreement|agreement\s+to\s+amend", t_order) and not _has(
            r"new\s+order|receipt\s+of\s+order|award\s+of\s+order", t_order)
        # An order-book value/position disclosure reports the cumulative
        # book; without a new-order cue it is not a new order win (the
        # Award_of_Order subject alone must not carry it).
        _orderbook = _has(r"order\s+book\s+(value|position|status)", t_order) and not _has(
            r"new\s+orders?\b|wins?\b.{0,40}orders?\b|bag\w*.{0,40}orders?\b|orders?\s+worth\b", t_order)
        # Litigation updates and bid submissions carried only by the
        # Award_of_Order subject are not order wins; neither is an
        # annexure-only headline ("please find enclosed announcement")
        # whose only order cue is that boilerplate subject itself.
        _litig_bid = (_has(r"\bsuit\s+(filed|against)\b|seeking\s+injunction|injunction\s+(for|against)"
                           r"|submitted\s+(a\s+|the\s+)?bid\b|bid\s+(was\s+)?submitted|submission\s+of\s+(a\s+)?bid\b"
                           r"|declared.{0,50}\bl[-\s]*1\b|\bl[-\s]*1[-\s]*(?:\([^)]{0,30}\)\s*)?bid\w*\b|lowest\s+bidder\b|\bpatent\b.{0,50}\b(granted|allowed|sealed)\b|top\s+exporter\b", t_order)
                      and not _has(_ORDER_COMMERCIAL_STRONG_RE, t_order)
                      and not _has(r"\b(won|win\w*|bag\w*|receiv\w+|awarded|secur\w+)\b.{0,60}orders?\b|orders?\s+(worth|received|bagged|won)", t_order))
        # Withdrawal of an LOI acceptance/order cancels the win even
        # though the withdrawn instrument itself is a strong cue.
        _withdrawn = _has(r"withdraw\w*.{0,60}(acceptance|letter\s+of\s+intent\b|\bloa\b|orders?\b)", t_order) \
            and not _has(r"new\s+orders?\b|received\s+(a\s+)?(?:new\s+)?orders?\b|bag\w*.{0,40}orders?\b|work[-\s]+orders?\b.{0,40}(received|awarded)", t_order)
        # A penalty-levy/delay intimation carried only by the
        # Award_of_Order subject is a penalty, not a commercial win.
        _penalty_levy = _has(r"levy\s+of\s+penalt\w+|penalt\w*\s+(?:for\s+)?delay|delay.{0,60}penalt\w+|intimation.{0,60}levy\s+of\s+penalt\w+|impos\w+.{0,50}(fine|penalt\w+)|(fine|penalt\w+).{0,50}impos\w+", t_order) \
            and not _has(_ORDER_COMMERCIAL_STRONG_RE, t_order)
        # A non-binding M&A LOI (letter of intent / LOI to acquire a
        # target or stake) is an acquisition step, not a customer order.
        _acq_loi = _has(r"(letter\s+of\s+intent|\bloi\b).{0,160}(acquir\w+|acquisition)"
                        r"|(acquir\w+|acquisition).{0,160}(letter\s+of\s+intent|\bloi\b)"
                        r"|\bloi\s+to\s+acquire\b", t_order) \
            and not _has(r"work[-\s]+order|purchase\s+order|supply\s+(contract|order|agreement)|\borders?\s+worth\b", t_order)
        # Round 6 (structural): a positive commercial cue is now required.
        # Rounds 4-5 added exclusion after exclusion and each new sample
        # found a new non-commercial "order" (Drug Control, Excise, RD
        # registered-office, proceeding numbers, bare "Enclosed" under the
        # Award subject). An order_win therefore needs a value figure
        # (Rs/INR/USD or a crore/lakh/million/billion number), an explicit
        # commercial form (purchase/work/supply order, LOA/LOI for
        # supply/work/EPC/project, contract awarded/received/bagged/
        # secured, order inflow/book, or a supply/execution/construction/
        # EPC/services wording tied to an order/contract/customer), OR
        # the Award_of_Order subject together with an informative
        # (non-enclosure-only) headline. The exclusions above and below
        # remain as a second guard on top of the cue.
        _value_cue = _has(r"(?:\b(?:rs\.?|inr|rupees|usd|eur|gbp)\s*\d|\$\s*\d"
                          r"|\d[\d,\s]*\s*(?:crores?|crs\.?|cr\.?|lakhs?|lacs?|millions?|mns?|billions?)\b)", t_order)
        _explicit_cue = _has(r"(?:\b(?:purchase|work|supply|sales)\s+orders?\b"
                             r"|letters?\s+of\s+(?:awards?|acceptance)\b|\bloa\b"
                             r"|(?:letters?\s+of\s+(?:award|intent|acceptance)|\bloa\b|\bloi\b).{0,80}(?:supply|work|epc|projects?|development|schemes?|capacity|construction|maintenance)\b"
                             r"|(?:supply|work|epc|projects?|development|schemes?|capacity|construction|maintenance).{0,80}(?:letters?\s+of\s+(?:award|intent|acceptance)|\bloa\b|\bloi\b)"
                             r"|contracts?\s+(?:awarded|received|bagged|secured|won|wins|win)\b"
                             r"|(?:bag\w*|win\w*|won|secur\w*|receiv\w*|award\w*).{0,60}contracts?\b"
                             r"|\border\s+(?:inflow|book\w*)"
                             r"|(?:new\s+)?orders?.{0,60}\d[\d\.\s]*(?:mw|mwdc|mwp|mwac)\b"
                             r"|\d[\d\.]*\s*(?:mw|mwdc|mwp|mwac)\b.{0,40}orders?\b"
                             r"|(?:bag\w*|win\w*|won|orders?|contracts?).{0,80}(?:supply\w*|execut\w*|construction|epc|services?|maintenance|refit|dry\s+docking)\b"
                             r"|(?:supply\w*|execut\w*|construction|epc|services?|maintenance|refit|dry\s+docking).{0,80}(?:orders?|contracts?)\b)", t_order)
        # Soft cues (lost-wins audit, round 6): active win verbs
        # (bags/wins/secures an order), press-release order announcements,
        # and entered/signed contracts for a named customer/service. These
        # count as positive cues generally but do NOT rescue a regulator
        # order (see _regulator_block below). The Award subject phrase is
        # stripped first so the subject alone cannot trip the win verbs.
        _no_award = t_order.replace("award_of_order_receipt_of_order", " ").replace(
            "award of order receipt of order", " ")
        _auth_from = (r"(?!\.|(?:assistant|deputy|commissioner|director|department|dept|office|authorit\w*"
                      r"|administration|excise|tax|income|inspector|superintendent|secretary"
                      r"|ministry\s+of\s+finance|collector|registrar|statutory|appellate|municipal|sebi|nclt|court|tribunal|exchange|bse|nse)\b)")
        _win_cue = _has(r"(?:bag\w*|wins?\b|won|secur\w*|award\w*).{0,60}(?:orders?|contracts?)\b"
                        r"|(?:orders?|contracts?).{0,60}(?:bag\w*|won|secur\w*|awarded)"
                        r"|new\s+(?:\w+\s+){0,2}orders?\b", _no_award) \
            or (_has(r"press\s+release|media\s+release", t_order)
                and _has(r"\borders?\b|\bcontracts?\b", _no_award)) \
            or _has(r"(?:entered|enters|entering\s+into|sign\w*|execut\w*).{0,60}contracts?.{0,80}\b(?:for|with|to)\b", t_order) \
            or _has(rf"(?:receiv\w*|reciev\w*|receipt\s+of|receiving).{{0,80}}(?:orders?|contracts?|letters?\s+of\s+(?:intent|award|acceptance)|\bloa\b|\bloi\b).{{0,80}}\bfrom[\s:]+{_auth_from}"
                    rf"|(?:orders?|contracts?).{{0,40}}(?:receiv\w*|reciev\w*).{{0,60}}\bfrom[\s:]+{_auth_from}"
                    rf"|receipt\s+of\s+(?:orders?|contracts?).{{0,80}}\bby\s+{_auth_from}"
                    rf"|(?:letters?\s+of\s+(?:intent|acceptance)|\bloi\b).{{0,80}}\bfrom[\s:]+{_auth_from}"
                    rf"|(?:entered|enters|sign\w*|execut\w*).{{0,60}}(?:letters?\s+of\s+intent|\bloi\b).{{0,60}}\bwith\s+{_auth_from}"
                    rf"|(?:orders?|contracts?).{{0,80}}\bfrom[\s:]+{_auth_from}"
                    rf"|receipt\s+of\s+orders?\b.{{0,60}}\bfor\b"
                    rf"|(?:receiv\w*|reciev\w*).{{0,80}}(?:orders?|contracts?).{{0,60}}\bfor\b"
                    rf"|(?<!non-)binding\s+(?:letters?\s+of\s+intent|\bloi\b)", t_order)
        _award_subject = _has(r"award[_ ]of[_ ]order[_ ]receipt[_ ]of[_ ]order", t_order)
        _hl_core = hl_low.replace("award_of_order_receipt_of_order", " ").replace(
            "award of order receipt of order", " ")
        _hl_core = re.sub(r"^[\s\.\,\-\:;]+|[\s\.\,\-\:;]+$", "", _hl_core)
        _enclosure_only_hl = (not _hl_core) or _has(
            r"^(?:please\s+find\s+(?:enclosed|attached)\b.*|please\s+refer\b.*"
            r"|as\s+(?:per\s+(?:\w+\s+){0,3})?(?:enclosed|attached)\b.*|enclosed\b.*|attached\b.*"
            r"|enclosed\s+herewith\b.*|attached\s+herewith\b.*)$", _hl_core)
        # Round 8: "Details of order ... is attached" under the Award
        # subject carries no commercial cue (87b98757); a value/explicit
        # cue elsewhere in the text still makes the row positive below.
        _award_cue = _award_subject and not _enclosure_only_hl and not _has(
            r"details\s+of\s+orders?\b.{0,120}\b(?:attached|enclosed)\b", _hl_core) and _has(
            r"\borders?\b|\bcontracts?\b|letters?\b|\bloa\b|\bloi\b|award\w*|receipt|received"
            r"|secur(?:e|es|ing|ed)\b|bag\w*|won\b|wins?\b|empanel\w*|tender|work\s+(?:of|for)\b|execut\w*|construction|project|chosen|selected|agreement|engagement", _hl_core)
        _positive_cue = _value_cue or _explicit_cue or _win_cue or _award_cue
        # Regulator/authority orders (Drug Control, Excise, ROC/RD/MCA,
        # registrar of companies, proceedings, registered office -- SEBI/
        # NCLT/court/tribunal/GST/tax tokens are in _auth/_tax_doc above)
        # are not wins on the Award subject alone: an explicit commercial
        # cue or a value figure must also be present.
        _regulator_order = _has(
            r"(?:drug\s+control|excise).{0,60}orders?\b|orders?\b.{0,60}(?:drug\s+control|excise)"
            r"|\b(?:roc|rd|mca)\b.{0,60}orders?\b|orders?\b.{0,60}\b(?:roc|rd|mca)\b"
            r"|registrar\s+of\s+companies.{0,60}orders?\b|orders?\b.{0,60}registrar\s+of\s+companies"
            r"|proceeding\w*.{0,60}orders?\b|orders?\b.{0,60}proceeding\w*"
            r"|(?:reserve\s+bank|\brbi\b).{0,60}orders?\b|orders?\b.{0,60}(?:reserve\s+bank|\brbi\b)"
            r"|statutory\s+authorit\w*.{0,60}orders?\b|orders?\b.{0,60}statutory\s+authorit\w*"
            r"|orders?\b.{0,120}appoint\w*.{0,60}(?:directors?|board)"
            r"|registered\s+office.{0,60}orders?\b|orders?\b.{0,60}registered\s+office", t_order)
        _regulator_block = _regulator_order and not (_value_cue or _explicit_cue)
        # Drug Control / Excise orders specifically need a stated value
        # figure (brief round 6): supplying/work wording alone does not
        # rescue them, a Rs/crore value does.
        _drug_excise_order = _has(
            r"(?:drug\s+control|excise).{0,60}orders?\b|orders?\b.{0,60}(?:drug\s+control|excise)", t_order)
        if _drug_excise_order and not _value_cue:
            _regulator_block = True
        _stripped = t_order.replace("award_of_order_receipt_of_order", " ").replace(
            "award of order receipt of order", " ")
        _hl_stripped = hl_low.replace("award_of_order_receipt_of_order", " ").replace(
            "award of order receipt of order", " ")
        _enclosed_only = bool(hl_low) and _has(
            r"(please\s+find|please\s+refer|as\s+per\s+attached|as\s+per\s+enclosed|attached\s+herewith|enclosed\s+please\s+find|announcement\s+under\s+regulation\s*30|as\s+attached|refer\s+attached)", hl_low) \
            and not _has(r"orders?\b|contracts?\b|letters?\s+of\s+(award|intent)|\bloa\b|rs\.?\s*\d.{0,30}(crores?|lakhs?|millions?)", _hl_stripped) \
            and not _has(r"work[-\s]+orders?|purchase\s+orders?|letters?\s+of\s+(awards?|intent|acceptance)|\bloa\b"
                         r"|contracts?\s+(will\s+be\s+)?(worth|awarded|won|wins|for|with)|new\s+orders?\b|orders?\s+(worth|received|bagged|won)", _stripped)
        if tax_order or amendment or _tax_doc or _orderbook or _litig_bid or _withdrawn or _enclosed_only or _penalty_levy or _acq_loi or _regulator_block:
            t_order = re.sub(r"order", "ordxr", t_order)
        # "Securities Contract (Regulation) Rules" is a statute name, not a contract
        t_order = t_order.replace("securities contract regulation", "securities contractx regulation")
        if _positive_cue and _has(_ORDER_STRONG_RE, t_order):
            court_only = _has(_COURT_ORDER_RE, t_order) and not _has(
                r"(award|win|won|bag|secur|receiv|contract|worth|inflow|booking)", t_order)
            if not court_only and not _withdrawn and not _penalty_levy and not _acq_loi \
                    and not tax_order and not amendment and not _tax_doc and not _orderbook \
                    and not _litig_bid and not _enclosed_only and not _regulator_block \
                    and not _shared_nonevent(t, "order_win"):
                return "order_win", ""
    if any(k in t for k in ("capex", "capacity", "plant", "factory", "unit",
                             "facility", "manufactur", "greenfield", "brownfield",
                             "capital expend", "commission")) and _has(_CAPEX_RE, t):
        # surrender/cancellation of a project is not a capex announcement
        # ("surrender of capex approved..." surrenders the approval); a
        # re-commencement/restart of an existing facility adds no capacity;
        # decommissioning removes capacity (the \bcommission patterns in
        # _CAPEX_RE already refuse the substring inside it); a Reg-32
        # statement of deviation/variation reports on past proceeds.
        _reg32_deviation = (_has(r"regulation\s*32\b|reg\.?\s*32\s*\(", t)
                            and _has(r"deviation|variation|utili[sz]ation", t))
        if _has(r"(surrender\w*|abandon\w+|cancel\w+|scrapped|dropped\s+the\s+plan).{0,60}(capex|project|plant|capacity|proposal)", t) \
                or (_has(r"\bcapex\b", t) and _has(r"conference|summit", t)
                    and not _has(r"capacity\s+(expansion|addition)|new\s+(plant|factory|facility)|approv\w+.{0,40}capex|capex\s+(of|plan|budget)|capital\s+expenditure", t)) \
                or (_has(r"\bdecommission\w*", t) and not _has(r"\bcommission(?:ing|ed)\b", t)) \
                or (_has(r"\b(?:greenfield|brownfield)\b.{0,80}(?:private\s+limited|\blimited\b)", t)
                    and not _has(r"capacity\s+(expansion|addition)|new\s+(plant|factory|facility)|setting\s+up\s+.{0,40}(plant|factory)|set\w*\s+up\s+.{0,40}(plant|factory|facility)|\bcommission(?:ing|ed)\s+.{0,60}(plant|capacity|facility)|(?:greenfield|brownfield)\s+(plant|factory|project|capacity|highway\s+project)", t)) \
                or _has(r"statement\s+(?:on\s+|of\s+)?(?:deviation|variation)|(?:deviation|variation)\s+statement|statement\s+of\s+utili[sz]ation", t) \
                or _reg32_deviation \
                or ((_has(r"\bre[-\s]?commenc\w+", t)
                     or (_has(r"\bstrike\b", t) and _has(r"commenc\w+", t)))
                    and not _has(r"new\s+(plant|unit|facility|capacity)|capacity\s+(expansion|addition)", t)) \
                or ((_has(r"resum\w+.{0,60}operations|restart\w*.{0,60}plant", t))
                    and not _has(r"new\s+(plant|unit|facility|capacity)|capacity\s+(expansion|addition)|setting\s+up\s+.{0,40}(plant|factory|unit|facility)", t)) \
                or ((_has(r"analyst\s*/\s*investor\s+meet|investor\s+meet", t))
                    and _has(r"\b(?:greenfield|brownfield)\b", t)
                    and not _has(r"capacity\s+(expansion|addition)|new\s+(plant|factory|unit|facility)|setting\s+up\s+.{0,40}(plant|factory|unit|facility)", t)) \
                or ((_has(r"government\s+initiative|initiative\s+to\s+double|double\s+india", t))
                    and not _has(r"new\s+(plant|factory|unit|facility)|capacity\s+(expansion|addition)|setting\s+up\s+.{0,40}(plant|factory)", t)) \
                or _shared_nonevent(t, "capex"):
            pass
        else:
            return "capex", ""
    if any(k in t for k in ("acqui", "merger", "amalgamation", "takeover", "stake")) \
            and _has(_ACQUISITION_RE, t) and not _has(_SAST_BOILER_RE, t):
        return "acquisition", ""
    if "buy" in t and _has(r"buy[-\s]?back", t):
        return "buyback", ""
    if "dividend" in t:
        return "dividend", ""
    if ("rating" in t or "outlook" in t) and _has(_RATING_RE, t) \
            and not (_has(_ESG_RE, t) and "credit" not in t):
        return "credit_rating", ""
    return "other", ""


def classify_batch(newssubs: pd.Series, headlines: pd.Series) -> pd.DataFrame:
    """Classify a frame of announcements; returns class/type columns.

    Calls ``classify_announcement`` directly — one code path for batch and
    single rows. (A keyword prefilter here once dropped LOA/NCD rows the
    single-row path classified, checker round 3; the substring gates in
    ``_classify_lowered`` keep this fast enough without a prefilter.)
    """
    ns = newssubs.to_numpy()
    hl = headlines.to_numpy()
    classes = np.empty(len(ns), dtype=object)
    types = np.empty(len(ns), dtype=object)
    for i in range(len(ns)):
        c, ty = classify_announcement(ns[i], hl[i])
        classes[i] = c
        types[i] = ty
    return pd.DataFrame({"event_class": classes, "fundraise_type": types})


# --------------------------------------------------------------------------- #
# ISIN resolution through SCRIP_CD windows (never by symbol alone)
# --------------------------------------------------------------------------- #
def scrip_key(scrip) -> str:
    s = str(scrip or "").strip()
    return s.lstrip("0") or "0" if s.isdigit() else s


def resolve_isin(scrip, day, windows: pd.DataFrame) -> str:
    """ISIN a SCRIP_CD denoted on ``day`` via dated windows ('' when none).

    ``windows`` carries sc_code_key, isin, first_date, last_date. Resolution
    is ASOF: the window with the greatest first_date on or before the day
    (ties: latest last_date, then ISIN). A day before every window falls
    back to the scrip's earliest window. This mirrors the snapshot builder's
    own ``px_bse`` mapping (``build_truth_snapshot``: ASOF join, else
    earliest): the ``observed`` windows only start 2024-07-01 (the udiff
    daily era) and the ``bse_listing`` windows start 2019-01-01, so strict
    containment would silently drop all pre-2024 announcements for observed
    codes. ISIN changes (splits/face-value changes open a new window) still
    land on the ISIN the code denoted that day.
    """
    if windows is None or len(windows) == 0 or pd.isna(day):
        return ""
    w = windows[windows["sc_code_key"] == scrip_key(scrip)]
    if len(w) == 0:
        return ""
    day = pd.Timestamp(day)
    started = w[w["first_date"] <= day]
    if len(started):
        started = started.sort_values(["first_date", "last_date", "isin"])
        return str(started.iloc[-1]["isin"])
    w = w.sort_values(["first_date", "last_date", "isin"])
    return str(w.iloc[0]["isin"])


def signal_cutoff(d) -> pd.Timestamp:
    """15:30 IST on signal date D as naive UTC: D + 10 hours."""
    return pd.Timestamp(d).normalize() + CUTOFF_UTC


# --------------------------------------------------------------------------- #
# Dedupe (NEWSID, then same headline/day/company; earliest real time wins)
# --------------------------------------------------------------------------- #
def dedupe_events(events: pd.DataFrame) -> pd.DataFrame:
    """Count the same announcement once.

    First by NEWSID, then by (entity_id, normalised headline, IST day).
    A row with a real published time (``known_at_quality='published'``)
    always beats a fallback row in its group; among published rows the
    earliest ``known_at`` wins.
    """
    if events.empty:
        return events.copy()
    ev = events.copy()
    ev["known_at"] = pd.to_datetime(ev["known_at"], errors="coerce")
    ev["_rank"] = np.where(ev["known_at_quality"].eq("published") & ev["known_at"].notna(), 0, 1)
    ev = ev.sort_values(["_rank", "known_at", "newsid"], kind="mergesort")
    ev = ev.drop_duplicates(subset=["newsid"], keep="first")
    ev["headline_norm"] = ev["headline_norm"].fillna("")
    ev["ist_day"] = (ev["known_at"] + IST_OFFSET).dt.normalize()
    ev = ev.drop_duplicates(subset=["entity_id", "headline_norm", "ist_day"], keep="first")
    return ev.drop(columns=["_rank", "ist_day"]).sort_values(
        ["entity_id", "known_at", "newsid"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Monthly features (pure: events + panel grid in, features out)
# --------------------------------------------------------------------------- #
BASE_FEATURE_COLUMNS = [
    "entity_id", "date",
    "order_win_n_3m", "order_win_n_6m",
    "order_value_inr_3m", "order_value_inr_6m",
    "order_value_to_mcap_3m", "order_value_to_mcap_6m",
    "order_value_known_n_3m", "order_value_known_n_6m",
    "days_since_last_order_win",
    "fundraise_any_3m", "fundraise_any_6m",
    "fundraise_qip_3m", "fundraise_qip_6m",
    "fundraise_preferential_3m", "fundraise_preferential_6m",
    "fundraise_rights_3m", "fundraise_rights_6m",
    "fundraise_ncd_3m", "fundraise_ncd_6m",
    "fundraise_warrants_3m", "fundraise_warrants_6m",
    "fundraise_other_6m",
    "fundraise_value_inr_6m", "fundraise_value_to_mcap_6m",
    "capex_flag_6m", "capex_n_6m",
    "acquisition_flag_6m", "buyback_flag_6m", "dividend_flag_6m",
    "credit_rating_flag_6m",
    "results_meeting_within_15d", "days_to_next_results_meeting",
    "adverse_default_6m", "adverse_fraud_6m",
    "adverse_auditor_resign_6m", "adverse_kmp_resign_6m",
    "adverse_regulatory_6m", "adverse_any_6m",
]
RATIO_FEATURES = [c for c in BASE_FEATURE_COLUMNS
                  if c.endswith("_to_mcap") or "_to_mcap_" in c]
CLIP_FEATURES = [f"{c}_clip" for c in RATIO_FEATURES]
FEATURE_COLUMNS = BASE_FEATURE_COLUMNS + CLIP_FEATURES

ANNOUNCEMENT_WARNINGS = [
    "Raw *_to_mcap ratios can be extreme (a large parsed order value over a "
    "tiny market cap); books must use the <feature>_clip columns or their "
    "own guard. Raw columns are kept unchanged.",
    "Parsed amounts come only from amounts stated in NEWSSUB/HEADLINE text "
    "with an explicit unit or Rs/INR figure; word numbers and attachment-"
    "only amounts are missed (NaN amount, event still counted). Dollar "
    "amounts are not converted and do not parse.",
    "Counts and flags are 0/False when no qualifying announcement falls in "
    "the window; ratios are 0.0 there when market cap is known and NaN "
    "(never 0.0) only when panel market cap is missing or non-positive.",
    "Parsed amounts above Rs 5 lakh crore are flagged amount_suspect and "
    "excluded from value features (the event still counts); they are "
    "counted in the coverage JSON (amount_suspect_rows, per class).",
]


def _class_mask(events: pd.DataFrame, cls: str) -> np.ndarray:
    return events["event_class"].eq(cls).to_numpy()


def build_monthly_features(events: pd.DataFrame, panel: pd.DataFrame) -> pd.DataFrame:
    """Monthly features at every panel (entity, date), strictly PIT.

    ``panel`` carries entity_id, date, mcap. ``events`` carries entity_id,
    known_at (naive UTC), event_class, fundraise_type, amount_inr and
    meeting_date. An event counts at signal date D only if
    ``known_at <= signal_cutoff(D)`` (15:30 IST on D); windows are the
    trailing 3/6 calendar months ending at that cutoff, start-exclusive.
    """
    ev = events.copy()
    if len(ev):
        ev["known_at"] = pd.to_datetime(ev["known_at"], errors="coerce")
        ev = ev.dropna(subset=["known_at"]).sort_values(
            ["entity_id", "known_at"]).reset_index(drop=True)
        ev["amount_inr"] = pd.to_numeric(ev["amount_inr"], errors="coerce")
        ev["meeting_date"] = pd.to_datetime(ev["meeting_date"], errors="coerce")
    p = panel.copy()
    p["date"] = pd.to_datetime(p["date"])
    if "mcap" not in p:
        p["mcap"] = np.nan
    by_entity = {e: g for e, g in ev.groupby("entity_id")} if len(ev) else {}
    rows = []
    for entity, grp in p.groupby("entity_id", sort=True):
        dates = pd.DatetimeIndex(grp["date"])
        mcaps = grp["mcap"].to_numpy(dtype=float)
        g = by_entity.get(entity)
        rec = {"entity_id": entity, "date": list(dates)}
        if g is None or len(g) == 0:
            # No events at all: value sums are 0, so ratios are 0.0 where
            # market cap is known (0 / mcap), NaN only where mcap is missing.
            mcap_ok = ~np.isnan(mcaps) & (mcaps > 0)
            for c in BASE_FEATURE_COLUMNS[2:]:
                if c in RATIO_FEATURES:
                    rec[c] = np.where(mcap_ok, 0.0, np.nan)
                elif c in ("days_since_last_order_win", "days_to_next_results_meeting"):
                    rec[c] = np.full(len(grp), np.nan)
                elif c.startswith(("order_value_inr", "fundraise_value_inr")):
                    rec[c] = np.zeros(len(grp))
                elif c.startswith(("order_win_n", "order_value_known_n", "capex_n")):
                    rec[c] = np.zeros(len(grp), dtype=int)
                else:
                    rec[c] = np.zeros(len(grp), dtype=bool)
            rows.append(pd.DataFrame(rec))
            continue
        known = g["known_at"].to_numpy(dtype="datetime64[ns]")
        amt = g["amount_inr"].to_numpy(dtype=float)
        # suspect amounts (> Rs 5 lakh crore) are excluded from value
        # features and from the known-amount counts; the event still counts
        if "amount_suspect" in g:
            amt = np.where(g["amount_suspect"].fillna(False).astype(bool).to_numpy(), np.nan, amt)
        else:
            amt = np.where(amt > AMOUNT_SUSPECT_LIMIT, np.nan, amt)
        amt_filled = np.where(np.isnan(amt), 0.0, amt)
        amt_known = (~np.isnan(amt)).astype(int)
        masks = {cls: _class_mask(g, cls).astype(int) for cls in EVENT_CLASSES}
        fund_masks = {}
        for typ in ("qip", "preferential", "rights", "ncd", "warrants"):
            fund_masks[typ] = (g["event_class"].eq("fundraise")
                               & g["fundraise_type"].eq(typ)).to_numpy().astype(int)
        other_fund = (g["event_class"].eq("fundraise")
                      & ~g["fundraise_type"].isin(
                          ["qip", "preferential", "rights", "ncd", "warrants"])).to_numpy().astype(int)
        adverse_any = g["event_class"].str.startswith("adverse_").to_numpy().astype(int)
        order_known = g.loc[g["event_class"].map(lambda c: c == "order_win"), "known_at"]
        meet_known = g.loc[g["event_class"].eq("results_meeting"), "known_at"]
        meet_dates = g.loc[g["event_class"].eq("results_meeting"), "meeting_date"]
        meet_known_np = meet_known.to_numpy(dtype="datetime64[ns]")
        meet_dates_np = meet_dates.to_numpy(dtype="datetime64[ns]")
        valid_meet = ~pd.isna(meet_dates_np)
        meet_known_np, meet_dates_np = meet_known_np[valid_meet], meet_dates_np[valid_meet]
        order_known_np = order_known.to_numpy(dtype="datetime64[ns]")

        def csum(mask):
            return np.concatenate([[0], np.cumsum(mask)])

        cs = {k: csum(v) for k, v in masks.items()}
        cs_fund = {k: csum(v) for k, v in fund_masks.items()}
        cs_other = csum(other_fund)
        cs_adverse = csum(adverse_any)
        cs_amt_order = csum(masks["order_win"] * amt_filled)
        cs_amt_order_n = csum(masks["order_win"] * amt_known)
        cs_amt_fund = csum(masks["fundraise"] * amt_filled)

        def window_idx(d, months):
            cutoff = signal_cutoff(d)
            start = pd.Timestamp(d) - pd.DateOffset(months=months) + CUTOFF_UTC
            a = int(np.searchsorted(known, np.datetime64(start), side="right"))
            b = int(np.searchsorted(known, np.datetime64(cutoff), side="right"))
            return a, b

        cols: dict[str, list] = {c: [] for c in BASE_FEATURE_COLUMNS[2:]}
        for d, mc_raw in zip(dates, mcaps):
            mc = float(mc_raw) if pd.notna(mc_raw) and float(mc_raw) > 0 else np.nan

            def ratio(v):
                return v / mc if mc == mc else np.nan

            a3, b3 = window_idx(d, 3)
            a6, b6 = window_idx(d, 6)
            vals = {
                "order_win_n_3m": int(cs["order_win"][b3] - cs["order_win"][a3]),
                "order_win_n_6m": int(cs["order_win"][b6] - cs["order_win"][a6]),
                "order_value_inr_3m": float(cs_amt_order[b3] - cs_amt_order[a3]),
                "order_value_inr_6m": float(cs_amt_order[b6] - cs_amt_order[a6]),
                "order_value_known_n_3m": int(cs_amt_order_n[b3] - cs_amt_order_n[a3]),
                "order_value_known_n_6m": int(cs_amt_order_n[b6] - cs_amt_order_n[a6]),
                "fundraise_any_3m": bool(cs["fundraise"][b3] - cs["fundraise"][a3] > 0),
                "fundraise_any_6m": bool(cs["fundraise"][b6] - cs["fundraise"][a6] > 0),
                "fundraise_other_6m": bool(cs_other[b6] - cs_other[a6] > 0),
                "fundraise_value_inr_6m": float(cs_amt_fund[b6] - cs_amt_fund[a6]),
                "capex_flag_6m": bool(cs["capex"][b6] - cs["capex"][a6] > 0),
                "capex_n_6m": int(cs["capex"][b6] - cs["capex"][a6]),
                "acquisition_flag_6m": bool(cs["acquisition"][b6] - cs["acquisition"][a6] > 0),
                "buyback_flag_6m": bool(cs["buyback"][b6] - cs["buyback"][a6] > 0),
                "dividend_flag_6m": bool(cs["dividend"][b6] - cs["dividend"][a6] > 0),
                "credit_rating_flag_6m": bool(cs["credit_rating"][b6] - cs["credit_rating"][a6] > 0),
                "adverse_default_6m": bool(cs["adverse_default"][b6] - cs["adverse_default"][a6] > 0),
                "adverse_fraud_6m": bool(cs["adverse_fraud"][b6] - cs["adverse_fraud"][a6] > 0),
                "adverse_auditor_resign_6m": bool(cs["adverse_auditor_resign"][b6] - cs["adverse_auditor_resign"][a6] > 0),
                "adverse_kmp_resign_6m": bool(cs["adverse_kmp_resign"][b6] - cs["adverse_kmp_resign"][a6] > 0),
                "adverse_regulatory_6m": bool(cs["adverse_regulatory"][b6] - cs["adverse_regulatory"][a6] > 0),
                "adverse_any_6m": bool(cs_adverse[b6] - cs_adverse[a6] > 0),
            }
            for typ in ("qip", "preferential", "rights", "ncd", "warrants"):
                vals[f"fundraise_{typ}_3m"] = bool(cs_fund[typ][b3] - cs_fund[typ][a3] > 0)
                vals[f"fundraise_{typ}_6m"] = bool(cs_fund[typ][b6] - cs_fund[typ][a6] > 0)
            vals["order_value_to_mcap_3m"] = ratio(vals["order_value_inr_3m"])
            vals["order_value_to_mcap_6m"] = ratio(vals["order_value_inr_6m"])
            vals["fundraise_value_to_mcap_6m"] = ratio(vals["fundraise_value_inr_6m"])
            # days since last order win at the cutoff
            if len(order_known_np):
                pos = int(np.searchsorted(order_known_np, np.datetime64(signal_cutoff(d)), side="right"))
                vals["days_since_last_order_win"] = (
                    float((pd.Timestamp(d).normalize()
                           - pd.Timestamp(order_known_np[pos - 1] + IST_OFFSET).normalize()).days)
                    if pos > 0 else np.nan)
            else:
                vals["days_since_last_order_win"] = np.nan
            # next announced results meeting known by the cutoff
            nxt = np.nan
            if len(meet_known_np):
                hi = int(np.searchsorted(meet_known_np, np.datetime64(signal_cutoff(d)), side="right"))
                if hi > 0:
                    future = meet_dates_np[:hi]
                    future = future[future >= np.datetime64(pd.Timestamp(d).normalize())]
                    if len(future):
                        nxt = float((pd.Timestamp(future.min()) - pd.Timestamp(d).normalize()).days)
            vals["days_to_next_results_meeting"] = nxt
            vals["results_meeting_within_15d"] = bool(nxt == nxt and 0 <= nxt <= 15)
            for c in BASE_FEATURE_COLUMNS[2:]:
                cols[c].append(vals.get(c, np.nan))
        rec.update(cols)
        rows.append(pd.DataFrame(rec))
    out = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=BASE_FEATURE_COLUMNS)
    out["date"] = pd.to_datetime(out["date"])
    for c in RATIO_FEATURES:
        out[f"{c}_clip"] = out[c].clip(lower=-1.0, upper=1.0)
    return out.sort_values(["entity_id", "date"]).reset_index(drop=True)[FEATURE_COLUMNS]


# --------------------------------------------------------------------------- #
# Snapshot loading (read-only; tables read by name for the W1 rebuild)
# --------------------------------------------------------------------------- #
def load_windows_and_entities(con) -> tuple[pd.DataFrame, pd.DataFrame]:
    windows = con.execute(
        "SELECT sc_code, isin, first_date, last_date FROM bse_code_isin").df()
    windows = windows.dropna(subset=["sc_code", "isin"]).copy()
    windows["sc_code_key"] = windows["sc_code"].map(scrip_key)
    windows["first_date"] = pd.to_datetime(windows["first_date"], errors="coerce")
    windows["last_date"] = pd.to_datetime(windows["last_date"], errors="coerce")
    windows = windows.dropna(subset=["first_date", "last_date"])
    windows = windows.groupby(["sc_code_key", "isin"], as_index=False).agg(
        first_date=("first_date", "min"), last_date=("last_date", "max"))
    entities = con.execute(isin_entity_windows_sql(con)).df()
    return windows, entities


def build_events(snapshot: str | Path) -> tuple[pd.DataFrame, dict]:
    """Load bse_ann (read-only), classify, resolve ISIN->entity, dedupe."""
    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        windows, entities = load_windows_and_entities(con)
        raw = con.execute("""
            SELECT NEWSID, SCRIP_CD, NEWSSUB, HEADLINE, known_at_utc,
                   known_at_precision
            FROM bse_ann
        """).df()
    finally:
        con.close()
    stats: dict = {
        "rows_loaded": int(len(raw)),
    }
    raw["known_at"] = pd.to_datetime(raw["known_at_utc"], errors="coerce")
    published = raw["known_at"].notna() & raw["known_at_precision"].eq("second")
    fb = raw[~published].copy()
    fb_years: dict[str, int] = {}
    for _, r in fb.iterrows():
        y = str(r.get("known_at_utc") or "")[:4]
        fb_years[y if y.isdigit() else "unknown"] = fb_years.get(y if y.isdigit() else "unknown", 0) + 1
    stats["fallback_no_published_time"] = {
        "rows": int(len(fb)),
        "by_year": fb_years,
        "newsids": [str(x) for x in fb["NEWSID"].tolist()[:50]],
        "rule": "known_at_precision != 'second' or known_at_utc IS NULL; "
                "flagged and excluded from features (no usable published time)",
    }
    raw = raw[published].copy()
    raw["newsid"] = raw["NEWSID"].astype(str)
    raw["known_at_quality"] = "published"
    raw["ist_day"] = (raw["known_at"] + IST_OFFSET).dt.normalize()
    cls = classify_batch(raw["NEWSSUB"], raw["HEADLINE"])
    raw["event_class"] = cls["event_class"].to_numpy()
    raw["fundraise_type"] = cls["fundraise_type"].to_numpy()
    raw["amount_inr"] = [parse_amount_inr(ns + " " + hl) if c in
                         ("order_win", "fundraise", "capex", "acquisition", "buyback")
                         else np.nan
                         for ns, hl, c in zip(raw["NEWSSUB"], raw["HEADLINE"], raw["event_class"])]
    raw["meeting_date"] = [parse_board_meeting_date(ns + " " + hl)
                           if c == "results_meeting" else pd.NaT
                           for ns, hl, c in zip(raw["NEWSSUB"], raw["HEADLINE"], raw["event_class"])]
    raw["headline_norm"] = raw["HEADLINE"].map(headline_norm)
    # ISIN resolution by SCRIP_CD window at the IST day, then entity.
    # Vectorised equivalent of resolve_isin over the whole frame: merge on
    # scrip key; ASOF pick (greatest first_date <= IST day, ties latest
    # last_date), with the scrip's earliest window as the pre-window
    # fallback. See resolve_isin for why containment is not used.
    raw["sc_code_key"] = raw["SCRIP_CD"].map(scrip_key)
    raw["_idx"] = np.arange(len(raw))
    m = raw.merge(windows, on="sc_code_key", how="left", suffixes=("", "_w"))
    stats["resolution_mode"] = ("ASOF window (greatest first_date <= IST day), "
                                 "earliest-window fallback before all windows; "
                                 "scrips with no window at all stay unresolved")
    has_win = m["first_date"].notna()
    started = m[has_win & (m["first_date"] <= m["ist_day"])].sort_values(
        ["_idx", "first_date", "last_date", "isin"], kind="mergesort")
    asof = started.drop_duplicates("_idx", keep="last")
    isin_by_idx = dict(zip(asof["_idx"], asof["isin"].astype(str)))
    missing_idx = raw["_idx"][~raw["_idx"].isin(isin_by_idx)]
    if len(missing_idx):
        earliest = m[has_win].sort_values(
            ["_idx", "first_date", "last_date", "isin"], kind="mergesort")
        earliest = earliest.drop_duplicates("_idx", keep="first")
        isin_by_idx.update(dict(zip(earliest["_idx"], earliest["isin"].astype(str))))
    raw["isin"] = raw["_idx"].map(isin_by_idx).fillna("")
    stats["unresolved_scrip_rows"] = int((raw["isin"] == "").sum())
    stats["pre_window_fallback_rows"] = int(len(missing_idx) - int((raw["isin"] == "").sum())) \
        if len(missing_idx) else 0
    raw = raw.drop(columns=["sc_code_key", "_idx"])
    # Time-aware (T-307 r3): segment whose window holds the announcement IST day.
    _wins = _windows_from_map(entities)
    raw["entity_id"] = [entity_for_isin(_wins, isin, day)
                        for isin, day in zip(raw["isin"], raw["ist_day"])]
    stats["no_entity_rows"] = int(raw["entity_id"].isna().sum())
    ev = raw.dropna(subset=["entity_id"]).copy()
    ev["scrip_cd"] = ev["SCRIP_CD"].astype(str)
    ev["newssub"] = ev["NEWSSUB"].map(clean_text)
    ev["amount_suspect"] = ev["amount_inr"] > AMOUNT_SUSPECT_LIMIT
    stats["amount_suspect_rows"] = int(ev["amount_suspect"].sum())
    stats["amount_suspect_limit_inr"] = AMOUNT_SUSPECT_LIMIT
    out = ev[["entity_id", "isin", "scrip_cd", "newsid", "event_class",
              "fundraise_type", "amount_inr", "amount_suspect", "meeting_date",
              "known_at", "known_at_quality", "newssub", "headline_norm"]].copy()
    before = len(out)
    out = dedupe_events(out)
    stats["events_before_dedupe"] = int(before)
    stats["events_after_dedupe"] = int(len(out))
    stats["duplicates_removed"] = int(before - len(out))
    stats["known_at_min"] = str(out["known_at"].min()) if len(out) else None
    stats["known_at_max"] = str(out["known_at"].max()) if len(out) else None
    return out.reset_index(drop=True), stats


# --------------------------------------------------------------------------- #
# Coverage, precision sample, signal check
# --------------------------------------------------------------------------- #
def coverage_report(events: pd.DataFrame, features: pd.DataFrame,
                    load_stats: dict) -> dict:
    ev = events.copy()
    by_class: dict = {}
    by_year_class: dict = {}
    if len(ev):
        ev["year"] = pd.to_datetime(ev["known_at"]).dt.year
        for cls, g in ev.groupby("event_class"):
            by_class[str(cls)] = {
                "events": int(len(g)),
                "companies": int(g["entity_id"].nunique()),
                "known_at_min": str(g["known_at"].min()),
                "known_at_max": str(g["known_at"].max()),
                "with_amount": int(g["amount_inr"].notna().sum()),
                "amount_suspect": int(g["amount_suspect"].sum())
                if "amount_suspect" in g else 0,
                "fundraise_types": (g[g["event_class"].eq("fundraise")]
                                    ["fundraise_type"].value_counts().to_dict()
                                    if cls == "fundraise" else {}),
            }
            by_class[str(cls)]["fundraise_types"] = {
                str(k): int(v) for k, v in by_class[str(cls)]["fundraise_types"].items()}
        for (y, cls), g in ev.groupby(["year", "event_class"]):
            by_year_class.setdefault(str(int(y)), {})[str(cls)] = int(len(g))
    share = {}
    if len(features):
        f = features.copy()
        f["year"] = pd.to_datetime(f["date"]).dt.year
        for y, g in f.groupby("year"):
            share[str(int(y))] = {
                "month_ends": int(len(g)),
                "share_order_win_6m": float((g["order_win_n_6m"] > 0).mean()),
                "share_any_tracked_6m": float(
                    (g["fundraise_any_6m"] | g["capex_flag_6m"]
                     | g["adverse_any_6m"] | (g["order_win_n_6m"] > 0)).mean()),
                "share_mcap_known": float(g["order_value_to_mcap_6m"].notna().mean()),
            }
    return {
        "classifier_version": CLASSIFIER_VERSION,
        "load_stats": load_stats,
        "events_after_dedupe": int(len(ev)),
        "companies_with_any_event": int(ev["entity_id"].nunique()) if len(ev) else 0,
        "by_class": by_class,
        "by_year_class": by_year_class,
        "feature_share_by_year": share,
        "series_ends": load_stats.get("known_at_max"),
        "warnings": ANNOUNCEMENT_WARNINGS,
        "ratio_features": RATIO_FEATURES,
        "clip_features": CLIP_FEATURES,
    }


def precision_sample(events: pd.DataFrame, per_class: int = 20,
                     classes=("order_win", "fundraise", "capex")) -> pd.DataFrame:
    """Deterministic sample of classified headlines for hand judgement.

    Picks start half a step in (offset ``step // 2``) so a re-run after
    classifier fixes draws a fresh blind sample rather than re-judging the
    same rows.
    """
    rows = []
    for cls in classes:
        g = events[events["event_class"].eq(cls)].sort_values(
            ["known_at", "newsid"]).reset_index(drop=True)
        if len(g) == 0:
            continue
        step = max(1, len(g) // per_class)
        pick = g.iloc[step // 2::step].head(per_class)
        for _, r in pick.iterrows():
            rows.append({
                "sampled_class": cls,
                "predicted_class": r["event_class"],
                "fundraise_type": r["fundraise_type"],
                "known_at_utc": str(r["known_at"]),
                "newssub": r["newssub"],
                "headline_norm": r["headline_norm"],
                "amount_inr": r["amount_inr"],
                "judgement": "",
                "correct": "",
            })
    return pd.DataFrame(rows)


def signal_check(features: pd.DataFrame, panel: pd.DataFrame) -> dict:
    """Mean per-month Spearman vs next 6/12m excess return (targets only).

    Labelled signal discovery, not a book result. Base features only
    (``_clip`` companions are winsorised copies); boolean flags excluded.
    Splits: 2021-2023 and 2024-2025.
    """
    # Non-boolean base features (ratios scored raw; their _clip companions
    # are winsorised copies and are not scored separately).
    cols = [c for c in BASE_FEATURE_COLUMNS[2:] if features[c].dtype != bool]
    keep = ["entity_id", "date", *[c for c in ("ret_ex_6m", "ret_ex_12m") if c in panel]]
    m = features.merge(panel[keep], on=["entity_id", "date"], how="inner")
    m["year"] = pd.to_datetime(m["date"]).dt.year
    out = {}
    for label, years in (("2021-2023", (2021, 2022, 2023)), ("2024-2025", (2024, 2025))):
        sub = m[m["year"].isin(years)]
        per = {}
        for feat in cols:
            for tgt in ("ret_ex_6m", "ret_ex_12m"):
                if tgt not in sub:
                    continue
                cors = []
                for _, g in sub.groupby("date"):
                    gg = g.dropna(subset=[feat, tgt])
                    if len(gg) >= 20 and gg[feat].nunique() > 1:
                        cors.append(gg[feat].corr(gg[tgt], method="spearman"))
                per[f"{feat}__{tgt}"] = {
                    "mean_monthly_spearman": float(np.nanmean(cors)) if cors else None,
                    "months": int(len(cors))}
        out[label] = per
    out["_label"] = "signal discovery, not a book result"
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def write_features_parquet(features: pd.DataFrame, path: Path) -> None:
    """Write parquet with the extreme-ratio warnings in the file metadata."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        features.to_parquet(path, index=False)
        return
    table = pa.Table.from_pandas(features, preserve_index=False)
    meta = dict(table.schema.metadata or {})
    payload = json.dumps(ANNOUNCEMENT_WARNINGS).encode("utf-8")
    meta[b"announcement_features_warnings"] = payload
    meta[b"warnings"] = payload
    meta[b"classifier_version"] = CLASSIFIER_VERSION.encode("utf-8")
    table = table.replace_schema_metadata(meta)
    pq.write_table(table, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--snapshot", required=True, help="DuckDB snapshot (explicit; no default)")
    ap.add_argument("--panel", default="D:/RealityEngine/t260_v5/forward_panel.parquet")
    ap.add_argument("--out-dir", default="D:/RealityEngine/w3/features")
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--overwrite", action="store_true",
                    help="replace an existing output (default: write once, refuse)")
    args = ap.parse_args(argv)

    snap = Path(args.snapshot)
    if not snap.exists():
        print(f"snapshot not found: {snap}", file=sys.stderr)
        return 2
    panel = pd.read_parquet(args.panel)
    panel["date"] = pd.to_datetime(panel["date"])
    if args.start:
        panel = panel[panel["date"] >= pd.Timestamp(args.start)]
    if args.end:
        panel = panel[panel["date"] <= pd.Timestamp(args.end)]
    if "mcap" not in panel:
        panel["mcap"] = np.nan

    events, load_stats = build_events(snap)
    print(f"events after dedupe: {len(events):,}")
    print(f"  load stats: {load_stats}")

    features = build_monthly_features(events, panel[["entity_id", "date", "mcap"]])

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = snap.stem
    out_path = out_dir / f"announcement_features_{stem}.parquet"
    cov_path = out_dir / f"announcement_features_{stem}_coverage.json"
    prec_path = out_dir / f"announcement_features_{stem}_precision_sample.csv"
    if out_path.exists() and not args.overwrite:
        print(f"refusing to overwrite existing output (written once): {out_path}",
              file=sys.stderr)
        return 3
    tmp = out_path.with_name(f"{out_path.stem}.tmp.parquet")
    cov_tmp = cov_path.with_name(f"{cov_path.stem}.tmp.json")
    prec_tmp = prec_path.with_name(f"{prec_path.stem}.tmp.csv")
    write_features_parquet(features, tmp)

    report = coverage_report(events, features, load_stats)
    report["snapshot"] = str(snap)
    report["panel"] = args.panel
    report["output"] = str(out_path)
    report["rows"] = int(len(features))
    report["signal_check"] = signal_check(features, panel)
    cov_tmp.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    precision_sample(events).to_csv(prec_tmp, index=False)
    tmp.replace(out_path)
    cov_tmp.replace(cov_path)
    prec_tmp.replace(prec_path)
    print(f"wrote {out_path} ({len(features):,} rows)")
    print(f"wrote {cov_path}")
    print(f"wrote {prec_path} (fill judgement/correct columns by reading each headline)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
