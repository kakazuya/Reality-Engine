"""Scoped hygiene builders for W1 Silo D (T-272, phase 1: dry-run only).

Builds clean copies into a NEW directory (SSD protocol A: new file,
``journal_mode=OFF``, ``synchronous=OFF``, sorted rows, indexes after load,
``build_run`` table + ``run_id``/``src_row`` on every row) and never touches
live stores:

- ``concall_facts_clean.db`` (F18/F35): cc_items deduplicated on
  (doc_id, list_name, quote, metric, value), served rows gated on
  ``value_in_quote=1 AND direction_supported=1``; cc_docs mis-tagged
  periods (filed_at before quarter end) flagged ``period_flag``.
- ``pilot3_clean.db`` (F24): kpi_series/transcript_statement NULL isin
  backfilled from pilot3.company by symbol window.
- ``results_notes_clean.db`` (F37): basis re-tagged ``basis_clean`` from
  each chunk's own heading/doc flags; ``short_body_flag`` per row.
- ``reading_flags.db`` (F36/F38/F39): deck page-furniture flags,
  page-evidence/garbled flags, policy_events ``label_and_amount_in_quote``,
  empty-body PIB flags.
- ``cleanup_inventory.json`` (F29/F31/F32/F34): dry-run cleanup plan.

Full F27 (Telegram shards) and full F28 (embedding/metadata rebuild) are
Golden-Rule deferred (DECISION_LOG 2026-12-09); this module only adds the
cheap safe parts (fixture quarantine lives in substrate_hygiene).

CLI: ``python -m reality_engine.research.silo_hygiene --out-dir <dir>
[--limit N] [--data-dir <dir>] [--apply-cleanup]``. ``--dry-run`` is the
default; cleanup actions execute only with ``--apply-cleanup``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
from datetime import date
from pathlib import Path

from reality_engine.research.build_run import BuildRun

PROTECTED_SNAPSHOTS = ("truth_2026-12-05.duckdb", "truth_2026-12-08.duckdb")
ARCHIVE_SNAPSHOTS = ("truth_2026-11-04.duckdb", "truth_2026-11-09.duckdb")
STANDARD_BASES = ("standalone", "consolidated")
FURNITURE_METRICS = {
    "page", "page number", "pagenumber", "page_no", "page no", "pageno",
    "slide", "slide number", "slidenumber", "slide_no", "slide no", "slideno",
    "agenda", "agenda number", "agenda no",
}
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_CANDIDATES = (
    Path(r"C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data"),
    REPO_ROOT / "reality_engine/data",
)


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested on synthetic inputs)
# ---------------------------------------------------------------------------

def quarter_end_date(period_q, period_fy):
    """Indian fiscal quarter end: FY27 Q1..Q4 end Jun/Sep/Dec 2026, Mar 2027."""
    try:
        q, fy = int(period_q), int(period_fy)
    except (TypeError, ValueError):
        return None
    ends = {1: date(1999 + fy, 6, 30), 2: date(1999 + fy, 9, 30),
            3: date(1999 + fy, 12, 31), 4: date(2000 + fy, 3, 31)}
    return ends.get(q)


def period_mismatch_flag(filed_at, period_q, period_fy):
    """Return 'filed_before_quarter_end' when the filing predates its quarter."""
    qend = quarter_end_date(period_q, period_fy)
    if qend is None or not filed_at:
        return None
    try:
        filed = date.fromisoformat(str(filed_at)[:10])
    except ValueError:
        return None
    return "filed_before_quarter_end" if filed < qend else None


def dedup_key(doc_id, list_name, quote, metric, value):
    return (doc_id, list_name, quote, metric, value)


def is_deck_furniture(metric, value, page_no=None):
    """True when a deck fact is page/slide furniture, not a metric (F36)."""
    if metric is None:
        return False
    m = str(metric).strip().lower()
    if m in FURNITURE_METRICS:
        return True
    digits = m.replace(",", "")
    if digits.isdigit() and page_no is not None:
        try:
            return float(value) == int(page_no)
        except (TypeError, ValueError):
            return str(value).strip() == digits
    return False


def _ratios(text):
    s = text or ""
    if not s:
        return 0.0, 0.0
    alnum = sum(ch.isalnum() for ch in s) / len(s)
    ctrl = sum(1 for ch in s if ord(ch) < 32 and ch not in "\n\t\r") / len(s)
    return alnum, ctrl


def garbled_flag(text):
    """1 when page text looks font-encoded/garbled (low alnum or many controls)."""
    s = text or ""
    if len(s.strip()) < 20:
        return 1
    alnum, ctrl = _ratios(s)
    return 1 if alnum < 0.30 or ctrl > 0.10 else 0


def page_evidence_ok(text, value=None):
    """1 when the page text is readable and (if given) shows the value (F39)."""
    if garbled_flag(text):
        return 0
    if value is None or str(value).strip() == "":
        return 1
    s = str(text)
    raw = str(value).strip().replace(",", "")
    variants = {raw}
    try:
        f = float(raw)
        variants.add(str(int(f)) if f == int(f) else ("%g" % f))
        variants.add(f"{f:,.0f}" if f == int(f) else f"{f:,.2f}".rstrip("0").rstrip("."))
    except ValueError:
        pass
    squashed = s.replace(",", "").replace(" ", "")
    return 1 if any(v.replace(",", "") in squashed or v in s for v in variants) else 0


def _amount_variants(amount):
    try:
        f = float(amount)
    except (TypeError, ValueError):
        return []
    out = {("%g" % f), f"{f:,.0f}", f"{f:,.2f}".rstrip("0").rstrip(".")}
    if f == int(f):
        out.add(str(int(f)))
    return sorted(out)


def label_and_amount_in_quote(quote, label, amount=None):
    """1 when the event label and (if claimed) amount appear in its quote (F38)."""
    q = (quote or "").casefold()
    lab = (label or "").strip().casefold()
    if not lab or lab not in q:
        return 0
    if amount is None or (isinstance(amount, str) and not amount.strip()):
        return 1
    squashed = q.replace(",", "")
    return 1 if any(v.replace(",", "") in squashed for v in _amount_variants(amount)) else 0


def empty_body_flag(body, min_chars=20):
    return 1 if len((body or "").strip()) < min_chars else 0


def short_body_flag(body, min_chars=80):
    return 1 if len(body or "") < min_chars else 0


def basis_from_heading(header=None, body_head=None, has_standalone=None, has_consolidated=None):
    """Re-tag basis from the chunk's own heading (F37). Returns (basis, source)."""
    for source, text in (("heading", header), ("body_head", body_head)):
        low = (text or "").casefold()
        hits = [(low.find(w), w) for w in STANDARD_BASES if w in low]
        if hits:
            return min(hits)[1], source
    if bool(has_standalone) != bool(has_consolidated):
        return ("standalone" if has_standalone else "consolidated"), "doc_flags"
    return "unknown", "unresolved"


def resolve_isin(symbol, on_date, company_rows):
    """ISIN for a symbol on a date from pilot3.company rows (F24)."""
    rows = [r for r in company_rows if r.get("symbol") == symbol and r.get("isin")]
    distinct = {r["isin"] for r in rows}
    if len(distinct) == 1:
        return next(iter(distinct))
    day = str(on_date or "")[:10]
    for r in rows:
        lo, hi = r.get("isin_from") or "", r.get("isin_to") or "9999-12-31"
        if lo and hi and lo <= day <= hi:
            return r["isin"]
    started = [r for r in rows if r.get("isin_from") and day and r["isin_from"] <= day]
    if started:
        return max(started, key=lambda r: r["isin_from"])["isin"]
    # Rows predating the earliest held window belong to the earliest ISIN
    # (pilot3 windows start 2019-01-01; earlier kpi rows are that instrument).
    dated = [r for r in rows if r.get("isin_from")]
    if dated:
        return min(dated, key=lambda r: r["isin_from"])["isin"]
    return rows[0]["isin"] if rows else None


# ---------------------------------------------------------------------------
# SQLite protocol-A helpers
# ---------------------------------------------------------------------------

def _connect_ro(path):
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)


def _table_exists(con, table):
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?",
        (table,)).fetchone() is not None


def _cols(con, table):
    return [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]


def _new_sqlite(path):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        p.unlink()
    con = sqlite3.connect(str(p))
    con.isolation_level = None
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("PRAGMA synchronous=OFF")
    con.execute("PRAGMA temp_store=MEMORY")
    con.execute("PRAGMA cache_size=-200000")
    con.execute("BEGIN")
    return con


def _finish_sqlite(con, run, indexes=(), notes=None):
    for stmt in indexes:
        con.execute(stmt)
    con.execute("ANALYZE")
    con.execute("COMMIT")
    run.finish(con, bytes_written=None, notes=notes)
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()


def _create_like(src, dst, table, extra_cols=()):
    row = src.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if row and row[0]:
        dst.execute(row[0])
    else:
        defs = ", ".join(
            f'"{r[1]}" {r[2] or "TEXT"}' for r in src.execute(f'PRAGMA table_info("{table}")'))
        dst.execute(f'CREATE TABLE "{table}" ({defs})')
    for col, typ in extra_cols:
        dst.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {typ}')


def _limit_sql(limit):
    return f" LIMIT {int(limit)}" if limit and int(limit) > 0 else ""


def _insert_rows(dst, table, cols, rows):
    marks = ",".join("?" for _ in cols)
    collist = ",".join(f'"{c}"' for c in cols)
    dst.executemany(f'INSERT INTO "{table}" ({collist}) VALUES ({marks})', rows)


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def build_concall_clean(src_path, dst_path, limit=0, run_id=None):
    """F18/F35 clean concall copy. Returns row counts."""
    src = _connect_ro(src_path)
    run = BuildRun.start(method="silo_hygiene concall clean (F18/F35)", script=__file__,
                         reason="dedupe cc_items, gate value_in_quote/direction_supported, flag period mis-tags",
                         input_files=[src_path], run_id=run_id)
    dst = _new_sqlite(dst_path)
    run.write(dst)
    counts = {}
    _create_like(src, dst, "cc_docs", (("period_flag", "TEXT"), ("run_id", "TEXT"), ("src_row", "TEXT")))
    _create_like(src, dst, "cc_items", (("value_in_quote", "INTEGER"), ("direction_supported", "INTEGER"),
                                        ("run_id", "TEXT"), ("src_row", "TEXT")))
    if _table_exists(src, "cc_item_checks"):
        _create_like(src, dst, "cc_item_checks", (("run_id", "TEXT"), ("src_row", "TEXT")))

    docs = src.execute(
        "SELECT * FROM cc_docs ORDER BY doc_id" + _limit_sql(limit)).fetchall()
    doc_cols = _cols(src, "cc_docs")
    di = {c: i for i, c in enumerate(doc_cols)}
    out_docs = []
    for r in docs:
        flag = period_mismatch_flag(r[di["filed_at"]], r[di["period_q"]], r[di["period_fy"]]) \
            if {"filed_at", "period_q", "period_fy"} <= set(doc_cols) else None
        out_docs.append(tuple(r) + (flag, run.run_id, f"cc_docs:{r[di['doc_id']]}"))
    _insert_rows(dst, "cc_docs", doc_cols + ["period_flag", "run_id", "src_row"], out_docs)
    counts["cc_docs"] = len(out_docs)
    counts["cc_docs_period_flagged"] = sum(1 for r in out_docs if r[len(doc_cols)])

    item_sql = (
        "SELECT i.*, coalesce(c.value_in_quote,0), coalesce(c.direction_supported,0) "
        "FROM cc_items i LEFT JOIN cc_item_checks c "
        "ON c.doc_id=i.doc_id AND c.list_name=i.list_name AND c.idx=i.idx "
        "WHERE coalesce(c.value_in_quote,0)=1 AND coalesce(c.direction_supported,0)=1 "
        "ORDER BY i.doc_id, i.list_name, i.quote, i.metric, i.value, i.idx")
    item_cols = _cols(src, "cc_items")
    ii = {c: i for i, c in enumerate(item_cols)}
    doc_ids = {r[di["doc_id"]] for r in docs}
    seen, out_items = set(), []
    for r in src.execute(item_sql):
        if limit and r[ii["doc_id"]] not in doc_ids:
            continue
        key = dedup_key(r[ii["doc_id"]], r[ii["list_name"]], r[ii["quote"]], r[ii["metric"]], r[ii["value"]])
        if key in seen:
            continue
        seen.add(key)
        base = tuple(r[:len(item_cols)])
        out_items.append(base + (r[len(item_cols)], r[len(item_cols) + 1], run.run_id,
                                 f"cc_items:{r[ii['doc_id']]}:{r[ii['list_name']]}:{r[ii['idx']]}"))
    _insert_rows(dst, "cc_items",
                 item_cols + ["value_in_quote", "direction_supported", "run_id", "src_row"], out_items)
    counts["cc_items_clean"] = len(out_items)

    if _table_exists(src, "cc_item_checks"):
        chk_cols = _cols(src, "cc_item_checks")
        keep = [r for r in src.execute("SELECT * FROM cc_item_checks ORDER BY doc_id, list_name, idx")
                if not limit or r[0] in doc_ids]
        _insert_rows(dst, "cc_item_checks", chk_cols + ["run_id", "src_row"],
                     [tuple(r) + (run.run_id, f"cc_item_checks:{r[0]}:{r[1]}:{r[2]}") for r in keep])
        counts["cc_item_checks"] = len(keep)
    src.close()
    _finish_sqlite(dst, run, (
        'CREATE INDEX idx_cc_docs_doc ON cc_docs(doc_id)',
        'CREATE INDEX idx_cc_items_doc ON cc_items(doc_id, list_name)',
        'CREATE INDEX idx_cc_items_isin ON cc_items(isin, filed_at)',
    ), notes="FTS tables not copied; rebuild at assembly")
    return counts


def build_pilot3_clean(src_path, dst_path, limit=0, run_id=None):
    """F24 clean pilot3 copy: NULL isin backfilled from company."""
    src = _connect_ro(src_path)
    run = BuildRun.start(method="silo_hygiene pilot3 clean (F24)", script=__file__,
                         reason="backfill kpi_series/transcript_statement isin from company",
                         input_files=[src_path], run_id=run_id)
    dst = _new_sqlite(dst_path)
    run.write(dst)
    counts = {}
    comp_cols = _cols(src, "company")
    comp_rows = [dict(zip(comp_cols, r)) for r in src.execute("SELECT * FROM company")]
    _create_like(src, dst, "company", (("run_id", "TEXT"), ("src_row", "TEXT")))
    _insert_rows(dst, "company", comp_cols + ["run_id", "src_row"],
                 [tuple(r[c] for c in comp_cols) + (run.run_id, f"company:{r['symbol']}:{r['isin']}")
                  for r in comp_rows])
    counts["company"] = len(comp_rows)
    for table, date_col, order_by in (
            ("kpi_series", "as_of_date", "symbol, fiscal_period, metric, id"),
            ("transcript_statement", "call_date", "symbol, doc_key, seq, id")):
        cols = _cols(src, table)
        ci = {c: i for i, c in enumerate(cols)}
        _create_like(src, dst, table, (("run_id", "TEXT"), ("src_row", "TEXT")))
        rows, backfilled = [], 0
        for r in src.execute(f'SELECT * FROM "{table}" ORDER BY {order_by}' + _limit_sql(limit)):
            r = list(r)
            if "isin" in ci and r[ci["isin"]] is None:
                isin = resolve_isin(r[ci["symbol"]], r[ci[date_col]] if date_col in ci else None, comp_rows)
                if isin:
                    r[ci["isin"]] = isin
                    backfilled += 1
            rid = r[ci["id"]] if "id" in ci else r[ci["symbol"]]
            rows.append(tuple(r) + (run.run_id, f"{table}:{rid}"))
        _insert_rows(dst, table, cols + ["run_id", "src_row"], rows)
        counts[table] = len(rows)
        counts[f"{table}_isin_backfilled"] = backfilled
    src.close()
    _finish_sqlite(dst, run, (
        'CREATE INDEX idx_kpi_symbol ON kpi_series(symbol, fiscal_period)',
        'CREATE INDEX idx_ts_symbol ON transcript_statement(symbol, doc_key)',
    ), notes="only company/kpi_series/transcript_statement copied")
    return counts


def build_results_notes_clean(src_path, dst_path, limit=0, run_id=None):
    """F37 clean results-notes copy: basis_clean + short_body_flag."""
    src = _connect_ro(src_path)
    run = BuildRun.start(method="silo_hygiene results_notes clean (F37)", script=__file__,
                         reason="re-tag basis from own page heading, flag short bodies",
                         input_files=[src_path], run_id=run_id)
    dst = _new_sqlite(dst_path)
    run.write(dst)
    counts = {}
    doc_cols = _cols(src, "docs")
    _create_like(src, dst, "docs", (("run_id", "TEXT"), ("src_row", "TEXT")))
    note_cols = _cols(src, "notes")
    ni = {c: i for i, c in enumerate(note_cols)}
    _create_like(src, dst, "notes", (("basis_clean", "TEXT"), ("basis_source", "TEXT"),
                                     ("short_body_flag", "INTEGER"), ("run_id", "TEXT"), ("src_row", "TEXT")))
    notes = src.execute(
        "SELECT * FROM notes ORDER BY news_id, chunk_id" + _limit_sql(limit)).fetchall()
    news_ids = sorted({r[ni["news_id"]] for r in notes})
    doc_flags = {}
    if news_ids:
        dcols = {c: i for i, c in enumerate(doc_cols)}
        for i in range(0, len(news_ids), 500):
            chunk = news_ids[i:i + 500]
            marks = ",".join("?" for _ in chunk)
            for r in src.execute(f"SELECT * FROM docs WHERE news_id IN ({marks})", chunk):
                doc_flags[r[dcols["news_id"]]] = (r[dcols["has_standalone"]], r[dcols["has_consolidated"]])
    out, retagged = [], 0
    for r in notes:
        hs, hc = doc_flags.get(r[ni["news_id"]], (None, None))
        basis_clean, source = basis_from_heading(r[ni["header"]], (r[ni["body"]] or "")[:500], hs, hc)
        if str(r[ni["basis"]]).strip().lower() != basis_clean:
            retagged += 1
        out.append(tuple(r) + (basis_clean, source,
                              short_body_flag(r[ni["body"]]), run.run_id,
                              f"notes:{r[ni['chunk_id']]}"))
    _insert_rows(dst, "notes",
                 note_cols + ["basis_clean", "basis_source", "short_body_flag", "run_id", "src_row"], out)
    counts["notes"] = len(out)
    counts["notes_basis_retagged"] = retagged
    counts["notes_short_body"] = sum(1 for r in out if r[len(note_cols) + 2])
    docs = []
    for i in range(0, len(news_ids), 500):
        chunk = news_ids[i:i + 500]
        marks = ",".join("?" for _ in chunk)
        docs.extend(src.execute(
            f"SELECT * FROM docs WHERE news_id IN ({marks}) ORDER BY news_id", chunk).fetchall())
    docs.sort(key=lambda r: r[doc_cols.index("news_id")])
    _insert_rows(dst, "docs", doc_cols + ["run_id", "src_row"],
                 [tuple(r) + (run.run_id, f"docs:{r[0]}") for r in docs])
    counts["docs"] = len(docs)
    src.close()
    _finish_sqlite(dst, run, (
        'CREATE INDEX idx_notes_news ON notes(news_id, chunk_id)',
        'CREATE INDEX idx_notes_basis ON notes(basis_clean)',
    ), notes="FTS tables not copied; rebuild at assembly")
    return counts


def build_reading_flags(data_dir, dst_path, limit=0, run_id=None):
    """F36/F38/F39 flag tables into one new reading_flags.db."""
    data_dir = Path(data_dir)
    run = BuildRun.start(method="silo_hygiene reading flags (F36/F38/F39)", script=__file__,
                         reason="deck furniture, page evidence/garbled, policy label-in-quote, empty PIB bodies",
                         input_files=[], run_id=run_id)
    dst = _new_sqlite(dst_path)
    run.write(dst)
    counts = {}
    lim = _limit_sql(limit)

    dst.execute("""CREATE TABLE deck_furniture_flags (
        src_row TEXT, sha256 TEXT, page_no INTEGER, metric TEXT, value REAL,
        unit TEXT, reason TEXT, run_id TEXT)""")
    deck_path = data_dir / "deck_figures.db"
    furniture = []
    if deck_path.is_file():
        src = _connect_ro(deck_path)
        if _table_exists(src, "facts"):
            q = ("SELECT rowid, sha256, page_no, metric, value, unit FROM facts "
                 "WHERE lower(trim(metric)) IN ('page','page number','pagenumber','page_no','slide',"
                 "'slide number','slidenumber','agenda','agenda number') "
                 "OR (trim(metric)<>'' AND trim(metric) NOT GLOB '*[^0-9]*' "
                 "AND CAST(trim(metric) AS INTEGER)=page_no) "
                 "ORDER BY sha256, page_no, line_no" + lim)
            for rowid, sha, page_no, metric, value, unit in src.execute(q):
                if is_deck_furniture(metric, value, page_no):
                    furniture.append((f"facts:{rowid}", sha, page_no, metric, value, unit,
                                      "metric is a page/slide/agenda number, not a fact", run.run_id))
        src.close()
    _insert_rows(dst, "deck_furniture_flags",
                 ["src_row", "sha256", "page_no", "metric", "value", "unit", "reason", "run_id"], furniture)
    counts["deck_furniture_flags"] = len(furniture)

    dst.execute("""CREATE TABLE page_evidence_flags (
        src_table TEXT, src_row TEXT, page_evidence_ok INTEGER, garbled_flag INTEGER,
        reason TEXT, run_id TEXT)""")
    evidence = []
    pilot_path = _first_existing(data_dir, ("pilot3/pilot3.db", "pilot3.db"))
    if pilot_path is not None:
        src = _connect_ro(pilot_path)
        if _table_exists(src, "doc_page"):
            for doc_key, page, text in src.execute(
                    "SELECT doc_key, page, text FROM doc_page ORDER BY doc_key, page" + lim):
                ok, garb = page_evidence_ok(text), garbled_flag(text)
                evidence.append(("pilot3.doc_page", f"{doc_key}:{page}", ok, garb,
                                 "garbled page text" if garb else "readable page text", run.run_id))
        src.close()
    notes_path = data_dir / "results_notes.db"
    if notes_path.is_file():
        src = _connect_ro(notes_path)
        if _table_exists(src, "notes"):
            for chunk_id, body in src.execute(
                    "SELECT chunk_id, body FROM notes ORDER BY chunk_id" + lim):
                ok, garb = page_evidence_ok(body), garbled_flag(body)
                evidence.append(("results_notes.notes", f"notes:{chunk_id}", ok, garb,
                                 "garbled/short body" if garb else "readable body", run.run_id))
        src.close()
    _insert_rows(dst, "page_evidence_flags",
                 ["src_table", "src_row", "page_evidence_ok", "garbled_flag", "reason", "run_id"], evidence)
    counts["page_evidence_flags"] = len(evidence)

    dst.execute("""CREATE TABLE policy_flags (
        event_id INTEGER, label_in_quote INTEGER, amount_in_quote INTEGER,
        label_and_amount_in_quote INTEGER, reason TEXT, run_id TEXT)""")
    policy_rows = []
    ei_path = data_dir / "equity_intelligence.db"
    if ei_path.is_file():
        src = _connect_ro(ei_path)
        if _table_exists(src, "policy_events"):
            for eid, pname, amount, quote in src.execute(
                    "SELECT id, policy_name, amount_inr_crore, quote FROM policy_events ORDER BY id" + lim):
                lab = label_and_amount_in_quote(quote, pname, None)
                both = label_and_amount_in_quote(quote, pname, amount)
                amt = 1 if amount is None else both
                policy_rows.append((eid, lab, amt, both,
                                    "label and amount stated in quote" if both else "label/amount inferred, not in quote",
                                    run.run_id))
        src.close()
    _insert_rows(dst, "policy_flags",
                 ["event_id", "label_in_quote", "amount_in_quote",
                  "label_and_amount_in_quote", "reason", "run_id"], policy_rows)
    counts["policy_flags"] = len(policy_rows)
    counts["policy_flags_failed"] = sum(1 for r in policy_rows if not r[3])

    dst.execute("""CREATE TABLE pib_flags (
        prid INTEGER, empty_body_flag INTEGER, body_chars INTEGER, reason TEXT, run_id TEXT)""")
    pib_rows = []
    if ei_path.is_file():
        src = _connect_ro(ei_path)
        if _table_exists(src, "pib_releases"):
            for prid, body in src.execute(
                    "SELECT prid, body FROM pib_releases ORDER BY prid" + lim):
                flag = empty_body_flag(body)
                pib_rows.append((prid, flag, len(body or ""),
                                 "metadata only, no body; drop or refetch" if flag else "body present",
                                 run.run_id))
        src.close()
    _insert_rows(dst, "pib_flags", ["prid", "empty_body_flag", "body_chars", "reason", "run_id"], pib_rows)
    counts["pib_flags"] = len(pib_rows)
    counts["pib_empty_bodies"] = sum(r[1] for r in pib_rows)
    _finish_sqlite(dst, run, (
        'CREATE INDEX idx_policy_flags_event ON policy_flags(event_id)',
        'CREATE INDEX idx_pib_flags_prid ON pib_flags(prid)',
    ), notes="helpers: is_deck_furniture/page_evidence_ok/label_and_amount_in_quote")
    return counts


# ---------------------------------------------------------------------------
# Cleanup inventory (F29/F31/F32/F34) — dry-run by default
# ---------------------------------------------------------------------------

def _first_existing(base, rels):
    for rel in rels:
        p = Path(base) / rel
        if p.is_file():
            return p
    return None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cleanup_inventory(data_dir, *, t238_dir=Path("D:/RealityEngine/t238"),
                      drive_index_dir=Path("D:/RealityEngine/drive_index"),
                      outside_doc_dir=Path("D:/RealityEngine/outside_doc")):
    """Stat-only inventory with an action per item; deletes nothing."""
    data_dir = Path(data_dir)
    items = []
    snap_dir = data_dir / "snapshots"
    snaps = sorted(p.name for p in snap_dir.glob("truth_*.duckdb")) if snap_dir.is_dir() else []
    keep = set(PROTECTED_SNAPSHOTS) | set(sorted(snaps, reverse=True)[:2])
    for name in snaps:
        if name in PROTECTED_SNAPSHOTS:
            action = "keep_live"
        elif name in ARCHIVE_SNAPSHOTS or name not in keep:
            action = "archive_gdrive"
        else:
            action = "keep_live"
        p = snap_dir / name
        items.append({"path": str(p), "action": action, "bytes": p.stat().st_size,
                      "detail": "SSD protocol rule 13: latest two snapshots stay local"})
    deck_n, deck_n2 = Path(t238_dir) / "deck_n.db", Path(t238_dir) / "deck_n2.db"
    if deck_n2.is_file():
        same_size = deck_n.is_file() and deck_n.stat().st_size == deck_n2.stat().st_size
        same = same_size and (_sha256_file(deck_n) == _sha256_file(deck_n2))
        items.append({"path": str(deck_n2), "action": "delete_duplicate" if same else "flag_duplicate_unconfirmed",
                      "bytes": deck_n2.stat().st_size,
                      "detail": f"sha256-equal to deck_n.db: {same} (deck_n bytes="
                                f"{deck_n.stat().st_size if deck_n.is_file() else None})"})
    parquet_dir = data_dir / "parquet"
    if parquet_dir.is_dir():
        files = sorted(parquet_dir.glob("*"))
        items.append({"path": str(parquet_dir), "action": "flag_stale",
                      "bytes": sum(p.stat().st_size for p in files if p.is_file()),
                      "detail": f"{len(files)} stale Aug-Sep 2026 exports; remove or refresh"})
    pilot_notes = data_dir / "pilot/results_notes.db"
    items.append({"path": str(pilot_notes),
                  "action": "flag_stale" if pilot_notes.is_file() else "absent_ok",
                  "bytes": pilot_notes.stat().st_size if pilot_notes.is_file() else 0,
                  "detail": "stale duplicate beside live results_notes.db" if pilot_notes.is_file()
                  else "no stale pilot/results_notes.db present"})
    pre = sorted(data_dir.glob("master_companies_pre_*.db"))
    items.append({"path": str(data_dir / "master_companies_pre_*.db"),
                  "action": "flag_stale" if pre else "absent_ok",
                  "bytes": sum(p.stat().st_size for p in pre),
                  "detail": f"{len(pre)} pre_* master copies inside live data dir: {[p.name for p in pre]}"})
    for p in pre:
        items.append({"path": str(p), "action": "flag_stale", "bytes": p.stat().st_size,
                      "detail": "retired master copy beside live stores"})
    for name, detail in (("doc_locations.db", "2,822 drive_unlinked of 235,010 linked; refresh on sync pass"),
                         ("raw_to_drive.db", "12 missing of 593,975; reconcile on sync pass")):
        p = Path(drive_index_dir) / name
        items.append({"path": str(p), "action": "check_on_sync" if p.is_file() else "missing",
                      "bytes": p.stat().st_size if p.is_file() else 0, "detail": detail})
    ratings = Path(outside_doc_dir) / "ratings_p20only_2026-11-09.db"
    items.append({"path": str(ratings),
                  "action": "flag_stale" if ratings.is_file() else "absent_ok",
                  "bytes": ratings.stat().st_size if ratings.is_file() else 0,
                  "detail": "stale ratings copy beside outside_doc/ratings.db"})
    vector_gemma = data_dir / "vector_index_gemma/chunk_vectors.npy"
    if vector_gemma.is_file():
        items.append({"path": str(vector_gemma), "action": "flag_stale",
                      "bytes": vector_gemma.stat().st_size,
                      "detail": "float32 with mostly uncomputed slots (F32 rule 14); rebuild float16 deferred"})
    return {"items": items, "dry_run": True,
            "note": "Phase 1 inventory only; --apply-cleanup archives to gdrive: before any removal"}


def _archive_to_gdrive(path):
    rclone = shutil.which("rclone")
    if not rclone:
        raise RuntimeError(f"rclone not found; refusing to delete {path} without a Drive archive copy")
    remote = f"gdrive:InfoDiffusion_archive/{Path(path).name}"
    subprocess.run([rclone, "copyto", str(path), remote], check=True,
                   capture_output=True, text=True, timeout=3600)
    return remote


def apply_cleanup(inventory):
    """Execute archive/delete actions. Protected snapshots are never touched."""
    performed = []
    for item in inventory.get("items", []):
        path = Path(item.get("path", ""))
        action = item.get("action", "")
        if Path(path).name in PROTECTED_SNAPSHOTS:
            performed.append({"path": str(path), "result": "refused_protected"})
            continue
        if action == "archive_gdrive" and path.is_file():
            remote = _archive_to_gdrive(path)
            path.unlink()
            performed.append({"path": str(path), "result": f"archived to {remote} then removed"})
        elif action == "delete_duplicate" and path.is_file():
            twin = path.with_name(path.name.replace("deck_n2", "deck_n"))
            if not (twin.is_file() and twin.stat().st_size == path.stat().st_size
                    and _sha256_file(twin) == _sha256_file(path)):
                raise RuntimeError(f"duplicate not confirmed by size+sha256 for {path}; refusing delete")
            path.unlink()
            performed.append({"path": str(path), "result": "duplicate deleted (twin deck_n.db kept)"})
        else:
            performed.append({"path": str(path), "result": f"skipped ({action or 'no action'})"})
    return performed


# ---------------------------------------------------------------------------
# Orchestration / CLI
# ---------------------------------------------------------------------------

def resolve_data_dir(explicit=None):
    if explicit:
        return Path(explicit)
    env = os.environ.get("W1_DATA") or os.environ.get("REALITY_DATA_ROOT")
    if env and (Path(env) / "concall_facts.db").is_file():
        return Path(env)
    for cand in DEFAULT_DATA_CANDIDATES:
        if (cand / "concall_facts.db").is_file():
            return cand
    return DEFAULT_DATA_CANDIDATES[-1]


def build_all(data_dir, out_dir, limit=0, apply_cleanup_flag=False):
    data_dir, out_dir = Path(data_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {"data_dir": str(data_dir), "out_dir": str(out_dir), "limit": limit, "builders": {}}
    concall = data_dir / "concall_facts.db"
    if concall.is_file():
        summary["builders"]["concall_facts_clean"] = build_concall_clean(
            concall, out_dir / "concall_facts_clean.db", limit=limit)
    else:
        summary["builders"]["concall_facts_clean"] = {"skipped": f"missing {concall}"}
    pilot = _first_existing(data_dir, ("pilot3/pilot3.db", "pilot3.db"))
    if pilot is not None:
        summary["builders"]["pilot3_clean"] = build_pilot3_clean(
            pilot, out_dir / "pilot3_clean.db", limit=limit)
    else:
        summary["builders"]["pilot3_clean"] = {"skipped": "missing pilot3.db"}
    notes = data_dir / "results_notes.db"
    if notes.is_file():
        summary["builders"]["results_notes_clean"] = build_results_notes_clean(
            notes, out_dir / "results_notes_clean.db", limit=limit)
    else:
        summary["builders"]["results_notes_clean"] = {"skipped": f"missing {notes}"}
    summary["builders"]["reading_flags"] = build_reading_flags(data_dir, out_dir / "reading_flags.db", limit=limit)
    inv = cleanup_inventory(data_dir)
    (out_dir / "cleanup_inventory.json").write_text(
        json.dumps(inv, indent=1), encoding="utf-8")
    summary["cleanup_items"] = len(inv["items"])
    if apply_cleanup_flag:
        summary["cleanup_performed"] = apply_cleanup(inv)
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m reality_engine.research.silo_hygiene")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--limit", type=int, default=0, help="rows per table in slice builds (0 = all)")
    ap.add_argument("--data-dir", default=None)
    ap.add_argument("--dry-run", action="store_true", help="default: inventory only, no deletes")
    ap.add_argument("--apply-cleanup", action="store_true",
                    help="archive time-expired snapshots to gdrive: and delete confirmed duplicates")
    args = ap.parse_args(argv)
    summary = build_all(resolve_data_dir(args.data_dir), args.out_dir,
                        limit=args.limit, apply_cleanup_flag=args.apply_cleanup)
    print(json.dumps(summary, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
