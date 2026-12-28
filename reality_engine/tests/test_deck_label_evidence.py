"""Cross-check labels against independent page evidence without changing raw readings."""
from reality_engine.scripts.deck_label_evidence import reconcile


def word(x, y, text):
    return (x - 10, y - 5, x + 10, y + 5, text, 0, 0, 0)


def fact(**kw):
    return dict({"metric": "Cost", "amount": "12", "period": "", "check_result": "unchecked",
                 "page": 1, "period_end": None, "period_type": None, "scope_value": None}, **kw)


def test_unique_table_column_recovers_missing_date_but_never_overrules_a_conflict():
    words = [word(50, 10, "FY21"), word(100, 10, "FY22"), word(10, 30, "Cost"), word(100, 30, "12")]
    a = fact()
    reconcile([a], words, "2023-05-01")
    # pdf_column is not proven on judged rows: its date is kept as a hint only.
    assert a["period_end"] is None and a["hint_period_end"] == "2022-03-31"
    assert a["hint_period_rule"] == "pdf_column" and a["period_status"] == "unsettled"
    b = fact(period="FY21", period_end="2021-03-31", period_type="year")
    reconcile([b], words, "")
    assert b["period"] == "FY21" and not b["period_end"] and "disagree" in b["period_reason"]


def test_repeated_number_or_note_is_not_a_chart_anchor():
    for words in ([], [word(100, 30, "12cr")], [word(100, 30, "12"), word(100, 40, "12")]):
        r = fact(period="FY22", period_end="2022-03-31", period_type="year")
        reconcile([r], [word(50, 10, "FY21"), word(100, 10, "FY22"), *words], "")
        assert not r["period_end"] and r["period_reason"] and r["amount"] == "12"


def test_named_series_blocks_whole_company_and_panels_do_not_inherit_product():
    rows = [fact(check_result="passed", series=x, scope_value="company", scope_source="slide heading")
            for x in ("A", "B")]
    reconcile(rows, [word(30, 10, "A"), word(40, 10, "B")], "")
    assert all(not r["scope_value"] and r["scope_reason"] for r in rows)
    r = fact(check_result="passed", entity="East", region="East panel", scope_value="product")
    reconcile([r], [], "")
    assert not r["scope_value"] and r["scope_reason"]


def test_comparison_needs_both_dates_and_matching_basis():
    r = fact(check_result="passed", period="FY22", period_end="2022-03-31", period_type="year",
             metric="Cost YoY", basis_value="standalone", basis_source="row")
    reconcile([r], [word(50, 10, "Consolidated")], "")
    assert not r["period_end"] and "comparison" in r["period_reason"]
    assert not r["basis_value"] and "disagree" in r["basis_source"]
    r.update(period_end="2022-03-31", period_base='{"end":"2021-03-31"}', period_rule="row_period")
    reconcile([r], [], "")
    assert r["period_end"]


def test_growth_column_does_not_borrow_an_adjacent_year():
    r = fact(amount="52.7%")
    reconcile([r], [word(40, 10, "FY21"), word(80, 10, "FY22"), word(120, 10, "YoY"),
                    word(10, 30, "Cost"), word(120, 30, "52.7%")], "")
    assert not r["period_end"] and "comparison" in r["period_reason"]


def test_split_quarter_header_is_one_cell_and_can_confirm_the_reading():
    r = fact(period="Q1 FY24", period_end="2023-06-30", period_type="quarter", period_rule="row_period")
    reconcile([r], [word(40, 10, "Q1"), word(62, 10, "FY25"), word(90, 10, "Q1"),
                    word(112, 10, "FY24"), word(101, 40, "12")], "")
    assert r["period_end"] == "2023-06-30"


def test_only_an_explicit_relative_interval_with_a_dated_anchor_gives_a_base():
    r = fact(check_result="passed", period="Q1 FY24", period_type="quarter", period_start="2023-04-01",
             period_end="2023-06-30", period_rule="row_period", qualifiers="YoY", figure_kind="growth")
    reconcile([r], [word(30, 10, "Q1FY24"), word(30, 20, "YoY")], "")
    assert "2022-06-30" in r["period_base"]


def test_redundant_dates_in_comparison_must_agree():
    for date, expected in [("31.12.24", "2024-12-31"), ("30.12.24", None)]:
        r = fact(check_result="passed", period=f"Q3 FY25 ({date}) vs Q2 FY25 (30.09.24)")
        reconcile([r], [], "")
        assert r["period_end"] == expected


def test_distinct_printed_parts_keep_the_name_without_guessing_a_kind():
    rows = [fact(entity=x, check_result="passed", region="Table") for x in ("Blue", "Green")]
    reconcile(rows, [word(10, 10, "Blue"), word(10, 40, "Green")], "")
    assert rows[0]["scope_name"] is None and rows[0]["scope_status"] == "unsettled"
    assert rows[0]["hint_scope_name"] == "Blue" and rows[0]["hint_scope_rule"] == "printed_rows"


def test_a_stacked_series_is_not_the_named_issuer():
    rows = [fact(check_result="passed", series=x, scope_value="company", scope_source="row",
                 evidence="segment of stacked bar") for x in ("East", "West")]
    reconcile(rows, [word(10, 10, "East"), word(10, 40, "West")], "")
    assert rows[0]["scope_value"] is None and rows[0]["hint_scope_value"] == "unknown"
    assert rows[0]["hint_scope_name"] == "East" and rows[0]["hint_scope_rule"] == "printed_series"
    assert rows[0]["scope_status"] == "unsettled"


def test_monthly_sequence_overrides_quarter_cadence_and_balance_is_point():
    rows = [fact(check_result="passed", metric="Revenue", period=f"{m} 2023", period_type="quarter", period_end=end)
            for m, end in (("Jan", "2023-01-31"), ("Feb", "2023-02-28"), ("Mar", "2023-03-31"))]
    reconcile(rows, [word(10, 10, m) for m in ("Jan", "Feb", "Mar")], "")
    assert rows[1]["period_type"] is None and rows[1]["period_start"] is None  # a bare month is never a length
    r = fact(check_result="passed", period="H1FY25", period_type="half", period_end="2024-09-30")
    reconcile([r], [word(10, 10, "Balance"), word(50, 10, "Sheet")], "")
    assert r["period_type"] is None  # Revenue is no balance


def test_generic_table_category_cannot_replace_a_named_entity():
    r = fact(check_result="passed", region="Portfolio overview", entity="Example Holdings Ltd",
             scope_value="product", scope_source="table heading", scope_name="portfolio")
    reconcile([r], [], "")
    assert not r["scope_value"] and r["scope_reason"]


def test_grouped_bases_require_unique_column_and_paired_headers():
    r = fact(period="FY24", period_end="2024-03-31", period_type="year")
    words = [word(40, 10, "Consolidated"), word(160, 10, "Standalone"),
             word(20, 25, "FY24"), word(60, 25, "FY25"), word(140, 25, "FY24"), word(180, 25, "FY25"),
             word(20, 50, "12")]
    reconcile([r], words, "")
    assert r["basis_value"] is None and r["hint_basis"] == "consolidated"
    assert r["hint_basis_rule"] == "pdf_column_basis" and r["basis_status"] == "unsettled"


def test_mix_axis_is_not_the_kind_of_each_panel():
    r = fact(check_result="passed", entity="East", region="Domestic volume mix - East panel",
             scope_value="geography", scope_source="row")
    reconcile([r], [], "")
    assert r["scope_value"] is None


def test_date_only_on_income_statement_is_not_a_snapshot():
    r = fact(check_result="passed", region="Profit and loss statement", period="31.03.2026",
             period_type="point", period_end="2026-03-31")
    reconcile([r], [], "")
    assert r["period_end"] == "2026-03-31" and not r["period_type"] and r["period_reason"]


def test_paired_chart_header_supplies_both_printed_endpoints():
    r = fact(metric="Change", amount="41%", figure_kind="growth")
    words = [word(20, 10, "Q3FY24"), word(55, 10, "vs"), word(90, 10, "Q3FY23"), word(55, 60, "41%")]
    reconcile([r], words, "")
    assert r["period_end"] is None and r["hint_period_end"] == "2023-12-31"
    assert "2022-12-31" in r["hint_period_base"] and r["hint_period_rule"] == "pdf_column"


def test_same_end_different_duration_cannot_confirm_small_model():
    r = fact(period="FY25", period_type="year", period_end="2025-03-31")
    reconcile([r], [word(20, 10, "Q4FY25"), word(60, 10, "Q4FY24"), word(20, 80, "12")], "")
    assert not r["period_end"] and r["period_reason"]
