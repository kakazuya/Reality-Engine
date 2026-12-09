"""W4 quarterly-results 2010-2020 fetcher tests (T-301): zero network, stores only in tmp_path.

Fixtures reproduce the live NSE shapes checked on 2026-12-09: the single-column
``Description | Amount(Rs. in lakhs)`` HTML tables (RELIANCE Dec-2013 non-banking layout
with its out-of-order Part II rows, HDFCBANK / SBIN banking layouts), the Ind-AS and
banking XBRL instances (undeclared ``OneD`` / ``FourD`` contexts), and the list-API row.
"""
import json
import sqlite3
import subprocess
import sys
from datetime import date
from importlib import import_module
from pathlib import Path

import pytest

res = import_module("reality_engine.ingestion.results_2010_fetcher")
from reality_engine.research.build_run import check_source_columns  # noqa: E402
from reality_engine.scripts.ssd_write_lint import lint_source  # noqa: E402

FETCHED = "2026-12-09T00:00:00Z"


def _html(rows, unit="Amount(Rs. in lakhs)"):
    body = "".join(
        "<TR><TD class=t1>\n{}</td>\n<TD class=t0 nowrap>\n{}</td>\n</tr>\n".format(label, value)
        if value is not None else
        "<tr><td colspan=2><b><center>{}</center></b></td></tr>\n".format(label)
        for label, value in rows)
    return (
        "<HTML><HEAD><script>var x = 'Profit before tax 1';</script></HEAD><BODY>"
        "<TABLE><TR><TD>Symbol</TD><TD>X</TD></TR></TABLE>"
        "<table><tr><td class=tablehead>Description</td><td class=tablehead> {}</td></tr>\n{}"
        "</table></BODY></HTML>".format(unit, body))


RELIANCE_ROWS = [
    ("Part I", None), ("Income from operations", None),
    ("(a)  Net sales/income from operations (Net of excise duty)", "10352081.00"),
    ("(b)  Other operating income", "0.00"),
    ("<b>Total income from operations (net) ( a + b)</b>", "10352081.00"),
    ("Expenses", None), ("(a) Cost of materials consumed", "8612415.00"),
    # NSE's HTML really interleaves Part II headers inside the expenses block:
    ("Part II", None), ("PARTICULARS OF SHAREHOLDING", None), ("Public shareholding", None),
    ("(e) Depreciation and amortisation expense", "214245.00"),
    ("Total expenses", "9804096.00"),
    ("Profit / (Loss) from operations before other income, finance costs and exceptional items", "547985.00"),
    ("Other income", "230459.00"),
    ("Profit / (Loss) from ordinary activities before finance costs and exceptional items", "778444.00"),
    ("Finance costs ", "79198.00"),
    ("Profit / (Loss) from ordinary activities after finance costs but before exceptional items", "699246.00"),
    ("Profit / (Loss) from ordinary activities before tax", "699246.00"),
    ("Tax expense", "148163.00"),
    ("Net Profit / (Loss) from ordinary activities after tax", "551083.00"),
    ("Net Profit / (Loss) for the period", "551083.00"),
    ("Net Profit / (Loss) after taxes, minority interest and share of profit / (loss) of associates", "551083"),
    ("Face Value (in Rs.)", "10.00"), ("Paid-up equity share capital", "323125.00"),
    ("Earnings per share (before extraordinary items) (not annualised):", None),
    ("(a) Basic", "17.01"), ("(b) Diluted", "17.02"),
    ("Earnings per share (after extraordinary items) (not annualised):", None),
    ("(a) Basic", "17.07"), ("(b) Diluted", "17.08"),
    ("- Number of shares", "1767285330.00"), ("- Percentage of shareholding", "54.69"),
    ("- Number of shares", "0"), ("Promoters and Promoter Group Shareholding", None),
    ("a) Pledged / Encumbered", None),
    ("- Percentage of shares (as a % of the total shareholding of promoter and promoter group)", "0.00"),
    ("- Percentage of shares (as a % of the total share capital of the company)", "0.00"),
    ("- Number of shares", "1463961977.00"), ("b) Non - encumbered", None),
    ("- Percentage of shares (as a % of the total shareholding of the Promoter and Promoter group)", "100.00"),
    ("- Percentage of shares (as a % of the total share capital of the company)", "45.31"),
    ("Received during the Quarter", "888.00"),
    ("Segment Reporting (Rs.lakhs)", None), ("Segment Revenue", None),
    ("Net sales/Income from Operations", "10638358.00"), ("Total Profit Before Tax", "111.00"),
]

HDFCBANK_ROWS = [
    ("Interest Earned", "1059068.00"), ("Other Income", "214827.00"), ("<b>Total Income</b>", "1273895.00"),
    ("Interest Expended", "595591.00"),
    ("Operating Profit before provisions and contingencies", "388797.00"),
    ("Profit(+) / Loss(-) from Ordinary Activities before tax", "349913.00"),
    ("Tax Expense", "117343.00"),
    ("Net Profit(+) / Loss(-) from Ordinary Activities after tax", "232570.00"),
    ("Net Profit (+) / Loss (-) for the period", "232570.00"),
    ("Face Value (in Rs.)", "2.00"), ("Paid-up Equity Share Capital (in Rs.)", "47892.00"),
    ("Capital Adequacy Ratio", "14.70"),
    ("Basic EPS before Extraordinary items (in Rs.)", "9.80"),
    ("Diluted EPS before Extraordinary items (in Rs.)", "9.70"),
    ("Basic EPS after Extraordinary items (in Rs.)", "9.81"),
    ("Diluted EPS after Extraordinary items (in Rs.)", "9.71"),
    ("Gross/Net NPA", "301784.00"), ("% of Gross/Net NPA", "1.00"), ("Return on Assets", "0.5"),
    ("Public Shareholding (Number of Shares)", "1444372788.00"), ("Public Shareholding (%)", "60.30"),
    ("Promoter & Promoter group Number of Shares Pledged / Encumbered", "0.00"),
    ("Promoter & Promoter group Shares Pledged / Encumbered (as a % of total shareholding of Promoter and Promoter Group)", "-"),
    ("Promoter & Promoter group Shares Pledged / Encumbered (as a % total share capital of the company)", "-"),
    ("Promoter & Promoter group Number of Shares Non-encumbered", "543216100.00"),
    ("Promoter & Promoter group Shares Non-encumbered (as a % of total shareholding of Promoter and Promoter Group)", "100.00"),
    ("Promoter & Promoter group Shares Non-encumbered (as a % total share capital of the company)", "22.70"),
    ("Segment Reporting (Rs.lakhs)", None),
    ("Net sales/Income from Operations", "1273895.00"), ("Total Profit Before Tax", "349913.00"),
]


def _xbrl(body, extra_contexts=""):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<xbrli:xbrl xmlns:in-bse-fin="http://www.bseindia.com/xbrl/fin/2018-03-31/in-bse-fin" '
        'xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">'
        + extra_contexts + body + "</xbrli:xbrl>")


SEGMENT_CONTEXT = (
    '<xbrli:context id="OneReportableSegmentRevenue01D"><xbrli:entity><xbrli:identifier scheme="x">REL'
    "</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:startDate>2019-10-01</xbrli:startDate>"
    "<xbrli:endDate>2019-12-31</xbrli:endDate></xbrli:period><xbrli:scenario>"
    '<xbrldi:explicitMember dimension="in-bse-fin:Axis">in-bse-fin:M</xbrldi:explicitMember>'
    "</xbrli:scenario></xbrli:context>")

INDAS_BODY = (
    '<in-bse-fin:RevenueFromOperations contextRef="OneD" unitRef="INR" decimals="-7">901520000000.00</in-bse-fin:RevenueFromOperations>'
    '<in-bse-fin:RevenueFromOperations contextRef="FourD" unitRef="INR" decimals="-7">2735480000000.00</in-bse-fin:RevenueFromOperations>'
    '<in-bse-fin:RevenueFromOperations contextRef="OneReportableSegmentRevenue01D" unitRef="INR">111.00</in-bse-fin:RevenueFromOperations>'
    '<in-bse-fin:OtherIncome contextRef="OneD" unitRef="INR">39540000000.00</in-bse-fin:OtherIncome>'
    '<in-bse-fin:Income contextRef="OneD" unitRef="INR">941060000000.00</in-bse-fin:Income>'
    '<in-bse-fin:FinanceCosts contextRef="OneD" unitRef="INR">25200000000.00</in-bse-fin:FinanceCosts>'
    '<in-bse-fin:DepreciationDepletionAndAmortisationExpense contextRef="OneD" unitRef="INR">25510000000.00</in-bse-fin:DepreciationDepletionAndAmortisationExpense>'
    '<in-bse-fin:ProfitBeforeTax contextRef="OneD" unitRef="INR">117540000000.00</in-bse-fin:ProfitBeforeTax>'
    '<in-bse-fin:TaxExpense contextRef="OneD" unitRef="INR">21690000000.00</in-bse-fin:TaxExpense>'
    '<in-bse-fin:ProfitLossForPeriod contextRef="OneD" unitRef="INR">95850000000.00</in-bse-fin:ProfitLossForPeriod>'
    '<in-bse-fin:PaidUpValueOfEquityShareCapital contextRef="OneD" unitRef="INR">63390000000.00</in-bse-fin:PaidUpValueOfEquityShareCapital>'
    '<in-bse-fin:FaceValueOfEquityShareCapital contextRef="OneD" unitRef="INRPerShare">10</in-bse-fin:FaceValueOfEquityShareCapital>'
    '<in-bse-fin:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations contextRef="OneD" unitRef="INRPerShare">15.12</in-bse-fin:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations>'
    '<in-bse-fin:DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations contextRef="OneD" unitRef="INRPerShare">15.10</in-bse-fin:DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations>'
)

BANK_BODY = (
    '<in-bse-fin:InterestEarned contextRef="OneD" unitRef="INR">667345000000.00</in-bse-fin:InterestEarned>'
    '<in-bse-fin:OtherIncome contextRef="OneD" unitRef="INR">92461500000.00</in-bse-fin:OtherIncome>'
    '<in-bse-fin:Income contextRef="OneD" unitRef="INR">759806500000.00</in-bse-fin:Income>'
    '<in-bse-fin:InterestExpended contextRef="OneD" unitRef="INR">379145600000.00</in-bse-fin:InterestExpended>'
    '<in-bse-fin:OperatingProfitBeforeProvisionAndContingencies contextRef="OneD" unitRef="INR">173331600000.00</in-bse-fin:OperatingProfitBeforeProvisionAndContingencies>'
    '<in-bse-fin:ProfitLossFromOrdinaryActivitiesBeforeTax contextRef="OneD" unitRef="INR">69907700000.00</in-bse-fin:ProfitLossFromOrdinaryActivitiesBeforeTax>'
    '<in-bse-fin:ProfitLossForThePeriod contextRef="OneD" unitRef="INR">51962200000.00</in-bse-fin:ProfitLossForThePeriod>'
    '<in-bse-fin:PercentageOfGrossNpa contextRef="OneD" unitRef="pure">0.0477</in-bse-fin:PercentageOfGrossNpa>'
    '<in-bse-fin:ReturnOnAssets contextRef="OneD" unitRef="pure">0.0049</in-bse-fin:ReturnOnAssets>'
)


def api_row(symbol="RELIANCE", to_date="31-Dec-2013", from_date="01-Oct-2013", **kw):
    row = {
        "symbol": symbol, "isin": "INE002A01018", "companyName": "Reliance Industries Limited",
        "fromDate": from_date, "toDate": to_date, "broadCastDate": "17-Jan-2014 14:29:02",
        "filingDate": "17-Jan-2014 14:29", "exchdisstime": "17-Jan-2014 14:29:30",
        "consolidated": "Non-Consolidated", "audited": "Un-Audited", "cumulative": "Non-cumulative",
        "period": "Quarterly", "relatingTo": "Third Quarter", "bank": "N", "indAs": "Non-Ind-AS",
        "seqNumber": "113918",
        "resultDetailedDataLink": f"https://nsearchives.nseindia.in/archives/financial_results/financial_res_{symbol}_113918.html",
        "xbrl": "https://nsearchives.nseindia.in/corporate/xbrl/-",
    }
    row.update(kw)
    return row


# --------------------------------------------------------------------------- #
# value / date helpers
# --------------------------------------------------------------------------- #
def test_parse_num_edges():
    assert res.parse_num("10352081.00") == 10352081.0
    assert res.parse_num("1,234.5") == 1234.5
    assert res.parse_num("(12.5)") == -12.5
    assert res.parse_num("54.69%") == 54.69
    assert res.parse_num("0") == 0.0
    for junk in ("-", "", "Nil", "Click here", None, True, "abc"):
        assert res.parse_num(junk) is None, junk


def test_pit_date_parsing():
    assert res.parse_published_at("17-Jan-2014 14:29:02") == "2014-01-17T14:29:02"
    assert res.parse_published_at("17-Jan-2014 14:29") == "2014-01-17T14:29:00"
    assert res.parse_published_at("17-JAN-2014") == "2014-01-17T00:00:00"
    assert res.parse_published_at("-") is None and res.parse_published_at(None) is None
    assert res.parse_nse_date("31-Dec-2013") == date(2013, 12, 31)
    assert res.parse_nse_date("17-Jan-2014 14:29:02") == date(2014, 1, 17)
    assert res.fiscal_labels(date(2013, 12, 31)) == ("FY2014", "Q3")
    assert res.fiscal_labels(date(2014, 3, 31)) == ("FY2014", "Q4")
    assert res.fiscal_labels(date(2012, 6, 30)) == ("FY2013", "Q1")


def test_select_filings_range_quarter_and_pit_chain():
    rows = [
        api_row(),                                              # in range
        api_row(to_date="30-Sep-2009", from_date="01-Jul-2009"),  # before start
        api_row(to_date="31-Mar-2021", from_date="01-Jan-2021"),  # after end
        api_row(to_date="31-Dec-2013", from_date="01-Apr-2013", seqNumber="9"),  # 9-month cumulative
        api_row(seqNumber="2", broadCastDate=None, filingDate="18-Jan-2014 09:00"),  # chain: filingDate
        api_row(seqNumber="3", broadCastDate="-", filingDate="", exchdisstime="19-Jan-2014 10:11:12"),
        api_row(seqNumber="4", broadCastDate=None, filingDate=None, exchdisstime=None),  # no PIT
        api_row(seqNumber="5", to_date="garbage"),                                      # no quarter
        "junk",
    ]
    filings, stats = res.select_filings(rows, date(2010, 1, 1), date(2020, 12, 31))
    assert [f["seq_number"] for f in filings] == ["113918", "2", "3"]
    assert [f["published_at"] for f in filings] == [
        "2014-01-17T14:29:02", "2014-01-18T09:00:00", "2014-01-19T10:11:12"]
    assert stats == {"listed": 8, "out_of_range": 2, "not_quarter": 1, "no_date": 2}
    assert filings[0]["consolidated"] == "Standalone" and filings[0]["audited"] == "Unaudited"
    assert filings[0]["detail_url"].endswith("financial_res_RELIANCE_113918.html")
    assert filings[0]["xbrl_url"] is None  # '.../xbrl/-' means none filed


# --------------------------------------------------------------------------- #
# HTML detail
# --------------------------------------------------------------------------- #
def test_html_manufacturing_reliance_layout():
    d = res.parse_results_html(_html(RELIANCE_ROWS))
    v = d["values"]
    assert d["format"] == "html" and "layout=non-banking" in d["note"]
    assert v["revenue"] == pytest.approx(103520.81)      # lakhs / 100, 'Total income from operations (net)'
    assert v["other_income"] == pytest.approx(2304.59)
    assert v["total_income"] == pytest.approx(103520.81 + 2304.59)
    assert v["operating_profit"] == pytest.approx(5479.85)
    assert v["depreciation"] == pytest.approx(2142.45)
    assert v["ebitda"] == pytest.approx(5479.85 + 2142.45)
    assert v["finance_costs"] == pytest.approx(791.98)
    assert v["pbt"] == pytest.approx(6992.46)             # not the segment 'Total Profit Before Tax' (111)
    assert v["tax"] == pytest.approx(1481.63)
    assert v["pat"] == pytest.approx(5510.83)
    assert v["paid_up"] == pytest.approx(3231.25)
    assert v["face_value"] == 10.0                         # never scaled
    assert (v["eps_basic"], v["eps_diluted"]) == (17.07, 17.08)  # after-extraordinary preferred
    assert v["gross_npa_pct"] is None and v["capital_adequacy_pct"] is None and v["roa_pct"] is None
    p = d["part2"]                                         # positional: rows are out of order in the HTML
    assert p["public_shares"] == 1767285330.0 and p["public_pct"] == 54.69
    assert p["promoter_shares_pledged"] == 0.0 and p["promoter_shares_non_encumbered"] == 1463961977.0
    assert p["promoter_pledged_pct_of_promoter"] == 0.0 and p["promoter_pledged_pct_of_total"] == 0.0
    assert p["promoter_non_encumbered_pct_of_promoter"] == 100.0 and p["promoter_non_encumbered_pct"] == 45.31
    assert p["promoter_pct_of_total"] == pytest.approx(45.31)
    assert p["public_pct"] + p["promoter_pct_of_total"] == pytest.approx(100.0)


def test_html_unit_crores_is_not_divided():
    rows = [("Net sales/income from operations", "100.00"), ("Net Profit / (Loss) for the period", "10.00")]
    d = res.parse_results_html(_html(rows, unit="Amount(Rs. in Crores)"))
    assert d["values"]["revenue"] == 100.0 and d["values"]["pat"] == 10.0


def test_html_bank_hdfcbank_layout():
    d = res.parse_results_html(_html(HDFCBANK_ROWS))
    v = d["values"]
    assert "layout=banking" in d["note"]
    assert v["revenue"] == pytest.approx(10590.68)         # Interest Earned
    assert v["other_income"] == pytest.approx(2148.27)
    assert v["total_income"] == pytest.approx(12738.95)
    assert v["operating_profit"] == pytest.approx(3887.97)
    assert v["ebitda"] == pytest.approx(3887.97) and v["depreciation"] is None
    assert v["finance_costs"] == pytest.approx(5955.91)    # Interest Expended
    assert v["pbt"] == pytest.approx(3499.13) and v["tax"] == pytest.approx(1173.43)
    assert v["pat"] == pytest.approx(2325.70)
    assert v["paid_up"] == pytest.approx(478.92) and v["face_value"] == 2.0
    assert (v["eps_basic"], v["eps_diluted"]) == (9.81, 9.71)
    assert v["capital_adequacy_pct"] == 14.7 and v["roa_pct"] == 0.5
    assert v["gross_npa_pct"] is None and v["npa_pct_ambiguous"] == 1.0  # '% of Gross/Net NPA' is not guessed
    p = d["part2"]
    assert p["public_pct"] == 60.3 and p["public_shares"] == 1444372788.0
    assert p["promoter_shares_pledged"] == 0.0 and p["promoter_shares_non_encumbered"] == 543216100.0
    assert p["promoter_pledged_pct_of_promoter"] is None   # '-' stays NULL, not invented
    assert p["promoter_non_encumbered_pct"] == 22.7 and p["promoter_pct_of_total"] == pytest.approx(22.7)


def test_html_gross_npa_label_and_empty_page():
    rows = [("Interest Earned", "100.00"), ("Percentage of Gross NPAs (%)", "4.20"), ("Net NPA (%)", "2.10")]
    d = res.parse_results_html(_html(rows))
    assert d["values"]["gross_npa_pct"] == 4.2 and d["values"]["npa_pct_ambiguous"] is None
    empty = res.parse_results_html("<html><body>no table</body></html>")
    assert all(v is None for v in empty["values"].values())


# --------------------------------------------------------------------------- #
# XBRL detail
# --------------------------------------------------------------------------- #
def test_xbrl_2019_onecontext_inr_to_crore():
    d = res.parse_results_xbrl(_xbrl(INDAS_BODY, SEGMENT_CONTEXT), date(2019, 12, 31))
    v = d["values"]
    assert d["format"] == "xbrl"
    assert v["revenue"] == pytest.approx(90152.0)          # OneD, not FourD (273548) nor the segment fact
    assert v["other_income"] == pytest.approx(3954.0)
    assert v["total_income"] == pytest.approx(94106.0)
    assert v["finance_costs"] == pytest.approx(2520.0)
    assert v["depreciation"] == pytest.approx(2551.0)
    assert v["pbt"] == pytest.approx(11754.0) and v["tax"] == pytest.approx(2169.0)
    assert v["pat"] == pytest.approx(9585.0) and v["paid_up"] == pytest.approx(6339.0)
    assert v["face_value"] == 10.0                          # per-share, not /1e7
    assert (v["eps_basic"], v["eps_diluted"]) == (15.12, 15.10)
    assert v["operating_profit"] == pytest.approx(11754.0 + 2520.0 - 3954.0)
    assert "derived" in d["note"]
    assert v["ebitda"] == pytest.approx(v["operating_profit"] + 2551.0)


def test_xbrl_bank_fractions_become_percent():
    d = res.parse_results_xbrl(_xbrl(BANK_BODY), date(2020, 12, 31))
    v = d["values"]
    assert v["revenue"] == pytest.approx(66734.5)           # InterestEarned
    assert v["operating_profit"] == pytest.approx(17333.16)  # the concept, not derived
    assert v["finance_costs"] == pytest.approx(37914.56)
    assert v["pat"] == pytest.approx(5196.22)
    assert v["gross_npa_pct"] == pytest.approx(4.77) and v["roa_pct"] == pytest.approx(0.49)


def test_xbrl_declared_context_fallback_when_no_onecontext():
    ctx = ('<xbrli:context id="Q"><xbrli:entity/><xbrli:period><xbrli:startDate>2019-10-01</xbrli:startDate>'
           '<xbrli:endDate>2019-12-31</xbrli:endDate></xbrli:period></xbrli:context>')
    body = ('<in-bse-fin:ProfitLossForPeriod contextRef="Q" unitRef="INR">95850000000.00</in-bse-fin:ProfitLossForPeriod>')
    d = res.parse_results_xbrl(_xbrl(body, ctx), date(2019, 12, 31))
    assert d["values"]["pat"] == pytest.approx(9585.0)


# --------------------------------------------------------------------------- #
# Row building + per-symbol processing
# --------------------------------------------------------------------------- #
def _filing(**kw):
    filings, _ = res.select_filings([api_row(**kw)], date(2010, 1, 1), date(2020, 12, 31))
    return filings[0]


def test_build_filing_rows_pit_and_audit_columns():
    filing = _filing()
    detail = res.parse_results_html(_html(RELIANCE_ROWS))
    qr, p2, dated = res.build_filing_rows(
        filing, detail, symbol="RELIANCE", isin=None, company_name=None, run_id="run-1",
        fetched_at=FETCHED, sectors=["Energy"])
    row = dict(zip(res.QR_COLUMNS, qr))
    assert row["published_at"] == "2014-01-17T14:29:02" and row["published_date"] == "2014-01-17"
    assert row["published_at"] != FETCHED and row["timestamp_origin"] == "source"
    assert row["quarter_end"] == "2013-12-31" and row["fy_label"] == "FY2014" and row["fiscal_quarter"] == "Q3"
    assert row["consolidated"] == "Standalone" and row["bank_flag"] == 0 and row["ind_as_flag"] == 0
    assert row["detail_format"] == "html" and row["seq_number"] == "113918"
    assert row["isin"] == "INE002A01018" and row["company_name"] == "Reliance Industries Limited"
    assert row["pat_cr"] == pytest.approx(5510.83) and row["run_id"] == "run-1"
    assert row["src_doc"].endswith("financial_res_RELIANCE_113918.html") and row["src_row"] == "113918"
    part2 = dict(zip(res.PART2_COLUMNS, p2))
    assert part2["public_pct"] == 54.69 and part2["published_at"] == row["published_at"]
    d = dict(zip(res.DATED_ITEMS_COLUMNS, dated))
    assert (d["source_name"], d["doc_kind"], d["timestamp_origin"]) == ("nse_results", "quarterly_result", "source")
    assert d["published_at"] == "2014-01-17T14:29:02" and d["run_id"] == "run-1"
    assert json.loads(d["sectors_json"]) == ["Energy"] and json.loads(d["isins_json"]) == ["INE002A01018"]


def test_build_filing_rows_without_detail_keeps_filing():
    qr, p2, dated = res.build_filing_rows(
        _filing(), None, symbol="RELIANCE", isin=None, company_name=None, run_id="r", fetched_at=FETCHED)
    row = dict(zip(res.QR_COLUMNS, qr))
    assert row["detail_format"] == "none" and row["pat_cr"] is None
    assert p2 is None and row["parse_note"] == "no detail fetched"


class FakeNse:
    """Stub for ``http_get``: list API per symbol, documents by URL; records every URL requested."""

    def __init__(self, listings, docs, fail=()):
        self.listings, self.docs, self.fail = listings, docs, set(fail)
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        if "corporates-financial-results" in url:
            sym = url.split("symbol=")[1].split("&")[0]
            if sym in self.fail:
                raise RuntimeError("boom")
            return self.listings[sym]
        if url in self.docs:
            return self.docs[url]
        err = res.FetchError("HTTP 404", 404)
        raise err


def _world():
    rel_url = "https://nsearchives.nseindia.in/archives/financial_results/financial_res_RELIANCE_113918.html"
    xml_url = "https://nsearchives.nseindia.in/corporate/xbrl/INDAS_1_2_3_WEB.xml"
    sbin_url = "https://nsearchives.nseindia.in/archives/financial_results/financial_res_SBIN_103288.html"
    listings = {
        "RELIANCE": [
            api_row(),                                                         # HTML
            api_row(to_date="31-Dec-2019", from_date="01-Oct-2019", seqNumber="205237",
                    broadCastDate="17-Jan-2020 07:37:38", indAs="Ind-AS New",
                    resultDetailedDataLink=None, xbrl=xml_url),               # XBRL only
            api_row(to_date="30-Jun-2012", from_date="01-Apr-2012", seqNumber="77",
                    resultDetailedDataLink="https://nsearchives.nseindia.in/archives/financial_results/gone.html"),
            api_row(to_date="31-Mar-2024", from_date="01-Jan-2024", seqNumber="88"),  # out of range
        ],
        "SBIN": [api_row(symbol="SBIN", isin="INE062A01020", bank="B", seqNumber="103288",
                         resultDetailedDataLink=sbin_url)],
    }
    docs = {rel_url: _html(RELIANCE_ROWS), xml_url: _xbrl(INDAS_BODY, SEGMENT_CONTEXT),
            sbin_url: _html(HDFCBANK_ROWS)}
    return listings, docs


def test_process_symbol_html_xbrl_fallback_and_counts():
    listings, docs = _world()
    fake = FakeNse(listings, docs)
    fetcher = res.Fetcher(http_get=fake, delay=0, sleeper=lambda s: None)
    out = res.process_symbol("RELIANCE", None, None, fetcher, start=date(2010, 1, 1), end=date(2020, 12, 31),
                             fetch_detail=True, run_id="r1")
    assert out.status == "ok" and len(out.qr) == 3 and len(out.dated) == 3
    by_seq = {dict(zip(res.QR_COLUMNS, r))["seq_number"]: dict(zip(res.QR_COLUMNS, r)) for r in out.qr}
    assert by_seq["113918"]["detail_format"] == "html"
    assert by_seq["205237"]["detail_format"] == "xbrl" and by_seq["205237"]["pat_cr"] == pytest.approx(9585.0)
    assert by_seq["205237"]["ind_as_flag"] == 1
    assert by_seq["77"]["detail_format"] == "none" and by_seq["77"]["pat_cr"] is None  # 404, no XBRL
    assert len(out.p2) == 1                                                            # HTML part II only
    status = dict(zip(res.STATUS_COLUMNS, out.status_row))
    assert (status["status"], status["n_filings"], status["n_in_range"]) == ("ok", 4, 3)
    assert (status["n_detail_ok"], status["n_detail_fail"]) == (2, 1)
    # the 404 document was requested exactly once (a missing document is final)
    assert sum(1 for u in fake.calls if u.endswith("gone.html")) == 1


def test_process_symbol_skip_detail_and_error_isolated():
    listings, docs = _world()
    fake = FakeNse(listings, docs, fail={"SBIN"})
    fetcher = res.Fetcher(http_get=fake, delay=0, retries=2, sleeper=lambda s: None)
    ok = res.process_symbol("RELIANCE", None, None, fetcher, start=date(2010, 1, 1), end=date(2020, 12, 31),
                            fetch_detail=False, run_id="r1")
    assert ok.status == "ok" and len(ok.qr) == 3
    assert not any("financial_res_" in u for u in fake.calls)
    assert all(dict(zip(res.QR_COLUMNS, r))["detail_format"] == "none" for r in ok.qr)
    bad = res.process_symbol("SBIN", None, None, fetcher, start=date(2010, 1, 1), end=date(2020, 12, 31),
                             fetch_detail=True, run_id="r1")
    assert bad.status == "error" and bad.qr == [] and "boom" in (bad.error or "")


# --------------------------------------------------------------------------- #
# Protocol-A store, resume/merge, CLI
# --------------------------------------------------------------------------- #
def _ro(path):
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)


def _table_cols(con, table):
    return [r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()]


def _make_master(path, rows):
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE master_companies (isin TEXT PRIMARY KEY, nse_symbol TEXT, bse_code TEXT, "
                "company_name TEXT, industry TEXT, sector TEXT, is_fno_eligible INT DEFAULT 0, "
                "is_nifty500 INT DEFAULT 0, is_active INT DEFAULT 1)")
    con.executemany("INSERT INTO master_companies (isin, nse_symbol, company_name, sector, is_fno_eligible, "
                    "is_nifty500, is_active) VALUES (?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


def test_load_universe_filters_readonly(tmp_path):
    master = tmp_path / "master.db"
    _make_master(master, [
        ("INE002A01018", "RELIANCE", "Reliance Industries Limited", "Energy", 1, 1, 1),
        ("INE062A01020", "SBIN", "State Bank of India", "Banks", 1, 1, 1),
        ("INE000X00001", "DEAD", "Dead Co", "X", 0, 0, 0),
        ("INE000X00002", "SMALL", "Small Co", "X", 0, 0, 1),
        ("INE000X00003", None, "No Symbol", "X", 0, 0, 1),
    ])
    before = master.read_bytes()
    assert [u[0] for u in res.load_universe(master, "active_nse")] == ["RELIANCE", "SBIN", "SMALL"]
    assert [u[0] for u in res.load_universe(master, "nifty500_fno")] == ["RELIANCE", "SBIN"]
    assert [u[0] for u in res.load_universe(master, "all")] == ["DEAD", "RELIANCE", "SBIN", "SMALL"]
    assert [u[0] for u in res.load_universe(master, "active_nse", limit=2)] == ["RELIANCE", "SBIN"]
    picked = res.load_universe(master, "active_nse", symbols=["sbin", "NOSUCH"])
    assert picked == [("SBIN", "INE062A01020", "State Bank of India"), ("NOSUCH", None, None)]
    assert master.read_bytes() == before                       # never written
    with pytest.raises(FileNotFoundError):
        res.load_universe(tmp_path / "absent.db", "active_nse")


def _run(out, fake, *extra):
    return res.main(
        ["--out", str(out), "--master-db", str(out.parent / "absent.db"), "--delay", "0", *extra],
        http_get=fake, sleeper=lambda s: None)


def test_store_build_schema_and_audit_columns(tmp_path):
    listings, docs = _world()
    out = tmp_path / "results.db"
    assert _run(out, FakeNse(listings, docs), "--symbols", "RELIANCE,SBIN") == 0
    assert out.exists() and not Path(str(out) + ".tmp").exists()
    con = _ro(out)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"quarterly_results", "results_part2_shp", "dated_items", "build_run", "w4_build_meta",
                "symbol_status"} <= tables
        for t in ("quarterly_results", "results_part2_shp", "dated_items", "symbol_status"):
            assert check_source_columns(_table_cols(con, t)) == [], t
        qr_cols = _table_cols(con, "quarterly_results")
        for c in ("symbol", "isin", "company_name", "period_from", "quarter_end", "fy_label", "consolidated",
                  "audited", "bank_flag", "ind_as_flag", "published_at", "published_date", "timestamp_origin",
                  "fetched_at", "seq_number", "detail_format", "detail_url", "xbrl_url", "revenue_cr",
                  "other_income_cr", "total_income_cr", "operating_profit_cr", "depreciation_cr", "ebitda_cr",
                  "finance_costs_cr", "pbt_cr", "tax_cr", "pat_cr", "paid_up_equity_cr", "face_value",
                  "eps_basic", "eps_diluted", "gross_npa_pct", "capital_adequacy_pct", "roa_pct",
                  "run_id", "src_doc", "src_row"):
            assert c in qr_cols, c
        p2_cols = _table_cols(con, "results_part2_shp")
        for c in ("symbol", "isin", "quarter_end", "consolidated", "published_at", "published_date",
                  "public_pct", "promoter_non_encumbered_pct", "promoter_pledged_pct_of_promoter",
                  "promoter_pledged_pct_of_total", "promoter_shares_pledged", "promoter_shares_non_encumbered",
                  "timestamp_origin", "fetched_at", "run_id", "src_doc", "src_row"):
            assert c in p2_cols, c
        assert con.execute("SELECT COUNT(*) FROM quarterly_results").fetchone()[0] == 4   # 3 RELIANCE + 1 SBIN
        assert con.execute("SELECT COUNT(*) FROM results_part2_shp").fetchone()[0] == 2   # RELIANCE html + SBIN html
        assert con.execute("SELECT COUNT(*) FROM dated_items").fetchone()[0] == 4
        assert con.execute("SELECT COUNT(*) FROM dated_items WHERE source_name='nse_results' "
                           "AND doc_kind='quarterly_result' AND timestamp_origin='source'").fetchone()[0] == 4
        # every row carries the one run, and that run is in build_run and finished
        run_ids = {r[0] for r in con.execute("SELECT run_id FROM quarterly_results UNION SELECT run_id FROM dated_items")}
        assert len(run_ids) == 1
        (rid,) = run_ids
        started, finished = con.execute("SELECT started_at, finished_at FROM build_run WHERE run_id=?", (rid,)).fetchone()
        assert started and finished
        # indexes exist (built after load) and queries use them
        idx = {r[1] for r in con.execute("PRAGMA index_list(quarterly_results)")}
        assert {"ux_qr_filing", "idx_qr_pubdate"} <= idx
        sbin = con.execute("SELECT bank_flag, revenue_cr, capital_adequacy_pct, consolidated FROM quarterly_results "
                           "WHERE symbol='SBIN'").fetchone()
        assert sbin == (1, pytest.approx(10590.68), 14.7, "Standalone")
        # no row's published_at is the fetch time
        assert con.execute("SELECT COUNT(*) FROM quarterly_results WHERE published_at = fetched_at").fetchone()[0] == 0
    finally:
        con.close()


def test_resume_skips_done_retries_errors_and_keeps_prior_runs(tmp_path):
    listings, docs = _world()
    out = tmp_path / "results.db"
    fake1 = FakeNse(listings, docs, fail={"SBIN"})
    assert _run(out, fake1, "--symbols", "RELIANCE,SBIN", "--retries", "1", "--checkpoint-every", "1") == 0
    con = _ro(out)
    try:
        st = dict(con.execute("SELECT symbol, status FROM symbol_status").fetchall())
        first_run = con.execute("SELECT run_id FROM build_run").fetchall()
        n_first = con.execute("SELECT COUNT(*) FROM quarterly_results").fetchone()[0]
    finally:
        con.close()
    assert st == {"RELIANCE": "ok", "SBIN": "error"} and len(first_run) == 1 and n_first == 3

    # a fresh run without --resume must not clobber the store
    assert _run(out, FakeNse(listings, docs), "--symbols", "RELIANCE,SBIN") == 2

    fake2 = FakeNse(listings, docs)
    assert _run(out, fake2, "--symbols", "RELIANCE,SBIN", "--resume") == 0
    requested_symbols = {u.split("symbol=")[1].split("&")[0] for u in fake2.calls if "symbol=" in u}
    assert requested_symbols == {"SBIN"}                        # RELIANCE was done, SBIN (error) retried
    con = _ro(out)
    try:
        st = dict(con.execute("SELECT symbol, status FROM symbol_status").fetchall())
        runs = con.execute("SELECT run_id, finished_at FROM build_run ORDER BY started_at, run_id").fetchall()
        n = con.execute("SELECT COUNT(*) FROM quarterly_results").fetchone()[0]
        per_run = dict(con.execute("SELECT run_id, COUNT(*) FROM quarterly_results GROUP BY run_id").fetchall())
        meta = con.execute("SELECT COUNT(*) FROM w4_build_meta").fetchone()[0]
        cols = _table_cols(con, "quarterly_results")
    finally:
        con.close()
    assert st == {"RELIANCE": "ok", "SBIN": "ok"} and n == 4
    assert len(runs) == 2 and all(r[1] for r in runs) and meta == 2   # prior run kept, both finished
    assert per_run[first_run[0][0]] == 3 and sum(per_run.values()) == 4  # old rows keep their original run_id
    assert check_source_columns(cols) == []
    assert not Path(str(out) + ".tmp").exists()


def test_resume_rewrites_via_tmp_and_replace(tmp_path, monkeypatch):
    """Protocol A: every checkpoint is a fresh .tmp renamed over the store, never an in-place update."""
    listings, docs = _world()
    out = tmp_path / "results.db"
    replaced = []
    real_replace = res.os.replace

    def spy(src, dst):
        assert str(src) == str(out) + ".tmp" and str(dst) == str(out)
        replaced.append(True)
        return real_replace(src, dst)

    monkeypatch.setattr(res.os, "replace", spy)
    assert _run(out, FakeNse(listings, docs), "--symbols", "RELIANCE,SBIN", "--checkpoint-every", "1") == 0
    assert len(replaced) == 2                                   # one partial checkpoint + the final write


def test_interrupted_crawl_leaves_unfinished_run_and_resumes(tmp_path):
    listings, docs = _world()
    out = tmp_path / "results.db"
    calls = {"n": 0}

    def interrupting(url):
        calls["n"] += 1
        if "symbol=SBIN" in url:
            raise KeyboardInterrupt
        return FakeNse(listings, docs)(url)

    with pytest.raises(KeyboardInterrupt):
        _run(out, interrupting, "--symbols", "RELIANCE,SBIN", "--checkpoint-every", "1")
    con = _ro(out)
    try:
        status = dict(con.execute("SELECT symbol, status FROM symbol_status").fetchall())
        finished = con.execute("SELECT finished_at FROM build_run").fetchall()
    finally:
        con.close()
    assert status == {"RELIANCE": "ok"} and finished == [(None,)]      # visible as unfinished
    assert _run(out, FakeNse(listings, docs), "--symbols", "RELIANCE,SBIN", "--resume") == 0
    con = _ro(out)
    try:
        assert con.execute("SELECT COUNT(*) FROM symbol_status WHERE status='ok'").fetchone()[0] == 2
        # the interrupted run stays visibly unfinished; only the resume run finished
        assert con.execute("SELECT COUNT(*) FROM build_run").fetchone()[0] == 2
        assert con.execute("SELECT COUNT(*) FROM build_run WHERE finished_at IS NOT NULL").fetchone()[0] == 1
    finally:
        con.close()


def test_skip_detail_cli(tmp_path):
    listings, docs = _world()
    out = tmp_path / "list_only.db"
    fake = FakeNse(listings, docs)
    assert _run(out, fake, "--symbols", "RELIANCE", "--skip-detail", "--workers", "2") == 0
    assert not any("financial_res_" in u or "xbrl" in u for u in fake.calls)
    con = _ro(out)
    try:
        assert con.execute("SELECT COUNT(*) FROM quarterly_results WHERE detail_format='none'").fetchone()[0] == 3
        assert con.execute("SELECT COUNT(*) FROM results_part2_shp").fetchone()[0] == 0
    finally:
        con.close()


def test_cli_help_and_bad_range(tmp_path, capsys):
    with pytest.raises(SystemExit) as excinfo:
        res.main(["--help"])
    assert excinfo.value.code == 0
    text = capsys.readouterr().out
    for flag in ("--start", "--end", "--out", "--universe", "--symbols", "--limit", "--delay", "--workers",
                 "--checkpoint-every", "--skip-detail", "--resume"):
        assert flag in text, flag
    assert res.main(["--start", "2021-01-01", "--end", "2020-01-01", "--out", str(tmp_path / "x.db")]) == 2
    proc = subprocess.run(
        [sys.executable, "-m", "reality_engine.ingestion.results_2010_fetcher", "--help"],
        capture_output=True, text=True, cwd=str(Path(__file__).resolve().parents[2]))
    assert proc.returncode == 0 and "--checkpoint-every" in proc.stdout


def test_ssd_write_lint_clean():
    target = Path(res.__file__)
    assert lint_source(target.read_text(encoding="utf-8"), "reality_engine/ingestion/results_2010_fetcher.py") == []
    proc = subprocess.run(
        [sys.executable, "-m", "reality_engine.scripts.ssd_write_lint", str(target)],
        capture_output=True, text=True, cwd=str(Path(__file__).resolve().parents[2]))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith("0 finding(s)"), proc.stdout
