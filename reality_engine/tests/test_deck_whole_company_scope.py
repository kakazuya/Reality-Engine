"""Whole-company scope proof: nothing left over on an explicit Consolidated/Standalone statement.

The proof settles scope=company only when the slide title or table heading explicitly names a
Consolidated or Standalone P&L, balance sheet or cash-flow statement, the same table carries
numeric core lines for that statement, and nothing is left over once statement words, basis
words, period, unit and the issuer's full legal name (with its usual endings) are removed from the
slide title, table heading, row, column, series and qualifier. Any other word in any script blocks
the claim as its reason; only layout location markers may enter `ignored`. Every account line must
match a known account label as a whole. "Highlights" and "Performance" are neutral only on a table
with explicit basis, one issuer, matching core rows (revenue, EBITDA or operating profit, PAT), all
labels known, and never from a chart or banner alone.
"""
from __future__ import annotations

import random
import string

import pytest

from reality_engine.scripts import deck_label_evidence as evidence
from reality_engine.scripts import deck_labels as L
from reality_engine.scripts import deck_store
from reality_engine.tests.test_deck_label_round4 import row, run

COMPANY = "Acme Industries Limited"
SYMBOL = "ACME"


def _fact(page, metric, amount, region="", entity="", series="", period="FY25",
          basis="", unit="Rs crore", qualifiers="", check_result="passed", evidence=""):
    return {"page": page, "region": region, "metric": metric, "amount": str(amount), "unit": unit,
            "currency": "INR", "period": period, "basis": basis, "entity": entity, "series": series,
            "qualifiers": qualifiers, "reader_status": "printed", "uncertainty": "",
            "evidence": evidence, "other": "", "check_result": check_result, "doubt": None,
            "not_a_fact": None, "heading": "", "company": COMPANY, "symbol": SYMBOL,
            "filed": "2026-08-01T18:00:00"}


def _labelled(heading, facts, parts=None, company=COMPANY, symbol=SYMBOL):
    """Run label_row + flatten + reconcile with no PDF text, like a page from rows_of."""
    rows = []
    for f in facts:
        raw = {**f, "heading": heading, "company": company, "symbol": symbol}
        labels = L.label_row(raw, parts or {}, "fy")
        rows.append({**raw, **deck_store.flatten(labels["labels"])})
    evidence.reconcile(rows, [], "2026-08-01T18:00:00", "fy", heading=heading,
                       parts=parts or {}, company=company, symbol=symbol)
    return rows


def _scope(rows):
    return [(r["metric"], r["scope_value"], r["scope_rule"], r["scope_reason"]) for r in rows]


def _company_rows(rows):
    return [r for r in rows if r["scope_value"] == "company" and r["scope_rule"] == "statement_company"
            and r["scope_status"] == "settled"]


def _all_unsettled(rows):
    assert all(r["scope_value"] != "company" for r in rows), _scope(rows)
    assert all(r["scope_value"] is None or r["scope_value"] in (
        "segment", "geography", "product", "subsidiary", "plant", "channel", "unknown") for r in rows), _scope(rows)


def _reason_has(rows, word):
    text = " ".join(str(r.get("scope_reason") or "") for r in rows).casefold()
    assert word.casefold() in text, [(r["metric"], r["scope_reason"]) for r in rows]


# --------------------------------------------------------------------------- positives: P&L

@pytest.mark.parametrize("heading", [
    "Consolidated Profit & Loss",
    "Consolidated Profit and Loss Statement",
    "Consolidated Statement of Profit and Loss",
    "Consolidated Income Statement",
    "Consolidated Financial Results",
    "Consolidated Summary Financials",
    "Standalone P&L",
    "Standalone Profit and Loss Statement",
    "Consolidated Financial Statements",
    "Historical Consolidated Income Statement (IndAS)",
    "Consolidated Statement of Profit and Loss (Ind AS)",
    "Standalone Profit & Loss Statement (IndAS)",
])
def test_explicit_whole_company_pnl_statement_settles_company(heading):
    rows = _labelled(heading, [
        _fact(1, "Revenue from Operations", "1,749"),
        _fact(1, "EBITDA", "171"),
        _fact(1, "Profit After Tax", "99"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)
    assert all(r["scope_rule"] == "statement_company" and r["scope_status"] == "settled" for r in rows)


def test_explicit_statement_in_table_heading_settles_company():
    rows = _labelled("Q1 FY27 Results", [
        _fact(1, "Revenue from Operations", "500", region="Consolidated Profit & Loss Statement table"),
        _fact(1, "Total Income", "520", region="Consolidated Profit & Loss Statement table"),
        _fact(1, "Profit Before Tax", "60", region="Consolidated Profit & Loss Statement table"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


def test_standalone_total_income_and_net_profit_settle_company():
    rows = _labelled("Standalone Profit & Loss Statement", [
        _fact(1, "Total Income", "833.77"),
        _fact(1, "Net Profit", "27.29"),
    ])
    assert [r["scope_value"] for r in rows] == ["company", "company"]


def test_bank_pnl_interest_income_and_profit_lines_settle_company():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Interest Income", "1,299", unit="INR Crore"),
        _fact(1, "Profit Before Tax", "311", unit="INR Crore"),
        _fact(1, "Net Profit after Tax", "235", unit="INR Crore"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


def test_passed_row_with_company_entity_name_upgrades_on_proven_statement():
    rows = _labelled("Consolidated Profit and Loss Statement Reported Financials", [
        _fact(1, "Revenue from Operations", "1,749", entity="Piramal Pharma Limited"),
        _fact(1, "Total Income", "1,787", entity="Piramal Pharma Limited"),
        _fact(1, "EBITDA", "171", entity="Piramal Pharma Limited"),
        _fact(1, "Net Profit after Tax", "99", entity="Piramal Pharma Limited"),
    ], company="Piramal Pharma Limited", symbol="PPLPHARMA")
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)
    assert all(r["scope_rule"] == "statement_company" for r in rows)


def test_rows_of_end_to_end_settles_explicit_statement(tmp_path):
    got = run(tmp_path, [("Consolidated Profit & Loss Statement", "Revenue 100 EBITDA 20 PAT 12")], [
        row(1, "Revenue from Operations", "100"),
        row(1, "EBITDA", "20"),
        row(1, "PAT", "12"),
    ])
    for key in [("Revenue from Operations", "100", ""), ("EBITDA", "20", ""), ("PAT", "12", "")]:
        f = got[key]
        assert (f["scope_value"], f["scope_rule"], f["scope_status"]) == (
            "company", "statement_company", "settled"), (key, f["scope_value"], f["scope_rule"], f["scope_reason"])


# --------------------------------------------------------------------------- positives: balance sheet & cash flow (23 Dec)

def test_consolidated_balance_sheet_settles_company_with_balance_sheet_core_lines():
    rows = _labelled("Consolidated Balance Sheet", [
        _fact(1, "Total Assets", "2,450"),
        _fact(1, "Total Equity and Liabilities", "2,450"),
        _fact(1, "Inventories", "310"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)
    assert all(r["scope_rule"] == "statement_company" for r in rows)


def test_standalone_balance_sheet_ind_as_settles_company():
    rows = _labelled("Standalone Balance Sheet (Ind AS)", [
        _fact(1, "Total Shareholders' Funds", "900"),
        _fact(1, "Total Assets", "1,500"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


def test_consolidated_cash_flow_statement_settles_company():
    rows = _labelled("Consolidated Cash Flow Statement", [
        _fact(1, "Net Cash from Operating Activities", "420"),
        _fact(1, "Cash and Cash Equivalents at End of Year", "88"),
        _fact(1, "Purchase of Fixed Assets", "120"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


def test_balance_sheet_title_without_balance_sheet_core_line_is_not_proven():
    rows = _labelled("Consolidated Balance Sheet", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "PAT", "45"),
    ])
    _all_unsettled(rows)


def test_cash_flow_title_without_cash_flow_core_line_is_not_proven():
    rows = _labelled("Consolidated Cash Flow Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "PAT", "45"),
    ])
    _all_unsettled(rows)


# --------------------------------------------------------------------------- review table rows (each invented slide)

@pytest.mark.parametrize("table", ["Acme Cement Limited", "Acme Cement", "Zenith Foods"])
def test_review_row1_subsidiary_under_group_title_table_does_not_settle(table):
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500", region=table),
        _fact(1, "EBITDA", "80", region=table),
        _fact(1, "PAT", "45", region=table),
    ])
    _all_unsettled(rows)
    _reason_has(rows, "cement" if "Cement" in table else "zenith")


def test_row1_twin_issuer_name_as_table_heading_settles():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500", region="Acme Industries Limited"),
        _fact(1, "EBITDA", "80", region="Acme Industries Limited"),
        _fact(1, "PAT", "45", region="Acme Industries Limited"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


@pytest.mark.parametrize("heading", [
    "Zenith Foods - Standalone Profit & Loss Statement",
    "Zenith Foods Limited - Standalone Profit & Loss Statement",
    "Standalone Profit and Loss Statement of Zenith Foods Limited",
])
def test_review_row2_subsidiary_own_pnl_title_does_not_settle(heading):
    rows = _labelled(heading, [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
    ])
    _all_unsettled(rows)
    _reason_has(rows, "zenith")


def test_row2_twin_issuer_own_pnl_title_settles():
    rows = _labelled("Acme Industries - Standalone Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


def test_review_row3_issuer_heading_subsidiary_table_does_not_settle():
    rows = _labelled("Acme Industries", [
        _fact(1, "Revenue from Operations", "500", region="Zenith Standalone P&L"),
        _fact(1, "EBITDA", "80", region="Zenith Standalone P&L"),
        _fact(1, "PAT", "45", region="Zenith Standalone P&L"),
    ])
    _all_unsettled(rows)
    _reason_has(rows, "zenith")


def test_row3_twin_issuer_heading_and_clean_table_settles():
    rows = _labelled("Acme Industries", [
        _fact(1, "Revenue from Operations", "500", region="Standalone P&L"),
        _fact(1, "EBITDA", "80", region="Standalone P&L"),
        _fact(1, "PAT", "45", region="Standalone P&L"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


def test_review_row4_side_by_side_issuer_and_subsidiary_tables():
    rows = _labelled("Consolidated Financial Results", [
        _fact(1, "Revenue from Operations", "500", region="Acme Industries"),
        _fact(1, "EBITDA", "80", region="Acme Industries"),
        _fact(1, "PAT", "45", region="Acme Industries"),
        _fact(1, "Revenue from Operations", "200", region="Zenith Foods", entity="Zenith Foods Limited"),
        _fact(1, "EBITDA", "30", region="Zenith Foods", entity="Zenith Foods Limited"),
        _fact(1, "PAT", "15", region="Zenith Foods", entity="Zenith Foods Limited"),
    ])
    acme = [r for r in rows if r["region"] == "Acme Industries"]
    zenith = [r for r in rows if r["region"] == "Zenith Foods"]
    assert all(r["scope_value"] == "company" for r in acme), _scope(acme)
    _all_unsettled(zenith)
    _reason_has(zenith, "zenith")


@pytest.mark.parametrize("heading,table", [
    ("Europe: Consolidated Profit & Loss", ""),
    ("Europe: Consolidated Profit & Loss", "Europe"),
    ("India Business Consolidated P&L", ""),
    ("Consolidated Profit & Loss Statement", "Europe"),
    ("Consolidated Profit & Loss Statement", "US Operations"),
])
def test_review_row5_geography_or_business_table_does_not_settle(heading, table):
    rows = _labelled(heading, [
        _fact(1, "Revenue from Operations", "500", region=table),
        _fact(1, "EBITDA", "80", region=table),
        _fact(1, "PAT", "45", region=table),
    ])
    _all_unsettled(rows)
    _reason_has(rows, "europe" if "Europe" in heading + table else
                "india" if "India" in heading else "us" if "US" in table else "business")


def test_row5_twin_clean_statement_settles():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500", region="Acme Industries"),
        _fact(1, "EBITDA", "80", region="Acme Industries"),
        _fact(1, "PAT", "45", region="Acme Industries"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


def test_review_row6_excluding_zenith_in_title_does_not_settle():
    rows = _labelled("Consolidated Profit & Loss (excluding Zenith)", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
    ])
    _all_unsettled(rows)
    _reason_has(rows, "excluding")


def test_review_row6_excluding_zenith_in_qualifier_blocks_row_and_names_word():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Total Income", "520"),
        _fact(1, "PAT", "45"),
        _fact(1, "Revenue from Operations", "500", qualifiers="excluding Zenith"),
    ])
    _all_unsettled(rows)
    _reason_has(rows, "zenith")


def test_review_row6_excluding_zenith_in_metric_is_not_proven():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "PAT", "45"),
        _fact(1, "EBITDA excluding Zenith", "80", entity="Acme Industries Limited"),
    ])
    clean = [r for r in rows if "excluding" not in r["metric"]]
    bad = [r for r in rows if "excluding" in r["metric"]]
    assert all(r["scope_value"] == "company" for r in clean), _scope(clean)
    _all_unsettled(bad)
    _reason_has(bad, "zenith")


@pytest.mark.parametrize("heading,table,qualifier,word", [
    ("Pro Forma Consolidated P&L", "", "", "pro"),
    ("Consolidated P&L Statement", "Proforma merged", "", "merged"),
    ("Consolidated P&L Statement", "", "pro forma", "forma"),
])
def test_review_row7_pro_forma_does_not_settle(heading, table, qualifier, word):
    facts = [
        _fact(1, "Revenue from Operations", "500", region=table, qualifiers=qualifier),
        _fact(1, "EBITDA", "80", region=table, qualifiers=qualifier),
        _fact(1, "PAT", "45", region=table, qualifiers=qualifier),
    ]
    rows = _labelled(heading, facts)
    _all_unsettled(rows)
    _reason_has(rows, word)


def test_review_row8_division_named_like_the_company_does_not_settle():
    for heading, table in [("Acme Retail Consolidated P&L", "Acme Retail"),
                           ("Acme Foods - Consolidated P&L", "Acme Foods")]:
        rows = _labelled(heading, [
            _fact(1, "Revenue from Operations", "500", region=table),
            _fact(1, "EBITDA", "80", region=table),
            _fact(1, "PAT", "45", region=table),
        ], company="Acme Limited", symbol="ACME")
        _all_unsettled(rows)
        _reason_has(rows, "retail" if "Retail" in heading else "foods")


def test_row8_twin_issuer_short_name_settles():
    rows = _labelled("Acme Consolidated P&L", [
        _fact(1, "Revenue from Operations", "500", region="Acme Limited"),
        _fact(1, "EBITDA", "80", region="Acme Limited"),
        _fact(1, "PAT", "45", region="Acme Limited"),
    ], company="Acme Limited", symbol="ACME")
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


@pytest.mark.parametrize("heading,word", [
    ("Cement Business: Standalone Financial Results", "cement"),
    ("Hospital Consolidated P&L - Mature Hospitals", "hospital"),
    ("Acme Finance (NBFC arm) Standalone P&L", "arm"),
])
def test_review_row9_business_subset_arm_titles_do_not_settle(heading, word):
    rows = _labelled(heading, [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
    ], company="Acme Limited", symbol="ACME")
    _all_unsettled(rows)
    _reason_has(rows, word)


def test_review_row10_segment_metric_rows_do_not_settle_company():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
        _fact(1, "Cement revenue", "100", entity="Acme Industries Limited"),
        _fact(1, "Paints revenue", "50", entity="Acme Industries Limited"),
        _fact(1, "Revenue - Cement", "80", entity="Acme Industries Limited"),
    ])
    by_metric = {r["metric"]: r for r in rows}
    for metric in ("Revenue from Operations", "EBITDA", "PAT"):
        assert by_metric[metric]["scope_value"] == "company", _scope([by_metric[metric]])
    for metric in ("Cement revenue", "Paints revenue", "Revenue - Cement"):
        r = by_metric[metric]
        assert r["scope_value"] != "company", (metric, r["scope_value"], r["scope_rule"])


# --------------------------------------------------------------------------- other negatives and scope rules

NEGATIVE_TRAPS = [
    ("Consolidated Segment Results", "Consolidated Segment Results table"),
    ("Subsidiary P&L", "Subsidiary profit and loss table"),
    ("Consolidated Geography Breakdown", "Consolidated Geography Breakdown table"),
    ("Brand Revenue Table", "Brand Revenue Table"),
    ("Plant-wise EBITDA", "Plant-wise EBITDA table"),
    ("Consolidated Joint Venture P&L", "Joint Venture / Associate P&L table"),
    ("Domestic vs International P&L", "Consolidated Domestic vs International P&L"),
    ("Standalone Division Results", "Standalone Division Results table"),
    ("Consolidated P&L - Business Units", "Business Unit breakdown table"),
    ("Consolidated P&L by Channel", "Channel-wise P&L table"),
    ("Consolidated P&L - Regional Performance", "Regional Performance table"),
    ("Standalone Profit and Loss - Products", "Product-wise Profit & Loss table"),
    ("Consolidated Profit & Loss - Associates", "Associates and Joint Ventures P&L"),
    ("Consolidated Financial Overview", "Consolidated Financial Overview table"),
    ("Consolidated Results", "Consolidated Results summary"),
    ("Profit & Loss Statement", "Profit & Loss Statement table"),  # no explicit basis
    ("Consolidated P&L - Segment Split", "Segment split table"),
    ("Consolidated P&L - Brand Performance", "Brand performance table"),
    ("Consolidated P&L - Unit-wise", "Unit-wise table"),
    ("Consolidated P&L - JV Share", "JV share table"),
    ("Key Performance Indicators - Standalone", "KPI table"),
    ("Standalone KPI Dashboard", "KPI table"),
]


@pytest.mark.parametrize("heading,region", NEGATIVE_TRAPS)
def test_negative_traps_never_settle_whole_company_scope(heading, region):
    rows = _labelled(heading, [
        _fact(1, "Revenue from Operations", "500", region=region),
        _fact(1, "Total Income", "520", region=region),
        _fact(1, "EBITDA", "80", region=region),
        _fact(1, "Profit Before Tax", "60", region=region),
        _fact(1, "PAT", "45", region=region),
    ])
    _all_unsettled(rows)


def test_balance_sheet_and_cash_flow_with_leftover_names_do_not_settle():
    for heading, metric_lines, word in [
        ("Consolidated Balance Sheet - Zenith Foods", [("Total Assets", "500"), ("Total Equity", "500")], "zenith"),
        ("Consolidated Cash Flow Statement - Europe", [("Net Cash from Operating Activities", "100"),
                                                        ("Cash and Cash Equivalents at End of Year", "40")], "europe"),
    ]:
        rows = _labelled(heading, [_fact(1, m, a) for m, a in metric_lines])
        _all_unsettled(rows)
        _reason_has(rows, word)


def test_missing_profit_total_line_is_not_proven():
    rows = _labelled("Consolidated Profit & Loss", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA Margin", "18%", unit="%"),
    ])
    _all_unsettled(rows)


def test_only_revenue_line_is_not_proven():
    rows = _labelled("Consolidated Profit & Loss Statement", [_fact(1, "Revenue from Operations", "500")])
    _all_unsettled(rows)


def test_missing_top_line_total_is_not_proven():
    rows = _labelled("Consolidated Profit & Loss Statement", [_fact(1, "PAT", "45"), _fact(1, "EBITDA", "80")])
    _all_unsettled(rows)


def test_margin_and_growth_figures_do_not_prove_core_lines():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "Revenue growth", "18%", unit="%"),
        _fact(1, "EBITDA growth", "20%", unit="%"),
        _fact(1, "PAT growth", "25%", unit="%"),
    ])
    _all_unsettled(rows)


def test_part_indicator_in_row_scope_vetoes_otherwise_valid_statement():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "PAT", "45"),
        _fact(1, "Revenue", "120", entity="India", series="Geography"),
    ])
    _all_unsettled(rows)


def test_metric_named_part_vetoes_otherwise_valid_statement():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "PAT", "45"),
        _fact(1, "Segment revenue: Zinc", "100"),
    ])
    _all_unsettled(rows)


def test_learned_part_entity_vetoes_otherwise_valid_statement():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "PAT", "45"),
        _fact(1, "Revenue", "120", entity="Kitchen Storage"),
    ], parts={"kitchen storage": "unknown"})
    _all_unsettled(rows)


def test_subsidiary_entity_vetoes_otherwise_valid_statement():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "PAT", "45"),
        _fact(1, "Revenue", "120", entity="Acme Motors Technology Limited", series="Subsidiary"),
    ])
    _all_unsettled(rows)


def test_series_leftover_word_blocks_that_row_and_names_it():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "PAT", "45"),
        _fact(1, "Revenue", "120", entity="Acme Industries Limited", series="Aerospace"),
        _fact(1, "EBITDA", "80", entity="Acme Industries Limited", series="Standalone"),
    ])
    by_series = {r["series"]: r for r in rows if r["series"]}
    assert by_series["Standalone"]["scope_value"] == "company", _scope([by_series["Standalone"]])
    assert by_series["Aerospace"]["scope_value"] != "company"
    _reason_has([by_series["Aerospace"]], "aerospace")


def test_proof_stands_on_same_table_for_title_and_core_lines():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500", region="Financial results"),
        _fact(1, "PAT", "45", region="Financial results"),
        _fact(1, "Revenue from Operations", "100", region="Standalone P&L"),
    ])
    main = [r for r in rows if r["region"] == "Financial results"]
    other = [r for r in rows if r["region"] == "Standalone P&L"]
    assert all(r["scope_value"] == "company" for r in main), _scope(main)
    assert all(r["scope_value"] != "company" for r in other), _scope(other)
    # adding that table's own core profit line proves it on its own table
    rows2 = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "100", region="Standalone P&L"),
        _fact(1, "PAT", "20", region="Standalone P&L"),
    ])
    assert all(r["scope_value"] == "company" for r in rows2), _scope(rows2)


def test_mixed_company_and_segment_page_settles_only_company_table():
    rows = _labelled("Q4 FY25 Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue", "200", region="Financial results"),
        _fact(1, "PAT", "50", region="Financial results"),
        _fact(1, "Revenue", "500", region="Segment results", series="Aerospace"),
    ])
    company_table = [r for r in rows if r["region"] == "Financial results"]
    segment_row = [r for r in rows if r["region"] == "Segment results"]
    assert all(r["scope_value"] == "company" for r in company_table), _scope(company_table)
    assert segment_row[0]["scope_value"] != "company", _scope(segment_row)
    assert segment_row[0]["scope_value"] == "segment" or segment_row[0]["hint_scope_value"] in (None, "segment", "company")


def test_other_table_on_slide_does_not_demote_company_table():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500", region="Consolidated Profit & Loss Statement table"),
        _fact(1, "PAT", "45", region="Consolidated Profit & Loss Statement table"),
        _fact(1, "EBITDA", "80", region="Segment performance table"),
    ])
    main = [r for r in rows if r["region"].startswith("Consolidated")]
    other = [r for r in rows if r["region"].startswith("Segment")]
    assert all(r["scope_value"] == "company" for r in main), _scope(main)
    assert all(r["scope_value"] != "company" for r in other), _scope(other)


def test_rows_of_end_to_end_highlights_never_settles(tmp_path):
    got = run(tmp_path, [("Consolidated Financial Highlights", "Revenue 100 PAT 12")], [
        row(1, "Revenue from Operations", "100"),
        row(1, "PAT", "12"),
    ])
    for f in got.values():
        assert f["scope_value"] is None
    assert any("Highlights" in (f["scope_reason"] or "") for f in got.values())


def test_rows_of_end_to_end_balance_sheet_settles(tmp_path):
    got = run(tmp_path, [("Consolidated Balance Sheet", "Total Assets 500 Total Equity 500")], [
        row(1, "Total Assets", "500", region="Balance Sheet table"),
        row(1, "Total Equity", "500", region="Balance Sheet table"),
    ])
    assert all(f["scope_value"] == "company" for f in got.values()), got


def test_rows_of_end_to_end_segment_table_never_settles(tmp_path):
    got = run(tmp_path, [("Consolidated Segment Results", "Revenue 100 PAT 12")], [
        row(1, "Revenue from Operations", "100", entity="Industrials"),
        row(1, "PAT", "12", entity="Industrials"),
    ])
    for f in got.values():
        assert f["scope_value"] != "company"


def test_proven_statement_leaves_part_rows_and_footnote_fragments_unsettled():
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "PAT", "45"),
        _fact(1, "-Chemical", "300"),
        _fact(1, "Ltd amounting to", "2.7"),
        _fact(1, "Capital Markets (Broking, Distribution & IB)", "100"),
        _fact(1, "Asset and Wealth Management", "80"),
        _fact(1, "Housing Finance", "20"),
    ], parts={"chemical": "segment"})
    by_metric = {r["metric"]: r for r in rows}
    for metric in ("Revenue from Operations", "PAT"):
        assert by_metric[metric]["scope_value"] == "company"
        assert by_metric[metric]["scope_rule"] == "statement_company"
    for metric in ("-Chemical", "Ltd amounting to", "Capital Markets (Broking, Distribution & IB)",
                   "Asset and Wealth Management", "Housing Finance"):
        r = by_metric[metric]
        assert r["scope_value"] is None, (metric, r["scope_value"], r["scope_rule"])
        assert r["hint_scope_value"] == "company" and r["scope_reason"] == L.PROBABLY_COMPANY


def test_proven_statement_leaves_repeated_title_and_footnote_rows_unsettled():
    rows = _labelled("Consolidated Financial Results", [
        _fact(1, "Total Revenue", "500"),
        _fact(1, "Profit Before Tax", "60"),
        _fact(1, "Q2 & H1 FY25 Consolidated Profit & Loss Statement", "6.4", unit="%"),
        _fact(1, "Crore of provision written back", "120"),
        _fact(1, "Adjusted for", "50"),
    ])
    by_metric = {r["metric"]: r for r in rows}
    assert by_metric["Total Revenue"]["scope_rule"] == "statement_company"
    assert by_metric["Profit Before Tax"]["scope_rule"] == "statement_company"
    for metric in ("Q2 & H1 FY25 Consolidated Profit & Loss Statement", "Crore of provision written back",
                   "Adjusted for"):
        r = by_metric[metric]
        assert r["scope_value"] is None, (metric, r["scope_value"], r["scope_rule"])
        assert r["scope_reason"] == L.PROBABLY_COMPANY


def test_proof_helper_reports_reasons():
    rows = [
        {"metric": "Revenue from Operations", "amount": "500", "unit": "Rs crore", "region": "", "check_result": "passed"},
        {"metric": "PAT", "amount": "45", "unit": "Rs crore", "region": "", "check_result": "passed"},
    ]
    good = L.whole_company_statement_proof(rows, "Consolidated Profit & Loss Statement")
    assert good["ok"] and good["title"] and good["core"] and good["part_free"] and not good["leftover"]["slide title"]
    bad = L.whole_company_statement_proof(rows, "Consolidated Financial Highlights")
    assert not bad["ok"] and not bad["title"] and bad["core"] and bad["part_free"]
    assert bad["leftover"]["slide title"] == ["Highlights"]
    parts = L.whole_company_statement_proof(rows, "Consolidated Profit & Loss Statement", parts={"steel": "segment"})
    assert parts["ok"]
    rows2 = rows + [{"metric": "Revenue", "amount": "10", "entity": "Steel", "unit": "Rs crore", "check_result": "passed"}]
    assert not L.whole_company_statement_proof(rows2, "Consolidated Profit & Loss Statement", parts={"steel": "segment"})["ok"]
    bs = L.whole_company_statement_proof(
        [{"metric": "Total Assets", "amount": "500", "unit": "Rs crore", "region": "", "check_result": "passed"}],
        "Consolidated Balance Sheet")
    assert bs["ok"] and bs["bs"] == ["Total Assets"]


# --------------------------------------------------------------------------- rule 1: no silent removals; ignored is layout only

@pytest.mark.parametrize("region,word", [
    ("Right table, Zenith Foods", "zenith"),
    ("Right table, JV", "jv"),
    ("Right table, Europe", "europe"),
    ("Right table, column Cement", "cement"),
    ("Right table, ex-Zenith", "zenith"),
    ("Right table, pro forma", "forma"),
    ("Right table, column FY25 pro", "pro"),
])
def test_rule1_unknown_or_scope_word_after_table_marker_blocks(region, word):
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500", region=region),
        _fact(1, "EBITDA", "80", region=region),
        _fact(1, "PAT", "45", region=region),
    ])
    _all_unsettled(rows)
    _reason_has(rows, word)


@pytest.mark.parametrize("region", [
    "Right table",
    "Right table, column FY25",
    "Right table, row 1",
    "Consolidated Profit & Loss Statement table, Expenses section, row Employee benefits, column For the year ended 31st March 2024",
])
def test_rule1_layout_markers_in_region_tail_are_ignored_and_clean_table_settles(region):
    facts = [
        _fact(1, "Revenue from Operations", "500", region=region),
        _fact(1, "EBITDA", "80", region=region),
        _fact(1, "PAT", "45", region=region),
    ]
    rows = _labelled("Consolidated Profit & Loss Statement", facts)
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)
    proof = L.whole_company_statement_proof(facts, "Consolidated Profit & Loss Statement", table_heading=region)
    assert proof["ok"], proof
    assert set(proof["ignored"]) <= L._IGNORED_LAYOUT_WORDS
    for word in ("zenith", "cement", "fy25", "2024"):
        assert word not in proof["ignored"]


@pytest.mark.parametrize("word", ["Zenith", "उत्तर"])
@pytest.mark.parametrize("place", ["title", "sub-title", "table", "column"])
def test_rule1_unknown_word_in_title_subtitle_table_or_column_blocks_whole_table(word, place):
    heading = "Consolidated Profit & Loss Statement"
    region = ""
    if place == "title":
        heading = f"{heading} {word}"
    elif place == "sub-title":
        heading = f"{heading}\n{word}"
    elif place == "table":
        region = f"Consolidated Profit & Loss Statement {word} table"
    else:
        region = f"Consolidated Profit & Loss Statement table, column {word}"
    rows = _labelled(heading, [
        _fact(1, "Revenue from Operations", "500", region=region),
        _fact(1, "EBITDA", "80", region=region),
        _fact(1, "PAT", "45", region=region),
    ])
    _all_unsettled(rows)
    _reason_has(rows, word)
    if place == "column":
        proof = L.whole_company_statement_proof([
            _fact(1, "Revenue from Operations", "500", region=region),
            _fact(1, "EBITDA", "80", region=region),
            _fact(1, "PAT", "45", region=region),
        ], heading, table_heading=region)
        assert not proof["ok"] and word.casefold() not in proof["ignored"]


@pytest.mark.parametrize("word", ["Zenith", "उत्तर"])
@pytest.mark.parametrize("field", ["metric", "series", "qualifiers"])
def test_rule1_unknown_word_in_row_series_or_qualifiers_blocks_that_row(word, field):
    if field == "metric":
        bad = _fact(1, f"Depreciation {word}", "10")
    elif field == "series":
        bad = _fact(1, "Other income", "10", entity=COMPANY, series=word)
    else:
        bad = _fact(1, "Other income", "10", entity=COMPANY, qualifiers=word)
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
        bad,
    ])
    good = [r for r in rows if r["metric"] in ("Revenue from Operations", "EBITDA", "PAT")]
    assert all(r["scope_value"] == "company" for r in good), _scope(good)
    bad_rows = [r for r in rows if r["metric"] in ("Depreciation " + word, "Other income")]
    assert len(bad_rows) == 1
    _all_unsettled(bad_rows)
    _reason_has(bad_rows, word)


@pytest.mark.parametrize("label", ["Total expenses (B)", "(b) Purchase of stock-in-trade",
                                   "PAT (A = B + C)", "Operating profit (a-b)"])
def test_rule1_formula_notation_in_account_label_is_checked_and_allowed(label):
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
        _fact(1, label, "25"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


@pytest.mark.parametrize("place", ["title", "subtitle", "column", "series", "qualifiers"])
def test_rule1_formula_marker_outside_account_label_is_not_silently_ignored(place):
    heading = "Consolidated Profit & Loss Statement"
    region, extra = "", {}
    if place == "title":
        heading += " (A)"
    elif place == "subtitle":
        heading += "\n(A)"
    elif place == "column":
        region = "Consolidated Profit & Loss Statement table, column (A)"
    elif place == "series":
        extra["series"] = "(A)"
    else:
        extra["qualifiers"] = "(A)"
    rows = _labelled(heading, [
        _fact(1, "Revenue from Operations", "500", region=region, **extra),
        _fact(1, "EBITDA", "80", region=region, **extra),
        _fact(1, "PAT", "45", region=region, **extra),
    ])
    _all_unsettled(rows)


# --------------------------------------------------------------------------- rule 2: whole-line known account labels

@pytest.mark.parametrize("bad_label,word,names_word", [
    ("Cement depreciation", "cement", True),
    ("Zenith staff cost", "zenith", True),
    ("CementRevenue", "cementrevenue", False),
    ("RevenueCement", "revenuecement", False),
    ("CementEBITDA", "cementebitda", False),
    ("PATEurope", "pateurope", False),
    ("Zenith Revenue", "zenith", True),
    ("Revenue Zenith", "zenith", True),
])
def test_rule2_line_must_match_known_account_label_as_a_whole(bad_label, word, names_word):
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
        _fact(1, bad_label, "25"),
    ])
    good = [r for r in rows if r["metric"] not in (bad_label,)]
    assert all(r["scope_value"] == "company" for r in good), _scope(good)
    bad_rows = [r for r in rows if r["metric"] == bad_label]
    _all_unsettled(bad_rows)
    if names_word:
        _reason_has(bad_rows, word)


def test_rule2_unknown_label_line_blocks_neutral_highlights_table():
    rows = _labelled("Consolidated Financial Highlights", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
        _fact(1, "Cement depreciation", "25"),
    ])
    _all_unsettled(rows)


# --------------------------------------------------------------------------- rule 3: neutral Highlights/Performance

@pytest.mark.parametrize("heading", [
    "Consolidated Financial Highlights",
    "Standalone Financial Performance",
    "Consolidated Financial Performance Highlights",
    "Q4 FY26 Consolidated Financials Performance",
])
@pytest.mark.parametrize("profit_label", ["EBITDA", "Operating EBITDA", "Operating Profit"])
def test_rule3_neutral_highlights_and_performance_settle_valid_core_table(heading, profit_label):
    rows = _labelled(heading, [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, profit_label, "80"),
        _fact(1, "Profit After Tax", "45"),
    ])
    assert all(r["scope_value"] == "company" and r["scope_rule"] == "statement_company"
               and r["scope_status"] == "settled" for r in rows), _scope(rows)


def test_rule3_table_heading_basis_and_neutral_words_pass_without_title_basis():
    rows = _labelled("Q4 FY26 Performance Highlights", [
        _fact(1, "Revenue from Operations", "500", region="Consolidated table"),
        _fact(1, "EBITDA", "80", region="Consolidated table"),
        _fact(1, "PAT", "45", region="Consolidated table"),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


def test_rule3_no_explicit_basis_blocks_highlights_and_performance():
    for heading in ("Financial Highlights", "Financial Performance", "Financial Performance Highlights"):
        rows = _labelled(heading, [
            _fact(1, "Revenue from Operations", "500"),
            _fact(1, "EBITDA", "80"),
            _fact(1, "PAT", "45"),
        ])
        _all_unsettled(rows)


@pytest.mark.parametrize("facts", [
    [_fact(1, "Revenue from Operations", "500"), _fact(1, "PAT", "45")],
    [_fact(1, "Revenue from Operations", "500"), _fact(1, "EBITDA", "80")],
    [_fact(1, "EBITDA", "80"), _fact(1, "PAT", "45")],
    [_fact(1, "Revenue from Operations", "500"), _fact(1, "EBITDA Margin", "15%", unit="%"),
     _fact(1, "PAT growth", "20%", unit="%")],
], ids=["missing-ebitda", "missing-pat", "missing-revenue", "margins-growth-only"])
def test_rule3_matching_core_rows_are_required(facts):
    rows = _labelled("Consolidated Financial Highlights", facts)
    _all_unsettled(rows)


@pytest.mark.parametrize("bad_fact", [
    _fact(1, "Other income", "5", entity="Zenith Foods Limited"),
    _fact(1, "Other income", "5", series="Europe"),
    _fact(1, "Other income", "5", qualifiers="Cement segment"),
    _fact(1, "Other income", "5", qualifiers="excluding Zenith"),
], ids=["second-entity", "series-part", "qualifier-part", "excluding-name"])
def test_rule3_one_issuer_and_part_free_required(bad_fact):
    rows = _labelled("Consolidated Financial Highlights", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
        bad_fact,
    ])
    _all_unsettled(rows)


def test_rule3_all_labels_known_required():
    rows = _labelled("Consolidated Financial Highlights", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
        _fact(1, "Zenith staff cost", "25"),
    ])
    _all_unsettled(rows)


@pytest.mark.parametrize("bad_fact", [
    _fact(1, "Other income", "5", evidence="Value above bar, x-axis label FY25"),
    _fact(1, "Other income", "5", qualifiers="value above bar; arrow badge"),
    _fact(1, "Other income", "5", evidence="chart panel"),
], ids=["bar-evidence", "bar-arrow-qualifier", "chart-evidence"])
def test_rule3_chart_or_banner_evidence_blocks_neutral_rule(bad_fact):
    rows = _labelled("Consolidated Financial Highlights", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
        bad_fact,
    ])
    _all_unsettled(rows)
    proof = L.whole_company_statement_proof([
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
        bad_fact,
    ], "Consolidated Financial Highlights")
    assert proof["table_evidence"] is False and not proof["ok"]


def test_rule3_chart_or_banner_heading_blocks_neutral_rule():
    for heading in ("Consolidated Financial Highlights chart", "Consolidated Financial Performance banner"):
        rows = _labelled(heading, [
            _fact(1, "Revenue from Operations", "500"),
            _fact(1, "EBITDA", "80"),
            _fact(1, "PAT", "45"),
        ])
        _all_unsettled(rows)


def test_rule3_page_text_chart_structure_blocks_and_table_structure_passes():
    facts = [
        _fact(1, "Revenue from Operations", "100"),
        _fact(1, "EBITDA", "20"),
        _fact(1, "PAT", "12"),
    ]
    chart_text = (
        "Consolidated Financial Highlights\n"
        "Revenue from Operations\n100\nFY24\nFY25\n"
        "EBITDA\n20\nFY24\nFY25\n"
        "PAT\n12\nFY24\nFY25\n"
    )
    bad = L.whole_company_statement_proof(facts, "Consolidated Financial Highlights", page_text=chart_text)
    assert not bad["ok"] and bad["table_evidence"] is False
    table_text = "Consolidated Financial Highlights\nRevenue from Operations 100\nEBITDA 20\nPAT 12\n"
    good = L.whole_company_statement_proof(facts, "Consolidated Financial Highlights", page_text=table_text)
    assert good["ok"] and good["table_evidence"] is True
    small_table = (
        "Consolidated Financial Highlights\n"
        "Revenue from Operations FY24 100 FY25 110\n"
        "EBITDA FY24 20 FY25 22\n"
        "PAT FY24 12 FY25 13\n"
    )
    small = L.whole_company_statement_proof(facts, "Consolidated Financial Highlights", page_text=small_table)
    assert small["ok"] and small["table_evidence"] is True


def test_rule3_extra_non_neutral_title_word_still_blocks():
    rows = _labelled("Consolidated Management Financial Highlights", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT", "45"),
    ])
    _all_unsettled(rows)
    _reason_has(rows, "management")


# --------------------------------------------------------------------------- fix4: exact dates
_MONTH_ABBREVIATIONS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "sept",
                        "oct", "nov", "dec")


def _core_facts():
    return [_fact(1, "Revenue from Operations", "500"), _fact(1, "EBITDA", "80"),
            _fact(1, "PAT", "45")]


@pytest.mark.parametrize("abbr", _MONTH_ABBREVIATIONS)
def test_fix4_month_abbreviation_with_random_letter_endings_is_unknown(abbr):
    suffix = "".join(random.Random(f"fix4-{abbr}").choices(string.ascii_lowercase, k=3))
    word = abbr + suffix
    rows = _labelled(f"Consolidated Profit & Loss Statement {word}", _core_facts())
    _all_unsettled(rows)
    _reason_has(rows, word)
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500", region=f"Right table, {word}"),
        _fact(1, "EBITDA", "80", region=f"Right table, {word}"),
        _fact(1, "PAT", "45", region=f"Right table, {word}"),
    ])
    _all_unsettled(rows)
    _reason_has(rows, word)
    rows = _labelled("Consolidated Profit & Loss Statement",
                     _core_facts() + [_fact(1, f"{word} depreciation", "10")])
    bad = [r for r in rows if r["metric"] == f"{word} depreciation"]
    clean = [r for r in rows if r["metric"] != f"{word} depreciation"]
    assert all(r["scope_value"] == "company" for r in clean), _scope(clean)
    _all_unsettled(bad)
    _reason_has(bad, word)


@pytest.mark.parametrize("word", [
    "Novartis2024", "Decor25", "Mayur25", "Junior25", "Novelis25", "Seplast24", "Apricot24",
    "H2O", "3M",
])
def test_fix4_brand_like_month_or_period_words_are_not_proved(word):
    rows = _labelled(f"Consolidated Profit & Loss Statement {word}", _core_facts())
    _all_unsettled(rows)
    _reason_has(rows, word)
    rows = _labelled("Consolidated Profit & Loss Statement", [
        _fact(1, "Revenue from Operations", "500", region=f"Right table, {word}"),
        _fact(1, "EBITDA", "80", region=f"Right table, {word}"),
        _fact(1, "PAT", "45", region=f"Right table, {word}"),
    ])
    _all_unsettled(rows)
    rows = _labelled("Consolidated Profit & Loss Statement",
                     _core_facts() + [_fact(1, f"{word} depreciation", "10")])
    bad = [r for r in rows if r["metric"] == f"{word} depreciation"]
    _all_unsettled(bad)


@pytest.mark.parametrize("token", [
    "January", "Jan", "February", "Feb", "March", "Mar", "April", "Apr", "May", "June", "Jun",
    "July", "Jul", "August", "Aug", "September", "Sep", "Sept", "October", "Oct", "November",
    "Nov", "December", "Dec", "Nov2024", "2024", "25", "FY25", "FY2025", "CY2024", "CY25",
    "Q1", "Q4FY25", "1QFY25", "H1", "H2FY26", "2HFY26", "9M", "9MFY26",
])
def test_fix4_exact_date_forms_are_allowed_in_title(token):
    rows = _labelled(f"Consolidated Profit & Loss Statement {token}", _core_facts())
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


# --------------------------------------------------------------------------- fix4: part words and whole-line exceptions
@pytest.mark.parametrize("part", [
    "discontinued", "discontinued operations", "discontinuing", "associates", "associate",
    "share of associates", "joint venture", "JV", "minority", "excluding", "excl", "ex",
    "other", "others", "sub", "segment", "subsidiary",
])
def test_fix4_part_words_block_in_title_table_and_region_tail(part):
    for heading, region in (
        (f"Consolidated Profit & Loss Statement {part}", ""),
        ("Consolidated Profit & Loss Statement", f"Consolidated Profit & Loss Statement {part} table"),
        ("Consolidated Profit & Loss Statement", f"Right table, {part}"),
    ):
        rows = _labelled(heading, [
            _fact(1, "Revenue from Operations", "500", region=region),
            _fact(1, "EBITDA", "80", region=region),
            _fact(1, "PAT", "45", region=region),
        ])
        _all_unsettled(rows)


@pytest.mark.parametrize("metric,word", [
    ("discontinued Revenue", "discontinued"),
    ("Revenue from discontinued operations", "discontinued"),
    ("Profit from discontinued operations", "discontinued"),
    ("Revenue of associates", "associates"),
    ("Revenue excl", "excl"),
    ("Minority Revenue", "minority"),
    ("Revenue from segment", "segment"),
    ("Other Revenue", "other"),
    ("Others Revenue", "others"),
    ("Sub Revenue", "sub"),
    ("Revenue from subsidiary", "subsidiary"),
    ("Share of profit of something", "share"),
    ("Revenue excluding", "excluding"),
    ("Revenue except Zenith", "zenith"),
    ("Revenue from joint venture", "venture"),
    ("JV Revenue", "jv"),
])
def test_fix4_part_words_block_in_account_lines(metric, word):
    rows = _labelled("Consolidated Profit & Loss Statement",
                     _core_facts() + [_fact(1, metric, "10")])
    bad = [r for r in rows if r["metric"] == metric]
    assert bad and bad[0]["scope_value"] != "company", _scope(rows)
    if word not in ("segment", "subsidiary", "share"):
        _reason_has(bad, word)


@pytest.mark.parametrize("metric", [
    "Share of profit of associates",
    "Share of loss of associates",
    "Share of Profit/(Loss) of Associates",
    "Minority Interest",
    "Minority Interests",
    "EBITDA excluding Other Income",
    "EBITDA (excluding Other Income)",
    "Other Income",
    "Other Expenses",
    "Total Other Income",
    "Other Current Assets",
    "Other Equity",
    "Other Comprehensive Income",
    "Property Plant and Equipment",
])
def test_fix4_written_whole_line_exceptions_settle_in_statement(metric):
    rows = _labelled("Consolidated Profit & Loss Statement",
                     _core_facts() + [_fact(1, metric, "10")])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)


def test_fix4_every_written_exception_line_is_known_and_only_whole_line():
    for line in L._PART_EXCEPTION_LINES:
        assert L._account_line_exception(line), line
        assert L._known_account_label_ok(line, COMPANY, SYMBOL), line
    for bad in ("Other Income from Europe", "Minority Interest extra", "EBITDA excluding Zenith",
                "Share of profit of associates extra", "Other", "Others", "Sub",
                "Revenue of associates", "Minority Revenue", "Revenue excl",
                "Other Lease Liabilities extra"):
        assert not L._account_line_exception(bad), bad
        assert not L._known_account_label_ok(bad, COMPANY, SYMBOL), bad


@pytest.mark.parametrize("line", [
    "(ii) Other Financial Assets", "b) Other Equity", "c) Other Current Assets",
    "iii) Other financial liabilities", "a) Property, plant and equipment",
    "f) Other intangible assets", "Add: Other Comprehensive Income", "Less: Other Expenses",
    "Other Operating Expense", "Other Income (G)", "Other Income*", "Other Income (1)",
    "EBITDA (Excluding OI & EI)", "EBITDA (Excl. Other Income)",
    "Total Expenses excluding Depreciation, Amortization & Finance Cost",
    "Total Expenses excluding Finance cost & Depreciation",
    "Other Long Terms Liabilities", "Bank balances other than (ii) above",
])
def test_fix4_numbered_or_prefixed_whole_exception_lines_match(line):
    assert L._account_line_exception(line), line
    assert L._known_account_label_ok(line, COMPANY, SYMBOL), line


def test_fix4_pat_from_continuing_operations_is_not_plain_pat_but_keeps_its_name():
    rows = _labelled("Consolidated Financial Highlights", [
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT from continuing operations", "45"),
    ])
    _all_unsettled(rows)
    proof = L.whole_company_statement_proof([
        _fact(1, "Revenue from Operations", "500"),
        _fact(1, "EBITDA", "80"),
        _fact(1, "PAT from continuing operations", "45"),
    ], "Consolidated Financial Highlights")
    assert proof["neutral_core"] is False and not proof["ok"]
    rows = _labelled("Consolidated Profit & Loss Statement", _core_facts() + [
        _fact(1, "PAT from continuing operations", "40"),
    ])
    by_metric = {r["metric"]: r for r in rows}
    assert by_metric["PAT"]["scope_value"] == "company"
    assert "PAT from continuing operations" in by_metric
    assert by_metric["PAT from continuing operations"]["metric"] == "PAT from continuing operations"


@pytest.mark.parametrize("mark", ["*", "†", "#", "^", "(1)", "®", "™"])
def test_fix4_bare_footnote_marks_are_neutral_and_stay_in_shown_labels(mark):
    metrics = [f"Revenue from Operations{mark}", f"EBITDA{mark}", f"PAT{mark}"]
    rows = _labelled(f"Consolidated Profit & Loss Statement{mark}", [
        _fact(1, metrics[0], "500", region=f"Right table, {mark}", entity=COMPANY + mark,
              series=mark, qualifiers=mark),
        _fact(1, metrics[1], "80", region=f"Right table, {mark}", entity=COMPANY + mark,
              series=mark, qualifiers=mark),
        _fact(1, metrics[2], "45", region=f"Right table, {mark}", entity=COMPANY + mark,
              series=mark, qualifiers=mark),
    ])
    assert all(r["scope_value"] == "company" for r in rows), _scope(rows)
    assert [r["metric"] for r in rows] == metrics
    assert all(r["region"] == f"Right table, {mark}" and r["entity"] == COMPANY + mark
               and r["series"] == mark and r["qualifiers"] == mark for r in rows)


def test_fix4_and_plus_join_two_known_words_and_reject_unknown_side():
    for heading in ("Consolidated Profit & Loss Statement", "Consolidated Profit + Loss Statement"):
        rows = _labelled(heading, _core_facts())
        assert all(r["scope_value"] == "company" for r in rows), _scope(rows)
    for metric in ("Revenue & EBITDA", "Revenue + EBITDA"):
        rows = _labelled("Consolidated Profit & Loss Statement",
                         _core_facts() + [_fact(1, metric, "10")])
        assert all(r["scope_value"] == "company" for r in rows), _scope(rows)
    for metric in ("Revenue & Zenith", "Revenue + Zenith"):
        rows = _labelled("Consolidated Profit & Loss Statement",
                         _core_facts() + [_fact(1, metric, "10")])
        bad = [r for r in rows if r["metric"] == metric]
        assert bad and bad[0]["scope_value"] != "company", _scope(rows)
        _reason_has(bad, "zenith")
    rows = _labelled("Consolidated Profit & Acquisition Statement", _core_facts())
    _all_unsettled(rows)


def test_fix4_main_top_total_stay_neutral_and_other_others_sub_block():
    for heading, region in (("Main Consolidated Profit & Loss Statement", ""),
                            ("Consolidated Profit & Loss Statement", "Right table, top"),
                            ("Consolidated Total Financial Summary", "")):
        rows = _labelled(heading, [
            _fact(1, "Total Income", "500", region=region),
            _fact(1, "EBITDA", "80", region=region),
            _fact(1, "PAT", "45", region=region),
        ])
        assert all(r["scope_value"] == "company" for r in rows), _scope(rows)
    for word in ("Other", "Others", "sub"):
        rows = _labelled(f"Consolidated Profit & Loss Statement {word}", _core_facts())
        _all_unsettled(rows)
        rows = _labelled("Consolidated Profit & Loss Statement", [
            _fact(1, "Revenue from Operations", "500", qualifiers=word),
            _fact(1, "EBITDA", "80"),
            _fact(1, "PAT", "45"),
        ])
        _all_unsettled(rows)


# --------------------------------------------------------------------------- fix4: Key/Annexure/Parameters neutral tables
@pytest.mark.parametrize("heading", [
    "Consolidated Key Financial Summary",
    "Consolidated Annexure Financial Summary",
    "Consolidated Parameters Financial Performance",
    "Consolidated Key Financial Highlights",
])
def test_fix4_key_annexure_parameters_settle_neutral_valid_table(heading):
    rows = _labelled(heading, _core_facts())
    assert all(r["scope_value"] == "company" and r["scope_rule"] == "statement_company"
               and r["scope_status"] == "settled" for r in rows), _scope(rows)


@pytest.mark.parametrize("heading", [
    "Consolidated Key Financial Summary",
    "Consolidated Annexure Financial Summary",
    "Consolidated Parameters Financial Performance",
])
def test_fix4_neutral_new_words_need_same_strict_conditions(heading):
    for rows in (
        _labelled(heading.replace("Consolidated ", ""), _core_facts()),
        _labelled(heading, [_fact(1, "Revenue from Operations", "500"), _fact(1, "EBITDA", "80")]),
        _labelled(heading, _core_facts() + [_fact(1, "Cement depreciation", "10")]),
        _labelled(heading, _core_facts() + [_fact(1, "Other Income", "10", entity="Zenith Foods Limited")]),
        _labelled(heading, _core_facts() + [_fact(1, "Other Income", "10", qualifiers="Europe")]),
    ):
        _all_unsettled(rows)
    rows = _labelled(heading + " chart", _core_facts())
    _all_unsettled(rows)
    facts = [_fact(1, "Revenue from Operations", "100"), _fact(1, "EBITDA", "20"),
             _fact(1, "PAT", "12")]
    chart_text = (
        f"{heading}\n"
        "Revenue from Operations\n100\nFY24\nFY25\n"
        "EBITDA\n20\nFY24\nFY25\n"
        "PAT\n12\nFY24\nFY25\n"
    )
    bad = L.whole_company_statement_proof(facts, heading, page_text=chart_text)
    assert not bad["ok"] and bad["table_evidence"] is False
