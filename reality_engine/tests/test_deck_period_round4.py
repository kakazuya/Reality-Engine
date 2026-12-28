"""Round 4 (24 Dec): a length or a point is sure only from its proofs. Cases of the third review."""
import pytest

from reality_engine.scripts import deck_labels as labels
from reality_engine.scripts import deck_label_evidence as evidence

NOT_PROVEN = labels.NOT_PROVEN_REASON


def fact(metric, period, end, region="", amount="10", ptype="year", **extra):
    return {"metric": metric, "amount": amount, "period": period, "period_end": end, "period_type": ptype,
            "period_start": "2024-04-01", "period_rule": "row_period", "period_source": "row", "region": region,
            "check_result": "passed", "not_a_fact": "", "scope_value": None, "basis_value": None, **extra}


def word(x, y, text, line=0):
    return (x, y, x + 6 * len(text), y + 10, text, 0, line, 0)


def read(rows, words=(), heading=""):
    evidence.reconcile(rows, list(words), "2026-08-01", "fy", heading=heading)
    return [(r["period_type"], r["period_start"]) for r in rows]


@pytest.mark.parametrize("text", ["Jan-Mar 2025", "Jan–Mar 2025", "January to March 2025", "01.01.2025 to 31.03.2025"])
def test_printed_endpoints_are_the_length(text):
    got = labels.parse_period(text, "fy")
    assert (got["type"], got["start"], got["end"]) == ("quarter", "2025-01-01", "2025-03-31")


def test_endpoints_beat_the_statement_default():
    row = {"metric": "Revenue", "amount": "5", "period": "Jan-Mar 2025", "region": "Income statement"}
    got = labels.label_row(row, year_kind="fy")["labels"]["period"]
    assert (got["type"], got["start"]) == ("quarter", "2025-01-01")


@pytest.mark.parametrize("period", ["Sep-25", "31.03.2025", "Mar-25", "2025"])
def test_bare_month_date_or_year_is_never_a_length(period):
    end = "2025-09-30" if period == "Sep-25" else "2025-12-31" if period == "2025" else "2025-03-31"
    assert read([fact("Revenue", period, end, "Income statement")]) == [(None, None)]


@pytest.mark.parametrize("metric,region", [
    ("Bonus shares", "Footnote below P&L table"),
    ("Revenue", "Footnote below P&L table"),
    ("Total income", "EBIT bridge chart"),
    ("Gross profit", "Price/Mix walk"),
    ("Dividend paid", "1:1 bonus issue"),
    ("Active Clients: 740 • New clients added: 16", "KPI tile"),
    ("Sitting fees", "Statement of Profit and Loss table"),
    ("Cash and cash equivalents as per Balance Sheet", "Cash flow statement"),
    ("Current account balances", "Statement of cash flows"),
    ("Sales", "Employees by department"),
    ("Orders", "KPI tile"),
    ("Capex", "Project pipeline"),
])
def test_no_length_without_the_proofs(metric, region):
    assert read([fact(metric, "FY25", "2025-03-31", region)]) == [(None, None)]


@pytest.mark.parametrize("metric", [
    "(Increase)/decrease in inventories", "Changes in trade payables", "Proceeds from borrowings",
    "Repayment of borrowings", "Inventories", "Borrowings", "Cash and cash equivalents",
    "Cash and cash equivalents at the beginning of the year",
])
def test_cash_flow_lines_are_no_points(metric):
    activity = fact("Net cash from operating activities", "FY25", "2025-03-31", "Table")
    line = fact(metric, "FY25", "2025-03-31", "Table", ptype="point")
    assert read([line, activity])[0][0] is None


def test_closing_cash_in_a_cash_flow_is_a_point():
    line = fact("Cash and cash equivalents at the end of the year", "FY25", "2025-03-31", "Cash flow statement")
    assert read([line]) == [("point", None)]


def test_balance_with_a_printed_date_stays_a_point():
    assert read([fact("Trade receivables", "Mar-25", "2025-03-31", "Balance sheet", ptype="point")]) == [("point", None)]


def test_period_copied_from_the_title_is_not_the_figures_own():
    title = [word(50, 20, "Performance"), word(130, 20, "Q1"), word(150, 20, "FY26")]
    value = word(100, 200, "10", 5)
    row = fact("Revenue", "Q1 FY26", "2025-06-30", "Performance Q1 FY26", ptype="quarter")
    assert read([row], title + [value]) == [(None, None)]
    assert row["period_reason"] == labels.FOREIGN_PERIOD_REASON
    head = [word(92, 180, "Q1", 3), word(108, 180, "FY26", 3)]
    row = fact("Revenue", "Q1 FY26", "2025-06-30", "Performance Q1 FY26", ptype="quarter")
    assert read([row], title + head + [value]) == [("quarter", "2025-04-01")]


@pytest.mark.parametrize("metric", ["EBITDA margin", "Basic EPS", "ARPU", "Revenue mix", "Revenue share",
                                    "PAT growth", "Currency Movement"])
def test_ratios_keep_a_length_and_are_not_summable(metric):
    header = [word(100, 180, "FY25", 3), word(100, 200, "10", 5)]
    assert read([fact(metric, "FY25", "2025-03-31")], header) == [("year", "2024-04-01")]
    assert not labels.is_summable(metric, "10")


def test_amounts_are_summable():
    assert labels.is_summable("Revenue from operations", "10")


def test_calculator_does_not_restore_a_length_from_the_label():
    import inspect
    from reality_engine.scripts.deck_second_order import calculate_tool
    assert 'preason and (ptype is None or preason in ("point or unknown", NOT_PROVEN_REASON))' in inspect.getsource(calculate_tool)


@pytest.mark.parametrize("head", ["Q1FY26", "9MFY26", "Q1-FY26", "1QFY26"])
def test_a_column_head_written_as_one_code_is_the_figures_own(head):
    end = "2025-12-31" if head.startswith("9M") else "2025-06-30"
    title = [word(50, 20, "Performance"), word(130, 20, head)]
    words = title + [word(100, 180, head, 3), word(100, 200, "10", 5)]
    row = fact("Revenue", head, end, f"Performance {head}", ptype="quarter")
    assert read([row], words)[0][0] in ("quarter", "nine_months")
