"""SEBI Circulars, Press Releases, Enforcement Orders and Consultation Papers dated archive fetcher (T-285, W4).

Builds the W4 dated store ``D:/RealityEngine/w4_sources/sebi_dated.db``
(all rows ``source_name="sebi"``, ``timestamp_origin="source"``) via
``reality_engine.ingestion.w4_store`` — zero custom SQLite boilerplate, so
every build follows SSD Protocol A (``docs/SSD_WRITE_PROTOCOL.md`` A).

    python -m reality_engine.ingestion.sebi_archive_fetcher \
        --start 2021-01-01 --end 2026-12-09 \
        --out D:/RealityEngine/w4_sources/sebi_dated.db \
        [--kinds circulars,press_releases,orders,consultation_papers] \
        [--rss-only] [--no-detail] [--max-pages N] [--delay 0.3]

Endpoints (pattern verified live 2026-12-09, mirrors
``sebi_offer_client.py``):

1. GET the category listing page first to establish the ``JSESSIONID``
   cookie.
2. POST ``https://www.sebi.gov.in/sebiweb/ajax/home/getnewslistinfo.jsp``
   with ``X-Requested-With: XMLHttpRequest`` + ``Referer``. First page:
   ``nextValue="1"``, ``next="s"``; later pages: ``nextValue="2", "3", ...``
   with ``next="n"`` (and ``doDirect`` = previous page). Dates are sent as
   ``DD-MM-YYYY``; the range is chunked by year so each query stays well
   within SEBI's page count. The response carries
   ``<input type='hidden' name='totalpage' value=N />`` and table rows
   ``<tr role='row'><td>Dec 31, 2024</td><td><a href='...'>Title</a></td></tr>``
   (single-quoted, double-quoted or unquoted ``href`` all handled).
3. Detail pages carry a ``sebi_data/attachdocs/...pdf`` behind an
   ``<iframe>``/``<a>`` plus the HTML body (``div.mid_content`` /
   ``section.main_section`` / cleaned body excluding
   script/style/nav/footer). Body is capped at 15,000 chars.
4. Live RSS ``https://www.sebi.gov.in/sebirss.xml`` (``--rss-only``) gives
   fast daily updates.

HTTP uses ``curl_cffi`` (``impersonate="chrome120"``) with a ``requests``
fallback, is sessionful (for ``JSESSIONID``), retries with backoff, and is
injectable (``http_get``/``http_post``) for zero-network tests.

Identity: ``content_hash = sha256_text("sebi|<doc_kind>|<url>|<title>|<published_date>")``
— body-independent, so later detail enrichment never duplicates a listing row.
"""
from __future__ import annotations

import argparse
import html as _html
import inspect
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin

from reality_engine.ingestion.w4_store import (
    W4_ROOT,
    CompanySectorTagger,
    ensure_iso_date,
    merge_into_store,
    sha256_text,
    utc_now_iso,
    write_dated_store,
)

__all__ = [
    "BASE", "AJAX_URL", "RSS_URL", "CATEGORIES", "CATEGORY_KINDS",
    "SECTOR_KEYWORDS", "BODY_CHAR_LIMIT", "SOURCE_NAME",
    "parse_date_text", "extract_total_pages", "parse_listing_page",
    "parse_detail_page", "parse_rss", "compute_content_hash",
    "truncate_body", "tag_text", "load_tagger", "build_dated_items",
    "write_sebi_store", "merge_sebi_store", "upsert_sebi_store",
    "fetch_category", "fetch_rss_items", "fetch_range", "main",
]

BASE = "https://www.sebi.gov.in"
AJAX_URL = BASE + "/sebiweb/ajax/home/getnewslistinfo.jsp"
RSS_URL = BASE + "/sebirss.xml"
SOURCE_NAME = "sebi"
BODY_CHAR_LIMIT = 15_000
DEFAULT_DELAY_S = 0.3

#: Category key (CLI ``--kinds``) -> ajax/listing config + singular doc_kind.
CATEGORIES: dict[str, dict[str, str]] = {
    "circulars": {
        "doc_kind": "circular", "sid": "1", "ssid": "7",
        "sText": "Legal", "ssText": "Circulars",
        "listing_url": BASE + "/sebiweb/home/HomeAction.do?doListing=yes&sid=1&ssid=7&smid=0",
    },
    "press_releases": {
        "doc_kind": "press_release", "sid": "6", "ssid": "23",
        "sText": "Media and Notifications", "ssText": "Press Releases",
        "listing_url": BASE + "/sebiweb/home/HomeAction.do?doListing=yes&sid=6&ssid=23&smid=0",
    },
    "orders": {
        "doc_kind": "order", "sid": "2", "ssid": "9",
        "sText": "Enforcement", "ssText": "Orders",
        "listing_url": BASE + "/sebiweb/home/HomeAction.do?doListing=yes&sid=2&ssid=9&smid=0",
    },
    "consultation_papers": {
        "doc_kind": "consultation_paper", "sid": "4", "ssid": "38",
        "sText": "Reports and Statistics", "ssText": "Consultation Papers",
        "listing_url": BASE + "/sebiweb/home/HomeAction.do?doListing=yes&sid=4&ssid=38&smid=0",
    },
}
CATEGORY_KINDS = tuple(CATEGORIES)
_SINGULAR_TO_PLURAL = {v["doc_kind"]: k for k, v in CATEGORIES.items()}

#: SEBI sectoral/regulatory keyword tagger (word-boundary, case-insensitive).
SECTOR_KEYWORDS: dict[str, tuple[str, ...]] = {
    "insider_trading": ("insider trading", "insider_trading", "prohibition of insider trading"),
    "ipo_offer": ("ipo", "initial public offer", "offer document", "drhp", "red herring prospectus"),
    "mutual_funds": ("mutual fund", "mutual funds", "asset management company"),
    "fpi": ("fpi", "foreign portfolio investor", "foreign portfolio investors"),
    "lodr_disclosure": ("lodr", "listing obligations", "disclosure requirements"),
    "takeover_sast": ("takeover", "sast", "substantial acquisition of shares"),
    "aif": ("aif", "alternative investment fund", "alternative investment funds"),
    "broker_exchange": ("stock broker", "stockbroker", "stock exchange", "depository participant", "clearing corporation"),
    "enforcement_order": ("enforcement order", "adjudication order", "penalty order", "order under section"),
}
_KEYWORD_RES = {
    tag: [re.compile(rf"\b{re.escape(w)}\b", re.I) for w in words]
    for tag, words in SECTOR_KEYWORDS.items()
}

_DATE_FORMATS = (
    "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d",
    "%d-%b-%Y", "%d/%m/%Y", "%b %d %Y", "%d %b, %Y",
)
_DATE_RE = re.compile(
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}\b"
    r"|\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?,?\s+\d{4}\b",
    re.I,
)
_HREF_RE = re.compile(
    r"""<a\b[^>]*\bhref\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'<>]+))[^>]*>(.*?)</a>""",
    re.I | re.S,
)
_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.I | re.S)
_PDF_ABS_RE = re.compile(r"https?://[^\s\"'<>]+?sebi_data/attachdocs/[^\s\"'<>]+\.pdf", re.I)
_PDF_REL_RE = re.compile(r"sebi_data/attachdocs/[^\s\"'<>]+\.pdf", re.I)
_CHROME_RE = re.compile(r"(?is)<(script|style|nav|footer|header|aside)\b.*?</\1>")
_INPUT_TAG_RE = re.compile(r"<input\b[^>]*>", re.I)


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


def _strip_chrome(fragment: str) -> str:
    """Drop script/style/nav/footer/header/aside blocks before cleaning."""
    return _CHROME_RE.sub(" ", fragment or "")


def truncate_body(text: str | None, limit: int = BODY_CHAR_LIMIT) -> str:
    """Cap body text cleanly at a word boundary (no mid-word cuts)."""
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    cut = t[:limit]
    space = cut.rfind(" ")
    return cut[:space].rstrip() if space > limit // 2 else cut.rstrip()


def parse_date_text(text: str | None) -> tuple[str, str] | None:
    """Parse a SEBI date string -> (published_date YYYY-MM-DD, published_at) or None."""
    if not text:
        return None
    s = str(text).strip()
    try:
        dt = parsedate_to_datetime(s)
        if dt is not None:
            return dt.date().isoformat(), dt.isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    m = _DATE_RE.search(s)
    cand = m.group(0) if m else s
    cand = re.sub(r"\s+", " ", cand.replace(".", "")).strip()
    tz_m = re.search(r"([+-]\d{2}):?(\d{2})$", s)
    tz_suffix = f"{tz_m.group(1)}:{tz_m.group(2)}" if tz_m else "Z"
    for fmt in _DATE_FORMATS:
        try:
            d = datetime.strptime(cand, fmt).date().isoformat()
            return d, f"{d}T00:00:00{tz_suffix}"
        except ValueError:
            continue
    return None


def compute_content_hash(source_name: str, doc_kind: str, url: str,
                         title: str, published_date: str) -> str:
    """Stable identity hash (excludes body, so detail enrichment never duplicates).

    With ``source_name="sebi"`` this is exactly
    ``sha256_text(f"sebi|{doc_kind}|{url}|{title}|{published_date}")``.
    """
    return sha256_text(f"{source_name}|{doc_kind}|{url}|{title}|{published_date}")


def _abs_url(url: str, base: str = BASE + "/") -> str:
    return urljoin(base, _html.unescape(str(url)).strip())


def _category_key(kind: str) -> str | None:
    k = (kind or "").strip().lower()
    if k in CATEGORIES:
        return k
    return _SINGULAR_TO_PLURAL.get(k)


def _singular_kind(kind: str) -> str:
    key = _category_key(kind)
    return CATEGORIES[key]["doc_kind"] if key else (kind or "").strip().lower()


# --------------------------------------------------------------------------- #
# Listing parser
# --------------------------------------------------------------------------- #
def extract_total_pages(html_text: str) -> int:
    """``<input ... name='totalpage' value=6>`` (any quoting/order) -> 6; default 1."""
    for tag in _INPUT_TAG_RE.findall(html_text or ""):
        if not re.search(r"""\bname\s*=\s*(?:"totalpage"|'totalpage'|totalpage\b)""", tag, re.I):
            continue
        m = re.search(r"""\bvalue\s*=\s*(?:"(\d+)"|'(\d+)'|(\d+))""", tag, re.I)
        if m:
            return max(1, int(next(g for g in m.groups() if g is not None)))
    return 1


def parse_listing_page(html_text: str, doc_kind: str = "circular",
                       base_url: str = BASE + "/") -> list[dict]:
    """Parse one ajax listing page -> [{title, url, published_date, ...}].

    Rows are ``<tr><td>Dec 31, 2024</td><td><a href=...>Title</a></td></tr>``;
    single-quoted, double-quoted and unquoted ``href`` are all handled.
    """
    singular = _singular_kind(doc_kind)
    plural = _category_key(doc_kind) or singular
    items: list[dict] = []

    def _add(href: str, inner: str, date_text: str | None) -> None:
        title = _clean_text(inner)
        href = _html.unescape((href or "").strip())
        if not title or not href or href.startswith(("#", "javascript:")):
            return
        parsed = parse_date_text(date_text) if date_text else None
        item: dict = {
            "url": _abs_url(href, base_url),
            "title": title,
            "source_name": SOURCE_NAME,
            "doc_kind": singular,
            "timestamp_origin": "source",
            "extra": {"category": plural},
        }
        if parsed:
            item["published_date"], item["published_at"] = parsed
        items.append(item)

    for row_m in _ROW_RE.finditer(html_text or ""):
        row = row_m.group(1)
        anchors = list(_HREF_RE.finditer(row))
        if not anchors:
            continue
        dm = _DATE_RE.search(_clean_text(row))
        date_text = dm.group(0) if dm else None
        for am in anchors:
            href = am.group(1) or am.group(2) or am.group(3)
            _add(href, am.group(4), date_text)

    if not items:
        # Fallback: anchors outside <tr> rows, date in the preceding text.
        for am in _HREF_RE.finditer(html_text or ""):
            href = am.group(1) or am.group(2) or am.group(3)
            window = _clean_text((html_text or "")[max(0, am.start() - 200):am.start()])
            dates = _DATE_RE.findall(window)
            if not dates:
                continue
            _add(href, am.group(4), dates[-1])
    return items


# --------------------------------------------------------------------------- #
# Detail parser
# --------------------------------------------------------------------------- #
def _extract_pdf_url(html_text: str) -> str | None:
    m = _PDF_ABS_RE.search(html_text or "")
    if m:
        ref = m.group(0).rstrip(").,;")
        idx = ref.lower().find("sebi_data/attachdocs/")
        return BASE + "/" + ref[idx:] if idx >= 0 else ref
    m = _PDF_REL_RE.search(html_text or "")
    if m:
        return BASE + "/" + m.group(0).rstrip(").,;").lstrip("/")
    return None


def _extract_container(html_text: str, tag: str, class_token: str) -> str | None:
    open_re = re.compile(
        rf"""<{tag}\b[^>]*\bclass\s*=\s*(?:"[^"]*{re.escape(class_token)}[^"]*"|'[^']*{re.escape(class_token)}[^']*'|{re.escape(class_token)}[^\s>]*)\b[^>]*>""",
        re.I,
    )
    m = open_re.search(html_text or "")
    if not m:
        return None
    depth, pos = 1, m.end()
    for t in re.finditer(rf"<(/?){tag}\b[^>]*>", (html_text or "")[pos:], re.I):
        if t.group(1):
            depth -= 1
            if depth == 0:
                return html_text[m.end():pos + t.start()]
        else:
            depth += 1
    return html_text[m.end():]


def parse_detail_page(html_text: str) -> dict:
    """Detail -> {body (capped 15k), pdf_url, timestamp_origin}.

    Body prefers ``div.mid_content`` / ``section.main_section`` (script,
    style, nav and footer chrome excluded); otherwise the cleaned page
    body with the same chrome removed. ``pdf_url`` resolves the first
    ``sebi_data/attachdocs/...pdf`` (often inside an ``<iframe>``).
    """
    html_text = html_text or ""
    inner = None
    for tag, token in (("div", "mid_content"), ("section", "main_section"),
                       ("div", "main_section"), ("section", "mid_content")):
        inner = _extract_container(html_text, tag, token)
        if inner:
            break
    body = _clean_text(_strip_chrome(inner)) if inner else _clean_text(_strip_chrome(html_text))
    return {
        "body": truncate_body(body),
        "pdf_url": _extract_pdf_url(html_text),
        "timestamp_origin": "source",
    }


# --------------------------------------------------------------------------- #
# RSS parser
# --------------------------------------------------------------------------- #
def _infer_doc_kind(link: str, fallback: str | None) -> str:
    if fallback:
        return _singular_kind(fallback)
    low = (link or "").lower()
    if "consultation" in low:
        return "consultation_paper"
    if "circular" in low:
        return "circular"
    if "press" in low:
        return "press_release"
    if "order" in low or "enforcement" in low:
        return "order"
    return "press_release"


def parse_rss(xml_text: str, doc_kind: str | None = None,
              source_name: str = SOURCE_NAME) -> list[dict]:
    """Parse SEBI RSS 2.0 (``sebirss.xml``) -> dated items (kind inferred from link)."""
    items: list[dict] = []
    if not xml_text or not str(xml_text).strip():
        return items
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items
    for node in root.iter("item"):
        def _t(tag: str) -> str:
            el = node.find(tag)
            if el is None:
                el = node.find(f"{{*}}encoded") if tag == "description" else None
            return (el.text or "").strip() if el is not None and el.text else ""

        link = _t("link") or _t("guid")
        title = _clean_text(_t("title"))
        if not link or not title:
            continue
        kind = _infer_doc_kind(link, doc_kind)
        item: dict = {
            "url": _abs_url(link),
            "title": title,
            "source_name": source_name,
            "doc_kind": kind,
            "timestamp_origin": "source",
            "body": truncate_body(_clean_text(_strip_chrome(_t("description")))) or None,
            "extra": {"guid": _t("guid") or link, "category": _category_key(kind) or kind},
        }
        parsed = parse_date_text(_t("pubDate"))
        if parsed:
            item["published_date"], item["published_at"] = parsed
        items.append(item)
    return items


# --------------------------------------------------------------------------- #
# Tagger (CompanySectorTagger + SEBI regulatory keywords; graceful empty)
# --------------------------------------------------------------------------- #
def load_tagger(db_path: str | Path | None = None) -> CompanySectorTagger:
    """``CompanySectorTagger.from_db()`` with a graceful empty fallback."""
    try:
        return CompanySectorTagger.from_db(db_path)
    except Exception:  # noqa: BLE001 - from_db is fail-closed; belt and braces
        return CompanySectorTagger([])


def tag_text(text: str, tagger: CompanySectorTagger | None = None) -> dict:
    """-> {symbols, isins, sectors} merging company tags + SEBI keywords."""
    symbols: list[str] = []
    isins: list[str] = []
    sectors: set[str] = set()
    if tagger is not None and text:
        try:
            symbols, isins, co_sectors = tagger.tag(text)
            sectors.update(co_sectors)
        except Exception:  # noqa: BLE001 - tagging must never break a fetch
            symbols, isins = [], []
    low = (text or "").lower()
    if low:
        for tag, patterns in _KEYWORD_RES.items():
            if any(p.search(low) for p in patterns):
                sectors.add(tag)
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
    if isinstance(resp, bytes):
        return resp.decode("utf-8", errors="replace")
    text = getattr(resp, "text", None)
    if text:
        return text
    content = getattr(resp, "content", "") or ""
    return content.decode("utf-8", errors="replace") if isinstance(content, bytes) else str(content)


class _DefaultHttp:
    """Sessionful default client so the JSESSIONID cookie carries over."""

    def __init__(self):
        self._session = None

    def _s(self):
        if self._session is None:
            self._session = _make_session()
        return self._session

    def get(self, url, **kw):
        return _resp_text(self._s().get(url, timeout=kw.get("timeout", 30)))

    def post(self, url, data=None, headers=None, **kw):
        return _resp_text(self._s().post(url, data=data or {}, headers=headers,
                                         timeout=kw.get("timeout", 30)))


def _call_post(fn, url, data, headers):
    """Call an injected post with whatever signature it declares."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    positional = [p for p in params.values()
                  if p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    if "headers" in params or has_var_kw:
        return fn(url, data=data, headers=headers)
    if len(positional) >= 3:
        return fn(url, data, headers)
    if len(positional) == 2:
        return fn(url, data=data) if "data" in params else fn(url, data)
    return fn(url)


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


def _coerce_date(value) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value).strip()[:10])


def _iter_year_chunks(start: date, end: date):
    """Split [start, end] at Jan-1 boundaries so each ajax query stays small."""
    cur = start
    while cur <= end:
        chunk_end = min(end, date(cur.year, 12, 31))
        yield cur, chunk_end
        cur = date(chunk_end.year + 1, 1, 1)


def _listing_form(cfg: dict, from_d: date, to_d: date, page: int) -> dict:
    return {
        "nextValue": str(page),
        "next": "s" if page == 1 else "n",
        "search": "",
        "fromDate": from_d.strftime("%d-%m-%Y"),
        "toDate": to_d.strftime("%d-%m-%Y"),
        "fromYear": "",
        "toYear": "",
        "deptId": "-1",
        "sid": cfg["sid"],
        "ssid": cfg["ssid"],
        "smid": "0",
        "ssidhidden": cfg["ssid"],
        "intmid": "-1",
        "sText": cfg["sText"],
        "ssText": cfg["ssText"],
        "smText": "",
        "doDirect": "-1" if page == 1 else str(page - 1),
    }


def _enrich_details(items: list[dict], fetch_detail: bool, http_get,
                    delay: float, retries: int, sleeper) -> list[dict]:
    if not fetch_detail:
        return items
    get = http_get or _DefaultHttp().get
    for item in items:
        if delay:
            sleeper(delay)
        try:
            html_text = _with_retry(lambda u=item["url"]: _resp_text(get(u)),
                                    retries=retries, sleeper=sleeper)
            detail = parse_detail_page(html_text)
            for key in ("body", "pdf_url"):
                if detail.get(key):
                    item[key] = detail[key]
        except Exception as exc:  # noqa: BLE001 - one bad detail must not kill the run
            print(f"sebi_archive_fetcher: detail fetch failed for {item.get('url')}: {exc}")
    return items


def fetch_category(kind: str, start, end, *, fetch_detail: bool = True,
                   max_pages: int = 0, delay: float = DEFAULT_DELAY_S,
                   http_get=None, http_post=None, sleeper=time.sleep,
                   retries: int = 3) -> list[dict]:
    """Fetch one category (``circulars``/``press_releases``/``orders``/
    ``consultation_papers``, singular also accepted) over [start, end].

    ``max_pages=0`` means every page (``totalpage`` from the first ajax
    response). Pagination: page 1 ``next="s"``, then ``next="n"``.
    """
    key = _category_key(kind)
    if key is None:
        raise ValueError(f"unknown SEBI category {kind!r} (use {', '.join(CATEGORY_KINDS)})")
    cfg = CATEGORIES[key]
    start_d, end_d = _coerce_date(start), _coerce_date(end)
    client = None
    if http_get is None or http_post is None:
        client = _DefaultHttp()
    get = http_get or client.get
    post = http_post or client.post

    # Establishes the JSESSIONID cookie the ajax endpoint requires.
    try:
        _resp_text(get(cfg["listing_url"]))
    except Exception as exc:  # noqa: BLE001 - injected fakes may not serve the warmup
        print(f"sebi_archive_fetcher: listing warmup failed ({key}): {exc}")

    items: list[dict] = []
    seen: set[str] = set()
    for chunk_start, chunk_end in _iter_year_chunks(start_d, end_d):
        total_pages: int | None = None
        page = 1
        while True:
            if max_pages and page > max_pages:
                break
            if total_pages is not None and page > total_pages:
                break
            form = _listing_form(cfg, chunk_start, chunk_end, page)
            headers = {
                "X-Requested-With": "XMLHttpRequest",
                "Referer": cfg["listing_url"],
                "Origin": BASE,
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            }
            try:
                body = _with_retry(
                    lambda f=form, h=headers: _resp_text(_call_post(post, AJAX_URL, f, h)),
                    retries=retries, sleeper=sleeper)
            except Exception as exc:  # noqa: BLE001
                print(f"sebi_archive_fetcher: ajax failed ({key} p{page}): {exc}")
                break
            if not body:
                break
            if total_pages is None:
                obs = extract_total_pages(body)
                if max_pages:
                    obs = min(obs, max_pages)
                total_pages = obs
            page_items = parse_listing_page(body, cfg["doc_kind"])
            fresh = [it for it in page_items if it["url"] not in seen]
            if not fresh:
                break
            for it in fresh:
                seen.add(it["url"])
            items.extend(it for it in fresh
                         if not it.get("published_date")
                         or start_d.isoformat() <= it["published_date"] <= end_d.isoformat())
            if total_pages is not None and page >= total_pages:
                break
            page += 1
            if delay:
                sleeper(delay)
    return _enrich_details(items, fetch_detail, get, delay, retries, sleeper)


def fetch_rss_items(*, http_get=None, retries: int = 3, sleeper=time.sleep) -> list[dict]:
    """Fast daily check: parse the live SEBI RSS feed."""
    get = http_get or _DefaultHttp().get
    xml_text = _with_retry(lambda: _resp_text(get(RSS_URL)), retries=retries, sleeper=sleeper)
    return parse_rss(xml_text)


def fetch_range(start, end, kinds: tuple[str, ...] = CATEGORY_KINDS, *,
                rss_only: bool = False, fetch_detail: bool = True,
                max_pages: int = 0, delay: float = DEFAULT_DELAY_S,
                http_get=None, http_post=None, sleeper=time.sleep,
                retries: int = 3) -> list[dict]:
    """Fetch items in [start, end]; ajax listing per category, or RSS-only."""
    start_d, end_d = _coerce_date(start), _coerce_date(end)
    items: list[dict] = []
    if rss_only:
        try:
            for it in fetch_rss_items(http_get=http_get, retries=retries, sleeper=sleeper):
                if not it.get("published_date") or start_d.isoformat() <= it["published_date"] <= end_d.isoformat():
                    items.append(it)
        except Exception as exc:  # noqa: BLE001
            print(f"sebi_archive_fetcher: RSS fetch failed: {exc}")
        return items
    for kind in kinds:
        try:
            got = fetch_category(kind, start_d, end_d, fetch_detail=fetch_detail,
                                 max_pages=max_pages, delay=delay, http_get=http_get,
                                 http_post=http_post, sleeper=sleeper, retries=retries)
        except Exception as exc:  # noqa: BLE001
            print(f"sebi_archive_fetcher: {kind} failed: {exc}")
            continue
        items.extend(got)
    return items


# --------------------------------------------------------------------------- #
# Row building + w4_store writes (Protocol A lives in w4_store)
# --------------------------------------------------------------------------- #
def _json_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
        except json.JSONDecodeError:
            return [s]
        return list(parsed) if isinstance(parsed, list) else []
    return list(value) if isinstance(value, (list, tuple, set)) else []


def _iso_date_of(item: dict) -> str | None:
    for candidate in (item.get("published_date"), item.get("published_at")):
        iso = ensure_iso_date(candidate)
        if iso:
            return iso
        parsed = parse_date_text(str(candidate)) if candidate else None
        if parsed:
            return parsed[0]
    return None


def build_dated_items(items, tagger: CompanySectorTagger | None = None,
                      fetched_at: str | None = None) -> list[dict]:
    """Normalise fetched items -> ``w4_store`` dicts (stable ``content_hash``).

    Items without a parseable date, url or title are skipped (the store
    builder would raise on them); everything else is dated ``source``.
    """
    fetched = fetched_at or utc_now_iso()
    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = _abs_url(str(item.get("url") or ""))
        title = _clean_text(str(item.get("title") or ""))
        if not url or not title:
            continue
        pdate = _iso_date_of(item)
        if not pdate:
            continue
        pat_raw = str(item.get("published_at") or "").strip()
        parsed_pat = parse_date_text(pat_raw) if pat_raw else None
        if parsed_pat and "T" not in pat_raw and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", pat_raw):
            pat = parsed_pat[1]
        elif pat_raw and ensure_iso_date(pat_raw):
            pat = pat_raw if "T" in pat_raw else f"{pdate}T00:00:00Z"
        else:
            pat = f"{pdate}T00:00:00Z"
        body_raw = str(item.get("body") or "")
        body = truncate_body(_clean_text(body_raw) if "<" in body_raw else body_raw)
        doc_kind = _singular_kind(str(item.get("doc_kind") or "press_release"))
        source = str(item.get("source_name") or SOURCE_NAME)
        tags = tag_text(f"{title}\n{body}", tagger)
        symbols = sorted(set(_json_list(item.get("symbols_json") or item.get("symbols"))) | set(tags["symbols"]))
        isins = sorted(set(_json_list(item.get("isins_json") or item.get("isins"))) | set(tags["isins"]))
        sectors = sorted(set(_json_list(item.get("sectors_json") or item.get("sectors"))) | set(tags["sectors"]))
        extra = dict(item["extra"]) if isinstance(item.get("extra"), dict) else {}
        if "category" not in extra:
            extra["category"] = _category_key(doc_kind) or doc_kind
        out.append({
            "source_name": source,
            "doc_kind": doc_kind,
            "published_at": pat,
            "published_date": pdate,
            "timestamp_origin": str(item.get("timestamp_origin") or "source"),
            "fetched_at": str(item.get("fetched_at") or fetched),
            "url": url,
            "pdf_url": item.get("pdf_url") or None,
            "title": title,
            "body": body or None,
            "content_hash": str(item.get("content_hash") or
                                compute_content_hash(source, doc_kind, url, title, pdate)),
            "symbols": symbols,
            "isins": isins,
            "sectors": sectors,
            "extra": extra,
        })
    return out


def _run_id(run_id: str | None) -> str:
    return run_id or f"w4-sebi-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"


_SCRIPT_PATH = "reality_engine/ingestion/sebi_archive_fetcher.py"


def write_sebi_store(items, db_path, *, tagger: CompanySectorTagger | None = None,
                     fetched_at: str | None = None, run_id: str | None = None,
                     notes: str = "") -> Path:
    """Fresh Protocol-A build via ``w4_store.write_dated_store``. Returns Path."""
    dated = build_dated_items(items, tagger=tagger, fetched_at=fetched_at)
    return write_dated_store(Path(db_path), dated, run_id=_run_id(run_id),
                              script_path=_SCRIPT_PATH, notes=notes)


def merge_sebi_store(items, db_path, *, tagger: CompanySectorTagger | None = None,
                     fetched_at: str | None = None, run_id: str | None = None,
                     notes: str = "") -> Path:
    """Merge into an existing store via ``w4_store.merge_into_store``. Returns Path."""
    dated = build_dated_items(items, tagger=tagger, fetched_at=fetched_at)
    return merge_into_store(Path(db_path), dated, run_id=_run_id(run_id),
                            script_path=_SCRIPT_PATH, notes=notes)


def upsert_sebi_store(items, db_path, *, tagger: CompanySectorTagger | None = None,
                      fetched_at: str | None = None, run_id: str | None = None,
                      notes: str = "") -> Path:
    """Write if the store is missing, else merge (rebuild). Returns Path."""
    path = Path(db_path)
    if path.is_file():
        return merge_sebi_store(items, path, tagger=tagger, fetched_at=fetched_at,
                                run_id=run_id, notes=notes)
    return write_sebi_store(items, path, tagger=tagger, fetched_at=fetched_at,
                            run_id=run_id, notes=notes)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="SEBI dated archive fetcher (T-285, W4 Protocol A via w4_store)")
    ap.add_argument("--start", default="2021-01-01", help="start date YYYY-MM-DD")
    ap.add_argument("--end", default=date.today().isoformat(), help="end date YYYY-MM-DD")
    ap.add_argument("--out", default=str(W4_ROOT / "sebi_dated.db"),
                    help="output SQLite store (merged + rebuilt via Protocol A)")
    ap.add_argument("--kinds", default=",".join(CATEGORY_KINDS),
                    help="comma list: " + ",".join(CATEGORY_KINDS))
    ap.add_argument("--rss-only", action="store_true",
                    help="live RSS feed only (fast daily check)")
    ap.add_argument("--no-detail", dest="no_detail", action="store_true",
                    help="listing only, skip detail pages (fast; default fetches detail)")
    ap.add_argument("--max-pages", type=int, default=0,
                    help="cap ajax pages per category per year-chunk (0 = all pages)")
    ap.add_argument("--delay", type=float, default=DEFAULT_DELAY_S,
                    help="polite delay seconds between page/detail fetches")
    args = ap.parse_args(argv)

    kinds: list[str] = []
    for raw in str(args.kinds).split(","):
        key = _category_key(raw) if raw.strip() else None
        if raw.strip() and key is None:
            ap.error(f"unknown kinds: {raw.strip()!r} (use {','.join(CATEGORY_KINDS)})")
        if key and key not in kinds:
            kinds.append(key)
    start, end = _coerce_date(args.start), _coerce_date(args.end)
    tagger = load_tagger()
    items = fetch_range(start, end, tuple(kinds), rss_only=args.rss_only,
                        fetch_detail=not args.no_detail, max_pages=args.max_pages,
                        delay=args.delay)
    if not items:
        print("sebi_archive_fetcher: no items fetched; store unchanged")
        return 0
    out = upsert_sebi_store(
        items, args.out, tagger=tagger,
        run_id=_run_id(None),
        notes=(f"sebi archive {start.isoformat()}..{end.isoformat()} kinds={','.join(kinds)} "
               f"rss_only={args.rss_only} detail={not args.no_detail} max_pages={args.max_pages}"))
    print(f"sebi_archive_fetcher: wrote {len(items):,} fetched item(s) to {out} "
          f"({len(kinds)} kind(s), rss_only={args.rss_only}, detail={not args.no_detail})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
