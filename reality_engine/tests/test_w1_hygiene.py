"""W1 Silo D unit tests (T-272): tiny synthetic inputs, no live stores."""
from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pytest

from reality_engine.research import silo_hygiene as sh
from reality_engine.research.call_signals import aggregate_call_signals, served_cc_items


def _sqlite(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(str(path))


# --- F18/F35: period mapping, dedup + gate ---------------------------------

def test_quarter_end_fy27_mapping():
    assert sh.quarter_end_date(1, 27) == date(2026, 6, 30)
    assert sh.quarter_end_date(2, 26) == date(2025, 9, 30)
    assert sh.quarter_end_date(3, 26) == date(2025, 12, 31)
    assert sh.quarter_end_date(4, 25) == date(2025, 3, 31)
    assert sh.period_mismatch_flag("2026-08-06T16:11:59", 1, 27) is None
    assert sh.period_mismatch_flag("2026-05-01", 1, 27) == "filed_before_quarter_end"
    assert sh.period_mismatch_flag(None, 1, 27) is None


def _concall_src(path):
    con = _sqlite(path)
    con.execute("CREATE TABLE cc_docs (doc_id INTEGER, isin TEXT, filed_at TEXT, status TEXT, period_q INTEGER, period_fy INTEGER)")
    con.execute("CREATE TABLE cc_items (doc_id INTEGER, list_name TEXT, idx INTEGER, isin TEXT, filed_at TEXT, "
                "metric TEXT, value TEXT, unit TEXT, period TEXT, basis TEXT, direction TEXT, firmness TEXT, "
                "signal TEXT, statement TEXT, quote TEXT, item_json TEXT)")
    con.execute("CREATE TABLE cc_item_checks (doc_id INTEGER, list_name TEXT, idx INTEGER, value_in_quote INTEGER, "
                "period_in_quote INTEGER, direction_supported INTEGER)")
    con.execute("INSERT INTO cc_docs VALUES (1,'INE1','2026-08-06','ok',1,27)")
    con.execute("INSERT INTO cc_docs VALUES (2,'INE1','2026-05-01','ok',1,27)")  # mis-tagged
    rows = [
        (1, "guidance", 0, "INE1", "2026-08-06", "revenue", "10", "cr", "Q1FY27", "", "up", "", "demand", "s", "good quote", "{}"),
        (1, "guidance", 1, "INE1", "2026-08-06", "revenue", "10", "cr", "Q1FY27", "", "up", "", "demand", "s", "good quote", "{}"),  # exact dup
        (1, "guidance", 2, "INE1", "2026-08-06", "margin", "5", "%", "", "", "up", "", "margin", "s", "no direction support", "{}"),
        (1, "guidance", 3, "INE1", "2026-08-06", "margin", "5", "%", "", "", "up", "", "margin", "s", "value not in quote", "{}"),
    ]
    con.executemany("INSERT INTO cc_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.executemany("INSERT INTO cc_item_checks VALUES (?,?,?, ?,1,?)",
                    [(1, "guidance", 0, 1, 1), (1, "guidance", 1, 1, 1),
                     (1, "guidance", 2, 1, 0), (1, "guidance", 3, 0, 1)])
    con.commit()
    return con


def test_call_signals_dedup_and_gate(tmp_path):
    con = _concall_src(tmp_path / "concall_facts.db")
    served = served_cc_items(con)
    assert len(served) == 1 and served[0]["quote"] == "good quote"
    assert aggregate_call_signals(con) == [
        {"doc_id": 1, "list_name": "guidance", "signal": "demand", "n": 1}]
    con.close()


def test_build_concall_clean_dedup_gate_period_flag(tmp_path):
    src = tmp_path / "concall_facts.db"
    _concall_src(src).close()
    dst = tmp_path / "concall_facts_clean.db"
    counts = sh.build_concall_clean(src, dst)
    assert counts["cc_items_clean"] == 1
    assert counts["cc_docs_period_flagged"] == 1
    con = sqlite3.connect(f"file:{dst.as_posix()}?mode=ro", uri=True)
    assert con.execute("SELECT count(*) FROM cc_items").fetchone()[0] == 1
    assert con.execute("SELECT value_in_quote, direction_supported FROM cc_items").fetchone() == (1, 1)
    assert con.execute("SELECT period_flag FROM cc_docs WHERE doc_id=2").fetchone()[0] == "filed_before_quarter_end"
    assert con.execute("SELECT count(*) FROM build_run").fetchone()[0] == 1
    assert con.execute("SELECT run_id IS NOT NULL AND src_row<>'' FROM cc_items").fetchone()[0] == 1
    con.close()


# --- F24: pilot3 isin backfill ----------------------------------------------

def test_resolve_isin_windows():
    rows = [
        {"symbol": "ABC", "isin": "INE111", "isin_from": "2019-01-01", "isin_to": "2024-01-01"},
        {"symbol": "ABC", "isin": "INE222", "isin_from": "2024-01-02", "isin_to": None},
        {"symbol": "XYZ", "isin": "INE999", "isin_from": None, "isin_to": None},
    ]
    assert sh.resolve_isin("ABC", "2020-05-01", rows) == "INE111"
    assert sh.resolve_isin("ABC", "2025-05-01", rows) == "INE222"
    assert sh.resolve_isin("ABC", "2018-01-01", rows) == "INE111"  # pre-window -> earliest ISIN
    assert sh.resolve_isin("XYZ", "2025-05-01", rows) == "INE999"
    assert sh.resolve_isin("NOPE", "2025-05-01", rows) is None


def test_build_pilot3_clean_backfills_isin(tmp_path):
    src = _sqlite(tmp_path / "pilot3.db")
    src.execute("CREATE TABLE company (symbol TEXT, isin TEXT, isin_from TEXT, isin_to TEXT)")
    src.execute("INSERT INTO company VALUES ('KEC','INE389H01022','2019-01-01','2026-10-19')")
    src.execute("CREATE TABLE kpi_series (id INTEGER, symbol TEXT, isin TEXT, metric TEXT, fiscal_period TEXT, as_of_date TEXT)")
    src.execute("INSERT INTO kpi_series VALUES (1,'KEC',NULL,'revenue','Q3FY19','2018-12-31')")
    src.execute("CREATE TABLE transcript_statement (id INTEGER, symbol TEXT, isin TEXT, doc_key TEXT, call_date TEXT, seq INTEGER)")
    src.execute("INSERT INTO transcript_statement VALUES (7,'KEC',NULL,'d1','2025-02-04',1)")
    src.commit()
    src.close()
    dst = tmp_path / "pilot3_clean.db"
    counts = sh.build_pilot3_clean(tmp_path / "pilot3.db", dst)
    assert counts["kpi_series_isin_backfilled"] == 1
    con = sqlite3.connect(f"file:{dst.as_posix()}?mode=ro", uri=True)
    assert con.execute("SELECT isin FROM kpi_series").fetchone()[0] == "INE389H01022"
    assert con.execute("SELECT isin FROM transcript_statement").fetchone()[0] == "INE389H01022"
    assert con.execute("SELECT count(*) FROM kpi_series WHERE isin IS NULL").fetchone()[0] == 0
    # company copy stores values, not column names (D_check_2 defect)
    assert con.execute("SELECT symbol, isin, isin_from, isin_to FROM company").fetchone() == (
        "KEC", "INE389H01022", "2019-01-01", "2026-10-19")
    con.close()


# --- F37: basis re-tag -------------------------------------------------------

def test_basis_from_heading_priority():
    assert sh.basis_from_heading("Results - Consolidated - Q3", "", 1, 0) == ("consolidated", "heading")
    assert sh.basis_from_heading("Results notes", "standalone results follow", 0, 1) == ("standalone", "body_head")
    assert sh.basis_from_heading("Results notes", "", 1, 0) == ("standalone", "doc_flags")
    assert sh.basis_from_heading("unknown", "", None, None) == ("unknown", "unresolved")


def test_build_results_notes_clean_retags_and_flags_short(tmp_path):
    src = _sqlite(tmp_path / "results_notes.db")
    src.execute("CREATE TABLE docs (news_id INTEGER, has_standalone INTEGER, has_consolidated INTEGER)")
    src.execute("INSERT INTO docs VALUES (10,0,1)")
    src.execute("CREATE TABLE notes (chunk_id INTEGER, news_id INTEGER, basis TEXT, header TEXT, body TEXT)")
    src.execute("INSERT INTO notes VALUES (1,10,'unknown','Co Results - Consolidated',?)", ("word " * 30,))
    src.execute("INSERT INTO notes VALUES (2,10,'unknown','short','tiny')")
    src.commit()
    src.close()
    dst = tmp_path / "results_notes_clean.db"
    counts = sh.build_results_notes_clean(tmp_path / "results_notes.db", dst)
    assert counts["notes"] == 2 and counts["notes_short_body"] == 1
    assert counts["notes_basis_retagged"] == 2
    con = sqlite3.connect(f"file:{dst.as_posix()}?mode=ro", uri=True)
    rows = con.execute("SELECT basis_clean, short_body_flag FROM notes ORDER BY chunk_id").fetchall()
    assert rows[0][0] == "consolidated" and rows[0][1] == 0
    assert rows[1][1] == 1
    con.close()


# --- F36/F38/F39 helpers ------------------------------------------------------

def test_deck_furniture_patterns():
    assert sh.is_deck_furniture("Page number", 3.0, 4)
    assert sh.is_deck_furniture("slide", 7, 7)
    assert sh.is_deck_furniture("12", 12, 12)
    assert not sh.is_deck_furniture("revenue", 12, 12)
    assert not sh.is_deck_furniture("12", 999, 12)


def test_page_evidence_and_garbled():
    good = "Revenue grew 42 percent in the quarter ended March with strong demand across segments."
    assert sh.page_evidence_ok(good, "42") == 1
    assert sh.page_evidence_ok(good, "99") == 0
    assert sh.page_evidence_ok(good) == 1
    garbled = "!$$ 4!4 $$%% ^^ ** (( " * 5
    assert sh.garbled_flag(garbled) == 1
    assert sh.page_evidence_ok(garbled, "4") == 0
    assert sh.garbled_flag(good) == 0


def test_label_amount_and_empty_body():
    quote = "Over 1.93 lakh houses approved under PMAY during the meeting"
    assert sh.label_and_amount_in_quote(quote, "PMAY", None) == 1
    assert sh.label_and_amount_in_quote(quote, "PMAY", 1.93) == 1
    assert sh.label_and_amount_in_quote(quote, "PMAY", 500) == 0
    assert sh.label_and_amount_in_quote(quote, "Smart City Mission", None) == 0
    assert sh.empty_body_flag("") == 1
    assert sh.empty_body_flag("x" * 30) == 0


def test_build_reading_flags_tables(tmp_path):
    data = tmp_path / "data"
    deck = _sqlite(data / "deck_figures.db")
    deck.execute("CREATE TABLE facts (sha256 TEXT, page_no INTEGER, line_no INTEGER, metric TEXT, value REAL, unit TEXT)")
    deck.execute("INSERT INTO facts VALUES ('abc',4,1,'Page number',3.0,'-')")
    deck.execute("INSERT INTO facts VALUES ('abc',4,2,'revenue',42.0,'cr')")
    deck.commit(); deck.close()
    ei = _sqlite(data / "equity_intelligence.db")
    ei.execute("CREATE TABLE policy_events (id INTEGER, policy_name TEXT, amount_inr_crore REAL, quote TEXT)")
    ei.execute("INSERT INTO policy_events VALUES (1,'PMAY',1.93,'1.93 lakh houses approved under PMAY')")
    ei.execute("INSERT INTO policy_events VALUES (2,'Inferred Label',10.0,'1.93 lakh houses approved')")
    ei.execute("CREATE TABLE pib_releases (prid INTEGER, body TEXT)")
    ei.execute("INSERT INTO pib_releases VALUES (5,'')")
    ei.execute("INSERT INTO pib_releases VALUES (6,'full body text is here now')")
    ei.commit(); ei.close()
    dst = tmp_path / "reading_flags.db"
    counts = sh.build_reading_flags(data, dst, limit=0)
    assert counts["deck_furniture_flags"] == 1
    assert counts["policy_flags"] == 2 and counts["policy_flags_failed"] == 1
    assert counts["pib_empty_bodies"] == 1
    con = sqlite3.connect(f"file:{dst.as_posix()}?mode=ro", uri=True)
    assert con.execute("SELECT label_and_amount_in_quote FROM policy_flags WHERE event_id=1").fetchone()[0] == 1
    assert con.execute("SELECT label_and_amount_in_quote FROM policy_flags WHERE event_id=2").fetchone()[0] == 0
    assert con.execute("SELECT empty_body_flag FROM pib_flags WHERE prid=5").fetchone()[0] == 1
    con.close()


# --- F29/F31/F32/F34 inventory + apply ---------------------------------------

def test_cleanup_inventory_flags(tmp_path):
    data = tmp_path / "data"
    (data / "snapshots").mkdir(parents=True)
    for name in ("truth_2026-11-04.duckdb", "truth_2026-11-09.duckdb",
                 "truth_2026-12-05.duckdb", "truth_2026-12-08.duckdb"):
        (data / "snapshots" / name).write_bytes(b"x" * 10)
    (data / "parquet").mkdir()
    (data / "parquet" / "daily_price_delivery.parquet").write_bytes(b"y" * 5)
    (data / "pilot").mkdir()
    (data / "pilot" / "results_notes.db").write_bytes(b"z" * 5)
    (data / "master_companies_pre_x.db").write_bytes(b"m" * 5)
    t238 = tmp_path / "t238"; t238.mkdir()
    (t238 / "deck_n.db").write_bytes(b"d" * 100)
    (t238 / "deck_n2.db").write_bytes(b"d" * 100)
    inv = sh.cleanup_inventory(data, t238_dir=t238,
                               drive_index_dir=tmp_path / "drive_index",
                               outside_doc_dir=tmp_path / "outside_doc")
    by_name = {Path(i["path"]).name: i["action"] for i in inv["items"]}
    assert by_name["truth_2026-11-04.duckdb"] == "archive_gdrive"
    assert by_name["truth_2026-11-09.duckdb"] == "archive_gdrive"
    assert by_name["truth_2026-12-08.duckdb"] == "keep_live"
    assert by_name["deck_n2.db"] == "delete_duplicate"
    blob = " ".join(i["path"] for i in inv["items"])
    for needle in ("parquet", "results_notes", "master_companies_pre", "doc_locations", "raw_to_drive", "ratings_p20only"):
        assert needle in blob, needle


def test_apply_cleanup_refuses_protected_and_deletes_confirmed_duplicate(tmp_path):
    data = tmp_path / "data"
    (data / "snapshots").mkdir(parents=True)
    protected = data / "snapshots" / "truth_2026-12-08.duckdb"
    protected.write_bytes(b"keep")
    t238 = tmp_path / "t238"; t238.mkdir()
    (t238 / "deck_n.db").write_bytes(b"d" * 50)
    (t238 / "deck_n2.db").write_bytes(b"d" * 50)
    inv = sh.cleanup_inventory(data, t238_dir=t238,
                               drive_index_dir=tmp_path / "di", outside_doc_dir=tmp_path / "od")
    performed = sh.apply_cleanup(inv)
    assert protected.is_file()
    assert not (t238 / "deck_n2.db").exists()
    assert (t238 / "deck_n.db").is_file()
    assert any(p["result"] == "refused_protected" for p in performed)


def test_cleanup_rejects_same_size_different_hash(tmp_path):
    data = tmp_path / "data"
    (data / "snapshots").mkdir(parents=True)
    t238 = tmp_path / "t238"; t238.mkdir()
    (t238 / "deck_n.db").write_bytes(b"a" * 50)
    (t238 / "deck_n2.db").write_bytes(b"b" * 50)
    inv = sh.cleanup_inventory(data, t238_dir=t238,
                               drive_index_dir=tmp_path / "di", outside_doc_dir=tmp_path / "od")
    by_name = {Path(i["path"]).name: i["action"] for i in inv["items"]}
    assert by_name["deck_n2.db"] == "flag_duplicate_unconfirmed"
    with pytest.raises(RuntimeError, match="sha256"):
        sh.apply_cleanup({"items": [{"path": str(t238 / "deck_n2.db"), "action": "delete_duplicate"}]})
    assert (t238 / "deck_n2.db").is_file()


# --- F28 fixture quarantine + F33 guards --------------------------------------

def test_substrate_fixture_rules_quarantine_docs_53_56():
    from reality_engine.processing.substrate_hygiene import apply, quarantined_keys
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE document_chunks (chunk_id INTEGER, doc_id INTEGER)")
    con.execute("CREATE TABLE raw_documents (doc_id INTEGER, title TEXT)")
    con.executemany("INSERT INTO document_chunks VALUES (?,?)",
                    [(101, 53), (102, 56), (103, 999)])
    con.executemany("INSERT INTO raw_documents VALUES (?,?)",
                    [(53, "PHASE5_DISTILL2"), (56, "PHASE5_DEMO_MILESTONE"), (7, "real")])
    written = apply(con)
    assert written["fixture_document_chunks"] == 2
    assert written["fixture_raw_documents"] == 2
    assert quarantined_keys(con, "document_chunks") == {"101", "102"}
    assert quarantined_keys(con, "raw_documents") == {"53", "56"}
    con.close()


def test_archived_store_guards(tmp_path):
    from reality_engine.scripts.eval_retrieval import open_db as eval_open
    from reality_engine.scripts.load_deck_chunks import guard_archived_store

    with pytest.raises(SystemExit, match="archived"):
        guard_archived_store(tmp_path / "chunks_v2.db")
    # an existing file (or a different name) is not blocked
    other = tmp_path / "chunks_v3_pilot.db"
    assert guard_archived_store(other) == other
    with pytest.raises(SystemExit, match="archived"):
        eval_open(tmp_path / "chunks_v2.db")
    with pytest.raises(SystemExit, match="archived"):
        eval_open(tmp_path / "missing.db")
