"""Round 5 cases with the later scope check. Unknown dates can pass, one-sided scope cannot.

Real rows of the exam store (read only): the figures the answerer of question set 4 was refused.
"""

from pathlib import Path

import pytest

from reality_engine.scripts import deck_ask
from reality_engine.scripts.deck_second_order import calculate_tool as tool

RUN = Path("D:/RealityEngine/experiments/deck_exam2_answers/run")
pytestmark = pytest.mark.skipif(not (RUN / "decks.db").exists(), reason="exam store not on this machine")


def _calc(op, ids, as_of, **kw):
    return deck_ask.calculate(op, [{"fact_id": i} for i in ids], as_of=as_of, db=str(RUN / "decks.db"),
                              basis_db=str(RUN / "basis_match.db"), **kw)


@pytest.mark.parametrize("op,ids,as_of,value,said", [
    ("delta", (14639, 97879), "2026-07-27", 12715.43, "dates are not confirmed"),
])
def test_two_companies_unknown_gives_the_number_and_says_so_first(op, ids, as_of, value, said):
    r = _calc(op, ids, as_of, across_companies=True)
    assert r.get("value") == pytest.approx(value), r.get("checks_failed")
    assert next(iter(r)) == "not_proven" and any(said in x for x in r["not_proven"]), r["not_proven"]
    assert r["max_confidence"] == "cautious"


@pytest.mark.parametrize("op,ids,as_of,why", [
    ("delta", (135670, 185708), "2026-07-24", "qualified_scope_mismatch:"),
    ("delta", (175085, 102963), "2026-09-22", "basis_not_stated_against_explicit_basis"),
    ("sum", (167193, 66348), "2026-08-03", "basis_not_stated_against_explicit_basis"),
    ("ratio", (140127, 77336), "2026-07-24", "heading_scope_mismatch:"),
    ("ratio", (27253, 115804), "2026-08-07", "basis_not_stated_against_explicit_basis"),
])
def test_two_companies_one_sided_scope_refuses(op, ids, as_of, why):
    r = _calc(op, ids, as_of, across_companies=True)
    assert r["refused"] and "value" not in r and why in r["reason"]


@pytest.mark.parametrize("ids,as_of,progress,why", [
    ((6489, 181911), "2026-05-30", True, "named_part_mismatch:"),
    ((107735, 102953), "2026-08-14", True, "heading_scope_mismatch:"),  # conservative loss on a slogan
    ((17870, 17873), "2025-02-11", False, "scope_kind_mismatch:"),
])
def test_progress_does_not_override_scope(ids, as_of, progress, why):
    r = _calc("guidance_vs_actual", ids, as_of, progress=progress)
    assert r["refused"] and "value" not in r and why in r["reason"]


def test_a_target_refusal_names_progress():
    r = _calc("guidance_vs_actual", (6489, 181911), "2026-05-30")
    assert r["comparable"] is False and '"progress": true' in r["how"]


@pytest.mark.parametrize("op,ids,as_of", [
    ("delta", (116779, 145236), "2026-06-27"),  # "SPAL Avinashi" may name a part
    ("delta", (48866, 53831), "2026-08-14"),  # the deck prints the figure as standalone and as consolidated
])
def test_still_refused(op, ids, as_of):
    assert _calc(op, ids, as_of, across_companies=True)["comparable"] is False


@pytest.mark.parametrize("text", [
    "CQ vs (PQ) vs (PY)", "B/(W) LY", "against the corresponding quarter previous year"])
def test_a_comparison_is_not_the_figures_own_label(text):
    assert not tool._qualified_away({"evidence": text, "period_raw": "Q1 FY27"})


def test_an_earlier_figure_is_still_its_label():
    assert tool._qualified_away({"qualifiers": "PY figure", "period_raw": "Q1 FY27"})


def test_sum_is_only_across_two_companies():
    with pytest.raises(ValueError):
        _calc("sum", (167193, 66348), "2026-08-03")


@pytest.mark.parametrize("ids,why", [
    ((172800, 137474), "prints another amount"),  # an unnamed subsidiary's table: 35 crore against the company's 753
    ((112962, 154126), "same_known_period"),  # "9MFY25 to 9MFY26" against "9M FY25 vs 9M FY24"
])
def test_an_unknown_that_hides_a_difference_is_refused(ids, why):
    r = _calc("delta", ids, "2027-01-01", across_companies=True)
    assert r["comparable"] is False and why in r["reason"]


def test_a_rate_under_another_name_is_another_measure():
    r = _calc("delta", (36161, 50906), "2027-01-01", across_companies=True)  # "Net EBITDA Margin" / "EBITDA Margin (%)"
    assert "other_measure_across_companies" in r["reason"]


@pytest.mark.parametrize("ids", [
    (137522, 138181), (137524, 166734),  # Busy's margin on an IndiaMART slide; the deck prints another for the company
    (144526, 14681), (144526, 379), (30228, 138181), (30228, 4884),  # Reliance's Oil to Chemicals and Media margins, named only on the section's opening slide
])
def test_a_margin_the_deck_prints_differently_elsewhere_is_not_the_companys(ids):
    r = _calc("delta", ids, "2027-01-01", across_companies=True)
    assert r["comparable"] is False
    assert any("the deck prints another amount for it" in x for x in r["checks_failed"])
