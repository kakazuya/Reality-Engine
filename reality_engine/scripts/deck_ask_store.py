from __future__ import annotations
import csv
import datetime as dt
import difflib
import functools
import json
import re
import sqlite3
import zlib
from decimal import Decimal, InvalidOperation
from pathlib import Path
from reality_engine.db.readonly import connect_ro
from reality_engine.scripts.deck_labels import NOT_PROVEN_REASON as NOT_PROVEN
from reality_engine.scripts.deck_labels import FOREIGN_PERIOD_REASON as NOT_OWN_LABEL

ROOT = Path(__file__).resolve().parents[2]
LOCAL_TZ = dt.timezone(dt.timedelta(hours=5, minutes=30))
SUFFIX = {"limited", "ltd", "private", "pvt", "co", "company", "corp", "corporation", "plc", "llp", "inc"}
_MF = re.compile("(?i)\\bmutual\\s+fund\\b|\\bmf\\b|\\betf\\b|exchange\\s+traded|\\bscheme\\b|\\bfund\\b")
_QUARTER = re.compile("(?i)\\b(?:(Q[1-4])|([1-4])Q)\\s*[- ]?(FY|CY)\\s*'?((?:19|20)?\\d{2})\\b")
_LABEL = re.compile(
    r"^(?:(?P<q>[Qq]\s*[1-4]|[1-4]\s*[Qq])|(?P<h>[Hh]\s*[12]|[12]\s*[Hh])|(?P<n>9\s*M))?\s*[-]?\s*(?P<cal>FY|CY|F|C)\s*'?(?P<fy>(?:19|20)?\d{2})(?:\s*[-/]\s*(?P<fy2>(?:19|20)?\d{2}))?$",
    re.I,
)
_MONTHS_FULL = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
_MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_ACCEPTED_PERIODS = (
    "Q1FY27, Q3CY25, Q3 CY25, H1FY26, 9MFY26, FY26, CY25, quarter ended Sep 30, 2025, Mar'24, Q4 & FY24, YYYY-MM-DD"
)
_CATALOG: dict = {}


@functools.lru_cache(maxsize=65536)
def norm(s: str) -> str:
    s = str(s or "").lower().replace("&", " and ")
    return " ".join(re.sub("[^a-z0-9]+", " ", s).split())


@functools.lru_cache(maxsize=65536)
def compact(s: str) -> str:
    return re.sub("[^a-z0-9]+", "", str(s or "").lower())


@functools.lru_cache(maxsize=65536)
def strip_name(name: str) -> str:
    toks = norm(name).split()
    while len(toks) > 1 and toks[-1] in SUFFIX:
        toks.pop()
    return " ".join(toks)


def _spell(t: str) -> str:
    t = str(t or "").lower()
    t = t.replace("ae", "e").replace("oe", "e")
    t = re.sub(r"yse", "yze", t)
    t = re.sub(r"isation$", "ization", t)
    t = re.sub(r"iser$", "izer", t)
    t = re.sub(r"isers$", "izers", t)
    t = re.sub(r"ised$", "ized", t)
    t = re.sub(r"ising$", "izing", t)
    t = re.sub(r"ises$", "izes", t)
    t = re.sub(r"ise$", "ize", t)
    t = re.sub(r"ours$", "ors", t)
    t = re.sub(r"our$", "or", t)
    t = re.sub(r"([bcdfghjklmnpqrstvwxyz])re$", r"\1er", t)
    t = re.sub(r"ence$", "ense", t)
    t = re.sub(r"ogue$", "og", t)
    return t


def _tok_keys(t: str) -> set[str]:
    b = _spell(t)
    out = {b}
    if len(b) > 3 and b.endswith("s"):
        out.add(b[:-1])
    if len(b) > 4 and b.endswith("ies"):
        out.add(b[:-3] + "y")
    return out


def spell_variants(word: str) -> list[str]:
    w = str(word or "").lower()
    if not w or not re.fullmatch("[a-z]+", w):
        return [w] if w else []
    out = {w, _spell(w)}
    if w.endswith("ize"):
        out.add(w[:-3] + "ise")
    if w.endswith("ise"):
        out.add(w[:-3] + "ize")
    if w.endswith("ization"):
        out.add(w[:-7] + "isation")
    if w.endswith("isation"):
        out.add(w[:-7] + "ization")
    if w.endswith("ized"):
        out.add(w[:-4] + "ised")
    if w.endswith("ised"):
        out.add(w[:-4] + "ized")
    if w.endswith("izing"):
        out.add(w[:-5] + "ising")
    if w.endswith("ising"):
        out.add(w[:-5] + "izing")
    if w.endswith("or"):
        out.add(w[:-2] + "our")
    if w.endswith("our"):
        out.add(w[:-3] + "or")
    if w.endswith("er"):
        out.add(w[:-2] + "re")
    if w.endswith("re"):
        out.add(w[:-2] + "er")
    if w.endswith("ense"):
        out.add(w[:-4] + "ence")
    if w.endswith("ence"):
        out.add(w[:-4] + "ense")
    if w.endswith("og"):
        out.add(w + "ue")
    if w.endswith("ogue"):
        out.add(w[:-4] + "og")
    if w.endswith("yze"):
        out.add(w[:-3] + "yse")
    if w.endswith("yse"):
        out.add(w[:-3] + "yze")
    return sorted(out)


def _edit_le(a: str, b: str, n: int) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > n:
        return False
    la, lb = len(a), len(b)
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        best = cur[0]
        for j in range(1, lb + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
            if cur[j] < best:
                best = cur[j]
        if best > n:
            return False
        prev = cur
    return prev[lb] <= n


def _tok_sim(a: str, b: str) -> float:
    ka, kb = _tok_keys(a), _tok_keys(b)
    if ka & kb:
        return 1.0
    aa, bb = _spell(a), _spell(b)
    if not aa or not bb:
        return 0.0
    m = max(len(aa), len(bb))
    if min(len(aa), len(bb)) >= 4 and _edit_le(aa, bb, 1 if m <= 7 else 2):
        return 0.88
    if min(len(aa), len(bb)) >= 5:
        r = difflib.SequenceMatcher(None, aa, bb, autojunk=False).ratio()
        if r >= 0.82:
            return r * 0.9
    return 0.0


def decode(blob) -> str:
    if not blob:
        return ""
    try:
        return zlib.decompress(blob).decode("utf-8", "replace")
    except Exception:
        try:
            return blob.decode("utf-8", "replace")
        except Exception:
            return str(blob)


def store_path(explicit=None) -> Path:
    cands = []
    if explicit:
        cands.append(Path(explicit))
    import os

    env = os.environ.get("DECK_STORE")
    if env:
        cands.append(Path(env))
    cwd = Path.cwd()
    cands += [
        cwd / "out/decks.db",
        cwd / "out/merged/decks.db",
        cwd / "out/reference_main.db",
        ROOT / "out/decks.db",
        ROOT / "out/merged/decks.db",
    ]
    for p in cands:
        if p.exists():
            return p
    raise FileNotFoundError("deck store missing or unreadable; set DECK_STORE or pass db in the JSON args")


def connect(db=None) -> tuple[sqlite3.Connection, Path]:
    path = store_path(db).resolve()
    con = connect_ro(path)
    con.row_factory = sqlite3.Row
    return (con, path)


def _parse_dt(value) -> dt.datetime | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        if re.fullmatch("\\d{4}-\\d{2}-\\d{2}", s):
            d = dt.datetime.fromisoformat(s + "T00:00:00")
        else:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    if d.tzinfo is not None:
        d = d.astimezone(LOCAL_TZ).replace(tzinfo=None)
    return d


def cutoff(as_of) -> dt.datetime | None:
    if as_of is None or str(as_of).strip() == "":
        return None
    s = str(as_of).strip()
    try:
        if re.fullmatch("\\d{4}-\\d{2}-\\d{2}", s):
            d = dt.date.fromisoformat(s)
            return dt.datetime.combine(d, dt.time(23, 59, 59))
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError as e:
        raise ValueError(f"as_of must be YYYY-MM-DD or ISO datetime, got {as_of!r}") from e
    if d.tzinfo is not None:
        d = d.astimezone(LOCAL_TZ).replace(tzinfo=None)
    return d


def known_le(known_at, cut) -> bool:
    if cut is None:
        return True
    d = _parse_dt(known_at)
    if isinstance(cut, str):
        cut = cutoff(cut)
    return d is not None and d <= cut


def find_file(db_path: Path, name: str) -> Path | None:
    cands = [
        db_path.parent / name,
        db_path.parent / "out" / name,
        db_path.parent.parent / "inputs" / name,
        db_path.parent.parent / "out" / name,
        Path.cwd() / name,
        Path.cwd() / "inputs" / name,
        Path.cwd() / "out" / name,
        ROOT / name,
        ROOT / "inputs" / name,
        ROOT / "out" / name,
    ]
    for p in cands:
        if p.exists() and p.is_file():
            return p
    return None


_MONTHS = {
    m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))
}


def _date(s: str) -> str:
    parts = str(s or "").strip().split("-")
    if len(parts) == 3:
        mo = _MONTHS.get(parts[1][:3].lower())
        if mo and parts[0].isdigit() and parts[2].isdigit():
            try:
                return dt.date(int(parts[2]), mo, int(parts[0])).isoformat()
            except ValueError:
                return ""
    return ""


def _last_day(y: int, m: int) -> dt.date:
    import calendar

    return dt.date(y, m, calendar.monthrange(y, m)[1])


def _month_num(name: str) -> int | None:
    s = str(name or "").strip().lower().rstrip(".")
    if s in _MONTHS_FULL:
        return _MONTHS_FULL[s]
    if len(s) >= 3 and s[:3] in _MONTHS:
        return _MONTHS[s[:3]]
    return None


def _sub_months_end(end: dt.date, months: int) -> dt.date:
    idx = end.year * 12 + end.month - 1 - months
    return _last_day(idx // 12, idx % 12 + 1)


def _fy_end(year: int, year_end: int) -> dt.date:
    return _last_day(year, year_end)


def _label_from_end(end: dt.date, year_end: int | None) -> str | None:
    ye = year_end or 3
    cand = _fy_end(end.year, ye)
    if cand < end:
        cand = _fy_end(end.year + 1, ye)
    diff = (cand.year - end.year) * 12 + (cand.month - end.month)
    if diff < 0 or diff % 3:
        return None
    q = 4 - diff // 3
    if q < 1 or q > 4:
        return None
    return f"Q{q}{'CY' if ye == 12 else 'FY'}{cand.year % 100:02d}"


def _bad_period(value, why: str = "period not recognised"):
    raise ValueError(f"{why}: {value!r}; accepted forms: {_ACCEPTED_PERIODS}")


def _parse_ended(s: str, original, year_end: int | None) -> dict | None:
    m = re.match(r"(?i)^(quarter|half[\s-]*year|half|nine[\s-]*months?|9[\s-]*months?|year)\s+ended\s+(.+)$", s.strip())
    if not m:
        return None
    kind_w = re.sub(r"(?i)[\s-]+", "", m.group(1)).lower()
    kind = {
        "quarter": "quarter",
        "halfyear": "half",
        "half": "half",
        "ninemonths": "nine_months",
        "9months": "nine_months",
        "year": "year",
    }[kind_w]
    rest = m.group(2).strip().rstrip(".")
    d = None
    mm = re.fullmatch(r"(?i)(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\.?,?\s+(\d{4})", rest)
    if mm and _month_num(mm.group(2)):
        try:
            d = dt.date(int(mm.group(3)), _month_num(mm.group(2)), int(mm.group(1)))
        except ValueError:
            d = None
    if d is None:
        mm = re.fullmatch(r"(?i)([A-Za-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", rest)
        if mm and _month_num(mm.group(1)):
            try:
                d = dt.date(int(mm.group(3)), _month_num(mm.group(1)), int(mm.group(2)))
            except ValueError:
                d = None
    if d is None:
        _bad_period(original)
    label = _label_from_end(d, year_end) if kind == "quarter" else f"{kind} ended {d.isoformat()}"
    return {
        "label": label or f"{kind} ended {d.isoformat()}",
        "kind": kind,
        "end": d.isoformat(),
        "fy": None,
        "date": d.isoformat(),
    }


def _parse_month(s: str, original: str) -> dict | None:
    # Mar'24, Mar 2024, March-24, 31 Mar 2024, Mar 31, 2024
    m1 = re.fullmatch(r"(?i)(?:(\d{1,2})(?:st|nd|rd|th)?[\s\-/.]+)?([A-Za-z]{3,9})\.?[\s\-'\u2019/]+(\d{2}|\d{4})", s)
    m2 = re.fullmatch(r"(?i)([A-Za-z]{3,9})\.?[\s\-'\u2019/]+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", s)
    day = None
    mo = None
    yy = None
    if m1:
        day = int(m1.group(1)) if m1.group(1) else None
        mo = _month_num(m1.group(2))
        yy = m1.group(3)
    elif m2:
        mo = _month_num(m2.group(1))
        day = int(m2.group(2))
        yy = m2.group(3)
    if not mo or not yy:
        return None
    year = int(yy) if len(yy) == 4 else (2000 + int(yy) if int(yy) < 70 else 1900 + int(yy))
    last = _last_day(year, mo)
    if day is not None:
        try:
            d = dt.date(year, mo, day)
        except ValueError:
            _bad_period(original)
        if day == last.day:
            return {
                "label": f"{_MONTH_ABBR[mo - 1]}-{year % 100:02d}",
                "kind": "month",
                "end": last.isoformat(),
                "date": last.isoformat(),
                "fy": None,
            }
        return {"label": s, "kind": "date", "end": d.isoformat(), "date": d.isoformat(), "fy": None}
    return {
        "label": f"{_MONTH_ABBR[mo - 1]}'{year % 100:02d}",
        "kind": "month",
        "end": last.isoformat(),
        "date": last.isoformat(),
        "fy": None,
    }


def _period_one(value: str, year_end: int | None = None) -> dict:
    original = str(value or "")
    s = original.strip()
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-").replace("\u2014", "-")
    s = re.sub(r"(?i)\bnine[\s-]*months?\b", "9M", s)
    s = re.sub(r"(?i)\bfirst[\s-]*quarter\b", "Q1", s)
    s = re.sub(r"(?i)\bsecond[\s-]*quarter\b", "Q2", s)
    s = re.sub(r"(?i)\bthird[\s-]*quarter\b", "Q3", s)
    s = re.sub(r"(?i)\bfourth[\s-]*quarter\b", "Q4", s)
    s = re.sub(r"(?i)\bfirst[\s-]*half\b", "H1", s)
    s = re.sub(r"(?i)\bsecond[\s-]*half\b", "H2", s)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            d = dt.date.fromisoformat(s)
        except ValueError:
            _bad_period(original)
        return {"label": s, "kind": "date", "end": d.isoformat(), "fy": None}
    got = _parse_ended(s, original, year_end)
    if got:
        return got
    m = _LABEL.fullmatch(s)
    if m:
        code = (m.group("q") or m.group("h") or m.group("n") or "").replace(" ", "").upper()
        if code.endswith("Q"):
            code = "Q" + code[0]
        elif code.endswith("H"):
            code = "H" + code[0]
        fy = int(m.group("fy2") or m.group("fy")) % 100
        year = 2000 + fy
        cal = m.group("cal").upper()
        cal = "CY" if cal.startswith("C") else "FY"
        anchor = 12 if cal == "CY" else (year_end or 3)
        anchor_end = _fy_end(year, anchor)
        if code.startswith("Q"):
            q = int(code[1])
            end = _sub_months_end(anchor_end, (4 - q) * 3)
            kind, label = ("quarter", f"Q{q}{cal}{fy:02d}")
        elif code.startswith("H"):
            h = int(code[1])
            end = _sub_months_end(anchor_end, (2 - h) * 6)
            kind, label = ("half", f"H{h}{cal}{fy:02d}")
        elif code == "9M":
            end = _sub_months_end(anchor_end, 3)
            kind, label = ("nine_months", f"9M{cal}{fy:02d}")
        else:
            end = anchor_end
            kind, label = ("year", f"{cal}{fy:02d}")
        return {"label": label, "kind": kind, "end": end.isoformat(), "fy": fy}
    got = _parse_month(s, original)
    if got:
        return got
    _bad_period(original)


def period_specs(value: str, year_end: int | None = None) -> list[dict]:
    s = str(value or "").strip()
    if not s:
        _bad_period(value)
    s_probe = re.sub(r"(?i)\bnine[\s-]*months?\b", "9M", s)
    parts = [p.strip() for p in re.split(r"\s*(?:&|\band\b)\s*", s_probe, flags=re.I) if p.strip()]
    if len(parts) > 1:
        out = []
        parsed = []
        failed = []
        for p in parts:
            try:
                parsed.append(_period_one(p, year_end))
            except ValueError:
                failed.append(p)
        ref = None
        for got in parsed:
            if isinstance(got.get("fy"), int):
                cand = got
                if ref is None or (cand["kind"] == "year" and ref["kind"] != "year"):
                    ref = cand
        for p in parts:
            bare = re.fullmatch(r"(?i)(Q\s*[1-4]|[1-4]\s*Q|H\s*[12]|[12]\s*H|9\s*M)", p.strip())
            if bare and ref is not None:
                code = bare.group(1).replace(" ", "").upper()
                if code.endswith("Q"):
                    code = "Q" + code[0]
                elif code.endswith("H"):
                    code = "H" + code[0]
                cal = (
                    "CY"
                    if str(ref.get("label", "")).startswith(("Q", "H", "9M", "C")) and "CY" in str(ref.get("label", ""))
                    else ("CY" if str(ref.get("label", "")).startswith("CY") else "FY")
                )
                try:
                    out.append(_period_one(f"{code}{cal}{ref['fy']:02d}", year_end))
                except ValueError:
                    _bad_period(value)
            else:
                try:
                    out.append(_period_one(p, year_end))
                except ValueError:
                    _bad_period(value)
        return out
    return [_period_one(s, year_end)]


def period_spec(value: str, year_end: int | None = None) -> dict:
    specs = period_specs(value, year_end)
    if len(specs) == 1:
        return specs[0]
    return {"label": str(value), "kind": "any", "targets": specs, "end": None, "fy": None}


def _target_list(target) -> list[dict]:
    if target is None:
        return []
    if isinstance(target, (list, tuple)):
        out = []
        for x in target:
            out.extend(_target_list(x))
        return out
    if isinstance(target, dict) and target.get("targets"):
        return _target_list(target["targets"])
    return [target]


def _cal_month(value) -> int | None:
    s = str(value or "").strip().lower()
    if not s:
        return None
    return _month_num(s) or (12 if s in ("dec", "december") else None)


def year_end_month(con: sqlite3.Connection, isins) -> int | None:
    keys = sorted({str(x).upper() for x in (isins or []) if x})
    if not keys:
        return None
    marks = ",".join("?" * len(keys))
    try:
        cols = {str(r[1]) for r in con.execute("PRAGMA table_info(deck)")}
        if "fiscal_calendar" in cols:
            vals = [
                r[0]
                for r in con.execute(f"SELECT DISTINCT fiscal_calendar FROM deck WHERE UPPER(isin) IN ({marks})", keys)
                if r[0]
            ]
            ms = {_cal_month(v) for v in vals} - {None}
            if len(ms) == 1:
                return next(iter(ms))
    except sqlite3.Error:
        pass
    try:
        qs = [
            str(r[0] or "").strip().upper()
            for r in con.execute(f"SELECT DISTINCT quarter FROM deck WHERE UPPER(isin) IN ({marks})", keys)
        ]
    except sqlite3.Error:
        return None
    cy = sum(1 for q in qs if re.fullmatch(r"Q[1-4]CY\d\d", q))
    fy = sum(1 for q in qs if re.fullmatch(r"Q[1-4]FY\d\d", q))
    if cy and cy >= fy:
        return 12
    if fy:
        return 3
    return None


def year_end_name(month: int | None) -> str:
    return _MONTH_ABBR[(month or 3) - 1]


def year_end_note(month: int | None) -> str | None:
    if not month or month == 3:
        return None
    idx = 2024 * 12 + (month - 1) - 11
    sy, sm = divmod(idx, 12)
    sm += 1
    end = _MONTH_ABBR[month - 1]
    if sy == 2024 and sm == 1:
        return f"FY24 = Jan-{end} 2024"
    return f"FY24 = {_MONTH_ABBR[sm - 1]} {sy}-{end} 2024"


def report_period(con: sqlite3.Connection, deck: sqlite3.Row | dict, cache: dict | None = None) -> str:
    d = dict(deck) if not isinstance(deck, dict) else deck
    q = str(d.get("quarter") or "").strip().upper()
    m = re.fullmatch(r"Q\s*([1-4])\s*([FC])\s*Y\s*(\d\d)", q)
    if m:
        return f"Q{m.group(1)}{m.group(2)}Y{m.group(3)}"
    if q and q not in ("UNKNOWN", "NONE", "NULL") and re.fullmatch(r"[A-Z0-9 /\-]{2,24}", q):
        return q.replace(" ", "")
    key = d.get("id")
    if cache is not None and key is not None and key in cache:
        return cache[key]
    out = ""
    sha = d.get("sha256")
    if sha:
        try:
            rows = con.execute(
                "SELECT pa.period,pa.period_end,pa.period_type,f.period_reason FROM presentation_fact_all pa "
                "JOIN fact f ON f.id=pa.fact_id WHERE pa.deck_sha256=? AND f.period_reason IS NULL "
                "AND pa.period_type IN ('quarter','half','nine_months','year') ORDER BY pa.fact_id LIMIT 200",
                (str(sha).lower(),),
            ).fetchall()
        except sqlite3.Error:
            rows = []
        for r in rows:
            raw = str(r[0] or "").strip().upper()
            mm = re.fullmatch(r"Q\s*([1-4])\s*([FC])\s*Y\s*(\d\d)", raw)
            if mm and r[2] == "quarter":
                out = f"Q{mm.group(1)}{mm.group(2)}Y{mm.group(3)}"
                break
        if not out:
            ye = None
            try:
                ye = year_end_month(con, [d.get("isin")]) if d.get("isin") else None
            except Exception:
                ye = None
            for r in rows:
                pe = str(r[1] or "")[:10]
                if pe and r[2] == "quarter":
                    try:
                        lab = _label_from_end(dt.date.fromisoformat(pe), ye)
                    except ValueError:
                        lab = None
                    if lab:
                        out = lab
                        break
    if cache is not None and key is not None:
        cache[key] = out
    return out


def _symbol_events(db_path: Path, entries: dict) -> dict:
    sc = find_file(db_path, "symbolchange.csv")
    back, rows = ({}, [])
    if sc and sc.exists():
        with open(sc, newline="", encoding="utf-8-sig") as fh:
            rd = csv.reader(fh)
            next(rd, None)
            for col in rd:
                if len(col) < 4:
                    continue
                nm, old_s, new_s, eff = (col[0].strip(), col[1].strip(), col[2].strip(), col[3].strip())
                if _MF.search(nm):
                    continue
                old, new = (compact(old_s), compact(new_s))
                if old and new and (old != new):
                    back.setdefault(new, set()).add(old)
                    rows.append((_date(eff), old, new))
    sym_owner: dict[str, set] = {}
    memo = {}

    def closure(s):
        if s in memo:
            return memo[s]
        out, stack = (set(), [s])
        while stack:
            x = stack.pop()
            if x in out:
                continue
            out.add(x)
            for o in back.get(x, ()):
                if o not in out:
                    stack.append(o)
        memo[s] = out
        return out

    for key, e in entries.items():
        if not e.get("nse_symbol"):
            continue
        syms = [compact(e["nse_symbol"])] + [compact(x) for x in e.get("former_symbols", []) if x]
        out = set()
        for a in syms:
            if not a:
                continue
            out |= closure(a) if a in back else {a}
        for x in out:
            sym_owner.setdefault(x, set()).add(key)
    for d, old, new in rows:
        owners = sym_owner.get(new, set()) | sym_owner.get(old, set())
        if len(owners) == 1:
            k = next(iter(owners))
            entries[k]["symbol_events"].append((d, old.upper(), new.upper()))
    nc = find_file(db_path, "namechange.csv")
    if nc and nc.exists():
        with open(nc, newline="", encoding="utf-8-sig") as fh:
            rd = csv.reader(fh)
            next(rd, None)
            for col in rd:
                if len(col) < 4:
                    continue
                sym, oldn, newn, eff = [x.strip() for x in col[:4]]
                if _MF.search(oldn) or _MF.search(newn):
                    continue
                owners = sym_owner.get(compact(sym), set())
                if len(owners) != 1:
                    continue
                key = next(iter(owners))
                if oldn or newn:
                    entries[key]["name_events"].append((_date(eff), oldn, newn))
    return sym_owner


def _used_names(entries: dict) -> dict:
    owners = {}

    def add(key, name):
        n = norm(name)
        if not n:
            return
        owners.setdefault(n, set()).add(key)
        if " " in n:
            s = strip_name(name)
            if s != n:
                owners.setdefault(s, set()).add(key)
            first = s.split()[0]
            if len(first) >= 3:
                owners.setdefault(first, set()).add(key)

    for key, e in entries.items():
        if e.get("company_name"):
            add(key, e["company_name"])
        for d, old, new in e.get("name_events", []):
            if old:
                add(key, old)
            if new:
                add(key, new)
        for d, old, new in e.get("symbol_events", []):
            if old:
                add(key, old)
            if new:
                add(key, new)
    return owners


def _view(e: dict, day: str | None, owners: dict) -> dict:
    def name_at(day):
        evs = sorted(
            [(d or "0000-01-01", o, n) for d, o, n in e.get("name_events", [])], key=lambda x: (x[0], x[1], x[2])
        )
        if not evs:
            return e.get("company_name") or ""
        if day is not None and day < evs[0][0]:
            return evs[0][1] or e.get("company_name") or ""
        if day is None:
            return e.get("company_name") or evs[-1][2] or ""
        past = [x for x in evs if x[0] <= day]
        if not past:
            return evs[0][1] or e.get("company_name") or ""
        cur = e.get("company_name") or ""
        if past[-1] == evs[-1] and cur and (strip_name(cur) == strip_name(past[-1][2])):
            return cur
        return past[-1][2] or cur

    def symbol_at(day):
        evs = sorted(
            [(d or "0000-01-01", o, n) for d, o, n in e.get("symbol_events", [])], key=lambda x: (x[0], x[1], x[2])
        )
        cur = e.get("symbol") or e.get("nse_symbol") or ""
        if not evs:
            return cur
        if day is not None and day < evs[0][0]:
            return evs[0][1] or cur
        if day is None:
            return cur or evs[-1][2]
        past = [x for x in evs if x[0] <= day]
        if not past:
            return evs[0][1] or cur
        if past[-1] == evs[-1] and cur and (compact(cur) == compact(past[-1][2])):
            return cur
        return past[-1][2] or cur

    name = name_at(day)
    symbol = symbol_at(day)
    key = e["key"]
    base_name = e.get("company_name") or ""
    base_sym = e.get("symbol") or e.get("nse_symbol") or ""
    names_id = e.get("id_names") or []
    syms_id = e.get("id_symbols") or []
    if names_id:
        if day is None:
            cur = e.get("id_name_current") or ""
            if cur:
                name = cur
            elif base_name and any(norm(r["value"]) == norm(base_name) for r in names_id):
                name = base_name
        else:
            dated = [r for r in names_id if r["valid_from"] or r["valid_to"]]
            covering = [
                r
                for r in dated
                if (not r["valid_from"] or r["valid_from"] <= day) and (not r["valid_to"] or day <= r["valid_to"])
            ]
            if base_name and any(norm(r["value"]) == norm(base_name) for r in covering):
                name = base_name
            elif covering:
                pick = sorted(
                    covering,
                    key=lambda r: (
                        len(r["value"].replace(" ", "")),
                        len(r["value"].split()),
                        r["valid_from"] or "0000",
                    ),
                    reverse=True,
                )[0]
                name = pick["value"]
    if syms_id:
        if day is None:
            cur = e.get("id_symbol_current") or ""
            if cur:
                symbol = cur
            elif base_sym and any(compact(r["value"]) == compact(base_sym) for r in syms_id):
                symbol = base_sym
        else:
            dated = [r for r in syms_id if r["valid_from"] or r["valid_to"]]
            covering = [
                r
                for r in dated
                if (not r["valid_from"] or r["valid_from"] <= day) and (not r["valid_to"] or day <= r["valid_to"])
            ]
            if base_sym and any(compact(r["value"]) == compact(base_sym) for r in covering):
                symbol = base_sym
            elif covering:
                symbol = sorted(covering, key=lambda r: (r["valid_from"] or "0000", len(r["value"])), reverse=True)[0][
                    "value"
                ]

    def other_owns(nm):
        cur = owners.get(strip_name(nm), set()) | owners.get(norm(nm), set())
        return bool(cur) and (key not in cur or len(cur) > 1)

    former = []
    evs = sorted([(d or "0000-01-01", o, n) for d, o, n in e.get("name_events", [])], key=lambda x: (x[0], x[1], x[2]))
    intervals = []
    if evs:
        if evs[0][1]:
            intervals.append((evs[0][1], "0000-01-01", evs[0][0]))
        for i, (d, old, new) in enumerate(evs):
            end = evs[i + 1][0] if i + 1 < len(evs) else None
            if new:
                intervals.append((new, d, end))
    else:
        intervals.append((base_name, "0000-01-01", None))
    for nm, start, end in intervals:
        if not nm or strip_name(nm) == strip_name(name):
            continue
        if day is not None:
            ok_start = start == "0000-01-01" or start <= day
            ended = end is not None and end <= day
            if not (ok_start and ended):
                continue
        if other_owns(nm):
            continue
        if nm not in former:
            former.append(nm)

    def add_former(nm):
        if not nm or norm(nm) == norm(name) or strip_name(nm) == strip_name(name):
            return
        if other_owns(nm):
            return
        if nm not in former:
            former.append(nm)

    for r in names_id:
        val, vf, vt = r["value"], r["valid_from"], r["valid_to"]
        if day is not None:
            if vf and vf > day:
                continue
            if vt and vt < day:
                add_former(val)
        else:
            if vt:
                add_former(val)

    fsyms = []
    for d, old, new in e.get("symbol_events", []):
        if old and old != symbol and (not other_owns(old)):
            if day is None or (d and d <= day):
                if old not in fsyms:
                    fsyms.append(old)

    def add_former_sym(s):
        if s and compact(s) != compact(symbol) and not other_owns(s) and s not in fsyms:
            fsyms.append(s)

    for r in syms_id:
        val, vf, vt = r["value"], r["valid_from"], r["valid_to"]
        if day is not None:
            if vf and vf > day:
                continue
            if vt and vt < day:
                add_former_sym(val)
        else:
            if vt:
                add_former_sym(val)
    isin = e.get("isin") or ""
    return {
        "company_name": name,
        "symbol": symbol,
        "isin": isin,
        "all_isins": sorted(e["all_isins"]),
        "former_names": former,
        "former_symbols": fsyms,
    }


def _alias_variants(value: str, kind: str) -> list[tuple[str, str, str]]:
    if not value:
        return []
    out = []
    variants = {norm(value), strip_name(value)}
    toks = [t for t in strip_name(value).split() if t not in ("and", "of", "the")]
    if len(toks) >= 2:
        variants.add(" ".join(toks[:2]))
    if len(toks) >= 3:
        variants.add(" ".join(toks[:3]))
    for a in sorted(variants):
        if a:
            out.append((a, kind, value))
    if kind in ("short name", "exchange name", "former name"):
        c = compact(value)
        if c and c != norm(value):
            out.append((c, kind, value))
    return out


def _entry_aliases(e: dict, view: dict | None = None, day: str | None = None) -> list[tuple[str, str, str]]:
    v = view or e["view"]
    out = [(compact(isin), "ISIN", isin) for isin in v["all_isins"]]
    sym = v.get("symbol") or ""
    if sym:
        sn, sc = (norm(sym), compact(sym))
        out.append((sn, "symbol", sym))
        if sc != sn:
            out.append((sc, "symbol", sym))
    for old in v.get("former_symbols") or ():
        if old:
            on, oc = (norm(old), compact(old))
            if on:
                out.append((on, "former symbol", old))
            if oc and oc != on:
                out.append((oc, "former symbol", old))
    nm = v.get("company_name") or ""
    if nm:
        nn, ns = (norm(nm), strip_name(nm))
        out.append((nn, "name", nm))
        if ns != nn:
            out.append((ns, "name", nm))
    for old in v.get("former_names") or ():
        if not old:
            continue
        out += _alias_variants(old, "former name")
    if e.get("id_names") or e.get("id_symbols"):
        cur_name, cur_sym = nm, sym
        windows = []
        for r in e.get("id_names") or []:
            val, vf, vt = r["value"], r["valid_from"], r["valid_to"]
            if day is not None and vf and vf > day:
                continue
            if norm(val) == norm(cur_name):
                continue
            if (day is not None and vt and vt < day) or (day is None and vt):
                kind = "former name"
            elif day is not None and vf and not vt:
                kind = "short name" if len(val.split()) <= 2 and len(val) <= 16 else "exchange name"
            else:
                kind = "short name" if len(val.split()) <= 2 and len(val) <= 16 else "exchange name"
            windows.append((val, kind))
        for r in e.get("id_symbols") or []:
            val, vf, vt = r["value"], r["valid_from"], r["valid_to"]
            if day is not None and vf and vf > day:
                continue
            if compact(val) == compact(cur_sym):
                continue
            kind = "former symbol" if ((day is not None and vt and vt < day) or (day is None and vt)) else "symbol"
            windows.append((val, kind))
        for val, kind in windows:
            out += _alias_variants(val, kind)
            if kind == "former symbol":
                out += _alias_variants(val, "former name")
    seen, uniq = (set(), [])
    for a, k, val in out:
        if a and (a, k) not in seen:
            seen.add((a, k))
            uniq.append((a, k, val))
    return uniq


def _base_entries(con: sqlite3.Connection, db_path: Path) -> tuple[dict, dict]:
    decks = [
        dict(r)
        for r in con.execute(
            "SELECT DISTINCT id,isin,company_name,symbol,exchange,known_at FROM deck WHERE isin IS NOT NULL AND isin<>''"
        ).fetchall()
    ]
    groups: dict[str, list[dict]] = {}
    for d in decks:
        groups.setdefault(str(d["isin"]).upper(), []).append(d)
    entries = {}
    for isin, drows in groups.items():
        sym = next((str(d.get("symbol")) for d in drows if d.get("symbol")), "")
        name = next((str(d.get("company_name")) for d in drows if d.get("company_name")), "")
        entries[isin] = {
            "key": isin,
            "isin": isin,
            "all_isins": {isin},
            "company_name": name,
            "symbol": sym,
            "nse_symbol": sym,
            "bse_code": "",
            "former_symbols": [],
            "former_names": [],
            "store_isins": {isin},
            "name_events": [],
            "symbol_events": [],
            "_csv": False,
        }
    global_owners: dict[str, set] = {}
    by_symbol = {}
    for e in entries.values():
        if e["nse_symbol"]:
            by_symbol.setdefault(compact(e["nse_symbol"]), e)
    csv_path = find_file(db_path, "company_list.csv")
    if csv_path:
        with open(csv_path, newline="", encoding="utf-8-sig") as fh:
            for raw in csv.DictReader(fh):
                row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k}
                isin = (row.get("isin") or "").upper()
                if not isin:
                    continue
                nm = row.get("company_name") or ""
                sym = row.get("nse_symbol") or ""
                for key in {norm(nm), strip_name(nm)} - {""}:
                    global_owners.setdefault(key, set()).add("g:" + isin)
                if norm(nm) and " " in norm(nm):
                    global_owners.setdefault(strip_name(nm).split()[0], set()).add("g:" + isin)
                if isin in entries:
                    entries[isin].update(
                        company_name=nm or entries[isin]["company_name"],
                        symbol=sym or entries[isin]["symbol"],
                        nse_symbol=sym or entries[isin]["symbol"],
                        bse_code=row.get("bse_code") or "",
                        former_symbols=[
                            x.strip() for x in str(row.get("former_symbols") or "").split("|") if x.strip()
                        ],
                        _csv=True,
                    )
                elif sym:
                    match = by_symbol.get(compact(sym))
                    if match is not None and (not match["_csv"]):
                        match["all_isins"].add(isin)
                        match["company_name"] = nm or match["company_name"]
                        match["symbol"] = match["nse_symbol"] = sym
                        match["bse_code"] = row.get("bse_code") or ""
                        match["former_symbols"] = [
                            x.strip() for x in str(row.get("former_symbols") or "").split("|") if x.strip()
                        ]
                        match["_csv"] = True
    for e in entries.values():
        e.pop("_csv", None)
    return (entries, global_owners)


def _iso_date(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    s = str(value).strip()
    return s[:10] if s else None


DEFAULT_IDENTITY_DB = Path("D:/RealityEngine/research/identity/identity.duckdb")


def _identity_path(identity_db) -> Path | None:
    if identity_db not in (None, ""):
        return Path(str(identity_db))
    try:
        if DEFAULT_IDENTITY_DB.exists():
            return DEFAULT_IDENTITY_DB
    except OSError:
        pass
    return None


def _identity_rows(identity_db) -> tuple[list[dict], dict, dict, dict, bool]:
    """Read the identity DuckDB's security_name table read-only.

    Returns (rows, security->isin, security->{name,symbol}, security->dated isin observations, opened).
    """
    p = _identity_path(identity_db)
    if p is None or not p.exists():
        return ([], {}, {}, {}, False)
    try:
        import duckdb

        con = duckdb.connect(str(p), read_only=True)
    except Exception:
        return ([], {}, {}, {}, False)
    try:
        try:
            cur = con.execute(
                "SELECT security_id, attr, value, valid_from, valid_to, exchange, source FROM security_name"
            )
            raw = cur.fetchall()
        except Exception:
            return ([], {}, {}, {}, False)
        rows = []
        for sid, attr, val, vf, vt, exch, src in raw:
            if val is None or str(val).strip() == "":
                continue
            rows.append(
                {
                    "security_id": str(sid or ""),
                    "attr": str(attr or "").strip().lower(),
                    "value": " ".join(str(val).split()),
                    "valid_from": _iso_date(vf),
                    "valid_to": _iso_date(vt),
                    "exchange": str(exch or "") or None,
                    "source": str(src or "") or None,
                }
            )
        sec_isin = {}
        sec_cur = {}
        sec_obs: dict[str, list[tuple[str, str | None, str | None]]] = {}
        try:
            for sid, isin, isin_cur, nm, sym in con.execute(
                "SELECT security_id, primary_isin, isin_current, name_current, nse_symbol_current FROM security"
            ).fetchall():
                v = str(isin or isin_cur or "").strip().upper()
                if v:
                    sec_isin[str(sid)] = v
                sec_cur[str(sid)] = {
                    "name": " ".join(str(nm or "").split()),
                    "symbol": str(sym or "").strip(),
                }
        except Exception:
            pass
        try:
            for sid, isin, of, ot in con.execute(
                "SELECT security_id, isin, observed_from, observed_to FROM security_isin_observed"
            ).fetchall():
                if isin:
                    v = str(isin).strip().upper()
                    sec_obs.setdefault(str(sid or ""), []).append((v, _iso_date(of), _iso_date(ot)))
                    sec_isin.setdefault(str(sid or ""), v)
        except Exception:
            pass
        return (rows, sec_isin, sec_cur, sec_obs, True)
    finally:
        try:
            con.close()
        except Exception:
            pass


def _identity_names(identity_db) -> list[tuple[str, str, str, str]]:
    rows, sec_isin, _cur, _obs, _ = _identity_rows(identity_db)
    out = []
    for r in rows:
        if r["attr"] != "name":
            continue
        sec = sec_isin.get(r["security_id"], "")
        if sec:
            out.append((sec, "", r["value"], "exchange name"))
    return out


def _in_window(day: str | None, vf: str | None, vt: str | None) -> bool:
    if day is None:
        return True
    if vf and vf > day:
        return False
    if vt and vt < day:
        return False
    return True


def _window_ended(day: str | None, vt: str | None) -> bool:
    if not vt:
        return False
    return day is None or vt < day


def _load_catalog(db_path: Path, con: sqlite3.Connection, identity_db=None) -> dict:
    entries, global_owners = _base_entries(con, db_path)
    _symbol_events(db_path, entries)
    owners = _used_names(entries)
    for name, keys in global_owners.items():
        owners.setdefault(name, set()).update(keys)
    rows, sec_isin, sec_cur, sec_obs, opened = _identity_rows(identity_db)
    if rows:
        by_isin = {}
        for e in entries.values():
            for x in e.get("all_isins", ()):
                by_isin[str(x).upper()] = e
        sec_isins: dict[str, set[str]] = {}
        for sid, isin in sec_isin.items():
            if isin:
                sec_isins.setdefault(sid, set()).add(isin.upper())
        for r in rows:
            if r["attr"] == "isin" and r["security_id"] and r["value"]:
                sec_isins.setdefault(r["security_id"], set()).add(r["value"].strip().upper())
        for sid, obs in sec_obs.items():
            for isin, _f, _l in obs:
                sec_isins.setdefault(sid, set()).add(isin.upper())

        def entries_for(sid, rec=None):
            isins = sec_isins.get(sid, set())
            if rec is not None and len(isins) > 1:
                day = rec.get("valid_from") or rec.get("valid_to")
                if day and sid in sec_obs:
                    for isin, f, l in sec_obs[sid]:
                        if (not f or f <= day) and (not l or day <= l) and isin in by_isin:
                            return [by_isin[isin]]
            return [by_isin[x] for x in isins if x in by_isin]

        sec_entry = {}
        for sid, isins in sec_isins.items():
            fits = {by_isin[x]["key"] for x in isins if x in by_isin}
            if len(fits) == 1:
                sec_entry[sid] = entries[next(iter(fits))]
        for sid, cur in sec_cur.items():
            e = sec_entry.get(sid)
            if not e:
                continue
            if cur.get("name"):
                e["id_name_current"] = cur["name"]
            if cur.get("symbol"):
                e["id_symbol_current"] = cur["symbol"]
        for r in rows:
            if r["attr"] not in ("name", "nse_symbol"):
                continue
            rec = {
                "value": r["value"],
                "valid_from": r["valid_from"],
                "valid_to": r["valid_to"],
                "exchange": r["exchange"],
                "source": r["source"],
            }
            fits = entries_for(r["security_id"], rec)
            if len({e["key"] for e in fits}) != 1:
                continue
            e = fits[0]
            if r["attr"] == "name":
                e.setdefault("id_names", []).append(rec)
            else:
                e.setdefault("id_symbols", []).append(rec)
    for e in entries.values():
        e["view"] = _view(e, None, owners)
        e["aliases"] = _entry_aliases(e, day=None)
        dates = [d for d, _, _ in e["name_events"] + e["symbol_events"] if d]
        for r in (e.get("id_names") or []) + (e.get("id_symbols") or []):
            for k in ("valid_from", "valid_to"):
                if r.get(k):
                    dates.append(r[k])
        e["max_event"] = max(dates or [""])
        e["max_page"] = ""
    names_searched = bool(opened)
    return {
        "path": str(db_path),
        "entries": entries,
        "owners": owners,
        "page_loaded": False,
        "identity_searched": names_searched,
    }


def catalog(con: sqlite3.Connection, db_path: Path, identity_db=None) -> dict:
    ident = _identity_path(identity_db)
    files = [
        db_path,
        find_file(db_path, "company_list.csv"),
        find_file(db_path, "namechange.csv"),
        find_file(db_path, "symbolchange.csv"),
    ]
    if ident is not None:
        files.append(ident)
    stamp = tuple(((str(p), p.stat().st_mtime_ns if p and p.exists() else 0) for p in files))
    key = (str(db_path.resolve()), str(ident or ""))
    got = _CATALOG.get(key)
    if got and got[0] == stamp:
        return got[1]
    cat = _load_catalog(db_path, con, ident)
    _CATALOG[key] = (stamp, cat)
    return cat


def identity_note(cat: dict) -> dict:
    if cat.get("identity_searched"):
        return {"former_names_searched": True}
    return {
        "former_names_searched": False,
        "former_names_note": "former names were not searched: no readable identity_db given",
    }


def _near(a: str, b: str) -> float:
    if not a or not b or a == b:
        return 0.0
    if abs(len(a) - len(b)) > max(2, len(a) // 4):
        return 0.0
    if len(a) >= 4 and abs(len(a) - len(b)) <= 1 and _edit1(a, b):
        return 1.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _edit1(a: str, b: str) -> bool:
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum((x != y for x, y in zip(a, b))) <= 1
    if len(a) > len(b):
        a, b = (b, a)
    i = j = edits = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            edits += 1
            if edits > 1:
                return False
            j += 1
    return True


def _entry_view(e: dict, day: str | None, owners: dict):
    if day and (e.get("max_event", "") > day or e.get("max_page", "") > day):
        view = _view(e, day, owners)
        return (view, _entry_aliases(e, view, day))
    return (e["view"], e["aliases"])


def _name_word_key(t: str) -> str:
    """Equality key for a name word: British/American spellings only, never a
    repeated-letter or broad fuzzy fold that would turn a typo into a match."""
    w = str(t or "").lower()
    if not w:
        return w
    w = re.sub(r"yse", "yze", w)
    w = re.sub(r"isation$", "ization", w)
    w = re.sub(r"iser$", "izer", w)
    w = re.sub(r"isers$", "izers", w)
    w = re.sub(r"ised$", "ized", w)
    w = re.sub(r"ising$", "izing", w)
    w = re.sub(r"ises$", "izes", w)
    w = re.sub(r"ise$", "ize", w)
    w = re.sub(r"ence$", "ense", w)
    w = re.sub(r"ogue$", "og", w)
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith("s") and w[:-1].endswith(("ize", "izer", "yze", "yzer", "ization")):
        return w[:-1]
    return w


def _name_words_match(qt: list[str], name: str) -> bool:
    qtoks = [t for t in qt if t not in ("and", "of", "the")]
    ntoks = [t for t in strip_name(name).split() if t not in ("and", "of", "the")]
    if not qtoks or not ntoks:
        return False
    nkeys = {_name_word_key(n) for n in ntoks}
    return all(_name_word_key(q) in nkeys for q in qtoks)


def _near_tokens(qtoks: list[str], alias_text: str) -> float:
    atoks = [t for t in strip_name(alias_text).split() if t not in ("and", "of", "the")]
    if not qtoks or not atoks:
        return 0.0
    sims = []
    for q in qtoks:
        best = max((_tok_sim(q, a) for a in atoks), default=0.0)
        if best <= 0.0:
            return 0.0
        sims.append(best)
    return sum(sims) / len(sims)


def match_company(cat: dict, text: str, cut=None, offset: int = 0, limit: int = 8, with_total: bool = False):
    hits, total = _match_company_all(cat, text, cut)
    start = max(0, int(offset or 0))
    page = hits[start : start + max(0, int(limit or 8))] if limit else hits[start:]
    return (page, total) if with_total else page


def _match_company_all(cat: dict, text: str, cut=None) -> tuple[list[dict], int]:
    qn, qc = (norm(text), compact(text))
    if not qn and (not qc):
        return ([], 0)
    day = cut.date().isoformat() if isinstance(cut, dt.datetime) else str(cut)[:10] if cut else None
    qstrip = strip_name(text)
    qt = qstrip.split() or qn.split()
    hits: dict[str, tuple] = {}
    entries = cat["entries"]
    owners = cat.get("owners", {})

    def put(key, score, kind, value, alias, view):
        old = hits.get(key)
        if old is None or score > old[0] or (score == old[0] and kind != "name words" and (old[2] == "name words")):
            hits[key] = (score, kind, value, alias, view)

    for key, e in entries.items():
        view, aliases = _entry_view(e, day, owners)
        for a, kind, val in aliases:
            if kind == "ISIN" and qc == a:
                put(key, 100, "ISIN", val, val, view)
            elif kind in ("symbol", "former symbol") and (qn == a or qc == a):
                put(key, 96 if kind == "symbol" else 88, kind, val, val, view)
            elif kind == "name" and (qn == a or strip_name(text) == a):
                put(key, 94, "name", view["company_name"] or val, val, view)
            elif kind == "former name" and (qn == a or strip_name(text) == a):
                put(key, 90, "former name", view["company_name"] or val, val, view)
            elif kind == "short name" and (qn == a or qc == a or strip_name(text) == a):
                put(key, 89, "short name", view["company_name"] or val, val, view)
            elif kind == "exchange name" and (qn == a or strip_name(text) == a):
                put(key, 86, "exchange name", view["company_name"] or val, val, view)
        cname = view.get("company_name") or ""
        if qt and cname and _name_words_match(qt, cname):
            qtoks = [t for t in qt if t not in ("and", "of", "the")]
            ntoks = [t for t in strip_name(cname).split() if t not in ("and", "of", "the")]
            head = {_name_word_key(n) for n in ntoks[: len(qtoks)]}
            score = (
                80
                if all(_name_word_key(q) in head for q in qtoks) and len(qtoks) <= len(ntoks)
                else 74
            )
            put(key, score, "name words", cname, " ".join(qtoks), view)
    out = []
    for key, (score, kind, value, alias, view) in hits.items():
        e = entries[key]
        out.append(
            {
                "entry": e,
                "view": view,
                "score": score,
                "match": kind,
                "matched": value,
                "alias": alias,
                "held": bool(e["store_isins"]),
            }
        )
    out.sort(key=lambda x: (-x["score"], not x["held"], x["view"]["isin"]))
    dedup, seen = ([], set())
    for h in out:
        v = h["view"]
        # distinct ISINs are distinct companies even with the same name and no symbol;
        # merge only entries proven to be the same identity (same ISIN key).
        key = str(h["entry"].get("key") or v.get("isin") or "").upper()
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        dedup.append(h)
    return (dedup, len(dedup))


def near_companies(cat: dict, text: str, cut=None, offset: int = 0, limit: int = 8):
    """Tentative near-spelling suggestions only; never an exact match and no slides."""
    qtoks = [t for t in norm(strip_name(text)).split() if t not in ("and", "of", "the")]
    if len(norm(text)) < 4 or not qtoks:
        return ([], 0)
    day = cut.date().isoformat() if isinstance(cut, dt.datetime) else str(cut)[:10] if cut else None
    owners = cat.get("owners", {})
    out, seen = ([], set())
    for key, e in cat["entries"].items():
        view, aliases = _entry_view(e, day, owners)
        best = (0.0, "", "")
        for a, kind, val in aliases:
            if kind == "ISIN" or "symbol" in kind or len(a) < 3:
                continue
            sim = _near_tokens(qtoks, val if kind in ("name", "former name", "short name", "exchange name") else a)
            if sim > best[0]:
                best = (sim, kind, val)
        if best[0] < 0.72:
            continue
        isin_key = str(e.get("key") or view.get("isin") or "").upper()
        if isin_key in seen:
            continue
        seen.add(isin_key)
        out.append({"entry": e, "view": view, "score": min(89, round(55 + 34 * best[0])), "match": "near spelling",
                    "matched": view.get("company_name") or best[2], "alias": best[2], "held": bool(e["store_isins"])})
    out.sort(key=lambda x: (-x["score"], not x["held"], x["view"]["isin"]))
    start = max(0, int(offset or 0))
    page = out[start : start + max(0, int(limit or 8))] if limit else out[start:]
    return (page, len(out))


def resolve_one(cat: dict, text: str, cut=None):
    hits, total = match_company(cat, text, cut, offset=0, limit=0, with_total=True)
    if not hits:
        near = near_companies(cat, text, cut, offset=0, limit=0)[0]
        return {"near": near} if near else None
    if len(hits) == 1:
        return {**hits[0], "total": total}
    return {"ambiguous": True, "hits": hits, "total": total}


def presentations(con: sqlite3.Connection, entry: dict, cut, cache: dict | None = None,
                  include_superseded: bool = False) -> list[dict]:
    if not entry.get("store_isins"):
        return []
    marks = ",".join("?" * len(entry["store_isins"]))
    rows = con.execute(
        f"SELECT id,sha256,isin,company_name,symbol,known_at,title,quarter,quarter_certain FROM deck WHERE UPPER(isin) IN ({marks}) ORDER BY known_at,sha256",
        [x.upper() for x in entry["store_isins"]],
    ).fetchall()
    rows = [r for r in rows if known_le(r["known_at"], cut)]
    if not rows:
        return []
    by_sha = {str(r["sha256"]).lower(): dict(r) for r in rows}
    for d in by_sha.values():
        d["sha256"] = d["sha256"].lower()
        d["date"] = str(d["known_at"] or "")[:10]
        d["period"] = report_period(con, d, cache)
        d["replaced_by"] = None
        d["revised_from"] = None
        d["newer_revision_unread"] = False
    active = []
    cache = cache if isinstance(cache, dict) else {}
    for sha, d in by_sha.items():
        chain = revision_chain(con, sha, cut, cache)
        stored = [s for s in chain if s in by_sha]
        if not include_superseded and stored and stored[-1] != sha:
            continue
        if sha in chain:
            idx = chain.index(sha)
            if idx > 0:
                d["revised_from"] = chain[idx - 1]
            if idx + 1 < len(chain):
                nxt = chain[idx + 1]
                d["replaced_by"] = nxt
                if nxt not in by_sha:
                    d["newer_revision_unread"] = True
        active.append(d)
    stats = {}
    if active:
        ids = [d["id"] for d in active]
        marks = ",".join("?" * len(ids))
        stats = {
            d: (int(p or 0), int(r or 0))
            for d, p, r in con.execute(
                f"SELECT deck_id,COUNT(*),SUM(CASE WHEN source LIKE 'reader%' THEN 1 ELSE 0 END) FROM page WHERE deck_id IN ({marks}) GROUP BY deck_id",
                ids,
            )
        }
    out = []
    for d in sorted(active, key=lambda x: (str(x["known_at"] or ""), x["sha256"]), reverse=True):
        pages, readers = stats.get(d["id"], (0, 0))
        d.update(pages=pages, read=readers > 0, fully_read=pages > 0 and readers >= pages)
        out.append(d)
    return out


def deck_summary(p: dict, long_title: bool = False) -> dict:
    out = {"sha256": p["sha256"], "date": p["date"], "period": p["period"], "read": bool(p.get("read"))}
    if p.get("quarter_certain") == "no":
        out["period_certain"] = False
    elif p.get("quarter_certain") == "yes":
        out["period_certain"] = True
    if p.get("revised_from"):
        out["revised_from"] = p["revised_from"]
    if p.get("replaced_by"):
        out["replaced_by"] = p["replaced_by"]
    if p.get("newer_revision_unread"):
        out["newer_revision_unread"] = True
    if long_title and p.get("title"):
        t = " ".join(str(p["title"]).split())
        out["title"] = t if len(t) <= 100 else t[:99] + "…"
    return out


def page_source_read(source: str | None) -> bool:
    return str(source or "").startswith("reader")


def presentation_matches_period(p: dict, target, year_end: int | None = None) -> bool:
    targets = _target_list(target)
    if not targets:
        return True
    pp = str(p.get("period") or "")
    p_date = str(p.get("date") or "")
    for t in targets:
        if t["kind"] == "date":
            try:
                if pp and period_spec(pp, year_end)["end"] == t["end"]:
                    return True
            except ValueError:
                pass
            if p_date == t["label"] or p_date == t["end"]:
                return True
            continue
        if not pp:
            if p_date == t["end"]:
                return True
            continue
        try:
            sp = period_spec(pp, year_end)
        except ValueError:
            continue
        if sp["end"] == t["end"]:
            if t["kind"] == "year":
                if sp["kind"] in ("year", "quarter"):
                    return True
            elif t["kind"] in ("quarter", "half", "nine_months"):
                if sp["kind"] == t["kind"]:
                    return True
            elif t["kind"] in ("month", "date"):
                return True
            continue
        if t["kind"] in ("quarter", "half", "nine_months", "year") and sp["end"] == t["end"]:
            return True
        if t["kind"] == "month":
            try:
                end_p = dt.date.fromisoformat(sp["end"])
                end_t = dt.date.fromisoformat(t["end"])
                if (end_p.year, end_p.month) == (end_t.year, end_t.month):
                    return True
            except ValueError:
                pass
    return False


def presentation_period_end(p: dict, year_end: int | None = None) -> dt.date | None:
    try:
        return dt.date.fromisoformat(period_spec(p.get("period") or "", year_end)["end"])
    except ValueError:
        try:
            return dt.date.fromisoformat(p["date"])
        except ValueError:
            return None


def period_type_of(f: dict) -> str:
    pt = str(f.get("period_type") or "").strip()
    pr = str(f.get("period_reason") or "").strip()
    if pt in ("quarter", "half", "nine_months", "year", "month", "point") and (not pr):
        return pt
    if pt in ("quarter", "half", "nine_months", "year", "month", "point") and pr:
        return pt
    return "not confirmed"


_EXPLICIT_END = re.compile(
    r"(?i)\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b|"
    r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b"
)


_LEAD_LENGTHS = ("month", "quarter", "half", "nine_months", "year")
_ENDED_DURATION_RE = re.compile(
    r"(?i)^(?:(1|one|3|three|6|six|9|nine|12|twelve)\s*-?\s*(?:months?|m)|"
    r"(quarter(?:ly)?|half[\s-]*year(?:ly)?|half|(?:full\s+)?year|annual|month(?:ly)?|q[1-4]|h[12]))\s+"
    r"ended(?:\s+on)?\s+(.+)$"
)
_DURATION_WORD_KIND = {
    "1": "month", "one": "month", "month": "month", "monthly": "month",
    "3": "quarter", "three": "quarter", "quarter": "quarter", "quarterly": "quarter",
    "q1": "quarter", "q2": "quarter", "q3": "quarter", "q4": "quarter",
    "6": "half", "six": "half", "half": "half", "halfyear": "half", "halfyearly": "half",
    "h1": "half", "h2": "half",
    "9": "nine_months", "nine": "nine_months",
    "12": "year", "twelve": "year", "year": "year", "fullyear": "year", "annual": "year",
}


def _parse_ended_date(rest: str) -> str | None:
    s = str(rest or "").strip().rstrip(".,;")
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            return dt.date.fromisoformat(s).isoformat()
        except ValueError:
            return None
    mm = re.fullmatch(r"(?i)(\d{1,2})(?:st|nd|rd|th)?[\s,./-]+([A-Za-z]+)\.?,?[\s,./-]+(\d{2,4})", s)
    if mm and _month_num(mm.group(2)):
        yy = int(mm.group(3))
        if yy < 100:
            yy = 2000 + yy if yy < 70 else 1900 + yy
        try:
            return dt.date(yy, _month_num(mm.group(2)), int(mm.group(1))).isoformat()
        except ValueError:
            return None
    mm = re.fullmatch(r"(?i)([A-Za-z]+)\.?[\s,./-]+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{2,4})", s)
    if mm and _month_num(mm.group(1)):
        yy = int(mm.group(3))
        if yy < 100:
            yy = 2000 + yy if yy < 70 else 1900 + yy
        try:
            return dt.date(yy, _month_num(mm.group(1)), int(mm.group(2))).isoformat()
        except ValueError:
            return None
    mm = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", s)
    if mm:
        a, b, yy = int(mm.group(1)), int(mm.group(2)), int(mm.group(3))
        if yy < 100:
            yy = 2000 + yy if yy < 70 else 1900 + yy
        day, mo = (b, a) if (b > 12 and a <= 12) else (a, b)
        try:
            return dt.date(yy, mo, day).isoformat()
        except ValueError:
            return None
    return None


_LENGTH_WORD_RE = re.compile(
    r"(?i)\b(?:(1|one|3|three|6|six|9|nine|12|twelve)\s*-?\s*(?:months?|m)|"
    r"(quarter(?:ly)?|half[\s-]*year(?:ly)?|half|(?:full\s+)?year|annual|month(?:ly)?|q[1-4]|h[12]))\b"
)


def _bracket_period(inner: str, year_end: int | None) -> tuple[str | None, str | None]:
    """(kind, end) that a bracket such as "(9M)" or "(ended 31 Dec 2025)" prints; (None, None) for "(Consolidated)"."""
    try:
        spec = period_spec(inner, year_end)
        if spec.get("kind") != "any":
            return (spec.get("kind"), spec.get("end"))
    except ValueError:
        pass
    m = _LENGTH_WORD_RE.search(inner)
    kind = _DURATION_WORD_KIND.get(re.sub(r"[\s-]+", "", (m.group(1) or m.group(2)).lower())) if m else None
    m = re.search(r"(?i)\bended(?:\s+on)?\s+(.+)$", inner)
    return (kind, _parse_ended_date(m.group(1)) if m else None)


def _printed_period_info(f: dict, year_end: int | None = None) -> tuple[str | None, str | None]:
    """(kind, end_iso) of the printed period label. A bracket that prints a length or an end date counts:
    its length wins, and two different end dates give the end "contradiction", which matches nothing."""
    raw = str(f.get("period") or "").strip()
    if not raw:
        return (None, None)
    s = raw.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-").replace("\u2014", "-")
    brackets = []
    for _ in range(3):
        m = re.search(r"\s*\(([^)]*)\)\s*$", s)
        if not m or not s[:m.start()].strip():
            break
        brackets.append(_bracket_period(m.group(1).strip(), year_end))
        s = s[:m.start()].strip()
    kind, end = _plain_period_info(s, year_end)
    for b_kind, b_end in brackets:
        if b_end and end and b_end != end and b_kind != "date" and kind != "month":
            return (b_kind or kind, "contradiction")
        if b_end:
            end = b_end if kind != "month" or not end or b_end[:7] == end[:7] else "contradiction"
        if b_kind in _LEAD_LENGTHS and b_kind != kind:
            end = end if b_end or kind in (None, "month", "date") else None  # "FY26 (9M)": the end is not FY26's
            kind = b_kind
    return (kind, end)


def _plain_period_info(s: str, year_end: int | None) -> tuple[str | None, str | None]:
    s = re.sub(r"(?i)^for\s+the\s+", "", s).strip()
    if not s:
        return (None, None)
    try:
        spec = period_spec(s, year_end)
        if spec.get("kind") == "any":
            return (None, None)
        return (spec.get("kind"), spec.get("end"))
    except ValueError:
        pass
    m = _ENDED_DURATION_RE.match(s)
    if m:
        tok = re.sub(r"[\s-]+", "", (m.group(1) or m.group(2) or "").lower())
        kind = _DURATION_WORD_KIND.get(tok)
        return (kind, _parse_ended_date(m.group(3)))
    return (None, None)


def format_cautious_period(f: dict, year_end: int | None = None, *, balance_on_date: bool = False) -> dict:
    """Single shared period formatter for search_slides, read_slides and track_targets."""
    raw_p = str(f.get("period") or "").strip()
    pe = str(f.get("period_end") or "").strip()[:10]
    pr = str(f.get("period_reason") or "").strip()
    pt = str(f.get("period_type") or "").strip()
    ps = str(f.get("period_status") or "").strip()
    conflict = period_conflict(f, year_end)
    end_only = bool(pe) and pr == "point or unknown" and ps != "unsettled"
    p_ok = (pr != NOT_OWN_LABEL) and (
        end_only or (bool(pe) and not pr and pt in ("quarter", "half", "nine_months", "year", "month", "point"))
    )
    out: dict = {}
    if conflict:
        if pr == NOT_OWN_LABEL:
            out["period"] = f"{raw_p} (not confirmed)" if raw_p else "not confirmed"
            out["period_len"] = "not confirmed"
            out["cautious"] = True
        else:
            out["period"] = raw_p if raw_p else "not confirmed"
            out["period_len"] = period_type_of(f)
        out["date_not_settled"] = True
        out["period_note"] = (
            f"date not settled: printed {raw_p!r} conflicts with the company's {year_end_name(year_end)} year end"
        )
        return out
    if raw_p:
        out["period"] = raw_p if p_ok else f"{raw_p} (not confirmed)"
    elif p_ok:
        out["period"] = pe
    else:
        out["period"] = "not confirmed"
    out["period_len"] = period_type_of(f) if p_ok else "not confirmed"
    if pe and p_ok:
        out["period_end"] = pe
    if end_only and not balance_on_date:
        out["period_len"] = "not confirmed"
        out["period_note"] = "length of the period not proven"
        out["cautious"] = True
    elif pr == NOT_OWN_LABEL and _printed_period_info(f, year_end)[0] is None:
        out["period_note"] = "length of the period unknown"
        out["cautious"] = True
    return out


def printed_period_spec(f: dict, year_end: int | None) -> dict | None:
    raw = str(f.get("period") or "").strip()
    if not raw:
        return None
    try:
        return period_spec(raw, year_end)
    except ValueError:
        return None


def period_conflict(f: dict, year_end: int | None) -> bool:
    """True when a fiscal label stored with a March-style end contradicts a non-March company year."""
    if not year_end or year_end == 3:
        return False
    raw = str(f.get("period") or "").strip()
    pe = str(f.get("period_end") or "")[:10]
    if not raw or not pe or _EXPLICIT_END.search(raw):
        return False
    spec = printed_period_spec(f, year_end)
    if not spec or spec.get("kind") not in ("year", "quarter", "half", "nine_months") or not spec.get("end"):
        return False
    if spec["kind"] != "year" and pe[5:7] != "03":
        return False
    return spec["end"] != pe


def _printed_matches_target(f: dict, target: dict, year_end: int | None) -> bool:
    spec = printed_period_spec(f, year_end)
    if not spec or not spec.get("end") or not target or not target.get("end") or spec["end"] != target["end"]:
        return False
    if target.get("kind") == "date":
        return spec.get("kind") in ("month", "point")
    if target.get("kind") == "month":
        return spec.get("kind") == "month"
    if target.get("kind") == "year":
        return spec.get("kind") in ("year", "quarter")
    return spec.get("kind") == target.get("kind")


_BARE_YEAR = re.compile(r"^\s*'?(?:19|20)\d{2}\s*$")


def bare_year_of(f: dict) -> int | None:
    """Calendar year printed bare (e.g. axis label '2022'), else None."""
    raw = str(f.get("period") or "").strip().replace("\u2019", "'")
    if not _BARE_YEAR.match(raw):
        return None
    digits = re.sub(r"\D", "", raw)
    return int(digits) if len(digits) == 4 else None


def _bare_year_unsettled(f: dict) -> int | None:
    """Bare year whose calendar/length is not settled.

    Round 4: a bare year with a settled end matches as on main — a settled typed row, or a
    null-type 'point or unknown' row with a settled end (the VBL shape). Only rows with no
    settled end, or the explicit 'year_label' type whose length is unconfirmed (CASTROLIND),
    are leads for both calendars instead."""
    yy = bare_year_of(f)
    if yy is None:
        return None
    pt = str(f.get("period_type") or "").strip()
    pr = str(f.get("period_reason") or "").strip()
    pe = str(f.get("period_end") or "")[:10]
    if pt == "year":
        return None
    if pt == "year_label":
        return yy
    if pe and pr == "point or unknown":
        return None
    if pe and not pr and f.get("period_status") == "settled" and pt in (
        "quarter", "half", "nine_months", "year", "month", "point",
    ):
        return None
    return yy


def fact_matches_period(f: dict, target, year_end: int | None = None) -> bool:
    targets = _target_list(target)
    if not targets:
        return True
    if isinstance(target, (list, tuple)) or (isinstance(target, dict) and target.get("targets")):
        return any(fact_matches_period(f, t, year_end) for t in targets)
    target = targets[0]
    if f.get("period_status") == "unsettled":
        return False
    if _bare_year_unsettled(f) is not None:
        return False
    # Round 5: a bare printed year with a settled end answers only a year target of the
    # same end, or that exact date — never a shorter period ending the same day.
    if bare_year_of(f) is not None and target.get("kind") not in ("year", "date"):
        return False
    if f.get("period_reason") == NOT_OWN_LABEL:
        return False
    if period_conflict(f, year_end):
        return _printed_matches_target(f, target, year_end)
    if f.get("period_reason") in ("point or unknown", NOT_PROVEN):
        return bool(f.get("period_end") and f.get("period_end") == target.get("end"))
    if f.get("period_reason"):
        return False
    pe = str(f.get("period_end") or "")[:10]
    pt = str(f.get("period_type") or "").strip()
    if pe and target.get("end") and (pe == target["end"]):
        if pt == "point":
            return True
        if target["kind"] == "date":
            return pt in ("quarter", "half", "nine_months", "year", "month")
        if target["kind"] == "month":
            return pt in ("month", "point")
        return pt == target["kind"]
    if pe:
        return False
    raw = str(f.get("period") or "")
    if target["kind"] == "date":
        return False
    for m in _QUARTER.finditer(raw):
        code = (m.group(1) or m.group(2) + "Q").upper()
        lab = f"{code}{m.group(3).upper()}{int(m.group(4)) % 100:02d}"
        if lab == str(target.get("label") or "").upper() and pt == target["kind"]:
            return True
    try:
        sp = period_spec(raw, year_end)
        if sp["end"] == target.get("end") and (
            pt == target["kind"] or (target["kind"] == "month" and sp["kind"] == "month")
        ):
            return True
        return sp["label"] == target["label"] and pt == target["kind"]
    except ValueError:
        return False


def unproven_label_lead(f: dict, target, year_end: int | None = None) -> bool:
    """The held end date matches but the figure's own label does not prove the period.

    Never an answer (fact_matches_period stays False): only an unconfirmed lead."""
    if f.get("period_reason") != NOT_OWN_LABEL or f.get("period_status") == "unsettled":
        return False
    if period_conflict(f, year_end):
        return False
    pe = str(f.get("period_end") or "")[:10]
    if not pe:
        return False
    printed_kind, printed_end = _printed_period_info(f, year_end)
    if printed_end and printed_end != pe:
        return False
    bare = _bare_year_unsettled(f) is not None or bare_year_of(f) is not None
    for t in _target_list(target):
        if pe != t.get("end") or (bare and t.get("kind") not in ("year", "date")):
            continue
        if t.get("kind") in _LEAD_LENGTHS and printed_kind in _LEAD_LENGTHS and printed_kind != t["kind"]:
            continue  # a printed quarter/month/half/9M is not a lead for another length
        return True
    return False


def has_period(con: sqlite3.Connection, sha: str, target, year_end: int | None = None,
               hint_decks: set | None = None, weak_hint_decks: set | None = None) -> bool:
    rows = con.execute(
        "SELECT DISTINCT pa.period,pa.period_end,pa.period_type,f.period_reason,f.hint_period_end,f.period_status,f.hint_period_type "
        "FROM presentation_fact_all pa JOIN fact f ON f.id=pa.fact_id WHERE pa.deck_sha256=?",
        (sha,),
    ).fetchall()
    for r in rows:
        f = {"period": r[0], "period_end": r[1], "period_type": r[2], "period_reason": r[3], "period_status": r[5]}
        if fact_matches_period(f, target, year_end):
            return True
    if hint_decks is not None:
        # A deck ranks by the leads the answer would really show: same end and same length.
        rules = {matching_hints({
            "period": r[0], "period_end": r[1], "period_type": r[2], "period_reason": r[3],
            "hint_period_end": r[4], "period_status": r[5], "hint_period_type": r[6], "hint_period_rule": "deck",
        }, target, None, None, year_end).get("period_rule") for r in rows} - {None}
        strong = bool(rules - {"not_own_label"})
        if strong:
            hint_decks.add(sha)
        weak = "not_own_label" in rules
        if weak:
            (weak_hint_decks if weak_hint_decks is not None else hint_decks).add(sha)
    return False


def basis_match(f: dict, want: str | None) -> bool:
    if want is None or str(want).strip() == "":
        return True
    w = norm(want)
    bv = norm(f.get("basis_value") or "")
    if w in ("not confirmed", "unknown", "not stated"):
        return not bv or str(f.get("basis_source") or "").startswith("unsettled:")
    return bv == w


def _part_tokens(want) -> list[str]:
    if isinstance(want, (list, tuple)):
        return [t for x in want for t in norm(x).split() if t]
    return [t for t in norm(want or "").split() if t]


def part_match(f: dict, want, page_heading: str = "") -> bool:
    toks = _part_tokens(want)
    if not toks:
        return True
    if f.get("scope_status") == "unsettled":
        return False
    # A word in a chart heading cannot identify the part for an individual cell.
    hay = set(norm(" ".join(str(f.get(k) or "") for k in ("scope_name", "scope_value"))).split())
    return all(t in hay or (len(t) >= 4 and any(h.startswith(t) for h in hay)) for t in toks)


def matching_hints(f: dict, target, basis, part, year_end=None) -> dict:
    """Only fill missing requested fields. A hint never overrules a settled disagreement."""
    hints = {}
    if target and not fact_matches_period(f, target, year_end):
        bare = _bare_year_unsettled(f)
        if bare is not None and any(
            t.get("kind") == "year" and str(t.get("end") or "")[:4] == f"{bare:04d}"
            for t in _target_list(target)
        ):
            # Bare printed year: a lead for both CYyy and FYyy of that year, never an answer.
            hints["bare_year"] = bare
            hints["printed_period"] = str(f.get("period") or "").strip()
            hints["period_type"] = f.get("period_type")
            hints["period_rule"] = "bare_year"
        elif unproven_label_lead(f, target, year_end):
            hints["period_end"] = str(f.get("period_end"))[:10]
            hints["period_rule"] = "not_own_label"
            if _printed_period_info(f, year_end)[0] is None:
                hints["period_length_unknown"] = True
        else:
            end = f.get("hint_period_end")
            kind = f.get("hint_period_type")
            if f.get("period_end") or not end or not any(
                end == t.get("end") and (kind in (None, "point", t["kind"]) or t["kind"] == "date")
                for t in _target_list(target)
            ):
                return {}
            hints["period_end"] = end
            hints["period_type"] = f.get("hint_period_type")
            hints["period_rule"] = f.get("hint_period_rule")
    if basis and not basis_match(f, basis):
        value = f.get("hint_basis")
        if f.get("basis_value") or not value or norm(value) != norm(basis):
            return {}
        hints.update(basis=value, basis_rule=f.get("hint_basis_rule"))
    if part and not part_match(f, part):
        value, name = f.get("hint_scope_value"), f.get("hint_scope_name")
        rule = f.get("hint_scope_rule")
        if not (name or value) and f.get("entity"):
            # The raw entity is searchable as text even when its business role is unknown.
            name, rule = f["entity"], "reader_entity"
        if f.get("scope_value") or not part_match({"scope_value": value, "scope_name": name}, part):
            return {}
        hints.update(scope=value, part=name, scope_rule=rule)
    return hints


def lookup_evidence(con: sqlite3.Connection, question: str, sha: str, k: int, cut, facts: int = 12) -> dict:
    from reality_engine.scripts import deck_store_lookup as lookup

    linked = con.execute("SELECT 1 FROM replaced_by WHERE sha256=? LIMIT 1", (sha,)).fetchone()
    as_of = cut.isoformat(timespec="seconds") if isinstance(cut, dt.datetime) and linked else None
    return lookup.evidence(con, question, sha, k, facts, as_of=as_of)


# ------------------------------------------------------------------ revisions and same-deck conflicts
# Links, possible revisions, same-deck conflicts and revision value changes are worked out once at
# build (or by `deck_store.py refresh-links --db PATH [--write]`). Question time only reads those rows
# and applies the as-of cutoff; it never reads pages or facts to decide a link or a conflict.

_REV_SKIP_RE = re.compile(r"(?i)\b(?:as\s+amended|amended\s+from\s+time\s+to\s+time)\b")
_REV_WORD_RE = re.compile(
    r"(?i)\b(?:revised|corrected|amended|updated|rectified|re-?issued|re-?submitt?ed|"
    r"re-?submission|resubmission|corrigend(?:um|a)|revision)\b"
)
_REV_PRES_RE = re.compile(
    r"(?i)\b(?:(?:revised|corrected|amended|updated|rectified|re-?issued|re-?submitt?ed|re-?submission|resubmission)"
    r"\s+(?:[a-z0-9&.-]+\s+){0,3}?(?:presentations?|decks?|ppt|versions?)|"
    r"(?:revision\s+(?:in|to)|corrigend(?:um|a)\s+(?:to)?)\s+(?:the\s+|our\s+)?"
    r"(?:[a-z0-9&.-]+\s+){0,3}?(?:presentations?|decks?))\b"
    r"(?!\s+of\s+(?:our\s+|the\s+)?(?:capital|policy|guidance|business|strategy|plan))"
)
_MONTH_EVIDENCE = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_EVIDENCE_DATE_TOKEN = (
    rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[/-]\d{{1,2}}[/-]\d{{2,4}}|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?[\s,./-]+{_MONTH_EVIDENCE}[\s,./-]+\d{{2,4}}|"
    rf"{_MONTH_EVIDENCE}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{2,4}})"
)
_POINTER_RE = re.compile(
    rf"(?is)\b(?:in\s+continuation\s+(?:of|to)|in\s+continuation\s+with|in\s+supersession\s+of|"
    rf"supersed(?:e|es|ed|ing)?)\b.{{0,220}}?\bdated\s+({_EVIDENCE_DATE_TOKEN})"
)

METADATA_SCHEMA = """
CREATE TABLE IF NOT EXISTS possible_revision(
    sha256 TEXT NOT NULL, other_sha256 TEXT NOT NULL, other_known_at, why,
    PRIMARY KEY(sha256, other_sha256)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS deck_conflict(sha256 TEXT PRIMARY KEY, clusters TEXT) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS revision_change(
    older_sha256 TEXT NOT NULL, newer_sha256 TEXT NOT NULL, changes TEXT,
    PRIMARY KEY(older_sha256, newer_sha256)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS still_live(fact_id INTEGER PRIMARY KEY, until);
CREATE INDEX IF NOT EXISTS replaced_by_new ON replaced_by(new_sha256);
"""


def _until_str(cut) -> str:
    if cut is None:
        return "9999"
    if isinstance(cut, dt.datetime):
        return cut.isoformat(timespec="seconds")
    if isinstance(cut, dt.date):
        return cut.isoformat()
    s = str(cut).strip()
    return s if "T" in s else s + "T23:59:59"


def _deck_cache(cache: dict | None) -> dict:
    return cache if isinstance(cache, dict) else {}


def _dict_rows(cur) -> list[dict]:
    cols = [c[0] for c in (cur.description or [])]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


_UNKNOWN_PERIOD_LABELS = {
    "", "unknown", "unclear", "none", "null", "not stated", "not known", "na", "n a", "-", "--",
}


def reported_period_key(con: sqlite3.Connection, deck: dict, cache: dict | None = None) -> str | None:
    """The reported flow period of one presentation: latest settled period_end <= filing day.

    Falls back only to a title-stated quarter when no fact settles a flow period. Unknown is never
    a period; a filing-date guess is never used as the reported period.
    """
    cache = _deck_cache(cache)
    sha = str(deck.get("sha256") or "").lower()
    key = ("reported_period", sha)
    if sha and key in cache:
        return cache[key]
    out = None
    d = dict(deck)
    filed = str(d.get("known_at") or d.get("date") or "")[:10]
    try:
        filed_day = dt.date.fromisoformat(filed) if filed else None
    except ValueError:
        filed_day = None
    where = "deck_id=?"
    args: list = [d.get("id")]
    if d.get("fact_lo") is not None and d.get("fact_hi") is not None:
        where = "deck_id=? AND id BETWEEN ? AND ?"
        args = [d.get("id"), d.get("fact_lo"), d.get("fact_hi")]
    sql = (
        f"SELECT period_end,COUNT(*) FROM fact WHERE {where} AND not_a_fact IS NULL AND doubt IS NULL "
        "AND period_end IS NOT NULL AND period_reason IS NULL "
        "AND period_type IN ('quarter','half','nine_months','year')"
    )
    try:
        rows = con.execute(sql + " AND (period_status IS NULL OR period_status <> 'unsettled') GROUP BY period_end",
                           list(args)).fetchall()
    except sqlite3.Error:
        rows = con.execute(sql + " GROUP BY period_end", args).fetchall()
    best = None
    for pe, _count in rows:
        s = str(pe or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            continue
        try:
            day = dt.date.fromisoformat(s)
        except ValueError:
            continue
        if filed_day is not None and day > filed_day:
            continue
        if best is None or s > best:
            best = s
    if best:
        out = "end:" + best
    if out is None:
        q = str(d.get("quarter") or "").strip()
        qs = str(d.get("quarter_source") or "").strip().lower()
        qc = str(d.get("quarter_certain") or "").strip().lower()
        if q and qs in ("", "title") and qc != "no":
            try:
                ye = year_end_month(con, [d.get("isin")]) if d.get("isin") else None
            except Exception:
                ye = None
            try:
                sp = period_spec(report_period(con, d, cache), ye)
            except ValueError:
                sp = None
            if sp and sp.get("end"):
                out = "end:" + sp["end"]
            else:
                label = norm(q)
                if label and label not in _UNKNOWN_PERIOD_LABELS and re.search(r"\d", label):
                    out = "label:" + label
    if sha:
        cache[key] = out
    return out


def _parse_evidence_date(token: str) -> str | None:
    s = " ".join(str(token or "").replace("\u00a0", " ").split()).strip(" .,;")
    if not s:
        return None
    try:
        return dt.date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        pass
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", s)
    if m:
        d, mo, y = (int(x) for x in m.groups())
        if y < 100:
            y += 2000 if y < 70 else 1900
        try:
            return dt.date(y, mo, d).isoformat()
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?[\s,./-]+([A-Za-z]+)[\s,./-]+(\d{2,4})", s)
    if not m:
        m2 = re.fullmatch(r"([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{2,4})", s)
        if m2:
            mo_s, d_s, y_s = m2.groups()
        else:
            return None
    else:
        d_s, mo_s, y_s = m.groups()
    mo = _month_num(mo_s)
    if not mo:
        return None
    d, y = int(d_s), int(y_s)
    if y < 100:
        y += 2000 if y < 70 else 1900
    try:
        return dt.date(y, int(mo), d).isoformat()
    except ValueError:
        return None


def _deck_pages(con: sqlite3.Connection, deck: dict, cache: dict | None = None) -> list[dict]:
    cache = _deck_cache(cache)
    sha = str(deck.get("sha256") or deck.get("sha") or "").lower()
    key = ("deck_pages", sha)
    if key in cache:
        return cache[key]
    pages = []
    did = deck.get("id")
    try:
        if did is None and sha:
            row = con.execute("SELECT id FROM deck WHERE sha256=?", (sha,)).fetchone()
            did = row[0] if row else None
        if did is not None:
            for r in _dict_rows(con.execute(
                "SELECT page,heading,slide_heading,text FROM page WHERE deck_id=? ORDER BY page", (did,)
            )):
                try:
                    txt = decode(r.get("text"))
                except Exception:
                    txt = ""
                pages.append({
                    "page": int(r.get("page") or 0),
                    "heading": " ".join(str(r.get("heading") or "").split()),
                    "slide_heading": " ".join(str(r.get("slide_heading") or "").split()),
                    "title": " ".join(str(r.get("slide_heading") or r.get("heading") or "").split()),
                    "text": " ".join(str(txt or "").split()),
                })
    except sqlite3.Error:
        pages = []
    cache[key] = pages
    return pages


def _alike_tokens(s: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", str(s or "").lower())
    return ["#" if any(ch.isdigit() for ch in t) else t for t in toks]


def _alike_fraction(items_a: list, items_b: list, getter, min_score: float = 0.8) -> float:
    if not items_a or not items_b:
        return 0.0
    total = max(len(items_a), len(items_b))
    pairs = []
    a_vals = [_alike_tokens(getter(x)) for x in items_a]
    b_vals = [_alike_tokens(getter(x)) for x in items_b]
    for i, a in enumerate(a_vals):
        if not a:
            continue
        a_set = set(a)
        for j, b in enumerate(b_vals):
            if not b:
                continue
            if a == b:
                score = 1.0
            else:
                b_set = set(b)
                overlap = len(a_set & b_set) / max(1, len(a_set | b_set))
                if overlap < 0.35:
                    continue
                if abs(len(a) - len(b)) > max(12, int(0.8 * max(len(a), len(b)))):
                    continue
                try:
                    score = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
                except Exception:
                    score = overlap
            if score >= min_score:
                pairs.append((score, i, j))
    pairs.sort(reverse=True)
    used_a, used_b, matched = set(), set(), 0
    for _score, i, j in pairs:
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        matched += 1
    return matched / total


_UNKNOWN_KINDS = {"", "unclear", "unknown", "none", "not stated"}


def _same_deck_kind(a: dict, b: dict) -> bool:
    ka = str(a.get("kind") or "").strip().lower()
    kb = str(b.get("kind") or "").strip().lower()
    ka = "" if ka in _UNKNOWN_KINDS else ka
    kb = "" if kb in _UNKNOWN_KINDS else kb
    return not (ka and kb) or ka == kb


def _cover_text(deck: dict, pages: list[dict]) -> str:
    parts = [str(deck.get("title") or "")]
    if pages:
        p1 = next((p for p in pages if int(p.get("page") or 0) == 1), pages[0])
        parts += [p1.get("heading") or "", p1.get("slide_heading") or "", p1.get("text") or ""]
    return _REV_SKIP_RE.sub(" ", " ".join(str(x or "") for x in parts))


def _dated_pointer_ok(text: str, old_day: str) -> bool:
    if not old_day:
        return False
    for m in _POINTER_RE.finditer(text):
        if _parse_evidence_date(m.group(1)) == old_day:
            return True
    return False


_DISCLAIMER_HEADINGS = {
    "disclaimer", "safe harbor", "safe harbour", "legal disclaimer", "cautionary statement",
    "forward looking statements", "forward-looking statements",
}
_DISCLAIMER_RE = re.compile(
    r"(?i)(?:forward[\s-]*looking\s+statements?|safe\s+harbou?r|legal\s+disclaimer|"
    r"cautionary\s+statement|prepared\s+solely\s+for\s+information|not\s+constitute\s+any\s+offer|"
    r"no\s+representation\s+or\s+warranty|this\s+presentation\s+and\s+the\s+accompanying\s+slides)"
)
_FIG_NUM_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(%?)")
_MONTH_WORDS = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_MONTH_TOKENS = frozenset(
    "jan january feb february mar march apr april may jun june jul july aug august "
    "sep sept september oct october nov november dec december".split()
)
_FIG_STOP = frozenset(
    "a an the and or of to in on for at by from with as is are was were be been this that these those "
    "its it their our we you your has have had not no per q h fy cy rs inr crore cr lakh mn bn "
    "million billion year years quarter quarters qtr qtrs half month months nine ended end ending "
    "page pages pg slide slides note notes footnote footnotes dated date fiscal calendar ytd "
    "annual".split()
) | _MONTH_TOKENS
_FIG_DATE_RES = (
    re.compile(r"(?i)\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b"),
    re.compile(r"(?i)\b\d{1,2}[-/]\d{1,2}[-/]\d{2,4}\b"),
    re.compile(rf"(?i)\b\d{{1,2}}(?:st|nd|rd|th)?[\s.,/-]+{_MONTH_WORDS}\.?(?:[\s.,/-]+\d{{2,4}})?\b"),
    re.compile(rf"(?i)\b{_MONTH_WORDS}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{2,4}}\b"),
    re.compile(rf"(?i)\b{_MONTH_WORDS}\.?(?:[\s,'\u2019/-]+\d{{2,4}})\b"),
)
_FIG_PERIOD_RES = (
    re.compile(r"(?i)\b(?:Q\s*[1-4]|H\s*[12])\s*(?:FY|CY)?\s*['-]?\s*\d{2,4}\b"),
    re.compile(r"(?i)\b(?:9\s*M|9\s*months?|[36]\s*M|[36]\s*months?)\s*(?:FY|CY)?\s*['-]?\s*\d{2,4}\b"),
    re.compile(r"(?i)\b(?:FY|CY)\s*['-]?\s*\d{2,4}\b"),
    re.compile(r"(?i)\b(?:Q\s*[1-4]|H\s*[12]|9\s*M|[1-4]\s*Q)\b"),
    re.compile(r"(?i)\b(?:9|3|6|12)\s*(?:M|months?)\b"),
    re.compile(r"(?i)\b(?:FY|CY)\s*['-]?\s*\d{2}\s*[-/]\s*\d{2}\b"),
)
_FIG_PAGE_RE = re.compile(
    r"(?i)\b(?:page|pages|pg|p\.|slide|slides)\s*(?:no\.?\s*)?\d+(?:\s*(?:of|/)\s*\d+)?\b"
)
_FIG_NOTE_RE = re.compile(
    r"(?i)\b(?:note|notes|footnote|footnotes)\s*(?:no\.?|#|:|-)?\s*\d+(?:\s*(?:,|&|and|-|to)\s*\d+)*"
)
_FIG_SUFFIX_RE = re.compile(r"(?i)(?:m|mo|mos|months?|q|qtr|quarters?|h|half|yrs?|years?|fy|cy|ytd)(?![a-z])")


def _ignored_number_spans(s: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for rx in (*_FIG_DATE_RES, *_FIG_PERIOD_RES, _FIG_PAGE_RE, _FIG_NOTE_RE):
        for m in rx.finditer(s):
            base = m.start()
            for nm in re.finditer(r"\d+", m.group(0)):
                spans.append((base + nm.start(), base + nm.end()))
    return spans


_PERIOD_CODE_RE = re.compile(
    r"(?i)\b(?:"
    r"Q\s*[1-4]\s*(?:&\s*)?(?:(?:FY|CY)\s*)?['-]?\s*(?:\d{2}|\d{4})"
    r"|H\s*[12]\s*(?:&\s*)?(?:(?:FY|CY)\s*)?['-]?\s*(?:\d{2}|\d{4})"
    r"|(?:9\s*M|9\s*months?)\s*(?:FY|CY)?\s*['-]?\s*(?:\d{2}|\d{4})"
    r"|(?:FY|CY)\s*['-]?\s*\d{2}\s*[-/]\s*\d{2}"
    r"|(?:FY|CY)\s*['-]?\s*(?:\d{2}|\d{4})"
    r")\b"
)
_ENDED_DATE_RE = re.compile(rf"(?i)\bended\s+({_EVIDENCE_DATE_TOKEN})")


def _period_proofs(con: sqlite3.Connection, deck: dict, cache: dict | None = None,
                   title_only: bool = False) -> frozenset[tuple[str, str]]:
    """(end ISO date, length kind) proven only from title or first page text/headings."""
    cache = _deck_cache(cache)
    sha = str(deck.get("sha256") or deck.get("sha") or "").lower()
    key = ("period_proof", title_only, sha or id(deck))
    if sha and key in cache:
        return cache[key]
    pages = [] if title_only else _deck_pages(con, deck, cache)
    parts = [str(deck.get("title") or "")]
    if pages:
        p1 = next((p for p in pages if int(p.get("page") or 0) == 1), pages[0])
        parts += [p1.get("heading") or "", p1.get("slide_heading") or "", p1.get("text") or ""]
    text = " ".join(str(x or "") for x in parts)
    try:
        ye = year_end_month(con, [deck.get("isin")]) if deck.get("isin") else None
    except Exception:
        ye = None
    out: set[tuple[str, str]] = set()
    for m in _PERIOD_CODE_RE.finditer(text):
        try:
            specs = period_specs(m.group(0), ye)
        except ValueError:
            continue
        for sp in specs:
            kind = sp.get("kind")
            end = str(sp.get("end") or "")
            if kind in ("quarter", "half", "nine_months", "year") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end):
                out.add((end, kind))
    for m in _ENDED_DATE_RE.finditer(text):
        day = _parse_evidence_date(m.group(1))
        if not day:
            continue
        prefix = text[max(0, m.start() - 48):m.start()]
        p = re.sub(r"(?i)half[\s-]*(?:year|yearly)", " half ", prefix)
        kinds: set[str] = set()
        if re.search(r"(?i)\b(?:quarter|quarterly|qtr)\b", p):
            kinds.add("quarter")
        if re.search(r"(?i)\bhalf\b", p):
            kinds.add("half")
        if re.search(r"(?i)\b(?:nine[\s-]*months?|9[\s-]*months?|9m)\b", p):
            kinds.add("nine_months")
        if re.search(r"(?i)\b(?:year|yearly|annual)\b", p):
            kinds.add("year")
        for kind in kinds:
            out.add((day, kind))
    result = frozenset(out)
    if sha:
        cache[key] = result
    return result


_SUBJECT_NEUTRAL = frozenset(
    "a an the and or of to in on for at by with from as is are was were be been being "
    "this that these those it its their our we you your they them has have had do does did "
    "not no per via than then so such "
    "investor investors earnings earning results result presentation presentations deck decks slide slides ppt ppts "
    "financial unaudited audited limited ltd plc pvt private inc co corp corporation llp llc company "
    "continuation letter please find enclosed herewith".split()
)
_SUBJECT_PERIOD = frozenset(
    "q q1 q2 q3 q4 h h1 h2 fy cy 9m 6m 3m 12m 1q 2q 3q 4q 1h 2h "
    "month months quarter quarters quarterly qtr qtrs half halves year years nine ended end ending "
    "fiscal calendar ytd dated date".split()
)


_NOT_A_WORD = r"(?!(?!fy|cy)[a-z])"  # "9MFY26" names nine months, "9 MW" does not
_LENGTH_WORDS = tuple((name, re.compile(rx, re.I)) for name, rx in (
    *((f"{letter}{n}", rf"(?<![a-z0-9])(?:{letter}\s*-?\s*(?:{n}(?!\d(?!\d))|{roman}{_NOT_A_WORD})|(?:{n}|{roman})\s*-?\s*{letter}{_NOT_A_WORD}"
                       rf"|(?:{word}|{n}(?:st|nd|rd|th))[\s-]*{full}|{full}[\s-]*(?:{n}(?!\d)|{roman}{_NOT_A_WORD}))")
      for letter, full, count in (("q", "quarter", 4), ("h", "half", 2))
      for n, word, roman in ((1, "first", "i"), (2, "second", "ii"), (3, "third", "iii"), (4, "fourth", "iv")) if n <= count),
    ("9m", rf"(?<![a-z0-9])(?:9\s*-?\s*m{_NOT_A_WORD}|(?:9|nine)[\s-]*months?)"),
    ("6m", rf"(?<![a-z0-9])(?:6\s*-?\s*m{_NOT_A_WORD}|(?:6|six)[\s-]*months?|half[\s-]*year)"),
    ("quarter", r"\b(?:quarter|qtr)"),
    ("to date", r"\b(?:ytd|year[\s-]to[\s-]date)"),
    ("year", r"(?<!half )(?<!half-)(?<!half)\b(?:year|annual|(?:12|twelve)[\s-]*m(?:onths?)?\b)|(?:fy|cy)\s*['\u2019-]?\s*\d"),
))


def _length_words(con: sqlite3.Connection, deck: dict, cache: dict) -> tuple[frozenset[str], ...]:
    """Every period length named in the title, the first page's headings and the first page's text.

    Read word by word, so that "Q2 & H1 FY26" names Q2, H1 and a year even where no code can be resolved."""
    pages = _deck_pages(con, deck, cache)
    p1 = next((p for p in pages if int(p.get("page") or 0) == 1), pages[0]) if pages else {}
    zones = (deck.get("title"), f"{p1.get('heading') or ''} | {p1.get('slide_heading') or ''}", p1.get("text"))
    return tuple(frozenset(name for name, rx in _LENGTH_WORDS if rx.search(str(z or ""))) for z in zones)


_SPAN_TYPES = ("quarter", "half", "nine_months", "year")


def _signed_digits(amount) -> str:
    """The printed number with its sign: "(22)", "-22" and "−22" are one figure, 22 is another."""
    text = str(amount or "").strip()
    digits = re.sub(r"[^0-9.]", "", text).strip(".")
    below = re.match(r"[^0-9(]*[-\u2010-\u2015\u2212]", text) or re.fullmatch(r"[^0-9(]*\([^)]*\d[^)]*\)\W*", text)
    return "-" + digits if digits and below else digits


_REGION_WORDS = frozenset(
    "india domestic export exports overseas international global worldwide usa us america americas europe eu uk asia apac emea africa "
    "china japan russia cis latam gulf uae mena middle east north south west central northern southern eastern western "
    "rural urban semi metro".split())
_NOT_A_PART = frozenset("company the group total overall whole entity standalone consolidated and of in for limited ltd".split())


def _names_beside(deck: dict, metric, entity, series) -> tuple[frozenset[str], frozenset[str]]:
    """(region words, other name words) printed for a row besides its measure name and the company's own name.

    The reader spells the company in many ways, so a name nearly equal to it is the company."""
    own = re.sub(r"\W+", "", _LEGAL_TAIL_RE.sub("", str(deck.get("company_name") or "").lower()))
    words: set[str] = set()
    for raw in (entity, series):
        text = _LEGAL_TAIL_RE.sub("", " ".join(re.findall(r"[a-z0-9]+", str(raw or "").lower())))
        if own and difflib.SequenceMatcher(None, text.replace(" ", ""), own).ratio() >= 0.8:
            continue
        words |= set(_without_company(text, deck).split())
    regions = frozenset((words | set(re.findall(r"[a-z]+", str(metric or "").lower()))) & _REGION_WORDS)
    return regions, frozenset(words - _REGION_WORDS - _NOT_A_PART - set(norm(metric).split()))


def _may_be_one_figure(old: tuple, new: tuple) -> bool:
    """Same regions, and no two different names: a name on one side only is how the reader wrote it, not proof."""
    return old[0] == new[0] and (not old[1] or not new[1] or bool(old[1] & new[1]))


def _span_figures(con: sqlite3.Connection, deck: dict, cache: dict) -> dict[int, tuple[tuple, str, tuple | None, tuple]]:
    """{fact id: (what is measured, signed amount, span, names beside it)} of one deck's stored figures.

    What is measured is the measure (its approved id when the name has one: "GNPA" is "Gross NPA"), whether it is a
    percentage, basis and settled part; the names are those of `_names_beside`. The span is (period end, length): the settled period of the
    row, else the period printed beside the figure; a printed period that cannot be read stays ("as printed", words)."""
    key = ("span_figures", str(deck.get("sha256") or deck.get("sha") or "").lower())
    if key in cache:
        return cache[key]
    try:
        ye = year_end_month(con, [deck.get("isin")]) if deck.get("isin") else None
    except Exception:
        ye = None
    out: dict[int, tuple[tuple, str, tuple | None, tuple]] = {}
    ids = dict(con.execute("SELECT metric, measure_id FROM measure_name WHERE measure_id IS NOT NULL AND how IN ('id','alias','judged')"))
    for fid, metric, amount, end, kind, printed, basis, scope, name, entity, series, unit in con.execute(
            "SELECT f.id, f.metric, f.amount, COALESCE(f.period_end, f.hint_period_end), COALESCE(f.period_type, f.hint_period_type), "
            "f.period, f.basis_value, COALESCE(f.scope_value, f.hint_scope_value), COALESCE(f.scope_name, f.hint_scope_name), f.entity, f.series, f.unit "
            "FROM fact f JOIN deck d ON d.id=f.deck_id WHERE lower(d.sha256)=? AND f.not_a_fact IS NULL", (key[1],)).fetchall():
        span = None
        label = " ".join(re.findall(r"[a-z0-9]+", str(printed or "").lower()))
        if end and kind:
            span = (str(end), str(kind))
        elif label:
            try:
                read = {(str(sp.get("end")), sp.get("kind")) for sp in period_specs(str(printed), ye)}
            except ValueError:
                read = set()
            span = read.pop() if len(read) == 1 else ("as printed", label)
        part = "" if scope in (None, "company") else norm(name) or str(scope)
        percent = "%" in f"{unit or ''}{amount or ''}"
        out[fid] = ((ids.get(metric) or compact(metric), percent, str(basis or ""), part), _signed_digits(amount), span, _names_beside(deck, metric, entity, series))
    cache[key] = out
    return out


def _figures_keep_their_spans(con: sqlite3.Connection, older: dict, newer: dict, cache: dict) -> bool:
    """Every length (quarter, half, nine months, year) the older figures give for the period the deck reports, the
    latest one ended by the filing day, is there in the newer deck. Read from the figures, not from title spellings."""
    old, new = ({x[2] for x in _span_figures(con, d, cache).values() if x[2] and x[2][1] in _SPAN_TYPES} for d in (older, newer))
    filed = str(older.get("known_at") or older.get("date") or "")[:10]
    latest = max({end for end, _kind in old if end <= filed} or {end for end, _kind in old}, default=None)
    return {span for span in old if span[0] == latest} <= new


def _figures_not_replaced(con: sqlite3.Connection, older: dict, newer: dict, cache: dict) -> set[int]:
    """Facts of a replaced deck that the newer one does not print again: they stay live, whatever the titles say.

    A figure is replaced only by one for the same measure, basis, part and span; where no span was printed, only by the
    same number. If the older deck prints more numbers for one such place than the newer, the unmatched ones stay."""
    old, new = (_span_figures(con, d, cache) for d in (older, newer))
    places: dict[tuple, list[tuple[str, tuple]]] = {}
    old_places: dict[tuple, list[tuple[str, tuple]]] = {}
    for into, rows in ((places, new), (old_places, old)):
        for what, digits, span, names in rows.values():
            into.setdefault((what, span), []).append((digits, names))
    stay = set()
    for fid, (what, digits, span, names) in old.items():
        there = {d for d, n in places.get((what, span), ()) if _may_be_one_figure(names, n)}
        here = {d for d, n in old_places[(what, span)] if _may_be_one_figure(names, n)}
        if digits not in there and (span is None or len(here) > len(there)):
            stay.add(fid)
    return stay


def _same_period_proven(con: sqlite3.Connection, older: dict, newer: dict, cache: dict) -> bool:
    """The periods the decks are about are the same: a shared comparative period proves nothing.

    The period lengths named must be the same place by place (title, headings, text of the first page) and in all.
    Titles that both name periods must name the same ones; otherwise title + first page must name the same set."""
    old_words, new_words = (_length_words(con, d, cache) for d in (older, newer))
    if any(a and b and a != b for a, b in zip(old_words, new_words)):
        return False
    if frozenset().union(*old_words) != frozenset().union(*new_words):
        return False
    old_title, new_title = (_period_proofs(con, d, cache, title_only=True) for d in (older, newer))
    if old_title and new_title:
        return old_title == new_title
    old_all, new_all = (_period_proofs(con, d, cache) for d in (older, newer))
    return bool(old_all) and old_all == new_all


_LEGAL_TAIL_RE = re.compile(r"(?:\s+(?:limited|ltd|private|pvt|plc|inc|corp|corporation|company|co))+$")


def _without_company(text: str, deck: dict) -> str:
    """Lower-case words of `text` without the whole company name or symbol; a single word of the name stays."""
    flat = " ".join(re.findall(r"[a-z0-9]+", text.lower()))
    names = set()
    for raw in (deck.get("company_name"), deck.get("symbol")):
        name = " ".join(re.findall(r"[a-z0-9]+", str(raw or "").lower()))
        names |= {name, _LEGAL_TAIL_RE.sub("", name)}
    for name in sorted(names - {""}, key=len, reverse=True):
        flat = re.sub(rf"\b{re.escape(name)}\b", " ", flat)
    return flat


def _subject_tokens(deck: dict, pages: list[dict], cache: dict | None = None) -> frozenset[str]:
    """Subject words left in title + first-page headings after revision/name/date/period/neutral words."""
    cache = _deck_cache(cache)
    sha = str(deck.get("sha256") or deck.get("sha") or "").lower()
    key = ("subject_tokens", sha or id(deck))
    if sha and key in cache:
        return cache[key]
    parts = [str(deck.get("title") or "")]
    if pages:
        p1 = next((p for p in pages if int(p.get("page") or 0) == 1), pages[0])
        parts += [p1.get("heading") or "", p1.get("slide_heading") or ""]
    out = set()
    text = " \n ".join(str(x or "") for x in parts)
    for rx in (*_FIG_DATE_RES, *_FIG_PERIOD_RES):
        text = rx.sub(" ", text)
    text = " | ".join(_without_company(part, deck) for part in _REV_WORD_RE.sub(" ", text).split("\n"))
    for tok in re.findall(r"[a-z0-9]+", text):
        if tok in _SUBJECT_NEUTRAL or tok in _SUBJECT_PERIOD or tok in _MONTH_TOKENS:
            continue
        if len(tok) == 4 and tok.isdigit() and 1900 <= int(tok) <= 2100:
            continue
        out.add(tok)
    result = frozenset(out)
    if sha:
        cache[key] = result
    return result


def _is_disclaimer(norm_text: str) -> bool:
    return norm_text in _DISCLAIMER_HEADINGS or bool(_DISCLAIMER_RE.search(norm_text))


def _body_lines(con: sqlite3.Connection, deck: dict, cache: dict | None = None) -> list[list[str]]:
    """Per-page slide body lines: no headings, footers, disclaimers or lines repeated on several slides."""
    cache = _deck_cache(cache)
    sha = str(deck.get("sha256") or deck.get("sha") or "").lower()
    key = ("deck_body_lines", sha or id(deck))
    if key in cache:
        return cache[key]
    pages = _deck_pages(con, deck, cache)
    counts: dict[str, int] = {}
    for p in pages:
        seen = {norm(x) for x in str(p.get("text") or "").splitlines() if norm(x)}
        for n in seen:
            counts[n] = counts.get(n, 0) + 1
    out: list[list[str]] = []
    for p in pages:
        heads = {norm(p.get("heading")), norm(p.get("slide_heading")), norm(p.get("title"))}
        heads.discard("")
        if any(_is_disclaimer(h) for h in heads):
            out.append([])
            continue
        lines = []
        for raw in str(p.get("text") or "").splitlines():
            s = " ".join(str(raw).split())
            n = norm(s)
            if not n or n in heads:
                continue
            if counts.get(n, 0) >= 2:
                continue
            if _is_disclaimer(n):
                continue
            if not re.search(r"[a-z]", n):
                continue
            lines.append(s)
        out.append(lines)
    cache[key] = out
    return out


def _deck_figures(con: sqlite3.Connection, deck: dict, cache: dict | None = None) -> set[tuple[str, frozenset[str]]]:
    """Printed real figures as (number, label words) from slide body lines; dates, years,
    period labels, page numbers and note numbers are not figures."""
    cache = _deck_cache(cache)
    sha = str(deck.get("sha256") or deck.get("sha") or "").lower()
    key = ("deck_figures", sha or id(deck))
    if key in cache:
        return cache[key]
    figs: set[tuple[str, frozenset[str]]] = set()
    for lines in _body_lines(con, deck, cache):
        for s in lines:
            low = s.lower()
            ignored = _ignored_number_spans(s)
            for m in _FIG_NUM_RE.finditer(s):
                if any(a < m.end() and m.start() < b for a, b in ignored):
                    continue
                raw = m.group(1)
                dec, pct = m.group(2), m.group(3)
                if dec is None and not pct and "," not in raw and len(raw) == 4 and 1900 <= int(raw) <= 2100:
                    continue
                after = s[m.end():]
                sm = _FIG_SUFFIX_RE.match(after)
                if sm and int(raw.replace(",", "")) in (3, 6, 9, 12) and sm.group(0).lower() in (
                    "m", "mo", "mos", "month", "months",
                ):
                    continue
                whole = raw.replace(",", "")
                num = whole + ("." + dec if dec is not None else "") + ("%" if pct else "")
                lab = frozenset(w for w in re.findall(r"[a-z]+", low)
                                if w not in _FIG_STOP and len(w) > 1)
                if lab:
                    figs.add((num, lab))
    cache[key] = figs
    return figs


def _figure_overlap_stats(older_figs: set, newer_figs: set, min_label: float = 0.5) -> tuple[int, float]:
    if not older_figs:
        return 0, 0.0
    by_num: dict[str, list[frozenset[str]]] = {}
    for num, lab in newer_figs:
        by_num.setdefault(num, []).append(lab)
    found = 0
    for num, lab in older_figs:
        for other in by_num.get(num, ()):
            union = len(lab | other)
            if union and len(lab & other) / union >= min_label:
                found += 1
                break
    return found, found / len(older_figs)


def _figure_overlap(older_figs: set, newer_figs: set, min_label: float = 0.5) -> float:
    return _figure_overlap_stats(older_figs, newer_figs, min_label)[1]


def _revision_evidence(con: sqlite3.Connection, older: dict, newer: dict,
                       cache: dict | None = None) -> tuple[str, str] | None:
    """Build-time evidence: ('link'|'possible', why) for a later filing of the same company, or None.
    A link is only when ALL of these are positively proven: same period end AND length from title or
    first page; identical subject words left in title + first-page headings after revision/company/
    date/period/neutral words; >=50% of the older deck's real printed figures returned with >=8 real
    figures compared (dates, years, period labels, page and note numbers excluded); and either a
    revision word in the later filing's title/first page/exchange notice, or almost all real figures
    (>=90%, or at most 3 missing) equal. Same ISIN and later timestamp are required. Anything else
    that looks like a possible revision is only 'possible'; both decks stay live."""
    cache = _deck_cache(cache)
    if not older.get("isin") or str(older.get("isin")).upper() != str(newer.get("isin") or "").upper():
        return None
    old_stamp = str(older.get("known_at") or older.get("date") or "")
    new_stamp = str(newer.get("known_at") or newer.get("date") or "")
    old_day, new_day = old_stamp[:10], new_stamp[:10]
    if not old_day or not new_day or new_stamp <= old_stamp:
        return None
    older_pages = _deck_pages(con, older, cache)
    newer_pages = _deck_pages(con, newer, cache)
    cover = _cover_text(newer, newer_pages)
    words = bool(_REV_PRES_RE.search(cover)) or (
        _dated_pointer_ok(cover, old_day) and bool(_REV_WORD_RE.search(cover))
    )
    has_o = any((p.get("text") or "").strip() for p in older_pages)
    has_n = any((p.get("text") or "").strip() for p in newer_pages)
    if not older_pages or not newer_pages or not has_o or not has_n:
        if words:
            return ("possible", "words:pages_are_images")
    body_o = [" ".join(lines) for lines in _body_lines(con, older, cache)]
    body_n = [" ".join(lines) for lines in _body_lines(con, newer, cache)]
    body_frac = _alike_fraction(body_o, body_n, lambda x: x, min_score=0.6)
    old_figs = _deck_figures(con, older, cache)
    new_figs = _deck_figures(con, newer, cache)
    old_n = len(old_figs)
    found, fig_frac = _figure_overlap_stats(old_figs, new_figs)
    fig_high = old_n >= 8 and (fig_frac >= 0.9 or (old_n - found) <= 3)
    period_ok = _same_period_proven(con, older, newer, cache) and _figures_keep_their_spans(con, older, newer, cache)
    subject_ok = _subject_tokens(older, older_pages, cache) == _subject_tokens(newer, newer_pages, cache)
    same_kind = _same_deck_kind(older, newer)
    figs_ok = old_n >= 8 and fig_frac >= 0.5
    revision_ok = words or fig_high
    if period_ok and subject_ok and same_kind and figs_ok and revision_ok:
        return ("link", "words+content" if words else "figures")
    candidate = bool(
        words or fig_high or (body_frac >= 0.8 and fig_frac >= 0.8)
        or (period_ok and subject_ok and figs_ok)
    )
    if not candidate:
        return None
    if not period_ok:
        return ("possible", "period")
    if not subject_ok:
        return ("possible", "subject")
    if not same_kind:
        return ("possible", "kind")
    if not figs_ok:
        return ("possible", "figures" if not words else "words")
    return ("possible", "revision_unknown")


def _deck_row(con: sqlite3.Connection, sha: str, cache: dict | None = None) -> dict | None:
    cache = _deck_cache(cache)
    sha = str(sha or "").lower()
    key = ("deck_row", sha)
    if key in cache:
        return cache[key]
    got = _dict_rows(con.execute("SELECT * FROM deck WHERE sha256=?", (sha,)))
    d = got[0] if got else None
    if d:
        d["sha256"] = str(d["sha256"]).lower()
        d["date"] = str(d.get("known_at") or "")[:10]
    cache[key] = d
    return d


def _links(con: sqlite3.Connection, cache: dict | None = None) -> tuple[dict, dict]:
    """Stored revision link maps {old: (new, from_known_at)} and {new: [(old, from_known_at)]}."""
    cache = _deck_cache(cache)
    key = "_revision_links"
    if key in cache:
        return cache[key]
    nxt: dict[str, tuple[str, str]] = {}
    prev: dict[str, list[tuple[str, str]]] = {}
    try:
        rows = con.execute("SELECT sha256,new_sha256,from_known_at FROM replaced_by").fetchall()
    except sqlite3.Error:
        rows = []
    for old, new, from_at in rows:
        old, new = str(old or "").lower(), str(new or "").lower()
        if not old or not new:
            continue
        when = str(from_at or "")
        nxt[old] = (new, when)
        prev.setdefault(new, []).append((old, when))
    cache[key] = (nxt, prev)
    return nxt, prev


def _link_active(from_at: str, until: str) -> bool:
    return not from_at or until == "9999" or from_at <= until


def revision_next(con: sqlite3.Connection, sha: str, cut=None, cache: dict | None = None) -> str | None:
    cache = _deck_cache(cache)
    sha = str(sha or "").lower()
    until = _until_str(cut)
    key = ("rev_next", sha, until)
    if key in cache:
        return cache[key]
    nxt, _prev = _links(con, cache)
    link = nxt.get(sha)
    out = link[0] if link and _link_active(link[1], until) else None
    cache[key] = out
    return out


def revision_chain(con: sqlite3.Connection, sha: str, cut=None, cache: dict | None = None) -> list[str]:
    """Full revision chain (oldest to newest) from stored links only, bounded by the cutoff."""
    cache = _deck_cache(cache)
    sha = str(sha or "").lower()
    until = _until_str(cut)
    key = ("rev_chain", sha, until)
    if key in cache:
        return cache[key]
    nxt, prev = _links(con, cache)
    nodes = {sha}
    when: dict[str, str] = {}
    stack = [sha]
    while stack:
        cur = stack.pop()
        link = nxt.get(cur)
        if link and link[0] not in nodes and _link_active(link[1], until):
            nodes.add(link[0])
            when[link[0]] = link[1]
            stack.append(link[0])
        for p, from_at in prev.get(cur, ()):
            if p not in nodes and _link_active(from_at, until):
                nodes.add(p)
                when[cur] = from_at
                stack.append(p)
    dates: dict[str, str] = {}
    if nodes:
        marks = ",".join("?" * len(nodes))
        try:
            for s, known in con.execute(
                f"SELECT sha256,known_at FROM deck WHERE sha256 IN ({marks})", tuple(sorted(nodes))
            ).fetchall():
                dates[str(s).lower()] = str(known or "")
        except sqlite3.Error:
            pass
    order = sorted(nodes, key=lambda n: (dates.get(n) or when.get(n) or "", n))
    cache[key] = order
    return order


def possible_revision(con: sqlite3.Connection, sha: str, cut=None, cache: dict | None = None) -> str | None:
    """One short line for a stored possible revision visible by the cutoff, or None."""
    cache = _deck_cache(cache)
    sha = str(sha or "").lower()
    until = _until_str(cut)
    key = ("possible_rev", sha, until)
    if key in cache:
        return cache[key]
    dates = []
    try:
        rows = con.execute(
            "SELECT other_known_at FROM possible_revision WHERE sha256=?", (sha,)
        ).fetchall()
    except sqlite3.Error:
        rows = []
    for (other_at,) in rows:
        s = str(other_at or "")
        if s and _link_active(s, until):
            dates.append(s[:10])
    out = f"another version may have been filed on {min(dates)}" if dates else None
    cache[key] = out
    return out


def revision_context(con: sqlite3.Connection, sha: str, cut=None, cache: dict | None = None) -> dict:
    """Stored revision chain, short pointer and stored value changes for one presentation by cutoff."""
    cache = _deck_cache(cache)
    sha = str(sha or "").lower()
    until = _until_str(cut)
    key = ("rev_context", sha, until)
    if key in cache:
        return cache[key]
    chain = revision_chain(con, sha, cut, cache)
    rows = []
    if len(chain) >= 2:
        marks = ",".join("?" * len(chain))
        got = {}
        try:
            for r in _dict_rows(con.execute(
                f"SELECT id,sha256,isin,known_at,title FROM deck WHERE sha256 IN ({marks})", tuple(chain)
            )):
                r["sha256"] = str(r["sha256"]).lower()
                got[r["sha256"]] = r
        except sqlite3.Error:
            got = {}
        rows = [got[s] for s in chain if s in got]
    group = [
        {
            "sha256": str(d["sha256"]).lower(),
            "date": str(d.get("known_at") or "")[:10],
            "title": str(d.get("title") or "")[:160],
            "current": str(d["sha256"]).lower() == sha,
        }
        for d in reversed(rows)
    ]
    idx = chain.index(sha) if sha in chain else -1
    prev_sha = chain[idx - 1] if idx > 0 else None
    next_sha = chain[idx + 1] if 0 <= idx < len(chain) - 1 else None
    stored = {str(d["sha256"]).lower() for d in rows}
    ctx = {
        "revision_group": group,
        "revised_from": prev_sha,
        "replaced_by": next_sha,
        "newer_revision_unread": bool(next_sha and next_sha not in stored),
        "possible_revision": possible_revision(con, sha, cut, cache),
        "value_changes": [],
        "notes": [],
    }
    if len(rows) > 1:
        changes = []
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                old_sha, new_sha = str(rows[i]["sha256"]).lower(), str(rows[j]["sha256"]).lower()
                try:
                    row = con.execute(
                        "SELECT changes FROM revision_change WHERE older_sha256=? AND newer_sha256=?",
                        (old_sha, new_sha),
                    ).fetchone()
                except sqlite3.Error:
                    row = None
                if row and row[0]:
                    try:
                        changes.extend(json.loads(row[0]))
                    except (TypeError, ValueError):
                        pass
        changes.sort(
            key=lambda c: (
                str(c["newer"]["date"]), str(c["older"]["date"]), str(c["metric"]).lower(),
                str(c["period"]), int(c["older"]["slide"]), int(c["newer"]["slide"]),
            ),
            reverse=True,
        )
        ctx["value_changes"] = changes
        ctx["notes"] = [c.get("note") or "" for c in changes]
    cache[key] = ctx
    return ctx


def _normalize_link(link) -> tuple[str, str, str]:
    if isinstance(link, (tuple, list)):
        new = link[0] if len(link) > 0 and link[0] is not None else ""
        when = link[1] if len(link) > 1 and link[1] is not None else ""
        why = link[2] if len(link) > 2 and link[2] is not None else ""
    else:
        new, when, why = link, "", ""
    return str(new).lower(), str(when), str(why)


def plan_metadata(con: sqlite3.Connection, catalogue_links: dict | None = None) -> dict:
    """Compute stored revision links, possible revisions, conflicts and value changes from the store."""
    cache: dict = {}
    decks = _dict_rows(con.execute("SELECT * FROM deck ORDER BY known_at,sha256"))
    for d in decks:
        d["sha256"] = str(d["sha256"]).lower()
        d["known_at"] = str(d.get("known_at") or "")
        d["isin"] = str(d.get("isin") or "").strip().upper()
    by_sha = {d["sha256"]: d for d in decks}
    evidence_cache: dict = {}

    def evidence(older: dict, newer: dict):
        key = (older["sha256"], newer["sha256"])
        if key not in evidence_cache:
            evidence_cache[key] = _revision_evidence(con, older, newer, cache)
        return evidence_cache[key]

    strong: dict[str, tuple[str, str, str]] = {}
    possible: dict[tuple[str, str], tuple[str, str, str]] = {}

    def add_possible(old: str, new: str, old_at, new_at, why: str):
        if old and new and old != new and (old, new) not in possible:
            possible[(old, new)] = (str(old_at or ""), str(new_at or ""), why or "possible revision")

    # A catalogue link never replaces or hides anything on its own: only two stored, validated decks
    # can link (computed below).  With the newer filing only in the catalogue, the stored older one
    # keeps its facts and shows a possible-revision line until the newer filing is read.
    for old, link in (catalogue_links or {}).items():
        old = str(old or "").lower()
        new, when, why = _normalize_link(link)
        if not old or not new:
            continue
        od, nd = by_sha.get(old), by_sha.get(new)
        if od and not nd:
            add_possible(old, new, od.get("known_at"), when, "newer filing not read yet")
    groups: dict[tuple, list[dict]] = {}
    for d in decks:
        if not d["isin"]:
            continue
        pk = reported_period_key(con, d, cache)
        if not pk:
            continue
        d["_period"] = pk
        groups.setdefault((d["isin"], pk), []).append(d)
    for group in groups.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda d: (d["known_at"], d["sha256"]))
        for i, od in enumerate(group):
            cands = []
            for nd in group[i + 1:]:
                if not (nd["known_at"] > od["known_at"]):
                    continue
                res = evidence(od, nd)
                if res:
                    cands.append((nd, res))
            links = [(nd, res) for nd, res in cands if res[0] == "link"]
            chosen = None
            if links:
                # Consecutive corrections: A->B->C keeps every step with its own date.
                links.sort(key=lambda x: (x[0]["known_at"], x[0]["sha256"]))
                nd, res = links[0]
                chosen = nd["sha256"]
                strong[od["sha256"]] = (chosen, nd["known_at"], res[1])
            for nd, res in cands:
                pair = (od["sha256"], nd["sha256"])
                if res[0] == "link":
                    if chosen == nd["sha256"]:
                        possible.pop(pair, None)
                elif res[0] == "possible" and chosen != nd["sha256"]:
                    add_possible(od["sha256"], nd["sha256"], od["known_at"], nd["known_at"], res[1])
    still_live: dict[int, str | None] = {}
    for old in strong:
        left, sha = None, old
        while sha in strong and strong[sha][0] in by_sha and old in by_sha:
            sha = strong[sha][0]
            missing = _figures_not_replaced(con, by_sha[old], by_sha[sha], cache)
            gone = set() if left is None else left - missing
            left = missing if left is None else left & missing
            still_live.update(dict.fromkeys(gone, by_sha[sha]["known_at"]))
        still_live.update(dict.fromkeys(left or ()))
    conflicts = {}
    for d in decks:
        cl = _compute_deck_conflicts(con, d["sha256"], None, cache)
        if cl:
            conflicts[d["sha256"]] = json.dumps(cl, ensure_ascii=False, separators=(",", ":"))
    changes: dict[tuple[str, str], list[dict]] = {}
    adj: dict[str, set[str]] = {}
    for old, (new, _when, _why) in strong.items():
        if old in by_sha and new in by_sha:
            adj.setdefault(old, set()).add(new)
            adj.setdefault(new, set()).add(old)
    seen_nodes: set[str] = set()
    for node in sorted(adj):
        if node in seen_nodes:
            continue
        comp, stack = [], [node]
        seen_nodes.add(node)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for other in adj.get(cur, ()):
                if other not in seen_nodes:
                    seen_nodes.add(other)
                    stack.append(other)
        if len(comp) < 2:
            continue
        comp_rows = sorted((by_sha[s] for s in comp if s in by_sha), key=lambda d: (d["known_at"], d["sha256"]))
        for ch in _revision_value_changes(con, comp_rows, cache):
            key = (str(ch["older"]["sha256"]).lower(), str(ch["newer"]["sha256"]).lower())
            changes.setdefault(key, []).append(ch)
    return {
        "links": strong,
        "still_live": still_live,
        "possible": {(old, new): (old_at, new_at, why) for (old, new), (old_at, new_at, why) in possible.items()},
        "conflicts": conflicts,
        "changes": {k: json.dumps(v, ensure_ascii=False, separators=(",", ":")) for k, v in changes.items()},
    }


def _stored_links(con: sqlite3.Connection) -> dict:
    try:
        rows = con.execute("SELECT sha256,new_sha256,from_known_at,why FROM replaced_by").fetchall()
    except sqlite3.Error:
        return {}
    return {str(r[0]).lower(): (str(r[1]).lower(), str(r[2] or ""), str(r[3] or "")) for r in rows if r and r[0] and r[1]}


def apply_metadata(con: sqlite3.Connection, plan: dict) -> None:
    """Write a plan from plan_metadata() into the metadata tables (caller owns the transaction)."""
    have = {
        str(r[0]).lower(): (str(r[1]).lower() if r[1] else r[1], str(r[2] or ""), str(r[3] or ""))
        for r in con.execute("SELECT sha256,new_sha256,from_known_at,why FROM replaced_by")
    }
    want = {str(k).lower(): (str(v[0]).lower(), str(v[1] or ""), str(v[2] or "")) for k, v in plan["links"].items()}
    for sha, val in want.items():
        if have.get(sha) != val:
            con.execute("INSERT OR REPLACE INTO replaced_by VALUES(?,?,?,?)", (sha, *val))
    for sha in set(have) - set(want):
        con.execute("DELETE FROM replaced_by WHERE sha256=?", (sha,))
    con.execute("DELETE FROM still_live")
    con.executemany("INSERT INTO still_live VALUES(?,?)", sorted(plan["still_live"].items()))
    con.execute("DELETE FROM possible_revision")
    possible_rows = []
    for (old, new), (old_at, new_at, why) in plan["possible"].items():
        possible_rows.append((old, new, new_at, why))
        possible_rows.append((new, old, old_at, why))
    if possible_rows:
        con.executemany("INSERT OR REPLACE INTO possible_revision VALUES(?,?,?,?)", possible_rows)
    con.execute("DELETE FROM deck_conflict")
    if plan["conflicts"]:
        con.executemany(
            "INSERT OR REPLACE INTO deck_conflict VALUES(?,?)",
            [(sha, clusters) for sha, clusters in plan["conflicts"].items()],
        )
    con.execute("DELETE FROM revision_change")
    if plan["changes"]:
        con.executemany(
            "INSERT OR REPLACE INTO revision_change VALUES(?,?,?)",
            [(old, new, changes) for (old, new), changes in plan["changes"].items()],
        )


def refresh_store(db_path: Path, write: bool = False, catalogue_links: dict | None = None) -> dict:
    """Refresh stored revisions/conflicts for an existing store; dry run unless write=True."""
    path = Path(db_path).resolve()
    if write:
        con = sqlite3.connect(path)
    else:
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        if write:
            from reality_engine.scripts import deck_store

            con.executescript(METADATA_SCHEMA)
            con.executescript("DROP VIEW IF EXISTS presentation_fact; DROP VIEW IF EXISTS presentation_fact_all;" + deck_store.INDEXES)
        links = catalogue_links if catalogue_links is not None else _stored_links(con)
        plan = plan_metadata(con, links)
        before = _stored_links(con)
        diff_links = {
            "added": sorted(set(plan["links"]) - set(before)),
            "removed": sorted(set(before) - set(plan["links"])),
            "changed": sorted(
                sha for sha in set(plan["links"]) & set(before)
                if (str(plan["links"][sha][0]).lower(), str(plan["links"][sha][1] or ""), str(plan["links"][sha][2] or ""))
                != (str(before[sha][0]).lower(), str(before[sha][1] or ""), str(before[sha][2] or ""))
            ),
        }
        summary = {
            "db": str(path), "write": bool(write),
            "links": len(plan["links"]), "possible_pairs": len(plan["possible"]),
            "conflict_decks": len(plan["conflicts"]), "value_change_pairs": len(plan["changes"]),
            "figures_still_live": len(plan["still_live"]),
            "links_added": len(diff_links["added"]), "links_removed": len(diff_links["removed"]),
            "links_changed": len(diff_links["changed"]),
        }
        if write:
            con.execute("BEGIN")
            apply_metadata(con, plan)
            con.execute("COMMIT")
        return {**summary, **({"changes": diff_links} if not write else {})}
    finally:
        con.close()


def _parse_plain_amount(amount) -> tuple[Decimal, int] | None:
    if amount is None:
        return None
    s = str(amount).strip()
    m = re.fullmatch(r"(\(?)\s*([-+]?\d[\d,]*(?:\.\d+)?)\s*(\)?)\s*(%?)", s)
    if not m or bool(m.group(1)) != bool(m.group(3)):
        return None
    num = m.group(2).replace(",", "")
    try:
        value = Decimal(num)
    except InvalidOperation:
        return None
    if m.group(1):
        value = -abs(value)
    dec = len(num.split(".")[1]) if "." in num else 0
    return value, dec


def _norm_metric(metric) -> str:
    s = re.sub(r"[^a-z0-9%]+", " ", str(metric or "").lower()).strip()
    s = " ".join(s.split())
    return s


def _norm_unit_value(f: dict):
    """Canonical (unit, scaled Decimal, printed decimals, kind) for one fact, or None."""
    from reality_engine.scripts.deck_second_order import measures as _measures, units as _units

    parsed = _parse_plain_amount(f.get("amount"))
    if not parsed:
        return None
    amount, dec = parsed
    metric = f.get("metric")
    unit_raw = str(f.get("unit") or "").strip()
    cur_raw = str(f.get("currency") or "").strip() or None
    amount_raw = str(f.get("amount") or "")
    kind = _measures.classify_measure_kind(
        metric,
        unit_raw=unit_raw,
        currency_raw=cur_raw or "",
        figure_kind=f.get("figure_kind") or "",
        amount_raw=amount_raw,
        measure_id=f.get("measure_id") or "",
    )
    if kind == "unknown":
        return None
    unit_eff = unit_raw
    if not unit_eff:
        if "%" in amount_raw and kind in ("percent", "margin", "growth"):
            unit_eff = "%"
        else:
            return None
    try:
        info = _units.parse_unit(unit_eff, family=None, currency_hint=cur_raw)
    except Exception:
        return None
    fam = info.get("family") or ""
    if kind in ("percent", "margin", "growth", "per_share") and fam == "money" and kind != "per_share":
        # A margin/growth/percent measure stored with a money unit cannot be compared reliably.
        return None
    try:
        value = info["factor"] * amount
    except Exception:
        return None
    return (str(info.get("unit") or ""), value, dec, kind)


def _bounds(nv) -> tuple[Decimal, Decimal]:
    unit, value, dec, kind = nv
    half = Decimal(1).scaleb(-dec) / 2
    return (value - half, value + half)


def _values_round_equal(a, b) -> bool:
    if not a or not b:
        return False
    if a[0] != b[0] or a[3] != b[3]:
        return False
    alo, ahi = _bounds(a)
    blo, bhi = _bounds(b)
    return not (ahi < blo or bhi < alo)


def fact_period_key(f: dict, year_end: int | None = None) -> tuple | None:
    if str(f.get("period_status") or "").strip().lower() == "unsettled":
        return None
    if period_conflict(f, year_end):
        return None
    pe = str(f.get("period_end") or "")[:10]
    pt = str(f.get("period_type") or "").strip()
    pr = str(f.get("period_reason") or "").strip()
    if pe and not pr and pt in ("quarter", "half", "nine_months", "year", "month", "point"):
        return ("settled", pt, pe)
    if pe and pr == "point or unknown":
        # end-only rows are matched only when they are balances on a date, never as flow lengths
        metric_l = str(f.get("metric") or "").lower()
        balance_word = re.search(
            r"\b(?:assets?|liabilities|equity|debt|borrowings?|net\s*worth|receivables?|payables?|"
            r"inventory|inventories|reserves?)\b", metric_l
        )
        cash_balance = (
            re.search(
                r"\b(?:cash\s+(?:and\s+cash\s+)?equivalents?|cash\s+balance|closing\s+cash\s+position|"
                r"cash\s+(?:and\s+)?bank\s+balances?|cash\s+position|balance\s+cash)\b", metric_l
            )
            and not re.search(
                r"\b(?:flow|flows|profit|growth|margin|ratio|conversion|collections?|operations?|"
                r"generated|generation)\b", metric_l
            )
        )
        if pt == "point" or balance_word or cash_balance:
            return ("end_only", "point", pe)
        return None
    if pr:
        return None
    raw = str(f.get("period") or "").strip()
    if not raw:
        return None
    rn = raw.replace("\u2019", "'").lower()
    if re.search(r"(?i)\bvs\b|\bv\b|/|--|&| vs | versus |\bcompar|%|growth|cagr|yoy|qoq", rn):
        return None
    compact = re.sub(r"[^a-z0-9]+", "", rn)
    if not compact:
        return None
    return ("raw", compact)


def fact_compare_key(f: dict) -> str | None:
    """Comparison direction of a growth/change figure (YoY, QoQ, or its printed pair).

    Two growth figures for the same quarter end are not the same measure when one compares with the
    prior year and the other with the previous quarter (or another printed comparison pair)."""
    raw = str(f.get("period") or "").replace("\u2019", "'").lower()
    qual = " ".join(str(f.get("qualifiers") or "").lower().split())
    metric = str(f.get("metric") or "").lower()
    cue = raw + " " + qual
    if re.search(r"\byoy\b|year[\s-]*on[\s-]*year|year\s+over\s+year", cue):
        return "yoy"
    if re.search(r"\bqoq\b|quarter[\s-]*on[\s-]*quarter|sequential", cue):
        return "qoq"
    parts = re.split(r"\s+(?:vs\.?|versus|v)\s+|\s+to\s+", raw)
    if len(parts) >= 2 and parts[0].strip() and parts[1].strip():
        a, b = parts[0].strip(), parts[1].strip()
        ya = re.findall(r"(?:fy|cy)?\s*(\d{2,4})", a)
        yb = re.findall(r"(?:fy|cy)?\s*(\d{2,4})", b)
        qa = re.findall(r"\b(?:q[1-4]|h[12]|9m)\b", a)
        qb = re.findall(r"\b(?:q[1-4]|h[12]|9m)\b", b)
        if ya and yb and ya[-1] != yb[-1]:
            return "yoy"
        if qa and qb and qa[-1] != qb[-1]:
            return "qoq"
        ma = re.findall(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", a)
        mb = re.findall(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", b)
        if ma and mb and ma[-1] != mb[-1]:
            return "qoq"
        ca = re.sub(r"[^a-z0-9]+", "", a)
        cb = re.sub(r"[^a-z0-9]+", "", b)
        return "cmp:" + ca + "|" + cb
    if re.search(r"\bgrowth\b|\bchange\b|\bcagr\b|\bdelta\b", metric):
        return "growth"
    return None


def fact_basis_key(f: dict) -> str | None:
    if str(f.get("basis_status") or "").strip().lower() == "unsettled":
        return None
    bs = str(f.get("basis_source") or "")
    if bs.startswith("unsettled:"):
        return None
    bv = norm(f.get("basis_value") or "")
    if bv:
        return bv
    raw = norm(f.get("basis") or "")
    if raw in ("standalone", "consolidated", "adjusted", "reported", "restated", "provisional"):
        return raw
    return None


_COMPANY_SUFFIX = set(
    "limited ltd pvt private company co india indian inc llp plc enterprises industries holdings group corp corporation".split()
)


def _name_tokens(name) -> set[str]:
    return {t for t in re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).split() if t not in {"the", "and", "of", "&"}}


def _is_own_company(name, company) -> bool:
    a, b = _name_tokens(name), _name_tokens(company)
    if not a or not b:
        return False
    a2, b2 = a - _COMPANY_SUFFIX, b - _COMPANY_SUFFIX
    if not a2 or not b2:
        a2, b2 = a, b
    if a2 <= b2 or b2 <= a2:
        return True
    inter = len(a2 & b2)
    return inter >= 2 and inter / len(a2 | b2) >= 0.5


def fact_scope_key(f: dict, company=None) -> tuple | None:
    if str(f.get("scope_status") or "").strip().lower() == "unsettled":
        return None
    company = company or f.get("deck_company_name") or f.get("company_name")
    sv = str(f.get("scope_value") or "").strip().lower()
    name = str(f.get("scope_name") or "").strip()
    if sv == "company":
        if not name or not company or _is_own_company(name, company):
            return ("company",)
        return ("part", "company", norm(name))
    if name:
        if company and _is_own_company(name, company):
            return ("company",)
        return ("part", norm(sv or "unknown"), norm(name))
    if sv in ("", "unknown", "not stated"):
        return None
    return ("part", norm(sv), "")


def _split_other(f: dict) -> dict:
    out = {}
    for part in str(f.get("other") or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            k, v = k.strip().lower(), " ".join(str(v).strip().lower().split())
            if k and v:
                out[k] = v
    return out


def _norm_parent_text(text: str) -> str:
    s = " ".join(str(text or "").lower().split())
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = " ".join(s.split()).replace("non current", "noncurrent")
    if s in {"financial assets", "financial liabilities", "assets", "liabilities", "equity", "income",
             "expenses", "revenue", "results", "highlights", "financial highlights", "profit loss",
             "profit and loss", "profit and loss statement", "balance sheet", "cash flow", "cash flows"}:
        return ""
    return s


def _conflict_ctx(f: dict) -> dict:
    reg = " ".join(str(f.get("region") or "").lower().split())
    ev = " ".join(str(f.get("evidence") or "").lower().split())
    text = reg + " " + ev
    if re.search(r"\b(?:chart|graph|waterfall|bar|bars|donut|pie|axis|plot)\b", text):
        kind = "chart"
    elif re.search(r"\b(?:table|row|column|cell|statement|schedule|grid|particulars)\b", text):
        kind = "table"
    elif re.search(r"\b(?:headline|banner|title|tile|kpi|callout)\b", text):
        kind = "heading"
    else:
        kind = "text"
    other = _split_other(f)
    parents = tuple(sorted({p for k in ("parent", "section", "row_group") if (p := _norm_parent_text(other.get(k, "")))}))
    qual = " ".join(str(f.get("qualifiers") or "").split()).lower()
    cue = " ".join(str(x or "") for x in (
        f.get("basis_value"), f.get("basis"), f.get("slide_heading"), reg, ev, f.get("other"), qual
    )).lower()
    bases = {b for b in ("standalone", "consolidated") if b in cue}
    scope_place = " ; ".join(str(x or "") for x in (
        f.get("slide_heading"), reg, ev, f.get("other"), qual
    ))
    scope_phrases = tuple(sorted({
        re.sub(r"\s+", " ", m.group(1)).lower()
        for m in re.finditer(r"(?i)\b(on\s+book|managed|pre\s+exceptional|before\s+exceptional|"
                             r"after\s+exceptional|before\s+tax|after\s+tax|constant\s+currency|organic)\b",
                             scope_place)
    }))
    comp = f.get("deck_company_name") or f.get("company_name")
    ent = norm(f.get("entity") or "")
    if ent and (ent in {"company", "total", "sub total", "subtotal", "consolidated", "standalone"}
                or (comp and _is_own_company(ent, comp))):
        ent = ""
    return {
        "kind": kind,
        "loc": norm(ev),
        "parents": parents,
        "section": _norm_parent_text(other.get("section") or ""),
        "bases": bases,
        "scope_phrases": scope_phrases,
        "series": norm(f.get("series") or ""),
        "entity": ent,
        "qual": norm(qual),
        "scope_key": fact_scope_key(f, comp),
        "has_context": bool(reg or ev or other or f.get("slide_heading")),
    }


def _conflict_pair_ok(fa: dict, fb: dict, ca: dict, cb: dict) -> bool:
    if int(fa.get("fact_id", fa.get("id")) or 0) == int(fb.get("fact_id", fb.get("id")) or 0):
        return False
    same_slide = int(fa.get("page") or 0) == int(fb.get("page") or 0)
    if same_slide and ca["loc"] == cb["loc"]:
        return False
    if not same_slide and not ca["scope_key"] and not cb["scope_key"] and "chart" not in {ca["kind"], cb["kind"]}:
        return False
    if ca["bases"] != cb["bases"] or ca["scope_phrases"] != cb["scope_phrases"]:
        return False
    if ca["entity"] != cb["entity"] or ca["series"] != cb["series"] or ca["qual"] != cb["qual"]:
        return False
    pa, pb = set(ca["parents"]), set(cb["parents"])
    if (pa or pb) and not (pa & pb):
        held, bare = (ca, cb) if pa else (cb, ca)
        if not (held["kind"] == "table" and bare["kind"] in ("heading", "chart", "text")):
            return False
    sa, sb = ca["section"], cb["section"]
    if (sa or sb) and sa != sb:
        held, bare = (ca, cb) if sa else (cb, ca)
        if not (held["kind"] == "table" and bare["kind"] in ("heading", "chart", "text")):
            return False
    if same_slide:
        if ca["kind"] == cb["kind"] or not ({ca["kind"], cb["kind"]} & {"heading", "chart", "text"}):
            return False
    elif not ca["has_context"] and not cb["has_context"]:
        return False
    return True


def _conflict_fact_base(f: dict, sha: str, date: str = "") -> dict:
    try:
        from reality_engine.scripts import deck_ask as da
        say = da._say_for_fact(f)
    except Exception:
        say = " ".join(x for x in (str(f.get("currency") or ""), str(f.get("amount") or ""),
                                   str(f.get("unit") or "")) if x)
    return {
        "fact_id": f.get("fact_id", f.get("id")),
        "sha256": str(sha or "").lower(),
        "date": str(date or ""),
        "slide": int(f.get("page") or 0),
        "metric": str(f.get("metric") or ""),
        "amount": str(f.get("amount") or ""),
        "unit": str(f.get("unit") or ""),
        "currency": str(f.get("currency") or ""),
        "say": say,
        "period": str(f.get("period") or ""),
        "period_end": str(f.get("period_end") or "")[:10] if f.get("period_end") else "",
        "basis": str(f.get("basis_value") or ""),
        "scope": str(f.get("scope_name") or f.get("scope_value") or ""),
    }


def _fact_printed_sure(f: dict) -> bool:
    # A printed reader fact. figure_seen may be no_text when the PDF has no usable text layer;
    # a figure seen only in the picture (chart/bar) is not a printed value.
    if str(f.get("reader_status") or "").strip().lower() != "printed":
        return False
    if str(f.get("figure_seen") or "").strip().lower() == "picture":
        return False
    if str(f.get("uncertainty") or "").strip():
        return False
    return True


def _deck_facts(con: sqlite3.Connection, sha: str, cache: dict | None = None) -> list[dict]:
    cache = _deck_cache(cache)
    sha = str(sha or "").lower()
    key = ("facts_all", sha)
    if key in cache:
        return cache[key]
    rows = []
    try:
        meta = _deck_row(con, sha, cache) or {}
        lo, hi = meta.get("fact_lo"), meta.get("fact_hi")
        if lo is not None and hi is not None:
            sql = (
                "SELECT f.*, f.id AS fact_id, d.sha256 AS deck_sha256, d.company_name AS deck_company_name, "
                "COALESCE(NULLIF(TRIM(p.heading), ''), p.slide_heading) AS slide_heading "
                "FROM fact f JOIN deck d ON d.id=f.deck_id AND f.id BETWEEN d.fact_lo AND d.fact_hi "
                "LEFT JOIN page p ON p.deck_id=f.deck_id AND p.page=f.page "
                "WHERE d.sha256=? AND f.not_a_fact IS NULL AND f.doubt IS NULL ORDER BY f.id"
            )
        else:
            sql = (
                "SELECT f.*, f.id AS fact_id, d.sha256 AS deck_sha256, d.company_name AS deck_company_name, "
                "COALESCE(NULLIF(TRIM(p.heading), ''), p.slide_heading) AS slide_heading "
                "FROM fact f JOIN deck d ON d.sha256=? AND f.deck_id=d.id "
                "LEFT JOIN page p ON p.deck_id=f.deck_id AND p.page=f.page "
                "WHERE f.not_a_fact IS NULL AND f.doubt IS NULL ORDER BY f.id"
            )
        rows = _dict_rows(con.execute(sql, (sha,)))
    except sqlite3.Error:
        try:
            rows = _dict_rows(con.execute(
                "SELECT f.*, f.id AS fact_id, d.sha256 AS deck_sha256 FROM fact f JOIN deck d ON d.id=f.deck_id "
                "WHERE d.sha256=? AND f.not_a_fact IS NULL AND f.doubt IS NULL ORDER BY f.id", (sha,)
            ))
        except sqlite3.Error:
            rows = []
    cache[key] = rows
    return rows


def _say_text(f: dict) -> str:
    try:
        from reality_engine.scripts import deck_ask as da
        return da._say_for_fact(f)
    except Exception:
        return " ".join(x for x in (str(f.get("currency") or ""), str(f.get("amount") or ""),
                                    str(f.get("unit") or "")) if x)


def _scope_display(f: dict) -> str:
    sv = str(f.get("scope_value") or "").strip().lower()
    name = str(f.get("scope_name") or "").strip()
    if sv == "company":
        return "company"
    if name:
        return name
    return sv or "not stated"


def _revision_fact_bucket(con: sqlite3.Connection, sha: str, year_end: int | None,
                          cache: dict | None = None) -> dict[tuple, list[tuple[dict, tuple]]]:
    cache = _deck_cache(cache)
    sha = str(sha or "").lower()
    key = ("rev_bucket", sha)
    if key in cache:
        return cache[key]
    buckets: dict[tuple, list] = {}
    for f in _deck_facts(con, sha, cache):
        if not _fact_printed_sure(f):
            continue
        nv = _norm_unit_value(f)
        if not nv:
            continue
        metric = _norm_metric(f.get("metric"))
        if not metric:
            continue
        pk = fact_period_key(f, year_end)
        bk = fact_basis_key(f) or "unstated"
        sk = fact_scope_key(f, f.get("deck_company_name")) or ("unstated",)
        ck = fact_compare_key(f)
        if pk is None:
            continue
        key2 = (metric, pk, bk, sk, nv[0], nv[3], ck)
        buckets.setdefault(key2, []).append((f, nv))
    cache[key] = buckets
    return buckets


def _unique_bucket_value(items: list[tuple[dict, tuple]]):
    if not items:
        return None
    rep_f, rep_nv = items[0]
    for _f, nv in items[1:]:
        if not _values_round_equal(rep_nv, nv):
            return None
    return rep_f, rep_nv


def _revision_value_changes(con: sqlite3.Connection, decks: list[dict], cache: dict | None = None) -> list[dict]:
    if len(decks) < 2:
        return []
    yec: dict[str | None, int | None] = {}
    buckets: dict[str, dict] = {}
    for d in decks:
        sha = d["sha256"]
        isin = d.get("isin")
        ye = None
        if isin:
            try:
                ye = year_end_month(con, [isin])
            except Exception:
                ye = None
        buckets[sha] = _revision_fact_bucket(con, sha, ye, cache)
    changes = []
    seen = set()
    for i in range(len(decks)):
        for j in range(i + 1, len(decks)):
            a, b = decks[i], decks[j]
            ta, tb = str(a.get("known_at") or ""), str(b.get("known_at") or "")
            if ta > tb:
                older, newer = b, a
            else:
                older, newer = a, b
            if older["sha256"] == newer["sha256"]:
                continue
            ba, bb = buckets.get(older["sha256"], {}), buckets.get(newer["sha256"], {})
            cand = []
            for key in sorted(set(ba) & set(bb), key=str):
                oa = _unique_bucket_value(ba[key])
                nb = _unique_bucket_value(bb[key])
                if not oa or not nb:
                    continue
                fo, nvo = oa
                fn, nvn = nb
                if _values_round_equal(nvo, nvn):
                    continue
                cand.append((key, fo, nvo, fn, nvn))
            # Two periods whose values are merely swapped between the filings point to a mis-assigned
            # bar/column label in one reading, not to two printed value changes; drop both sides.
            drop = set()
            for x in range(len(cand)):
                kx, fox, nox, fnx, nnx = cand[x]
                for y in range(x + 1, len(cand)):
                    ky, foy, noy, fny, nny = cand[y]
                    if (kx[0] != ky[0] or kx[2] != ky[2] or kx[3] != ky[3]
                            or kx[4] != ky[4] or kx[5] != ky[5] or kx[6] != ky[6] or kx[1] == ky[1]):
                        continue
                    if _values_round_equal(nox, nny) and _values_round_equal(noy, nnx):
                        drop.add(x)
                        drop.add(y)
            for idx, (key, fo, nvo, fn, nvn) in enumerate(cand):
                if idx in drop:
                    continue
                metric = str(fn.get("metric") or fo.get("metric") or "")
                period = str(fn.get("period") or fn.get("period_end") or "").strip()
                basis = str(fn.get("basis_value") or fn.get("basis") or "").strip() or "not stated"
                scope = _scope_display(fn)
                older_fact_ids = sorted({
                    int(f.get("fact_id", f.get("id"))) for f, _nv in ba[key]
                    if f.get("fact_id", f.get("id")) is not None
                })
                newer_fact_ids = sorted({
                    int(f.get("fact_id", f.get("id"))) for f, _nv in bb[key]
                    if f.get("fact_id", f.get("id")) is not None
                })
                older_d = {
                    "sha256": older["sha256"],
                    "date": str(older.get("known_at") or "")[:10],
                    "fact_id": fo.get("fact_id", fo.get("id")),
                    "slide": int(fo.get("page") or 0),
                    "amount": str(fo.get("amount") or ""),
                    "unit": str(fo.get("unit") or ""),
                    "currency": str(fo.get("currency") or ""),
                    "say": _say_text(fo),
                }
                newer_d = {
                    "sha256": newer["sha256"],
                    "date": str(newer.get("known_at") or "")[:10],
                    "fact_id": fn.get("fact_id", fn.get("id")),
                    "slide": int(fn.get("page") or 0),
                    "amount": str(fn.get("amount") or ""),
                    "unit": str(fn.get("unit") or ""),
                    "currency": str(fn.get("currency") or ""),
                    "say": _say_text(fn),
                }
                note = (
                    f"{metric} ({period}, {basis}, {scope}): later filing {newer_d['sha256']} dated "
                    f"{newer_d['date']} (slide {newer_d['slide']}) prints {newer_d['say']}; earlier filing "
                    f"{older_d['sha256']} dated {older_d['date']} (slide {older_d['slide']}) prints "
                    f"{older_d['say']}; neither value is called wrong."
                )
                dedupe = (key, older["sha256"], newer["sha256"])
                if dedupe in seen:
                    continue
                seen.add(dedupe)
                changes.append({
                    "metric": metric,
                    "period": period,
                    "basis": basis,
                    "scope": scope,
                    "older": older_d,
                    "newer": newer_d,
                    "older_fact_ids": older_fact_ids,
                    "newer_fact_ids": newer_fact_ids,
                    "note": note,
                })
    changes.sort(key=lambda c: (str(c["newer"]["date"]), str(c["older"]["date"]), c["metric"].lower(),
                                c["period"], c["older"]["slide"], c["newer"]["slide"]), reverse=True)
    return changes


def same_deck_conflicts(con: sqlite3.Connection, sha: str, year_end: int | None = None,
                        cache: dict | None = None) -> list[dict]:
    """Stored same-deck conflicts built by plan_metadata(); empty when the store has none."""
    cache = _deck_cache(cache)
    sha = str(sha or "").lower()
    key = ("deck_conflicts", sha)
    if key in cache:
        return cache[key]
    try:
        row = con.execute("SELECT clusters FROM deck_conflict WHERE sha256=?", (sha,)).fetchone()
        out = json.loads(row[0]) if row and row[0] else []
    except (sqlite3.Error, TypeError, ValueError):
        out = []
    cache[key] = out
    return out


def _compute_deck_conflicts(con: sqlite3.Connection, sha: str, year_end: int | None = None,
                            cache: dict | None = None) -> list[dict]:
    """Same measure, period, basis and scope printed twice in one deck with different values.

    Values equal within the printed rounding interval are not a conflict. Context that proves a
    different line item (parent/section/qualifier) or an indistinguishable duplicate reading is
    excluded. Build-time only."""
    cache = _deck_cache(cache)
    sha = str(sha or "").lower()
    key = ("deck_conflicts_computed", sha)
    if key in cache:
        return cache[key]
    facts = _deck_facts(con, sha, cache)
    d = _deck_row(con, sha, cache) or {}
    conflict_date = str(d.get("known_at") or "")[:10]
    if year_end is None:
        if d and d.get("isin"):
            try:
                year_end = year_end_month(con, [d["isin"]])
            except Exception:
                year_end = None
    buckets: dict[tuple, list[tuple[dict, tuple]]] = {}
    for f in facts:
        if not _fact_printed_sure(f):
            continue
        nv = _norm_unit_value(f)
        if not nv:
            continue
        metric = _norm_metric(f.get("metric"))
        if not metric:
            continue
        pk = fact_period_key(f, year_end)
        bk = fact_basis_key(f) or "unstated"
        sk = fact_scope_key(f, f.get("deck_company_name")) or ("unstated",)
        ck = fact_compare_key(f)
        if pk is None:
            continue
        marks = tuple(m for m in ("*", "^", "#") if m in str(f.get("metric") or ""))
        if marks:
            metric = metric + " " + "".join(marks)
        gkey = (metric, pk, bk, sk, nv[0], nv[3], ck)
        buckets.setdefault(gkey, []).append((f, nv))
    edges: dict[int, set[int]] = {}
    by_id: dict[int, tuple[dict, tuple, dict]] = {}
    for items in buckets.values():
        if len(items) < 2:
            continue
        items = [(f, nv, _conflict_ctx(f)) for f, nv in items]
        for f, nv, ctx in items:
            by_id[int(f.get("fact_id", f.get("id")))] = (f, nv, ctx)
        for a in range(len(items)):
            fa, nva, ca = items[a]
            for b in range(a + 1, len(items)):
                fb, nvb, cb = items[b]
                if _values_round_equal(nva, nvb):
                    continue
                if not _conflict_pair_ok(fa, fb, ca, cb):
                    continue
                ia, ib = int(fa.get("fact_id", fa.get("id"))), int(fb.get("fact_id", fb.get("id")))
                edges.setdefault(ia, set()).add(ib)
                edges.setdefault(ib, set()).add(ia)
    if not edges:
        cache[key] = []
        return []
    clusters = []
    seen_nodes = set()
    for node in sorted(edges):
        if node in seen_nodes:
            continue
        stack, comp = [node], []
        while stack:
            x = stack.pop()
            if x in seen_nodes:
                continue
            seen_nodes.add(x)
            comp.append(x)
            stack.extend(edges.get(x, ()))
        if len(comp) < 2:
            continue
        entries = [by_id[i] for i in comp if i in by_id]
        entries.sort(key=lambda e: (int(e[0].get("page") or 0), int(e[0].get("fact_id", e[0].get("id")))))
        first = entries[0][0]
        metric = str(first.get("metric") or "").strip()
        period = str(first.get("period") or first.get("period_end") or "").strip()
        basis = str(first.get("basis_value") or first.get("basis") or "").strip() or "not stated"
        scope = _scope_display(first)
        fact_items = []
        for f, nv, ctx in entries:
            fact_items.append(_conflict_fact_base(f, sha, conflict_date))
        slides = sorted({x["slide"] for x in fact_items})
        vals = "; ".join(
            f"slide {x['slide']} (filed {x['date'] or 'not stated'}) prints {x['say']}" for x in fact_items
        )
        both = "Both" if len(fact_items) == 2 else "All"
        note = (
            f"Same measure {metric} ({period}, {basis}, {scope}) is printed with different values in this "
            f"deck: {vals}. {both} printed values with their slide numbers are returned; at most cautious."
        )
        cluster = {
            "metric": metric,
            "period": period,
            "basis": basis,
            "scope": scope,
            "date": conflict_date,
            "slides": slides,
            "note": note,
            "facts": fact_items,
        }
        clusters.append(cluster)
    clusters.sort(key=lambda c: (c["metric"].lower(), c["slides"] or [0]))
    cache[key] = clusters
    return clusters


def conflicts_for_fact(clusters: list[dict]) -> dict[int, dict]:
    """{fact_id: cluster} for mark-up of returned facts."""
    out = {}
    for cl in clusters:
        for item in cl.get("facts", []):
            fid = item.get("fact_id")
            if fid is not None:
                out[int(fid)] = cl
    return out


def revision_fact_changes(ctx: dict | None) -> dict[int, dict]:
    """{fact_id: value change} for changed figures of a revision chain."""
    out: dict[int, dict] = {}
    for c in (ctx or {}).get("value_changes") or []:
        for fid in list(c.get("older_fact_ids") or []) + list(c.get("newer_fact_ids") or []):
            try:
                out[int(fid)] = c
            except (TypeError, ValueError):
                continue
    return out


def _conflict_source_view(item: dict) -> dict:
    return {
        k: item[k] for k in ("fact_id", "slide", "date", "amount", "unit", "currency", "say")
        if item.get(k) not in (None, "")
    }


def _revision_change_view(c: dict) -> dict:
    out = dict(c)
    out.pop("older_fact_ids", None)
    out.pop("newer_fact_ids", None)
    return out


def calc_guard_output(con: sqlite3.Connection, op: str, inputs_spec: list[dict],
                      resolved: list[dict], out: dict, *, as_of=None, basis_db=None,
                      fx_rates=None, issuer_short_names=None, across_companies=False, revised_filing=False,
                      progress=False) -> dict:
    """Small calculator hook: carry conflict/revision notes, both values, pages and dates into
    differences and say; for a conflict inside one deck compute the result with each other value."""
    from reality_engine.scripts.deck_second_order import calculate_tool

    cache: dict = {}
    warnings: list[str] = []
    conflict_notes: list[str] = []
    revision_notes: list[str] = []
    alternatives: list[dict] = []
    inputs_out = out.get("inputs") if isinstance(out.get("inputs"), list) else None
    conflict_work: list[tuple[int, int, dict, dict]] = []
    for idx, r in enumerate(resolved):
        fid = r.get("fact_id")
        sha = str(r.get("deck_sha256") or "").lower()
        if fid is None or not sha:
            continue
        try:
            fid_i = int(fid)
        except (TypeError, ValueError):
            continue
        item = inputs_out[idx] if inputs_out is not None and idx < len(inputs_out) and isinstance(inputs_out[idx], dict) else r
        cl = conflicts_for_fact(same_deck_conflicts(con, sha, None, cache)).get(fid_i)
        if cl:
            note = cl.get("note") or ""
            own = next((f for f in cl.get("facts") or [] if int(f.get("fact_id", -1)) == fid_i), {})
            others = [_conflict_source_view(f) for f in cl.get("facts") or []
                      if int(f.get("fact_id", -1)) != fid_i]
            for obj in (r, item):
                obj["cautious"] = True
                obj["conflict"] = True
                obj["conflict_note"] = note
                obj["conflict_with"] = others
            warning = f"operand {idx + 1} same-deck conflict: {note}"
            warnings.append(warning)
            conflict_notes.append(note)
            conflict_work.append((idx, fid_i, cl, own))
        ctx = revision_context(con, sha, as_of, cache)
        change = revision_fact_changes(ctx).get(fid_i)
        if change:
            note = change.get("note") or ""
            plain = _revision_change_view(change)
            for obj in (r, item):
                obj["cautious"] = True
                obj["revision_note"] = note
                obj["revision_value_changes"] = [plain]
            warning = f"operand {idx + 1} revised filing: {note}"
            warnings.append(warning)
            revision_notes.append(note)

    if not warnings:
        return out

    # A conflict inside one deck: compute every combination of conflicting printed values at once
    # (base combination already computed; show at most 4 results in total, including the base).
    if conflict_work:
        options = []
        for idx, fid_i, cl, own in conflict_work:
            spec = inputs_spec[idx] if idx < len(inputs_spec) and isinstance(inputs_spec[idx], dict) else None
            if not spec or spec.get("fact_id") is None:
                continue
            others = [other for other in (cl.get("facts") or [])
                      if other.get("fact_id") is not None and int(other["fact_id"]) != fid_i]
            if others:
                options.append((idx, [None, *others]))
        if options:
            import itertools

            combos = list(itertools.islice(
                (combo for combo in itertools.product(*[choices for _idx, choices in options])
                 if any(choice is not None for choice in combo)),
                3,
            ))
            for combo in combos:
                alt_specs = [dict(s) if isinstance(s, dict) else s for s in inputs_spec]
                changed = []
                for (idx, _choices), choice in zip(options, combo):
                    if choice is None:
                        continue
                    alt_spec = dict(inputs_spec[idx])
                    alt_spec["fact_id"] = int(choice["fact_id"])
                    alt_specs[idx] = alt_spec
                    changed.append((idx, choice))
                if not changed:
                    continue
                try:
                    alt_out = calculate_tool.calculate(
                        con, op, alt_specs, as_of, basis_db=basis_db, fx_rates=fx_rates,
                        issuer_short_names=issuer_short_names, across_companies=across_companies, revised_filing=revised_filing, progress=progress,
                        _no_guard=True,
                    )
                except Exception as exc:
                    alt_out = {"refused": True, "reason": f"alternative calculation failed: {type(exc).__name__}: {exc}"}
                alt_formula = alt_out.get("formula") or alt_out.get("say") or ""
                alt_result = (
                    f"{alt_out.get('formatted_result') or alt_out.get('result') or alt_out.get('value')}"
                    f"{(' ' + str(alt_out.get('unit'))) if alt_out.get('unit') else ''}".strip()
                )
                pieces = []
                for idx, other in changed:
                    pieces.append(
                        f"operand {idx + 1} = {other.get('say')} "
                        f"(slide {other.get('slide')}, filed {other.get('date') or 'not stated'})"
                    )
                alt_say = (
                    "alternative with " + " and ".join(pieces) + ": "
                    + (alt_formula or f"refused ({alt_out.get('reason')})")
                )
                changes = [{
                    "operand": idx + 1,
                    "fact_id": int(other["fact_id"]),
                    "slide": other.get("slide"),
                    "date": other.get("date"),
                    "amount": other.get("amount"),
                    "unit": other.get("unit"),
                    "currency": other.get("currency"),
                    "say": other.get("say"),
                } for idx, other in changed]
                alternative = {
                    "operands": [c["operand"] for c in changes],
                    "changes": changes,
                    "value": alt_out.get("value"),
                    "result": alt_result or None,
                    "formula": alt_formula,
                    "refused": bool(alt_out.get("refused")),
                    "alternative_say": alt_say,
                }
                if len(changes) == 1:
                    alternative.update({
                        "operand": changes[0]["operand"], "fact_id": changes[0]["fact_id"],
                        "slide": changes[0]["slide"], "date": changes[0]["date"],
                        "amount": changes[0]["amount"], "unit": changes[0]["unit"],
                        "currency": changes[0]["currency"], "say": changes[0]["say"],
                    })
                alternatives.append(alternative)

    differences = list(out.get("differences") or [])
    for w in warnings:
        if w not in differences:
            differences.append(w)
    for alt in alternatives:
        line = f"alternative result: {alt.get('alternative_say')}"
        if line not in differences:
            differences.append(line)
    base_say = out.get("formula") or out.get("comparison") or ""
    if not base_say:
        if out.get("formatted_result"):
            base_say = str(out.get("formatted_result"))
        elif out.get("value") is not None:
            base_say = f"{out.get('value')} {out.get('unit') or ''}".strip()
    say_parts = [base_say] if base_say else []
    say_parts.extend(warnings)
    say_parts.extend(alt.get("alternative_say") or "" for alt in alternatives)
    out["differences"] = differences
    out["say"] = "; ".join(p for p in say_parts if p)
    out["cautious"] = True
    out["max_confidence"] = "cautious"
    if conflict_notes:
        out["conflict"] = True
        out["conflict_notes"] = conflict_notes
    if revision_notes:
        out["revision"] = True
        out["revision_notes"] = revision_notes
    if alternatives:
        out["alternatives"] = alternatives
    return out

