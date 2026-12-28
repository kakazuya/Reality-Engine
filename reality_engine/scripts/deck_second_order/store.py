"""Side SQLite store and loader for second-order deck calculations.

Never writes to production stores: the default path is
`D:/RealityEngine/experiments/deck_second_order_20261222/calc_db/second_order.db` and any path inside the repository's
`reality_engine/data/` directory is refused.  Reads of `companies.csv`, the approved measure list and the trial
`ans2.db` are read-only.
"""

from __future__ import annotations

import csv
import itertools
import json
import re
import sqlite3
import zlib
from datetime import date, datetime, timezone
from pathlib import Path

from reality_engine.scripts.deck_reader_check import not_a_fact
from reality_engine.scripts.deck_second_order import exam_eval, measures, units
from reality_engine.scripts.deck_second_order.periods import (
    LABEL_TYPES,
    normalize_period_type,
    parse_iso_date,
    period_label,
)

DEFAULT_DB = Path("D:/RealityEngine/experiments/deck_second_order_20261222/calc_db/second_order.db")
DEFAULT_COMPANIES_CSV = Path("D:/RealityEngine/controller/command/hp_inputs/companies.csv")
DEFAULT_PRODUCTION_DB = Path(__file__).resolve().parents[3] / "reality_engine" / "data" / "equity_intelligence.db"
PRODUCTION_DATA_DIR = Path(__file__).resolve().parents[3] / "reality_engine" / "data"
PRODUCTION_STORE_NAMES = {
    "equity_intelligence.db", "results_xbrl.db", "ar_facts.db", "deck_figures.db",
    "concall_facts.db", "results_notes.db", "bse_announcements.db", "chunks_v2.db",
}
ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")

DECK_COLUMNS = ("sha256", "isin", "company_name", "symbol", "filed_date", "deck_header",
                "default_period", "default_basis", "default_scale", "default_currency", "source_path",
                "replaced_by", "replacement_filed_date")
FACT_COLUMNS = (
    "sha256", "page", "slide_heading", "read_source", "metric_raw", "measure_id", "unit_family",
    "measure_match", "measure_allowed", "measure_note", "measure_source", "sign_sensitive",
    "amount_raw", "amount_dec", "unit_raw", "currency_raw", "period_raw", "period_type",
    "period_start", "period_end", "period_base", "period_source", "basis", "basis_source",
    "scope_kind", "scope_name", "scope_source", "nature", "nature_source", "scale_value",
    "scale_source", "ends_after_filing", "is_not_a_fact", "is_doubtful", "not_a_fact_reason",
    "qualifiers", "figure_kind", "basis_filing_date", "figure_seen",
    "reader_status", "uncertainty",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS deck(
    sha256 TEXT PRIMARY KEY,
    isin TEXT,
    company_name TEXT,
    symbol TEXT,
    filed_date TEXT,
    deck_header TEXT,
    default_period TEXT,
    default_basis TEXT,
    default_scale TEXT,
    default_currency TEXT,
    source_path TEXT,
    replaced_by TEXT,
    replacement_filed_date TEXT
);
CREATE TABLE IF NOT EXISTS labeled_fact(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL,
    page INTEGER,
    slide_heading TEXT,
    read_source TEXT,
    metric_raw TEXT,
    measure_id TEXT,
    unit_family TEXT,
    measure_match TEXT,
    measure_allowed INTEGER DEFAULT 0,
    measure_note TEXT,
    measure_source TEXT,
    sign_sensitive INTEGER DEFAULT 0,
    amount_raw TEXT,
    amount_dec TEXT,
    unit_raw TEXT,
    currency_raw TEXT,
    period_raw TEXT,
    period_type TEXT,
    period_start TEXT,
    period_end TEXT,
    period_base TEXT,
    period_source TEXT,
    basis TEXT,
    basis_source TEXT,
    scope_kind TEXT,
    scope_name TEXT,
    scope_source TEXT,
    nature TEXT,
    nature_source TEXT,
    scale_value TEXT,
    scale_source TEXT,
    ends_after_filing INTEGER DEFAULT 0,
    is_not_a_fact INTEGER DEFAULT 0,
    is_doubtful INTEGER DEFAULT 0,
    not_a_fact_reason TEXT,
    qualifiers TEXT,
    figure_kind TEXT,
    basis_filing_date TEXT,
    figure_seen TEXT,
    reader_status TEXT,
    uncertainty TEXT
);
CREATE INDEX IF NOT EXISTS idx_deck_isin ON deck(isin);
CREATE INDEX IF NOT EXISTS idx_deck_symbol ON deck(symbol);
CREATE INDEX IF NOT EXISTS idx_fact_sha_page ON labeled_fact(sha256, page);
CREATE INDEX IF NOT EXISTS idx_fact_measure ON labeled_fact(measure_id);
CREATE INDEX IF NOT EXISTS idx_fact_period ON labeled_fact(period_end);
CREATE TABLE IF NOT EXISTS page_text(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL,
    page INTEGER NOT NULL,
    slide_heading TEXT,
    read_source TEXT,
    text TEXT,
    UNIQUE(sha256, page)
);
CREATE VIRTUAL TABLE IF NOT EXISTS page_text_fts USING fts5(body, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS approved_measure(
    printed_key TEXT PRIMARY KEY,
    printed_name TEXT,
    measure_id TEXT,
    unit_family TEXT,
    how TEXT,
    match TEXT,
    note TEXT,
    source TEXT
);
"""

STOP_WORDS = set("""what was were is are the a an of in on for to by from did does do how much many which when with as
at and or its it company there their has have had been be than that this into per each s""".split())


def guard_side_path(path: Path | str) -> Path:
    resolved = Path(path).expanduser().resolve()
    parts = [part.lower() for part in resolved.parts]
    for i in range(len(parts) - 1):
        if parts[i] == "reality_engine" and parts[i + 1] == "data":
            raise ValueError(f"refusing to write or open side store inside production data dir: {resolved}")
    if resolved.name.lower() in PRODUCTION_STORE_NAMES:
        raise ValueError(f"refusing to write or open side store using a production store name: {resolved}")
    prod = PRODUCTION_DATA_DIR.resolve()
    try:
        inside = resolved == prod or prod in resolved.parents
    except ValueError:
        inside = False
    if inside:
        raise ValueError(f"refusing to write or open side store inside production data dir: {resolved}")
    return resolved


def open_store(path: Path | str | None = None, *, readonly: bool = False, create: bool = True) -> sqlite3.Connection:
    target = guard_side_path(path or DEFAULT_DB)
    if readonly:
        con = sqlite3.connect(f"file:{target.as_posix()}?mode=ro", uri=True, timeout=10.0)
    else:
        if create:
            target.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(target, timeout=10.0)
    con.row_factory = sqlite3.Row
    if not readonly:
        con.execute("PRAGMA busy_timeout=5000")
        ensure_schema(con)
    return con


def connect_store(path: Path | str | None = None) -> sqlite3.Connection:
    return open_store(path)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate_columns(conn)
    conn.commit()


def _migrate_columns(conn: sqlite3.Connection) -> None:
    """Add columns introduced after a side store was first created."""
    for table, columns in (
        ("deck", ("replaced_by", "replacement_filed_date")),
        ("labeled_fact", ("figure_kind", "basis_filing_date", "figure_seen", "reader_status", "uncertainty")),
    ):
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col in columns:
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")


def query(conn: sqlite3.Connection, sql: str, params=()) -> list[dict]:
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    cur.execute(sql, params)
    return [dict(r) for r in cur.fetchall()]


_SCHEMA_COLUMNS_CACHE: dict[tuple, dict[str, set[str]]] = {}


def _schema_cache_key(conn: sqlite3.Connection) -> tuple:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        path = str(rows[0][2]) if rows and len(rows[0]) > 2 else ""
        ver = conn.execute("PRAGMA schema_version").fetchone()[0]
        return (id(conn), path, int(ver))
    except Exception:
        return (id(conn), "", -1)


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Existing columns of a side-store table, cached per connection/schema (readonly-safe)."""
    key = _schema_cache_key(conn)
    entry = _SCHEMA_COLUMNS_CACHE.get(key)
    if entry is None:
        entry = {}
        for name in ("deck", "labeled_fact", "page_text", "page_text_fts", "approved_measure"):
            try:
                entry[name] = {r[1] for r in conn.execute(f"PRAGMA table_info({name})").fetchall()}
            except sqlite3.OperationalError:
                entry[name] = set()
        if len(_SCHEMA_COLUMNS_CACHE) > 64:
            _SCHEMA_COLUMNS_CACHE.clear()
        _SCHEMA_COLUMNS_CACHE[key] = entry
    return entry.get(table, set())


def deck_select_sql(conn: sqlite3.Connection) -> str:
    cols = table_columns(conn, "deck")
    if not cols:
        return ", ".join(DECK_COLUMNS)
    return ", ".join(c if c in cols else f"NULL AS {c}" for c in DECK_COLUMNS)


def _unique_by_first(values: list[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


def normalize_filed_date(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    d = parse_iso_date(s)
    return d.isoformat() if d else None


def normalize_timestamp(value) -> str | None:
    """Preserve a time component and explicit offset: canonical ISO timestamp (or date-only)."""
    return exam_eval.normalize_timestamp_value(value)


def parse_pit_timestamp(value) -> datetime | None:
    """Legacy basis helper: date-only values count as end of day (23:59:59)."""
    canon = normalize_timestamp(value)
    if canon is None:
        return None
    if "T" in canon:
        dt = datetime.fromisoformat(canon)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    d = date.fromisoformat(canon)
    return datetime(d.year, d.month, d.day, 23, 59, 59)


def deck_known_by(filed_date, as_of) -> bool:
    """Exact PIT comparison for deck filing/replacement dates, matching exam_eval.parse_pit_timestamp."""
    if not filed_date or not as_of:
        return False
    filed_dt = exam_eval.parse_pit_timestamp(filed_date, role="filed_date")
    as_of_dt = exam_eval.parse_pit_timestamp(as_of, role="as_of")
    if filed_dt is None or as_of_dt is None:
        return False
    return filed_dt <= as_of_dt


def deck_timestamp_sort_key(value) -> tuple:
    """Deterministic chronological key for date-only or full ISO timestamps (invalid sorts last)."""
    dt = exam_eval.parse_pit_timestamp(value, role="filed_date") if value not in (None, "") else None
    if dt is None:
        return (1, str(value or ""))
    return (0, dt.isoformat())


def basis_known_by(basis_filing_date, as_of) -> bool:
    """True only when the XBRL filing timestamp <= as_of (date-only as_of means end of that day)."""
    if not basis_filing_date or not as_of:
        return False
    bdt = parse_pit_timestamp(basis_filing_date)
    adt = parse_pit_timestamp(as_of)
    if bdt is None or adt is None:
        return False
    return bdt <= adt


def norm_label(value) -> str:
    """Normalise a scope name / printed measure phrase for exact matching."""
    return " ".join(re.findall(r"[a-z0-9&]+", str(value or "").lower()))


def normalize_scope_kind(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip().lower()
    if not s:
        return None
    return {"geo": "geography", "geographies": "geography", "business_segment": "segment"}.get(s, s)


class ISINResolver:
    """Resolve symbols/company aliases to permanent ISIN from the read-only controller CSV or production DB."""

    def __init__(self, csv_path: Path | str | None = None, production_db: Path | str | None = None):
        self.csv_path = Path(csv_path) if csv_path else DEFAULT_COMPANIES_CSV
        self.production_db = Path(production_db) if production_db else DEFAULT_PRODUCTION_DB
        self._loaded = False
        self._symbol: dict[str, set[str]] = {}
        self._bse: dict[str, set[str]] = {}
        self._name: dict[str, set[str]] = {}
        self._db_checked = False

    @staticmethod
    def _name_keys(name: str) -> set[str]:
        base = norm_label(name)
        keys = {base} if base else set()
        stripped = re.sub(r"\b(?:limited|ltd|private|pvt|llp|inc|incorporated)\b", "", base)
        stripped = " ".join(stripped.split())
        if stripped:
            keys.add(stripped)
        return keys

    def _load_csv(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.csv_path.exists():
            return
        with self.csv_path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                isin = (row.get("isin") or "").strip().upper()
                if not ISIN_RE.fullmatch(isin):
                    continue
                symbol = (row.get("nse_symbol") or row.get("symbol") or "").strip().upper()
                if symbol:
                    self._symbol.setdefault(symbol, set()).add(isin)
                bse = (row.get("bse_code") or "").strip()
                if bse:
                    self._bse.setdefault(bse, set()).add(isin)
                for key in self._name_keys(row.get("company_name") or ""):
                    self._name.setdefault(key, set()).add(isin)

    def _from_production_db(self, symbol: str | None, company: str | None) -> str | None:
        if self._db_checked or not self.production_db.exists():
            return None
        self._db_checked = True
        try:
            from reality_engine.db.readonly import connect_ro
            con = connect_ro(self.production_db, timeout_s=5)
        except Exception:
            return None
        try:
            queries = []
            if symbol:
                queries += [("SELECT isin FROM master_companies WHERE UPPER(nse_symbol)=? LIMIT 2", (symbol.upper(),)),
                            ("SELECT isin FROM symbol_isin_history WHERE UPPER(symbol)=? AND isin IS NOT NULL ORDER BY rowid DESC LIMIT 2", (symbol.upper(),))]
            if company:
                queries += [("SELECT isin FROM master_companies WHERE UPPER(company_name)=? LIMIT 2", (company.upper(),))]
            for sql, params in queries:
                try:
                    got = {r[0] for r in con.execute(sql, params).fetchall() if r[0]}
                    if len(got) == 1:
                        return next(iter(got))
                except Exception:
                    continue
            return None
        finally:
            con.close()

    def resolve(self, isin=None, symbol=None, company=None) -> str | None:
        if isin:
            text = str(isin).strip().upper()
            if ISIN_RE.fullmatch(text):
                return text
        self._load_csv()
        if symbol:
            hits = self._symbol.get(str(symbol).strip().upper(), set())
            if len(hits) == 1:
                return next(iter(hits))
        if company:
            for key in self._name_keys(company):
                hits = self._name.get(key, set())
                if len(hits) == 1:
                    return next(iter(hits))
        return self._from_production_db(str(symbol).strip() if symbol else None,
                                         str(company).strip() if company else None)


_DEFAULT_RESOLVER = ISINResolver()


def default_resolver() -> ISINResolver:
    return _DEFAULT_RESOLVER


def resolve_isin_argument(conn: sqlite3.Connection | None, value, resolver: ISINResolver | None = None) -> str:
    """Resolve an operation argument to a permanent ISIN (direct ISIN, deck symbol, companies.csv)."""
    text = str(value or "").strip()
    if ISIN_RE.fullmatch(text.upper()):
        return text.upper()
    if conn is not None and text:
        rows = query(conn, "SELECT DISTINCT isin FROM deck WHERE UPPER(symbol)=? AND isin IS NOT NULL AND isin<>''",
                     (text.upper(),))
        if len(rows) == 1 and rows[0]["isin"]:
            return rows[0]["isin"]
    res = (resolver or _DEFAULT_RESOLVER).resolve(symbol=text, company=text)
    return res or text.upper()


def _pick(row: dict, *names, default=""):
    for name in names:
        if name in row and row[name] is not None:
            return row[name]
    return default


def _normalize_deck_meta(decks) -> dict[str, dict]:
    if not decks:
        return {}
    out: dict[str, dict] = {}
    if isinstance(decks, dict):
        items = decks.items()
        for sha, meta in items:
            key = str((meta or {}).get("sha256") or sha or "").strip().lower()
            if key:
                out[key] = dict(meta or {})
        return out
    for meta in decks:
        key = str(meta.get("sha256") or meta.get("sha") or "").strip().lower()
        if key:
            out[key] = dict(meta)
    return out


def _infer_deck_currency(rows: list[dict]) -> str | None:
    found: set[str] = set()
    for row in rows:
        raw = _pick(row, "currency", "currency_raw")
        cur = units.normalize_currency(raw) if raw else None
        if not cur:
            for key in ("unit", "unit_raw"):
                text = row.get(key)
                if text:
                    for tok in re.findall(r"inr|usd|eur|gbp|₹|`|\$", str(text).lower()):
                        cur = units.normalize_currency(tok)
                        if cur:
                            break
                if cur:
                    break
        if cur:
            found.add(cur)
    return next(iter(found)) if len(found) == 1 else None


def _default_from_context(meta: dict, context: dict, rows: list[dict]) -> dict:
    default_period = meta.get("default_period")
    reporting = context.get("reporting_period") if isinstance(context, dict) else None
    if not default_period and isinstance(reporting, dict) and reporting.get("type") and reporting.get("end"):
        ptype = normalize_period_type(reporting.get("type"))
        if ptype in LABEL_TYPES:
            default_period = period_label(ptype, reporting.get("start"), reporting.get("end"))
    if default_period and isinstance(default_period, dict):
        default_period = period_label(default_period.get("type"), default_period.get("start"), default_period.get("end"))
    default_basis = meta.get("default_basis")
    if not default_basis:
        db = context.get("default_basis") if isinstance(context, dict) else None
        default_basis = db.get("value") if isinstance(db, dict) else db
    if default_basis:
        default_basis = str(default_basis).strip().lower()
        if default_basis not in ("consolidated", "standalone"):
            default_basis = None
    default_scale = meta.get("default_scale")
    if not default_scale:
        ds = context.get("default_scale") if isinstance(context, dict) else None
        default_scale = ds.get("value") if isinstance(ds, dict) else ds
    if default_scale is not None:
        default_scale = str(default_scale).strip() or None
    currency = meta.get("default_currency")
    if currency:
        currency = units.normalize_currency(currency)
    else:
        currency = _infer_deck_currency(rows)
    return {"default_period": default_period, "default_basis": default_basis,
            "default_scale": default_scale, "default_currency": currency}


def _build_deck_record(sha: str, rows: list[dict], meta: dict, resolver: ISINResolver,
                       source_path: str = "") -> dict:
    meta = meta or {}
    row0 = rows[0] if rows else {}
    context = meta.get("context") or row0.get("context") or {}
    company = meta.get("company_name") or meta.get("company") or row0.get("company_name") or row0.get("company") or ""
    symbol = meta.get("symbol") or meta.get("nse_symbol") or row0.get("symbol") or row0.get("nse_symbol") or ""
    symbol = str(symbol).strip().upper() if symbol else None
    filed_raw = meta.get("filed_date") or meta.get("filed") or row0.get("filed_date") or row0.get("filed") or ""
    filed = normalize_timestamp(filed_raw)
    isin = meta.get("isin") or row0.get("isin")
    if isin:
        isin = str(isin).strip().upper()
        if not ISIN_RE.fullmatch(isin):
            isin = resolver.resolve(isin=isin, symbol=symbol, company=company)
    else:
        isin = resolver.resolve(symbol=symbol, company=company) if (symbol or company) else None
    header = meta.get("deck_header") or meta.get("title") or row0.get("deck_header") or row0.get("title") or company or ""
    defaults = _default_from_context(meta, context if isinstance(context, dict) else {}, rows)
    replaced_by = str(meta.get("replaced_by") or "").strip().lower() or None
    return {
        "sha256": sha, "isin": isin, "company_name": str(company), "symbol": symbol,
        "filed_date": filed, "deck_header": str(header),
        "default_period": defaults["default_period"], "default_basis": defaults["default_basis"],
        "default_scale": defaults["default_scale"], "default_currency": defaults["default_currency"],
        "source_path": str(meta.get("source_path") or source_path or ""),
        "replaced_by": replaced_by,
        "replacement_filed_date": normalize_timestamp(meta.get("replacement_filed_date")),
    }


_VISUAL_ESTIMATE_RE = re.compile(
    r"(?i)(?:bar\s+height|no\s+printed\s+value|visual\s+comparison|"
    r"read\s+(?:off|from)\s+(?:the\s+)?(?:chart|bar|axis|graph)|by\s+eye|"
    r"not\s+printed|unprinted|estimated\s+from\s+(?:chart|bar|graph)|y-?axis\s+scale)"
)


def _amount_printed_in_text(amount_raw: str | None, slide_text: str | None) -> bool:
    """True when the numeric digits of amount_raw appear verbatim in slide_text."""
    if not amount_raw or not slide_text:
        return False
    raw = str(amount_raw).strip()
    if raw.startswith("~"):
        return False
    m = re.search(r"\d[\d,]*(?:\.\d+)?", raw)
    if not m:
        return False
    tok = m.group(0)
    plain = tok.replace(",", "")
    hay = str(slide_text)
    if re.search(rf"(?<!\d){re.escape(tok)}(?!\d)", hay):
        return True
    if plain != tok and re.search(rf"(?<!\d){re.escape(plain)}(?!\d)", hay):
        return True
    return False


def classify_reader_status(reader_status: str | None, uncertainty: str | None,
                           amount_raw: str | None = None, *,
                           figure_seen: str | None = None,
                           slide_text: str | None = None) -> dict:
    """Canonical trust classification delegated directly to main's `deck_answer_store.mark_figure`.

    Rules (DECK_STORE.md / War Room 23 Dec):
    - Never invent a separate digit-matching rule that rehabilitates estimates.
    - Exclude EVERY `estimate` / `unreadable` / `none` reading from calculations (`blocks_calc=True`).
    - Any `figure_seen == 'picture'` or `mark_figure()['sure'] is False` blocks `sure` (`blocks_sure=True`).
    - Always preserve `uncertainty` (even on `printed` rows) and canonical `figure_note` (incl. `no_text`).
    """
    from reality_engine.scripts import deck_answer_store as _answers

    st = str(reader_status or "").strip().lower()
    unc = str(uncertainty or "").strip()
    if unc == "None":
        unc = ""
    fseen = str(figure_seen or "").strip().lower() or None
    marked = _answers.mark_figure({
        "figure_seen": fseen,
        "reader_status": st or None,
        "uncertainty": unc or None,
    })
    figure_note = marked.get("figure_note")
    is_estimate_or_bad = st in ("estimate", "estimated", "unreadable", "none") or bool(_VISUAL_ESTIMATE_RE.search(unc))
    is_non_printed = bool(st and st not in ("printed", "exact", "stated")) or bool(_VISUAL_ESTIMATE_RE.search(unc))
    is_chart_estimate = bool(
        is_estimate_or_bad and (
            st in ("unreadable", "none")
            or marked.get("sure") is False
            or bool(_VISUAL_ESTIMATE_RE.search(unc))
            or fseen != "text"
        )
    )
    # DECK_STORE.md:58-59: a calculation leaves out EVERY row whose reader_status is estimate (or unreadable/none).
    blocks_calc = is_estimate_or_bad
    blocks_sure = bool(blocks_calc or marked.get("sure") is False or fseen == "picture")
    return {
        "status": st or None,
        "uncertainty": unc or None,
        "figure_seen": fseen,
        "figure_note": figure_note,
        "is_non_printed": is_non_printed,
        "is_chart_estimate": is_chart_estimate,
        "blocks_calc": blocks_calc,
        "blocks_sure": blocks_sure,
        "note": figure_note or (f"marked as {st} by the reader" if is_non_printed else None),
    }


def adapt_row(row: dict, deck_record: dict, approved_path: Path | str | None = None) -> dict:
    """Adapt a `deck-labels` JSONL row (nested `labels`) or a structured flat dict to the side-DB fact row.

    Hard rule: any label whose source is `deck_default` is ignored (stored as unresolved with its source kept, so
    diagnostics can report `deck_default_ignored`).  It is never used in alignment or arithmetic.
    """
    labels = row.get("labels") if isinstance(row.get("labels"), dict) else {}
    metric_raw = str(_pick(row, "metric_raw", "metric") or "")
    amount_raw = _pick(row, "amount_raw", "amount")
    amount_raw = "" if amount_raw is None else str(amount_raw)
    amount_dec = units.parse_decimal(amount_raw)
    unit_raw = str(_pick(row, "unit_raw", "unit") or "")
    currency_raw = str(_pick(row, "currency_raw", "currency") or "")
    period_raw = str(_pick(row, "period_raw", "period") or "")
    qualifiers = _pick(row, "qualifiers")
    if isinstance(qualifiers, (list, dict)):
        qualifiers = json.dumps(qualifiers, ensure_ascii=False, sort_keys=True)
    qualifiers = "" if qualifiers is None else str(qualifiers)

    # ---- period (explicit labels only; deck_default ignored)
    lp = labels.get("period") if isinstance(labels.get("period"), dict) else None
    period_source = None
    ptype = start = end = base_json = None
    ends_after = None
    if lp is not None:
        period_source = str(lp.get("source") or "").strip().lower() or None
        if period_source == "deck_default":
            ptype = start = end = base_json = None
        else:
            ptype = normalize_period_type(lp.get("type"))
            if ptype not in LABEL_TYPES:
                ptype = None
            start_d = parse_iso_date(lp.get("start"))
            end_d = parse_iso_date(lp.get("end"))
            start = start_d.isoformat() if start_d else None
            end = end_d.isoformat() if end_d else None
            base = lp.get("base")
            base_json = json.dumps(base, ensure_ascii=False, sort_keys=True, separators=(",", ":")) if isinstance(base, dict) else (str(base) if base else None)
            if "ends_after_filing" in lp and lp.get("ends_after_filing") is not None:
                ends_after = 1 if lp.get("ends_after_filing") else 0
    else:
        period_source = str(_pick(row, "period_source", default="") or "").strip().lower() or None
        if period_source == "deck_default":
            ptype = start = end = base_json = None
        else:
            ptype = normalize_period_type(_pick(row, "period_type", default=None))
            if ptype not in LABEL_TYPES:
                ptype = None
            start_d = parse_iso_date(_pick(row, "period_start", default=None))
            end_d = parse_iso_date(_pick(row, "period_end", default=None))
            start = start_d.isoformat() if start_d else None
            end = end_d.isoformat() if end_d else None
            base_val = _pick(row, "period_base", default=None)
            if isinstance(base_val, dict):
                base_json = json.dumps(base_val, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            elif base_val:
                base_json = str(base_val)
            if "ends_after_filing" in row and row.get("ends_after_filing") is not None:
                ends_after = 1 if row.get("ends_after_filing") else 0

    # ---- basis (explicit only; deck_default ignored)
    lb = labels.get("basis") if isinstance(labels.get("basis"), dict) else None
    if lb is not None:
        basis_raw = lb.get("value")
        basis_source = str(lb.get("source") or "").strip().lower() or None
    else:
        basis_raw = _pick(row, "basis", default=None)
        basis_source = str(_pick(row, "basis_source", default="") or "").strip().lower() or None
    basis = str(basis_raw).strip().lower() if basis_raw else None
    if basis not in ("consolidated", "standalone"):
        basis = None
    if basis_source == "deck_default":
        basis = None
    elif basis and not basis_source:
        basis_source = "row"

    # ---- scope
    ls = labels.get("scope") if isinstance(labels.get("scope"), dict) else None
    if ls is not None:
        scope_val, scope_nm, scope_src = ls.get("value"), ls.get("name"), ls.get("source")
    else:
        scope_val = _pick(row, "scope_kind", "scope", default=None)
        scope_nm = _pick(row, "scope_name", default="")
        scope_src = _pick(row, "scope_source", default=None)
    scope_kind = normalize_scope_kind(scope_val) if scope_val else None
    if scope_kind in ("none", "null"):
        scope_kind = None
    scope_name = norm_label(scope_nm)
    if scope_kind is None:
        scope_name = scope_name or ""
    scope_source = str(scope_src).strip().lower() if scope_src else None

    # ---- nature
    ln = labels.get("nature") if isinstance(labels.get("nature"), dict) else None
    if ln is not None:
        nature_val, nature_src = ln.get("value"), ln.get("source")
    else:
        nature_val = _pick(row, "nature", default=None)
        nature_src = _pick(row, "nature_source", default=None)
    nature = str(nature_val).strip().lower() if nature_val else None
    if nature not in ("actual", "guidance", "projection", "adjusted"):
        nature = None
    nature_source = str(nature_src).strip().lower() if nature_src else None

    # ---- scale (deck_default ignored)
    lsc = labels.get("scale") if isinstance(labels.get("scale"), dict) else None
    if lsc is not None:
        scale_source = str(lsc.get("source") or "").strip().lower() or None
        scale_value = lsc.get("value") if scale_source != "deck_default" else None
    else:
        scale_source = str(_pick(row, "scale_source", default="") or "").strip().lower() or None
        scale_value = _pick(row, "scale_value", default=None)
        if scale_source == "deck_default":
            scale_value = None
        elif scale_value is None and unit_raw:
            scale_value = unit_raw
            scale_source = scale_source or "row"
    scale_value = str(scale_value).strip() if scale_value not in (None, "") else None

    # ---- figure kind: growth never enters a level; percent is allowed only for approved percent measures
    figure_kind_raw = _pick(row, "figure_kind", default=None)
    figure_kind = str(figure_kind_raw).strip().lower() if figure_kind_raw not in (None, "") else None
    if figure_kind == "":
        figure_kind = None
    basis_filing_date = normalize_timestamp(_pick(row, "basis_filing_date", default=None))

    # ---- measure (approved list: only `same` may enter calculations)
    mapped = measures.map_measure(metric_raw, approved_path)
    measure_match = mapped.get("match") or "unapproved"
    mapped_family = str(mapped.get("unit_family") or "").strip().lower() or None
    view_family = str(_pick(row, "unit_family", default="") or "").strip().lower() or None
    view_mid_raw = _pick(row, "view_measure_id", default=None)
    view_mid = str(view_mid_raw).strip() if view_mid_raw not in (None, "") else None
    if figure_kind == "growth":
        # A growth figure is never a level, whatever the printed metric.
        measure_id = None
        unit_family = "percent"
        measure_allowed = 0
    elif figure_kind == "percent":
        if (measure_match == "same" and mapped.get("measure_id")
                and mapped_family in ("percent", "ratio", "bps")):
            # Approved margin/ratio measures (EBITDA Margin, PAT Margin, ROE, ROCE, NIM) stay usable.
            measure_id = view_mid or mapped.get("measure_id")
            unit_family = mapped_family
            measure_allowed = 1
        else:
            # A percentage printed on a money measure (Revenue/PAT/Finance cost) is never a level.
            measure_id = view_mid if mapped_family in ("percent", "ratio", "bps") else None
            unit_family = "percent"
            measure_allowed = 0
    else:
        measure_id = mapped.get("measure_id") or None
        unit_family = mapped_family or view_family or None
        measure_allowed = 1 if (measure_match == "same" and measure_id) else 0
    effective_unit = unit_raw or scale_value or ""
    currency_for_family = currency_raw or deck_record.get("default_currency")
    if not unit_family and effective_unit:
        unit_family = units.infer_family(effective_unit, currency_for_family)
    if measure_match == "same" and measure_id and not unit_family and effective_unit:
        unit_family = units.infer_family(effective_unit, currency_for_family)

    # ---- quality gates
    if "not_a_fact" in row:
        nf = row.get("not_a_fact")
        if isinstance(nf, str):
            nf_reason = nf.strip()
            is_nf = 1 if nf_reason else 0
        else:
            is_nf = 1 if nf else 0
            nf_reason = str(row.get("not_a_fact_reason") or ("not_a_fact" if is_nf else ""))
    elif "is_not_a_fact" in row:
        is_nf = 1 if row.get("is_not_a_fact") else 0
        nf_reason = str(row.get("not_a_fact_reason") or ("not_a_fact" if is_nf else ""))
    else:
        nf_reason = not_a_fact(metric_raw, amount_raw)
        is_nf = 1 if nf_reason else 0
    doubtful_val = _pick(row, "is_doubtful", "doubtful", default=0)
    if isinstance(doubtful_val, str):
        is_doubtful = 1 if doubtful_val.strip().lower() in ("1", "true", "yes", "doubtful") else 0
    else:
        is_doubtful = 1 if doubtful_val else 0

    if ends_after is None and ptype and end and deck_record.get("filed_date"):
        try:
            filed_day = normalize_filed_date(deck_record.get("filed_date"))
            ends_after = 1 if filed_day and date.fromisoformat(end) > date.fromisoformat(filed_day) else 0
        except ValueError:
            ends_after = 0
    ends_after = int(ends_after or 0)

    return {
        "sha256": deck_record["sha256"],
        "page": int(_pick(row, "page", default=0) or 0),
        "slide_heading": str(_pick(row, "slide_heading", "heading", default="") or ""),
        "read_source": str(_pick(row, "read_source", "source", "src", default="") or ""),
        "metric_raw": metric_raw,
        "measure_id": measure_id or "",
        "unit_family": unit_family or "",
        "measure_match": measure_match,
        "measure_allowed": measure_allowed,
        "measure_note": mapped.get("note") or "",
        "measure_source": mapped.get("source") or "",
        "sign_sensitive": 1 if measures.is_sign_sensitive(metric_raw) else 0,
        "amount_raw": amount_raw,
        "amount_dec": str(amount_dec) if amount_dec is not None else None,
        "unit_raw": unit_raw,
        "currency_raw": currency_raw,
        "period_raw": period_raw,
        "period_type": ptype,
        "period_start": start,
        "period_end": end,
        "period_base": base_json,
        "period_source": period_source,
        "basis": basis,
        "basis_source": basis_source,
        "basis_filing_date": basis_filing_date,
        "scope_kind": scope_kind,
        "scope_name": scope_name,
        "scope_source": scope_source,
        "nature": nature,
        "nature_source": nature_source,
        "scale_value": scale_value,
        "scale_source": scale_source,
        "ends_after_filing": ends_after,
        "is_not_a_fact": is_nf,
        "is_doubtful": is_doubtful,
        "not_a_fact_reason": nf_reason,
        "qualifiers": qualifiers,
        "figure_kind": figure_kind,
        "figure_seen": str(_pick(row, "figure_seen", default="") or "").strip().lower() or None,
        "reader_status": str(_pick(row, "reader_status", default="") or "").strip() or None,
        "uncertainty": str(_pick(row, "uncertainty", default="") or "").strip() or None,
    }


def _upsert_deck(conn: sqlite3.Connection, deck: dict) -> None:
    cols = ", ".join(DECK_COLUMNS)
    placeholders = ", ".join("?" * len(DECK_COLUMNS))
    updates = ", ".join(f"{c}=excluded.{c}" for c in DECK_COLUMNS if c != "sha256")
    conn.execute(f"INSERT INTO deck({cols}) VALUES({placeholders}) ON CONFLICT(sha256) DO UPDATE SET {updates}",
                 [deck.get(c) for c in DECK_COLUMNS])


def _insert_facts(conn: sqlite3.Connection, facts: list[dict]) -> None:
    cols = ", ".join(FACT_COLUMNS)
    placeholders = ", ".join("?" * len(FACT_COLUMNS))
    conn.executemany(f"INSERT INTO labeled_fact({cols}) VALUES({placeholders})",
                     [[f.get(c) for c in FACT_COLUMNS] for f in facts])


def ingest_pages(conn: sqlite3.Connection, pages: list[dict], *, replace: bool = True) -> dict:
    """Insert/upsert page_text rows and keep page_text_fts in step. Groups by sha256."""
    grouped: dict[str, list[dict]] = {}
    for row in pages:
        sha = str(_pick(row, "sha256", "sha", default="")).strip().lower()
        if not sha:
            continue
        grouped.setdefault(sha, []).append(row)
    counts = {"pages": 0, "decks": 0}
    for sha, rows in grouped.items():
        if replace:
            conn.execute("DELETE FROM page_text_fts WHERE rowid IN (SELECT id FROM page_text WHERE sha256=?)", (sha,))
            conn.execute("DELETE FROM page_text WHERE sha256=?", (sha,))
        for row in sorted(rows, key=lambda r: int(_pick(r, "page", default=0) or 0)):
            page_no = int(_pick(row, "page", default=0) or 0)
            heading = str(_pick(row, "slide_heading", "heading", default="") or "")
            source = str(_pick(row, "read_source", "source", "src", default="") or "")
            text = str(_pick(row, "text", default="") or "")
            cur = conn.execute(
                "INSERT INTO page_text(sha256, page, slide_heading, read_source, text) VALUES(?,?,?,?,?) "
                "ON CONFLICT(sha256, page) DO UPDATE SET slide_heading=excluded.slide_heading, "
                "read_source=excluded.read_source, text=excluded.text",
                (sha, page_no, heading, source, text))
            rowid = cur.lastrowid
            if rowid is None:
                got = conn.execute("SELECT id FROM page_text WHERE sha256=? AND page=?", (sha, page_no)).fetchone()
                rowid = got[0]
                conn.execute("DELETE FROM page_text_fts WHERE rowid=?", (rowid,))
            conn.execute("INSERT INTO page_text_fts(rowid, body) VALUES(?, ?)", (rowid, f"{heading}\n{text}"))
            counts["pages"] += 1
        counts["decks"] += 1
    return counts


def _populate_approved(conn: sqlite3.Connection, approved_path=None) -> None:
    registry = measures.approved_registry(approved_path)
    if registry is None:
        return
    from reality_engine.scripts.deck_measure_map import clean
    existing = conn.execute("SELECT COUNT(*) FROM approved_measure").fetchone()[0]
    if existing:
        return
    conn.executemany(
        "INSERT OR REPLACE INTO approved_measure(printed_key, printed_name, measure_id, unit_family, how, match, note, source) "
        "VALUES(?,?,?,?,?,?,?,?)",
        [(key, e.get("printed_name"), e.get("measure_id"), e.get("unit_family"), e.get("how"),
          e.get("match"), e.get("note"), e.get("source")) for key, e in registry.items()])


def ingest_rows(conn: sqlite3.Connection, rows: list[dict], *, decks=None, pages: list[dict] | None = None,
                source_path: str = "", resolver: ISINResolver | None = None, replace: bool = True,
                approved_path: Path | str | None = None) -> dict:
    """Ingest labeled rows (deck-labels JSONL or flat structured dicts), deduplicated by deck sha256."""
    resolver = resolver or _DEFAULT_RESOLVER
    _populate_approved(conn, approved_path)
    rows = list(rows)
    meta_map = _normalize_deck_meta(decks)
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        sha = str(_pick(row, "sha256", "sha", default="")).strip().lower()
        if not sha:
            continue
        grouped.setdefault(sha, []).append(row)
    # Deck metadata passed without rows still creates decks (e.g. text-only deck comparisons).
    for sha, meta in meta_map.items():
        if sha not in grouped:
            grouped[sha] = []
    counts = {"decks": 0, "facts": 0, "not_a_fact": 0, "doubtful": 0, "pages": 0}
    deck_records: dict[str, dict] = {}
    for sha, group in grouped.items():
        meta = meta_map.get(sha, {})
        deck = _build_deck_record(sha, group, meta, resolver, source_path)
        deck_records[sha] = deck
        _upsert_deck(conn, deck)
        counts["decks"] += 1
        if replace and group:
            conn.execute("DELETE FROM labeled_fact WHERE sha256=?", (sha,))
        if group:
            facts = [adapt_row(row, deck, approved_path) for row in group]
            _insert_facts(conn, facts)
            counts["facts"] += len(facts)
            counts["not_a_fact"] += sum(1 for f in facts if f["is_not_a_fact"])
            counts["doubtful"] += sum(1 for f in facts if f["is_doubtful"])
    if pages:
        pcounts = ingest_pages(conn, pages, replace=replace)
        counts["pages"] += pcounts["pages"]
    conn.commit()
    return counts


def ingest_labeled_jsonl(conn: sqlite3.Connection, jsonl_path: Path | str, *, decks_path: Path | str | None = None,
                         pages_jsonl: Path | str | None = None, source_path: str = "",
                         resolver: ISINResolver | None = None, max_rows: int | None = None,
                         replace: bool = True, approved_path: Path | str | None = None) -> dict:
    """Read labelled JSONL rows from disk (read-only) and ingest a side-DB copy."""
    rows = []
    with Path(jsonl_path).open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
            if max_rows is not None and len(rows) >= max_rows:
                break
    decks = None
    if decks_path:
        decks = json.loads(Path(decks_path).read_text(encoding="utf-8"))
    pages = None
    if pages_jsonl and Path(pages_jsonl).exists():
        pages = []
        with Path(pages_jsonl).open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    try:
                        pages.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    return ingest_rows(conn, rows, decks=decks, pages=pages, source_path=source_path or str(jsonl_path),
                       resolver=resolver, replace=replace, approved_path=approved_path)


def ingest_ans2(conn: sqlite3.Connection, ans2_path: Path | str, *, max_facts: int = 200,
                max_pages: int = 200, sha: str | None = None, resolver: ISINResolver | None = None) -> dict:
    """Read-only smoke loader for the trial answer store (`ans2.db` facts and page text)."""
    from reality_engine.db.readonly import connect_ro
    ans2_path = Path(ans2_path)
    src = connect_ro(ans2_path, timeout_s=10)
    try:
        src.row_factory = sqlite3.Row
        where = " WHERE sha256=?" if sha else ""
        params: tuple = (sha,) if sha else ()
        page_rows = [tuple(r) for r in src.execute(
            f"SELECT sha256, page, src, heading, text FROM page{where} ORDER BY sha256, page LIMIT ?",
            (*params, max_pages)).fetchall()]
        fact_rows = [tuple(r) for r in src.execute(
            f"SELECT sha256, page, src, heading, region, metric, amount, unit, currency, period, basis, entity, series, qualifiers "
            f"FROM fact{where} ORDER BY sha256, page, id LIMIT ?", (*params, max_facts)).fetchall()]
    finally:
        src.close()
    rows = []
    for r in fact_rows:
        sha, page, source, heading, region, metric, amount, unit, currency, period, basis, entity, series, qualifiers = r
        rows.append({
            "sha": sha, "page": page, "src": source, "heading": heading,
            "metric": metric, "amount": amount, "unit": unit, "currency": currency,
            "period": period, "basis": basis, "qualifiers": qualifiers,
            "read_source": source,
        })
    pages = [{"sha256": r[0], "page": r[1], "slide_heading": r[3],
              "read_source": r[2], "text": r[4]} for r in page_rows]
    source_label = str(ans2_path)
    # Ingest pages after rows create the decks; pages for shas without facts still kept.
    counts = ingest_rows(conn, rows, pages=pages, source_path=source_label, resolver=resolver)
    return counts


def ingest_deck_store(conn: sqlite3.Connection, deck_store_db: Path | str, *, basis_match_db: Path | str | None = None,
                      isins: list[str] | str | None = None, max_decks: int | None = None,
                      resolver: ISINResolver | None = None, approved_path: Path | str | None = None,
                      source_path: str = "") -> dict:
    """Read the one presentation store (`deck_store.py`) read-only into this side store.

    Contract enforced (docs/DECK_STORE.md, docs/DECK_SECOND_ORDER.md):
    - `presentation_fact` is the source of facts; `hint_*` columns and `deck_default` labels are never read.
    - empty `scope_value` stays `scope_kind = None` (never coerced to `company`).
    - `figure_kind` in ("growth", "percent") is never allowed into a money-level calculation.
    - `presentation_fact.replaced_by` and the replacement's `filed_date` are stored on `deck` for PIT queries.
    - `basis_match.db` (optional) overlays only rows whose basis is null/empty, labelled `matched to filing`
      with `basis_filing_date` so later `as_of` queries hide a basis not yet filed.
    - compressed `page.text` (zlib) is decompressed into `page_text` and indexed in `page_text_fts`.
    """
    from reality_engine.db.readonly import connect_ro

    deck_store_db = Path(deck_store_db)
    if not deck_store_db.exists():
        raise FileNotFoundError(f"deck store not found: {deck_store_db}")
    if max_decks is not None and int(max_decks) < 0:
        raise ValueError("max_decks must be >= 0")

    # Optional basis_match overlay keyed by deck_store fact_id (sha/page validated at apply time).
    overlay: dict[int, dict] = {}
    if basis_match_db:
        bm_path = Path(basis_match_db)
        if not bm_path.exists():
            raise FileNotFoundError(f"basis match store not found: {bm_path}")
        bm = connect_ro(bm_path, timeout_s=30.0)
        try:
            bm.row_factory = sqlite3.Row
            try:
                bm_rows = bm.execute(
                    "SELECT fact_id, sha256, page, basis_value, basis_source, filing_date FROM basis_match_fact"
                ).fetchall()
            except sqlite3.OperationalError as exc:
                raise ValueError(f"basis_match store has no basis_match_fact table: {exc}") from exc
            for r in bm_rows:
                if r["fact_id"] is None or not r["sha256"] or r["page"] is None:
                    continue
                overlay[int(r["fact_id"])] = {
                    "sha256": str(r["sha256"]).strip().lower(),
                    "page": int(r["page"]),
                    "basis_value": str(r["basis_value"] or "").strip().lower(),
                    "basis_source": str(r["basis_source"] or "matched to filing").strip().lower() or "matched to filing",
                    "filing_date": normalize_timestamp(r["filing_date"]),
                }
        finally:
            bm.close()

    want_isins: set[str] | None = None
    if isins:
        raw = [isins] if isinstance(isins, str) else list(isins)
        tokens: list[str] = []
        for item in raw:
            tokens += [x.strip() for x in str(item).split(",") if x.strip()]
        if tokens:
            res = resolver or _DEFAULT_RESOLVER
            want_isins = set()
            for tok in tokens:
                up = tok.strip().upper()
                if ISIN_RE.fullmatch(up):
                    want_isins.add(up)
                else:
                    resolved = res.resolve(symbol=tok, company=tok)
                    want_isins.add((resolved or up).upper())

    src = connect_ro(deck_store_db, timeout_s=60.0)
    try:
        src.row_factory = sqlite3.Row
        deck_cols = {str(r[1]) for r in src.execute("PRAGMA table_info(deck)").fetchall()}
        sel_deck_cols = [c for c in ("id", "sha256", "isin", "company_name", "symbol", "known_at",
                                     "quarter", "quarter_certain", "title") if c in deck_cols]
        deck_rows = [dict(r) for r in src.execute(
            f"SELECT {', '.join(sel_deck_cols)} FROM deck ORDER BY COALESCE(known_at,''), sha256").fetchall()]
        replaced: dict[str, tuple[str, str | None]] = {}
        try:
            rb_cols = {str(r[1]) for r in src.execute("PRAGMA table_info(replaced_by)").fetchall()}
            if "from_known_at" in rb_cols:
                for r in src.execute("SELECT sha256, new_sha256, from_known_at FROM replaced_by").fetchall():
                    if r["sha256"] and r["new_sha256"]:
                        replaced[str(r["sha256"]).strip().lower()] = (
                            str(r["new_sha256"]).strip().lower(),
                            normalize_timestamp(r["from_known_at"]),
                        )
            else:
                for r in src.execute("SELECT sha256, new_sha256 FROM replaced_by").fetchall():
                    if r["sha256"] and r["new_sha256"]:
                        replaced[str(r["sha256"]).strip().lower()] = (
                            str(r["new_sha256"]).strip().lower(),
                            None,
                        )
        except sqlite3.OperationalError:
            replaced = {}
        filed_by_sha = {
            str(d.get("sha256") or "").strip().lower(): normalize_timestamp(d.get("known_at"))
            for d in deck_rows if d.get("sha256")
        }
        selected = []
        for d in deck_rows:
            isin_val = str(d.get("isin") or "").strip().upper()
            if want_isins is not None and isin_val not in want_isins:
                continue
            sha_l = str(d.get("sha256") or "").strip().lower()
            if not sha_l:
                continue
            selected.append({**d, "sha256": sha_l, "isin": isin_val or None})
        selected.sort(key=lambda d: (deck_timestamp_sort_key(d.get("known_at")), d["sha256"]))
        if max_decks is not None:
            selected = selected[:int(max_decks)]
        selected_shas = [d["sha256"] for d in selected]

        deck_metas = []
        for d in selected:
            sha_l = d["sha256"]
            rep_entry = replaced.get(sha_l)
            rep = rep_entry[0] if rep_entry else None
            # Prefer explicit replaced_by.from_known_at (live_until) so superseded originals stay hidden
            # even when the replacement deck is absent locally; fall back to replacement's known_at.
            rep_date = (rep_entry[1] if rep_entry and rep_entry[1] else None) or (filed_by_sha.get(rep) if rep else None)
            title = str(d.get("title") or "").strip()
            qtr = str(d.get("quarter") or "").strip()
            qcert = str(d.get("quarter_certain") or "").strip()
            header = title
            if qtr and qtr.lower() not in title.lower():
                qtag = f"[{qtr}" + (f" certain={qcert}" if qcert else "") + "]"
                header = f"{qtag} {title}".strip()
            deck_metas.append({
                "sha256": sha_l,
                "isin": d["isin"],
                "company_name": d.get("company_name") or "",
                "symbol": str(d.get("symbol") or "").strip().upper(),
                "filed_date": normalize_timestamp(d.get("known_at")),
                "deck_header": header,
                "replaced_by": rep,
                "replacement_filed_date": rep_date,
                "source_path": source_path or str(deck_store_db),
            })

        fact_rows: list[dict] = []
        page_rows: list[sqlite3.Row] = []
        if selected_shas:
            # Prefer main's canonical `presentation_fact_all` view (preserves pre-revision originals for PIT).
            avail_views = {
                str(r[0]) for r in src.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('view','table')").fetchall()
            }
            fact_view = "presentation_fact_all" if "presentation_fact_all" in avail_views else "presentation_fact"
            view_cols = {str(r[1]) for r in src.execute(f"PRAGMA table_info({fact_view})").fetchall()}
            raw_fact_cols = {str(r[1]) for r in src.execute("PRAGMA table_info(fact)").fetchall()}
            has_v_figure_seen = "figure_seen" in view_cols
            has_v_reader_status = "reader_status" in view_cols
            has_v_uncertainty = "uncertainty" in view_cols
            pf_cols = [
                "pf.fact_id", "pf.isin", "pf.company_name", "pf.deck_sha256", "pf.filed_date",
                "pf.page", "pf.slide_heading", "pf.read_source", "pf.metric", "pf.amount",
                "pf.unit", "pf.currency", "pf.period", "pf.figure_kind", "pf.measure_id",
                "pf.unit_family", "pf.period_type", "pf.period_start", "pf.period_end",
                "pf.period_base", "pf.period_source", "pf.ends_after_filing", "pf.basis_value",
                "pf.basis_source", "pf.scope_value", "pf.scope_name", "pf.nature",
                "pf.scale", "pf.scale_source",
            ]
            need_rf = False
            if has_v_figure_seen:
                pf_cols.append("pf.figure_seen")
            elif "figure_seen" in raw_fact_cols:
                pf_cols.append("rf.figure_seen AS figure_seen")
                need_rf = True
            if has_v_reader_status:
                pf_cols.append("pf.reader_status")
            elif "reader_status" in raw_fact_cols:
                pf_cols.append("rf.reader_status AS reader_status")
                need_rf = True
            if has_v_uncertainty:
                pf_cols.append("pf.uncertainty")
            elif "uncertainty" in raw_fact_cols:
                pf_cols.append("rf.uncertainty AS uncertainty")
                need_rf = True
            join_rf = " LEFT JOIN fact rf ON rf.id = pf.fact_id" if need_rf else ""
            fact_cols = ", ".join(pf_cols)
            for start in range(0, len(selected_shas), 200):
                chunk = selected_shas[start:start + 200]
                marks = ",".join("?" * len(chunk))
                for r in src.execute(
                    f"SELECT {fact_cols} FROM {fact_view} pf{join_rf} WHERE pf.deck_sha256 IN ({marks}) "
                    f"ORDER BY pf.deck_sha256, pf.page, pf.fact_id", chunk).fetchall():
                    fact_rows.append(dict(r))
                try:
                    page_rows += src.execute(
                        f"SELECT d.sha256 AS sha256, p.page AS page, p.slide_heading AS slide_heading, "
                        f"p.source AS read_source, p.text AS text FROM page p JOIN deck d ON d.id=p.deck_id "
                        f"WHERE d.sha256 IN ({marks}) ORDER BY d.sha256, p.page", chunk).fetchall()
                except sqlite3.OperationalError:
                    pass
    finally:
        src.close()

    flat_rows: list[dict] = []
    basis_overlaid = 0
    for r in fact_rows:
        sha_l = str(r.get("deck_sha256") or "").strip().lower()
        basis_value = r.get("basis_value")
        basis_source = r.get("basis_source")
        basis_filing_date = None
        if basis_value is None or str(basis_value).strip() == "":
            fid = int(r["fact_id"]) if r.get("fact_id") is not None else None
            page_no = int(r["page"]) if r.get("page") is not None else None
            ov = overlay.get(fid) if overlay and fid is not None else None
            if (ov and ov["sha256"] == sha_l and ov["page"] is not None and page_no is not None
                    and ov["page"] == page_no
                    and ov["basis_value"] in ("consolidated", "standalone")):
                basis_value = ov["basis_value"]
                basis_source = ov["basis_source"] or "matched to filing"
                basis_filing_date = ov["filing_date"]
                basis_overlaid += 1
        flat_rows.append({
            "sha256": sha_l,
            "page": r.get("page") or 0,
            "slide_heading": r.get("slide_heading") or "",
            "read_source": r.get("read_source") or "",
            "metric_raw": r.get("metric") or "",
            "amount_raw": "" if r.get("amount") is None else str(r.get("amount")),
            "unit_raw": r.get("unit") or "",
            "currency_raw": r.get("currency") or "",
            "period_raw": r.get("period") or "",
            "period_type": r.get("period_type"),
            "period_start": r.get("period_start"),
            "period_end": r.get("period_end"),
            "period_base": r.get("period_base"),
            "period_source": r.get("period_source"),
            "ends_after_filing": r.get("ends_after_filing"),
            "basis": basis_value,
            "basis_source": basis_source,
            "basis_filing_date": basis_filing_date,
            "scope_kind": r.get("scope_value"),
            "scope_name": r.get("scope_name") or "",
            "nature": r.get("nature"),
            "scale_value": r.get("scale"),
            "scale_source": r.get("scale_source"),
            "figure_kind": r.get("figure_kind"),
            "figure_seen": r.get("figure_seen"),
            "reader_status": r.get("reader_status"),
            "uncertainty": r.get("uncertainty"),
            "unit_family": r.get("unit_family"),
            "view_measure_id": r.get("measure_id"),
            "is_not_a_fact": 0,
            "is_doubtful": 0,
        })

    pages: list[dict] = []
    for p in page_rows:
        blob = p["text"]
        if blob is None:
            text = ""
        elif isinstance(blob, memoryview):
            blob = bytes(blob)
            try:
                text = zlib.decompress(blob).decode("utf-8", "replace")
            except zlib.error:
                text = blob.decode("utf-8", "replace")
        elif isinstance(blob, (bytes, bytearray)):
            try:
                text = zlib.decompress(bytes(blob)).decode("utf-8", "replace")
            except zlib.error:
                text = bytes(blob).decode("utf-8", "replace")
        else:
            text = str(blob)
        pages.append({
            "sha256": str(p["sha256"]).strip().lower(),
            "page": int(p["page"]) if p["page"] is not None else 0,
            "slide_heading": p["slide_heading"] or "",
            "read_source": p["read_source"] or "",
            "text": text,
        })

    counts = ingest_rows(conn, flat_rows, decks=deck_metas, pages=pages,
                         source_path=source_path or str(deck_store_db), resolver=resolver,
                         approved_path=approved_path)
    counts.update({
        "deck_store": str(deck_store_db),
        "selected_decks": len(deck_metas),
        "basis_overlaid": basis_overlaid,
    })
    return counts


def ingest_pages_jsonl(conn: sqlite3.Connection, jsonl_path: Path | str, *, replace: bool = True) -> dict:
    pages = []
    with Path(jsonl_path).open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                pages.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    counts = ingest_pages(conn, pages, replace=replace)
    conn.commit()
    return counts


def stats(conn: sqlite3.Connection) -> dict:
    def one(sql):
        row = conn.execute(sql).fetchone()
        return row[0] if row else 0
    return {
        "decks": one("SELECT COUNT(*) FROM deck"),
        "isins": one("SELECT COUNT(DISTINCT isin) FROM deck WHERE isin IS NOT NULL AND isin<>''"),
        "facts": one("SELECT COUNT(*) FROM labeled_fact"),
        "facts_usable": one("SELECT COUNT(*) FROM labeled_fact WHERE is_not_a_fact=0 AND is_doubtful=0"),
        "facts_not_a_fact": one("SELECT COUNT(*) FROM labeled_fact WHERE is_not_a_fact=1"),
        "facts_doubtful": one("SELECT COUNT(*) FROM labeled_fact WHERE is_doubtful=1"),
        "facts_measure_same": one("SELECT COUNT(*) FROM labeled_fact WHERE measure_match='same'"),
        "pages": one("SELECT COUNT(*) FROM page_text"),
    }


def search_page_text(conn: sqlite3.Connection, shas: list[str], search_text: str, limit: int = 5) -> list[dict]:
    """FTS5 search over page_text restricted to the given deck sha256 values."""
    if not shas:
        return []
    tokens = [w for w in re.findall(r"[a-z0-9]+", str(search_text or "").lower())
              if len(w) >= 2 and w not in STOP_WORDS]
    tokens = list(dict.fromkeys(tokens))
    if not tokens:
        return []
    marks = ",".join("?" * len(shas))
    scores: dict[int, dict] = {}
    for joiner in (" AND ", " OR "):
        match = joiner.join(f'"{t}"' for t in tokens)
        try:
            rows = conn.execute(
                f"SELECT p.id, p.sha256, p.page, p.slide_heading, p.read_source, p.text "
                f"FROM page_text_fts f JOIN page_text p ON p.id=f.rowid "
                f"WHERE page_text_fts MATCH ? AND p.sha256 IN ({marks}) "
                f"ORDER BY bm25(page_text_fts), p.id LIMIT ?",
                (match, *shas, limit)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for r in rows:
            d = dict(r)
            if d["id"] in scores:
                continue
            text = d.pop("text") or ""
            low = text.lower()
            pos = min((low.find(t) for t in tokens if low.find(t) >= 0), default=0)
            snippet = " ".join(text[max(0, pos - 120):pos + 220].split())
            d["snippet"] = snippet
            scores[d["id"]] = d
        if scores:
            break
    return list(scores.values())[:limit]


def is_deck_superseded(deck: dict, as_of: str | None = None) -> bool:
    """True when a superseded deck must be hidden for an as_of (or current) query.

    A deck with `replaced_by` is hidden once its replacement's `replacement_filed_date` is <= as_of
    using exact timezone-aware timestamp comparison (date-only replacement = 00:00:00, date-only
    as_of = 23:59:59), or when as_of is None / replacement filing date is unknown.
    """
    if not deck.get("replaced_by"):
        return False
    if as_of is None:
        return True
    rfd = normalize_timestamp(deck.get("replacement_filed_date"))
    if not rfd:
        return True
    rdt = exam_eval.parse_pit_timestamp(rfd, role="filed_date")
    adt = exam_eval.parse_pit_timestamp(as_of, role="as_of")
    if rdt is None or adt is None:
        return True
    return rdt <= adt


def fetch_decks(conn: sqlite3.Connection, *, isins: list[str] | None = None, shas: list[str] | None = None,
                as_of: str | None = None) -> list[dict]:
    sql = f"SELECT {deck_select_sql(conn)} FROM deck"
    clauses, params = [], []
    if isins:
        clauses.append(f"isin IN ({','.join('?' * len(isins))})")
        params += list(isins)
    if shas:
        clauses.append(f"sha256 IN ({','.join('?' * len(shas))})")
        params += list(shas)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    rows = query(conn, sql, params)
    if as_of:
        rows = [r for r in rows if deck_known_by(r.get("filed_date"), as_of)]
    rows = [r for r in rows if not is_deck_superseded(r, as_of)]
    rows.sort(key=lambda r: (deck_timestamp_sort_key(r.get("filed_date")), r.get("sha256") or ""))
    return rows


FACT_SELECT = """
SELECT f.id, f.sha256, f.page, f.slide_heading, f.read_source,
       f.metric_raw, f.measure_id, f.unit_family, f.measure_match, f.measure_allowed,
       f.measure_note, f.measure_source,
       f.sign_sensitive, f.amount_raw, f.amount_dec, f.unit_raw, f.currency_raw, f.period_raw,
       f.period_type, f.period_start, f.period_end, f.period_base, f.period_source,
       f.basis, f.basis_source, f.basis_filing_date, f.scope_kind, f.scope_name, f.scope_source,
       f.nature, f.nature_source, f.figure_kind, f.figure_seen, f.reader_status, f.uncertainty,
       f.scale_value, f.scale_source, f.ends_after_filing, f.is_not_a_fact, f.is_doubtful,
       f.not_a_fact_reason, f.qualifiers,
       d.isin, d.company_name, d.symbol, d.filed_date, d.deck_header,
       d.default_period, d.default_basis, d.default_scale, d.default_currency, d.source_path,
       d.sha256 AS deck_sha256, d.replaced_by, d.replacement_filed_date
FROM labeled_fact f JOIN deck d ON d.sha256 = f.sha256
"""


def _fact_select_sql(conn: sqlite3.Connection) -> str:
    """Project bridge columns as NULL on pre-bridge side stores opened readonly."""
    sql = FACT_SELECT
    fcols = table_columns(conn, "labeled_fact")
    dcols = table_columns(conn, "deck")
    if fcols and "figure_kind" not in fcols:
        sql = sql.replace("f.nature, f.nature_source, f.figure_kind,",
                          "f.nature, f.nature_source, NULL AS figure_kind,")
    if fcols and "figure_seen" not in fcols:
        sql = sql.replace("f.figure_seen,", "NULL AS figure_seen,")
    if fcols and "reader_status" not in fcols:
        sql = sql.replace("f.reader_status,", "NULL AS reader_status,")
    if fcols and "uncertainty" not in fcols:
        sql = sql.replace("f.uncertainty,", "NULL AS uncertainty,")
    if fcols and "basis_filing_date" not in fcols:
        sql = sql.replace("f.basis, f.basis_source, f.basis_filing_date, f.scope_kind",
                          "f.basis, f.basis_source, NULL AS basis_filing_date, f.scope_kind")
    if dcols:
        if "replaced_by" not in dcols:
            sql = sql.replace(
                "d.sha256 AS deck_sha256, d.replaced_by, d.replacement_filed_date",
                "d.sha256 AS deck_sha256, NULL AS replaced_by, NULL AS replacement_filed_date")
        elif "replacement_filed_date" not in dcols:
            sql = sql.replace(
                "d.sha256 AS deck_sha256, d.replaced_by, d.replacement_filed_date",
                "d.sha256 AS deck_sha256, d.replaced_by, NULL AS replacement_filed_date")
    return sql


def fetch_facts(conn: sqlite3.Connection, *, isins: list[str] | None = None, shas: list[str] | None = None,
                include_not_a_fact: bool = False, as_of: str | None = None) -> list[dict]:
    sql = _fact_select_sql(conn)
    clauses, params = [], []
    if isins:
        clauses.append(f"d.isin IN ({','.join('?' * len(isins))})")
        params += list(isins)
    if shas:
        clauses.append(f"f.sha256 IN ({','.join('?' * len(shas))})")
        params += list(shas)
    if not include_not_a_fact:
        clauses.append("f.is_not_a_fact = 0")
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY f.sha256, f.page, f.id"
    rows = query(conn, sql, params)
    out: list[dict] = []
    for row in rows:
        # Superseded decks are hidden once their replacement is filed <= as_of (or for current queries).
        if row.get("replaced_by") and is_deck_superseded(row, as_of):
            continue
        if as_of is not None:
            bsrc = str(row.get("basis_source") or "").strip().lower()
            bfd_raw = row.get("basis_filing_date")
            bfd = normalize_timestamp(bfd_raw) if bfd_raw not in (None, "") else None
            if bsrc == "matched to filing" or bfd:
                # Matched basis becomes known only on/after its full XBRL filing timestamp.
                if not basis_known_by(bfd_raw, as_of):
                    row = {**row, "basis": None, "basis_source": None, "basis_filing_date": None}
        out.append(row)
    return out
