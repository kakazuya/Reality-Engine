"""Wrong-label fixes from the round-3 check (T-258): periods, parts and guards."""

import pytest

from reality_engine.scripts import deck_label_evidence as evidence
from reality_engine.scripts import deck_labels as L


@pytest.mark.parametrize("text,start,end", [
    ("1Q FY27", "2026-04-01", "2026-06-30"),
    ("1QFY26", "2025-04-01", "2025-06-30"),
    ("Q1 FY27", "2026-04-01", "2026-06-30"),
    ("2QFY25", "2024-07-01", "2024-09-30"),
    ("Q1'26", "2025-04-01", "2025-06-30"),
])
def test_leading_digit_and_apostrophe_quarters(text, start, end):
    got = L.parse_period(text)
    assert (got["type"], got["start"], got["end"]) == ("quarter", start, end)


@pytest.mark.parametrize("text", ["YTD FY26", "YTD FY25"])
def test_year_to_date_is_never_a_full_year(text):
    got = L.parse_period(text)
    assert got["type"] is None and got["reason"]


def test_nine_month_and_half_are_part_years():
    assert L.parse_period("9M FY25")["type"] == "nine_months"
    assert L.parse_period("H1 FY26")["type"] == "half"


@pytest.mark.parametrize("text", ["=>FY29", "FY27 & beyond", "FY27 & Beyond", "by FY30", "post FY27"])
def test_open_or_target_period_is_never_a_full_year(text):
    got = L.parse_period(text)
    assert got["type"] is None and got["reason"]


def test_achieved_row_cannot_end_after_filing_but_targets_and_announcements_can():
    row = {"metric": "Revenue", "amount": "100", "period": "FY27", "filed": "2026-05-01"}
    got = L.label_row(row)["labels"]["period"]
    assert got["type"] is None and got["end"] is None and "after" in got["reason"]
    target = L.label_row({**row, "metric": "Revenue target"})["labels"]["period"]
    assert (target["type"], target["end"]) == ("year", "2027-03-31")
    announced = L.label_row({"metric": "Revenue", "amount": "100", "period": "Q1 FY27",
                             "qualifiers": "commercial production announced", "filed": "2026-05-01"})["labels"]["period"]
    assert (announced["type"], announced["end"]) == ("quarter", "2026-06-30")
    # A stock at a date is a snapshot even under a quarter label.
    snapshot = L.label_row({"metric": "Plant capacity", "amount": "100", "period": "Q1 FY27",
                            "filed": "2026-08-01"})["labels"]["period"]
    assert (snapshot["type"], snapshot["end"]) == ("point", "2026-06-30")


def test_part_mark_in_governing_title_or_column_is_never_a_full_year():
    title = L.label_row({"metric": "Revenue", "amount": "100", "period": "FY26",
                         "heading": "Q1 FY26 Results", "filed": "2026-08-01"})["labels"]["period"]
    assert title["type"] != "year"
    column = L.label_row({"metric": "Revenue", "amount": "100", "period": "FY26",
                          "series": "Q2 FY26", "filed": "2026-08-01"})["labels"]["period"]
    assert column["type"] != "year"


def test_net_debt_end_rows_stay_point_and_beginning_rows_stay_unsettled():
    def period(metric, p):
        row = {"metric": metric, "amount": "100", "period": p, "region": "Cash Flow Statement",
               "heading": "Consolidated Cash Flow Statement", "filed": "2025-11-01"}
        return L.label_row(row)["labels"]["period"]

    end = period("(Net debt end)/ Net Cash", "FY25")
    assert (end["type"], end["end"]) == ("point", "2025-03-31")
    half = period("(Net debt end)/ Net Cash", "H1 FY26")
    assert (half["type"], half["end"]) == ("point", "2025-09-30")
    beginning = period("(Net debt)/ Net cash beginning", "FY25")
    assert beginning["type"] is None and beginning["reason"]

    r = {"metric": "(Net debt end)/ Net Cash", "amount": "100", "period": "H1FY26",
         "period_type": "half", "period_start": "2025-04-01", "period_end": "2025-09-30",
         "region": "Cash Flow Statement table", "check_result": "passed", "filed": "2025-11-01",
         "not_a_fact": "", "scope_value": None, "basis_value": None}
    evidence.reconcile([r], [(0, 0, 0, 0, "Balance Sheet and Cash Flow Statement")], "2025-11-01")
    assert (r["period_type"], r["period_end"]) == (None, "2025-09-30")  # in a cash flow only closing cash is a point


def test_two_digit_span_only_for_account_metrics_or_fy_deck_series():
    row = {"metric": "Share of respondents", "amount": "20", "period": "10-11",
           "region": "Age group chart", "heading": "Demographic profile", "filed": "2024-05-01"}
    got = L.label_row(row)["labels"]["period"]
    assert got["type"] is None and got["reason"]
    account = L.label_row({"metric": "Revenue", "amount": "100", "period": "17-18",
                           "filed": "2020-05-01"})["labels"]["period"]
    assert (account["type"], account["end"]) == ("year", "2018-03-31")
    column = L.period_of({"metric": "Share of respondents", "series": "10-11", "region": "Age group chart"},
                         "Demographic profile", year_kind="fy")
    assert (column["type"], column["end"]) == ("year", "2011-03-31")


def test_bare_year_is_not_fy_for_aspiration_or_a_calendar_subsidiary():
    aspiration = L.label_row({"metric": "Revenue", "amount": "500", "period": "2030",
                              "region": "Revenue aspiration", "heading": "Strategic Aspirations",
                              "filed": "2024-05-01"}, year_kind="fy")["labels"]["period"]
    assert (aspiration["type"], aspiration["end"]) == ("year_label", "2030-12-31")
    subsidiary = L.label_row({"metric": "Revenue", "amount": "500", "period": "2024",
                              "region": "January-December subsidiary", "heading": "Subsidiary Performance",
                              "filed": "2025-05-01"}, year_kind="fy")["labels"]["period"]
    assert (subsidiary["type"], subsidiary["end"]) == ("year_label", "2024-12-31")


def test_issuer_short_name_is_the_whole_company_not_a_segment():
    company, symbol = "TD Power Systems Limited", "TDPOWERSYS"
    assert L._is_company("tdps", company, symbol)
    rows = [{"page": i, "region": "Segment revenue table", "series": "tdps", "entity": "tdps",
             "metric": "Revenue", "company": company, "symbol": symbol} for i in (1, 2)]
    parts = L.learn_parts(rows)
    assert parts.get("tdps") != "segment"
    got = L.scope_of({"entity": "tdps", "metric": "Revenue", "region": "Segment revenue table",
                      "company": company, "symbol": symbol}, "Segment Performance", parts)
    assert got["value"] == "company"


def test_chart_series_without_a_part_heading_is_no_part():
    row = {"series": "Domestic", "metric": "Revenue", "amount": "100",
           "region": "Operational Revenue mix chart", "heading": "Revenue performance",
           "company": "Acme Limited", "symbol": "ACME"}
    got = L.scope_of(row, "Revenue performance", {"domestic": "geography"})
    assert got["value"] is None and got["reason"]
    ok = L.scope_of({"series": "SME loans", "metric": "AUM", "region": "AUM by Product Category stacked bar chart",
                     "company": "Acme Limited"}, "Portfolio", {"sme loans": "product"})
    assert ok["value"] == "product"


def test_shareholder_name_is_no_part_with_reason():
    row = {"entity": "CVC Capital", "metric": "Shares held", "region": "Shareholding pattern",
           "company": "Acme Limited", "symbol": "ACME"}
    got = L.scope_of(row, "Shareholding Pattern", {"cvc capital": "segment"})
    assert got["value"] is None and "shareholder" in got["reason"].lower()
    rows = [{"page": 1, "region": "Shareholding pattern segment", "entity": "CVC Capital",
             "metric": "Shares held", "company": "Acme Limited", "symbol": "ACME"}]
    assert L.learn_parts(rows).get("cvc capital") != "segment"


def test_truncated_kpi_is_no_part_with_reason():
    assert not L._usable("KPI", set())
    got = L.scope_of({"entity": "KPI", "metric": "Revenue", "region": "KPI tiles",
                      "heading": "Key performance indicators", "company": "Acme Limited"},
                     "Key performance indicators", {"kpi": "segment"})
    assert got["value"] is None and got["reason"]
    rows = [{"page": 1, "region": "Segment performance", "entity": "KPI", "metric": "Revenue",
             "company": "Acme Limited", "symbol": "ACME"}]
    assert L.learn_parts(rows).get("kpi") != "segment"


def test_metric_named_segment_is_that_segment_not_company():
    row = {"metric": "Segment revenue: Zinc", "amount": "100", "region": "Financial Highlights table",
           "company": "Hindustan Zinc Limited", "symbol": "HINDZINC"}
    got = L.scope_of(row, "Financial Highlights", {})
    assert (got["value"], got["name"]) == ("segment", "Zinc")


def test_issuer_brand_vertical_is_not_a_channel():
    row = {"entity": "House of Nykaa - Beauty", "metric": "Revenue", "amount": "100",
           "region": "Channel mix", "heading": "House of Nykaa - Beauty",
           "company": "FSN E-Commerce Ventures Limited", "symbol": "NYKAA"}
    got = L.scope_of(row, "House of Nykaa - Beauty", {"house of nykaa beauty": "channel"})
    assert got["value"] != "channel"
    assert got["value"] in (None, "unknown", "segment", "company")


def test_non_business_quantities_get_no_part_and_no_whole_company():
    c = {"company": "Acme Limited", "symbol": "ACME", "region": "Header"}
    for metric, amount in (("Page heading", "Sustainable towards Environment"), ("Digital signature date", "2026.02.12"),
                           ("PIN code", "411019"), ("Thermax Limited identification number", "27AAACT3910D1ZS"),
                           ("Logo tagline", "75 years of gearing the future"), ("Presentation event", "Investor Presentation"),
                           ("Sr", "4"), ("Vehicle diagram callout number", "10"),
                           ("ESG Risk Rating band - Severe", "40+")):
        got = L.scope_of({**c, "metric": metric, "amount": amount}, "", {})
        assert got["value"] is None and got["reason"] == "not a business quantity", metric


def test_company_name_alone_needs_a_business_measure():
    c = {"company": "Acme Limited", "symbol": "ACME", "region": "Table", "entity": "Acme Limited"}
    assert L.scope_of({**c, "metric": "Profit Before Tax", "amount": "885"}, "", {})["value"] == "company"
    assert L.scope_of({**c, "metric": "Headline", "amount": "powered by 27,500 employees"}, "", {})["value"] is None


def test_metric_text_and_trade_name_parts():
    # Trial-only words (real estate, bullion, pumped storage, unit) are gone from the part vocabulary: no part.
    for metric in ("Real Estate Cash Inflow", "Cost of the pumped-storage project", "Bullion sales excluded",
                   "Unit economics per store"):
        got = L.scope_of({"metric": metric, "amount": "100", "company": "Acme Limited"}, "", {})
        assert got["value"] is None, metric
    kims = {"company": "Krishna Institute of Medical Sciences Limited", "symbol": "KIMS"}
    krow = {"company": kims["company"], "symbol": "KIMS", "entity": "KIMS Hospitals", "metric": "PBT", "amount": "100"}
    krows = [{"page": i, "region": "Financial Highlights", "entity": "KIMS Hospitals", "metric": "PBT", "company": kims["company"], "symbol": "KIMS"} for i in (1, 2, 3)]
    assert L.scope_of(krow, "Financial Highlights", L.learn_parts(krows))["value"] == "company"
    assert L.scope_of({**kims, "entity": "KIMS Hospitals", "metric": "Company Logo", "amount": "KIMS Hospitals"}, "Header", {})["value"] is None


def test_filed_non_march_year_wins_and_spans_follow_it():
    rows = [{"period": "FY25"}, {"period": "CY25"}]
    assert L.learn_calendar(rows, {"fy_start": "2024-01-01", "fy_end": "2024-12-31"}) == "fy-12"
    assert L.learn_calendar(rows, ("2024-10-01", "2025-09-30")) == "fy-09"
    assert L.learn_calendar(rows, {"fy_start": "2024-07-01", "fy_end": "2025-06-30"}) == "fy-06"
    # a six-month stub is ignored
    assert L.learn_calendar([{"period": "FY25"}], {"fy_start": "2024-04-01", "fy_end": "2024-09-30"}) == "fy"
    assert L.parse_period("FY25", "fy-12")["end"] == "2025-12-31"
    assert L.parse_period("FY25", "fy-12")["start"] == "2025-01-01"
    q1 = L.parse_period("Q1 FY26", "fy-12")
    assert (q1["type"], q1["start"], q1["end"]) == ("quarter", "2026-01-01", "2026-03-31")
    assert L.parse_period("Q1 FY26", "fy-09")["start"] == "2025-10-01"
    assert L.parse_period("Q1 FY26", "fy-09")["end"] == "2025-12-31"
    assert L.parse_period("H1 FY26", "fy-12")["end"] == "2026-06-30"
    bare = L.label_row({"metric": "Revenue", "amount": "100", "period": "2024", "region": "Revenue chart",
                        "heading": "Financial performance", "filed": "2025-05-01"}, year_kind="fy-12")["labels"]["period"]
    assert (bare["type"], bare["start"], bare["end"]) == ("year", "2024-01-01", "2024-12-31")
    ctx = L.deck_context(["Investor Presentation FY25", "Consolidated results"], "", "2026-02-15", "fy-12")
    assert ctx["reporting_period"]["end"] == "2025-12-31"


def test_whole_company_result_rows_filled_only_on_company_results_slides():
    row = {"metric": "Revenue", "amount": "100", "region": "Right side summary table",
           "company": "Acme Limited", "symbol": "ACME"}
    got = L.scope_of(row, "Q4FY24 HIGHLIGHTS", {})
    assert (got["value"], got["source"]) == ("company", "slide heading")
    assert L.scope_of({"metric": "EBIT", "region": "KPI tiles"}, "Business Highlights", {})["value"] is None
    assert L.scope_of({"metric": "Revenue", "region": "Segment performance table"}, "Q4FY24 HIGHLIGHTS", {})["value"] is None
    assert L.scope_of({"metric": "Revenue", "region": "Table"}, "Q1 FY26 Results - Retail", {"retail": "segment"})["value"] is None



def test_month_ranges_parentheses_and_p_and_l_month_columns():
    q = L.parse_period("Jan to Mar 2020-21")
    assert (q["type"], q["start"], q["end"]) == ("quarter", "2021-01-01", "2021-03-31")
    y = L.parse_period("Apr to Mar 2019-20")
    assert (y["type"], y["start"], y["end"]) == ("year", "2019-04-01", "2020-03-31")
    pq = L.parse_period("2019-20 (Jan - Mar)")
    assert (pq["type"], pq["start"], pq["end"]) == ("quarter", "2020-01-01", "2020-03-31")
    pl = L.label_row({"metric": "Other Income", "amount": "0.42", "period": "Mar-18",
                      "region": "Profit & Loss Statement table", "heading": "Profit & Loss Statement",
                      "filed": "2023-05-01"})["labels"]["period"]
    assert (pl["type"], pl["start"], pl["end"]) == (None, None, "2018-03-31")  # a bare month is never a length
    mon = L.label_row({"metric": "Pricol sales", "amount": "7974", "period": "Mar", "series": "2019-20",
                       "filed": "2020-05-01"})["labels"]["period"]
    assert (mon["type"], mon["start"], mon["end"]) == ("month", "2020-03-01", "2020-03-31")


def test_long_text_notes_and_market_series_are_not_company_parts():
    note = {"metric": "Operating context bullet 1", "amount": "Stores continued to operate under restrictions 96% stores operational",
            "entity": "Reliance Retail", "region": "Body, first bullet"}
    got = L.scope_of(note, "Challenging Operating Context", {})
    assert got["value"] is None and got["reason"] == "not a business quantity"
    market = {"metric": "Analytics services addressed market", "amount": "9.7", "series": "Pure play analytics providers",
              "entity": "Pure play analytics providers", "region": "Chart: Analytics Services addressed Market - 2024 bar"}
    assert L.scope_of(market, "India Emerging as a Key Analytics Services Provider", {"pure play analytics providers": "unknown"})["value"] is None
    o2c = {"metric": "Revenue", "amount": "38.9", "entity": "RIL consolidated", "series": "Consolidated O2C",
           "region": "Revenue Profile chart - FY17 bar", "company": "Reliance Industries Limited", "symbol": "RELIANCE"}
    assert L.scope_of(o2c, "RIL's Consolidated Financial Performance", {"reliance o2c": "unknown"})["value"] in ("unknown", "segment")

def test_guards_are_load_bearing():
    # Deleting the logo/masthead exclusion would learn the issuer brand as a segment.
    c = {"company": "Krishna Institute of Medical Sciences Limited", "symbol": "KIMS"}
    rows = [{**c, "page": 1, "region": "Header", "metric": "Company Logo", "entity": "KIMS Hospitals"},
            {**c, "page": 2, "region": "Segment revenue table", "metric": "Revenue", "entity": "KIMS Hospitals"},
            {**c, "page": 3, "region": "Financial Highlights table", "metric": "PBT", "entity": "KIMS Hospitals"}]
    assert L.learn_parts(rows).get("kims hospitals") == "company"
    # Deleting the event guard would turn a timeline year into a fiscal year.
    event = L.label_row({"metric": "Revenue", "amount": "10", "period": "2015",
                         "region": "Milestones timeline", "heading": "Our Journey", "filed": "2020-05-01"},
                        year_kind="fy")["labels"]["period"]
    assert (event["type"], event["end"]) == ("year_label", "2015-12-31")
    # Deleting the market/outlook guard would take a part kind from a market title.
    market = {"entity": "Gears", "metric": "Volume", "amount": "10", "region": "Chart",
              "company": "Elecon Engineering Company Limited", "symbol": "ELECON"}
    assert L.scope_of(market, "Segment-wise market outlook - Gears", {})["value"] is None
