"""DGFT trade notifications, CCI antitrust orders, CRISIL rating actions (T-287, W4).

Builds the dated archive ``D:/RealityEngine/w4_sources/policy_dated.db`` via
``w4_store.write_dated_store`` / ``merge_into_store`` (SSD Protocol A):

    python -m reality_engine.ingestion.policy_archive_fetcher \
        --start 2021-01-01 --end 2026-12-09 \
        --out D:/RealityEngine/w4_sources/policy_dated.db \
        [--sources dgft,cci,crisil] [--max-crisil-items 5000] [--delay 0.3]

Endpoints (verified live 2026-12-09):

* DGFT: ``https://www.dgft.gov.in/CP/?opt=notification|public-notice|trade-notice``
  HTML table, ``Date`` is ``DD/MM/YYYY``, attachment cell links the PDF.
* CCI: ``GET https://www.cci.gov.in/antitrust/orders`` yields the CSRF token
  (``X-CSRF-TOKEN`` JS value or ``<meta name="csrf-token">``) plus a session
  cookie; ``POST .../antitrust/orders/list`` paginates in JSON, ``order_date``
  is ``DD/MM/YYYY`` and ``file_content`` is HTML-escaped JSON naming the PDF.
* CRISIL: ``rating_sme_listing_service.json?cmd=RR&start=<offset>&limit=<end>``
  \\u2014 ``limit`` is an END offset, not a page size (page 2 is
  ``start=100&limit=200``). Newest first, ``ratingDate`` is ``%b %d, %Y``.

Every date comes from the source itself, so every row carries
``timestamp_origin="source"``. HTTP uses curl_cffi (``chrome120``) with a
requests fallback, retry/backoff, and injectable ``http_get`` / ``http_post``
callables for zero-network tests.
"""
from __future__ import annotations

import argparse
import html as _html
import json
import re
import time
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin

from reality_engine.ingestion.w4_store import (
    W4_ROOT,
    CompanySectorTagger,
    merge_into_store,
    utc_now_iso,
    write_dated_store,
)

__all__ = [
    "W4_ROOT", "DGFT_BASE_URL", "DGFT_KINDS", "DGFT_OPT_BY_KIND",
    "CCI_ORDERS_URL", "CCI_LIST_URL", "CCI_BASE_URL",
    "CRISIL_SERVICE_URL", "CRISIL_DOC_BASE", "SECTOR_KEYWORDS",
    "parse_dgft_html", "parse_dgft_listing", "parse_cci_csrf", "extract_cci_csrf",
    "resolve_cci_pdf_url", "parse_cci_file_content", "parse_cci_json",
    "parse_cci_page", "parse_cci_listing", "parse_crisil_json",
    "parse_crisil_docs", "parse_crisil_listing", "crisil_doc_url",
    "parse_source_date", "keyword_sectors", "tag_item", "tag_items",
    "fetch_dgft", "fetch_cci", "fetch_cci_antitrust", "fetch_crisil", "fetch_crisil_ratings",
    "fetch_all", "fetch_range", "main",
]

SCRIPT_PATH = "reality_engine/ingestion/policy_archive_fetcher.py"
DEFAULT_OUT = W4_ROOT / "policy_dated.db"
DEFAULT_DELAY_S = 0.3

DGFT_BASE_URL = "https://www.dgft.gov.in/CP/"
DGFT_OPT_BY_KIND = {
    "notification": "notification",
    "public_notice": "public-notice",
    "trade_notice": "trade-notice",
}
DGFT_KIND_BY_OPT = {v: k for k, v in DGFT_OPT_BY_KIND.items()}
DGFT_KINDS = tuple(DGFT_OPT_BY_KIND)

CCI_BASE_URL = "https://www.cci.gov.in"
CCI_ORDERS_URL = f"{CCI_BASE_URL}/antitrust/orders"
CCI_LIST_URL = f"{CCI_BASE_URL}/antitrust/orders/list"

CRISIL_SERVICE_URL = (
    "https://www.crisilratings.com/bin/crisil/listing/"
    "rating_sme_listing_service.json"
)
CRISIL_DOC_BASE = "https://www.crisil.com/mnt/winshare/Ratings/RatingList/RatingDocs/"

#: Policy / trade / rating keyword -> sector tag (word-boundary, case-insensitive).
SECTOR_KEYWORDS: dict[str, tuple[str, ...]] = {
    "import_export_policy": (
        "import policy", "export policy", "foreign trade policy", "ftp",
        "import of", "export of", "import/export", "export promotion",
    ),
    "anti_dumping_mip": (
        "anti-dumping", "anti dumping", "antidumping", "minimum import price",
        "minimum import prices", "mip", "safeguard duty", "countervailing duty",
    ),
    "antitrust_competition": (
        "antitrust", "anti-trust", "competition act", "competition commission",
        "abuse of dominance", "cartel", "combination",
    ),
    "credit_upgrade": ("upgrade", "upgrades", "upgraded", "upgradation", "upgraded to"),
    "credit_downgrade": ("downgrade", "downgrades", "downgraded", "downgradation", "downgraded to"),
    "credit_reaffirmed": ("reaffirmed", "reaffirms", "reaffirmation", "reaffirm", "affirmed", "affirmation"),
}

_DATE_FORMATS = (
    "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%b %d, %Y", "%b %d %Y",
    "%d %b %Y", "%d %B %Y", "%d/%m/%y",
)


# --------------------------------------------------------------------------- #
# Date helpers
# --------------------------------------------------------------------------- #
def parse_source_date(value) -> date | None:
    """Parse a source date (``DD/MM/YYYY``, ``Dec 09, 2026``, ISO...) -> date."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = re.sub(r"\s+", " ", str(value)).strip()
    if not s:
        return None
    # Drop a trailing time-of-day ("30/11/2026 16:54:51").
    s = re.sub(r"(\d{4})\s+\d{1,2}:\d{2}(:\d{2})?\s*$", r"\1", s)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _coerce_window(value) -> date | None:
    return parse_source_date(value) if value is not None else None


def _in_window(d: date, start: date | None, end: date | None) -> bool:
    return (start is None or d >= start) and (end is None or d <= end)


def _published(d: date) -> tuple[str, str]:
    iso = d.isoformat()
    return iso, f"{iso}T00:00:00Z"


def _clean_text(fragment: str) -> str:
    if not fragment:
        return ""
    s = re.sub(r"<[^>]+>", " ", str(fragment))
    return re.sub(r"\s+", " ", _html.unescape(s).replace("\xa0", " ")).strip()


# --------------------------------------------------------------------------- #
# DGFT
# --------------------------------------------------------------------------- #
class _TableParser(HTMLParser):
    """Collects table rows as (cell_text, [href, ...]) pairs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[tuple[str, list[str]]]] = []
        self._row: list[tuple[str, list[str]]] | None = None
        self._cell_text: list[str] | None = None
        self._cell_hrefs: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell_text = []
            self._cell_hrefs = []
        elif tag == "a" and self._cell_hrefs is not None:
            href = dict(attrs).get("href")
            if href:
                self._cell_hrefs.append(href)

    def handle_data(self, data):
        if self._cell_text is not None:
            self._cell_text.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._row is not None and self._cell_text is not None:
            self._row.append((" ".join("".join(self._cell_text).split()),
                              list(self._cell_hrefs or [])))
            self._cell_text = None
            self._cell_hrefs = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def _dgft_listing_url(doc_kind: str) -> str:
    opt = DGFT_OPT_BY_KIND.get(doc_kind, DGFT_KIND_BY_OPT.get(doc_kind, doc_kind))
    return f"{DGFT_BASE_URL}?opt={opt}"


def parse_dgft_html(html_text: str, doc_kind: str = "notification",
                    base_url: str | None = None,
                    start_date=None, end_date=None) -> list[dict]:
    """Parse a DGFT listing table -> dated items (``DD/MM/YYYY`` dates)."""
    kind = DGFT_KIND_BY_OPT.get(doc_kind, doc_kind)
    listing_url = base_url or _dgft_listing_url(kind)
    start, end = _coerce_window(start_date), _coerce_window(end_date)
    parser = _TableParser()
    parser.feed(html_text or "")
    parser.close()

    columns: dict[str, int] | None = None
    items: list[dict] = []
    for row in parser.rows:
        texts = [c[0] for c in row]
        hrefs = [h for c in row for h in c[1]]
        header = {re.sub(r"[^a-z ]", "", t.lower()).strip(): i for i, t in enumerate(texts)}
        if "number" in header and "description" in header:
            columns = {
                "number": header.get("number", 1),
                "fy": header.get("year", 2),
                "description": header["description"],
                "date": header.get("date", 4),
            }
            continue
        if len(texts) < 5:
            continue
        col = columns or {"number": 1, "fy": 2, "description": 3, "date": 4}
        if max(col.values()) >= len(texts):
            continue
        description = texts[col["description"]]
        d = parse_source_date(texts[col["date"]])
        if not description or d is None or not _in_window(d, start, end):
            continue
        number = texts[col["number"]] if col["number"] < len(texts) else ""
        fy = texts[col["fy"]] if col["fy"] < len(texts) else ""
        pdfs = [h for h in hrefs if ".pdf" in h.lower()]
        pdf_url = urljoin(listing_url, _html.unescape(pdfs[0])) if pdfs else (
            urljoin(listing_url, _html.unescape(hrefs[0])) if hrefs else None)
        published_date, published_at = _published(d)
        items.append({
            "source_name": "dgft",
            "doc_kind": kind,
            "published_at": published_at,
            "published_date": published_date,
            "timestamp_origin": "source",
            "url": pdf_url or f"{listing_url}#{quote(number or description)}",
            "pdf_url": pdf_url,
            "title": description,
            "body": None,
            "extra_json": {"number": number, "fy": fy},
        })
    return items


parse_dgft_listing = parse_dgft_html


# --------------------------------------------------------------------------- #
# CCI antitrust orders
# --------------------------------------------------------------------------- #
def extract_cci_csrf(html_text: str) -> str | None:
    """CSRF token from the orders page JS value or the csrf-token meta tag."""
    if not html_text:
        return None
    m = re.search(r"""['"]X-CSRF-TOKEN['"]\s*:\s*['"]([^'"]+)['"]""", html_text)
    if m:
        return m.group(1)
    for tag in re.findall(r"<meta\b[^>]*>", html_text, re.I):
        if re.search(r"""name\s*=\s*['"]csrf-token['"]""", tag, re.I):
            cm = re.search(r"""content\s*=\s*['"]([^'"]+)['"]""", tag, re.I)
            if cm:
                return cm.group(1)
    m = re.search(r"""<meta\b[^>]*content\s*=\s*['"]([^'"]+)['"][^>]*name\s*=\s*['"]csrf-token['"]""",
                  html_text, re.I)
    return m.group(1) if m else None


parse_cci_csrf = extract_cci_csrf


def _cci_file_name(file_content) -> str | None:
    if file_content is None:
        return None
    if isinstance(file_content, (list, tuple)):
        return _cci_file_name(file_content[0]) if file_content else None
    if isinstance(file_content, dict):
        return str(file_content.get("file_name") or "") or None
    raw = _html.unescape(str(file_content)).strip()
    if not raw:
        return None
    try:
        return _cci_file_name(json.loads(raw))
    except (ValueError, TypeError):
        m = re.search(r"""['"]file_name['"]\s*:\s*['"]([^'"]+)['"]""", raw)
        return m.group(1) if m else None


def resolve_cci_pdf_url(file_content) -> str | None:
    """``file_content`` (HTML-escaped JSON) -> absolute PDF URL, or None."""
    name = _cci_file_name(file_content)
    if not name:
        return None
    name = name.strip()
    if name.lower().startswith(("http://", "https://")):
        return name
    return f"{CCI_BASE_URL}/" + name.lstrip("/")


parse_cci_file_content = resolve_cci_pdf_url


def _as_json(payload):
    if isinstance(payload, (dict, list)):
        return payload
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    return json.loads(payload) if isinstance(payload, str) else payload


def parse_cci_json(payload, start_date=None, end_date=None) -> list[dict]:
    """Parse one ``.../orders/list`` JSON page -> dated items (``DD/MM/YYYY``)."""
    try:
        payload = _as_json(payload)
    except (ValueError, TypeError):
        return []
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []
    start, end = _coerce_window(start_date), _coerce_window(end_date)
    items: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        d = parse_source_date(row.get("order_date"))
        case_no = _clean_text(str(row.get("case_no") or ""))
        description = _clean_text(str(row.get("description") or ""))
        if d is None or (not case_no and not description) or not _in_window(d, start, end):
            continue
        pdf_url = resolve_cci_pdf_url(row.get("file_content"))
        title = f"{case_no}: {description}" if case_no else description
        published_date, published_at = _published(d)
        items.append({
            "source_name": "cci",
            "doc_kind": "antitrust_order",
            "published_at": published_at,
            "published_date": published_date,
            "timestamp_origin": "source",
            "url": pdf_url or f"{CCI_ORDERS_URL}#{row.get('id')}",
            "pdf_url": pdf_url,
            "title": title,
            "body": description or None,
            "extra_json": {
                "case_no": case_no,
                "order_type": str(row.get("type") or ""),
                "main_order_date": str(row.get("main_order_date") or ""),
            },
        })
    return items


parse_cci_page = parse_cci_json
parse_cci_listing = parse_cci_json


# --------------------------------------------------------------------------- #
# CRISIL rating actions
# --------------------------------------------------------------------------- #
def crisil_doc_url(rating_file_name, pr_id=None) -> str:
    name = str(rating_file_name or "").strip()
    if name:
        if name.lower().startswith(("http://", "https://")):
            return name
        return CRISIL_DOC_BASE + name.lstrip("/")
    return f"{CRISIL_SERVICE_URL}?cmd=RR#{pr_id or ''}"


def parse_crisil_json(payload, start_date=None, end_date=None) -> list[dict]:
    """Parse one CRISIL listing JSON page -> dated items (``%b %d, %Y``)."""
    try:
        payload = _as_json(payload)
    except (ValueError, TypeError):
        return []
    docs = payload.get("docs") if isinstance(payload, dict) else payload
    if not isinstance(docs, list):
        return []
    start, end = _coerce_window(start_date), _coerce_window(end_date)
    items: list[dict] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        d = parse_source_date(doc.get("ratingDate"))
        heading = _clean_text(str(doc.get("heading") or ""))
        company = _clean_text(str(doc.get("companyName") or ""))
        title = heading or company
        if d is None or not title or not _in_window(d, start, end):
            continue
        published_date, published_at = _published(d)
        items.append({
            "source_name": "crisil_ratings",
            "doc_kind": "rating_action",
            "published_at": published_at,
            "published_date": published_date,
            "timestamp_origin": "source",
            "url": crisil_doc_url(doc.get("ratingFileName"), doc.get("prId")),
            "pdf_url": None,
            "title": title,
            "body": heading or None,
            "extra_json": {
                "company_name": company,
                "company_code": str(doc.get("companyCode") or ""),
                "industry_name": _clean_text(str(doc.get("industryName") or "")),
                "pr_id": str(doc.get("prId") or ""),
            },
        })
    return items


parse_crisil_docs = parse_crisil_json
parse_crisil_listing = parse_crisil_json


# --------------------------------------------------------------------------- #
# Keyword + company tagger
# --------------------------------------------------------------------------- #
def keyword_sectors(text) -> list[str]:
    """Sector tags implied by policy/trade/rating keywords in ``text``."""
    hay = str(text or "").lower()
    if not hay:
        return []
    return sorted(
        tag for tag, words in SECTOR_KEYWORDS.items()
        if any(re.search(rf"\b{re.escape(w)}\b", hay) for w in words)
    )


def tag_item(item: dict, tagger=None) -> dict:
    """Add ``symbols``/``isins``/``sectors`` (company tagger + keywords)."""
    item = dict(item)
    extra = item.get("extra_json") if isinstance(item.get("extra_json"), dict) else {}
    text = "\n".join(str(p) for p in (
        item.get("title") or "", item.get("body") or "",
        extra.get("company_name", ""), extra.get("industry_name", ""),
    ) if p)
    symbols: list[str] = []
    isins: list[str] = []
    sectors: set[str] = set(keyword_sectors(text))
    if tagger is not None:
        tagged = tagger.tag(text) if hasattr(tagger, "tag") else tagger(text)
        symbols, isins, found = tagged
        sectors.update(found)
    if item.get("source_name") == "cci":
        sectors.add("antitrust_competition")
    item["symbols"] = sorted(set(item.get("symbols") or []) | set(symbols))
    item["isins"] = sorted(set(item.get("isins") or []) | set(isins))
    item["sectors"] = sorted(set(item.get("sectors") or []) | sectors)
    return item


def tag_items(items, tagger=None) -> list[dict]:
    return [tag_item(it, tagger) for it in items or []]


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
    if isinstance(resp, (bytes, bytearray)):
        return resp.decode("utf-8", "replace")
    if isinstance(resp, (dict, list)):
        return json.dumps(resp)
    text = getattr(resp, "text", None)
    if text:
        return text if isinstance(text, str) else text.decode("utf-8", "replace")
    content = getattr(resp, "content", "")
    return content.decode("utf-8", "replace") if isinstance(content, (bytes, bytearray)) else str(content or "")


def _resp_json(resp):
    if isinstance(resp, (dict, list)):
        return resp
    json_fn = getattr(resp, "json", None)
    if callable(json_fn):
        try:
            return json_fn()
        except Exception:
            pass
    return json.loads(_resp_text(resp))


class _DefaultHttp:
    """Sessionful client: CCI cookies set by the GET carry into the POSTs."""

    def __init__(self):
        self._session = None

    def _s(self):
        if self._session is None:
            self._session = _make_session()
        return self._session

    def get(self, url, headers=None, timeout=30):
        return self._s().get(url, headers=headers, timeout=timeout)

    def post(self, url, data=None, headers=None, timeout=30):
        return self._s().post(url, data=data or {}, headers=headers, timeout=timeout)


def _with_retry(fn, retries: int = 3, backoff: float = 0.5, sleeper=time.sleep):
    last: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            return fn()
        except TypeError:
            raise  # signature errors are not transient network failures
        except Exception as exc:
            last = exc
            if attempt + 1 < retries:
                sleeper(backoff * (2 ** attempt))
    raise last  # type: ignore[misc]


def _invoke_get(http_get, url, headers=None):
    try:
        return http_get(url, headers=headers) if headers else http_get(url)
    except TypeError:
        return http_get(url)


def _invoke_post(http_post, url, data, headers=None):
    try:
        return http_post(url, data=data, headers=headers)
    except TypeError:
        try:
            return http_post(url, data, headers)
        except TypeError:
            return http_post(url, data)


def _resolve_http(http_get, http_post):
    if http_get is None or http_post is None:
        client = _DefaultHttp()
        http_get = http_get or client.get
        http_post = http_post or client.post
    return http_get, http_post


# --------------------------------------------------------------------------- #
# Fetchers
# --------------------------------------------------------------------------- #
def fetch_dgft(start_date, end_date, kinds=DGFT_KINDS, *, http_get=None,
               tagger=None, delay: float = 0.0, retries: int = 3,
               sleeper=time.sleep) -> list[dict]:
    """Fetch DGFT listings (all ``kinds``), filtered to [start_date, end_date]."""
    get = http_get or _DefaultHttp().get
    items: list[dict] = []
    for kind in kinds:
        canonical = DGFT_KIND_BY_OPT.get(kind, kind)
        if canonical not in DGFT_OPT_BY_KIND:
            raise ValueError(f"unknown DGFT kind {kind!r} (use {', '.join(DGFT_KINDS)})")
        url = _dgft_listing_url(canonical)
        if delay:
            sleeper(delay)
        html_text = _resp_text(_with_retry(
            lambda u=url: _invoke_get(get, u), retries=retries, sleeper=sleeper))
        items.extend(parse_dgft_html(html_text, canonical, base_url=url,
                                     start_date=start_date, end_date=end_date))
    return tag_items(items, tagger)


def fetch_cci(start_date, end_date, *, http_get=None, http_post=None, tagger=None,
              page_size: int = 100, delay: float = 0.0, retries: int = 3,
              sleeper=time.sleep) -> list[dict]:
    """Fetch CCI antitrust orders newest-first via the CSRF POST listing."""
    http_get, http_post = _resolve_http(http_get, http_post)
    page = _resp_text(_with_retry(
        lambda: _invoke_get(http_get, CCI_ORDERS_URL), retries=retries, sleeper=sleeper))
    token = extract_cci_csrf(page)
    if not token:
        raise ValueError("CCI CSRF token not found on " + CCI_ORDERS_URL)

    start = _coerce_window(start_date)
    items: list[dict] = []
    offset = 0
    while True:
        if delay and offset:
            sleeper(delay)
        data = {"_token": token, "draw": "1", "start": str(offset), "length": str(page_size)}
        headers = {
            "X-CSRF-TOKEN": token,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": CCI_ORDERS_URL,
        }
        payload = _resp_json(_with_retry(
            lambda d=data, h=headers: _invoke_post(http_post, CCI_LIST_URL, d, h),
            retries=retries, sleeper=sleeper))
        rows = payload.get("data") if isinstance(payload, dict) else []
        if not rows:
            break
        items.extend(parse_cci_json(payload, start_date=start_date, end_date=end_date))
        offset += len(rows)
        total = payload.get("recordsTotal") if isinstance(payload, dict) else None
        if total is not None and offset >= int(total):
            break
        if len(rows) < page_size and total is None:
            break
        if start is not None:
            dates = [d for d in (parse_source_date(r.get("order_date")) for r in rows
                                 if isinstance(r, dict)) if d is not None]
            if dates and max(dates) < start:  # newest-first: nothing older qualifies
                break
    return tag_items(items, tagger)


fetch_cci_antitrust = fetch_cci


def fetch_crisil(start_date, end_date, *, max_items: int = 5000, page_size: int = 100,
                 http_get=None, tagger=None, delay: float = 0.0, retries: int = 3,
                 sleeper=time.sleep) -> list[dict]:
    """Fetch CRISIL rating actions newest-first.

    ``limit`` is an end offset: page 2 is ``start=100&limit=200``. Stops when
    a page reaches before ``start_date``, ``max_items`` raw docs were seen,
    or the listing is exhausted (``numFound``).
    """
    get = http_get or _DefaultHttp().get
    start = _coerce_window(start_date)
    items: list[dict] = []
    offset = 0
    seen = 0
    while seen < max_items:
        if delay and offset:
            sleeper(delay)
        end_offset = min(offset + page_size, max_items)
        url = f"{CRISIL_SERVICE_URL}?cmd=RR&start={offset}&limit={end_offset}"
        payload = _resp_json(_with_retry(
            lambda u=url: _invoke_get(get, u), retries=retries, sleeper=sleeper))
        docs = payload.get("docs") if isinstance(payload, dict) else []
        if not docs:
            break
        items.extend(parse_crisil_json(payload, start_date=start_date, end_date=end_date))
        seen += len(docs)
        requested = end_offset - offset
        offset = end_offset if len(docs) >= requested else offset + len(docs)
        total = payload.get("numFound") if isinstance(payload, dict) else None
        if total is not None and offset >= int(total):
            break
        if len(docs) < requested:
            break
        if start is not None:
            dates = [d for d in (parse_source_date(doc.get("ratingDate")) for doc in docs
                                 if isinstance(doc, dict)) if d is not None]
            if dates and min(dates) < start:  # newest-first: the rest is older
                break
    return tag_items(items[:max_items], tagger)


fetch_crisil_ratings = fetch_crisil


def fetch_all(start_date, end_date, sources=("dgft", "cci", "crisil"), *,
              max_crisil_items: int = 5000, http_get=None, http_post=None,
              tagger=None, delay: float = DEFAULT_DELAY_S, retries: int = 3,
              sleeper=time.sleep) -> list[dict]:
    """Fetch every selected source; one source failing does not sink the run."""
    items: list[dict] = []
    for source in sources:
        try:
            if source == "dgft":
                got = fetch_dgft(start_date, end_date, http_get=http_get, tagger=tagger,
                                 delay=delay, retries=retries, sleeper=sleeper)
            elif source == "cci":
                got = fetch_cci(start_date, end_date, http_get=http_get, http_post=http_post,
                                tagger=tagger, delay=delay, retries=retries, sleeper=sleeper)
            elif source == "crisil":
                got = fetch_crisil(start_date, end_date, max_items=max_crisil_items,
                                   http_get=http_get, tagger=tagger, delay=delay,
                                   retries=retries, sleeper=sleeper)
            else:
                raise ValueError(f"unknown source {source!r} (use dgft,cci,crisil)")
        except Exception as exc:
            print(f"policy_archive_fetcher: {source} fetch failed: {exc}")
            continue
        print(f"policy_archive_fetcher: {source}: {len(got):,} items")
        items.extend(got)
    return items


fetch_range = fetch_all


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="DGFT / CCI / CRISIL dated archive fetcher (T-287, W4 Protocol A)")
    ap.add_argument("--start", default="2021-01-01", help="start date YYYY-MM-DD")
    ap.add_argument("--end", default=date.today().isoformat(), help="end date YYYY-MM-DD")
    ap.add_argument("--out", default=str(DEFAULT_OUT),
                    help="output SQLite store (merged + rebuilt via Protocol A)")
    ap.add_argument("--sources", default="dgft,cci,crisil",
                    help="comma list: dgft,cci,crisil")
    ap.add_argument("--max-crisil-items", type=int, default=5000,
                    help="cap on CRISIL raw docs fetched (newest first)")
    ap.add_argument("--delay", type=float, default=DEFAULT_DELAY_S,
                    help="polite delay seconds between page fetches")
    args = ap.parse_args(argv)

    sources = tuple(s.strip() for s in str(args.sources).split(",") if s.strip())
    bad = [s for s in sources if s not in ("dgft", "cci", "crisil")]
    if bad:
        ap.error(f"unknown sources: {bad} (use dgft,cci,crisil)")

    try:
        tagger = CompanySectorTagger.from_db()
    except Exception as exc:  # from_db is fail-closed; belt and braces
        print(f"policy_archive_fetcher: company tagger unavailable ({exc}); "
              "writing keyword tags only")
        tagger = CompanySectorTagger.from_rows([])

    items = fetch_all(args.start, args.end, sources, max_crisil_items=args.max_crisil_items,
                      tagger=tagger, delay=args.delay)
    if not items:
        print("policy_archive_fetcher: no items fetched; nothing written")
        return 1

    out = Path(args.out)
    run_id = f"w4-policy-{utc_now_iso()[:10]}"
    notes = (f"sources={','.join(sources)} start={args.start} end={args.end} "
             f"max_crisil_items={args.max_crisil_items}")
    if out.is_file():
        write_path = merge_into_store(out, items, run_id=run_id,
                                      script_path=SCRIPT_PATH, notes=notes)
    else:
        write_path = write_dated_store(out, items, run_id=run_id,
                                       script_path=SCRIPT_PATH, notes=notes)
    print(f"policy_archive_fetcher: wrote {len(items):,} items to {write_path} "
          f"({len(items):,} fetched, sources={','.join(sources)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
