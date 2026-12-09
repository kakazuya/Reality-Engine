"""W4 news dated fetcher tests (T-288): zero network, tmp_path stores only.

Fixtures mirror the live-verified shapes (2026-12-09): RSS 2.0 items with
RFC-822 dates (`+0530`, `GMT`), BSE/NSE items dated `09-Dec-2026 18:08:43`,
and BS/MC sitemap indexes + monthly urlsets with `<loc>`/`<lastmod>`.
"""
import json
from importlib import import_module
from pathlib import Path

import pytest

news = import_module("reality_engine.ingestion.news_dated_fetcher")
from reality_engine.db.readonly import connect_ro  # noqa: E402
from reality_engine.ingestion.w4_store import (  # noqa: E402
    CompanySectorTagger,
    sha256_text,
)
from reality_engine.scripts.ssd_write_lint import lint_source  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FETCHED = "2026-12-09T12:00:00Z"

RSS_RFC822 = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>Mint Markets</title>
<item><title>HDFC Bank rallies on strong earnings</title>
<link>https://www.livemint.com/markets/hdfc-bank-rallies_123.html</link>
<pubDate>Tue, 09 Dec 2026 10:30:00 +0530</pubDate>
<description>HDFC Bank &amp; <b>SUNPHARMA</b> led gains.</description></item>
<item><title>Sensex slips at open</title>
<link>https://www.livemint.com/markets/sensex-slips_124.html</link>
<pubDate>Wed, 09 Dec 2026 09:15:00 GMT</pubDate>
<description>Benchmarks opened lower.</description></item>
<item><title>Undated wire story</title>
<link>https://www.livemint.com/markets/undated_125.html</link>
<description>No date on this one.</description></item>
</channel></rss>"""

RSS_BSE = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>BSE Announcements</title>
<item><title>Wipro board meeting intimation</title>
<link>https://www.bseindia.com/xml-data/corpfiling/AttachHis_1.html</link>
<pubDate>09-Dec-2026 18:08:43</pubDate>
<description>Board meeting scheduled.</description></item>
<item><title>NSE circular on derivatives</title>
<link>https://nsearchives.nseindia.com/circulars/circ_2.pdf</link>
<pubDate>09-Dec-2026 18:09:33</pubDate>
<description>Circular text.</description></item>
</channel></rss>"""

BS_INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://www.business-standard.com/sitemap/2024-january-1.xml</loc>
<lastmod>2024-02-01T00:00:00+05:30</lastmod></sitemap>
<sitemap><loc>https://www.business-standard.com/sitemap/2024-february-1.xml</loc></sitemap>
</sitemapindex>"""

BS_MONTHLY = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://www.business-standard.com/article/companies/hdfc-bank-q3-results-124010900123_1.html</loc>
<lastmod>2024-01-15T10:00:00+05:30</lastmod></url>
<url><loc>https://www.business-standard.com/article/markets/sensex-jumps-800-points-in-2024-124011000456_1.html</loc>
<lastmod>2024-01-16T11:00:00+05:30</lastmod></url>
<url><loc>https://www.business-standard.com/article/entertainment/film-festival-opens-124011100789_1.html</loc>
<lastmod>2024-01-17T11:00:00+05:30</lastmod></url>
<url><loc>https://www.business-standard.com/article/companies/no-lastmod-story-124011200111_1.html</loc></url>
</urlset>"""

MC_INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://www.moneycontrol.com/news/sitemap-post-2024-12.xml</loc></sitemap>
<sitemap><loc>https://www.moneycontrol.com/news/sitemap-post-2025-01.xml</loc></sitemap>
</sitemapindex>"""

MC_MONTHLY = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://www.moneycontrol.com/news/business/wipro-on-job-cuts-steps-to-cut-costs-124013100978_1.html</loc>
<lastmod>2024-12-05T09:30:00+05:30</lastmod></url>
<url><loc>https://www.moneycontrol.com/news/companies/sun-pharma-gets-usfcc-node-124013200111.html</loc>
<lastmod>2024-12-31T23:55:40+05:30</lastmod></url>
<url><loc>https://www.moneycontrol.com/news/religion/festival-rituals-guide-124013300222.html</loc>
<lastmod>2024-12-06T09:30:00+05:30</lastmod></url>
<url><loc>https://www.moneycontrol.com/news/lifestyle/winter-travel-tips-124013400333.html</loc>
<lastmod>2024-12-07T09:30:00+05:30</lastmod></url>
<url><loc>https://www.moneycontrol.com/news/markets/old-story-out-of-range-124013500444.html</loc>
<lastmod>2023-05-01T09:30:00+05:30</lastmod></url>
</urlset>"""

TAGGER_ROWS = [
    {"isin": "INE264E01027", "nse_symbol": "HDFCBANK", "bse_code": "500180",
     "company_name": "HDFC Bank Limited", "sector": "Financial Services",
     "industry": "Banking", "basic_industry": "Private Sector Bank"},
    {"isin": "INE044A01036", "nse_symbol": "SUNPHARMA", "bse_code": "524715",
     "company_name": "Sun Pharmaceutical Industries Limited", "sector": "Healthcare",
     "industry": "Pharmaceuticals", "basic_industry": "Pharmaceuticals"},
    {"isin": "INE075A01022", "nse_symbol": "WIPRO", "bse_code": "507685",
     "company_name": "Wipro Limited", "sector": "Technology",
     "industry": "IT Services", "basic_industry": "IT Services"},
]


def make_http(mapping):
    def get(url):
        if url not in mapping:
            raise KeyError(f"unexpected url {url}")
        return mapping[url]
    return get


def read_rows(db_path):
    con = connect_ro(db_path)
    try:
        return con.execute(
            "SELECT source_name, doc_kind, published_date, timestamp_origin, "
            "url, title, symbols_json, isins_json, content_hash "
            "FROM dated_items ORDER BY published_date, title"
        ).fetchall()
    finally:
        con.close()


def test_feed_registry_matches_spec():
    assert news.FEEDS == {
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
    # Moneycontrol RSS froze in Apr 2024: never a default live feed.
    assert not any("moneycontrol" in u and "/rss/" in u for u in news.FEEDS.values())


def test_parse_rss_date_rfc822_and_exchange_formats():
    assert news.parse_rss_date("Tue, 09 Dec 2026 10:30:00 +0530") == (
        "2026-12-09", "2026-12-09T10:30:00+05:30")
    assert news.parse_rss_date("Wed, 09 Dec 2026 09:15:00 GMT") == (
        "2026-12-09", "2026-12-09T09:15:00+00:00")
    assert news.parse_rss_date("09-Dec-2026 18:08:43") == (
        "2026-12-09", "2026-12-09T18:08:43Z")
    assert news.parse_rss_date("09-Dec-2026 18:09:33") == (
        "2026-12-09", "2026-12-09T18:09:33Z")
    assert news.parse_rss_date("2024-12-31T23:55:40+05:30") == (
        "2024-12-31", "2024-12-31T23:55:40+05:30")
    assert news.parse_rss_date("2026-09-19T12:45:56Z") == (
        "2026-09-19", "2026-09-19T12:45:56+00:00")
    assert news.parse_rss_date("not-a-date") is None
    assert news.parse_rss_date("") is None
    assert news.parse_rss_date(None) is None


def test_parse_rss_rfc822_gmt_and_undated_fetch_origin():
    items = news.parse_rss(RSS_RFC822, source_name="livemint", fetched_at=FETCHED)
    assert len(items) == 3
    assert items[0]["published_date"] == "2026-12-09"
    assert items[0]["published_at"] == "2026-12-09T10:30:00+05:30"
    assert items[0]["timestamp_origin"] == "source"
    assert items[0]["body"] == "HDFC Bank & SUNPHARMA led gains."
    assert items[1]["published_at"] == "2026-12-09T09:15:00+00:00"  # GMT
    # Undated item: fetch origin at fetch time, never a guessed source date.
    assert items[2]["timestamp_origin"] == "fetch"
    assert items[2]["published_at"] == FETCHED
    assert items[2]["published_date"] == "2026-12-09"
    assert news.parse_rss("not xml at all", source_name="livemint") == []
    assert news.parse_rss(None) == []


def test_parse_rss_bse_nse_exchange_dates_and_doc_kinds():
    items = news.parse_rss(RSS_BSE, source_name="bse_ann", fetched_at=FETCHED)
    assert len(items) == 2
    assert [i["published_date"] for i in items] == ["2026-12-09", "2026-12-09"]
    assert items[0]["published_at"] == "2026-12-09T18:08:43Z"
    assert items[0]["doc_kind"] == "announcement"
    assert all(i["timestamp_origin"] == "source" for i in items)
    nse = news.parse_rss(RSS_BSE, source_name="nse_circ", fetched_at=FETCHED)
    assert nse[0]["doc_kind"] == "circular"


def test_slug_to_title_rules():
    assert news.slug_to_title(
        "https://www.moneycontrol.com/news/business/wipro-on-job-cuts-124013100978_1.html"
    ) == "Wipro on job cuts"
    assert news.slug_to_title(
        "https://www.business-standard.com/article/companies/hdfc-bank-q3-results-124010900123_1.html"
    ) == "Hdfc bank q3 results"
    # Short trailing numbers (a year) are not article IDs: kept.
    assert news.slug_to_title(
        "https://www.business-standard.com/article/markets/sensex-jumps-800-points-in-2024-124011000456_1.html"
    ) == "Sensex jumps 800 points in 2024"
    assert news.slug_to_title("https://example.com/a/b/story-123456.cms") == "Story"
    assert news.slug_to_title("") == ""


def test_sitemap_index_parsing():
    assert news.parse_sitemap_index(BS_INDEX) == [
        "https://www.business-standard.com/sitemap/2024-january-1.xml",
        "https://www.business-standard.com/sitemap/2024-february-1.xml",
    ]
    assert news.parse_sitemap_index(MC_INDEX) == [
        "https://www.moneycontrol.com/news/sitemap-post-2024-12.xml",
        "https://www.moneycontrol.com/news/sitemap-post-2025-01.xml",
    ]
    assert news.parse_sitemap_index("junk") == []
    assert news.parse_sitemap_index(None) == []


def test_bs_sitemap_urlset_filtering_title_and_lastmod():
    items = news.parse_sitemap_urlset(BS_MONTHLY, source_name="bs",
                                      fetched_at=FETCHED)
    assert len(items) == 2  # /article/entertainment/ + no-lastmod dropped
    assert items[0]["title"] == "Hdfc bank q3 results"
    assert items[0]["published_date"] == "2024-01-15"
    assert items[0]["published_at"] == "2024-01-15T10:00:00+05:30"
    assert items[0]["timestamp_origin"] == "source"
    assert items[0]["source_name"] == "bs" and items[0]["doc_kind"] == "article"
    assert items[1]["title"] == "Sensex jumps 800 points in 2024"

    ranged = news.parse_sitemap_urlset(BS_MONTHLY, source_name="bs",
                                       start="2024-01-16", end="2024-01-16",
                                       fetched_at=FETCHED)
    assert [i["title"] for i in ranged] == ["Sensex jumps 800 points in 2024"]


def test_mc_sitemap_urlset_filtering_title_and_lastmod():
    items = news.parse_sitemap_urlset(MC_MONTHLY, source_name="moneycontrol",
                                      fetched_at=FETCHED)
    titles = [i["title"] for i in items]
    assert len(items) == 3  # religion + lifestyle dropped
    assert titles[0] == "Wipro on job cuts steps to cut costs"
    mc = [i for i in items if i["title"].startswith("Wipro")][0]
    assert mc["published_date"] == "2024-12-05"
    assert mc["published_at"] == "2024-12-05T09:30:00+05:30"
    assert mc["source_name"] == "moneycontrol"
    kept = [i for i in items if i["published_date"] == "2024-12-31"][0]
    assert kept["published_at"] == "2024-12-31T23:55:40+05:30"

    ranged = news.parse_sitemap_urlset(MC_MONTHLY, source_name="mc",
                                       start="2024-12-01", end="2024-12-30",
                                       fetched_at=FETCHED)
    assert [i["published_date"] for i in ranged] == ["2024-12-05"]


def test_sitemap_company_isin_tagging_via_build():
    tagger = CompanySectorTagger.from_rows(TAGGER_ROWS)
    mc_items = news.parse_sitemap_urlset(MC_MONTHLY, source_name="mc",
                                         fetched_at=FETCHED)
    dated = news.build_dated_items(mc_items, tagger=tagger, fetched_at=FETCHED)
    wipro = [d for d in dated if "Wipro" in d["title"]][0]
    assert wipro["symbols"] == ["WIPRO"]
    assert wipro["isins"] == ["INE075A01022"]
    assert "Technology" in wipro["sectors"]

    bs_items = news.parse_sitemap_urlset(BS_MONTHLY, source_name="bs",
                                         fetched_at=FETCHED)
    dated_bs = news.build_dated_items(bs_items, tagger=tagger, fetched_at=FETCHED)
    hdfc = [d for d in dated_bs if "Hdfc bank" in d["title"]][0]
    assert hdfc["symbols"] == ["HDFCBANK"] and hdfc["isins"] == ["INE264E01027"]


def test_fetch_range_with_injected_http_and_month_cap():
    mapping = {
        news.FEEDS["livemint"]: RSS_RFC822,
        "https://www.business-standard.com/sitemap/year-2024.xml": BS_INDEX,
        "https://www.business-standard.com/sitemap/2024-january-1.xml": BS_MONTHLY,
        "https://www.business-standard.com/sitemap/2024-february-1.xml": BS_MONTHLY,
        "https://www.moneycontrol.com/news/index-sitemap-2024.xml": MC_INDEX,
        "https://www.moneycontrol.com/news/sitemap-post-2024-12.xml": MC_MONTHLY,
        "https://www.moneycontrol.com/news/sitemap-post-2025-01.xml": MC_MONTHLY,
    }
    items = news.fetch_range(
        "2024-01-01", "2026-12-09", mode="all", rss_feeds=["livemint"],
        sitemap_sources=("bs", "mc"), max_months_per_year=1,
        http_get=make_http(mapping), delay=0, fetched_at=FETCHED)
    sources = {(i["source_name"], i["timestamp_origin"]) for i in items}
    assert ("moneycontrol", "source") in sources
    assert ("bs", "source") in sources
    # Jan-2024 BS monthly only (cap=1): 2 items; MC Dec-2024: 2 in range.
    assert sum(1 for i in items if i["source_name"] == "bs") == 2
    assert sum(1 for i in items if i["source_name"] == "moneycontrol") == 2
    # RSS source-dated items in 2026 kept; the undated livemint item is fetch.
    assert any(i["timestamp_origin"] == "fetch" for i in items)

    rss_only = news.fetch_range("2021-01-01", "2024-12-31", mode="rss",
                                rss_feeds=["livemint"],
                                http_get=make_http(mapping), delay=0,
                                fetched_at=FETCHED)
    # 2026 source-dated RSS items fall outside the range; fetch row stays.
    assert [i["timestamp_origin"] for i in rss_only] == ["fetch"]


def test_write_and_merge_dedupe_round_trip(tmp_path):
    tagger = CompanySectorTagger.from_rows(TAGGER_ROWS)
    db = tmp_path / "news_dated.db"
    rss_items = news.parse_rss(RSS_RFC822, source_name="livemint", fetched_at=FETCHED)
    mc_items = news.parse_sitemap_urlset(MC_MONTHLY, source_name="mc",
                                         fetched_at=FETCHED)

    out = news.write_news_store(mc_items, db, tagger=tagger, fetched_at=FETCHED,
                                run_id="run-1")
    assert out == db and db.is_file()
    rows = read_rows(db)
    assert len(rows) == 3
    wipro = [r for r in rows if r[5].startswith("Wipro")][0]
    assert wipro[0] == "moneycontrol" and wipro[2] == "2024-12-05"
    assert wipro[3] == "source"
    assert json.loads(wipro[6]) == ["WIPRO"]
    assert json.loads(wipro[7]) == ["INE075A01022"]
    assert wipro[8] == sha256_text(
        f"moneycontrol|article|{wipro[4]}|{wipro[5]}|2024-12-05")

    # Merge the same rows plus the RSS batch: sitemap rows survive once,
    # the duplicate merge collapses on (source_name, url, content_hash).
    news.merge_news_store(mc_items + rss_items, db, tagger=tagger,
                          fetched_at=FETCHED, run_id="run-2", notes="top-up")
    rows2 = read_rows(db)
    assert len(rows2) == 6  # 3 sitemap + 3 RSS, no duplicates
    con = connect_ro(db)
    try:
        meta = con.execute(
            "SELECT run_id, row_count, notes FROM w4_build_meta").fetchall()
        assert len(meta) == 1 and meta[0][0] == "run-2" and meta[0][1] == 6
    finally:
        con.close()

    # upsert on a missing store == fresh write; on existing == merge.
    fresh = tmp_path / "fresh.db"
    news.upsert_news_store(rss_items, fresh, tagger=tagger, fetched_at=FETCHED)
    assert len(read_rows(fresh)) == 3


def test_build_dated_items_skips_unusable_and_stamps_fetch():
    dated = news.build_dated_items(
        [{"url": "", "title": "no url"},
         {"url": "https://example.com/x", "title": ""},
         {"url": "https://example.com/y", "title": "Undated", "body": "b"}],
        fetched_at=FETCHED)
    # No-URL item skipped; empty title falls back to the URL slug ("X").
    assert len(dated) == 2
    undated = [d for d in dated if d["title"] == "Undated"][0]
    assert undated["timestamp_origin"] == "fetch"
    assert undated["published_at"] == FETCHED
    assert undated["published_date"] == "2026-12-09"


def test_ssd_write_lint_zero_findings():
    rel = "reality_engine/ingestion/news_dated_fetcher.py"
    src = (ROOT / rel).read_text(encoding="utf-8")
    assert lint_source(src, rel) == []


def test_unknown_sitemap_source_and_mode_rejected():
    with pytest.raises(ValueError):
        news.fetch_sitemap_source("nope", "2024-01-01", "2024-12-31",
                                  http_get=lambda url: "")
    # The plural wrapper catches per-source failures and keeps going.
    assert news.fetch_sitemaps("2024-01-01", "2024-12-31", sources=("nope",),
                               http_get=lambda url: "") == []
    with pytest.raises(ValueError):
        news.fetch_range("2024-01-01", "2024-12-31", mode="bogus",
                         http_get=lambda url: "")
