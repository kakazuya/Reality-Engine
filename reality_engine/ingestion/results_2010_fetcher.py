"""NSE quarterly financial results backfill 2010-2020 (T-301, W4 Protocol A).

For every symbol in ``master_companies`` this reads NSE's per-company results
list (``/api/corporates-financial-results?index=equities&symbol=X&period=Quarterly``,
history back to 2005), keeps the filings whose quarter-end ``toDate`` falls in
``[--start, --end]`` (default ``2010-01-01..2020-12-31``) and, for each, parses the
detail document NSE links:

* **HTML** (``resultDetailedDataLink``, ``.../archives/financial_results/financial_res_<SYM>_<id>.html``):
  one ``Description | Amount(Rs. in lakhs)`` table, a *single* value column.
  Two layouts, normalised to INR crore (lakhs / 100; EPS, face value, per cent
  and share counts are never scaled): non-banking (``Part I`` income statement
  + ``Part II`` shareholding with pledge) and banking (interest earned, NPA %,
  capital adequacy, ROA, shareholding). The shareholding block is extracted
  into ``results_part2_shp`` (quarterly shareholding + pledge for 2010-2015).
* **XBRL XML** (``xbrl`` URL not ending in ``/-``; used when there is no HTML
  link or it fails; this is all of 2017-2020). The NSE taxonomy never defines the
  plain contexts: ``OneD`` is the current-quarter duration, ``FourD`` the
  year-to-date, ``OneI`` the instant; only dimensional contexts are declared.
  Monetary concepts are raw INR (/1e7 -> crore); bank ratio concepts are
  fractions (x100 -> per cent).

Store (default ``D:/RealityEngine/w4_sources/results_2010_2020.db``):
``quarterly_results``, ``results_part2_shp``, ``dated_items`` (one summary row
per filing, ``source_name='nse_results'``, ``doc_kind='quarterly_result'``),
``symbol_status`` (resume ledger), ``build_run`` and ``w4_build_meta``. Every
data table carries ``run_id`` and ``src_doc``/``src_row`` so
``check_source_columns`` returns ``[]``.

Point-in-time rule (never ``fetched_at``): ``published_at`` is the first
parseable of ``broadCastDate`` -> ``filingDate`` -> ``exchdisstime``
(``YYYY-MM-DDTHH:MM:SS``), ``timestamp_origin='source'``. Filings without a
parseable ``published_at`` or ``toDate`` are skipped and counted.

Builds follow SSD Protocol A (``docs/SSD_WRITE_PROTOCOL.md``): a fresh
``<out>.tmp`` with ``journal_mode=OFF``/``synchronous=OFF``, sorted rows,
``executemany`` batches, indexes only AFTER the load, ``ANALYZE``,
``journal_mode=DELETE``, atomic ``os.replace``. A multi-hour crawl checkpoints
every ``--checkpoint-every`` symbols by rebuilding the whole store this way
(never an in-place WAL update); ``--resume`` reloads the finished store through
``connect_ro`` and skips symbols already marked ``ok``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote

from reality_engine.db.readonly import connect_ro
from reality_engine.ingestion.shp_2015_fetcher import load_sector_maps, make_session
from reality_engine.ingestion.w4_store import (
    BATCH_SIZE,
    CREATE_DATED_ITEMS_SQL,
    CREATE_META_SQL,
    INSERT_DATED_SQL,
    INSERT_META_SQL,
    utc_now_iso,
)
from reality_engine.research.build_run import BuildRun

__all__ = [
    "SOURCE_NAME", "DOC_KIND", "HOMEPAGE", "API_URL", "DEFAULT_OUT", "DEFAULT_START",
    "DEFAULT_END", "QR_COLUMNS", "PART2_COLUMNS", "STATUS_COLUMNS",
    "parse_num", "parse_nse_date", "parse_published_at", "fiscal_labels",
    "select_filings", "parse_results_html", "parse_results_xbrl", "build_filing_rows",
    "Fetcher", "process_symbol", "load_universe", "Accumulator", "write_results_store",
    "crawl", "main",
]

SOURCE_NAME = "nse_results"
DOC_KIND = "quarterly_result"
HOMEPAGE = "https://www.nseindia.com"
API_URL = "https://www.nseindia.com/api/corporates-financial-results"
DEFAULT_OUT = "D:/RealityEngine/w4_sources/results_2010_2020.db"
DEFAULT_START = date(2010, 1, 1)
DEFAULT_END = date(2020, 12, 31)
DEFAULT_MASTER_DB = (
    Path(__file__).resolve().parents[2] / "reality_engine" / "data" / "equity_intelligence.db"
)
#: A quarter spans ~91 days; anything much longer is a cumulative/half-year row.
MAX_QUARTER_DAYS = 110
LAKH_TO_CR = 100.0
INR_TO_CR = 1e7

# --------------------------------------------------------------------------- #
# Schemas
# --------------------------------------------------------------------------- #
_MONEY = (
    "revenue_cr", "other_income_cr", "total_income_cr", "operating_profit_cr",
    "depreciation_cr", "ebitda_cr", "finance_costs_cr", "pbt_cr", "tax_cr", "pat_cr",
    "paid_up_equity_cr",
)
_PER_SHARE = ("face_value", "eps_basic", "eps_diluted")
_BANK = ("gross_npa_pct", "capital_adequacy_pct", "roa_pct", "npa_pct_ambiguous")
_QR_TEXT_HEAD = (
    "symbol", "isin", "company_name", "period_from", "quarter_end", "fy_label",
    "fiscal_quarter", "consolidated", "audited",
)
QR_COLUMNS = (
    *_QR_TEXT_HEAD, "bank_flag", "ind_as_flag", "published_at", "published_date",
    "timestamp_origin", "fetched_at", "seq_number", "detail_format", "detail_url",
    "xbrl_url", *_MONEY, *_PER_SHARE, *_BANK, "parse_note", "run_id", "src_doc", "src_row",
)
_QR_NOT_NULL = {
    "symbol", "quarter_end", "consolidated", "published_at", "published_date",
    "timestamp_origin", "fetched_at", "seq_number", "detail_format", "run_id",
    "src_doc", "src_row",
}
_QR_INT = {"bank_flag", "ind_as_flag"}
_QR_REAL = set(_MONEY) | set(_PER_SHARE) | set(_BANK)

PART2_VALUES = (
    "public_pct", "public_shares", "promoter_non_encumbered_pct",
    "promoter_non_encumbered_pct_of_promoter", "promoter_pledged_pct_of_promoter",
    "promoter_pledged_pct_of_total", "promoter_pct_of_total", "promoter_shares_pledged",
    "promoter_shares_non_encumbered",
)
PART2_COLUMNS = (
    "symbol", "isin", "quarter_end", "consolidated", "seq_number", "published_at",
    "published_date", *PART2_VALUES, "timestamp_origin", "fetched_at", "run_id",
    "src_doc", "src_row",
)
STATUS_COLUMNS = (
    "symbol", "status", "n_filings", "n_in_range", "n_skipped", "n_detail_ok",
    "n_detail_fail", "error", "fetched_at", "run_id", "src_doc", "src_row",
)
DATED_ITEMS_COLUMNS = (
    "source_name", "doc_kind", "published_at", "published_date", "timestamp_origin",
    "fetched_at", "url", "pdf_url", "title", "body", "content_hash", "symbols_json",
    "isins_json", "sectors_json", "extra_json", "run_id", "src_doc", "src_row",
)


def _col_ddl(name: str) -> str:
    kind = "INTEGER" if name in _QR_INT else "REAL" if name in _QR_REAL else "TEXT"
    return f"{name} {kind}{' NOT NULL' if name in _QR_NOT_NULL else ''}"


CREATE_QR = "CREATE TABLE quarterly_results (\n    " + ",\n    ".join(_col_ddl(c) for c in QR_COLUMNS) + "\n)"
CREATE_PART2 = (
    "CREATE TABLE results_part2_shp (\n    "
    + ",\n    ".join(
        f"{c} {'REAL' if c in PART2_VALUES else 'TEXT'}"
        + (" NOT NULL" if c in {"symbol", "quarter_end", "consolidated", "seq_number", "published_at",
                                "published_date", "timestamp_origin", "fetched_at", "run_id",
                                "src_doc", "src_row"} else "")
        for c in PART2_COLUMNS)
    + "\n)"
)
CREATE_STATUS = (
    "CREATE TABLE symbol_status (\n    symbol TEXT NOT NULL,\n    status TEXT NOT NULL,\n"
    "    n_filings INTEGER,\n    n_in_range INTEGER,\n    n_skipped INTEGER,\n    n_detail_ok INTEGER,\n"
    "    n_detail_fail INTEGER,\n    error TEXT,\n    fetched_at TEXT NOT NULL,\n    run_id TEXT NOT NULL,\n"
    "    src_doc TEXT NOT NULL,\n    src_row TEXT NOT NULL\n)"
)


def _insert_sql(table: str, columns: tuple[str, ...]) -> str:
    return f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})"


INSERT_QR = _insert_sql("quarterly_results", QR_COLUMNS)
INSERT_PART2 = _insert_sql("results_part2_shp", PART2_COLUMNS)
INSERT_STATUS = _insert_sql("symbol_status", STATUS_COLUMNS)


# --------------------------------------------------------------------------- #
# Value / date parsing
# --------------------------------------------------------------------------- #
_NUM_JUNK = {"", "-", "--", "na", "n/a", "nil", "none", "null", "click here"}


def parse_num(value: Any) -> float | None:
    """NSE numeric cell -> float. ``-``/``Nil``/junk -> ``None``; ``(12.5)`` -> -12.5."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).replace("\xa0", " ").strip().replace(",", "")
    if s.endswith("%"):
        s = s[:-1].strip()
    if s.lower() in _NUM_JUNK:
        return None
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1].strip()
    try:
        out = float(s)
    except ValueError:
        return None
    return -out if neg else out


_DATE_FORMATS = ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d %b %Y", "%d/%m/%Y")
_DATETIME_FORMATS = (
    "%d-%b-%Y %H:%M:%S", "%d-%B-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%B-%Y %H:%M",
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S",
)


def parse_nse_date(value: Any) -> date | None:
    """``31-Dec-2013`` (also ISO and a date-time's date part) -> ``date``; junk -> ``None``."""
    s = "" if value is None else str(value).strip()
    if not s or s == "-":
        return None
    for cand in (s, s.split()[0] if " " in s else s, s.split("T")[0]):
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(cand, fmt).date()
            except ValueError:
                continue
    return None


def parse_published_at(value: Any) -> str | None:
    """``17-Jan-2014 14:29:02`` -> ``2014-01-17T14:29:02``; a bare date -> ``...T00:00:00``."""
    s = "" if value is None else str(value).strip()
    if not s or s == "-":
        return None
    for fmt in _DATETIME_FORMATS:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            continue
    d = parse_nse_date(s)
    return f"{d.isoformat()}T00:00:00" if d else None


def fiscal_labels(quarter_end: date) -> tuple[str, str]:
    """Indian fiscal year label and quarter: 31-Dec-2013 -> ``('FY2014', 'Q3')``."""
    fy = quarter_end.year + 1 if quarter_end.month > 3 else quarter_end.year
    q = ((quarter_end.month - 4) % 12) // 3 + 1
    return f"FY{fy}", f"Q{q}"


def _clean(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _flag_bank(value: Any) -> int | None:
    s = _clean(value).upper()
    if not s or s == "-":
        return None
    return 1 if s in {"B", "Y", "YES", "BANK", "BANKING", "TRUE", "1"} else 0


def _flag_ind_as(value: Any) -> int | None:
    s = _clean(value).lower()
    if not s or s == "-":
        return None
    return 0 if s.startswith("non") or s in {"n", "no", "false", "0"} else 1


# --------------------------------------------------------------------------- #
# Company list API -> filings
# --------------------------------------------------------------------------- #
def list_url(symbol: str) -> str:
    return f"{API_URL}?index=equities&symbol={quote(symbol, safe='')}&period=Quarterly"


def _norm_consolidated(value: Any) -> str:
    s = _clean(value).lower()
    if not s:
        return "Unknown"
    return "Standalone" if s.startswith("non") or "stand" in s else "Consolidated"


def _norm_audited(value: Any) -> str | None:
    s = _clean(value).lower().replace("-", "").replace(" ", "")
    if not s:
        return None
    return "Unaudited" if s.startswith("un") else "Audited"


def _detail_link(value: Any) -> str | None:
    s = _clean(value)
    return s if s.lower().startswith("http") and not s.endswith("/-") else None


def select_filings(
    api_rows: Any, start: date, end: date,
) -> tuple[list[dict], dict[str, int]]:
    """Filings of the list API inside ``[start, end]`` by quarter-end, with parsed fields.

    Returns ``(filings, stats)``; ``stats`` counts ``listed`` / ``out_of_range`` /
    ``not_quarter`` / ``no_date`` (no parseable ``published_at`` or ``toDate``).
    """
    stats = {"listed": 0, "out_of_range": 0, "not_quarter": 0, "no_date": 0}
    out: list[dict] = []
    if not isinstance(api_rows, list):
        return out, stats
    for raw in api_rows:
        if not isinstance(raw, dict):
            continue
        stats["listed"] += 1
        quarter_end = parse_nse_date(raw.get("toDate"))
        published_at = None
        for key in ("broadCastDate", "filingDate", "exchdisstime"):
            published_at = parse_published_at(raw.get(key))
            if published_at:
                break
        if quarter_end is None or published_at is None:
            stats["no_date"] += 1
            continue
        if not (start <= quarter_end <= end):
            stats["out_of_range"] += 1
            continue
        period_from = parse_nse_date(raw.get("fromDate"))
        if period_from is not None and (quarter_end - period_from).days > MAX_QUARTER_DAYS:
            stats["not_quarter"] += 1
            continue
        out.append({
            "raw": raw,
            "quarter_end": quarter_end,
            "period_from": period_from,
            "published_at": published_at,
            "consolidated": _norm_consolidated(raw.get("consolidated")),
            "audited": _norm_audited(raw.get("audited")),
            "seq_number": _clean(raw.get("seqNumber")),
            "detail_url": _detail_link(raw.get("resultDetailedDataLink")),
            "xbrl_url": _detail_link(raw.get("xbrl")),
        })
    return out, stats


# --------------------------------------------------------------------------- #
# HTML detail parsing
# --------------------------------------------------------------------------- #
class _TableRows(HTMLParser):
    """Flat ``<tr>`` -> list of cell texts (nested tables flattened; broken HTML tolerated)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._skip = 0

    def _close_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell).replace("\xa0", " ")).strip())
        self._cell = None

    def _close_row(self) -> None:
        self._close_cell()
        if self._row is not None:
            self.rows.append(self._row)
        self._row = None

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "tr":
            self._close_row()
            self._row = []
        elif tag in ("td", "th"):
            self._close_cell()
            if self._row is None:
                self._row = []
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in ("td", "th"):
            self._close_cell()
        elif tag == "tr":
            self._close_row()

    def handle_data(self, data):  # noqa: ANN001
        if not self._skip and self._cell is not None:
            self._cell.append(data)

    def close(self) -> None:
        super().close()
        self._close_row()


_SERIAL_RE = re.compile(
    r"^(?:\(\s*[a-z0-9]{1,4}\s*\)|[a-z0-9]{1,3}\s*\)|\d{1,2}\s*\.(?!\d)|[-\u2013\u2022*]+)\s*"
)


def _clean_label(text: str) -> str:
    s = re.sub(r"\s+", " ", text.lower().replace("\xa0", " ")).strip()
    prev = None
    while prev != s:
        prev = s
        s = _SERIAL_RE.sub("", s).strip()
    return s


_UNIT_RE = re.compile(
    r"(?:rs\.?|inr|\u20b9)[^a-z]{0,6}in\s*(lakhs?|lacs?|crores?|millions?|thousands?)", re.I)
_UNIT_DIVISOR = {  # divisor to INR crore
    "lakh": 100.0, "lac": 100.0, "crore": 1.0, "million": 10.0, "thousand": 10_000.0,
}


def _unit_divisor(text: str) -> tuple[float, str]:
    m = _UNIT_RE.search(text) or re.search(r"\(rs\.?\s*(lakhs?|lacs?|crores?)\)", text, re.I)
    if not m:
        return LAKH_TO_CR, "lakhs (default)"
    word = m.group(1).lower().rstrip("s")
    return _UNIT_DIVISOR.get(word, LAKH_TO_CR), word


def _row_value(cells: list[str]) -> tuple[str, float | None] | None:
    """``(raw_label, first value after the label)`` for a table row, ``None`` if no label."""
    for i, cell in enumerate(cells):
        if len(re.findall(r"[A-Za-z]", cell)) >= 2:
            for later in cells[i + 1:]:
                if later.strip():
                    return cell, parse_num(later)
            return cell, None
    return None


# field -> ordered regexes over the cleaned label (first pattern that hits a row with a value wins)
_HTML_PATTERNS: dict[str, tuple[str, ...]] = {
    "revenue": (
        r"^total income from operations", r"^net sales\s*/\s*income from operations",
        r"^revenue from operations", r"^net sales", r"^sales\s*/\s*income from operations",
        r"^income from operations", r"^interest earned",
    ),
    "other_income": (r"^other income",),
    "total_income": (r"^total income(?! from operations)",),
    "operating_profit": (
        r"^profit.*from operations before other income",
        r"^operating profit before provisions", r"^operating profit",
    ),
    "depreciation": (r"^depreciation",),
    "finance_costs": (r"^finance costs?", r"^interest expended"),
    "pbt": (r"^profit.*before tax", r"^profit.*before.*\btax\b"),
    "tax": (r"^(?:total )?tax expense", r"^tax\b", r"^provision for tax"),
    "pat": (
        r"^net profit.*after taxes,? minority interest", r"^net profit.*for the period",
        r"^net profit.*after tax", r"^profit.*for the period", r"^profit.*after tax", r"^net profit",
    ),
    "paid_up": (r"^paid.?up equity share capital",),
    "face_value": (r"^face value",),
    "capital_adequacy": (r"^capital adequacy ratio", r"^capital adequacy"),
    "roa": (r"^return on assets",),
}


def _pick(rows: list[tuple[str, float | None]], field: str) -> float | None:
    for pattern in _HTML_PATTERNS[field]:
        rx = re.compile(pattern)
        for label, val in rows:
            if val is not None and rx.search(label):
                return val
    return None


def _parse_eps(rows: list[tuple[str, float | None]]) -> tuple[float | None, float | None]:
    """Basic / diluted EPS, preferring after-extraordinary-items over before."""
    cands: dict[tuple[str, str], float] = {}
    phase = "any"
    for label, val in rows:
        if "earnings per share" in label or re.match(r"^eps\b", label):
            phase = "after" if "after" in label else "before" if "before" in label else "any"
            if val is None:
                continue
        m = re.match(r"^(basic|diluted)\b", label)
        if not m or val is None:
            continue
        row_phase = "after" if "after" in label else "before" if "before" in label else phase
        cands.setdefault((m.group(1), row_phase), val)
    out = []
    for kind in ("basic", "diluted"):
        out.append(next((cands[(kind, p)] for p in ("after", "any", "before") if (kind, p) in cands), None))
    return out[0], out[1]


def _parse_bank_ratios(rows: list[tuple[str, float | None]]) -> tuple[float | None, float | None]:
    """``(gross_npa_pct, npa_pct_ambiguous)``: an NPA % row labelled ``Gross`` (not ``Net``) is
    gross; the filing's ``% of Gross/Net NPA`` is ambiguous and kept separately, never guessed."""
    gross = ambiguous = None
    for label, val in rows:
        if val is None or "npa" not in label and "non performing" not in label and "non-performing" not in label:
            continue
        if "%" not in label and "percent" not in label:
            continue
        if re.search(r"gross\s*/\s*net|net\s*/\s*gross", label):
            ambiguous = ambiguous if ambiguous is not None else val
        elif "gross" in label and "net" not in label:
            gross = gross if gross is not None else val
    return gross, ambiguous


def _parse_part2(rows: list[tuple[str, float | None]]) -> dict[str, float | None]:
    """Shareholding block, both layouts. Explicit labels (banks) are matched by name; the
    non-banking layout repeats ``Number of shares`` / ``Percentage of shares`` and NSE's HTML can
    list those rows out of order, so they are assigned by position (public, pledged, non-encumbered)."""
    out: dict[str, float | None] = {k: None for k in PART2_VALUES}
    nums: list[float | None] = []
    pct_promoter: list[float | None] = []
    pct_total: list[float | None] = []
    for label, val in rows:
        if label == "number of shares":
            nums.append(val)
        elif label == "percentage of shareholding" and out["public_pct"] is None:
            out["public_pct"] = val
        elif label.startswith("percentage of shares") and "total shareholding" in label:
            pct_promoter.append(val)
        elif label.startswith("percentage of shares") and "total share capital" in label:
            pct_total.append(val)
        elif label.startswith("public shareholding") and val is not None:
            if "number" in label:
                out["public_shares"] = val
            elif "%" in label or "percent" in label:
                out["public_pct"] = val
        elif "promoter" in label and ("pledged" in label or "encumbered" in label) and val is not None:
            nonenc = re.search(r"non\s*-?\s*encumbered", label) is not None
            if "number of shares" in label:
                out["promoter_shares_non_encumbered" if nonenc else "promoter_shares_pledged"] = val
            elif "total shareholding" in label:
                out["promoter_non_encumbered_pct_of_promoter" if nonenc
                    else "promoter_pledged_pct_of_promoter"] = val
            elif "total share capital" in label:
                out["promoter_non_encumbered_pct" if nonenc else "promoter_pledged_pct_of_total"] = val
    if len(nums) == 3:
        for key, val in zip(("public_shares", "promoter_shares_pledged", "promoter_shares_non_encumbered"), nums):
            if out[key] is None:
                out[key] = val
    if len(pct_promoter) == 2:
        for key, val in zip(("promoter_pledged_pct_of_promoter", "promoter_non_encumbered_pct_of_promoter"),
                            pct_promoter):
            if out[key] is None:
                out[key] = val
    if len(pct_total) == 2:
        for key, val in zip(("promoter_pledged_pct_of_total", "promoter_non_encumbered_pct"), pct_total):
            if out[key] is None:
                out[key] = val
    if out["promoter_non_encumbered_pct"] is not None:
        out["promoter_pct_of_total"] = round(
            (out["promoter_pledged_pct_of_total"] or 0.0) + out["promoter_non_encumbered_pct"], 6)
    return out


def _empty_detail(fmt: str) -> dict[str, Any]:
    keys = ("revenue", "other_income", "total_income", "operating_profit", "depreciation", "ebitda",
            "finance_costs", "pbt", "tax", "pat", "paid_up", "face_value", "eps_basic", "eps_diluted",
            "gross_npa_pct", "capital_adequacy_pct", "roa_pct", "npa_pct_ambiguous")
    return {"format": fmt, "values": {k: None for k in keys}, "part2": {k: None for k in PART2_VALUES},
            "note": ""}


def parse_results_html(html: str | bytes) -> dict[str, Any]:
    """Parse one ``financial_res_*.html`` page.

    Returns ``{'format': 'html', 'values': {...crore / per-share / pct...}, 'part2': {...},
    'note': 'unit=lakhs;layout=banking'}``; ``values`` are all ``None`` when the page holds no
    recognisable results table. Monetary lines are divided by the page's unit (lakhs -> crore);
    EPS, face value, per cent and share counts are never scaled.
    """
    text = html.decode("utf-8", "replace") if isinstance(html, bytes) else html
    parser = _TableRows()
    parser.feed(text)
    parser.close()
    divisor, unit = _unit_divisor(text)
    rows: list[tuple[str, float | None]] = []
    for cells in parser.rows:
        got = _row_value(cells)
        if got is None:
            continue
        label = _clean_label(got[0])
        if label.startswith("segment reporting") or label.startswith("segment revenue"):
            break  # segment tables repeat 'Net sales' / 'Total profit before tax': never read past here
        rows.append((label, got[1]))

    def cr(val: float | None) -> float | None:
        return None if val is None else val / divisor

    out = _empty_detail("html")
    v = out["values"]
    layout = "banking" if any(label.startswith("interest earned") for label, _ in rows) else "non-banking"
    v["revenue"] = cr(_pick(rows, "revenue"))
    v["other_income"] = cr(_pick(rows, "other_income"))
    v["total_income"] = cr(_pick(rows, "total_income"))
    if v["revenue"] is None and v["total_income"] is not None:
        v["revenue"] = v["total_income"] - (v["other_income"] or 0.0)
    if v["total_income"] is None and v["revenue"] is not None and v["other_income"] is not None:
        v["total_income"] = v["revenue"] + v["other_income"]
    v["operating_profit"] = cr(_pick(rows, "operating_profit"))
    v["depreciation"] = cr(_pick(rows, "depreciation"))
    if v["operating_profit"] is not None:
        v["ebitda"] = v["operating_profit"] + (v["depreciation"] or 0.0)
    v["finance_costs"] = cr(_pick(rows, "finance_costs"))
    v["pbt"] = cr(_pick(rows, "pbt"))
    v["tax"] = cr(_pick(rows, "tax"))
    v["pat"] = cr(_pick(rows, "pat"))
    v["paid_up"] = cr(_pick(rows, "paid_up"))
    v["face_value"] = _pick(rows, "face_value")
    v["eps_basic"], v["eps_diluted"] = _parse_eps(rows)
    v["capital_adequacy_pct"] = _pick(rows, "capital_adequacy")
    v["roa_pct"] = _pick(rows, "roa")
    v["gross_npa_pct"], v["npa_pct_ambiguous"] = _parse_bank_ratios(rows)
    out["part2"] = _parse_part2(rows)
    out["note"] = f"unit={unit};layout={layout}"
    return out


# --------------------------------------------------------------------------- #
# XBRL detail parsing
# --------------------------------------------------------------------------- #
_XBRL_MONEY: dict[str, tuple[str, ...]] = {
    "revenue": ("RevenueFromOperations", "InterestEarned"),
    "other_income": ("OtherIncome",),
    "total_income": ("TotalIncome", "Income"),
    "operating_profit": ("OperatingProfitBeforeProvisionAndContingencies",),
    "depreciation": ("DepreciationDepletionAndAmortisationExpense", "DepreciationAndAmortisationExpense"),
    "finance_costs": ("FinanceCosts", "InterestExpended"),
    "pbt": ("ProfitBeforeTax", "ProfitLossFromOrdinaryActivitiesBeforeTax"),
    "tax": ("TaxExpense",),
    "pat": (
        "ProfitLossForPeriod", "ProfitLossForThePeriod", "ProfitLossFromOrdinaryActivitiesAfterTax",
        "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates",
        "ProfitLossForPeriodFromContinuingOperations",
    ),
    "paid_up": ("PaidUpValueOfEquityShareCapital",),
}
_XBRL_PLAIN: dict[str, tuple[str, ...]] = {
    "face_value": ("FaceValueOfEquityShareCapital",),
    "eps_basic": (
        "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
        "BasicEarningsLossPerShareFromContinuingOperations",
        "BasicEarningsPerShareAfterExtraordinaryItems",
        "BasicEarningsPerShareBeforeExtraordinaryItems", "BasicEarningsPerShare",
    ),
    "eps_diluted": (
        "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
        "DilutedEarningsLossPerShareFromContinuingOperations",
        "DilutedEarningsPerShareAfterExtraordinaryItems",
        "DilutedEarningsPerShareBeforeExtraordinaryItems", "DilutedEarningsPerShare",
    ),
}
#: Bank ratio concepts are fractions in the XBRL (0.0477 = 4.77 %): scaled x100.
_XBRL_FRACTION: dict[str, tuple[str, ...]] = {
    "gross_npa_pct": ("PercentageOfGrossNpa",),
    "capital_adequacy_pct": ("CapitalAdequacyRatio", "CapitalAdequacyRatioBaselIII"),
    "roa_pct": ("ReturnOnAssets",),
}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag.rsplit(":", 1)[-1]


def _ctx_period(ctx: ET.Element) -> tuple[date | None, date | None, date | None, bool]:
    """``(start, end, instant, dimensional)`` of an XBRL ``context`` element."""
    start = end = instant = None
    dimensional = False
    for el in ctx.iter():
        name = _local(el.tag)
        if name == "startDate":
            start = parse_nse_date((el.text or "").strip())
        elif name == "endDate":
            end = parse_nse_date((el.text or "").strip())
        elif name == "instant":
            instant = parse_nse_date((el.text or "").strip())
        elif name in ("segment", "scenario", "explicitMember", "typedMember"):
            dimensional = True
    return start, end, instant, dimensional


def parse_results_xbrl(data: str | bytes, quarter_end: date) -> dict[str, Any]:
    """Parse one NSE results XBRL instance (Ind-AS, old taxonomy and banking).

    The current-quarter context is ``OneD`` (flows) / ``OneI`` (instants) by NSE's naming
    convention (they are usually not declared in the file); if absent, a declared
    non-dimensional duration ending on ``quarter_end`` and lasting 80-100 days is used.
    Monetary values are INR -> /1e7 for crore; bank ratio fractions x100. Facts under
    dimensional contexts (segments, expense breakups) are never read.
    """
    raw = data.encode("utf-8") if isinstance(data, str) else data
    root = ET.fromstring(raw)
    ctx_info: dict[str, tuple] = {}
    facts: dict[str, list[tuple[str, str]]] = {}
    for el in root.iter():
        name = _local(el.tag)
        if name == "context":
            cid = el.attrib.get("id")
            if cid:
                ctx_info[cid] = _ctx_period(el)
            continue
        ref = el.attrib.get("contextRef")
        if ref is not None and el.text is not None and not len(el):
            facts.setdefault(name, []).append((ref, el.text.strip()))

    def usable(ref: str) -> bool:
        info = ctx_info.get(ref)
        return info is None or not info[3]  # undeclared 'OneD' is the plain context

    quarter_refs = ["OneD"]
    instant_refs = ["OneI", "OneD"]
    for cid, (start, end, instant, dim) in ctx_info.items():
        if dim:
            continue
        if end == quarter_end and start is not None and 80 <= (end - start).days + 1 <= 100:
            quarter_refs.append(cid)
        if instant == quarter_end:
            instant_refs.append(cid)

    def fact(names: tuple[str, ...], refs: list[str]) -> float | None:
        for concept in names:
            have = {ref: txt for ref, txt in facts.get(concept, []) if usable(ref)}
            for ref in refs:
                if ref in have:
                    val = parse_num(have[ref])
                    if val is not None:
                        return val
        return None

    out = _empty_detail("xbrl")
    v = out["values"]
    for key, names in _XBRL_MONEY.items():
        refs = instant_refs if key == "paid_up" else quarter_refs
        val = fact(names, refs)
        v[key] = None if val is None else val / INR_TO_CR
    for key, names in _XBRL_PLAIN.items():
        v[key] = fact(names, instant_refs if key == "face_value" else quarter_refs)
    for key, names in _XBRL_FRACTION.items():
        val = fact(names, quarter_refs)
        v[key] = None if val is None else val * 100.0
    note = "unit=INR/1e7"
    if v["total_income"] is None and v["revenue"] is not None and v["other_income"] is not None:
        v["total_income"] = v["revenue"] + v["other_income"]
    if v["operating_profit"] is None and None not in (v["pbt"], v["finance_costs"]):
        # No operating-profit concept in the Ind-AS instance: derived, flagged in parse_note.
        v["operating_profit"] = v["pbt"] + v["finance_costs"] - (v["other_income"] or 0.0)
        note += ";operating_profit=derived(pbt+finance_costs-other_income)"
    if v["operating_profit"] is not None:
        v["ebitda"] = v["operating_profit"] + (v["depreciation"] or 0.0)
    out["note"] = note
    return out


# --------------------------------------------------------------------------- #
# Row building
# --------------------------------------------------------------------------- #
def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.2f}"


def build_filing_rows(
    filing: dict, detail: dict[str, Any] | None, *, symbol: str, isin: str | None,
    company_name: str | None, run_id: str, fetched_at: str,
    sectors: list[str] | None = None, list_source: str | None = None,
) -> tuple[tuple, tuple | None, tuple]:
    """One filing -> ``(quarterly_results row, results_part2_shp row | None, dated_items row)``."""
    raw = filing["raw"]
    quarter_end: date = filing["quarter_end"]
    qe = quarter_end.isoformat()
    fy_label, fiscal_q = fiscal_labels(quarter_end)
    published_at: str = filing["published_at"]
    published_date = published_at[:10]
    seq = filing["seq_number"]
    detail_format = detail["format"] if detail else "none"
    values = detail["values"] if detail else _empty_detail("none")["values"]
    src_doc = (filing["detail_url"] if detail_format == "html" else filing["xbrl_url"]) \
        or filing["detail_url"] or filing["xbrl_url"] or list_source or API_URL
    src_row = seq or f"{symbol}|{qe}|{filing['consolidated']}|{published_at}"
    isin = _clean(raw.get("isin")) or isin
    company_name = _clean(raw.get("companyName")) or company_name
    base = {
        "symbol": symbol, "isin": isin, "company_name": company_name,
        "period_from": filing["period_from"].isoformat() if filing["period_from"] else None,
        "quarter_end": qe, "fy_label": fy_label, "fiscal_quarter": fiscal_q,
        "consolidated": filing["consolidated"], "audited": filing["audited"],
        "bank_flag": _flag_bank(raw.get("bank")), "ind_as_flag": _flag_ind_as(raw.get("indAs")),
        "published_at": published_at, "published_date": published_date, "timestamp_origin": "source",
        "fetched_at": fetched_at, "seq_number": seq, "detail_format": detail_format,
        "detail_url": filing["detail_url"], "xbrl_url": filing["xbrl_url"],
        "revenue_cr": values["revenue"], "other_income_cr": values["other_income"],
        "total_income_cr": values["total_income"], "operating_profit_cr": values["operating_profit"],
        "depreciation_cr": values["depreciation"], "ebitda_cr": values["ebitda"],
        "finance_costs_cr": values["finance_costs"], "pbt_cr": values["pbt"], "tax_cr": values["tax"],
        "pat_cr": values["pat"], "paid_up_equity_cr": values["paid_up"],
        "face_value": values["face_value"], "eps_basic": values["eps_basic"],
        "eps_diluted": values["eps_diluted"], "gross_npa_pct": values["gross_npa_pct"],
        "capital_adequacy_pct": values["capital_adequacy_pct"], "roa_pct": values["roa_pct"],
        "npa_pct_ambiguous": values["npa_pct_ambiguous"],
        "parse_note": detail["note"] if detail else "no detail fetched",
        "run_id": run_id, "src_doc": src_doc, "src_row": src_row,
    }
    qr_row = tuple(base[c] for c in QR_COLUMNS)

    p2_row = None
    part2 = detail["part2"] if detail else None
    if part2 and any(v is not None for v in part2.values()):
        p2 = {**part2, "symbol": symbol, "isin": isin, "quarter_end": qe,
              "consolidated": filing["consolidated"], "seq_number": seq, "published_at": published_at,
              "published_date": published_date, "timestamp_origin": "source", "fetched_at": fetched_at,
              "run_id": run_id, "src_doc": src_doc, "src_row": src_row}
        p2_row = tuple(p2.get(c) for c in PART2_COLUMNS)

    key = f"{SOURCE_NAME}|{DOC_KIND}|{symbol}|{qe}|{filing['consolidated']}|{filing['audited']}|{seq}|{published_at}"
    content_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
    url = src_doc if src_doc != (list_source or API_URL) else f"{src_doc}#{seq or qe}"
    title = (f"Quarterly result: {symbol} {qe} ({filing['consolidated']}"
             f"{', ' + filing['audited'] if filing['audited'] else ''})")
    body = (f"{symbol} ({isin or 'no ISIN'}) {filing['consolidated'].lower()} results for the quarter "
            f"ended {qe}, filed {published_at}: revenue Rs {_fmt(values['revenue'])} cr, "
            f"PBT Rs {_fmt(values['pbt'])} cr, PAT Rs {_fmt(values['pat'])} cr, "
            f"EPS {_fmt(values['eps_basic'])} (detail: {detail_format}).")
    extra = json.dumps({
        "quarter_end": qe, "fy_label": fy_label, "fiscal_quarter": fiscal_q, "seq_number": seq,
        "consolidated": filing["consolidated"], "audited": filing["audited"],
        "detail_format": detail_format, "revenue_cr": values["revenue"], "pat_cr": values["pat"],
        "pbt_cr": values["pbt"], "eps_basic": values["eps_basic"],
    }, sort_keys=True)
    dated_row = (
        SOURCE_NAME, DOC_KIND, published_at, published_date, "source", fetched_at, url,
        filing["xbrl_url"], title, body, content_hash, json.dumps([symbol]),
        json.dumps([isin] if isin else []), json.dumps(sorted(sectors or [])), extra,
        run_id, src_doc, src_row,
    )
    return qr_row, p2_row, dated_row


def _qr_key(row: tuple) -> tuple:
    i = {c: QR_COLUMNS.index(c) for c in ("symbol", "quarter_end", "consolidated", "audited", "seq_number",
                                          "published_at")}
    return (row[i["symbol"]], row[i["quarter_end"]], row[i["consolidated"]],
            row[i["audited"]] or "", row[i["seq_number"]], row[i["published_at"]])


def _p2_key(row: tuple) -> tuple:
    i = {c: PART2_COLUMNS.index(c) for c in ("symbol", "quarter_end", "consolidated", "seq_number",
                                              "published_at")}
    return tuple(row[i[c]] for c in ("symbol", "quarter_end", "consolidated", "seq_number", "published_at"))


def _dated_key(row: tuple) -> tuple:
    return (row[0], row[6], row[10])  # (source_name, url, content_hash)


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
class FetchError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class Fetcher:
    """HTTP helper: browser-impersonating session (cookies refreshed on 401/403), retries, polite
    delay. ``http_get(url)`` replaces the network in tests: it returns parsed JSON (list/dict) or
    text/bytes for the list API, and text/bytes for detail documents."""

    def __init__(self, *, http_get: Callable[[str], Any] | None = None, session: Any = None,
                 delay: float = 0.25, retries: int = 3,
                 sleeper: Callable[[float], None] = time.sleep) -> None:
        self.http_get = http_get
        self.session = session
        self.delay = delay
        self.retries = max(1, retries)
        self.sleeper = sleeper
        self._primed = False

    def _prime(self) -> None:
        if self.session is None:
            self.session = make_session()
        self.session.get(HOMEPAGE, timeout=30)
        self._primed = True

    def _raw(self, url: str) -> Any:
        if self.http_get is not None:
            return self.http_get(url)
        if not self._primed:
            self._prime()
        resp = self.session.get(url, timeout=30)
        status = getattr(resp, "status_code", 200)
        if status in (401, 403):
            self._prime()
            resp = self.session.get(url, timeout=30)
            status = getattr(resp, "status_code", 200)
        if status != 200:
            raise FetchError(f"HTTP {status} for {url}", status)
        return resp.content

    def _get(self, url: str) -> Any:
        last: Exception | None = None
        for attempt in range(self.retries):
            try:
                data = self._raw(url)
                if self.delay > 0:
                    self.sleeper(self.delay)
                return data
            except FetchError as exc:
                last = exc
                if exc.status == 404:
                    break  # a missing document is final, not transient
            except Exception as exc:  # noqa: BLE001 - retried, then reported per symbol
                last = exc
            if attempt + 1 < self.retries:
                self.sleeper(max(self.delay, 0.5) * (attempt + 1))
        raise FetchError(f"fetch failed for {url}: {last}", getattr(last, "status", None)) from last

    def get_json(self, url: str) -> Any:
        data = self._get(url)
        if isinstance(data, (bytes, bytearray)):
            data = bytes(data).decode("utf-8", "replace")
        if isinstance(data, str):
            try:
                return json.loads(data)
            except ValueError as exc:
                raise FetchError(f"not JSON: {url}") from exc
        return data

    def get_bytes(self, url: str) -> bytes:
        data = self._get(url)
        if isinstance(data, str):
            return data.encode("utf-8")
        if isinstance(data, (bytes, bytearray)):
            return bytes(data)
        raise FetchError(f"expected a document from {url}, got {type(data).__name__}")


# --------------------------------------------------------------------------- #
# Per-symbol processing
# --------------------------------------------------------------------------- #
class SymbolResult:
    __slots__ = ("symbol", "status", "qr", "p2", "dated", "stats", "error", "status_row")

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.status = "error"
        self.qr: list[tuple] = []
        self.p2: list[tuple] = []
        self.dated: list[tuple] = []
        self.stats: dict[str, int] = {}
        self.error: str | None = None
        self.status_row: tuple = ()


def _fetch_detail(filing: dict, fetcher: Fetcher) -> dict[str, Any] | None:
    """HTML first; XBRL when the HTML link is missing, fails or yields nothing. ``None`` if neither works."""
    if filing["detail_url"]:
        try:
            parsed = parse_results_html(fetcher.get_bytes(filing["detail_url"]))
            if any(v is not None for v in parsed["values"].values()):
                return parsed
        except Exception:  # noqa: BLE001 - fall through to XBRL
            pass
    if filing["xbrl_url"]:
        try:
            parsed = parse_results_xbrl(fetcher.get_bytes(filing["xbrl_url"]), filing["quarter_end"])
            if any(v is not None for v in parsed["values"].values()):
                return parsed
        except Exception:  # noqa: BLE001 - detail stays missing, counted
            pass
    return None


def process_symbol(
    symbol: str, isin: str | None, company_name: str | None, fetcher: Fetcher, *,
    start: date, end: date, fetch_detail: bool, run_id: str,
    sectors_by_isin: dict[str, list[str]] | None = None,
    sectors_by_symbol: dict[str, list[str]] | None = None,
) -> SymbolResult:
    res = SymbolResult(symbol)
    fetched_at = utc_now_iso()
    url = list_url(symbol)
    n_ok = n_fail = 0
    try:
        api_rows = fetcher.get_json(url)
        if not isinstance(api_rows, list):
            raise FetchError(f"expected a JSON list from {url}, got {type(api_rows).__name__}")
        filings, stats = select_filings(api_rows, start, end)
        sectors: set[str] = set()
        if isin and sectors_by_isin:
            sectors.update(sectors_by_isin.get(isin.upper(), []))
        if sectors_by_symbol:
            sectors.update(sectors_by_symbol.get(symbol.upper(), []))
        for filing in filings:
            detail = _fetch_detail(filing, fetcher) if fetch_detail else None
            if fetch_detail:
                n_ok, n_fail = (n_ok + 1, n_fail) if detail else (n_ok, n_fail + 1)
            qr, p2, dated = build_filing_rows(
                filing, detail, symbol=symbol, isin=isin, company_name=company_name, run_id=run_id,
                fetched_at=fetched_at, sectors=sorted(sectors), list_source=url)
            res.qr.append(qr)
            if p2 is not None:
                res.p2.append(p2)
            res.dated.append(dated)
        res.status = "ok"
        res.stats = {**stats, "in_range": len(filings), "detail_ok": n_ok, "detail_fail": n_fail}
        skipped = stats["no_date"] + stats["not_quarter"]
        res.status_row = (symbol, "ok", stats["listed"], len(filings), skipped, n_ok, n_fail, None,
                          fetched_at, run_id, url, symbol)
    except Exception as exc:  # noqa: BLE001 - one bad symbol never stops the crawl; retried on --resume
        res.error = str(exc)[:500]
        res.qr, res.p2, res.dated = [], [], []
        res.status_row = (symbol, "error", None, None, None, None, None, res.error, fetched_at, run_id,
                          url, symbol)
    return res


# --------------------------------------------------------------------------- #
# Universe (read-only)
# --------------------------------------------------------------------------- #
def load_universe(
    master_db: str | Path | None = None, universe: str = "active_nse",
    symbols: Iterable[str] | None = None, limit: int | None = None,
) -> list[tuple[str, str | None, str | None]]:
    """``(symbol, isin, company_name)`` from ``master_companies`` via ``connect_ro`` (never written).

    ``symbols`` (explicit list) wins over ``universe`` (``active_nse``, ``nifty500_fno``, ``all``);
    a listed symbol missing from the master DB is kept with no ISIN. ``limit`` caps the result."""
    path = Path(master_db) if master_db else DEFAULT_MASTER_DB
    wanted = [s.strip().upper() for s in (symbols or []) if s and s.strip()]
    found: dict[str, tuple[str | None, str | None]] = {}
    if path.is_file():
        where = {
            "active_nse": "is_active = 1",
            "nifty500_fno": "(is_nifty500 = 1 OR is_fno_eligible = 1)",
            "all": "1 = 1",
        }.get(universe)
        if where is None:
            raise ValueError(f"unknown universe {universe!r}")
        con = connect_ro(path)
        try:
            for sym, isin, name in con.execute(
                "SELECT nse_symbol, isin, company_name FROM master_companies "
                "WHERE nse_symbol IS NOT NULL AND TRIM(nse_symbol) <> '' AND " + where
                + " ORDER BY nse_symbol"
            ).fetchall():
                found[str(sym).strip().upper()] = (isin, name)
            if wanted:
                for sym, isin, name in con.execute(
                    "SELECT nse_symbol, isin, company_name FROM master_companies "
                    "WHERE nse_symbol IS NOT NULL").fetchall():
                    found.setdefault(str(sym).strip().upper(), (isin, name))
        finally:
            con.close()
    elif not wanted:
        raise FileNotFoundError(f"master DB not found: {path}")
    names = wanted if wanted else sorted(found)
    out = [(s, *found.get(s, (None, None))) for s in dict.fromkeys(names)]
    return out[:limit] if limit else out


# --------------------------------------------------------------------------- #
# Protocol-A store: accumulator, load for --resume, atomic rebuild
# --------------------------------------------------------------------------- #
class Accumulator:
    """All rows of the run so far (plus rows reloaded on resume), keyed for dedupe. New rows win."""

    def __init__(self) -> None:
        self.qr: dict[tuple, tuple] = {}
        self.p2: dict[tuple, tuple] = {}
        self.dated: dict[tuple, tuple] = {}
        self.status: dict[str, tuple] = {}
        self.prior_runs: list[tuple] = []
        self.prior_meta: list[tuple] = []

    def add_rows(self, qr: Iterable[tuple], p2: Iterable[tuple], dated: Iterable[tuple]) -> None:
        for r in qr:
            self.qr[_qr_key(r)] = r
        for r in p2:
            self.p2[_p2_key(r)] = r
        for r in dated:
            self.dated[_dated_key(r)] = r

    def add_result(self, res: SymbolResult) -> None:
        self.add_rows(res.qr, res.p2, res.dated)
        if res.status_row:
            self.status[res.symbol] = res.status_row

    def done_symbols(self) -> set[str]:
        return {s for s, row in self.status.items() if row[1] == "ok"}

    def sorted_rows(self) -> tuple[list[tuple], list[tuple], list[tuple], list[tuple]]:
        qi = {c: QR_COLUMNS.index(c) for c in ("symbol", "quarter_end", "consolidated", "published_at", "seq_number")}
        qr = sorted(self.qr.values(), key=lambda r: tuple(r[qi[c]] for c in
                    ("symbol", "quarter_end", "consolidated", "published_at", "seq_number")))
        pi = {c: PART2_COLUMNS.index(c) for c in ("symbol", "quarter_end", "consolidated", "published_at", "seq_number")}
        p2 = sorted(self.p2.values(), key=lambda r: tuple(r[pi[c]] for c in
                    ("symbol", "quarter_end", "consolidated", "published_at", "seq_number")))
        dated = sorted(self.dated.values(), key=lambda r: (r[3], r[0], r[10]))
        status = sorted(self.status.values(), key=lambda r: r[0])
        return qr, p2, dated, status


def _load_table(con: Any, table: str, columns: tuple[str, ...]) -> list[tuple]:
    has = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if not has:
        return []
    present = {r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
    use = [c for c in columns if c in present]
    rows = con.execute(f"SELECT {', '.join(use)} FROM {table}").fetchall()
    if len(use) == len(columns):
        return [tuple(r) for r in rows]
    idx = {c: i for i, c in enumerate(use)}  # older store missing a column: pad with NULL
    return [tuple(r[idx[c]] if c in idx else None for c in columns) for r in rows]


def load_existing(out: Path) -> Accumulator:
    """Reload a finished/checkpointed store read-only (``connect_ro``) for ``--resume``."""
    acc = Accumulator()
    if not out.is_file():
        return acc
    con = connect_ro(out)
    try:
        acc.add_rows(_load_table(con, "quarterly_results", QR_COLUMNS),
                     _load_table(con, "results_part2_shp", PART2_COLUMNS),
                     _load_table(con, "dated_items", DATED_ITEMS_COLUMNS))
        for row in _load_table(con, "symbol_status", STATUS_COLUMNS):
            acc.status[row[0]] = row
        has_run = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='build_run'").fetchone()
        if has_run:
            acc.prior_runs = [tuple(r) for r in con.execute("SELECT * FROM build_run").fetchall()]
        acc.prior_meta = _load_table(
            con, "w4_build_meta", ("run_id", "script_path", "built_at", "notes", "row_count"))
    finally:
        con.close()
    return acc


def write_results_store(
    out: str | Path, acc: Accumulator, run: BuildRun, *, notes: str = "", final: bool = True,
) -> dict[str, Any]:
    """Protocol-A rebuild of the whole store from ``acc`` (fresh ``.tmp`` -> atomic ``os.replace``).

    ``final=False`` is a mid-crawl checkpoint: the run's ``build_run`` row keeps ``finished_at``
    NULL, so an interrupted crawl is visible as unfinished. Prior runs' ``build_run`` and
    ``w4_build_meta`` rows are carried over unchanged."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(out) + ".tmp")
    sidecars = [tmp, *(Path(str(tmp) + s) for s in ("-journal", "-wal", "-shm"))]
    for stale in sidecars:
        stale.unlink(missing_ok=True)
    qr_rows, p2_rows, dated_rows, status_rows = acc.sorted_rows()
    meta_notes = "; ".join(p for p in (
        notes, f"checkpoint={'final' if final else 'partial'}",
        f"symbols_ok={sum(1 for r in status_rows if r[1] == 'ok')} "
        f"symbols_error={sum(1 for r in status_rows if r[1] == 'error')}") if p)
    db = sqlite3.connect(str(tmp))
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA cache_size=-1000000")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(CREATE_QR)
        db.execute(CREATE_PART2)
        db.execute(CREATE_STATUS)
        db.execute(CREATE_DATED_ITEMS_SQL)
        db.execute(CREATE_META_SQL)
        run.write(db)  # creates build_run (W1)
        prior = [r for r in acc.prior_runs if r and r[0] != run.run_id]
        for i in range(0, len(prior), BATCH_SIZE):
            db.executemany("INSERT OR REPLACE INTO build_run VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           prior[i:i + BATCH_SIZE])
        for sql, rows in ((INSERT_QR, qr_rows), (INSERT_PART2, p2_rows),
                          (INSERT_STATUS, status_rows), (INSERT_DATED_SQL, dated_rows)):
            for i in range(0, len(rows), BATCH_SIZE):
                db.executemany(sql, rows[i:i + BATCH_SIZE])
                db.commit()
        meta = [r for r in acc.prior_meta if r[0] != run.run_id]
        meta.append((run.run_id, str(Path(__file__).resolve()), utc_now_iso(), meta_notes, len(qr_rows)))
        db.executemany(INSERT_META_SQL, meta)
        db.commit()
        # Indexes only AFTER the bulk load (Protocol A), then ANALYZE.
        db.execute("CREATE UNIQUE INDEX ux_qr_filing ON quarterly_results "
                   "(symbol, quarter_end, consolidated, audited, seq_number, published_at)")
        db.execute("CREATE INDEX idx_qr_pubdate ON quarterly_results (published_date)")
        db.execute("CREATE INDEX idx_qr_isin ON quarterly_results (isin, quarter_end)")
        db.execute("CREATE UNIQUE INDEX ux_p2_filing ON results_part2_shp "
                   "(symbol, quarter_end, consolidated, seq_number, published_at)")
        db.execute("CREATE INDEX idx_p2_pubdate ON results_part2_shp (published_date)")
        db.execute("CREATE UNIQUE INDEX ux_status_symbol ON symbol_status (symbol)")
        db.execute("CREATE UNIQUE INDEX ux_dated_items_hash_url ON dated_items (source_name, url, content_hash)")
        db.execute("CREATE INDEX idx_dated_items_pubdate ON dated_items (published_date, source_name, content_hash)")
        db.execute("CREATE INDEX idx_dated_items_origin ON dated_items (timestamp_origin, published_at)")
        db.execute("ANALYZE")
        db.commit()
        if final:
            try:
                run.finish(db, bytes_written=tmp.stat().st_size, notes=meta_notes)
            except OSError:
                run.finish(db, notes=meta_notes)
        else:
            run.notes = meta_notes
            run.write(db)
        db.commit()
        db.execute("PRAGMA journal_mode=DELETE")
    except Exception:
        db.close()
        for stale in sidecars:
            stale.unlink(missing_ok=True)
        raise
    db.close()
    os.replace(tmp, out)
    return {"run_id": run.run_id, "quarterly_results": len(qr_rows), "results_part2_shp": len(p2_rows),
            "dated_items": len(dated_rows), "symbols": len(status_rows)}


# --------------------------------------------------------------------------- #
# Crawl + CLI
# --------------------------------------------------------------------------- #
def crawl(
    universe: list[tuple[str, str | None, str | None]], *, make_fetcher: Callable[[], Fetcher],
    acc: Accumulator, run: BuildRun, out: Path, start: date, end: date, fetch_detail: bool,
    checkpoint_every: int, workers: int = 1, notes: str = "",
    sectors_by_isin: dict[str, list[str]] | None = None,
    sectors_by_symbol: dict[str, list[str]] | None = None,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Process ``universe`` in chunks of ``checkpoint_every`` symbols; rebuild the store after each
    chunk (Protocol A) so an interrupted crawl loses at most one chunk. Returns the final counts."""
    local = threading.local()

    def fetcher() -> Fetcher:
        if not hasattr(local, "fetcher"):
            local.fetcher = make_fetcher()
        return local.fetcher

    def work(item: tuple[str, str | None, str | None]) -> SymbolResult:
        sym, isin, name = item
        return process_symbol(sym, isin, name, fetcher(), start=start, end=end, fetch_detail=fetch_detail,
                              run_id=run.run_id, sectors_by_isin=sectors_by_isin,
                              sectors_by_symbol=sectors_by_symbol)

    step = max(1, checkpoint_every)
    pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
    done = errors = 0
    result: dict[str, Any] = {}
    try:
        for i in range(0, len(universe), step):
            chunk = universe[i:i + step]
            for res in (pool.map(work, chunk) if pool else map(work, chunk)):
                acc.add_result(res)
                done += 1
                errors += res.status == "error"
                if res.error:
                    log(f"  {res.symbol}: error: {res.error}")
            is_last = i + step >= len(universe)
            if not is_last:
                result = write_results_store(out, acc, run, notes=notes, final=False)
                log(f"checkpoint: {done}/{len(universe)} symbols, {result['quarterly_results']} filings")
    except KeyboardInterrupt:
        write_results_store(out, acc, run, notes=notes + "; interrupted", final=False)
        log("interrupted: checkpoint written, rerun with --resume")
        raise
    finally:
        if pool:
            pool.shutdown(wait=True, cancel_futures=True)
    result = write_results_store(out, acc, run, notes=notes, final=True)
    result.update({"processed": done, "errors": errors})
    return result


def _iso_date_arg(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {value!r}") from exc


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="results_2010_fetcher",
        description="NSE quarterly financial results backfill 2010-2020 (T-301, W4 Protocol A)")
    ap.add_argument("--start", type=_iso_date_arg, default=DEFAULT_START, help="first quarter-end (default 2010-01-01)")
    ap.add_argument("--end", type=_iso_date_arg, default=DEFAULT_END, help="last quarter-end (default 2020-12-31)")
    ap.add_argument("--out", default=DEFAULT_OUT, help=f"output store (default {DEFAULT_OUT})")
    ap.add_argument("--master-db", default=None, help="master_companies DB, read-only (default: repo equity_intelligence.db)")
    ap.add_argument("--universe", default="active_nse", choices=("active_nse", "nifty500_fno", "all"),
                    help="which master_companies symbols to crawl (default active_nse)")
    ap.add_argument("--symbols", default=None, help="comma-separated symbols; overrides --universe")
    ap.add_argument("--limit", type=int, default=None, help="crawl only the first N symbols")
    ap.add_argument("--delay", type=float, default=0.25, help="polite delay after each HTTP request (default 0.25 s)")
    ap.add_argument("--workers", type=int, default=1, help="parallel symbols, one session each (default 1)")
    ap.add_argument("--retries", type=int, default=3, help="attempts per request (default 3)")
    ap.add_argument("--checkpoint-every", type=int, default=250,
                    help="Protocol-A rebuild of the store every N symbols (default 250)")
    ap.add_argument("--skip-detail", action="store_true",
                    help="list API only: no HTML/XBRL detail fetch (financial columns stay NULL)")
    ap.add_argument("--resume", action="store_true",
                    help="reload --out read-only and skip symbols already finished ('ok')")
    ap.add_argument("--overwrite", action="store_true",
                    help="allow replacing an existing --out that is not being resumed")
    return ap


def main(argv: list[str] | None = None, *, http_get: Callable[[str], Any] | None = None,
         sleeper: Callable[[float], None] = time.sleep) -> int:
    args = _build_parser().parse_args(argv)
    out = Path(args.out)
    if args.start > args.end:
        print("results_2010_fetcher: --start is after --end", file=sys.stderr)
        return 2
    if out.is_file() and not args.resume and not args.overwrite:
        print(f"results_2010_fetcher: {out} exists; use --resume to continue it or --overwrite to replace it",
              file=sys.stderr)
        return 2
    symbols = args.symbols.split(",") if args.symbols else None
    try:
        universe = load_universe(args.master_db, args.universe, symbols, args.limit)
    except (FileNotFoundError, ValueError, sqlite3.Error) as exc:
        print(f"results_2010_fetcher: cannot read the symbol universe: {exc}", file=sys.stderr)
        return 2
    acc = load_existing(out) if args.resume else Accumulator()
    skipped = 0
    if args.resume:
        done = acc.done_symbols()
        before = len(universe)
        universe = [u for u in universe if u[0] not in done]
        skipped = before - len(universe)
    by_isin, by_symbol = load_sector_maps(args.master_db)
    run = BuildRun.start(
        method="results_2010_fetcher NSE corporates-financial-results", script=__file__,
        reason="T-301 quarterly results backfill 2010-2020",
        input_files=[out] if out.is_file() else [])
    notes = (f"window {args.start.isoformat()}..{args.end.isoformat()} from {API_URL}; "
             f"universe={'symbols' if symbols else args.universe}; detail={'no' if args.skip_detail else 'yes'}; "
             f"resumed_skipped={skipped}")
    print(f"results_2010_fetcher: run_id={run.run_id} symbols={len(universe)} (already done: {skipped}) out={out}")

    def make_fetcher() -> Fetcher:
        return Fetcher(http_get=http_get, delay=args.delay, retries=args.retries, sleeper=sleeper)

    result = crawl(
        universe, make_fetcher=make_fetcher, acc=acc, run=run, out=out, start=args.start, end=args.end,
        fetch_detail=not args.skip_detail, checkpoint_every=args.checkpoint_every, workers=args.workers,
        notes=notes, sectors_by_isin=by_isin, sectors_by_symbol=by_symbol)
    print(f"results_2010_fetcher: done run_id={result['run_id']} processed={result['processed']} "
          f"errors={result['errors']} quarterly_results={result['quarterly_results']} "
          f"results_part2_shp={result['results_part2_shp']} dated_items={result['dated_items']} out={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
