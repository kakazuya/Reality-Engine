"""Scope must agree before arithmetic, including when one operand is unlabelled."""
import pytest

from reality_engine.scripts import deck_ask
from reality_engine.tests.test_deck_calc_overrefusal2 import AS_OF, _calc, _man, db  # noqa: F401
from reality_engine.tests.test_deck_calc_single_company_guards import P, _heading, _printed_revenue_row, _two
from reality_engine.tests.test_deck_calc_two_companies import _reader_row


@pytest.mark.parametrize("op,ids", [
    ("delta", (31330, 16889)),
    ("delta", (41842, 31330)),
    ("pct_change", (9038, 31350)),
])
def test_base_business_vs_consolidated(op, ids):
    path = P / "decks.db"
    if not path.exists():
        pytest.skip("dev60 store absent")
    for order in (ids, ids[::-1]):
        result = deck_ask.calculate(op, [{"fact_id": i} for i in order], db=str(path))
        assert result["refused"] and result.get("value") is None, result.get("value")
        assert any("base business" in reason.lower() for reason in result["checks_failed"])

@pytest.mark.parametrize("op,ids", [
    ("delta", (8961, 16889)),
    ("delta", (41842, 8961)),
    ("pct_change", (9038, 9042)),
])
def test_consolidated_replacements_still_answer(op, ids):
    path = P / "decks.db"
    if not path.exists():
        pytest.skip("dev60 store absent")
    result = deck_ask.calculate(op, [{"fact_id": i} for i in ids], db=str(path))
    assert result["status"] == "answered" and result["value"] is not None


@pytest.mark.parametrize("heading", [
    "Base Business (Alpha) Financial Highlights", "Retail Segment", "Subsidiary - Delta",
    "Financials excluding Overseas Services", "Revenue ex-exports", "North America",
    "Standalone financial results",
])
def test_slide_subset_overrides_identical_company_labels(db, heading):
    ids = _two(db, two={"page": 2})
    _heading(db, heading)
    _heading(db, "Financial Highlights", page=2)
    for pair in (ids, ids[::-1]):
        result = _calc(db, "delta", pair, as_of=AS_OF)
        assert result["refused"] and result.get("value") is None


@pytest.mark.parametrize("one,two", [
    ({"basis_value": None}, {}),
    ({"scope_value": None}, {}),
    ({"scope_value": None, "hint_scope_value": "company"}, {}),
    ({"scope_value": "segment", "scope_name": "Retail"}, {"scope_value": "segment"}),
    ({"scope_value": None, "hint_scope_value": "subsidiary"}, {"scope_value": None}),
    ({"scope_value": None, "hint_scope_value": "segment", "hint_scope_name": "Retail"},
     {"scope_value": "segment", "scope_name": "Retail"}),
    ({"qualifiers": "ex. overseas sales"}, {"qualifiers": "ex. overseas services"}),
])
def test_one_sided_or_different_scope(db, one, two):
    ids = _two(db, one=one, two=two)
    assert _calc(db, "pct_change", ids, as_of=AS_OF)["refused"]


@pytest.mark.parametrize("field,value", [
    ("qualifiers", "excl.(overseas)"), ("other", "ex‑item"),
    ("series", "Retail"), ("region", "Overseas"),
    ("entity", "Delta Pvt Ltd"), ("series", "Base business"), ("region", "Retail segment"),
    ("evidence", "Revenue excluding exports"), ("other", "ex-JV"),
])
def test_row_subset(db, field, value):
    ids = _two(db)
    _reader_row(db, ids[0]["fact_id"], **{field: value})
    assert _calc(db, "delta", ids, as_of=AS_OF)["refused"]


@pytest.mark.parametrize("labels", [{}, {"basis_value": None, "scope_value": None},
                                    {"scope_value": "segment", "scope_name": "Retail"}])
def test_matching_scope_stays_answerable(db, labels):
    _printed_revenue_row(db, "500", "600")
    ids = _two(db, one=labels, two=labels)
    _heading(db, "Retail segment" if labels.get("scope_name") else "Financial Highlights")
    assert _calc(db, "delta", ids, as_of=AS_OF)["status"] == "answered"


def test_segment_evidence_preserves_name_but_ignores_printed_bar_value(db):
    ids = _two(db)
    for spec, amount in zip(ids, ("500", "600")):
        _reader_row(db, spec["fact_id"], evidence=f"Blue segment labelled {amount}, legend Retail")
    assert _calc(db, "delta", ids, as_of=AS_OF)["status"] == "answered"
    _reader_row(db, ids[1]["fact_id"], evidence="Blue segment labelled 600, legend Wholesale")
    assert _calc(db, "delta", ids, as_of=AS_OF)["refused"]


@pytest.mark.parametrize("index", range(4))
def test_manual_margin_checks_every_operand(db, index):
    inputs = [_man(metric=metric, amount=amount, **period)
              for period in ({}, dict(period="Q3 FY26", period_start="2025-10-01", period_end="2025-12-31"))
              for metric, amount in (("EBITDA", "100"), ("Revenue from Operations", "500"))]
    inputs[index]["region"] = "Retail segment"
    result = _calc(db, "margin_delta", inputs, as_of=AS_OF)
    assert result["refused"] and "value" not in result
    assert any(c.startswith("panel_scope_mismatch:") for c in result["checks_failed"])


def test_quarter_shift_checks_slide_scope(db):
    ids = _two(db, two={"page": 2})
    _heading(db, "Base business overview")
    result = _calc(db, "quarter_shift", ids, as_of=AS_OF)
    assert result["refused"] and any(c.startswith("heading_scope_mismatch:") for c in result["checks_failed"])


def test_matching_company_hints_with_and_without_issuer_spelling(db):
    _printed_revenue_row(db, "500", "600")
    both = {"scope_value": None, "hint_scope_value": "company"}
    ids = _two(db, one=both, two={**both, "hint_scope_name": "Alpha Turbines Ltd"})
    assert _calc(db, "delta", ids, as_of=AS_OF)["status"] == "answered"
