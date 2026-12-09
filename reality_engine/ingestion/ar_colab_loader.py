"""Colab text/OCR shards for the 2010-2020 BSE annual reports (T-307, W8 item 2).

Shivam approved about 60 Google Colab compute units (before 13 Dec 2026) to
read the BSE annual reports 2010-2020 that ``ar_2010_fetcher.py`` (T-303)
indexed but did not extract: 39,105 pointers in ``ar_index``, 2,740 already
read (``ar_texts.status='ok'``), leaving 36,365 pending here.

This module is the laptop side plus the shared download/extract helpers that
the two Colab notebooks (``colab/ar_2010_2020_text.ipynb`` and
``colab/ar_2010_2020_ocr.ipynb``) carry as self-contained copies:

- ``build_worklist`` / ``write_worklist_parquet``: every ``ar_index`` row that
  is not already ``ok`` in ``ar_texts``, prioritised (strategy-liquid universe
  first), exported for ``gdrive:InfoDiffusion_archive/colab/inputs/``.
- ``fetch_pdf`` / ``extract_pdf_pages`` / ``BlockTracker`` / ``RateLimiter``:
  the polite downloader (at most 2 requests/second, retries with backoff,
  generic browser User-Agent, no personal details) and the per-page text
  extractor. PDFs are held in memory only and never written to disk or Drive.
- ``build_text_store``: pulls the Colab parquet shards (``rclone copy`` to a
  temp folder) and builds ``D:/RealityEngine/w4_sources/ar_2010_2020_text.db``
  by SSD Protocol A (``docs/SSD_WRITE_PROTOCOL.md`` section A), with a
  ``build_run`` row and ``run_id``/``src_doc``/``src_row`` on every row; the
  temp shards are deleted after the build.

Shard contract (one row per page, sorted by ``(doc_id, page)`` inside each
shard, ``doc_id = {scripcode}|{year}|{file_key}`` = the ``src_row`` of the
T-303 store): see ``SHARD_COLUMNS``. The store is never written under
``reality_engine/data/`` (the live stores) and never over ``ar_2010_2020.db``.
"""
from __future__ import annotations

import argparse
import hashlib
import heapq
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import zlib
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

from reality_engine.db.readonly import connect_ro
from reality_engine.research.build_run import BuildRun

__all__ = [
    "NOTEBOOK_VERSION_TEXT", "NOTEBOOK_VERSION_OCR", "DEFAULT_AR_DB", "DEFAULT_OUT",
    "REMOTE_WORKLIST", "REMOTE_TEXT_SHARDS", "REMOTE_OCR_SHARDS", "STORE_CAP_GB",
    "SHARD_COLUMNS", "WORKLIST_COLUMNS", "PAGE_COLUMNS", "DOCUMENT_COLUMNS",
    "MAX_PDF_BYTES", "MIN_USABLE_CHARS", "USER_AGENT", "REFERER",
    "BlockedAbort", "BlockTracker", "RateLimiter",
    "doc_id_for", "priority_for", "build_worklist", "write_worklist_parquet",
    "load_worklist_parquet", "page_is_usable", "clean_page_text", "extract_pdf_pages",
    "compress_page", "decompress_page", "fetch_pdf", "method_rank",
    "iter_shard_rows", "discover_shards", "build_text_store", "pull_shards",
    "export_worklist", "main",
]

NOTEBOOK_VERSION_TEXT = "ar_text-2026-12-10.1"
NOTEBOOK_VERSION_OCR = "ar_ocr-2026-12-10.1"

W4_ROOT = Path("D:/RealityEngine/w4_sources")
DEFAULT_AR_DB = str(W4_ROOT / "ar_2010_2020.db")
DEFAULT_OUT = str(W4_ROOT / "ar_2010_2020_text.db")
REMOTE_WORKLIST = "gdrive:InfoDiffusion_archive/colab/inputs/ar_2010_2020_worklist.parquet"
REMOTE_TEXT_SHARDS = "gdrive:InfoDiffusion_archive/colab/outputs/ar_text"
REMOTE_OCR_SHARDS = "gdrive:InfoDiffusion_archive/colab/outputs/ar_ocr"
STORE_CAP_GB = 300.0

SHARD_COLUMNS = (
    "doc_id", "scripcode", "year", "file_key", "isin", "symbol", "page",
    "text_zlib", "method", "pdf_sha256", "pdf_url", "fetched_at",
    "published_date", "published_at", "notebook_version",
)
WORKLIST_COLUMNS = (
    "doc_id", "scripcode", "year", "file_key", "pdf_url", "isin", "symbol",
    "company_name", "published_date", "published_at", "is_nifty500",
    "is_fno_eligible", "strategy_universe", "priority", "seed_status", "downloadable",
)
PAGE_COLUMNS = (
    "doc_id", "scripcode", "year", "file_key", "isin", "symbol", "page", "method",
    "text_zlib", "text_chars", "pdf_sha256", "pdf_url", "published_date",
    "published_at", "fetched_at", "notebook_version", "run_id", "src_doc", "src_row",
)
DOCUMENT_COLUMNS = (
    "doc_id", "scripcode", "year", "file_key", "isin", "symbol", "pdf_url",
    "pdf_sha256", "published_date", "published_at", "first_fetched_at",
    "last_fetched_at", "pages", "text_chars", "full_text_sha256", "methods",
    "notebook_versions", "run_id", "src_doc", "src_row",
)

PAGE_DATA_BATCH_ROWS = 10_000
PAGE_DATA_BATCH_BYTES = 64 * 1024 * 1024
MAX_PDF_BYTES = 400 * 1024 * 1024  # two T-303 reports exceed the old 150 MB cap
MIN_USABLE_CHARS = 20
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
REFERER = "https://www.bseindia.com/"

CREATE_PAGE_TEXTS = """CREATE TABLE page_texts (
    doc_id TEXT NOT NULL,
    scripcode TEXT,
    year TEXT,
    file_key TEXT,
    isin TEXT,
    symbol TEXT,
    page INTEGER NOT NULL,
    method TEXT NOT NULL,
    text_zlib BLOB NOT NULL,
    text_chars INTEGER NOT NULL,
    pdf_sha256 TEXT,
    pdf_url TEXT,
    published_date TEXT,
    published_at TEXT,
    fetched_at TEXT,
    notebook_version TEXT,
    run_id TEXT NOT NULL,
    src_doc TEXT NOT NULL,
    src_row TEXT NOT NULL
)"""

CREATE_DOCUMENTS = """CREATE TABLE documents (
    doc_id TEXT NOT NULL,
    scripcode TEXT,
    year TEXT,
    file_key TEXT,
    isin TEXT,
    symbol TEXT,
    pdf_url TEXT,
    pdf_sha256 TEXT,
    published_date TEXT,
    published_at TEXT,
    first_fetched_at TEXT,
    last_fetched_at TEXT,
    pages INTEGER NOT NULL,
    text_chars INTEGER NOT NULL,
    full_text_sha256 TEXT,
    methods TEXT,
    notebook_versions TEXT,
    run_id TEXT NOT NULL,
    src_doc TEXT NOT NULL,
    src_row TEXT NOT NULL
)"""

INSERT_PAGE = (
    f"INSERT INTO page_texts ({', '.join(PAGE_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(PAGE_COLUMNS))})"
)
INSERT_DOCUMENT = (
    f"INSERT INTO documents ({', '.join(DOCUMENT_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(DOCUMENT_COLUMNS))})"
)


# --------------------------------------------------------------------------- #
# Download / extract helpers (mirrored in the Colab notebooks; keep in sync)
# --------------------------------------------------------------------------- #
class BlockedAbort(RuntimeError):
    """BSE is blocking this client (403/429/5xx above the stop threshold)."""


class BlockTracker:
    """Stop rule: abort when more than ``max_fail_rate`` of the last
    ``window`` requests failed with HTTP 403/429/5xx. The check arms after
    ``min_requests`` observations so a handful of early errors cannot stop a
    run, and it never tries to get around a block."""

    def __init__(self, window: int = 200, max_fail_rate: float = 0.20,
                 min_requests: int = 50) -> None:
        self.window = int(window)
        self.max_fail_rate = float(max_fail_rate)
        self.min_requests = int(min_requests)
        self._fails: list[bool] = []
        self.total = 0
        self.block_fails = 0

    @staticmethod
    def _is_block_fail(status: int | None) -> bool:
        return status in (403, 429) or (status is not None and 500 <= status < 600)

    def record(self, status: int | None) -> None:
        fail = self._is_block_fail(status)
        self._fails.append(fail)
        if len(self._fails) > self.window:
            self._fails.pop(0)
        self.total += 1
        if fail:
            self.block_fails += 1

    @property
    def should_abort(self) -> bool:
        n = len(self._fails)
        return n >= self.min_requests and (sum(self._fails) / n) > self.max_fail_rate

    def check(self) -> None:
        if self.should_abort:
            n = len(self._fails)
            raise BlockedAbort(
                f"BSE blocking suspected: {sum(self._fails)}/{n} of the last "
                f"{n} requests failed with 403/429/5xx "
                f"({self.block_fails} of {self.total} overall). Stopping; "
                "do not retry around the block from this address."
            )


class RateLimiter:
    """At most one request per ``min_interval_s`` (0.55 s = under 2/s)."""

    def __init__(self, min_interval_s: float = 0.55,
                 sleeper: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.min_interval_s = float(min_interval_s)
        self._sleeper = sleeper
        self._clock = clock
        self._next_at = 0.0

    def wait(self) -> None:
        now = self._clock()
        delay = self._next_at - now
        if delay > 0:
            self._sleeper(delay)
            now = self._clock()
        self._next_at = now + self.min_interval_s


def _retry_after_s(resp: Any, cap: float = 60.0) -> float | None:
    headers = getattr(resp, "headers", None) or {}
    try:
        value = headers.get("Retry-After") or headers.get("retry-after")
    except AttributeError:
        return None
    if value is None:
        return None
    try:
        return min(float(value), cap)
    except (TypeError, ValueError):
        return None


def fetch_pdf(url: str, *, session: Any = None, tracker: BlockTracker | None = None,
              limiter: RateLimiter | None = None, retries: int = 3,
              backoff: float = 2.0, sleeper: Callable[[float], None] = time.sleep,
              timeout: float = 60.0, max_bytes: int = MAX_PDF_BYTES) -> bytes:
    """Download one PDF to memory (never to disk) with polite limits.

    Retries transient failures with exponential backoff, honours
    ``Retry-After`` (capped at 60 s), never retries a 404, and raises
    :class:`BlockedAbort` as soon as the block tracker trips. A non-PDF body
    or a body over ``max_bytes`` is an error, not a retry."""
    if session is None:
        import requests

        session = requests.Session()
    tracker = tracker or BlockTracker()
    limiter = limiter or RateLimiter(sleeper=sleeper)
    headers = {"User-Agent": USER_AGENT, "Referer": REFERER}
    last: Exception | None = None
    for attempt in range(max(1, retries)):
        limiter.wait()
        try:
            resp = session.get(url, headers=headers, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - network error: retry, then fail
            tracker.record(None)
            tracker.check()
            last = exc
            if attempt + 1 < retries:
                sleeper(backoff * (2 ** attempt))
            continue
        status = int(getattr(resp, "status_code", 200))
        tracker.record(status)
        tracker.check()
        if status == 404:
            raise LookupError(f"HTTP 404 for {url}")
        if status != 200:
            last = RuntimeError(f"HTTP {status} for {url}")
            if attempt + 1 < retries:
                wait_s = _retry_after_s(resp)
                sleeper(wait_s if wait_s is not None else backoff * (2 ** attempt))
            continue
        body = resp.content
        if len(body) > max_bytes:
            raise ValueError(f"PDF too large ({len(body)} bytes) for {url}")
        if not body.lstrip()[:5] == b"%PDF-":
            raise ValueError(f"response is not a PDF for {url}")
        return body
    raise RuntimeError(f"download failed for {url}: {last}") from last


def clean_page_text(text: str) -> str:
    """Light per-page clean: no NUL/CR, trailing spaces trimmed per line."""
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def page_is_usable(text: str, min_chars: int = MIN_USABLE_CHARS) -> bool:
    """A page has a usable text layer when it carries at least ``min_chars``
    non-blank characters; sparser pages go to the OCR queue."""
    return len(text.strip()) >= min_chars


def extract_pdf_pages(pdf_bytes: bytes) -> list[str]:
    """Per-page cleaned text (1-based pages in order) from in-memory PDF
    bytes. ``pymupdf`` first, ``pypdf`` fallback. Raises ``ValueError`` when
    no engine can read the bytes. Never writes a file."""
    errors: list[str] = []
    try:
        import pymupdf

        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            return [clean_page_text(page.get_text("text")) for page in doc]
        finally:
            doc.close()
    except Exception as exc:  # noqa: BLE001 - try the next engine
        errors.append(f"pymupdf: {exc}")
    try:
        import io

        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        return [clean_page_text(page.extract_text() or "") for page in reader.pages]
    except Exception as exc:  # noqa: BLE001 - report both failures
        errors.append(f"pypdf: {exc}")
    raise ValueError("unreadable PDF (" + "; ".join(errors) + ")")


def compress_page(text: str) -> bytes:
    return zlib.compress(text.encode("utf-8"), 6)


def decompress_page(blob: bytes) -> str:
    return zlib.decompress(blob).decode("utf-8")


# --------------------------------------------------------------------------- #
# Worklist (T-303 store -> Colab input parquet)
# --------------------------------------------------------------------------- #
def doc_id_for(scripcode: Any, year: Any, file_key: Any) -> str:
    return f"{scripcode}|{year}|{file_key}"


def priority_for(row: dict) -> int:
    """0 = strategy-liquid universe (Nifty500 or F&O per the T-303 join),
    1 = mapped company (has ISIN), 2 = the rest."""
    if row.get("is_nifty500") == 1 or row.get("is_fno_eligible") == 1:
        return 0
    if row.get("isin"):
        return 1
    return 2


def _seed_status(status: Any) -> str:
    text = "" if status is None else str(status)
    if text.startswith("ok"):
        return "ok"
    if text.startswith("no_text"):
        return "no_text"
    if text.startswith("fetch_error"):
        return "fetch_error"
    if text.startswith("parse_error"):
        return "parse_error"
    return text or "absent"


def build_worklist(ar_db: str | Path) -> list[dict]:
    """Every ``ar_index`` pointer not already read (``ar_texts`` not ``ok``),
    read-only via ``connect_ro``, ordered by priority then publication date.
    The 43 ``no_text`` and 6 ``fetch_error`` rows of T-303 stay in (they are
    not read yet); ``seed_status`` carries what T-303 already learned."""
    con = connect_ro(Path(ar_db))
    try:
        rows = con.execute(
            "SELECT a.scripcode, a.year, a.file_key, a.pdf_url, a.isin, a.symbol, "
            "a.company_name, a.published_date, a.dt_tm, a.is_nifty500, "
            "a.is_fno_eligible, t.status "
            "FROM ar_index a LEFT JOIN ar_texts t "
            "ON t.scripcode = a.scripcode AND t.file_key = a.file_key "
            "WHERE t.status IS NULL OR t.status NOT LIKE 'ok%' "
            "ORDER BY CASE "
            "WHEN a.is_nifty500 = 1 OR a.is_fno_eligible = 1 THEN 0 "
            "WHEN a.isin IS NOT NULL AND a.isin <> '' THEN 1 ELSE 2 END, "
            "(a.published_date IS NULL), a.published_date, a.scripcode, a.file_key"
        ).fetchall()
    finally:
        con.close()
    out: list[dict] = []
    for (scripcode, year, file_key, pdf_url, isin, symbol, company_name,
         published_date, dt_tm, n500, fno, status) in rows:
        row = {
            "doc_id": doc_id_for(scripcode, year, file_key),
            "scripcode": scripcode, "year": year, "file_key": file_key,
            "pdf_url": pdf_url or "", "isin": isin or "", "symbol": symbol or "",
            "company_name": company_name or "",
            "published_date": published_date or "",
            "published_at": dt_tm or "",
            "is_nifty500": -1 if n500 is None else int(n500),
            "is_fno_eligible": -1 if fno is None else int(fno),
        }
        row["strategy_universe"] = 1 if priority_for(row) == 0 else 0
        row["priority"] = priority_for(row)
        row["seed_status"] = _seed_status(status)
        row["downloadable"] = 1 if row["pdf_url"] else 0
        out.append(row)
    return out


def write_worklist_parquet(rows: list[dict], path: str | Path) -> Path:
    """Write the worklist as one typed parquet file (string/int64 columns)."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    columns: dict[str, list] = {c: [] for c in WORKLIST_COLUMNS}
    for row in rows:
        for col in WORKLIST_COLUMNS:
            value = row.get(col, "")
            if col in ("is_nifty500", "is_fno_eligible", "strategy_universe",
                       "priority", "downloadable"):
                columns[col].append(-1 if value in (None, "") else int(value))
            else:
                columns[col].append("" if value is None else str(value))
    table = pa.table(columns)
    pq.write_table(table, path)
    return path


def load_worklist_parquet(path: str | Path) -> list[dict]:
    import pyarrow.parquet as pq

    return pq.read_table(path).to_pylist()


def export_worklist(ar_db: str | Path, out_path: str | Path) -> dict:
    rows = build_worklist(ar_db)
    write_worklist_parquet(rows, out_path)
    by_priority = {p: sum(1 for r in rows if r["priority"] == p) for p in (0, 1, 2)}
    return {"rows": len(rows), "by_priority": by_priority,
            "seed_no_text": sum(1 for r in rows if r["seed_status"] == "no_text"),
            "path": str(out_path)}


# --------------------------------------------------------------------------- #
# Shards -> ar_2010_2020_text.db (SSD Protocol A)
# --------------------------------------------------------------------------- #
def method_rank(method: str) -> int:
    """Duplicate-page preference: a text layer beats OCR, OCR beats unknown."""
    if method == "text_layer":
        return 0
    if method.startswith("ocr_"):
        return 1
    return 2


def iter_shard_rows(shard_paths: Iterable[Path]) -> Iterator[dict]:
    """Merged ``(doc_id, page)``-ordered row stream over sorted shards.
    Each shard must be sorted by ``(doc_id, page)`` (the notebooks sort
    before writing); an unsorted shard raises ``ValueError``."""
    import pyarrow.parquet as pq

    def _rows(path: Path, rank: int) -> Iterator[tuple[tuple[str, int], int, dict]]:
        pf = pq.ParquetFile(path)
        prev: tuple[str, int] | None = None
        for batch in pf.iter_batches(batch_size=8192, columns=list(SHARD_COLUMNS)):
            for row in batch.to_pylist():
                key = (str(row["doc_id"]), int(row["page"]))
                if prev is not None and key < prev:
                    raise ValueError(
                        f"shard {path} is not sorted by (doc_id, page) at {key}; "
                        "re-export it sorted from the notebook")
                prev = key
                if row["doc_id"] is None or row["text_zlib"] is None:
                    continue
                yield key, -rank, row

    streams = [_rows(Path(p), i) for i, p in enumerate(shard_paths)]
    for _key, _rank, row in heapq.merge(*streams, key=lambda t: (t[0], t[1])):
        yield row


def discover_shards(*dirs: str | Path) -> list[Path]:
    out: list[Path] = []
    for d in dirs:
        if not d:
            continue
        base = Path(d)
        if base.is_dir():
            out.extend(sorted(base.rglob("shard_*.parquet")))
        elif base.is_file():
            out.append(base)
    return out


def _guard_out_path(out: Path) -> None:
    data_dir = (Path(__file__).resolve().parents[1] / "data").resolve()
    resolved = out.resolve()
    if resolved == data_dir or data_dir in resolved.parents:
        raise ValueError(f"refusing to write a Colab text store into the live data dir: {out}")
    if resolved.name == "ar_2010_2020.db":
        raise ValueError("refusing to overwrite the T-303 index store ar_2010_2020.db")


def _drop_sidecars(tmp: Path) -> None:
    for stale in (tmp, Path(str(tmp) + "-journal"), Path(str(tmp) + "-wal"),
                  Path(str(tmp) + "-shm")):
        stale.unlink(missing_ok=True)


class _DocAcc:
    """Streaming per-document aggregate over the sorted page stream."""

    __slots__ = ("row", "pages", "text_chars", "_hash", "methods", "versions",
                 "first_fetched", "last_fetched", "pdf_sha256", "pdf_url")

    def __init__(self, row: dict) -> None:
        self.row = row
        self.pages = 0
        self.text_chars = 0
        self._hash = hashlib.sha256()
        self.methods: list[str] = []
        self.versions: list[str] = []
        self.first_fetched = str(row.get("fetched_at") or "")
        self.last_fetched = self.first_fetched
        self.pdf_sha256 = row.get("pdf_sha256") or ""
        self.pdf_url = row.get("pdf_url") or ""

    def add(self, row: dict, text: str) -> None:
        self.pages += 1
        self.text_chars += len(text)
        self._hash.update(text.encode("utf-8"))
        self._hash.update(b"\x0c")
        method = str(row.get("method") or "")
        if method and method not in self.methods:
            self.methods.append(method)
        version = str(row.get("notebook_version") or "")
        if version and version not in self.versions:
            self.versions.append(version)
        fetched = str(row.get("fetched_at") or "")
        if fetched:
            if not self.first_fetched or fetched < self.first_fetched:
                self.first_fetched = fetched
            if fetched > self.last_fetched:
                self.last_fetched = fetched
        if not self.pdf_sha256 and row.get("pdf_sha256"):
            self.pdf_sha256 = str(row["pdf_sha256"])
        if not self.pdf_url and row.get("pdf_url"):
            self.pdf_url = str(row["pdf_url"])

    def finish(self, run_id: str) -> tuple:
        r = self.row
        return (
            str(r["doc_id"]), r.get("scripcode"), r.get("year"), r.get("file_key"),
            r.get("isin") or None, r.get("symbol") or None, self.pdf_url or None,
            self.pdf_sha256 or None, r.get("published_date") or None,
            r.get("published_at") or None, self.first_fetched or None,
            self.last_fetched or None, self.pages, self.text_chars,
            self._hash.hexdigest(), ",".join(self.methods), ",".join(self.versions),
            run_id, self.pdf_url or str(r["doc_id"]), str(r["doc_id"]),
        )


def build_text_store(out: str | Path, shard_paths: Iterable[Path], *,
                     run: BuildRun | None = None, notes: str = "") -> dict:
    """Protocol-A build of ``page_texts`` + ``documents`` (+ ``build_run``)
    from Colab shards into a NEW file ``out`` (swapped in by ``os.replace``).
    Duplicate ``(doc_id, page)`` rows keep the best method (text layer over
    OCR). Every row carries this build's ``run_id`` plus ``src_doc``
    (the PDF URL) and ``src_row`` (the doc id)."""
    out = Path(out)
    _guard_out_path(out)
    shard_paths = [Path(p) for p in shard_paths]
    if not shard_paths:
        raise ValueError("no shards to load (looked in the given shard paths)")
    out.parent.mkdir(parents=True, exist_ok=True)
    if run is None:
        run = BuildRun.start(
            method="ar_colab_loader Colab AR text shards",
            script=__file__,
            reason=f"T-307 AR 2010-2020 Colab text load, {len(shard_paths)} shards",
            input_files=shard_paths,
            model="none (script; text_layer/OCR produced in Colab)",
            gateway="none", harness="python")
    tmp = Path(str(out) + ".tmp")
    _drop_sidecars(tmp)
    db = sqlite3.connect(str(tmp))
    stats = {"page_rows": 0, "documents": 0, "dup_pages_dropped": 0,
             "empty_pages_skipped": 0}
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA cache_size=-500000")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(CREATE_PAGE_TEXTS)
        db.execute(CREATE_DOCUMENTS)
        page_batch: list[tuple] = []
        page_bytes = 0
        doc_batch: list[tuple] = []
        acc: _DocAcc | None = None
        pending: tuple[tuple[str, int], int, dict] | None = None

        def flush_pages() -> None:
            nonlocal page_batch, page_bytes
            if page_batch:
                db.executemany(INSERT_PAGE, page_batch)
                db.commit()
                stats["page_rows"] += len(page_batch)
                page_batch, page_bytes = [], 0

        def flush_doc() -> None:
            nonlocal acc, doc_batch
            if acc is not None:
                doc_batch.append(acc.finish(run.run_id))
                stats["documents"] += 1
                acc = None
            if len(doc_batch) >= PAGE_DATA_BATCH_ROWS:
                db.executemany(INSERT_DOCUMENT, doc_batch)
                db.commit()
                doc_batch = []

        def emit(row: dict) -> None:
            nonlocal acc, page_batch, page_bytes
            text = decompress_page(bytes(row["text_zlib"]))
            if not text.strip():
                stats["empty_pages_skipped"] += 1
                return
            page_batch.append((
                str(row["doc_id"]), row.get("scripcode"), row.get("year"),
                row.get("file_key"), row.get("isin") or None,
                row.get("symbol") or None, int(row["page"]),
                str(row.get("method") or ""), bytes(row["text_zlib"]),
                len(text), row.get("pdf_sha256") or None,
                row.get("pdf_url") or None, row.get("published_date") or None,
                row.get("published_at") or None, row.get("fetched_at") or None,
                row.get("notebook_version") or None, run.run_id,
                str(row.get("pdf_url") or row["doc_id"]), str(row["doc_id"]),
            ))
            page_bytes += len(row["text_zlib"])
            if acc is None or acc.row["doc_id"] != row["doc_id"]:
                flush_doc()
                acc = _DocAcc(row)
            acc.add(row, text)
            if len(page_batch) >= PAGE_DATA_BATCH_ROWS or page_bytes >= PAGE_DATA_BATCH_BYTES:
                flush_pages()

        for row in iter_shard_rows(shard_paths):
            key = (str(row["doc_id"]), int(row["page"]))
            rank = method_rank(str(row.get("method") or ""))
            if pending is not None and pending[0] == key:
                # Same (doc_id, page) again: keep the better method.
                if rank < pending[1]:
                    stats["dup_pages_dropped"] += 1
                    pending = (key, rank, row)
                else:
                    stats["dup_pages_dropped"] += 1
                continue
            if pending is not None:
                emit(pending[2])
            pending = (key, rank, row)
        if pending is not None:
            emit(pending[2])
        flush_doc()
        if doc_batch:
            db.executemany(INSERT_DOCUMENT, doc_batch)
            db.commit()
            doc_batch = []
        flush_pages()
        meta_notes = "; ".join(p for p in (
            notes,
            f"shards={len(shard_paths)} pages={stats['page_rows']} "
            f"documents={stats['documents']} dup_dropped={stats['dup_pages_dropped']} "
            f"empty_skipped={stats['empty_pages_skipped']}") if p)
        run.write(db)
        db.execute("CREATE UNIQUE INDEX ux_page_texts_doc_page ON page_texts (doc_id, page)")
        db.execute("CREATE INDEX idx_page_texts_isin ON page_texts (isin, published_date)")
        db.execute("CREATE INDEX idx_page_texts_method ON page_texts (method)")
        db.execute("CREATE UNIQUE INDEX ux_documents_doc ON documents (doc_id)")
        db.execute("CREATE INDEX idx_documents_isin ON documents (isin, published_date)")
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
    stats["size_bytes"] = out.stat().st_size
    stats["run_id"] = run.run_id
    stats["shards"] = len(shard_paths)
    return stats


def pull_shards(remote: str, dest_dir: Path) -> list[Path]:
    """``rclone copy`` one Drive shard folder into ``dest_dir``; returns the
    shard files. Raises a clear error when rclone is unavailable."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            ["rclone", "copy", remote, str(dest_dir), "--include", "shard_*.parquet"],
            capture_output=True, text=True, timeout=3600)
    except FileNotFoundError as exc:
        raise RuntimeError("rclone not found on PATH; install rclone or pass --shards-dir") from exc
    if proc.returncode != 0:
        raise RuntimeError(f"rclone copy {remote} -> {dest_dir} failed: {proc.stderr[-500:]}")
    return sorted(dest_dir.rglob("shard_*.parquet"))


def _total_queried_gb(out: Path) -> tuple[float, float]:
    """(total GB of live data + W4 stores after this build, new store GB)."""
    sizes = 0.0
    repo_data = Path(__file__).resolve().parents[1] / "data"
    for d in (repo_data, out.parent):
        if d.is_dir():
            sizes += sum(p.stat().st_size for p in d.glob("*.db"))
    new_gb = out.stat().st_size / 1e9 if out.is_file() else 0.0
    return sizes / 1e9, new_gb


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="AR 2010-2020 Colab worklist export + shard loader (T-307, "
                    "SSD Protocol A; never writes the live data stores)")
    ap.add_argument("--ar-db", default=DEFAULT_AR_DB,
                    help="T-303 store with ar_index/ar_texts (read-only)")
    ap.add_argument("--export-worklist", default="",
                    help="write the pending worklist parquet here and exit")
    ap.add_argument("--upload-worklist", action="store_true",
                    help="also rclone the exported worklist to " + REMOTE_WORKLIST)
    ap.add_argument("--out", default=DEFAULT_OUT, help="output text store (new file)")
    ap.add_argument("--shards-dir", default="",
                    help="local folder of shard_*.parquet (recursive); default: pull from Drive")
    ap.add_argument("--remote-text", default=REMOTE_TEXT_SHARDS)
    ap.add_argument("--remote-ocr", default=REMOTE_OCR_SHARDS)
    ap.add_argument("--keep-shards", action="store_true",
                    help="keep the temp folder holding shards pulled from Drive")
    ap.add_argument("--limit-shards", type=int, default=0,
                    help="load at most N shards per source folder (0 = all)")
    args = ap.parse_args(argv)

    if args.export_worklist:
        result = export_worklist(args.ar_db, args.export_worklist)
        print(f"worklist: rows={result['rows']} by_priority={result['by_priority']} "
              f"seed_no_text={result['seed_no_text']} path={result['path']}")
        if args.upload_worklist:
            try:
                proc = subprocess.run(
                    ["rclone", "copyto", str(args.export_worklist), REMOTE_WORKLIST],
                    capture_output=True, text=True, timeout=1800)
            except FileNotFoundError as exc:
                raise RuntimeError("rclone not found on PATH; cannot upload the worklist") from exc
            if proc.returncode != 0:
                raise RuntimeError(f"rclone copyto failed: {proc.stderr[-500:]}")
            print(f"worklist uploaded: {REMOTE_WORKLIST}")
        return 0

    out = Path(args.out)
    tmp_holder: tempfile.TemporaryDirectory | None = None
    keep_dir: Path | None = None
    try:
        if args.shards_dir:
            shards = discover_shards(args.shards_dir)
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp_holder = tempfile.TemporaryDirectory(
                prefix="ar_colab_", dir=str(out.parent))
            base = Path(tmp_holder.name)
            shards = []
            for label, remote in (("text", args.remote_text), ("ocr", args.remote_ocr)):
                pulled = pull_shards(remote, base / label)
                if args.limit_shards > 0:
                    pulled = pulled[:args.limit_shards]
                shards.extend(pulled)
            keep_dir = base
        if args.limit_shards > 0 and args.shards_dir:
            shards = shards[:args.limit_shards]
        if not shards:
            raise ValueError("no shard_*.parquet found; run the Colab notebooks first")
        stats = build_text_store(out, shards)
    finally:
        if tmp_holder is not None and not args.keep_shards:
            tmp_holder.cleanup()
    if keep_dir is not None and args.keep_shards:
        print(f"kept pulled shards in {keep_dir}")
    total_gb, new_gb = _total_queried_gb(out)
    print(f"ar_colab_loader: run_id={stats['run_id']} shards={stats['shards']} "
          f"pages={stats['page_rows']} documents={stats['documents']} "
          f"dup_dropped={stats['dup_pages_dropped']} "
          f"empty_skipped={stats['empty_pages_skipped']} out={out}")
    print(f"size: {stats['size_bytes']} bytes ({new_gb:.3f} GB); "
          f"queried stores total {total_gb:.2f} GB of the {STORE_CAP_GB:.0f} GB cap")
    return 0


if __name__ == "__main__":
    sys.exit(main())
