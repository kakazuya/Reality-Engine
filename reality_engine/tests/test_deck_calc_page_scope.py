"""Printed scope regressions, including the independent second-round challenge."""
import pytest

from reality_engine.scripts import deck_ask
from reality_engine.scripts.deck_second_order import page_scope
from reality_engine.tests.test_deck_calc_single_company_guards import P, ROOT

EXAM2 = ROOT / "deck_exam2_answers/run"
EXAM3 = ROOT / "deck_exam3_20261224/run2"


@pytest.mark.parametrize("folder,ids,reason", [
    (EXAM3, (76735, 77091), "page_segment_mismatch"),
    (EXAM3, (77091, 77162), "page_segment_mismatch"),
    (EXAM2, (134332, 134390), "page_scope_unproven"),
    (EXAM2, (30392, 30692), "page_scope_unproven"),
    (EXAM2, (30228, 30394), "page_scope_unproven"),
    (EXAM3, (81378, 81444), "one_time_treatment_mismatch"),
    (EXAM2, (54085, 54149), "page_period_length_mismatch"),
    (EXAM3, (66385, 66386), None),
    (EXAM3, (104242, 104243), None),
    (P, (9100, 9097), None),
    (P, (16120, 16058), None),
    (EXAM2, (180780, 180740), None),
    (P, (20918, 20920), None),
])
def test_independent_scope_review(folder, ids, reason):
    db, overlay = folder / "decks.db", folder / "basis_match.db"
    if not db.exists() or not overlay.exists():
        pytest.skip("pilot store or dated filing overlay unavailable")
    for pair in (ids, ids[::-1]):
        result = deck_ask.calculate("pct_change", [{"fact_id": i} for i in pair],
                                    as_of="2027-01-01", db=str(db), basis_db=str(overlay))
        if reason:
            assert result["refused"] and result.get("value") is None
            assert any(x.startswith(reason + ":") for x in result["checks_failed"])
        else:
            assert result["status"] == "answered" and result["value"] is not None


def _bars(body):
    return [dict(fact_id=i, deck_sha256="a", page=1, metric="Revenue", amount_raw=value,
                 period_raw=period, period_type="year", _page_text=body,
                 _stored={"region": "Revenue chart"}, basis="standalone" if i == 1 else None,
                 basis_source="matched to filing" if i == 1 else None)
            for i, value, period in [(1, "120", "FY25"), (2, "160", "FY26")]]


@pytest.mark.parametrize("body", [
    "Revenue\n120\nFY25\nRevenue\n160\nFY26",
    "Revenue\n120\n160\nFY26\nFY25",
    "Revenue\n120\n160\nFY25\nFY26\nConsolidated",
    "Revenue\n120\n160\nFY25\nFY26\nRetail\n120\n160\nFY25\nFY26",
])
def test_unproven_series_cannot_supply_basis(body):
    rows = _bars(body)
    page_scope.check(rows, True)
    assert rows[1]["basis"] is None


def test_common_page_and_metric_are_insufficient():
    rows = _bars("Revenue\n120\nFY25\nRevenue\n160\nFY26")
    assert any(x.startswith("page_scope_unproven:") for x in page_scope.check(rows, True))


@pytest.mark.parametrize("body", [
    "Revenue\n120\n160\nFY25\nFY26",
    "Particulars\nFY25\nFY26\nRevenue\n120\n160",
])
def test_one_printed_series_supplies_basis_with_provenance(body):
    rows = _bars(body)
    assert not page_scope.check(rows, True)
    assert rows[1]["basis_source"] == "same printed series as filing match"
    assert rows[1]["basis"] == "standalone"


@pytest.mark.parametrize("left,right,code", [
    ("Segment: Retail", "Segment: Wholesale", "page_segment_mismatch"),
    ("Before one-time items", "After one time items", "one_time_treatment_mismatch"),
    ("Q3 results", "Nine months ended", "page_period_length_mismatch"),
])
def test_body_overrides_identical_company_fields(left, right, code):
    rows = _bars("")
    for i, (row, body) in enumerate(zip(rows, (left, right)), 1):
        row.update(page=i, scope="company", _page_text=body, _slide_heading="Financials",
                   period_raw="Dec-25", period_type=None)
    assert any(x.startswith(code + ":") for x in page_scope.check(rows, True))


def test_mirrored_table_requires_same_subcolumn():
    rows = _bars("FY25\nParticulars\nFY26\nStandalone\nConsolidated\nStandalone\nConsolidated"
                 "\n120\n155\nRevenue\n160\n200")
    for row in rows:
        row["basis"] = "standalone"
        row["basis_source"] = "row"
    assert page_scope._series(rows) == (True, False)
    rows[1]["amount_raw"] = "200"
    assert page_scope._series(rows) == (False, False)


def test_repeated_issuer_logo_does_not_establish_chart_scope():
    rows = _bars("")
    for i, row in enumerate(rows):
        row.update(page=i+1, company_name="Delta Limited", symbol="DELTA",
                   _page_text="Revenue\n" + row["amount_raw"] + "\n\nLogo Delta Limited",
                   basis=None, basis_source=None)
        row["_stored"]["entity"] = "Delta Limited"
    assert len(page_scope.check(rows, True)) == 2


def test_unrelated_pbt_treatment_does_not_change_revenue():
    rows = _bars("PBT before exceptional items\nPBT after exceptional items\nRevenue\n120\n160\nFY25\nFY26")
    assert not page_scope.check(rows, True)


def test_missing_scope_cannot_be_filled_by_identical_headings():
    rows = _bars("")
    for i, row in enumerate(rows):
        row.update(page=i+1, _slide_heading="Financial Performance", basis_source=None)
    assert page_scope.check(rows, True) == ["page_scope_unproven:operand 1", "page_scope_unproven:operand 2"]
