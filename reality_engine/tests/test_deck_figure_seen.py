"""Whether a figure stands in the slide's own text: each way a number is written, through the real comparison, store and lookups."""
import sqlite3

import pymupdf
import pytest

from reality_engine.scripts import deck_answer_store as answers
from reality_engine.scripts import deck_reader_check as checks
from reality_engine.scripts import deck_store as s
from reality_engine.tests import test_deck_store as base

FILL = " revenue from operations grew across every one of our segments during the year under review and the quarter"


@pytest.mark.parametrize("printed,amount,seen", [
    ("1,234.5", "1234.5", "text"), ("1234.5", "1,234.5", "text"), ("(12)", "-12", "text"), ("-12", "(12)", "text"),
    ("12 %", "12%", "text"), ("12%", "12 %", "text"), ("10-15", "10 - 15", "text"), ("Rs 10 to 15 cr", "10-15", "text"),
    ("1, 23,456", "123456", "text"), ("1,23,\n456", "1,23,456", "text"), ("4 567", "4567", "text"), ("12 .5", "12.5", "text"),
    ("\ufb01nance cost1,200", "1,200", "text"), ("12.50", "12.5", "text"), (".5x", "0.5", "text"), ("1,234\u00b2", "1,234", "text"),
    ("1,123", "12", "picture"), ("1,123", "123", "picture"), ("12.5", "12", "picture"), ("FY24", "24", "picture"),
    ("growth 12", "12", "text"), ("March 31", "31", "text"), ("FY 24", "24", "picture"),
    ("1 2", "12", "picture"), ("10 and 16", "10-15", "picture"), ("blank cell", "10.2%", "picture"),
])
def test_number_forms(printed, amount, seen):
    assert checks.figure_seen(amount, checks.slide_numbers(printed + FILL)) == seen


def test_no_number_and_no_text_layer():
    assert checks.figure_seen("Q1FY26", checks.slide_numbers(FILL)) is None
    assert checks.figure_seen("500 by FY 30", checks.slide_numbers("500 by FY30" + FILL)) == "text"
    assert checks.figure_seen("nil", checks.slide_numbers(FILL)) is None
    assert checks.figure_seen("12", checks.slide_numbers("")) == "no_text"
    assert checks.figure_seen("12", checks.slide_numbers("Margin 12")) == "text"


def test_store_and_lookups_say_where_a_figure_came_from(tmp_path):
    (tmp_path / "pdf").mkdir()
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_textbox((40, 40, 560, 700), "Highway Business\nEBITDA 100 Revenue 800" + FILL)
    pdf.new_page()
    pdf.save(tmp_path / "pdf" / "a.pdf")
    (tmp_path / "all.json").write_text('[{"sha256": "%s", "drive": "a.pdf"}]' % base.SHA, encoding="utf-8")
    archive = tmp_path / "arc/msi/capture/archive"
    base.reply(archive, base.SHA, "valid", 1, [base.row(1, "EBITDA", "100", "Q2 FY25"), base.row(1, "Revenue", "800", "Q2 FY25"),
                                               base.row(1, "EBITDA margin", "12.5%", "Q2 FY25", "%")], "r1")
    base.reply(archive, base.SHA, "valid", 2, [base.row(2, "Order book", "55", "Q2 FY25")], "r2")
    s.build(tmp_path, tmp_path / "store.db")
    got = base.one(tmp_path / "store.db", "SELECT metric,figure_seen FROM presentation_fact ORDER BY fact_id")
    assert got == [("EBITDA", "text"), ("Revenue", "text"), ("EBITDA margin", "picture"), ("Order book", "no_text")]
    with sqlite3.connect(tmp_path / "store.db") as db:
        facts = {f["metric"]: f for f in s.evidence(db, "EBITDA margin revenue order book", base.SHA)["facts"]}
    assert facts["EBITDA margin"]["sure"] is False
    assert facts["EBITDA margin"]["figure_note"] == "read from the picture, not in the slide's text"
    assert facts["Order book"]["figure_note"] == "slide has no text to compare with" and "sure" not in facts["Order book"]
    assert "figure_note" not in facts["EBITDA"]


def test_the_side_file_lookup_marks_picture_figures_too(tmp_path):
    _, _ = base.trial(tmp_path)
    base.reply(tmp_path / "arc/msi/capture/archive", base.SHA, "valid", 2, [base.row(2, "Order book", "999")], "r3")
    answers.build(tmp_path, tmp_path / "side.db")
    with sqlite3.connect(tmp_path / "side.db") as db:
        facts = {f["metric"]: f for f in answers.evidence(db, "EBITDA order book", base.SHA)["facts"]}
    assert facts["Order book"]["figure_note"] == "slide has no text to compare with"  # that slide holds under 15 words
    assert answers.mark_figure({"figure_seen": "picture"})["sure"] is False


@pytest.mark.parametrize("amount,why,sure,words", [
    ("~25", "range about 24-26; bar with no printed value", False, "read from the height of a bar, not printed"),
    ("10.8%", "company's own estimate", None, "marked as an estimate by the reader"),
])
def test_estimates_in_both_lookups(tmp_path, amount, why, sure, words):
    (tmp_path / "pdf").mkdir()
    pdf = pymupdf.open()
    pdf.new_page().insert_textbox((40, 40, 560, 700), "Q4 24-25 ~25 Est. CAGR 10.8%" + FILL)
    pdf.save(tmp_path / "pdf" / "a.pdf")
    (tmp_path / "all.json").write_text('[{"sha256": "%s", "drive": "a.pdf"}]' % base.SHA, encoding="utf-8")
    row = base.row(1, "Sales volume", amount, "Q1 FY27")
    row[11], row[12] = "estimate", why
    base.reply(tmp_path / "arc/msi/capture/archive", base.SHA, "valid", 1, [row], "r1")
    s.build(tmp_path, tmp_path / "store.db")
    answers.build(tmp_path, tmp_path / "side.db")
    for path, ask in (("store.db", s.evidence), ("side.db", answers.evidence)):
        with sqlite3.connect(tmp_path / path) as db:
            fact, = ask(db, "sales volume", base.SHA)["facts"]
            if path == "store.db":  # what a calculation filters on
                assert db.execute("SELECT reader_status,uncertainty FROM presentation_fact").fetchall() == [("estimate", why)]
        assert fact.get("sure") is sure and words in fact["figure_note"] and why in fact["figure_note"]
        assert ("bar" in fact["figure_note"]) is (sure is False)
