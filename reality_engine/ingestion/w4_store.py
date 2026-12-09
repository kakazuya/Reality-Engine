"""Shared W4 dated-source store builder, deterministic tagger (T-283).

W4 fetchers (news, filings, macro, ...) land dated items in one small SQLite
store per source family under ``D:/RealityEngine/w4_sources/*.db``. Every
store shares the ``dated_items`` schema below plus a ``w4_build_meta`` audit
table, so backtests can query 2021-2025 point-in-time and live-forward runs
can append without either side inventing its own layout.

Builds follow SSD Protocol A strictly (``docs/SSD_WRITE_PROTOCOL.md`` A):
build into a fresh ``<db>.tmp`` file with ``journal_mode=OFF`` /
``synchronous=OFF``, rows sorted by ``(published_date, source_name,
content_hash)``, bulk ``executemany`` inserts in 50,000-row batches, indexes
created only after the load, ``ANALYZE``, then ``journal_mode=DELETE`` and an
atomic rename over the target. No in-place WAL updates, no file compaction
pass, no copying of store files. ``merge_into_store`` therefore reloads the
existing rows read-only and rebuilds cleanly instead of patching the live
file.

Point-in-time contract (see ``docs/W4_DATED_SOURCES.md``):
``timestamp_origin='source'`` means ``published_at`` is the publisher-stated
publication time and may be used at face value in 2021-2025 backtests.
``timestamp_origin='fetch'`` means ``published_at`` is when we fetched the
item; such a row is only knowable from ``fetched_at`` onward and must not be
treated as published then in a backtest.

Fail-closed: the tagger returns empty lists on empty text or an empty
company index; the builder raises ``ValueError`` on an item it cannot date
or key, rather than writing a row it cannot deduplicate.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reality_engine.db.readonly import connect_ro
from reality_engine.research.build_run import BuildRun

logger = logging.getLogger("reality_engine.w4_store")

__all__ = [
    "W4_ROOT",
    "MAX_TAG_SYMBOLS",
    "BATCH_SIZE",
    "DatedItem",
    "CompanySectorTagger",
    "sha256_text",
    "utc_now_iso",
    "ensure_iso_date",
    "write_dated_store",
    "merge_into_store",
]

#: Root holding every W4 dated-source store (``<family>.db`` files).
W4_ROOT = Path("D:/RealityEngine/w4_sources")

#: Master DB the tagger loads companies from by default.
DEFAULT_MASTER_DB = (
    Path(__file__).resolve().parents[2] / "reality_engine" / "data" / "equity_intelligence.db"
)

MAX_TAG_SYMBOLS = 12
BATCH_SIZE = 50_000

CREATE_DATED_ITEMS_SQL = """CREATE TABLE dated_items (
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

CREATE_META_SQL = """CREATE TABLE w4_build_meta (
    meta_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    script_path TEXT NOT NULL,
    built_at TEXT NOT NULL,
    notes TEXT,
    row_count INTEGER NOT NULL
)"""

INSERT_DATED_SQL = (
    "INSERT INTO dated_items (source_name, doc_kind, published_at, published_date, "
    "timestamp_origin, fetched_at, url, pdf_url, title, body, content_hash, "
    "symbols_json, isins_json, sectors_json, extra_json, run_id, src_doc, src_row) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

INSERT_META_SQL = (
    "INSERT INTO w4_build_meta (run_id, script_path, built_at, notes, row_count) "
    "VALUES (?, ?, ?, ?, ?)"
)

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def sha256_text(text: str) -> str:
    """Hex SHA-256 of ``text`` (UTF-8; ``None`` hashes as the empty string)."""
    return hashlib.sha256(("" if text is None else str(text)).encode("utf-8")).hexdigest()


def utc_now_iso() -> str:
    """Current UTC time as ``YYYY-MM-DDTHH:MM:SSZ``."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_iso_date(value: Any) -> str | None:
    """Parse ``value`` to a ``YYYY-MM-DD`` date, or ``None`` when unparseable.

    Accepts ISO dates and datetimes (a trailing ``Z`` is understood). For a
    datetime with an offset the date is the one written in that offset (the
    source-local publication date), never converted to another timezone:
    point-in-time correctness depends on not shifting an item across days.
    """
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
    try:
        return datetime.fromisoformat(iso).date().isoformat()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d %b %Y", "%d %B %Y",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _json_list_str(value: Any) -> str:
    """Normalise a tag list (list, JSON string, single value) to sorted JSON."""
    if value is None:
        return "[]"
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return "[]"
        try:
            parsed = json.loads(s)
        except json.JSONDecodeError:
            parsed = [s]
        if not isinstance(parsed, (list, tuple, set)):
            parsed = [parsed]
    else:
        parsed = list(value)
    items = sorted({str(v).strip() for v in parsed if str(v).strip()})
    return json.dumps(items, ensure_ascii=False)


def _json_extra_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


@dataclass
class DatedItem:
    """One row of ``dated_items`` (``item_id`` is assigned by the store)."""

    source_name: str
    doc_kind: str
    published_at: str
    published_date: str
    timestamp_origin: str
    fetched_at: str
    url: str
    title: str
    pdf_url: str | None = None
    body: str | None = None
    content_hash: str = ""
    symbols_json: str = "[]"
    isins_json: str = "[]"
    sectors_json: str = "[]"
    extra_json: str | None = None
    run_id: str = ""
    src_doc: str = ""
    src_row: str = ""
    item_id: int | None = None

    def to_row(self) -> tuple:
        """Row tuple in ``INSERT_DATED_SQL`` column order."""
        return (
            self.source_name, self.doc_kind, self.published_at, self.published_date,
            self.timestamp_origin, self.fetched_at, self.url, self.pdf_url, self.title,
            self.body, self.content_hash, self.symbols_json, self.isins_json,
            self.sectors_json, self.extra_json, self.run_id, self.src_doc, self.src_row,
        )


def _normalize_item(item: Any, default_run_id: str = "") -> DatedItem:
    """Coerce a dict / ``DatedItem`` into a storable ``DatedItem``.

    Derives ``published_date`` from ``published_at`` when absent (and vice
    versa), computes ``content_hash`` from title+body when absent, and
    normalises tag lists given as lists or JSON strings. Raises
    ``ValueError`` when a NOT NULL key field is missing or the item cannot
    be dated: a builder must never write a row it cannot deduplicate.
    """
    if isinstance(item, DatedItem):
        data: dict[str, Any] = asdict(item)
    elif isinstance(item, Mapping):
        data = dict(item)
    else:
        raise TypeError(f"dated item must be a dict or DatedItem, got {type(item)!r}")

    def pick(*keys: str) -> Any:
        for k in keys:
            if data.get(k) is not None:
                return data.get(k)
        return None

    published_at = str(pick("published_at") or "").strip()
    published_date = ensure_iso_date(pick("published_date")) or ensure_iso_date(published_at)
    if not published_date:
        raise ValueError(
            f"dated item has no parseable published_date/published_at "
            f"(url={data.get('url')!r}, published_at={data.get('published_at')!r})"
        )
    if not published_at:
        published_at = f"{published_date}T00:00:00Z"

    origin = str(pick("timestamp_origin") or "source").strip().lower()
    if origin not in ("source", "fetch"):
        raise ValueError(f"timestamp_origin must be 'source' or 'fetch', got {origin!r}")

    source_name = str(pick("source_name") or "").strip()
    doc_kind = str(pick("doc_kind") or "").strip()
    url = str(pick("url") or "").strip()
    missing = [n for n, v in (("source_name", source_name), ("doc_kind", doc_kind), ("url", url)) if not v]
    if missing:
        raise ValueError(f"dated item missing required field(s): {', '.join(missing)}")

    title = "" if pick("title") is None else str(pick("title"))
    body_raw = pick("body")
    body = None if body_raw is None else str(body_raw)
    content_hash = str(pick("content_hash") or "").strip() or sha256_text(f"{title}\n{body or ''}")
    # W1 audit trail: preserve an existing row's values on merge; new rows
    # take the build's run_id and derive src_doc/src_row from the source.
    run_id = str(pick("run_id") or default_run_id or "").strip()
    src_doc = str(pick("src_doc") or url).strip()
    src_row = str(pick("src_row") or f"{source_name}:{content_hash[:16]}").strip()

    return DatedItem(
        source_name=source_name,
        doc_kind=doc_kind,
        published_at=published_at,
        published_date=published_date,
        timestamp_origin=origin,
        fetched_at=str(pick("fetched_at") or utc_now_iso()),
        url=url,
        title=title,
        pdf_url=None if pick("pdf_url") is None else str(pick("pdf_url")),
        body=body,
        content_hash=content_hash,
        symbols_json=_json_list_str(pick("symbols_json", "symbols")),
        isins_json=_json_list_str(pick("isins_json", "isins")),
        sectors_json=_json_list_str(pick("sectors_json", "sectors")),
        extra_json=_json_extra_str(pick("extra_json", "extra")),
        run_id=run_id,
        src_doc=src_doc,
        src_row=src_row,
    )


def _prepare_rows(items: Iterable[Any], default_run_id: str = "") -> list[tuple]:
    """Normalise, deduplicate on (source_name, url, content_hash), sort.

    Sort key is ``(published_date, source_name, content_hash)`` per Protocol
    A step 2, so the physical row order matches the pubdate index order.
    The first occurrence wins among exact-key duplicates.
    """
    seen: set[tuple[str, str, str]] = set()
    unique: list[DatedItem] = []
    for raw in items:
        item = _normalize_item(raw, default_run_id=default_run_id)
        key = (item.source_name, item.url, item.content_hash)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    unique.sort(key=lambda d: (d.published_date, d.source_name, d.content_hash))
    return [d.to_row() for d in unique]


# ---------------------------------------------------------------------------
# Deterministic company / ISIN / sector tagger
# ---------------------------------------------------------------------------

#: Uppercase NSE-style ticker token (mirrors news_feed_client.SYMBOL_TOKEN_RE).
SYMBOL_TOKEN_RE = re.compile(r"\b[A-Z][A-Z0-9&-]{2,14}\b")
ISIN_RE = re.compile(r"\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b", re.IGNORECASE)
_BSE_CODE_RE = re.compile(r"(?<![0-9A-Za-z])\d{5,6}(?![0-9A-Za-z])")
_CORP_SUFFIX_RE = re.compile(
    r"\b(?:ltd|limited|pvt|private|inc|corp|corporation|co|company|plc|llp)\b\.?",
    re.IGNORECASE,
)
_WS_RE = re.compile(r"\s+")
_NAME_MIN_LEN = 5
_LABEL_MIN_LEN = 3


@dataclass
class _Company:
    isin: str = ""
    symbols: set[str] = field(default_factory=set)
    bse_codes: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    labels: set[str] = field(default_factory=set)

    @property
    def primary_symbol(self) -> str:
        if self.symbols:
            return sorted(self.symbols)[0]
        if self.bse_codes:
            return sorted(self.bse_codes)[0]
        return ""

    @property
    def key(self) -> str:
        return self.isin or self.primary_symbol or (sorted(self.names)[0] if self.names else "")


def _row_get(row: Any, key: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(key)
    try:
        return row[key]
    except Exception:  # noqa: BLE001 - sqlite3.Row / objects fall through here
        return getattr(row, key, None)


def _clean_name(name: str) -> str:
    """``HDFC Bank Ltd.`` -> ``HDFC Bank`` so prose matches (news_feed_client)."""
    cleaned = _CORP_SUFFIX_RE.sub(" ", str(name or ""))
    cleaned = _WS_RE.sub(" ", cleaned.replace("&", "and")).strip(" .,-")
    return cleaned


def _word_pattern(key: str, flags: int) -> "re.Pattern[str]":
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])", flags)


class CompanySectorTagger:
    """Deterministic ``(symbols, isins, sectors)`` tagger over a company index.

    Matching mirrors ``news_feed_client.tag_symbols``: uppercase ticker
    tokens, ISINs, BSE codes and cleaned company names match on word
    boundaries, and sector/industry labels match case-insensitively (labels
    under 4 characters match case-sensitively only, and labels under 3
    characters never match). A company hit also contributes all its labels.
    Symbols are capped at ``MAX_TAG_SYMBOLS``; every output list is sorted,
    so the same text always yields the same tags. Fail-closed: empty text
    or an empty index yields three empty lists. Nothing is guessed.
    """

    def __init__(self, companies: Iterable[_Company] | None = None) -> None:
        self._companies: list[_Company] = [c for c in (companies or []) if c.key]
        self._by_key: dict[str, _Company] = {}
        self._isin_to_key: dict[str, str] = {}
        self._symbol_to_keys: dict[str, set[str]] = {}
        self._bse_to_keys: dict[str, set[str]] = {}
        self._name_to_keys: dict[str, set[str]] = {}
        self._name_re_cache: dict[str, "re.Pattern[str]"] = {}
        # Anchor-word prefilter: regex (?<![A-Za-z0-9])key(?![A-Za-z0-9]) can only match
        # if the first alphanumeric token of key appears in body's lowercase word set.
        self._name_by_anchor: dict[str, list[tuple[str, "re.Pattern[str]", set[str]]]] = {}
        self._name_unanchored: list[tuple[str, "re.Pattern[str]", set[str]]] = []
        label_variants: dict[str, set[str]] = {}
        for company in self._companies:
            key = company.key
            self._by_key[key] = company
            if company.isin:
                self._isin_to_key[company.isin.upper()] = key
            for symbol in company.symbols:
                self._symbol_to_keys.setdefault(symbol.upper(), set()).add(key)
            for code in company.bse_codes:
                self._bse_to_keys.setdefault(code, set()).add(key)
            for name in company.names:
                cleaned = _clean_name(name)
                if len(cleaned) >= _NAME_MIN_LEN:
                    self._name_to_keys.setdefault(cleaned, set()).add(key)
            for label in company.labels:
                label_variants.setdefault(label, set()).add(label)
                if "&" in label:
                    alias = _WS_RE.sub(" ", label.replace("&", "and")).strip()
                    label_variants.setdefault(label, set()).add(alias)
        for name, name_keys in self._name_to_keys.items():
            pat = _word_pattern(name, re.IGNORECASE)
            self._name_re_cache[name] = pat
            toks = re.findall(r"[a-z0-9]+", name.lower())
            if toks:
                # Pick longest token as rarest anchor for O(1) prefiltering.
                anchor = max(toks, key=len)
                self._name_by_anchor.setdefault(anchor, []).append((name, pat, name_keys))
            else:
                self._name_unanchored.append((name, pat, name_keys))
        self._label_by_anchor: dict[str, list[tuple[str, "re.Pattern[str]"]]] = {}
        self._label_unanchored: list[tuple[str, "re.Pattern[str]"]] = []
        self._label_patterns: list[tuple[str, list["re.Pattern[str]"]]] = []
        for label, variants in sorted(label_variants.items()):
            flags = re.IGNORECASE if len(label) >= 4 else 0
            patterns = [_word_pattern(v, flags) for v in sorted(variants) if len(v) >= _LABEL_MIN_LEN]
            if patterns:
                self._label_patterns.append((label, patterns))
                for v, p in zip((v for v in sorted(variants) if len(v) >= _LABEL_MIN_LEN), patterns):
                    toks = re.findall(r"[a-z0-9]+", v.lower())
                    if toks:
                        self._label_by_anchor.setdefault(max(toks, key=len), []).append((label, p))
                    else:
                        self._label_unanchored.append((label, p))

    def __len__(self) -> int:
        return len(self._companies)

    @classmethod
    def from_rows(cls, rows: Iterable[Any]) -> "CompanySectorTagger":
        """Build from row dicts (zero-DB path for tests and fixtures).

        Each row may carry ``isin``, ``nse_symbol`` (or ``symbol``),
        ``bse_code``, ``company_name``, ``sector``, ``industry`` and
        optionally ``basic_industry``. Rows sharing an ISIN (or, failing
        that, a symbol or name) merge into one company.
        """
        by_key: dict[str, _Company] = {}
        for row in rows or []:
            isin = str(_row_get(row, "isin") or "").strip().upper()
            symbol = str(_row_get(row, "nse_symbol") or _row_get(row, "symbol") or "").strip()
            bse_code = str(_row_get(row, "bse_code") or "").strip()
            name = str(_row_get(row, "company_name") or _row_get(row, "name") or "").strip()
            key = isin or symbol or bse_code or name
            if not key:
                continue
            company = by_key.setdefault(key, _Company(isin=isin))
            if symbol:
                company.symbols.add(symbol)
            if bse_code:
                company.bse_codes.add(bse_code)
            if name:
                company.names.add(name)
            for col in ("sector", "industry", "basic_industry"):
                label = str(_row_get(row, col) or "").strip()
                if label:
                    company.labels.add(label)
        return cls(by_key.values())

    @classmethod
    def from_db(cls, db_path: str | Path | None = None) -> "CompanySectorTagger":
        """Load ``master_companies`` + ``company_industry`` via ``connect_ro``.

        Fail-closed like ``news_feed_client.load_symbol_map``: a missing or
        unreadable DB yields an empty tagger (``tag`` then returns empties),
        never an exception into a fetch path.
        """
        path = Path(db_path) if db_path else DEFAULT_MASTER_DB
        if not path.is_file():
            logger.warning("CompanySectorTagger: master DB not found at %s", path)
            return cls([])
        try:
            con = connect_ro(path)
            try:
                master_cols = ("isin", "nse_symbol", "bse_code", "company_name", "sector", "industry")
                master = [
                    dict(zip(master_cols, r))
                    for r in con.execute(
                        "SELECT isin, nse_symbol, bse_code, company_name, sector, industry "
                        "FROM master_companies WHERE COALESCE(is_active, 1) = 1"
                    ).fetchall()
                ]
                industry_rows: list[dict[str, Any]] = []
                has_ci = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='company_industry'"
                ).fetchone()
                if has_ci:
                    ci_cols = ("isin", "symbol", "sector", "industry", "basic_industry")
                    industry_rows = [
                        dict(zip(ci_cols, r))
                        for r in con.execute(
                            "SELECT isin, symbol, sector, industry, basic_industry FROM company_industry"
                        ).fetchall()
                    ]
            finally:
                con.close()
        except (sqlite3.Error, OSError) as exc:
            logger.warning("CompanySectorTagger.from_db failed for %s: %s", path, exc)
            return cls([])
        return cls.from_rows(master + industry_rows)

    def tag(self, text: Any) -> tuple[list[str], list[str], list[str]]:
        """Return sorted ``(symbols, isins, sectors)`` mentioned in ``text``."""
        if not text or not self._companies:
            return ([], [], [])
        body = text if isinstance(text, str) else str(text)
        if not body or not re.search(r"[A-Za-z0-9]", body):
            return ([], [], [])

        keys: set[str] = set()
        for token in SYMBOL_TOKEN_RE.findall(body):
            keys.update(self._symbol_to_keys.get(token, ()))
        for hit in ISIN_RE.findall(body):
            key = self._isin_to_key.get(hit.upper())
            if key:
                keys.add(key)
        for code in _BSE_CODE_RE.findall(body):
            keys.update(self._bse_to_keys.get(code, ()))
        body_words = set(re.findall(r"[a-z0-9]+", body.lower()))
        for anchor in body_words:
            for _, pattern, name_keys in self._name_by_anchor.get(anchor, ()):
                if pattern.search(body):
                    keys.update(name_keys)
        for _, pattern, name_keys in self._name_unanchored:
            if pattern.search(body):
                keys.update(name_keys)

        sector_hits: set[str] = set()
        for anchor in body_words:
            for label, pattern in self._label_by_anchor.get(anchor, ()):
                if label not in sector_hits and pattern.search(body):
                    sector_hits.add(label)
        for label, pattern in self._label_unanchored:
            if label not in sector_hits and pattern.search(body):
                sector_hits.add(label)

        symbols: set[str] = set()
        isins: set[str] = set()
        for key in keys:
            company = self._by_key[key]
            if company.primary_symbol:
                symbols.add(company.primary_symbol)
            if company.isin:
                isins.add(company.isin)
            sector_hits.update(company.labels)
        return (sorted(symbols)[:MAX_TAG_SYMBOLS], sorted(isins), sorted(sector_hits))

    def __call__(self, text: Any) -> tuple[list[str], list[str], list[str]]:
        return self.tag(text)


# ---------------------------------------------------------------------------
# Protocol-A store builder
# ---------------------------------------------------------------------------

def _prepare_extra_tables(extra_tables: Mapping[str, Any] | None):
    """Validate ``extra_tables`` into (ddl_list, {table: (cols, row_tuples)})."""
    ddl_list: list[str] = []
    prepared: dict[str, tuple[list[str], list[tuple]]] = {}
    for table, spec in (extra_tables or {}).items():
        table = str(table)
        if not _IDENT_RE.fullmatch(table):
            raise ValueError(f"extra table name is not a plain identifier: {table!r}")
        if not isinstance(spec, Mapping) or "ddl" not in spec:
            raise ValueError(
                f"extra_tables[{table!r}] must be {{'ddl': ..., 'rows': [...]}}"
            )
        ddl = str(spec["ddl"])
        if not re.search(r"\bcreate\s+table\b", ddl, re.IGNORECASE):
            raise ValueError(f"extra_tables[{table!r}]['ddl'] must create the table")
        rows = [dict(r) for r in (spec.get("rows") or [])]
        cols = sorted({k for r in rows for k in r}) if rows else []
        for col in cols:
            if not _IDENT_RE.fullmatch(str(col)):
                raise ValueError(f"extra table {table!r} has a non-identifier column: {col!r}")
        tuples = [tuple(r.get(c) for c in cols) for r in rows]
        ddl_list.append(ddl)
        prepared[table] = (cols, tuples)
    return ddl_list, prepared


def _prior_run_row(row: Mapping[str, Any]) -> tuple:
    """One ``build_run`` row tuple (W1 column order) from a prior-run dict."""
    input_files = row.get("input_files")
    if not isinstance(input_files, str):
        input_files = json.dumps(input_files or [])
    return (
        row.get("run_id"), row.get("method"), row.get("script_path"),
        row.get("git_commit"), row.get("git_dirty"), row.get("model"),
        row.get("gateway"), row.get("harness"), row.get("started_at"),
        row.get("finished_at"), row.get("reason"), input_files,
        row.get("bytes_written"), row.get("notes"),
    )


def write_dated_store(
    db_path: Path,
    items: Iterable[Any],
    *,
    run_id: str,
    script_path: str,
    notes: str = "",
    extra_tables: dict | None = None,
    _prior_build_runs: list[dict] | None = None,
) -> Path:
    """Build (or fully rebuild) a dated-source store by SSD Protocol A.

    Writes ``<db_path>.tmp`` with journal/synchronous off, rows sorted by
    ``(published_date, source_name, content_hash)`` and deduplicated on
    ``(source_name, url, content_hash)``, bulk inserts in ``BATCH_SIZE``
    batches, indexes after the load, ``ANALYZE``, ``journal_mode=DELETE``,
    then an atomic rename over ``db_path``. On any failure the temp file is
    deleted and the previous store (if any) is untouched.

    ``items`` are dicts or ``DatedItem`` (see ``_normalize_item``).
    ``extra_tables`` maps a table name to
    ``{"ddl": "CREATE TABLE ...", "rows": [dict, ...]}`` for small
    source-family side tables; their rows load before the indexes too.
    Returns ``db_path``.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = Path(str(db_path) + ".tmp")
    sidecars = [Path(str(tmp_path) + suffix) for suffix in ("", "-journal", "-wal", "-shm")]
    for stale in sidecars:
        stale.unlink(missing_ok=True)

    rows = _prepare_rows(items, default_run_id=run_id)
    extra_ddl, extra_prepared = _prepare_extra_tables(extra_tables)
    current_run = BuildRun.start(
        method="w4_store.write_dated_store", script=script_path,
        reason=notes or "W4 dated_store build", run_id=run_id,
    )

    con = sqlite3.connect(str(tmp_path))
    try:
        con.execute("PRAGMA journal_mode=OFF")
        con.execute("PRAGMA synchronous=OFF")
        con.execute("PRAGMA temp_store=MEMORY")
        con.execute("PRAGMA cache_size=-500000")
        con.execute(CREATE_DATED_ITEMS_SQL)
        con.execute(CREATE_META_SQL)
        current_run.write(con)  # creates W1's build_run table
        prior_rows = [
            _prior_run_row(r) for r in (_prior_build_runs or [])
            if str(r.get("run_id") or "") != run_id
        ]
        for start in range(0, len(prior_rows), BATCH_SIZE):
            con.executemany(
                "INSERT OR REPLACE INTO build_run VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                prior_rows[start:start + BATCH_SIZE],
            )
        for ddl in extra_ddl:
            con.execute(ddl)
        for start in range(0, len(rows), BATCH_SIZE):
            con.executemany(INSERT_DATED_SQL, rows[start:start + BATCH_SIZE])
            con.commit()
        for table, (cols, tuples) in extra_prepared.items():
            if cols and tuples:
                col_sql = ", ".join(cols)
                marks = ", ".join("?" for _ in cols)
                for start in range(0, len(tuples), BATCH_SIZE):
                    con.executemany(
                        f"INSERT INTO {table} ({col_sql}) VALUES ({marks})",
                        tuples[start:start + BATCH_SIZE],
                    )
        con.commit()
        con.executemany(INSERT_META_SQL, [(run_id, script_path, utc_now_iso(), notes, len(rows))])
        con.commit()
        con.execute(
            "CREATE UNIQUE INDEX ux_dated_items_hash_url "
            "ON dated_items (source_name, url, content_hash)"
        )
        con.execute(
            "CREATE INDEX idx_dated_items_pubdate "
            "ON dated_items (published_date, source_name, content_hash)"
        )
        con.execute(
            "CREATE INDEX idx_dated_items_origin "
            "ON dated_items (timestamp_origin, published_at)"
        )
        con.execute("ANALYZE")
        con.commit()
        current_run.finish(
            con, bytes_written=tmp_path.stat().st_size, notes=notes)
        con.commit()
        con.execute("PRAGMA journal_mode=DELETE")
    except Exception:
        con.close()
        for stale in sidecars:
            stale.unlink(missing_ok=True)
        raise
    con.close()
    os.replace(tmp_path, db_path)
    return db_path


def merge_into_store(
    db_path: Path,
    new_items: Iterable[Any],
    *,
    run_id: str,
    script_path: str,
    notes: str = "",
) -> Path:
    """Add items to an existing store by clean Protocol-A rebuild.

    When ``db_path`` does not exist this is exactly ``write_dated_store``.
    Otherwise the existing rows are read through ``connect_ro``, combined
    with ``new_items``, deduplicated, and rebuilt from scratch: scattered
    updates to the live file would cost more writes than the rebuild
    (Protocol A/B boundary in ``docs/SSD_WRITE_PROTOCOL.md``). Returns
    ``db_path``.
    """
    db_path = Path(db_path)
    if not db_path.is_file():
        return write_dated_store(db_path, new_items, run_id=run_id,
                                 script_path=script_path, notes=notes)
    con = connect_ro(db_path)
    try:
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        existing: list[dict[str, Any]] = []
        if "dated_items" in tables:
            cols = [r[1] for r in con.execute("PRAGMA table_info(dated_items)").fetchall()]
            col_sql = ", ".join(f'"{c}"' for c in cols)
            existing = [dict(zip(cols, r))
                        for r in con.execute(f"SELECT {col_sql} FROM dated_items").fetchall()]
        prior_runs: list[dict[str, Any]] = []
        if "build_run" in tables:
            run_cols = [r[1] for r in con.execute("PRAGMA table_info(build_run)").fetchall()]
            run_sql = ", ".join(f'"{c}"' for c in run_cols)
            prior_runs = [dict(zip(run_cols, r))
                          for r in con.execute(f"SELECT {run_sql} FROM build_run").fetchall()]
    finally:
        con.close()
    combined = existing + list(new_items)
    merged_notes = f"{notes} ".strip()
    merged_notes = (
        f"{merged_notes} [merge: {len(existing)} existing row(s) reloaded "
        f"via protocol-A rebuild]".strip()
    )
    return write_dated_store(db_path, combined, run_id=run_id,
                             script_path=script_path, notes=merged_notes,
                             _prior_build_runs=prior_runs)
