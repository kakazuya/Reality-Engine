"""Annual-report side database: which document is the report and which ISINs belong together.

Rebuilds ``controller/command/ar_side/ar_side_v2.db`` from the live stores (all opened read only):

* ``document``     - true kind of every ``ar_docs`` row, from page count and its extracted facts.
* ``company_year`` - the one report per company and fiscal year (with its as_of window), the others with
  why not, and the company-years still to read in reading order.
* ``isin_rekey``   - distinct ``old_isin`` -> ``new_isin`` pairs from ``isin_rekey_log``.

No page text is held for most reports, so page headings are seen only as far as fact quotes carry them.
A subsidiary's report filed in place of the parent's cannot be told from facts alone (the rule tried flagged
the parents' own reports), so none is marked.

    python -m reality_engine.scripts.ar_side [--data DIR] [--out PATH] [--workers 6]

Reader side: :func:`report_for`, :func:`skip_doc`.
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import date
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reality_engine.db.readonly import connect_ro  # noqa: E402

OUT = Path("D:/RealityEngine/controller/command/ar_side/ar_side_v2.db")

# ---------------------------------------------------------------- document kind
SIGNALS = {
    "notice": re.compile(r"notice is (?:hereby )?given|e-?voting|explanatory statement|proxy form|cut-?off date"),
    "press": re.compile(r"press release|media release|for immediate release|investor presentation"),
    "audit": re.compile(r"independent auditor|in our opinion|key audit matter|\bcaro\b|emphasis of matter|"
                        r"basis for (?:qualified )?opinion|we have audited"),
    "board": re.compile(r"board'?s report|directors'? report|corporate governance|management discussion|"
                        r"independent director|board meetings?\b|nomination and remuneration"),
}
CAT_SIGNALS = {
    "audit": re.compile(r"audit|caro"),
    "board": re.compile(r"governance|csr|remuneration|director"),
    "statements": re.compile(r"balance|cash.?flow|expense|borrow|receivable|provision|employee.?benefit|lease|ratio|"
                             r"asset|revenue|income|tax|related|contingent|financial"),
}
NEED = {"notice": 2, "press": 1, "audit": 3, "board": 3, "statements": 8}


def see(counts: dict, category: str, item: str, quote: str, page: int | None = None) -> None:
    """Add one fact to a document's signal counts; a signal that has enough hits is not searched again."""
    cat = (category or "").lower()
    text = None
    for key, need in NEED.items():
        if counts.get(key, 0) >= need:
            continue
        pattern = CAT_SIGNALS.get(key)
        if pattern is not None and pattern.search(cat):
            counts[key] = counts.get(key, 0) + 1
            continue
        if key == "statements" or key in ("notice", "press") and (page or 0) > 30:  # used for short files only
            continue
        if text is None:
            text = f"{item or ''} | {quote or ''}".lower()
        if SIGNALS[key].search(text):
            counts[key] = counts.get(key, 0) + 1


def kind_of(n_pages: int | None, n_text: int | None, status: str, n_facts: int, c: dict) -> tuple[str, str]:
    pages = n_pages or 0
    if not n_facts:
        return "unknown", f"no facts extracted (status {status}, {pages} pages)"
    has = {k: c.get(k, 0) >= min(v, 3) for k, v in NEED.items()}
    parts = [label for key, label in (("audit", "auditor's report"), ("statements", "statements and notes"),
                                      ("board", "board or governance text")) if has[key]]
    found = f"{pages} pages; found: {', '.join(parts) or 'none of auditor report, statements, board text'}"
    if pages >= 30 and len(parts) >= 2:  # small companies' full reports often quote little board text
        return "annual_report", found
    if has["press"] and pages <= 30 and not has["audit"]:
        return "press_release", f"press-release wording; {found}"
    if has["notice"] and pages < 30 and not has["audit"] and not has["statements"]:
        return "notice_only", f"meeting notice wording, no audit or statements; {found}"
    if n_text is not None and pages and n_text < pages / 2:
        return "unknown", f"mostly scanned ({n_text} text pages); {found}"
    if parts and pages < 30:
        return "extract", found
    return "unknown", found


# ---------------------------------------------------------------- one report per company and year
def _days(a: str | None, b: str | None) -> int:
    try:
        return abs((date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days)
    except (TypeError, ValueError):
        return 10 ** 6


def pick(docs: list[dict]) -> list[dict]:
    """Rows for one company-year. ``docs``: doc_id, kind, filed_at, sha256, n_pages, wrong_company."""
    out, current = [], None
    for d in sorted(docs, key=lambda d: (d["filed_at"] or "9999", d["doc_id"])):
        row = {"doc_id": d["doc_id"], "counts": 0, "valid_from": None, "valid_to": None, "why_not": None}
        out.append(row)
        if d.get("wrong_company"):
            row["why_not"] = "wrong company (ar_doc_identity)"
        elif d["kind"] != "annual_report":
            row["why_not"] = f"wrong kind: {d['kind']}"
        elif current is None:
            row.update(counts=1, valid_from=d["filed_at"])
            current = (d, row)
        else:
            old, old_row = current
            if d["sha256"] == old["sha256"]:
                row["why_not"] = f"duplicate of doc {old['doc_id']} (same file)"
            elif d["n_pages"] == old["n_pages"] and _days(old["filed_at"], d["filed_at"]) <= 2:
                row["why_not"] = f"duplicate of doc {old['doc_id']} (same pages, filed within 2 days)"
            elif (d["n_pages"] or 0) < 0.7 * (old["n_pages"] or 0):
                row["why_not"] = f"much shorter than doc {old['doc_id']} filed earlier"
            else:
                old_row.update(valid_to=d["filed_at"],
                               why_not=f"replaced from {str(d['filed_at'])[:10]} by later filing, doc {d['doc_id']}"
                               + (" (9+ months later: may be another year's report)"
                                  if _days(old["filed_at"], d["filed_at"]) > 270 else ""))
                row.update(counts=1, valid_from=d["filed_at"])
                current = (d, row)
    return out


def read_rank(traded: float, fy: int) -> int:
    """Lower is read first: 10 crore+ FY26, FY25; then 1-10 crore FY26, FY25; then the rest."""
    if fy in (2026, 2025) and traded >= 1e7:
        return (0 if traded >= 1e8 else 2) + (2026 - fy)
    return 4 if fy == 2026 else 5 if fy == 2025 else 6 + (2024 - fy)


# ---------------------------------------------------------------- reader side
def skip_doc(side: sqlite3.Connection, doc_id: int) -> str | None:
    """Why the lookup should skip this document for report facts, or ``None`` to use it."""
    r = side.execute("SELECT kind FROM document WHERE doc_id=?", (doc_id,)).fetchone()
    return None if r is None or r[0] in ("annual_report", "unknown") else r[0]


def report_for(side: sqlite3.Connection, isin: str, fiscal_year: int, as_of: str) -> int | None:
    """doc_id of the one report that counts for this company-year on ``as_of`` (``None``: none yet)."""
    r = side.execute(
        "SELECT doc_id FROM company_year WHERE isin=? AND fiscal_year=? AND valid_from IS NOT NULL "
        "AND substr(valid_from,1,10)<=? AND (valid_to IS NULL OR substr(valid_to,1,10)>?) "
        "ORDER BY valid_from DESC, doc_id DESC LIMIT 1", (isin, fiscal_year, as_of, as_of)).fetchone()
    return r[0] if r else None


# ---------------------------------------------------------------- build
_W: dict = {}


def _init(db: str) -> None:
    _W.update(con=connect_ro(db, timeout_s=300, cache_size_kib=-32768))


def _scan(bounds: tuple[int, int]):
    lo, hi = bounds
    docs: dict[int, list] = {}
    cur = _W["con"].execute(
        "SELECT doc_id, page, category, item, quote FROM ar_facts WHERE rowid>? AND rowid<=?", (lo, hi))
    for doc, page, cat, item, quote in cur:
        d = docs.get(doc)
        if d is None:
            d = docs[doc] = [0, {}]
        d[0] += 1
        see(d[1], cat, item, quote, page)
    return docs


def traded_value(data: Path) -> dict[str, float]:
    import duckdb
    snap = sorted((data / "snapshots").glob("truth_*.duckdb"))[-1]
    d = duckdb.connect(str(snap), read_only=True)
    d.execute("SET memory_limit='1GB'")
    top = d.execute("SELECT max(date) FROM px_nse").fetchone()[0]
    sql = ("SELECT isin, median(v) FROM (SELECT isin, date, sum(value_inr) v FROM ("
           "SELECT isin, date, value_inr FROM px_nse WHERE date > CAST(? AS DATE) - 91 UNION ALL "
           "SELECT isin, date, value_inr FROM px_bse WHERE date > CAST(? AS DATE) - 91) GROUP BY ALL) GROUP BY 1")
    return {i: v or 0.0 for i, v in d.execute(sql, [top, top]).fetchall()}


SCHEMA = """
CREATE TABLE document(doc_id INTEGER PRIMARY KEY, isin TEXT, symbol TEXT, fiscal_year INTEGER, filed_at TEXT,
  sha256 TEXT, n_pages INTEGER, n_text_pages INTEGER, status TEXT, n_facts INTEGER, kind TEXT, reason TEXT);
CREATE TABLE company_year(isin TEXT, symbol TEXT, fiscal_year INTEGER, doc_id INTEGER, counts INTEGER,
  valid_from TEXT, valid_to TEXT, why_not TEXT, state TEXT, traded_value REAL, read_order INTEGER);
CREATE TABLE isin_rekey(old_isin TEXT, new_isin TEXT);
CREATE TABLE built(k TEXT PRIMARY KEY, v TEXT);
"""


def build(data: Path, out: Path, workers: int = 6, chunk: int = 250_000) -> dict:
    t0 = time.time()
    ar = connect_ro(data / "ar_facts.db", timeout_s=300)
    eq = connect_ro(data / "equity_intelligence.db", timeout_s=120)
    docs = ar.execute("SELECT doc_id, isin, symbol, company, fiscal_year, filed_at, sha256, n_pages, "
                      "n_text_pages, status FROM ar_docs").fetchall()
    top = ar.execute("SELECT max(rowid) FROM ar_facts").fetchone()[0] or 0

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    side = sqlite3.connect(tmp)  # new file, SSD_WRITE_PROTOCOL part A
    side.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + SCHEMA)

    facts: dict[int, list] = {}
    ranges = [(lo, lo + chunk) for lo in range(0, top, chunk)]
    with Pool(workers, _init, (str(data / "ar_facts.db"),)) as pool:
        for part in pool.imap(_scan, ranges):
            for doc, (n, c) in part.items():
                have = facts.setdefault(doc, [0, defaultdict(int)])
                have[0] += n
                for k, v in c.items():
                    have[1][k] += v

    master = {r[0]: r for r in eq.execute("SELECT isin, nse_symbol, is_active FROM master_companies")}
    by_symbol = {r[1]: r[0] for r in master.values() if r[1]}
    rekey_rows = list(eq.execute("SELECT DISTINCT old_isin, new_isin FROM isin_rekey_log "
                                 "WHERE old_isin IS NOT NULL AND new_isin IS NOT NULL"))
    rekey = dict(tuple(r) for r in rekey_rows)
    side.executemany("INSERT INTO isin_rekey VALUES(?,?)", rekey_rows)

    def canon(isin, symbol):
        seen = set()
        while isin not in master and isin in rekey and isin not in seen:
            seen.add(isin)
            isin = rekey[isin]
        return isin if isin in master else by_symbol.get(symbol, isin)

    wrong = {r[0] for r in eq.execute("SELECT doc_id FROM ar_doc_identity WHERE verdict='wrong_company'")}
    groups: dict[tuple, list] = defaultdict(list)
    kinds: dict[str, int] = defaultdict(int)
    for doc_id, isin, symbol, _company, fyear, filed, sha, pages, text, status in sorted(docs, key=lambda r: r[0]):
        n, c = facts.get(doc_id, (0, {}))
        kind, why = kind_of(pages, text, status, n, c)
        kinds[kind] += 1
        fy = int(fyear[:4]) if fyear and fyear[:4].isdigit() else None
        isin = canon(isin, symbol)
        side.execute("INSERT INTO document VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (doc_id, isin, symbol, fy, filed, sha, pages, text, status, n, kind, why))
        if fy:
            groups[(isin, fy)].append({"doc_id": doc_id, "symbol": symbol, "kind": kind, "filed_at": filed,
                                       "sha256": sha, "n_pages": pages, "wrong_company": doc_id in wrong})

    traded = traded_value(data)
    held: dict[tuple, int] = {}
    read_ids = {r[0] for r in docs}
    for cid, isin, symbol, end, by_filing in eq.execute(
            "SELECT id, isin, symbol, coalesce(fiscal_period_end, publication_date), fiscal_period_end IS NULL "
            "FROM corporate_documents WHERE doc_type='ANNUAL_REPORT' AND local_file_path IS NOT NULL"):
        if end and cid not in read_ids:
            # no period end: a report filed April to December belongs to the year ending that March
            fy = int(end[:4]) - (1 if by_filing and end[5:7] < "04" else 0)
            held.setdefault((canon(isin, symbol), fy), cid)

    rows = []
    usable = set()
    for (isin, fy), ds in groups.items():
        for p in pick(ds):
            rows.append([isin, ds[0]["symbol"], fy, p["doc_id"], p["counts"], p["valid_from"], p["valid_to"],
                         p["why_not"], "report" if p["counts"] else "not used", traded.get(isin, 0.0), None])
            if p["counts"]:
                usable.add((isin, fy))
    missing = [(i, fy) for i, r in master.items() if r[2] for fy in range(2020, 2027) if (i, fy) not in usable]
    missing += [k for k in groups if k not in usable and not (k[0] in master and master[k[0]][2])]
    missing.sort(key=lambda k: (read_rank(traded.get(k[0], 0.0), k[1]), -traded.get(k[0], 0.0), k[0], -k[1]))
    for order, (isin, fy) in enumerate(missing, 1):
        symbol = (master.get(isin) or (None, None))[1] or (groups.get((isin, fy)) or [{}])[0].get("symbol")
        if (isin, fy) in groups:
            why = "documents read, none is a usable report"
        elif (isin, fy) in held:
            why = f"file held, not read (corporate_documents id {held[(isin, fy)]})"
        else:
            why = "no report file for this year in corporate_documents"
        rows.append([isin, symbol, fy, None, 0, None, None, why, "to read", traded.get(isin, 0.0), order])
    rows.sort(key=lambda r: (r[0] or "", r[2], r[3] or 0))
    side.executemany("INSERT INTO company_year VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)

    summary = {
        "documents": len(docs), "kinds": dict(kinds),
        "company_years_with_report": len(usable), "to_read": len(missing),
        "facts_max_rowid": top, "seconds": round(time.time() - t0),
    }
    side.executemany("INSERT INTO built VALUES(?,?)", [(k, str(v)) for k, v in summary.items()])
    side.executescript("CREATE INDEX cy_isin ON company_year(isin, fiscal_year);"
                       "CREATE INDEX cy_order ON company_year(read_order) WHERE read_order IS NOT NULL;"
                       "CREATE INDEX doc_isin ON document(isin, fiscal_year);"
                       "CREATE INDEX rekey_old ON isin_rekey(old_isin);"
                       "CREATE INDEX rekey_new ON isin_rekey(new_isin);ANALYZE;")
    side.commit()
    side.close()
    os.replace(tmp, out)
    return summary


def main(argv: list[str] | None = None) -> None:
    from reality_engine import config
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=Path(config.DATA_DIR))
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args(argv)
    print(build(a.data, a.out, a.workers))


if __name__ == "__main__":
    main()
