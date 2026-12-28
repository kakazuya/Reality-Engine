"""When did a quarter's results become public? Two times, safe in opposite directions (T-266).

`not_before`: the figures were certainly not public earlier. `public_by`: they were certainly public.
The day comes from the structured results filing; notice words are only a second witness.
Read-only. No price or return is read or computed. Method: docs/FIRST_RELEASE.md.
"""
from bisect import bisect_left, bisect_right
from calendar import month_abbr, month_name, monthrange
from collections import defaultdict
import csv
from datetime import date, datetime, time, timedelta, timezone
import gzip
import json
import io
import os
from pathlib import Path
import re

from reality_engine.research import freshness

IST = timezone(timedelta(hours=5, minutes=30))
OPEN_TIME, CLOSE_TIME = time(9, 15), time(15, 30)
MUHURAT_CLOSE_TIME = time(23, 59, 59)
START_PERIOD = date(2020, 12, 1)
TABLE_PATH = Path(__file__).resolve().parents[1] / "data/research/first_release.csv.gz"
BUILD_COMMAND = "python -I -B reality_engine/scripts/build_first_release.py"
MAX_LAG_DAYS = 180       # a later first filing gives no times at all
DAY_MAX_BEFORE = 10      # a printed board day further before public_by is doubtful
LOOKBACK_SESSIONS = 3    # window when the board day is missing or doubtful
MUHURAT_DAYS = frozenset({
    date(2020, 11, 14), date(2021, 11, 4), date(2022, 10, 24),
    date(2023, 11, 12), date(2024, 11, 1), date(2025, 10, 21),
})

RESULT_SUBCATS = frozenset({"Financial Results", "Integrated Filing (Financial)"})
OUTCOME_SUBCATS = frozenset({"Outcome of Board Meeting", "Outcome without intimation"})
MEDIA_SUBCATS = frozenset({
    "Press Release / Media Release", "Press Release / Media Release (Revised)",
    "Investor Presentation", "Revision of outcome",
})
NEVER_LOOSE = frozenset({
    "Board Meeting", "Board Meeting Rescheduled", "Board Meeting Cancelled",
    "Closure of Trading Window", "Newspaper Publication",
})

_MONTHS = {n.lower(): i for i in range(1, 13) for n in (month_name[i], month_abbr[i])}
_MONTHS["sept"] = 9
_MON_PAT = "|".join(sorted(_MONTHS, key=len, reverse=True))
_PFX = (
    r"(?:\bend(?:ed|ing)\s+(?:on\s+)?|\bas\s+(?:on|of)\s+|"
    r"\b(?:qe(?:\s*/\s*hye)?|hye|fye)\s+|"
    r"\bresults?\s*(?:[-–—:]\s*|(?:for|of)\s+(?:the\s+)?)|"
    r"\bq[1-4](?:\s*/\s*(?:9m|h[12]|fy\s*'?\d{2,4}))?\s*[-–—:,]\s*)"
)
_ENDED_DMY = re.compile(rf"{_PFX}(\d{{1,2}})(?:st|nd|rd|th)?[\s./,-]+({_MON_PAT}|\d{{1,2}})[\s,./-]+(20\d{{2}})\b", re.I)
_ENDED_MDY = re.compile(rf"{_PFX}({_MON_PAT})[\s,]+(\d{{1,2}})(?:st|nd|rd|th)?[\s,./-]+(20\d{{2}})\b", re.I)
_ENDED_MY = re.compile(rf"{_PFX}({_MON_PAT})[\s,./-]+(20\d{{2}})\b", re.I)
_MD_OF_FY = re.compile(
    rf"\b(?:end(?:ed|ing)\s+(?:on\s+)?)({_MON_PAT})[\s,]+(\d{{1,2}})(?:st|nd|rd|th)?\s+"
    r"(?:of|for)\s+(?:the\s+)?(?:f\.?y\.?|financial\s+year)\s*'?\s*(20\d{2}|\d{2})(?:\s*[-/]\s*(\d{2,4}))?\b",
    re.I,
)
_Q_MAP = {
    "q1": 1, "1": 1, "first": 1, "1st": 1,
    "q2": 2, "2": 2, "second": 2, "2nd": 2, "h1": 2,
    "q3": 3, "3": 3, "third": 3, "3rd": 3, "9m": 3,
    "q4": 4, "4": 4, "fourth": 4, "4th": 4, "h2": 4,
}
_Q_OF_FY = re.compile(
    r"\b(?P<q>q[1-4]|h[12]|9m|quarter\s*[-:]?\s*[1-4]|(?:first|1st|second|2nd|third|3rd|fourth|4th)\s+quarter)"
    r"(?:\s*\(\s*q[1-4]\s*\))?"
    r"(?:\s*(?:,|/|and)\s*(?:q[1-4]|h[12]|9m|half[- ]?year\w*|nine\s+months?)){0,2}"
    r"(?:\s+(?:of|for|in)\s+(?:the\s+)?|\s*[-,/]?\s+)"
    r"(?:f\.?y\.?|financial\s+year)\s*'?\s*(?P<y1>20\d{2}|\d{2})(?:\s*[-/]\s*(?P<y2>\d{2,4}))?\b",
    re.I,
)
_Q4_AND_FY = re.compile(
    r"\b(?:q4|h2|quarter\s*[-:]?\s*4|(?:fourth|4th)\s+quarter)\s+and\s+(?:the\s+)?"
    r"(?:f\.?y\.?|financial\s+year)\s*'?\s*(?P<y1>20\d{2}|\d{2})(?:\s*[-/]\s*(?P<y2>\d{2,4}))?\b",
    re.I,
)
_Q_FY_COMPACT = re.compile(r"\bq([1-4])\s*(?:fy|f\.y\.?)?\s*'?\s*(20\d{2})\s*[-/]\s*(\d{2}|\d{4})\b", re.I)
_Q_FY_SHORT = re.compile(r"\bq([1-4])\s*(?:fy|f\.y\.?)\s*'?\s*(\d{2}|\d{4})(?!\s*[-/]\s*\d{2})\b", re.I)
_Q_CY = re.compile(r"\bq([1-4])\s*cy\s*'?\s*(\d{2}|\d{4})\b", re.I)
_FY_RANGE = re.compile(r"\b(?:fy|financial\s+year)\s*(20\d{2})\s*[-/]\s*(\d{2}|\d{4})\b", re.I)
_FY_SHORT = re.compile(r"\bfy\s*'?\s*(\d{2}|\d{4})(?!\s*[-/]\s*\d{2})\b", re.I)
_RE_HAS_QUARTER = re.compile(
    r"\b(?:q[1-4]|h1|9m|quarter\s*[-:]?\s*[1-4]|(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter|"
    r"quarter\s+end(?:ed|ing)|half[- ]?year\w*|nine\s+months?)\b",
    re.I,
)
# A notice that matches is never proof that the figures were out.
_RE_NOT_RELEASE = re.compile(
    r"postpon|\bdefer|\bdelay|re-?schedul|\bcancel|adjourn(?!ed\s+(?:board\s+)?meeting\s+(?:held|dated))|"
    r"not\s+(?:been\s+)?(?:approved|considered|adopted|finali)|could\s+not|unable\s+to|extension\s+of\s+time|"
    r"meeting\b[^.|]{0,80}?\b(?:(?:will|to)\s+be\s+held|is\s+scheduled)|scheduled\s+to\s+be\s+held|board\s+meeting\s+(?:intimation|notice)|prior\s+intimation|"
    r"intimation\s+of\s+(?:the\s+)?(?:date\s+of\s+)?(?:the\s+)?board\s+meeting|\bto\s+release\b|"
    r"will\s+(?:be\s+)?(?:releas|announc|declar)|(?:conference|earnings)\s+call|\baudio\b|transcript|newspaper|"
    r"subsidiar\w*\b.{0,100}?\b(?:declared|announced|released|published)|trading\s+window|\brevis|corrigend|erratum|"
    r"clarification|reg(?:ulation)?\.?\s*32\b|statement\s+of\s+deviation|23\s*\(\s*9|related\s+party|"
    r"machine\s+readable|discrepanc|re-?submi",
    re.I,
)
# Narrow on purpose: used where a miss would put `not_before` too late.
_RE_NO_FIGURES = re.compile(
    r"\bdelay|extension\s+of\s+time|could\s+not|unable\s+to|not\s+(?:been\s+)?(?:approved|considered|adopted|finali)|"
    r"meeting\b[^.|]{0,80}?\b(?:will|to)\s+be\s+held|board\s+meeting\s+intimation|trading\s+window|newspaper|"
    r"subsidiar\w*\b.{0,100}?\b(?:declared|announced|released|published)",
    re.I,
)
# BSE cuts long headlines with "....": the missing part may name the results.
_RE_FINANCIAL = re.compile(r"financial|results?\b|quarter|audited|reg(?:ulation)?s?\.?\s*(?:30\s*(?:and|&|,|read with)\s*)?33\b|\.{4}", re.I)
_RE_OTHER_MATTER = re.compile(
    r"dividend|fund\s*rais|raising\s+of\s+funds|buy-?back|allot|\besop|bonus|split|rights\s+issue|preferential|"
    r"debenture|\bncd|director|resignation|appointment|record\s+date|\bagm\b|\begm\b|acquisition|merger|"
    r"postal\s+ballot|\bqip|warrant|investment|subsidiary|borrowing",
    re.I,
)
_RE_DONE = re.compile(
    r"\bapproved\b|\bapproval\s+of\b|\benclos|\bsubmi(?:tted|ssion|tting|ts)\b|\battached\b|\badopted\b|"
    r"taken\s+on\s+record|\bresults?\b[^.]{0,80}?\b(?:quarter|half[- ]?year|year|period|months)\b[^.]{0,30}?\bended\b",
    re.I,
)
_RE_TO_CONSIDER = re.compile(r"\bto\s+consider\b", re.I)
_RE_RESULTS = re.compile(r"financial\s+results?|financial\s+statements?|\bresults?\s+(?:for|of|ended)|\bearnings\b|"
                         r"(?:un-?)?audited\b[^.]{0,40}\bresults?|quarterly\s+results?", re.I)
_RE_FIGURES = re.compile(r"financial\s+result|\bearnings\b|audited\s+result|quarter\s+ended|\bprofit\b|\bEBITDA\b|\bPAT\b", re.I)
_RE_UPDATE = re.compile(
    r"business\s+update|operational\s+update|provisional\s+(?:figures|numbers|data|business)|"
    r"sales\s+(?:volume|numbers|figures|update)|(?:auto|monthly)\s+sales|production\s+(?:and|&)\s+sales|"
    r"\b(?:deposits|advances|disbursements?)\b",
    re.I,
)


def _norm(text):
    s = str(text or "")
    for old, new in (
        ("<BR>", " "), ("<br>", " "), ("\\x0D", " "), ("\\x0A", " "),
        ("\\x27\\x27", "'"), ("\\x27", "'"), ("\\x22", '"'),
    ):
        s = s.replace(old, new)
    return re.sub(r"\s+", " ", s).strip()


def _qend(y, m):
    return date(y, m, monthrange(y, m)[1]) if m in (3, 6, 9, 12) else None


def _d(v):
    if not v:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _fy_end(y1, y2=None):
    iy1 = int(y1)
    if iy1 < 100:
        iy1 += 2000
    if y2 is not None:
        iy2 = int(y2)
        if len(y2) == 4:
            return iy2 if iy2 == iy1 + 1 else None
        return (iy1 + 1) if (iy2 % 100 == (iy1 + 1) % 100) else None
    return iy1


def _q_to_date(q, fy):
    return _qend(*{1: (fy - 1, 6), 2: (fy - 1, 9), 3: (fy - 1, 12), 4: (fy, 3)}[q])


def _q_num(tok):
    t = re.sub(r"\s+", " ", tok.strip().lower())
    if t.startswith("quarter"):
        return int(re.search(r"[1-4]", t).group(0))
    return _Q_MAP.get(t.split()[0])


def parse_period_ends(text):
    """Return the set of all unambiguous quarter-end dates parsed from text."""
    t = _norm(text)
    if not t:
        return set()
    found = set()
    for d, m, y in _ENDED_DMY.findall(t):
        mo = int(m) if m.isdigit() else _MONTHS.get(m.lower())
        try:
            dt = date(int(y), mo, int(d))
            if dt.month in (3, 6, 9, 12) and dt.day == monthrange(dt.year, dt.month)[1]:
                found.add(dt)
        except (ValueError, TypeError):
            pass
    for m, d, y in _ENDED_MDY.findall(t):
        try:
            dt = date(int(y), _MONTHS[m.lower()], int(d))
            if dt.month in (3, 6, 9, 12) and dt.day == monthrange(dt.year, dt.month)[1]:
                found.add(dt)
        except (ValueError, KeyError):
            pass
    if not found:
        for m, y in _ENDED_MY.findall(t):
            if (q := _qend(int(y), _MONTHS.get(m.lower()))):
                found.add(q)
    for m, d, y1, y2 in _MD_OF_FY.findall(t):
        fy = _fy_end(y1, y2 or None)
        mo = _MONTHS.get(m.lower())
        if fy and mo in (3, 6, 9, 12) and int(d) == monthrange(fy - (1 if mo >= 6 else 0), mo)[1]:
            found.add(_qend(fy - (1 if mo >= 6 else 0), mo))
    for match in _Q_OF_FY.finditer(t):
        q = _q_num(match.group("q"))
        fy = _fy_end(match.group("y1"), match.group("y2"))
        if q and fy:
            found.add(_q_to_date(q, fy))
    for match in _Q4_AND_FY.finditer(t):
        fy = _fy_end(match.group("y1"), match.group("y2"))
        if fy:
            found.add(date(fy, 3, 31))
    for q, y1, y2 in _Q_FY_COMPACT.findall(t):
        fy = _fy_end(y1, y2)
        if fy:
            found.add(_q_to_date(int(q), fy))
    for q, y in _Q_FY_SHORT.findall(t):
        fy = _fy_end(y)
        if fy:
            found.add(_q_to_date(int(q), fy))
    for q, y in _Q_CY.findall(t):
        found.add(_qend(2000 + int(y) if int(y) < 100 else int(y), int(q) * 3))
    # FY end is a period ONLY when no quarter/half/9M indicator is named beside it.
    if not found and not _RE_HAS_QUARTER.search(t):
        for y1, y2 in _FY_RANGE.findall(t):
            if (fy := _fy_end(y1, y2)):
                found.add(date(fy, 3, 31))
        for y in _FY_SHORT.findall(t):
            found.add(date(_fy_end(y), 3, 31))
    return found


def parse_period_end(text):
    """Parse a single unambiguous quarter-end date from notice text."""
    found = parse_period_ends(text)
    return next(iter(found)) if len(found) == 1 else None


def parse_ist(val):
    """Parse an IST timestamp string or datetime; return (datetime_ist, precision)."""
    if val is None:
        return None, None
    if isinstance(val, datetime):
        return (val.astimezone(IST) if val.tzinfo else val.replace(tzinfo=IST)), "second"
    s = str(val).strip()
    if not s:
        return None, None
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return datetime.fromisoformat(s).replace(tzinfo=IST), "day"
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return (dt.astimezone(IST) if dt.tzinfo else dt.replace(tzinfo=IST)), "second"


class IsinResolver:
    """Resolve (isin, scrip_code, symbol, ref_date) to (entity_id, active_isin, status)."""

    def __init__(self, sm_rows, sih_rows=(), bci_rows=()):
        self.isin_to_ent, self.ent_isins, self.prefix_to_ents = {}, defaultdict(list), defaultdict(set)
        self.bse_code_ents, self.sym_intervals = defaultdict(list), defaultdict(list)
        for isin, ent, sym, code, fdt, ldt in sm_rows:
            if not isin or not ent:
                continue
            self.isin_to_ent[isin] = ent
            self.ent_isins[ent].append((isin, _d(fdt), _d(ldt)))
            if isin.startswith(("INE", "IN9")):
                self.prefix_to_ents[isin[:7]].add(ent)
            if code:
                self.bse_code_ents[str(code).strip()].append((ent, isin, _d(fdt), _d(ldt)))
            if sym:
                self.sym_intervals[sym.strip().upper()].append((ent, isin, _d(fdt), _d(ldt)))
        for _, sym, isin, fdt, ldt in sih_rows:
            if (ent := self.isin_to_ent.get(isin)) and sym:
                self.sym_intervals[sym.strip().upper()].append((ent, isin, _d(fdt), _d(ldt)))
        for code, isin, fdt, ldt in bci_rows:
            if (ent := self.isin_to_ent.get(isin)) and code:
                self.bse_code_ents[str(code).strip()].append((ent, isin, _d(fdt), _d(ldt)))

    def _active_isin(self, ent, ref):
        cands = self.ent_isins.get(ent, [])
        if ref and cands:
            hits = [i for i, f, l in cands if (f is None or f <= ref) and (l is None or ref <= l)]
            if len(hits) == 1:
                return hits[0]
            if not hits:
                prior = sorted((l or date.min, i) for i, f, l in cands if f is None or f <= ref)
                return prior[-1][1] if prior else None
        return cands[0][0] if len(cands) == 1 else None

    def _lookup(self, rows, ref):
        hits = {(e, i) for e, i, f, l in rows if ref is None or ((f is None or f <= ref) and (l is None or ref <= l))}
        for pool in ({e for e, _ in hits}, {e for e, _, _, _ in rows}):
            if len(pool) == 1:
                ent = next(iter(pool))
                return ent, (self._active_isin(ent, ref) or (next(iter(hits))[1] if hits else None)), "resolved"
            if len(pool) > 1:
                return None, None, "isin_ambiguous"
        return None, None, None

    def resolve(self, isin=None, scrip_code=None, symbol=None, ref_date=None):
        ref, raw = _d(ref_date), (isin or "").strip().upper()
        if raw and not raw.startswith("IN0000"):
            ent = self.isin_to_ent.get(raw)
            if not ent and raw.startswith(("INE", "IN9")):
                ents = self.prefix_to_ents.get(raw[:7], set())
                ent = next(iter(ents)) if len(ents) == 1 else None
            if ent:
                return ent, (self._active_isin(ent, ref) or raw), "resolved"
        for val, table in ((scrip_code, self.bse_code_ents), (symbol and symbol.strip().upper(), self.sym_intervals)):
            if val and (res := self._lookup(table.get(str(val).strip(), []), ref))[2]:
                return res
        return None, None, "isin_unresolved"


def _text(n):
    return _norm(f"{n.get('subject') or ''} | {n.get('headline') or ''}")


def is_update(subcat, text):
    """Preliminary sales or deposit numbers: flagged, never a release."""
    return bool(_RE_UPDATE.search(text)) and not _RE_FIGURES.search(text) and subcat not in RESULT_SUBCATS


def is_loose(subcat, text):
    """Could this notice hold the figures? Loose on purpose: only lowers `not_before`."""
    if subcat in NEVER_LOOSE or is_update(subcat, text):
        return False
    return subcat in RESULT_SUBCATS | OUTCOME_SUBCATS | MEDIA_SUBCATS or bool(_RE_FIGURES.search(text))


def names_results(subcat, text, period_end, anchored):
    """The notice's own words say this quarter's results are done. `anchored`: a filed board day bounds it."""
    if subcat not in RESULT_SUBCATS | OUTCOME_SUBCATS or _RE_NOT_RELEASE.search(text):
        return False
    periods = parse_period_ends(text)
    if not periods or max(periods) != period_end or not _RE_RESULTS.search(text) or not _RE_DONE.search(text):
        return False
    return anchored or not _RE_TO_CONSIDER.search(text) or bool(re.search(r"\bapproved\b", text, re.I))


def _maybe_results(subcat, text, period_end):
    """Loose second witness, only to push `not_before` earlier when no board day is usable."""
    if subcat not in RESULT_SUBCATS | OUTCOME_SUBCATS or _RE_NO_FIGURES.search(text):
        return False
    if subcat in OUTCOME_SUBCATS and _RE_OTHER_MATTER.search(text) and not _RE_FINANCIAL.search(text):
        return False  # clearly about something else; a cut-off or generic headline still counts
    return parse_period_ends(text) <= {period_end}


def build_session_closes(session_dates, muhurat_days=MUHURAT_DAYS):
    """Sorted IST session closes, weekend sessions included; Muhurat days close at 23:59:59."""
    days = sorted({_d(d) for d in session_dates if _d(d)})
    return [datetime.combine(d, MUHURAT_CLOSE_TIME if d in muhurat_days else CLOSE_TIME, tzinfo=IST) for d in days]


def build_session_opens(session_dates, muhurat_days=MUHURAT_DAYS):
    """Normal 09:15 opens; a Muhurat evening is not a normal open."""
    days = sorted({_d(d) for d in session_dates if _d(d)} - set(muhurat_days))
    return [datetime.combine(d, OPEN_TIME, tzinfo=IST) for d in days]


def reaction_start(row, closes):
    """Last session close strictly before `not_before`, or None."""
    if not row or not row.get("not_before"):
        return None
    i = bisect_left(closes, parse_ist(row["not_before"])[0])
    return closes[i - 1] if i else None


def entry_open(row, opens):
    """First normal open strictly after `public_by`, or None if it has not happened yet."""
    if not row or not row.get("public_by"):
        return None
    i = bisect_right(opens, parse_ist(row["public_by"])[0])
    return opens[i] if i < len(opens) else None


def _midnight(d):
    return datetime.combine(d, time(0), tzinfo=IST)


def window(period_end, filings, notices, closes):
    """Both release times for one quarter of one company.

    filings: results_filings dicts (row_id, board_meeting, broadcast_ts, dissem_ts) of this quarter.
    notices: the company's notices [(ts, row_id, subcat, text)] after the quarter end, sorted by ts.
    Returns a row dict; state is usable, wide, text_only or none.
    """
    after_q = _midnight(period_end + timedelta(days=1))
    limit = _midnight(period_end + timedelta(days=MAX_LAG_DAYS + 1))
    notices = [n for n in notices if after_q <= n[0] < limit]
    session_days = [c.date() for c in closes]

    def back(d):
        i = bisect_left(session_days, d) - LOOKBACK_SESSIONS
        return session_days[max(i, 0)] if session_days else d

    stamps = []  # (ts, source, row_id, board_day)
    for f in filings:
        for source, key in (("nse_broadcast", "broadcast_ts"), ("xbrl_dissemination", "dissem_ts")):
            ts, precision = parse_ist(f.get(key))
            if precision == "second" and ts is not None and ts >= after_q:
                stamps.append((ts, source, f["row_id"], _d(f.get("board_meeting"))))
    stamps.sort(key=lambda x: (x[0], x[1], x[2]))
    filed = stamps[0] if stamps else None
    # Only days printed by the time the first filing was out; a later filing is not known then.
    days = sorted(x[3] for x in stamps if x[3] and x[0] <= filed[0])
    board = next((d for d in days if d > period_end), days[0] if days else None)
    anchored = bool(filed and board and period_end < board <= filed[0].date())

    if filed:
        floor = _midnight(board if anchored else back(filed[0].date()))
        words = [(n[0], "notice", n[1]) for n in notices
                 if (anchored or board is None) and floor <= n[0] <= filed[0]
                 and names_results(n[2], n[3], period_end, anchored)]
        public = min([filed[:3], *words], key=lambda x: x[0])
    else:
        words = [(n[0], "notice", n[1]) for n in notices if names_results(n[2], n[3], period_end, False)]
        public = words[0] if words else None
    row = {"period_end": period_end, "board_day": board, "not_before": None, "public_by": None,
           "not_before_source": "", "not_before_id": "", "public_by_source": "", "public_by_id": "",
           "day_state": "", "early_update_at": None, "known_at": None, "state": "none"}
    if public is None or public[0] >= limit:
        return row
    public_ts = public[0]
    if board is None:
        day_state = "missing"
    elif not period_end < board <= public_ts.date() or (public_ts.date() - board).days > DAY_MAX_BEFORE:
        day_state = "doubtful"
    else:
        day_state = "ok"
    if day_state == "ok":
        start = _midnight(board)
    else:
        first = back(public_ts.date())
        if board and period_end < board < first:
            first = board
        start = _midnight(first)

    seen = [(n[0], n[2], n[1]) for n in notices if start <= n[0] <= public_ts and is_loose(n[2], n[3])]
    low = (seen[0][0], seen[0][1], seen[0][2]) if seen else (min(start, public_ts), "board_day" if day_state == "ok" else "window", "")
    if day_state == "doubtful":  # e.g. a re-upload after a demerger: the figures may be as old as the window
        low = (min(start, public_ts), "window", "")
    # A notice before the window contradicts the printed day: believe the earlier one.
    near = start - timedelta(days=DAY_MAX_BEFORE)
    for n in notices:
        if n[0] >= start or n[0] >= low[0]:
            break
        if names_results(n[2], n[3], period_end, False) or ((day_state != "ok" or n[0] >= near) and _maybe_results(n[2], n[3], period_end)):
            low = (n[0], n[2], n[1])
            day_state = "doubtful" if day_state == "ok" else day_state
            break
    not_before = min(max(low[0], after_q), public_ts)
    apart = bisect_left(closes, public_ts) - bisect_left(closes, not_before)
    row.update(
        not_before=not_before, public_by=public_ts, day_state=day_state,
        not_before_source=low[1], not_before_id=low[2], public_by_source=public[1], public_by_id=public[2],
        early_update_at=next((n[0] for n in notices if n[0] <= public_ts and is_update(n[2], n[3])), None),
        known_at=max(public_ts, filed[0]) if filed else public_ts,
        state=("usable" if apart <= 1 else "wide") if filed else "text_only",
    )
    return row


def resolve_entity(entity_id, isin, notices, filings, expected, closes, resolver=None):
    """One row per (entity, period_end). `expected` adds quarters that may end as state none."""
    parsed = []
    for n in notices:
        ts, precision = parse_ist(n.get("ts"))
        if precision == "second" and ts is not None:
            parsed.append((ts, str(n["row_id"]), str(n.get("subcat") or "").strip(), _text(n)))
    parsed.sort(key=lambda x: (x[0], x[1]))
    by_quarter = defaultdict(list)
    for f in filings:
        pe = _d(f.get("period_end"))
        if pe and pe >= START_PERIOD:
            by_quarter[pe].append(f)
    quarters = set(by_quarter) | {_d(p) for p in expected}
    for ts, _, sub, text in parsed:
        if sub in RESULT_SUBCATS | OUTCOME_SUBCATS:
            quarters |= {p for p in parse_period_ends(text) if p < ts.date()}
    times = [p[0] for p in parsed]
    rows = []
    for pe in sorted(q for q in quarters if q and q >= START_PERIOD):
        lo = bisect_left(times, _midnight(pe + timedelta(days=1)))
        hi = bisect_left(times, _midnight(pe + timedelta(days=MAX_LAG_DAYS + 1)))
        row = window(pe, by_quarter.get(pe, []), parsed[lo:hi], closes)
        if row["state"] == "none" and pe not in by_quarter and pe not in {_d(p) for p in expected}:
            continue  # only a passing mention in some notice
        ref = row["not_before"].date() if row["not_before"] else pe
        row.update(entity_id=entity_id, isin=(resolver._active_isin(entity_id, ref) if resolver else None) or isin)
        rows.append(row)
    return rows


def build_index(rows):
    return {(k, pe): r for r in rows if (pe := _d(r.get("period_end"))) for k in (r.get("entity_id"), r.get("isin")) if k}


_DATE_COLUMNS = ("period_end", "board_day", "reaction_start")
_TIME_COLUMNS = ("not_before", "public_by", "entry_open", "early_update_at", "known_at")
_CACHE = {}


def load_table(path=None, fresh_at=None):
    """The one current table as the index `release_window` takes. Cached until the file changes.

    A reader of today's releases passes `fresh_at` (now): a table whose summary.json data-through date is too old is
    refused (`freshness.Stale`). Tests over past quarters pass nothing."""
    path = Path(path or TABLE_PATH)
    if fresh_at is not None:
        summary = path.parent / "summary.json"
        through = json.loads(summary.read_bytes()).get("data_through") if summary.exists() else None
        freshness.require_fresh("release table", through, fresh_at)
    try:
        stat = path.stat()
    except FileNotFoundError:
        raise FileNotFoundError(f"release table absent: {path}; build it with: {BUILD_COMMAND}") from None
    stamp = (stat.st_mtime_ns, stat.st_size)
    if _CACHE.get(path, (None,))[0] != stamp:
        with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        for row in rows:
            for key in _DATE_COLUMNS:
                row[key] = date.fromisoformat(row[key]) if row[key] else None
            for key in _TIME_COLUMNS:
                row[key] = datetime.fromisoformat(row[key]) if row[key] else None
            row["price_eligible"] = row["price_eligible"] == "True"
        _CACHE[path] = (stamp, build_index(rows))
    return _CACHE[path][1]


def release_window(isin_or_entity, period_end, as_of=None, table=None):
    """The row with both times and evidence ids; None if absent or any of its evidence is after `as_of`."""
    if table is None:
        raise ValueError("release_window needs table=load_table(): without a table nothing is known")
    row = table.get((isin_or_entity, _d(period_end)))
    if not row or not row.get("public_by"):
        return None
    if as_of is not None and parse_ist(row.get("known_at") or row["public_by"])[0] > parse_ist(as_of)[0]:
        return None
    return row


def first_release(isin_or_entity, period_end, as_of=None, table=None):
    """Old name: `first_public_at` is `public_by`."""
    row = release_window(isin_or_entity, period_end, as_of=as_of, table=table)
    return {**row, "first_public_at": row["public_by"]} if row else None


CSV_COLUMNS = [
    "entity_id", "isin", "symbol", "period_end", "not_before", "public_by", "state", "day_state", "board_day",
    "reaction_start", "entry_open", "early_update_at", "not_before_source", "not_before_id",
    "public_by_source", "public_by_id", "known_at", "price_eligible",
]


def write_csv_gz(rows, path):
    """Deterministic: sorted rows, LF, gzip mtime=0. Atomic: a failed write keeps the old file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        _write(rows, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _write(rows, path):
    with open(path, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            with io.TextIOWrapper(gz, encoding="utf-8", newline="\n") as fh:
                w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, extrasaction="ignore", lineterminator="\n")
                w.writeheader()
                for r in sorted(rows, key=lambda r: (str(r["entity_id"]), r["period_end"])):
                    out = {}
                    for k in CSV_COLUMNS:
                        v = r.get(k)
                        if isinstance(v, datetime):
                            v = v.replace(microsecond=0).isoformat()
                        elif isinstance(v, date):
                            v = v.isoformat()
                        out[k] = "" if v is None else v
                    w.writerow(out)
