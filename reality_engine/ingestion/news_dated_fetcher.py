"""W4 News, Exchange & Regulator RSS feeds + BS/MC dated sitemaps fetcher (T-288).

Builds ``D:/RealityEngine/w4_sources/news_dated.db`` via
``reality_engine.ingestion.w4_store`` (SSD Protocol A, ``docs/SSD_WRITE_PROTOCOL.md``
A) — no store boilerplate of its own and no 30-day prune, so 2021-2026 history
stays backtestable.

    python -m reality_engine.ingestion.news_dated_fetcher \
        --start 2021-01-01 --end 2026-12-09 \
        --out D:/RealityEngine/w4_sources/news_dated.db \
        [--mode all|rss|sitemaps] [--sitemap-sources bs,mc] \
        [--max-months-per-year N] [--delay 0.25]

Two item families:

1. **Live RSS** (12 feeds below, all verified HTTP 200 on 2026-12-09).
   ``pubDate``/``published`` is parsed from RFC-822 (``+0530``, ``GMT``),
   ISO-8601, and the exchange format ``%d-%b-%Y %H:%M:%S``
   (``09-Dec-2026 18:08:43``, BSE/NSE). A parsed source date gives
   ``timestamp_origin="source"``; an undated item is stamped
   ``timestamp_origin="fetch"`` (fetch time) and therefore never enters a
   2021-2025 backtest at face value. Moneycontrol ``/rss/*.xml`` feeds are
   deliberately excluded: they froze in Apr 2024, so MC history comes from
   dated sitemaps instead.
2. **Dated sitemaps 2021-2026** (Business Standard + Moneycontrol yearly
   sitemap indexes -> monthly urlsets). Each ``<url>`` row carries
   ``<loc>`` + ``<lastmod>``; ``lastmod`` becomes ``published_at``
   (``timestamp_origin="source"``) and a clean searchable ``title`` is
   derived from the URL slug, so no article HTML pages are fetched.
   URL paths are filtered to business/markets/companies/economy/industry/
   finance (MC lifestyle/religion/sports/entertainment are dropped).
   Rows without ``<lastmod>`` are skipped rather than guessed.

HTTP uses ``curl_cffi`` (``impersonate="chrome120"``) with a ``requests``
fallback, retries with backoff, and is injectable (``http_get``) for
zero-network tests. Company/ISIN/sector tags come from
``CompanySectorTagger.from_db()``. Identity:
``content_hash = sha256_text("<source>|<doc_kind>|<url>|<title>|<published_date>")``.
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
from urllib.parse import urlparse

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
    "FEEDS", "RSS_FEEDS", "FEED_DOC_KINDS",
    "BS_PATH_FILTERS", "MC_PATH_FILTERS", "BS_SITEMAP_PATH_FILTERS",
    "MC_SITEMAP_PATH_FILTERS", "SITEMAP_SOURCES",
    "BS_SITEMAP_INDEX_TEMPLATE", "MC_SITEMAP_INDEX_TEMPLATE",
    "DEFAULT_OUT", "BODY_CHAR_LIMIT", "DEFAULT_DELAY_S",
    "parse_rss_date", "parse_feed_date", "parse_rss", "parse_feed",
    "slug_to_title", "title_from_url", "url_matches_path_filters",
    "parse_sitemap_index", "parse_sitemap_urlset",
    "compute_content_hash", "truncate_body", "tag_text", "load_tagger",
    "build_dated_items", "write_news_store", "merge_news_store",
    "upsert_news_store", "fetch_rss_feeds", "fetch_sitemap_source",
    "fetch_sitemaps", "fetch_range", "main",
]

DEFAULT_OUT = W4_ROOT / "news_dated.db"
BODY_CHAR_LIMIT = 15_000
DEFAULT_DELAY_S = 0.25

#: RSS feed key -> official URL (all verified HTTP 200, 2026-12-09).
#: Moneycontrol RSS is frozen at Apr 2024 and intentionally absent.
FEEDS: dict[str, str] = {
    "livemint": "https://www.livemint.com/rss/markets",
    "livemint_co": "https://www.livemint.com/rss/companies",
    "bs": "https://www.business-standard.com/rss/markets-106.rss",
    "businessline": "https://www.thehindubusinessline.com/markets/feeder/default.rss",
    "et": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "et_industry": "https://economictimes.indiatimes.com/industry/rssfeeds/13352306.cms",
    "ndtvprofit": "https://www.ndtvprofit.com/rss",
    "cnbc_mkt": "https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml",
    "bse_ann": "https://www.bseindia.com/data/xml/announcements.xml",
    "nse_circ": "https://nsearchives.nseindia.com/content/RSS/Circulars.xml",
    "nse_ann": "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml",
    "gnews_biz": "https://news.google.com/rss/search?q=India+stock+OR+SEBI+OR+RBI+OR+PLI&hl=en-IN&gl=IN&ceid=IN:en",
}
RSS_FEEDS = FEEDS

#: Feed key -> dated_items.doc_kind (exchange feeds are not news articles).
FEED_DOC_KINDS: dict[str, str] = {
    "bse_ann": "announcement",
    "nse_ann": "announcement",
    "nse_circ": "circular",
}

#: Business Standard business/equity-relevant URL path fragments.
BS_PATH_FILTERS: tuple[str, ...] = (
    "/companies/", "/markets/", "/economy/", "/industry/", "/finance/",
    "/article/companies/", "/article/markets/", "/article/economy-policy/",
    "/article/finance/",
)
BS_SITEMAP_PATH_FILTERS = BS_PATH_FILTERS

#: Moneycontrol business/equity-relevant URL path fragments. Lifestyle,
#: religion, sports and entertainment paths never match these.
MC_PATH_FILTERS: tuple[str, ...] = (
    "/news/business/", "/news/companies/", "/news/economy/", "/news/markets/",
)
MC_SITEMAP_PATH_FILTERS = MC_PATH_FILTERS

BS_SITEMAP_INDEX_TEMPLATE = "https://www.business-standard.com/sitemap/year-{year}.xml"
MC_SITEMAP_INDEX_TEMPLATE = "https://www.moneycontrol.com/news/index-sitemap-{year}.xml"

#: Sitemap source key -> config. ``moneycontrol`` is the stored source_name
#: for the ``mc`` sitemap source (its RSS feeds are frozen, see module doc).
SITEMAP_SOURCES: dict[str, dict] = {
    "bs": {
        "source_name": "bs",
        "index_url_template": BS_SITEMAP_INDEX_TEMPLATE,
        "path_filters": BS_PATH_FILTERS,
    },
    "mc": {
        "source_name": "moneycontrol",
        "index_url_template": MC_SITEMAP_INDEX_TEMPLATE,
        "path_filters": MC_PATH_FILTERS,
    },
}
_SITEMAP_ALIASES = {
    "bs": "bs", "business-standard": "bs", "business_standard": "bs",
    "businessstandard": "bs",
    "mc": "mc", "moneycontrol": "mc", "money-control": "mc",
    "money_control": "mc",
}
_SOURCE_NAME_ALIASES = {"mc": "moneycontrol", "business-standard": "bs",
                        "business_standard": "bs"}

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_DATE_FORMATS = (
    "%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z",
    "%a, %d %b %Y %H:%M %z", "%a, %d %b %Y %H:%M", "%a, %d %b %Y %H:%M:%S",
    "%d %b %Y %H:%M:%S %z", "%d %b %Y %H:%M:%S", "%d %b %Y",
    "%d-%b-%Y %H:%M:%S %z", "%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M",
    "%d-%b-%Y", "%d-%b-%y %H:%M:%S", "%d-%b-%y",
    "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
    "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d",
    "%d %B %Y %H:%M:%S", "%d %B %Y",
)
_SLUG_EXT_RE = re.compile(r"\.(?:html?|cms|xml|aspx?)$", re.I)
_SLUG_TAIL_RE = re.compile(r"([_-])(\d+)$")


# --------------------------------------------------------------------------- #
# Text / date helpers
# --------------------------------------------------------------------------- #
def _clean_text(fragment: str | None) -> str:
    if not fragment:
        return ""
    s = _html.unescape(str(fragment))
    s = _TAG_RE.sub(" ", s)
    return _WS_RE.sub(" ", s).strip()


def truncate_body(text: str | None, limit: int = BODY_CHAR_LIMIT) -> str:
    """Cap body text cleanly at a word boundary (no mid-word cuts)."""
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    cut = t[:limit]
    space = cut.rfind(" ")
    return cut[:space].rstrip() if space > limit // 2 else cut.rstrip()


def parse_rss_date(value) -> tuple[str, str] | None:
    """Parse a feed date -> ``(published_date, published_at)`` or ``None``.

    Handles RFC-822 (``Tue, 09 Dec 2026 10:00:00 +0530`` / ``GMT``),
    ISO-8601 (``2024-12-31T23:55:40+05:30``, trailing ``Z``), and the
    BSE/NSE exchange format ``%d-%b-%Y %H:%M:%S``
    (``09-Dec-2026 18:08:43``). The date is the source-local date written
    in the value; offsets never shift it across days.
    """
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        dt = None
    if dt is not None:
        return dt.date().isoformat(), dt.isoformat()
    iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
    try:
        dt = datetime.fromisoformat(iso)
        return dt.date().isoformat(), dt.isoformat()
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        if dt.tzinfo is not None:
            return dt.date().isoformat(), dt.isoformat()
        pat = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        return dt.date().isoformat(), pat
    return None


parse_feed_date = parse_rss_date


def slug_to_title(url: str) -> str:
    """Derive a clean headline from an article URL slug.

    ``.../wipro-on-job-cuts-124013100978_1.html`` -> ``"Wipro on job cuts"``:
    the extension and trailing numeric article IDs (``_1``, ``-124013100978``)
    are stripped, ``-``/``_`` become spaces, and the first letter is
    capitalised. A short trailing number that is not an article ID
    (e.g. a year) is kept.
    """
    if not url:
        return ""
    parts = [p for p in urlparse(str(url)).path.split("/") if p]
    if not parts:
        return ""
    seg = _SLUG_EXT_RE.sub("", parts[-1])
    while True:
        m = _SLUG_TAIL_RE.search(seg)
        if not m:
            break
        sep, digits = m.group(1), m.group(2)
        # Underscore tails are always article/edition IDs (_1, _12345);
        # hyphen tails only when long enough to be an article ID.
        if sep == "_" or len(digits) >= 6:
            seg = seg[:m.start()]
        else:
            break
    title = _WS_RE.sub(" ", re.sub(r"[-_]+", " ", seg)).strip(" .,-")
    if not title:
        return ""
    return title[:1].upper() + title[1:]


title_from_url = slug_to_title


def url_matches_path_filters(url: str, path_filters) -> bool:
    """True when the URL path contains any filter fragment."""
    if not path_filters:
        return True
    path = urlparse(str(url)).path
    return any(f in path for f in path_filters)


def _localname(tag) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _xml_root(xml_text):
    if xml_text is None:
        return None
    data = xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text
    if not data or not str(data).strip():
        return None
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        return None


def _child_map(elem) -> dict[str, tuple[str, dict]]:
    """direct-child localname -> (text, attrib); first occurrence wins."""
    out: dict[str, tuple[str, dict]] = {}
    for child in elem:
        name = _localname(child.tag)
        if name and name not in out:
            out[name] = (("".join(child.itertext()) or "").strip(), dict(child.attrib))
    return out


def _child_text(fields: dict, *names: str) -> str:
    for n in names:
        if fields.get(n, ("", {}))[0]:
            return fields[n][0]
    return ""


# --------------------------------------------------------------------------- #
# RSS parsing
# --------------------------------------------------------------------------- #
def parse_rss(xml_text, source_name: str = "livemint", *,
              doc_kind: str | None = None,
              fetched_at: str | None = None) -> list[dict]:
    """Parse an RSS 2.0 / Atom feed -> raw dated-item dicts (zero network).

    Each ``<item>``/``<entry>`` yields ``title`` (or a slug-derived title),
    ``url``, cleaned ``body``, ``published_at``/``published_date`` and
    ``timestamp_origin`` (``"source"`` when the feed dates the item,
    ``"fetch"`` with the fetch time otherwise). Items with no URL are
    skipped; malformed XML yields ``[]``.
    """
    root = _xml_root(xml_text)
    if root is None:
        return []
    kind = doc_kind or FEED_DOC_KINDS.get(source_name, "article")
    fetched = fetched_at or utc_now_iso()
    items: list[dict] = []
    for elem in root.iter():
        if _localname(elem.tag) not in ("item", "entry"):
            continue
        fields = _child_map(elem)
        url = _child_text(fields, "link")
        if not url:
            for name in ("link",):
                href = fields.get(name, ("", {}))[1].get("href", "")
                if href:
                    url = href
                    break
        if not url:
            url = _child_text(fields, "guid")
        url = _html.unescape(url).strip()
        if not url:
            continue
        title = _clean_text(_child_text(fields, "title")) or slug_to_title(url)
        if not title:
            continue
        body = truncate_body(_clean_text(
            _child_text(fields, "description", "summary", "content")))
        raw_date = _child_text(fields, "pubdate", "published", "updated", "date")
        parsed = parse_rss_date(raw_date) if raw_date else None
        if parsed:
            published_date, published_at = parsed
            origin = "source"
        else:
            published_at = fetched
            published_date = ensure_iso_date(fetched) or utc_now_iso()[:10]
            origin = "fetch"
        items.append({
            "source_name": source_name,
            "doc_kind": kind,
            "published_at": published_at,
            "published_date": published_date,
            "timestamp_origin": origin,
            "fetched_at": fetched,
            "url": url,
            "title": title,
            "body": body or None,
            "extra": {"feed": source_name},
        })
    return items


parse_feed = parse_rss


# --------------------------------------------------------------------------- #
# Sitemap parsing (Business Standard + Moneycontrol)
# --------------------------------------------------------------------------- #
def _canonical_sitemap_source(source: str) -> str:
    key = _SITEMAP_ALIASES.get(str(source).strip().lower())
    if key is None:
        raise ValueError(
            f"unknown sitemap source: {source!r} (use bs,mc)")
    return key


def _source_filters(source_name: str, path_filters) -> tuple[str, ...] | None:
    if path_filters is not None:
        return tuple(path_filters)
    key = _SITEMAP_ALIASES.get(str(source_name).strip().lower(), "")
    if key == "bs":
        return BS_PATH_FILTERS
    if key == "mc":
        return MC_PATH_FILTERS
    return None


def parse_sitemap_index(xml_text) -> list[str]:
    """Parse a ``<sitemapindex>`` -> monthly sitemap URLs (order preserved)."""
    root = _xml_root(xml_text)
    if root is None:
        return []
    urls: list[str] = []
    for elem in root.iter():
        if _localname(elem.tag) != "sitemap":
            continue
        loc = _child_text(_child_map(elem), "loc")
        if loc:
            urls.append(_html.unescape(loc).strip())
    return urls


def parse_sitemap_urlset(xml_text, source_name: str = "bs", *,
                         path_filters=None, start=None, end=None,
                         fetched_at: str | None = None) -> list[dict]:
    """Parse a monthly ``<urlset>`` -> raw dated-item dicts (zero network).

    Each ``<url>`` is kept when its path matches the source's business
    filters (``BS_PATH_FILTERS`` / ``MC_PATH_FILTERS`` unless overridden),
    its ``<lastmod>`` parses (that becomes ``published_at`` with
    ``timestamp_origin="source"``), and its slug yields a title. ``start`` /
    ``end`` (date or ``YYYY-MM-DD``) filter inclusively on the lastmod date.
    Rows without ``<lastmod>`` are skipped — never guessed.
    """
    root = _xml_root(xml_text)
    if root is None:
        return []
    canonical = _SOURCE_NAME_ALIASES.get(
        str(source_name).strip().lower(), str(source_name).strip().lower())
    filters = _source_filters(source_name, path_filters)
    start_d = _coerce_date(start) if start is not None else None
    end_d = _coerce_date(end) if end is not None else None
    fetched = fetched_at or utc_now_iso()
    items: list[dict] = []
    for elem in root.iter():
        if _localname(elem.tag) != "url":
            continue
        fields = _child_map(elem)
        loc = _html.unescape(_child_text(fields, "loc")).strip()
        if not loc or not url_matches_path_filters(loc, filters):
            continue
        lastmod = _child_text(fields, "lastmod")
        parsed = parse_rss_date(lastmod) if lastmod else None
        if parsed is None:
            continue
        published_date, published_at = parsed
        if start_d and published_date < start_d.isoformat():
            continue
        if end_d and published_date > end_d.isoformat():
            continue
        title = slug_to_title(loc)
        if not title:
            continue
        items.append({
            "source_name": canonical,
            "doc_kind": "article",
            "published_at": published_at,
            "published_date": published_date,
            "timestamp_origin": "source",
            "fetched_at": fetched,
            "url": loc,
            "title": title,
            "body": None,
            "extra": {"feed": canonical, "via": "sitemap"},
        })
    return items


# --------------------------------------------------------------------------- #
# Tagger
# --------------------------------------------------------------------------- #
def load_tagger(db_path: str | Path | None = None) -> CompanySectorTagger:
    """``CompanySectorTagger.from_db()`` with a graceful empty fallback."""
    try:
        return CompanySectorTagger.from_db(db_path)
    except Exception:  # noqa: BLE001 - from_db is fail-closed; belt and braces
        return CompanySectorTagger([])


def tag_text(text: str, tagger: CompanySectorTagger | None = None) -> dict:
    """-> {symbols, isins, sectors} from the tagger; empty when unavailable."""
    if tagger is None or not text:
        return {"symbols": [], "isins": [], "sectors": []}
    try:
        symbols, isins, sectors = tagger.tag(text)
    except Exception:  # noqa: BLE001 - tagging must never break a fetch
        return {"symbols": [], "isins": [], "sectors": []}
    return {"symbols": list(symbols), "isins": list(isins),
            "sectors": list(sectors)}


# --------------------------------------------------------------------------- #
# HTTP layer (curl_cffi chrome120 -> requests fallback; injectable for tests)
# --------------------------------------------------------------------------- #
def _make_session():
    try:  # Preferred: browser TLS fingerprint.
        from curl_cffi import requests as _cr  # type: ignore
        try:
            return _cr.Session(impersonate="chrome120", verify=False)  # type: ignore[call-arg]
        except TypeError:
            return _cr.Session(verify=False)  # type: ignore
    except Exception:
        pass
    import requests  # type: ignore
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 Chrome/120 Safari/537.36"})
    try:
        s.verify = False  # type: ignore[attr-defined]
    except Exception:
        pass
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
    """Lazy-session default GET client (no network at import time)."""

    def __init__(self):
        self._session = None

    def _s(self):
        if self._session is None:
            self._session = _make_session()
        return self._session

    def get(self, url, **kw):
        return _resp_text(self._s().get(url, timeout=kw.get("timeout", 30)))


def _call_get(fn, url: str):
    """Call an injected getter with whatever signature it declares."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    positional = [p for p in params.values()
                  if p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    if has_var_kw or "headers" in params or "timeout" in params:
        return fn(url, timeout=30)
    if positional:
        return fn(url)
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


def _fetch_text(url: str, http_get=None, retries: int = 3,
                sleeper=time.sleep) -> str:
    get = http_get or _DefaultHttp().get

    def _once() -> str:
        text = _resp_text(_call_get(get, url))
        if not text:
            raise ValueError(f"empty response for {url}")
        return text

    return _with_retry(_once, retries=retries, sleeper=sleeper)


def _coerce_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip()[:10])


# --------------------------------------------------------------------------- #
# Fetch orchestration
# --------------------------------------------------------------------------- #
def fetch_rss_feeds(feed_keys=None, *, start=None, end=None,
                    http_get=None, delay: float = 0.0, retries: int = 3,
                    sleeper=time.sleep, fetched_at: str | None = None) -> list[dict]:
    """Fetch + parse RSS feeds. ``start``/``end`` filter source-dated items.

    ``fetch``-origin items (feed stated no date) are kept regardless of the
    range: their ``published_at`` is the fetch time and ``timestamp_origin``
    already bars them from face-value backtests.
    """
    keys = list(feed_keys) if feed_keys else list(FEEDS)
    fetched = fetched_at or utc_now_iso()
    start_d = _coerce_date(start) if start is not None else None
    end_d = _coerce_date(end) if end is not None else None
    items: list[dict] = []
    for i, key in enumerate(keys):
        url = FEEDS.get(key)
        if url is None:
            print(f"news_dated_fetcher: unknown RSS feed {key!r}; skipped")
            continue
        try:
            xml_text = _fetch_text(url, http_get=http_get, retries=retries,
                                   sleeper=sleeper)
            got = parse_rss(xml_text, source_name=key, fetched_at=fetched)
        except Exception as exc:  # noqa: BLE001 - one bad feed never stops the run
            print(f"news_dated_fetcher: RSS {key} failed: {exc}")
            continue
        for it in got:
            if it["timestamp_origin"] == "source":
                if start_d and it["published_date"] < start_d.isoformat():
                    continue
                if end_d and it["published_date"] > end_d.isoformat():
                    continue
            items.append(it)
        if delay and i + 1 < len(keys):
            sleeper(delay)
    return items


def fetch_sitemap_source(source: str, start, end, *,
                         http_get=None, max_months_per_year: int = 0,
                         delay: float = 0.0, retries: int = 3,
                         sleeper=time.sleep,
                         fetched_at: str | None = None) -> list[dict]:
    """Fetch one sitemap source (``bs``/``mc``) over [start, end].

    Walks the yearly index -> monthly urlsets for each year in range;
    ``max_months_per_year`` (>0) caps monthly files per year (smoke runs).
    """
    key = _canonical_sitemap_source(source)
    cfg = SITEMAP_SOURCES[key]
    start_d, end_d = _coerce_date(start), _coerce_date(end)
    fetched = fetched_at or utc_now_iso()
    items: list[dict] = []
    first_req = True
    for year in range(start_d.year, end_d.year + 1):
        index_url = cfg["index_url_template"].format(year=year)
        try:
            index_xml = _fetch_text(index_url, http_get=http_get,
                                    retries=retries, sleeper=sleeper)
        except Exception as exc:  # noqa: BLE001
            print(f"news_dated_fetcher: sitemap index {index_url} failed: {exc}")
            continue
        monthly = parse_sitemap_index(index_xml)
        if max_months_per_year and max_months_per_year > 0:
            monthly = monthly[:max_months_per_year]
        for m_url in monthly:
            if delay and not first_req:
                sleeper(delay)
            first_req = False
            try:
                xml_text = _fetch_text(m_url, http_get=http_get,
                                       retries=retries, sleeper=sleeper)
            except Exception as exc:  # noqa: BLE001 - skip the bad month, keep going
                print(f"news_dated_fetcher: sitemap {m_url} failed: {exc}")
                continue
            items.extend(parse_sitemap_urlset(
                xml_text, source_name=cfg["source_name"],
                path_filters=cfg["path_filters"], start=start_d, end=end_d,
                fetched_at=fetched))
    return items


def fetch_sitemaps(start, end, sources=("bs", "mc"), *,
                   http_get=None, max_months_per_year: int = 0,
                   delay: float = 0.0, retries: int = 3,
                   sleeper=time.sleep,
                   fetched_at: str | None = None) -> list[dict]:
    """Fetch dated sitemaps for each source in ``sources`` over [start, end]."""
    items: list[dict] = []
    for source in sources or ():
        try:
            items.extend(fetch_sitemap_source(
                source, start, end, http_get=http_get,
                max_months_per_year=max_months_per_year, delay=delay,
                retries=retries, sleeper=sleeper, fetched_at=fetched_at))
        except Exception as exc:  # noqa: BLE001
            print(f"news_dated_fetcher: sitemap source {source!r} failed: {exc}")
    return items


def fetch_range(start, end, *, mode: str = "all",
                sitemap_sources=("bs", "mc"), rss_feeds=None,
                max_months_per_year: int = 0, delay: float = DEFAULT_DELAY_S,
                http_get=None, sleeper=time.sleep, retries: int = 3,
                fetched_at: str | None = None) -> list[dict]:
    """Fetch items in [start, end]; ``mode`` is ``all``/``rss``/``sitemaps``."""
    if mode not in ("all", "rss", "sitemaps"):
        raise ValueError(f"mode must be all|rss|sitemaps, got {mode!r}")
    start_d, end_d = _coerce_date(start), _coerce_date(end)
    items: list[dict] = []
    if mode in ("all", "rss"):
        items.extend(fetch_rss_feeds(
            rss_feeds, start=start_d, end=end_d, http_get=http_get,
            delay=delay, retries=retries, sleeper=sleeper,
            fetched_at=fetched_at))
    if mode in ("all", "sitemaps"):
        items.extend(fetch_sitemaps(
            start_d, end_d, sources=sitemap_sources, http_get=http_get,
            max_months_per_year=max_months_per_year, delay=delay,
            retries=retries, sleeper=sleeper, fetched_at=fetched_at))
    return items


# --------------------------------------------------------------------------- #
# Row building + w4_store writes (Protocol A lives in w4_store)
# --------------------------------------------------------------------------- #
def compute_content_hash(source_name: str, doc_kind: str, url: str,
                         title: str, published_date: str) -> str:
    """Stable body-independent identity (detail enrichment never duplicates)."""
    return sha256_text(f"{source_name}|{doc_kind}|{url}|{title}|{published_date}")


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


def build_dated_items(items, tagger: CompanySectorTagger | None = None,
                      fetched_at: str | None = None) -> list[dict]:
    """Normalise fetched items -> ``w4_store`` dicts (stable ``content_hash``).

    Items without a URL or title are skipped. A parseable source date gives
    ``timestamp_origin="source"``; otherwise the item is stamped ``"fetch"``
    at fetch time. Tags merge the tagger's view of title+body with any tags
    already on the item.
    """
    fetched = fetched_at or utc_now_iso()
    fetched_date = ensure_iso_date(fetched) or utc_now_iso()[:10]
    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = _html.unescape(str(item.get("url") or "")).strip()
        title = _clean_text(str(item.get("title") or "")) or slug_to_title(url)
        if not url or not title:
            continue
        raw_pat = str(item.get("published_at") or "").strip()
        parsed = parse_rss_date(raw_pat) if raw_pat else None
        pdate_from_item = ensure_iso_date(item.get("published_date"))
        if parsed:
            pdate = pdate_from_item or parsed[0]
            pat = parsed[1]
            origin = str(item.get("timestamp_origin") or "source")
        elif pdate_from_item:
            pdate = pdate_from_item
            pat = raw_pat if "T" in raw_pat else f"{pdate}T00:00:00Z"
            origin = str(item.get("timestamp_origin") or "source")
        else:
            pdate, pat, origin = fetched_date, fetched, "fetch"
        if origin not in ("source", "fetch"):
            origin = "fetch"
            pdate, pat = fetched_date, fetched
        body_raw = str(item.get("body") or "")
        body = truncate_body(_clean_text(body_raw) if "<" in body_raw else body_raw)
        source = str(item.get("source_name") or "news")
        doc_kind = str(item.get("doc_kind") or FEED_DOC_KINDS.get(source, "article"))
        tags = tag_text(f"{title}\n{body}", tagger)
        symbols = sorted(set(_json_list(item.get("symbols_json") or item.get("symbols"))) | set(tags["symbols"]))
        isins = sorted(set(_json_list(item.get("isins_json") or item.get("isins"))) | set(tags["isins"]))
        sectors = sorted(set(_json_list(item.get("sectors_json") or item.get("sectors"))) | set(tags["sectors"]))
        extra = dict(item["extra"]) if isinstance(item.get("extra"), dict) else {}
        extra.setdefault("feed", source)
        out.append({
            "source_name": source,
            "doc_kind": doc_kind,
            "published_at": pat,
            "published_date": pdate,
            "timestamp_origin": origin,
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
    return run_id or f"w4-news-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"


_SCRIPT_PATH = "reality_engine/ingestion/news_dated_fetcher.py"


def write_news_store(items, db_path, *, tagger: CompanySectorTagger | None = None,
                     fetched_at: str | None = None, run_id: str | None = None,
                     notes: str = "") -> Path:
    """Fresh Protocol-A build via ``w4_store.write_dated_store``. Returns Path."""
    dated = build_dated_items(items, tagger=tagger, fetched_at=fetched_at)
    return write_dated_store(Path(db_path), dated, run_id=_run_id(run_id),
                             script_path=_SCRIPT_PATH, notes=notes)


def merge_news_store(items, db_path, *, tagger: CompanySectorTagger | None = None,
                     fetched_at: str | None = None, run_id: str | None = None,
                     notes: str = "") -> Path:
    """Merge into an existing store via ``w4_store.merge_into_store``. Returns Path."""
    dated = build_dated_items(items, tagger=tagger, fetched_at=fetched_at)
    return merge_into_store(Path(db_path), dated, run_id=_run_id(run_id),
                            script_path=_SCRIPT_PATH, notes=notes)


def upsert_news_store(items, db_path, *, tagger: CompanySectorTagger | None = None,
                      fetched_at: str | None = None, run_id: str | None = None,
                      notes: str = "") -> Path:
    """Write if the store is missing, else merge (rebuild). Returns Path."""
    path = Path(db_path)
    if path.is_file():
        return merge_news_store(items, path, tagger=tagger, fetched_at=fetched_at,
                                run_id=run_id, notes=notes)
    return write_news_store(items, path, tagger=tagger, fetched_at=fetched_at,
                            run_id=run_id, notes=notes)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _parse_sources(raw: str) -> list[str]:
    out: list[str] = []
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        key = _SITEMAP_ALIASES.get(part.lower())
        if key is None:
            raise ValueError(part)
        if key not in out:
            out.append(key)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="W4 news/exchange RSS + BS/MC dated sitemaps fetcher (T-288)")
    ap.add_argument("--start", default="2021-01-01", help="start date YYYY-MM-DD")
    ap.add_argument("--end", default=date.today().isoformat(),
                    help="end date YYYY-MM-DD")
    ap.add_argument("--out", default=str(DEFAULT_OUT),
                    help="output SQLite store (merged + rebuilt via Protocol A)")
    ap.add_argument("--mode", default="all", choices=["all", "rss", "sitemaps"],
                    help="all | rss | sitemaps (default all)")
    ap.add_argument("--sitemap-sources", default="bs,mc",
                    help="comma list: bs,mc (mc = Moneycontrol)")
    ap.add_argument("--rss-feeds", default="",
                    help="comma list to subset FEEDS (default: all 12)")
    ap.add_argument("--max-months-per-year", type=int, default=0,
                    help="cap monthly sitemap files per year (0 = all)")
    ap.add_argument("--delay", type=float, default=DEFAULT_DELAY_S,
                    help="polite delay seconds between fetches")
    args = ap.parse_args(argv)

    try:
        sources = _parse_sources(args.sitemap_sources)
    except ValueError as exc:
        ap.error(f"unknown sitemap source: {exc} (use bs,mc)")
    rss_feeds = None
    if args.rss_feeds.strip():
        rss_feeds = [f.strip() for f in args.rss_feeds.split(",") if f.strip()]
        unknown = [f for f in rss_feeds if f not in FEEDS]
        if unknown:
            ap.error(f"unknown RSS feeds: {','.join(unknown)} (use {','.join(FEEDS)})")
    start, end = _coerce_date(args.start), _coerce_date(args.end)
    tagger = load_tagger()
    items = fetch_range(start, end, mode=args.mode, sitemap_sources=sources,
                        rss_feeds=rss_feeds,
                        max_months_per_year=args.max_months_per_year,
                        delay=args.delay)
    if not items:
        print("news_dated_fetcher: no items fetched; store unchanged")
        return 0
    out = upsert_news_store(
        items, args.out, tagger=tagger, run_id=_run_id(None),
        notes=(f"news dated {start.isoformat()}..{end.isoformat()} mode={args.mode} "
               f"sitemap_sources={','.join(sources)} "
               f"max_months_per_year={args.max_months_per_year}"))
    print(f"news_dated_fetcher: wrote {len(items):,} fetched item(s) to {out} "
          f"(mode={args.mode}, sitemap_sources={','.join(sources)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
