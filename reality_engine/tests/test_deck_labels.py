"""Deck row labels: fiscal periods, basis and scope (T-258)."""

import pytest

import reality_engine.scripts.deck_labels as L

from reality_engine.scripts.deck_labels import label_row, learn_parts, parse_period


@pytest.mark.parametrize("text,kind,start,end", [
    ("FY22", "year", "2021-04-01", "2022-03-31"),
    ("FY 2021-22", "year", "2021-04-01", "2022-03-31"),
    ("2021-22", "year", "2021-04-01", "2022-03-31"),
    ("Q1FY22", "quarter", "2021-04-01", "2021-06-30"),
    ("Q4 FY23", "quarter", "2023-01-01", "2023-03-31"),
    ("FY23 Q2", "quarter", "2022-07-01", "2022-09-30"),
    ("H2FY24", "half", "2023-10-01", "2024-03-31"),
    ("9M FY22", "nine_months", "2021-04-01", "2021-12-31"),
    ("CY2021", "year", "2021-01-01", "2021-12-31"),
    ("Quarter ended June 30, 2022", "quarter", "2022-04-01", "2022-06-30"),
    ("Year ended 31.03.2022", "year", "2021-04-01", "2022-03-31"),
    ("Nine months ended Dec'21", "nine_months", "2021-04-01", "2021-12-31"),
    ("YTD Sep'22", "half", "2022-04-01", "2022-09-30"),
    ("as on June 30, 2022", "point", None, "2022-06-30"),
    ("31st March 2022", "point", None, "2022-03-31"),
    ("Till Q2 FY22", "half", "2021-04-01", "2021-09-30"),
    ("Nine month ended FY 25", "nine_months", "2024-04-01", "2024-12-31"),
])
def test_period_forms(text, kind, start, end):
    got = parse_period(text)
    assert (got["type"], got["start"], got["end"]) == (kind, start, end)


@pytest.mark.parametrize("text", ["Quarter ended", "Mar-22", "Q1", "FY18-FY22", "FY18-22",
                                  "Q4 & FY25", "Q1FY22 vs FY21", "Q1FY22 and Q1FY21"])
def test_period_stays_unresolved_with_reason(text):
    got = parse_period(text)
    assert got["type"] is None and got["reason"]


def test_no_period_named():
    assert parse_period("Revenue mix") is None


def test_row_period_is_not_overridden_by_heading_and_row_is_kept():
    row = {"period": "Quarter ended", "heading": "Q1 FY23 results", "filed": "2022-08-01T10:00:00"}
    out = label_row(row)
    assert out["period"] == "Quarter ended"
    assert out["labels"]["period"] == {"type": None, "start": None, "end": None,
                                       "reason": "'quarter ended' without a date", "source": "row", "rule": None}


def test_heading_supplies_missing_labels_with_source():
    out = label_row({"region": "Consolidated P&L table", "heading": "Q1 FY23 performance",
                     "entity": "Acme Industries", "company": "Acme Industries Ltd", "filed": "2022-08-01"})
    labels = out["labels"]
    assert (labels["period"]["type"], labels["period"]["source"]) == ("quarter", "slide heading")
    assert labels["period"]["ends_after_filing"] is False
    assert (labels["basis"]["value"], labels["basis"]["source"]) == ("consolidated", "table heading")
    assert labels["scope"]["value"] == "company"


def test_comparison_keeps_current_and_base():
    got = parse_period("9MFY25 vs 9MFY24")
    assert (got["type"], got["end"], got["base"]["end"]) == ("nine_months", "2024-12-31", "2023-12-31")


def test_balance_sheet_columns_are_points_and_sentences_need_one_period():
    def period(**row):
        got = label_row(row)["labels"]["period"]
        return got["type"], got["end"], got["source"]

    assert period(period="Mar-25", region="Balance Sheet table") == ("point", "2025-03-31", "row")
    assert period(period="FY22", heading="Consolidated Balance Sheet") == ("point", "2022-03-31", "row")
    assert period(amount="capacity will reach 112,000 tonnes in FY25") == ("year", "2025-03-31", "sentence")
    assert period(amount="up from FY21 to FY25 in all plants")[2] is None


def test_parts_are_learnt_from_the_deck():
    company = {"company": "Acme Industries Ltd", "symbol": "ACME"}
    deck = [{**company, "page": 1, "region": "Segment revenue table", "series": "Retail"},
            {**company, "page": 2, "region": "Geography split", "entity": "Europe"},
            {**company, "page": 3, "entity": "Kitchen Storage"}, {**company, "page": 4, "entity": "Kitchen Storage"},
            {**company, "page": 5, "entity": "Gross Profit"}, {**company, "page": 6, "entity": "Gross Profit"}]
    parts = learn_parts(deck)
    assert parts == {"retail": "segment", "europe": "geography", "kitchen storage": "unknown"}

    def scope(**row):
        return label_row({**company, **row}, parts)["labels"]["scope"]["value"]

    assert scope(entity="Europe") == "geography"
    assert scope(entity="Kitchen Storage") == "unknown"
    assert scope(region="Profit and Loss - Retail") == "segment"
    assert scope(region="Consolidated Income Statement table") == "company"
    assert scope(region="Segment results: financial highlights") != "company"
    assert scope(entity="Acme") == "company"
    assert scope(entity="Dahej plant") == "plant"
    assert scope(entity="Zeta Foods Private Limited") is None


def test_both_bases_stay_unresolved():
    basis = label_row({"basis": "Standalone and Consolidated"})["labels"]["basis"]
    assert basis["value"] is None and basis["reason"] == "both bases named"


def test_rows_that_are_no_fact_are_marked():
    assert label_row({"metric": "Revenue", "amount": "120"})["not_a_fact"] == ""
    assert label_row({"metric": "Slide title", "amount": "Overview"})["not_a_fact"] == "no figure"


def test_slash_month_is_a_date_without_a_length():
    got = parse_period("March/17")
    assert got["type"] is None and got["end"] == "2017-03-31"


@pytest.mark.parametrize("text,kind,end", [
    ("JQ'21", "quarter", "2021-06-30"),
    ("Dec22", None, "2022-12-31"),
    ("Q2 & Q3 FY24", "span", "2023-12-31"),
    ("Q1 to Q3 FY24", "nine_months", "2023-12-31"),
    ("2030", "year_label", "2030-12-31"),
])
def test_round_three_period_forms(text, kind, end):
    got = L.parse_period(text)
    assert (got["type"], got["end"]) == (kind, end)


def test_part_with_a_bare_year_follows_the_deck():
    assert L.parse_period("Q2 '25", "fy")["end"] == "2024-09-30"
    assert L.parse_period("Q1 2024", "cy")["end"] == "2024-03-31"
    assert L.parse_period("Q1 2024")["type"] is None
    assert L.learn_calendar([{"series": "12M 2023"}]) == "cy"


def test_month_column_takes_its_length_from_the_slide():
    row = {"period": "Dec 24", "region": "Expense Breakup (Q3FY25 vs Q2FY25) table"}
    assert L.period_of(row, "")["type"] == "quarter"
    steps = [{"page": 1, "period": p} for p in ("Jun-22", "Mar-22", "Jun-21")]
    assert L.quarterly_pages(steps) == {1}
    assert L.period_of({"period": "Jun-21"}, "")["type"] is None


def test_bare_number_in_a_heading_is_no_year():
    assert L.period_of({"region": "Capacity of 2000 TPD"}, "")["type"] is None


def test_own_name_and_peer_are_not_parts():
    own = {"entity": "Varvee Global Limited", "symbol": "VGL", "metric": "PAT"}
    assert L.scope_of(own, "", {"varvee global limited": "product"})["value"] == "company"
    peer = {"entity": "User6 Global", "region": "The Peer Comparison Matrix", "company": "Uday Jewellery"}
    assert L.scope_of(peer, "", {"user6 global": "unknown"})["value"] is None


def test_deck_context_gives_no_default_when_slides_disagree():
    pages = ["Investor Presentation Q3 & 9M FY23", "Consolidated results (Rs in Crores)", "Revenue (Rs Cr)"]
    got = L.deck_context(pages, "", "2023-02-01")
    assert got["reporting_period"]["type"] == "quarter" and got["reporting_period"]["end"] == "2022-12-31"
    assert got["default_basis"] == {"value": "consolidated", "slide": 2}
    assert got["default_scale"] == {"value": "crore", "slide": 2}
    mixed = L.deck_context(pages + ["Standalone balance sheet (INR Mn)"], "", "2023-02-01")
    assert mixed["default_basis"] is None and mixed["default_scale"] is None


def test_default_marks_its_source_and_never_overwrites():
    context = {"default_basis": {"value": "consolidated", "slide": 1}, "reporting_period": None, "default_scale": None}
    row = {"metric": "Revenue", "amount": "10", "context": context}
    assert label_row(row)["labels"]["basis"]["source"] == "deck_default"
    own = label_row({**row, "basis": "standalone"})["labels"]["basis"]
    assert (own["value"], own["source"]) == ("standalone", "row")


def test_nature_of_a_figure():
    assert label_row({"metric": "Revenue target", "amount": "10"})["labels"]["nature"]["value"] == "guidance"
    market = {"metric": "Market size", "amount": "9", "period": "FY30P"}
    assert label_row(market)["labels"]["nature"]["value"] == "projection"
    assert label_row({"metric": "Adjusted EBITDA", "amount": "9"})["labels"]["nature"]["value"] == "adjusted"


def test_provisions_is_not_guidance_and_vision_is():
    none = {"ends_after_filing": False}
    assert L.nature_of({"metric": "Provisions"}, "Balance Sheet", none)["value"] == "actual"
    assert L.nature_of({"metric": "Revenue"}, "Vision 2030", none)["value"] == "guidance"
    assert L.nature_of({"metric": "Unadjusted EBITDA"}, "", none)["value"] == "actual"


def test_a_sister_unit_is_not_the_company():
    got = L.scope_of({"entity": "NSDL Payments Bank", "metric": "Total Income", "symbol": "NSDL"}, "", {})
    assert got["value"] == "subsidiary"
    for name in ("NSDL", "NSDL Limited"):
        assert L.scope_of({"entity": name, "metric": "Total Income", "symbol": "NSDL"}, "", {})["value"] == "company"


def test_a_growth_figure_under_a_measure_name_has_its_own_kind():
    assert L.figure_kind({"metric": "Revenue from Operations", "amount": "18%", "qualifiers": "YoY Change"}) == "growth"
    assert L.figure_kind({"metric": "Finance cost", "amount": "0.2%"}) == "percent"
    assert L.figure_kind({"metric": "Revenue from Operations", "amount": "1,749", "unit": "INR Crores"}) is None


def test_the_basis_of_a_slide_title_row_reaches_rows_without_one():
    rows = [{"page": 11, "metric": "Page title", "amount": "Key Numbers (Standalone)"}, {"page": 12, "metric": "Revenue", "amount": "5"}]
    assert L.title_basis(rows) == {11: "standalone"}
    got = L.label_row({"metric": "Revenue", "amount": "4,720"}, slide_basis="standalone")["labels"]["basis"]
    assert (got["value"], got["source"]) == ("standalone", "slide")
    own = L.label_row({"metric": "Revenue", "amount": "4,720", "basis": "Consolidated"}, slide_basis="standalone")["labels"]["basis"]
    assert own["value"] == "consolidated"


def test_will_not_be_reclassified_is_no_plan_and_a_bare_year_needs_to_be_ahead():
    none = {"ends_after_filing": False}
    row = {"metric": "Item that will not be reclassified to profit or loss"}
    assert L.nature_of(row, "Statement of Profit & Loss", none)["value"] == "actual"
    year = {"type": "year_label", "end": "2026-12-31", "ends_after_filing": True}
    assert L.nature_of({"metric": "Award recognition", "filed": "2026-07-30"}, "Awards", year)["value"] == "actual"
    ahead = {**year, "end": "2027-12-31"}
    assert L.nature_of({"metric": "Capacity", "filed": "2026-07-30"}, "Capacity", ahead)["value"] == "guidance"


def test_signature_stamps_and_sentences_are_no_facts():
    assert L.set_aside({"metric": "Digital signature timestamp", "amount": "2025.02.18 18:24:15"})
    sentence = "Revenue from operations for H1 FY23 stood at 681 lakhs, registering a growth of 14% on Y-O-Y basis"
    assert L.set_aside({"metric": "Revenue from operations", "amount": sentence})
    assert not L.set_aside({"metric": "Revenue from operations", "amount": "681"})


def test_only_words_left_after_the_company_name_change_the_scope():
    def scope(entity, company, symbol=""):
        return L.scope_of({"entity": entity, "metric": "Total Income", "company": company, "symbol": symbol}, "", {})["value"]
    assert scope("Beta drugs plant", "Beta Drugs Limited", "BETA") == "plant"
    assert scope("Acme Insurance Company", "Acme Insurance Company Limited") == "company"
    assert scope("Acme Insurance Company Hyderabad", "Acme Insurance Company Limited") is None
    assert scope("NSDL Payments Bank", "National Securities Depository Ltd", "NSDL") == "subsidiary"
    for name, company in (("Deccan Healthcare Limited", "Deccan Health Care Ltd"), ("Acme Parts Limited (APL)", "Acme Parts Limited"),
                          ("Emkay Financial Service", "Emkay Financial Services Limited"), ("Acme Motors technology timeline", "Acme Motors Ltd"),
                          ("Acme Kubota Limited – Continuing Operations", "Acme Kubota Limited")):
        assert scope(name, company) == "company", name


def test_a_percentage_against_a_base_period_is_growth():
    assert L.figure_kind({"amount": "(58.7)", "unit": "%"}, {"base": {"end": "2023-03-31"}}) == "growth"
    assert L.figure_kind({"amount": "58.7", "unit": "%"}, {"base": {}}) == "percent"


def test_without_a_company_name_the_ticker_still_finds_it():
    def scope(entity, symbol):
        return L.scope_of({"entity": entity, "metric": "Total Income", "symbol": symbol}, "", {})["value"]
    assert scope("Acme Services Limited", "ACME") == "company"
    assert scope("Acme Payments Bank Limited", "ACME") == "subsidiary"


# Each pattern must match its word and not the same letters inside another word.
@pytest.mark.parametrize("pattern,yes,no", [
    ("_NOT_NAME", "debt ratio", "generation"), ("_NOT_NAME", "growth rate", "corporate banking"),
    ("_NOT_NAME", "continuing operations", "cooperative"),
    ("_NOT_NAME", "unit count", "accounts"), ("_NOT_MONEY", "current ratio", "revenue from operations"),
    ("_NOT_MONEY", "market share", "shareholders funds"), ("_NOT_ONE_PERIOD", "borrowing limit", "acme limited"),
    ("_OUTSIDE", "indian economy", "reinvestment"), ("_ACCOUNT", "profit", "nonprofit work"),
    ("_STATEMENT", "p&l", "sep&l"), ("_BALANCE_SHEET", "balance sheet", "imbalance sheet"),
    ("_ADJUSTED", "proforma", "improforma"), ("_ENDED", "quarter ended", "headquarter ended"),
])
def test_patterns_match_whole_words(pattern, yes, no):
    rx = getattr(L, pattern)
    rx = L.re.compile(rx, L.re.I) if isinstance(rx, str) else rx
    assert rx.search(yes) and not rx.search(no)


@pytest.mark.parametrize("kind,yes,no", [
    ("product", "production in tonnes", "advisor productivity"), ("geography", "export markets", "exportable surplus"),
    ("channel", "sales channels", "channelling funds"), ("segment", "segment revenue", "segmentation study"),
])
def test_part_kinds_match_whole_words(kind, yes, no):
    assert L._kind(yes) == kind and L._kind(no) is None


def test_consolidation_is_no_basis_and_a_name_holding_a_month_is_no_date():
    assert L.basis_of("Cargo consolidation services") is None
    assert L.basis_of("Consolidated results") == "consolidated"
    assert L.parse_period("Kumar 2021") is None or L.parse_period("Kumar 2021")["type"] == "year_label"
    assert L.parse_period("31Mar22")["end"] == "2022-03-31"


def test_a_section_heading_or_note_basis_is_only_a_hint():
    rows = [{"page": 3, "metric": "Footnote", "amount": "Figures are on consolidated basis"}, {"page": 3, "metric": "Employees", "amount": "300"},
            {"page": 4, "metric": "Section heading", "amount": "Standalone"}, {"page": 4, "metric": "Revenue", "basis": "Consolidated"}]
    assert L.note_basis(rows) == {3: "consolidated"}  # page 4 names both
    got = L.label_row({"metric": "Employees", "amount": "300"}, section_basis="consolidated")["labels"]
    assert got["basis"]["value"] is None and got["basis_hint"] == {"value": "consolidated", "source": "section heading",
                                                                  "rule": "section_heading_basis"}


def test_a_longer_legal_name_is_not_the_company_though_its_extra_word_describes():
    def scope(entity):
        return L.scope_of({"entity": entity, "metric": "Total Income", "company": "Acme Motors Limited"}, "", {})["value"]
    assert scope("Acme Motors Technology Limited") != "company" and scope("Acme Motors Financial Limited") != "company"
    assert scope("Acme Motors Limited – Continuing Operations") == scope("Acme Motors technology timeline") == "company"
    assert scope("Acme Motors Singapore Pte Ltd") == "subsidiary"


@pytest.mark.parametrize("metric,period,nature", [
    ("Revenue up by 69%", "", "actual"), ("Revenue by FY28", "", "guidance"), ("Debt free by 2028", "", "guidance"),
    ("P&L Q2 FY24", "Q2 FY24", "actual"), ("Revenue FY26E", "", "guidance"), ("Revenue FY26 (E)", "", "guidance"), ("Turnover FY 2023 E", "", "guidance"),
    ("FY24 E-commerce revenue", "", "actual"),
    ("Target audience", "", "actual"), ("Revenue target", "", "guidance"),
    ("Outlook mail servers", "", "actual"), ("Demand outlook", "", "guidance"),
])
def test_a_year_or_estimate_letter_must_be_real(metric, period, nature):
    row = {"metric": metric, "period": period, "filed": "2025-11-01", "amount": "5"}
    assert L.label_row(row)["labels"]["nature"]["value"] == nature


@pytest.mark.parametrize("name", ["EBITDA", "EBIT", "PBIDT", "EBIDTA", "EBDITA"])
def test_every_spelling_of_operating_profit_is_an_account_line(name):
    sentence = "grew strongly in Q2 FY25 due to lower raw material costs and a better product mix overall"
    assert L.set_aside({"metric": name, "amount": sentence}) and not L.set_aside({"metric": name, "amount": "420"})
    assert L.scope_of({"metric": name}, "", {})["reason"] == L.PROBABLY_COMPANY
    assert not L._usable(name, set())


def test_bracketed_and_spelled_out_percentages():
    assert L.figure_kind({"amount": "(15)%"}) == L.figure_kind({"amount": "15 percent"}) == "percent"
    assert L.figure_kind({"amount": "(15)"}) is None


def test_a_timestamp_of_signature_is_a_stamp_and_a_timestamp_alone_is_not():
    assert L.set_aside({"metric": "Timestamp of signature", "amount": "14:22:00"})
    assert not L.set_aside({"metric": "Date of commissioning", "amount": "2025"})


@pytest.mark.parametrize("region, heading, value", [
    ("Key Financials", "Business Diversification via Optical Fibre Cable Manufacturing", None),
    ("Left column - Purchase Consideration", "Transaction Summary", None),
    ("Right panel", "About Cable Business", None),
    ("KPI tiles", "Business Highlights", None),
    ("KPI tiles", "Consolidated income statement", "company"),
])
def test_an_account_line_alone_is_only_probably_the_companys(region, heading, value):
    assert L.scope_of({"metric": "EBIT", "region": region}, heading, {})["value"] == value


def test_a_financial_product_on_a_map_is_not_a_place():
    rows = [{"page": p, "entity": "Home Finance", "region": "Geographic Reach map", "metric": "Branches", "amount": "5"} for p in (1, 2)]
    rows += [{"page": 1, "entity": "West Zone", "region": "Geographic Reach map", "metric": "Branches", "amount": "5"}]
    parts = L.learn_parts(rows)
    assert parts["home finance"] == "product" and parts["west zone"] == "geography"


def test_a_long_project_name_is_not_the_company():
    def scope(entity):
        return L.scope_of({"entity": entity, "metric": "Contract Value", "company": "Acme Projects Limited"},
                          "Performance Highlights", {})["value"]
    assert scope("Bulk Berth No.4 at Dhamra in Odisha") is None and scope("") == "company"


def test_a_short_form_introduced_by_a_heading_is_that_other_unit():
    def scope(entity, heading):
        return L.scope_of({"entity": entity, "metric": "Revenue", "company": "GMR Airports Limited"}, heading, {})["value"]
    heading = "GMR Energy Ltd (GEL) - Operational & Financial Highlights"
    assert scope("GEL Consolidated Proforma", heading) == "subsidiary"
    assert scope("GEL Consolidated Proforma", "Financial Highlights") == "company"
    assert scope("AGEL Consolidated", "GMR Airports Ltd (GAL) - Financial Highlights") != "subsidiary"


@pytest.mark.parametrize("metric,aside", [("Section heading", True), ("Page title", True), ("Column period", True),
                                          ("Slide title ", True), ("Title deeds value", False), ("Order heading to FY26", False)])
def test_a_row_that_only_carries_a_heading_is_no_fact(metric, aside):
    assert bool(L.set_aside({"metric": metric, "amount": "Unit 2"})) is aside


@pytest.mark.parametrize("title,aside", [
    ("Power Demand grew by 10% in FY23", False), ("23% CAGR growth in Net Worth for last 8 years", False),
    ("Q4 FY26 Operating Revenue down 11% YoY", False), ("Accessible across 100 cities, 150 dealerships", False),
    ("Q1 FY24 Result Highlights", True), ("Business Segment-1 : Aero Tooling", True), ("31.03.2024", True),
    ("Unit 2", True), ("Rollout plan over 2026", True), ("Institutional Holders (More than 1%)", True), ("TIMELINE (1/2)", True), ("5 years Revenue – Contribution from Core vs other molecules", True)])
def test_a_heading_that_states_a_figure_is_kept(title, aside):
    assert bool(L.set_aside({"metric": "Slide title", "amount": title})) is aside


def test_explicit_three_month_column_and_short_fiscal_claim():
    q = parse_period("Corresponding 3 months ended in the previous year 31/03/2024")
    assert (q["type"], q["start"], q["end"]) == ("quarter", "2024-01-01", "2024-03-31")
    assert L.period_of({"amount": "~15% revenues (FY21)"}, "")["end"] == "2021-03-31"
    assert L.period_of({"amount": "vs (FY21)"}, "")["end"] is None


@pytest.mark.parametrize("metric", ["Restructured Standard Advance", "On & off book AUM share"])
def test_quarter_spaced_balance_columns_are_snapshots(metric):
    assert L.period_of({"metric": metric, "period": "Jun-26"}, "", quarterly=True)["type"] == "point"


def test_abbreviated_financial_heading_and_legal_initials():
    assert L.basis_of("Stand Quarterly  Financial Highlights") == "standalone"
    assert L.basis_of("Where we stand today") is None
    row = {"company": "Shri Bajrang Alliance Limited", "entity": "SBAL", "symbol": "SHBAJRG"}
    assert L.scope_of(row, "SBAL Consolidated- Profit & Loss", {"sbal": "unknown"})["value"] == "company"


@pytest.mark.parametrize("title", ["13 Facilities at Different Stages", "Media presence across 5 languages",
                                   "Active customer base at ~12L", "Fulfilment of 9 out 17 goals", "No. 2 player",
                                   "4th time in a row", "100 years young", "From 1-Minute clips to 120-Minute films"])
def test_numeric_claims_survive_heading_filter(title):
    assert not L.set_aside({"metric": "Page heading", "amount": title})
