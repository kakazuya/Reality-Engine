"""ar_ask tools on a small store built from real stored rows (Welspun Corp, Hindusthan Urban Infrastructure)."""
import json
import os
import sqlite3
import time

import pytest

from reality_engine.scripts import ar_ask, ar_side

CORP, OLD, NEW = "INE191B01025", "INE799B01017", "INE799B01025"
# doc, page, category, item, value_raw, value, unit, period, basis, quote, value_check
FACTS = [
    (94765, 323, "contingent_liabilities", "Claims against the Company not acknowledged as debts", "10.66", 10.66,
     "Rs crore", "FY25", "standalone", "Claims against the Company not acknowledged as debts 10.66", "page"),
    (94765, 323, "contingent_liabilities", "Disputed direct taxes", "9.18", 9.18, "Rs crore", "FY25", "standalone",
     "Disputed direct taxes 9.18", "page"),
    (94765, 332, "dividend", "Dividend recommended per equity share for FY25", "5", 5.0, "Rs", "FY25", "standalone",
     "Rupees 5 per equity share", "page"),
    (94765, 332, "dividend", "Dividend recommended per equity share for FY25", "6", 6.0, "Rs", "FY25", "standalone",
     "Rupees 6 per equity share", "page"),
    (94765, 145, "rnd", "Capital R&D expenditure", "Nil", None, "", "", "-", "Capital : Nil", "page"),
    (94766, 320, "dividend", "Dividend per equity share", "5", 5.0, "", "FY24", "", "5 per share", "page"),
    (136981, 167, "related_party", "Rent received/receivable from Hindusthan Chemicals Limited", "2.65", 2.65,
     "Rs lakh", "FY26", "standalone", "Hindusthan Chemicals Limited 2.65", "page"),
]
# doc, isin, symbol, year, filed, pages, text pages
DOCS = [(94765, CORP, "WELCORP", 2025, "2025-07-09T13:32:06", 445, 442),
        (94766, CORP, "WELCORP", 2024, "2024-09-04T13:05:31", 463, 460),
        (136981, OLD, "HUIL", 2026, "2026-08-29T00:00:00", 188, 188)]
ALIASES = [("W", "name", "Welspun Corp Limited"), ("W", "nse_symbol", "WELCORP"), ("W", "isin", CORP),
           ("H", "name", "Hindusthan Urban Infrastructure Limited"), ("H", "nse_symbol", "HUIL"), ("H", "isin", OLD),
           ("H", "isin", NEW),
           ("W", "symbol_today", "WELCORP"), ("H", "symbol_today", "HUIL")]


@pytest.fixture
def stores(tmp_path, monkeypatch):
    facts, side, ids = tmp_path / "ar_facts.db", tmp_path / "ar_side.db", tmp_path / "ids.sqlite"
    con = sqlite3.connect(facts)
    con.executescript(
        "CREATE TABLE ar_docs(doc_id INTEGER PRIMARY KEY, filed_at TEXT, n_pages INT, n_text_pages INT, status TEXT);"
        "CREATE TABLE ar_facts(doc_id INT, page INT, category TEXT, item TEXT, value_raw TEXT, value REAL, unit TEXT,"
        " period TEXT, basis TEXT, quote TEXT, value_check TEXT);"
        "CREATE TABLE ar_pieces(doc_id INT, page_from INT, page_to INT, status TEXT);"
        "CREATE TABLE ar_skipped_pages(doc_id INT, page INT, ref_doc_id INT);"
        "INSERT INTO ar_skipped_pages VALUES(94765,40,94766);"
        "INSERT INTO ar_pieces VALUES(94765,173,178,'error');")
    con.executemany("INSERT INTO ar_docs VALUES(?,?,?,?,'done')", [(d[0], d[4], d[5], d[6]) for d in DOCS])
    con.executemany("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?)", FACTS)
    con.commit()
    con.close()
    con = sqlite3.connect(side)
    con.executescript(ar_side.SCHEMA)
    for doc, isin, symbol, year, filed, *_ in DOCS:
        con.execute("INSERT INTO document(doc_id,isin,symbol,fiscal_year,filed_at,kind) VALUES(?,?,?,?,?,?)",
                    (doc, isin, symbol, year, filed, "annual_report"))
        con.execute("INSERT INTO company_year(isin,symbol,fiscal_year,doc_id,counts,valid_from) VALUES(?,?,?,?,1,?)",
                    (isin, symbol, year, doc, filed))
    con.commit()
    con.close()
    con = sqlite3.connect(ids)
    con.execute("CREATE TABLE alias(company_id TEXT, kind TEXT, value TEXT, valid_from TEXT, valid_to TEXT,"
                " name_today TEXT)")
    names = {"W": "Welspun Corp Limited", "H": "Hindusthan Urban Infrastructure Limited"}
    con.executemany("INSERT INTO alias VALUES(?,?,?,?,NULL,?)",
                    [(*a, "2019-01-01" if a[1] == "nse_symbol" else None, names[a[0]]) for a in ALIASES])
    con.commit()
    con.close()
    monkeypatch.setenv("AR_FACTS_DB", str(facts))
    monkeypatch.setenv("REALITY_AR_SIDE", str(side))
    monkeypatch.setenv("AR_IDENTITY_DB", str(ids))
    monkeypatch.setenv("AR_LOCATIONS_DB", str(tmp_path / "none.db"))
    ar_ask.reset()
    yield
    ar_ask.reset()


def ask(tool, **args):
    return ar_ask.dispatch(tool, args)


def test_old_and_new_isin_are_one_company(stores):
    for text in ("HUIL", OLD, NEW):
        out = ask("list_reports", company=text)
        assert [r["doc_id"] for r in out["reports"]] == [136981], text
    assert ask("list_reports", company="INE000000000")["message"].startswith("not found")


def test_list_reports_says_gaps_skips_and_failed_pages(stores):
    out = ask("list_reports", company="WELCORP")
    first = out["reports"][0]
    assert (first["year"], first["pages_without_text"], first["pages_skipped_as_repeats"]) == ("FY2025", 3, 1)
    assert first["page_ranges_failed_to_read"] == ["173-178"]
    assert "FY2023" in out["years_without_report"]


def test_as_of_hides_a_report_filed_later(stores):
    out = ask("list_reports", company="WELCORP", as_of="2025-01-01")
    assert [r["year"] for r in out["reports"]] == ["FY2024"]
    assert out["years_without_report"]["FY2025"] == "no report held as of 2025-01-01"


def test_search_groups_by_page_and_keeps_both_values(stores):
    out = ask("search_report", company="WELCORP", year="FY25", words=["dividends per share"])
    rows = out["hits"][0]["rows"]
    assert out["hits"][0]["page"] == 332 and [r["value"] for r in rows] == ["5", "6"]
    assert rows[0]["quote"] == "Rupees 5 per equity share"


def test_yes_no_row_is_topic_and_quote_with_negation_hint(stores):
    row = ask("search_report", company="WELCORP", year=2025, words="capital R&D")["hits"][0]["rows"][0]
    assert row == {"topic": "Capital R&D expenditure", "quote": "Capital : Nil", "quote_has_negation": True,
                   "value_check": "page"}


def test_empty_unit_and_basis_say_so_and_company_name_words_are_ignored(stores):
    out = ask("search_report", company="WELCORP", year=2024, words=["welspun dividend"])
    row = out["hits"][0]["rows"][0]
    assert (row["unit"], row["basis"]) == ("not given", "not given")
    assert out["company_name_words_ignored"] == ["welspun"]


def test_zero_hits_give_near_item_names(stores):
    out = ask("search_report", company="WELCORP", year=2025, words=["dividnd"])
    assert not out["found"] and out["words_with_no_hit"] == ["dividnd"]
    assert any("Dividend" in n for n in out["closest_item_names"])


def test_read_page_names_neighbours_and_skipped_page(stores):
    out = ask("read_page", company="WELCORP", year=2025, page=332)
    assert out["facts_total"] == 2 and out["page_before"]["page"] == 323
    assert "not the full page" in out["note"]
    skipped = ask("read_page", company="WELCORP", year=2025, page=40)
    assert "repeats a page of doc 94766" in skipped["pages_without_facts"]["40"]


def test_follow_item_says_a_year_with_no_line(stores):
    out = ask("follow_item", company="WELCORP", words=["claims not acknowledged"])
    by_year = {y["year"]: y for y in out["years"]}
    assert by_year["FY2025"]["lines"][0]["value"] == "10.66"
    assert "no_line" in by_year["FY2024"]


def test_refusals_and_cli(stores, capsys):
    assert ar_ask.main(["search_report", '{"company":"WELCORP","words":["x"]}']) == 2
    assert ar_ask.main(["search_report", '{"company":"WELCORP","colour":1}']) == 2
    assert ar_ask.main(["list_reports", '{"company":"WELCORP","as_of":"soon"}']) == 2
    capsys.readouterr()
    assert ar_ask.main(["find_company", '{"text":"Nobody Ltd"}']) == 0
    assert json.loads(capsys.readouterr().out)["found"] is False


def test_long_reply_is_bounded_and_says_how_to_get_the_rest(stores, monkeypatch):
    monkeypatch.setattr(ar_ask, "MAX_CHARS", 900)
    out = ask("read_page", company="WELCORP", year=2025, pages=[323, 332])
    assert out["facts_shown"] < out["facts_total"] == 4 and "offset=" in out["how"]


# ---------------- repair round: review faults, unit notes, floods, totals
def add_facts(rows):
    con = sqlite3.connect(os.environ["AR_FACTS_DB"])
    con.executemany("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    ar_ask.reset()


def fact(page, category, item, value_raw, unit="number", period="FY25", basis="standalone", doc=94765, quote=""):
    value = float(value_raw.replace(",", "")) if value_raw else None
    return (doc, page, category, item, value_raw, value, unit, period, basis, quote or item, "page")


@pytest.mark.parametrize("tool,args", [
    ("read_page", {"page": -5}), ("read_page", {"page": 0}), ("read_page", {"page": True}),
    ("read_page", {"page": 3.9}), ("search_report", {"words": "x", "limit": 999999}),
    ("search_report", {"words": "x", "offset": -5}), ("search_report", {"words": "x", "rows_per_page": 0})])
def test_bad_integers_are_refused(stores, tool, args):
    with pytest.raises(ValueError):
        ask(tool, company="WELCORP", year=2025, **args)


def test_find_company_limit_and_offset_are_not_silently_clamped(stores):
    for args in ({"limit": 20}, {"offset": -5}):
        with pytest.raises(ValueError):
            ask("find_company", text="Welspun", **args)


def test_a_write_to_the_wal_alone_reloads_and_marks_stale(stores):
    con = sqlite3.connect(os.environ["AR_FACTS_DB"])
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    later = time.time() + 100
    os.utime(os.environ["REALITY_AR_SIDE"], (later, later))
    assert ask("read_page", company="WELCORP", year=2025, page=332)["facts_total"] == 2
    con.execute("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?)", fact(332, "dividend", "Final dividend", "7"))
    con.commit()
    wal = os.environ["AR_FACTS_DB"] + "-wal"
    os.utime(wal, (later + 100, later + 100))
    out = ask("read_page", company="WELCORP", year=2025, page=332)
    con.close()
    assert out["facts_total"] == 3 and "store_note" in out


def test_follow_item_needs_all_words_and_one_any_of(stores):
    out = ask("follow_item", company="WELCORP", words=["claims acknowledged"], any_of=["consolidated"], years=[2025])
    assert not out["found"]
    out = ask("follow_item", company="WELCORP", words="claims", any_of=["debts", "nothing"], years=[2025])
    assert [r["value"] for r in out["years"][0]["lines"]] == ["10.66"]
    assert ask("follow_item", company="WELCORP", words="claims", years=[])["refused"]


def test_ambiguous_company_and_missing_catalogue_exit_2(stores, monkeypatch, capsys):
    real = ar_ask._candidates
    monkeypatch.setattr(ar_ask, "_candidates", lambda *a, **k: ([{"company": "A"}, {"company": "B"}], 2, False))
    assert ar_ask.main(["list_reports", '{"company":"India"}']) == 2
    monkeypatch.setattr(ar_ask, "_candidates", real)
    monkeypatch.delenv("AR_IDENTITY_DB", raising=False)
    monkeypatch.setattr(ar_ask, "IDENTITY", "no/such/companies.sqlite")
    capsys.readouterr()
    assert ar_ask.main(["find_company", '{"text":"Welspun"}']) == 2
    assert "AR_IDENTITY_DB" in json.loads(capsys.readouterr().out)["error"]


def test_identity_default_path_and_override(monkeypatch):
    monkeypatch.delenv("AR_IDENTITY_DB", raising=False)
    monkeypatch.setenv("CALL_IDENTITY_DB", "other.sqlite")
    assert ar_ask._identity_path() == "D:/RealityEngine/controller/command/identity/companies.sqlite"
    monkeypatch.setenv("AR_IDENTITY_DB", "mine.sqlite")
    assert ar_ask._identity_path() == "mine.sqlite"


def test_search_and_read_page_say_unread_pages(stores):
    out = ask("search_report", company="WELCORP", year=2025, words="nothinglikethis")
    assert out["unread_pages"]["FY2025"] == {"pages_without_text": 3, "pages_skipped_as_repeats": 1,
                                             "page_ranges_failed_to_read": ["173-178"]}
    assert ask("read_page", company="WELCORP", year=2025, page=332)["pages_without_text"] == 3


def test_zero_value_is_given_and_future_filing_date_is_not_leaked(stores):
    assert ar_ask._view({"item": "x", "value": 0.0, "value_raw": "", "unit": "", "period": "", "basis": "",
                         "quote": "q", "value_check": ""})["value"] == "0.0"
    why = ask("list_reports", company="WELCORP", as_of="2025-01-01")["years_without_report"]["FY2025"]
    assert why == "no report held as of 2025-01-01"


def test_cut_rows_on_the_only_page_say_how(stores, monkeypatch):
    monkeypatch.setattr(ar_ask, "MAX_CHARS", 700)
    out = ask("search_report", company="WELCORP", year=2025, words="dividend")
    assert out["hits"][0]["rows_cut_for_size"] and "read_page" in out["how"]


def test_reset_closes_the_connection_it_opened(stores, monkeypatch, tmp_path):
    ask("read_page", company="WELCORP", year=2025, page=332)
    old = ar_ask._facts_con(str(ar_ask._facts_path()))
    monkeypatch.setenv("AR_FACTS_DB", str(tmp_path / "other.db"))
    ar_ask.reset()
    with pytest.raises(sqlite3.ProgrammingError):
        old.execute("SELECT 1")


def test_list_reports_warns_of_a_replacement_nine_months_later(stores):
    con = sqlite3.connect(os.environ["REALITY_AR_SIDE"])
    con.execute("INSERT INTO company_year(isin,fiscal_year,doc_id,counts,valid_from,valid_to,why_not) VALUES(?,?,?,1,?,?,?)",
                (CORP, 2025, 1, "2024-07-01", "2025-07-09", "replaced from 2025-07-09 by later filing, doc 94765"
                 " (9+ months later: may be another year's report)"))
    con.commit()
    con.close()
    first = ask("list_reports", company="WELCORP")["reports"][0]
    assert first["doc_id"] == 94765 and "another year" in first["report_note"]


@pytest.mark.parametrize("unit", ["K", "H", "`", "H crores", "` in Lakhs", "Zin Lakhs", "(`)"])
def test_glyph_units_are_printed_and_noted(stores, unit):
    add_facts([fact(50, "audit", "Audit fees", "1,14,40,000", unit)])
    row = ask("read_page", company="WELCORP", year=2025, page=50)["facts"][0]
    assert row["unit"] == unit and "rupee sign" in row["unit_note"]


@pytest.mark.parametrize("unit", ["Rs crore", "₹ in crores", "number", "%", "x", "in lakhs", "mn", "Rs '000", "cr", "t"])
def test_plain_units_carry_no_note(stores, unit):
    add_facts([fact(50, "audit", "Audit fees", "12", unit)])
    assert "unit_note" not in ask("read_page", company="WELCORP", year=2025, page=50)["facts"][0]


def test_same_figure_with_two_scales_is_noted_on_both_pages(stores):
    add_facts([fact(29, "kpi", "Turnover", "2,889.84", "Rs in Hundred"),
               fact(115, "pl", "Sales", "2,889.84", "Rs thousand")])
    out = ask("read_page", company="WELCORP", year=2025, pages=[29, 115])
    assert ["page 115" in out["facts"][0]["unit_note"], "page 29" in out["facts"][1]["unit_note"]] == [True, True]


def test_flooded_search_counts_rows_and_puts_the_labelled_row_first(stores):
    add_facts([fact(p, "remuneration", f"Person {p}, Senior Vice President; total pay branches total", "5")
               for p in range(400, 412)] + [fact(43, "operations", "Total branches as of March 31, 2025", "9,689")])
    out = ask("search_report", company="WELCORP", year=2025, any_of=["branches", "total employees"], limit=2)
    assert out["hits"][0]["page"] == 43
    assert out["rows_matching"] >= 13 and out["rows_shown"] < out["rows_matching"]
    assert out["matching_by_report"]["FY2025"] == out["rows_matching"]
    assert out["matching_by_section"]["remuneration"] == 12


def test_follow_item_puts_company_line_before_segment_lines(stores):
    add_facts([fact(p, "segment_financials", "Retail revenue from operations", str(p), "Rs crore")
               for p in range(400, 406)] + [fact(500, "pl", "Revenue from Operations", "999", "Rs crore")])
    block = ask("follow_item", company="WELCORP", words="revenue operations", years=[2025], per_year=2)["years"][0]
    assert block["lines"][0]["page"] == 500
    assert (block["lines_matching"], block["lines_shown"]) == (7, 2)
    assert block["matching_by_section"]["segment_financials"] == 6


def test_a_total_beside_a_part_is_also_printed(stores):
    add_facts([fact(52, "employee count", "Total employees", "7,008", period="FY25", basis="-"),
               fact(163, "employees", "Total permanent employees", "2704", period="FY 2024-25")])
    out = ask("search_report", company="WELCORP", year=2025, words="permanent employees", limit=1)
    assert [h["page"] for h in out["hits"]] == [163]
    assert out["also_printed"] == [{"year": "FY2025", "page": 52, "label": "Total employees", "value": "7,008",
                                    "unit": "number", "period": "FY25", "basis": "not given"}]
    block = ask("follow_item", company="WELCORP", words="permanent employees", years=[2025])["years"][0]
    assert block["also_printed"][0]["value"] == "7,008"


def test_unknown_document_is_found_by_either_table(stores):
    con = sqlite3.connect(os.environ["REALITY_AR_SIDE"])
    con.execute("INSERT INTO document(doc_id,isin,fiscal_year,filed_at,kind) VALUES(7,?,2023,'2023-07-01','unknown')",
                (CORP,))
    con.commit()
    assert ar_ask.ar_check._unknown_docs(con, [CORP], 2023, "2026-01-01") == [7]
    assert ar_ask.ar_check._unknown_docs(con, [CORP], 2023, "2023-01-01") == []
    con.close()


def test_follow_item_finds_the_basis_word(stores):
    add_facts([fact(60, "pl", "Revenue from operations", "812", "Rs crore", basis="consolidated")])
    block = ask("follow_item", company="WELCORP", words="revenue operations", any_of=["consolidated"],
                years=[2025])["years"][0]
    assert [x["value"] for x in block["lines"]] == ["812"]


def test_also_printed_hangs_on_the_primary_line_only(stores):
    # the second shown row has its own shorter twin on another page: a note there would be noise
    add_facts([fact(70, "people", "Total permanent employees", "2704"),
               fact(70, "people", "Permanent employees in union", "40"),
               fact(71, "safety", "Employees in union", "900")])
    out = ask("search_report", company="WELCORP", year=2025, words="total permanent employees", limit=1)
    assert "also_printed" not in out


def test_a_scale_clash_needs_the_same_line(stores):
    add_facts([fact(47, "debt", "Term loan from bank", "124.75", "Rs crore"),
               fact(125, "income", "Guarantee commission received", "124.75", "Rs lakh")])
    out = ask("read_page", company="WELCORP", year=2025, pages=[47, 125])
    assert not any("unit_note" in f for f in out["facts"])


@pytest.mark.parametrize("unit", ["L", "M", "B", "T", "f", "v", "r"])
def test_a_lone_letter_without_a_rupee_use_in_the_report_carries_no_note(stores, unit):
    add_facts([fact(50, "esg", "Water withdrawn", "12", unit)])
    assert "unit_note" not in ask("read_page", company="WELCORP", year=2025, page=50)["facts"][0]


def test_a_lone_letter_the_report_uses_as_rupee_is_noted(stores):
    add_facts([fact(50, "audit", "Audit fees", "1,14,40,000", "B"), fact(51, "pl", "Sales", "7", "B in lakhs")])
    assert "rupee sign" in ask("read_page", company="WELCORP", year=2025, page=50)["facts"][0]["unit_note"]


def test_a_sign_after_a_slash_is_noted(stores):
    add_facts([fact(50, "esg", "Emission intensity", "4.2", "MT Co2-e / H Crores")])
    assert "rupee sign" in ask("read_page", company="WELCORP", year=2025, page=50)["facts"][0]["unit_note"]
