"""RBI Notifications/Circulars + Press Releases dated archive fetcher (T-284, W4).

Builds a Protocol-A (docs/SSD_WRITE_PROTOCOL.md section A) SQLite store of
dated RBI items, 2021-2026 by default:

    python -m reality_engine.ingestion.rbi_archive_fetcher \
        --start 2021-01-01 --end 2026-12-09 \
        --out D:/RealityEngine/w4_sources/rbi_dated.db

Endpoints (verified live 2026-12-09):
  * Listing POSTs (ASP.NET): Scripts/NotificationUser.aspx and
    Scripts/BS_PressReleaseDisplay.aspx with hidden __VIEWSTATE /
    __VIEWSTATEGENERATOR / __EVENTVALIDATION fields plus hdnYear/hdnMonth.
  * Detail pages carry the body and (optionally) a PDF under
    https://rbidocs.rbi.org.in/rdocs/...
  * RSS: notifications_rss.xml / pressreleases_rss.xml (fast daily checks).

Standalone: zero dependency on unmerged branches. HTTP uses curl_cffi when
available, else requests; both injectable (http_get/http_post) for offline
tests. Published dates come from the source itself, so every row carries
timestamp_origin="source".
"""
from __future__ import annotations

import argparse
import hashlib
import html as _html
import json
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs

from reality_engine.research.build_run import BuildRun

__all__ = [
    "BASE_URL", "NOTIFICATIONS_URL", "PRESS_RELEASES_URL",
    "NOTIFICATIONS_RSS_URL", "PRESS_RELEASES_RSS_URL", "SECTOR_KEYWORDS",
    "KIND_NOTIFICATIONS", "KIND_PRESS_RELEASES", "BODY_CHAR_LIMIT",
    "parse_date_text", "parse_notifications_listing", "parse_press_listing",
    "parse_notification_detail", "parse_press_detail", "parse_rss",
    "compute_content_hash", "truncate_body", "tag_text",
    "load_master_companies", "items_to_rows", "write_dated_db",
    "fetch_notifications_month", "fetch_press_releases_month",
    "fetch_rss_items", "fetch_range", "main",
]

BASE_URL = "https://www.rbi.org.in"
NOTIFICATIONS_URL = f"{BASE_URL}/Scripts/NotificationUser.aspx"
PRESS_RELEASES_URL = f"{BASE_URL}/Scripts/BS_PressReleaseDisplay.aspx"
NOTIFICATIONS_RSS_URL = f"{BASE_URL}/notifications_rss.xml"
PRESS_RELEASES_RSS_URL = f"{BASE_URL}/pressreleases_rss.xml"

KIND_NOTIFICATIONS = "notifications"
KIND_PRESS_RELEASES = "press_releases"
SOURCE_NAME = "rbi"
BODY_CHAR_LIMIT = 15_000
DEFAULT_DELAY_S = 0.35
BATCH_ROWS = 50_000

# RBI sectoral keyword tagger (word-boundary, case-insensitive).
SECTOR_KEYWORDS: dict[str, tuple[str, ...]] = {
    "banking": ("bank", "banking", "scheduled commercial bank"),
    "nbfc": ("nbfc", "non-banking finance", "non banking finance"),
    "fema": ("fema", "foreign exchange management"),
    "payments": ("payment", "payments", "upi", "payment systems"),
    "housing_finance": ("housing finance", "housing loan", "home loan"),
    "gold_loan": ("gold loan",),
    "forex": ("forex", "foreign exchange", "external borrow"),
    "monetary_policy": ("monetary policy", "repo rate", "reverse repo", "policy rate"),
    "slr_crr": ("slr", "crr", "cash reserve ratio", "statutory liquidity"),
}

_DATE_FORMATS = (
    "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d",
    "%d-%b-%Y", "%d/%m/%Y", "%b %d %Y", "%d %b, %Y",
)
_DATE_RE = re.compile(
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}\b"
    r"|\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}\b",
    re.I,
)
_PDF_RE = re.compile(r"https://rbidocs\.rbi\.org\.in/rdocs/[^\s\"'<>]+\.pdf", re.I)
_HREF_RE = re.compile(
    r"""<a\b[^>]*\bhref\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'<>]+))[^>]*>(.*?)</a>""",
    re.I | re.S,
)
_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.I | re.S)
_SIZE_RE = re.compile(r"\(([^()]{1,30}?(?:KB|MB))\)", re.I)


# --------------------------------------------------------------------------- #
# Text / date helpers
# --------------------------------------------------------------------------- #
def _clean_text(fragment: str) -> str:
    if not fragment:
        return ""
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", fragment)
    s = re.sub(r"(?i)</(p|div|tr|li|h\d|td|table)>|<br\s*/?>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = _html.unescape(s).replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", s)).strip()


def truncate_body(text: str | None, limit: int = BODY_CHAR_LIMIT) -> str:
    """Cap body text cleanly at a word boundary (no mid-word cuts)."""
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    cut = t[:limit]
    space = cut.rfind(" ")
    return cut[:space].rstrip() if space > limit // 2 else cut.rstrip()


def parse_date_text(text: str | None) -> tuple[str, str] | None:
    """Parse an RBI date string -> (published_date YYYY-MM-DD, published_at ISO) or None."""
    if not text:
        return None
    s = str(text).strip()
    # RFC-822 (RSS pubDate) first.
    try:
        dt = parsedate_to_datetime(s)
        if dt is not None:
            d = dt.date().isoformat()
            return d, dt.isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    m = _DATE_RE.search(s)
    cand = m.group(0) if m else s
    cand = re.sub(r"\s+", " ", cand.replace(".", "")).strip()
    for fmt in _DATE_FORMATS:
        try:
            d = datetime.strptime(cand, fmt).date().isoformat()
            return d, f"{d}T00:00:00"
        except ValueError:
            continue
    return None


def compute_content_hash(source_name: str, doc_kind: str, url: str,
                         title: str, published_date: str) -> str:
    """Stable identity hash (excludes body, so detail enrichment never duplicates)."""
    raw = f"{source_name}|{doc_kind}|{url}|{title}|{published_date}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _abs_url(url: str, base: str) -> str:
    return urljoin(base, _html.unescape(str(url)).strip())


# --------------------------------------------------------------------------- #
# Listing parsers
# --------------------------------------------------------------------------- #
def _parse_listing(html_text: str, base_url: str, kind: str) -> list[dict]:
    items: list[dict] = []
    current_date: str | None = None
    current_at: str | None = None
    doc_kind = "notification" if kind == KIND_NOTIFICATIONS else "press_release"
    id_key = "id" if kind == KIND_NOTIFICATIONS else "prid"
    id_param = "Id" if kind == KIND_NOTIFICATIONS else "prid"
    for row_m in _ROW_RE.finditer(html_text or ""):
        row = row_m.group(1)
        row_text = _clean_text(row)
        # Date-header row: the whole (short) row text is just a date.
        if row_text and len(row_text) <= 32 and not _HREF_RE.search(row):
            parsed = parse_date_text(row_text)
            if parsed and re.sub(r"[^A-Za-z0-9 ]", "", row_text).strip().lower().replace(" ", "") \
                    == re.sub(r"[^A-Za-z0-9 ]", "", _DATE_RE_SEARCH(row_text) or "").strip().lower().replace(" ", ""):
                current_date, current_at = parsed
                continue
        for href_a, href_b, href_c, inner in _HREF_RE.findall(row):
            href = href_a or href_b or href_c
            qs = parse_qs(urlparse(href).query)
            ids = qs.get(id_param) or qs.get(id_param.lower())
            if not ids:
                continue
            title = _clean_text(inner) or row_text
            if not title:
                continue
            size_m = _SIZE_RE.search(row_text)
            item: dict = {
                id_key: ids[0],
                "url": _abs_url(href, base_url),
                "title": title,
                "source_name": SOURCE_NAME,
                "doc_kind": doc_kind,
                "timestamp_origin": "source",
                "pdf_size": size_m.group(1).strip() if size_m else None,
                "extra": {id_key: ids[0]},
            }
            if current_date:
                item["published_date"] = current_date
                item["published_at"] = current_at
            items.append(item)
    return items


def _DATE_RE_SEARCH(text: str) -> str | None:
    m = _DATE_RE.search(text or "")
    return m.group(0) if m else None


def parse_notifications_listing(html_text: str, base_url: str = NOTIFICATIONS_URL) -> list[dict]:
    """Parse NotificationUser.aspx listing -> [{id, url, title, published_date, pdf_size, ...}]."""
    return _parse_listing(html_text, base_url, KIND_NOTIFICATIONS)


def parse_press_listing(html_text: str, base_url: str = PRESS_RELEASES_URL) -> list[dict]:
    """Parse BS_PressReleaseDisplay.aspx listing -> [{prid, url, title, published_date, ...}]."""
    return _parse_listing(html_text, base_url, KIND_PRESS_RELEASES)


# --------------------------------------------------------------------------- #
# Detail parsers
# --------------------------------------------------------------------------- #
def _extract_pdf_url(html_text: str) -> str | None:
    m = _PDF_RE.search(html_text or "")
    if m:
        return m.group(0)
    m = re.search(r"""href\s*=\s*(?:"([^"]*rbidocs[^"]*\.pdf[^"]*)"|'([^']*rbidocs[^']*\.pdf[^']*)'|([^\s"'<>]*rbidocs[^\s"'<>]*\.pdf[^\s"'<>]*))""",
                  html_text or "", re.I)
    if not m:
        return None
    raw_url = m.group(1) or m.group(2) or m.group(3)
    return _abs_url(raw_url, BASE_URL + "/") if raw_url else None


def _div_inner(html_text: str, div_id: str) -> str | None:
    m = re.search(rf"""<div\b[^>]*\bid\s*=\s*["']?{re.escape(div_id)}["']?[^>]*>""", html_text or "", re.I)
    if not m:
        return None
    depth, pos = 1, m.end()
    for tag in re.finditer(r"<(/?)div\b[^>]*>", html_text[pos:], re.I):
        if tag.group(1):
            depth -= 1
            if depth == 0:
                return html_text[m.end():pos + tag.start()]
        else:
            depth += 1
    return html_text[m.end():]


def _parse_detail(html_text: str, kind: str, base_url: str) -> dict:
    doc_kind = "notification" if kind == KIND_NOTIFICATIONS else "press_release"
    inner = _div_inner(html_text, "doublescroll")
    if inner:
        body = _clean_text(inner)
    else:
        m_tbl = re.search(r"""<table\b[^>]*class\s*=\s*["']?[^"'\s>]*tablebg[^"'\s>]*["']?[^>]*>(.*?)</table>""",
                          html_text or "", re.I | re.S)
        body = _clean_text(m_tbl.group(1)) if m_tbl else _clean_text(html_text)
    out: dict = {
        "doc_kind": doc_kind,
        "body": truncate_body(body),
        "pdf_url": _extract_pdf_url(html_text),
        "timestamp_origin": "source",
    }
    # Detail pages (especially press releases) carry "Date : Dec 09, 2026" inside the main container;
    # avoid footer "Last Updated Date:" and avoid broad fallback date regexes on notification pages.
    search_scope = inner or html_text or ""
    m = re.search(r"(?<!updated\s)\bDate\s*:\s*(" + _DATE_RE.pattern + r")", search_scope, re.I)
    if not m and kind == KIND_PRESS_RELEASES and inner:
        m = _DATE_RE.search(body)
    if m:
        parsed = parse_date_text(m.group(1) if m.lastindex else m.group(0))
        if parsed:
            out["published_date"], out["published_at"] = parsed
    return out


def parse_notification_detail(html_text: str, base_url: str = NOTIFICATIONS_URL) -> dict:
    """Detail -> {body (capped 15k), pdf_url, published_date, ...}."""
    return _parse_detail(html_text, KIND_NOTIFICATIONS, base_url)


def parse_press_detail(html_text: str, base_url: str = PRESS_RELEASES_URL) -> dict:
    """Detail -> {body, pdf_url, published_date from 'Date : ...', ...}."""
    return _parse_detail(html_text, KIND_PRESS_RELEASES, base_url)


# --------------------------------------------------------------------------- #
# RSS parser
# --------------------------------------------------------------------------- #
def parse_rss(xml_text: str, source_name: str = SOURCE_NAME,
              doc_kind: str = "notification") -> list[dict]:
    """Parse RBI RSS 2.0 (notifications_rss.xml / pressreleases_rss.xml)."""
    items: list[dict] = []
    if not xml_text or not str(xml_text).strip():
        return items
    root = ET.fromstring(xml_text)
    for node in root.iter("item"):
        def _t(tag: str) -> str:
            el = node.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        link = _t("link") or _t("guid")
        title = _clean_text(_t("title"))
        if not link or not title:
            continue
        item: dict = {
            "url": _abs_url(link, BASE_URL + "/"),
            "title": title,
            "source_name": source_name,
            "doc_kind": doc_kind,
            "timestamp_origin": "source",
            "body": truncate_body(_clean_text(_t("description"))),
            "extra": {"guid": _t("guid") or link},
        }
        parsed = parse_date_text(_t("pubDate"))
        if parsed:
            item["published_date"], item["published_at"] = parsed
        items.append(item)
    return items


# --------------------------------------------------------------------------- #
# Tagger (companies via read-only master_companies; never fails if absent)
# --------------------------------------------------------------------------- #
def _default_master_db() -> Path:
    return Path(__file__).resolve().parents[2] / "reality_engine" / "data" / "equity_intelligence.db"


def load_master_companies(db_path: str | Path | None = None) -> list[dict]:
    """Best-effort read-only load of {name, symbol, isin} from master_companies."""
    path = Path(db_path) if db_path else _default_master_db()
    if not path.exists():
        return []
    try:
        from reality_engine.db.readonly import connect_ro
        con = connect_ro(path)
    except Exception:
        return []
    try:
        cols = {r[1].lower() for r in con.execute("PRAGMA table_info(master_companies)")}
        if not cols:
            return []
        pick = {c: next((x for x in (c, f"{c}_name", "name", "company_name") if x in cols), None)
                for c in ("company_name", "symbol", "isin")}
        if not pick["company_name"]:
            return []
        sel = ", ".join(f'"{pick[c]}"' if pick[c] else "NULL" for c in ("company_name", "symbol", "isin"))
        rows = con.execute(f"SELECT {sel} FROM master_companies").fetchall()
        return [{"name": str(r[0]).strip(), "symbol": (str(r[1]).strip() if r[1] else ""),
                 "isin": (str(r[2]).strip() if r[2] else "")} for r in rows if r[0]]
    except Exception:
        return []
    finally:
        con.close()


_TAG_INDEX_CACHE: dict[tuple[int, int], tuple[dict[str, list], list]] = {}
_SECTOR_WORD_RES = {
    tag: [re.compile(rf"\b{re.escape(w)}\b") for w in words]
    for tag, words in SECTOR_KEYWORDS.items()
}


def _get_tag_index(companies: list[dict]) -> tuple[dict[str, list], list]:
    key = (id(companies), len(companies))
    cached = _TAG_INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    by_anchor: dict[str, list] = {}
    unanchored: list = []
    for comp in companies:
        name = (comp.get("name") or "").strip().lower()
        sym = (comp.get("symbol") or "").strip()
        isin = (comp.get("isin") or "").strip()
        name_pat = re.compile(rf"\b{re.escape(name)}\b") if (name and len(name) >= 4) else None
        sym_pat = re.compile(rf"\b{re.escape(sym.lower())}\b") if (sym and len(sym) >= 3) else None
        if name_pat is None and sym_pat is None:
            continue
        for pat, src in ((name_pat, name), (sym_pat, sym.lower())):
            if pat is None:
                continue
            toks = re.findall(r"[a-z0-9]+", src)
            entry = (pat, sym, isin)
            if toks:
                by_anchor.setdefault(max(toks, key=len), []).append(entry)
            else:
                unanchored.append(entry)
    if len(_TAG_INDEX_CACHE) > 8:
        _TAG_INDEX_CACHE.clear()
    _TAG_INDEX_CACHE[key] = (by_anchor, unanchored)
    return by_anchor, unanchored


def tag_text(text: str, companies: list[dict] | None = None) -> dict:
    """Keyword/company tagger -> {symbols, isins, sectors} (sorted lists)."""
    hay = (text or "").lower()
    symbols: set[str] = set()
    isins: set[str] = set()
    if companies:
        by_anchor, unanchored = _get_tag_index(companies)
        words = set(re.findall(r"[a-z0-9]+", hay))
        for w in words:
            for pat, sym, isin in by_anchor.get(w, ()):
                if pat.search(hay):
                    if sym:
                        symbols.add(sym)
                    if isin:
                        isins.add(isin)
        for pat, sym, isin in unanchored:
            if pat.search(hay):
                if sym:
                    symbols.add(sym)
                if isin:
                    isins.add(isin)
    sectors = [tag for tag, res in _SECTOR_WORD_RES.items()
               if any(rx.search(hay) for rx in res)]
    return {"symbols": sorted(symbols), "isins": sorted(isins), "sectors": sorted(sectors)}


# --------------------------------------------------------------------------- #
# HTTP layer (curl_cffi -> requests fallback; injectable for tests)
# --------------------------------------------------------------------------- #
def _make_session():
    try:  # Preferred: browser TLS fingerprint.
        from curl_cffi import requests as _cr  # type: ignore
        try:
            return _cr.Session(impersonate="chrome120")
        except Exception:
            return _cr.Session()
    except Exception:
        pass
    import requests  # type: ignore
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 Chrome/120 Safari/537.36"})
    return s


def _resp_text(resp) -> str:
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp
    return getattr(resp, "text", None) or getattr(resp, "content", "") or ""


class _DefaultHttp:
    """Sessionful default client so ASP.NET cookies/hidden fields carry over."""

    def __init__(self):
        self._session = None

    def _s(self):
        if self._session is None:
            self._session = _make_session()
        return self._session

    def get(self, url, **kw):
        return _resp_text(self._s().get(url, timeout=kw.get("timeout", 30)))

    def post(self, url, data=None, **kw):
        return _resp_text(self._s().post(url, data=data or {}, timeout=kw.get("timeout", 30)))


def _with_retry(fn, retries: int = 3, backoff: float = 0.5, sleeper=time.sleep):
    last: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            return fn()
        except Exception as exc:  # transient network errors only; caller decides
            last = exc
            if attempt + 1 < retries:
                sleeper(backoff * (2 ** attempt))
    raise last  # type: ignore[misc]


def _parse_hidden_fields(html_text: str) -> dict:
    fields = {"__EVENTTARGET": "", "__EVENTARGUMENT": ""}
    for name in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"):
        m = re.search(rf"""<input\b[^>]*\bname\s*=\s*["']{name}["'][^>]*\bvalue\s*=\s*"([^"]*)\"""",
                      html_text or "", re.I)
        if not m:
            m = re.search(rf"""<input\b[^>]*\bvalue\s*=\s*"([^"]*)\"[^>]*\bname\s*=\s*["']{name}["']""",
                          html_text or "", re.I)
        fields[name] = m.group(1) if m else ""
    return fields


def _listing_month(url: str, year: int, month: int, parser, http_get, http_post) -> list[dict]:
    # One sessionful client per listing call keeps ASP.NET cookies paired with
    # the hidden fields; injected callables in tests simply replay fixtures.
    client = None
    if http_get is None or http_post is None:
        client = _DefaultHttp()
    http_get = http_get or client.get
    http_post = http_post or client.post
    page = _resp_text(http_get(url)) if callable(http_get) else str(http_get)
    data = dict(_parse_hidden_fields(page))
    data.update({"hdnYear": str(year), "hdnMonth": str(month)})
    posted = _resp_text(http_post(url, data)) if callable(http_post) else str(http_post)
    return parser(posted)


def _enrich_details(items: list[dict], kind: str, fetch_detail: bool,
                    http_get, delay: float, retries: int, sleeper=time.sleep) -> list[dict]:
    if not fetch_detail:
        return items
    get = http_get or _DefaultHttp().get
    parser = parse_notification_detail if kind == KIND_NOTIFICATIONS else parse_press_detail
    for item in items:
        if delay:
            sleeper(delay)
        try:
            html_text = _with_retry(lambda u=item["url"]: _resp_text(get(u)),
                                    retries=retries, sleeper=sleeper)
            detail = parser(html_text)
            for key in ("body", "pdf_url"):
                if detail.get(key):
                    item[key] = detail[key]
            # Keep listing date authoritative; fill from detail only if listing lacked a date.
            if not item.get("published_date") and detail.get("published_date"):
                item["published_date"] = detail["published_date"]
                if detail.get("published_at"):
                    item["published_at"] = detail["published_at"]
        except Exception as exc:
            print(f"rbi_archive_fetcher: detail fetch failed for {item.get('url')}: {exc}")
    return items


def fetch_notifications_month(year: int, month: int, *, fetch_detail: bool = True,
                                delay: float = DEFAULT_DELAY_S, retries: int = 3,
                                http_get=None, http_post=None, sleeper=time.sleep) -> list[dict]:
    items = _listing_month(NOTIFICATIONS_URL, year, month,
                           parse_notifications_listing, http_get, http_post)
    return _enrich_details(items, KIND_NOTIFICATIONS, fetch_detail, http_get, delay, retries, sleeper)


def fetch_press_releases_month(year: int, month: int, *, fetch_detail: bool = True,
                                 delay: float = DEFAULT_DELAY_S, retries: int = 3,
                                 http_get=None, http_post=None, sleeper=time.sleep) -> list[dict]:
    items = _listing_month(PRESS_RELEASES_URL, year, month,
                           parse_press_listing, http_get, http_post)
    return _enrich_details(items, KIND_PRESS_RELEASES, fetch_detail, http_get, delay, retries, sleeper)


def fetch_rss_items(kind: str, *, http_get=None, retries: int = 3, sleeper=time.sleep) -> list[dict]:
    url, doc_kind = ((NOTIFICATIONS_RSS_URL, "notification") if kind == KIND_NOTIFICATIONS
                     else (PRESS_RELEASES_RSS_URL, "press_release"))
    get = http_get or _DefaultHttp().get
    xml_text = _with_retry(lambda: _resp_text(get(url)), retries=retries, sleeper=sleeper)
    return parse_rss(xml_text, doc_kind=doc_kind)


def _iter_months(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        m += 1
        if m > 12:
            y, m = y + 1, 1


def fetch_range(start: date, end: date, kinds: tuple[str, ...] = (KIND_NOTIFICATIONS, KIND_PRESS_RELEASES),
                *, rss_only: bool = False, fetch_detail: bool = True,
                max_months: int | None = None, delay: float = DEFAULT_DELAY_S,
                retries: int = 3, http_get=None, http_post=None, sleeper=time.sleep) -> list[dict]:
    """Fetch items in [start, end]; listing POSTs per month, or RSS-only daily check."""
    items: list[dict] = []
    if rss_only:
        for kind in kinds:
            try:
                for it in fetch_rss_items(kind, http_get=http_get, retries=retries, sleeper=sleeper):
                    if start.isoformat() <= (it.get("published_date") or "9999") <= end.isoformat():
                        items.append(it)
            except Exception as exc:
                print(f"rbi_archive_fetcher: RSS fetch failed ({kind}): {exc}")
        return items
    months = list(_iter_months(start, end))
    if max_months is not None:
        months = months[:max_months]
    for kind in kinds:
        fetch = fetch_notifications_month if kind == KIND_NOTIFICATIONS else fetch_press_releases_month
        for year, month in months:
            try:
                got = fetch(year, month, fetch_detail=fetch_detail, delay=delay,
                            retries=retries, http_get=http_get, http_post=http_post, sleeper=sleeper)
            except Exception as exc:
                print(f"rbi_archive_fetcher: {kind} {year}-{month:02d} failed: {exc}")
                continue
            # Keep only items inside the requested window when a date is known.
            items.extend(it for it in got
                         if not it.get("published_date")
                         or start.isoformat() <= it["published_date"] <= end.isoformat())
    return items


# --------------------------------------------------------------------------- #
# Row building + Protocol-A store write
# --------------------------------------------------------------------------- #
DATED_ITEMS_COLUMNS = (
    "source_name", "doc_kind", "published_at", "published_date", "timestamp_origin",
    "fetched_at", "url", "pdf_url", "title", "body", "content_hash",
    "symbols_json", "isins_json", "sectors_json", "extra_json",
    "run_id", "src_doc", "src_row",
)
CREATE_DATED_ITEMS = """
CREATE TABLE dated_items (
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
)
"""
CREATE_W4_META = "CREATE TABLE w4_build_meta (key TEXT PRIMARY KEY, value TEXT)"
INSERT_DATED = (
    f"INSERT INTO dated_items ({', '.join(DATED_ITEMS_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(DATED_ITEMS_COLUMNS))})"
)


def _json_list(value) -> list:
    if isinstance(value, str):
        try:
            v = json.loads(value)
            return v if isinstance(v, list) else []
        except (ValueError, TypeError):
            return []
    return list(value) if isinstance(value, (list, tuple)) else []


def _item_identity(item: dict) -> tuple[str, str]:
    """Dedupe key: (source_name, content_hash) with url fallback."""
    url = str(item.get("url") or "")
    title = str(item.get("title") or "")
    pdate = str(item.get("published_date") or "")
    source = str(item.get("source_name") or SOURCE_NAME)
    kind = str(item.get("doc_kind") or "notification")
    chash = item.get("content_hash") or compute_content_hash(source, kind, url, title, pdate)
    return source, str(chash)


def _prefer(new: dict, old: dict) -> dict:
    """Richer item wins (body/pdf present), else keep the newer fetch.

    W1 audit values (run_id/src_doc/src_row) are carried over from the
    losing row when the winner lacks them, so a merge never strips the
    audit trail an existing row already carries."""
    score = lambda d: (1 if d.get("body") else 0) + (1 if d.get("pdf_url") else 0) + len(str(d.get("body") or "")) / 1e9
    winner, loser = (new, old) if score(new) >= score(old) else (old, new)
    out = dict(winner)
    for k in ("run_id", "src_doc", "src_row"):
        if not out.get(k) and loser.get(k):
            out[k] = loser[k]
    return out


def _merge_items(existing: list[dict], new_items: list[dict]) -> list[dict]:
    merged: dict[tuple[str, str], dict] = {}
    for item in list(existing) + list(new_items):
        key = _item_identity(item)
        merged[key] = _prefer(item, merged[key]) if key in merged else item
    return sorted(
        merged.values(),
        key=lambda d: (str(d.get("published_date") or ""), str(d.get("source_name") or ""),
                       str(d.get("content_hash") or _item_identity(d)[1])),
    )


def items_to_rows(items: list[dict], companies: list[dict] | None = None,
                  fetched_at: str | None = None, run_id: str = "") -> list[tuple]:
    """Normalize item dicts -> dated_items tuples, deduped + sorted by
    (published_date, source_name, content_hash). Items without a parseable
    published_date are skipped (published_date is NOT NULL)."""
    if companies is None:
        companies = load_master_companies()
    fetched = fetched_at or datetime.now(timezone.utc).isoformat()
    normalized: list[dict] = []
    for item in items or []:
        url = _abs_url(str(item.get("url") or ""), BASE_URL + "/")
        title = _clean_text(str(item.get("title") or ""))
        if not url or not title:
            continue
        pdate = str(item.get("published_date") or "")
        if not pdate:
            parsed = parse_date_text(str(item.get("published_at") or ""))
            if parsed:
                pdate = parsed[0]
        if not pdate:
            continue
        pat = str(item.get("published_at") or f"{pdate}T00:00:00")
        source = str(item.get("source_name") or SOURCE_NAME)
        kind = str(item.get("doc_kind") or "notification")
        body = truncate_body(_clean_text(str(item.get("body") or "")) if "<" in str(item.get("body") or "") else str(item.get("body") or ""))
        pre_sym = _json_list(item.get("symbols_json") or item.get("symbols"))
        pre_isin = _json_list(item.get("isins_json") or item.get("isins"))
        pre_sec = _json_list(item.get("sectors_json") or item.get("sectors"))
        if pre_sym and pre_sec:
            symbols, isins, sectors = pre_sym, pre_isin, pre_sec
        else:
            tags = tag_text(f"{title}\n{body}", companies)
            symbols = pre_sym or tags["symbols"]
            isins = pre_isin or tags["isins"]
            sectors = pre_sec or tags["sectors"]
        extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
        if item.get("pdf_size"):
            extra = {**extra, "pdf_size": item["pdf_size"]}
        for k in ("id", "prid"):
            if item.get(k):
                extra = {**extra, k: item[k]}
        extra_json = item.get("extra_json") or json.dumps(extra, sort_keys=True)
        chash = str(item.get("content_hash") or
                    compute_content_hash(source, kind, url, title, pdate))
        normalized.append({
            "source_name": source, "doc_kind": kind, "published_at": pat,
            "published_date": pdate,
            "timestamp_origin": str(item.get("timestamp_origin") or "source"),
            "fetched_at": str(item.get("fetched_at") or fetched),
            "url": url, "pdf_url": item.get("pdf_url"),
            "title": title, "body": body or None,
            "content_hash": chash,
            "symbols_json": json.dumps(sorted(symbols)),
            "isins_json": json.dumps(sorted(isins)),
            "sectors_json": json.dumps(sorted(sectors)),
            "extra_json": extra_json,
            "run_id": str(item.get("run_id") or run_id or "").strip(),
            "src_doc": str(item.get("src_doc") or url).strip(),
            "src_row": str(item.get("src_row") or f"{source}:{chash[:16]}").strip(),
        })
    merged = _merge_items([], normalized)
    return [tuple(row[c] for c in DATED_ITEMS_COLUMNS) for row in merged]


def _load_existing(out: Path) -> list[dict]:
    """Existing dated_items rows (read-only) as dicts, for incremental merge.

    Legacy stores built before the W1 audit columns (``run_id``/``src_doc``/
    ``src_row``) lack those columns: only the columns actually present are
    selected, and the missing audit keys are filled at write time."""
    if not out.exists():
        return []
    try:
        from reality_engine.db.readonly import connect_ro
        con = connect_ro(out)
    except Exception:
        return []
    try:
        present = [r[1] for r in con.execute("PRAGMA table_info(dated_items)").fetchall()]
        cols = [c for c in DATED_ITEMS_COLUMNS if c in present]
        if not cols:
            return []
        cur = con.execute(f"SELECT {', '.join(cols)} FROM dated_items")
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception:
        return []
    finally:
        con.close()


def _load_build_runs(out: Path) -> list[dict]:
    """Existing ``build_run`` rows (read-only), [] when the table is absent."""
    if not out.exists():
        return []
    try:
        from reality_engine.db.readonly import connect_ro
        con = connect_ro(out)
    except Exception:
        return []
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(build_run)").fetchall()]
        if not cols:
            return []
        col_sql = ", ".join(f'"{c}"' for c in cols)
        return [dict(zip(cols, r))
                for r in con.execute(f"SELECT {col_sql} FROM build_run").fetchall()]
    except Exception:
        return []
    finally:
        con.close()


def _prior_run_row(row: dict) -> tuple:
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


def write_dated_db(items: list[dict], out: str | Path, *,
                   companies: list[dict] | None = None,
                   fetched_at: str | None = None,
                   meta: dict | None = None,
                   run_id: str | None = None) -> int:
    """Protocol-A write: merge with any existing store (read-only), build a new
    <out>.tmp file sorted by (published_date, source_name, content_hash),
    bulk-load, index AFTER load, ANALYZE, then atomic os.replace.

    Every row carries the W1 audit trail (``run_id``/``src_doc``/``src_row``)
    and the store keeps W1's ``build_run`` table (prior runs preserved on
    merge) alongside the legacy key/value ``w4_build_meta``.

    Returns the row count written. Never writes to the live file in place.
    """
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    existing = _load_existing(out)
    prior_runs = _load_build_runs(out)
    current_run = BuildRun.start(
        method="rbi_archive_fetcher.write_dated_db", script=__file__,
        reason=str((meta or {}).get("reason") or "W4 RBI dated build"),
        run_id=run_id,
    )
    rows = items_to_rows(_merge_items(existing, list(items or [])), companies=companies,
                         fetched_at=fetched_at, run_id=current_run.run_id)
    tmp = Path(str(out) + ".tmp")
    if tmp.exists():
        tmp.unlink()
    built_at = fetched_at or datetime.now(timezone.utc).isoformat()
    meta_rows = [
        ("source", SOURCE_NAME), ("builder", "rbi_archive_fetcher"),
        ("built_at", built_at), ("row_count", str(len(rows))),
        ("schema_version", "1"),
    ] + sorted((str(k), str(v)) for k, v in (meta or {}).items())
    db = sqlite3.connect(tmp)
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA cache_size=-1000000")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(CREATE_DATED_ITEMS)
        db.execute(CREATE_W4_META)
        current_run.write(db)  # creates W1's build_run table
        prior_rows = [
            _prior_run_row(r) for r in prior_runs
            if str(r.get("run_id") or "") != current_run.run_id
        ]
        for i in range(0, len(prior_rows), BATCH_ROWS):
            db.executemany(
                "INSERT OR REPLACE INTO build_run VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                prior_rows[i:i + BATCH_ROWS],
            )
        db.commit()
        db.execute("BEGIN")
        for i in range(0, len(rows), BATCH_ROWS):
            db.executemany(INSERT_DATED, rows[i:i + BATCH_ROWS])
            db.commit()
            db.execute("BEGIN")
        db.executemany("INSERT INTO w4_build_meta (key, value) VALUES (?, ?)", meta_rows)
        db.commit()
        # Indexes only AFTER the bulk load (Protocol A), then ANALYZE.
        db.execute("CREATE UNIQUE INDEX idx_dated_items_source_hash "
                   "ON dated_items (source_name, content_hash)")
        db.execute("CREATE INDEX idx_dated_items_date "
                   "ON dated_items (published_date, source_name)")
        db.execute("CREATE INDEX idx_dated_items_url ON dated_items (url)")
        db.execute("ANALYZE")
        db.commit()
        _notes = (meta or {}).get("notes")
        current_run.finish(
            db, bytes_written=tmp.stat().st_size,
            notes=str(_notes) if _notes else None)
        db.commit()
        db.execute("PRAGMA journal_mode=DELETE")
    except Exception:
        db.close()
        if tmp.exists():
            tmp.unlink()
        raise
    db.close()
    os.replace(tmp, out)
    return len(rows)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _parse_iso_date(s: str) -> date:
    return date.fromisoformat(s)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="RBI dated archive fetcher (T-284, W4 Protocol A)")
    ap.add_argument("--start", default="2021-01-01", help="start date YYYY-MM-DD")
    ap.add_argument("--end", default=date.today().isoformat(), help="end date YYYY-MM-DD")
    ap.add_argument("--out", default="D:/RealityEngine/w4_sources/rbi_dated.db",
                    help="output SQLite store (merged + rebuilt via Protocol A)")
    ap.add_argument("--kinds", default="notifications,press_releases",
                    help="comma list: notifications,press_releases")
    ap.add_argument("--rss-only", action="store_true", help="RSS feeds only (fast daily check)")
    ap.add_argument("--max-months", type=int, default=None, help="cap months fetched (per kind)")
    ap.add_argument("--no-detail", "--skip-detail", dest="no_detail", action="store_true",
                    help="listing only, skip detail pages (fast; default fetches detail)")
    ap.add_argument("--delay", type=float, default=DEFAULT_DELAY_S, help="polite delay seconds between detail fetches")
    args = ap.parse_args(argv)

    kinds = tuple(k.strip() for k in str(args.kinds).split(",") if k.strip())
    bad = [k for k in kinds if k not in (KIND_NOTIFICATIONS, KIND_PRESS_RELEASES)]
    if bad:
        ap.error(f"unknown kinds: {bad} (use notifications,press_releases)")
    start, end = _parse_iso_date(args.start), _parse_iso_date(args.end)
    companies = load_master_companies()
    items = fetch_range(start, end, kinds, rss_only=args.rss_only,
                        fetch_detail=not args.no_detail, max_months=args.max_months,
                        delay=args.delay)
    count = write_dated_db(items, args.out, companies=companies,
                           meta={"start": args.start, "end": args.end,
                                 "kinds": ",".join(kinds), "rss_only": str(bool(args.rss_only))})
    print(f"rbi_archive_fetcher: wrote {count:,} rows to {args.out} "
          f"({len(items):,} fetched items, rss_only={args.rss_only}, detail={not args.no_detail})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
