"""Store writer for script-read cells (T-226 reader, Shivam 20 Nov: option 1).

Reads every results page of one company store with ``script_reader`` (no model), runs the witness gate
(arithmetic identities, exact XBRL, cross-filing agreement, the XBRL date and basis votes) and writes the served
cells into the store's own ``script_cell`` table, beside the rows the store already serves:

- ``verified``: an independent witness agrees (``witness`` names it: arith, xbrl, cross);
- ``unverified``: two filings 45+ days apart print the same value, nothing else (served labelled);
- refused cells are not written (unsure = no row).

Each row keeps what was printed (row label, column header, value text, page position) and what was resolved
(period end, period kind, basis, unit scale, numeric value in rupees), plus ``period_inferred`` / ``basis_inferred``
when the date or basis came from a fiscal label or an XBRL vote rather than the printed header.  A rebuild replaces
the table for that store; nothing else in the store is touched.  ``script_cell_run`` keeps one row per build.

    python -m reality_engine.v2.script_cells <store.db> [--ocr <store_ocr.db>] [--dry-run]
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from reality_engine.v2 import cell_judge as cj
from reality_engine.v2 import page_words
from reality_engine.v2 import script_reader as sr

READER = "script"
VERSION = "t227-r32"          # round 31 rules (seventh review F1, F2) plus line_item / fiscal_period

SCHEMA = """
CREATE TABLE IF NOT EXISTS script_cell (
    doc_key TEXT, page INTEGER, symbol TEXT, known_at TEXT, reader TEXT, version TEXT,
    table_title TEXT, section TEXT, row_label TEXT, col_header TEXT, value_text TEXT,
    value REAL, unit_scale REAL, period_end TEXT, period_kind TEXT, basis TEXT,
    period_inferred INTEGER, basis_inferred INTEGER,
    status TEXT, witness TEXT, gate TEXT,
    x0 REAL, y0 REAL, x1 REAL, y1 REAL,
    line_item TEXT, line_source TEXT, fiscal_period TEXT
);
CREATE TABLE IF NOT EXISTS script_cell_run (
    run_at TEXT, version TEXT, pages INTEGER, cells_read INTEGER, verified INTEGER, unverified INTEGER,
    refused INTEGER, seconds REAL, errors INTEGER, note TEXT
);
"""
# Built after the rows are loaded, sorted by the first index's key (docs/SSD_WRITE_PROTOCOL.md, T-248).
INDEXES = """
CREATE INDEX IF NOT EXISTS script_cell_lookup ON script_cell(symbol, period_end, basis);
CREATE INDEX IF NOT EXISTS script_cell_line ON script_cell(symbol, line_item, fiscal_period, basis);
"""


def read_store(store_db: str | Path, ocr_dbs: list[str] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every results page of the store read and gated; returns (cells, stats).  Read-only on the store."""
    con = sqlite3.connect(f"file:{Path(store_db).as_posix()}?mode=ro", uri=True)
    try:
        docs = {d: (k, s) for d, k, s in con.execute("SELECT doc_key, known_at, symbol FROM doc")}
        filed = {d: _dt.date.fromisoformat(k[:10]) for d, (k, _) in docs.items() if k}
        pages = con.execute("SELECT p.doc_key, p.page FROM doc_page p JOIN doc d USING(doc_key) "
                            "WHERE d.doc_type='results' AND length(p.text) > 400 ORDER BY 1, 2").fetchall()
        dunit = {d: sr.doc_unit(t for (t,) in con.execute("SELECT text FROM doc_page WHERE doc_key=?", (d,)))
                 for d in {d for d, _ in pages}}
    finally:
        con.close()
    xbrl = cj.XbrlIndex.from_store(store_db)
    fy = sr.fy_end_month(xbrl)
    cells: list[dict[str, Any]] = []
    errors = 0
    for doc, pg, words in _page_words(store_db, pages, ocr_dbs or []):
        if not words:
            continue
        try:
            got = sr.settled(words, dunit[doc], fy)
            sr.arith_witness(got)
        except Exception:  # noqa: BLE001 - one bad page must not stop the store; counted in the run row
            errors += 1
            continue
        for c in got:
            c["doc_key"], c["page"] = doc, pg
        cells += got
    sr.date_columns_by_xbrl(cells, filed, xbrl)
    sr.single_basis_company(cells, xbrl)
    sr.basis_columns_by_xbrl(cells, xbrl)
    sr.witness_gate(cells, filed, xbrl=xbrl)
    for c in cells:
        c["known_at"], c["symbol"] = docs.get(c["doc_key"], ("", ""))
        c["fy_end"] = fy
    stats = {"pages": len(pages), "cells_read": len(cells), "errors": errors,
             "verified": sum(c["status"] == "verified" for c in cells),
             "unverified": sum(c["status"] == "unverified" for c in cells)}
    stats["refused"] = stats["cells_read"] - stats["verified"] - stats["unverified"]
    return cells, stats


def _page_words(store_db: str | Path, pages: list[tuple[str, int]], ocr_dbs: list[str]):
    """(doc_key, page, words) for pages ordered by doc_key, inside one raw-store ``keep()`` per document: a store
    whose results PDFs moved to Drive downloaded the whole PDF again for every page (5 Dec, Perfect_Machine: ~16 s a
    page, ~67 h for the 91 stores).  Same idiom as ``page_route._pages_prefetched``; a local PDF is never fetched."""
    from reality_engine import raw_store

    store = raw_store.default_store()
    current, stack = None, contextlib.ExitStack()
    with stack:
        for doc, pg in pages:
            if doc != current:
                stack.close()
                current = doc
                stack.enter_context(store.keep())
            yield doc, pg, page_words.words_for(store_db, doc, pg, ocr_dbs).words


def fiscal_period(period_end: str, kind: str, fy_end: int | None) -> str:
    """Q2FY26 / H1FY26 / FY26 for a period end and kind, from the company's fiscal year-end month (March when
    unknown); "" for as_at, nine-month and unknown kinds."""
    if not period_end or kind not in ("quarter", "half", "year"):
        return ""
    fy = fy_end or 3
    y, m = int(period_end[:4]), int(period_end[5:7])
    fy_year = y + (1 if m > fy else 0)
    if kind == "year":
        return f"FY{fy_year % 100:02d}" if m == fy else ""
    months_in = (m - fy - 1) % 12 + 1                # 1..12 months into the fiscal year
    if kind == "quarter" and months_in % 3 == 0:
        return f"Q{months_in // 3}FY{fy_year % 100:02d}"
    if kind == "half" and months_in in (6, 12):
        return f"H{months_in // 6}FY{fy_year % 100:02d}"
    return ""


def _line(c: dict[str, Any]) -> tuple[str, str]:
    """The canonical line item: the one the XBRL judge matched, else the results lexicon's P&L line."""
    if c.get("_xline"):
        return c["_xline"], "xbrl"
    line = cj.line_of(c["row_label"]) if c.get("kind") in ("quarter", "half", "year") else None
    return (line, "lexicon") if line else ("", "")


def _row(c: dict[str, Any]) -> tuple:
    num = cj.number(c["value_text"])
    scale = c.get("unit_scale") or None
    value = num[0] * scale if num and scale else None
    box = c.get("box") or (None, None, None, None)
    return (c["doc_key"], c["page"], c.get("symbol") or "", c.get("known_at") or "", READER, VERSION,
            c.get("title", ""), c.get("section", ""), c["row_label"], c.get("col_header", ""), c["value_text"],
            value, scale, c.get("period_end") or "", c.get("kind") or "", c.get("basis") or "",
            int(bool(c.get("period_inferred"))), int(bool(c.get("basis_inferred"))),
            c["status"], c.get("witness", ""), c.get("gate", ""), *box, *_line(c),
            fiscal_period(c.get("period_end") or "", c.get("kind") or "", c.get("fy_end")))


def write_store(store_db: str | Path, cells: list[dict[str, Any]], stats: dict[str, Any], seconds: float) -> int:
    """Replace ``script_cell`` with the served cells (verified, unverified); one ``script_cell_run`` row."""
    served = [c for c in cells if c["status"] in ("verified", "unverified")]
    con = sqlite3.connect(str(store_db))
    try:
        con.execute("DROP TABLE IF EXISTS script_cell")        # the schema grows with the rule set: rebuild whole
        con.executescript(SCHEMA)
        rows = sorted((_row(c) for c in served), key=lambda r: (r[2], r[13], r[15], r[0], r[1]))
        with con:
            con.executemany(f"INSERT INTO script_cell VALUES ({','.join('?' * 28)})", rows)
            con.execute("INSERT INTO script_cell_run VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (_dt.datetime.now().isoformat(timespec="seconds"), VERSION, stats["pages"],
                         stats["cells_read"], stats["verified"], stats["unverified"], stats["refused"],
                         round(seconds, 1), stats["errors"], ""))
        con.executescript(INDEXES)
    finally:
        con.close()
    return len(served)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("store")
    ap.add_argument("--ocr", action="append", default=[])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    t = time.time()
    ocr = a.ocr or [p for p in [str(Path(a.store).with_name(Path(a.store).stem + "_ocr.db"))] if Path(p).exists()]
    cells, stats = read_store(a.store, ocr)
    if not a.dry_run:
        stats["written"] = write_store(a.store, cells, stats, time.time() - t)
    stats["seconds"] = round(time.time() - t, 1)
    print(json.dumps({"store": a.store, **stats}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
