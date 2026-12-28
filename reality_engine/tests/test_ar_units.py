"""ar_units: which units are a misread rupee sign, what settles them, and how ar_ask shows it."""
import json
import sqlite3

import pytest

from reality_engine.scripts import ar_ask, ar_units
from reality_engine.tests.test_ar_ask import add_facts, ask, fact, stores  # noqa: F401  (fixture)


@pytest.mark.parametrize("unit,form,sign,scale", [
    ("H crores", "scaled", "H", "crore"), ("` in Lakhs", "scaled", "`", "lakh"), ("Hin lakhs", "scaled", "H", "lakh"),
    ("(J in million)", "scaled", "J", "million"), ("Indian H in lakhs", "scaled", "H", "lakh"),
    ("MT Co2-e / H Crores", "ratio", "H", "crore"), ("Amount in K", "named", "K", ""), ("H/share", "named", "H", ""),
    ("K", "bare", "K", "")])
def test_classify_reads_a_misread_sign(unit, form, sign, scale):
    assert ar_units.classify(unit) == (form, sign, scale)


@pytest.mark.parametrize("unit", ["Rs crore", "₹ in lakhs", "in lakhs", "number in lakhs", "x", "%", "USD million",
                                  "Rs.", "shares", "lakhs", "MT", "INR mn", "No. in lakhs", ""])
def test_classify_leaves_real_units(unit):
    assert ar_units.classify(unit) is None


def test_a_lone_letter_needs_a_rupee_use():
    assert ar_units.true_glyph("M", set()) is None
    assert ar_units.true_glyph("B", {"B"}) is not None
    assert ar_units.true_glyph("K", set()) is not None


def judge(rows, filed=None):
    return {(r[0], r[1], r[2], r[3]): (r[4], r[5]) for r in ar_units.judge_report(rows, filed or {})}


def row(page, item, figure, unit, quote=""):
    return (page, item, figure, unit, quote)


def test_one_evidence_is_probable_two_are_settled():
    one = judge([row(1, "Total income", "1,234.56", "H crores")])
    assert one[(1, "H crores", "amount", "")] == ("Rs crore", "probable")
    two = judge([row(1, "Total income", "1,23,456.78", "H crores"),
                 row(9, "Total income", "1,23,456.78", "Rs crore")])
    assert two[(1, "H crores", "amount", "")] == ("Rs crore", "settled")


def test_contradiction_is_unknown():
    got = judge([row(1, "Total income", "1,23,456.78", "H crores"),
                 row(9, "Total income", "1,23,456.78", "Rs lakh")])
    assert got[(1, "H crores", "amount", "")] == (None, "unknown")


def test_bare_sign_takes_scale_from_page_header_and_same_figure():
    got = judge([row(4, "Loans", "45,678.91", "K"), row(4, "Deposits", "12", "K in lakhs"),
                 row(8, "Loans", "45,678.91", "Rs lakhs")])
    assert got[(4, "K", "amount", "45678.91")] == ("Rs lakh", "settled")


def test_bare_sign_without_evidence_is_unknown_and_per_share_is_rupees():
    got = judge([row(4, "Loans", "45", "K"), row(5, "Earnings per share (basic)", "29.45", "K")])
    assert got[(4, "K", "amount", "45")] == (None, "unknown")
    assert got[(5, "K", "per_share", "29.45")] == ("Rs", "probable")


def test_filed_result_settles_the_scale():
    got = judge([row(4, "Revenue from operations", "2,889.84", "K"), row(4, "Sales", "1", "K in lakhs")],
                {"RevenueFromOperations": {288_984_000.0}})
    assert got[(4, "K", "amount", "2889.84")] == ("Rs lakh", "settled")
    assert got[(4, "K in lakhs", "amount", "")] == ("Rs lakh", "probable")


def test_scale_clash_is_settled_only_by_the_filed_result():
    rows = [row(29, "Standalone turnover", "2,889.84", "Rs in Hundred"),
            row(115, "Sales income", "2,889.84", "Rs thousand")]
    assert judge(rows)[(29, "Rs in Hundred", "clash", "2889.84")] == (None, "unknown")


def test_ar_ask_shows_the_settled_unit_beside_the_printed_one(stores, tmp_path, monkeypatch):
    add_facts([fact(50, "audit", "Audit fees", "1,14,40,000", "K"),
               fact(51, "pl", "Sales", "7", "H crores")])
    path = tmp_path / "units.db"
    con = sqlite3.connect(path)
    con.executescript(ar_units.SCHEMA)
    con.execute("INSERT INTO unit VALUES(94765,50,'K','amount','11440000','Rs','settled',?,1)",
                (json.dumps({"same_figure": "11440000 is printed on p9 as 'Rs'", "xbrl": "x"}),))
    con.execute("INSERT INTO unit VALUES(94765,51,'H crores','amount','',NULL,'unknown','{}',1)")
    con.commit()
    con.close()
    monkeypatch.setenv("AR_UNITS_DB", str(path))
    ar_ask.reset()
    first = ask("read_page", company="WELCORP", year=2025, page=50)["facts"][0]
    assert first["unit"] == "K" and first["unit_settled"].startswith("Rs (settled: ") and "p9" in first["unit_settled"]
    second = ask("read_page", company="WELCORP", year=2025, page=51)["facts"][0]
    assert "unit_settled" not in second and "rupee sign" in second["unit_note"]


def test_a_scale_seen_only_elsewhere_on_the_page_is_a_hint_not_a_unit(stores, tmp_path, monkeypatch):
    add_facts([fact(52, "land", "Carrying value of land", "5,59,24,200", "K")])
    path = tmp_path / "units.db"
    con = sqlite3.connect(path)
    con.executescript(ar_units.SCHEMA)
    con.execute("INSERT INTO unit VALUES(94765,52,'K','amount','55924200','Rs million','probable',?,1)",
                (json.dumps({"page_header": "p52 prints 'K in million'"}),))
    con.commit()
    con.close()
    monkeypatch.setenv("AR_UNITS_DB", str(path))
    ar_ask.reset()
    got = ask("read_page", company="WELCORP", year=2025, page=52)["facts"][0]
    assert "unit_settled" not in got
    assert "rupee sign" in got["unit_note"] and "K in million" in got["unit_note"] and "another table" in got["unit_note"]


def test_a_company_name_does_not_make_two_lines_the_same():
    loan = "Total bank loan facilities rated by CRISIL for Kopran Research Laboratories Limited"
    fee = "Financial guarantee income from Kopran Research Laboratories Limited"
    assert not ar_units.words(loan) & ar_units.words(fee)
    assert ar_units.words("Loan to Alpha Limited") & ar_units.words("Loan given to Beta Ltd")
    rows = [row(47, loan, "124.75", "Rs crore"), row(125, fee, "124.75", "Rs lakh")]
    assert not [k for k in judge(rows) if k[2] == "clash"]


def test_no_units_database_changes_nothing(stores, tmp_path, monkeypatch):
    monkeypatch.setenv("AR_UNITS_DB", str(tmp_path / "absent.db"))
    assert ask("read_page", company="WELCORP", year=2025, page=323)["found"]


@pytest.mark.parametrize("item,figure,kind", [
    ("Basic earnings per share", "6.02", "per_share"), ("Book value per share", "1,165.19", "per_share"),
    ("Dividend per equity share", "5", "per_share"), ("Earnings per equity share - diluted", "2.06", "per_share"),
    ("Authorised Equity Share Capital (H 10 face value)", "5,49,00,000", "amount"),
    ("5,00,00,000 equity shares of H 10 each", "5,000.00", "per_other"),
    ("Final dividend of H 5 per share", "1,234.00", "per_other"),
    ("Profit for computing earnings per share", "4,51,26,000", "amount"),
    ("Cost per MT", "12", "per_other"), ("Loans to others", "45", "amount")])
def test_only_a_per_share_line_counts_as_rupees(item, figure, kind):
    assert ar_units.row_kind(item, figure, "K") == kind


def test_the_page_scale_is_not_put_on_a_per_share_row():
    got = judge([row(4, "Basic earnings per share", "3.23", "H in Lakhs"), row(4, "Loans", "45", "H in Lakhs")])
    assert set(got) == {(4, "H in Lakhs", "amount", "")}
    assert judge([row(4, "Basic earnings per share", "3.23", "H in Lakhs")]) == {}


@pytest.mark.parametrize("item", ["Financial Assets Total JPY (2018)", "Trade payables in USD", "US$ borrowings",
                                  "Foreign currency exposure: Euro receivables"])
def test_a_line_in_another_currency_is_never_called_rupees(item):
    assert ar_units.row_kind(item, "1.59", "C in lakhs") == "per_other"
    assert judge([row(4, item, "1,23,456.78", "C in lakhs"), row(9, item, "1,23,456.78", "Rs lakh")]) == {}


@pytest.mark.parametrize("item", ["Audit fees", "Rubber purchases", "Cadre pay", "Europe plant capex"])
def test_words_that_only_start_like_a_currency_are_judged(item):
    assert ar_units.row_kind(item, "12", "K") == "amount"
