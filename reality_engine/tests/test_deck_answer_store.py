"""The answer store joins every reading of a deck and finds the slide that answers a question."""
import gzip
import json
import sqlite3

import pymupdf
import pytest

from reality_engine.scripts import deck_answer_store as a

SHA = "d" * 64


def row(page, metric, amount, period="", entity="", unit="Rs crore"):
    return [str(page), "table", metric, amount, unit, "INR", period, "", entity, "", "", "printed", "", "", ""]


def reply(folder, kind, first, last, rows):
    d = folder / kind
    d.mkdir(parents=True, exist_ok=True)
    text = json.dumps(rows)
    event = {"response": {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}}
    with gzip.open(d / f"{first}.gz", "at", encoding="utf-8") as f:
        f.write(json.dumps({"doc": {"sha256": SHA}, "pages": {"first": first, "last": last}, "raw_final_event": json.dumps(event)}) + "\n")


@pytest.fixture
def db(tmp_path):
    pdf = pymupdf.open()
    for lines in (["Highway Business", "EBITDA 725 last quarter and other words to fill this slide so that it counts as a slide with its own text layer today"],
                  ["Airport Business", "EBITDA 990"], ["Our plants", "Kreos will be commercialised in Q3FY25"], ["Balance Sheet", "Loans 55,336"]):
        p = pdf.new_page()
        p.insert_text((50, 80), lines[0], fontsize=30)
        p.insert_text((50, 400), lines[1], fontsize=9)
    (tmp_path / "pdf").mkdir()
    pdf.save(tmp_path / "pdf" / "x.pdf")
    (tmp_path / "all.json").write_text(json.dumps([{"sha256": SHA, "drive": "x.pdf"}]), encoding="utf-8")
    (tmp_path / "cpu").mkdir()
    small = [{"page": p, "rows": [{"v": "725", "metric": "EBITDA", "per": "", "unit": ""}]} for p in range(1, 5)]
    (tmp_path / "cpu" / f"{SHA}.json.gz").write_bytes(gzip.compress(json.dumps({"pages": small}).encode()))
    one, two = tmp_path / "arc/msi/capture/archive", tmp_path / "arc/msi/capture_c1/archive"
    reply(one, "valid", 1, 2, [row(1, "EBITDA", "725"), row(1, "Page number", "1"), row(2, "EBITDA", "990")])
    reply(two, "quarantine", 4, 4, [row(4, "Loans", "55,336", "31-Mar-22")])
    out = tmp_path / "t.db"
    return out, a.build(tmp_path, out)


def test_every_archive_is_joined_and_the_small_model_fills_the_rest(db):
    out, n = db
    with sqlite3.connect(out) as c:
        got = dict(c.execute("SELECT page,source FROM page"))
    assert got == {1: "reader", 2: "reader", 3: "small model", 4: "reader, second look"}
    assert n["decks"] == 1 and n["rows set aside"] == 1


def test_the_slide_heading_tells_two_equal_labels_apart(db):
    with sqlite3.connect(db[0]) as c:
        assert a.pages(c, "What was the highway business EBITDA?", SHA, 1) == [1]
        assert a.pages(c, "What was the airport business operating profit?", SHA, 1) == [2]


def test_prose_is_found_through_the_page_text(db):
    with sqlite3.connect(db[0]) as c:
        e = a.evidence(c, "When will Kreos be commercialised?", SHA, 2)
    assert e["pages"][0] == 3 and "Q3FY25" in e["text"][3]["text"]


def test_a_slide_of_sentences_is_not_pushed_out_by_slides_with_figures(db):
    q = "By when does the airport EBITDA business expect Kreos to be commercialised?"
    with sqlite3.connect(db[0]) as c:
        c.execute("DELETE FROM fact WHERE page=3")  # a slide of sentences holds no fact row
        assert a.pages(c, q, SHA, 1) == [2]
        e = a.evidence(c, q, SHA, 1)
    assert e["pages"][0] == 2 and 3 in e["pages"] and "Q3FY25" in e["text"][3]["text"]
    assert a.with_best_text([1, 2], [(9, 3), (8, 3), (7, 1), (5, 4)]) == [1, 2, 3]  # two best by text, no page twice


def test_a_question_without_a_match_returns_nothing(db):
    with sqlite3.connect(db[0]) as c:
        assert a.evidence(c, "zebra?", SHA)["pages"] == []


def test_other_names_and_year_ends_are_added():
    w = a.words("What was the PAT in FY21?")
    assert {"net profit", "mar 21", "2020 21", "fy2021"} <= set(w)
    assert "mar 21" not in a.words("What was PAT in Q2 FY21?")
    assert "mcap" in a.words("What was the market capitalisation?")


def test_years_and_quarters_are_read_as_written():
    assert {"q3", "fy25", "q3fy25"} <= set(a.words("What was Q3FY25 EBITDA?"))
    w = a.words("What was PAT in FY21-22?")
    assert "mar 22" in w and "mar 21" not in w
    assert {"mar 23", "mar 24"} <= set(a.words("Compare PAT in FY23 and FY24"))
    w = a.words("PAT in Q1 FY24 vs FY23")
    assert "mar 23" in w and "mar 24" not in w


def test_an_empty_valid_page_does_not_hide_a_later_reading(tmp_path):
    pdf = pymupdf.open()
    pdf.new_page().insert_text((50, 400), "Loans 55,336")
    (tmp_path / "pdf").mkdir()
    pdf.save(tmp_path / "pdf" / "x.pdf")
    (tmp_path / "all.json").write_text(json.dumps([{"sha256": SHA, "drive": "x.pdf"}]), encoding="utf-8")
    (tmp_path / "ocr").mkdir()
    (tmp_path / "ocr" / f"{SHA}.json.gz").write_bytes(gzip.compress(json.dumps({"pages": [{"page": 1, "text": None, "rows": None}]}).encode()))
    one = tmp_path / "arc/msi/capture/archive"
    reply(one, "valid", 1, 1, [])
    reply(one, "quarantine", 1, 1, [row(1, "Loans", "55,336")])
    n = a.build(tmp_path, tmp_path / "t.db")
    assert n["reader, second look"] == 1 and n["facts"] == 1


def test_a_reply_with_named_cells_in_another_order_is_read_by_name(tmp_path):
    cells = dict(zip(a.KEYS, row(1, "Loans", "55,336")))
    folder = tmp_path / "archive"
    reply(folder, "valid", 1, 1, [dict(reversed(cells.items()))])
    assert next(a.replies([folder], "valid"))[3] == [row(1, "Loans", "55,336")]


def test_a_spaced_fiscal_year_is_one_word():
    w = a.words("What was revenue in FY 24 and Q2 FY 25?")
    assert not {"fy", "24", "25"} & set(w) and {"fy24", "fy2024", "q2fy25"} <= set(w)


def test_a_fact_only_slide_survives_and_does_not_displace_other_rows(db):
    with sqlite3.connect(db[0]) as c:
        # A chart has a detailed reading but no searchable PDF text.
        i = c.execute("INSERT INTO fact(sha256,page,metric,amount) VALUES(?,?,?,?)",
                      (SHA, 3, "Airport passenger traffic", "421")).lastrowid
        c.execute("INSERT INTO fact_fts(rowid,body) VALUES(?,?)", (i, "Airport passenger traffic"))
        evidence = a.evidence(c, "Airport passenger traffic and EBITDA", SHA, k=1, facts=1)
        assert evidence["pages"][0] == 2 and 3 in evidence["pages"]
        assert {r["amount"] for r in evidence["facts"]} >= {"421", "990"}


def test_slide_words_are_weighed_in_this_deck_and_in_sequence():
    # The same issuer appears on all slides. The two rare words occur apart on the first slide.
    texts = {1: ("", "Acme Metals production by plant. Lower costs for energy."),
             2: ("", "Acme Metals production costs"), 3: ("", "Acme Metals Acme Metals"),
             4: ("", "Acme Metals partners"), 5: ("", "Acme Metals data")}
    assert a.local_pages("Acme Metals production costs", texts)[0] == 2
    texts[1] = ("Production costs", "Acme Metals")
    assert a.local_pages("Acme Metals production costs", texts)[0] == 1
    assert a.local_pages("No such word", texts) == []


def test_initials_and_word_endings_in_a_heading():
    texts = {1: ("Customers", "Factory list"), 2: ("Suppliers", "Location"), 3: ("", "DE ratio")}
    assert a.local_pages("Debt-equity ratio", texts)[0] == 3
    assert a.local_pages("Which customer?", texts)[0] == 1
    assert a.local_pages("Which debt-equity measure?", texts)[0] == 3


def test_chart_label_found_by_initials_without_a_matching_text_layer(db):
    with sqlite3.connect(db[0]) as c:
        i = c.execute("INSERT INTO fact(sha256,page,metric,amount) VALUES(?,?,?,?)", (SHA, 3, "DE", "1.5")).lastrowid
        c.execute("INSERT INTO fact_fts(rowid,body) VALUES(?,?)", (i, "DE"))
        result = a.evidence(c, "What was debt-equity?", SHA)
        assert i in {r["id"] for r in result["facts"]}


def test_a_dense_table_cannot_exhaust_the_next_slides_fact_allowance(db):
    with sqlite3.connect(db[0]) as c:
        for page in [1, 1, 1, 1, 2, 2]:
            i = c.execute("INSERT INTO fact(sha256,page,metric) VALUES(?,?,?)", (SHA, page, "Tonnage")).lastrowid
            c.execute("INSERT INTO fact_fts(rowid,body) VALUES(?,?)", (i, "Tonnage"))
        result = a.evidence(c, "Tonnage?", SHA, k=2, facts=2)
        assert [r["page"] for r in result["facts"]] == [1, 1, 1, 1, 2, 2]


@pytest.mark.parametrize("text, tokens", [
    ("Q3'FY26", {"q3fy26"}), ("Q3 FY26", {"q3fy26"}), ("FY2025", {"fy25"}), ("Mar'25", {"mar25"}), ("no period", set())])
def test_a_period_is_compared_in_one_spelling(text, tokens):
    assert a._period_tokens(text) == tokens


def test_a_year_does_not_match_its_quarter():
    assert a._period_match("fy25", {"mar25"}) and a._period_match("q3fy26", a._period_tokens("Q3'FY26"))
    assert not a._period_match("fy25", a._period_tokens("Q3 FY25"))


@pytest.fixture
def two_periods(tmp_path):
    """Three slides with the same measure: the wrong quarter, the year, the quarter asked for."""
    pdf = pymupdf.open()
    for _ in range(3):
        pdf.new_page().insert_text((50, 80), "Revenue of the company", fontsize=30)
    (tmp_path / "pdf").mkdir()
    pdf.save(tmp_path / "pdf" / "x.pdf")
    (tmp_path / "all.json").write_text(json.dumps([{"sha256": SHA, "drive": "x.pdf"}]), encoding="utf-8")
    rows = [row(1, "Revenue", "510", "Q2 FY26"), row(2, "Revenue", "2,040", "FY26"), row(3, "Revenue", "560", "Q3 FY26")]
    reply(tmp_path / "arc/msi/capture/archive", "valid", 1, 3, rows)
    out = tmp_path / "t.db"
    a.build(tmp_path, out)
    return out


def test_the_slide_with_the_asked_period_comes_first_and_none_is_dropped(two_periods, monkeypatch):
    with sqlite3.connect(two_periods) as c:
        for question, first in (("revenue in Q3FY26?", 3), ("revenue in Q2FY26?", 1), ("revenue in FY26?", 2)):
            new, new_ids = a.select_evidence(c, question, SHA, 5, 12)
            with monkeypatch.context() as m:
                m.setattr(a, "_rerank", lambda db, sha, q, best, *rest: best)
                old, old_ids = a.select_evidence(c, question, SHA, 5, 12)
            assert new[0] == first and sorted(new) == sorted(old) == [1, 2, 3] and set(new_ids) == set(old_ids)
