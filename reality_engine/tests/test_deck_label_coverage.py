"""Label coverage rules from real trial slides (T-258 label pass)."""

import types

from reality_engine.scripts import deck_label_evidence as evidence
from reality_engine.scripts import deck_labels as L


def _page(lines, height=1080):
    blocks = [{"lines": [{"spans": [{"text": text, "size": size}], "bbox": (x, y, x + 600, y + size)}]}
              for size, y, x, text in lines]
    return types.SimpleNamespace(rect=types.SimpleNamespace(height=height, width=1920),
                                 get_text=lambda kind: {"blocks": blocks})


def test_twelve_months_ended_is_a_year_not_a_point_in_time():
    # Spencer's Retail, p8, Finance costs: printed "12 months ended 31-Mar-21"
    row = {"sha": "f5f336c9fc6fabbdd14ba48090ca33d937f0ccd92f70e94a7fcbb49c6ec7e23f", "page": 8,
           "metric": "Finance costs", "amount": "20", "period": "12 months ended 31-Mar-21", "basis": "Standalone",
           "entity": "Nature's Basket", "region": "Standalone (? Cr) table - 12 months ended 31-Mar-21 column",
           "heading": "EBITDA improvement 1.5X Gross Margin Improvement by 417bps", "filed": "2021-07-28"}
    period = L.label_row(row)["labels"]["period"]
    assert (period["type"], period["start"], period["end"], period["source"]) == (
        "year", "2020-04-01", "2021-03-31", "row")


def test_hyphen_quarter_and_half_follow_the_deck_fiscal_calendar():
    # Sobha, p26: "Profit & Loss Statement Q1 FY27", column Q1-27; p19: H1-25 column.
    q1 = L.parse_period("Q1-27", "fy")
    assert (q1["type"], q1["start"], q1["end"]) == ("quarter", "2026-04-01", "2026-06-30")
    h1 = L.parse_period("H1-25", "fy")
    assert (h1["type"], h1["start"], h1["end"]) == ("half", "2024-04-01", "2024-09-30")
    row = {"sha": "5d11c6428af8d16a3815f8edbfe7b827136689ce8db74151c7f87c2d49b7243d", "page": 26,
           "metric": "Profit After Tax", "amount": "508", "period": "Q1-27",
           "region": "Profit & Loss Statement Q1 FY27, ₹ Mn table", "heading": "Profit & Loss Statement  Q1 FY27",
           "filed": "2026-07-20"}
    period = L.label_row(row, year_kind="fy")["labels"]["period"]
    assert (period["type"], period["start"], period["end"]) == ("quarter", "2026-04-01", "2026-06-30")
    assert L.parse_period("Q1-27")["type"] is None  # no deck calendar yet: stays unresolved


def test_two_digit_fiscal_year_span_in_row_or_column():
    # BASF India p12 "5 year Performance", Revenue chart columns 17-18..21-22; VIP p4 timeline 09-10.
    for text, start, end in (("17-18", "2017-04-01", "2018-03-31"), ("09-10", "2009-04-01", "2010-03-31")):
        row = {"metric": "Revenue", "amount": "5,583", "period": text, "region": "Revenue chart (top left)",
               "heading": "5 year Performance", "filed": "2022-05-01"}
        period = L.label_row(row)["labels"]["period"]
        assert (period["type"], period["start"], period["end"]) == ("year", start, end)


def test_cash_flow_year_stays_a_year_while_balance_sheet_cash_is_a_point():
    # Responsive Industries p14 Free Cash Flow chart under "Strong Balance Sheet"; Styrenix p31 CF chart.
    for metric, period, region, heading in (
        ("Free Cash Flow", "FY21", "Middle panel – Free Cash Flow (Rs. Cr) line chart", "Strong Balance Sheet"),
        ("Net CF from operating activities", "FY18",
         "Right chart panel - Net CF from operating activities (INR mn)",
         "Sales and Profit Resilient Cash Flow and strong Balance Sheet"),
    ):
        row = {"metric": metric, "amount": "-270", "period": period, "region": region,
               "heading": heading, "filed": "2025-11-01"}
        got = L.label_row(row)["labels"]["period"]
        assert (got["type"], got["end"]) == ("year", {"FY21": "2021-03-31", "FY18": "2018-03-31"}[period])
    point = L.label_row({"metric": "Cash and cash equivalents", "amount": "42", "period": "FY24",
                         "region": "Balance Sheet", "heading": "Consolidated Balance Sheet",
                         "filed": "2025-11-01"})["labels"]["period"]
    assert (point["type"], point["end"]) == ("point", "2024-03-31")
    row = {"metric": "Net cash from operating activities", "amount": "10", "period": "H1 FY24",
           "period_type": "half", "period_start": "2023-04-01", "period_end": "2023-09-30", "period_rule": "row_period",
           "region": "Cash Flow Statement", "check_result": "passed", "filed": "2024-11-01", "not_a_fact": ""}
    evidence.reconcile([row], [(10, 10, 70, 24, "H1 FY24", 0, 0, 0), (10, 40, 30, 55, "10", 0, 1, 0),
                               *[(0, 0, 0, 0, w, 0, 2, 0) for w in "Balance Sheet and Cash Flow Statement".split()]],
                       "2024-11-01")
    assert row["period_type"] == "half"


def test_fiscal_year_bare_year_chart_uses_fy_calendar_only_for_account_series():
    # KIMS p13 Total Revenue chart bare years 2005..2025; an ESG score arrow chart is calendar years.
    row = {"sha": "33f8c0375aa94e6d4c6c166ba3eb8d3be3075c7ab619baef0678322bb2775b23", "page": 13,
           "metric": "Total Revenue", "amount": "263", "period": "2005", "region": "Total Revenue chart",
           "heading": "Consistent Performer over 2 decades", "filed": "2025-08-06"}
    got = L.label_row(row, year_kind="fy")["labels"]["period"]
    assert (got["type"], got["start"], got["end"]) == ("year", "2004-04-01", "2005-03-31")
    other = L.label_row({"metric": "Participation & Score", "amount": "100", "period": "2025",
                         "region": "Arrow chart", "heading": "ESG"}, year_kind="fy")["labels"]["period"]
    assert (other["type"], other["end"]) == ("year_label", "2025-12-31")
    assert L.parse_period("2030")["type"] == "year_label"


def test_scope_from_title_when_the_printed_part_is_named_in_a_part_title():
    # Elecon p10 "Consolidated Segment-wise Performance – Gears", Gears revenue chart; NAVA p13 MEL Zambia.
    row = {"entity": "Gears", "metric": "Revenue", "amount": "337", "region": "Revenue (Rs Crs.) chart",
           "company": "Elecon Engineering Company Limited", "symbol": "ELECON"}
    got = L.scope_of(row, "Consolidated Segment-wise Performance – Gears", {})
    assert (got["value"], got["name"], got["source"]) == ("segment", "Gears", "slide heading")
    mel = {"entity": "MEL Zambia", "metric": "Average PLF", "amount": "86.0%",
           "region": "First Key Operating Metrics table – MEL Zambia", "company": "NAVA LIMITED", "symbol": "NAVA"}
    assert L.scope_of(mel, "Business segment update – MEL Zambia", {})["value"] == "segment"
    not_named = {"entity": "Research team", "metric": "Headcount", "amount": "12", "region": "Panel",
                 "company": "IIFL Securities Limited", "symbol": "IIFLSEC"}
    assert L.scope_of(not_named, "Institutional Equities Segment Overview (2/2)", {})["value"] is None
    market = {"entity": "Gears", "metric": "Market size", "amount": "737", "region": "Chart",
              "company": "Elecon Engineering Company Limited", "symbol": "ELECON"}
    assert L.scope_of(market, "Segment wise market size", {})["value"] is None


def test_award_date_with_year_and_month_day_is_a_point():
    # Kalamandir p24 Awards caption "2025 (Sep 4th) - Prasad Chalavadi - South Powerlist 100".
    got = L.parse_period("2025 (Sep 4th)")
    assert (got["type"], got["end"]) == ("point", "2025-09-04")


def test_chart_slices_and_page_furniture_do_not_make_a_company_a_segment():
    # KIMS logo + "Focus diagram - segment label" rows and real PBT/Operational Beds pages.
    c = {"company": "Krishna Institute of Medical Sciences Limited", "symbol": "KIMS"}
    rows = [{**c, "page": 4, "region": "Header", "metric": "Logo", "entity": "KIMS Hospitals"},
            {**c, "page": 4, "region": "Focus diagram – segment label", "metric": "PATIENTS",
             "entity": "KIMS Hospitals"},
            {**c, "page": 17, "region": "Financial Highlights table", "metric": "PBT*",
             "entity": "KIMS Hospitals"},
            {**c, "page": 20, "region": "Table Particulars", "metric": "Operational Beds",
             "entity": "KIMS Hospitals"},
            {**c, "page": 22, "region": "Financial Highlights table", "metric": "Revenue",
             "entity": "KIMS Hospitals"}]
    assert L.learn_parts(rows)["kims hospitals"] == "company"
    assert L._kind("By Powertrain chart – FY23 bar, top segment") is None
    assert L._kind("Focus diagram – segment label") is None
    assert L._kind("Segment Performance Highlights") == "segment"


def test_slide_heading_keeps_ellipsis_titles_and_rejects_sentences():
    # KIMS "Many Firsts..." p12 geometry: title 55pt at y=91, body bullets 26pt.
    lines = [(55, 91, 499, "Many Firsts..."), (26, 250, 136, "• First in Asia in to do Trans catheter"),
             (26, 250, 681, "• India's first COVID Double Lung"), (26, 280, 136, "• Largest Joint replacement program"),
             (26, 310, 136, "• Largest ECMO program"), (26, 340, 136, "• First in India to do TOF repair"),
             (26, 370, 136, "• First hospital in Hyderabad to use ECMO")]
    assert L.slide_heading(_page(lines)) == "Many Firsts..."
    sentence = [(55, 91, 499, "The first hospital in Andhra Pradesh and Telangana.")] + lines[1:]
    assert L.slide_heading(_page(sentence)) == ""
