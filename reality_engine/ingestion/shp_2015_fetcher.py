"""NSE shareholding-pattern backfill 2015-2020 (T-302, W4 Protocol A).

Fetches quarterly shareholding patterns from NSE's bulk endpoint
``corporate-share-holdings-master`` for ``2015-10-01..2020-12-31`` (the
``shp_index`` 2015-2020 gap: pre-2015-12 the endpoint returns 0 rows, and
the live sample query ``2016-01-01..2016-03-31`` returned ~1,576 rows back
to quarter-end ``31-DEC-2015``).

Store (default ``D:/RealityEngine/w4_sources/shp_2015_2020.db``):

- ``shp_history``: one row per filed pattern (symbol / ISIN / quarter-end /
  promoter & public percentages), deduplicated on
  ``(record_id, symbol, quarter_end, broadcast_at)``.
- ``dated_items``: the standard W4 dated-source rows (``source_name=
  'nse_shp'``, ``doc_kind='shareholding_pattern'``) plus the W1 audit
  columns ``run_id`` / ``src_doc`` / ``src_row``, so W2/W3 can query
  ``dated_items`` uniformly across every ``w4_sources/*.db`` file.
- ``build_run`` (via :class:`reality_engine.research.build_run.BuildRun`)
  and ``w4_build_meta`` audit tables. Both data tables carry ``run_id``
  and ``src_doc``/``src_row``, so ``check_source_columns`` returns ``[]``
  for both.

Point-in-time rule (never ``fetched_at``): ``published_at`` comes from the
source ``broadcastDate`` (else ``submissionDate``, else ``date``),
converted to ISO (``YYYY-MM-DDTHH:MM:SS`` when a time is present, else
``YYYY-MM-DDT00:00:00Z``); ``published_date`` is its date part and
``timestamp_origin='source'``. ``quarter_end`` is parsed from the source
``date`` field (``DD-Mon-YYYY``).

Builds follow SSD Protocol A strictly (``docs/SSD_WRITE_PROTOCOL.md`` A):
fresh ``<out>.tmp`` file, ``journal_mode=OFF`` / ``synchronous=OFF``, rows
sorted before insert, ``executemany`` in 50,000-row batches, indexes only
AFTER the load, ``ANALYZE``, ``journal_mode=DELETE``, atomic
``os.replace``. ``--merge`` (the default) reloads existing rows read-only
through ``connect_ro`` and rebuilds cleanly; ``--no-merge`` overwrites.

Session bootstrap uses ``curl_cffi`` impersonation when available
(falling back to ``requests``); ``http_get`` is injectable for tests.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from reality_engine.db.readonly import connect_ro
from reality_engine.research.build_run import BuildRun

__all__ = [
    "SOURCE_NAME", "DOC_KIND", "ENDPOINT", "HOMEPAGE", "DEFAULT_OUT",
    "DEFAULT_START", "DEFAULT_END", "BATCH_SIZE", "TRUNCATION_THRESHOLD",
    "SHP_COLUMNS", "DATED_ITEMS_COLUMNS",
    "parse_pct", "parse_nse_date", "parse_nse_datetime",
    "quarterly_windows", "normalize_record", "build_rows",
    "load_sector_maps", "make_session", "fetch_all", "write_shp_store", "main",
]

SOURCE_NAME = "nse_shp"
DOC_KIND = "shareholding_pattern"
HOMEPAGE = "https://www.nseindia.com"
ENDPOINT = "https://www.nseindia.com/api/corporate-share-holdings-master"
DEFAULT_OUT = "D:/RealityEngine/w4_sources/shp_2015_2020.db"
DEFAULT_START = date(2015, 10, 1)
DEFAULT_END = date(2020, 12, 31)
DEFAULT_MASTER_DB = (
    Path(__file__).resolve().parents[2] / "reality_engine" / "data" / "equity_intelligence.db"
)

BATCH_SIZE = 50_000
#: At/above this many rows a window is treated as possibly truncated and
#: is re-fetched as two halves (the endpoint caps bulk responses).
TRUNCATION_THRESHOLD = 4_500
MAX_SUBDIVIDE_DEPTH = 14

SHP_COLUMNS = (
    "record_id", "symbol", "isin", "company_name", "quarter_end", "broadcast_at",
    "published_date", "submission_date", "promoter_pct", "public_pct",
    "employee_trust_pct", "dr_pct", "revised", "revised_date", "xbrl_url",
    "raw_desc", "timestamp_origin", "fetched_at", "run_id", "src_doc", "src_row",
)

#: dated_items insert columns: the standard W4 columns plus the W1 audit
#: columns (run_id, src_doc, src_row) so check_source_columns returns [].
DATED_ITEMS_COLUMNS = (
    "source_name", "doc_kind", "published_at", "published_date", "timestamp_origin",
    "fetched_at", "url", "pdf_url", "title", "body", "content_hash",
    "symbols_json", "isins_json", "sectors_json", "extra_json",
    "run_id", "src_doc", "src_row",
)

CREATE_SHP_HISTORY = """CREATE TABLE shp_history (
    record_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    isin TEXT,
    company_name TEXT,
    quarter_end TEXT NOT NULL,
    broadcast_at TEXT NOT NULL,
    published_date TEXT NOT NULL,
    submission_date TEXT,
    promoter_pct REAL,
    public_pct REAL,
    employee_trust_pct REAL,
    dr_pct REAL,
    revised TEXT,
    revised_date TEXT,
    xbrl_url TEXT,
    raw_desc TEXT,
    timestamp_origin TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    run_id TEXT NOT NULL,
    src_doc TEXT NOT NULL,
    src_row TEXT NOT NULL
)"""

CREATE_DATED_ITEMS = """CREATE TABLE dated_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_name TEXT NOT NULL,
    doc_kind TEXT NOT NULL,
    published_at TEXT NOT NULL,
    published_date TEXT NOT NULL,
    timestamp_origin TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    url TEXT NOT NULL,
    pdf_url TEXT,
    title TEXT NOT NULL,
    body TEXT,
    content_hash TEXT NOT NULL,
    symbols_json TEXT NOT NULL,
    isins_json TEXT NOT NULL,
    sectors_json TEXT NOT NULL,
    extra_json TEXT,
    run_id TEXT NOT NULL,
    src_doc TEXT NOT NULL,
    src_row TEXT NOT NULL
)"""

CREATE_W4_META = """CREATE TABLE w4_build_meta (
    meta_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    script_path TEXT NOT NULL,
    built_at TEXT NOT NULL,
    notes TEXT,
    row_count INTEGER NOT NULL
)"""

INSERT_SHP = (
    f"INSERT INTO shp_history ({', '.join(SHP_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(SHP_COLUMNS))})"
)
INSERT_DATED = (
    f"INSERT INTO dated_items ({', '.join(DATED_ITEMS_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(DATED_ITEMS_COLUMNS))})"
)
INSERT_META = (
    "INSERT INTO w4_build_meta (run_id, script_path, built_at, notes, row_count) "
    "VALUES (?, ?, ?, ?, ?)"
)


# --------------------------------------------------------------------------- #
# Value parsing (NSE live shapes)
# --------------------------------------------------------------------------- #
def _clean(value: Any) -> str:
    return "" if value is None else str(value).strip()


def parse_pct(value: Any) -> float | None:
    """Parse an NSE percentage cell to ``float``; junk (``-``, ``N/A``,
    ``None``, ``'N'``, empty) becomes ``None``. Commas and a trailing
    ``%`` are tolerated."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace(",", "")
    if s.endswith("%"):
        s = s[:-1].strip()
    if not s or s in ("-", "--", "N/A", "NA", "None", "null"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


_NSE_DATE_FORMATS = ("%d-%b-%Y", "%d-%B-%Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%d-%m-%Y")


def parse_nse_date(value: Any) -> date | None:
    """Parse an NSE date/datetime string to a ``date`` (``None`` if junk).

    Accepts ``31-DEC-2015``, ``04-APR-2016 17:15:01`` and ISO dates. Month
    names are case-insensitive."""
    s = _clean(value).upper()
    if not s:
        return None
    candidates = [s, s.split()[0]] if " " in s and ":" not in s.split()[-1] else [s]
    for cand in candidates:
        for fmt in _NSE_DATE_FORMATS:
            try:
                return datetime.strptime(cand, fmt).date()
            except ValueError:
                continue
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%B-%Y %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def parse_nse_datetime(value: Any) -> str | None:
    """Parse an NSE timestamp to ISO ``published_at`` text.

    ``04-APR-2016 17:15:01`` -> ``2016-04-04T17:15:01``; a bare date ->
    ``YYYY-MM-DDT00:00:00Z``. ``None`` when unparseable."""
    s = _clean(value)
    if not s:
        return None
    up = s.upper()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%B-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(up, fmt).strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            continue
    d = parse_nse_date(s)
    if d is not None:
        return f"{d.isoformat()}T00:00:00Z"
    return None


def _iso_date_or_none(value: Any) -> str | None:
    d = parse_nse_date(value)
    return d.isoformat() if d is not None else None


def _published_at(raw: dict) -> str | None:
    """Point-in-time chain: broadcastDate, else submissionDate, else date."""
    for key in ("broadcastDate", "submissionDate", "date"):
        parsed = parse_nse_datetime(raw.get(key))
        if parsed:
            return parsed
    return None


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- #
# Quarterly windows
# --------------------------------------------------------------------------- #
def quarterly_windows(start: date, end: date) -> list[tuple[date, date]]:
    """Quarter windows (Jan-Mar, Apr-Jun, Jul-Sep, Oct-Dec) covering
    ``[start, end]``, each clipped to the range."""
    if end < start:
        return []
    out: list[tuple[date, date]] = []
    year, month = start.year, ((start.month - 1) // 3) * 3 + 1
    while date(year, month, 1) <= end:
        q_start = date(year, month, 1)
        if month == 10:
            q_end = date(year, 12, 31)
            year, month = year + 1, 1
        else:
            q_end = date(year, month + 3, 1) - timedelta(days=1)
            month += 3
        lo, hi = max(q_start, start), min(q_end, end)
        if lo <= hi:
            out.append((lo, hi))
    return out


def _split_window(window: tuple[date, date]) -> list[tuple[date, date]]:
    start, end = window
    mid = start + (end - start) // 2
    return [(start, mid), (mid + timedelta(days=1), end)]


# --------------------------------------------------------------------------- #
# Record normalisation
# --------------------------------------------------------------------------- #
def _pct_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value:g}"


def normalize_record(
    raw: Any,
    *,
    run_id: str,
    fetched_at: str,
    sectors_by_isin: dict[str, list[str]] | None = None,
    sectors_by_symbol: dict[str, list[str]] | None = None,
) -> tuple[tuple, tuple] | None:
    """One raw NSE row -> ``(shp_history tuple, dated_items tuple)``.

    Returns ``None`` (row skipped) when symbol, quarter-end or every
    publication date is missing/unparseable: ``quarter_end``,
    ``broadcast_at`` and ``published_date`` are NOT NULL and a row that
    cannot be dated or keyed must never be written."""
    if not isinstance(raw, dict):
        return None
    symbol = _clean(raw.get("symbol")).upper()
    if not symbol:
        return None
    quarter = parse_nse_date(raw.get("date"))
    if quarter is None:
        return None
    quarter_end = quarter.isoformat()
    published_at = _published_at(raw)
    if published_at is None:
        return None
    broadcast_at = parse_nse_datetime(raw.get("broadcastDate")) or published_at
    published_date = published_at[:10]

    isin = _clean(raw.get("isin")) or None
    company_name = _clean(raw.get("name")) or None
    promoter = parse_pct(raw.get("pr_and_prgrp"))
    public = parse_pct(raw.get("public_val"))
    employee = parse_pct(raw.get("employeeTrusts"))
    dr = parse_pct(raw.get("underlyingDrs"))
    revised = _clean(raw.get("revisedData")) or None
    revised_date = _iso_date_or_none(raw.get("revisedDate")) or (_clean(raw.get("revisedDate")) or None)
    xbrl_url = _clean(raw.get("xbrl")) or None
    raw_desc = _clean(raw.get("desc")) or None
    record_id = _clean(raw.get("recordId")) or f"{symbol}|{quarter_end}|{broadcast_at}"
    src_row = _clean(raw.get("recordId")) or record_id

    shp_row = (
        record_id, symbol, isin, company_name, quarter_end, broadcast_at,
        published_date, _iso_date_or_none(raw.get("submissionDate")),
        promoter, public, employee, dr, revised, revised_date, xbrl_url,
        raw_desc, "source", fetched_at, run_id, ENDPOINT, src_row,
    )

    sectors: set[str] = set()
    if isin and sectors_by_isin:
        sectors.update(sectors_by_isin.get(isin.upper(), []))
    if sectors_by_symbol:
        sectors.update(sectors_by_symbol.get(symbol, []))
    url = xbrl_url or ENDPOINT
    title = f"Shareholding pattern: {symbol} {quarter_end}"
    body = (
        f"{symbol} ({isin or 'no ISIN'}) shareholding pattern for quarter ending "
        f"{quarter_end}: promoter { _pct_text(promoter)}%, public {_pct_text(public)}%, "
        f"employee trusts {_pct_text(employee)}%, underlying DRs {_pct_text(dr)}%."
    )
    content_hash = hashlib.sha256(
        f"{SOURCE_NAME}|{DOC_KIND}|{record_id}|{symbol}|{quarter_end}|{broadcast_at}".encode("utf-8")
    ).hexdigest()
    extra_json = json.dumps({
        "record_id": record_id, "quarter_end": quarter_end, "broadcast_at": broadcast_at,
        "company_name": company_name, "promoter_pct": promoter, "public_pct": public,
        "employee_trust_pct": employee, "dr_pct": dr, "revised": revised,
        "revised_date": revised_date, "raw_desc": raw_desc,
    }, sort_keys=True)
    dated_row = (
        SOURCE_NAME, DOC_KIND, published_at, published_date, "source", fetched_at,
        url, xbrl_url, title, body, content_hash,
        json.dumps([symbol]), json.dumps([isin] if isin else []),
        json.dumps(sorted(sectors)), extra_json, run_id, ENDPOINT, src_row,
    )
    return shp_row, dated_row


def _shp_key(row: tuple) -> tuple:
    # (record_id, symbol, quarter_end, broadcast_at) in SHP_COLUMNS order.
    return (row[0], row[1], row[4], row[5])


def _dated_key(row: tuple) -> tuple:
    # (source_name, url, content_hash) in DATED_ITEMS_COLUMNS order.
    return (row[0], row[6], row[10])


def build_rows(
    records: list[dict],
    *,
    run_id: str,
    fetched_at: str,
    sectors_by_isin: dict[str, list[str]] | None = None,
    sectors_by_symbol: dict[str, list[str]] | None = None,
) -> tuple[list[tuple], list[tuple], dict]:
    """Normalise raw rows -> (shp rows, dated rows, stats), deduped and
    sorted (shp by ``(symbol, quarter_end, broadcast_at, record_id)``;
    dated by ``(published_date, source_name, content_hash)``). First
    occurrence wins among duplicates."""
    shp_by_key: dict[tuple, tuple] = {}
    dated_by_key: dict[tuple, tuple] = {}
    skipped = 0
    for raw in records or []:
        made = normalize_record(
            raw, run_id=run_id, fetched_at=fetched_at,
            sectors_by_isin=sectors_by_isin, sectors_by_symbol=sectors_by_symbol,
        )
        if made is None:
            skipped += 1
            continue
        shp_row, dated_row = made
        shp_by_key.setdefault(_shp_key(shp_row), shp_row)
        dated_by_key.setdefault(_dated_key(dated_row), dated_row)
    shp_rows = sorted(shp_by_key.values(), key=lambda r: (r[1], r[4], r[5], r[0]))
    dated_rows = sorted(dated_by_key.values(), key=lambda r: (r[3], r[0], r[10]))
    stats = {"input": len(records or []), "skipped": skipped,
             "shp_rows": len(shp_rows), "dated_rows": len(dated_rows)}
    return shp_rows, dated_rows, stats


# --------------------------------------------------------------------------- #
# Company / sector enrichment (read-only, fail gracefully)
# --------------------------------------------------------------------------- #
def load_sector_maps(
    master_db: str | Path | None = None,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """ISIN/symbol -> sector labels from ``master_companies`` +
    ``company_industry``, read read-only via ``connect_ro``. A missing or
    unreadable DB yields ``({}, {})`` (sectors stay ``[]``); never raises."""
    path = Path(master_db) if master_db else DEFAULT_MASTER_DB
    if not path.is_file():
        return {}, {}
    by_isin: dict[str, set[str]] = {}
    by_symbol: dict[str, set[str]] = {}

    def add(isin: Any, symbol: Any, *labels: Any) -> None:
        vals = {str(v).strip() for v in labels if v is not None and str(v).strip()}
        if not vals:
            return
        if isin and str(isin).strip():
            by_isin.setdefault(str(isin).strip().upper(), set()).update(vals)
        if symbol and str(symbol).strip():
            by_symbol.setdefault(str(symbol).strip().upper(), set()).update(vals)

    try:
        con = connect_ro(path)
        try:
            for isin, sym, sector, industry in con.execute(
                "SELECT isin, nse_symbol, sector, industry FROM master_companies"
            ).fetchall():
                add(isin, sym, sector, industry)
            has_ci = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='company_industry'"
            ).fetchone()
            if has_ci:
                for isin, sym, sector, industry, basic in con.execute(
                    "SELECT isin, symbol, sector, industry, basic_industry FROM company_industry"
                ).fetchall():
                    add(isin, sym, sector, industry, basic)
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return {}, {}
    return ({k: sorted(v) for k, v in by_isin.items()},
            {k: sorted(v) for k, v in by_symbol.items()})


# --------------------------------------------------------------------------- #
# HTTP: session bootstrap, retries, cookie refresh, sub-chunking
# --------------------------------------------------------------------------- #
def make_session():
    """Browser-impersonating session when ``curl_cffi`` is available."""
    try:
        from curl_cffi import requests as _cr  # type: ignore[import-not-found]

        return _cr.Session(impersonate="chrome")
    except ImportError:
        import requests

        return requests.Session()


def _bootstrap(session: Any, timeout: float = 30.0) -> None:
    """Prime NSE cookies (a 401/403 without this is the normal failure)."""
    session.get(HOMEPAGE, timeout=timeout)


def endpoint_url(start: date, end: date) -> str:
    return (f"{ENDPOINT}?index=equities&from_date={start.strftime('%d-%m-%Y')}"
            f"&to_date={end.strftime('%d-%m-%Y')}")


def _session_get_json(session: Any, url: str, *, retries: int, delay: float,
                      sleeper: Callable[[float], None]) -> list[dict]:
    last_exc: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            resp = session.get(url, timeout=30)
            status = getattr(resp, "status_code", 200)
            if status in (401, 403):
                _bootstrap(session)  # refresh cookies, then retry below
                resp = session.get(url, timeout=30)
                status = getattr(resp, "status_code", 200)
            if status != 200:
                raise RuntimeError(f"HTTP {status} for {url}")
            data = resp.json()
            if not isinstance(data, list):
                raise RuntimeError(f"expected JSON list from {url}, got {type(data).__name__}")
            return data
        except Exception as exc:  # noqa: BLE001 - retry then sub-chunk/raise
            last_exc = exc
            if attempt + 1 < retries:
                sleeper(delay * (attempt + 1))
    raise RuntimeError(f"fetch failed for {url}: {last_exc}") from last_exc


def _fetch_window(
    window: tuple[date, date],
    *,
    http_get: Callable[[str], list[dict]] | None,
    session: Any,
    retries: int,
    delay: float,
    sleeper: Callable[[float], None],
) -> list[dict]:
    url = endpoint_url(*window)
    if http_get is not None:
        last_exc: Exception | None = None
        for attempt in range(max(1, retries)):
            try:
                data = http_get(url)
                if not isinstance(data, list):
                    raise RuntimeError(f"expected JSON list from {url}")
                return data
            except Exception as exc:  # noqa: BLE001 - retry, then sub-chunk
                last_exc = exc
                if attempt + 1 < retries:
                    sleeper(delay * (attempt + 1))
        raise RuntimeError(f"fetch failed for {url}: {last_exc}") from last_exc
    return _session_get_json(session, url, retries=retries, delay=delay, sleeper=sleeper)


def _fetch_recursive(
    window: tuple[date, date],
    *,
    http_get: Callable[[str], list[dict]] | None,
    session: Any,
    retries: int,
    delay: float,
    sleeper: Callable[[float], None],
    errors: list[dict],
    depth: int = 0,
) -> list[dict]:
    """Fetch one window; on failure or a possibly-truncated response
    (>= TRUNCATION_THRESHOLD rows) halve the window and recurse."""
    try:
        rows = _fetch_window(window, http_get=http_get, session=session,
                             retries=retries, delay=delay, sleeper=sleeper)
    except Exception as exc:  # noqa: BLE001 - sub-chunk, else record + move on
        if window[0] < window[1] and depth < MAX_SUBDIVIDE_DEPTH:
            out: list[dict] = []
            for half in _split_window(window):
                out.extend(_fetch_recursive(
                    half, http_get=http_get, session=session, retries=retries,
                    delay=delay, sleeper=sleeper, errors=errors, depth=depth + 1))
            return out
        errors.append({"window": [window[0].isoformat(), window[1].isoformat()],
                       "error": str(exc)})
        return []
    if len(rows) >= TRUNCATION_THRESHOLD and window[0] < window[1] and depth < MAX_SUBDIVIDE_DEPTH:
        out = []
        for half in _split_window(window):
            out.extend(_fetch_recursive(
                half, http_get=http_get, session=session, retries=retries,
                delay=delay, sleeper=sleeper, errors=errors, depth=depth + 1))
        return out
    return rows


def fetch_all(
    start: date,
    end: date,
    *,
    http_get: Callable[[str], list[dict]] | None = None,
    session: Any = None,
    delay: float = 0.5,
    retries: int = 3,
    sleeper: Callable[[float], None] = time.sleep,
) -> tuple[list[dict], list[dict]]:
    """Fetch ``[start, end]`` in quarterly windows (splitting halves when a
    window fails or looks truncated). Returns ``(records, errors)``. A
    polite ``delay`` is slept between window requests."""
    errors: list[dict] = []
    records: list[dict] = []
    own_session = session is None and http_get is None
    sess = session or (make_session() if own_session else None)
    if own_session:
        _bootstrap(sess)
    windows = quarterly_windows(start, end)
    for i, window in enumerate(windows):
        records.extend(_fetch_recursive(
            window, http_get=http_get, session=sess, retries=retries,
            delay=delay, sleeper=sleeper, errors=errors))
        if i + 1 < len(windows) and delay > 0:
            sleeper(delay)
    return records, errors


# --------------------------------------------------------------------------- #
# Protocol-A store write (+ read-only merge reload)
# --------------------------------------------------------------------------- #
def _load_existing(out: Path, table: str, columns: tuple[str, ...]) -> list[tuple]:
    """Existing rows (read-only via ``connect_ro``) in ``columns`` order;
    ``[]`` when the file/table/columns are absent."""
    if not out.is_file():
        return []
    try:
        con = connect_ro(out)
    except Exception:  # noqa: BLE001 - merge is best-effort on a bad file
        return []
    try:
        has = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not has:
            return []
        present = {r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
        if not set(columns) <= present:
            return []
        col_sql = ", ".join(f'"{c}"' for c in columns)
        return [tuple(r) for r in con.execute(f"SELECT {col_sql} FROM {table}").fetchall()]
    except Exception:  # noqa: BLE001 - unreadable store: rebuild fresh
        return []
    finally:
        con.close()


def _restamp(row: tuple, run_idx: int, run_id: str) -> tuple:
    vals = list(row)
    vals[run_idx] = run_id
    return tuple(vals)


def write_shp_store(
    out: str | Path,
    records: list[dict],
    *,
    run: BuildRun | None = None,
    fetched_at: str | None = None,
    sectors_by_isin: dict[str, list[str]] | None = None,
    sectors_by_symbol: dict[str, list[str]] | None = None,
    merge: bool = True,
    notes: str = "",
) -> dict:
    """Protocol-A write of ``shp_history`` + ``dated_items`` (+ ``build_run``
    via ``BuildRun`` and ``w4_build_meta``) to ``out``.

    Builds a fresh ``<out>.tmp`` (``journal_mode=OFF`` /
    ``synchronous=OFF``), sorted rows, ``executemany`` in ``BATCH_SIZE``
    batches, indexes AFTER the load, ``ANALYZE``, ``journal_mode=DELETE``,
    atomic ``os.replace``. With ``merge`` the existing rows are reloaded
    read-only first and new rows win on the dedupe keys; all rows are
    restamped with this run's ``run_id``. Returns counts incl. ``run_id``.
    """
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fetched = fetched_at or utc_now_iso()
    if run is None:
        run = BuildRun.start(
            method="shp_2015_fetcher NSE corporate-share-holdings-master",
            script=__file__,
            reason=notes or "T-302 shp_2015 backfill (2015-2020)",
            input_files=[out] if out.is_file() else [],
        )
    shp_rows, dated_rows, stats = build_rows(
        records, run_id=run.run_id, fetched_at=fetched,
        sectors_by_isin=sectors_by_isin, sectors_by_symbol=sectors_by_symbol)

    existing_shp = _load_existing(out, "shp_history", SHP_COLUMNS) if merge else []
    existing_dated = _load_existing(out, "dated_items", DATED_ITEMS_COLUMNS) if merge else []
    if existing_shp or existing_dated:
        shp_idx = SHP_COLUMNS.index("run_id")
        dated_idx = DATED_ITEMS_COLUMNS.index("run_id")
        merged_shp = {_shp_key(r): _restamp(r, shp_idx, run.run_id) for r in existing_shp}
        for r in shp_rows:
            merged_shp[_shp_key(r)] = r
        shp_rows = sorted(merged_shp.values(), key=lambda r: (r[1], r[4], r[5], r[0]))
        merged_dated = {_dated_key(r): _restamp(r, dated_idx, run.run_id) for r in existing_dated}
        for r in dated_rows:
            merged_dated[_dated_key(r)] = r
        dated_rows = sorted(merged_dated.values(), key=lambda r: (r[3], r[0], r[10]))

    tmp = Path(str(out) + ".tmp")
    for stale in (tmp, Path(str(tmp) + "-journal"), Path(str(tmp) + "-wal"), Path(str(tmp) + "-shm")):
        stale.unlink(missing_ok=True)
    meta_notes = "; ".join(p for p in (
        notes,
        f"merge={merge} existing_shp={len(existing_shp)} existing_dated={len(existing_dated)}",
        f"input={stats['input']} skipped={stats['skipped']}",
    ) if p)
    db = sqlite3.connect(str(tmp))
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA cache_size=-1000000")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(CREATE_SHP_HISTORY)
        db.execute(CREATE_DATED_ITEMS)
        db.execute(CREATE_W4_META)
        for i in range(0, len(shp_rows), BATCH_SIZE):
            db.executemany(INSERT_SHP, shp_rows[i:i + BATCH_SIZE])
            db.commit()
        for i in range(0, len(dated_rows), BATCH_SIZE):
            db.executemany(INSERT_DATED, dated_rows[i:i + BATCH_SIZE])
            db.commit()
        db.executemany(INSERT_META, [(run.run_id, str(Path(__file__).resolve()),
                                      utc_now_iso(), meta_notes, len(shp_rows))])
        db.commit()
        run.write(db)
        # Indexes only AFTER the bulk load (Protocol A), then ANALYZE.
        db.execute("CREATE UNIQUE INDEX ux_shp_record "
                   "ON shp_history (record_id, symbol, quarter_end, broadcast_at)")
        db.execute("CREATE INDEX idx_shp_symbol_quarter "
                   "ON shp_history (symbol, quarter_end)")
        db.execute("CREATE INDEX idx_shp_isin ON shp_history (isin)")
        db.execute("CREATE INDEX idx_shp_pubdate ON shp_history (published_date)")
        db.execute("CREATE UNIQUE INDEX ux_dated_items_hash_url "
                   "ON dated_items (source_name, url, content_hash)")
        db.execute("CREATE INDEX idx_dated_items_pubdate "
                   "ON dated_items (published_date, source_name, content_hash)")
        db.execute("CREATE INDEX idx_dated_items_origin "
                   "ON dated_items (timestamp_origin, published_at)")
        db.execute("ANALYZE")
        try:
            run.finish(db, bytes_written=tmp.stat().st_size, notes=meta_notes)
        except OSError:
            run.finish(db, notes=meta_notes)
        db.commit()
        db.execute("PRAGMA journal_mode=DELETE")
    except Exception:
        db.close()
        for stale in (tmp, Path(str(tmp) + "-journal"), Path(str(tmp) + "-wal"), Path(str(tmp) + "-shm")):
            stale.unlink(missing_ok=True)
        raise
    db.close()
    os.replace(tmp, out)
    return {"run_id": run.run_id, "shp_rows": len(shp_rows),
            "dated_rows": len(dated_rows), "skipped": stats["skipped"],
            "input": stats["input"], "existing_shp": len(existing_shp)}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _iso_date_arg(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {value!r}") from exc


def main(argv: list[str] | None = None, *,
         http_get: Callable[[str], list[dict]] | None = None,
         sleeper: Callable[[float], None] = time.sleep) -> int:
    ap = argparse.ArgumentParser(
        description="NSE shareholding-pattern backfill 2015-2020 (T-302, W4 Protocol A)")
    ap.add_argument("--start", type=_iso_date_arg, default=DEFAULT_START,
                    help="start date YYYY-MM-DD (default 2015-10-01)")
    ap.add_argument("--end", type=_iso_date_arg, default=DEFAULT_END,
                    help="end date YYYY-MM-DD (default 2020-12-31)")
    ap.add_argument("--out", default=DEFAULT_OUT,
                    help="output SQLite store (Protocol-A rebuild; merge unless --no-merge)")
    ap.add_argument("--delay", type=float, default=0.5,
                    help="polite delay in seconds between requests (default 0.5)")
    ap.add_argument("--no-merge", action="store_true",
                    help="overwrite the store instead of merging existing rows")
    args = ap.parse_args(argv)

    by_isin, by_symbol = load_sector_maps()
    records, errors = fetch_all(args.start, args.end, http_get=http_get,
                                delay=args.delay, sleeper=sleeper)
    notes = (f"window {args.start.isoformat()}..{args.end.isoformat()} "
             f"from {ENDPOINT}; errors={len(errors)}")
    if errors:
        notes += f"; first_errors={errors[:3]}"
    result = write_shp_store(
        args.out, records, sectors_by_isin=by_isin, sectors_by_symbol=by_symbol,
        merge=not args.no_merge, notes=notes)
    print(f"shp_2015_fetcher: run_id={result['run_id']} input={result['input']} "
          f"skipped={result['skipped']} shp_rows={result['shp_rows']} "
          f"dated_rows={result['dated_rows']} errors={len(errors)} out={args.out}")
    for err in errors:
        print(f"  window {err['window']} failed: {err['error']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
