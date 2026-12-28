"""The comparability guards of a two-company comparison also hold between two figures of one company."""

from pathlib import Path

import pytest

from reality_engine.tests.test_deck_calc_overrefusal2 import (  # noqa: F401 - db is the fixture
    AS_OF, _calc, _fact, _ids, db)
from reality_engine.tests.test_deck_calc_two_companies import _reader_row

Q3 = dict(period="Q3 FY26", period_start="2025-10-01", period_end="2025-12-31")
CODES = ("maturity_mismatch", "owners_share_vs_total_profit_mismatch", "deck_contradicts_itself", "part_or_subsidiary_in_deck",
         "subsidiary_heading_mismatch", "ebitda_with_and_without_other_income", "note_lost")


def _hits(db, inputs, op="pct_change"):
    """Guard codes raised, the same in both input orders."""
    got = []
    for order in (inputs, inputs[::-1]):
        r = _calc(db, op, order, as_of=AS_OF)
        codes = {c.split(":")[0] for c in r.get("checks_failed") or []} & set(CODES)
        assert not codes or r["comparable"] is False, r
        got.append(codes)
    assert got[0] == got[1], got
    return got[0]


def _heading(db, title, page=1):
    import sqlite3
    con = sqlite3.connect(db)
    n = con.execute("UPDATE page SET slide_heading=? WHERE deck_id=1 AND page=?", (title, page)).rowcount
    con.commit()
    con.close()
    assert n == 1


def _two(db, metric="Revenue from Operations", one=None, two=None):
    return _ids(_fact(db, 1, **{"metric": metric, "amount": "500", **Q3, **(one or {})}),
                _fact(db, 1, **{"metric": metric, "amount": "600", **(two or {})}))


@pytest.mark.parametrize("second,hit", [("parent=Current liabilities", True), ("parent=Non-current liabilities", False), (None, True)])
def test_maturity(db, second, hit):
    kw = dict(metric="Borrowings", period_type="point", period_start=None)
    a, b = _two(db, "Borrowings", kw, kw)
    _reader_row(db, a["fact_id"], other="parent=Non-current liabilities")
    _reader_row(db, b["fact_id"], other=second)
    assert ("maturity_mismatch" in _hits(db, [a, b])) is hit


@pytest.mark.parametrize("one,two,hit", [
    ("PAT attributable to owners", "Profit After Tax", True),
    ("PAT (Owner\u2019s Share)", "PAT", True),
    ("PAT attributable to owners", "PAT attributable to Non-Controlling Interest", True),
    ("PAT attributable to owners", "PAT (after Non-Controlling Interest)", False),
    ("PAT attributable to owners", "Profit attributable to owners", False),
    ("PAT", "Profit After Tax", False),
])
def test_owners_share(db, one, two, hit):
    ids = _ids(_fact(db, 1, metric=one, amount="500", **Q3), _fact(db, 1, metric=two, amount="600"))
    assert ("owners_share_vs_total_profit_mismatch" in _hits(db, ids)) is hit


def test_operating_profit_has_no_owners_share(db):
    ids = _ids(_fact(db, 1, metric="PAT (after Non-Controlling Interest)", amount="50"), _fact(db, 1, metric="EBITDA", amount="90"))
    assert "owners_share_vs_total_profit_mismatch" not in _hits(db, ids, "ratio")


def _doubt(db, inputs, op="pct_change"):
    """Suspected doubt: answered in both orders, marked not sure, with alternatives or note_lost."""
    outs = []
    for order in (inputs, inputs[::-1]):
        r = _calc(db, op, order, as_of=AS_OF)
        assert r["status"] == "answered" and r["refused"] is False, r
        assert r["max_confidence"] == "cautious" and "not sure" in (r.get("say") or "").lower(), r
        outs.append(r)
    assert len(outs[0].get("alternatives") or []) == len(outs[1].get("alternatives") or [])
    return outs[0]


def test_the_same_deck_prints_another_amount(db):
    ids = _two(db)
    assert not _hits(db, ids)
    _fact(db, 1, amount="900", page=2)
    r = _doubt(db, ids)
    assert any(a["amount"] == "900" and a["page"] == 2 for a in r["alternatives"])
    assert "the deck prints two amounts for this line; it does not say which one this is" in r["say"]


@pytest.mark.parametrize("op", ["pct_change", "delta"])
def test_one_segment_over_time_is_left_alone(db, op):
    seg = dict(scope_value="segment", scope_name="Cement")
    ids = _two(db, one=seg, two=seg)
    _fact(db, 1, amount="900", page=2)
    assert not _hits(db, ids, op)


def test_a_slogan_heading_over_two_figures_is_left_alone(db):
    ids = _two(db)
    _heading(db, "Sustained Growth Momentum")
    assert not _hits(db, ids)


@pytest.mark.parametrize("title,hit", [("TEIPL (Consolidated) - Key Matrices", True),
                                       ("Alpha Turbines (Consolidated) - Key Matrices", False),
                                       ("Revenue (Consolidated)", False)])
def test_a_subsidiary_slide(db, title, hit):
    a = _fact(db, 1, amount="500", page=2, **Q3)
    b = _fact(db, 1, amount="600")
    _heading(db, title)
    assert ("subsidiary_heading_mismatch" in _hits(db, _ids(a, b))) is hit


def test_a_named_part_beside_the_company(db):
    a = _fact(db, 1, amount="500", scope_value=None, **Q3)
    b = _fact(db, 1, amount="600")
    _reader_row(db, a, entity="TEIPL")
    _fact(db, 1, amount="900", page=2, scope_value="segment", **Q3)
    for pair in (_ids(a, b), _ids(b, a)):
        r = _calc(db, "pct_change", pair, as_of=AS_OF)
        assert r["refused"] and any(c.startswith("named_part_mismatch:") for c in r["checks_failed"])


@pytest.mark.parametrize("one,two,hit", [
    (None, "EBITDA includes other income", True),
    ("EBITDA excluding other income", "EBITDA includes other income", True),
    ("EBITDA includes other income", "EBITDA includes other income", False),
    (None, None, False),
])
def test_ebitda_and_other_income(db, one, two, hit):
    ids = _ids(_fact(db, 1, metric="EBITDA", amount="50", qualifiers=one, **Q3),
               _fact(db, 1, metric="EBITDA", amount="60", qualifiers=two))
    assert ("ebitda_with_and_without_other_income" in _hits(db, ids)) is hit


def test_a_note_one_figure_lost(db):
    ids = _two(db, "PAT")
    assert not _hits(db, ids)
    _reader_row(db, ids[0]["fact_id"], other="footnote=**")
    r = _doubt(db, ids)
    assert any(str(x).startswith("note_lost:") for x in r["not_proven"])
    _reader_row(db, ids[1]["fact_id"], other="footnote=**")
    assert not any(str(x).startswith("note_lost:") for x in _calc(db, "pct_change", ids, as_of=AS_OF)["not_proven"])


def _printed_revenue_row(db, first, second):
    """A real row under two period headers, even when scope labels are missing."""
    import sqlite3
    import zlib
    text = f"Particulars\nQ3 FY26\nQ4 FY26\nRevenue from Operations\n{first}\n{second}"
    con = sqlite3.connect(db)
    con.execute("UPDATE page SET text=? WHERE deck_id=1 AND page=1", (zlib.compress(text.encode()),))
    con.commit()
    con.close()


@pytest.mark.parametrize("first,other", [
    (dict(basis_value=None), dict(basis_value=None, page=2)),                       # an unnamed table's figure
    (dict(), dict(page=1)),                                                         # two amounts on one page
    (dict(), dict(page=2, scope_value=None)),                                       # another page, same basis
])
def test_a_second_amount_for_an_operand_shows_doubt(db, first, other):
    _printed_revenue_row(db, "450", "80")
    a = _fact(db, 1, amount="450", scope_value=None, **{**Q3, **{k: v for k, v in first.items() if k != "page"}})
    b = _fact(db, 1, amount="80", scope_value=None, **first)
    assert not _hits(db, _ids(a, b))
    _fact(db, 1, amount="500", **other)
    r = _doubt(db, _ids(a, b))
    assert any(x["amount"] == "500" and x["page"] == other["page"] for x in r["alternatives"])


def test_two_operands_for_one_figure_on_two_pages(db):
    ids = _ids(_fact(db, 1, amount="500"), _fact(db, 1, amount="120", page=2))
    r = _doubt(db, ids, "ratio")
    assert {(x["amount"], x["page"]) for x in r["alternatives"]} == {("500", 1), ("120", 2)}


def test_minority_share_is_not_the_total(db):
    ids = _ids(_fact(db, 1, metric="PAT attributable to Non-Controlling Interest", amount="25", **Q3),
               _fact(db, 1, metric="Profit After Tax", amount="500", page=2))
    assert "owners_share_vs_total_profit_mismatch" in _hits(db, ids)


def test_what_one_side_does_not_print_refuses(db):
    ids = _ids(_fact(db, 1, metric="EPS attributable to owners", amount="10", unit="INR", **Q3),
               _fact(db, 1, metric="EPS attributable to owners", amount="15", unit="INR", basis_value=None))
    r = _calc(db, "pct_change", ids, as_of=AS_OF)
    assert r["refused"] and "basis_not_stated_against_explicit_basis" in r["checks_failed"]


def test_pnl_statement_heading_is_not_a_subsidiary(db):
    a = _fact(db, 1, amount="500", page=2, **Q3)
    b = _fact(db, 1, amount="600")
    _heading(db, "P&L Statement Highlights  (Consolidated)")
    assert "subsidiary_heading_mismatch" not in _hits(db, _ids(a, b))


def test_twin_skips_rounding_impact_cash_flow_incl_excl_and_stacked_part(db):
    a = _fact(db, 1, metric="EBITDA", amount="100", qualifiers="total printed above stacked bar", **Q3)
    b = _fact(db, 1, metric="EBITDA", amount="120", qualifiers="total printed above stacked bar")
    _fact(db, 1, metric="EBITDA", amount="60", qualifiers="# Dividend Income")
    _fact(db, 1, metric="EBITDA", amount="10", period="Q4 FY26 - Ind-AS 116 Impact", page=2)
    _fact(db, 1, metric="EBITDA", amount="200", qualifiers="excl. Ascent", page=3)
    _reader_row(db, b, qualifiers="total printed above stacked bar; incl. Ascent")
    r = _calc(db, "pct_change", _ids(a, b), as_of=AS_OF)
    assert r["status"] == "answered" and not (r.get("alternatives") or []), r


def test_quarter_shift_is_not_guarded(db):
    ids = _two(db)
    _fact(db, 1, amount="900", page=2)
    assert not _hits(db, ids, "quarter_shift")


ROOT = Path("D:/RealityEngine/experiments")
E = ROOT / "deck_exam2_answers/run"
P = ROOT / "deck_dev60_v2_20261223/dev60_v2_run"


def _real(run, op, ids):
    from reality_engine.scripts import deck_ask
    if not (run / "decks.db").exists():
        pytest.skip("held store absent")
    return deck_ask.calculate(op, [{"fact_id": i} for i in ids], as_of="2027-01-01",
                              db=str(run / "decks.db"), basis_db=str(run / "basis_match.db"))


@pytest.mark.parametrize("run,ids,code", [
    (E, (119595, 119606), "maturity_mismatch"),
    (P, (36328, 36317), "owners_share_vs_total_profit_mismatch"),
    (P, (28206, 938), "owners_share_vs_total_profit_mismatch"),
    (P, (35043, 13440), "subsidiary_heading_mismatch"),
    (P, (35043, 29748), "deck_contradicts_itself"),
])
def test_held_silent_wrong_answers_are_refused(run, ids, code):
    for order in (ids, ids[::-1]):
        r = _real(run, "pct_change", order)
        assert r["status"] != "answered" and any(c.startswith(code + ":") for c in r["checks_failed"]), r


@pytest.mark.parametrize("run,op,ids,value", [
    (E, "pct_change", (119595, 119594), -35.7136),
    (P, "pct_change", (36328, 36327), 97.1338),
    (P, "pct_change", (28206, 943), -26.9204),
    (P, "pct_change", (35043, 13514), 33.6009),
    (E, "pct_change", (81366, 118821), 7.9662),
    (P, "guidance_vs_actual", (13568, 5694), None),
    (E, "rank", (119478, 168475, 127440, 172162), None),
    (E, "spread_bps", (182427, 182432), 974.0),
])
def test_held_right_answers_stay(run, op, ids, value):
    r = _real(run, op, ids)
    assert r["status"] == "answered", r.get("checks_failed")
    if value is not None:
        assert float(r["value"]) == pytest.approx(value, abs=1e-4)
