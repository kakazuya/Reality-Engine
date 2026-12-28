"""Period length read from the slide's own label (24 Dec): words, column proof, event years, quarter, year end."""
import pytest

from reality_engine.scripts import deck_labels as labels
from reality_engine.scripts import deck_ask_store as ask_store
from reality_engine.scripts import deck_label_evidence as evidence
from reality_engine.scripts import deck_store


@pytest.mark.parametrize("text,kind,end", [
    ("Nine Month FY25", "nine_months", "2024-12-31"),
    ("Nine-Months FY25", "nine_months", "2024-12-31"),
    ("9 months FY25", "nine_months", "2024-12-31"),
    ("FY25 Nine Months", "nine_months", "2024-12-31"),
    ("Six Months FY25", "half", "2024-09-30"),
    ("Half Year FY25", "half", "2024-09-30"),
    ("Second half year FY25", "half", "2025-03-31"),
    ("Twelve Months FY25", "year", "2025-03-31"),
    ("2025-26 (Q4)", "quarter", "2026-03-31"),
    ("FY26 (Q3)", "quarter", "2025-12-31"),
    ("Q2 (2024-25)", "quarter", "2024-09-30"),
    ("FY25", "year", "2025-03-31"),
    ("FY2025-26 Q4", "quarter", "2026-03-31"),
    ("FY 2025-26 (Q4)", "quarter", "2026-03-31"),
    ("FY26 Q3", "quarter", "2025-12-31"),
    ("Q1, FY 2026-’27", "quarter", "2026-06-30"),
])
def test_length_words(text, kind, end):
    got = labels.parse_period(text, "fy")
    assert (got["type"], got["end"]) == (kind, end)


@pytest.mark.parametrize("text", ["Q4 & FY21", "Q4 and FY21", "Nine months & FY25"])
def test_both_lengths_not_settled(text):
    assert labels.parse_period(text, "fy")["type"] is None


def test_months_without_a_year_change_nothing():
    assert labels.periods("5 stores added in nine months", "fy") == []


def gate(metric, period, end="2025-03-31", series="", heading="", **extra):
    f = {"metric": metric, "period": period, "series": series, "amount": "10", "period_type": None,
         "period_start": None, "period_end": end, "period_source": "row", "period_rule": "row_period", **extra}
    labels.apply_rule_gate(f, calendar_kind="fy", heading=heading)
    return f["period_type"], f["period_start"], f["period_reason"] or ""


@pytest.mark.parametrize("metric,period,end,want", [
    ("EBITDA margin %", "Q4 FY25", "2025-03-31", ("quarter", "2025-01-01", "")),
    ("Revenue", "9M FY25", "2024-12-31", ("nine_months", "2024-04-01", "")),
    ("Trade receivables", "FY25", "2025-03-31", ("point", None, "")),
    ("Order book", "Q4 FY25", "2025-03-31", ("point", None, "")),
])
def test_own_label_proves_length(metric, period, end, want):
    assert gate(metric, period, end) == want


@pytest.mark.parametrize("metric,period,series,end", [
    ("ROCE", "FY25", "", "2025-03-31"),
    ("Revenue TTM", "Q4 FY25", "", "2025-03-31"),
    ("Revenue", "Q4 & FY25", "", "2025-03-31"),
    ("Revenue", "FY25", "Q4", "2025-03-31"),
    ("Revenue", "FY24", "", "2025-03-31"),       # label names another end
    ("Revenue", "March 2025", "", "2025-03-31"),  # no length printed
    ("Number of stores", "FY25", "", "2025-03-31"),
    ("Installed capacity", "FY25", "", "2025-03-31"),
    ("Casting capacity added", "Q4FY26", "", "2026-03-31"),
    ("Forging capacity added", "Q4FY26", "", "2026-03-31"),
    ("India mutual funds AUM", "Q4 FY25", "", "2025-03-31"),
    ("NNPA", "FY25", "", "2025-03-31"),
])
def test_no_proof_stays_uncertain(metric, period, series, end):
    assert gate(metric, period, end, series)[2] in ("point or unknown", labels.NOT_PROVEN_REASON)


def test_target_has_its_own_reason():
    got = gate("Revenue target", "FY25", "2025-03-31")
    assert got[0] is None and got[2] == labels.TARGET_REASON


@pytest.mark.parametrize("field", ["metric", "qualifiers"])
@pytest.mark.parametrize("other", ["9M", "Q3", "FY24", "Q4 & FY25"])
def test_row_naming_another_period_stays_uncertain(field, other):
    extra = {"metric": "Revenue", field: f"Revenue {other}"}
    assert gate(extra.pop("metric"), "Q4 FY25", **extra)[2] in ("point or unknown", labels.NOT_PROVEN_REASON)


def test_comparison_base_in_the_qualifier_does_not_block():
    assert gate("Revenue", "Q4 FY25", qualifiers="up 10% vs Q4 FY24")[0] == "quarter"


def test_event_year():
    f = {"metric": "Company founded", "period": "1998", "series": "", "period_type": "year_label",
         "period_start": None, "period_end": "1998-12-31", "period_source": "row", "period_rule": "row_period",
         "amount": "1998"}
    labels.apply_rule_gate(f, calendar_kind="fy")
    assert f["period_reason"] == labels.EVENT_YEAR


def quarter_facts(end, n=3):
    return [{"period_type": "quarter", "period_end": end, "period_status": "settled", "period_reason": None}] * n


def test_presentation_quarter_from_columns():
    meta = {"quarter": "Q2FY25", "quarter_source": "filing_date", "quarter_certain": "no",
            "known_at": "2024-11-15", "title": "Investor Presentation", "fiscal_calendar": "Mar"}
    got = deck_store.slide_quarter(meta, quarter_facts("2024-06-30"))
    assert got["quarter"] == "Q1FY25" and got["quarter_source"] == "slides; filing_date gave Q2FY25"
    assert deck_store.slide_quarter(meta, quarter_facts("2024-06-30", 2)) == {}
    assert deck_store.slide_quarter(meta, quarter_facts("2024-12-31")) == {}  # not ended before filing
    assert deck_store.slide_quarter({**meta, "quarter_source": "title"}, quarter_facts("2024-06-30")) == {}


def test_filed_year_end_overrides_catalogue():
    meta = {"isin": "X", "quarter": "Q1FY26", "quarter_source": "filing_date", "known_at": "2025-08-05",
            "title": "Investor Presentation", "kind": "results_presentation", "fiscal_calendar": "Mar"}
    years = {"X": [(deck_store.date(2024, 1, 1), deck_store.date(2024, 12, 31)),
                   (deck_store.date(2025, 1, 1), deck_store.date(2025, 12, 31))]}
    got = deck_store.filed_calendar(meta, years)
    assert got["fiscal_calendar"] == "Dec" and got["quarter"] == "Q2CY25"
    assert deck_store.filed_calendar({**meta, "isin": "Y"}, years) == {}


# Repair after review 1 (24 Dec): real labels from the reviewer's faults.
@pytest.mark.parametrize("metric,period,end,want", [
    ("(iii) Strategic Investments", "FY24", "2024-03-31", ("year", "2023-04-01")),
    ("Investment", "FY 2022 - 23", "2023-03-31", ("year", "2022-04-01")),
    ("Non-cash items", "Q2FY25", "2024-09-30", ("quarter", "2024-07-01")),
    ("Adjustments for non-cash items", "FY25", "2025-03-31", ("year", "2024-04-01")),
    ("Cash Profit", "FY22", "2022-03-31", ("year", "2021-04-01")),
    ("Term Deposit other than cash equivalents", "FY25", "2025-03-31", ("year", "2024-04-01")),
])
def test_movement_labels_are_not_points(metric, period, end, want):
    got = gate(metric, period, end)
    # Never a point. A length only for a listed flow; the other movement lines are left unsettled.
    assert got in ((want[0], want[1], ""), (None, None, labels.NOT_PROVEN_REASON))


@pytest.mark.parametrize("metric,period,end", [
    ("Total assets", "FY25", "2025-03-31"),
    ("Net debt", "FY25", "2025-03-31"),
    ("Trade receivables", "FY25", "2025-03-31"),
    ("Investments", "FY25", "2025-03-31"),
    ("Capital work in progress", "FY25", "2025-03-31"),
])
def test_closed_balance_labels_stay_points(metric, period, end):
    assert gate(metric, period, end) == ("point", None, "")


def test_balance_label_in_cash_flow_is_not_a_point():
    got = gate("Cash and cash equivalents", "FY25", "2025-03-31", region="Cash Flow Statement",
               heading="Cash Flow Statement")
    assert got != ("point", None, "")


@pytest.mark.parametrize("metric", ["Overall AAUM", "Equity AAUM", "AAUM Serviced", "QAAUM", "MAAUM", "AUM"])
def test_every_aum_spelling_stays_uncertain(metric):
    assert gate(metric, "9MFY26", "2025-12-31")[0] is None


@pytest.mark.parametrize("qualifier", [
    "period from page footer", "period from page heading", "period from page title",
    "period from slide title", "period from footnote *Data as per Q2FY26", "period from page title/footer",
    "page footer period",
])
def test_period_from_outside_the_row_never_proves(qualifier):
    got = gate("Session duration", "Q3 FY26", "2025-12-31", qualifiers=qualifier)
    assert got[0] is None and got[2] == labels.FOREIGN_PERIOD_REASON


def test_period_from_own_column_still_proves():
    assert gate("EBIT margin", "Q2FY26", "2025-09-30", qualifiers="period from column position")[0] == "quarter"


@pytest.mark.parametrize("text", [
    "Quarter and Year Ended 31st March 2026", "quarter & year ended March 31, 2025",
    "quarter and half year ended 30th September, 2023", "Quarter and Half Year ended June 30, 2026",
    "Quarter and half-year ended September 30, 2025", "Q 4 & FY 25", "Q 4 FY 23",
    "FY2025-26 Q1-Q4 YTD",
])
def test_two_lengths_are_not_settled(text):
    got = labels.parse_period(text, "fy")
    assert got is not None and got["type"] is None


def test_plain_quarter_with_year_still_settles():
    got = labels.parse_period("Q4 FY23", "fy")
    assert (got["type"], got["start"], got["end"]) == ("quarter", "2023-01-01", "2023-03-31")


@pytest.mark.parametrize("metric,period,end", [
    ("Cities covered", "Q3 FY26", "2025-12-31"),
    ("Towns covered by projects", "Q1, FY 2026-'27", "2026-06-30"),
    ("Employees", "FY25", "2025-03-31"),
    ("Projects", "FY25", "2025-03-31"),
    ("Customers", "FY25", "2025-03-31"),
    ("Stores", "Q4 FY25", "2025-03-31"),
])
def test_counts_at_a_date_stay_uncertain(metric, period, end):
    assert gate(metric, period, end)[0] is None


# Round 4: the closed list only. "added" / "opened" in a label proves nothing by itself.
@pytest.mark.parametrize("metric,period,end", [
    ("Customers added", "FY25", "2025-03-31"),
    ("Stores opened", "Q4 FY25", "2025-03-31"),
])
def test_counts_added_or_opened_outside_the_list_are_uncertain(metric, period, end):
    assert gate(metric, period, end) == (None, None, NOT_PROVEN)


@pytest.mark.parametrize("metric,period,end,extra,want_reason", [
    ("Revenue outlook", "FY27", "2027-03-31", {"qualifiers": "guidance"}, labels.TARGET_REASON),
    ("Order bookings", "FY26", "2026-03-31", {"qualifiers": "targeted; tile label 'FY26 targeted order bookings'"}, labels.TARGET_REASON),
    ("Net Debt", "FY23", "2023-03-31", {"qualifiers": "Guidance; column heading=Net Debt (US$ Bn)"}, labels.TARGET_REASON),
    ("Management commentary", "FY29", "2029-03-31", {"qualifiers": "targeting"}, labels.TARGET_REASON),
    ("Revenue mix", "FY30 (Planned)", "2030-03-31", {}, labels.TARGET_REASON),
    ("EBIT margin", "FY23 full year", "2023-03-31", {"qualifiers": "expected; range"}, labels.TARGET_REASON),
    ("Total", "FY25", "2025-03-31", {"qualifiers": "Proposed utilization"}, labels.TARGET_REASON),
    ("Demand growth", "CY25", "2025-12-31", {"qualifiers": "better-than-expected"}, labels.TARGET_REASON),
    ("Investment milestone", "FY26", "2026-03-31", {"qualifiers": "timeline note"}, labels.TIMELINE_REASON),
    ("Timeline milestone", "2015-16", "2016-03-31", {}, labels.TIMELINE_REASON),
    ("Hydro power plant commissioning year", "FY25", "2025-03-31", {"qualifiers": "commission"}, labels.TIMELINE_REASON),
    ("Lens and PTZ Module manufacturing set-up", "Q4 FY26", "2026-03-31",
     {"amount": "Lens and PTZ Module manufacturing set-up made and starting in Q4 FY26"}, labels.FUTURE_REASON),
    ("Technology Investments (% of revenue)", "FY27 P", "2027-03-31", {}, "deadline"),
])
def test_targets_timeline_and_future_dates_uncertain(metric, period, end, extra, want_reason):
    got = gate(metric, period, end, **extra)
    assert got[0] is None and got[2] == want_reason


# Round 3: a length needs a proven flow measure; a point needs a proven balance.
NOT_PROVEN = "at_the_date_or_over_the_period_not_proven"


@pytest.mark.parametrize("metric", [
    "Team size", "Sales & Support", "Employees - Delivery", "Gateways", "Pin-code reach", "Express centres", "Rooms",
    "Active customers", "Paying suppliers", "Inventory days", "Cost of debt", "Anything nobody listed",
])
def test_unlisted_measure_has_no_length(metric):
    got = gate(metric, "Q3 FY26", "2025-12-31")
    assert got == (None, None, NOT_PROVEN)
    # also when an earlier rule had already given it a start
    assert gate(metric, "Q3 FY26", "2025-12-31", period_start="2025-10-01") == (None, None, NOT_PROVEN)


@pytest.mark.parametrize("metric", [
    "Revenue", "Revenue from Operations (₹ Cr)", "EBITDA Margin %", "PAT growth YoY", "Adj. EBITDA", "Tax expense",
    "EBITDA/ton", "Sales Volume (MT)", "Order inflow", "New clients added", "Net new units",
    "Net increase in cash and cash equivalents", "1. Total Income", "Consolidated Revenue¹",
])
def test_listed_flow_keeps_length(metric):
    assert gate(metric, "Q3 FY26", "2025-12-31") == ("quarter", "2025-10-01", "")


def test_statement_table_title_proves_nothing():
    got = gate("Sitting fees", "FY25", region="Statement of Profit and Loss table")
    assert got == (None, None, NOT_PROVEN)
    assert gate("Number of employees", "FY25", region="Profit & Loss Statement table")[2] == NOT_PROVEN


@pytest.mark.parametrize("metric,region", [
    ("Segment assets - Unallocated", "Segment table"),
    ("Unallocated", "Segment Liabilities table"),
    ("Capital & Reserves", "Balance Sheet table"),
    ("Others", "Consolidated Balance Sheet"),
])
def test_balance_table_title_alone_proves_no_point(metric, region):
    assert gate(metric, "Q4 FY26", "2026-03-31", region=region)[:2] == (None, None)


def test_flow_in_balance_sheet_title_is_not_settled():
    assert gate("Revenue", "FY25", heading="Profit and Balance Sheet strength")[0] != "point"


@pytest.mark.parametrize("extra", [
    {"heading": "Outlook FY25"}, {"series": "FY25 BE"}, {"heading": "Union Budget 2025-26 RE"},
    {"series": "Estimates"}, {"heading": "Guidance FY25"},
])
def test_heading_or_column_outlook_is_a_target(extra):
    assert gate("Revenue", "FY25", **extra) == (None, None, labels.TARGET_REASON)


def test_renewable_re_is_no_estimate():
    assert gate("Revenue", "FY25", heading="RE segment performance")[0] == "year"


def test_plans_only_as_a_plan():
    assert gate("Remeasurement of defined benefit plans", "FY25")[2] != labels.TARGET_REASON
    assert gate("Capex we plan", "FY25")[2] == labels.TARGET_REASON


@pytest.mark.parametrize("text", [
    "Quarter and nine months FY26", "quarter & nine months ended FY26", "Q3 and 9M FY26", "Quarter & Financial Year FY26",
])
def test_nine_months_two_lengths(text):
    assert labels.parse_period(text, "fy")["type"] is None


@pytest.mark.parametrize("note", [
    "period taken from page title", "period taken from page heading", "period from slide title",
    "year taken from page footer",
])
def test_period_taken_from_elsewhere_never_proves(note):
    assert gate("Revenue", "9M FY26", "2025-12-31", qualifiers=note)[2] == labels.FOREIGN_PERIOD_REASON


def test_column_heading_note_still_proves():
    assert gate("Revenue", "FY25", qualifiers="period from column heading")[0] == "year"


def test_end_after_filing_is_never_sure():
    row = {"metric": "Revenue", "period": "FY27", "series": "", "amount": "10", "period_type": "year",
           "period_start": "2026-04-01", "period_end": "2027-03-31", "period_source": "row",
           "period_rule": "row_period", "page": 1}
    evidence.reconcile([row], [], "2026-05-01T10:00:00", "fy", calendar_kind="fy")
    assert (row["period_type"], row["period_reason"]) == (None, labels.FUTURE_REASON)


def test_flow_list_is_sorted():
    assert list(labels.FLOW_MEASURES) == sorted(set(labels.FLOW_MEASURES))


def test_unproven_length_is_still_found_by_date():
    f = {"period_end": "2025-12-31", "period_reason": labels.NOT_PROVEN_REASON, "period": "Q3 FY26",
         "metric": "Team size"}
    assert ask_store.fact_matches_period(f, {"kind": "quarter", "end": "2025-12-31"})
