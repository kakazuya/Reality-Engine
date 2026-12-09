"""BSE annual-report backfill 2010-2020 (T-303, W4 Protocol A).

Indexes ALL ``bse_annual_reports`` rows for ``2010..2020`` (about 39,105
rows, read-only from ``equity_intelligence.db`` through ``connect_ro``) and
cheaply extracts compact text for the chosen scope into one small store,
default ``D:/RealityEngine/w4_sources/ar_2010_2020.db``:

- ``ar_index``: one row per ``bse_annual_reports`` row joined to
  ``master_companies`` (ISIN, symbol, name, sector, Nifty500 / F&O flags),
  with the PDF URL and the point-in-time date.
- ``ar_texts``: for the extraction scope, the whole PDF text stored ONLY as
  ``zlib`` level-6 bytes (``text_zlib``; a 6 MB, 140-page PDF becomes about
  106 KB, roughly 50x smaller than the raw PDF), a compact ``mda_excerpt``
  (<= 4,000 chars), page count, text hash and an extraction ``status``.
- ``dated_items``: the standard W4 rows (``source_name='bse_ar'``,
  ``doc_kind='annual_report'``) so W2/W3 query every ``w4_sources/*.db``
  uniformly. ``body`` is only the <= 4,000-char excerpt (or a one-line
  summary when the PDF was not extracted); the full text lives compressed in
  ``ar_texts``.
- ``build_run`` and ``w4_build_meta`` audit tables. ``ar_index``,
  ``ar_texts`` and ``dated_items`` all carry ``run_id`` plus ``src_doc`` /
  ``src_row`` (``src_doc`` = PDF URL, ``src_row`` = ``scripcode|year|
  file_key``), so ``check_source_columns`` returns ``[]`` for each.

Point-in-time rule: ``published_at`` / ``published_date`` come from
``bse_annual_reports.dt_tm`` (the BSE upload time), NEVER from
``fetched_at``; ``timestamp_origin='source'``. A row with no parseable
``dt_tm`` or no ``file_name`` stays in ``ar_index`` with ``published_date``
NULL (nothing is invented), is never extracted and gets no ``dated_items`` row.

SSD discipline (``docs/SSD_WRITE_PROTOCOL.md``): PDFs are downloaded and
parsed in memory (``pymupdf``, ``pypdf`` fallback); no PDF or temp file is
ever written. Every checkpoint (``--checkpoint-every``) is a small
Protocol-A ``<out stem>.parts/part_NNNNN.db`` of the newly extracted rows
only (never a rewrite of the growing store). The final build streams the
existing store, the parts and the new rows, sorted, into a fresh
``<out>.tmp`` (``journal_mode=OFF`` / ``synchronous=OFF``, 50,000-row
batches for the small tables, byte-bounded batches for text, indexes AFTER
the load, ``ANALYZE``, ``journal_mode=DELETE``), swaps it in with
``os.replace`` and removes the parts. Existing stores are read through
``connect_ro`` only. An interrupted run leaves its parts; ``--resume`` skips
every ``(scripcode, file_key)`` already ``ok`` (or deterministically
``no_text``) in the store or the parts.

Downloads use ``https://www.bseindia.com/bseplus/AnnualReport/{scripcode}/
{file_name}`` with ``Referer: https://www.bseindia.com/`` via ``curl_cffi``
Chrome impersonation (``requests`` fallback); ``http_get`` is injectable
for tests.
"""
from __future__ import annotations

import argparse
import hashlib
import heapq
import io
import json
import os
import re
import sqlite3
import sys
import time
import zlib
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from reality_engine.db.readonly import connect_ro
from reality_engine.ingestion.w4_store import (
    BATCH_SIZE,
    CREATE_DATED_ITEMS_SQL,
    CREATE_META_SQL,
    DEFAULT_MASTER_DB,
    INSERT_DATED_SQL,
    INSERT_META_SQL,
    W4_ROOT,
    ensure_iso_date,
    sha256_text,
    utc_now_iso,
)
from reality_engine.research.build_run import BuildRun

__all__ = [
    "SOURCE_NAME", "DOC_KIND", "PDF_URL_TEMPLATE", "REFERER", "DEFAULT_OUT",
    "SCOPES", "SKIP_STATUSES", "MAX_TEXT_CHARS", "MDA_EXCERPT_CHARS", "ZLIB_LEVEL",
    "AR_INDEX_COLUMNS", "AR_TEXT_COLUMNS", "Extracted",
    "pdf_url_for", "parse_dt_tm", "load_index_rows", "in_scope",
    "clean_text", "find_mda_excerpt", "extract_pdf_text", "compress_text",
    "decompress_text", "make_http_get", "build_text_row", "run_extraction",
    "build_index_rows", "build_dated_rows", "write_ar_store", "main",
]

SOURCE_NAME = "bse_ar"
DOC_KIND = "annual_report"
PDF_URL_TEMPLATE = "https://www.bseindia.com/bseplus/AnnualReport/{scripcode}/{file_name}"
REFERER = "https://www.bseindia.com/"
DEFAULT_OUT = str(W4_ROOT / "ar_2010_2020.db")

SCOPES = ("nifty500_fno", "nifty500", "all", "index_only")
#: Statuses a resume does not redo: ``ok`` and ``no_text`` (a scanned PDF
#: with no text layer: re-downloading gives the same answer). Fetch and
#: parse errors are retried.
SKIP_STATUSES = ("ok", "no_text")

MAX_TEXT_CHARS = 2_000_000
MDA_EXCERPT_CHARS = 4_000
BODY_MAX_CHARS = 4_000
ZLIB_LEVEL = 6
MAX_PDF_BYTES = 150 * 1024 * 1024
#: Rows / bytes per insert batch for the wide ``ar_texts`` BLOB table.
TEXT_BATCH_ROWS = 2_000
TEXT_BATCH_BYTES = 64 * 1024 * 1024
FETCH_PAGE = 200

AR_INDEX_COLUMNS = (
    "scripcode", "year", "file_name", "file_key", "pdf_url", "dt_tm", "published_date",
    "timestamp_origin", "isin", "symbol", "company_name", "sector", "industry",
    "is_nifty500", "is_fno_eligible", "fetched_at", "run_id", "src_doc", "src_row",
)
AR_TEXT_COLUMNS = (
    "scripcode", "year", "file_key", "isin", "symbol", "published_date", "published_at",
    "timestamp_origin", "fetched_at", "pdf_url", "pdf_bytes", "page_count", "text_chars",
    "text_sha256", "text_zlib", "mda_excerpt", "status", "run_id", "src_doc", "src_row",
)
DATED_ITEMS_COLUMNS = (
    "source_name", "doc_kind", "published_at", "published_date", "timestamp_origin",
    "fetched_at", "url", "pdf_url", "title", "body", "content_hash", "symbols_json",
    "isins_json", "sectors_json", "extra_json", "run_id", "src_doc", "src_row",
)

CREATE_AR_INDEX = """CREATE TABLE ar_index (
    scripcode TEXT NOT NULL,
    year TEXT NOT NULL,
    file_name TEXT,
    file_key TEXT NOT NULL,
    pdf_url TEXT,
    dt_tm TEXT,
    published_date TEXT,
    timestamp_origin TEXT,
    isin TEXT,
    symbol TEXT,
    company_name TEXT,
    sector TEXT,
    industry TEXT,
    is_nifty500 INTEGER,
    is_fno_eligible INTEGER,
    fetched_at TEXT,
    run_id TEXT NOT NULL,
    src_doc TEXT NOT NULL,
    src_row TEXT NOT NULL
)"""

CREATE_AR_TEXTS = """CREATE TABLE ar_texts (
    scripcode TEXT NOT NULL,
    year TEXT NOT NULL,
    file_key TEXT NOT NULL,
    isin TEXT,
    symbol TEXT,
    published_date TEXT,
    published_at TEXT,
    timestamp_origin TEXT,
    fetched_at TEXT NOT NULL,
    pdf_url TEXT,
    pdf_bytes INTEGER,
    page_count INTEGER,
    text_chars INTEGER,
    text_sha256 TEXT,
    text_zlib BLOB,
    mda_excerpt TEXT,
    status TEXT NOT NULL,
    run_id TEXT NOT NULL,
    src_doc TEXT NOT NULL,
    src_row TEXT NOT NULL
)"""

INSERT_INDEX = (
    f"INSERT INTO ar_index ({', '.join(AR_INDEX_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(AR_INDEX_COLUMNS))})"
)
INSERT_TEXT = (
    f"INSERT INTO ar_texts ({', '.join(AR_TEXT_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(AR_TEXT_COLUMNS))})"
)

_TEXT_KEY = (AR_TEXT_COLUMNS.index("scripcode"), AR_TEXT_COLUMNS.index("file_key"))
_T = {name: i for i, name in enumerate(AR_TEXT_COLUMNS)}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def pdf_url_for(scripcode: Any, file_name: Any) -> str | None:
    """Download URL for one report, ``None`` when either part is missing."""
    code = "" if scripcode is None else str(scripcode).strip()
    name = "" if file_name is None else str(file_name).strip()
    if not code or not name:
        return None
    return PDF_URL_TEMPLATE.format(scripcode=code, file_name=name)


def parse_dt_tm(value: Any) -> tuple[str, str] | None:
    """``bse_annual_reports.dt_tm`` -> ``(published_at, published_date)``.

    ``2012-03-26T00:00:00`` -> (``2012-03-26T00:00:00``, ``2012-03-26``).
    ``None`` for an empty, unparseable or implausible value (year before
    1990 or after this year): such a row is never dated, never invented.
    """
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    iso_date = ensure_iso_date(text)
    if not iso_date:
        return None
    if not (1990 <= int(iso_date[:4]) <= datetime.now(timezone.utc).year):
        return None
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text)
        return parsed.replace(tzinfo=None).isoformat(timespec="seconds"), iso_date
    except ValueError:
        return f"{iso_date}T00:00:00", iso_date


def _flag(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return 1 if int(value) else 0
    except (TypeError, ValueError):
        return None


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def load_index_rows(master_db: str | Path, start_year: int, end_year: int) -> list[dict]:
    """``bse_annual_reports`` for ``start_year..end_year`` joined to
    ``master_companies`` on ``bse_code`` (LEFT JOIN: unmapped reports stay),
    read-only via ``connect_ro``. First row wins per ``(scripcode, file_key)``."""
    con = connect_ro(Path(master_db))
    try:
        cur = con.execute(
            "SELECT b.scripcode, b.year, b.file_name, b.file_key, b.dt_tm, b.fetched_at, "
            "m.isin, m.nse_symbol, m.company_name, m.sector, m.industry, "
            "m.is_nifty500, m.is_fno_eligible "
            "FROM bse_annual_reports b LEFT JOIN master_companies m ON m.bse_code = b.scripcode "
            "WHERE b.year BETWEEN ? AND ? ORDER BY b.scripcode, b.file_key",
            (str(int(start_year)), str(int(end_year))),
        )
        rows = cur.fetchall()
    finally:
        con.close()
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for (scripcode, year, file_name, file_key, dt_tm, fetched_at, isin, symbol, name,
         sector, industry, n500, fno) in rows:
        scripcode = _clean(scripcode)
        file_key = _clean(file_key)
        if not scripcode or not file_key or (scripcode, file_key) in seen:
            continue
        seen.add((scripcode, file_key))
        out.append({
            "scripcode": scripcode, "year": _clean(year) or "", "file_name": _clean(file_name),
            "file_key": file_key, "dt_tm": _clean(dt_tm), "fetched_at": _clean(fetched_at),
            "isin": _clean(isin), "symbol": _clean(symbol), "company_name": _clean(name),
            "sector": _clean(sector), "industry": _clean(industry),
            "is_nifty500": _flag(n500), "is_fno_eligible": _flag(fno),
        })
    return out


def in_scope(row: dict, scope: str) -> bool:
    """Whether an index row belongs to the extraction ``scope``."""
    if scope == "all":
        return True
    if scope == "nifty500":
        return row.get("is_nifty500") == 1
    if scope == "nifty500_fno":
        return row.get("is_nifty500") == 1 or row.get("is_fno_eligible") == 1
    return False


# --------------------------------------------------------------------------- #
# PDF text extraction (in memory only)
# --------------------------------------------------------------------------- #
class Extracted(NamedTuple):
    text: str
    page_count: int
    mda_excerpt: str
    engine: str


_SPACES_RE = re.compile(r"[ \t\u00a0\u2000-\u200b\u202f\u3000]+")
_NEWLINE_PAD_RE = re.compile(r" *\n *")
_BLANKS_RE = re.compile(r"\n{3,}")
_MDA_KEYWORDS = (
    re.compile(r"management(?:['’]s)?\s+discussion\s+(?:and|&)\s+analysis", re.IGNORECASE),
    re.compile(r"directors['’]?\s+report|report\s+of\s+the\s+directors|board['’]s\s+report", re.IGNORECASE),
    re.compile(r"financial\s+highlights", re.IGNORECASE),
)
_MAX_MDA_CANDIDATES = 25


def clean_text(text: str) -> str:
    """Strip NULs and carriage returns, collapse runs of spaces and blank lines."""
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").replace("\x0c", "\n")
    text = _SPACES_RE.sub(" ", text)
    text = _NEWLINE_PAD_RE.sub("\n", text)
    text = _BLANKS_RE.sub("\n\n", text)
    return text.strip()


def _prose_lines(snippet: str) -> int:
    return sum(1 for line in snippet.split("\n") if len(line.strip()) >= 40)


def find_mda_excerpt(text: str, limit: int = MDA_EXCERPT_CHARS) -> str:
    """Up to ``limit`` chars starting at the best "Management Discussion and
    Analysis", "Directors' Report" or "Financial Highlights" heading, else the
    opening of the report. A match whose following text is table-of-contents
    shaped (fewer than 3 prose-length lines) is skipped."""
    for pattern in _MDA_KEYWORDS:
        best: tuple[int, int] | None = None
        for count, match in enumerate(pattern.finditer(text)):
            if count >= _MAX_MDA_CANDIDATES:
                break
            snippet = text[match.start():match.start() + limit]
            score = _prose_lines(snippet)
            if score >= 3 and (best is None or score > best[0]):
                best = (score, match.start())
        if best is not None:
            return text[best[1]:best[1] + limit].strip()
    return text[:limit].strip()


def _pages_pymupdf(pdf_bytes: bytes, max_chars: int) -> tuple[list[str], int]:
    import pymupdf  # type: ignore[import-not-found]

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        pages: list[str] = []
        total = 0
        for page in doc:
            chunk = page.get_text("text")
            pages.append(chunk)
            total += len(chunk)
            if total >= max_chars:
                break
        return pages, doc.page_count
    finally:
        doc.close()


def _pages_pypdf(pdf_bytes: bytes, max_chars: int) -> tuple[list[str], int]:
    from pypdf import PdfReader  # type: ignore[import-not-found]

    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages: list[str] = []
    total = 0
    for page in reader.pages:
        chunk = page.extract_text() or ""
        pages.append(chunk)
        total += len(chunk)
        if total >= max_chars:
            break
    return pages, len(reader.pages)


def extract_pdf_text(pdf_bytes: bytes, max_chars: int = MAX_TEXT_CHARS) -> Extracted:
    """Text, page count and MD&A excerpt of an in-memory PDF.

    ``pymupdf`` first, ``pypdf`` when pymupdf is missing or cannot open the
    file. The cleaned text is cut at ``max_chars`` so a runaway scanned or
    junk PDF cannot bloat the store. Never writes a file. Raises
    ``ValueError`` when no engine can read the bytes."""
    errors: list[str] = []
    for engine, reader in (("pymupdf", _pages_pymupdf), ("pypdf", _pages_pypdf)):
        try:
            pages, page_count = reader(pdf_bytes, max_chars)
        except Exception as exc:  # noqa: BLE001 - try the next engine
            errors.append(f"{engine}: {exc}")
            continue
        text = clean_text("\n".join(pages))
        if len(text) > max_chars:
            text = text[:max_chars]
        return Extracted(text, int(page_count), find_mda_excerpt(text) if text else "", engine)
    raise ValueError("unreadable PDF (" + "; ".join(errors) + ")")


def compress_text(text: str) -> bytes:
    """``zlib`` level 6 of the UTF-8 text: the only form full text is stored in."""
    return zlib.compress(text.encode("utf-8"), ZLIB_LEVEL)


def decompress_text(blob: bytes) -> str:
    return zlib.decompress(blob).decode("utf-8")


# --------------------------------------------------------------------------- #
# HTTP (injectable)
# --------------------------------------------------------------------------- #
def make_http_get(retries: int = 3, backoff: float = 2.0,
                  sleeper: Callable[[float], None] = time.sleep) -> Callable[[str], bytes]:
    """``http_get(url) -> pdf bytes`` over one browser-impersonating session
    (``curl_cffi`` Chrome, ``requests`` fallback) with the BSE ``Referer``.
    Raises on a non-200, a non-PDF body or a body over ``MAX_PDF_BYTES``;
    a 404 is not retried."""
    try:
        from curl_cffi import requests as _cr  # type: ignore[import-not-found]

        session: Any = _cr.Session(impersonate="chrome")
    except ImportError:
        import requests

        session = requests.Session()

    def http_get(url: str) -> bytes:
        last: Exception | None = None
        for attempt in range(max(1, retries)):
            try:
                resp = session.get(url, headers={"Referer": REFERER}, timeout=60)
                status = getattr(resp, "status_code", 200)
                if status == 404:
                    raise LookupError(f"HTTP 404 for {url}")
                if status != 200:
                    raise RuntimeError(f"HTTP {status} for {url}")
                body = resp.content
                if len(body) > MAX_PDF_BYTES:
                    raise ValueError(f"PDF too large ({len(body)} bytes)")
                if not body.lstrip()[:5] == b"%PDF-":
                    raise ValueError("response is not a PDF")
                return body
            except LookupError:
                raise
            except Exception as exc:  # noqa: BLE001 - retry with backoff
                last = exc
                if attempt + 1 < retries:
                    sleeper(backoff * (attempt + 1))
        raise RuntimeError(f"download failed for {url}: {last}") from last

    return http_get


# --------------------------------------------------------------------------- #
# Row building
# --------------------------------------------------------------------------- #
def _src_row(row: dict) -> str:
    return f"{row['scripcode']}|{row['year']}|{row['file_key']}"


def build_text_row(row: dict, *, run_id: str, fetched_at: str,
                   pdf_bytes: bytes | None = None, error: str | None = None) -> tuple:
    """One ``ar_texts`` tuple (``AR_TEXT_COLUMNS`` order) for an index row.

    With ``pdf_bytes``: extract and compress. With ``error``: a status-only
    row (``fetch_error`` / ``parse_error``). An empty text layer gives status
    ``no_text``. Dates come from ``dt_tm`` only."""
    url = pdf_url_for(row["scripcode"], row["file_name"]) or ""
    parsed = parse_dt_tm(row.get("dt_tm"))
    published_at, published_date = parsed if parsed else (None, None)
    values: dict[str, Any] = {
        "scripcode": row["scripcode"], "year": row["year"], "file_key": row["file_key"],
        "isin": row.get("isin"), "symbol": row.get("symbol"),
        "published_date": published_date, "published_at": published_at,
        "timestamp_origin": "source" if parsed else None, "fetched_at": fetched_at,
        "pdf_url": url or None, "pdf_bytes": None, "page_count": None, "text_chars": None,
        "text_sha256": None, "text_zlib": None, "mda_excerpt": None, "status": "fetch_error",
        "run_id": run_id, "src_doc": url or _src_row(row), "src_row": _src_row(row),
    }
    if error is not None:
        values["status"] = error
    elif pdf_bytes is not None:
        values["pdf_bytes"] = len(pdf_bytes)
        try:
            extracted = extract_pdf_text(pdf_bytes)
        except ValueError as exc:
            values["status"] = f"parse_error: {str(exc)[:200]}"
        else:
            values["page_count"] = extracted.page_count
            values["text_chars"] = len(extracted.text)
            if extracted.text:
                values["text_sha256"] = sha256_text(extracted.text)
                values["text_zlib"] = compress_text(extracted.text)
                values["mda_excerpt"] = extracted.mda_excerpt
                values["status"] = "ok"
            else:
                values["status"] = "no_text"
    return tuple(values[c] for c in AR_TEXT_COLUMNS)


def build_index_rows(rows: list[dict], *, run_id: str) -> list[tuple]:
    """``ar_index`` tuples sorted by ``(scripcode, file_key)``."""
    out = []
    for row in sorted(rows, key=lambda r: (r["scripcode"], r["file_key"])):
        parsed = parse_dt_tm(row.get("dt_tm"))
        url = pdf_url_for(row["scripcode"], row["file_name"])
        out.append((
            row["scripcode"], row["year"], row["file_name"], row["file_key"], url,
            row.get("dt_tm"), parsed[1] if parsed else None, "source" if parsed else None,
            row.get("isin"), row.get("symbol"), row.get("company_name"), row.get("sector"),
            row.get("industry"), row.get("is_nifty500"), row.get("is_fno_eligible"),
            row.get("fetched_at"), run_id, url or _src_row(row), _src_row(row),
        ))
    return out


def _body_for(row: dict, text_info: tuple | None) -> str:
    name = row.get("company_name") or row.get("symbol") or row["scripcode"]
    if text_info and text_info[0]:
        return str(text_info[0])[:BODY_MAX_CHARS]
    state = "text extraction failed or empty" if text_info else "PDF indexed, text not extracted"
    return f"{name} ({row.get('symbol') or row['scripcode']}) annual report {row['year']}: {state}."


def build_dated_rows(rows: list[dict], text_infos: dict[tuple[str, str], tuple], *,
                     run_id: str) -> list[tuple]:
    """W4 ``dated_items`` tuples for every dated, downloadable report.

    ``text_infos`` maps ``(scripcode, file_key)`` to ``(mda_excerpt, status,
    page_count, text_chars, text_sha256, fetched_at)``. Undated rows (no
    valid ``dt_tm``) or rows without a ``file_name`` get no row. Sorted by
    ``(published_date, source_name, content_hash)`` and deduplicated on
    ``(source_name, url, content_hash)``."""
    seen: set[tuple[str, str, str]] = set()
    out: list[tuple] = []
    for row in rows:
        parsed = parse_dt_tm(row.get("dt_tm"))
        url = pdf_url_for(row["scripcode"], row["file_name"])
        if not parsed or not url:
            continue
        published_at, published_date = parsed
        info = text_infos.get((row["scripcode"], row["file_key"]))
        name = row.get("company_name") or row.get("symbol") or row["scripcode"]
        content_hash = hashlib.sha256(
            f"{SOURCE_NAME}|{DOC_KIND}|{row['scripcode']}|{row['year']}|{row['file_key']}".encode("utf-8")
        ).hexdigest()
        key = (SOURCE_NAME, url, content_hash)
        if key in seen:
            continue
        seen.add(key)
        sectors = sorted({s for s in (row.get("sector"), row.get("industry")) if s})
        extra = {
            "scripcode": row["scripcode"], "year": row["year"], "file_key": row["file_key"],
            "file_name": row["file_name"], "status": info[1] if info else "index_only",
            "page_count": info[2] if info else None, "text_chars": info[3] if info else None,
            "text_sha256": info[4] if info else None,
        }
        out.append((
            SOURCE_NAME, DOC_KIND, published_at, published_date, "source",
            (info[5] if info and info[5] else None) or row.get("fetched_at") or utc_now_iso(),
            url, url, f"{name} annual report {row['year']}", _body_for(row, info), content_hash,
            json.dumps([row["symbol"]] if row.get("symbol") else []),
            json.dumps([row["isin"]] if row.get("isin") else []),
            json.dumps(sectors, ensure_ascii=False), json.dumps(extra, sort_keys=True),
            run_id, url, _src_row(row),
        ))
    out.sort(key=lambda r: (r[3], r[0], r[10]))
    return out


# --------------------------------------------------------------------------- #
# Reading existing stores / parts (read-only) and Protocol-A writes
# --------------------------------------------------------------------------- #
def _parts_dir(out: Path) -> Path:
    return out.with_name(out.stem + ".parts")


def _part_files(out: Path) -> list[Path]:
    d = _parts_dir(out)
    return sorted(d.glob("part_*.db")) if d.is_dir() else []


def _has_texts_table(con: Any) -> bool:
    return bool(con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ar_texts'").fetchone())


def _done_keys(db_file: Path) -> set[tuple[str, str]]:
    """``(scripcode, file_key)`` already extracted (status in ``SKIP_STATUSES``)."""
    if not db_file.is_file():
        return set()
    con = connect_ro(db_file)
    try:
        if not _has_texts_table(con):
            return set()
        marks = ",".join("?" * len(SKIP_STATUSES))
        return {(r[0], r[1]) for r in con.execute(
            f"SELECT scripcode, file_key FROM ar_texts WHERE status IN ({marks})", SKIP_STATUSES)}
    finally:
        con.close()


def _iter_texts(db_file: Path) -> Iterator[tuple]:
    """Rows of ``ar_texts`` in ``(scripcode, file_key)`` order, read-only and
    keyset-paged so no single statement runs long and BLOBs stay bounded."""
    con = connect_ro(db_file)
    try:
        if not _has_texts_table(con):
            return
        cols = ", ".join(AR_TEXT_COLUMNS)
        last: tuple[str, str] | None = None
        while True:
            if last is None:
                page = con.execute(
                    f"SELECT {cols} FROM ar_texts ORDER BY scripcode, file_key LIMIT {FETCH_PAGE}"
                ).fetchall()
            else:
                page = con.execute(
                    f"SELECT {cols} FROM ar_texts WHERE (scripcode, file_key) > (?, ?) "
                    f"ORDER BY scripcode, file_key LIMIT {FETCH_PAGE}", last).fetchall()
            if not page:
                return
            for r in page:
                yield tuple(r)
            last = (page[-1][_TEXT_KEY[0]], page[-1][_TEXT_KEY[1]])
    finally:
        con.close()


def _insert_text_batches(db: sqlite3.Connection, rows: Iterable[tuple], *, restamp: str | None) -> int:
    """Insert ``ar_texts`` rows in row- and byte-bounded batches, one commit per
    batch. Returns the row count."""
    batch: list[tuple] = []
    size = 0
    total = 0
    for r in rows:
        if restamp is not None:
            r = r[:_T["run_id"]] + (restamp,) + r[_T["run_id"] + 1:]
        batch.append(r)
        size += len(r[_T["text_zlib"]] or b"") + len(r[_T["mda_excerpt"]] or "")
        if len(batch) >= TEXT_BATCH_ROWS or size >= TEXT_BATCH_BYTES:
            db.executemany(INSERT_TEXT, batch)
            db.commit()
            total += len(batch)
            batch, size = [], 0
    if batch:
        db.executemany(INSERT_TEXT, batch)
        db.commit()
        total += len(batch)
    return total


def _create_text_indexes(db: sqlite3.Connection) -> None:
    db.execute("CREATE UNIQUE INDEX ux_ar_texts_key ON ar_texts (scripcode, file_key)")
    db.execute("CREATE INDEX idx_ar_texts_isin ON ar_texts (isin, published_date)")
    db.execute("CREATE INDEX idx_ar_texts_status ON ar_texts (status)")


def _drop_sidecars(tmp: Path) -> None:
    for stale in (tmp, Path(str(tmp) + "-journal"), Path(str(tmp) + "-wal"), Path(str(tmp) + "-shm")):
        stale.unlink(missing_ok=True)


def _write_part(out: Path, rows: list[tuple]) -> Path:
    """Checkpoint: a small Protocol-A part holding only the newly extracted rows."""
    d = _parts_dir(out)
    d.mkdir(parents=True, exist_ok=True)
    existing = [int(p.stem.split("_")[1]) for p in _part_files(out)]
    part = d / f"part_{(max(existing) + 1 if existing else 1):05d}.db"
    tmp = Path(str(part) + ".tmp")
    _drop_sidecars(tmp)
    rows = sorted(rows, key=lambda r: (r[_TEXT_KEY[0]], r[_TEXT_KEY[1]]))
    db = sqlite3.connect(str(tmp))
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(CREATE_AR_TEXTS)
        _insert_text_batches(db, rows, restamp=None)
        _create_text_indexes(db)
        db.execute("PRAGMA journal_mode=DELETE")
    except Exception:
        db.close()
        _drop_sidecars(tmp)
        raise
    db.close()
    os.replace(tmp, part)
    return part


def _merged_texts(sources: list[Iterable[tuple]]) -> Iterator[tuple]:
    """Merge key-sorted row streams; for a repeated key the LAST source wins."""
    def tagged(rank: int, it: Iterable[tuple]) -> Iterator[tuple]:
        for r in it:
            yield (r[_TEXT_KEY[0]], r[_TEXT_KEY[1]]), -rank, r

    merged = heapq.merge(*(tagged(i, s) for i, s in enumerate(sources)),
                         key=lambda t: (t[0], t[1]))
    last_key = None
    for key, _rank, row in merged:
        if key == last_key:
            continue  # lower-priority duplicate of a key already emitted
        last_key = key
        yield row


def _create_other_indexes(db: sqlite3.Connection) -> None:
    db.execute("CREATE UNIQUE INDEX ux_ar_index_key ON ar_index (scripcode, file_key)")
    db.execute("CREATE INDEX idx_ar_index_isin ON ar_index (isin, year)")
    db.execute("CREATE INDEX idx_ar_index_year ON ar_index (year)")
    db.execute("CREATE INDEX idx_ar_index_pubdate ON ar_index (published_date)")
    db.execute("CREATE UNIQUE INDEX ux_dated_items_hash_url ON dated_items (source_name, url, content_hash)")
    db.execute("CREATE INDEX idx_dated_items_pubdate ON dated_items (published_date, source_name, content_hash)")
    db.execute("CREATE INDEX idx_dated_items_origin ON dated_items (timestamp_origin, published_at)")


def _load_small_tables(db: sqlite3.Connection, index_rows: list[tuple], dated_rows: list[tuple]) -> None:
    for i in range(0, len(index_rows), BATCH_SIZE):
        db.executemany(INSERT_INDEX, index_rows[i:i + BATCH_SIZE])
        db.commit()
    for i in range(0, len(dated_rows), BATCH_SIZE):
        db.executemany(INSERT_DATED_SQL, dated_rows[i:i + BATCH_SIZE])
        db.commit()


def write_ar_store(
    out: str | Path,
    index_source_rows: list[dict],
    new_text_rows: list[tuple],
    *,
    run: BuildRun | None = None,
    merge: bool = True,
    notes: str = "",
) -> dict:
    """Protocol-A build of ``ar_index`` + ``ar_texts`` + ``dated_items`` (+
    ``build_run`` and ``w4_build_meta``) into ``out``.

    Text rows come from, lowest to highest priority: the existing store
    (``merge``), every checkpoint part, then ``new_text_rows``; the last
    writer of a ``(scripcode, file_key)`` wins and all rows are restamped
    with this run's ``run_id``. The store is built in ``<out>.tmp`` and
    swapped in with ``os.replace``; parts are removed after the swap."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if run is None:
        run = BuildRun.start(method="ar_2010_fetcher BSE annual reports", script=__file__,
                             reason=notes or "T-303 AR 2010-2020 backfill",
                             input_files=[out] if out.is_file() else [])
    parts = _part_files(out)
    sources: list[Iterable[tuple]] = []
    if merge and out.is_file():
        sources.append(_iter_texts(out))
    sources.extend(_iter_texts(p) for p in parts)
    sources.append(iter(sorted(new_text_rows, key=lambda r: (r[_TEXT_KEY[0]], r[_TEXT_KEY[1]]))))

    index_rows = build_index_rows(index_source_rows, run_id=run.run_id)
    tmp = Path(str(out) + ".tmp")
    _drop_sidecars(tmp)
    infos: dict[tuple[str, str], tuple] = {}

    def watched(rows: Iterator[tuple]) -> Iterator[tuple]:
        for r in rows:
            infos[(r[_T["scripcode"]], r[_T["file_key"]])] = (
                r[_T["mda_excerpt"]], r[_T["status"]], r[_T["page_count"]],
                r[_T["text_chars"]], r[_T["text_sha256"]], r[_T["fetched_at"]])
            yield r

    db = sqlite3.connect(str(tmp))
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA cache_size=-500000")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(CREATE_AR_INDEX)
        db.execute(CREATE_AR_TEXTS)
        db.execute(CREATE_DATED_ITEMS_SQL)
        db.execute(CREATE_META_SQL)
        text_count = _insert_text_batches(db, watched(_merged_texts(sources)), restamp=run.run_id)
        dated_rows = build_dated_rows(index_source_rows, infos, run_id=run.run_id)
        _load_small_tables(db, index_rows, dated_rows)
        meta_notes = "; ".join(p for p in (
            notes, f"merge={merge} parts={len(parts)} texts={text_count} index={len(index_rows)} "
                   f"dated={len(dated_rows)}") if p)
        db.executemany(INSERT_META_SQL, [(run.run_id, str(Path(__file__).resolve()),
                                          utc_now_iso(), meta_notes, len(index_rows))])
        db.commit()
        run.write(db)
        _create_text_indexes(db)
        _create_other_indexes(db)
        db.execute("ANALYZE")
        try:
            run.finish(db, bytes_written=tmp.stat().st_size, notes=meta_notes)
        except OSError:
            run.finish(db, notes=meta_notes)
        db.commit()
        db.execute("PRAGMA journal_mode=DELETE")
    except Exception:
        db.close()
        _drop_sidecars(tmp)
        raise
    db.close()
    os.replace(tmp, out)
    for p in parts:
        p.unlink(missing_ok=True)
    try:
        _parts_dir(out).rmdir()
    except OSError:
        pass
    return {"run_id": run.run_id, "index_rows": len(index_rows), "text_rows": text_count,
            "dated_rows": len(dated_rows), "parts_merged": len(parts)}


# --------------------------------------------------------------------------- #
# Extraction loop
# --------------------------------------------------------------------------- #
def run_extraction(
    targets: list[dict],
    out: Path,
    *,
    run_id: str,
    http_get: Callable[[str], bytes],
    delay: float = 0.3,
    checkpoint_every: int = 100,
    sleeper: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
) -> tuple[list[tuple], dict]:
    """Download and extract ``targets`` (in memory), writing a checkpoint part
    every ``checkpoint_every`` rows. Returns ``(rows not yet in a part, stats)``.
    On any interruption the pending rows are written as a part before the
    exception propagates, so no finished work is lost."""
    pending: list[tuple] = []
    stats = {"attempted": 0, "ok": 0, "no_text": 0, "errors": 0}
    try:
        for i, row in enumerate(targets):
            url = pdf_url_for(row["scripcode"], row["file_name"])
            fetched_at = utc_now_iso()
            try:
                data = http_get(url)
            except Exception as exc:  # noqa: BLE001 - recorded, retried on resume
                text_row = build_text_row(row, run_id=run_id, fetched_at=fetched_at,
                                          error=f"fetch_error: {str(exc)[:200]}")
            else:
                text_row = build_text_row(row, run_id=run_id, fetched_at=fetched_at, pdf_bytes=data)
                del data
            stats["attempted"] += 1
            status = text_row[_T["status"]]
            if status == "ok":
                stats["ok"] += 1
            elif status == "no_text":
                stats["no_text"] += 1
            else:
                stats["errors"] += 1
            pending.append(text_row)
            if checkpoint_every > 0 and len(pending) >= checkpoint_every:
                part = _write_part(out, pending)
                log(f"checkpoint {part.name}: {stats['attempted']}/{len(targets)} "
                    f"ok={stats['ok']} no_text={stats['no_text']} errors={stats['errors']}")
                pending = []
            if delay > 0 and i + 1 < len(targets):
                sleeper(delay)
    except BaseException:
        if pending:
            _write_part(out, pending)
        raise
    return pending, stats


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None, *,
         http_get: Callable[[str], bytes] | None = None,
         sleeper: Callable[[float], None] = time.sleep) -> int:
    ap = argparse.ArgumentParser(
        description="BSE annual reports 2010-2020 index + compressed text backfill "
                    "(T-303, W4 Protocol A, PDFs parsed in memory only)")
    ap.add_argument("--master-db", default=str(DEFAULT_MASTER_DB),
                    help="equity_intelligence.db (read-only via connect_ro)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="output store (Protocol-A rebuild)")
    ap.add_argument("--start-year", type=int, default=2010, help="first index year (default 2010)")
    ap.add_argument("--end-year", type=int, default=2020, help="last index year (default 2020)")
    ap.add_argument("--extract-start", type=int, default=2010,
                    help="first year to extract text for (default 2010)")
    ap.add_argument("--extract-end", type=int, default=2018,
                    help="last year to extract text for (default 2018; 2019-2020 are in ar_facts.db)")
    ap.add_argument("--scope", choices=SCOPES, default="nifty500_fno",
                    help="which companies get text extracted (default nifty500_fno)")
    ap.add_argument("--index-only", action="store_true",
                    help="build ar_index and dated_items only, download nothing")
    ap.add_argument("--limit", type=int, default=0, help="extract at most N reports this run (0 = all)")
    ap.add_argument("--delay", type=float, default=0.3, help="seconds between downloads (default 0.3)")
    ap.add_argument("--checkpoint-every", type=int, default=100,
                    help="write a small checkpoint part every N extracted reports (default 100)")
    ap.add_argument("--resume", action="store_true",
                    help="skip reports already ok/no_text in the store or its checkpoint parts")
    ap.add_argument("--no-merge", action="store_true",
                    help="do not carry over ar_texts rows of the existing store")
    args = ap.parse_args(argv)

    out = Path(args.out)
    scope = "index_only" if args.index_only else args.scope
    index_rows = load_index_rows(args.master_db, args.start_year, args.end_year)
    run = BuildRun.start(
        method="ar_2010_fetcher BSE annual reports", script=__file__,
        reason=f"T-303 AR {args.start_year}-{args.end_year} scope={scope}",
        input_files=[args.master_db])

    targets: list[dict] = []
    if scope != "index_only":
        done: set[tuple[str, str]] = set()
        if args.resume:
            done = _done_keys(out) | {k for p in _part_files(out) for k in _done_keys(p)}
        for row in index_rows:
            if (in_scope(row, scope) and args.extract_start <= int(row["year"] or 0) <= args.extract_end
                    and row["file_name"] and parse_dt_tm(row["dt_tm"])
                    and (row["scripcode"], row["file_key"]) not in done):
                targets.append(row)
        if args.limit > 0:
            targets = targets[:args.limit]

    new_rows: list[tuple] = []
    stats = {"attempted": 0, "ok": 0, "no_text": 0, "errors": 0}
    if targets:
        getter = http_get or make_http_get(sleeper=sleeper)
        new_rows, stats = run_extraction(
            targets, out, run_id=run.run_id, http_get=getter, delay=args.delay,
            checkpoint_every=args.checkpoint_every, sleeper=sleeper)

    notes = (f"index {args.start_year}-{args.end_year}; scope={scope}; extract "
             f"{args.extract_start}-{args.extract_end}; resume={args.resume}; "
             f"attempted={stats['attempted']} ok={stats['ok']} no_text={stats['no_text']} "
             f"errors={stats['errors']}")
    result = write_ar_store(out, index_rows, new_rows, run=run, merge=not args.no_merge, notes=notes)
    print(f"ar_2010_fetcher: run_id={result['run_id']} index={result['index_rows']} "
          f"texts={result['text_rows']} dated={result['dated_rows']} "
          f"attempted={stats['attempted']} ok={stats['ok']} no_text={stats['no_text']} "
          f"errors={stats['errors']} out={out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
