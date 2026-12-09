"""W4 RBI archive tests (T-284): zero network, tmp_path stores only.

HTML/RSS fixtures mirror the live-verified RBI shapes (2026-12-09):
NotificationUser.aspx date-header/link-row table, doublescroll detail with
rbidocs PDF; BS_PressReleaseDisplay.aspx prid links with 'Date : ...' detail;
notifications/pressreleases RSS 2.0 feeds.
"""
import json
import sqlite3
import subprocess
import sys
from importlib import import_module
from pathlib import Path

import pytest

from reality_engine.research.build_run import check_source_columns

rbi = import_module("reality_engine.ingestion.rbi_archive_fetcher")

NOTIF_LISTING = """
<html><body><form><input type="hidden" name="__VIEWSTATE" value="vs1" />
<input type="hidden" name="__VIEWSTATEGENERATOR" value="gen1" />
<input type="hidden" name="__EVENTVALIDATION" value="ev1" /></form>
<table class="tablebg">
<tr><td colspan="2">Dec 08, 2026</td></tr>
<tr><td><a href="NotificationUser.aspx?Id=13780&amp;Mode=0">RBI (Amendment) Regulations, 2026 - Banking Laws</a> (85 KB)</td></tr>
<tr><td><a href="NotificationUser.aspx?Id=13781&amp;Mode=0">FEMA Notification on outward remittance</a></td></tr>
<tr><td colspan="2">Dec 07, 2026</td></tr>
<tr><td><a href="NotificationUser.aspx?Id=13770&amp;Mode=0">Master Direction - NBFC housing finance</a> (1.2 MB)</td></tr>
</table></body></html>
"""

NOTIF_DETAIL = """
<html><body><table class="tablebg"><tr><td>
<div id="doublescroll">The Reserve Bank has amended the banking regulations
effective immediately. Banks must report CRAR and SLR positions monthly.
<a href="https://rbidocs.rbi.org.in/rdocs/Notifications/PDFs/13780.pdf">PDF</a>
</div></td></tr></table></body></html>
"""

PRESS_LISTING = """
<html><body><table class="tablebg">
<tr><td colspan="2">Jan 15, 2021</td></tr>
<tr><td><a href="BS_PressReleaseDisplay.aspx?prid=151">RBI announces monetary policy review</a></td></tr>
<tr><td><a href="BS_PressReleaseDisplay.aspx?prid=152">Payments infrastructure vision statement</a></td></tr>
</table></body></html>
"""

PRESS_DETAIL = """
<html><body><div>Date : Dec 09, 2026</div>
<h1>Reserve Bank issues gold loan directions</h1>
<p>NBFCs engaged in gold loan finance shall maintain LTV norms.</p>
<a href="https://rbidocs.rbi.org.in/rdocs/PressRelease/PDFs/PR12345.pdf">Download PDF</a>
</body></html>
"""

RSS_NOTIF = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>RBI Notifications</title>
<item><title>FEMA amendment notification</title>
<link>https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=14000&amp;Mode=0</link>
<guid>https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=14000&amp;Mode=0</guid>
<pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate>
<description>Amendment to FEMA regulations on forex.</description></item>
<item><title>SLR circular</title>
<link>https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=14001&amp;Mode=0</link>
<guid>g2</guid><pubDate>Tue, 08 Dec 2026 09:00:00 GMT</pubDate>
<description>CRR and SLR maintenance.</description></item>
</channel></rss>"""

RSS_PRESS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>RBI Press Releases</title>
<item><title>Press release on payments</title>
<link>https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=900</link>
<guid>g900</guid><pubDate>Wed, 09 Dec 2026 11:30:00 GMT</pubDate>
<description>UPI payment system update.</description></item>
</channel></rss>"""

HIDDEN_PAGE = ('<input type="hidden" name="__VIEWSTATE" value="vs" />'
               '<input type="hidden" name="__VIEWSTATEGENERATOR" value="g" />'
               '<input type="hidden" name="__EVENTVALIDATION" value="e" />')


def test_parse_notifications_listing():
    items = rbi.parse_notifications_listing(NOTIF_LISTING)
    assert len(items) == 3
    first = items[0]
    assert first["id"] == "13780"
    assert first["url"].endswith("NotificationUser.aspx?Id=13780&Mode=0")
    assert "Banking Laws" in first["title"]
    assert first["published_date"] == "2026-12-08"
    assert first["timestamp_origin"] == "source"
    assert first["pdf_size"] == "85 KB"
    assert items[1]["title"].startswith("FEMA")
    assert items[1]["published_date"] == "2026-12-08"
    assert items[2]["published_date"] == "2026-12-07"
    assert items[2]["pdf_size"] == "1.2 MB"


def test_parse_notification_detail():
    d = rbi.parse_notification_detail(NOTIF_DETAIL)
    assert "banking regulations" in d["body"]
    assert d["pdf_url"] == "https://rbidocs.rbi.org.in/rdocs/Notifications/PDFs/13780.pdf"
    long_body = "<div id='doublescroll'>" + ("word " * 5000) + "</div>"
    capped = rbi.parse_notification_detail(long_body)["body"]
    assert len(capped) <= 15000 and not capped.endswith("wor")


def test_parse_press_listing_and_detail():
    items = rbi.parse_press_listing(PRESS_LISTING)
    assert [i["prid"] for i in items] == ["151", "152"]
    assert items[0]["published_date"] == "2021-01-15"
    assert items[0]["url"].endswith("BS_PressReleaseDisplay.aspx?prid=151")
    d = rbi.parse_press_detail(PRESS_DETAIL)
    assert d["published_date"] == "2026-12-09"
    assert "gold loan" in d["body"]
    assert d["pdf_url"].endswith("PR12345.pdf")


def test_parse_rss():
    items = rbi.parse_rss(RSS_NOTIF, doc_kind="notification")
    assert len(items) == 2
    assert items[0]["published_date"] == "2026-12-09"
    assert items[0]["timestamp_origin"] == "source"
    assert "FEMA" in items[0]["title"]
    press = rbi.parse_rss(RSS_PRESS, doc_kind="press_release")
    assert press[0]["published_date"] == "2026-12-09"
    assert press[0]["url"].endswith("prid=900")


def test_content_hash_stable_and_body_independent():
    h1 = rbi.compute_content_hash("rbi", "notification", "https://x/1", "T", "2026-12-08")
    h2 = rbi.compute_content_hash("rbi", "notification", "https://x/1", "T", "2026-12-08")
    assert h1 == h2 and len(h1) == 64


def test_tagger_sectors_and_company(tmp_path):
    companies = [{"name": "HDFC Bank Limited", "symbol": "HDFCBANK", "isin": "INE001A01036"}]
    tags = rbi.tag_text("HDFC Bank Limited said NBFC gold loan norms and CRR changed.", companies)
    assert tags["symbols"] == ["HDFCBANK"]
    assert tags["isins"] == ["INE001A01036"]
    assert {"banking", "nbfc", "gold_loan", "slr_crr"} <= set(tags["sectors"])
    assert rbi.load_master_companies(tmp_path / "absent.db") == []


def _sample_items():
    listing = rbi.parse_notifications_listing(NOTIF_LISTING)
    detail = rbi.parse_notification_detail(NOTIF_DETAIL)
    listing[0].update(body=detail["body"], pdf_url=detail["pdf_url"])
    return listing


def test_protocol_a_write_and_incremental_merge(tmp_path):
    out = tmp_path / "rbi_dated.db"
    companies: list = []
    n = rbi.write_dated_db(_sample_items(), out, companies=companies,
                           fetched_at="2026-12-09T00:00:00+00:00")
    assert n == 3 and out.exists()
    assert not Path(str(out) + ".tmp").exists()

    con = sqlite3.connect(f"file:{out.as_posix()}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT source_name, doc_kind, published_date, timestamp_origin, pdf_url,"
        " content_hash, sectors_json, extra_json FROM dated_items ORDER BY item_id").fetchall()
    con.close()
    assert [r[2] for r in rows] == ["2026-12-07", "2026-12-08", "2026-12-08"]  # sorted
    banking = [r for r in rows if r[4] == "https://rbidocs.rbi.org.in/rdocs/Notifications/PDFs/13780.pdf"]
    assert len(banking) == 1 and len(banking[0][5]) == 64
    assert banking[0][3] == "source"
    assert "banking" in json.loads(banking[0][6]) or "slr_crr" in json.loads(banking[0][6])
    assert json.loads(banking[0][7])["id"] == "13780"

    # Index-after-load artifacts + meta table exist.
    con = sqlite3.connect(f"file:{out.as_posix()}?mode=ro", uri=True)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    meta = dict(con.execute("SELECT key, value FROM w4_build_meta").fetchall())
    jm = con.execute("PRAGMA journal_mode").fetchone()[0]
    con.close()
    assert "idx_dated_items_source_hash" in names
    assert meta["builder"] == "rbi_archive_fetcher" and meta["row_count"] == "3"
    assert jm == "delete"

    # Incremental merge: re-writing listing-only versions must not duplicate,
    # and must not lose the detail body/pdf already stored.
    listing_only = rbi.parse_notifications_listing(NOTIF_LISTING)
    n2 = rbi.write_dated_db(listing_only, out, companies=companies,
                            fetched_at="2026-12-09T01:00:00+00:00")
    assert n2 == 3
    con = sqlite3.connect(f"file:{out.as_posix()}?mode=ro", uri=True)
    count, with_pdf = con.execute(
        "SELECT COUNT(*), COUNT(pdf_url) FROM dated_items").fetchone()
    con.close()
    assert count == 3 and with_pdf == 1

    # A genuinely new item grows the store by one.
    extra = rbi.parse_rss(RSS_NOTIF, doc_kind="notification")
    n3 = rbi.write_dated_db(extra, out, companies=companies,
                            fetched_at="2026-12-09T02:00:00+00:00")
    assert n3 == 5


def test_build_run_audit_trail_and_merge_history(tmp_path):
    out = tmp_path / "rbi_dated.db"
    companies: list = []
    rbi.write_dated_db(_sample_items(), out, companies=companies,
                       fetched_at="2026-12-09T00:00:00+00:00", run_id="rbi-run-1")
    con = sqlite3.connect(f"file:{out.as_posix()}?mode=ro", uri=True)
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(dated_items)").fetchall()]
        assert check_source_columns(cols) == []
        runs = con.execute(
            "SELECT run_id, method, finished_at FROM build_run").fetchall()
        assert len(runs) == 1 and runs[0][0] == "rbi-run-1"
        assert runs[0][1] == "rbi_archive_fetcher.write_dated_db" and runs[0][2]
        rows = con.execute(
            "SELECT run_id, src_doc, src_row FROM dated_items").fetchall()
        assert len(rows) == 3
        for run_id, src_doc, src_row in rows:
            assert run_id == "rbi-run-1" and src_doc and src_row.startswith("rbi:")
        # w4_build_meta (key/value) is kept intact alongside build_run.
        meta = dict(con.execute("SELECT key, value FROM w4_build_meta").fetchall())
        assert meta["builder"] == "rbi_archive_fetcher" and meta["row_count"] == "3"
    finally:
        con.close()

    # Second write: prior build_run row survives, original row stamps kept.
    listing_only = rbi.parse_notifications_listing(NOTIF_LISTING)
    rbi.write_dated_db(listing_only, out, companies=companies,
                       fetched_at="2026-12-09T01:00:00+00:00", run_id="rbi-run-2")
    con = sqlite3.connect(f"file:{out.as_posix()}?mode=ro", uri=True)
    try:
        run_ids = {r[0] for r in con.execute("SELECT run_id FROM build_run")}
        assert run_ids == {"rbi-run-1", "rbi-run-2"}
        cols = [r[1] for r in con.execute("PRAGMA table_info(dated_items)").fetchall()]
        assert check_source_columns(cols) == []
        assert con.execute("SELECT COUNT(*) FROM dated_items").fetchone()[0] == 3
    finally:
        con.close()


def test_fetch_month_injected_http_and_hidden_fields():
    seen = {}

    def fake_get(url):
        return HIDDEN_PAGE

    def fake_post(url, data):
        seen.update(data)
        return NOTIF_LISTING

    items = rbi.fetch_notifications_month(2026, 12, fetch_detail=False,
                                          http_get=fake_get, http_post=fake_post,
                                          sleeper=lambda s: None)
    assert seen["__VIEWSTATE"] == "vs" and seen["hdnYear"] == "2026" and seen["hdnMonth"] == "12"
    assert len(items) == 3

    def detail_get(url):
        return NOTIF_DETAIL if "13780" in url else "<html><body>other</body></html>"

    enriched = rbi.fetch_notifications_month(2026, 12, fetch_detail=True, delay=0,
                                             http_get=detail_get, http_post=fake_post,
                                             sleeper=lambda s: None)
    first = [i for i in enriched if i["id"] == "13780"][0]
    assert first["pdf_url"].endswith("13780.pdf") and "banking regulations" in first["body"]


def test_unquoted_hrefs_footer_date_and_press_doublescroll():
    unquoted_notif = """
    <html><body><table class=tablebg>
    <tr><td>Jan 30, 2025</td></tr>
    <tr><td><a href=NotificationUser.aspx?Id=12773&Mode=0>Unquoted Notification Title</a> (120 KB)</td></tr>
    </table></body></html>
    """
    unquoted_press = """
    <html><body><table class=tablebg>
    <tr><td>Jan 31, 2025</td></tr>
    <tr><td><a href=BS_PressReleaseDisplay.aspx?prid=59661>Unquoted Press Title</a></td></tr>
    </table></body></html>
    """
    n_items = rbi.parse_notifications_listing(unquoted_notif)
    p_items = rbi.parse_press_listing(unquoted_press)
    assert len(n_items) == 1 and n_items[0]["id"] == "12773" and n_items[0]["published_date"] == "2025-01-30"
    assert len(p_items) == 1 and p_items[0]["prid"] == "59661" and p_items[0]["published_date"] == "2025-01-31"

    # Notification detail with footer "Last Updated Date:" must NOT return 2026-12-09.
    notif_with_footer = NOTIF_DETAIL + "<footer>Last Updated Date: Dec 09, 2026</footer>"
    d_n = rbi.parse_notification_detail(notif_with_footer)
    assert "published_date" not in d_n

    # Press detail with nav/footer chrome must extract only div#doublescroll body.
    press_chrome = (
        "<nav>NAV MENU CHROME</nav>"
        "<div id=doublescroll>Date : Jan 31, 2025 Reserve Bank clean press release body.</div>"
        "<footer>FOOTER CHROME Last Updated Date: Dec 09, 2026</footer>"
    )
    d_p = rbi.parse_press_detail(press_chrome)
    assert "clean press release body" in d_p["body"]
    assert "NAV MENU CHROME" not in d_p["body"] and "FOOTER CHROME" not in d_p["body"]
    assert d_p["published_date"] == "2025-01-31"


def test_ssd_write_lint_passes():
    target = Path(rbi.__file__)
    proc = subprocess.run(
        [sys.executable, "-m", "reality_engine.scripts.ssd_write_lint", str(target)],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith("0 finding(s)"), proc.stdout
