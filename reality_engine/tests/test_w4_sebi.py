"""W4 SEBI dated archive tests (T-285): zero network, tmp_path stores only.

Fixtures mirror the live-verified SEBI ajax shapes (2026-12-09): listing
rows ``<tr role='row'><td>Dec 31, 2024</td><td><a href='...'>Title</a></td></tr>``
with a hidden ``totalpage`` input; detail pages with an
``sebi_data/attachdocs/...pdf`` iframe and a ``div.mid_content`` body;
the ``sebirss.xml`` RSS 2.0 feed.
"""
import json
import sqlite3
import subprocess
import sys
from datetime import date
from importlib import import_module
from pathlib import Path

sebi = import_module("reality_engine.ingestion.sebi_archive_fetcher")
from reality_engine.ingestion.w4_store import sha256_text  # noqa: E402

CIRC_URL_1 = "https://www.sebi.gov.in/legal/circulars/dec-2024/insider-trading-circular_12345.html"
CIRC_URL_2 = "https://www.sebi.gov.in/legal/circulars/dec-2024/fpi-lodr-circular_12346.html"
PDF_URL = "https://www.sebi.gov.in/sebi_data/attachdocs/dec2024/insider-circular_12345.pdf"

LISTING_QUOTING = """
<html><body>
<input type='hidden' name='totalpage' value=6 />
<table>
<tr role='row'><td>Dec 31, 2024</td><td><a href='https://www.sebi.gov.in/legal/circulars/dec-2024/sq_1.html' title='x'>Single Quoted Circular</a></td></tr>
<tr role='row'><td>Dec 30, 2024</td><td><a href="https://www.sebi.gov.in/legal/circulars/dec-2024/dq_2.html">Double Quoted Circular</a></td></tr>
<tr role='row'><td>Dec 29, 2024</td><td><a href=https://www.sebi.gov.in/legal/circulars/dec-2024/uq_3.html>Unquoted Circular</a></td></tr>
</table></body></html>
"""

DETAIL = """
<html><head><title>ignored head</title></head><body>
<nav>NAV CHROME home legal media</nav>
<script>var tracker = 1;</script>
<div class="mid_content">
  <h1>SEBI circular on insider trading</h1>
  <p>HDFC Bank Limited insider trading prohibition norms for listed companies.</p>
</div>
<footer>FOOTER CHROME copyright</footer>
<iframe src="/sebi_data/attachdocs/dec2024/insider-circular_12345.pdf" width="100%"></iframe>
</body></html>
"""

RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>SEBI</title>
<item><title>SEBI circular on mutual funds</title>
<link>https://www.sebi.gov.in/legal/circulars/2026/mutual-funds_999.html</link>
<guid>https://www.sebi.gov.in/legal/circulars/2026/mutual-funds_999.html</guid>
<pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate>
<description>Mutual fund &amp; AIF norms updated.</description></item>
<item><title>SEBI press release on takeover code</title>
<link>https://www.sebi.gov.in/media/press-releases/2026/takeover_888.html</link>
<guid>g888</guid><pubDate>Tue, 08 Dec 2026 09:00:00 GMT</pubDate>
<description>Takeover SAST amendment noted.</description></item>
</channel></rss>"""

PAGE1 = f"""
<input type="hidden" name="totalpage" value="2" />
<table>
<tr role='row'><td>Dec 31, 2024</td><td><a href='{CIRC_URL_1}'>Circular on insider trading norms</a></td></tr>
</table>"""

PAGE2 = f"""
<input type="hidden" name="totalpage" value="2" />
<table>
<tr role="row"><td>Dec 30, 2024</td><td><a href="{CIRC_URL_2}">FPI and LODR disclosure circular</a></td><td></td></tr>
</table>"""


def test_parse_listing_quoting_totalpage_and_dates():
    assert sebi.extract_total_pages(LISTING_QUOTING) == 6
    assert sebi.extract_total_pages('<input value=6 name=totalpage>') == 6
    assert sebi.extract_total_pages("<input name=\"totalpage\" value='6' />") == 6
    items = sebi.parse_listing_page(LISTING_QUOTING, doc_kind="circular")
    assert len(items) == 3
    assert [i["published_date"] for i in items] == ["2024-12-31", "2024-12-30", "2024-12-29"]
    assert items[0]["url"].endswith("sq_1.html") and "Single Quoted" in items[0]["title"]
    assert items[1]["url"].endswith("dq_2.html") and "Double Quoted" in items[1]["title"]
    assert items[2]["url"].endswith("uq_3.html") and "Unquoted" in items[2]["title"]
    assert all(i["doc_kind"] == "circular" and i["source_name"] == "sebi" for i in items)
    assert items[0]["timestamp_origin"] == "source"
    assert sebi.parse_date_text("Dec 31, 2024") == ("2024-12-31", "2024-12-31T00:00:00Z")


def test_parse_detail_iframe_pdf_body_and_cap():
    d = sebi.parse_detail_page(DETAIL)
    assert d["pdf_url"] == PDF_URL
    assert "insider trading" in d["body"] and "HDFC Bank" in d["body"]
    assert "NAV CHROME" not in d["body"] and "FOOTER CHROME" not in d["body"]
    assert "tracker" not in d["body"]
    long_html = ("<div class='mid_content'>" + ("word " * 5000) + "</div>")
    capped = sebi.parse_detail_page(long_html)["body"]
    assert len(capped) <= 15000 and not capped.endswith("wor")
    # section.main_section fallback + relative pdf outside the container.
    sect = ("<section class='main_section'><p>Section body text.</p></section>"
            "<a href='sebi_data/attachdocs/x/y.pdf'>pdf</a>")
    d2 = sebi.parse_detail_page(sect)
    assert "Section body text." in d2["body"]
    assert d2["pdf_url"] == "https://www.sebi.gov.in/sebi_data/attachdocs/x/y.pdf"


def test_parse_rss():
    items = sebi.parse_rss(RSS)
    assert len(items) == 2
    assert items[0]["published_date"] == "2026-12-09" and items[0]["doc_kind"] == "circular"
    assert "Mutual fund" in items[0]["body"] and "AIF" in items[0]["body"]
    assert items[1]["published_date"] == "2026-12-08" and items[1]["doc_kind"] == "press_release"
    assert items[0]["timestamp_origin"] == "source"


def test_content_hash_stable_and_body_independent():
    expected = sha256_text(f"sebi|circular|{CIRC_URL_1}|Circular on insider trading norms|2024-12-31")
    assert sebi.compute_content_hash("sebi", "circular", CIRC_URL_1,
                                     "Circular on insider trading norms", "2024-12-31") == expected
    base = {"url": CIRC_URL_1, "title": "Circular on insider trading norms",
            "doc_kind": "circular", "published_date": "2024-12-31"}
    a = sebi.build_dated_items([{**base, "body": "listing only"}], fetched_at="2026-12-09T00:00:00Z")
    b = sebi.build_dated_items([{**base, "body": "enriched detail body", "pdf_url": PDF_URL}],
                               fetched_at="2026-12-09T01:00:00Z")
    assert a[0]["content_hash"] == b[0]["content_hash"] == expected


def test_pagination_and_store_round_trip(tmp_path):
    seen_forms: list[dict] = []

    def fake_get(url, **kw):
        if "HomeAction" in url:
            return "<html>warmup</html>"
        return DETAIL if "insider-trading-circular" in url else "<html><body>other</body></html>"

    def fake_post(url, data=None, headers=None, **kw):
        assert url == sebi.AJAX_URL
        assert headers and headers["X-Requested-With"] == "XMLHttpRequest"
        seen_forms.append(dict(data))
        return PAGE1 if data["nextValue"] == "1" else PAGE2

    items = sebi.fetch_category("circulars", date(2024, 1, 1), date(2024, 12, 31),
                                fetch_detail=True, delay=0,
                                http_get=fake_get, http_post=fake_post,
                                sleeper=lambda s: None)
    assert len(items) == 2
    assert [f["next"] for f in seen_forms] == ["s", "n"]
    assert [f["nextValue"] for f in seen_forms] == ["1", "2"]
    assert seen_forms[0]["fromDate"] == "01-01-2024" and seen_forms[0]["toDate"] == "31-12-2024"
    assert (seen_forms[0]["sid"], seen_forms[0]["ssid"]) == ("1", "7")
    assert (seen_forms[0]["sText"], seen_forms[0]["ssText"]) == ("Legal", "Circulars")
    enriched = [i for i in items if i["url"] == CIRC_URL_1][0]
    assert enriched["pdf_url"] == PDF_URL and "insider trading" in enriched["body"]

    tagger = sebi.CompanySectorTagger.from_rows(
        [{"isin": "INE001A01036", "symbol": "HDFCBANK", "name": "HDFC Bank Limited",
          "sector": "Banking", "industry": "Private Bank"}])
    out = tmp_path / "sebi_dated.db"
    sebi.write_sebi_store(items, out, tagger=tagger, run_id="test-write",
                          fetched_at="2026-12-09T00:00:00Z")
    assert out.exists() and not Path(str(out) + ".tmp").exists()

    con = sqlite3.connect(f"file:{out.as_posix()}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT source_name, doc_kind, published_date, timestamp_origin, pdf_url,"
        " content_hash, symbols_json, isins_json, sectors_json FROM dated_items"
        " ORDER BY published_date").fetchall()
    meta = con.execute("SELECT run_id, script_path, row_count FROM w4_build_meta").fetchall()
    con.close()
    assert len(rows) == 2
    assert rows[0][2] == "2024-12-30" and rows[1][2] == "2024-12-31"  # sorted by date
    first_circular = rows[1]
    assert first_circular[0] == "sebi" and first_circular[1] == "circular"
    assert first_circular[3] == "source" and first_circular[4] == PDF_URL
    assert first_circular[5] == sha256_text(
        f"sebi|circular|{CIRC_URL_1}|Circular on insider trading norms|2024-12-31")
    assert json.loads(first_circular[6]) == ["HDFCBANK"]
    assert json.loads(first_circular[7]) == ["INE001A01036"]
    assert "insider_trading" in json.loads(first_circular[8])
    assert "lodr_disclosure" in json.loads(rows[0][8]) and "fpi" in json.loads(rows[0][8])
    assert meta == [("test-write", "reality_engine/ingestion/sebi_archive_fetcher.py", 2)]

    # Merge of listing-only versions (same stable hash) must not duplicate,
    # and must not lose the detail body/pdf already stored.
    listing_only = sebi.parse_listing_page(PAGE1, doc_kind="circular") \
        + sebi.parse_listing_page(PAGE2, doc_kind="circular")
    sebi.merge_sebi_store(listing_only, out, tagger=tagger, run_id="test-merge",
                          fetched_at="2026-12-09T01:00:00Z")
    con = sqlite3.connect(f"file:{out.as_posix()}?mode=ro", uri=True)
    count, with_pdf = con.execute(
        "SELECT COUNT(*), COUNT(pdf_url) FROM dated_items").fetchone()
    con.close()
    assert (count, with_pdf) == (2, 1)

    # A genuinely new RSS item grows the store by one.
    sebi.merge_sebi_store(sebi.parse_rss(RSS), out, tagger=tagger, run_id="test-rss",
                          fetched_at="2026-12-09T02:00:00Z")
    con = sqlite3.connect(f"file:{out.as_posix()}?mode=ro", uri=True)
    count2 = con.execute("SELECT COUNT(*) FROM dated_items").fetchone()[0]
    con.close()
    assert count2 == 4


def test_fetch_range_rss_only_injected():
    rss_comma_tz = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>SEBI RSS Feed</title>
    <item><title>SEBI Circular on FPI</title>
    <link>https://www.sebi.gov.in/legal/circulars/dec-2026/fpi_99999.html</link>
    <pubDate>09 Dec, 2026 +0530</pubDate>
    <description>FPI compliance update.</description></item>
    </channel></rss>"""

    def fake_get(url, **kw):
        assert url == sebi.RSS_URL
        return rss_comma_tz

    items = sebi.fetch_range(date(2026, 12, 1), date(2026, 12, 31), rss_only=True,
                             http_get=fake_get, sleeper=lambda s: None)
    assert len(items) == 1
    assert items[0]["published_date"] == "2026-12-09"
    assert items[0]["published_at"].endswith("+05:30")
    assert items[0]["timestamp_origin"] == "source"


def test_ssd_write_lint_passes():
    target = Path(sebi.__file__)
    proc = subprocess.run(
        [sys.executable, "-m", "reality_engine.scripts.ssd_write_lint", str(target)],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith("0 finding(s)"), proc.stdout
