"""Settlement boundaries after the PDF check, including catalogue and cross-page evidence."""
import json

import pytest

from reality_engine.tests.test_deck_label_round4 import row, run


@pytest.mark.parametrize("period,reason", [
    ("as of FY25", "point or unknown"), ("through FY25", "point or unknown"),
    ("since FY25", "point or unknown"), ("until FY25", "point or unknown"),
    ("by FY25", "deadline"), ("till FY25", "deadline"), ("target for FY25", "deadline"),
    ("FY25E", "deadline"), ("FY25P", "deadline"), ("by 31 March 2025", "deadline"),
])
def test_flow_loses_start_at_a_boundary(tmp_path, period, reason):
    f = run(tmp_path, [("Results", "Revenue 100")],
            [row(1, "Revenue", "100", period, "Income statement")])["Revenue", "100", ""]
    assert (f["period_status"], f["period_start"], f["period_end"], f["period_reason"]) == (
        "settled", None, "2025-03-31", reason)


def test_only_identified_flows_keep_a_start(tmp_path):
    flows = ["Revenue", "Net sales", "Net income", "Total expenses", "Profit", "EBITDA", "PAT",
             "Cash flow", "Sales volume", "Volume sold", "Volume produced", "Order intake",
             "Disbursements", "Dividend paid"]
    others = ["Sales", "Dividend", "Subscribers", "Sites", "Beds", "Customers", "Applications processed", "Installed capacity", "Sales offices"]
    # 24 Dec: their own column label prints the quarter, which proves the length.
    flows += ["Capex spent", "Sales mix", "EBITDA margin", "EBITDA/Ton"]
    # Round 3: only listed flow measures; a doubtful label ("Cost", "New accounts") has no length.
    others += ["Cost", "New accounts"]
    got = run(tmp_path, [("Financial performance", "Q1 FY26 100")],
              [row(1, m, "100", "Q1 FY26") for m in flows + others], fiscal_calendar="Jun")
    for metric in flows + others:
        f = got[metric, "100", ""]
        assert f["period_end"] == "2025-09-30"
        assert f["period_start"] == ("2025-07-01" if metric in flows else None), metric
        if metric in others:
            assert f["period_reason"] == "at_the_date_or_over_the_period_not_proven", metric


def test_comparison_and_deadline_cannot_restore_a_start(tmp_path):
    got = run(tmp_path, [("Operations", "Sites 100")], [
        row(1, "Sites", "100", "Q1 FY26 vs Q1 FY25"),
        row(1, "Revenue", "55", "FY30", evidence_text="Revenue by FY30"),
        row(1, "Sales", "30", "FY30", region="Roadmap"),
    ])
    f = got["Sites", "100", ""]
    assert f["period_end"] == "2025-06-30" and not f["period_start"]
    base = json.loads(f["period_base"])
    assert base["end"] == "2024-06-30" and base["start"] is None
    for key in [("Revenue", "55", ""), ("Sales", "30", "")]:
        f = got[key]
        assert (f["period_start"], f["period_end"], f["period_reason"]) == (None, "2030-03-31", "deadline")


def test_only_a_marker_on_the_same_slide_disambiguates(tmp_path):
    rows = [row(1, "Revenue", "11", "Q1 FY25"), row(2, "Revenue", "12", "Q4-2026"),
            row(2, "Sales", "13", "2025"), row(3, "Net sales", "14", "Q1-2025"),
            row(4, "Revenue", "15", "Q1 CY25"), row(5, "Revenue", "16", "Q1-2025")]
    got = run(tmp_path, [("Results", "Q1 FY25"), ("Roadmap", "Q2-2026 Q4-2026"),
                         ("Results", "Q2 CY25 Q1-2025 Net sales 14"), ("Results", "Q1 CY25 Q1 CY25 Revenue 15"), ("Comparison", "FY25 CY25")],
              rows, fiscal_calendar="Jun")
    for key in [("Revenue", "12", ""), ("Sales", "13", ""), ("Revenue", "16", "")]:
        f = got[key]
        assert f["period_status"] == "unsettled" and f["hint_period_end"] and f["period_end"] is None
    for key in [("Net sales", "14", ""), ("Revenue", "15", "")]:
        f = got[key]
        assert (f["period_start"], f["period_end"]) == ("2025-01-01", "2025-03-31")


def test_two_other_issuer_pages_required_even_for_a_printed_legend(tmp_path):
    pages = [("Revenue by geography", "India 100")] * 3

    def legend(page, region="Geography revenue chart"):
        return row(page, "Revenue", str(100 + page), "FY25", region, "Alpha Roads Limited", "India")

    def first(folder, rows):
        return run(tmp_path / folder, pages, rows, company_name="Alpha Roads Limited")[
            "Revenue", "101", "Alpha Roads Limited"]

    f = first("confirmed", [legend(1), legend(2), legend(3)])
    assert (f["scope_value"], f["scope_name"], f["scope_rule"]) == ("geography", "India", "column_series")
    for i, other in enumerate([legend(2), legend(3, "Market size by geography"), legend(3, "Customer geography")]):
        f = first(str(i), [legend(1), legend(2), other])
        assert f["scope_value"] is None and f["hint_scope_name"] == "India"



def test_explicit_fiscal_year_and_movement_do_not_imply_a_balance(tmp_path):
    rows = [row(1, "Deferred tax benefits", "7", "Fiscal 2025"),
            row(1, "Cash and cash equivalents on acquisition", "13", "FY25", "Cash flow statement"),
            row(1, "EBITDA", "17%", "Fiscal 25"),
            row(1, "EBITDA growth", "2", "since FY23")]
    got = run(tmp_path, [("Results", "Fiscal 25 EBITDA 17%")], rows)
    assert (got["EBITDA", "17%", ""]["period_start"], got["EBITDA", "17%", ""]["period_type"]) == ("2024-04-01", "year")
    for metric, amount in [("Deferred tax benefits", "7"), ("Cash and cash equivalents on acquisition", "13")]:
        f = got[metric, amount, ""]
        assert (f["period_start"], f["period_end"], f["period_type"]) == (None, "2025-03-31", None)
    growth = got["EBITDA growth", "2", ""]
    assert growth["period_end"] is None and growth["hint_period_end"] == "2023-03-31"


@pytest.mark.parametrize("region", ["Directors and years of experience", "Existing customers",
                                    "Client concentration", "Promoters", "Global market size"])
def test_excluded_rows_cannot_borrow_a_confirmed_part(tmp_path, region):
    pages = [("Breakdown", "East 10 West 20"), ("Segments", "East 10"), ("Segments", "East 10")]
    rows = [row(1, "Revenue", "10", "FY25", region, "East"),
            row(1, "Revenue", "20", "FY25", region, "West"),
            row(2, "Revenue", "30", "FY25", "Segments", "East"),
            row(3, "Revenue", "40", "FY25", "Segments", "East")]
    got = run(tmp_path, pages, rows)
    assert got["Revenue", "10", "East"]["scope_name"] is None
