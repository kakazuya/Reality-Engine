"""Round-4 label rules through rows_of: settled vs hint, exact dates/names and negative controls (T-258)."""
from pathlib import Path

import pymupdf

from reality_engine.scripts import deck_label_evidence as evidence
from reality_engine.scripts import deck_store as store

SHA = "f" * 64


def row(page, metric, amount, period="", region="", entity="", series="", basis="", qualifiers="", evidence_text=""):
    return [str(page), region, metric, amount, "Rs crore", "INR", period, basis, entity, series, qualifiers,
            "printed", "", evidence_text, ""]


def reply(rows, page=1):
    return {"kind": "valid", "first": page, "last": page, "rows": rows, "record_id": "r1"}


def run(tmp_path, pages, rows, **deck_extra):
    (tmp_path / "pdf").mkdir(parents=True, exist_ok=True)
    pdf = pymupdf.open()
    for head, body in pages:
        p = pdf.new_page()
        p.insert_text((50, 80), head, fontsize=24)
        p.insert_text((50, 400), body, fontsize=9)
    pdf.save(tmp_path / "pdf" / "a.pdf")
    deck = {"sha256": SHA, "drive": "a.pdf", "title": "Investor Presentation", "known_at": "2026-08-01T18:00:00",
            "company_name": "", "symbol": ""}
    deck.update(deck_extra)
    out = store.rows_of(SHA, tmp_path, deck, [{**reply(rows), "last": len(pages)}])
    return {(f["metric"], f["amount"], f["entity"]): f for f in out["facts"]}


def test_rows_of_settles_only_proven_rules_and_keeps_hints(tmp_path):
    got = run(tmp_path, [("Q1 FY26 Results", "Q1 FY26 Revenue 100 Consolidated PAT 20"),
                         ("Q1 FY26 Results", "Revenue 300")], [
        row(1, "Revenue", "100", "Q1 FY26", "Consolidated Profit and Loss Statement table", basis="Consolidated"),
        row(1, "PAT", "20", "Q1 FY26", "Consolidated Profit and Loss Statement table"),
        row(1, "Revenue", "200", "", "Highlights table"),
        row(2, "Revenue", "300", "FY25", "Revenue table", entity="Logistics segment"),
    ])
    settled = got[("Revenue", "100", "")]
    assert (settled["period_type"], settled["period_start"], settled["period_end"]) == ("quarter", "2025-04-01", "2025-06-30")
    assert (settled["period_rule"], settled["period_status"]) == ("row_period", "settled")
    assert (settled["basis_value"], settled["basis_rule"], settled["basis_status"]) == ("consolidated", "row_basis", "settled")
    assert (settled["scope_value"], settled["scope_rule"], settled["scope_status"]) == ("company", "statement_company", "settled")

    hint_period = got[("Revenue", "200", "")]
    assert hint_period["period_end"] is None and hint_period["period_status"] == "unsettled"
    assert (hint_period["hint_period_end"], hint_period["hint_period_rule"]) == ("2025-06-30", "slide_heading_period")
    assert hint_period["scope_value"] is None
    assert (hint_period["hint_scope_value"], hint_period["hint_scope_rule"]) == ("company", "results_slide_company")

    hint_scope = got[("Revenue", "300", "Logistics segment")]
    assert hint_scope["scope_value"] is None and hint_scope["scope_status"] == "unsettled"
    assert (hint_scope["hint_scope_value"], hint_scope["hint_scope_name"], hint_scope["hint_scope_rule"]) == (
        "segment", "Logistics segment", "row_segment_name")


def test_rows_of_catalogue_fiscal_calendar_sets_exact_dates(tmp_path):
    rows = [row(1, "Revenue", "100", "2024", "Revenue chart"),
            row(1, "Revenue", "90", "Q1 FY26", "Profit and Loss Statement table")]
    dec = run(tmp_path / "dec", [("Financial performance", "Revenue 100 Q1 FY26 90")], rows, fiscal_calendar="Dec")
    bare = dec[("Revenue", "100", "")]
    assert (bare["period_type"], bare["period_start"], bare["period_end"]) == (None, None, "2024-12-31")  # "2024" alone
    assert (bare["period_rule"], bare["period_status"]) == ("bare_year_fy", "settled")
    q = dec[("Revenue", "90", "")]
    assert (q["period_type"], q["period_start"], q["period_end"]) == ("quarter", "2026-01-01", "2026-03-31")
    mar = run(tmp_path / "mar", [("Financial performance", "Revenue 100 Q1 FY26 90")], rows)
    assert (mar[("Revenue", "100", "")]["period_start"], mar[("Revenue", "100", "")]["period_end"]) == (
        None, "2024-03-31")
    assert (mar[("Revenue", "90", "")]["period_start"], mar[("Revenue", "90", "")]["period_end"]) == (
        "2025-04-01", "2025-06-30")


def test_rows_of_stock_flow_month_ranges_and_date_only_end(tmp_path):
    got = run(tmp_path, [("Financial performance",
                          "Inventories 42 FY25 42 Revenue 42 FY25 42 Apr to Jun 2020-21 10 Jan to Jun 2020-21 11")], [
        row(1, "Inventories", "42", "FY25", "Balance Sheet table"),
        row(1, "Revenue", "42", "FY25", "Profit and Loss Statement table"),
        row(1, "Revenue", "10", "Apr to Jun 2020-21", "Profit and Loss Statement table"),
        row(1, "Revenue", "11", "Jan to Jun 2020-21", "Profit and Loss Statement table"),
        row(1, "Inventories", "7", "31.03.2026", "Profit & Loss Statement table"),
    ])
    stock = got[("Inventories", "42", "")]
    assert (stock["period_type"], stock["period_start"], stock["period_end"]) == ("point", None, "2025-03-31")
    assert (stock["period_rule"], stock["period_status"]) == ("snapshot_point", "settled")
    flow = got[("Revenue", "42", "")]
    assert (flow["period_type"], flow["period_start"], flow["period_end"]) == ("year", "2024-04-01", "2025-03-31")
    months = got[("Revenue", "10", "")]
    assert (months["period_type"], months["period_start"], months["period_end"]) == ("quarter", "2020-04-01", "2020-06-30")
    outside = got[("Revenue", "11", "")]
    assert outside["period_type"] is None and outside["period_end"] is None
    assert "outside the named financial year" in (outside["period_reason"] or "")
    date_only = got[("Inventories", "7", "")]
    assert date_only["period_type"] is None and date_only["period_end"] == "2026-03-31"
    assert (date_only["period_rule"], date_only["period_status"]) == ("row_period", "settled")


def test_rows_of_scope_legend_first_and_negative_controls(tmp_path):
    got = run(tmp_path, [("Revenue by geography", "Revenue 100")], [
        row(1, "Revenue", "100", "FY25", "Geography revenue chart", entity="Alpha Roads Limited", series="India"),
        row(1, "Revenue", "50", "FY25", "Revenue table", entity="Industry"),
        row(1, "Company Logo", "Alpha Roads", "", "Header", entity="Alpha Roads"),
        row(1, "Shares held", "60", "", "Shareholding pattern", entity="Public"),
        row(1, "Total Income", "100", "FY25", "Revenue table", entity="Alpha Roads Limited"),
        row(1, "Revenue", "70", "FY25", "Revenue chart", entity="Retail panel"),
    ], company_name="Alpha Roads Limited", symbol="ALPHA")
    legend = got[("Revenue", "100", "Alpha Roads Limited")]
    assert (legend["hint_scope_value"], legend["hint_scope_name"], legend["hint_scope_rule"]) == (
        "geography", "India", "column_series")
    assert legend["scope_status"] == "unsettled" and legend["scope_name"] is None
    assert got[("Revenue", "50", "Industry")]["scope_value"] is None
    assert "outside" in got[("Revenue", "50", "Industry")]["scope_reason"]
    assert got[("Company Logo", "Alpha Roads", "Alpha Roads")]["scope_value"] is None
    assert "shareholder" in got[("Shares held", "60", "Public")]["scope_reason"]
    company = got[("Total Income", "100", "Alpha Roads Limited")]
    assert company["scope_value"] is None
    assert (company["hint_scope_value"], company["hint_scope_rule"]) == ("company", "row_company_name")
    panel = got[("Revenue", "70", "Retail panel")]
    assert panel["scope_value"] is None and panel["scope_status"] is None
    assert "not known to be a part" in panel["scope_reason"]


def test_evidence_uses_only_the_decks_own_calendar():
    row_ = {"metric": "Revenue", "amount": "100", "period": ""}
    assert evidence._row_period("Q1-27", row_, year_kind=None)["type"] is None
    q = evidence._row_period("Q1-27", row_, year_kind="fy-12")
    assert (q["type"], q["start"], q["end"]) == ("quarter", "2027-01-01", "2027-03-31")
