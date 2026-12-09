"""W4 policy archive fetcher tests (T-287). Zero network; stores in tmp_path only."""
import html
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from reality_engine.db.readonly import connect_ro
from reality_engine.ingestion.policy_archive_fetcher import (
    fetch_cci,
    fetch_crisil,
    fetch_dgft,
    keyword_sectors,
    parse_cci_json,
    parse_crisil_json,
    parse_dgft_html,
    resolve_cci_pdf_url,
    extract_cci_csrf,
    tag_item,
)
from reality_engine.ingestion.w4_store import CompanySectorTagger, merge_into_store, write_dated_store
from reality_engine.scripts.ssd_write_lint import lint_source

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = "reality_engine/ingestion/policy_archive_fetcher.py"


# --------------------------------------------------------------------------- #
# DGFT
# --------------------------------------------------------------------------- #
def dgft_html(rows):
    trs = "".join(
        "<tr>" + "".join(
            f"<td>{c}</td>" if i < 5 else f'<td><a href="{c}">Download (Type : PDF)</a></td>'
            for i, c in enumerate(r)
        ) + "</tr>"
        for r in rows
    )
    return ("<html><body><table><tr><th>Sl.No.</th><th>Number</th><th>Year</th>"
            "<th>Description</th><th>Date</th><th>CRT DT</th><th>Attachment</th></tr>"
            f"{trs}</table></body></html>")


DGFT_ROWS = [
    ("1", "52/2026-27", "2026-27", "Amendment in Import Policy of items",
     "30/11/2026", "30/11/2026 16:54:51",
     "https://content.dgft.gov.in/Website/dgftprod/abc123.pdf"),
    ("2", "51/2026-27", "2026-27", "Anti-dumping duty on widgets: Minimum Import Price (MIP)",
     "15/01/2026", "15/01/2026 10:00:00",
     "https://content.dgft.gov.in/Website/dgftprod/def456.pdf"),
    ("3", "50/2025-26", "2025-26", "Old notice outside window", "01/01/2020",
     "01/01/2020 09:00:00", "https://content.dgft.gov.in/Website/dgftprod/old.pdf"),
    ("4", "49/2025-26", "2025-26", "Undated row", "not-a-date", "01/01/2020 09:00:00",
     "https://content.dgft.gov.in/Website/dgftprod/x.pdf"),
]


def test_dgft_parser_dates_pdfs_kinds_and_window():
    for kind in ("notification", "public_notice", "trade_notice"):
        items = parse_dgft_html(dgft_html(DGFT_ROWS), kind,
                                start_date="2021-01-01", end_date="2026-12-09")
        assert [i["published_date"] for i in items] == ["2026-11-30", "2026-01-15"]
        first = items[0]
        assert first["source_name"] == "dgft" and first["doc_kind"] == kind
        assert first["timestamp_origin"] == "source"
        assert first["published_at"] == "2026-11-30T00:00:00Z"
        assert first["pdf_url"].endswith("abc123.pdf")
        assert first["url"] == first["pdf_url"]
        assert first["title"] == "Amendment in Import Policy of items"
        assert first["extra_json"] == {"number": "52/2026-27", "fy": "2026-27"}


def test_dgft_fetch_uses_each_opt_and_tags_keywords():
    pages = {
        "notification": dgft_html(DGFT_ROWS[:1]),
        "public-notice": dgft_html(DGFT_ROWS[1:2]),
        "trade-notice": dgft_html(DGFT_ROWS[:1]),
    }
    calls = []

    def fake_get(url):
        calls.append(url)
        opt = parse_qs(urlparse(url).query)["opt"][0]
        return pages[opt]

    items = fetch_dgft(date(2021, 1, 1), date(2026, 12, 9), http_get=fake_get,
                       tagger=CompanySectorTagger.from_rows([]))
    assert [parse_qs(urlparse(u).query)["opt"][0] for u in calls] == [
        "notification", "public-notice", "trade-notice"]
    assert {i["doc_kind"] for i in items} == {"notification", "public_notice", "trade_notice"}
    by_kind = {i["doc_kind"]: i for i in items}
    assert "import_export_policy" in by_kind["notification"]["sectors"]
    assert "anti_dumping_mip" in by_kind["public_notice"]["sectors"]


# --------------------------------------------------------------------------- #
# CCI
# --------------------------------------------------------------------------- #
def test_cci_csrf_extraction_variants():
    assert extract_cci_csrf("<script>var x={'X-CSRF-TOKEN': \"tok-js\"};</script>") == "tok-js"
    assert extract_cci_csrf('<meta name="csrf-token" content="tok-meta">') == "tok-meta"
    assert extract_cci_csrf('<meta content="tok-rev" name="csrf-token">') == "tok-rev"
    assert extract_cci_csrf("<p>nothing</p>") is None


def test_cci_file_content_unescape_and_url():
    raw = json.dumps([{"title": "Order", "file_name": "images/antitrustorder/en/order1789038268.pdf"}])
    escaped = html.escape(raw, quote=True)
    assert "&quot;" in escaped
    assert resolve_cci_pdf_url(escaped) == (
        "https://www.cci.gov.in/images/antitrustorder/en/order1789038268.pdf")
    assert resolve_cci_pdf_url([{"file_name": "/images/a.pdf"}]) == \
        "https://www.cci.gov.in/images/a.pdf"
    assert resolve_cci_pdf_url("") is None
    assert resolve_cci_pdf_url(None) is None


def cci_row(i, order_date, case_no="Case No. 1 of 2026"):
    fc = html.escape(json.dumps(
        [{"title": "Order", "file_name": f"images/antitrustorder/en/order{i}.pdf"}]), quote=True)
    return {"id": str(i), "case_no": case_no, "type": "Order",
            "description": "Alleged cartel in cement", "order_date": order_date,
            "main_order_date": order_date, "file_content": fc}


def test_cci_parse_json_page():
    payload = {"recordsTotal": 1246, "data": [cci_row(1, "10/09/2026")]}
    items = parse_cci_json(payload, start_date="2021-01-01", end_date="2026-12-09")
    assert len(items) == 1
    it = items[0]
    assert it["source_name"] == "cci" and it["doc_kind"] == "antitrust_order"
    assert it["published_date"] == "2026-09-10" and it["timestamp_origin"] == "source"
    assert it["pdf_url"] == "https://www.cci.gov.in/images/antitrustorder/en/order1.pdf"
    assert it["url"] == it["pdf_url"]
    assert it["title"] == "Case No. 1 of 2026: Alleged cartel in cement"
    assert it["extra_json"]["case_no"] == "Case No. 1 of 2026"
    assert it["extra_json"]["order_type"] == "Order"
    assert it["extra_json"]["main_order_date"] == "10/09/2026"
    assert parse_cci_json(payload, start_date="2027-01-01") == []


def test_cci_fetch_csrf_post_pagination():
    rows = [cci_row(i, "10/09/2026") for i in range(250)]
    posts = []

    def fake_get(url):
        assert url == "https://www.cci.gov.in/antitrust/orders"
        return "<script>{'X-CSRF-TOKEN': \"tok-1\"}</script>"

    def fake_post(url, data=None, headers=None):
        assert url == "https://www.cci.gov.in/antitrust/orders/list"
        posts.append((dict(data), dict(headers or {})))
        start, length = int(data["start"]), int(data["length"])
        return {"recordsTotal": len(rows), "data": rows[start:start + length]}

    items = fetch_cci(date(2021, 1, 1), date(2026, 12, 9),
                      http_get=fake_get, http_post=fake_post,
                      tagger=CompanySectorTagger.from_rows([]))
    assert len(items) == 250
    assert [p[0]["start"] for p in posts] == ["0", "100", "200"]
    assert all(p[0]["_token"] == "tok-1" and p[0]["length"] == "100" for p in posts)
    assert all(p[1]["X-CSRF-TOKEN"] == "tok-1" for p in posts)
    assert all(p[1]["X-Requested-With"] == "XMLHttpRequest" for p in posts)
    assert items[0]["pdf_url"].endswith("order0.pdf")
    assert all("antitrust_competition" in i["sectors"] for i in items[:3])


def test_cci_fetch_stops_before_start_date():
    rows = [cci_row(1, "01/03/2026"), cci_row(2, "01/01/2026"),
            cci_row(3, "01/01/2020"), cci_row(4, "01/01/2019")]
    posts = []

    def fake_get(url):
        return '<meta name="csrf-token" content="tok-2">'

    def fake_post(url, data=None, headers=None):
        posts.append(dict(data))
        start, length = int(data["start"]), int(data["length"])
        return {"recordsTotal": 9999, "data": rows[start:start + length]}

    items = fetch_cci(date(2025, 6, 1), date(2026, 12, 9), page_size=2,
                      http_get=fake_get, http_post=fake_post,
                      tagger=CompanySectorTagger.from_rows([]))
    assert [i["published_date"] for i in items] == ["2026-03-01", "2026-01-01"]
    assert [p["start"] for p in posts] == ["0", "2"]  # page 2 all pre-start -> stop


# --------------------------------------------------------------------------- #
# CRISIL
# --------------------------------------------------------------------------- #
def crisil_doc(i, rating_date, heading=None, company="HDFC Bank Ltd"):
    return {
        "companyName": company,
        "ratingDate": rating_date,
        "heading": heading or f"Rating action {i}",
        "ratingFileName": f"RatingDoc_{i}.html",
        "prId": str(9000 + i),
        "companyCode": "HDFCBANK",
        "industryName": "Banking",
    }


def test_crisil_parse_and_keyword_tagging():
    payload = {"numFound": 39925, "docs": [
        crisil_doc(1, "Dec 09, 2026", "CRISIL upgrades rating of HDFC Bank to AA+"),
        crisil_doc(2, "Dec 08, 2026", "CRISIL downgrades rating of Acme Ltd"),
        crisil_doc(3, "Dec 07, 2026", "CRISIL reaffirms rating of Acme Ltd at BBB"),
    ]}
    items = parse_crisil_json(payload)
    assert [i["published_date"] for i in items] == ["2026-12-09", "2026-12-08", "2026-12-07"]
    first = items[0]
    assert first["source_name"] == "crisil_ratings" and first["doc_kind"] == "rating_action"
    assert first["timestamp_origin"] == "source"
    assert first["url"] == ("https://www.crisil.com/mnt/winshare/Ratings/"
                            "RatingList/RatingDocs/RatingDoc_1.html")
    assert first["title"] == first["body"] == "CRISIL upgrades rating of HDFC Bank to AA+"
    assert first["extra_json"] == {
        "company_name": "HDFC Bank Ltd", "company_code": "HDFCBANK",
        "industry_name": "Banking", "pr_id": "9001"}

    tagger = CompanySectorTagger.from_rows([
        {"isin": "INE264E01027", "nse_symbol": "HDFCBANK", "bse_code": "500180",
         "company_name": "HDFC Bank Limited", "sector": "Financial Services",
         "industry": "Banking"}])
    tagged = [tag_item(i, tagger) for i in items]
    assert "credit_upgrade" in tagged[0]["sectors"]
    assert "credit_downgrade" in tagged[1]["sectors"]
    assert "credit_reaffirmed" in tagged[2]["sectors"]
    assert tagged[0]["symbols"] == ["HDFCBANK"] and tagged[0]["isins"] == ["INE264E01027"]
    assert "credit_upgrade" in keyword_sectors("rating upgraded to AAA")
    assert "credit_downgrade" in keyword_sectors("rating downgraded")


def crisil_dataset(n=250):
    base = date(2026, 12, 9)
    verbs = ["upgrades", "downgrades", "reaffirms"]
    return [crisil_doc(i, (base - timedelta(days=i)).strftime("%b %d, %Y"),
                       heading=f"CRISIL {verbs[i % 3]} rating {i}")
            for i in range(n)]


def recording_crisil_get(docs, calls):
    def fake_get(url):
        calls.append(url)
        qs = parse_qs(urlparse(url).query)
        assert qs["cmd"] == ["RR"]
        start, limit = int(qs["start"][0]), int(qs["limit"][0])
        assert limit > start  # limit is an END offset, not a page size
        return {"numFound": len(docs), "docs": docs[start:limit]}
    return fake_get


def test_crisil_fetch_end_offset_pagination():
    docs = crisil_dataset(250)
    calls = []
    items = fetch_crisil(date(2021, 1, 1), date(2026, 12, 9),
                         http_get=recording_crisil_get(docs, calls),
                         tagger=CompanySectorTagger.from_rows([]))
    assert len(items) == 250
    starts_limits = [
        (int(parse_qs(urlparse(u).query)["start"][0]),
         int(parse_qs(urlparse(u).query)["limit"][0])) for u in calls
    ]
    assert starts_limits[:2] == [(0, 100), (100, 200)]  # end-offset, NOT page size
    assert starts_limits[2][0] == 200
    assert items[0]["published_date"] == "2026-12-09"
    assert "credit_upgrade" in items[0]["sectors"]


def test_crisil_fetch_stops_before_start_and_at_max():
    docs = crisil_dataset(250)
    calls = []
    start_at = (date(2026, 12, 9) - timedelta(days=120)).isoformat()
    items = fetch_crisil(start_at, date(2026, 12, 9),
                         http_get=recording_crisil_get(docs, calls),
                         tagger=CompanySectorTagger.from_rows([]))
    assert len(items) == 121  # docs 0..120 are >= start (newest-first)
    assert len(calls) == 2  # page 2 crosses start_date -> no page 3

    calls2 = []
    capped = fetch_crisil(date(2021, 1, 1), date(2026, 12, 9), max_items=150,
                          http_get=recording_crisil_get(docs, calls2),
                          tagger=CompanySectorTagger.from_rows([]))
    assert len(capped) == 150
    assert parse_qs(urlparse(calls2[1]).query)["limit"] == ["150"]


# --------------------------------------------------------------------------- #
# Store round-trip + lint + docs
# --------------------------------------------------------------------------- #
def sample_items():
    tagger = CompanySectorTagger.from_rows([
        {"isin": "INE264E01027", "nse_symbol": "HDFCBANK", "bse_code": "500180",
         "company_name": "HDFC Bank Limited", "sector": "Financial Services",
         "industry": "Banking"}])
    dgft = tag_item(parse_dgft_html(dgft_html(DGFT_ROWS[:1]), "notification")[0], tagger)
    cci = tag_item(parse_cci_json({"recordsTotal": 1, "data": [cci_row(7, "10/09/2026")]})[0], tagger)
    crisil = tag_item(parse_crisil_json({"numFound": 1, "docs": [
        crisil_doc(1, "Dec 09, 2026", "CRISIL upgrades rating of HDFC Bank")]})[0], tagger)
    return [dgft, cci, crisil]


def read_policy_rows(db):
    con = connect_ro(db)
    try:
        return con.execute(
            "SELECT source_name, doc_kind, published_date, timestamp_origin, url, "
            "pdf_url, title, symbols_json, sectors_json, extra_json "
            "FROM dated_items ORDER BY published_date, source_name"
        ).fetchall()
    finally:
        con.close()


def test_write_and_merge_round_trip(tmp_path):
    db = tmp_path / "policy_dated.db"
    items = sample_items()
    write_dated_store(db, items, run_id="w4-policy-test-1", script_path=SCRIPT)
    rows = read_policy_rows(db)
    assert len(rows) == 3
    assert {r[0] for r in rows} == {"dgft", "cci", "crisil_ratings"}
    assert all(r[3] == "source" for r in rows)
    crisil_row = [r for r in rows if r[0] == "crisil_ratings"][0]
    assert json.loads(crisil_row[7]) == ["HDFCBANK"]
    assert "credit_upgrade" in json.loads(crisil_row[8])
    assert json.loads(crisil_row[9])["company_name"] == "HDFC Bank Ltd"

    extra = parse_crisil_json({"numFound": 1, "docs": [
        crisil_doc(2, "Dec 08, 2026", "CRISIL reaffirms rating of Acme")]})[0]
    merge_into_store(db, [items[0], extra],  # items[0] is an exact duplicate
                     run_id="w4-policy-test-2", script_path=SCRIPT, notes="top-up")
    rows2 = read_policy_rows(db)
    assert len(rows2) == 4  # duplicate collapsed, new row added


def test_ssd_write_lint_zero_findings_and_docs_named():
    src = (ROOT / SCRIPT).read_text(encoding="utf-8")
    assert lint_source(src, SCRIPT) == []
    doc = (ROOT / "docs/W4_DATED_SOURCES.md").read_text(encoding="utf-8")
    assert "policy_archive_fetcher.py" in doc and "policy_dated.db" in doc
