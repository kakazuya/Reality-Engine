"""Model tools to ask annual reports: what the reader extracted, never a guess (docs/AR_ASK.md).

Five tools: find_company, list_reports, search_report, read_page, follow_item. The model picks the
words; the tools return the stored facts with full quote and page. Nothing is computed or labelled.
One report per company and year: ``query/ar_check.counting``. Companies: the call finder
(``call_ask._NameIndex``) on the identity side database. All stores are opened read only.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

from reality_engine import config
from reality_engine.db.readonly import connect_ro
from reality_engine.query import ar_check
from reality_engine.scripts import ar_side, ar_text, ar_units
from reality_engine.scripts.call_ask import _NameIndex, _date, _refused
from reality_engine.scripts.deck_ask import MAX_CHARS, _jlen

TOOLS = ("find_company", "list_reports", "search_report", "read_page", "follow_item", "report_text")
FIRST_YEAR = 2020
NOT_GIVEN = "not given"
LOCATIONS = "D:/RealityEngine/drive_index/doc_locations.db"
IDENTITY = "D:/RealityEngine/controller/command/identity/companies.sqlite"
STOPWORDS = frozenset("a an and are as at by did do does for from had has have how in is it its many much of on "
                      "or that the their there this to was were what when which who with company".split())
EXTRACT_NOTE = "this is what the reader extracted from the report, not the full page"
# words of a label that do not say which line it is
GENERIC = frozenset("total net gross number no overall consolidated standalone gst year fy month ended end including "
                    "excluding january february march april may june july august september october november "
                    "december".split()) | STOPWORDS
UNREAD = ("pages_without_text", "pages_skipped_as_repeats", "page_ranges_failed_to_read")
SCALE = r"(hundred|thousand|'000|lakh|lac|crore|cr\b|million|mn\b|billion)"
GLYPH_NOTE = "unit as printed; its first character may be the rupee sign in a bad font: check the page"


def _int(value, name, default, lo, hi) -> int:
    """A whole number inside ``lo..hi``; anything else is refused, never clamped."""
    if value is None and default is not None:
        return default
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*", value):
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise ValueError(f"{name} must be a whole number from {lo} to {hi}, got {value!r}")
    return value


# ---------------------------------------------------------------- stores
def _path(env: str, default) -> Path:
    return Path(os.environ.get(env) or default)


def _open(path: Path, what: str) -> sqlite3.Connection:
    if not path.is_file():
        raise OSError(f"{what} not found: {path}")
    return connect_ro(path, timeout_s=30)


def _facts_path() -> Path:
    return _path("AR_FACTS_DB", config.DATA_DIR / "ar_facts.db")


def _side_path() -> Path:
    return _path("REALITY_AR_SIDE", ar_side.OUT)


def _stamp(path: Path) -> float:
    """When the store last changed: the file, or its write-ahead log when that holds rows."""
    wal = Path(f"{path}-wal")
    changed = path.stat().st_mtime
    if wal.is_file() and wal.stat().st_size:
        changed = max(changed, wal.stat().st_mtime)
    return changed


def _identity_path() -> str:
    return os.environ.get("AR_IDENTITY_DB") or IDENTITY


_OPEN: list[sqlite3.Connection] = []


@lru_cache(maxsize=2)
def _facts_con(path: str) -> sqlite3.Connection:
    """One connection per process: opening ar_facts.db costs about 1 s while its WAL is large."""
    _OPEN.append(_open(Path(path), "annual report facts (AR_FACTS_DB)"))
    return _OPEN[-1]


def reset() -> None:
    """Close the kept facts connection and drop the caches (tests, store swaps)."""
    while _OPEN:
        _OPEN.pop().close()
    for cached in (_facts_con, _load, _index):
        cached.cache_clear()


class _Stores:
    def __init__(self):
        self.facts = _facts_con(str(_facts_path()))
        self.side = _open(_side_path(), "annual report side database (REALITY_AR_SIDE)")

    def close(self):
        self.side.close()


# ---------------------------------------------------------------- companies
@lru_cache(maxsize=2)
def _index(path: str, mtime: float) -> _NameIndex:
    con = connect_ro(path, timeout_s=30)
    try:
        con.row_factory = sqlite3.Row
        return _NameIndex([dict(r) for r in con.execute(
            "SELECT company_id,kind,value,valid_from,valid_to,name_today FROM alias")])
    finally:
        con.close()


def _name_index() -> _NameIndex:
    path = _identity_path()
    if not Path(path).is_file():
        raise ValueError(f"company catalogue not found: {path}; set AR_IDENTITY_DB to the identity side database")
    return _index(path, os.path.getmtime(path))


def _by_isin(side, cut: str) -> dict:
    return dict(tuple(r) for r in side.execute(
        "SELECT isin,count(*) FROM company_year WHERE counts=1 AND substr(valid_from,1,10)<=? GROUP BY isin",
        (cut,)))


def _counts(index: _NameIndex, by_isin: dict) -> dict:
    """Reports held per company, only to rank an unclear name."""
    return {sid: n for sid, isins in index.isins.items() if (n := sum(by_isin.get(i, 0) for i in isins))}


def _isins(index: _NameIndex, side, sid: str) -> list[str]:
    out = set()
    for isin in index.isins.get(sid, ()):
        out.update(ar_check.equivalent_isins(side, isin))
    return sorted(out)


def _candidates(st, text: str, cut: str, start: int = 0, size: int = 8):
    index = _name_index()
    by_isin = _by_isin(st.side, cut)
    counts = _counts(index, by_isin)
    dated = None if cut == _today() else cut
    ids, _matches, single = index.ranked(text, counts, dated)
    if re.fullmatch(r"(?i)IN[A-Z0-9]{10}", text) and text.casefold() not in index.codes:
        ids, single = [], False  # an unknown ISIN has no near spellings
    page = []
    for sid in ids[start:start + size]:
        d = index.describe(sid, cut)
        d.pop("company_name_as_of", None)
        d["isins"] = _isins(index, st.side, sid)
        d["years_with_report"] = sum(by_isin.get(i, 0) for i in d["isins"])
        page.append(d)
    return page, len(ids), single


def _company(st, text, cut: str):
    """(company dict, None) when one company is meant, else (None, refusal)."""
    if not isinstance(text, str) or not text.strip():
        return None, _refused("company must be a name, symbol or ISIN")
    raw = text.strip()
    page, total, single = _candidates(st, raw, cut)
    if not page:
        index = _name_index()
        sid = raw if raw in index.current else next(
            (s for s in index.current if s.casefold() == raw.casefold()), None)
        if sid is not None:
            by_isin = _by_isin(st.side, cut)
            d = index.describe(sid, cut)
            d.pop("company_name_as_of", None)
            d["isins"] = _isins(index, st.side, sid)
            d["years_with_report"] = sum(by_isin.get(i, 0) for i in d["isins"])
            return d, None
        return None, {"found": False, "message": f"not found: no company matches {text!r}"}
    if not single:
        return None, {"found": False, "refused": True, "invalid_input": True,
                      "message": "company not unique: pass an ISIN or full name",
                      "candidates": page, "candidates_total": total, "candidates_shown": len(page)}
    return page[0], None


def _brief(c: dict) -> dict:
    return {"company": c["company"], "isin": c["isin"]}


# ---------------------------------------------------------------- reports
def _today() -> str:
    return dt.date.today().isoformat()


def _year(value) -> int:
    """2025, "2025" or "FY25" / "FY2025": the year ending March 2025."""
    m = re.fullmatch(r"\s*(?:fy)?\s*'?(\d{2}|\d{4})\s*", str(value), re.I)
    if not m:
        raise ValueError(f"year must look like 2025 or FY25, got {value!r}")
    y = int(m.group(1))
    return y + 2000 if y < 100 else y


def _years(year=None, years=None) -> list[int] | None:
    vals = years if years is not None else year
    if vals is None or vals == "":
        return None
    return sorted({_year(v) for v in (vals if isinstance(vals, (list, tuple)) else [vals])})


def _reports(st, company: dict, cut: str, years: list[int] | None = None):
    """({year: doc_id}, {year: why there is none}) - the one counting report of each year."""
    isins = company["isins"]
    marks = ",".join("?" * len(isins)) or "''"
    held = st.side.execute(f"SELECT fiscal_year,why_not FROM company_year WHERE isin IN ({marks})", isins).fetchall()
    wanted = years or sorted({r[0] for r in held} | set(range(FIRST_YEAR, max([r[0] for r in held] or [2025]) + 1)))
    docs, why = {}, {}
    for fy in wanted:
        found, notes = set(), []
        for isin in isins:
            got = ar_check.counting(st.side, isin, cut, years=[fy])
            if got:
                found.update(got[0])
                if "could not be confirmed" in got[1]:
                    notes.append(got[1].split(";")[0])
        if found:
            docs[fy] = max(found, key=lambda d: (st.side.execute(
                "SELECT filed_at FROM document WHERE doc_id=?", (d,)).fetchone()[0] or "", d))
            continue
        reason = sorted({r[1] for r in held if r[0] == fy and r[1] and not r[1].startswith("replaced")})
        later = st.side.execute(
            f"SELECT min(valid_from) FROM company_year WHERE isin IN ({marks}) AND fiscal_year=? "
            f"AND substr(valid_from,1,10)>?", (*isins, fy, cut)).fetchone()[0]
        why[fy] = (f"no report held as of {cut}" if later else
                   (notes or reason or ["no report held for this year"])[0])
    return docs, why


def _doc_info(st, doc: int) -> dict:
    r = st.facts.execute("SELECT filed_at,n_pages,n_text_pages,status FROM ar_docs WHERE doc_id=?", (doc,)).fetchone()
    filed, pages, text, status = r if r else (None, None, None, "not read")
    n = st.facts.execute("SELECT count(*) FROM ar_facts WHERE doc_id=?", (doc,)).fetchone()[0]
    out = {"doc_id": doc, "filed": (filed or "")[:10], "pages": pages, "facts": n,
           "read": "read" if status == "done" and n else "not read" if not n else f"partly read ({status})",
           "pages_without_text": (pages or 0) - (text or 0)}
    skipped = st.facts.execute("SELECT count(*),group_concat(DISTINCT ref_doc_id) FROM ar_skipped_pages "
                               "WHERE doc_id=?", (doc,)).fetchone()
    if skipped[0]:
        out["pages_skipped_as_repeats"] = skipped[0]
        out["skipped_pages_repeat_doc"] = skipped[1]
    failed = st.facts.execute(
        "SELECT page_from,page_to FROM ar_pieces p WHERE doc_id=? AND status<>'ok' AND NOT EXISTS (SELECT 1 FROM "
        "ar_pieces o WHERE o.doc_id=p.doc_id AND o.status='ok' AND o.page_from<=p.page_from AND "
        "o.page_to>=p.page_to)", (doc,)).fetchall()
    if failed:
        out["page_ranges_failed_to_read"] = sorted({f"{a}-{b}" for a, b in failed})
    return out


# ---------------------------------------------------------------- facts and ranking
def _stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("sses", "ches", "shes", "xes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


_TOKEN_RE = re.compile(r"\d+(?:\.\d+)+|\d+[a-z]?-[a-z]{1,3}(?![a-z0-9-])|[a-z0-9]+")
_COMPOUND_RE = re.compile(r"\d+(?:\.\d+)+|\d+[a-z]?-[a-z]{1,3}(?![a-z0-9-])")


def _tokens(text) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", str(text or "").lower())]


def _query_tokens(text) -> list[str]:
    """Tokenise a query or PDF passage, keeping decimals (``2.50``) and sections (``45-IA``) whole."""
    return [w if ("." in w or "-" in w) else _stem(w)
            for w in _TOKEN_RE.findall(str(text or "").lower())]


def _is_compound(term: str) -> bool:
    return "." in term or "-" in term


def _row_compounds(f: dict, include_basis: bool = False) -> Counter:
    parts = [f["item"] or "", f["item"] or "", f["category"] or "", f["quote"] or ""]
    if include_basis:
        parts.append(f["basis"] or "")
    return Counter(_COMPOUND_RE.findall(" ".join(parts).lower()))


COLS = "rowid,page,category,item,value_raw,value,unit,period,basis,quote,value_check"


def _units_path() -> Path:
    return _path("AR_UNITS_DB", ar_units.OUT)


def _settle(facts: list[dict], units: str, doc: int) -> None:
    """Put the settled unit (ar_units) beside the printed one. Nothing is converted."""
    con = connect_ro(units, timeout_s=15)
    try:
        held = {r[:4]: r[4:] for r in con.execute(
            "SELECT page,unit,kind,figure,settled,state,evidence FROM unit WHERE doc_id=?", (doc,))}
    finally:
        con.close()
    signs = ar_units.rupee_signs({f["unit"] for f in facts})
    for f in facts:
        unit, figure = f["unit"], ar_units.figure_key(f["value_raw"])
        if not unit:
            continue
        kind = ar_units.true_glyph(unit, signs)
        what = ar_units.row_kind(f["item"], f["value_raw"], unit)
        if not kind:
            key = ("clash", figure)
        elif kind[0] != "scaled":
            key = (what, figure)
        elif what == "amount":
            key = ("amount", "")
        else:
            continue  # the page's scale does not hold for a rate per share
        got = held.get((-1 if f["page"] is None else f["page"], unit, *key))
        if got and got[0]:
            seen = json.loads(got[2])
            why = "; ".join(seen.values())
            if set(seen) == {"page_header"}:  # another table of the page may carry that scale: a hint, never a unit
                f["unit_note"] = "; ".join(filter(None, [f.get("unit_note"), f"{why[:150]}; that may be another table: check"]))
            else:
                f["unit_settled"] = f"{got[0]} ({got[1]}: {why[:150]})"


@lru_cache(maxsize=64)
def _load(path: str, mtime: float, doc: int, units: str = "", units_mtime: float = 0.0) -> tuple:
    """All facts of one report in printed order, each with its word counts."""
    rows = _facts_con(path).execute(
        f"SELECT {COLS} FROM ar_facts WHERE doc_id=? ORDER BY page,rowid", (doc,)).fetchall()
    out = []
    names = COLS.split(",")
    for r in rows:
        f = dict(zip(names, r))
        # the item name counts twice: it says what the line is, the quote only what stands near it
        words = Counter(_tokens(f["item"]) * 2 + _tokens(f["category"]) + _tokens(f["quote"]))
        out.append((f, words, sum(words.values())))
    _unit_notes([r[0] for r in out])
    if units:
        _settle([r[0] for r in out], units, doc)
    return tuple(out)


def _unit_notes(facts: list[dict]) -> None:
    """Mark doubtful units. The unit stays as printed: nothing is converted."""
    printed: dict = {}
    signs = ar_units.rupee_signs({f["unit"] for f in facts})
    for f in facts:
        figure = str(f["value_raw"] or "").strip()
        scale = re.search(SCALE, str(f["unit"] or ""), re.I)
        if scale and f["page"] is not None and len(re.sub(r"\D", "", figure)) >= 5:
            word = scale.group(1).lower().replace("'000", "thousand").replace("lac", "lakh")
            word = {"cr": "crore", "mn": "million"}.get(word, word)
            printed.setdefault(figure, []).append((word, f))
        if f["unit"] and ar_units.true_glyph(f["unit"], signs):
            f["unit_note"] = GLYPH_NOTE
    for rows in printed.values():
        for word, f in rows:
            line = ar_units.words(f["item"])  # an equal figure on an unrelated line is chance
            other = next((o for w, o in rows
                          if w != word and o["page"] != f["page"] and line & ar_units.words(o["item"])), None)
            if other:
                f["unit_note"] = (f"the same figure is printed on page {other['page']} with unit "
                                  f"{other['unit']!r}: the units contradict, check the page")


def _facts(doc: int) -> tuple:
    path, units = _facts_path(), _units_path()
    if units.is_file():
        return _load(str(path), _stamp(path), doc, str(units), _stamp(units))
    return _load(str(path), _stamp(path), doc)


def _terms(words, any_of, company: dict) -> tuple[list[str], list[str]]:
    """(ranking terms, words dropped because they are the company's own name)."""
    given = []
    for v in (words, any_of):
        if v is None:
            continue
        for entry in (v if isinstance(v, (list, tuple)) else [v]):
            if not isinstance(entry, (str, list, tuple)):
                raise ValueError("words and any_of must be text or lists of text")
            given += _query_tokens(" ".join(entry) if not isinstance(entry, str) else entry)
    own = set(_tokens(" ".join([company["company"], *company.get("former_names", {})]))) - STOPWORDS
    terms = list(dict.fromkeys(t for t in given if t not in STOPWORDS))
    kept = [t for t in terms if t not in own]
    if not kept:
        kept = terms  # only the name was given: better to search it than nothing
    if not kept:
        raise ValueError("give words to search for")
    return kept, [t for t in terms if t not in kept]


def _phrases(words, any_of, terms: list[str]) -> list[set]:
    """Each asked entry as a set of words, to compare with a row's label."""
    out = []
    for v in (words, any_of):
        for entry in ([] if v is None else v if isinstance(v, (list, tuple)) else [v]):
            got = set(_query_tokens(entry if isinstance(entry, str) else " ".join(entry))) & set(terms)
            if got:
                out.append(got)
    return out


def _content(item) -> set:
    return {t for t in _tokens(item) if t not in GENERIC and not re.fullmatch(r"(?:fy)?\d+", t)}


def _label(f: dict, phrases: list[set]) -> tuple[int, float]:
    """(0 when the row's own label holds an asked entry, minus the share of the label that was asked).

    A topic without a figure, a segment line and a related-party line never go ahead."""
    words = set(_tokens(f["item"]))
    content = _content(f["item"])
    held = [p for p in phrases if p <= words]
    if (not held or not content or ar_check.is_yes_no_fact(f["value"], f["value_raw"])
            or re.search(r"segment|related.?part", str(f["category"] or ""), re.I)):
        return 1, 0.0
    share = len(content & set().union(*held)) / len(content)
    return (0, -share) if share >= 0.5 else (1, 0.0)


def _sections(rows: list, ids, size: int) -> dict:
    """Where the matching rows stand, by the reader's section name."""
    count = Counter(str(rows[i][0]["category"] or "not given")[:60] for i in ids)
    out = dict(count.most_common(size))
    rest = sum(count.values()) - sum(out.values())
    if rest:
        out["other sections"] = rest
    return out


def _period(text) -> str:
    """"FY25", "FY 2024-25" and "as on March 31, 2025" are one period; a quarter or half stays apart."""
    s = str(text or "").lower()
    m = re.search(r"(?:20)?\d\d\s*[-–]\s*((?:20)?\d\d)\b", s) or re.search(r"fy\s*'?((?:20)?\d\d)\b", s) \
        or re.search(r"\b(20\d\d)\b", s)
    if not m:
        return s.strip(" -")
    part = re.search(r"q[1-4]|h[12]|9m|nine|quarter|half", s)
    return f"{int(m.group(1)) % 100}{part.group(0) if part else ''}"


def _also(rows: list, shown: set, primary: set, terms: list[str], size: int = 3) -> list[dict]:
    """Another line of this report for the same words and period with another figure: a total beside a part."""
    def key(f):
        return (_period(f["period"]), str(f["unit"] or "").strip().lower(), str(f["basis"] or "").strip(" -").lower())

    asked, found, seen = set(terms), [], set()
    # notes hang on the line that answers, not on every row that shares its page
    mine = [(rows[i][0], _content(rows[i][0]["item"])) for i in sorted(primary)]
    figures = {(key(rows[i][0])[0], rows[i][0]["value"]) for i in shown}
    for f, _w, _n in rows:
        other = _content(f["item"])
        if f["value"] is None or not other & asked or ar_check.is_yes_no_fact(f["value"], f["value_raw"]):
            continue
        period, unit, basis = key(f)
        if not period or (period, f["value"]) in figures or (period, f["value"]) in seen:
            continue
        for g, content in mine:
            p, u, b = key(g)
            # the other label is the shown one, or the shown one less one word (the total of a part)
            if (g["value"] is not None and content & asked and p == period and u == unit
                    and (not b or not basis or b == basis) and other <= content and len(content - other) <= 1):
                seen.add((period, f["value"]))
                view = _view(f)
                found.append((len(other), f["page"] or 0, {
                    "page": f["page"], "label": view["item"], "value": view["value"], "unit": view["unit"],
                    "period": view["period"], "basis": view["basis"],
                    **{k: view[k] for k in ("unit_note", "unit_settled") if k in view}}))
                break
    return [v for _n, _p, v in sorted(found, key=lambda x: x[:2])[:size]]


def _bm25(rows: list, terms: list[str], compounds: list[Counter] | None = None) -> list[tuple[float, int, int]]:
    """[(score, matched terms, row number)] for rows holding at least one term, best first."""
    n = len(rows)
    if not n:
        return []
    avg = sum(r[2] for r in rows) / n or 1

    def _tf(idx: int, t: str) -> int:
        if compounds is not None and _is_compound(t):
            return compounds[idx].get(t, 0)
        return rows[idx][1].get(t, 0)

    df = {t: sum(1 for i in range(n) if _tf(i, t)) for t in terms}
    idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
    out = []
    for i, (_f, _words, size) in enumerate(rows):
        score, hit = 0.0, 0
        for t in terms:
            tf = _tf(i, t)
            if tf:
                hit += 1
                score += idf[t] * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * size / avg))
        if hit:
            out.append((score, hit, i))
    out.sort(key=lambda x: (-x[0], x[2]))
    return out


def _given(v) -> str:
    s = "" if v is None else str(v).strip()
    return s if s and s != "-" else NOT_GIVEN


def _view(f: dict) -> dict:
    quote = f["quote"] or ""
    out = {}
    if ar_check.is_yes_no_fact(f["value"], f["value_raw"]):
        out["topic"] = f["item"]
    else:
        out = {"item": f["item"], "value": _given(f["value_raw"] if f["value_raw"] not in (None, "") else f["value"]),
               "unit": _given(f["unit"]), "period": _given(f["period"]), "basis": _given(f["basis"])}
    out["quote"] = quote or "no quote stored"
    if ar_check.quote_has_negation(quote):
        out["quote_has_negation"] = True
    out["value_check"] = _given(f["value_check"])
    if "value" in out and f.get("unit_note"):
        out["unit_note"] = f["unit_note"]
    if "value" in out and f.get("unit_settled"):
        out["unit_settled"] = f["unit_settled"]
    return out


def _closest(rows: list, terms: list[str], size: int = 12) -> list[str]:
    """Item names of the report nearest in spelling to the asked words."""
    vocab = {w for r in rows for w in r[1]}
    near = set()
    for t in terms:
        near.update(difflib.get_close_matches(t, vocab, n=4, cutoff=0.7))
        near.update(w for w in vocab if len(t) >= 4 and (w.startswith(t[:4])))
    names = Counter()
    for f, _w, _n in rows:
        hit = len(near.intersection(_tokens(f["item"])))
        if hit:
            names[f["item"]] = hit
    return [n[:120] for n, _ in names.most_common(size)]


def _missing_year_note(why: dict) -> dict:
    return {"years_without_report": {f"FY{y}": v for y, v in why.items()}} if why else {}


# ---------------------------------------------------------------- tools
def find_company(st, text=None, as_of=None, offset=0, limit=8):
    if not isinstance(text, str) or not text.strip():
        return _refused("text must be a company name, symbol or ISIN")
    start = _int(offset, "offset", 0, 0, 10 ** 9)
    size = _int(limit, "limit", 8, 1, 8)
    page, total, single = _candidates(st, text.strip(), as_of or _today(), start, size)
    out = {"found": bool(page), "candidates": page, "candidates_total": total, "candidates_shown": len(page),
           "offset": start, "confirmation_required": bool(page) and not single}
    if start + len(page) < total:
        out["how"] = f"call find_company with offset={start + len(page)}"
    if not page:
        out["message"] = "not found: no company matches"
    return out


def _late_note(st, company: dict, fy: int, doc: int, cut: str) -> dict:
    """The warning stored on the report this one replaced 9+ months after it."""
    marks = ",".join("?" * len(company["isins"]))
    r = st.side.execute(
        f"SELECT doc_id,why_not FROM company_year WHERE isin IN ({marks}) AND fiscal_year=? AND why_not LIKE ? "
        f"AND substr(valid_to,1,10)<=?",
        (*company["isins"], fy, f"%by later filing, doc {doc} (9+ months%", cut)).fetchone()
    return {"report_note": f"doc {r[0]} was {r[1]}"} if r else {}


def _unread(st, doc: int) -> dict:
    info = _doc_info(st, doc)
    return {k: info[k] for k in UNREAD if info.get(k)}


def list_reports(st, company=None, as_of=None):
    cut = as_of or _today()
    c, refusal = _company(st, company, cut)
    if refusal:
        return refusal
    docs, why = _reports(st, c, cut)
    reports = [{"year": f"FY{y}", **_doc_info(st, d), **_late_note(st, c, y, d, cut)}
               for y, d in sorted(docs.items(), reverse=True)]
    return {"found": bool(reports), **_brief(c), "year_means": "FY2025 = year ending in 2025", "reports": reports,
            **_missing_year_note(dict(sorted(why.items(), reverse=True)))}


def search_report(st, company=None, year=None, words=None, any_of=None, as_of=None, years=None, offset=0, limit=8,
                  rows_per_page=6):
    cut = as_of or _today()
    c, refusal = _company(st, company, cut)
    if refusal:
        return refusal
    asked = _years(year, years)
    if not asked:
        return _refused("give year or years, for example year=2025; list_reports shows the years held")
    start = _int(offset, "offset", 0, 0, 10 ** 9)
    size = _int(limit, "limit", 8, 1, 30)
    per_page = _int(rows_per_page, "rows_per_page", 6, 1, 40)
    terms, dropped = _terms(words, any_of, c)
    docs, why = _reports(st, c, cut, asked)
    head = {**_brief(c), "searched": {f"FY{y}": docs[y] for y in docs}, "words_used": terms, **_missing_year_note(why)}
    if dropped:
        head["company_name_words_ignored"] = dropped
    unread = {f"FY{y}": u for y, d in docs.items() if (u := _unread(st, d))}
    if unread:
        head["unread_pages"] = unread
    rows, where = [], []
    for fy, doc in sorted(docs.items(), reverse=True):
        for r in _facts(doc):
            rows.append(r)
            where.append((fy, doc))
    if not rows:
        out = {"found": False, **head, "message": "no facts read for these years" if docs else "no report to search"}
        if docs:
            out["how"] = "call report_text to search the PDF text directly"
        return out
    has_compound = any(_is_compound(t) for t in terms)
    compounds = [_row_compounds(r[0]) for r in rows] if has_compound else None
    ranked = _bm25(rows, terms, compounds)
    absent = [t for t in terms if not any(
        (t in compounds[i] if (compounds is not None and _is_compound(t)) else t in rows[i][1])
        for _s, _h, i in ranked)]
    if absent:
        head["words_with_no_hit"] = absent
    if not ranked:
        return {"found": False, **head, "message": "zero hits: the reader's lines hold none of these words; "
                "try other words", "closest_item_names": _closest(rows, terms),
                "facts_searched": len(rows),
                "how": "call report_text to search the PDF text directly"}
    phrases = _phrases(words, any_of, terms)
    label = {i: _label(rows[i][0], phrases) for _s, _h, i in ranked}
    pages: dict = {}
    for score, _hit, i in ranked:
        fy, doc = where[i]
        pages.setdefault((fy, doc, rows[i][0]["page"]), []).append((score, i))
    order = sorted(pages, key=lambda k: -(pages[k][0][0] + 0.3 * sum(s for s, _ in pages[k][1:3])))
    # one page goes first: the one whose row is labelled most nearly as asked; the rest keep their order
    lead = min((k for k in order if min(label[i] for _s, i in pages[k])[0] == 0),
               key=lambda k: min(label[i] for _s, i in pages[k]), default=None)
    if lead:
        order.remove(lead)
        order.insert(0, lead)
    out = {"found": True, **head, "pages_total": len(order), "offset": start, "hits": []}
    if any(ar_check.is_yes_no_fact(rows[i][0]["value"], rows[i][0]["value_raw"]) for _s, _h, i in ranked):
        out["topic_note"] = ar_check.TOPIC_NOTE
    shown: dict = {}
    for key in order[start:start + size]:
        fy, doc, page = key
        ids = sorted(i for _s, i in sorted(pages[key], key=lambda x: label[x[1]])[:per_page])
        seen, views = set(), []
        for i in ids:
            v = _view(rows[i][0])
            mark = json.dumps(v, sort_keys=True)
            if mark not in seen:
                seen.add(mark)
                views.append(v)
        hit = {"year": f"FY{fy}", "page": page, "rows": views}
        if len(pages[key]) > per_page:
            hit["more_rows_matching_on_page"] = len(pages[key]) - per_page
        out["hits"].append(hit)
        shown.setdefault((fy, doc), set()).update(ids)
        if _jlen(out) > MAX_CHARS - 1500:
            out["hits"].pop()
            if not out["hits"]:  # one page alone is too long: keep as many of its rows as fit
                out["hits"].append(hit)
                total = len(views)
                while len(views) > 1 and _jlen(out) > MAX_CHARS - 1500:
                    views.pop()
                hit["rows_cut_for_size"] = total - len(views)
            else:
                shown[(fy, doc)].difference_update(ids)
            break
    out["pages_shown"] = len(out["hits"])
    nxt = start + len(out["hits"])
    how = []
    if any(h.get("rows_cut_for_size") for h in out["hits"]):
        how.append("call read_page for the rows cut from a page")
    if nxt < len(order):
        how.append(f"call search_report with offset={nxt}; read_page gives every fact of one page")
    if any(u.get("pages_skipped_as_repeats") for u in unread.values()):
        how.append("some pages were skipped as repeats: call report_text to search the full PDF text")
    if how:
        out["how"] = "; ".join(how)
    rows_shown = sum(len(h["rows"]) for h in out["hits"])
    if rows_shown < len(ranked):
        out["rows_matching"], out["rows_shown"] = len(ranked), rows_shown
        out["matching_by_report"] = {f"FY{y}": n for y, n in
                                     sorted(Counter(where[i][0] for _s, _h, i in ranked).items(), reverse=True)}
        out["matching_by_section"] = _sections(rows, (i for _s, _h, i in ranked), 6)
    also = []
    for (fy, doc), ids in shown.items():
        mine = [i for i in range(len(rows)) if where[i] == (fy, doc)]
        local = {mine.index(i) for i in ids}
        first = {mine.index(i) for i in ids if lead == (fy, doc, rows[i][0]["page"])
                 and label[i] == min(label[j] for _s, j in pages[lead])}
        also += [{"year": f"FY{fy}", **a} for a in _also([rows[i] for i in mine], local, first, terms)]
    for a in also[:4]:
        out.setdefault("also_printed", []).append(a)
        if _jlen(out) > MAX_CHARS:
            out["also_printed"].pop()
            break
    return out


def _drive_path(doc: int) -> str:
    path = _path("AR_LOCATIONS_DB", LOCATIONS)
    if path.is_file():
        con = connect_ro(path, timeout_s=15)
        try:
            r = con.execute("SELECT drive_path FROM doc_location WHERE source_table='corporate_documents' "
                            "AND doc_id=?", (doc,)).fetchone()
        finally:
            con.close()
        if r and r[0]:
            return r[0]
    return "no Drive path recorded"


def read_page(st, company=None, year=None, page=None, pages=None, as_of=None, offset=0):
    cut = as_of or _today()
    c, refusal = _company(st, company, cut)
    if refusal:
        return refusal
    asked = _years(year)
    if not asked or len(asked) != 1:
        return _refused("give one year")
    start = _int(offset, "offset", 0, 0, 10 ** 9)
    wanted = pages if pages is not None else page
    wanted = wanted if isinstance(wanted, list) else [wanted]
    wanted = sorted({_int(p, "page", None, 1, 100000) for p in wanted if p is not None})
    if not wanted or len(wanted) > 10:
        return _refused("give page, or pages as a list of at most 10")
    docs, why = _reports(st, c, cut, asked)
    if not docs:
        return {"found": False, **_brief(c), **_missing_year_note(why), "message": "no report to read"}
    doc = docs[asked[0]]
    rows = [r[0] for r in _facts(doc)]
    here = [f for f in rows if f["page"] in wanted]
    held = sorted({f["page"] for f in rows if f["page"] is not None})
    near = {}
    for name, p in (("page_before", max((p for p in held if p < wanted[0]), default=None)),
                    ("page_after", min((p for p in held if p > wanted[-1]), default=None))):
        if p is not None:
            items = [f["item"] for f in rows if f["page"] == p]
            near[name] = {"page": p, "facts": len(items), "items": [i[:80] for i in items[:5]]}
    out = {"found": bool(here), **_brief(c), "year": f"FY{asked[0]}", "doc_id": doc, "note": EXTRACT_NOTE,
           "pdf_on_drive": _drive_path(doc), "asked_pages": wanted, **_unread(st, doc), **near}
    status = {}
    for p in wanted:
        if any(f["page"] == p for f in here):
            continue
        ref = st.facts.execute("SELECT ref_doc_id FROM ar_skipped_pages WHERE doc_id=? AND page=?",
                               (doc, p)).fetchone()
        status[str(p)] = (f"not read here: repeats a page of doc {ref[0]}" if ref else
                          "no fact extracted from this page; that does not mean the page is empty")
    if status:
        out["pages_without_facts"] = status
    if any(ar_check.is_yes_no_fact(f["value"], f["value_raw"]) for f in here):
        out["topic_note"] = ar_check.TOPIC_NOTE
    out["facts_total"], out["offset"], out["facts"] = len(here), start, []
    for f in here[start:]:
        out["facts"].append({"page": f["page"], **_view(f)})
        if len(out["facts"]) > 1 and _jlen(out) > MAX_CHARS - 200:
            out["facts"].pop()
            break
    out["facts_shown"] = len(out["facts"])
    how_parts = []
    if start + len(out["facts"]) < len(here):
        how_parts.append(f"call read_page with offset={start + len(out['facts'])}")
    if not here:
        pg_arg = json.dumps(wanted)
        if any("repeats a page" in v for v in status.values()):
            how_parts.append(f"call report_text with pages={pg_arg} for the PDF text of skipped pages")
        else:
            how_parts.append(f"call report_text with pages={pg_arg} for the PDF text")
    elif out.get("pages_skipped_as_repeats"):
        how_parts.append("some pages were skipped as repeats: call report_text to search the full PDF text")
    if how_parts:
        out["how"] = "; ".join(how_parts)
    return out


def follow_item(st, company=None, words=None, years=None, as_of=None, any_of=None, per_year=4):
    cut = as_of or _today()
    c, refusal = _company(st, company, cut)
    if refusal:
        return refusal
    terms, dropped = _terms(words, any_of, c)
    # words must all stand in a line; any_of are alternatives, one of which must
    must = set(_terms(words, None, c)[0]) if words else set()
    either = set(_terms(None, any_of, c)[0]) if any_of else set()
    phrases = _phrases(words, any_of, terms)
    asked = _years(years=years)
    if asked == []:
        return _refused("years is empty: leave it out for every year, or name the years")
    docs, why = _reports(st, c, cut, asked)
    keep = _int(per_year, "per_year", 4, 1, 20)
    found = []
    has_compound = any(_is_compound(t) for t in terms)
    for fy, doc in sorted(docs.items()):
        # the basis is searchable here: "consolidated" is often said only there
        rows = [(f, w + Counter(_tokens(f["basis"])), n) for f, w, n in _facts(doc)]
        compounds = [_row_compounds(r[0], include_basis=True) for r in rows] if has_compound else None
        ranked = _bm25(rows, terms, compounds)
        if compounds is not None:
            full = [i for _s, _h, i in ranked
                    if must <= (rows[i][1].keys() | compounds[i].keys())
                    and (not either or either & (rows[i][1].keys() | compounds[i].keys()))]
        else:
            full = [i for _s, _h, i in ranked
                    if must <= rows[i][1].keys() and (not either or either & rows[i][1].keys())]
        full.sort(key=lambda i: _label(rows[i][0], phrases))  # stable: BM25 order among equals
        found.append((fy, doc, rows, ranked, full))
    has_skips = any(_unread(st, doc).get("pages_skipped_as_repeats") for _fy, doc, *_ in found)
    while True:
        blocks = []
        for fy, doc, rows, _ranked, full in found:
            block = {"year": f"FY{fy}", "doc_id": doc}
            if full:
                block["lines_matching"] = len(full)
                block["lines"] = [{"page": rows[i][0]["page"], **_view(rows[i][0])} for i in full[:keep]]
                if len(full) > keep:
                    block["lines_shown"] = keep
                    block["matching_by_section"] = _sections(rows, full, 4)
                also = _also(rows, set(full[:keep]), set(full[:1]), terms)
                if also:
                    block["also_printed"] = also
            else:
                block["no_line"] = ("no facts read for this year" if not rows else
                                    "no extracted line holds these words")
                if rows:
                    block["closest_item_names"] = _closest(rows, terms, 4)
            blocks.append(block)
        out = {"found": any(b.get("lines") for b in blocks), **_brief(c), "words_used": terms,
               "note": "lines as extracted; no change is computed", "years": blocks, **_missing_year_note(why)}
        if dropped:
            out["company_name_words_ignored"] = dropped
        how_parts = []
        if any(len(full) > keep for *_x, full in found):
            how_parts.append("more lines: raise per_year, or ask fewer years, or use search_report")
        if any("no_line" in b for b in blocks):
            how_parts.append("no line in some years: call report_text to search the PDF text directly")
        if has_skips:
            how_parts.append("some pages were skipped as repeats: call report_text to search the full PDF text")
        if how_parts:
            out["how"] = "; ".join(how_parts)
        if _jlen(out) <= MAX_CHARS:
            return out
        if keep > 1:
            keep -= 1
        elif any("matching_by_section" in b or "also_printed" in b for b in blocks):
            for b in blocks:
                b.pop("matching_by_section", None)
                b.pop("also_printed", None)
            if _jlen(out) <= MAX_CHARS:
                return out
            return _refused("reply exceeds size limit, ask fewer years")
        else:
            return _refused("reply exceeds size limit, ask fewer years")


# ---------------------------------------------------------------- report_text (verbatim PDF text)
def report_text(st, company=None, year=None, words=None, any_of=None, pages=None, as_of=None, offset=0, limit=6):
    cut = as_of or _today()
    c, refusal = _company(st, company, cut)
    if refusal:
        return refusal
    asked = _years(year)
    if not asked or len(asked) != 1:
        return _refused("give one year, for example year=2025")
    start = _int(offset, "offset", 0, 0, 10 ** 9)
    size = _int(limit, "limit", 6, 1, 12)
    has_pages = pages is not None
    has_query = words is not None or any_of is not None
    if has_pages == has_query:
        return _refused("give either words/any_of to search or pages (max 3) to read, not both or neither")
    if has_pages:
        raw_pages = pages if isinstance(pages, list) else [pages]
        wanted = sorted({_int(p, "page", None, 1, 100000) for p in raw_pages})
        if not wanted or len(wanted) > 3:
            return _refused("pages must be 1 to 3 page numbers")
    else:
        must_entries = ar_text._rt_entries(words)
        any_entries = ar_text._rt_entries(any_of)
        if not ar_text._term_lists(must_entries + any_entries):
            return _refused("give words or any_of to search for")

    docs, why = _reports(st, c, cut, asked)
    if not docs:
        return {"found": False, **_brief(c), **_missing_year_note(why), "message": "no report to read"}
    doc = docs[asked[0]]
    info = _doc_info(st, doc)
    drive_path = _drive_path(doc)
    try:
        page_texts = ar_text.pages(doc)
    except ar_text.TextFetchError as exc:
        return {"found": False, "refused": True, "fetch_failed": True,
                "message": f"report text unavailable: {exc}"[:2000],
                **_brief(c), "year": f"FY{asked[0]}", "doc_id": doc, "pdf_on_drive": drive_path}

    no_text = [i + 1 for i, t in enumerate(page_texts) if len(re.sub(r"\s+", "", t)) < 20]
    head = {
        **_brief(c), "year": f"FY{asked[0]}", "doc_id": doc, "filed": info["filed"],
        "pdf_on_drive": drive_path, "total_pages": len(page_texts),
        "pages_without_text": no_text[:40],
        "note": "verbatim text layer of the PDF, including pages the reader skipped",
    }
    if len(no_text) > 40:
        head["pages_without_text_total"] = len(no_text)
    if no_text:
        head["pages_without_text_note"] = (
            "these pages have no searchable text layer (scanned or blank); silence is no proof")
    if has_pages:
        return ar_text.read_pages(page_texts, wanted, head, offset=start, max_chars=MAX_CHARS)
    return ar_text.search_pages(page_texts, must_entries, any_entries, head,
                              offset=start, limit=size, max_chars=MAX_CHARS, jlen=_jlen)


# ---------------------------------------------------------------- CLI (call_ask pattern)
ARGS = {
    "find_company": ("text", "as_of", "offset", "limit"),
    "list_reports": ("company", "as_of"),
    "search_report": ("company", "year", "years", "words", "any_of", "as_of", "offset", "limit", "rows_per_page"),
    "read_page": ("company", "year", "page", "pages", "as_of", "offset"),
    "follow_item": ("company", "words", "any_of", "years", "as_of", "per_year"),
    "report_text": ("company", "year", "words", "any_of", "pages", "as_of", "offset", "limit"),
}


def dispatch(tool: str, args: dict) -> dict:
    if tool not in TOOLS:
        return _refused("unknown tool")
    unknown = sorted(set(args) - set(ARGS[tool]))
    if unknown:
        return _refused(f"unknown argument {', '.join(unknown)}; {tool} takes {', '.join(ARGS[tool])}")
    args = dict(args)
    args["as_of"] = _date(args.get("as_of"), "as_of")
    st = _Stores()
    try:
        out = globals()[tool](st, **args)
        if args["as_of"] and not out.get("refused"):
            out["as_of"] = args["as_of"]
        if _side_path().stat().st_mtime < _stamp(_facts_path()) and not out.get("refused"):
            out["store_note"] = ar_check.STALE
        return out
    finally:
        st.close()


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

    def emit(out, code):
        print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
        return code

    if not argv or argv[0] not in TOOLS:
        return emit({"error": "usage: python -m reality_engine.scripts.ar_ask TOOL '{json}' | - | @file; TOOLS: "
                     + ", ".join(TOOLS)}, 2)
    try:
        raw = argv[1] if len(argv) > 1 else "{}"
        if raw.strip() == "-":
            raw = sys.stdin.buffer.read().decode("utf-8-sig")
        elif raw.strip().startswith("@"):
            raw = Path(raw.strip()[1:]).read_text(encoding="utf-8-sig")
        args = json.loads(raw if raw.strip() else "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
        out = dispatch(argv[0], args)
        return emit(out, 2 if out.get("invalid_input") else 0)
    except ValueError as e:
        return emit({"found": False, "refused": True, "error": str(e)[:2000]}, 2)
    except (sqlite3.Error, OSError) as e:
        return emit({"found": False, "error": f"database error: {e}"[:2000]}, 1)


if __name__ == "__main__":
    sys.exit(main())
