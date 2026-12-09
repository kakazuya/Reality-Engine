"""W4 PIB + NSDL dated fetcher tests (T-286): zero network, tmp_path only.

PIB hooks and the NSDL session are fakes; fixtures mirror the live shapes
verified 2026-12-09 (pib_feed day listing, NSDL selection options,
fortnightly sector tables in 2021 single-row and 2026 two-row spanned
header styles, Archive.aspx daily 8-column table).
"""
import subprocess
import sys
from datetime import date
from importlib import import_module
from pathlib import Path

from reality_engine.db.readonly import connect_ro
from reality_engine.ingestion.w4_store import CompanySectorTagger
from reality_engine.research.build_run import check_source_columns

fetcher = import_module("reality_engine.ingestion.pib_nsdl_fetcher")

FETCHED = "2026-12-09T00:00:00Z"
TAGGER = CompanySectorTagger.from_rows([
    {"isin": "INE264E01027", "nse_symbol": "HDFCBANK", "bse_code": "500180",
     "company_name": "HDFC Bank Limited", "sector": "Financial Services",
     "industry": "Banking"},
])

# ---------------------------------------------------------------- PIB fakes

PIB_DAY = [
    (101, "Ministry of Finance", "Cabinet approves PLI scheme for HDFC Bank suppliers"),
    (102, "President's Secretariat", "President attends ceremony in New Delhi"),
]


def fake_list_day(session, day):
    assert day == date(2026, 10, 25)
    return list(PIB_DAY)


def make_fake_fetch_body(calls):
    def fake_fetch_body(session, prid):
        calls.append(prid)
        return ("2026-10-25T15:30",
                "Posted On: 25 OCT 2026 3:30PM by PIB Delhi Cabinet approves the "
                "scheme; HDFC Bank welcomes the decision. (Release ID: 101)")
    return fake_fetch_body


def test_pib_day_listing_body_and_item_fields():
    calls = []
    items = fetcher.fetch_pib_items(
        date(2026, 10, 25), date(2026, 10, 25), session=object(), tagger=TAGGER,
        list_day_fn=fake_list_day, fetch_body_fn=make_fake_fetch_body(calls),
        fetched_at=FETCHED)
    assert len(items) == 2
    assert calls == [101]  # gated ceremonial release: no body fetch
    first, second = items
    assert first["source_name"] == "pib" and first["doc_kind"] == "press_release"
    assert first["published_at"] == "2026-10-25T15:30"
    assert first["published_date"] == "2026-10-25"
    assert first["timestamp_origin"] == "source"
    assert first["url"].endswith("PressReleasePage.aspx?PRID=101&reg=3&lang=1")
    assert "Cabinet approves" in first["body"]
    assert first["extra_json"]["prid"] == 101
    assert first["extra_json"]["ministry"] == "Ministry of Finance"
    assert first["symbols_json"] == ["HDFCBANK"]
    assert first["isins_json"] == ["INE264E01027"]
    assert "Banking" in first["sectors_json"]
    # Irrelevant release: title-only row dated by the listing day.
    assert second["body"] is None
    assert second["published_at"] == "2026-10-25T00:00:00Z"


def test_pib_item_posted_fallback_and_rss_parse():
    item = fetcher.build_pib_item(7, "Ministry of Power", "Power sector reforms",
                                  "2026-11-01", None, "body text", tagger=None,
                                  fetched_at=FETCHED)
    assert item["published_at"] == "2026-11-01T00:00:00Z"
    rss = """<?xml version="1.0"?><rss version="2.0"><channel>
    <item><title>Cabinet approves metro scheme</title>
    <link>https://www.pib.gov.in/PressReleasePage.aspx?PRID=555&amp;reg=3</link>
    <pubDate>Mon, 09 Nov 2026 10:15:00 GMT</pubDate>
    <description>Metro scheme approved.</description></item>
    <item><title>Old release</title>
    <link>https://www.pib.gov.in/PressReleasePage.aspx?PRID=1</link>
    <pubDate>Fri, 01 Jan 2021 09:00:00 GMT</pubDate><description>x</description></item>
    </channel></rss>"""
    parsed = fetcher.parse_pib_rss(rss, start=date(2026, 1, 1), end=date(2026, 12, 31))
    assert len(parsed) == 1
    assert parsed[0]["prid"] == 555 and parsed[0]["published_date"] == "2026-11-09"


# ------------------------------------------------------- NSDL fortnight fakes

SELECTION_HTML = """
<select>
<option value="~/StaticReports/Fortnightly_Sector_wise_FII_Investment_Data/FIIInvestSector_Dec152020.html">DEC 15, 2020</option>
<option value="~/StaticReports/Fortnightly_Sector_wise_FII_Investment_Data/FIIInvestSector_Nov302021.html">NOV 30, 2021</option>
<option value="~/StaticReports/Fortnightly_Sector_wise_FII_Investment_Data/FIIInvestSector_Nov302026.html">NOV 30, 2026</option>
</select>"""

FORTNIGHT_2026_HTML = """
<html><body><table>
<tr><td colspan="7">Fortnightly Sector Wise FII Investment Data as on Nov 30, 2026</td></tr>
<tr><td>Sector</td><td colspan="3">AUC</td><td colspan="3">Net FPI Investment</td></tr>
<tr><td></td><td>Equity</td><td>Debt</td><td>Total</td><td>Equity</td><td>Debt</td><td>Total</td></tr>
<tr><td>Banks</td><td>1,000.00</td><td>200.00</td><td>1,200.00</td><td>100.00</td><td>10.00</td><td>110.00</td></tr>
<tr><td>Pharmaceuticals</td><td>400.00</td><td>0.00</td><td>400.00</td><td>(50.00)</td><td>0.00</td><td>(50.00)</td></tr>
<tr><td>Information Technology</td><td>500.00</td><td>-</td><td>500.00</td><td>25.50</td><td>0.00</td><td>25.50</td></tr>
<tr><td>Total</td><td>1,900.00</td><td>200.00</td><td>2,100.00</td><td>75.50</td><td>10.00</td><td>85.50</td></tr>
</table></body></html>"""

FORTNIGHT_2021_HTML = """
<html><body><table>
<tr><td>Sector</td><td>AUC Equity (Rs Cr)</td><td>AUC Total (Rs Cr)</td><td>Net Equity (Rs Cr)</td><td>Net Total (Rs Cr)</td></tr>
<tr><td>Banks</td><td>900.00</td><td>1,100.00</td><td>80.00</td><td>95.00</td></tr>
<tr><td>Pharmaceuticals</td><td>300.00</td><td>300.00</td><td>(20.00)</td><td>(20.00)</td></tr>
<tr><td>Total</td><td>1,200.00</td><td>1,400.00</td><td>60.00</td><td>75.00</td></tr>
</table></body></html>"""


class _Resp:
    def __init__(self, text):
        self.text = text


class FakeNSDLSession:
    """Selection page + static reports + Archive GET/POST dispatch."""

    DAILY_HTML = """
    <html><body><table>
    <tr><td>Date</td><td>Category</td><td>Investment Route</td><td>Gross Purchase</td>
    <td>Gross Sales</td><td>Net Investment (Rs Cr)</td><td>Net Investment (USD Mn)</td><td>USDINR</td></tr>
    <tr><td>02-Jan-2021</td><td>Equity</td><td>FPI</td><td>1,000.00</td><td>800.00</td><td>200.00</td><td>2.70</td><td>Rs. 83.10</td></tr>
    <tr><td></td><td></td><td>Sub-Account</td><td>100.00</td><td>120.00</td><td>(20.00)</td><td>-0.27</td><td>83.10</td></tr>
    <tr><td>04-Jan-2021</td><td>Debt</td><td>FPI</td><td>50.00</td><td>30.00</td><td>20.00</td><td>0.27</td><td>83.20</td></tr>
    </table></body></html>"""

    HIDDEN = ('<input value="vs1" name="__VIEWSTATE" type="hidden" />'
              '<input type="hidden" id="x" name="__EVENTVALIDATION" value="ev1" />')

    def __init__(self):
        self.posts = []
        self.gets = []

    def get(self, url, timeout=None, headers=None):
        self.gets.append((url, headers))
        if "FPI_Fortnightly_Selection" in url:
            return _Resp(SELECTION_HTML)
        if "Archive.aspx" in url:
            return _Resp(self.HIDDEN)
        if "Nov302026" in url:
            return _Resp(FORTNIGHT_2026_HTML)
        if "Nov302021" in url:
            return _Resp(FORTNIGHT_2021_HTML)
        return _Resp("<html><body>report</body></html>")

    def post(self, url, data=None, timeout=None, headers=None):
        self.posts.append((url, dict(data or {}), headers))
        return _Resp(self.DAILY_HTML)


def test_parse_fortnight_selection_range_and_dates():
    entries = fetcher.parse_fortnight_selection(
        SELECTION_HTML, date(2021, 1, 1), date(2026, 12, 9))
    assert [e["report_date"] for e in entries] == ["2021-11-30", "2026-11-30"]
    assert entries[1]["url"].endswith("FIIInvestSector_Nov302026.html")
    assert fetcher.parse_selector_date("NOV 30, 2026") == "2026-11-30"
    assert fetcher.parse_selector_date("30-Nov-2021") == "2021-11-30"


def test_fortnight_table_parsing_both_header_styles():
    flows26 = fetcher.parse_fortnight_flows(
        FORTNIGHT_2026_HTML, "2026-11-30", "https://x/r26.html", fetched_at=FETCHED)
    assert [f["sector_name"] for f in flows26] == [
        "Banks", "Information Technology", "Pharmaceuticals"]  # Total row dropped
    banks = flows26[0]
    assert banks["auc_equity_cr"] == 1000.0 and banks["auc_total_cr"] == 1200.0
    assert banks["net_equity_cr"] == 100.0 and banks["net_total_cr"] == 110.0
    pharma = [f for f in flows26 if f["sector_name"] == "Pharmaceuticals"][0]
    assert pharma["net_total_cr"] == -50.0  # parenthesised negative
    assert banks["content_hash"] and len(banks["content_hash"]) == 64

    flows21 = fetcher.parse_fortnight_flows(
        FORTNIGHT_2021_HTML, "2021-11-30", "https://x/r21.html", fetched_at=FETCHED)
    assert len(flows21) == 2
    assert flows21[0]["sector_name"] == "Banks"
    assert flows21[0]["auc_total_cr"] == 1100.0 and flows21[0]["net_total_cr"] == 95.0


def test_fortnight_item_summary_and_collect():
    session = FakeNSDLSession()
    items, flows = fetcher.collect_nsdl_fortnight(
        date(2021, 1, 1), date(2026, 12, 9), session=session, fetched_at=FETCHED)
    assert [i["published_date"] for i in items] == ["2021-11-30", "2026-11-30"]
    assert len(flows) == 5  # 2 (2021) + 3 (2026)
    refs = [h for _, h in session.gets if h and h.get("Referer")]
    assert refs and "FPI_Fortnightly_Selection" in refs[0]["Referer"]
    item = items[1]
    assert item["source_name"] == "nsdl_fpi_fortnight"
    assert item["doc_kind"] == "fpi_fortnight_report"
    assert item["timestamp_origin"] == "source"
    assert "Banks" in item["body"] and "Pharmaceuticals" in item["body"]
    extra = item["extra_json"]
    assert extra["n_sectors"] == 3 and extra["top_inflows"][0] == "Banks"
    assert extra["top_outflows"][0] == "Pharmaceuticals"
    assert "Banks" in item["sectors_json"]


# ----------------------------------------------------------------- NSDL daily

def test_daily_html_parsing_forward_fill():
    rows = fetcher.parse_daily_html(FakeNSDLSession.DAILY_HTML, fetched_at=FETCHED)
    assert len(rows) == 3
    assert rows[0] == {
        "trade_date": "2021-01-02", "asset_class": "Equity", "route": "FPI",
        "gross_purchase_cr": 1000.0, "gross_sales_cr": 800.0, "net_cr": 200.0,
        "net_usd_mn": 2.7, "usdinr": 83.1,
        "url": fetcher.NSDL_DAILY_URL, "fetched_at": FETCHED}
    assert rows[1]["trade_date"] == "2021-01-02" and rows[1]["asset_class"] == "Equity"
    assert rows[1]["net_cr"] == -20.0
    assert rows[2]["trade_date"] == "2021-01-04" and rows[2]["asset_class"] == "Debt"


def test_daily_html_rowspan_and_derivatives_exclusion():
    two_table_html = """
    <html><body>
    <table>
      <tr><th>Reporting Date</th><th>Debt/Equity</th><th>Investment Route</th>
          <th>Gross Purchases (Rs. Cr)</th><th>Gross Sales (Rs. Cr)</th>
          <th>Net Investment (Rs. Cr)</th><th>Net Investment (USD mn)</th><th>Conversion Rate</th></tr>
      <tr><td rowspan="3">02-Nov-2026</td><td rowspan="2">Equity</td>
          <td>Stock Exchange</td><td>21334.02</td><td>17015.12</td><td>4318.90</td><td>512.10</td><td>84.33</td></tr>
      <tr><td>Primary market &amp; others</td><td>100.00</td><td>50.00</td><td>50.00</td><td>5.93</td><td>84.33</td></tr>
      <tr><td>Debt</td><td>General Route</td><td>500.00</td><td>600.00</td><td>-100.00</td><td>-11.86</td><td>84.33</td></tr>
      <tr><td rowspan="2">Total for November</td><td>Equity</td>
          <td>Stock Exchange</td><td>99999.00</td><td>88888.00</td><td>11111.00</td><td>1300.00</td><td>84.33</td></tr>
      <tr><td>Total</td><td>Total</td><td>99999.00</td><td>88888.00</td><td>11111.00</td><td>1300.00</td><td>84.33</td></tr>
      <tr><td>Total for 2026</td><td>Equity</td><td>Stock Exchange</td><td>500000.00</td><td>400000.00</td><td>100000.00</td><td>12000.00</td><td>84.33</td></tr>
    </table>
    <table>
      <tr><th>Reporting Date</th><th>Derivative Product</th><th>Buy Contracts</th>
          <th>Buy Amount</th><th>Sell Contracts</th><th>Sell Amount</th><th>OI Contracts</th><th>OI Amount</th></tr>
      <tr><td>02-Nov-2026</td><td>Index Futures</td><td>11157.00</td><td>1709.31</td><td>13877</td><td>2156.34</td><td>309633</td><td>47536.53</td></tr>
      <tr><td>03-Nov-2026</td><td>Index Futures</td><td>10000.00</td><td>1500.00</td><td>12000</td><td>1800.00</td><td>300000</td><td>46000.00</td></tr>
      <tr><td>04-Nov-2026</td><td>Index Futures</td><td>10000.00</td><td>1500.00</td><td>12000</td><td>1800.00</td><td>300000</td><td>46000.00</td></tr>
      <tr><td>05-Nov-2026</td><td>Index Futures</td><td>10000.00</td><td>1500.00</td><td>12000</td><td>1800.00</td><td>300000</td><td>46000.00</td></tr>
    </table>
    </body></html>
    """
    rows = fetcher.parse_daily_html(two_table_html, fetched_at=FETCHED)
    assert len(rows) == 3
    assert all(r["asset_class"] in ("Equity", "Debt") for r in rows)
    se = [r for r in rows if r["route"] == "Stock Exchange"][0]
    assert se["trade_date"] == "2026-11-02" and se["net_cr"] == 4318.90
    pm = [r for r in rows if "Primary" in r["route"]][0]
    assert pm["trade_date"] == "2026-11-02" and pm["asset_class"] == "Equity"
    debt = [r for r in rows if r["asset_class"] == "Debt"][0]
    assert debt["trade_date"] == "2026-11-02" and debt["net_cr"] == -100.0


def test_collect_daily_posts_month_end_and_items():
    session = FakeNSDLSession()
    items, flows = fetcher.collect_nsdl_daily(
        date(2021, 1, 1), date(2021, 1, 31), session=session, fetched_at=FETCHED)
    assert len(session.posts) == 1
    _, form, headers = session.posts[0]
    assert form["__VIEWSTATE"] == "vs1" and form["__EVENTVALIDATION"] == "ev1"
    assert form["txtDate"] == "31-Jan-2021" == form["hdnDate"]
    assert form["__EVENTTARGET"] == "btnSubmit1"
    assert len(flows) == 3
    assert [i["published_date"] for i in items] == ["2021-01-02", "2021-01-04"]
    assert items[0]["source_name"] == "nsdl_fpi_daily"
    assert items[0]["doc_kind"] == "fpi_daily_flow"
    assert items[0]["extra_json"] == {"trade_date": "2021-01-02", "n_rows": 2, "net_cr": 180.0}
    assert fetcher.month_ends_in_range(date(2021, 1, 15), date(2021, 3, 10)) == [
        date(2021, 1, 31), date(2021, 2, 28), date(2021, 3, 10)]


def test_daily_months_catchup_anchors_range():
    session = FakeNSDLSession()
    items, flows = fetcher.collect_nsdl_daily(
        date(2021, 1, 1), date(2021, 2, 28), session=session, daily_months=1,
        fetched_at=FETCHED)
    # Last 1 month-end only: one POST for 28-Feb-2021; Jan-dated fixture rows
    # fall outside the anchored range and are filtered out.
    assert [p[1]["txtDate"] for p in session.posts] == ["28-Feb-2021"]
    assert flows == [] and items == []


# ------------------------------------------------------------- store / merge

def _read(db, sql):
    con = connect_ro(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_run_fetch_and_incremental_merge_preserves_everything(tmp_path):
    out = tmp_path / "pib_nsdl_dated.db"
    session = FakeNSDLSession()

    counts = fetcher.run_fetch(
        out, pib_start=date(2026, 10, 25), pib_end=date(2026, 10, 25),
        nsdl_start=date(2021, 1, 1), nsdl_end=date(2026, 12, 9),
        skip_nsdl_daily=True, tagger=TAGGER, pib_session_obj=object(),
        nsdl_session_obj=session, list_day_fn=fake_list_day,
        fetch_body_fn=make_fake_fetch_body([]), delay=0, fetched_at=FETCHED)
    assert counts["pib"] == 2 and counts["nsdl_fortnight_items"] == 2
    assert counts["nsdl_fortnight_rows"] == 5 and counts["nsdl_daily_rows"] == 0
    assert _read(out, "SELECT COUNT(*) FROM dated_items") == [(4,)]
    assert _read(out, "SELECT COUNT(*) FROM nsdl_fpi_fortnight_flows") == [(5,)]
    assert _read(out, "SELECT COUNT(*) FROM nsdl_fpi_daily_flows") == [(0,)]
    tables = {r[0] for r in _read(out, "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"dated_items", "nsdl_fpi_fortnight_flows", "nsdl_fpi_daily_flows",
            "w4_build_meta", "build_run"} <= tables
    fort_cols = [r[1] for r in _read(out, "PRAGMA table_info(nsdl_fpi_fortnight_flows)")]
    assert fort_cols == ["report_date", "sector_name", "auc_equity_cr", "auc_total_cr",
                         "net_equity_cr", "net_total_cr", "url", "content_hash", "fetched_at",
                         "run_id", "src_doc", "src_row"]
    # W1 audit trail: every table passes check_source_columns, rows stamped.
    for table in ("dated_items", "nsdl_fpi_fortnight_flows", "nsdl_fpi_daily_flows"):
        cols = [r[1] for r in _read(out, f"PRAGMA table_info({table})")]
        assert check_source_columns(cols) == [], table
    assert _read(out, "SELECT COUNT(*) FROM build_run") >= [(1,)]
    assert _read(out, "SELECT COUNT(*) FROM nsdl_fpi_fortnight_flows "
                      "WHERE run_id = '' OR src_doc = '' OR src_row = ''") == [(0,)]
    assert _read(out, "SELECT src_row FROM nsdl_fpi_fortnight_flows "
                      "ORDER BY report_date, sector_name LIMIT 1") == [("2021-11-30|Banks",)]

    # Second run: daily only (PIB/fortnight skipped). Prior rows must survive,
    # and re-added daily rows must not duplicate on a repeat of the same run.
    counts2 = fetcher.run_fetch(
        out, pib_start=date(2026, 10, 25), pib_end=date(2026, 10, 25),
        nsdl_start=date(2021, 1, 1), nsdl_end=date(2021, 1, 31),
        skip_pib=True, skip_nsdl_fortnight=True, tagger=TAGGER,
        nsdl_session_obj=session, delay=0, fetched_at=FETCHED)
    assert counts2["nsdl_daily_rows"] == 3 and counts2["nsdl_daily_items"] == 2
    assert _read(out, "SELECT COUNT(*) FROM dated_items") == [(6,)]  # 4 kept + 2 daily
    assert _read(out, "SELECT COUNT(*) FROM nsdl_fpi_fortnight_flows") == [(5,)]  # preserved
    assert _read(out, "SELECT COUNT(*) FROM nsdl_fpi_daily_flows") == [(3,)]

    fetcher.run_fetch(
        out, pib_start=date(2026, 10, 25), pib_end=date(2026, 10, 25),
        nsdl_start=date(2021, 1, 1), nsdl_end=date(2021, 1, 31),
        skip_pib=True, skip_nsdl_fortnight=True, tagger=TAGGER,
        nsdl_session_obj=FakeNSDLSession(), delay=0, fetched_at=FETCHED)
    assert _read(out, "SELECT COUNT(*) FROM dated_items") == [(6,)]
    assert _read(out, "SELECT COUNT(*) FROM nsdl_fpi_daily_flows") == [(3,)]

    meta = _read(out, "SELECT script_path, row_count FROM w4_build_meta")
    assert meta[0][0] == "reality_engine/ingestion/pib_nsdl_fetcher.py" and meta[0][1] == 6
    assert not Path(str(out) + ".tmp").exists()
    srcs = {r[0] for r in _read(out, "SELECT DISTINCT source_name FROM dated_items")}
    assert srcs == {"pib", "nsdl_fpi_fortnight", "nsdl_fpi_daily"}


def test_write_store_merge_dedupes_side_rows_directly(tmp_path):
    out = tmp_path / "store.db"
    flow = {"report_date": "2026-11-30", "sector_name": "Banks", "auc_equity_cr": 1.0,
            "auc_total_cr": 2.0, "net_equity_cr": 3.0, "net_total_cr": 4.0,
            "url": "https://x/r", "content_hash": "h1", "fetched_at": FETCHED}
    daily = {"trade_date": "2021-01-02", "asset_class": "Equity", "route": "FPI",
             "gross_purchase_cr": 1.0, "gross_sales_cr": 2.0, "net_cr": 3.0,
             "net_usd_mn": 4.0, "usdinr": 5.0, "url": fetcher.NSDL_DAILY_URL,
             "fetched_at": FETCHED}
    fetcher.write_pib_nsdl_store(out, [], [flow, dict(flow)], [daily], run_id="pib-test-1")
    # Merge with no new rows at all: everything already stored must survive.
    fetcher.write_pib_nsdl_store(out, [], [], [], run_id="pib-test-2")
    assert _read(out, "SELECT COUNT(*) FROM nsdl_fpi_fortnight_flows") == [(1,)]
    assert _read(out, "SELECT COUNT(*) FROM nsdl_fpi_daily_flows") == [(1,)]
    # Prior build_run history survives; side rows keep their original stamp.
    assert {r[0] for r in _read(out, "SELECT run_id FROM build_run")} == {"pib-test-1", "pib-test-2"}
    assert _read(out, "SELECT run_id, src_doc, src_row FROM nsdl_fpi_fortnight_flows") == [
        ("pib-test-1", "https://x/r", "2026-11-30|Banks")]
    assert _read(out, "SELECT run_id, src_doc, src_row FROM nsdl_fpi_daily_flows") == [
        ("pib-test-1", fetcher.NSDL_DAILY_URL, "2021-01-02|Equity|FPI")]
    for table in ("dated_items", "nsdl_fpi_fortnight_flows", "nsdl_fpi_daily_flows"):
        cols = [r[1] for r in _read(out, f"PRAGMA table_info({table})")]
        assert check_source_columns(cols) == [], table


def test_ssd_write_lint_zero_findings():
    proc = subprocess.run(
        [sys.executable, "-m", "reality_engine.scripts.ssd_write_lint",
         str(Path(fetcher.__file__))],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith("0 finding(s)"), proc.stdout
