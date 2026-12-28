"""Settle the scale of annual-report units whose rupee sign was misread (docs/AR_ASK.md, "Units").

Builds a side database from ``ar_facts.db`` (read only) and ``results_xbrl.db``; ``ar_ask`` shows the
result beside the printed unit. Nothing is converted and ``ar_facts.db`` is never changed.

    python -B -m reality_engine.scripts.ar_units count    # unit strings per report (resumable)
    python -B -m reality_engine.scripts.ar_units settle   # evidence per unit (resumable)
    python -B -m reality_engine.scripts.ar_units summary
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import time
from collections import Counter, defaultdict
from multiprocessing import Pool
from pathlib import Path

from reality_engine import config
from reality_engine.db.readonly import connect_ro

OUT = "D:/RealityEngine/controller/command/ar_side/ar_units_v1.db"
VERSION = "6"

SCALE_WORD = r"(?:hundred|thousand|'000s?|lakh|lac|crore|cr|million|mn|billion)s?"
NAMES = {"hundred": "hundred", "thousand": "thousand", "'000": "thousand", "lakh": "lakh", "lac": "lakh",
         "crore": "crore", "cr": "crore", "million": "million", "mn": "million", "billion": "billion"}
FACTOR = {"": 1.0, "hundred": 1e2, "thousand": 1e3, "lakh": 1e5, "million": 1e6, "crore": 1e7, "billion": 1e9}

# signs a bad font makes of the rupee sign, standing before a scale word ("H crores", "` in lakhs")
_LEAD = r"(?:(?:amounts?|amt|figures|all amounts|indian|in)\.?\s+)*"
SCALED = re.compile(
    r"^[\s(\[]*" + _LEAD + r"(?P<g>`|¹|†|৶|[!\"?~=]|(?![aA])[A-Za-zìर])(?:[^A-Za-z0-9]|(?=in\b))*"
    r"(?:in\b[^A-Za-z0-9']*)?(?P<s>" + SCALE_WORD + r")(?![A-Za-z])[^A-Za-z0-9]*$", re.I)
# a sign alone ("H", "Amount in K", "K per share"); any letter here, true_glyph decides
BARE = re.compile(r"^\s*(?P<lead>(?i:(?:(?:amounts?|amt|figures)\.?\s*)?(?:in\s+)?))[(\[\s]*(?P<g>`|¹|र|(?![xX])[A-Za-zì])"
                  r"[)\]\s.:\-]*(?P<share>(?:(?:/|per)\s*(?:equity\s+)?share\s*)?)$")
# signs that are a rupee on their own; another letter must be seen as one elsewhere in the report
ALWAYS = "`¹HJK"
CLEAR = re.compile(
    r"^[\s(\[]*(?:(?:amounts?|figures)\s+)?(?:in\s+)?"
    r"(?:(?P<cur>rs|inr|₹|rupees|indian rupees|indian ₹)\.?[\s(]*(?:in\b[\s.]*)?[‘']?)?"
    r"(?P<s>" + SCALE_WORD + r")?[\s).\]]*$", re.I)
ANY_SCALE = re.compile(r"(?<![A-Za-z])(" + SCALE_WORD + r")(?![A-Za-z])", re.I)
PER_SHARE = re.compile(r"\beps\b|earnings?\b.{0,40}?per\s+(?:equity\s+)?share|(?:book|face) value per|value per (?:equity )?share"
                       r"|dividend per\s+(?:equity\s+)?share|price per\s+(?:equity\s+)?share", re.I)
# says a total, a capital or a count: not itself a rate per share
NOT_A_RATE = re.compile(r"capital|amounting|amount of|total|paid|payment|payout|aggregat|authori|issued|subscri|shares of"
                        r"|comput|numerator|weighted", re.I)
# other rates, and share lines that may be a rate or a total: left unjudged
PER_OTHER = re.compile(r"\bper\s+(?:equity\s+)?(?:mt|tonne|ton|day|kg|kl|unit|km|sq|month|hour|litre|meter|metre|boe|gj|share)\b"
                       r"|/\s*share\b|\beach\b", re.I)

# line of the report -> concepts of the filed result (both years, both bases)
CONCEPTS = (
    (r"revenue from operations", ("RevenueFromOperations",)),
    (r"^total (?:income|revenue)\b", ("Income",)),
    (r"profit before tax", ("ProfitBeforeTax",)),
    (r"profit (?:after tax|for the (?:year|period))|^net profit", ("ProfitLossForPeriod", "ProfitLossForThePeriod")),
    (r"^total assets", ("Assets",)),
    (r"^total equity\b|^net worth", ("Equity", "EquityAttributableToOwnersOfParent")),
    (r"employee benefits? expense", ("EmployeeBenefitExpense", "EmployeeBenefitExpenses", "EmployeesCost")),
    (r"^finance costs?\b", ("FinanceCosts",)),
    (r"^depreciation", ("DepreciationDepletionAndAmortisationExpense", "DepreciationAndAmortisationExpense")),
    (r"^other income", ("OtherIncome",)),
    (r"^total expenses", ("Expenses",)),
    (r"(?:equity )?share capital", ("PaidUpValueOfEquityShareCapital", "EquityShareCapital")),
)
EPS = ("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
       "BasicEarningsPerShareAfterExtraordinaryItems", "BasicEarningsPerShareBeforeExtraordinaryItems",
       "BasicEarningsLossPerShareFromContinuingOperations")
CONCEPTS = tuple((re.compile(p, re.I), c) for p, c in CONCEPTS)


def scale_name(word: str) -> str:
    w = word.lower()
    w = w[:-1] if w.endswith("s") else w
    return NAMES.get(w, NAMES.get(word.lower(), ""))


def classify(unit) -> tuple[str, str, str] | None:
    """(form, sign, scale) for a unit that may hold a misread rupee sign. Forms: 'scaled' ("H crores"),
    'ratio' (after a slash, "MT / H crores"), 'named' ("H/share", "Amount in K") and 'bare' ("H")."""
    u = str(unit or "").strip()
    if not u or len(u) > 40:
        return None
    m = SCALED.match(u)
    if m:
        return "scaled", m["g"], scale_name(m["s"])
    if "/" in u:
        m = SCALED.match(u.rsplit("/", 1)[1])
        if m:
            return "ratio", m["g"], scale_name(m["s"])
    m = BARE.match(u)
    if m:
        return "named" if m["lead"].strip() or m["share"] else "bare", m["g"], ""
    return None


def rupee_signs(units) -> set:
    """Signs this report writes before a scale word: its own rupee signs."""
    return {k[1] for k in map(classify, units) if k and k[0] in ("scaled", "ratio")}


def true_glyph(unit, signs: set) -> tuple[str, str, str] | None:
    """classify(), dropping a lone letter that nothing shows to be a rupee ("M", "f", "r")."""
    kind = classify(unit)
    if kind and kind[0] == "bare" and kind[1] not in ALWAYS and kind[1] not in signs:
        return None
    return kind


def clear_scale(unit) -> str | None:
    """Scale of a unit that says it plainly: "" is plain rupees; None when the unit does not say."""
    m = CLEAR.match(str(unit or "").strip())
    if not m or not (m["cur"] or m["s"]):
        return None
    return scale_name(m["s"]) if m["s"] else ""


def any_scale(unit) -> str | None:
    m = ANY_SCALE.search(str(unit or ""))
    return scale_name(m[1]) if m else None


def settled_text(scale: str) -> str:
    return f"Rs {scale}".strip()


def figure_key(value_raw) -> str:
    return re.sub(r"[^\d.]", "", str(value_raw or "")).strip(".")


# a line of another currency: the sign before its scale word says nothing about it
FOREIGN = re.compile(r"\b(?:usd|us\s?dollars?|dollars?|jpy|yen|eur|euros?|gbp|pounds?|aed|chf|sgd|aud|cad|cny|rmb|zar|lkr|bdt|thb|rub)\b"
                     r"|\bforeign currenc|\$|€|£|¥", re.I)


def row_kind(item, value_raw, unit) -> str:
    """'per_share' (plain rupees), 'per_other' (another rate or unsure: not judged) or 'amount'."""
    text = f"{item} {unit}"
    if FOREIGN.search(str(item or "")):
        return "per_other"
    number = _number(figure_key(value_raw))
    if PER_SHARE.search(str(item or "")) and not NOT_A_RATE.search(str(item or "")) and (number or 0) < 100_000:
        return "per_share"
    if PER_SHARE.search(str(item or "")) and (number or 0) >= 100_000:
        return "amount"
    return "per_other" if PER_OTHER.search(text) else "amount"


def _distinct(figure: str) -> bool:
    """A figure long and uneven enough that meeting it twice is not chance."""
    d = figure.replace(".", "").lstrip("0")
    return len(d) >= 5 and len(d.rstrip("0")) >= 3


def _number(figure: str) -> float | None:
    try:
        return float(figure)
    except ValueError:
        return None


_PLAIN = frozenset("a an and as at by for from in of on or the to with total net gross fy year amount rs".split())


# a company named in a label: two unrelated lines about one subsidiary share its name, not their meaning
ENTITY = re.compile(r"(?:\b[A-Z][\w&.'-]*\s+(?:(?:and|of|&)\s+)?){1,6}\(?(?i:limited|ltd|llp|inc)\b\)?")


def words(item) -> frozenset:
    """The words of a line's label that say which line it is; the name of a company in it does not."""
    label = ENTITY.sub(" ", str(item or ""))
    found = (w.rstrip("s") for w in re.findall(r"[a-z]+", label.lower()) if len(w) > 1 and w not in _PLAIN)
    return frozenset("revenue" if w in ("sale", "turnover") else w for w in found)


# ---------------------------------------------------------------- filed results

_XB: sqlite3.Connection | None = None


def _xbrl(isin: str, fy) -> dict:
    """{concept: {value}} of the company's filed annual figures for the year and the one before."""
    path = os.environ.get("AR_XBRL_DB") or str(config.DATA_DIR / "results_xbrl.db")
    global _XB
    if _XB is None:
        if not Path(path).is_file():
            return {}
        _XB = connect_ro(path, timeout_s=60)
    year = re.search(r"20\d\d", str(fy or ""))
    if not year or not isin:
        return {}
    y = int(year[0])
    files = [r[0] for r in _XB.execute(
        "SELECT file FROM filings WHERE isin=? AND substr(fy_end,1,4) IN (?,?) UNION "
        "SELECT f.file FROM filings f JOIN filings_isin i ON i.file=f.file "
        "WHERE i.isin=? AND substr(f.fy_end,1,4) IN (?,?)", (isin, str(y), str(y - 1), isin, str(y), str(y - 1)))]
    wanted = sorted({c for _p, cs in CONCEPTS for c in cs} | set(EPS))
    marks = ",".join("?" * len(wanted))
    out: dict = defaultdict(set)
    for file in files:
        for concept, start, end, instant, value in _XB.execute(
                f"SELECT concept,period_start,period_end,instant,value FROM facts WHERE file=? AND concept IN ({marks})",
                (file, *wanted)):
            if value is None or value == 0:
                continue
            # a year's duration or a year-end instant only: quarters would match by chance
            if start and end and int(end[:4]) * 12 + int(end[5:7]) - int(start[:4]) * 12 - int(start[5:7]) < 10:
                continue
            if instant and instant[5:7] not in ("03", "12"):
                continue
            out[concept].add(abs(float(value)))
    return out


def _xbrl_scales(item: str, figure: str, per_share: bool, filed: dict) -> set:
    """Scales at which the row's figure equals the filed figure of the same line within 1%."""
    number = _number(figure)
    if not number or len(figure.replace(".", "").strip("0")) < 3:
        return set()
    if per_share:
        if not re.search(r"\beps\b|earnings?\s*(?:/|\()?.{0,12}per\s+(?:equity\s+)?share", item, re.I) \
                or re.search(r"diluted", item, re.I) and not re.search(r"basic", item, re.I):
            return set()
        concepts, scales = EPS, [""]
    else:
        concepts = [c for p, cs in CONCEPTS if p.search(item) for c in cs]
        scales = list(FACTOR)
    values = [v for c in concepts for v in filed.get(c, ())]
    return {s for s in scales if any(abs(number * FACTOR[s] - v) <= 0.01 * v for v in values)}


# ---------------------------------------------------------------- one report

def _state(votes: dict) -> tuple[str, str | None]:
    """votes: {evidence name: {scales it allows}} -> (state, scale)."""
    votes = {k: v for k, v in votes.items() if v}
    if not votes:
        return "unknown", None
    common = set.intersection(*votes.values())
    if len(common) != 1:
        return "unknown", None
    return ("settled" if len(votes) >= 2 else "probable"), common.pop()


def judge_report(rows: list, filed: dict) -> list[tuple]:
    """rows: (page, item, value_raw, unit, quote) of one report ->
    (page, unit, kind, figure, settled, state, evidence dict, facts)."""
    seen: dict = defaultdict(list)          # figure -> [(page, scale, unit)] where the unit is plain
    printed: dict = defaultdict(list)       # figure -> [(page, scale word, unit)] for any unit with a scale
    header: dict = defaultdict(Counter)     # (page, sign) -> scales written after that sign
    signs = rupee_signs({r[3] for r in rows})
    groups: dict = defaultdict(list)
    clash_rows: dict = defaultdict(list)
    for page, item, value_raw, unit, quote in rows:
        figure = figure_key(value_raw)
        kind = classify(unit)
        if kind and kind[0] == "scaled":
            header[(page, kind[1])][kind[2]] += 1
        clear = clear_scale(unit)
        if clear is not None and _distinct(figure):
            seen[figure].append((page, clear, unit, words(item)))
        scale = any_scale(unit)
        if scale and page is not None and _distinct(figure):
            printed[figure].append((page, scale, unit, words(item)))
    for page, item, value_raw, unit, quote in rows:
        figure = figure_key(value_raw)
        kind = true_glyph(unit, signs)
        if kind and kind[0] != "ratio":
            form, sign, scale = kind
            what = row_kind(item, value_raw, unit)
            if form == "scaled" and what == "amount":
                groups[(page, unit, what, "")].append((item, figure, quote))
            elif form != "scaled" and what != "per_other":
                groups[(page, unit, what, figure)].append((item, figure, quote))
    out = []
    for (page, unit, what, figure), members in sorted(groups.items(), key=lambda x: (x[0][0] or 0, x[0][1:])):
        form, sign, scale = classify(unit)
        votes: dict = {}
        evidence: dict = {}
        if form == "scaled":
            votes["unit_words"] = {scale}
            evidence["unit_words"] = f"the unit itself says {scale}"
        elif what == "per_share":
            votes["item_words"] = {""}
            evidence["item_words"] = "a per-share amount is in rupees"
        elif what == "amount":
            heads = header.get((page, sign))
            if heads:
                votes["page_header"] = set(heads)
                evidence["page_header"] = f"p{page} also writes {sign!r} in {', '.join(sorted(heads))}"
        same: set = set()
        for item, fig, _quote in members:
            for p, s, u, other in seen.get(fig, ()):
                # a short figure must also be the same line, or it is chance
                if p != page and (len(fig.replace(".", "")) >= 7 or words(item) & other):
                    same.add(s)
                    evidence.setdefault("same_figure", f"{fig} is printed on p{p} as {u!r}")
        if same:
            votes["same_figure"] = same if what != "per_share" else same & {""} or same
        matched: set = set()
        for item, fig, _quote in members:
            got = _xbrl_scales(str(item or ""), fig, what == "per_share", filed)
            if got:
                matched |= got
                evidence.setdefault("xbrl", f"{fig} equals the filed result for {item[:50]!r} within 1%")
        if matched:
            # several lines of one page may each match: a scale that fits the printed words wins
            votes["xbrl"] = matched & votes.get("unit_words", matched) or matched
        state, got = _state(votes)
        if state == "unknown" and len({k for k, v in votes.items() if v}) >= 2:
            evidence["conflict"] = "; ".join(f"{k}: {'/'.join(sorted(settled_text(s) for s in v))}"
                                            for k, v in votes.items() if v)
        out.append((page, unit, what, figure, None if got is None else settled_text(got), state, evidence,
                    len(members)))
    out += _clashes(rows, printed, filed)
    return out


def _clashes(rows: list, printed: dict, filed: dict) -> list[tuple]:
    """The same figure with two scales (not a misread sign): settled only by the filed result."""
    bad = {f for f, seen in printed.items()
           if any(a[1] != b[1] and a[0] != b[0] and a[3] & b[3] for a in seen for b in seen)}
    if not bad:
        return []
    items = defaultdict(list)
    for page, item, value_raw, unit, _quote in rows:
        figure = figure_key(value_raw)
        if figure in bad and any_scale(unit) and not classify(unit):
            items[figure].append((page, unit, str(item or "")))
    out = []
    for figure, members in items.items():
        matched = set()
        for _p, _u, item in members:
            matched |= _xbrl_scales(item, figure, False, filed)
        scales = sorted({s for _p, s, _u, _w in printed[figure]})
        for page, unit, _item in {(p, u, "") for p, u, _i in members}:
            evidence = {"conflict": "the same figure is printed with " + " and ".join(scales)}
            settled, state = None, "unknown"
            if len(matched) == 1:
                got = next(iter(matched))
                evidence["xbrl"] = f"{figure} equals the filed result at {settled_text(got)} within 1%"
                settled = settled_text(got)
                other = next(((p, u) for p, s, u, _w in printed[figure] if s == got and p != page), None)
                state = "settled" if other else "probable"
                if other:
                    evidence["same_figure"] = f"{figure} is printed on p{other[0]} as {other[1]!r}"
            out.append((page, unit, "clash", figure, settled, state, evidence, 1))
    return out


# ---------------------------------------------------------------- the build

SCHEMA = """
CREATE TABLE IF NOT EXISTS doc_unit(doc_id INT, unit TEXT, n INT, PRIMARY KEY(doc_id, unit)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS unit(doc_id INT, page INT, unit TEXT, kind TEXT, figure TEXT, settled TEXT, state TEXT,
  evidence TEXT, n_facts INT, PRIMARY KEY(doc_id, page, unit, kind, figure));
CREATE TABLE IF NOT EXISTS doc_done(doc_id INTEGER PRIMARY KEY, version TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def _facts_path() -> str:
    return os.environ.get("AR_FACTS_DB") or str(config.DATA_DIR / "ar_facts.db")


def _meta(con, k, default=None):
    r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def count(out: sqlite3.Connection, step: int = 500_000) -> None:
    src = connect_ro(_facts_path(), timeout_s=60)
    high = src.execute("SELECT MAX(rowid) FROM ar_facts").fetchone()[0] or 0
    low = int(_meta(out, "counted_to", 0))
    start = time.time()
    while low < high:
        top = min(low + step, high)
        got = src.execute("SELECT doc_id, COALESCE(unit,''), COUNT(*) FROM ar_facts NOT INDEXED WHERE rowid>? AND rowid<=? "
                          "GROUP BY 1,2", (low, top)).fetchall()
        with out:
            out.executemany("INSERT INTO doc_unit VALUES(?,?,?) ON CONFLICT DO UPDATE SET n=n+excluded.n", got)
            out.execute("INSERT OR REPLACE INTO meta VALUES('counted_to',?)", (str(top),))
        low = top
    print(f"counted to rowid {high} in {(time.time() - start) / 60:.1f} min")


_SRC: sqlite3.Connection | None = None


def _one(doc: int):
    global _SRC
    if _SRC is None:
        _SRC = connect_ro(_facts_path(), timeout_s=120)
    rows = _SRC.execute("SELECT page,item,value_raw,unit,quote,isin,fiscal_year FROM ar_facts WHERE doc_id=?",
                        (doc,)).fetchall()
    if not rows:
        return doc, []
    filed = _xbrl(rows[0][5], rows[0][6])
    return doc, judge_report([r[:5] for r in rows], filed)


def settle(out: sqlite3.Connection, workers: int = 4, limit: int = 0) -> None:
    docs = [r[0] for r in out.execute(
        "SELECT DISTINCT doc_id FROM doc_unit WHERE doc_id NOT IN (SELECT doc_id FROM doc_done WHERE version=?) "
        "ORDER BY doc_id", (VERSION,))]
    docs = docs[:limit] if limit else docs
    start = time.time()
    with Pool(workers) as pool:
        for n, (doc, rows) in enumerate(pool.imap_unordered(_one, docs, chunksize=4), 1):
            out.execute("DELETE FROM unit WHERE doc_id=?", (doc,))
            out.executemany("INSERT OR REPLACE INTO unit VALUES(?,?,?,?,?,?,?,?,?)",
                            [(doc, r[0] if r[0] is not None else -1, r[1], r[2], r[3], r[4], r[5],
                              json.dumps(r[6], ensure_ascii=False), r[7]) for r in rows])
            out.execute("INSERT OR REPLACE INTO doc_done VALUES(?,?)", (doc, VERSION))
            if n % 200 == 0:
                out.commit()  # ssd-ok: one commit per 200 reports, so a stop loses minutes only
            if n % 2000 == 0:
                print(f"{n}/{len(docs)} reports, {(time.time() - start) / 60:.1f} min", flush=True)
    out.commit()
    print(f"settled {len(docs)} reports in {(time.time() - start) / 60:.1f} min")


def summary(out: sqlite3.Connection) -> None:
    units: Counter = Counter()
    docs: dict = defaultdict(set)
    for doc, unit, n in out.execute("SELECT doc_id,unit,n FROM doc_unit"):
        units[unit] += n
        if classify(unit):
            docs[unit].add(doc)
    glyph = {u: n for u, n in units.items() if classify(u)}
    reports = set().union(*docs.values()) if docs else set()
    print(f"unit strings {len(units)}; facts {sum(units.values())}")
    for form in ("scaled", "ratio", "named", "bare"):
        mine = {u: n for u, n in glyph.items() if classify(u)[0] == form}
        print(f"{form}: {len(mine)} unit strings, {sum(mine.values())} facts, "
              f"{len(set().union(*(docs[u] for u in mine)) if mine else set())} reports")
    print(f"glyph units: {sum(glyph.values())} facts in {len(reports)} reports")
    print("top:", "; ".join(f"{u!r} {n}" for u, n in Counter(glyph).most_common(25)))
    for r in out.execute("SELECT CASE WHEN kind='clash' THEN 'clash' ELSE 'sign' END, state, COUNT(*), SUM(n_facts), "
                         "COUNT(DISTINCT doc_id) FROM unit GROUP BY 1,2"):
        print("keys", r)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("step", choices=("count", "settle", "summary"))
    ap.add_argument("--out", default=os.environ.get("AR_UNITS_DB") or OUT)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    out = sqlite3.connect(a.out, timeout=60)
    out.execute("PRAGMA journal_mode=WAL")
    out.executescript(SCHEMA)
    if a.step == "count":
        count(out)
    elif a.step == "settle":
        settle(out, a.workers, a.limit)
    else:
        summary(out)
    out.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
