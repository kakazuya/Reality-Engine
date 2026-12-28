"""Find the pages of a presentation that answer a question, from facts, slide headings and page text. No model call.

    python -m reality_engine.scripts.deck_answer_store build --trial <folder> --out <file.db> [--decks <list.json>]
    python -m reality_engine.scripts.deck_answer_store ask --db <file.db> --sha <deck sha256> --question "..."

`build` joins every reading archive of the trial with the small model's rows for pages nobody else read. `evidence` ranks
the pages of one deck from facts and text, retaining independent hits and distinctive phrases within that deck.
It returns evidence with page numbers. It does not write the answer.
Docs: docs/DECK_READER.md.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import math
import re
import sqlite3
import sys
import zlib
from pathlib import Path

from reality_engine.scripts.deck_reader_check import check, figure_seen, figures, not_a_fact, slide_numbers
from reality_engine.scripts.subq_deck_archive import FIELDS as KEYS

FIELDS = "region metric amount unit currency period basis entity series qualifiers".split()
EXTRA = ("figure_seen", "reader_status", "uncertainty")  # what the lookup says about how a figure was read
STOP = set("""what was were is are the a an of in on for to by from did does do how much many which when with as at and or
its it company there their has have had been be than that this into per each s""".split())
SAME = [line.split("|") for line in """market capitalisation|market capitalization|market cap|mcap
profit after tax|net profit|pat|profit for the period|profit for the year
profit before tax|pbt
operating profit|ebitda|pbdit|ebidta|ebit
revenue|topline|turnover|net sales|income from operations|total income
net interest margin|nim
non performing assets|gnpa|nnpa|npa
assets under management|aum
return on equity|roe|return on net worth|ronw
return on capital employed|roce
earnings per share|eps
capital expenditure|capex
cash flow from operations|operating activities|operating cash flow
shareholding|promoters|promoter|holding pattern
borrowings|debt|loans
order book|orderbook|unexecuted orders|order backlog
volume|volumes|units sold|tonnes sold
general trade|gt
modern trade
capacity|installed capacity
employees|headcount|workforce|people
store|stores|outlets|showrooms
dividend|dividend per share|dps|payout
market share|share of market
research and development|r&d
year on year|yoy|growth
compound annual growth|cagr
basis points|bps""".splitlines()]  # names that mean the same, or stand close enough to find the page


def words(question: str) -> list[str]:
    """The question's own words, then other names of the same measure and the year-end forms of its fiscal years."""
    q = re.sub(r"\b([QH][1-4]|9M)\s*-?\s*(?=FY)", r"\1 ", question, flags=re.I)
    q = re.sub(r"\bFY\s*'?(?:20)?(\d\d)\s*[-/]\s*(?:20)?(\d\d)\b", r"FY\2", q, flags=re.I)  # FY21-22 ends in March 2022
    q = re.sub(r"\bFY\s*'?(20)?(\d\d)\b", r"FY\2", q, flags=re.I)  # "FY 24": a bare 24 would match every page holding it
    low = " " + re.sub(r"[^a-z0-9& ]+", " ", q.lower()) + " "
    out: list[str] = []
    years: list[str] = []
    for m in re.finditer(r"(?:\b([QH][1-4]|9M) )?\bFY\s*'?(?:20)?(\d\d)\b", q, re.I):
        y = m[2]
        out += [f"fy{y}", f"fy20{y}"]
        if m[1]:
            out += [f"{m[1].lower()}{f}{y}" for f in ("fy", "fy20")]  # printed as one word on many slides
        else:
            years += [f"mar {y}", f"march 20{y}", f"20{(int(y) - 1) % 100:02d} {y}"]
    out = [w for w in re.findall(r"[a-z0-9]+", q.lower()) if w not in STOP and not re.fullmatch(r"fy(20)?\d\d", w)] + out
    for group in SAME:
        if any(f" {x} " in low for x in group):
            out += [x for x in group if f" {x} " not in low]
    return list(dict.fromkeys(out + years))


_QSTOP = STOP | set("who whom whose what where when why which how many much name names tell give list does did do have has had was were is are be been being year years company ltd limited presentation slide please according basis period quarter of in on at to for from by with and or the a an as per about during over under than into".split()); _BASIS = {"consolidated", "standalone"}
_PERIOD_WORDS = set("jan feb mar apr may jun jul aug sep sept oct nov dec fy cy q1 q2 q3 q4 h1 h2 9m ytd ttm".split())
_MONTH = {"jan": "jan", "feb": "feb", "mar": "mar", "apr": "apr", "may": "may", "jun": "jun", "jul": "jul", "aug": "aug", "sep": "sep", "sept": "sep", "oct": "oct", "nov": "nov", "dec": "dec"}
_QPERIOD = re.compile(r"(?i)\b(q[1-4]|h[1-2]|9m)\s*[-/]?\s*['-]?\s*(?:fy)?\s*['-]?\s*((?:19|20)\d{2}|\d{2})\b"); _FY = re.compile(r"(?i)\bfy\s*['-]?\s*((?:19|20)\d{2}|\d{2})\b")
_FYRANGE = re.compile(r"(?i)\b(?:fy|fiscal\s+year|year)\s*((?:19|20)?\d{2})\s*[-/]\s*((?:19|20)?\d{2})\b")
_MONTHY = re.compile(r"(?i)\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s*['/-]?\s*((?:19|20)\d{2}|\d{2})\b"); _WORD = re.compile(r"[a-z0-9]+")


def _toks(s): return _WORD.findall((s or "").lower())


def _period_tokens(s):
    s = (s or "").lower().replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", "-")
    out, qs = set(), [(m.start(), m.end()) for m in _QPERIOD.finditer(s)]
    out |= {m.group(1) + "fy" + m.group(2)[-2:] for m in _QPERIOD.finditer(s)}
    out |= {"fy" + m.group(1)[-2:] for m in _FY.finditer(s) if not any(a <= m.start() < b for a, b in qs)}
    out |= {"fy" + m.group(1)[-2:] for m in _FYRANGE.finditer(s)} | {"fy" + m.group(2)[-2:] for m in _FYRANGE.finditer(s)}
    out |= {_MONTH[m.group(1)[:4] if m.group(1).startswith("sept") else m.group(1)] + m.group(2)[-2:] for m in _MONTHY.finditer(s)}
    return out


def _qinfo(question):
    raw = _toks(question); skip = _QSTOP | _BASIS | _PERIOD_WORDS
    content = [w for w in raw if w not in skip and len(w) >= 2 and not re.fullmatch(r"(?:q[1-4]|h[1-2]|9m|fy\d{2,4}|cy\d{2,4}|(?:19|20)\d{2}|\d+)", w)]
    return list(dict.fromkeys(content)), sorted(_period_tokens(question)), {w for w in raw if w in _BASIS}, list(dict.fromkeys(" ".join(content[i:i + n]) for n in (3, 2) for i in range(len(content) - n + 1)))


def _period_match(qp, ftoks): return qp in ftoks or (qp.startswith("fy") and len(qp) == 4 and ("mar" + qp[2:]) in ftoks)


def _term_matcher(terms):
    lm, sm = collections.defaultdict(list), collections.defaultdict(list)
    for t in terms:
        (lm[t[:-1] if t.endswith("s") else t] if len(t) >= 5 else sm[t]).append(t)
    ks = sorted(set(lm) | set(sm), key=len, reverse=True)
    if set(lm) & set(sm) or any(a.startswith(b) or b.startswith(a) for i, a in enumerate(ks) for b in ks[i + 1:]):
        ps = [(t, re.compile(r"(?<![a-z0-9])" + (re.escape(t[:-1] if t.endswith("s") else t) if len(t) >= 5 else re.escape(t) + r"(?![a-z0-9])"))) for t in terms]
        return lambda s: {t for t, p in ps if p.search(s)}
    if not ks:
        return lambda s: set()
    rx = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(k) + ("" if k in lm else r"(?![a-z0-9])") for k in ks) + ")")

    def match(s):
        out = set()
        for k in rx.findall(s):
            out.update(lm.get(k, ())); out.update(sm.get(k, ()))
        return out
    return match


def _fact_rows(db, sha, ids, unified, pages):
    cols = {"not_a_fact", "doubt"} if unified else {r[1] for r in db.execute("PRAGMA table_info(fact)")}
    clean = "".join(f" AND ({c} IS NULL OR {c}='')" for c in ("not_a_fact", "doubt") if c in cols)
    if not ids: return []
    marks = ",".join("?" * len(ids)); pmarks = ",".join("?" * len(pages))
    if unified:
        span = db.execute("SELECT fact_lo,fact_hi FROM deck WHERE sha256=?", (sha,)).fetchone()
        if not span or None in span: return []
        return db.execute("SELECT page,metric,period,basis,qualifiers,series,entity,region,amount,unit FROM fact "
                          f"WHERE id BETWEEN ? AND ? AND id IN ({marks}) AND page IN ({pmarks}){clean}", (*span, *ids, *pages)).fetchall()
    return db.execute("SELECT page,metric,period,basis,qualifiers,series,entity,region,heading,amount,unit FROM fact "
                      f"WHERE id IN ({marks}) AND page IN ({pmarks}){clean}", (*ids, *pages)).fetchall()


def _rerank(db, sha, question, best, slides, unified, ids, tok_cache):
    if not best: return best
    terms, periods, basis, phrases = _qinfo(question)
    ptxt = {p: ((h or "") + " " + (t or "")) for p, (h, t) in slides.items()}
    plist = tok_cache if tok_cache is not None and all(p in tok_cache for p in ptxt) else {p: _toks(t) for p, t in ptxt.items()}
    fby = collections.defaultdict(list)
    for row in _fact_rows(db, sha, ids, unified, best):
        if unified:
            page, metric, period, fb, qual, series, entity, region, amount, unit = row; head = slides.get(page, ("", ""))[0] or ""
        else:
            page, metric, period, fb, qual, series, entity, region, head, amount, unit = row
        fby[page].append((metric, period, fb, qual, series, entity, region, head, amount, unit))
    m0 = _term_matcher(terms); page_hits = {p: m0(t.lower()) for p, t in ptxt.items()}; seen = set().union(*page_hits.values()) if page_hits else set()
    terms = [t for t in terms if t in seen] or terms; matcher = _term_matcher(terms)
    df = {t: sum(1 for s in page_hits.values() if t in s) for t in terms}; tw = {t: math.log((max(1, len(ptxt)) + 1) / (df[t] + 1)) + 0.5 for t in terms}
    how_many = bool(re.search(r"\bhow many\b|\bnumber of\b", (question or "").lower())); old = {p: i for i, p in enumerate(best)}; pcache, mcache, nterms = {}, {}, max(1, len(terms))

    def match(s): r = mcache.get(s); return r if r is not None else mcache.setdefault(s, matcher(s))

    def score(p):
        tx = " " + " ".join(plist[p]) + " "; hit = page_hits[p]
        sc = sum(tw[t] for t in hit) + 1.5 * len(hit) / nterms
        ph = sum(1 for x in phrases if f" {x} " in tx); sc += 4.0 * ph + len(match((slides.get(p, ("", ""))[0] or "").lower()))
        if how_many: sc += 1.5 if any((pos := tx.find(f" {t} ")) >= 0 and any(abs(m.start() - pos) <= 80 for m in re.finditer(r"\b\d[\d,.]*\b", tx)) for t in terms) else 0
        bestf = ncombo = 0; pmatched = fseen = bseen = bmatched = False
        for metric, period, fb, qual, series, entity, region, head, amount, unit in fby.get(p, []):
            fs = " ".join(str(x or "") for x in (metric, region, entity, series, qual, head, unit)).lower(); mm = match(fs); msc = 0.0
            if mm:
                msc += len(mm) / nterms; exact = match((str(metric or "") + " " + str(unit or "")).lower())
                if exact: msc += 1.5 * len(exact) / nterms
                if exact and how_many and re.search(r"\d", str(amount or "")): msc += 2.0
            pk = " ".join(str(x or "") for x in (period, qual, series)) if periods else ""
            fpt = (pcache[pk] if pk in pcache else pcache.setdefault(pk, _period_tokens(pk))) if periods else set()
            pm = bool(periods and any(_period_match(qp, fpt) for qp in periods))
            bm = bool(basis and any(b in (set(_toks(str(fb or ""))) | set(_toks(head)) | set(plist[p])) for b in basis))
            combo = bool(periods and mm and pm and (not basis or bm))
            bestf = max(bestf, msc + (4.0 if pm else 0) + (2.5 if bm else 0) + (4.0 if combo else 0)); ncombo += combo; pmatched |= pm; fseen |= bool(fpt); bseen |= bool(str(fb or "").strip()); bmatched |= bm
        sc += bestf + 0.4 * min(3, ncombo)
        if periods and fseen and not pmatched: sc -= 1.5
        if basis and bseen and not bmatched: sc -= 1.0
        return sc

    return sorted(best, key=lambda p: (-score(p), old.get(p, 10**6), p))


def _ranked(db: sqlite3.Connection, table: str, sha: str, w: list[str], k: int) -> list[tuple[int, int]]:
    if not w:
        return []
    match = " OR ".join('"' + x.replace("&", " ") + '"' for x in w)
    return db.execute(f"SELECT t.id,t.page FROM {table}_fts JOIN {table} t ON t.id={table}_fts.rowid WHERE {table}_fts MATCH ? "
                      f"AND t.sha256=? ORDER BY bm25({table}_fts),t.id LIMIT ?", (match, sha, k)).fetchall()


def ranked_in_deck(db: sqlite3.Connection, table: str, sha: str, words: list[str], k: int) -> list[tuple[int, int]]:
    """Use only this deck's posting lists. FTS5 bm25 uses global document counts even with rowid bounds."""
    span = db.execute(f"SELECT {table}_lo,{table}_hi FROM deck WHERE sha256=?", (sha,)).fetchone()
    if not span or None in span or not words:
        return []
    # Resolve equally strong matches in favour of concise metric labels.
    metric_length = "length(f.metric)" if table == "fact" else "0"
    lo, hi = span
    # Build a small in-memory index of this presentation alone, with the store's own tokenizer and
    # body text. Scanning the shared index with a rowid range still walks other presentations'
    # posting lists, which is slow for common words and adjacent pairs at store scale.
    bodies = None
    if table == "fact":
        rows = db.execute(
            f"SELECT f.id, f.page, {metric_length}, p.heading, f.region, f.metric, f.unit, f.period, f.basis, f.entity, f.series, f.qualifiers "
            "FROM fact f LEFT JOIN page p ON p.deck_id=f.deck_id AND p.page=f.page "
            "WHERE f.id BETWEEN ? AND ? AND (f.not_a_fact IS NULL OR f.not_a_fact='') AND (f.doubt IS NULL OR f.doubt='')",
            (lo, hi)).fetchall()
        if rows:
            meta = {r[0]: (r[1], r[2]) for r in rows}
            bodies = [(r[0], " ".join(c for c in (r[3], r[4], r[5], r[5], r[6], r[7], r[8], r[9], r[10], r[11]) if c))
                      for r in rows]
    else:
        rows = db.execute("SELECT id, page, text FROM page WHERE id BETWEEN ? AND ?", (lo, hi)).fetchall()
        if not any(r[2] is None for r in rows):
            try:
                meta = {r[0]: (r[1], 0) for r in rows}
                bodies = [(r[0], zlib.decompress(r[2]).decode("utf-8")) for r in rows]
            except (zlib.error, TypeError, AttributeError):
                bodies = None
    if bodies is not None:
        local = sqlite3.connect(":memory:")
        try:
            local.execute("CREATE VIRTUAL TABLE fts USING fts5(body, content='', tokenize='porter unicode61')")
            local.executemany("INSERT INTO fts(rowid,body) VALUES(?,?)", bodies)
            score = collections.Counter()
            width = hi - lo + 2
            for term in words:
                matches = local.execute("SELECT rowid FROM fts WHERE fts MATCH ?",
                                        ('"' + term.replace("&", " ") + '"',)).fetchall()
                if matches:
                    weight = math.log(width / len(matches))
                    for (i,) in matches:
                        p, n = meta[i]
                        score[n or 0, i, p] += weight
            return [(i, p) for _, i, p in sorted(score, key=lambda row: (-score[row], row))[:k]]
        finally:
            local.close()
    # Unreconstructable rows (e.g. synthetic fixtures): fall back to the shared index query.
    sql = (f"SELECT t.id,t.page,{ 'length(t.metric)' if table == 'fact' else '0' } FROM {table}_fts JOIN {table} t ON t.id={table}_fts.rowid "
           f"WHERE {table}_fts MATCH ? AND {table}_fts.rowid BETWEEN ? AND ?")
    score = collections.Counter()
    for term in words:
        matches = db.execute(sql, ('"' + term.replace("&", " ") + '"', *span)).fetchall()
        if matches:
            weight = math.log((span[1] - span[0] + 2) / len(matches))
            for i, p, size in matches:
                score[size or 0, i, p] += weight
    return [(i, p) for _, i, p in sorted(score, key=lambda row: (-score[row], row))[:k]]


def _matches(db, question, sha, unified, limit):
    w = words(question)
    ranked = ranked_in_deck if unified else _ranked
    if unified:  # Only adjacent words. Fiscal dates already have several forms in words().
        tokens = re.findall(r"[a-z0-9]+", question.lower())
        pairs = dict.fromkeys(zip(tokens, tokens[1:]))
        w += [f"{u} {v}" for u, v in pairs if u in w and v in w and u.isalpha() and v.isalpha()]
    return ranked(db, "fact", sha, w, limit), ranked(db, "page", sha, w, 30)


def pages(db: sqlite3.Connection, question: str, sha: str, k: int = 3, *, unified=False) -> list[int]:
    return _joined(*_matches(db, question, sha, unified, 60), k)


def _joined(by_fact, by_text, k):
    score = collections.Counter()
    for rows in (by_fact, by_text):
        for i, p in enumerate(dict.fromkeys(p for _, p in rows)):
            score[p] += 1 / (10 + i)
    return sorted(score, key=lambda p: (-score[p], p))[:k]


def with_best_text(joined: list[int], by_text: list[tuple[int, int]], extra: int = 2) -> list[int]:
    """The joined pages, then the `extra` pages whose own words match best. A slide of sentences has no matching fact row, so it
    scores in one search only and loses to every slide found by both: 7 of 7 such answers were missed, each first by text."""
    return list(dict.fromkeys(joined + list(dict.fromkeys(p for _, p in by_text))[:extra]))


def _initials(question: str):
    """Hyphenated measures and capitalised names, retaining existing acronyms."""
    for match in re.finditer(r"\b([a-z]+(?:-[a-z]+)+)\b(?:\s+([a-z]+))?", question.lower()):
        short = "".join(part[0] for part in match[1].split("-"))
        yield short, match[2]
    for name in re.findall(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-zA-Z]+)+\b", question):
        yield "".join(w if w.isupper() else w[0] for w in name.split()).lower(), None


def local_pages(question: str, slides: dict[int, tuple[str, str]], metrics: dict[int, set[str]] | None = None, tok_cache: dict[int, list[str]] | None = None) -> list[int]:
    """Rare words in this deck, with extra weight for headings, neighbouring words and focused metric lists."""
    tokens = _WORD.findall(question.lower())
    terms = set(tokens) - STOP
    pairs = set(zip(tokens, tokens[1:]))
    for short, following in _initials(question):
        terms.add(short)
        if following:
            pairs.add((short, following))
    bases = {term: (term[:-1] if term.endswith("s") else term) for term in terms if len(term) >= 5}; lens = {len(b) for b in bases.values()}

    def hits(found):
        found_set = set(found); singles = terms & found_set; miss = terms - singles
        # Permit longer forms of substantial stems, e.g. singular/plural and suffixes.
        if miss and bases:
            pref = {w[:k] for w in found_set for k in lens if len(w) >= k}; singles.update(term for term in miss if bases.get(term) in pref)
        adjacent = pairs.intersection(zip(found, found[1:]))
        return singles, {w for pair in adjacent for w in pair}

    weights = {}
    counts = collections.Counter()
    hcache = {}
    for p, (head, text) in slides.items():
        htoks = _WORD.findall((head or "").lower()); ttoks = _WORD.findall((text or "").lower())
        if tok_cache is not None: tok_cache[p] = htoks + ttoks
        h, nearby = hits(htoks); t, neighbours = hits(ttoks)
        nearby.update(neighbours)
        labels = metrics.get(p, set()) if metrics else set()
        m = set()
        for label in labels:
            key = (label or "").lower()
            if (res := hcache.get(key)) is None: res = hcache[key] = hits(_WORD.findall(key))
            matched, neighbours = res
            m.update(matched)
            nearby.update(neighbours)
        # Repeated rows for the same measure count once. A long table covers many topics.
        bonus = 2 / math.sqrt(len(labels)) if labels else 0
        weights[p] = {w: 1 + (w in h) + (w in nearby) + bonus * (w in m) for w in h | t | m}
        counts.update(weights[p].keys())
    idf = {w: math.log((len(slides) + 1) / freq) for w, freq in counts.items()}
    scores = {p: sum(v * idf[w] for w, v in sorted(m.items())) for p, m in weights.items() if m}
    return sorted(scores, key=lambda p: (-scores[p], p))


def select_evidence(db: sqlite3.Connection, question: str, sha: str, k: int, facts: int, *,
                    unified: bool = False, fact_pages: int = 5) -> tuple[list[int], list[int]]:
    """Keep the original ranks and fact budget intact. Append evidence from independent matches."""
    by_fact, by_text = _matches(db, question, sha, unified, 300)
    best = with_best_text(_joined(by_fact[:60], by_text, k), by_text)
    ids = [i for i, p in by_fact if p in best][:facts * max(k, len(best))]

    if not unified:
        rows = db.execute("SELECT page,heading,text FROM page WHERE sha256=?", (sha,))
        slides = {p: (h, t) for p, h, t in rows}
    else:
        rows = db.execute("SELECT p.page,p.heading,p.text FROM deck d JOIN page p ON p.deck_id=d.id WHERE d.sha256=?", (sha,))
        slides = {p: (h, zlib.decompress(t).decode("utf-8")) for p, h, t in rows}

    # Search abbreviations separately so they cannot displace a row from the original budget.
    initials = sorted({short for short, _ in _initials(question)} - STOP)
    if initials:
        ranked = ranked_in_deck if unified else _ranked
        by_fact = list(dict.fromkeys(by_fact + ranked(db, "fact", sha, initials, 300)))
    metrics = collections.defaultdict(set)
    if by_fact:
        marks = ",".join("?" * len(by_fact))
        for p, metric in db.execute(f"SELECT page,metric FROM fact WHERE id IN ({marks})", [i for i, _ in by_fact]):
            if metric:
                metrics[p].add(metric)
    tok_cache = {}
    local = local_pages(question, slides, metrics, tok_cache)[:2]
    leaders = list(dict.fromkeys(p for _, p in by_fact))[:min(fact_pages, k)]
    best = list(dict.fromkeys(best + local + leaders))
    best = _rerank(db, sha, question, best, slides, unified, [i for i, _ in by_fact[:60]], tok_cache)
    # Keep up to a page's own allowance too, so a crowded table cannot displace another slide's facts.
    for p in best:
        ids.extend([i for i, page in by_fact if page == p][:facts])
    return best, list(dict.fromkeys(ids))


def evidence(db: sqlite3.Connection, question: str, sha: str, k: int = 5, facts: int = 12, *, fact_pages: int = 5) -> dict:
    """Return slides and facts from the joined, text, within-deck and fact ranks."""
    best, ids = select_evidence(db, question, sha, k, facts, fact_pages=fact_pages)
    have = {r[1] for r in db.execute("PRAGMA table_info(fact)")}
    col = ["id", "page", "source", "heading", *FIELDS, *(c for c in EXTRA if c in have)]
    rows = {r[0]: dict(zip(col, r)) for r in db.execute(f"SELECT {','.join(col)} FROM fact WHERE id IN ({','.join('?' * len(ids))})", ids)}
    text = {p: dict(zip(("heading", "source", "text"), db.execute("SELECT heading,source,text FROM page WHERE sha256=? AND page=?", (sha, p)).fetchone())) for p in best}
    return {"pages": best, "facts": [mark_figure(rows[i]) for i in ids], "text": text}


def mark_figure(fact: dict) -> dict:
    """Say when a figure does not stand in the slide's text or was not read from print. An answer resting only on a
    `picture` figure or a bar-height reading is never sure."""
    notes = []
    status = str(fact.get("reader_status") or "").strip().lower()
    why = str(fact.get("uncertainty") or "")
    why = "" if why == "None" else why
    if fact.get("figure_seen") == "picture":
        fact["sure"] = False
        notes.append("read from the picture, not in the slide's text")
    elif fact.get("figure_seen") == "no_text":
        notes.append("slide has no text to compare with")
    if status not in ("", "none", "printed", "unreadable"):
        chart = re.search(r"\b(bars?|axis|axes|lines?(?! items?))\b", why, re.I)
        if status == "estimate" and (chart or fact.get("figure_seen") != "text"):  # the reader's own reading of a chart
            fact["sure"] = False
            notes.append("read from the height of a bar, not printed")
        else:
            notes.append(f"marked as {'an' if status == 'estimate' else 'a'} {status} by the reader")
        notes.append(f"reader status: {status}" + (f" ({why})" if why else ""))
    if notes:
        fact["figure_note"] = "; ".join(notes)
    return fact


# ---------------------------------------------------------------- build
def heading(page) -> str:
    """The largest text in the upper third of the slide, at most 160 characters."""
    spans = [(s["size"], ln["bbox"][1], s["text"].strip()) for b in page.get_text("dict")["blocks"] for ln in b.get("lines", ())
             for s in ln["spans"] if len(re.findall("[A-Za-z]", s["text"])) > 2 and ln["bbox"][1] < page.rect.height / 3]
    big = max((s[0] for s in spans), default=0)
    return re.sub(r"\s+", " ", " ".join(s[2] for s in sorted(spans, key=lambda s: s[1]) if s[0] >= big * 0.85))[:160]


def replies(folders: list[Path], kind: str):
    """(deck sha256, first page, last page, rows, finished at) of every kept reply that parses."""
    for f in sorted(f for d in folders for f in (d / kind).glob("*.gz")):
        try:
            for line in gzip.open(f, "rt", encoding="utf-8"):
                r = json.loads(line)
                event = (json.loads(r["raw_final_event"]) if r.get("raw_final_event") else {}).get("response") or {}
                text = "".join(c.get("text", "") for o in event.get("output", ()) if o.get("type") == "message"
                               for c in o.get("content", ()) if c.get("type") == "output_text")
                try:
                    rows = [[x.get(k) for k in KEYS] if isinstance(x, dict) else x for x in json.loads(text)]
                except (ValueError, TypeError):
                    continue
                rows = [["" if c is None else str(c) for c in x] for x in rows if isinstance(x, list) and len(x) == 15]
                yield r["doc"]["sha256"], r["pages"]["first"], r["pages"]["last"], rows, r.get("completed_at") or ""
        except (EOFError, zlib.error, json.JSONDecodeError):  # the last file of a copy taken while the reader writes
            continue


def build(trial: Path, out: Path, only: set[str] | None = None) -> dict:
    decks = {}
    for base in (trial, trial / "b"):
        if (base / "all.json").exists():
            decks |= {d["sha256"]: (base, d) for d in json.loads((base / "all.json").read_text(encoding="utf-8")) if only is None or d["sha256"] in only}
    archives = [p for p in sorted((trial / "arc").glob("*/*/archive")) if p.is_dir()]
    good, failed = {}, {}
    for sha, a, b, rows, _ in replies(archives, "valid"):
        for p in range(a, b + 1):
            mine = [x for x in rows if x[0].strip() == str(p)]
            if sha in decks and mine and len(mine) >= len(good.get((sha, p), ())):  # both passed the checks: keep the fuller one
                good[sha, p] = mine
    for sha, a, b, rows, at in replies(archives, "quarantine"):
        # a reply for one page may number its rows 1; the request names the page, so the row's own number is not used
        if a == b and sha in decks and rows and (sha, a) not in good and at >= failed.get((sha, a), ("",))[0]:
            failed[sha, a] = at, rows
    failed = {k: rows for k, (_, rows) in failed.items()}
    out.unlink(missing_ok=True)
    db = sqlite3.connect(out)
    db.executescript(f"""CREATE TABLE fact(id INTEGER PRIMARY KEY,sha256,page INT,source,heading,{",".join(FIELDS)},{",".join(EXTRA)});
        CREATE TABLE page(id INTEGER PRIMARY KEY,sha256,page INT,source,heading,text); CREATE INDEX page_k ON page(sha256,page);
        CREATE VIRTUAL TABLE fact_fts USING fts5(body,content='',tokenize='porter unicode61');
        CREATE VIRTUAL TABLE page_fts USING fts5(body,content='',tokenize='porter unicode61');""")
    n = collections.Counter()
    try:
        _fill(db, decks, good, failed, n)
        db.commit()
    finally:
        db.close()
    return {"decks": len(decks), **n}


def _fill(db: sqlite3.Connection, decks: dict, good: dict, failed: dict, n: collections.Counter) -> None:
    import pymupdf
    for sha, (base, d) in decks.items():
        load = lambda what: {p["page"]: p for p in json.loads(gzip.decompress(f.read_bytes())).get("pages", ())} if (f := base / what / f"{sha}.json.gz").exists() else {}
        cpu, ocr = load("cpu"), load("ocr")
        with pymupdf.open(base / "pdf" / d["drive"]) as pdf:
            for no, pg in enumerate(pdf, 1):
                k, rows, doubt = (sha, no), None, set()
                source = "reader" if k in good else None
                if source:
                    rows = [x[1:13] for x in good[k]]
                elif k in failed and (v := check(failed[k], pg))["ok"]:
                    source, doubt = "reader, second look", {a for a, _ in v["doubtful"]}
                    rows = [x[1:13] for x in failed[k] if not figures(x[3]) & doubt]
                if rows is None:
                    c = ocr.get(no) if "rows" in ocr.get(no, {}) else cpu.get(no, {})
                    source = "small model"
                    rows = [["", y["metric"], y["v"], y["unit"], "", y["per"], *[""] * 6] for y in c.get("rows") or ()]
                text = pg.get_text()
                if len(text.split()) < 20:
                    text += " " + (ocr.get(no, {}).get("text") or "")
                if source.startswith("reader"):  # statements without a figure are kept as page text, so prose can be found
                    text += "\n" + "\n".join(" ".join(c for c in x[:10] if c) for x in rows if not_a_fact(x[1], x[2]) == "no figure")
                head = heading(pg)
                slide = slide_numbers(pg.get_text())
                n[source] += 1
                i = db.execute("INSERT INTO page(sha256,page,source,heading,text) VALUES(?,?,?,?,?)", (sha, no, source, head, text)).lastrowid
                db.execute("INSERT INTO page_fts(rowid,body) VALUES(?,?)", (i, text))
                for x in rows:
                    if not_a_fact(x[1], x[2]):
                        n["rows set aside"] += 1
                        continue
                    i = db.execute(f"INSERT INTO fact(sha256,page,source,heading,{','.join(FIELDS + list(EXTRA))}) VALUES({','.join('?' * 17)})",
                                   (sha, no, source, head, *x[:10], figure_seen(x[2], slide), *x[10:])).lastrowid
                    region, metric, _, unit, _, period, *rest = x[:10]
                    db.execute("INSERT INTO fact_fts(rowid,body) VALUES(?,?)", (i, " ".join(c for c in (head, region, metric, metric, unit, period, *rest) if c)))
                    n["facts"] += 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--trial", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--decks", type=Path, help="JSON list of deck sha256 values; default all")
    a = sub.add_parser("ask")
    a.add_argument("--db", type=Path, required=True)
    a.add_argument("--sha", required=True)
    a.add_argument("--question", required=True)
    a.add_argument("--pages", type=int, default=5)
    o = p.parse_args(argv)
    if o.cmd == "build":
        only = set(json.loads(o.decks.read_text(encoding="utf-8"))) if o.decks else None
        print(json.dumps(build(o.trial, o.out, only)))
        return 0
    with sqlite3.connect(f"file:{o.db.as_posix()}?mode=ro", uri=True) as db:
        e = evidence(db, o.question, o.sha, o.pages)
    for no in e["pages"]:
        t = e["text"][no]
        print(f"\n== page {no} | {t['heading']} | read by: {t['source']}")
        for x in e["facts"]:
            if x["page"] == no:
                print("  - " + " | ".join(f"{c}: {x[c]}" for c in (*FIELDS, "figure_note") if x.get(c)))
        print("  text: " + " ".join(t["text"].split())[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
