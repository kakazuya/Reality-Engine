"""W4 PIB catch-up + NSDL FPI dated-store fetcher (T-286).

Writes one Protocol-A store (``w4_store.write_dated_store``) at
``D:/RealityEngine/w4_sources/pib_nsdl_dated.db`` -- never
``equity_intelligence.db`` (whose ``pib_releases`` already holds
2021-01-01..2026-10-24; this fetcher covers 2026-10-25..present by
default, or any ``--pib-start/--pib-end`` range).

Sources:
  * PIB English Delhi releases via ``reality_engine.scripts.pib_feed``
    (``list_day`` / ``fetch_body`` / ``relevant`` / ``PAGE_URL`` /
    ``session``), one ``dated_items`` row per release, company/sector
    tagged with ``CompanySectorTagger``. Optionally also the PIB RSS
    feed (``--pib-rss``).
  * NSDL fortnightly sector flows: the selection page
    ``FPI_Fortnightly_Selection.aspx`` lists dated static reports;
    each report in range becomes one ``dated_items`` summary row
    (``nsdl_fpi_fortnight`` / ``fpi_fortnight_report``) plus structured
    rows in the ``nsdl_fpi_fortnight_flows`` side table.
  * NSDL daily FPI flows: ``Archive.aspx`` POST per month-end in range
    (or ``--daily-months N``), parsed into ``nsdl_fpi_daily_flows``
    plus one ``dated_items`` summary row per trade date
    (``nsdl_fpi_daily`` / ``fpi_daily_flow``).

Merge semantics: incremental runs reload the existing ``dated_items``
*and* both side tables read-only (``connect_ro``) and rewrite the whole
store via Protocol A, deduplicating side-table rows on their natural
keys. ``w4_store.merge_into_store`` alone would drop the side tables,
so merging is done here by combining everything and calling
``write_dated_store`` -- still zero live-DB writes.

    python -m reality_engine.ingestion.pib_nsdl_fetcher \
        --out D:/RealityEngine/w4_sources/pib_nsdl_dated.db \
        --pib-start 2026-10-25 --pib-end 2026-12-09 \
        --nsdl-start 2021-01-01 --nsdl-end 2026-12-09 \
        [--skip-pib] [--skip-nsdl-fortnight] [--skip-nsdl-daily] [--delay 0.5]
"""
from __future__ import annotations

import argparse
import calendar
import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import requests
from lxml import html as lxml_html

from reality_engine.db.readonly import connect_ro
from reality_engine.ingestion.w4_store import (
    CompanySectorTagger,
    ensure_iso_date,
    sha256_text,
    utc_now_iso,
    write_dated_store,
)
from reality_engine.scripts.pib_feed import PAGE_URL
from reality_engine.scripts.pib_feed import fetch_body as _pib_fetch_body
from reality_engine.scripts.pib_feed import list_day as _pib_list_day
from reality_engine.scripts.pib_feed import relevant as _pib_relevant
from reality_engine.scripts.pib_feed import session as _pib_session

__all__ = [
    "DEFAULT_OUT", "PIB_RSS_URL", "NSDL_BASE", "NSDL_FORTNIGHT_SELECTION_URL",
    "NSDL_DAILY_URL", "FORTNIGHT_DDL", "DAILY_DDL",
    "nsdl_session", "hidden_fields", "parse_selector_date", "month_ends_in_range",
    "build_pib_item", "fetch_pib_items", "parse_pib_rss", "fetch_pib_rss_items",
    "parse_fortnight_selection", "parse_fortnight_flows", "make_fortnight_item",
    "parse_fortnight_report", "collect_nsdl_fortnight",
    "parse_daily_html", "make_daily_items", "collect_nsdl_daily",
    "extra_tables_spec", "write_pib_nsdl_store", "run_fetch", "main",
]

DEFAULT_OUT = Path("D:/RealityEngine/w4_sources/pib_nsdl_dated.db")
PIB_RSS_URL = "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Reg=3"
NSDL_BASE = "https://www.fpi.nsdl.co.in/web/"
NSDL_FORTNIGHT_SELECTION_URL = NSDL_BASE + "Reports/FPI_Fortnightly_Selection.aspx"
NSDL_DAILY_URL = NSDL_BASE + "Reports/Archive.aspx"
NSDL_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

FORTNIGHT_DDL = """CREATE TABLE nsdl_fpi_fortnight_flows (
    report_date TEXT, sector_name TEXT, auc_equity_cr REAL, auc_total_cr REAL,
    net_equity_cr REAL, net_total_cr REAL, url TEXT, content_hash TEXT, fetched_at TEXT,
    run_id TEXT NOT NULL DEFAULT '', src_doc TEXT NOT NULL DEFAULT '',
    src_row TEXT NOT NULL DEFAULT '')"""
DAILY_DDL = """CREATE TABLE nsdl_fpi_daily_flows (
    trade_date TEXT, asset_class TEXT, route TEXT, gross_purchase_cr REAL,
    gross_sales_cr REAL, net_cr REAL, net_usd_mn REAL, usdinr REAL,
    url TEXT, fetched_at TEXT,
    run_id TEXT NOT NULL DEFAULT '', src_doc TEXT NOT NULL DEFAULT '',
    src_row TEXT NOT NULL DEFAULT '')"""

FORTNIGHT_KEY = ("report_date", "sector_name")
DAILY_KEY = ("trade_date", "asset_class", "route")


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def _now(fetched_at: str | None) -> str:
    return fetched_at or utc_now_iso()


def _num(value) -> float | None:
    """'1,234.5' / '(20.0)' / 'Rs. 83.10' / '-' -> float or None."""
    if value is None:
        return None
    s = str(value).strip().replace(",", "").replace("Rs.", "").replace("Rs", "").strip()
    if s in ("", "-", "--", "NA", "N/A", "Nil", "nil"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1].strip()
    s = s.replace("%", "").strip()
    try:
        out = float(s)
    except ValueError:
        return None
    return -out if neg else out


_DATE_FORMATS = (
    "%d-%b-%Y", "%d-%b-%y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d",
    "%b %d, %Y", "%B %d, %Y", "%d-%m-%Y", "%Y/%m/%d",
)


def parse_selector_date(label: str | None) -> str | None:
    """'NOV 30, 2026' / 'Nov 30, 2026' / '30-Nov-2026' -> '2026-11-30'."""
    if not label:
        return None
    s = re.sub(r"\s+", " ", str(label)).strip().strip(",")
    iso = ensure_iso_date(s)
    if iso:
        return iso
    for fmt in _DATE_FORMATS:
        for cand in (s, s.title(), s.upper()):
            try:
                return datetime.strptime(cand, fmt).date().isoformat()
            except ValueError:
                continue
    m = re.search(r"(\d{1,2})[- ]([A-Za-z]{3,9})[- ](\d{4})", s)
    if m:
        try:
            return datetime.strptime(
                f"{m.group(1)} {m.group(2)[:3].title()} {m.group(3)}", "%d %b %Y"
            ).date().isoformat()
        except ValueError:
            return None
    return None


def _parse_any_date(value) -> str | None:
    iso = ensure_iso_date(value)
    if iso:
        return iso
    return parse_selector_date(value)


def _cells(row) -> list[str]:
    """Cell texts of a <tr>, colspan-expanded (one entry per column)."""
    out: list[str] = []
    for cell in row.xpath("./th|./td"):
        text = re.sub(r"\s+", " ", cell.text_content()).strip()
        try:
            span = max(int(cell.get("colspan") or 1), 1)
        except ValueError:
            span = 1
        out.extend([text] * span)
    return out


def _table_grid(table) -> list[list[str]]:
    """Rows of a <table> with both rowspan and colspan expanded into full columns."""
    grid: list[list[str]] = []
    occupied: dict[tuple[int, int], str] = {}
    for r_idx, tr in enumerate(table.xpath(".//tr")):
        row: list[str] = []
        c_idx = 0
        for cell in tr.xpath("./th|./td"):
            while (r_idx, c_idx) in occupied:
                row.append(occupied.pop((r_idx, c_idx)))
                c_idx += 1
            text = re.sub(r"\s+", " ", cell.text_content()).strip()
            try:
                rspan = max(int(cell.get("rowspan") or 1), 1)
            except ValueError:
                rspan = 1
            try:
                cspan = max(int(cell.get("colspan") or 1), 1)
            except ValueError:
                cspan = 1
            for dr in range(rspan):
                for dc in range(cspan):
                    if dr == 0:
                        row.append(text)
                    else:
                        occupied[(r_idx + dr, c_idx + dc)] = text
            c_idx += cspan
        while (r_idx, c_idx) in occupied:
            row.append(occupied.pop((r_idx, c_idx)))
            c_idx += 1
        if row:
            grid.append(row)
    return grid


def _tables_grid(html_text: str) -> list[list[list[str]]]:
    if not html_text:
        return []
    try:
        doc = lxml_html.fromstring(html_text)
    except Exception:  # noqa: BLE001
        return []
    return [_table_grid(t) for t in doc.xpath("//table")]


def _tables(html_text: str):
    if not html_text:
        return []
    try:
        doc = lxml_html.fromstring(html_text)
    except Exception:  # noqa: BLE001 - malformed page: no tables, no rows
        return []
    return [[_cells(r) for r in t.xpath(".//tr")] for t in doc.xpath("//table")]


def month_ends_in_range(start: date, end: date) -> list[date]:
    """Last day of each month intersecting [start, end], capped at end."""
    out, cur = [], date(start.year, start.month, 1)
    while cur <= end:
        last = date(cur.year, cur.month, calendar.monthrange(cur.year, cur.month)[1])
        out.append(min(last, end))
        cur = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
    return out


def hidden_fields(html_text: str) -> dict[str, str]:
    """ASP.NET hidden inputs (any attribute order / quote style)."""
    out: dict[str, str] = {}
    if not html_text:
        return out
    for tag in re.findall(r"<input\b[^>]*>", html_text, re.I):
        flat = {k.lower(): (dq or sq) for k, dq, sq in re.findall(
            r"""([A-Za-z_][\w:$-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""", tag)}
        name = flat.get("name", "")
        if name and flat.get("type", "").lower() == "hidden":
            out[name] = flat.get("value", "")
    return out


# --------------------------------------------------------------------------
# PIB
# --------------------------------------------------------------------------

def build_pib_item(prid, ministry, title, release_date, posted_at, body,
                   *, tagger: CompanySectorTagger | None = None,
                   fetched_at: str | None = None) -> dict:
    """One ``dated_items`` dict for a PIB release (source timestamp)."""
    release_date = ensure_iso_date(release_date) or _parse_any_date(posted_at)
    published_at = (str(posted_at).strip() if posted_at else None) or (
        f"{release_date}T00:00:00Z" if release_date else None)
    tag_text = f"{title or ''}\n{body or ''}"
    symbols, isins, sectors = tagger.tag(tag_text) if tagger else ([], [], [])
    return {
        "source_name": "pib",
        "doc_kind": "press_release",
        "published_at": published_at,
        "published_date": release_date,
        "timestamp_origin": "source",
        "fetched_at": _now(fetched_at),
        "url": PAGE_URL.format(prid=prid),
        "title": title or "",
        "body": body or None,
        "symbols_json": symbols,
        "isins_json": isins,
        "sectors_json": sectors,
        "extra_json": {"prid": int(prid) if str(prid).isdigit() else prid,
                       "ministry": ministry, "release_date": release_date},
    }


def _release_fields(release) -> tuple:
    """(prid, ministry, title) from a tuple or a dict release."""
    if isinstance(release, dict):
        return (release.get("prid"), release.get("ministry"), release.get("title", ""))
    release = tuple(release)
    return (release[0], release[1] if len(release) > 1 else None,
            release[2] if len(release) > 2 else "")


def fetch_pib_items(start: date, end: date, *, session=None, tagger=None,
                    delay: float = 0.0, sleeper=time.sleep,
                    list_day_fn=None, fetch_body_fn=None, relevant_fn=None,
                    fetched_at: str | None = None) -> list[dict]:
    """PIB items for [start, end]. Hooks are injectable for zero-network tests:
    ``list_day_fn(session, day) -> [(prid, ministry, title)]`` and
    ``fetch_body_fn(session, prid) -> (posted_at, body)`` (pib_feed defaults).
    Bodies are fetched only for ``relevant_fn(ministry, title)`` releases;
    every listed release still becomes a row (title-only when irrelevant)."""
    session = session if session is not None else _pib_session()
    list_day_fn = list_day_fn or _pib_list_day
    fetch_body_fn = fetch_body_fn or _pib_fetch_body
    relevant_fn = relevant_fn or _pib_relevant
    fetched = _now(fetched_at)
    items, day = [], start
    while day <= end:
        for release in list_day_fn(session, day) or []:
            prid, ministry, title = _release_fields(release)
            if prid is None:
                continue
            posted_at, body = None, None
            if relevant_fn(ministry, title):
                try:
                    posted_at, body = fetch_body_fn(session, prid)
                except Exception:  # noqa: BLE001 - one bad page must not kill the catch-up
                    posted_at, body = None, None
                if delay:
                    sleeper(delay)
            items.append(build_pib_item(prid, ministry, title, day.isoformat(),
                                        posted_at, body, tagger=tagger,
                                        fetched_at=fetched))
        if delay:
            sleeper(delay)
        day += timedelta(days=1)
    return items


def parse_pib_rss(html_text: str, *, start: date | None = None,
                  end: date | None = None) -> list[dict]:
    """PIB RSS (RssMain.aspx?ModId=6&Lang=1&Reg=3) -> partial release dicts."""
    out: list[dict] = []
    if not html_text:
        return out
    try:
        root = ET.fromstring(html_text)
    except ET.ParseError:
        return out
    for node in root.iter("item"):
        def txt(tag: str) -> str:
            el = node.find(tag)
            return (el.text or "").strip() if el is not None else ""
        url = txt("link")
        m = re.search(r"PRID=(\d+)", url, re.I)
        when = None
        raw_date = txt("pubDate") or txt("date")
        if raw_date:
            try:
                when = parsedate_to_datetime(raw_date)
            except (TypeError, ValueError):
                when = None
        pub_date = when.date().isoformat() if when else _parse_any_date(raw_date)
        pub_at = when.strftime("%Y-%m-%dT%H:%M") if when else (
            f"{pub_date}T00:00:00Z" if pub_date else None)
        if pub_date and start and end:
            d = date.fromisoformat(pub_date)
            if d < start or d > end:
                continue
        out.append({
            "prid": int(m.group(1)) if m else None,
            "ministry": txt("ministry") or None,
            "title": txt("title"),
            "url": url,
            "published_at": pub_at,
            "published_date": pub_date,
            "body": txt("description") or None,
        })
    return out


def fetch_pib_rss_items(start: date, end: date, *, session=None, tagger=None,
                        fetched_at: str | None = None) -> list[dict]:
    """Optional PIB RSS top-up (titles + descriptions, no body pages)."""
    session = session if session is not None else _pib_session()
    resp = session.get(PIB_RSS_URL, timeout=60)
    text = resp.text if hasattr(resp, "text") else str(resp)
    items = []
    for rel in parse_pib_rss(text, start=start, end=end):
        item = build_pib_item(rel["prid"] or rel["url"], rel["ministry"], rel["title"],
                              rel["published_date"], rel["published_at"], rel["body"],
                              tagger=tagger, fetched_at=fetched_at)
        if rel["url"]:
            item["url"] = rel["url"]
        items.append(item)
    return items


# --------------------------------------------------------------------------
# NSDL fortnightly sector flows
# --------------------------------------------------------------------------

def nsdl_session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = NSDL_UA
    return s


def _absolute_nsdl(path: str) -> str:
    if path.startswith(("http://", "https://")):
        return path
    return NSDL_BASE + (path[2:] if path.startswith("~/") else path.lstrip("/"))


_OPTION_RE = re.compile(
    r"""<option\b[^>]*\bvalue\s*=\s*["'](?P<path>~/StaticReports/[^"']+)["'][^>]*>(?P<label>[^<]*)""",
    re.I)


def parse_fortnight_selection(html_text: str,
                              start: date | None = None,
                              end: date | None = None) -> list[dict]:
    """Selection page -> [{report_date, label, path, url}] in [start, end]."""
    out = []
    for m in _OPTION_RE.finditer(html_text or ""):
        path, label = m.group("path"), re.sub(r"\s+", " ", m.group("label")).strip()
        report_date = parse_selector_date(label)
        if not report_date:
            fname = path.rsplit("/", 1)[-1]
            mm = re.search(r"([A-Za-z]{3})(\d{1,2})(\d{4})", fname)
            if mm:
                report_date = parse_selector_date(
                    f"{mm.group(2)} {mm.group(1)} {mm.group(3)}")
        if not report_date:
            continue
        d = date.fromisoformat(report_date)
        if start and d < start:
            continue
        if end and d > end:
            continue
        out.append({"report_date": report_date, "label": label,
                    "path": path, "url": _absolute_nsdl(path)})
    out.sort(key=lambda r: r["report_date"])
    return out


def _header_norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).strip()


def _map_fortnight_columns(headers: list[str]) -> dict[str, int]:
    """Header-label -> column index for auc/net equity+total (multi-row safe)."""
    norm = [_header_norm(h) for h in headers]
    mapping: dict[str, int] = {}

    def find(*needles_all, exclude=()):
        for i, h in enumerate(norm):
            if all(n in h for n in needles_all) and not any(x in h for x in exclude):
                return i
        return None

    sector = find("sector") or find("industry")
    mapping["sector_name"] = sector if sector is not None else 0
    mapping["auc_equity_cr"] = find("auc", "equity")
    mapping["auc_total_cr"] = find("auc", "total")
    net_eq = find("net", "equity")
    if net_eq is None:
        net_eq = find("investment", "equity", exclude=("auc",))
    net_tot = find("net", "total")
    if net_tot is None:
        net_tot = find("investment", "total", exclude=("auc",))
    mapping["net_equity_cr"] = net_eq
    mapping["net_total_cr"] = net_tot
    return {k: v for k, v in mapping.items() if v is not None}


def _is_numberish(text: str) -> bool:
    return _num(text) is not None


def _fortnight_table_flows(rows: list[list[str]], report_date: str, url: str,
                           content_hash: str, fetched_at: str) -> list[dict]:
    headers: list[str] = []
    flows: list[dict] = []
    mapping: dict[str, int] | None = None
    for cells in rows:
        if not cells or not any(cells):
            continue
        n_numeric = sum(1 for c in cells[1:] if _is_numberish(c))
        first = _header_norm(cells[0])
        is_title = len(cells) >= 2 and len(set(cells)) == 1 and bool(cells[0]) and (
            "fortnight" in first or "sector wise" in first or "sector-wise" in first
            or "as on" in first or "investment data" in first)
        looks_header = any(k in " ".join(_header_norm(c) for c in cells)
                           for k in ("sector", "auc", "net investment", "net fpi"))
        looks_data = (n_numeric >= 2 and cells[0].strip()
                      and first not in ("sector", "total", "grand total")
                      and not looks_header)
        if is_title:
            continue
        if looks_data and mapping is None:
            if headers:
                mapping = _map_fortnight_columns(headers)
            if not mapping or len(mapping) < 3:
                # Positional fallbacks by column count (2021-2026 variants).
                n = len(cells)
                if n >= 7:
                    mapping = {"sector_name": 0, "auc_equity_cr": 1, "auc_total_cr": 3,
                               "net_equity_cr": 4, "net_total_cr": 6}
                elif n == 5:
                    mapping = {"sector_name": 0, "auc_equity_cr": 1, "auc_total_cr": 2,
                               "net_equity_cr": 3, "net_total_cr": 4}
                elif n == 4:
                    mapping = {"sector_name": 0, "auc_equity_cr": 1,
                               "net_equity_cr": 2, "net_total_cr": 3}
                else:
                    mapping = {"sector_name": 0}
        if looks_header and not looks_data:
            # Accumulate (possibly multi-row) headers column by column.
            if len(cells) > len(headers):
                headers.extend([""] * (len(cells) - len(headers)))
            for i, c in enumerate(cells):
                if c:
                    headers[i] = f"{headers[i]} {c}".strip() if headers[i] else c
            continue
        if not looks_data or mapping is None:
            continue
        sector = cells[mapping.get("sector_name", 0)].strip() if len(cells) > mapping.get("sector_name", 0) else ""
        if not sector or _header_norm(sector) in ("total", "grand total", "sector"):
            continue

        def val(field: str):
            idx = mapping.get(field) if mapping else None
            return _num(cells[idx]) if idx is not None and idx < len(cells) else None

        flows.append({
            "report_date": report_date,
            "sector_name": sector,
            "auc_equity_cr": val("auc_equity_cr"),
            "auc_total_cr": val("auc_total_cr"),
            "net_equity_cr": val("net_equity_cr"),
            "net_total_cr": val("net_total_cr"),
            "url": url,
            "content_hash": content_hash,
            "fetched_at": fetched_at,
        })
    return flows


def parse_fortnight_flows(html_text: str, report_date: str, url: str = "",
                          fetched_at: str | None = None) -> list[dict]:
    """Fortnightly report HTML -> structured ``nsdl_fpi_fortnight_flows`` rows.

    Header labels are detected per column (single-row and two-row spanned
    headers), so 2021-style and 2026-style tables both parse; the Total row
    is dropped (``net_total_cr`` already carries the aggregate)."""
    fetched = _now(fetched_at)
    content_hash = sha256_text(html_text or "")
    best: list[dict] = []
    for rows in _tables(html_text):
        flows = _fortnight_table_flows(rows, report_date, url, content_hash, fetched)
        if len(flows) > len(best):
            best = flows
    best.sort(key=lambda r: r["sector_name"])
    return best


def make_fortnight_item(flows: list[dict], report_date: str, url: str, *,
                        html_text: str = "", tagger: CompanySectorTagger | None = None,
                        fetched_at: str | None = None) -> dict:
    """``dated_items`` summary row for one fortnightly report."""
    fetched = _now(fetched_at)
    ranked = sorted(flows, key=lambda r: (r.get("net_total_cr") is None,
                                          -(r.get("net_total_cr") or 0.0)))
    inflows = [r for r in ranked if (r.get("net_total_cr") or 0) > 0][:5]
    outflows = sorted(flows, key=lambda r: (r.get("net_total_cr") is None,
                                            r.get("net_total_cr") or 0.0))
    outflows = [r for r in outflows if (r.get("net_total_cr") or 0) < 0][:5]
    by_abs = sorted(flows, key=lambda r: -(abs(r.get("net_total_cr") or 0.0)))[:10]
    top_sectors = [r["sector_name"] for r in by_abs]

    def line(r: dict) -> str:
        return (f"{r['sector_name']}: net total Rs {r.get('net_total_cr')} cr "
                f"(equity Rs {r.get('net_equity_cr')} cr, AUC equity Rs "
                f"{r.get('auc_equity_cr')} cr)")

    body = (f"NSDL fortnightly FPI sector flows as of {report_date}. "
            f"Top inflows: " + "; ".join(line(r) for r in inflows)
            + ". Top outflows: " + "; ".join(line(r) for r in outflows))
    symbols, isins, sectors = tagger.tag(body) if tagger else ([], [], [])
    return {
        "source_name": "nsdl_fpi_fortnight",
        "doc_kind": "fpi_fortnight_report",
        "published_at": f"{report_date}T00:00:00Z",
        "published_date": report_date,
        "timestamp_origin": "source",
        "fetched_at": fetched,
        "url": url,
        "title": f"NSDL FPI fortnightly sector flows {report_date}",
        "body": body,
        "content_hash": sha256_text(html_text) if html_text else sha256_text(body),
        "symbols_json": symbols,
        "isins_json": isins,
        "sectors_json": sectors or top_sectors,
        "extra_json": {"report_date": report_date, "n_sectors": len(flows),
                       "top_sectors": top_sectors,
                       "top_inflows": [r["sector_name"] for r in inflows],
                       "top_outflows": [r["sector_name"] for r in outflows]},
    }


def parse_fortnight_report(html_text: str, report_date: str, url: str = "", *,
                           tagger: CompanySectorTagger | None = None,
                           fetched_at: str | None = None) -> tuple[dict, list[dict]]:
    """(dated_item, flows) for one fortnightly report page."""
    flows = parse_fortnight_flows(html_text, report_date, url, fetched_at=fetched_at)
    item = make_fortnight_item(flows, report_date, url, html_text=html_text,
                               tagger=tagger, fetched_at=fetched_at)
    return item, flows


def collect_nsdl_fortnight(start: date, end: date, *, session=None, tagger=None,
                           delay: float = 0.0, sleeper=time.sleep,
                           fetched_at: str | None = None) -> tuple[list[dict], list[dict]]:
    """Fetch every fortnightly report in [start, end] -> (items, flows)."""
    session = session if session is not None else nsdl_session()
    fetched = _now(fetched_at)
    resp = session.get(NSDL_FORTNIGHT_SELECTION_URL, timeout=90)
    listing = resp.text if hasattr(resp, "text") else str(resp)
    items: list[dict] = []
    all_flows: list[dict] = []
    for entry in parse_fortnight_selection(listing, start, end):
        try:
            r = session.get(entry["url"], timeout=120,
                            headers={"Referer": NSDL_FORTNIGHT_SELECTION_URL})
            page = r.text if hasattr(r, "text") else str(r)
        except Exception:  # noqa: BLE001 - skip a dead report, keep the rest
            continue
        if delay:
            sleeper(delay)
        if not page or len(page) < 200:
            continue
        item, flows = parse_fortnight_report(page, entry["report_date"], entry["url"],
                                             tagger=tagger, fetched_at=fetched)
        items.append(item)
        all_flows.extend(flows)
    return items, all_flows


# --------------------------------------------------------------------------
# NSDL daily flows
# --------------------------------------------------------------------------

def _is_cash_daily_table(rows: list[list[str]]) -> bool:
    """Identify the NSDL cash FPI daily table by header, excluding derivatives tables."""
    head = " ".join(" ".join(r) for r in rows[:5]).lower()
    if "index futures" in head or "stock futures" in head or "no. of contracts" in head:
        return False
    if "investment route" in head and ("gross purchase" in head or "net investment" in head):
        return True
    return False


def parse_daily_html(html_text: str, url: str = NSDL_DAILY_URL,
                     fetched_at: str | None = None) -> list[dict]:
    """Archive.aspx result HTML -> ``nsdl_fpi_daily_flows`` rows.

    Mirrors ``load_market_raw.parse_nsdl_daily``: 8 columns
    (date, asset_class, route, gross purchase, gross sales, net Rs cr,
    net USD mn, USDINR) with rowspan/colspan expanded and cash table selected
    by header ('Investment Route' / 'Gross Purchases') rather than row count."""
    fetched = _now(fetched_at)
    all_tables = [t for t in _tables_grid(html_text) if max((len(r) for r in t), default=0) >= 6]
    cash_tables = [t for t in all_tables if _is_cash_daily_table(t)]
    candidates = cash_tables or [
        t for t in all_tables
        if max((len(r) for r in t), default=0) >= 8
        and "index futures" not in " ".join(" ".join(r) for r in t[:10]).lower()
    ]
    rows_out: list[dict] = []
    for rows in candidates:
        cur_date: str | None = None
        cur_asset = ""
        table_rows: list[dict] = []
        for cells in rows:
            if len(cells) >= 8:
                d_raw, asset, route = cells[0], cells[1], cells[2]
                nums = cells[3:8]
            elif len(cells) >= 6:  # fixture/unspanned fallback: route..usdinr only
                d_raw, asset, route = "", "", cells[-6]
                nums = cells[-5:]
            else:
                continue
            d_str = str(d_raw).strip()
            parsed = _parse_any_date(d_str) if d_str[:2].isdigit() else None
            if parsed:
                cur_date = parsed
            elif d_str:
                # Non-date section label (e.g. 'Total for November', 'Total for 2026'):
                # reset cur_date so cumulative summary sections never forward-fill into the last date.
                cur_date = None
                cur_asset = ""
                continue
            asset_s = str(asset).strip()
            if asset_s and asset_s != str(route).strip():
                cur_asset = asset_s
            route_s = str(route).strip()
            if not cur_date or not route_s or route_s.lower() == "investment route":
                continue
            if sum(1 for n in nums if _num(n) is not None) < 2:
                continue
            # Skip subheader/date-echo rows where route is purely numeric (derivatives artifact).
            if _num(route_s) is not None:
                continue
            table_rows.append({
                "trade_date": cur_date,
                "asset_class": cur_asset,
                "route": route_s,
                "gross_purchase_cr": _num(nums[0]) if len(nums) > 0 else None,
                "gross_sales_cr": _num(nums[1]) if len(nums) > 1 else None,
                "net_cr": _num(nums[2]) if len(nums) > 2 else None,
                "net_usd_mn": _num(nums[3]) if len(nums) > 3 else None,
                "usdinr": _num(nums[4]) if len(nums) > 4 else None,
                "url": url,
                "fetched_at": fetched,
            })
        if table_rows:
            rows_out = table_rows
            break
    rows_out.sort(key=lambda r: (r["trade_date"], r["asset_class"], r["route"]))
    return rows_out


def make_daily_items(flows: list[dict], *, tagger: CompanySectorTagger | None = None,
                     fetched_at: str | None = None) -> list[dict]:
    """One ``dated_items`` summary row per trade date in ``flows``."""
    fetched = _now(fetched_at)
    by_date: dict[str, list[dict]] = {}
    for row in flows:
        by_date.setdefault(row["trade_date"], []).append(row)
    items = []
    for trade_date in sorted(by_date):
        day_rows = by_date[trade_date]
        total_rows = [r for r in day_rows if str(r.get("route", "")).strip().lower() == "total"]
        basis = total_rows or day_rows
        net_total = sum(r.get("net_cr") or 0.0 for r in basis)
        lines = [f"{r['asset_class']} / {r['route']}: net Rs {r.get('net_cr')} cr "
                 f"(USD mn {r.get('net_usd_mn')})" for r in day_rows]
        body = f"NSDL daily FPI flows {trade_date}: net Rs {net_total:.2f} cr. " + "; ".join(lines)
        symbols, isins, sectors = tagger.tag(body) if tagger else ([], [], [])
        items.append({
            "source_name": "nsdl_fpi_daily",
            "doc_kind": "fpi_daily_flow",
            "published_at": f"{trade_date}T00:00:00Z",
            "published_date": trade_date,
            "timestamp_origin": "source",
            "fetched_at": fetched,
            "url": f"{NSDL_DAILY_URL}?date={trade_date}",
            "title": f"NSDL FPI daily flows {trade_date}",
            "body": body,
            "symbols_json": symbols,
            "isins_json": isins,
            "sectors_json": sectors,
            "extra_json": {"trade_date": trade_date, "n_rows": len(day_rows),
                           "net_cr": round(net_total, 2)},
        })
    return items


def _daily_start_for_months(end: date, months: int) -> date:
    total = (end.year * 12 + end.month - 1) - (max(months, 1) - 1)
    return date(total // 12, total % 12 + 1, 1)


def collect_nsdl_daily(start: date, end: date, *, session=None, tagger=None,
                       delay: float = 0.0, sleeper=time.sleep,
                       daily_months: int | None = None,
                       fetched_at: str | None = None
                       ) -> tuple[list[dict], list[dict]]:
    """Fetch daily flows per month-end in range -> (items, flows).

    ``daily_months=N`` (catch-up shortcut) re-anchors the range to the
    last N month-ends up to ``end``. Form fields mirror
    ``fetch_nsdl_raw.fetch_daily``: fresh hidden fields per request,
    ``txtDate``/``hdnDate`` as ``DD-Mon-YYYY``, ``__EVENTTARGET=btnSubmit1``."""
    if daily_months:
        start = _daily_start_for_months(end, daily_months)
    session = session if session is not None else nsdl_session()
    fetched = _now(fetched_at)
    flows: list[dict] = []
    for month_end in month_ends_in_range(start, end):
        label = month_end.strftime("%d-%b-%Y")
        try:
            get_resp = session.get(NSDL_DAILY_URL, timeout=60)
            form = hidden_fields(get_resp.text if hasattr(get_resp, "text") else str(get_resp))
            form.update({"txtDate": label, "hdnDate": label,
                         "__EVENTTARGET": "btnSubmit1"})
            post_resp = session.post(NSDL_DAILY_URL, data=form, timeout=90,
                                     headers={"Referer": NSDL_DAILY_URL})
            page = post_resp.text if hasattr(post_resp, "text") else str(post_resp)
        except Exception:  # noqa: BLE001 - skip a dead month, keep the rest
            continue
        if delay:
            sleeper(delay)
        if "Investment Route" not in page:
            continue
        flows.extend(parse_daily_html(page, NSDL_DAILY_URL, fetched_at=fetched))
    flows = [f for f in flows if start <= date.fromisoformat(f["trade_date"]) <= end]
    return make_daily_items(flows, tagger=tagger, fetched_at=fetched), flows


# --------------------------------------------------------------------------
# store write (Protocol A, merge preserves side tables)
# --------------------------------------------------------------------------

def extra_tables_spec(fortnight_rows: list[dict] | None = None,
                      daily_rows: list[dict] | None = None) -> dict:
    return {
        "nsdl_fpi_fortnight_flows": {"ddl": FORTNIGHT_DDL, "rows": list(fortnight_rows or [])},
        "nsdl_fpi_daily_flows": {"ddl": DAILY_DDL, "rows": list(daily_rows or [])},
    }


def _dedupe(rows: list[dict], key_fields: tuple[str, ...]) -> list[dict]:
    seen: dict[tuple, dict] = {}
    for row in rows:
        key = tuple(row.get(f) for f in key_fields)
        seen.setdefault(key, row)  # first occurrence wins (existing rows pass first)
    return list(seen.values())


def _read_existing(db_path: Path) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """(dated_items, fortnight, daily, prior build_run rows) read-only.

    Legacy stores without ``build_run`` or without the side-table audit
    columns simply yield [] / rows lacking those keys; stamping at write
    time fills the gaps."""
    if not db_path.is_file():
        return [], [], [], []
    items: list[dict] = []
    priors: list[dict] = []
    extras: dict[str, list[dict]] = {"nsdl_fpi_fortnight_flows": [], "nsdl_fpi_daily_flows": []}
    con = connect_ro(db_path)
    try:
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "dated_items" in tables:
            cols = [r[1] for r in con.execute("PRAGMA table_info(dated_items)").fetchall()]
            col_sql = ", ".join(f'"{c}"' for c in cols)
            items = [dict(zip(cols, r))
                     for r in con.execute(f"SELECT {col_sql} FROM dated_items").fetchall()]
        for table in extras:
            if table in tables:
                cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()]
                col_sql = ", ".join(f'"{c}"' for c in cols)
                extras[table] = [dict(zip(cols, r))
                                for r in con.execute(f"SELECT {col_sql} FROM {table}").fetchall()]
        if "build_run" in tables:
            cols = [r[1] for r in con.execute("PRAGMA table_info(build_run)").fetchall()]
            col_sql = ", ".join(f'"{c}"' for c in cols)
            priors = [dict(zip(cols, r))
                      for r in con.execute(f"SELECT {col_sql} FROM build_run").fetchall()]
    finally:
        con.close()
    return items, extras["nsdl_fpi_fortnight_flows"], extras["nsdl_fpi_daily_flows"], priors


def _stamp_fortnight(row: dict, run_id: str) -> dict:
    """W1 audit trail for one fortnight row; existing values win on merge."""
    out = dict(row)
    out["run_id"] = str(out.get("run_id") or run_id or "").strip()
    out["src_doc"] = str(out.get("src_doc") or out.get("url") or "").strip()
    out["src_row"] = str(
        out.get("src_row")
        or f"{out.get('report_date') or ''}|{out.get('sector_name') or ''}").strip()
    return out


def _stamp_daily(row: dict, run_id: str) -> dict:
    """W1 audit trail for one daily row; existing values win on merge."""
    out = dict(row)
    out["run_id"] = str(out.get("run_id") or run_id or "").strip()
    out["src_doc"] = str(out.get("src_doc") or out.get("url") or "").strip()
    out["src_row"] = str(
        out.get("src_row")
        or f"{out.get('trade_date') or ''}|{out.get('asset_class') or ''}|{out.get('route') or ''}").strip()
    return out


def write_pib_nsdl_store(out_path, items, fortnight_rows=None, daily_rows=None, *,
                         merge: bool = True, run_id: str | None = None,
                         notes: str = "") -> Path:
    """Write/merge the dated store via Protocol A (``write_dated_store``).

    With ``merge=True`` (default) and an existing store, existing
    ``dated_items`` and both side tables are reloaded read-only and
    combined with the new rows before the clean rebuild, so prior
    structured rows survive and natural-key duplicates collapse.
    (``w4_store.merge_into_store`` cannot be used directly: it rebuilds
    without carrying ``extra_tables``.)"""
    out_path = Path(out_path)
    resolved_run_id = run_id or f"pib-nsdl-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    new_fort = _dedupe(list(fortnight_rows or []), FORTNIGHT_KEY)
    new_daily = _dedupe(list(daily_rows or []), DAILY_KEY)
    prior_runs: list[dict] = []
    if merge and out_path.is_file():
        old_items, old_fort, old_daily, prior_runs = _read_existing(out_path)
        combined_items = old_items + list(items or [])
        combined_fort = _dedupe(old_fort + new_fort, FORTNIGHT_KEY)
        combined_daily = _dedupe(old_daily + new_daily, DAILY_KEY)
        notes = (f"{notes} [merge: {len(old_items)} existing dated_items, "
                 f"{len(old_fort)} fortnight + {len(old_daily)} daily side rows "
                 f"reloaded via protocol-A rebuild]").strip()
    else:
        combined_items = list(items or [])
        combined_fort, combined_daily = new_fort, new_daily
    # Stamp the W1 audit trail after dedupe (existing rows pass first, so
    # their non-empty values are preserved); legacy rows lacking the keys
    # get the current run_id plus derived src_doc/src_row.
    combined_fort = [_stamp_fortnight(r, resolved_run_id) for r in combined_fort]
    combined_daily = [_stamp_daily(r, resolved_run_id) for r in combined_daily]
    combined_fort.sort(key=lambda r: (r.get("report_date") or "", r.get("sector_name") or ""))
    combined_daily.sort(key=lambda r: (r.get("trade_date") or "",
                                       r.get("asset_class") or "", r.get("route") or ""))
    write_dated_store(
        out_path, combined_items,
        run_id=resolved_run_id,
        script_path="reality_engine/ingestion/pib_nsdl_fetcher.py",
        notes=notes,
        extra_tables=extra_tables_spec(combined_fort, combined_daily),
        _prior_build_runs=prior_runs,
    )
    return out_path


# --------------------------------------------------------------------------
# orchestration + CLI
# --------------------------------------------------------------------------

def run_fetch(out, *, pib_start: date, pib_end: date, nsdl_start: date, nsdl_end: date,
              skip_pib: bool = False, skip_nsdl_fortnight: bool = False,
              skip_nsdl_daily: bool = False, delay: float = 0.5,
              daily_months: int | None = None, pib_rss: bool = False,
              merge: bool = True, tagger=None, pib_session_obj=None,
              nsdl_session_obj=None, list_day_fn=None, fetch_body_fn=None,
              sleeper=time.sleep, fetched_at: str | None = None) -> dict:
    """Collect all enabled sources and write/merge the store. Returns counts."""
    fetched = _now(fetched_at)
    items: list[dict] = []
    fortnight_rows: list[dict] = []
    daily_rows: list[dict] = []
    counts = {"pib": 0, "pib_rss": 0, "nsdl_fortnight_items": 0,
              "nsdl_fortnight_rows": 0, "nsdl_daily_items": 0, "nsdl_daily_rows": 0}
    if not skip_pib:
        pib_items = fetch_pib_items(
            pib_start, pib_end, session=pib_session_obj, tagger=tagger, delay=delay,
            sleeper=sleeper, list_day_fn=list_day_fn, fetch_body_fn=fetch_body_fn,
            fetched_at=fetched)
        counts["pib"] = len(pib_items)
        items.extend(pib_items)
        if pib_rss:
            try:
                rss_items = fetch_pib_rss_items(pib_start, pib_end,
                                                session=pib_session_obj, tagger=tagger,
                                                fetched_at=fetched)
                counts["pib_rss"] = len(rss_items)
                items.extend(rss_items)
            except Exception:  # noqa: BLE001 - RSS is an optional top-up
                pass
    if not skip_nsdl_fortnight:
        f_items, fortnight_rows = collect_nsdl_fortnight(
            nsdl_start, nsdl_end, session=nsdl_session_obj, tagger=tagger,
            delay=delay, sleeper=sleeper, fetched_at=fetched)
        counts["nsdl_fortnight_items"] = len(f_items)
        counts["nsdl_fortnight_rows"] = len(fortnight_rows)
        items.extend(f_items)
    if not skip_nsdl_daily:
        d_items, daily_rows = collect_nsdl_daily(
            nsdl_start, nsdl_end, session=nsdl_session_obj, tagger=tagger,
            delay=delay, sleeper=sleeper, daily_months=daily_months,
            fetched_at=fetched)
        counts["nsdl_daily_items"] = len(d_items)
        counts["nsdl_daily_rows"] = len(daily_rows)
        items.extend(d_items)
    write_pib_nsdl_store(out, items, fortnight_rows, daily_rows, merge=merge)
    counts["dated_items_new"] = len(items)
    counts["out"] = str(out)
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    today = date.today()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--pib-start", default="2026-10-25")
    ap.add_argument("--pib-end", default=today.isoformat())
    ap.add_argument("--nsdl-start", default="2021-01-01")
    ap.add_argument("--nsdl-end", default=today.isoformat())
    ap.add_argument("--skip-pib", action="store_true")
    ap.add_argument("--skip-nsdl-fortnight", action="store_true")
    ap.add_argument("--skip-nsdl-daily", action="store_true")
    ap.add_argument("--daily-months", type=int, default=None,
                    help="daily catch-up: last N months up to --nsdl-end")
    ap.add_argument("--pib-rss", action="store_true", help="also ingest the PIB RSS feed")
    ap.add_argument("--delay", type=float, default=0.5)
    ap.add_argument("--no-merge", action="store_true", help="overwrite instead of merging")
    a = ap.parse_args(argv)
    counts = run_fetch(
        Path(a.out),
        pib_start=date.fromisoformat(a.pib_start), pib_end=date.fromisoformat(a.pib_end),
        nsdl_start=date.fromisoformat(a.nsdl_start), nsdl_end=date.fromisoformat(a.nsdl_end),
        skip_pib=a.skip_pib, skip_nsdl_fortnight=a.skip_nsdl_fortnight,
        skip_nsdl_daily=a.skip_nsdl_daily, delay=a.delay,
        daily_months=a.daily_months, pib_rss=a.pib_rss, merge=not a.no_merge,
        tagger=CompanySectorTagger.from_db(),
    )
    print(json.dumps(counts, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
