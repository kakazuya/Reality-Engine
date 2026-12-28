"""delta between two companies: only when the caller says the question asks for it (across_companies)."""

import pytest

from reality_engine.tests.test_deck_calc_overrefusal2 import (  # noqa: F401 - db is the fixture
    AS_OF, SHA_A, SHA_B, _calc, _fact, _ids, _man, db)

REV = "Revenue from Operations"
ON = dict(as_of=AS_OF, across_companies=True)


def _pair(db, flip=False, **second):
    a = _fact(db, 1, metric=REV, amount="500")
    b = _fact(db, 2, **{"metric": REV, "amount": "200", **second})
    return _ids(b, a) if flip else _ids(a, b)


def test_without_the_statement_it_still_refuses_and_says_how(db):
    r = _calc(db, "delta", _pair(db), as_of=AS_OF)
    assert r["comparable"] is False and "across_companies" in r["how"]
    assert any(c.startswith("company_mismatch:") for c in r["checks_failed"])


@pytest.mark.parametrize("flip,value", [(False, -30), (True, 30)])
def test_as_asked_computes_cautiously_and_names_both(db, flip, value):
    r = _calc(db, "delta", _pair(db, flip), **ON)
    assert r["comparable"] is True and float(r["value"]) == value and "Cr" in r["unit"]
    first, second = ("Beta Cements Ltd", "Alpha Turbines Ltd") if flip else ("Alpha Turbines Ltd", "Beta Cements Ltd")
    assert f"operand 2 minus operand 1: {second} minus {first}" in r["comparison"]
    assert r["max_confidence"] == "cautious" and "two_companies_as_asked" in r["not_proven"]
    assert "Alpha Turbines Ltd" in r["comparison"] and "Beta Cements Ltd" in r["comparison"]


def test_manual_inputs_as_asked(db):
    r = _calc(db, "delta", [_man(SHA_A, amount="500"), _man(SHA_B, amount="200")], **ON)
    assert r["comparable"] is True


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("second", [
    dict(basis_value="standalone"),
    dict(period="Q3 FY26", period_start="2025-10-01", period_end="2025-12-31"),
    dict(period="FY26", period_type="year", period_start="2025-04-01"),
    dict(metric="EBITDA"),
    dict(nature="guidance"),
    dict(scope_value="segment", scope_name="Cement"),
    dict(scope_name="Beta Cements Logistics"),
    dict(unit="%", currency=None, metric="EBITDA margin"),
    dict(reader_status="estimate"),
    dict(period="Q4 FY26", period_start="2026-02-01"),
])
def test_every_other_contradiction_still_refuses(db, second, flip):
    r = _calc(db, "delta", _pair(db, flip, **second), **ON)
    assert r["comparable"] is False, second


@pytest.mark.parametrize("flip", [False, True])
def test_dates_not_confirmed_is_unknown_and_said_first(db, flip):
    """Both slides print the same year; one has no confirmed dates: the number comes, with that said first."""
    r = _calc(db, "delta", _pair(db, flip, period_start=None, period_end=None), **ON)
    assert r["comparable"] is True and next(iter(r)) == "not_proven"
    assert "dates are not confirmed" in r["not_proven"][0] and r["say"].startswith("NOT PROVEN:")


def _reader_row(db, fid, **cols):
    import sqlite3
    con = sqlite3.connect(db)
    for k, v in cols.items():
        con.execute(f"UPDATE fact SET {k}=? WHERE id=?", (v, fid))
    con.commit()
    con.close()


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("cols,ok", [
    (dict(entity="CMC Services (CDMO)"), False),
    (dict(entity="Beta Cements Europe"), False),
    (dict(entity="Beta Cements", region="Base Business (Beta) P&L table"), False),
    (dict(hint_scope_value="segment", hint_scope_name="Cement", scope_status="unsettled"), False),
    (dict(hint_scope_value="segment", scope_status="unsettled"), False),
    (dict(entity="Beta Cements Ltd"), True),
    (dict(entity="BETA CEMENTS"), True),
    (dict(entity="Beta Cements consolidated"), True),
    (dict(entity="Consolidated*"), True),
    (dict(entity=None), True),
])
def test_part_never_stands_beside_another_company(db, cols, ok, flip):
    a = _fact(db, 1, metric=REV, amount="500")
    b = _fact(db, 2, metric=REV, amount="200", scope_value=None)
    _reader_row(db, b, **cols)
    pair = _ids(b, a) if flip else _ids(a, b)
    for op, kw in (("delta", ON), ("rank", dict(as_of=AS_OF))):
        r = _calc(db, op, pair, **kw)
        assert r["refused"] and any(c.startswith("scope_kind_mismatch:") for c in r["checks_failed"])
        if ok:
            _reader_row(db, b, scope_value="company", scope_status="settled")
            assert _calc(db, op, pair, **kw)["comparable"]
            _reader_row(db, b, scope_value=None, scope_status=None)


@pytest.mark.parametrize("flip", [False, True])
def test_money_needs_positive_proof_of_the_whole_company_counts_do_not(db, flip):
    a = _fact(db, 1, metric=REV, amount="500")
    b = _fact(db, 2, metric=REV, amount="200", scope_value=None, basis_value=None)
    _reader_row(db, b, entity="Beta Cements", region="EBITDA chart, right panel")
    for op, kw in (("delta", ON), ("rank", dict(as_of=AS_OF))):
        r = _calc(db, op, _ids(b, a) if flip else _ids(a, b), **kw)
        if op == "delta":
            assert r["refused"] and "basis_not_stated_against_explicit_basis" in r["checks_failed"]
        else:  # a ranking asked for on its own still needs the proof
            assert any(c.startswith("whole_company_not_proven") for c in r["checks_failed"])
    beds = [_fact(db, d, metric="Beds", amount=n, unit="beds", currency=None, scope_value=None, basis_value=None)
            for d, n in ((1, "500"), (2, "200"))]
    r = _calc(db, "rank", _ids(*beds), as_of=AS_OF)
    assert any(c.startswith("whole_company_not_proven") for c in r["checks_failed"])
    for f, who in zip(beds, ("Alpha Turbines", "Beta Cements")):
        _reader_row(db, f, entity=who)
    r = _calc(db, "rank", _ids(*(beds[::-1] if flip else beds)), as_of=AS_OF)
    assert not any("across_companies" in c for c in r.get("checks_failed") or [])


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("where", [
    dict(region="Pune Hospital"), dict(entity="Nashik Plant"), dict(region="Pune"), dict(region="ICU ward only"),
    dict(region="Delhi facility only"), dict(series="Pune"), dict(qualifiers="ICU only"),
    dict(region="Block A"), dict(series="Block B"), dict(qualifiers="Unit 1"), dict(qualifiers="Unit (1)"),
    dict(region="Operational Beds"), dict(region="Beds Target"), dict(region="First Block"), dict(region="First Line"),
    dict(region="Line 1"), dict(region="Pune", entity="Total"), dict(region="Pune", entity=" ")])
@pytest.mark.parametrize("scope", [None, "company"])
def test_count_of_one_place_never_stands_beside_a_company_total(db, scope, where, flip, manual):
    kw = dict(metric="Beds", unit="beds", currency=None)
    if manual:
        a = _man(SHA_A, amount="500", scope="company", **kw)
        b = _man(SHA_B, amount="200", scope=scope, **kw, **where)
    else:
        a = _fact(db, 1, amount="500", scope_value="company", basis_value=None, **kw)
        b = _fact(db, 2, amount="200", scope_value=scope, basis_value=None, **kw)
        _reader_row(db, b, **where)
        a, b = _ids(a, b)
    for op, k in (("delta", ON), ("rank", dict(as_of=AS_OF))):
        r = _calc(db, op, [b, a] if flip else [a, b], **k)
        assert any("across_companies" in c for c in r.get("checks_failed") or []), (op, r.get("checks_failed"))


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("one,two,ok", [
    (dict(region="Europe segment"), dict(region="Asia segment"), False),
    (dict(region="Segment"), dict(region="Segment"), False),
    (dict(entity="Segment"), dict(entity="Segment"), False),
    (dict(region="Delhi Hospital"), dict(region="Pune Hospital"), False),
    (dict(region="Exports only"), dict(), False),
    (dict(region="Revenue from Top 10"), dict(), False),
    (dict(region="Cash sales"), dict(), False),
    (dict(region="Revenue (INR Cr, Exports)"), dict(region="Revenue (INR Cr)"), False),
    (dict(region="Revenue (INR Cr)"), dict(region="Revenue (Rs. In Cr)"), True),
    (dict(entity="Cash sales"), dict(), False),
    (dict(region="Cements table"), dict(region="Turbines table"), False),
    (dict(region="Line II"), dict(), False),
    (dict(region="Top right panel, Q4 & 12M FY26 bar chart"), dict(region="P&L: Revenue / Mar-26"), True),
    (dict(region="Beta Cements - 31st March, 2026"), dict(), False),
    (dict(region="Alpha Turbines - 31st March, 2026"), dict(region="Net Sales, FY 2025-26"), True),
    (dict(region="Consolidated Profit & Loss table, Q4 FY26 column"), dict(region="Key Highlights, Q4 FY26 bar"), True),
    (dict(qualifiers="*After elimination of inter company transactions; scale from page heading"), dict(), True),
    (dict(qualifiers="after elimination of inter-segment transactions"), dict(), False),
])
def test_headings_must_hold_only_neutral_words(db, one, two, ok, manual):
    if manual:
        pair = [_man(SHA_A, amount="500", **one), _man(SHA_B, amount="200", **two)]
    else:
        ids = [_fact(db, 1, metric=REV, amount="500"), _fact(db, 2, metric=REV, amount="200")]
        for f, cols in zip(ids, (one, two)):
            if cols:
                _reader_row(db, f, **cols)
        pair = _ids(*ids)
    for inputs in (pair, pair[::-1]):
        for op, k in (("delta", ON), ("rank", dict(as_of=AS_OF))):
            assert _calc(db, op, inputs, **k)["comparable"] is ok, op


def test_a_name_of_only_whole_words_is_no_proof_for_a_count(db):
    kw = dict(metric="Beds", unit="beds", currency=None, basis_value=None)
    a, b = _fact(db, 1, amount="500", scope_value="company", **kw), _fact(db, 2, amount="200", scope_value=None, **kw)
    _reader_row(db, b, entity="Total")
    r = _calc(db, "rank", _ids(a, b), as_of=AS_OF)
    assert any(c.startswith("whole_company_not_proven") for c in r["checks_failed"])


def test_a_lost_footnote_refuses_between_companies(db):
    a, b = _fact(db, 1, metric="PAT", amount="500"), _fact(db, 2, metric="PAT", amount="200")
    assert _calc(db, "delta", _ids(a, b), **ON)["comparable"] is True
    twin = _fact(db, 2, metric="PAT", amount="200", qualifiers="** before exceptional items")
    r = _calc(db, "delta", _ids(a, b), **ON)
    assert f"note_lost_across_companies:operand 2 = adjusted_in_fact_{twin}" in r["checks_failed"]
    _reader_row(db, twin, qualifiers=None)
    assert _calc(db, "delta", _ids(a, b), **ON)["comparable"] is True
    _reader_row(db, a, other="column=Q4; footnote=**")
    r = _calc(db, "rank", _ids(a, b), as_of=AS_OF)
    assert "note_lost_across_companies:operand 1 = footnote_text_missing" in r["checks_failed"]


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("title,ok", [("Exports only", False), ("Consolidated Financial Highlights - Q4 FY26", True)])
def test_the_slide_title_counts(db, title, ok, manual):
    import sqlite3
    a, b = _fact(db, 1, metric=REV, amount="500"), _fact(db, 2, metric=REV, amount="200")
    con = sqlite3.connect(db)
    n = con.execute("UPDATE page SET slide_heading=? WHERE deck_id=1 AND page=1", (title,)).rowcount
    con.commit()
    con.close()
    assert n == 1
    pair = [_man(SHA_A, amount="500"), _man(SHA_B, amount="200")] if manual else _ids(a, b)
    for inputs in (pair, pair[::-1]):
        assert _calc(db, "delta", inputs, **ON)["comparable"] is ok


def test_a_lost_footnote_refuses_for_manual_inputs_too(db):
    pair = [_man(SHA_A, metric="PAT", amount="1,500"), _man(SHA_B, metric="PAT", amount="200")]
    assert _calc(db, "delta", pair, **ON)["comparable"] is True
    marked = [{**pair[0], "other": "footnote=**"}, pair[1]]
    assert "note_lost_across_companies:operand 1 = footnote_text_missing" in _calc(db, "delta", marked, **ON)["checks_failed"]
    twin = _fact(db, 1, metric="PAT", amount="1500", qualifiers="before exceptional items")
    r = _calc(db, "delta", pair, **ON)
    assert f"note_lost_across_companies:operand 1 = adjusted_in_fact_{twin}" in r["checks_failed"]


@pytest.mark.parametrize("manual", [False, True])
def test_current_never_stands_beside_non_current(db, manual):
    kw = dict(metric="Borrowings", period="Mar-26", period_type="point", period_start=None)
    a, b = _fact(db, 1, amount="500", **kw), _fact(db, 2, amount="200", **kw)
    _reader_row(db, a, region="Consolidated Balance Sheet - Non Current Liabilities - Financial liabilities")
    _reader_row(db, b, region="Consolidated Balance Sheet - Current liabilities", other="parent=liabilities (current)")
    pair = [_man(SHA_A, amount="500", **kw), _man(SHA_B, amount="200", **kw)] if manual else _ids(a, b)
    for inputs in (pair, pair[::-1]):
        r = _calc(db, "rank", inputs, as_of=AS_OF)
        assert any(c.startswith("maturity_mismatch_across_companies") for c in r["checks_failed"])
    _reader_row(db, a, region="Consolidated Balance Sheet - Current liabilities - Financial liabilities")
    r = _calc(db, "rank", pair, as_of=AS_OF)
    assert not any("across_companies" in c for c in r.get("checks_failed") or [])


@pytest.mark.parametrize("label", ["Non - Current Liabilities", "Non\u2011Current Liabilities", "Noncurrent Liabilities", "Long\u2013term borrowings"])
def test_maturity_in_any_hyphen_spelling(db, label):
    kw = dict(metric="Borrowings", period="Mar-26", period_type="point", period_start=None)
    a, b = _fact(db, 1, amount="500", **kw), _fact(db, 2, amount="200", **kw)
    _reader_row(db, a, other=f"parent={label}")
    _reader_row(db, b, other="parent=Current Liabilities")
    for inputs in (_ids(a, b), _ids(b, a)):
        r = _calc(db, "rank", inputs, as_of=AS_OF)
        assert any(c.startswith("maturity_mismatch_across_companies") for c in r["checks_failed"])


def _slide_text(db, sha, text):
    import sqlite3, zlib
    con = sqlite3.connect(db)
    did = con.execute("SELECT id FROM deck WHERE LOWER(sha256)=?", (sha.lower(),)).fetchone()[0]
    n = con.execute("UPDATE page SET text=? WHERE deck_id=? AND page=1", (zlib.compress(text.encode()), did)).rowcount
    con.commit(); con.close()
    assert n == 1


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("metric,text,refused", [
    ("Profit Before Tax", "PBT & PAT includes continuing operations, before exceptional items, after share in JV", True),
    ("PAT", "EBITDA and PBT is before exceptional items, and PAT is for continuing operations", False),
    ("PAT", "Operational PBT* / PAT\n* Excluding Exceptional Item", False),
    ("Profit Before Tax", "Profit before Exceptional Items and Tax 700\nExceptional items 200\nProfit before Tax 500", False),
    ("Profit Before Tax", "*Adjusted EBITDA,PBT & PAT excludes one-time expenses ~ 839 Mn\nAdjusted PBT", False),
    ("PAT", "Adjusted PAT ^\n^excluding exceptional items", False),
    ("PAT", "PAT\n^ Excluding one\u2013time items", True),
    ("PAT", "EBITDA excludes one-time expenses; PAT excludes exceptional items", True),
    ("PAT", "EBITDA excludes one-time expenses; revenue includes scrap", False),
    ("PAT", "Note: PAT is before\nexceptional items", True),
    ("PAT", "Note: PAT excludes one time expenses", True),
    ("PAT", "Note: Adjusted EBITDA rose 10%; PAT excludes exceptional items", True),
    ("PAT", "Note: PAT is shown\nBefore Exceptional Items", True),
    ("PAT", "Note: PAT is shown\nPrior to exceptional items", True),
    ("PAT", "Note: Adjusted EBITDA rose 10%, while PAT excludes exceptional items", True),
    ("PAT", "Note: Adjusted EBITDA rose 10%, and PAT excludes exceptional items", True),
    ("Total Income", "PBT & PAT are before exceptional items", False),
])
def test_slide_note_on_exceptional_items(db, metric, text, refused, manual):
    a, b = _fact(db, 1, metric=metric, amount="500"), _fact(db, 2, metric=metric, amount="200")
    _slide_text(db, SHA_A, text)
    pair = [_man(SHA_A, metric=metric, amount="500"), _man(SHA_B, metric=metric, amount="200")] if manual else _ids(a, b)
    for inputs in (pair, pair[::-1]):
        r = _calc(db, "rank", inputs, as_of=AS_OF)
        hit = any("slide_note_leaves_out" in c for c in r.get("checks_failed") or [])
        assert hit == refused, r


_SHEET = """Non - Current Assets
Property 900
(d) Investments
484
Current Assets
Inventories 70
()  Investments
513
"""


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("amount,other_sheet,computes", [
    ("484", "Current Assets\nInvestments 200", False),
    ("513", "Current Assets\nInvestments 200", True),
    ("513", "Key figures\nInvestments 200", False),       # one side does not say
    ("999", "Current Assets\nInvestments 200", False),    # the line cannot be placed
    ("513", "Non - Current Assets\n900\nInventories\n70\nInvestments\n200", False),             # a subtotal is no heading
    ("513", "Current Assets\nNon-current Assets   Non-current Liabilities\nInvestments 200", False),
    ("513", "Current Assets\nNon-current Assets 900\nInvestments 200", False),
    ("513", "Non-current Assets\n\n900\nInventories 70\nInvestments 200\nCash 30", False),       # blank line between
])
def test_section_of_the_balance_sheet_from_the_slide(db, amount, other_sheet, computes, manual):
    kw = dict(metric="Investments", period="Mar-26", period_type="point", period_start=None)
    a, b = _fact(db, 1, amount=amount, **kw), _fact(db, 2, amount="200", **kw)
    _slide_text(db, SHA_A, _SHEET)
    _slide_text(db, SHA_B, other_sheet)
    pair = [_man(SHA_A, amount=amount, **kw), _man(SHA_B, amount="200", **kw)] if manual else _ids(a, b)
    for inputs in (pair, pair[::-1]):
        r = _calc(db, "rank", inputs, as_of=AS_OF)
        assert any(c.startswith("maturity_mismatch") for c in r.get("checks_failed") or []) != computes, r


@pytest.mark.parametrize("other,refused", [
    (dict(metric="Profit after tax", amount="480"), "other_value"),            # owners' share against the total
    (dict(metric="Profit for the period (V)", amount="480"), "other_value"),
    (dict(metric="(xi) Profit after tax (IX-X)", amount="480"), "other_value"),
    (dict(metric="PAT", amount="500.4"), None),                                # rounding
    (dict(metric="PAT", amount="500", basis_value="standalone"), "also_printed_as_standalone"),
    (dict(metric="PAT", amount="500", basis_value="standalone", page=1), None),    # one table, small subsidiary
    (dict(metric="PAT", amount="430", basis_value="standalone"), None),
    (dict(metric="PAT margin", amount="480"), None),
    (dict(metric="PAT", amount="480", entity="Cement"), None),
    (dict(metric="PAT", amount="480", period_start=None), None),
])
def test_a_deck_that_prints_the_figure_twice(db, other, refused):
    kw = dict(metric="PAT", unit="Rs. Cr", currency="INR")
    a, b = _fact(db, 1, amount="500", **kw), _fact(db, 2, amount="200", **kw)
    c = _fact(db, 1, amount="1", **kw)
    _reader_row(db, c, **{"page": 2, **other})
    for inputs in (_ids(a, b), _ids(b, a)):
        r = _calc(db, "rank", inputs, as_of=AS_OF)
        hit = [x for x in r.get("checks_failed") or [] if x.startswith("deck_contradicts_itself")]
        assert bool(hit) == bool(refused) and (not refused or refused in hit[0]), r


@pytest.mark.parametrize("other,refused", [
    (dict(metric="Total income"), True),                      # a standalone chart under a consolidated headline
    (dict(metric="Net sales"), True),
    (dict(metric="Total income", amount="430"), False),       # the usual parent figure
    (dict(metric="Total income", basis_value="consolidated"), False),
    (dict(metric="Total expenses"), False),
    (dict(metric="Other income"), False),
    (dict(metric="Revenue growth"), False),
])
def test_revenue_that_is_the_total_income_of_the_other_basis(db, other, refused):
    a, b = _fact(db, 1, metric="Revenue", amount="500"), _fact(db, 2, metric="Revenue", amount="200")
    c = _fact(db, 1, metric="Revenue", amount="1")
    _reader_row(db, c, **{"page": 2, "amount": "500", "basis_value": "standalone", **other})
    for op, kw in (("rank", dict(as_of=AS_OF)), ("delta", ON)):
        for inputs in (_ids(a, b), _ids(b, a)):
            r = _calc(db, op, inputs, **kw)
            hit = [x for x in r.get("checks_failed") or [] if x.startswith("deck_contradicts_itself")]
            assert bool(hit) == refused and r["comparable"] is not refused, (r.get("checks_failed"), r.get("reason"))


_QUARTERS = (("2025-04-01", "2025-06-30"), ("2025-07-01", "2025-09-30"), ("2025-10-01", "2025-12-31"))


def _quarter(q):
    return dict(period=f"Q{q + 1} FY26", period_start=_QUARTERS[q][0], period_end=_QUARTERS[q][1])


def _line(db, page, basis, amounts, metric="Total income", **kw):
    """One printed line of company 1: {quarter number: amount}."""
    out = {q: _fact(db, 1, page=page, metric=metric, amount=amount, basis_value=basis, **_quarter(q), **kw)
           for q, amount in amounts.items()}
    return out


@pytest.mark.parametrize("own_page,asked,refused", [
    ({1: "900", 2: "950"}, 0, True),               # only the neighbours prove that the bars are standalone
    ({1: "900", 2: "950"}, 2, True),
    ({1: "900", 2: "700"}, 2, False),              # both bases print the same amount in this quarter
    ({0: "500", 1: "900", 2: "950"}, 0, False),
    ({}, 0, False),                                # nothing printed for the own basis: a neighbour proves nothing
])
def test_a_chart_that_tracks_the_other_basis(db, own_page, asked, refused):
    chart = _line(db, 1, "consolidated", {0: "500", 1: "600", 2: "700"}, metric="Revenue")
    _line(db, 13, "standalone", {1: "600", 2: "700"})
    _line(db, 18, "consolidated", own_page)
    b = _fact(db, 2, metric="Revenue", amount="200", **_quarter(asked))
    for inputs in (_ids(chart[asked], b), _ids(b, chart[asked])):
        r = _calc(db, "rank", inputs, as_of=AS_OF)
        hit = [x for x in r.get("checks_failed") or [] if x.startswith("deck_contradicts_itself")]
        assert bool(hit) == refused and r["comparable"] is not refused, (r.get("checks_failed"), r.get("reason"))


def test_the_statement_stays_when_the_chart_is_the_odd_one(db):
    _line(db, 6, "consolidated", {1: "600", 2: "700"}, metric="Revenue")
    statement = _line(db, 1, "standalone", {1: "600", 2: "700"})
    _line(db, 18, "consolidated", {1: "900", 2: "950"})
    b = _fact(db, 2, metric="Total income", amount="200", basis_value="standalone", **_quarter(2))
    r = _calc(db, "rank", _ids(statement[2], b), as_of=AS_OF)
    assert r["comparable"] is True, (r.get("checks_failed"), r.get("reason"))


def test_unusable_first_input_refuses_instead_of_crashing(db):
    a = _fact(db, 1, metric=REV, amount="abc", reader_status="unreadable")
    b = _fact(db, 2, metric=REV, amount="200")
    for k in (ON, dict(as_of=AS_OF)):
        assert _calc(db, "delta", _ids(a, b), **k)["comparable"] is False


def test_unflagged_comparison_text_is_unchanged(db):
    r = _calc(db, "delta", _pair(db), as_of=AS_OF)
    assert "for the same measure, as a difference" in r["comparison"]


def test_only_two_different_known_companies(db):
    a, b = _fact(db, 3, metric=REV, amount="5"), _fact(db, 4, metric=REV, amount="2")
    r = _calc(db, "delta", _ids(a, b), **ON)
    assert "across_companies_needs_two_known_companies" in r["checks_failed"]


def test_only_for_delta_with_two_inputs_and_a_real_true(db):
    for op, inputs, flag in (("pct_change", _pair(db), True), ("delta", _pair(db) + _pair(db)[:1], True), ("delta", _pair(db), "yes")):
        with pytest.raises(ValueError):
            _calc(db, op, inputs, as_of=AS_OF, across_companies=flag)


def test_rank_checks_apply_to_the_difference_too(db):
    pair = _pair(db, qualifiers="excluding exceptional items")
    ranked = _calc(db, "rank", pair, as_of=AS_OF)
    r = _calc(db, "delta", pair, **ON)
    assert set(ranked.get("checks_failed") or []) <= set(r.get("checks_failed") or [])
    assert r["comparable"] is False or ranked["comparable"] is True


# ---- needless refusals (24 Dec 2026): each is lifted only by a positive proof -------------------------------

SLOGAN = '"With disciplined execution, Alpha Turbines Ltd continues to strengthen its position"'


def _title(db, page, title):
    import sqlite3
    con = sqlite3.connect(db)
    n = con.execute("UPDATE page SET slide_heading=? WHERE deck_id=1 AND page=?", (title, page)).rowcount
    con.commit()
    con.close()
    assert n == 1


@pytest.mark.parametrize("title,ok", [
    ("ATL: Consolidated Financial Highlights Q2-26 Y-o-Y", True),
    ("ATL: Turbine Services Highlights Q2-26", False),
    ("AEL: Consolidated Financial Highlights", False),  # another company's initials
    ("BT: Consolidated Financial Highlights", False),   # two letters may be anything
])
def test_the_issuers_own_initials_are_its_name(db, title, ok):
    ids = _pair(db)
    _title(db, 1, title)
    r = _calc(db, "delta", ids, **ON)
    assert r["comparable"] is ok, r.get("checks_failed")


@pytest.mark.parametrize("other,ok", [
    (dict(), True),
    (dict(period="Q4-26"), True),              # printed otherwise, the same quarter
    (dict(amount="501"), False),
    (dict(basis_value="standalone"), False),
    (dict(period="Q3 FY26"), False),
    (dict(metric="Other income"), False),
    (dict(scope_value="segment", scope_name="Turbines"), False),
    (None, False),
])
def test_a_slogan_over_the_table_needs_the_same_figure_on_a_whole_company_page(db, other, ok):
    a, b = _pair(db)[0]["fact_id"], None
    ids = [dict(fact_id=a), dict(fact_id=_fact(db, 2, metric=REV, amount="200"))]
    _reader_row(db, a, entity="Alpha Turbines Ltd")
    _title(db, 1, SLOGAN)
    if other is not None:
        c = _fact(db, 1, **{"metric": REV, "amount": "500", **other})
        import sqlite3
        con = sqlite3.connect(db)
        con.execute("INSERT OR IGNORE INTO page(deck_id,page,slide_heading) VALUES(1,2,'Consolidated Financial Highlights')")
        con.execute("UPDATE page SET slide_heading='Consolidated Financial Highlights' WHERE deck_id=1 AND page=2")
        con.execute("UPDATE fact SET page=2 WHERE id=?", (c,))
        con.commit()
        con.close()
    r = _calc(db, "delta", ids, **ON)
    assert r["comparable"] is ok, r.get("checks_failed")


@pytest.mark.parametrize("labels,ok", [
    (("PAT", REV, "PAT", "Net Sales"), True),
    (("PAT", REV, "PAT", "Net turnover"), True),
    (("PAT", REV, "PAT", "Gross sales"), False),
    (("PAT", REV, "PAT", "Net revenue"), False),        # a lender's net revenue is after interest
    (("Profit for the period (V) = (III - IV)", REV, "Profit After Tax", REV), True),
    (("Profit for the year (IX)", REV, "PAT", REV), True),
    (("Profit for the period before tax (V) = (III - IV)", REV, "PAT", REV), False),
])
def test_margins_of_two_companies_under_their_own_plain_names(db, labels, ok):
    ids = _ids(*(_fact(db, 1 + i // 2, metric=m, amount=x) for i, (m, x) in enumerate(zip(labels, ("50", "500", "10", "200")))))
    r = _calc(db, "margin_delta", ids, as_of=AS_OF)
    assert r["comparable"] is ok, r.get("checks_failed")
    if ok:
        assert float(r["value"]) == 5 and r["max_confidence"] == "cautious"


def _statement(db, deck, page=1, **rows):
    names = dict(other="Other Income", total="Total Income", spent="Total Expenses", interest="Finance Costs",
                 wear="Depreciation and Amortization", pbt="PBT", share="Share of profit in JVs and Associates", gross="Gross Profit", rent="Rent", wages="Employee Expenses")
    for key, amount in rows.items():
        _fact(db, deck, metric=names[key], amount=amount)


IN, OUT = "includes other income", "leaves other income out"


@pytest.mark.parametrize("one,two,refused", [
    (dict(total="600", spent="550", other="40"), "2. EBITDA = profit plus finance costs excluding other income.", (IN, OUT)),  # INDIACEM, GLAND
    (dict(total="600", spent="550", other="40"), "", (IN, "not stated")),
    (dict(total="600", spent="510", other="40"), "EBITDA before other Income", None),      # both leave it out
    (dict(total="600", spent="550", other="40"), "*EBITDA Includes Other Income", None),   # both include it
    (dict(interest="10", wear="20", pbt="20", other="40"), "EBITDA excluding other income", (IN, OUT)),
    (dict(interest="10", wear="20", pbt="26", share="6", other="40"), "EBITDA excluding other income", (IN, OUT)),
    (dict(interest="10", wear="20", pbt="60", other="40"), "EBITDA includes other income", (OUT, IN)),
    (dict(total="600", spent="530", other="40"), "EBITDA excluding other income", ("not stated", OUT)),  # the sums prove nothing
    # PRIVISCL, TEGA: the costs stand one by one between the income and EBITDA
    (dict(other="40", total="600", gross="300", rent="250", wages="300"), "EBITDA excluding other income", (IN, OUT)),
    (dict(other="40", total="600", rent="250", wages="260"), "EBITDA includes other income", (OUT, IN)),
    ({}, "PAT excluding other income", None),
])
def test_ebitda_with_other_income_never_stands_beside_one_without(db, one, two, refused):
    listed = "rent" in one
    if listed:  # the lines keep their order on the slide
        _statement(db, 1, **one)
    ids = _ids(_fact(db, 1, metric="EBITDA", amount="50"), _fact(db, 1, metric="Net Sales", amount="500"),
               _fact(db, 2, metric="EBITDA", amount="10"), _fact(db, 2, metric=REV, amount="200"))
    if not listed:
        _statement(db, 1, **one)
    if two:
        _slide_text(db, SHA_B, two)
    for inputs, sides in ((ids, refused), (ids[2:] + ids[:2], refused and refused[::-1])):
        r = _calc(db, "margin_delta", inputs, as_of=AS_OF)
        hit = [c for c in r.get("checks_failed") or [] if c.startswith("ebitda_with_and_without_other_income")]
        assert hit == ([f"ebitda_with_and_without_other_income_across_companies:operand 1 = {sides[0]}; operand 3 = {sides[1]}"]
                       if sides else []), r
        assert r["comparable"] is not bool(sides), r


# ------------------------------------------- a year heading over a balance, one chart without a unit, owners' profit

FY = dict(period="FY26", period_type="year", period_start="2025-04-01", period_end="2026-03-31")


@pytest.mark.parametrize("label,cols,ok", [
    ("Inventories", {}, True),
    ("Net Worth", dict(period="FY 2025-26"), True),
    ("Inventories", dict(period="Q4 FY26"), False),                # a quarter's name is not the year's end
    ("Inventories", dict(period="FY26 average"), False),
    ("Inventories", dict(period_end="2025-09-30"), False),         # not that year's last day
    ("Inventories", dict(period="FY27", period_end="2027-03-31"), False),  # not over when filed
    ("Average Inventories", {}, False),
    ("Net cash from operating activities", {}, False),
    ("Inventory days", {}, False),
    ("Net Debt : Equity", {}, False),
    ("Capital expenditure", {}, False),
])
def test_a_year_over_a_balance_is_that_years_last_day(db, label, cols, ok):
    held = {"metric": label, "period": "FY26", "period_type": "point", "period_start": None, "period_end": "2026-03-31", **cols}
    ids = _ids(_fact(db, 1, amount="200", **held), _fact(db, 1, metric=REV, amount="500", **FY))
    r = _calc(db, "ratio", ids, as_of=AS_OF)
    assert r["comparable"] is ok, r.get("checks_failed")
    if ok:
        assert float(r["value"]) == 0.4 and "point_against_period" in r["not_proven"]
    else:
        assert any("contradicts" in c for c in r["checks_failed"]), r["checks_failed"]


def _bars(db, second=None, **first):
    kw = dict(metric="Discharges", unit=None, currency=None, period_type=None, period_start=None, basis_value=None,
              scope_value=None)
    a = _fact(db, 1, amount="630", period="Q3 FY25", period_end="2024-12-31", **{**kw, **first})
    b = _fact(db, 1, amount="812", period="Q4 FY25", period_end="2025-03-31", **{**kw, **(second or {})})
    for f in (a, b):
        _reader_row(db, f, region="Discharges chart", entity="Cayman Islands")
    return a, b


def test_a_change_on_one_chart_needs_no_unit(db):
    import sqlite3
    import zlib
    con = sqlite3.connect(db)
    chart = b"Cayman Islands\nDischarges\n630\n812\nQ3 FY25\nQ4 FY25"
    con.execute("UPDATE page SET text=? WHERE deck_id=1 AND page=1", (zlib.compress(chart),))
    con.commit()
    con.close()
    r = _calc(db, "pct_change", _ids(*_bars(db)), as_of=AS_OF)
    assert r["comparable"] is True and float(r["value"]) == pytest.approx(28.8889, abs=1e-4)
    assert "unit_not_stated_same_chart" in r["not_proven"]


@pytest.mark.parametrize("second,cols", [
    (dict(metric="Out-Patients"), {}),
    (dict(unit="%"), {}),
    (dict(page=2), {}),
    ({}, dict(region="Out-Patients chart")),
    ({}, dict(region="")),
    ({}, dict(series="IP")),
    ({}, dict(entity="Jamaica")),
    ({}, dict(period="FY25")),      # a year beside a quarter
    ({}, dict(amount="812%")),
    ({}, dict(amount="~812")),
])
def test_without_one_chart_the_unit_is_still_needed(db, second, cols):
    a, b = _bars(db, second)
    if cols:
        _reader_row(db, b, **cols)
    r = _calc(db, "pct_change", _ids(a, b), as_of=AS_OF)
    assert r["comparable"] is False, (second, cols)


def test_one_chart_lets_only_a_percentage_change_through(db):
    a, b = _bars(db)
    for op in ("delta", "ratio"):
        assert _calc(db, op, _ids(a, b), as_of=AS_OF)["comparable"] is False
    c = _fact(db, 2, metric="Discharges", amount="812", unit=None, currency=None, period="Q4 FY25", period_type=None,
              period_start=None, period_end="2025-03-31", basis_value=None, scope_value=None)
    _reader_row(db, c, region="Discharges chart", entity="Cayman Islands")
    assert _calc(db, "pct_change", _ids(a, c), as_of=AS_OF)["comparable"] is False


def _owners(db, *, total="316.72", owners="327.54", share="(10.82)", page=1, own_label="PAT attributable to Company"):
    a = _fact(db, 1, metric="Profit after tax", amount=total, **FY)
    o = _fact(db, 1, metric=own_label, amount=owners, **FY)
    if share:
        _fact(db, 1, metric="PAT attributable to NCI", amount=share, page=page, **FY)
    return a, o


def _other(db, metric="Profit after tax"):
    return _fact(db, 2, metric=metric, amount="200", **FY)


def _twice(r):
    return [c for c in r.get("checks_failed") or [] if c.startswith("deck_contradicts_itself")]


@pytest.mark.parametrize("flip", [False, True])
def test_owners_share_and_the_total_are_two_lines(db, flip):
    a, _ = _owners(db)
    _fact(db, 1, metric="PAT", amount="327.54", page=2, **FY)  # the owners' figure as a chart names it
    b = _other(db)
    r = _calc(db, "delta", _ids(b, a) if flip else _ids(a, b), **ON)
    assert r["comparable"] is True, r.get("checks_failed")
    assert "one_profit_is_the_owners_share_and_the_other_is_not_said_to_be" not in r["not_proven"]


@pytest.mark.parametrize("kw", [
    dict(share=None),                   # nothing explains the difference
    dict(share="(9.00)"),               # the arithmetic does not close
    dict(share="10.82"),                # wrong sign
    dict(page=2),                       # the share is not on that page
    dict(own_label="PAT"),              # one name twice
])
def test_without_the_minority_bridge_it_stays_a_contradiction(db, kw):
    a, _ = _owners(db, **kw)
    assert _twice(_calc(db, "delta", _ids(a, _other(db)), **ON))


def test_a_third_figure_is_still_a_contradiction(db):
    a, _ = _owners(db)
    _fact(db, 1, metric="PAT", amount="300", page=2, **FY)
    assert _twice(_calc(db, "delta", _ids(a, _other(db)), **ON))


def test_owners_figure_passes_only_beside_another_owners_figure(db):
    _, o = _owners(db)
    assert _twice(_calc(db, "delta", _ids(o, _other(db)), **ON))
    r = _calc(db, "delta", _ids(o, _other(db, "Profit attributable to owners")), **ON)
    assert not _twice(r), r.get("checks_failed")


CASH = "Cash and cash equivalents"


def _two_lines(db, one, two, **kw):
    """(metric, amount, qualifiers) of one deck's earlier and later line."""
    old = dict(period="FY25", period_type="year", period_start="2024-04-01", period_end="2025-03-31")
    a = _fact(db, 1, metric=one[0], amount=one[1], qualifiers=one[2] if len(one) > 2 else None, **old, **kw)
    b = _fact(db, 1, metric=two[0], amount=two[1], qualifiers=two[2] if len(two) > 2 else None, **FY, **kw)
    return _ids(a, b)


@pytest.mark.parametrize("one,two", [
    ((CASH, "(1,036)", "shown as a deduction (bracketed)"), (CASH, "1,309")),
    ((CASH, "1,309"), (CASH, "(1,036)")),
    ((CASH, "-1036"), ("Cash & cash equivalents", "1309")),
    (("Borrowings", "(500)"), ("Borrowings", "700")),
    (("Finance Costs", "(50)"), ("Finance Costs", "70")),
    (("Other items", "(50)", "less: deducted"), ("Other items", "70")),
    (("Less: Goodwill", "(50)"), ("Goodwill", "70")),
])
def test_a_deduction_line_never_stands_beside_the_positive_balance(db, one, two):
    ids = _two_lines(db, one, two)
    for op in ("delta", "pct_change", "ratio"):
        r = _calc(db, op, ids, as_of=AS_OF)
        assert any(c.startswith("signs_follow_different_conventions") for c in r.get("checks_failed") or []), (op, r)


@pytest.mark.parametrize("one,two,value", [
    ((CASH, "1,309"), (CASH, "1,036"), -273),
    ((CASH, "(1,309)", "shown as a deduction"), (CASH, "(1,036)", "shown as a deduction"), 273),
    (("Profit after tax", "(50)"), ("Profit after tax", "70"), 120),
    (("Net Debt", "(50)"), ("Net Debt", "70"), 120),
    (("Net Cash", "70"), ("Net Cash", "(50)"), -120),
    (("Net cash from operating activities", "(50)"), ("Net cash from operating activities", "70"), 120),
    (("Cash flow from investing", "(50)"), ("Cash flow from investing", "70"), 120),
    (("Other Equity", "(50)"), ("Other Equity", "70"), 120),
    (("Cash Earnings", "-50"), ("Cash Earnings", "70"), 120),
    (("Revenues", "(50)", "Var vs PY"), ("Revenues", "70", "Var vs PY"), 120),
    (("Taxes", "(50)"), ("Taxes", "70"), 120),
])
def test_one_convention_and_real_negatives_are_computed(db, one, two, value):
    r = _calc(db, "delta", _two_lines(db, one, two), as_of=AS_OF)
    assert r["comparable"] is True, r.get("checks_failed")
    assert float(r["value"]) * (10 if "Cr" in r["unit"] else 1) == pytest.approx(value)


@pytest.mark.parametrize("metric", ["Capital expenditures", "Capital expenditure", "Dividends paid", "Income tax paid",
                                    "Purchase of fixed assets", "Cash outflow"])
def test_one_payment_printed_as_an_outflow_is_not_a_change(db, metric):
    r = _calc(db, "delta", _two_lines(db, (metric, "(1,358)"), (metric, "1,700")), as_of=AS_OF)
    assert any(c.startswith("signs_follow_different") for c in r.get("checks_failed") or []), r


@pytest.mark.parametrize("regions", [("Cash flow table, FY25 column", "Cash flow table, FY26 column"),
                                     ("Cash flow table", "Cash flow table"), ("Net debt table", "Liquidity table"),
                                     (None, None)])
def test_one_table_does_not_prove_the_sign(db, regions):
    ids = _two_lines(db, ("Other items", "(50)"), ("Other items", "70"))
    for i, region in zip(ids, regions):
        _reader_row(db, i["fact_id"], region=region)
    r = _calc(db, "delta", ids, as_of=AS_OF)
    assert any(c.startswith("signs_follow_different") for c in r.get("checks_failed") or []), r


@pytest.mark.parametrize("metric", ["Profit before tax", "PBT", "EBITDA", "Operating Profit", "Exceptional items",
                                    "Other income", "Net Worth", "Net cash used in investing activities", "Cash-flow from operations",
                                    "Cashflows from financing activities", "Free cash flow", "Adjusted free cash flow before capex",
                                    "Net change in cash", "Change in working capital", "Metal price lag", "Share of associates",
                                    "Unallocable income (expense), net", "Tax", "EBITDA margin", "Volume growth"])
def test_an_item_that_can_change_sign_is_computed(db, metric):
    r = _calc(db, "delta", _two_lines(db, (metric, "(50)"), (metric, "70")), as_of=AS_OF)
    assert not any(c.startswith("signs_follow_different") for c in r.get("checks_failed") or []), r


Q3_25 = dict(period="Q3 FY25", period_type="quarter", period_start="2024-10-01", period_end="2024-12-31")
Q3_26 = dict(period="Q3 FY26", period_type="quarter", period_start="2025-10-01", period_end="2025-12-31")
SPAN = dict(period="Q3FY25 to Q3FY26", period_type=None, period_start=None, period_end=None)
NONE = dict(period=None, period_type=None, period_start=None, period_end=None)


def _chart(db, rows, region="Sales Bridge", deck=1):
    """(amount, period columns, series) left to right, all named Sales in one chart."""
    ids = []
    for amount, period, series in rows:
        ids.append(_fact(db, deck, metric="Sales", amount=amount, unit="INR Cr", **period))
        _reader_row(db, ids[-1], region=region, series=series)
    return ids


def _tata(db, **kw):
    return _chart(db, [("3,590", Q3_25, "Q3 FY25"), ("278", SPAN, "Volume & Mix"), ("(318)", SPAN, "Price"),
                       ("3,550", Q3_26, "Q3 FY26")], **kw)


def _not_a_level(r):
    return any(c.startswith("bridge_step_is_not_a_level") for c in r.get("checks_failed") or [])


@pytest.mark.parametrize("op", ["delta", "pct_change"])
@pytest.mark.parametrize("pair", [(0, 1), (0, 2), (3, 2), (1, 2)])
def test_a_bridge_step_is_not_a_level(db, op, pair):
    ids = _tata(db)
    r = _calc(db, op, _ids(*(ids[i] for i in pair)), as_of=AS_OF)
    assert r["comparable"] is False and _not_a_level(r), r


def test_the_two_ends_of_a_bridge_compare(db):
    ids = _tata(db)
    r = _calc(db, "delta", _ids(ids[0], ids[3]), as_of=AS_OF)
    assert r["comparable"] is True and float(r["value"]) == -40, r


def test_a_chart_that_adds_up_is_a_bridge_without_saying_so(db):
    ids = _chart(db, [("100", Q3_25, None), ("30", NONE, "Volume"), ("(20)", NONE, "Price"), ("110", Q3_26, None)],
                 region="Sales chart")
    r = _calc(db, "delta", _ids(ids[0], ids[1]), as_of=AS_OF)
    assert _not_a_level(r), r
    assert float(_calc(db, "delta", _ids(ids[0], ids[3]), as_of=AS_OF)["value"]) == 10


def test_a_time_series_that_happens_to_add_up_is_not_a_bridge(db):
    q4 = dict(period="Q4 FY25", period_type="quarter", period_start="2025-01-01", period_end="2025-03-31")
    q1 = dict(period="Q1 FY26", period_type="quarter", period_start="2025-04-01", period_end="2025-06-30")
    ids = _chart(db, [("10", Q3_25, None), ("5", q4, None), ("7", q1, None), ("22", Q3_26, None)], region="Sales chart")
    r = _calc(db, "delta", _ids(ids[0], ids[3]), as_of=AS_OF)
    assert not _not_a_level(r) and float(r["value"]) == 12, r
    assert not _not_a_level(_calc(db, "delta", _ids(ids[0], ids[1]), as_of=AS_OF))


@pytest.mark.parametrize("one,two", [
    (("Price", "Sales Bridge QoQ", 1), ("Price", "Sales Bridge YoY", 1)),        # same driver, two bridges
    (("Price", "Sales Bridge", 3), ("Price", "Sales Bridge", 4)),                # same driver, two decks
    (("Price", "Sales Bridge", 1), ("Volume", "Sales Bridge YoY", 1)),
    (("Price", "Sales Bridge", 1), ("Price", "Sales Bridge", 1)),                # one chart: two different steps
    ((None, "Sales Bridge QoQ", 1), (None, "Sales Bridge YoY", 1)),              # no driver named
])
def test_a_step_never_computes_even_beside_the_same_named_driver(db, one, two):
    ids = [_chart(db, [(amount, SPAN, series)], region=region, deck=deck)[0]
           for amount, (series, region, deck) in (("20", one), ("30", two))]
    r = _calc(db, "delta", _ids(*ids), as_of=AS_OF)
    assert _not_a_level(r), r


def test_a_business_called_bridges_is_not_a_bridge_chart(db):
    ids = _chart(db, [("38", NONE, None), ("63", NONE, None)], region="Defence and Bridges BU table")
    assert not _not_a_level(_calc(db, "delta", _ids(*ids), as_of=AS_OF))


YTD25 = dict(period="YTDFY25", period_type=None, period_start=None, period_end=None)
YTD26 = dict(period="YTDFY26", period_type=None, period_start=None, period_end=None)
SPAN_YTD = dict(period="YTDFY25 to YTDFY26", period_type=None, period_start=None, period_end=None)
BRIDGE_REASON = "a step of a bridge chart; its direction may be shown only by colour"


def _metric_chart(db, metric, rows, region="EBITDA Bridge", deck=1, page=1):
    ids = []
    for amount, period, series, qualifiers in rows:
        ids.append(_fact(db, deck, metric=metric, amount=amount, unit="INR Cr", page=page, **period))
        _reader_row(db, ids[-1], region=region, series=series, qualifiers=qualifiers)
    return ids


def _review16_ebitda(db, deck=1, page=1):
    """Deck 45 p8: 1,626 + 7 - 287 + 185 = 1,531; 287 printed unsigned, arithmetic proves it negative."""
    return _metric_chart(db, "EBITDA", [
        ("1,626", YTD25, "YTDFY25", "opening bar of the bridge"),
        ("7", SPAN_YTD, "Volume & Mix", "green bridge bar (increase)"),
        ("287", SPAN_YTD, "Price*", "red bridge bar (decrease); figure printed without a sign or brackets"),
        ("185", SPAN_YTD, "Fixed Cost", "green bridge bar (increase)"),
        ("1,531", YTD26, "YTDFY26", "closing bar of the bridge"),
    ], region="EBITDA Bridge", deck=deck, page=page)


def _bridge_reason(r):
    return " ".join(r.get("checks_failed") or [])


@pytest.mark.parametrize("op", ["ratio", "rank"])
@pytest.mark.parametrize("pair", [(0, 1), (3, 2), (1, 2)])
def test_a_step_takes_part_in_no_operation(db, op, pair):
    ids = _tata(db)
    r = _calc(db, op, _ids(*(ids[i] for i in pair)), as_of=AS_OF)
    assert r["comparable"] is False and _not_a_level(r), r
    assert BRIDGE_REASON in _bridge_reason(r), r


def test_a_step_takes_part_in_quarter_shift(db):
    a = _fact(db, 1, metric="Sales", amount="100", unit="INR Cr", **Q3_25)
    b = _fact(db, 1, metric="Sales", amount="110", unit="INR Cr", **Q3_26)
    _reader_row(db, a, region="Sales Bridge", qualifiers="bridge step of the waterfall")
    _reader_row(db, b, region="Sales Bridge", qualifiers="closing bar")
    r = _calc(db, "quarter_shift", _ids(a, b), as_of=AS_OF)
    assert r["comparable"] is False and _not_a_level(r), r
    assert BRIDGE_REASON in _bridge_reason(r), r


def test_two_price_steps_across_bridges_refuse(db):
    # [38487,38503] and [46438,38503]: same named driver, different charts or spans.
    a = _review16_ebitda(db, deck=3)
    b = _review16_ebitda(db, deck=4)
    c = _review16_ebitda(db, page=2)
    for x, y in ((a[2], b[2]), (c[2], b[2]), (a[1], b[1])):
        r = _calc(db, "delta", _ids(x, y), as_of=AS_OF)
        assert r["comparable"] is False and _not_a_level(r), r
        assert BRIDGE_REASON in _bridge_reason(r), r


def test_a_step_is_no_ratio_input(db):
    # Ratio [38503,38499]: a negative EBITDA contribution over closing sales.
    ids = _review16_ebitda(db)
    sales = _fact(db, 1, metric="Sales", amount="11,146", unit="INR Cr", **YTD26)
    _reader_row(db, sales, region="Sales Bridge", series="YTDFY26", qualifiers="closing bar of the bridge")
    r = _calc(db, "ratio", _ids(ids[2], sales), as_of=AS_OF)
    assert r["comparable"] is False and _not_a_level(r), r
    assert BRIDGE_REASON in _bridge_reason(r), r


def test_the_review16_ends_still_compare_and_steps_never_do(db):
    ids = _review16_ebitda(db)
    r = _calc(db, "delta", _ids(ids[0], ids[4]), as_of=AS_OF)
    assert r["comparable"] is True and float(r["value"]) == -95, r
    for x in (ids[1], ids[2], ids[3]):
        bad = _calc(db, "delta", _ids(ids[0], x), as_of=AS_OF)
        assert bad["comparable"] is False and _not_a_level(bad), bad


def test_mixed_chart_two_sign_sets_has_no_proven_direction():
    from reality_engine.scripts.deck_second_order.calculate_tool import _adds_up, _proven_bridge_signs
    rows = [
        {"id": 1, "amount": "100", "unit": "INR Cr", "period": "Q3 FY25", "metric": "Sales",
         "qualifiers": "opening bar", "series": "Q3 FY25"},
        {"id": 2, "amount": "20", "unit": "INR Cr", "period": None, "metric": "Sales",
         "qualifiers": "green bridge bar", "series": "Volume"},
        {"id": 3, "amount": "20", "unit": "INR Cr", "period": None, "metric": "Sales",
         "qualifiers": "green bridge bar", "series": "Price"},
        {"id": 4, "amount": "100", "unit": "INR Cr", "period": "Q3 FY26", "metric": "Sales",
         "qualifiers": "closing bar", "series": "Q3 FY26"},
    ]
    assert _adds_up(rows) == {2, 3}
    assert _proven_bridge_signs(rows) == {}


def test_the_arithmetic_proves_the_review16_directions_without_changing_values():
    from reality_engine.scripts.deck_second_order.calculate_tool import _adds_up, _proven_bridge_signs
    rows = [
        {"id": 1, "amount": "1,626", "unit": "INR Cr", "period": "YTDFY25", "metric": "EBITDA",
         "qualifiers": "opening bar of the bridge", "series": "YTDFY25"},
        {"id": 2, "amount": "7", "unit": "INR Cr", "period": "YTDFY25 to YTDFY26", "metric": "EBITDA",
         "qualifiers": "green bridge bar (increase)", "series": "Volume & Mix"},
        {"id": 3, "amount": "287", "unit": "INR Cr", "period": "YTDFY25 to YTDFY26", "metric": "EBITDA",
         "qualifiers": "red bridge bar (decrease); figure printed without a sign or brackets", "series": "Price*"},
        {"id": 4, "amount": "185", "unit": "INR Cr", "period": "YTDFY25 to YTDFY26", "metric": "EBITDA",
         "qualifiers": "green bridge bar (increase)", "series": "Fixed Cost"},
        {"id": 5, "amount": "1,531", "unit": "INR Cr", "period": "YTDFY26", "metric": "EBITDA",
         "qualifiers": "closing bar of the bridge", "series": "YTDFY26"},
    ]
    assert _adds_up(rows) == {2, 3, 4}
    assert _proven_bridge_signs(rows) == {2: 1, 3: -1, 4: 1}
    assert rows[2]["amount"] == "287"


def test_a_subtotal_row_is_not_a_step(db):
    ids = _metric_chart(db, "Sales", [
        ("3,590", Q3_25, "Q3FY25", "opening bar of the bridge"),
        ("278", SPAN, "Volume & Mix", "green bridge bar (increase)"),
        ("3,868", SPAN, "Subtotal", "subtotal of the bridge"),
    ], region="Sales Bridge")
    sub = _calc(db, "delta", _ids(ids[0], ids[2]), as_of=AS_OF)
    assert not _not_a_level(sub), sub
    step = _calc(db, "delta", _ids(ids[0], ids[1]), as_of=AS_OF)
    assert _not_a_level(step), step


@pytest.mark.parametrize("op", ["delta", "ratio"])
@pytest.mark.parametrize("region,steps", [
    ("Revenue Build-up FY26 chart", [("1,034", None), ("1,533", None), ("120", None), ("170", None)]),
    ("Revenue chart", [("1,034", None), ("1,533", None), ("120", None), ("170", None)]),     # nothing said: exact sum
    ("Revenue Build-up FY26 chart", [("3,034", None), ("177", None)]),                       # a fall shown by colour
    ("Revenue by driver", [("900", "Increase"), ("77", "Decrease")]),                        # legend, no exact sum
])
def test_a_step_labelled_with_the_closing_period_is_still_a_step(db, op, region, steps):
    ids = _chart(db, [("10,224", Q3_25, "Total"), *((a, Q3_26, s) for a, s in steps), ("13,081", Q3_26, "Total")],
                 region=region)
    for step in ids[1:-1]:
        assert _not_a_level(_calc(db, op, _ids(ids[0], step), as_of=AS_OF))
        assert _not_a_level(_calc(db, op, _ids(step, ids[-1]), as_of=AS_OF))
    assert float(_calc(db, "delta", _ids(ids[0], ids[-1]), as_of=AS_OF)["value"]) == 2857


def test_stacked_columns_of_two_periods_are_no_bridge(db):
    ids = _chart(db, [("40", Q3_25, "A"), ("60", Q3_25, "B"), ("100", Q3_25, "Total"),
                      ("45", Q3_26, "A"), ("65", Q3_26, "B"), ("110", Q3_26, "Total")], region="Sales chart")
    assert not _not_a_level(_calc(db, "delta", _ids(ids[0], ids[3]), as_of=AS_OF))
    assert float(_calc(db, "delta", _ids(ids[2], ids[5]), as_of=AS_OF)["value"]) == 10


def _capacity(db, rows, metric="Cement capacity"):
    ids = []
    for amount, period, series, qualifiers in rows:
        ids.append(_fact(db, 1, metric=metric, amount=amount, unit="MT", **period))
        _reader_row(db, ids[-1], region="Capacity table", series=series, qualifiers=qualifiers)
    return ids


@pytest.mark.parametrize("op", ["delta", "pct_change"])
@pytest.mark.parametrize("rows", [
    [("48,000", NONE), ("6,000", NONE), ("12,000", NONE), ("8,000", NONE), ("74,000", NONE)],     # no dates, no words
    [("1.85", Q3_25), ("0.40", Q3_26), ("2.25", Q3_26)],                                          # one addition
    [("140.8", Q3_25), ("25.0", NONE), ("6.3", NONE), ("14.7", Q3_26), ("186.7", NONE)],          # total rounded, 186.8 by sum
])
def test_an_addition_to_capacity_is_not_a_capacity(db, op, rows):
    ids = _capacity(db, [(a, p, None, None) for a, p in rows])
    for step in ids[1:-1]:
        assert _not_a_level(_calc(db, op, _ids(ids[0], step), as_of=AS_OF))
    assert not _not_a_level(_calc(db, op, _ids(ids[0], ids[-1]), as_of=AS_OF))


def test_a_total_missed_by_rounding_needs_three_additions(db):
    """Two figures that miss a third by a digit are no build-up, nor are three that miss by far more."""
    ids = _capacity(db, [("10.0", Q3_25, None, None), ("5.0", Q3_26, None, None), ("15.1", Q3_26, None, None)])
    assert not _not_a_level(_calc(db, "delta", _ids(ids[0], ids[1]), as_of=AS_OF))
    ids = _capacity(db, [("40.0", Q3_25, None, None), ("5.0", Q3_26, None, None), ("6.0", Q3_26, None, None),
                         ("7.0", Q3_26, None, None), ("58.6", Q3_26, None, None)], metric="Clinker capacity")
    assert not _not_a_level(_calc(db, "delta", _ids(ids[0], ids[1]), as_of=AS_OF))


def test_capacity_that_says_it_was_added_is_a_step(db):
    ids = _capacity(db, [("33.3", Q3_25, None, None), ("5.0", Q3_26, None, "Added till"), ("60", Q3_26, None, "expansion to")])
    assert _not_a_level(_calc(db, "delta", _ids(ids[0], ids[1]), as_of=AS_OF))
    assert not _not_a_level(_calc(db, "delta", _ids(ids[0], ids[2]), as_of=AS_OF))


def test_named_products_stacked_in_a_capacity_chart_are_no_additions(db):
    ids = _capacity(db, [("10", Q3_25, "Kiln A", None), ("20", Q3_25, "Kiln B", None), ("30", Q3_25, "Total", None)])
    assert not _not_a_level(_calc(db, "delta", _ids(ids[0], ids[1]), as_of=AS_OF))


def test_beds_added_against_beds_standing(db):
    now = _capacity(db, [("6,144", Q3_25, "Current Bed Capacity", None)], metric="Current bed capacity")
    new = _capacity(db, [("215", Q3_26, "Bed Capacity Addition", None)], metric="Bed capacity addition")
    assert _not_a_level(_calc(db, "pct_change", _ids(now[0], new[0]), as_of=AS_OF))
